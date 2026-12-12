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
STEP_COLORS = ("#64748B", "#2563EB", "#7C3AED", "#16A34A")
SCORE_COLORS = {0: "#94A3B8", 1: "#F59E0B", 2: "#3B82F6", 3: "#DC2626"}
ERR_STATES = (T.S_ERR_DL, T.S_ERR_CL, T.S_ERR_PUSH)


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
           "done": 0, "by_score": {0: 0, 1: 0, 2: 0, 3: 0}, "working": None}
    for r in rows:
        f = call_flags(r)
        for k in ("heard", "scored", "pushed", "skipped", "review", "err"):
            out[k] += 1 if f[k] else 0
        if r["status"] == T.S_DONE:
            out["done"] += 1
        sc = (r.get("data") or {}).get("score")
        if sc is not None:
            out["by_score"][int(sc)] = out["by_score"].get(int(sc), 0) + 1
    return out


def status_label(r):
    d = r.get("data") or {}
    if r["status"] == T.S_DONE and d.get("skipped"):
        return "Bỏ (không đẩy)"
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


def build(G, ui):
    ctk, tk, ttk, mb = ui["ctk"], ui["tk"], ui["ttk"], ui["messagebox"]
    root, pages, show, F, card, title, q = ui["root"], ui["pages"], ui["show"], ui["F"], ui["card"], ui["title"], ui["q"]
    ACCENT, ACCENT2, MUTED = ui["ACCENT"], ui["ACCENT2"], ui["MUTED"]
    auto = ui.get("auto") or {}
    gui_fn, st_main = ui["gui_fn"], ui["st"]
    hub = {"calls": [], "camps": {}, "crm": {}, "robot": {}, "rules": {}, "at": 0, "err": "", "stage": "",
           "busy": False, "file_prog": {}}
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
            rows, _ = store.calls("0000")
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
            hub.update(calls=rows, at=time.time(), err="", busy=False, file_prog=prog,
                       camps=(kv.get("campaigns") or ({}, 0))[0] or {},
                       crm=norm_crm((kv.get("crm_files") or ({}, 0))[0]),
                       robot=(kv.get("robot") or ({}, 0))[0] or {},
                       rules=(kv.get("rules") or ({}, 0))[0] or {})
            redraw()
            if done:
                done()

        def fail(e):
            hub.update(err=str(e), busy=False)
            redraw()
        bg(work, ok, fail)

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

    # ================================================= Trang TỔNG QUAN
    pg_o = pages["overview"]
    title(pg_o, "Tổng quan", "Mỗi thẻ là một chiến dịch tự động và file Sheet CRM nó đẩy vào. Số liệu chung 2 máy; "
          "phân bố điểm trên Sheet đọc lại từ chính Google Sheet (bấm 📊 ở thẻ để cập nhật).")
    o_scroll = ctk.CTkScrollableFrame(pg_o, fg_color="transparent")
    o_scroll.pack(fill="both", expand=True, padx=20, pady=(0, 10))
    o_scroll.grid_columnconfigure((0, 1), weight=1, uniform="c")
    o_widgets = []

    def bar_row(parent, label, v, t, color):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=2)
        ctk.CTkLabel(row, text=label, font=F(12), width=130, anchor="w").pack(side="left")
        pb = ctk.CTkProgressBar(row, height=10, progress_color=color)
        pb.pack(side="left", fill="x", expand=True, padx=8)
        pb.set(v / t if t else 0)
        ctk.CTkLabel(row, text=f"{v}/{t}", font=F(12, "bold"), width=70, anchor="e").pack(side="left")

    def draw_overview():
        for w in o_widgets:
            w.destroy()
        o_widgets.clear()
        camps = hub["camps"]
        if hub["err"] and not camps:
            w = ctk.CTkLabel(o_scroll, text=f"Chưa đọc được dữ liệu: {hub['err']}", font=F(13), text_color="#DC2626")
            w.grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=8)
            o_widgets.append(w)
            return
        if not camps:
            w = ctk.CTkLabel(o_scroll, text="Chưa có chiến dịch tự động nào. Vào Công việc › ＋ Thêm chiến dịch tự động.",
                             font=F(13), text_color=MUTED)
            w.grid(row=0, column=0, columnspan=2, sticky="w", padx=8, pady=8)
            o_widgets.append(w)
        tot = {"total": 0, "pushed": 0, "s3": 0, "review": 0, "err": 0}
        for i, (cid, c) in enumerate(sorted(camps.items(), key=lambda kv: kv[1].get("name", ""))):
            s = camp_stats(rows_of(cid))
            for k in ("total", "pushed", "review", "err"):
                tot[k] += s[k]
            tot["s3"] += s["by_score"].get(3, 0)
            cd = card(o_scroll)
            cd.grid(row=i // 2, column=i % 2, sticky="nsew", padx=8, pady=8)
            o_widgets.append(cd)
            head = ctk.CTkFrame(cd, fg_color="transparent")
            head.pack(fill="x", padx=16, pady=(14, 0))
            ctk.CTkLabel(head, text=c.get("name") or cid, font=F(15, "bold"), anchor="w").pack(side="left")
            if not c.get("enabled", True):
                pill, col = "Tạm dừng", "#B91C1C"
            elif s["total"] and s["done"] + s["review"] + s["err"] >= s["total"]:
                pill, col = "Xong, chờ cuộc mới", "#15803D"
            elif s["total"]:
                pill, col = "Đang xử lý", "#1D4ED8"
            else:
                pill, col = "Chờ robot", "#64748B"
            ctk.CTkLabel(head, text=pill, font=F(11, "bold"), text_color=col).pack(side="right")
            ctk.CTkLabel(cd, text=f"📄 {sheet_name(c.get('sheet_id'))} · tab {c.get('tab') or 'Leads'}", font=F(11),
                         text_color=MUTED, anchor="w").pack(fill="x", padx=16, pady=(0, 6))
            t = s["total"]
            bar_row(cd, "Kéo về", t, t, STEP_COLORS[0])
            bar_row(cd, "Đã nghe", s["heard"], t, STEP_COLORS[1])
            bar_row(cd, "Claude đã chấm", s["scored"], t, STEP_COLORS[2])
            bar_row(cd, "Đã đẩy lên Sheet", s["pushed"], t, STEP_COLORS[3])
            ctk.CTkLabel(cd, text=f"⏳ Chờ sếp nghe: {s['review']}   ⚠ Lỗi: {s['err']}   ⊘ Bỏ (không đẩy): {s['skipped']}",
                         font=F(12), anchor="w").pack(fill="x", padx=16, pady=(6, 0))
            ctk.CTkLabel(cd, text="Claude chấm: " + "   ".join(f"{k} điểm: {v}" for k, v in sorted(s["by_score"].items())),
                         font=F(12), anchor="w").pack(fill="x", padx=16)
            fs = (hub["crm"].get("files") or {}).get(c.get("sheet_id") or "", {}).get("stats") or {}
            by = fs.get("by_score") or {}
            sheet_txt = ("Trên Sheet: " + "  ".join(f"{k}: {by.get(k, 0)}" for k in ("0", "1", "2", "3")) +
                         f"  · tổng {fs.get('total', 0)} dòng") if fs else "Trên Sheet: chưa đọc (bấm 📊)"
            ctk.CTkLabel(cd, text=sheet_txt, font=F(12), text_color=MUTED, anchor="w").pack(fill="x", padx=16)
            ctk.CTkLabel(cd, text=robot_times(), font=F(11), text_color=MUTED, anchor="w").pack(fill="x", padx=16)
            bb = ctk.CTkFrame(cd, fg_color="transparent")
            bb.pack(fill="x", padx=16, pady=(6, 14))
            ctk.CTkButton(bb, text="Xem chi tiết", width=110, height=30, font=F(12, "bold"),
                          command=lambda cid=cid: open_detail(cid)).pack(side="left")
            ctk.CTkButton(bb, text="↗ Mở Sheet", width=100, height=30, font=F(12), fg_color="#475569",
                          command=lambda c=c: open_sheet(c.get("sheet_id"))).pack(side="left", padx=6)
            ctk.CTkButton(bb, text="📊 Đọc lại Sheet", width=120, height=30, font=F(12), fg_color="#7C3AED",
                          command=lambda c=c: read_sheet_stats(c)).pack(side="left")
        n = (len(camps) + 1) // 2
        tc = card(o_scroll)
        tc.grid(row=n, column=0, columnspan=2, sticky="ew", padx=8, pady=8)
        o_widgets.append(tc)
        ctk.CTkLabel(tc, text="Tất cả chiến dịch tự động", font=F(14, "bold"), anchor="w").pack(fill="x", padx=16,
                                                                                             pady=(12, 4))
        row = ctk.CTkFrame(tc, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(0, 14))
        files = st_main.get("queue") or []
        for lbl, v, col in (("Kéo về", tot["total"], None), ("Đã đẩy lên Sheet", tot["pushed"], "#16A34A"),
                            ("Khách điểm 3", tot["s3"], "#DC2626"), ("Chờ sếp nghe", tot["review"], "#F59E0B"),
                            ("Lỗi cần xem", tot["err"], None), ("Job file", len(files), None)):
            b = ctk.CTkFrame(row, fg_color="transparent")
            b.pack(side="left", padx=(0, 36))
            ctk.CTkLabel(b, text=lbl, font=F(11), text_color=MUTED, anchor="w").pack(anchor="w")
            ctk.CTkLabel(b, text=str(v), font=F(22, "bold"), text_color=col, anchor="w").pack(anchor="w")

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
    j_seg.pack(anchor="w", padx=28, pady=(4, 8))
    jc = card(pg_j)
    jc.pack(fill="both", expand=True, padx=28, pady=(0, 8))
    jbox = tk.Frame(jc, bd=0, highlightthickness=0)
    jbox.pack(fill="both", expand=True, padx=12, pady=12)
    jtree = ttk.Treeview(jbox, columns=("type", "name", "machine", "stage", "prog", "status", "upd"), show="headings",
                         style="G.Treeview", selectmode="browse", height=8)
    for col, txt, w in (("type", "Loại", 90), ("name", "Tên job", 200), ("machine", "Máy đang làm", 150),
                        ("stage", "Công đoạn", 150), ("prog", "Tiến độ", 120), ("status", "Trạng thái", 95),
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
            if not c.get("enabled", True):
                status, tag, stage = "Tạm dừng", "pause", "Đã tạm dừng"
            elif work:
                m, (stt, ph) = next(iter(work.items()))
                status, tag = "Đang chạy", "run"
                stage = f"{'Nghe' if stt == T.S_HEARING else 'Claude chấm'} {s['heard']}/{s['total']}"
            elif s["total"] and s["done"] + s["review"] + s["err"] >= s["total"]:
                status, tag, stage = "Chờ cuộc mới", "ok", f"Xong {s['done']}/{s['total']}"
            elif s["total"]:
                status, tag, stage = "Đang chờ máy", "run", f"Còn {s['total'] - s['done'] - s['review']} cuộc"
            else:
                status, tag, stage = "Chờ robot", "", robot_times()
            out.append(("auto:" + cid, "Tự động", c.get("name") or cid, mach, stage,
                        bar_text(s["done"] + s["review"], s["total"]), status, tag, s, c))
        for it in st_main.get("queue") or []:
            d, t = hub["file_prog"].get(it["path"], (0, 0))
            stt = it.get("status", "Chờ")
            if not t:
                m_ = re.search(r"(\d+)\s*/\s*(\d+)", stt)
                if m_:
                    d, t = int(m_.group(1)), int(m_.group(2))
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

    def open_file_job(path):
        show("run")
        if "select_job" in gui_fn:
            gui_fn["select_job"](path)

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
                                   command=lambda _v: draw_detail_list())
    f_seg.pack(side="left")
    s_ent = ctk.CTkEntry(d_list, height=30, placeholder_text="🔍 Tìm SĐT, tên, câu nói, lý do...")
    s_ent.pack(fill="x", padx=12, pady=(2, 2))
    s_ent.bind("<KeyRelease>", lambda _e: root.after(300, draw_detail_list))
    selbar = ctk.CTkFrame(d_list, fg_color=("#F5F3FF", "#2E1065"), corner_radius=8)
    sel_lbl = ctk.CTkLabel(selbar, text="", font=F(12, "bold"), text_color=("#5B21B6", "#DDD6FE"))
    sel_lbl.pack(side="left", padx=10, pady=4)
    for act, col in (("rescore", "#7C3AED"), ("review", "#F59E0B"), ("repush", "#16A34A"), ("retry", "#475569"),
                     ("rehear", "#475569")):
        ctk.CTkButton(selbar, text=T.ACTIONS[act], height=28, width=10, font=F(11, "bold"), fg_color=col,
                      command=lambda a=act: do_action(a, selected_rows())).pack(side="left", padx=3, pady=4)
    dbox = tk.Frame(d_list, bd=0, highlightthickness=0)
    dbox.pack(fill="both", expand=True, padx=12, pady=(4, 12))
    dtree = ttk.Treeview(dbox, columns=("cust", "time", "ans", "score", "reason", "status"), show="headings",
                         style="G.Treeview", selectmode="extended")
    for col, txt, w in (("cust", "Khách", 210), ("time", "Giờ gọi", 115), ("ans", "Lời khách từng bước", 300),
                        ("score", "Điểm", 50), ("reason", "Lý do (Claude)", 180), ("status", "Trạng thái", 110)):
        dtree.heading(col, text=txt, anchor="w")
        dtree.column(col, width=w, minwidth=40, anchor="w", stretch=(col in ("ans", "reason")))
    dtree.configure(displaycolumns=("cust", "time", "score", "status", "ans", "reason"))
    for tg, col in (("s3", "#DC2626"), ("review", "#B45309"), ("err", "#B91C1C"), ("skip", "#94A3B8"),
                    ("ok", "#15803D"), ("work", "#2563EB")):
        dtree.tag_configure(tg, foreground=col)
    dsb = ctk.CTkScrollbar(dbox, command=dtree.yview)
    dtree.configure(yscrollcommand=dsb.set)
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

    def draw_detail():
        cid = view["camp"]
        c = hub["camps"].get(cid) or {}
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
        for w in d_stages.winfo_children():
            w.destroy()
        rows = rows_of(cid) if view["mode"] == "camp" else rows_of(None)
        s = camp_stats(rows)
        t = s["total"]
        for i, (lbl, v, sub, filt) in enumerate((("1. Lấy dữ liệu", t, robot_times(), "Tất cả"),
                                                 ("2. Nghe", s["heard"], "", "Đang làm"),
                                                 ("3. Claude chấm", s["scored"], f"{s['review']} chờ sếp nghe",
                                                  "Chờ sếp nghe"),
                                                 ("4. Đẩy Sheet", s["pushed"], f"{s['skipped']} bỏ · {s['err']} lỗi",
                                                  "Chưa đẩy"))):
            stage_box(d_stages, lbl, v, t, STEP_COLORS[i], sub,
                      on_click=lambda f=filt: (f_var.set(f), draw_detail_list()),
                      active=f_var.get() == filt).pack(side="left", fill="x", expand=True, padx=(0 if i == 0 else 8, 0))
        draw_detail_list()

    def draw_detail_list():
        cid = view["camp"]
        rows = rows_of(cid) if view["mode"] == "camp" else rows_of(None)
        f, s = f_var.get(), s_ent.get().strip()
        sel = set(dtree.selection())
        dtree.delete(*dtree.get_children())
        d_rows.clear()
        counts = {k: 0 for k in FILTERS}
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
            camp_name = "" if view["mode"] == "camp" else f" · {(hub['camps'].get(r['campaign_id']) or {}).get('name', '')}"
            dtree.insert("", "end", iid=r["call_id"], tags=(tag,), values=(
                f"{d.get('phone', '')}  {d.get('name', '')}{camp_name}",
                fmt_time(d.get('called_at')),
                answers_line(d), "—" if sc is None else sc, d.get("reason", "") or d.get("error", ""),
                status_label(r)))
            d_rows[r["call_id"]] = r
        f_seg.configure(values=[k for k in FILTERS])
        for k in sel:
            if dtree.exists(k):
                dtree.selection_add(k)
        upd_selbar()
        if view["focus"] and view["focus"] in d_rows:
            draw_panel(d_rows[view["focus"]])
        else:
            view["focus"] = None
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
            draw_panel(d_rows[s_[0]])
    dtree.bind("<<TreeviewSelect>>", on_dselect)

    def do_action(action, rows, confirm=True):
        if not rows:
            return
        if confirm and len(rows) > 1 and not mb.askyesno(T.ACTIONS[action], f"{T.ACTIONS[action]} {len(rows)} cuộc?"):
            return
        store = G.auto_store()
        bg(lambda: T.act_on_calls(store, rows, action),
           lambda res: (flash(f"✓ {T.ACTIONS[action]}: {res[0]} cuộc" + (f", {res[1]} cuộc không áp được" if res[1]
                                                                         else "") +
                              ". Máy đang bật tự động sẽ làm trong ít phút."), refresh(force=True)),
           lambda e: mb.showwarning(T.ACTIONS[action], str(e)))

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

    def draw_panel(r):
        for w in d_panel.winfo_children():
            w.destroy()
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
        camp = (hub["camps"].get(r["campaign_id"]) or {}).get("name", "")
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
                lab.bind("<Button-1>", lambda _e, e=e, g=g: (e.delete(0, "end"), e.insert(0, g)))
            e.pack(fill="x", padx=8, pady=(4, 8))
            if fixed.get(n):
                e.insert(0, fixed[n])
            e.bind("<Return>", lambda _e: save())
            entries[n] = (e, h.get("text", ""))
        info = []
        if d.get("score") is not None:
            info.append(f"Điểm Claude: {d['score']} · {d.get('reason', '')}")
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
            dd = dict(d, fixed=dict(d.get("fixed") or {}, **fixes), reviewed=True, tries=0, retry_at=0)
            for k in T._CLEAR_SCORE:
                dd.pop(k, None)
            row = {"call_id": r["call_id"], "campaign_id": r["campaign_id"], "status": T.S_HEARD, "lock_by": "",
                   "lock_at": "", "data": dd}

            def work():
                won, ver = G.auto_store().put(row, r["version"])
                if not won:
                    raise RuntimeError("Cuộc này vừa đổi ở máy kia, sếp bấm lại sau vài giây.")
                return ver

            def ok(_v):
                flash("✓ Đã lưu, Claude sẽ chấm lại rồi đẩy lên Sheet theo quy tắc.")
                nxt = next_review(r["call_id"])
                view["focus"] = nxt
                refresh(force=True)
            bg(work, ok, lambda e: mb.showwarning("Lưu", str(e)))
        bb = ctk.CTkFrame(box, fg_color="transparent")
        bb.pack(fill="x", padx=6, pady=10)
        ctk.CTkButton(bb, text="💾 Lưu, chấm và đẩy", height=34, font=F(12, "bold"), fg_color="#16A34A",
                      hover_color="#15803D", command=save).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(bb, text="🤖 Chấm lại", height=34, width=90, font=F(12, "bold"), fg_color="#7C3AED",
                      command=lambda: do_action("rescore", [r], confirm=False)).pack(side="left", padx=(6, 0))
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
    def redraw():
        try:
            if pg_o.winfo_ismapped():
                draw_overview()
            if pg_j.winfo_ismapped():
                draw_jobs()
            if pg_d.winfo_ismapped():
                draw_detail()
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
        visible = any(p.winfo_ismapped() for p in (pg_o, pg_j, pg_d))
        if visible and time.time() - hub["at"] > REFRESH_SEC:
            refresh()
        else:
            draw_status()
        root.after(5000, tick)

    def on_show(name):
        if name in ("overview", "jobs", "detail"):
            if time.time() - hub["at"] > 5:
                refresh()
            else:
                redraw()

    root.after(1500, lambda: refresh())
    root.after(6000, tick)
    return {"on_show": on_show, "open_review_auto": open_review_auto, "refresh": refresh}
