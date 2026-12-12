# -*- coding: utf-8 -*-
"""
Giao diện 4 trang (bản 13): Tổng quan · Công việc (+ chi tiết job) · Nghe lại · Cài đặt, và dòng trạng thái 2 máy.
Dữ liệu job tự động đọc thẳng từ n8n (xem được cả khi máy này chưa bật tự động); job file lấy từ danh sách job
của trang "Job file" (ghiam2text.py). Mọi nút "làm lại" chỉ đổi trạng thái cuộc trên n8n, máy nào đang bật tự động
sẽ làm (tu_dong.act_on_calls).
"""
import os
import re
import threading
import time

import tu_dong as T

REFRESH_SEC = 30
MAX_STEP_COLS = 8
STEP_COLORS = ("#64748B", "#2563EB", "#7C3AED", "#16A34A")
SCORE_COLORS = {0: "#94A3B8", 1: "#F59E0B", 2: "#3B82F6", 3: "#DC2626"}
ERR_STATES = (T.S_ERR_DL, T.S_ERR_CL, T.S_ERR_PUSH)
WORK_STATES = (T.S_NEW, T.S_HEARING, T.S_HEARD, T.S_SCORING, T.S_PUSH)
PERIODS = {"Hôm nay": 0, "7 ngày": 6, "30 ngày": 29, "Tất cả": None}
PILL = {"run": ("#1D4ED8", ("#DBEAFE", "#1E3A8A")), "ok": ("#15803D", ("#DCFCE7", "#14532D")),
        "pause": ("#64748B", ("#F1F5F9", "#334155")), "review": ("#B45309", ("#FEF3C7", "#78350F")),
        "err": ("#B91C1C", ("#FEE2E2", "#7F1D1D")), "": ("#64748B", ("#F1F5F9", "#334155"))}


def fmt_n(v):
    return f"{v:,}".replace(",", ".") if isinstance(v, int) else str(v if v is not None else "")


def in_period(rows, period):
    """Lọc cuộc theo ngày gọi (Hôm nay / 7 ngày / 30 ngày / Tất cả)."""
    days = PERIODS.get(period)
    if days is None:
        return rows
    cut = time.strftime("%Y-%m-%d", time.localtime(time.time() - days * 86400))
    return [r for r in rows if str((r.get("data") or {}).get("called_at") or r.get("updated_at") or "")[:10] >= cut]


def camp_status(s, c, work):
    """(trạng thái, tag màu, công đoạn) của một job tự động."""
    t = s["total"]
    if not c.get("enabled", True):
        return "Tạm dừng", "pause", "Đã tạm dừng"
    if work:
        _m, (stt, _ph) = next(iter(work.items()))
        return "Đang chạy", "run", f"{'Nghe' if stt == T.S_HEARING else 'Claude chấm'} {s['heard']}/{t}"
    if not t:
        return "Chờ robot", "", "Chưa có cuộc"
    left = t - s["done"] - s["review"] - s["err"]
    parts = [f"Xong {s['done']}"] + [f"{s[k]} {n}" for k, n in (("review", "chờ sếp nghe"), ("err", "lỗi")) if s[k]]
    if left > 0:
        return "Đang chờ máy", "run", f"Còn {left} cuộc · " + " · ".join(parts)
    if s["review"]:
        return "Chờ sếp nghe", "review", " · ".join(parts)
    if s["err"]:
        return "Có lỗi", "err", " · ".join(parts)
    return "Xong, chờ cuộc mới", "ok", f"Xong {s['done']}/{t}"


def call_flags(r):
    """Các mốc của một cuộc: đã nghe / đã chấm / đã đẩy / bỏ / chờ nghe / lỗi."""
    d, s = r.get("data") or {}, r["status"]
    heard = bool(d.get("heard") or d.get("filtered") or d.get("fixed")) or s in (
        T.S_HEARD, T.S_SCORING, T.S_PUSH, T.S_REVIEW, T.S_DONE, T.S_ERR_CL, T.S_ERR_PUSH)
    scored = d.get("score") is not None
    skipped = s == T.S_DONE and bool(d.get("skipped"))
    pushed = s == T.S_DONE and not skipped
    return {"heard": heard, "scored": scored, "pushed": pushed, "skipped": skipped,
            "review": s == T.S_REVIEW, "err": s in ERR_STATES}


def camp_stats(rows):
    out = {"total": len(rows), "heard": 0, "scored": 0, "pushed": 0, "skipped": 0, "review": 0, "err": 0,
           "done": 0, "by_score": {0: 0, 1: 0, 2: 0, 3: 0}, "working": 0}
    for r in rows:
        f = call_flags(r)
        if r["status"] in WORK_STATES:
            out["working"] += 1
        for k in ("heard", "scored", "pushed", "skipped", "review", "err"):
            out[k] += 1 if f[k] else 0
        if r["status"] == T.S_DONE:
            out["done"] += 1
        sc = (r.get("data") or {}).get("score")
        if sc is not None:
            out["by_score"][int(sc)] = out["by_score"].get(int(sc), 0) + 1
    return out


WATCH_LABEL = {T.S_HEARD: "⏳ Chờ Claude chấm", T.S_SCORING: "⏳ Claude đang chấm", T.S_PUSH: "⏳ Chờ đẩy Sheet",
               T.S_HEARING: "⏳ Đang nghe"}


def status_label(r):
    d = r.get("data") or {}
    if r.get("_pending"):
        return r["_pending"]
    if r.get("_watch") and r["status"] in WATCH_LABEL:
        return WATCH_LABEL[r["status"]]
    if r["status"] == T.S_DONE and d.get("skipped"):
        return "Bỏ (không đẩy)"
    if r["status"] == T.S_DONE and d.get("score") == 0 and d.get("pushed_at") and not d.get("manual"):
        return "Đẩy nhầm 0đ (bản cũ)"
    return r["status"]


def answers_line(d):
    heard, guess, fixed = d.get("heard") or {}, d.get("guess") or {}, d.get("fixed") or {}
    if d.get("filtered"):
        return f"({d['filtered']})"
    parts = []
    for s in d.get("steps") or []:
        n = s["name"]
        t = fixed.get(n) or guess.get(n) or (heard.get(n) or {}).get("text") or ""
        flag = (heard.get(n) or {}).get("flag")
        if t:
            parts.append(f"{n}: {t}{' ⚠' if flag and n not in fixed else ''}")
    return "  ·  ".join(parts) or "—"


def step_names(rows):
    """Tên các bước theo thứ tự gặp đầu tiên trong các cuộc."""
    out = []
    for r in rows:
        for st in (r.get("data") or {}).get("steps") or []:
            n = st.get("name")
            if n and n not in out:
                out.append(n)
    return out


def step_texts(d, names):
    heard, guess, fixed = d.get("heard") or {}, d.get("guess") or {}, d.get("fixed") or {}
    if d.get("filtered"):
        return [f"({d['filtered']})"] + [""] * (len(names) - 1) if names else []
    out = []
    for n in names:
        t = fixed.get(n) or guess.get(n) or (heard.get(n) or {}).get("text") or ""
        flag = (heard.get(n) or {}).get("flag")
        out.append(f"{t}{' ⚠' if t and flag and n not in fixed else ''}")
    return out


def open_url(url):
    """Mở link bằng trình duyệt mặc định (os.startfile trên Windows: vỏ exe có thể không gom module webbrowser)."""
    if hasattr(os, "startfile"):
        os.startfile(url)
        return
    import webbrowser
    webbrowser.open(url)


def norm_crm(v):
    v = dict(v or {})
    fs = v.get("files") or {}
    if isinstance(fs, list):
        fs = {f.get("id"): f for f in fs if isinstance(f, dict) and f.get("id")}
    v["files"] = fs
    return v


def fmt_time(s):
    s = str(s or "")
    return s[11:16] + " " + s[8:10] + "/" + s[5:7] if len(s) >= 16 else s


# ----------------------------------------------------------------- Sắp xếp + lọc cho mọi bảng
_NUM = re.compile(r"^\s*[-+]?\d[\d.,]*")


def fmt_dur(v):
    try:
        n = int(round(float(v)))
    except (TypeError, ValueError):
        return "—"
    return str(n)


def _sort_key(v):
    t = str(v if v is not None else "").strip()
    m = _NUM.match(t)
    if m and not re.match(r"^\d{1,2}:\d{2}", t):
        raw = m.group(0).strip()
        try:
            if raw.count(".") > 1 or ("." in raw and len(raw.split(".")[-1]) == 3 and "," not in raw):
                raw = raw.replace(".", "")
            return (0, float(raw.replace(",", ".")), "")
        except ValueError:
            pass
    if t in ("", "—", "-", "–"):
        return (2, 0, "")
    return (1, 0, t.lower())


def enhance_tree(tree, tk):
    """Bấm tiêu đề cột: sắp xếp (bấm lại để đảo chiều). Chuột phải vào tiêu đề: lọc theo giá trị của cột.
    Dùng detach/move nên không đụng dữ liệu; mã vẽ lại bảng vẫn chạy như cũ (lọc/sắp xếp tự áp lại)."""
    if getattr(tree, "_gs", None):
        return
    cols = list(tree["columns"])
    if not cols:
        return
    gs = {"sort": None, "filters": {}, "hidden": [], "sig": None, "head": {c: tree.heading(c, "text") for c in cols}}
    tree._gs = gs
    orig_delete, orig_insert = tree.delete, tree.insert

    def delete(*items):
        hid = set(gs["hidden"])
        live = [i for i in items if i not in hid]
        gone = [i for i in items if i in hid]
        if live:
            orig_delete(*live)
        if gone:
            orig_delete(*gone)
            gs["hidden"] = [i for i in gs["hidden"] if i not in gone]
        if gs["hidden"] and not tree.get_children(""):
            orig_delete(*gs["hidden"])
            gs["hidden"] = []
        gs["sig"] = None

    def insert(parent, index, iid=None, **kw):
        if iid is not None and iid in gs["hidden"]:
            orig_delete(iid)
            gs["hidden"].remove(iid)
        gs["sig"] = None
        return orig_insert(parent, index, iid=iid, **kw) if iid is not None else orig_insert(parent, index, **kw)
    tree.delete, tree.insert = delete, insert

    def val(iid, c):
        try:
            return tree.set(iid, c)
        except Exception:
            return ""

    def apply():
        for iid in gs["hidden"]:
            try:
                tree.reattach(iid, "", "end")
            except Exception:
                pass
        gs["hidden"] = []
        items = list(tree.get_children(""))
        if gs["filters"]:
            keep = []
            for iid in items:
                if all(val(iid, c) == v for c, v in gs["filters"].items()):
                    keep.append(iid)
                else:
                    tree.detach(iid)
                    gs["hidden"].append(iid)
            items = keep
        if gs["sort"]:
            c, desc = gs["sort"]
            items.sort(key=lambda i: _sort_key(val(i, c)), reverse=desc)
            for n, iid in enumerate(items):
                tree.move(iid, "", n)
        for c in cols:
            t = gs["head"][c]
            if gs["sort"] and gs["sort"][0] == c:
                t += " ▾" if gs["sort"][1] else " ▴"
            if c in gs["filters"]:
                t += " ⏷"
            tree.heading(c, text=t)
        gs["sig"] = tuple(tree.get_children(""))
        try:
            tree.event_generate("<<TreeSorted>>")
        except Exception:
            pass

    gs["apply"] = apply

    def sort(c):
        cur = gs["sort"]
        if cur and cur[0] == c and not cur[1]:
            gs["sort"] = (c, True)
        elif cur and cur[0] == c and cur[1]:
            gs["sort"] = None
        else:
            gs["sort"] = (c, False)
        apply()
    for c in cols:
        tree.heading(c, command=lambda c=c: sort(c))

    def menu(e):
        if tree.identify_region(e.x, e.y) != "heading":
            return
        cid = tree.identify_column(e.x)
        try:
            disp = list(tree["displaycolumns"])
            disp = cols if not disp or disp[0] == "#all" else disp
            c = disp[int(cid[1:]) - 1]
        except Exception:
            return
        vals = {}
        for iid in list(tree.get_children("")) + gs["hidden"]:
            v = val(iid, c)
            vals[v] = vals.get(v, 0) + 1
        m = tk.Menu(tree, tearoff=0)
        m.add_command(label=f"Lọc cột \"{gs['head'][c]}\":", state="disabled")
        m.add_command(label="✓ Tất cả" if c not in gs["filters"] else "Tất cả (bỏ lọc cột này)",
                      command=lambda: (gs["filters"].pop(c, None), apply()))
        if gs["filters"]:
            m.add_command(label="Bỏ lọc mọi cột", command=lambda: (gs["filters"].clear(), apply()))
        m.add_separator()
        for v, n in sorted(vals.items(), key=lambda kv: _sort_key(kv[0]))[:40]:
            lab = (v if len(v) <= 50 else v[:48] + "…") or "(trống)"
            mark = "✓ " if gs["filters"].get(c) == v else "   "
            m.add_command(label=f"{mark}{lab}   ({n})", command=lambda v=v: (gs["filters"].__setitem__(c, v), apply()))
        if len(vals) > 40:
            m.add_command(label=f"… còn {len(vals) - 40} giá trị khác", state="disabled")
        m.add_separator()
        m.add_command(label="Sắp xếp tăng dần", command=lambda: (gs.__setitem__("sort", (c, False)), apply()))
        m.add_command(label="Sắp xếp giảm dần", command=lambda: (gs.__setitem__("sort", (c, True)), apply()))
        try:
            m.tk_popup(e.x_root, e.y_root)
        finally:
            m.grab_release()
    tree.bind("<Button-3>", menu, add="+")

    def tick():
        try:
            if not tree.winfo_exists():
                return
            if (gs["sort"] or gs["filters"]) and tuple(tree.get_children("")) != gs["sig"]:
                apply()
        except Exception:
            pass
        tree.after(800, tick)
    tree.after(800, tick)


def set_heading(tree, col, text):
    gs = getattr(tree, "_gs", None)
    if gs:
        gs["head"][col] = text
        t = text
        if gs["sort"] and gs["sort"][0] == col:
            t += " ▾" if gs["sort"][1] else " ▴"
        if col in gs["filters"]:
            t += " ⏷"
        tree.heading(col, text=t)
    else:
        tree.heading(col, text=text)


