# -*- coding: utf-8 -*-
"""
Robot UCall: tự đăng nhập web app.ucall.vn, mở trang báo cáo chiến dịch, bấm Xuất Excel, tải file về.

File này được viết để AI sửa được khi UCall đổi giao diện: mọi chỗ "tìm nút / ô nhập" nằm trong
SELECTORS bên dưới. Khi robot lỗi, phần mềm lưu ảnh chụp + HTML trang vào APP\\robot_loi\\ rồi nhờ
Claude sửa SELECTORS / các hàm ở đây (xem tu_sua_bang_claude).

Mật khẩu UCall lưu trong kho mật khẩu của Windows (keyring), không ghi ra file.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time

ROBOT_VERSION = 1
LOGIN_URL = "https://app.ucall.vn/dashboard/login"
KEYRING_SERVICE = "GhiAm2Text-UCall"

# Có thể sửa khi UCall đổi giao diện. Mỗi mục là danh sách cách tìm, thử lần lượt.
SELECTORS = {
    "email": ["input[type=email]", "input[name=email]", "input[placeholder*='mail' i]"],
    "password": ["input[type=password]", "input[name=password]"],
    "login_button": ["button[type=submit]", "role=button[name=/^Đăng nhập$/]"],
    "logged_in_marker": ["text=/Chiến dịch Callbot|Xuất báo cáo|Tổng quan/"],
    # Trang báo cáo chiến dịch, dạng (xem 11/12/2026):
    # https://app.ucall.vn/dashboard/<công ty>/campaigns/call_v3/<id chiến dịch>/report/detail
    # Tab "Chi tiết", nút "Xuất báo cáo" góc phải trên bảng; bộ lọc trên trang (vd "Có phản hồi bot")
    # có thể ảnh hưởng file xuất.
    # (11/12: không xuất Excel nữa — UCall gửi báo cáo qua email. Robot đọc thẳng bảng, xem pull_leads.)
    "export_button": ["role=button[name=/Xuất báo cáo/i]", "text=/^\\s*Xuất báo cáo\\s*$/",
                      "role=button[name=/Xuất|Export|Tải xuống|Download/i]"],
    "export_confirm": ["role=button[name=/^(Xuất|Đồng ý|OK|Tải xuống|Xác nhận)$/i]"],
}


# ----------------------------------------------------------------- Mật khẩu
def save_login(email, password):
    import keyring
    keyring.set_password(KEYRING_SERVICE, "email", email)
    keyring.set_password(KEYRING_SERVICE, email, password)


def read_login():
    try:
        import keyring
        email = keyring.get_password(KEYRING_SERVICE, "email")
        if not email:
            return None, None
        return email, keyring.get_password(KEYRING_SERVICE, email)
    except Exception:
        return None, None


# ----------------------------------------------------------------- Trình duyệt
def _find(page, key, timeout=8000):
    """Thử lần lượt các cách tìm trong SELECTORS[key]; trả locator đầu tiên thấy được."""
    last = None
    per = max(1500, timeout // max(1, len(SELECTORS[key])))
    for sel in SELECTORS[key]:
        try:
            loc = page.locator(sel).first
            loc.wait_for(state="visible", timeout=per)
            return loc
        except Exception as e:
            last = e
    raise RuntimeError(f"Không thấy '{key}' trên trang {page.url} ({last})")


PROFILE_LOCK = threading.Lock()   # một hồ sơ trình duyệt chỉ mở được một lần (robot ngầm hoặc cửa sổ đăng nhập)


def open_browser(profile_dir, headless=True):
    """Mở trình duyệt có sẵn trên máy (Edge, rồi Chrome) với hồ sơ riêng của robot.
    Không dùng Chromium kèm Playwright (không đóng gói vào exe), trừ khi đặt GHIAM_CHROMIUM."""
    from playwright.sync_api import sync_playwright
    if not PROFILE_LOCK.acquire(timeout=1):
        raise RuntimeError("Robot đang dùng trình duyệt (đang đọc UCall). Chờ robot xong rồi thử lại.")
    pw = None
    try:
        pw = sync_playwright().start()
        kw = {"headless": headless, "accept_downloads": True, "locale": "vi-VN", "chromium_sandbox": True,
              "viewport": {"width": 1500, "height": 900}}
        exe = os.environ.get("GHIAM_CHROMIUM")
        tries = [{"executable_path": exe}] if exe else [{"channel": "msedge"}, {"channel": "chrome"}]
        errs = []
        for t in tries:
            try:
                ctx = pw.chromium.launch_persistent_context(profile_dir, **t, **kw)
                return pw, ctx
            except Exception as e:
                errs.append(f"{t.get('channel') or 'GHIAM_CHROMIUM'}: {str(e).splitlines()[0][:200]}")
        raise RuntimeError("Không mở được Microsoft Edge/Chrome cho robot. " + " | ".join(errs))
    except Exception:
        if pw is not None:
            try:
                pw.stop()
            except Exception:
                pass
        if PROFILE_LOCK.locked():
            PROFILE_LOCK.release()
        raise


def close_browser(pw, ctx):
    try:
        ctx.close()
    except Exception:
        pass
    try:
        pw.stop()
    except Exception:
        pass
    if PROFILE_LOCK.locked():
        PROFILE_LOCK.release()


def ensure_login(page, log=print):
    if "/login" not in page.url:
        return
    email, pw = read_login()
    if not email or not pw:
        raise RuntimeError("Chưa lưu tài khoản UCall. Vào trang Tự động, bấm \"Tài khoản UCall\" để nhập.")
    log("Robot UCall: phiên đăng nhập hết hạn, đang tự đăng nhập lại...")
    _find(page, "email").fill(email)
    _find(page, "password").fill(pw)
    _find(page, "login_button").click()
    page.wait_for_url(lambda u: "/login" not in u, timeout=30000)


REPORT_API_MARK = "customer_report/advance_filter"   # yêu cầu trang báo cáo tự gửi để vẽ bảng
PAGE_SIZE = 500                                      # UCall cho tối đa 500 dòng/lượt
OVERLAP_SEC = 120                                    # đọc lùi 2 phút qua mốc, trùng thì bỏ qua


def _iso(s):
    from datetime import datetime
    return datetime.fromisoformat(str(s).replace("Z", "+00:00").split("+")[0])


class RobotNeedsFix(RuntimeError):
    """Giao diện/dữ liệu UCall khác với robot biết -> nhờ Claude sửa robot. Lỗi khác (mạng, đăng nhập,
    trình duyệt) thì không sửa code."""


def pull_leads(report_url, profile_dir, fail_dir, moc=None, quality="REPLY", log=print, headless=True):
    """Lấy các cuộc mới trên bảng Chi tiết của trang báo cáo chiến dịch (không xuất Excel).

    Mở trang bằng phiên đăng nhập đã lưu, bắt yêu cầu advance_filter mà trang tự gửi, rồi
    gửi lại yêu cầu đó (cùng phiên) với cỡ trang 500. Bảng xếp "Bắt đầu lúc" mới nhất trước,
    nên đọc từ trang 1 và dừng khi gặp dòng cũ hơn (moc - 2 phút).
    Trả về (danh sách dòng gốc UCall, mốc mới = start_at lớn nhất hoặc moc cũ).
    """
    pw, ctx = open_browser(profile_dir, headless)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    try:
        def capture():
            with page.expect_request(lambda q: REPORT_API_MARK in q.url, timeout=60000) as rq:
                page.goto(report_url, timeout=60000)
            return rq.value
        def capture_checked():
            try:
                return capture()
            except Exception as e:
                if "/login" in page.url:
                    raise
                if "Timeout" in type(e).__name__ or "Timeout" in str(e):
                    raise RobotNeedsFix(f"Trang báo cáo không gửi yêu cầu {REPORT_API_MARK} như trước ({page.url})")
                raise
        try:
            req = capture_checked()
        except RobotNeedsFix:
            raise
        except Exception:
            if "/login" not in page.url:
                raise
            ensure_login(page, log)
            req = capture_checked()
        if "/login" in page.url:
            ensure_login(page, log)
            req = capture_checked()
        headers = {k: v for k, v in req.all_headers().items()
                   if not k.startswith(":") and k.lower() not in ("content-length", "host", "cookie")}
        api = req.url.split("?")[0]
        body = req.post_data or ('{"filter_groups":{"object":"callcampaigncustomer",'
                                 '"filter_type":"AND","groups":[]}}')
        cut = None
        if moc:
            from datetime import timedelta
            cut = _iso(moc) - timedelta(seconds=OVERLAP_SEC)
        rows, page_no, newest = [], 1, moc
        while True:
            q = f"page={page_no}&size={PAGE_SIZE}&quality={quality or ''}&employee__id=&labels__id=&intents="
            resp = ctx.request.post(api + "?" + q, headers=headers, data=body, timeout=120000)
            if not resp.ok:
                raise RuntimeError(f"UCall trả lỗi {resp.status}: {resp.text()[:200]}")
            data = resp.json()
            if not isinstance(data, dict) or "results" not in data:
                raise RobotNeedsFix(f"Dữ liệu bảng UCall đổi dạng: {str(data)[:200]}")
            results = data.get("results") or []
            stop = False
            for r in results:
                st = r.get("start_at")
                if not st:
                    continue
                if cut and _iso(st) < cut:
                    stop = True
                    break
                rows.append(r)
                if not newest or _iso(st) > _iso(newest):
                    newest = st
            if stop or not results or page_no >= int(data.get("page_count") or 1):
                break
            page_no += 1
        log(f"Robot UCall: {len(rows)} dòng từ mốc {moc or '(đầu)'}, đọc {page_no} trang.")
        return rows, newest
    except Exception:
        os.makedirs(fail_dir, exist_ok=True)
        save_failure(page, fail_dir)
        raise
    finally:
        close_browser(pw, ctx)


def row_to_call(r):
    """Dòng gốc UCall -> dict cuộc gọi cho tu_dong (chưa có call_id)."""
    steps = []
    for b in (r.get("call_results") or {}).values():
        if not isinstance(b, dict):
            continue
        url = ""
        for k in AUDIO_KEYS:
            v = b.get(k)
            if isinstance(v, str) and v.startswith("http"):
                url = v
                break
        if url:
            steps.append({"name": str(b.get("name") or "").strip() or "Bước", "url": url,
                          "ucall_text": str(b.get("text") or "").strip()})
    try:
        dur = float(r.get("duration") or 0)
    except Exception:
        dur = 0.0
    name = str(r.get("contact_name") or "").strip()
    if name == "-":
        name = ""
    return {"ucall_id": r.get("id"), "phone": r.get("phone_number") or "", "name": name,
            "called_at": r.get("start_at") or "", "duration": dur,
            "full_url": r.get("record") or "", "steps": steps}


# Tên trường chứa link ghi âm từng bước trong call_results (xem dữ liệu gốc khi UCall đổi)
AUDIO_KEYS = ("audio", "record", "audio_url", "record_url", "file", "url", "link")


def save_failure(page, out_dir):
    try:
        page.screenshot(path=os.path.join(out_dir, "loi.png"), full_page=True)
        with open(os.path.join(out_dir, "loi.html"), "w", encoding="utf-8") as f:
            f.write(page.content())
        with open(os.path.join(out_dir, "loi_url.txt"), "w", encoding="utf-8") as f:
            f.write(page.url)
    except Exception:
        pass


def wait_logged_in(ctx, timeout=900):
    """Chờ sếp đăng nhập trong cửa sổ robot. Thấy đã vào dashboard (rời trang /login) và ở yên
    3 giây thì trả "ok" để tự đóng; sếp tự đóng cửa sổ thì trả "closed"; quá giờ trả "timeout"."""
    t0 = time.time()
    ok_since = None
    while time.time() - t0 < timeout:
        pages = [p for p in ctx.pages if not p.is_closed()]
        if not pages:
            return "closed"
        page = pages[0]
        try:
            page.wait_for_timeout(1000)
            url = page.url
        except Exception:
            return "closed"
        if "app.ucall.vn/dashboard" in url and "/login" not in url:
            ok_since = ok_since or time.time()
            if time.time() - ok_since >= 3:
                return "ok"
        else:
            ok_since = None
    return "timeout"


def open_for_manual_login(profile_dir):
    """Mở cửa sổ trình duyệt (có giao diện) để sếp tự đăng nhập lần đầu / kiểm tra."""
    pw, ctx = open_browser(profile_dir, headless=False)
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto(LOGIN_URL)
    return pw, ctx


# ----------------------------------------------------------------- AI tự sửa robot
def tu_sua_bang_claude(app_dir, fail_dir, error, find_claude, claude_cmd, log=print, timeout=900):
    """Nhờ Claude Code (gói Max trên máy) sửa robot_ucall.py dựa trên ảnh chụp + HTML lúc lỗi.
    Sao lưu bản cũ trước; Claude chỉ được đọc/sửa trong thư mục làm việc tạm."""
    exe = find_claude()
    if not exe:
        raise RuntimeError("Chưa cài Claude Code nên không tự sửa robot được.")
    src = os.path.join(app_dir, "app", "robot_ucall.py")
    if not os.path.exists(src):
        src = os.path.abspath(__file__)
    work = tempfile.mkdtemp(prefix="ghiam_robotfix_")
    shutil.copy2(src, os.path.join(work, "robot_ucall.py"))
    for n in ("loi.png", "loi.html", "loi_url.txt"):
        p = os.path.join(fail_dir, n)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(work, n))
    prompt = (
        "Robot Playwright trong robot_ucall.py vừa lỗi khi chạy trên web UCall (app.ucall.vn).\n"
        f"Lỗi: {error}\n"
        "Trong thư mục này có loi.png (ảnh chụp trang lúc lỗi), loi.html (HTML trang) và loi_url.txt.\n"
        "Hãy đọc chúng, tìm xem giao diện UCall đã đổi gì, rồi sửa robot_ucall.py cho đúng: ưu tiên chỉ sửa "
        "SELECTORS; chỉ sửa hàm khi bắt buộc. Không đổi tên hàm, không thêm thư viện, không làm gì ngoài "
        "thư mục này. Xong thì trả lời 1 dòng tóm tắt đã sửa gì.")
    args = ["-p", prompt, "--output-format", "json", "--permission-mode", "acceptEdits",
            "--allowedTools", "Read,Edit,Write,Glob,Grep", "--max-turns", "30", "--no-session-persistence"]
    flags = 0x08000000 if os.name == "nt" else 0
    r = subprocess.run(claude_cmd(exe, args), cwd=work, capture_output=True, timeout=timeout, creationflags=flags)
    out = r.stdout.decode("utf-8", "replace")
    try:
        summary = json.loads(out).get("result", "")
    except Exception:
        summary = out[-300:]
    fixed = os.path.join(work, "robot_ucall.py")
    with open(fixed, encoding="utf-8") as f:
        code = f.read()
    compile(code, "robot_ucall.py", "exec")          # sửa hỏng cú pháp thì báo lỗi, không thay
    return fixed, summary
