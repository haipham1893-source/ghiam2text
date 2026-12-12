# -*- coding: utf-8 -*-
"""Trang "Tự động" và nút "Cập nhật phiên bản" của GhiAm2Text (gắn vào giao diện chính)."""
import os
import subprocess
import sys
import threading
import time
import uuid

import tu_dong as T


def build(G, ui):
    """G: module ghiam2text. ui: dict các thứ của giao diện chính
    (ctk, tk, ttk, messagebox, root, page, side, F, card, title, q, ACCENT, ACCENT2, MUTED, log)."""
    ctk, tk, ttk, mb = ui["ctk"], ui["tk"], ui["ttk"], ui["messagebox"]
    root, pg, F, card, q = ui["root"], ui["page"], ui["F"], ui["card"], ui["q"]
    ACCENT, ACCENT2, MUTED = ui["ACCENT"], ui["ACCENT2"], ui["MUTED"]
    st = {"eng": None, "camps": {}, "camps_ver": 0, "sel": None, "rel": None}

    def on_ui(fn):
        q.put(("ui", fn))

    def bg(work, done=None, err=None):
        def run():
            try:
                res = work()
            except Exception as e:
                if err:
                    on_ui(lambda e=e: err(e))
                else:
                    on_ui(lambda e=e: msg.configure(text=f"Lỗi: {e}", text_color="#DC2626"))
                return
            if done:
                on_ui(lambda: done(res))
        threading.Thread(target=run, daemon=True).start()

    def log(m):
        ui["log"]("[Tự động] " + m)
        on_ui(lambda: add_log(m))

    # ================================================= Bố cục trang
    ui["title"](pg, "Tự động", "Robot tự vào UCall lấy cuộc gọi mới mỗi 30 phút, nghe lời khách, Claude chấm điểm 0–3 "
                "rồi ghi lên Google Sheet CRM của từng chiến dịch. Cuộc nào nghe chưa rõ thì giữ lại ở bảng dưới "
                "cho sếp nghe; sửa xong phần mềm tự chấm lại và ghi tiếp. Hai máy dùng chung dữ liệu.")
    body = ctk.CTkScrollableFrame(pg, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=20, pady=(0, 12))

    # ---- Trạng thái
    c1 = card(body)
    c1.pack(fill="x", padx=8, pady=6)
    top = ctk.CTkFrame(c1, fg_color="transparent")
    top.pack(fill="x", padx=16, pady=(14, 4))
    on_var = tk.BooleanVar(value=G.read_auto()["enabled"])
    boot_var = tk.BooleanVar(value=G.read_auto()["startup"])
    on_sw = ctk.CTkSwitch(top, text="Bật chế độ tự động trên máy này", variable=on_var, font=F(14, "bold"),
                          progress_color="#16A34A", command=lambda: toggle_auto())
    on_sw.pack(side="left")
    ctk.CTkSwitch(top, text="Tự mở cùng Windows (ẩn dưới khay)", variable=boot_var, font=F(12),
                  progress_color=ACCENT, command=lambda: toggle_boot()).pack(side="left", padx=24)
    state_lbl = ctk.CTkLabel(c1, text="Chưa chạy", font=F(13), anchor="w", text_color=MUTED)
    state_lbl.pack(fill="x", padx=16)
    count_lbl = ctk.CTkLabel(c1, text="", font=F(13), anchor="w", justify="left")
    count_lbl.pack(fill="x", padx=16, pady=(2, 4))
    btns = ctk.CTkFrame(c1, fg_color="transparent")
    btns.pack(fill="x", padx=16, pady=(4, 6))

    def mk(parent, text, cmd, color=None, w=170):
        b = ctk.CTkButton(parent, text=text, width=w, height=34, font=F(12, "bold"), command=cmd,
                          fg_color=color or ACCENT, hover_color=ACCENT2)
        b.pack(side="left", padx=(0, 8))
        return b
    mk(btns, "🔑  Tài khoản UCall", lambda: ucall_account())
    mk(btns, "🌐  Mở trình duyệt robot", lambda: open_robot_browser(), "#0F766E")
    mk(btns, "⟳  Robot lấy cuộc ngay", lambda: robot_now(), "#7C3AED")
    mk(btns, "⚖  Quy tắc chung", lambda: edit_rules(), "#B45309")
    mk(btns, "📄  File CRM", lambda: crm_manager(), "#0E7490")
    msg = ctk.CTkLabel(c1, text="", font=F(12), anchor="w", justify="left", wraplength=900)
    msg.pack(fill="x", padx=16, pady=(0, 6))
    logbox = ctk.CTkTextbox(c1, height=110, font=F(11))
    logbox.pack(fill="x", padx=16, pady=(0, 14))
    logbox.configure(state="disabled")

    def add_log(m):
        logbox.configure(state="normal")
        logbox.insert("end", time.strftime("%H:%M ") + m + "\n")
        lines = int(logbox.index("end").split(".")[0])
        if lines > 300:
            logbox.delete("1.0", f"{lines - 300}.0")
        logbox.see("end")
        logbox.configure(state="disabled")

    # ---- Chiến dịch
    c2 = card(body)
    c2.pack(fill="x", padx=8, pady=6)
    hd = ctk.CTkFrame(c2, fg_color="transparent")
    hd.pack(fill="x", padx=16, pady=(14, 6))
    ctk.CTkLabel(hd, text="Chiến dịch đang theo dõi", font=F(16, "bold")).pack(side="left")
    mk(hd, "＋  Thêm", lambda: edit_campaign(None), w=100).pack_configure(side="right")
    mk(hd, "✎  Sửa", lambda: edit_campaign(sel_campaign()), "#475569", w=100).pack_configure(side="right")
    camp_tv = ttk.Treeview(c2, style="G.Treeview", height=4,
                           columns=("name", "on", "sheet", "new", "review", "done", "err"), show="headings")
    for k, t, w in (("name", "Chiến dịch", 260), ("on", "Bật", 60), ("sheet", "Sheet CRM", 220), ("new", "Đang xử lý", 100),
                    ("review", "Chờ nghe", 90), ("done", "Đã ghi", 80), ("err", "Lỗi", 60)):
        camp_tv.heading(k, text=t)
        camp_tv.column(k, width=w, anchor="w" if k in ("name", "sheet") else "center")
    camp_tv.pack(fill="x", padx=16, pady=(0, 14))
    camp_tv.bind("<Double-1>", lambda _e: edit_campaign(sel_campaign()))

    # ---- Cuộc chờ nghe
    c3 = card(body)
    c3.pack(fill="both", expand=True, padx=8, pady=6)
    ctk.CTkLabel(c3, text="Cuộc chờ sếp nghe lại", font=F(16, "bold"), anchor="w").pack(fill="x", padx=16, pady=(14, 2))
    ctk.CTkLabel(c3, text="Máy nghe chưa chắc hoặc Claude chưa chấm chắc được. Bấm một cuộc, nghe từng đoạn, gõ lại câu "
                 "khách nói (để trống = máy nghe đúng), rồi Lưu. Khách điểm 3 đã ghi lên Sheet rồi nhưng vẫn hiện ở đây "
                 "để sếp xem lại.", font=F(12), text_color=MUTED, anchor="w", justify="left",
                 wraplength=900).pack(fill="x", padx=16)
    rv_tv = ttk.Treeview(c3, style="G.Treeview", height=6,
                         columns=("phone", "name", "camp", "score", "reason"), show="headings")
    for k, t, w in (("phone", "SĐT", 130), ("name", "Khách", 170), ("camp", "Chiến dịch", 160), ("score", "Điểm", 60),
                    ("reason", "Claude nói", 420)):
        rv_tv.heading(k, text=t)
        rv_tv.column(k, width=w, anchor="center" if k == "score" else "w")
    rv_tv.pack(fill="x", padx=16, pady=(8, 6))
    rv_tv.bind("<<TreeviewSelect>>", lambda _e: show_call())
    detail = ctk.CTkFrame(c3, fg_color="transparent")
    detail.pack(fill="x", padx=16, pady=(0, 14))

    # ================================================= Chạy / dừng
    def set_state(s):
        on_ui(lambda: state_lbl.configure(text=s))

    def claude_error(e):
        on_ui(lambda: msg.configure(text=f"⚠ Claude lỗi: {e}. Bấm \"🔑 Đăng nhập Claude\" ở thanh bên nếu hết phiên.",
                                    text_color="#DC2626"))

    def start():
        if st["eng"] is not None:
            return
        try:
            st["eng"] = G.start_auto_engine(log, set_state, claude_error)
            msg.configure(text="Đã bật chế độ tự động.", text_color="#16A34A")
        except Exception as e:
            on_var.set(False)
            G.write_auto(enabled=False)
            msg.configure(text=f"Chưa bật được: {e}", text_color="#DC2626")

    def stop():
        eng, st["eng"] = st["eng"], None
        if eng is not None:
            eng.stop.set()
            state_lbl.configure(text="Đang dừng (làm nốt việc đang dở)...")

    def toggle_auto():
        G.write_auto(enabled=bool(on_var.get()))
        if on_var.get() and boot_var.get():
            bg(lambda: G.set_startup(True))
        start() if on_var.get() else stop()

    def toggle_boot():
        G.write_auto(startup=bool(boot_var.get()))
        bg(lambda: G.set_startup(bool(boot_var.get())))

    # ================================================= Robot
    def ucall_account():
        import robot_ucall
        email0, _ = robot_ucall.read_login()
        win = ctk.CTkToplevel(root)
        win.title("Tài khoản UCall")
        win.geometry("440x260")
        win.transient(root)
        win.grab_set()
        ctk.CTkLabel(win, text="Robot dùng tài khoản này để tự đăng nhập lại UCall khi hết phiên.\n"
                     "Mật khẩu cất trong kho mật khẩu của Windows, không ghi ra file.",
                     font=F(12), justify="left", wraplength=400).pack(fill="x", padx=18, pady=(16, 8))
        e1 = ctk.CTkEntry(win, placeholder_text="Email đăng nhập UCall", height=34)
        e1.pack(fill="x", padx=18, pady=4)
        if email0:
            e1.insert(0, email0)
        e2 = ctk.CTkEntry(win, placeholder_text="Mật khẩu", show="•", height=34)
        e2.pack(fill="x", padx=18, pady=4)

        def save():
            if not e1.get().strip() or not e2.get():
                return
            try:
                robot_ucall.save_login(e1.get().strip(), e2.get())
                msg.configure(text="✓ Đã lưu tài khoản UCall cho robot.", text_color="#16A34A")
            except Exception as e:
                msg.configure(text=f"Không lưu được: {e}", text_color="#DC2626")
            win.grab_release()
            win.destroy()
        ctk.CTkButton(win, text="Lưu", height=36, font=F(13, "bold"), command=save).pack(pady=12)

    def open_robot_browser():
        import robot_ucall
        msg.configure(text="Đang mở trình duyệt của robot. Sếp đăng nhập UCall, đăng nhập xong cửa sổ tự đóng.",
                      text_color=MUTED)

        def work():
            pw, ctx = robot_ucall.open_for_manual_login(G.ROBOT_PROFILE)
            try:
                return robot_ucall.wait_logged_in(ctx)
            finally:
                robot_ucall.close_browser(pw, ctx)

        def done(r):
            if r == "ok":
                msg.configure(text="✓ Robot đã đăng nhập UCall, cửa sổ đã tự đóng. Robot dùng được rồi.",
                              text_color="#16A34A")
            else:
                msg.configure(text="Đã đóng trình duyệt robot (chưa thấy đăng nhập xong).", text_color=MUTED)
        bg(work, done)

    def robot_now():
        def work():
            store = G.auto_store()
            v, ver = store.kv().get("robot") or ({}, 0)
            v = dict(v or {}, at=0)
            store.kv_put("robot", v, ver)
        bg(work, lambda _r: msg.configure(text="Robot sẽ lấy cuộc mới ở lượt kế tiếp (trong vòng 1 phút nếu đang bật).",
                                          text_color="#16A34A"))

    # ================================================= Chiến dịch
    def sel_campaign():
        s = camp_tv.selection()
        return s[0] if s else None

    def load_campaigns(done=None):
        def work():
            kv = G.auto_store().kv()
            st["crm_files"] = ((kv.get("crm_files") or ({}, 0))[0] or {}).get("files") or {}
            return kv.get("campaigns") or ({}, 0)

        def fill(res):
            st["camps"], st["camps_ver"] = (res[0] or {}), res[1]
            fill_campaigns()
            if done:
                done()
        bg(work, fill, lambda e: msg.configure(text=f"Chưa đọc được danh sách chiến dịch: {e}", text_color="#DC2626"))

    def fill_campaigns():
        eng = st["eng"]
        camp_tv.delete(*camp_tv.get_children())
        for cid, c in st["camps"].items():
            if c.get("deleted"):
                continue
            cnt = eng.counts(cid) if eng else {}
            busy = sum(cnt.get(s, 0) for s in (T.S_NEW, T.S_HEARING, T.S_HEARD, T.S_SCORING, T.S_PUSH))
            err = sum(cnt.get(s, 0) for s in (T.S_ERR_DL, T.S_ERR_CL, T.S_ERR_PUSH))
            camp_tv.insert("", "end", iid=cid, values=(
                c.get("name") or cid, "✓" if c.get("enabled", True) else "–",
                (c.get("tab") or "Leads") + " · " + (c.get("sheet_id") or "chưa có")[:16],
                busy if eng else "–", cnt.get(T.S_REVIEW, "–"), cnt.get(T.S_DONE, "–"), err if eng else "–"))

    # ================================================= Quy tắc
    def rules_editor(parent, values, enabled=True):
        """Vẽ các ô quy tắc (T.RULE_LABELS) vào parent; trả hàm đọc giá trị."""
        getters = {}
        for key, label, kind in T.RULE_LABELS:
            row = ctk.CTkFrame(parent, fg_color="transparent")
            row.pack(fill="x", padx=6, pady=3)
            ctk.CTkLabel(row, text=label, font=F(12), anchor="w").pack(side="left")
            v = values.get(key, T.DEFAULT_RULES[key])
            if kind == "bool":
                var = tk.BooleanVar(value=bool(v))
                ctk.CTkSwitch(row, text="", variable=var, width=46).pack(side="right")
                getters[key] = var.get
            elif kind == "int":
                e = ctk.CTkEntry(row, width=80, height=30)
                e.insert(0, str(v))
                e.pack(side="right")
                getters[key] = (lambda e=e: int(float(e.get().strip() or 0)))
            else:
                box = ctk.CTkFrame(row, fg_color="transparent")
                box.pack(side="right")
                vs = {}
                for sc in range(4):
                    vs[sc] = tk.BooleanVar(value=sc in (v or []))
                    ctk.CTkCheckBox(box, text=str(sc), variable=vs[sc], width=48).pack(side="left")
                getters[key] = (lambda vs=vs: [sc for sc in range(4) if vs[sc].get()])
        return lambda: {k: g() for k, g in getters.items()}

    def edit_rules():
        win = ctk.CTkToplevel(root)
        win.title("Quy tắc chung")
        win.geometry("640x470")
        win.transient(root)
        win.grab_set()
        ctk.CTkLabel(win, text="Quy tắc chung cho mọi chiến dịch", font=F(15, "bold"), anchor="w").pack(
            fill="x", padx=18, pady=(14, 0))
        ctk.CTkLabel(win, text="Thang điểm: " + " · ".join(f"{s} {t}" for s, t in T.SCORE_SCALE) +
                     "\nChiến dịch nào cần khác thì bật \"Quy tắc riêng\" trong cài đặt chiến dịch. "
                     "Hai máy dùng chung bảng này.", font=F(11), text_color=MUTED, anchor="w", justify="left",
                     wraplength=600).pack(fill="x", padx=18, pady=(2, 8))
        box = ctk.CTkFrame(win)
        box.pack(fill="both", expand=True, padx=14, pady=4)
        info = ctk.CTkLabel(win, text="Đang tải...", font=F(12), text_color=MUTED)
        info.pack(fill="x", padx=18)
        holder = {}

        def loaded(res):
            v, ver = res
            holder["ver"] = ver
            holder["get"] = rules_editor(box, T.merge_rules(v))
            info.configure(text="")

        def save():
            if "get" not in holder:
                return
            try:
                val = holder["get"]()
            except ValueError:
                info.configure(text="Ô số phải là số.", text_color="#DC2626")
                return

            def work():
                store = G.auto_store()
                for _ in range(4):
                    _v, ver = store.kv().get("rules") or ({}, 0)
                    won, _ = store.kv_put("rules", val, ver)
                    if won:
                        return True
                raise RuntimeError("máy kia đang sửa cùng lúc, thử lại")

            def done(_r):
                msg.configure(text="✓ Đã lưu quy tắc chung. Áp dụng cho các cuộc chấm/đẩy từ giờ.",
                              text_color="#16A34A")
                win.grab_release()
                win.destroy()
            bg(work, done, lambda e: info.configure(text=f"Chưa lưu được: {e}", text_color="#DC2626"))
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=10)
        ctk.CTkButton(bar, text="💾  Lưu", width=120, height=36, font=F(13, "bold"), command=save).pack(side="right")
        ctk.CTkButton(bar, text="Huỷ", width=90, height=36, fg_color="transparent", border_width=1,
                      text_color=("#0F172A", "#E2E8F0"),
                      command=lambda: (win.grab_release(), win.destroy())).pack(side="right", padx=8)
        bg(lambda: G.auto_store().kv().get("rules") or ({}, 0), loaded,
           lambda e: info.configure(text=f"Chưa đọc được: {e}", text_color="#DC2626"))

    # ================================================= File CRM
    def crm_manager():
        win = ctk.CTkToplevel(root)
        win.title("File CRM")
        win.geometry("980x600")
        win.transient(root)
        ctk.CTkLabel(win, text="File CRM (Google Sheet)", font=F(15, "bold"), anchor="w").pack(fill="x", padx=18,
                                                                                            pady=(14, 0))
        ctk.CTkLabel(win, text="Danh sách file Sheet để chọn khi cài chiến dịch. Thêm tay bằng link, hoặc tự đồng bộ từ "
                     "một thư mục Drive (30 phút/lần khi chế độ tự động đang chạy). Hai máy dùng chung.",
                     font=F(11), text_color=MUTED, anchor="w", justify="left", wraplength=940).pack(fill="x", padx=18)
        top = ctk.CTkFrame(win, fg_color="transparent")
        top.pack(fill="x", padx=16, pady=8)
        ctk.CTkLabel(top, text="Thư mục Drive:", font=F(12, "bold")).pack(side="left")
        folder_e = ctk.CTkEntry(top, width=420, height=32, placeholder_text="Dán link thư mục drive.google.com/drive/folders/...")
        folder_e.pack(side="left", padx=6)
        auto_v = tk.BooleanVar(value=True)
        ctk.CTkSwitch(top, text="Tự đồng bộ", variable=auto_v, font=F(12)).pack(side="left", padx=6)
        sync_b = ctk.CTkButton(top, text="⟳  Đồng bộ ngay", width=130, height=32, font=F(12, "bold"),
                               command=lambda: do_sync())
        sync_b.pack(side="left", padx=4)
        cols = ("name", "tab", "src", "camps", "stats")
        tv = ttk.Treeview(win, columns=cols, show="headings", height=12)
        for c_, t_, w_ in (("name", "Tên file", 330), ("tab", "Tab", 80), ("src", "Nguồn", 110),
                           ("camps", "Chiến dịch dùng", 200), ("stats", "Trên Sheet (điểm 0/1/2/3 · tổng)", 230)):
            tv.heading(c_, text=t_)
            tv.column(c_, width=w_, anchor="w")
        tv.pack(fill="both", expand=True, padx=16, pady=4)
        info = ctk.CTkLabel(win, text="Đang tải...", font=F(12), text_color=MUTED, anchor="w")
        info.pack(fill="x", padx=18)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=10)
        data = {"v": {}}

        def fill(v):
            data["v"] = v or {}
            if v.get("folder_id") and not folder_e.get().strip():
                folder_e.insert(0, f"https://drive.google.com/drive/folders/{v['folder_id']}")
            auto_v.set(v.get("auto_sync", True))
            tv.delete(*tv.get_children())
            used = {}
            for cid, c in (st.get("camps") or {}).items():
                if c.get("sheet_id"):
                    used.setdefault(c["sheet_id"], []).append(c.get("name") or cid)
            for sid, f in sorted((v.get("files") or {}).items(), key=lambda kv: kv[1].get("name", "")):
                stt = f.get("stats") or {}
                by = stt.get("by_score") or {}
                stats = (f"{by.get('0', 0)}/{by.get('1', 0)}/{by.get('2', 0)}/{by.get('3', 0)} · {stt.get('total', 0)}"
                         if stt else "–")
                src = "Thư mục Drive" + (" (đã mất)" if f.get("missing") else "") if f.get("source") == "drive" else "Thêm tay"
                tv.insert("", "end", iid=sid, values=(f.get("name") or sid, f.get("tab") or "Leads", src,
                                                       ", ".join(used.get(sid, [])) or "–", stats))
            info.configure(text=(f"{len(v.get('files') or {})} file · đồng bộ lần cuối {v.get('synced_at', '–')[:16]}"),
                           text_color=MUTED)

        def load():
            bg(lambda: (G.auto_store().kv().get("crm_files") or ({}, 0))[0] or {}, fill,
               lambda e: info.configure(text=f"Chưa đọc được: {e}", text_color="#DC2626"))

        def do_sync():
            fid = T.folder_id_from(folder_e.get())
            if not fid:
                info.configure(text="Dán link thư mục Drive trước.", text_color="#DC2626")
                return
            sync_b.configure(state="disabled", text="Đang đồng bộ...")

            def work():
                store = G.auto_store()
                v = T.sync_crm_files(store, fid)
                if v.get("auto_sync", True) != bool(auto_v.get()):
                    v = T.update_crm_files(store, lambda d: dict(d, auto_sync=bool(auto_v.get())))
                return v

            def done(v):
                sync_b.configure(state="normal", text="⟳  Đồng bộ ngay")
                fill(v)
                info.configure(text=f"✓ Đã đồng bộ: {len(v.get('files') or {})} file.", text_color="#16A34A")

            def err(e):
                sync_b.configure(state="normal", text="⟳  Đồng bộ ngay")
                info.configure(text=f"Đồng bộ lỗi: {e}", text_color="#DC2626")
            bg(work, done, err)

        def add_manual():
            d = ctk.CTkInputDialog(title="Thêm file CRM", text="Dán link Google Sheet (docs.google.com/spreadsheets/...):")
            link = (d.get_input() or "").strip()
            sid = G.sheet_id_from(link)
            if not sid:
                return
            d2 = ctk.CTkInputDialog(title="Thêm file CRM", text="Tên tab để ghi (mặc định Leads):")
            tab = (d2.get_input() or "").strip() or "Leads"

            def fn(v):
                v["files"][sid] = dict(v["files"].get(sid) or {}, name=(v["files"].get(sid) or {}).get("name") or sid,
                                       tab=tab, source=(v["files"].get(sid) or {}).get("source") or "tay")
                return v

            def work():
                store = G.auto_store()
                v = T.update_crm_files(store, fn)
                try:      # lấy tên file + thống kê luôn
                    stt = store.crm_stats(sid, tab)
                    v = T.update_crm_files(store, lambda x: (x["files"][sid].update(stats=stt, stats_at=T.now_iso()), x)[1])
                except Exception as e:
                    raise RuntimeError(f"Đã thêm, nhưng chưa đọc được Sheet (kiểm tra link/tab): {e}")
                return v
            bg(work, fill, lambda e: (info.configure(text=str(e), text_color="#DC2626"), load()))

        def sel():
            s_ = tv.selection()
            return s_[0] if s_ else None

        def edit_tab():
            sid = sel()
            if not sid:
                return
            d = ctk.CTkInputDialog(title="Đổi tab", text="Tên tab để ghi:")
            tab = (d.get_input() or "").strip()
            if tab:
                bg(lambda: T.update_crm_files(G.auto_store(), lambda v: (v["files"][sid].update(tab=tab), v)[1]), fill)

        def stats():
            ids = list(tv.selection()) or list(tv.get_children())
            info.configure(text=f"Đang đọc {len(ids)} Sheet...", text_color=MUTED)

            def work():
                store = G.auto_store()
                files = (data["v"].get("files") or {})
                got = {}
                for sid in ids:
                    try:
                        got[sid] = store.crm_stats(sid, (files.get(sid) or {}).get("tab") or "Leads")
                    except Exception as e:
                        got[sid] = {"error": str(e)}

                def fn(v):
                    for sid, stt in got.items():
                        if sid in v["files"] and "error" not in stt:
                            v["files"][sid].update(stats=stt, stats_at=T.now_iso())
                    return v
                return T.update_crm_files(store, fn), got

            def done(res):
                v, got = res
                fill(v)
                bad = [k for k, x in got.items() if "error" in x]
                info.configure(text=(f"✓ Đã cập nhật thống kê {len(got) - len(bad)} file" +
                                     (f", lỗi {len(bad)} file (sai tab?)" if bad else "")),
                               text_color="#DC2626" if bad else "#16A34A")
            bg(work, done, lambda e: info.configure(text=f"Lỗi: {e}", text_color="#DC2626"))

        def open_sheet():
            sid = sel()
            if sid:
                if hasattr(os, "startfile"):
                    os.startfile(f"https://docs.google.com/spreadsheets/d/{sid}/edit")
                else:
                    import webbrowser
                    webbrowser.open(f"https://docs.google.com/spreadsheets/d/{sid}/edit")

        def remove():
            sid = sel()
            if not sid or not mb.askyesno("File CRM", "Bỏ file này khỏi danh sách? (file trên Drive giữ nguyên)"):
                return
            bg(lambda: T.update_crm_files(G.auto_store(), lambda v: (v["files"].pop(sid, None), v)[1]), fill)

        for t_, f_, c_ in (("＋  Thêm tay", add_manual, ACCENT), ("✎  Đổi tab", edit_tab, "#475569"),
                           ("📊  Cập nhật thống kê", stats, "#7C3AED"), ("↗  Mở Sheet", open_sheet, "#475569"),
                           ("✕  Bỏ khỏi danh sách", remove, "#B91C1C")):
            ctk.CTkButton(bar, text=t_, width=150, height=34, font=F(12, "bold"), fg_color=c_,
                          command=f_).pack(side="left", padx=(0, 8))
        ctk.CTkButton(bar, text="Đóng", width=90, height=34, fg_color="transparent", border_width=1,
                      text_color=("#0F172A", "#E2E8F0"), command=win.destroy).pack(side="right")
        tv.bind("<Double-1>", lambda _e: open_sheet())
        load()

    def save_campaign(cid, data, done):
        def work():
            store = G.auto_store()
            for _ in range(4):
                v, ver = store.kv().get("campaigns") or ({}, 0)
                v = dict(v or {})
                if data is None:
                    v.pop(cid, None)
                else:
                    v[cid] = data
                won, _ = store.kv_put("campaigns", v, ver)
                if won:
                    return v
            raise RuntimeError("máy kia đang sửa cùng lúc, thử lại")
        bg(work, lambda v: (st.update(camps=v), fill_campaigns(), done()))

    def edit_campaign(cid):
        c = dict(st["camps"].get(cid) or {}) if cid else {"enabled": True, "tab": "Leads", "model": "sonnet"}
        win = ctk.CTkToplevel(root)
        win.title("Chiến dịch")
        win.geometry("720x760")
        win.transient(root)
        win.grab_set()
        fr = ctk.CTkScrollableFrame(win, fg_color="transparent")
        fr.pack(fill="both", expand=True, padx=12, pady=8)
        fields = {}

        def row(label, key, hint="", width=None):
            ctk.CTkLabel(fr, text=label, font=F(12, "bold"), anchor="w").pack(fill="x", padx=6, pady=(8, 0))
            if hint:
                ctk.CTkLabel(fr, text=hint, font=F(11), text_color=MUTED, anchor="w", justify="left",
                             wraplength=640).pack(fill="x", padx=6)
            e = ctk.CTkEntry(fr, height=32)
            e.pack(fill="x", padx=6, pady=2)
            e.insert(0, str(c.get(key, "") or ""))
            fields[key] = e
        row("Tên chiến dịch", "name")
        row("Link trang báo cáo chiến dịch trên UCall", "report_url",
            "Mở chiến dịch trên app.ucall.vn, vào Báo cáo › Chi tiết, chép link trên thanh địa chỉ (…/report/detail) dán vào đây.")
        ctk.CTkLabel(fr, text="File CRM (Google Sheet)", font=F(12, "bold"), anchor="w").pack(fill="x", padx=6,
                                                                                             pady=(8, 0))
        ctk.CTkLabel(fr, text="Chọn trong danh sách File CRM, hoặc dán link Sheet vào ô.", font=F(11),
                     text_color=MUTED, anchor="w").pack(fill="x", padx=6)
        crm_files = st.get("crm_files") or {}
        crm_names = {f"{f.get('name') or sid}": sid for sid, f in crm_files.items()}
        sheet_cb = ctk.CTkComboBox(fr, values=list(crm_names) or ["(chưa có file, bấm 📄 File CRM để thêm)"], height=32)
        sheet_cb.pack(fill="x", padx=6, pady=2)
        cur_name = next((n for n, sid in crm_names.items() if sid == c.get("sheet_id")), None)
        sheet_cb.set(cur_name or (f"https://docs.google.com/spreadsheets/d/{c['sheet_id']}" if c.get("sheet_id") else ""))

        class _SheetField:
            @staticmethod
            def get():
                t = sheet_cb.get().strip()
                return f"https://docs.google.com/spreadsheets/d/{crm_names[t]}" if t in crm_names else t
        fields["sheet_link"] = _SheetField

        def on_sheet(choice):
            sid = crm_names.get(choice)
            if sid and "tab" in fields:
                fields["tab"].delete(0, "end")
                fields["tab"].insert(0, (crm_files.get(sid) or {}).get("tab") or "Leads")
        sheet_cb.configure(command=on_sheet)
        row("Tên tab trong Sheet", "tab")
        row("CampaignID ghi vào Sheet khi thêm dòng mới", "campaign_code", "Ví dụ VCVHTelesale. Để trống thì không ghi.")
        row("TenChienDich ghi vào Sheet khi thêm dòng mới", "campaign_label", "Ví dụ Voucher_Vinhomes.")
        ctk.CTkLabel(fr, text="Kịch bản (gợi ý cho máy nghe)", font=F(12, "bold"), anchor="w").pack(fill="x", padx=6,
                                                                                                    pady=(8, 0))
        scripts = ["(không dùng)"] + G.list_scripts()
        sc = ctk.CTkComboBox(fr, values=scripts, height=32)
        sc.set(c.get("script") or "(không dùng)")
        sc.pack(fill="x", padx=6, pady=2)
        ctk.CTkLabel(fr, text="Hướng dẫn chấm riêng cho chiến dịch (thang 0–3 cố định)", font=F(12, "bold"),
                     anchor="w").pack(fill="x", padx=6, pady=(8, 0))
        ctk.CTkLabel(fr, text="\n".join(f"{s}: {t}" for s, t in T.SCORE_SCALE), font=F(11), text_color=MUTED,
                     anchor="w", justify="left").pack(fill="x", padx=6)
        pr = ctk.CTkTextbox(fr, height=120, font=F(12))
        pr.pack(fill="x", padx=6, pady=2)
        pr.insert("1.0", c.get("prompt") or "")
        md = ctk.CTkComboBox(fr, values=["sonnet", "haiku", "opus"], height=32)
        md.set(c.get("model") or "sonnet")
        ctk.CTkLabel(fr, text="Model Claude", font=F(12, "bold"), anchor="w").pack(fill="x", padx=6, pady=(8, 0))
        md.pack(fill="x", padx=6, pady=2)
        own = tk.BooleanVar(value=bool(c.get("rules")))
        ctk.CTkSwitch(fr, text="Quy tắc riêng cho chiến dịch này (tắt = theo Quy tắc chung)", variable=own,
                      font=F(12, "bold")).pack(anchor="w", padx=6, pady=(12, 2))
        rbox = ctk.CTkFrame(fr)
        rbox.pack(fill="x", padx=6, pady=2)
        base = {k: c[k] for k in ("min_call_sec", "min_answers") if c.get(k)}
        get_rules = rules_editor(rbox, T.merge_rules(c.get("_rules") or {}, base, c.get("rules")))
        en = tk.BooleanVar(value=c.get("enabled", True))
        ctk.CTkSwitch(fr, text="Đang theo dõi chiến dịch này", variable=en, font=F(12)).pack(anchor="w", padx=6,
                                                                                             pady=10)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=10)

        def close():
            win.grab_release()
            win.destroy()

        def save():
            name = fields["name"].get().strip()
            if not name:
                mb.showwarning("Chiến dịch", "Sếp đặt tên chiến dịch.")
                return
            new_id = cid or ("cd-" + uuid.uuid4().hex[:8])
            script = sc.get() if sc.get() != "(không dùng)" else ""
            stext = ""
            if script and os.path.exists(G.script_path(script)):
                stext = open(G.script_path(script), encoding="utf-8-sig").read()

            try:
                own_rules = get_rules() if own.get() else None
            except ValueError:
                mb.showwarning("Chiến dịch", "Ô số trong quy tắc phải là số.")
                return
            data = dict(c, id=new_id, name=name, report_url=fields["report_url"].get().strip(),
                        sheet_id=G.sheet_id_from(fields["sheet_link"].get()), tab=fields["tab"].get().strip() or "Leads",
                        campaign_code=fields["campaign_code"].get().strip(),
                        campaign_label=fields["campaign_label"].get().strip(), rules=own_rules,
                        min_call_sec=0, min_answers=0, script=script, script_text=stext,
                        prompt=pr.get("1.0", "end").strip(), model=md.get(), enabled=bool(en.get()))
            data.pop("sheet_link", None)
            data.pop("_rules", None)
            data.pop("only_reply", None)
            save_campaign(new_id, data, close)
        ctk.CTkButton(bar, text="💾  Lưu", width=120, height=36, font=F(13, "bold"), command=save).pack(side="right")
        ctk.CTkButton(bar, text="Huỷ", width=90, height=36, fg_color="transparent", border_width=1,
                      text_color=("#334155", "#E2E8F0"), command=close).pack(side="right", padx=8)
        if cid:
            def remove():
                if mb.askyesno("Chiến dịch", "Xoá chiến dịch này khỏi danh sách theo dõi? (Sheet CRM không bị đụng)"):
                    save_campaign(cid, None, close)
            ctk.CTkButton(bar, text="Xoá", width=80, height=36, fg_color="#DC2626", hover_color="#B91C1C",
                          command=remove).pack(side="left")

    # ================================================= Cuộc chờ nghe
    def review_rows():
        eng = st["eng"]
        if not eng:
            return []
        with eng.lock:
            rows = [r for r in eng.cache.values()
                    if r["status"] == T.S_REVIEW or (r["data"].get("need_review") and not r["data"].get("reviewed")
                                                      and r["status"] == T.S_DONE)]
        rows.sort(key=lambda r: r["data"].get("called_at") or "")
        return rows

    def fill_review():
        keep = rv_tv.selection()
        rv_tv.delete(*rv_tv.get_children())
        for r in review_rows():
            d = r["data"]
            camp = st["camps"].get(r["campaign_id"], {})
            rv_tv.insert("", "end", iid=r["call_id"], values=(
                d.get("phone", ""), d.get("name", ""), camp.get("name", r["campaign_id"]), d.get("score", ""),
                (d.get("reason") or "")[:120]))
        if keep and rv_tv.exists(keep[0]):
            rv_tv.selection_set(keep[0])

    def show_call():
        for w in detail.winfo_children():
            w.destroy()
        s = rv_tv.selection()
        eng = st["eng"]
        if not s or not eng or s[0] not in eng.cache:
            return
        r = eng.cache[s[0]]
        d = r["data"]
        st["sel"] = r["call_id"]
        entries = {}
        if d.get("full_url"):
            ctk.CTkButton(detail, text="▶  Nghe cả cuộc", width=140, height=30, font=F(12),
                          command=lambda u=d["full_url"]: play(u)).pack(anchor="w", pady=(4, 6))
        for s_ in d.get("steps") or []:
            n = s_["name"]
            line = ctk.CTkFrame(detail, fg_color="transparent")
            line.pack(fill="x", pady=2)
            ctk.CTkButton(line, text="▶", width=36, height=30, command=lambda u=s_["url"]: play(u)).pack(side="left")
            heard = (d.get("heard") or {}).get(n) or {}
            guess = (d.get("guess") or {}).get(n, "")
            txt = f"{n}: {heard.get('text', '')}" + (f"   (Claude đoán: {guess})" if guess else "") \
                + (f"   ⚠ {heard.get('flag')}" if heard.get("flag") else "")
            ctk.CTkLabel(line, text=txt, font=F(12), anchor="w", width=520, wraplength=520,
                         justify="left").pack(side="left", padx=8)
            e = ctk.CTkEntry(line, height=30, placeholder_text="Khách thực sự nói... (trống = máy nghe đúng)")
            e.pack(side="left", fill="x", expand=True)
            if (d.get("fixed") or {}).get(n):
                e.insert(0, d["fixed"][n])
            entries[n] = (e, heard.get("text", ""))
        bar = ctk.CTkFrame(detail, fg_color="transparent")
        bar.pack(fill="x", pady=(8, 0))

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
            cid = r["call_id"]
            bg(lambda: eng.save_review(cid, fixes),
               lambda ok: (msg.configure(text="✓ Đã lưu, Claude sẽ chấm lại rồi ghi lên Sheet." if ok else
                                         "Cuộc này vừa đổi ở máy kia, sếp bấm lại.",
                                         text_color="#16A34A" if ok else "#DC2626"), fill_review(), clear()))
        ctk.CTkButton(bar, text="💾  Lưu và chấm lại", width=170, height=34, font=F(12, "bold"),
                      command=save).pack(side="left")
        ctk.CTkButton(bar, text="Máy nghe đúng hết", width=150, height=34, font=F(12), fg_color="#475569",
                      command=lambda: ([e.delete(0, "end") for e, _ in entries.values()], save())).pack(side="left",
                                                                                                      padx=8)

    def clear():
        for w in detail.winfo_children():
            w.destroy()

    def play(url):
        def work():
            G.play_url(url, lambda m: None)
        threading.Thread(target=work, daemon=True).start()

    # ================================================= Làm mới định kỳ
    def tick():
        eng = st["eng"]
        if eng is not None:
            c = eng.counts()
            count_lbl.configure(text=(f"Mới {c[T.S_NEW]} · đang nghe {c[T.S_HEARING]} · chờ chấm {c[T.S_HEARD]} · "
                                      f"chờ ghi {c[T.S_PUSH]} · chờ sếp nghe {c[T.S_REVIEW]} · đã ghi {c[T.S_DONE]} · "
                                      f"lỗi {c[T.S_ERR_DL] + c[T.S_ERR_CL] + c[T.S_ERR_PUSH]}"))
            if pg.winfo_ismapped():
                fill_campaigns()
                if not detail.winfo_children():
                    fill_review()
            if eng.thread is not None and not eng.thread.is_alive():
                st["eng"] = None
        root.after(5000, tick)

    # ================================================= Nút cập nhật phiên bản
    side = ui["side"]
    ver_lbl = ctk.CTkLabel(side, text=f"Bản {G.APP_VERSION}", font=F(11), text_color="#64748B")
    ver_lbl.pack(side="bottom", anchor="w", padx=20, pady=(0, 2))
    upd_btn = ctk.CTkButton(side, text="⬆  Kiểm tra cập nhật", height=34, font=F(12, "bold"), fg_color="#334155",
                            hover_color="#475569", command=lambda: update_click())
    upd_btn.pack(side="bottom", fill="x", padx=16, pady=(0, 6))

    UPD_STEPS = ["Kiểm tra bản mới trên máy chủ", "Tải gói cập nhật", "Kiểm tra gói (mã kiểm tra, cú pháp)",
                 "Sao lưu bản đang chạy và thay file", "Mở lại phần mềm"]

    def check_update(silent=True, then=None):
        def work():
            return T.check_release(G.auto_store(), G.APP_VERSION)

        def done(rel):
            st["rel"] = rel
            if rel:
                upd_btn.configure(text=f"⬆  Cập nhật bản {rel.get('version')}", fg_color="#EA580C",
                                  hover_color="#C2410C")
            else:
                upd_btn.configure(text="⬆  Kiểm tra cập nhật", fg_color="#334155", hover_color="#475569")
            if then:
                then(rel)
        bg(work, done, (lambda e: then(e) if then else None))

    def update_click():
        """Hộp cập nhật có các bước và thanh tiến trình, báo rõ từng bước."""
        win = ctk.CTkToplevel(root)
        win.title("Cập nhật phiên bản")
        win.geometry("480x380")
        win.transient(root)
        win.grab_set()
        head = ctk.CTkLabel(win, text=f"Đang dùng bản {G.APP_VERSION}", font=F(15, "bold"), anchor="w")
        head.pack(fill="x", padx=20, pady=(16, 4))
        bar = ctk.CTkProgressBar(win, height=10)
        bar.pack(fill="x", padx=20, pady=6)
        bar.set(0)
        rows = []
        for t in UPD_STEPS:
            l = ctk.CTkLabel(win, text="○  " + t, font=F(12), anchor="w", text_color=MUTED)
            l.pack(fill="x", padx=24, pady=1)
            rows.append(l)
        note = ctk.CTkLabel(win, text="", font=F(12), anchor="w", justify="left", wraplength=430)
        note.pack(fill="x", padx=20, pady=(8, 4))
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=20, pady=10, side="bottom")

        def close():
            try:
                win.grab_release()
                win.destroy()
            except Exception:
                pass

        def mark(i, state):
            icon, color = {"run": ("✱", "#2563EB"), "ok": ("✓", "#16A34A"), "err": ("✗", "#DC2626"),
                           "todo": ("○", MUTED)}[state]
            rows[i].configure(text=f"{icon}  {UPD_STEPS[i]}", text_color=color)
            done_n = sum(1 for r in rows if r.cget("text").startswith("✓"))
            bar.set(done_n / len(UPD_STEPS))

        def fail(i, e):
            mark(i, "err")
            note.configure(text=f"Chưa cập nhật được: {e}\nBản đang chạy giữ nguyên.", text_color="#DC2626")
            ctk.CTkButton(btns, text="Đóng", width=100, command=close).pack(side="right")

        def checked(rel):
            if isinstance(rel, Exception):
                fail(0, rel)
                return
            mark(0, "ok")
            if not rel:
                for i in range(1, len(UPD_STEPS)):
                    rows[i].pack_forget()
                bar.set(1)
                note.configure(text=f"Đang dùng bản mới nhất ({G.APP_VERSION}).", text_color="#16A34A")
                ctk.CTkButton(btns, text="Đóng", width=100, command=close).pack(side="right")
                return
            head.configure(text=f"Có bản mới {rel.get('version')} (đang dùng {G.APP_VERSION})")
            note.configure(text=(rel.get("notes") or "") + "\n\nKịch bản, cài đặt, dữ liệu học giữ nguyên. "
                           "Việc đang dở sẽ làm tiếp sau khi mở lại.", text_color="#0F172A")
            if not os.environ.get("GHIAM_LAUNCHER"):
                fail(1, "bản đang chạy chưa có vỏ cập nhật (bản cũ), cần cài bản đầy đủ một lần")
                return

            def go():
                for w in btns.winfo_children():
                    w.destroy()
                win.protocol("WM_DELETE_WINDOW", lambda: None)      # đang thay file thì không cho đóng
                mark(1, "run")
                cur = {"i": 1}

                def prog(i):
                    def ui_():
                        if i == 1:
                            mark(1, "run")
                        elif i == 2:
                            mark(1, "ok"); mark(2, "run")
                        elif i == 3:
                            mark(2, "ok"); mark(3, "run")
                        elif i == 4:
                            mark(3, "ok"); mark(4, "run")
                        cur["i"] = min(i, 4)
                    q.put(("ui", ui_))

                def work():
                    return T.apply_release(G.auto_store(), rel, G.code_dir(), G.launcher_version(), prog)

                def done(text):
                    note.configure(text="Đã thay xong. Phần mềm đang mở lại...", text_color="#16A34A")
                    stop()

                    def restart():
                        subprocess.Popen([sys.executable] + [a for a in sys.argv[1:] if a != "--an"])
                        root.destroy()
                    root.after(1200, restart)

                def err(e):
                    win.protocol("WM_DELETE_WINDOW", close)
                    fail(cur["i"], e)
                bg(work, done, err)
            ctk.CTkButton(btns, text=f"⬆  Cập nhật lên {rel.get('version')}", width=180, height=36,
                          font=F(13, "bold"), fg_color="#EA580C", hover_color="#C2410C", command=go).pack(side="right")
            ctk.CTkButton(btns, text="Để sau", width=90, height=36, fg_color="transparent", border_width=1,
                          text_color=("#0F172A", "#E2E8F0"), command=close).pack(side="right", padx=8)

        mark(0, "run")
        check_update(silent=True, then=checked)

    def periodic_update_check():
        check_update(silent=True)
        root.after(6 * 3600 * 1000, periodic_update_check)

    # ================================================= Khởi động
    load_campaigns()
    if on_var.get():
        root.after(2000, start)
    root.after(4000, periodic_update_check)
    root.after(5000, tick)
    return {"stop": stop, "refresh": load_campaigns, "st": st, "edit_campaign": edit_campaign,
            "robot_now": robot_now, "edit_rules": edit_rules, "crm_manager": crm_manager,
            "ucall_account": ucall_account, "open_robot_browser": open_robot_browser}