def sync_tree(tree, items):
    """Cập nhật bảng tại chỗ: chỉ sửa dòng đổi, thêm dòng mới, bỏ dòng mất. Không xoá cả bảng rồi vẽ lại
    (cách cũ làm bảng nháy và nhảy thứ tự mỗi lần tự làm mới). items = [(iid, values, tags)] theo thứ tự mặc định."""
    gs = getattr(tree, "_gs", None)
    hidden = list(gs["hidden"]) if gs else []
    want = [it[0] for it in items]
    wset = set(want)
    gone = [i for i in list(tree.get_children("")) + hidden if i not in wset]
    if gone:
        tree.delete(*gone)
    changed = bool(gone)
    for iid, vals, tags in items:
        vals = tuple("" if v is None else str(v) for v in vals)
        tags = tuple(tags)
        if tree.exists(iid):
            cur = tree.item(iid)
            if tuple(str(x) for x in (cur.get("values") or ())) != vals or tuple(cur.get("tags") or ()) != tags:
                tree.item(iid, values=vals, tags=tags)
                changed = True
        else:
            tree.insert("", "end", iid=iid, values=vals, tags=tags)
            changed = True
    if gs and (gs["sort"] or gs["filters"]):
        if changed or tuple(tree.get_children("")) != gs["sig"]:
            gs["apply"]()
    else:
        if list(tree.get_children("")) != want:
            for n, iid in enumerate(want):
                tree.move(iid, "", n)
    return changed


def enhance_all(widget, tk, ttk):
    for w in widget.winfo_children():
        if isinstance(w, ttk.Treeview):
            enhance_tree(w, tk)
        else:
            enhance_all(w, tk, ttk)


def build(G, ui):
    ctk, tk, ttk, mb = ui["ctk"], ui["tk"], ui["ttk"], ui["messagebox"]
    root, pages, show, F, card, title, q = ui["root"], ui["pages"], ui["show"], ui["F"], ui["card"], ui["title"], ui["q"]
    ACCENT, ACCENT2, MUTED = ui["ACCENT"], ui["ACCENT2"], ui["MUTED"]
    auto = ui.get("auto") or {}
    gui_fn, st_main = ui["gui_fn"], ui["st"]
    hub = {"calls": [], "camps": {}, "crm": {}, "robot": {}, "rules": {}, "at": 0, "err": "", "stage": "",
           "busy": False, "file_prog": {}, "camps_all": {}}
    view = {"camp": None, "filter": "Tất cả", "search": "", "focus": None, "mode": "camp"}

    def bg(work, done=None, err=None):
        def run():
            try:
                res = work()
            except Exception as e:
                if err:
                    q.put(("ui", lambda e=e: err(e)))
                return
            if done:
                q.put(("ui", lambda: done(res)))
        threading.Thread(target=run, daemon=True).start()

    # ---- "đang làm gì" của trang Job file
    orig_stage = G.STAGE[0]

    def stage_hook(text):
        hub["stage"] = text
        orig_stage(text)
    G.STAGE[0] = stage_hook

    # ================================================= Dữ liệu
    def eng():
        a = auto.get("st") or {}
        return a.get("eng")

    def refresh(done=None, force=False):
        if hub["busy"] and not force:
            return
        hub["busy"] = True

        def work():
            store = G.auto_store()
            rows, srv_now = store.calls("0000")
            hub["srv_now"] = srv_now
            kv = store.kv()
            prog = {}
            for it in list(st_main.get("queue") or []):
                try:
                    prog[it["path"]] = G.job_progress(it["path"])
                except Exception:
                    prog[it["path"]] = (0, 0)
            return rows, kv, prog

        def ok(res):
            rows, kv, prog = res
            old = {r["call_id"]: r for r in hub["calls"]}
            for r in rows:
                o = old.get(r["call_id"])
                if o is not None:
                    if o.get("_pending") and o.get("version") == r.get("version"):
                        r["_pending"] = o["_pending"]
                    if o.get("_watch"):
                        r["_watch"] = o["_watch"]
            hub.update(calls=rows, at=time.time(), err="", busy=False, file_prog=prog,
                       camps={k: c for k, c in ((kv.get("campaigns") or ({}, 0))[0] or {}).items()
                              if isinstance(c, dict) and not c.get("deleted")},
                       camps_all=(kv.get("campaigns") or ({}, 0))[0] or {},
                       crm=norm_crm((kv.get("crm_files") or ({}, 0))[0]),
                       robot=(kv.get("robot") or ({}, 0))[0] or {},
                       rules=(kv.get("rules") or ({}, 0))[0] or {},
                       learn=(kv.get(T.LEARN_KEY) or ({}, 0))[0] or {},
                       learn_log=(kv.get(T.LOG_KEY) or ({}, 0))[0] or {},
                       learn_rules=(kv.get(T.RULES_KEY) or ({}, 0))[0] or {})
            redraw()
            if done:
                done()

        def fail(e):
            hub.update(err=str(e), busy=False)
            redraw()
        bg(work, ok, fail)

    def file_prog(it):
        d, t = hub["file_prog"].get(it["path"], (0, 0))
        if not t:
            m_ = re.search(r"(\d+)\s*/\s*(\d+)", it.get("status", ""))
            if m_:
                d, t = int(m_.group(1)), int(m_.group(2))
        return d, t

    def rows_of(cid=None):
        return [r for r in hub["calls"] if cid is None or r["campaign_id"] == cid]

    def sheet_name(sid):
        f = ((hub["crm"].get("files") or {}).get(sid or "") or {})
        return f.get("name") or (sid[:12] + "…" if sid else "chưa chọn Sheet")

    def robot_times():
        r = hub["robot"] or {}
        try:
            at = float(r.get("at") or 0)
        except (TypeError, ValueError):
            at = 0
        if not at:
            return "Robot UCall chưa chạy lần nào"
        last = time.strftime("%H:%M", time.localtime(at))
        nxt = time.strftime("%H:%M", time.localtime(at + T.ROBOT_EVERY))
        return f"Robot kéo lần cuối {last} ({r.get('by', '')}) · lần kế {nxt}"

    # ================================================= Thanh bên mới
    # ghiam2text.py đã tạo nút cho overview/jobs/review/settings; ở đây chỉ dựng nội dung trang.

    # ================================================= Trang TỔNG QUAN (dạng bảng)
    pg_o = pages["overview"]
    oh = ctk.CTkFrame(pg_o, fg_color="transparent")
    oh.pack(fill="x", padx=28, pady=(22, 6))
    obox = ctk.CTkFrame(oh, fg_color="transparent")
    obox.pack(side="left", fill="x", expand=True)
    ctk.CTkLabel(obox, text="Tổng quan", font=F(24, "bold"), anchor="w").pack(fill="x")
    ctk.CTkLabel(obox, text="Số liệu chung 2 máy. Bấm một dòng để mở chi tiết job, bấm tiêu đề cột để sắp xếp.",
                 font=F(13), text_color=MUTED, anchor="w").pack(fill="x")
    o_upd = ctk.CTkLabel(oh, text="", font=F(11), text_color=MUTED, cursor="hand2")
    o_upd.pack(side="right", padx=(10, 0))
    o_upd.bind("<Button-1>", lambda _e: refresh(force=True))
    period = tk.StringVar(value="Tất cả")
    ctk.CTkSegmentedButton(oh, values=list(PERIODS), variable=period, font=F(12),
                           command=lambda _v: draw_overview()).pack(side="right")
    o_scroll = ctk.CTkScrollableFrame(pg_o, fg_color="transparent")
    o_scroll.pack(fill="both", expand=True, padx=20, pady=(0, 10))
    kpi_row = ctk.CTkFrame(o_scroll, fg_color="transparent")
    kpi_row.pack(fill="x", padx=8, pady=(4, 8))
    kpi_row.grid_columnconfigure(tuple(range(5)), weight=1, uniform="k")
    kpis = []
    for i in range(5):
        kc = card(kpi_row)
        kc.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
        l1 = ctk.CTkLabel(kc, text="", font=F(11), text_color=MUTED, anchor="w")
        l1.pack(fill="x", padx=14, pady=(10, 0))
        l2 = ctk.CTkLabel(kc, text="", font=F(24, "bold"), anchor="w")
        l2.pack(fill="x", padx=14)
        l3 = ctk.CTkLabel(kc, text="", font=F(11), text_color=MUTED, anchor="w", justify="left", wraplength=220)
        l3.pack(fill="x", padx=14, pady=(0, 10))
        kpis.append((l1, l2, l3))
    camp_card = card(o_scroll)
    camp_card.pack(fill="x", padx=8, pady=(0, 8))
    ch = ctk.CTkFrame(camp_card, fg_color="transparent")
    ch.pack(fill="x", padx=14, pady=(10, 4))
    ctk.CTkLabel(ch, text="Theo chiến dịch", font=F(14, "bold")).pack(side="left")
    for txt, col in (("Lỗi", "#DC2626"), ("Đang làm", "#3B82F6"), ("Chờ sếp nghe", "#F59E0B"),
                     ("Bỏ (0 điểm/lọc)", "#CBD5E1"), ("Đã đẩy", "#16A34A")):
        ctk.CTkLabel(ch, text=txt, font=F(11), text_color=MUTED).pack(side="right", padx=(2, 10))
        ctk.CTkLabel(ch, text="■", font=F(13), text_color=col).pack(side="right")
    camp_grid = ctk.CTkFrame(camp_card, fg_color="transparent")
    camp_grid.pack(fill="x", padx=14, pady=(0, 12))
    low = ctk.CTkFrame(o_scroll, fg_color="transparent")
    low.pack(fill="x", padx=8, pady=(0, 8))
    low.grid_columnconfigure(0, weight=2)
    low.grid_columnconfigure(1, weight=1)
    crm_card = card(low)
    crm_card.grid(row=0, column=0, sticky="nsew")
    file_card = card(low)
    file_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
    crh = ctk.CTkFrame(crm_card, fg_color="transparent")
    crh.pack(fill="x", padx=14, pady=(10, 4))
    ctk.CTkLabel(crh, text="Theo file Sheet CRM", font=F(14, "bold")).pack(side="left")
    ctk.CTkButton(crh, text="📊 Đọc lại tất cả", width=130, height=28, font=F(12), fg_color="#7C3AED",
                  hover_color="#6D28D9", command=lambda: read_all_sheets()).pack(side="right")
    ctk.CTkLabel(crh, text="đọc lại từ chính Google Sheet", font=F(11), text_color=MUTED).pack(side="right", padx=8)

    def small_tree(parent, cols, height=4):
        box = tk.Frame(parent, bd=0, highlightthickness=0)
        box.pack(fill="x", padx=14, pady=(0, 12))
        tv = ttk.Treeview(box, columns=[c for c, _, _, _ in cols], show="headings", style="G.Treeview",
                          height=height, selectmode="browse")
        for c, txt, w, anc in cols:
            tv.heading(c, text=txt, anchor=anc)
            tv.column(c, width=w, minwidth=40, anchor=anc, stretch=(anc == "w"))
        tv.pack(fill="x")
        return tv
    crm_tree = small_tree(crm_card, [("name", "File CRM", 240, "w"), ("total", "Tổng dòng", 85, "e"),
                                     ("s3", "3đ", 50, "e"), ("s2", "2đ", 50, "e"), ("s1", "1đ", 50, "e"),
                                     ("s0", "0đ", 50, "e"), ("blank", "Chưa chấm", 90, "e"), ("at", "Đọc lúc", 90, "e")])
    crm_tree.bind("<Double-1>", lambda _e: crm_tree.selection() and open_sheet(crm_tree.selection()[0]))
    ctk.CTkLabel(file_card, text="Job file Excel", font=F(14, "bold"), anchor="w").pack(fill="x", padx=14,
                                                                                     pady=(14, 8))
    file_tree = small_tree(file_card, [("name", "File", 200, "w"), ("prog", "Xong", 80, "e"),
                                       ("st", "Trạng thái", 110, "w")])
    file_tree.bind("<Double-1>", lambda _e: file_tree.selection() and open_file_job(file_tree.selection()[0]))
    o_sort = {"key": "total", "desc": True}
    COLS = [("name", "Chiến dịch", "w", 4), ("status", "Trạng thái", "w", 2), ("total", "Kéo về", "e", 1),
            ("bar", "Tiến độ", "w", 3), ("review", "Chờ nghe", "e", 1), ("err", "Lỗi", "e", 1),
            ("s3", "3đ", "e", 1), ("s2", "2đ", "e", 1), ("s1", "1đ", "e", 1), ("s0", "0đ", "e", 1),
            ("pot", "Tiềm năng", "e", 1), ("last", "Mới nhất", "w", 2)]

    def stack_bar(parent, s, w=170):
        cv = tk.Canvas(parent, width=w, height=10, highlightthickness=0, bd=0,
                       bg="#FFFFFF" if ctk.get_appearance_mode() != "Dark" else "#1E293B")
        cv.create_rectangle(0, 0, w, 10, fill="#E2E8F0", width=0)
        t = s["total"]
        if t:
            x = 0
            for k, col in (("pushed", "#16A34A"), ("skipped", "#CBD5E1"), ("review", "#F59E0B"),
                           ("working", "#3B82F6"), ("err", "#DC2626")):
                dx = w * s[k] / t
                if dx:
                    cv.create_rectangle(x, 0, x + dx, 10, fill=col, width=0)
                x += dx
        return cv

    def ov_rows():
        out = []
        for cid, c in hub["camps"].items():
            rows = in_period(rows_of(cid), period.get())
            s = camp_stats(rows)
            work = other_working(rows)
            status, tag, stage = camp_status(s, c, work)
            scored = s["scored"]
            pot = (s["by_score"].get(2, 0) + s["by_score"].get(3, 0)) / scored if scored else None
            newest = max(((r.get("data") or {}).get("called_at") or "" for r in rows), default="")
            out.append(dict(cid=cid, c=c, s=s, status=status, tag=tag, name=c.get("name") or cid, total=s["total"],
                            review=s["review"], err=s["err"], s3=s["by_score"].get(3, 0), s2=s["by_score"].get(2, 0),
                            s1=s["by_score"].get(1, 0), s0=s["by_score"].get(0, 0), pot=pot, last=newest,
                            bar=s["pushed"] / s["total"] if s["total"] else 0))
        k, desc = o_sort["key"], o_sort["desc"]
        out.sort(key=lambda r: (r[k] is None, r[k] if r[k] is not None else 0) if k != "name" else (r["name"].lower(),),
                 reverse=desc and k != "name")
        return out

    def sort_by(k):
        if k == "status":
            return
        o_sort.update(key=k, desc=not o_sort["desc"] if o_sort["key"] == k else k != "name")
        draw_overview()

    def draw_overview():
        for w in camp_grid.winfo_children():
            w.destroy()
        o_upd.configure(text=(f"Cập nhật {time.strftime('%H:%M', time.localtime(hub['at']))} ⟳" if hub["at"] else
                              "Đang đọc dữ liệu..."))
        for i, (_c, txt, anc, wt) in enumerate(COLS):
            camp_grid.grid_columnconfigure(i, weight=wt)
            arrow = (" ▾" if o_sort["desc"] else " ▴") if o_sort["key"] == _c else ""
            h = ctk.CTkLabel(camp_grid, text=f"  {txt}{arrow}  ", font=F(12, "bold"), anchor=anc, cursor="hand2",
                             fg_color=("#E2E8F0", "#334155"), corner_radius=0, height=30)
            h.grid(row=0, column=i, sticky="ew")
            h.bind("<Button-1>", lambda _e, k=_c: sort_by(k))
        rows = ov_rows()
        if hub["err"] and not hub["camps"]:
            ctk.CTkLabel(camp_grid, text=f"Chưa đọc được dữ liệu: {hub['err']}", font=F(13),
                         text_color="#DC2626").grid(row=1, column=0, columnspan=len(COLS), sticky="w", pady=8)
        elif not rows:
            ctk.CTkLabel(camp_grid, text="Chưa có chiến dịch tự động nào. Vào Công việc › ＋ Thêm chiến dịch tự động.",
                         font=F(13), text_color=MUTED).grid(row=1, column=0, columnspan=len(COLS), sticky="w", pady=8)
        tot = {k: 0 for k in ("total", "pushed", "skipped", "review", "working", "err", "scored", "s3", "s2", "s1",
                              "s0")}
        for n, r in enumerate(rows, start=1):
            s = r["s"]
            for k in ("total", "pushed", "skipped", "review", "working", "err", "scored"):
                tot[k] += s[k]
            for k in ("s3", "s2", "s1", "s0"):
                tot[k] += r[k]
            cells = []
            nm = ctk.CTkFrame(camp_grid, fg_color="transparent")
            ctk.CTkLabel(nm, text=r["name"], font=F(13, "bold"), anchor="w").pack(fill="x")
            ctk.CTkLabel(nm, text=f"📄 {sheet_name(r['c'].get('sheet_id'))} · {r['c'].get('tab') or 'Leads'}",
                         font=F(11), text_color=MUTED, anchor="w").pack(fill="x")
            cells.append(nm)
            fg, bgc = PILL.get(r["tag"], PILL[""])
            cells.append(ctk.CTkLabel(camp_grid, text=" " + r["status"] + " ", font=F(11, "bold"), text_color=fg,
                                      fg_color=bgc, corner_radius=10, anchor="w"))
            cells.append(num(r["total"]))
            bx = ctk.CTkFrame(camp_grid, fg_color="transparent")
            stack_bar(bx, s).pack(anchor="w", pady=(4, 0))
            cap = [f"{s['pushed']} đẩy"] + [f"{s[k]} {t}" for k, t in (("skipped", "bỏ"), ("review", "chờ nghe"),
                                                                       ("working", "đang làm"), ("err", "lỗi")) if s[k]]
            ctk.CTkLabel(bx, text=" · ".join(cap) if s["total"] else "chưa có cuộc", font=F(11), text_color=MUTED,
                         anchor="w").pack(fill="x")
            cells.append(bx)
            cells.append(num(r["review"], "#B45309" if r["review"] else None))
            cells.append(num(r["err"], "#DC2626" if r["err"] else None))
            cells.append(num(r["s3"], "#DC2626" if r["s3"] else None))
            cells += [num(r["s2"]), num(r["s1"]), num(r["s0"])]
            cells.append(num("—" if r["pot"] is None else f"{round(r['pot'] * 100)}%"))
            cells.append(ctk.CTkLabel(camp_grid, text=fmt_time(r["last"]) or "—", font=F(12), anchor="w"))
            for i, w in enumerate(cells):
                w.grid(row=n, column=i, sticky="w" if i == 1 else "ew", padx=8, pady=6)
                for ww in [w] + list(w.winfo_children()):
                    ww.bind("<Button-1>", lambda _e, cid=r["cid"]: open_detail(cid))
                    try:
                        ww.configure(cursor="hand2")
                    except Exception:
                        pass
            ctk.CTkFrame(camp_grid, height=1, fg_color=("#EEF2F6", "#334155")).grid(
                row=n, column=0, columnspan=len(COLS), sticky="sew")
        if len(rows) > 1:
            n = len(rows) + 1
            tcells = [ctk.CTkLabel(camp_grid, text=f"Tổng {len(rows)} chiến dịch", font=F(13, "bold"), anchor="w"),
                      ctk.CTkLabel(camp_grid, text=""), num(tot["total"], bold=True)]
            bx = ctk.CTkFrame(camp_grid, fg_color="transparent")
            stack_bar(bx, tot).pack(anchor="w")
            tcells.append(bx)
            tcells += [num(tot["review"], bold=True), num(tot["err"], bold=True), num(tot["s3"], bold=True),
                       num(tot["s2"], bold=True), num(tot["s1"], bold=True), num(tot["s0"], bold=True),
                       num(f"{round((tot['s2'] + tot['s3']) * 100 / tot['scored'])}%" if tot["scored"] else "—",
                           bold=True)]
            for i, w in enumerate(tcells):
                w.grid(row=n, column=i, sticky="ew", padx=8, pady=(8, 4))
        # ô số tổng
        all_rows = in_period(rows_of(None), period.get())
        live = [r for r in all_rows if r["campaign_id"] in hub["camps"]]
        st_ = camp_stats(live)
        today = time.strftime("%Y-%m-%d")
        n_today = sum(1 for r in live if str((r.get("data") or {}).get("called_at") or "")[:10] == today)
        rv = [r for r in live if r["status"] == T.S_REVIEW]
        oldest = min((str(r.get("updated_at") or "") for r in rv), default="")
        pot = st_["by_score"].get(2, 0) + st_["by_score"].get(3, 0)
        errs = [r["status"] for r in live if r["status"] in ERR_STATES]
        vals = [("Cuộc kéo về", st_["total"], None, f"+{n_today} hôm nay"),
                ("Đã đẩy lên Sheet", st_["pushed"], "#16A34A",
                 f"{round(st_['pushed'] * 100 / st_['total']) if st_['total'] else 0}% số cuộc · "
                 f"{st_['skipped']} cuộc bỏ theo quy tắc"),
                ("Chờ sếp nghe", st_["review"], "#D97706",
                 f"cũ nhất {fmt_time(oldest)}" if oldest else "không có cuộc nào"),
                ("Khách tiềm năng (2–3 điểm)", pot, "#DC2626",
                 f"{round(pot * 100 / st_['scored']) if st_['scored'] else 0}% số cuộc đã chấm · "
                 f"3 điểm: {st_['by_score'].get(3, 0)}"),
                ("Lỗi cần xem", len(errs), None,
                 " · ".join(f"{errs.count(x)} {x.lower()}" for x in ERR_STATES if errs.count(x)) or "không có lỗi")]
        for (l1, l2, l3), (a_, b_, c_, d_) in zip(kpis, vals):
            l1.configure(text=a_)
            l2.configure(text=str(b_), text_color=c_ or ("#0F172A", "#E2E8F0"))
            l3.configure(text=d_)
        # bảng file CRM
        crm_tree.delete(*crm_tree.get_children())
        for sid, f in sorted((hub["crm"].get("files") or {}).items(), key=lambda kv: kv[1].get("name", "")):
            stt = f.get("stats") or {}
            by = stt.get("by_score") or {}
            crm_tree.insert("", "end", iid=sid, values=(
                f.get("name") or sid, fmt_n(stt.get("total")) if stt else "chưa đọc",
                *(fmt_n(by.get(k, 0)) if stt else "" for k in ("3", "2", "1", "0")),
                fmt_n(by.get("(trống)", 0)) if stt else "", fmt_time(f.get("stats_at")) if stt else ""))
        crm_tree.configure(height=max(2, min(8, len(crm_tree.get_children()))))
        file_tree.delete(*file_tree.get_children())
        for it in st_main.get("queue") or []:
            d, t = file_prog(it)
            stt = it.get("status", "Chờ")
            file_tree.insert("", "end", iid=it["path"], values=(os.path.basename(it["path"]), f"{d}/{t}" if t else "—",
                                                                stt.split(" (")[0].rstrip(". ") or "Chờ"))
        file_tree.configure(height=max(2, min(8, len(file_tree.get_children()))))

    def num(v, color=None, bold=False):
        return ctk.CTkLabel(camp_grid, text=fmt_n(v) if isinstance(v, int) else str(v),
                            font=F(13, "bold") if (bold or color) else F(13), text_color=color, anchor="e")

    def read_all_sheets():
        files = dict(hub["crm"].get("files") or {})
        if not files:
            return
        o_upd.configure(text=f"Đang đọc {len(files)} Sheet...")

        def work():
            store = G.auto_store()
            res = {}
            for sid, f in files.items():
                if f.get("missing"):
                    continue
                try:
                    res[sid] = store.crm_stats(sid, f.get("tab") or "Leads")
                except Exception:
                    pass

            def fn(v):
                for sid, stt in res.items():
                    if sid in v["files"]:
                        v["files"][sid] = dict(v["files"][sid], stats=stt, stats_at=T.now_iso())
                return v
            return T.update_crm_files(store, fn)
        bg(work, lambda v: (hub.update(crm=norm_crm(v)), redraw()),
           lambda e: mb.showwarning("Đọc Sheet", f"Chưa đọc được Sheet: {e}"))

    def open_sheet(sid):
        if sid:
            open_url(f"https://docs.google.com/spreadsheets/d/{sid}/edit")

    def read_sheet_stats(c):
        sid, tab = c.get("sheet_id"), c.get("tab") or "Leads"
        if not sid:
            return

        def work():
            store = G.auto_store()
            stt = store.crm_stats(sid, tab)

            def fn(v):
                f = dict(v["files"].get(sid) or {"name": sid, "tab": tab, "source": "tay"})
                f.update(stats=stt, stats_at=T.now_iso())
                v["files"][sid] = f
                return v
            return T.update_crm_files(store, fn)
        bg(work, lambda v: (hub.update(crm=v), redraw()),
           lambda e: mb.showwarning("Đọc Sheet", f"Chưa đọc được Sheet: {e}"))

    # ================================================= Trang CÔNG VIỆC
    pg_j = pages["jobs"]
    hj = ctk.CTkFrame(pg_j, fg_color="transparent")
    hj.pack(fill="x", padx=28, pady=(24, 6))
    tbox = ctk.CTkFrame(hj, fg_color="transparent")
    tbox.pack(side="left", fill="x", expand=True)
    ctk.CTkLabel(tbox, text="Công việc", font=F(24, "bold"), anchor="w").pack(fill="x")
    ctk.CTkLabel(tbox, text="Mọi job ở một chỗ: job tự động theo chiến dịch UCall và job import file Excel. "
                 "Bấm một job để xem các công đoạn; bấm đúp để mở chi tiết.", font=F(13), text_color=MUTED,
                 anchor="w", justify="left", wraplength=480).pack(fill="x")
    ctk.CTkButton(hj, text="＋ Thêm chiến dịch tự động", height=36, font=F(13, "bold"), fg_color="#7C3AED",
                  hover_color="#6D28D9", command=lambda: auto["edit_campaign"](None) if "edit_campaign" in auto
                  else None).pack(side="right")
    ctk.CTkButton(hj, text="＋ Thêm file Excel", height=36, font=F(13, "bold"), fg_color=ACCENT, hover_color=ACCENT2,
                  command=lambda: (show("run"), gui_fn["add_files"]()) if "add_files" in gui_fn else None
                  ).pack(side="right", padx=8)
    j_filter = tk.StringVar(value="Tất cả")
    j_seg = ctk.CTkSegmentedButton(pg_j, values=["Tất cả", "Đang chạy", "Tự động", "Import file", "Xong"],
                                   variable=j_filter, font=F(12), command=lambda _v: draw_jobs())
    j_bar = ctk.CTkFrame(pg_j, fg_color="transparent")
    j_bar.pack(fill="x", padx=28, pady=(4, 8))
    j_seg.pack(in_=j_bar, side="left")
    j_seg.lift(j_bar)
    j_sel = ctk.CTkFrame(j_bar, fg_color=("#FEF2F2", "#450A0A"), corner_radius=8)
    j_sel_lbl = ctk.CTkLabel(j_sel, text="", font=F(12, "bold"), text_color=("#B91C1C", "#FCA5A5"))
    j_sel_lbl.pack(side="left", padx=(10, 6), pady=4)
    ctk.CTkButton(j_sel, text="🗑 Xoá job", width=90, height=28, font=F(12, "bold"), fg_color="#DC2626",
                  hover_color="#B91C1C", command=lambda: delete_jobs(list(jtree.selection()))).pack(side="left",
                                                                                                   padx=(0, 6), pady=4)
    ctk.CTkLabel(j_bar, text="Giữ Ctrl/Shift để chọn nhiều job", font=F(11), text_color=MUTED).pack(side="right")
    jc = card(pg_j)
    jc.pack(fill="both", expand=True, padx=28, pady=(0, 8))
    jbox = tk.Frame(jc, bd=0, highlightthickness=0)
    jbox.pack(fill="both", expand=True, padx=12, pady=12)
    jtree = ttk.Treeview(jbox, columns=("type", "name", "machine", "stage", "prog", "status", "upd"), show="headings",
                         style="G.Treeview", selectmode="extended", height=8)
    for col, txt, w in (("type", "Loại", 90), ("name", "Tên job", 200), ("machine", "Máy đang làm", 150),
                        ("stage", "Công đoạn", 150), ("prog", "Tiến độ", 150), ("status", "Trạng thái", 95),
                        ("upd", "Cập nhật", 55)):
        jtree.heading(col, text=txt, anchor="w")
        jtree.column(col, width=w, minwidth=50, anchor="w", stretch=(col == "stage"))
    jtree.tag_configure("run", foreground="#2563EB")
    jtree.tag_configure("ok", foreground="#16A34A")
    jtree.tag_configure("pause", foreground="#B91C1C")
    jsb = ctk.CTkScrollbar(jbox, command=jtree.yview)
    jtree.configure(yscrollcommand=jsb.set)
    jtree.pack(side="left", fill="both", expand=True)
    jsb.pack(side="right", fill="y")
    jdet = card(pg_j)
    jdet.pack(fill="x", padx=28, pady=(0, 18))
    jobs_index = {}

    def bar_text(v, t):
        p = v / t if t else 0
        n = int(round(p * 8))
        return f"{'█' * n}{'░' * (8 - n)} {int(p * 100)}%"

    def other_working(rows):
        """Máy nào đang nghe/chấm cuộc nào (dựa vào khoá trên n8n)."""
        out = {}
        for r in rows:
            if r.get("lock_by") and r["status"] in (T.S_HEARING, T.S_SCORING):
                out.setdefault(r["lock_by"], (r["status"], (r.get("data") or {}).get("phone", "")))
        return out

    def job_rows():
        out = []
        for cid, c in hub["camps"].items():
            rows = rows_of(cid)
            s = camp_stats(rows)
            work = other_working(rows)
            mach = ", ".join(work) or "—"
            status, tag, stage = camp_status(s, c, work)
            out.append(("auto:" + cid, "Tự động", c.get("name") or cid, mach, stage,
                        bar_text(s["done"], s["total"]), status, tag, s, c))
        for it in st_main.get("queue") or []:
            d, t = file_prog(it)
            stt = it.get("status", "Chờ")
            if it.get("remote") and not stt.startswith("Đang"):
                stt = it["remote"]
            running = bool(st_main.get("running")) and stt.startswith("Đang chạy")
            stage = hub["stage"] if running and hub["stage"] else stt
            tag = "run" if running or stt.startswith("Đang") else "ok" if stt.startswith("Xong") else \
                "pause" if stt.startswith("Tạm") else ""
            out.append(("file:" + it["path"], "Import file", os.path.basename(it["path"]),
                        G.machine_name() if running else (it.get("machine") or "—"), stage, bar_text(d, t),
                        "Đang chạy" if running else (stt.split(" (")[0].rstrip(". ") or "Chờ"), tag, {"done": d, "total": t},
                        it))
        return out

    def draw_jobs():
        sel = jtree.selection()
        jtree.delete(*jtree.get_children())
        jobs_index.clear()
        f = j_filter.get()
        counts = {"Tất cả": 0, "Đang chạy": 0, "Tự động": 0, "Import file": 0, "Xong": 0}
        for row in job_rows():
            iid, typ, name, mach, stage, prog, status, tag, s, obj = row
            counts["Tất cả"] += 1
            counts[typ] += 1
            if tag == "run":
                counts["Đang chạy"] += 1
            if tag == "ok":
                counts["Xong"] += 1
            if f == "Đang chạy" and tag != "run" or f == "Xong" and tag != "ok" or f in ("Tự động", "Import file") \
                    and typ != f:
                continue
            jobs_index[iid] = row
            jtree.insert("", "end", iid=iid, values=(typ, name, mach, stage, prog, status,
                                                     time.strftime("%H:%M")), tags=(tag,) if tag else ())
        j_seg.configure(values=[f"{k}" for k in counts])
        for s_ in sel:
            if jtree.exists(s_):
                jtree.selection_set(s_)
        draw_job_panel()

    def draw_job_panel(_e=None):
        for w in jdet.winfo_children():
            w.destroy()
        s_ = jtree.selection()
        if len(s_) > 1:
            j_sel_lbl.configure(text=f"Đã chọn {len(s_)} job:")
            j_sel.pack(side="right", padx=(0, 10))
        else:
            j_sel.pack_forget()
        if not s_ or s_[0] not in jobs_index:
            ctk.CTkLabel(jdet, text="Chọn một job ở bảng trên để xem các công đoạn.", font=F(12),
                         text_color=MUTED).pack(anchor="w", padx=16, pady=14)
            return
        iid, typ, name, mach, stage, prog, status, tag, s, obj = jobs_index[s_[0]]
        head = ctk.CTkFrame(jdet, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 8))
        ctk.CTkLabel(head, text=name, font=F(15, "bold")).pack(side="left")
        if typ == "Tự động":
            cid = iid[5:]
            ctk.CTkLabel(head, text=f"   Tự động · Sheet {sheet_name(obj.get('sheet_id'))}", font=F(12),
                         text_color=MUTED).pack(side="left")
            ctk.CTkButton(head, text="🗑 Xoá job", width=100, height=32, font=F(12, "bold"),
                          fg_color="transparent", border_width=1, border_color="#DC2626", text_color="#DC2626",
                          hover_color=("#FEE2E2", "#450A0A"), command=lambda: delete_jobs([iid])).pack(side="right",
                                                                                                    padx=(6, 0))
            for txt, fn, col in (("📋 Chi tiết", lambda: open_detail(cid), ACCENT),
                                 ("✎ Cài đặt job", lambda: auto["edit_campaign"](cid), "#475569"),
                                 ("⟳ Robot kéo ngay", lambda: auto["robot_now"](), "#475569"),
                                 (("▶ Tiếp tục" if not obj.get("enabled", True) else "❚❚ Tạm dừng"),
                                  lambda: toggle_campaign(cid), "#F59E0B")):
                ctk.CTkButton(head, text=txt, width=120, height=32, font=F(12, "bold"), fg_color=col,
                              command=fn).pack(side="right", padx=(6, 0))
            boxes = ctk.CTkFrame(jdet, fg_color="transparent")
            boxes.pack(fill="x", padx=16, pady=(0, 14))
            t = s["total"]
            for i, (lbl, v, sub) in enumerate((("1. Lấy dữ liệu", t, robot_times()),
                                               ("2. Nghe lời khách", s["heard"], mach if mach != "—" else ""),
                                               ("3. Claude chấm", s["scored"], f"{s['review']} cuộc chờ sếp nghe"),
                                               ("4. Đẩy lên Sheet", s["pushed"], f"{s['skipped']} cuộc bỏ theo quy tắc"))):
                stage_box(boxes, lbl, v, t, STEP_COLORS[i], sub).pack(side="left", fill="x", expand=True,
                                                                      padx=(0 if i == 0 else 8, 0))
        else:
            it = obj
            ctk.CTkLabel(head, text=f"   Import file · {it.get('script') or 'không kịch bản'}", font=F(12),
                         text_color=MUTED).pack(side="left")
            ctk.CTkButton(head, text="🗑 Xoá job", width=100, height=32, font=F(12, "bold"),
                          fg_color="transparent", border_width=1, border_color="#DC2626", text_color="#DC2626",
                          hover_color=("#FEE2E2", "#450A0A"), command=lambda: delete_jobs([iid])).pack(side="right",
                                                                                                    padx=(6, 0))
            ctk.CTkButton(head, text="📋 Mở job (kết quả, nghe, sửa)", width=210, height=32, font=F(12, "bold"),
                          command=lambda: open_file_job(it["path"])).pack(side="right")
            boxes = ctk.CTkFrame(jdet, fg_color="transparent")
            boxes.pack(fill="x", padx=16, pady=(0, 14))
            d, t = s["done"], s["total"]
            for i, (lbl, v, tt, sub) in enumerate((("1. Đọc file", t, t, os.path.basename(it["path"])),
                                                   ("2. Nghe lời khách", d, t, stage if tag == "run" else ""),
                                                   ("3. Claude chấm / ghi file", d, t, status))):
                stage_box(boxes, lbl, v, tt, STEP_COLORS[i], sub).pack(side="left", fill="x", expand=True,
                                                                       padx=(0 if i == 0 else 8, 0))

    def stage_box(parent, label, v, t, color, sub="", on_click=None, active=False):
        b = ctk.CTkFrame(parent, fg_color=("#EFF6FF", "#1E3A8A") if active else ("#F8FAFC", "#0F172A"),
                         corner_radius=10, border_width=2 if active else 1,
                         border_color="#93C5FD" if active else ("#E2E8F0", "#334155"))
        ctk.CTkLabel(b, text=label, font=F(12, "bold"), text_color=color, anchor="w").pack(fill="x", padx=12,
                                                                                          pady=(8, 0))
        ctk.CTkLabel(b, text=f"{v}/{t}", font=F(18, "bold"), anchor="w").pack(fill="x", padx=12)
        pb = ctk.CTkProgressBar(b, height=8, progress_color=color)
        pb.pack(fill="x", padx=12, pady=(2, 4))
        pb.set(v / t if t else 0)
        ctk.CTkLabel(b, text=sub, font=F(11), text_color=MUTED, anchor="w", wraplength=260,
                     justify="left").pack(fill="x", padx=12, pady=(0, 8))
        if on_click:
            for w in [b] + list(b.winfo_children()):
                w.bind("<Button-1>", lambda _e: on_click())
                try:
                    w.configure(cursor="hand2")
                except Exception:
                    pass
        return b

    jtree.bind("<<TreeviewSelect>>", draw_job_panel)

    def on_job_double(_e=None):
        s_ = jtree.selection()
        if not s_:
            return
        if s_[0].startswith("auto:"):
            open_detail(s_[0][5:])
        else:
            open_file_job(s_[0][5:])
    jtree.bind("<Double-1>", on_job_double)
    jtree.bind("<Delete>", lambda _e: delete_jobs(list(jtree.selection())))

    def open_file_job(path):
        show("run")
        if "select_job" in gui_fn:
            gui_fn["select_job"](path)

    def delete_jobs(iids):
        iids = [i for i in iids if i in jobs_index]
        if not iids:
            return
        autos = [i[5:] for i in iids if i.startswith("auto:")]
        files = [i[5:] for i in iids if i.startswith("file:")]
        names = [jobs_index[i][2] for i in iids]
        n_calls = sum(len(rows_of(c)) for c in autos)
        n_unpushed = sum(1 for c in autos for r in rows_of(c) if r["status"] != T.S_DONE)
        win = ctk.CTkToplevel(root)
        win.title("Xoá job")
        win.transient(root)
        win.resizable(False, False)
        title_ = f'🗑 Xoá job "{names[0]}"?' if len(names) == 1 else f"🗑 Xoá {len(names)} job?"
        ctk.CTkLabel(win, text=title_, font=F(17, "bold"), anchor="w", wraplength=480, justify="left").pack(
            fill="x", padx=22, pady=(18, 4))
        if len(names) > 1:
            ctk.CTkLabel(win, text=" · ".join(names), font=F(12), text_color=MUTED, anchor="w", wraplength=480,
                         justify="left").pack(fill="x", padx=22)
        mode = tk.StringVar(value="keep")
        if autos:
            ctk.CTkLabel(win, text="Robot thôi kéo cuộc mới của chiến dịch này trên cả 2 máy. Dòng đã đẩy lên Google "
                                   "Sheet giữ nguyên, không bị xoá.", font=F(12), text_color=MUTED, anchor="w",
                         wraplength=480, justify="left").pack(fill="x", padx=22, pady=(4, 6))
            ctk.CTkRadioButton(win, text=f"Chỉ xoá job, giữ dữ liệu cuộc {T.DELETED_KEEP_DAYS} ngày (tự dọn sau đó)",
                               variable=mode, value="keep", font=F(13)).pack(anchor="w", padx=22, pady=4)
            ctk.CTkRadioButton(win, text=f"Xoá job và {n_calls} cuộc trên n8n ({n_unpushed} cuộc chưa đẩy). "
                                         "Không lấy lại được.", variable=mode, value="purge", font=F(13),
                               fg_color="#DC2626").pack(anchor="w", padx=22, pady=4)
        if files:
            ctk.CTkLabel(win, text="Job file Excel: bỏ khỏi danh sách (cả máy kia). File Excel gốc và file "
                                   "_text.xlsx trên máy giữ nguyên.", font=F(12), text_color=MUTED, anchor="w",
                         wraplength=480, justify="left").pack(fill="x", padx=22, pady=(8, 0))
        msg = ctk.CTkLabel(win, text="", font=F(12), text_color="#DC2626")
        msg.pack(fill="x", padx=22)
        bb = ctk.CTkFrame(win, fg_color="transparent")
        bb.pack(fill="x", padx=22, pady=(10, 18))

        def go():
            purge = mode.get() == "purge"
            for p_ in files:
                if "remove_job" in gui_fn:
                    gui_fn["remove_job"](p_, True)
            if not autos:
                win.destroy()
                redraw()
                return
            del_btn.configure(state="disabled", text="Đang xoá...")
            store = G.auto_store()

            def work():
                return sum(T.delete_campaign(store, c, purge) for c in autos)

            def ok(n):
                win.destroy()
                flash_jobs(f"✓ Đã xoá {len(names)} job" + (f", {n} cuộc trên n8n." if purge else
                                                           f". Dữ liệu cuộc giữ {T.DELETED_KEEP_DAYS} ngày."))
                refresh(force=True)
                if auto.get("refresh"):
                    auto["refresh"]()

            def fail(e):
                del_btn.configure(state="normal", text="Xoá")
                msg.configure(text=f"Chưa xoá được: {e}")
            bg(work, ok, fail)
        del_btn = ctk.CTkButton(bb, text="Xoá", width=90, height=34, font=F(13, "bold"), fg_color="#DC2626",
                                hover_color="#B91C1C", command=go)
        del_btn.pack(side="right")
        ctk.CTkButton(bb, text="Huỷ", width=80, height=34, font=F(13), fg_color="transparent", border_width=1,
                      text_color=("#334155", "#E2E8F0"), command=win.destroy).pack(side="right", padx=8)
        win.bind("<Escape>", lambda _e: win.destroy())

        def place_():
            win.update_idletasks()
            x = root.winfo_rootx() + (root.winfo_width() - win.winfo_width()) // 2
            y = root.winfo_rooty() + (root.winfo_height() - win.winfo_height()) // 3
            win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
            win.lift()
            win.focus_force()
            win.grab_set()
        win.after(80, place_)

    def flash_jobs(text):
        lb = ctk.CTkLabel(pg_j, text=text, font=F(12, "bold"), text_color="#16A34A", fg_color=("#F0FDF4", "#052E16"),
                          corner_radius=8)
        lb.place(relx=0.5, rely=0.97, anchor="s")
        root.after(5000, lb.destroy)

    def toggle_campaign(cid):
        c = dict(hub["camps"].get(cid) or {})
        if not c:
            return
        c["enabled"] = not c.get("enabled", True)
        c.pop("_rules", None)

        def work():
            store = G.auto_store()
            for _ in range(4):
                v, ver = store.kv().get("campaigns") or ({}, 0)
                v = dict(v or {})
                v[cid] = dict(v.get(cid) or {}, enabled=c["enabled"])
                won, _ = store.kv_put("campaigns", v, ver)
                if won:
                    return v
            raise RuntimeError("máy kia đang sửa cùng lúc, thử lại")
        bg(work, lambda v: (hub.update(camps=v), redraw(), auto.get("refresh") and auto["refresh"]()),
           lambda e: mb.showwarning("Chiến dịch", str(e)))

    # ================================================= Trang CHI TIẾT JOB (tự động) / NGHE LẠI (tự động)
    pg_d = pages["detail"]
    d_head = ctk.CTkFrame(pg_d, fg_color="transparent")
    d_head.pack(fill="x", padx=28, pady=(18, 6))
    d_left = ctk.CTkFrame(d_head, fg_color="transparent")
    d_left.pack(side="left", fill="x", expand=True)
    d_crumb = ctk.CTkLabel(d_left, text="Công việc ›", font=F(11), text_color=MUTED, anchor="w", cursor="hand2")
    d_crumb.pack(fill="x")
    d_crumb.bind("<Button-1>", lambda _e: show("jobs"))
    d_title = ctk.CTkLabel(d_left, text="", font=F(22, "bold"), anchor="w")
    d_title.pack(fill="x")
    d_sub = ctk.CTkLabel(d_left, text="", font=F(12), text_color=MUTED, anchor="w", justify="left", wraplength=860)
    d_sub.pack(fill="x")
    d_btns = ctk.CTkFrame(pg_d, fg_color="transparent")
    d_btns.pack(fill="x", padx=28, pady=(0, 8))
    d_seg_var = tk.StringVar(value="Cuộc tự động")
    d_seg = ctk.CTkSegmentedButton(pg_d, values=["Cuộc tự động", "File Excel"], variable=d_seg_var, font=F(12),
                                   command=lambda v: (show("review"), d_seg_var.set("Cuộc tự động"))
                                   if v == "File Excel" else None)
    d_stages = ctk.CTkFrame(pg_d, fg_color="transparent")
    d_stages.pack(fill="x", padx=28, pady=(0, 8))
    d_body = ctk.CTkFrame(pg_d, fg_color="transparent")
    d_body.pack(fill="both", expand=True, padx=28, pady=(0, 16))
    d_body.grid_columnconfigure(0, weight=1)
    d_body.grid_rowconfigure(0, weight=1)
    d_list = card(d_body)
    d_list.grid(row=0, column=0, sticky="nsew")
    d_panel = card(d_body, width=360)
    d_panel.grid(row=0, column=1, sticky="ns", padx=(10, 0))
    d_panel.grid_propagate(False)
    chips = ctk.CTkFrame(d_list, fg_color="transparent")
    chips.pack(fill="x", padx=12, pady=(10, 4))
    FILTERS = ["Tất cả", "Chờ sếp nghe", "Lỗi", "Điểm 3", "Điểm 2", "Điểm 1", "Bỏ", "Chưa đẩy", "Đang làm"]
    f_var = tk.StringVar(value="Tất cả")
    f_seg = ctk.CTkSegmentedButton(chips, values=FILTERS, variable=f_var, font=F(11),
                                   command=lambda _v: draw_detail())
    f_seg.pack(side="left")
    s_ent = ctk.CTkEntry(d_list, height=30, placeholder_text="🔍 Tìm SĐT, tên, câu nói, lý do...")
    s_ent.pack(fill="x", padx=12, pady=(2, 2))
    s_ent.bind("<KeyRelease>", lambda _e: root.after(300, draw_detail_list))
    selbar = ctk.CTkFrame(d_list, fg_color=("#F5F3FF", "#2E1065"), corner_radius=8)
    sb1 = ctk.CTkFrame(selbar, fg_color="transparent")
    sb1.pack(fill="x")
    sb2 = ctk.CTkFrame(selbar, fg_color="transparent")
    sb2.pack(fill="x")
    sel_lbl = ctk.CTkLabel(sb1, text="", font=F(12, "bold"), text_color=("#5B21B6", "#DDD6FE"))
    sel_lbl.pack(side="left", padx=10, pady=4)
    ctk.CTkLabel(sb1, text="đặt điểm luôn, không cần nghe:", font=F(12), text_color=("#5B21B6", "#DDD6FE")).pack(
        side="left")
    for sc_, col in ((0, "#94A3B8"), (1, "#F59E0B"), (2, "#3B82F6"), (3, "#DC2626")):
        ctk.CTkButton(sb1, text=f"{sc_} điểm" + (" (bỏ)" if sc_ == 0 else ""), height=28, width=70,
                      font=F(11, "bold"), fg_color=col,
                      command=lambda a=f"score{sc_}": do_action(a, selected_rows())).pack(side="left", padx=3, pady=4)
    ctk.CTkLabel(sb2, text="hoặc:", font=F(12), text_color=("#5B21B6", "#DDD6FE")).pack(side="left", padx=(10, 4))
    for act, col in (("rescore", "#7C3AED"), ("review", "#F59E0B"), ("repush", "#16A34A"), ("retry", "#475569"),
                     ("rehear", "#475569")):
        ctk.CTkButton(sb2, text=T.ACTIONS[act], height=28, width=10, font=F(11, "bold"), fg_color=col,
                      command=lambda a=act: do_action(a, selected_rows())).pack(side="left", padx=3, pady=(0, 4))
    dbox = tk.Frame(d_list, bd=0, highlightthickness=0)
    dbox.pack(fill="both", expand=True, padx=12, pady=(4, 12))
    STEP_COLS = tuple(f"st{i}" for i in range(MAX_STEP_COLS))
    dtree = ttk.Treeview(dbox, columns=("cust", "time", "dur", "score", "status", "reason") + STEP_COLS,
                         show="headings", style="G.Treeview", selectmode="extended")
    for col, txt, w in (("cust", "Khách", 190), ("time", "Giờ gọi", 105), ("dur", "Giây", 55),
                        ("score", "Điểm", 60), ("status", "Trạng thái", 165), ("reason", "Đánh giá (Claude)", 230)) + \
            tuple((c, f"Bước {i + 1}", 170) for i, c in enumerate(STEP_COLS)):
        dtree.heading(col, text=txt, anchor="w")
        dtree.column(col, width=w, minwidth=40, anchor="w", stretch=False)
    d_steps = {"names": None}

    def set_step_cols(names):
        names = list(names)[:MAX_STEP_COLS]
        if names == d_steps["names"]:
            return
        d_steps["names"] = names
        for i, c in enumerate(STEP_COLS):
            set_heading(dtree, c, names[i] if i < len(names) else f"Bước {i + 1}")
        dtree.configure(displaycolumns=("cust", "time", "dur", "score", "status", "reason") + STEP_COLS[:len(names)])
    set_step_cols([])
    for tg, col in (("s3", "#DC2626"), ("review", "#B45309"), ("err", "#B91C1C"), ("skip", "#94A3B8"),
                    ("ok", "#15803D"), ("work", "#2563EB")):
        dtree.tag_configure(tg, foreground=col)
    dsb = ctk.CTkScrollbar(dbox, command=dtree.yview)
    dxsb = ctk.CTkScrollbar(dbox, command=dtree.xview, orientation="horizontal")
    dtree.configure(yscrollcommand=dsb.set, xscrollcommand=dxsb.set)
    dxsb.pack(side="bottom", fill="x")
    dtree.pack(side="left", fill="both", expand=True)
    dsb.pack(side="right", fill="y")
    d_rows = {}

    def open_detail(cid, mode="camp", filt="Tất cả"):
        view.update(camp=cid, mode=mode, focus=None)
        f_var.set(filt)
        gui_fn["detail_is_review"] = mode == "review"
        show("detail")
        draw_detail()

    def open_review_auto():
        open_detail(None, mode="review", filt="Chờ sếp nghe")

    def match(r, f, s):
        d = r.get("data") or {}
        fl = call_flags(r)
        sc = d.get("score")
        if f == "Chờ sếp nghe" and not fl["review"] or f == "Lỗi" and not fl["err"] or \
                f.startswith("Điểm") and sc != int(f[-1]) or f == "Bỏ" and not fl["skipped"] or \
                f == "Chưa đẩy" and r["status"] == T.S_DONE or \
                f == "Đang làm" and r["status"] not in (T.S_NEW, T.S_HEARING, T.S_HEARD, T.S_SCORING, T.S_PUSH):
            return False
        if s:
            hay = " ".join([d.get("phone", ""), d.get("name", ""), answers_line(d), d.get("reason", "")]).lower()
            if s.lower() not in hay:
                return False
        return True

    d_keys = {"head": None, "stages": None}

    def draw_detail():
        cid = view["camp"]
        c = hub["camps"].get(cid) or {}
        hkey = (view["mode"], cid, c.get("enabled", True), c.get("name"), c.get("sheet_id"), c.get("tab"),
                robot_times(), sheet_name(c.get("sheet_id")))
        if hkey != d_keys["head"]:
            d_keys["head"] = hkey
            draw_detail_head(cid, c)
        rows = rows_of(cid) if view["mode"] == "camp" else rows_of(None)
        s = camp_stats(rows)
        skey = (view["mode"], cid, tuple(sorted(s.items())), robot_times(), f_var.get())
        if skey != d_keys["stages"]:
            d_keys["stages"] = skey
            draw_detail_stages(rows, s)
        draw_detail_list()

    def draw_detail_head(cid, c):
        for w in d_btns.winfo_children():
            w.destroy()
        if view["mode"] == "review":
            d_crumb.configure(text="Nghe lại ›")
            d_title.configure(text="Nghe lại")
            d_sub.configure(text="Cuộc tự động đang chờ sếp nghe (mọi chiến dịch). Sửa câu rồi bấm Lưu, phần mềm tự "
                                 "chấm lại và đẩy lên Sheet.")
            d_btns.pack_forget()
            d_seg.pack(anchor="w", padx=28, pady=(0, 6), before=d_stages)
        else:
            d_seg.pack_forget()
            d_btns.pack(fill="x", padx=28, pady=(0, 8), before=d_stages)
            d_crumb.configure(text="Công việc › " + (c.get("name") or ""))
            d_title.configure(text=(c.get("name") or cid or "") + ("   (tạm dừng)" if not c.get("enabled", True) else ""))
            d_sub.configure(text=f"Tự động · Sheet {sheet_name(c.get('sheet_id'))} · tab {c.get('tab') or 'Leads'} · "
                                 f"{robot_times()}")
            for txt, fn, col in ((("▶ Tiếp tục" if not c.get("enabled", True) else "❚❚ Tạm dừng"),
                                  lambda: toggle_campaign(cid), "#F59E0B"),
                                 ("⟳ Robot kéo ngay", lambda: auto["robot_now"](), "#475569"),
                                 ("🤖 Claude chấm lại…", lambda: bulk_action("rescore"), "#7C3AED"),
                                 ("⬆ Đẩy lại lên Sheet…", lambda: bulk_action("repush"), "#16A34A"),
                                 ("✎ Cài đặt job", lambda: auto["edit_campaign"](cid), "#475569"),
                                 ("↗ Mở Sheet", lambda: open_sheet(c.get("sheet_id")), "#475569"),
                                 ("📜 Nhật ký", lambda: show("auto"), "#475569")):
                ctk.CTkButton(d_btns, text=txt, height=32, width=10, font=F(12, "bold"), fg_color=col,
                              command=fn).pack(side="left", padx=3)

    def draw_detail_stages(rows, s):
        for w in d_stages.winfo_children():
            w.destroy()
        t = s["total"]
        for i, (lbl, v, sub, filt) in enumerate((("1. Lấy dữ liệu", t, robot_times(), "Tất cả"),
                                                 ("2. Nghe", s["heard"], "", "Đang làm"),
                                                 ("3. Claude chấm", s["scored"], f"{s['review']} chờ sếp nghe",
                                                  "Chờ sếp nghe"),
                                                 ("4. Đẩy Sheet", s["pushed"], f"{s['skipped']} bỏ · {s['err']} lỗi",
                                                  "Chưa đẩy"))):
            stage_box(d_stages, lbl, v, t, STEP_COLORS[i], sub,
                      on_click=lambda f=filt: (f_var.set(f), draw_detail()),
                      active=f_var.get() == filt).pack(side="left", fill="x", expand=True, padx=(0 if i == 0 else 8, 0))

    def draw_detail_list():
        cid = view["camp"]
        rows = rows_of(cid) if view["mode"] == "camp" else rows_of(None)
        f, s = f_var.get(), s_ent.get().strip()
        d_rows.clear()
        counts = {k: 0 for k in FILTERS}
        names = step_names(rows)[:MAX_STEP_COLS]
        set_step_cols(names)
        items = []
        for r in sorted(rows, key=lambda r: (r.get("data") or {}).get("called_at", ""), reverse=True):
            for k in FILTERS:
                if match(r, k, ""):
                    counts[k] += 1
            if not match(r, f, s):
                continue
            d = r.get("data") or {}
            fl = call_flags(r)
            sc = d.get("score")
            tag = ("err" if fl["err"] else "review" if fl["review"] else "skip" if fl["skipped"] else
                   "s3" if sc == 3 else "ok" if fl["pushed"] else "work")
            camp_name = "" if view["mode"] == "camp" else f" · {(hub['camps_all'].get(r['campaign_id']) or {}).get('name', '')}"
            vals = ((f"{d.get('phone', '')}  {d.get('name', '')}{camp_name}", fmt_time(d.get('called_at')),
                     fmt_dur(d.get('duration')), "—" if sc is None else sc, status_label(r),
                     d.get("reason", "") or d.get("error", "")) +
                    tuple(step_texts(d, names)) + ("",) * (MAX_STEP_COLS - len(names)))
            items.append((r["call_id"], vals, (tag,)))
            d_rows[r["call_id"]] = r
        sync_tree(dtree, items)
        upd_selbar()
        if view["focus"] and view["focus"] in d_rows:
            r_ = d_rows[view["focus"]]
            same = panel_st["cid"] == r_["call_id"]
            if not same or (not panel_st["dirty"] and panel_st["version"] != r_.get("version")):
                draw_panel(r_)
        else:
            view["focus"] = None
            if panel_st["cid"] is not None or not panel_st.get("empty"):
                draw_panel(None)
        sel_lbl.configure(text=sel_lbl.cget("text"))
        chips_counts = "  ".join(f"{k}: {v}" for k, v in counts.items() if v and k != "Tất cả")
        d_sub_txt = d_sub.cget("text").split("   ║")[0]
        d_sub.configure(text=f"{d_sub_txt}   ║ {len(d_rows)}/{counts['Tất cả']} cuộc · {chips_counts}")

    def selected_rows():
        return [d_rows[k] for k in dtree.selection() if k in d_rows]

    def upd_selbar(_e=None):
        n = len(dtree.selection())
        if n > 1:
            sel_lbl.configure(text=f"Đã chọn {n} cuộc:")
            selbar.pack(fill="x", padx=12, pady=(0, 4), before=dbox)
        else:
            selbar.pack_forget()

    def on_dselect(_e=None):
        upd_selbar()
        s_ = dtree.selection()
        if len(s_) == 1 and s_[0] in d_rows:
            view["focus"] = s_[0]
            if s_[0] != panel_st["cid"]:
                draw_panel(d_rows[s_[0]])
    dtree.bind("<<TreeviewSelect>>", on_dselect)
    dtree.bind("<Control-a>", lambda _e: (dtree.selection_set(dtree.get_children()), "break")[1])
    dtree.bind("<Control-A>", lambda _e: (dtree.selection_set(dtree.get_children()), "break")[1])

    def live(r):
        """Dòng hiện tại trong dữ liệu (khung bên phải có thể giữ bản cũ sau một lần tự làm mới)."""
        return next((x for x in hub["calls"] if x["call_id"] == r["call_id"]), r)

    FINAL = (T.S_DONE, T.S_REVIEW, T.S_ERR_DL, T.S_ERR_CL, T.S_ERR_PUSH)
    watch = {"ids": set(), "until": 0, "running": False}

    def wake_engine():
        try:
            eng = (auto.get("st") or {}).get("eng")
            if eng is not None and hasattr(eng, "wake"):
                eng.wake()
        except Exception:
            pass

    def watch_calls(rows, secs=240):
        """Theo dõi nhanh (4 giây/lần, chỉ lấy dòng vừa đổi) các cuộc sếp vừa bấm, tới khi xong hẳn."""
        wake_engine()
        for r in rows:
            r["_watch"] = time.time()
            watch["ids"].add(r["call_id"])
        watch["until"] = time.time() + secs
        if not watch["running"]:
            watch["running"] = True
            root.after(2500, watch_tick)

    def watch_tick():
        if not watch["ids"] or time.time() > watch["until"]:
            for r in hub["calls"]:
                r.pop("_watch", None)
            watch.update(ids=set(), running=False)
            draw_detail() if pg_d.winfo_ismapped() else None
            return
        since = hub.get("srv_now")

        def work():
            return G.auto_store().calls(since or "0000")

        def ok(res):
            rows, now = res
            hub["srv_now"] = now
            by = {r["call_id"]: r for r in hub["calls"]}
            for nr in rows:
                o = by.get(nr["call_id"])
                if o is None:
                    hub["calls"].append(nr)
                    continue
                if nr.get("version", 0) >= o.get("version", 0) and not o.get("_pending"):
                    w = o.get("_watch")
                    o.clear()
                    o.update(nr)
                    if w and nr["status"] not in FINAL:
                        o["_watch"] = w
                if nr["status"] in FINAL:
                    watch["ids"].discard(nr["call_id"])
            if rows and pg_d.winfo_ismapped():
                draw_detail()
            root.after(4000, watch_tick)

        def fail(_e):
            root.after(6000, watch_tick)
        bg(work, ok, fail)

    act_st = {"busy": False, "n": 0, "t": 0, "label": ""}
    act_bar = ctk.CTkLabel(d_list, text="", font=F(13, "bold"), height=34, corner_radius=8,
                           fg_color=("#DBEAFE", "#1E3A8A"), text_color=("#1E3A8A", "#DBEAFE"), anchor="w")

    def show_act(text, kind="busy", hide_after=0):
        col = {"busy": (("#DBEAFE", "#1E3A8A"), ("#1E3A8A", "#DBEAFE")),
               "ok": (("#DCFCE7", "#14532D"), ("#14532D", "#DCFCE7")),
               "err": (("#FEE2E2", "#7F1D1D"), ("#7F1D1D", "#FEE2E2"))}[kind]
        act_bar.configure(text="   " + text, fg_color=col[0], text_color=col[1])
        if not act_bar.winfo_ismapped():
            act_bar.pack(fill="x", padx=12, pady=(0, 4), before=dbox)
        act_st["hide"] = act_st.get("hide", 0) + 1
        if hide_after:
            tok = act_st["hide"]
            root.after(hide_after, lambda: act_st["hide"] == tok and act_bar.pack_forget())

    def poll_act():
        if not act_st["busy"]:
            return
        show_act(f"⏳ {act_st['label']}: {act_st['n']}/{act_st['t']} cuộc…")
        root.after(300, poll_act)

    def camp_rules_of(cid):
        return T.camp_rules(hub["camps_all"].get(cid) or {}, hub.get("rules") or {})

    def do_action(action, rows, confirm=True):
        if not rows:
            return
        if act_st["busy"]:
            show_act(f"⏳ Đang làm \"{act_st['label']}\", đợi xong rồi bấm tiếp.")
            return
        if confirm and len(rows) > 1 and not mb.askyesno(T.ACTIONS[action], f"{T.ACTIONS[action]} {len(rows)} cuộc?"):
            return
        store = G.auto_store()
        act_st.update(busy=True, n=0, t=len(rows), label=T.ACTIONS[action])
        for r_ in rows:
            r_["_pending"] = f"⏳ {T.ACTIONS[action]}…"
        draw_detail()
        poll_act()

        def prog(n, t):
            act_st["n"] = n

        def done(res):
            act_st["busy"] = False
            for r_ in rows:
                r_.pop("_pending", None)
            watch_calls([r_ for r_ in rows if r_["status"] not in FINAL])
            if action.startswith("score"):
                sc = int(action[5:])
                pushed = sc in (camp_rules_of(rows[0]["campaign_id"]).get("push_scores") or [])
                tail = (" Máy đang bật tự động sẽ đẩy lên Sheet trong ít phút." if pushed
                        else " Các cuộc này chuyển sang \"Bỏ\", không đẩy lên Sheet.")
            else:
                tail = " Máy đang bật tự động sẽ làm trong ít phút."
            msg = f"✓ {T.ACTIONS[action]}: xong {res[0]} cuộc" + (f", {res[1]} cuộc không áp được" if res[1] else "") + "." + tail
            show_act(msg, "ok" if not res[1] else "err", hide_after=12000)
            draw_detail()

        def fail(e):
            act_st["busy"] = False
            for r_ in rows:
                r_.pop("_pending", None)
            show_act(f"✗ {T.ACTIONS[action]} lỗi: {e}", "err", hide_after=15000)
            draw_detail()
        bg(lambda: T.act_on_calls(store, rows, action, rules_of=camp_rules_of, progress=prog), done, fail)

    def bulk_action(action):
        sel = selected_rows()
        filt = list(d_rows.values())
        if sel and len(sel) >= 1:
            rows, what = sel, f"{len(sel)} cuộc đang chọn"
        else:
            rows, what = filt, f"{len(filt)} cuộc đang hiện (bộ lọc \"{f_var.get()}\")"
        if action == "repush":
            rows = [r for r in rows if (r.get("data") or {}).get("score") is not None]
        if not rows:
            mb.showinfo(T.ACTIONS[action], "Không có cuộc nào phù hợp.")
            return
        if mb.askyesno(T.ACTIONS[action], f"{T.ACTIONS[action]} cho {what}?\n"
                       + ("Claude chấm lại theo hướng dẫn chấm hiện tại, giữ nguyên chữ đã nghe."
                          if action == "rescore" else "Ghi lại lên Sheet theo quy tắc hiện tại.")):
            do_action(action, rows, confirm=False)

    msg_lbl = ctk.CTkLabel(pg_d, text="", font=F(12), text_color="#16A34A", anchor="w")

    def flash(text):
        msg_lbl.configure(text=text)
        msg_lbl.place(relx=0.02, rely=0.985, anchor="sw")
        root.after(6000, msg_lbl.place_forget)

    # ---- khung phải: nghe từng bước + sửa
    def play(url):
        if not url:
            return
        threading.Thread(target=lambda: G.play_url(url), daemon=True).start()

    panel_st = {"cid": None, "version": None, "dirty": False}

    def draw_panel(r):
        for w in d_panel.winfo_children():
            w.destroy()
        panel_st.update(cid=r["call_id"] if r else None, version=r.get("version") if r else None, dirty=False,
                        empty=not r)
        if not r:
            ctk.CTkLabel(d_panel, text="Bấm một cuộc để nghe và sửa.\nGiữ Ctrl/Shift để chọn nhiều cuộc.", font=F(12),
                         text_color=MUTED, justify="left").pack(anchor="w", padx=14, pady=14)
            return
        d = r.get("data") or {}
        box = ctk.CTkScrollableFrame(d_panel, fg_color="transparent", width=330)
        box.pack(fill="both", expand=True, padx=4, pady=4)
        hd = ctk.CTkFrame(box, fg_color="transparent")
        hd.pack(fill="x", padx=6, pady=(6, 0))
        ctk.CTkLabel(hd, text=d.get("phone", ""), font=F(15, "bold")).pack(side="left")
        ctk.CTkLabel(hd, text=status_label(r), font=F(11, "bold"), text_color="#B45309").pack(side="right")
        camp = (hub["camps_all"].get(r["campaign_id"]) or {}).get("name", "")
        ctk.CTkLabel(box, text=f"{d.get('name', '')} · {fmt_time(d.get('called_at'))} · "
                     f"{int(float(d.get('duration') or 0))} giây\n{camp}", font=F(11), text_color=MUTED,
                     anchor="w", justify="left").pack(fill="x", padx=6)
        ctk.CTkButton(box, text="▶  Nghe cả cuộc", height=32, font=F(12, "bold"), fg_color="#475569",
                      command=lambda: play(d.get("full_url"))).pack(fill="x", padx=6, pady=8)
        heard, guess, fixed = d.get("heard") or {}, d.get("guess") or {}, d.get("fixed") or {}
        entries = {}
        for stp in d.get("steps") or []:
            n = stp["name"]
            fr = ctk.CTkFrame(box, corner_radius=8, border_width=1, border_color=("#E2E8F0", "#334155"))
            fr.pack(fill="x", padx=6, pady=4)
            top = ctk.CTkFrame(fr, fg_color="transparent")
            top.pack(fill="x", padx=8, pady=(6, 0))
            ctk.CTkLabel(top, text=n, font=F(12, "bold")).pack(side="left")
            ctk.CTkButton(top, text="▶ Nghe", width=70, height=26, font=F(11, "bold"),
                          command=lambda u=stp.get("url"): play(u)).pack(side="right")
            h = heard.get(n) or {}
            ctk.CTkLabel(fr, text=f"Máy nghe: {h.get('text', '—')}" + (f"  ⚠ {h['flag']}" if h.get("flag") else ""),
                         font=F(11), anchor="w", justify="left", wraplength=290).pack(fill="x", padx=8)
            if stp.get("ucall_text"):
                ctk.CTkLabel(fr, text=f"UCall nghe: {stp['ucall_text']}", font=F(11), text_color=MUTED, anchor="w",
                             justify="left", wraplength=290).pack(fill="x", padx=8)
            e = ctk.CTkEntry(fr, height=30, placeholder_text="✎ Gõ câu đúng (để trống = giữ chữ máy nghe)")
            if guess.get(n) and not fixed.get(n):
                g = guess[n]
                lab = ctk.CTkLabel(fr, text=f"Claude đoán: {g} · bấm để dùng", font=F(11), text_color="#7C3AED",
                                   anchor="w", justify="left", wraplength=290, cursor="hand2")
                lab.pack(fill="x", padx=8)
                lab.bind("<Button-1>", lambda _e, e=e, g=g: (e.delete(0, "end"), e.insert(0, g),
                                                             panel_st.update(dirty=True)))
            e.pack(fill="x", padx=8, pady=(4, 8))
            if fixed.get(n):
                e.insert(0, fixed[n])
            e.bind("<Return>", lambda _e: save())
            e.bind("<Key>", lambda _e: panel_st.update(dirty=True), add="+")
            entries[n] = (e, h.get("text", ""))
        info = []
        if d.get("score") is not None:
            info.append(f"Điểm Claude: {d['score']} · {d.get('reason', '')}")
        if d.get("hold_reason"):
            info.append(f"Giữ chờ nghe: {d['hold_reason']}")
        if d.get("skipped"):
            info.append(f"Bỏ, không đẩy: {d['skipped']}")
        if d.get("error"):
            info.append(f"Lỗi gần nhất: {d['error']} (thử {d.get('tries', 0)} lần)")
        if d.get("pushed_at"):
            info.append(f"Đã ghi Sheet lúc {fmt_time(d['pushed_at'])}")
        if info:
            ctk.CTkLabel(box, text="\n".join(info), font=F(11), anchor="w", justify="left",
                         wraplength=310).pack(fill="x", padx=6, pady=(6, 0))

        def save():
            lr = live(r)
            fixes = {}
            for n, (e, heard_text) in entries.items():
                v = e.get().strip()
                fixes[n] = v or heard_text
                if v and v != heard_text:
                    try:
                        with open(G.LEARN_FILE, "a", encoding="utf-8") as f:
                            f.write(f"{n}\t{heard_text}\t{v}\n")
                    except Exception:
                        pass
            d0 = lr.get("data") or d
            dd = dict(d0, fixed=dict(d0.get("fixed") or {}, **fixes), reviewed=True, tries=0, retry_at=0)
            for k in T._CLEAR_SCORE:
                dd.pop(k, None)
            row = {"call_id": r["call_id"], "campaign_id": r["campaign_id"], "status": T.S_HEARD, "lock_by": "",
                   "lock_at": "", "data": dd}

            typed = {n for n, (e, heard_text) in entries.items() if e.get().strip()}
            samples = T.text_samples(lr, fixes, typed)

            def work():
                store = G.auto_store()
                won, ver = store.put(row, lr["version"])
                if not won:
                    raise RuntimeError("Cuộc này vừa đổi ở máy kia, sếp bấm lại sau vài giây.")
                try:
                    T.add_samples(store, samples)
                except Exception as e_:
                    q.put(("log", f"Không ghi được mẫu học: {e_}"))
                return ver

            backup = (lr["status"], lr.get("data"))
            lr.update(status=T.S_HEARD, data=dd, _pending="⏳ Đang lưu…")
            view["focus"] = next_review(r["call_id"])
            panel_st.update(cid=None, dirty=False)
            show_act("⏳ Đang lưu câu sửa…")
            draw_detail()

            def ok(v):
                lr.pop("_pending", None)
                lr["version"] = v
                show_act("✓ Đã lưu. Claude sẽ chấm lại rồi đẩy lên Sheet theo quy tắc; bảng tự cập nhật.", "ok",
                         hide_after=8000)
                watch_calls([lr])
                draw_detail()

            def fail(e):
                lr.pop("_pending", None)
                lr["status"], lr["data"] = backup
                show_act(f"✗ Chưa lưu được: {e}", "err", hide_after=15000)
                draw_detail()
            bg(work, ok, fail)
        bb = ctk.CTkFrame(box, fg_color="transparent")
        bb.pack(fill="x", padx=6, pady=10)
        ctk.CTkButton(bb, text="💾 Lưu, chấm và đẩy", height=34, font=F(12, "bold"), fg_color="#16A34A",
                      hover_color="#15803D", command=save).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(bb, text="🤖 Chấm lại", height=34, width=90, font=F(12, "bold"), fg_color="#7C3AED",
                      command=lambda: do_action("rescore", [live(r)], confirm=False)).pack(side="left", padx=(6, 0))
        qb = ctk.CTkFrame(box, fg_color="transparent")
        qb.pack(fill="x", padx=6, pady=(0, 6))
        ctk.CTkLabel(qb, text="Không cần nghe, đặt điểm luôn:", font=F(11), text_color=MUTED).pack(anchor="w")
        qrow = ctk.CTkFrame(qb, fg_color="transparent")
        qrow.pack(fill="x")

        def quick(sc_):
            nxt = next_review(r["call_id"])
            view["focus"] = nxt
            panel_st.update(cid=None, dirty=False)
            do_action(f"score{sc_}", [live(r)], confirm=False)
        for sc_, col in ((0, "#94A3B8"), (1, "#F59E0B"), (2, "#3B82F6"), (3, "#DC2626")):
            ctk.CTkButton(qrow, text=f"{sc_} điểm" + (" (bỏ)" if sc_ == 0 else ""), height=30, width=10,
                          font=F(11, "bold"), fg_color=col, command=lambda v=sc_: quick(v)).pack(
                side="left", fill="x", expand=True, padx=(0 if sc_ == 0 else 4, 0))
        if call_flags(r)["err"]:
            ctk.CTkButton(box, text="↻ Thử lại ngay", height=30, font=F(12), fg_color="#475569",
                          command=lambda: do_action("retry", [r], confirm=False)).pack(fill="x", padx=6)

    def next_review(cur):
        ids = list(dtree.get_children())
        if cur in ids:
            i = ids.index(cur)
            for k in ids[i + 1:] + ids[:i]:
                if k in d_rows and d_rows[k]["status"] == T.S_REVIEW:
                    return k
        return None

    # ================================================= Trang CÀI ĐẶT
    pg_s = pages["settings"]
    title(pg_s, "Cài đặt", "Mọi thiết lập ở một chỗ. Các thiết lập chung (quy tắc, file CRM, chiến dịch) hai máy dùng "
          "chung; kịch bản, sửa từ, tài khoản UCall lưu trên từng máy.")
    grid = ctk.CTkScrollableFrame(pg_s, fg_color="transparent")
    grid.pack(fill="both", expand=True, padx=20, pady=(0, 10))
    grid.grid_columnconfigure((0, 1, 2), weight=1, uniform="s")
    tiles = [
        ("🤖  Tự động & robot", "Bật/tắt chế độ tự động trên máy này, tài khoản UCall, trình duyệt robot, nhật ký.",
         lambda: show("auto")),
        ("⚖  Quy tắc chung", "Điểm nào được đẩy, khi nào giữ chờ nghe, bỏ cuộc ngắn, robot lấy cuộc nào.",
         lambda: auto["edit_rules"]()),
        ("📄  File CRM", "Danh sách file Google Sheet: thêm tay hoặc đồng bộ từ thư mục Drive, thống kê điểm.",
         lambda: auto["crm_manager"]()),
        ("📝  Kịch bản", "Câu hỏi, từ khoá từng bước để máy nghe đúng hơn.", lambda: show("script")),
        ("⭐  Hướng dẫn chấm", "Mẫu hướng dẫn Claude chấm điểm khách cho job file.", lambda: show("eval")),
        ("🔤  Sửa từ", "Bảng tự sửa chữ máy nghe sai (vin hôn → Vinhomes...).", lambda: show("fix")),
        ("🔑  Tài khoản UCall", "Email/mật khẩu để robot tự đăng nhập lại (cất trong kho mật khẩu Windows).",
         lambda: auto["ucall_account"]()),
        ("🌐  Đăng nhập UCall cho robot", "Mở cửa sổ Edge của robot để đăng nhập; xong tự đóng.",
         lambda: auto["open_robot_browser"]()),
        ("🗂  Job file (giao diện cũ)", "Trang chạy file Excel đầy đủ: thêm file, gửi/nhận job, ghép máy.",
         lambda: show("run")),
    ]
    for i, (t_, sub, fn) in enumerate(tiles):
        tc = card(grid)
        tc.grid(row=i // 3, column=i % 3, sticky="nsew", padx=8, pady=8)
        ctk.CTkLabel(tc, text=t_, font=F(15, "bold"), anchor="w").pack(fill="x", padx=16, pady=(14, 2))
        ctk.CTkLabel(tc, text=sub, font=F(12), text_color=MUTED, anchor="w", justify="left",
                     wraplength=300).pack(fill="x", padx=16)
        ctk.CTkButton(tc, text="Mở", width=90, height=30, font=F(12, "bold"),
                      command=lambda f=fn: f() if callable(f) else None).pack(anchor="w", padx=16, pady=(8, 14))

    # ================================================= Dòng trạng thái
    sbar = ui["statusbar"]
    s_me = ctk.CTkLabel(sbar, text="", font=F(12), anchor="w")
    s_me.pack(side="left", padx=(16, 24))
    s_other = ctk.CTkLabel(sbar, text="", font=F(12), anchor="w")
    s_other.pack(side="left", padx=(0, 24))
    s_robot = ctk.CTkLabel(sbar, text="", font=F(11), text_color=MUTED, anchor="w")
    s_robot.pack(side="left")
    s_sync = ctk.CTkLabel(sbar, text="", font=F(11), text_color=MUTED, anchor="e")
    s_sync.pack(side="right", padx=16)

    def draw_status():
        me = G.machine_name()
        e = eng()
        if st_main.get("running"):
            mine = hub["stage"] or "đang chạy job file"
        elif e is not None:
            mine = e.state
        else:
            mine = "tự động đang tắt" if not G.read_auto()["enabled"] else "rảnh"
        s_me.configure(text=f"● Máy này ({me}): {mine}"[:110])
        work = other_working(hub["calls"])
        others = [f"● {m}: {'đang nghe' if stt == T.S_HEARING else 'Claude chấm'} {ph}" for m, (stt, ph) in work.items()
                  if m != me]
        s_other.configure(text=" · ".join(others)[:110] or "")
        s_robot.configure(text=robot_times())
        s_sync.configure(text=("⚠ " + hub["err"][:60]) if hub["err"] else
                         (f"Đồng bộ n8n ✓ {int(time.time() - hub['at'])} giây trước" if hub["at"] else "Đang đọc..."))

    # ================================================= Vẽ lại / hẹn giờ
    # ================================================= Trang HỌC TỪ SẾP
    pg_l = pages["learn"]
    lh = ctk.CTkFrame(pg_l, fg_color="transparent")
    lh.pack(fill="x", padx=28, pady=(22, 6))
    lbox = ctk.CTkFrame(lh, fg_color="transparent")
    lbox.pack(side="left", fill="x", expand=True)
    ctk.CTkLabel(lbox, text="Học từ sếp", font=F(24, "bold"), anchor="w").pack(fill="x")
    ctk.CTkLabel(lbox, text="Mỗi câu sếp sửa và mỗi lần sếp đổi điểm là một mẫu cho Claude học. Độ chính xác so phần "
                            "Claude làm TRƯỚC khi sếp nghe với kết quả sếp chốt.", font=F(13), text_color=MUTED,
                 anchor="w", justify="left", wraplength=760).pack(fill="x")
    l_period = tk.StringVar(value="30 ngày")
    ctk.CTkSegmentedButton(lh, values=["7 ngày", "30 ngày", "Tất cả"], variable=l_period, font=F(12),
                           command=lambda _v: draw_learn()).pack(side="right")
    l_camp = tk.StringVar(value="Mọi chiến dịch")
    l_camp_menu = ctk.CTkOptionMenu(lh, variable=l_camp, values=["Mọi chiến dịch"], width=200, font=F(12),
                                    command=lambda _v: draw_learn())
    l_camp_menu.pack(side="right", padx=10)
    l_scroll = ctk.CTkScrollableFrame(pg_l, fg_color="transparent")
    l_scroll.pack(fill="both", expand=True, padx=20, pady=(0, 10))
    lk_row = ctk.CTkFrame(l_scroll, fg_color="transparent")
    lk_row.pack(fill="x", padx=8, pady=(4, 8))
    lk_row.grid_columnconfigure(tuple(range(5)), weight=1, uniform="k")
    l_kpis = []
    for i in range(5):
        kc = card(lk_row)
        kc.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
        a1 = ctk.CTkLabel(kc, text="", font=F(11), text_color=MUTED, anchor="w")
        a1.pack(fill="x", padx=14, pady=(10, 0))
        a2 = ctk.CTkLabel(kc, text="", font=F(24, "bold"), anchor="w")
        a2.pack(fill="x", padx=14)
        a3 = ctk.CTkLabel(kc, text="", font=F(11), text_color=MUTED, anchor="w", justify="left", wraplength=220)
        a3.pack(fill="x", padx=14, pady=(0, 10))
        l_kpis.append((a1, a2, a3))
    l_mid = ctk.CTkFrame(l_scroll, fg_color="transparent")
    l_mid.pack(fill="x", padx=8, pady=(0, 8))
    l_mid.grid_columnconfigure(0, weight=3)
    l_mid.grid_columnconfigure(1, weight=2)
    ch_card = card(l_mid)
    ch_card.grid(row=0, column=0, sticky="nsew")
    ctk.CTkLabel(ch_card, text="Tiến trình học theo tuần", font=F(14, "bold"), anchor="w").pack(fill="x", padx=14,
                                                                                            pady=(10, 0))
    l_canvas = tk.Canvas(ch_card, height=230, highlightthickness=0, bd=0)
    l_canvas.pack(fill="x", padx=14, pady=(4, 12))
    mx_card = card(l_mid)
    mx_card.grid(row=0, column=1, sticky="nsew", padx=(8, 0))
    l_mx_title = ctk.CTkLabel(mx_card, text="Claude chấm so với sếp chấm", font=F(14, "bold"), anchor="w")
    l_mx_title.pack(fill="x", padx=14, pady=(10, 6))
    mx_grid = ctk.CTkFrame(mx_card, fg_color="transparent")
    mx_grid.pack(fill="x", padx=14)
    l_mx_note = ctk.CTkLabel(mx_card, text="", font=F(11), text_color=MUTED, anchor="w", justify="left",
                             wraplength=420)
    l_mx_note.pack(fill="x", padx=14, pady=(8, 12))
    mx_cells = {}
    for i in range(5):
        mx_grid.grid_columnconfigure(i, weight=1, uniform="m")
        for j in range(5):
            txt = "Claude ＼ Sếp" if (i, j) == (0, 0) else (str(j - 1) if i == 0 else str(i - 1) if j == 0 else "")
            lb = ctk.CTkLabel(mx_grid, text=txt, font=F(12, "bold" if i == 0 or j == 0 else "normal"), height=30,
                              corner_radius=4, fg_color=("#E2E8F0", "#334155") if i == 0 or j == 0 else "transparent")
            lb.grid(row=i, column=j, sticky="nsew", padx=1, pady=1)
            mx_cells[(i, j)] = lb
    l_tabs = ctk.CTkTabview(l_scroll, height=330, segmented_button_selected_color=ACCENT)
    l_tabs.pack(fill="x", padx=8, pady=(0, 8))
    for nm in ("Nhật ký hiệu chỉnh", "Quy luật rút ra", "Theo từng bước", "Mẫu đã học"):
        l_tabs.add(nm)

    def l_tree(parent, cols, height=9):
        box = tk.Frame(parent, bd=0, highlightthickness=0)
        box.pack(fill="both", expand=True, padx=4, pady=(0, 6))
        tv = ttk.Treeview(box, columns=[c for c, _, _, _ in cols], show="headings", style="G.Treeview",
                          height=height, selectmode="browse")
        for c, txt, w, anc in cols:
            tv.heading(c, text=txt, anchor=anc)
            tv.column(c, width=w, minwidth=40, anchor=anc, stretch=(anc == "w"))
        sb = ctk.CTkScrollbar(box, command=tv.yview)
        tv.configure(yscrollcommand=sb.set)
        tv.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        return tv
    t_log = l_tabs.tab("Nhật ký hiệu chỉnh")
    ctk.CTkLabel(t_log, text="Những lần Claude đoán câu hoặc chấm điểm khác đi nhờ mẫu sếp sửa hoặc quy luật. "
                             "Bấm đúp một dòng để mở cuộc gọi.", font=F(11), text_color=MUTED,
                 anchor="w").pack(fill="x", padx=6, pady=(0, 4))
    log_tree = l_tree(t_log, [("t", "Lúc", 95, "w"), ("cust", "Khách", 110, "w"), ("step", "Bước", 100, "w"),
                              ("before", "Trước", 170, "w"), ("after", "Sau khi học", 170, "w"),
                              ("used", "Nhờ mẫu / quy luật", 260, "w"), ("why", "Vì sao", 220, "w")])
    t_rule = l_tabs.tab("Quy luật rút ra")
    rh = ctk.CTkFrame(t_rule, fg_color="transparent")
    rh.pack(fill="x", padx=6, pady=(0, 4))
    l_rule_lbl = ctk.CTkLabel(rh, text="", font=F(11), text_color=MUTED, anchor="w", justify="left")
    l_rule_lbl.pack(side="left")
    l_rule_btn = ctk.CTkButton(rh, text="🧠 Rút lại quy luật ngay", height=28, width=170, font=F(12, "bold"),
                               fg_color="#7C3AED", hover_color="#6D28D9", command=lambda: rules_now())
    l_rule_btn.pack(side="right")
    rule_tree = l_tree(t_rule, [("on", "Dùng", 55, "center"), ("id", "Mã", 50, "center"),
                                ("text", "Quy luật", 560, "w"), ("from", "Từ mẫu", 200, "w")], height=6)
    ctk.CTkLabel(t_rule, text="Lịch sử các lần rút quy luật", font=F(12, "bold"), anchor="w").pack(fill="x", padx=6)
    rhist_tree = l_tree(t_rule, [("t", "Lúc", 110, "w"), ("n", "Số mẫu", 70, "e"), ("add", "Thêm", 420, "w"),
                                 ("rm", "Bỏ", 300, "w")], height=3)
    t_step = l_tabs.tab("Theo từng bước")
    step_tree = l_tree(t_step, [("step", "Bước", 140, "w"), ("n", "Đoạn sếp nghe", 110, "e"),
                                ("wh", "Máy nghe đúng", 120, "e"), ("ai", "Claude đoán đúng", 130, "e"),
                                ("err", "Hay sai (máy nghe → sếp sửa)", 420, "w")])
    t_smp = l_tabs.tab("Mẫu đã học")
    ctk.CTkLabel(t_smp, text="Bấm đúp để bật / tắt một mẫu (mẫu tắt không đưa cho Claude học).", font=F(11),
                 text_color=MUTED, anchor="w").pack(fill="x", padx=6, pady=(0, 4))
    smp_tree = l_tree(t_smp, [("on", "Dùng", 55, "center"), ("t", "Lúc", 95, "w"), ("kind", "Loại", 130, "w"),
                              ("cust", "Khách", 110, "w"), ("ai", "Máy nghe / Claude", 260, "w"),
                              ("fixed", "Sếp chốt", 260, "w")])
    for tv in (log_tree, rule_tree, rhist_tree, step_tree, smp_tree):
        enhance_tree(tv, tk)
    l_state = {"camps": {}}

    def l_since():
        days = {"7 ngày": 6, "30 ngày": 29}.get(l_period.get())
        return None if days is None else T.week_of(T.now_iso(time.time() - days * 86400))

    def pct_txt(a, b):
        return "—" if not b else f"{round(100 * a / b)}%"

    def draw_chart(st):
        cv = l_canvas
        cv.delete("all")
        dark = ctk.get_appearance_mode() == "Dark"
        bg, ink, mute, grid = (("#1E293B", "#E2E8F0", "#94A3B8", "#334155") if dark else
                               ("#FFFFFF", "#0F172A", "#64748B", "#E2E8F0"))
        cv.configure(bg=bg)
        cv.update_idletasks()
        W, H = max(cv.winfo_width(), 500), 230
        x0, x1, y0, y1 = 46, W - 90, 30, H - 52
        series = st["series"][-12:]
        cum = st["cum"][-12:]
        cv.create_line(x0 - 30, 12, x0 - 12, 12, fill=ACCENT_LINE[0], width=3)
        cv.create_text(x0 - 6, 12, text="Chấm điểm khớp sếp", anchor="w", fill=mute, font=("Segoe UI", 9))
        cv.create_line(x0 + 150, 12, x0 + 168, 12, fill=ACCENT_LINE[1], width=3)
        cv.create_text(x0 + 174, 12, text="Claude đoán câu đúng", anchor="w", fill=mute, font=("Segoe UI", 9))
        for v in (0, 25, 50, 75, 100):
            y = y1 - (y1 - y0) * v / 100
            cv.create_line(x0, y, x1, y, fill=grid if v else mute)
            cv.create_text(x0 - 6, y, text=f"{v}%", anchor="e", fill=mute, font=("Segoe UI", 9))
        if not series:
            cv.create_text((x0 + x1) / 2, (y0 + y1) / 2, fill=mute, font=("Segoe UI", 11),
                           text="Chưa có mẫu nào. Sếp sửa câu hoặc đặt điểm ở trang Nghe lại thì số liệu bắt đầu có.")
            return
        n = len(series)
        xs = [x0 + (x1 - x0) * (i / (n - 1) if n > 1 else 0.5) for i in range(n)]
        for i, (w, _h) in enumerate(series):
            cv.create_text(xs[i], y1 + 34, text=w.split("-W")[-1] and f"T{w.split('-W')[-1]}", fill=mute,
                           font=("Segoe UI", 9))
            cv.create_text(xs[i], y1 + 16, text=f"{cum[i]} mẫu" if i == 0 else str(cum[i]), fill=mute,
                           font=("Segoe UI", 8))
        for k, (ok_k, n_k, lab) in enumerate((("score_ok", "score_n", "Chấm"), ("ai_ok", "ai_n", "Đoán"))):
            pts = [(xs[i], y1 - (y1 - y0) * h[ok_k] / h[n_k], round(100 * h[ok_k] / h[n_k]))
                   for i, (_w, h) in enumerate(series) if h.get(n_k)]
            col = ACCENT_LINE[k]
            if len(pts) > 1:
                cv.create_line(*[c for p in pts for c in p[:2]], fill=col, width=2)
            for x, y, _v in pts:
                cv.create_oval(x - 4, y - 4, x + 4, y + 4, fill=col, outline=bg, width=2)
            if pts:
                cv.create_text(pts[-1][0] + 10, pts[-1][1], text=f"{lab} {pts[-1][2]}%", anchor="w", fill=ink,
                               font=("Segoe UI", 9))
    ACCENT_LINE = ("#2563EB", "#D97706")

    def draw_learn():
        learn = hub.get("learn") or {}
        names = {k: (c.get("name") or k) for k, c in (hub.get("camps_all") or {}).items()}
        l_state["camps"] = {v: k for k, v in names.items()}
        l_camp_menu.configure(values=["Mọi chiến dịch"] + sorted(names.values()))
        cid = l_state["camps"].get(l_camp.get())
        st = T.learn_stats(learn, cid, l_since())
        tot = st["tot"]
        allst = T.learn_stats(learn, cid, None)
        first = next((h for _w, h in allst["series"] if h.get("score_n") or h.get("ai_n")), {})

        def delta(ok_k, n_k):
            if not tot.get(n_k) or not first.get(n_k) or len(allst["series"]) < 2:
                return ""
            d_ = round(100 * tot[ok_k] / tot[n_k] - 100 * first[ok_k] / first[n_k])
            return f"{'▲' if d_ >= 0 else '▼'} {abs(d_)} điểm so với tuần đầu · "
        new_w = sum(h.get("score_n", 0) + h.get("text_n", 0) for w, h in allst["series"]
                    if w >= T.week_of(T.now_iso()))
        rv = [r for r in hub["calls"] if (not cid or r["campaign_id"] == cid) and
              (r.get("data") or {}).get("score") is not None]
        need = sum(1 for r in rv if (r.get("data") or {}).get("need_review") or r["status"] == T.S_REVIEW)
        vals = (("Mẫu đã học", str(st["n_samples"]),
                 f"{tot.get('text_n', 0)} câu sửa · {tot.get('score_n', 0)} lần đổi điểm · +{new_w} tuần này"),
                ("Claude chấm điểm khớp sếp", pct_txt(tot.get("score_ok", 0), tot.get("score_n", 0)),
                 delta("score_ok", "score_n") + f"lệch quá 1 điểm: {pct_txt(tot.get('score_far', 0), tot.get('score_n', 0))}"),
                ("Claude đoán câu đúng", pct_txt(tot.get("ai_ok", 0), tot.get("ai_n", 0)),
                 delta("ai_ok", "ai_n") + f"trên {tot.get('ai_n', 0)} câu sếp gõ lại"),
                ("Máy nghe (Whisper) đúng", pct_txt(tot.get("whisper_ok", 0), tot.get("text_n", 0)),
                 "đoạn sếp nghe lại mà không phải sửa"),
                ("Cuộc phải nghe lại", pct_txt(need, len(rv)), f"{need}/{len(rv)} cuộc đã chấm (đang có)"))
        for (a1, a2, a3), (t1, t2, t3), col in zip(l_kpis, vals, (None, ACCENT_LINE[0], ACCENT_LINE[1], None, None)):
            a1.configure(text=t1)
            a2.configure(text=t2, text_color=col or ("#0F172A", "#F1F5F9"))
            a3.configure(text=t3)
        draw_chart(allst if l_period.get() == "Tất cả" else st)
        mx = st["matrix"]
        total = sum(map(sum, mx))
        l_mx_title.configure(text=f"Claude chấm so với sếp chấm ({total} cuộc)")
        worst = (0, None)
        for i in range(4):
            for j in range(4):
                v = mx[i][j]
                hit, near = i == j, abs(i - j) == 1
                mx_cells[(i + 1, j + 1)].configure(
                    text=str(v), font=F(12, "bold" if hit else "normal"),
                    fg_color=("#DBEAFE", "#1E3A8A") if hit and v else ("#F8FAFC", "#1E293B") if near else "transparent")
                if i != j and v > worst[0]:
                    worst = (v, (i, j))
        l_mx_note.configure(text=("Ô xanh: Claude chấm đúng như sếp. " +
                                  (f"Lệch hay gặp nhất: Claude chấm {worst[1][0]} mà sếp chấm {worst[1][1]} "
                                   f"({worst[0]} cuộc)." if worst[1] else "Chưa có lần lệch nào.")) if total else
                            "Chưa có lần sếp đổi điểm nào trong khoảng này.")
        logs = [e for e in ((hub.get("learn_log") or {}).get("items") or []) if not cid or e["cid"] == cid]
        sw = l_since()
        if sw:
            logs = [e for e in logs if T.week_of(e["t"]) >= sw]
        sync_tree(log_tree, [(f"{e['call']}|{e['t']}|{n}", (fmt_time(e["t"]), e.get("phone", ""), e.get("step", ""),
                                                          e.get("before", ""), e.get("after", ""),
                                                          " · ".join(f"{u['code']} {u['desc']}" for u in e["used"]),
                                                          e.get("why", "")), ())
                             for n, e in enumerate(reversed(logs))])
        rules = hub.get("learn_rules") or {}
        sync_tree(rule_tree, [(r["id"], ("✓" if r.get("on", True) else "✗", r["id"], r["text"],
                                         ", ".join(r.get("from") or [])), () if r.get("on", True) else ("skip",))
                              for r in rules.get("rules", [])])
        sync_tree(rhist_tree, [(str(n), (fmt_time(h["t"]), h.get("n", ""), " · ".join(h.get("added") or []) or "—",
                                         " · ".join(h.get("removed") or []) or "—"), ())
                               for n, h in enumerate(reversed(rules.get("history") or []))])
        left = max(0, T.RULES_EVERY - (learn.get("n_total", 0) - int(rules.get("n_at", 0))))
        l_rule_lbl.configure(text=(f"Rút lần cuối {fmt_time(rules['at'])} từ {rules.get('n_at', 0)} mẫu. "
                                   if rules.get("at") else "Chưa rút quy luật lần nào. ") +
                             (f"Máy tự động sẽ rút lại khi có thêm {left} mẫu mới. " if left else
                              "Đã đủ mẫu mới, máy tự động sẽ rút lại ở lượt rảnh kế tiếp. ") +
                             "Bấm đúp một quy luật để bật / tắt.")
        steps = sorted(st["steps"].items(), key=lambda kv: -kv[1]["n"])
        sync_tree(step_tree, [(n, (n, v["n"], pct_txt(v["whisper_ok"], v["n"]), pct_txt(v["ai_ok"], v["ai_n"]),
                                   " · ".join(f"{k} ({c})" for k, c in sorted(v["errs"].items(),
                                                                                key=lambda x: -x[1])[:3]) or "—"), ())
                              for n, v in steps])
        rows = []
        for s_ in reversed(st["samples"][-400:]):
            if s_["kind"] == "score":
                kind, ai, fx = "Điểm", f"Claude {s_['ai']} · {s_.get('text', '')}", f"Sếp {s_['fixed']}"
            else:
                kind = "Câu · " + s_["step"] + ("" if s_.get("typed") else " (giữ chữ máy)")
                ai = s_["heard"] + (f"  /  Claude: {s_['ai']}" if s_.get("ai") and s_["ai"] != s_["heard"] else "")
                fx = s_["fixed"]
            rows.append((s_["id"], ("✓" if s_.get("on", True) else "✗", fmt_time(s_["t"]), kind,
                                    s_.get("phone", ""), ai, fx), () if s_.get("on", True) else ("skip",)))
        sync_tree(smp_tree, rows)
    for tv in (rule_tree, smp_tree):
        tv.tag_configure("skip", foreground="#94A3B8")

    def toggle_in(tv, fn):
        sel = tv.selection()
        if not sel:
            return
        iid = sel[0]
        on = tv.set(iid, "on") != "✓"
        store = G.auto_store()
        bg(lambda: fn(store, iid, on), lambda _v: refresh(force=True),
           lambda e: mb.showwarning("Học từ sếp", str(e)))
    smp_tree.bind("<Double-1>", lambda _e: toggle_in(smp_tree, T.toggle_sample))
    rule_tree.bind("<Double-1>", lambda _e: toggle_in(rule_tree, T.toggle_rule))

    def open_log_call(_e=None):
        sel = log_tree.selection()
        if not sel:
            return
        call_id = sel[0].split("|")[0]
        r = next((x for x in hub["calls"] if x["call_id"] == call_id), None)
        if r:
            open_detail(r["campaign_id"])
            view["focus"] = call_id
            draw_detail()
    log_tree.bind("<Double-1>", open_log_call)

    def rules_now():
        l_rule_btn.configure(state="disabled", text="⏳ Claude đang rút…")
        store = G.auto_store()

        def done(v):
            l_rule_btn.configure(state="normal", text="🧠 Rút lại quy luật ngay")
            if v is None:
                mb.showinfo("Học từ sếp", "Chưa đủ mẫu để rút quy luật (cần ít nhất 3 mẫu sếp sửa).")
            refresh(force=True)

        def fail(e):
            l_rule_btn.configure(state="normal", text="🧠 Rút lại quy luật ngay")
            mb.showwarning("Học từ sếp", f"Rút quy luật lỗi: {e}")
        bg(lambda: T.update_rules(store, lambda p: G.ask_claude("Bạn rút quy luật từ dữ liệu, trả lời bằng JSON.",
                                                                  p, "sonnet"), force=True), done, fail)

    drawn = {}

    def data_sig():
        try:
            return hash((tuple((r["call_id"], r.get("version"), r["status"]) for r in hub["calls"]),
                         repr(hub.get("camps_all")), repr(hub.get("crm")), repr(hub.get("robot")),
                         repr(hub.get("rules")), repr(hub.get("file_prog")), hub.get("err"),
                         repr(hub.get("learn")), repr(hub.get("learn_log")), repr(hub.get("learn_rules")),
                         repr(st_main.get("queue"))))
        except Exception:
            return time.time()

    def redraw(force=False):
        """Chỉ vẽ lại trang khi dữ liệu thật sự đổi (trước đây 30 giây vẽ lại cả trang một lần nên bị nháy)."""
        sig = data_sig()
        try:
            for name, pg, fn in (("o", pg_o, draw_overview), ("j", pg_j, draw_jobs), ("d", pg_d, draw_detail),
                                 ("l", pg_l, draw_learn)):
                if pg.winfo_ismapped() and (force or name == "d" or drawn.get(name) != sig):
                    drawn[name] = sig
                    fn()
            if hub["at"]:
                o_upd.configure(text=f"Cập nhật {time.strftime('%H:%M', time.localtime(hub['at']))} ⟳")
            draw_status()
            badge()
        except Exception as e_:
            q.put(("log", f"Lỗi vẽ giao diện: {e_}"))

    def badge():
        n = sum(1 for r in hub["calls"] if r["status"] == T.S_REVIEW)
        b = ui["nav_btns"].get("review")
        if b is not None:
            b.configure(text="🎧   Nghe lại" + (f"   ({n})" if n else ""))

    def tick():
        visible = any(p.winfo_ismapped() for p in (pg_o, pg_j, pg_d, pg_l))
        if visible and time.time() - hub["at"] > REFRESH_SEC:
            refresh()
        else:
            draw_status()
        root.after(5000, tick)

    def on_show(name):
        if name in ("overview", "jobs", "detail", "learn"):
            if time.time() - hub["at"] > 5:
                refresh()
            else:
                redraw()

    root.after(1500, lambda: refresh())
    root.after(6000, tick)
    return {"on_show": on_show, "open_review_auto": open_review_auto, "refresh": refresh}
