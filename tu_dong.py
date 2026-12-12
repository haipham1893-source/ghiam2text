# -*- coding: utf-8 -*-
"""
Chế độ tự động của GhiAm2Text (đặc tả: docs/TECH-SPEC.md).

Luồng một cuộc gọi:
  robot UCall đọc bảng báo cáo -> "Mới" -> máy nhận nghe (Whisper) -> "Đã nghe"
  -> máy nhận chấm (Claude, theo lô) -> "Chờ đẩy" hoặc "Chờ nghe" (sếp nghe lại)
  -> ghi Google Sheet CRM -> "Đã đẩy".

n8n chỉ là kho dữ liệu (workflow "GhiAm2Text - Tự động"). Mọi ghi đều kèm số version cũ:
máy nào ghi sau mà version đã đổi thì thua, nhờ vậy 2 máy không làm trùng một cuộc.
Module này không phụ thuộc giao diện; ghiam2text.py gắn các hàm nghe/chấm vào qua setup().
"""
import datetime
import hashlib
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request

AUTO_PATH = "ghiam2text-auto-68877050cde3"

# Trạng thái một cuộc
S_NEW = "Mới"
S_HEARING = "Đang nghe"
S_HEARD = "Đã nghe"
S_SCORING = "Đang chấm"
S_PUSH = "Chờ đẩy"
S_REVIEW = "Chờ nghe"
S_DONE = "Đã đẩy"                # trạng thái cuối (n8n dọn theo trạng thái này)
#   cuộc 0 điểm / bị lọc KHÔNG đẩy lên Sheet: lưu S_DONE kèm data["skipped"] = lý do (hiện là "Bỏ")
S_ERR_DL = "Lỗi tải"
S_ERR_CL = "Lỗi Claude"
S_ERR_PUSH = "Lỗi đẩy"
ALL_STATES = [S_NEW, S_HEARING, S_HEARD, S_SCORING, S_PUSH, S_REVIEW, S_DONE, S_ERR_DL, S_ERR_CL, S_ERR_PUSH]

LOCK_STALE = 20 * 60          # khóa quá 20 phút coi như máy kia đã tắt
ROBOT_EVERY = 30 * 60         # robot đọc bảng UCall mỗi 30 phút
EVAL_BATCH = 20               # Claude chấm tối đa 20 cuộc / lượt
EVAL_WAIT = 10 * 60           # hoặc khi cuộc đã nghe chờ quá 10 phút
MAX_TRIES = 5                 # lỗi tải / Claude / đẩy: thử lại tối đa 5 lần
RETRY_BASE = 5 * 60           # giãn cách thử lại: 5, 10, 20, 40, 80 phút
HOLD_FLAGS = ("nghi bịa câu", "độ tin cậy thấp")   # đoạn có cờ này thì giữ lại cho sếp nghe

# Quy tắc chung (sếp chỉnh ở bảng "Quy tắc", lưu Config key "rules"; chiến dịch có thể ghi đè ở camp["rules"])
DEFAULT_RULES = {
    "push_scores": [1, 2, 3],     # điểm được đẩy lên Sheet CRM (0 = bỏ)
    "hold_unsure": True,          # Claude không chắc -> giữ lại chờ sếp nghe
    "hold_flags": True,           # máy nghe nghi bịa câu / độ tin cậy thấp -> giữ lại chờ sếp nghe
    "urgent_scores": [3],         # điểm này đẩy ngay kể cả đang bị giữ (sếp vẫn nghe lại sau)
    "min_call_sec": 0,            # bỏ cuộc gọi ngắn hơn N giây (0 = không bỏ)
    "min_answers": 0,             # bỏ khách trả lời ít hơn N câu (0 = không bỏ)
    "only_reply": True,           # robot chỉ lấy cuộc "Có phản hồi bot"
    "write_answers": True,        # ghi lời khách vào cột Ten (tắt = chỉ ghi điểm)
    "zero_long_pct": 80,          # cuộc 0 điểm dài >= N% cuộc dài nhất của chiến dịch -> chờ sếp nghe (0 = tắt)
}
RULE_LABELS = [
    ("push_scores", "Điểm được đẩy lên Sheet", "scores"),
    ("urgent_scores", "Điểm đẩy ngay kể cả đang chờ nghe", "scores"),
    ("hold_flags", "Giữ lại chờ sếp nghe khi máy nghe nghi bịa / không chắc", "bool"),
    ("hold_unsure", "Giữ lại chờ sếp nghe khi Claude không chắc", "bool"),
    ("zero_long_pct", "Cuộc 0 điểm nhưng dài ≥ N% cuộc dài nhất của chiến dịch thì chờ sếp nghe (%, 0 = tắt)",
     "int"),
    ("min_call_sec", "Bỏ cuộc gọi ngắn hơn (giây, 0 = không bỏ)", "int"),
    ("min_answers", "Bỏ khách trả lời ít hơn (câu, 0 = không bỏ)", "int"),
    ("only_reply", "Robot chỉ lấy cuộc \"Có phản hồi bot\"", "bool"),
    ("write_answers", "Ghi lời khách vào cột Ten", "bool"),
]


# ----------------------------------------------------------------- File CRM (Config key "crm_files")
#   {"folder_id": "...", "auto_sync": true, "synced_at": "...",
#    "files": {sheet_id: {"name", "tab", "source": "drive"|"tay", "stats": {...}, "stats_at"}}}
def folder_id_from(text):
    m = re.search(r"/folders/([A-Za-z0-9_-]{10,})", text or "")
    return m.group(1) if m else (text or "").strip()


def sync_crm_files(store, folder_id=None, now=None):
    """Lấy danh sách file Google Sheet trong thư mục Drive, gộp vào danh sách File CRM (file thêm tay giữ nguyên;
    file Drive đã bị xoá khỏi thư mục thì đánh dấu missing). Trả về dict mới."""
    for _ in range(4):
        v, ver = store.kv().get("crm_files") or ({}, 0)
        v = dict(v or {})
        fid = folder_id or v.get("folder_id")
        if not fid:
            raise RuntimeError("chưa có thư mục Drive chứa file CRM")
        listed = store.drive_list(fid)
        files = dict(v.get("files") or {})
        seen = set()
        for f in listed:
            seen.add(f["id"])
            cur = dict(files.get(f["id"]) or {"tab": "Leads", "source": "drive"})
            cur["name"] = f.get("name") or cur.get("name") or f["id"]
            cur.pop("missing", None)
            files[f["id"]] = cur
        for k, cur in files.items():
            if cur.get("source") == "drive" and k not in seen:
                cur["missing"] = True
        v.update(folder_id=fid, files=files, synced_at=now or now_iso())
        v.setdefault("auto_sync", True)
        won, _ = store.kv_put("crm_files", v, ver)
        if won:
            return v
    raise RuntimeError("máy kia đang sửa danh sách File CRM, thử lại")


def update_crm_files(store, fn):
    """Sửa danh sách File CRM bằng hàm fn(dict) -> dict, có thử lại khi 2 máy cùng sửa."""
    for _ in range(4):
        v, ver = store.kv().get("crm_files") or ({}, 0)
        v = fn(dict(v or {}, files=dict((v or {}).get("files") or {})))
        won, _ = store.kv_put("crm_files", v, ver)
        if won:
            return v
    raise RuntimeError("máy kia đang sửa danh sách File CRM, thử lại")


# ----------------------------------------------------------------- Làm lại cuộc (nút trong trang chi tiết job)
ACTIONS = {
    "rescore": "Claude chấm lại",
    "rehear": "Nghe lại từ đầu",
    "retry": "Thử lại ngay",
    "repush": "Đẩy lại lên Sheet",
    "review": "Đưa vào Nghe lại",
    "score0": "Đặt 0 điểm (bỏ)",
    "score1": "Đặt 1 điểm",
    "score2": "Đặt 2 điểm",
    "score3": "Đặt 3 điểm",
}
_CLEAR_SCORE = ("score", "reason", "guess", "skipped", "need_review", "pushed_at", "error")


DELETED_KEEP_DAYS = 30


def delete_campaign(store, cid, purge, now=None):
    """Xoá job tự động. purge=True: bỏ hẳn chiến dịch + xoá mọi cuộc trên n8n. purge=False: đánh dấu deleted
    (máy không làm nữa, ẩn khỏi danh sách), cuộc giữ DELETED_KEEP_DAYS ngày rồi purge_deleted_campaigns dọn.
    Dòng đã đẩy lên Google Sheet không bị đụng. Trả về số cuộc đã xoá."""
    for _ in range(4):
        v, ver = store.kv().get("campaigns") or ({}, 0)
        v = dict(v or {})
        if cid not in v:
            break
        if purge:
            v.pop(cid)
        else:
            v[cid] = dict(v[cid], deleted=now or now_iso(), enabled=False)
        won, _ = store.kv_put("campaigns", v, ver)
        if won:
            break
    else:
        raise RuntimeError("máy kia đang sửa danh sách chiến dịch, thử lại")
    return store.delete_calls(cid) if purge else 0


def purge_deleted_campaigns(store, now=None):
    """Dọn chiến dịch đã xoá (giữ dữ liệu) quá DELETED_KEEP_DAYS ngày."""
    v, _ = store.kv().get("campaigns") or ({}, 0)
    t = now if now is not None else time.time()
    done = []
    for cid, c in (v or {}).items():
        if isinstance(c, dict) and c.get("deleted") and t - parse_iso(c["deleted"]) > DELETED_KEEP_DAYS * 86400:
            delete_campaign(store, cid, True)
            done.append(cid)
    return done


def camp_rules(camp, general=None):
    """Quy tắc thật của một chiến dịch = quy tắc chung + giá trị riêng của chiến dịch."""
    c = camp or {}
    old = {x: c.get(x) for x in ("min_call_sec", "min_answers") if c.get(x)}
    return merge_rules(general or {}, old, c.get("rules"))


def act_on_calls(store, rows, action, rules_of=None, progress=None, workers=6):
    """Đổi trạng thái các cuộc để bộ chạy (máy nào đang bật tự động) làm lại. Trả (số được, số lỗi).
    rules_of(campaign_id) -> quy tắc: sếp đặt điểm mà quy tắc không đẩy điểm đó thì ghi "Bỏ" luôn, khỏi chờ máy chạy.
    progress(xong, tổng): gọi sau mỗi cuộc (từ luồng làm việc). Ghi song song vài cuộc một lúc cho nhanh."""
    import threading
    from concurrent.futures import ThreadPoolExecutor
    res = {"ok": 0, "bad": 0, "n": 0}
    lock = threading.Lock()

    def one(r):
        try:
            good = _act_one(store, r, action, rules_of)
        except ValueError:
            raise
        except Exception:
            good = False
        with lock:
            res["ok" if good else "bad"] += 1
            res["n"] += 1
            n = res["n"]
        if progress:
            try:
                progress(n, len(rows))
            except Exception:
                pass
    if workers <= 1 or len(rows) <= 1:
        for r in rows:
            one(r)
    else:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one, rows))
    return res["ok"], res["bad"]


def _act_one(store, r, action, rules_of=None):
    if True:
        d = dict(r.get("data") or {})
        st = r["status"]
        if action == "rescore":
            if not d.get("heard") and not d.get("fixed"):
                return False
            for k in _CLEAR_SCORE:
                d.pop(k, None)
            d.pop("filtered", None)
            new = S_HEARD
        elif action == "rehear":
            for k in _CLEAR_SCORE + ("heard", "filtered"):
                d.pop(k, None)
            new = S_NEW
        elif action == "retry":
            new = {S_ERR_DL: S_NEW, S_ERR_CL: S_HEARD, S_ERR_PUSH: S_PUSH}.get(st)
            if not new:
                return False
        elif action == "repush":
            if d.get("score") is None:
                return False
            d.pop("skipped", None)
            new = S_PUSH
        elif action == "review":
            d["need_review"] = True
            d.pop("reviewed", None)
            new = S_REVIEW
        elif action.startswith("score") and action[5:] in ("0", "1", "2", "3"):
            sc = int(action[5:])
            for k in ("skipped", "error", "need_review", "hold_reason", "filtered"):
                d.pop(k, None)
            d.update(score=sc, reason=f"Sếp đặt {sc} điểm", reviewed=True, manual=True)
            new = S_PUSH                 # bộ chạy tự bỏ nếu quy tắc không đẩy điểm này
            rl = rules_of(r["campaign_id"]) if rules_of else None
            if rl is not None and sc not in (rl.get("push_scores") or []):
                d["skipped"] = f"Sếp đặt {sc} điểm, quy tắc không đẩy"
                new = S_DONE
        else:
            raise ValueError(action)
        d.update(tries=0, retry_at=0)
        row = {"call_id": r["call_id"], "campaign_id": r["campaign_id"], "status": new, "lock_by": "", "lock_at": "",
               "data": d}
        won, ver = store.put(row, r["version"])
        if won:
            r.update(row, version=ver)
        return bool(won)


def merge_rules(*layers):
    out = dict(DEFAULT_RULES)
    for lay in layers:
        for k, v in (lay or {}).items():
            if k in DEFAULT_RULES and v is not None and v != "":
                out[k] = v
    return out

SCORE_SCALE = [
    (0, "Bỏ đi: không quan tâm, không trả lời, từ chối, nhầm số"),
    (1, "Quan tâm hời hợt: kết bạn Zalo, hẹn gọi lại sau"),
    (2, "Có quan tâm: hỏi giá cả, hỏi vị trí"),
    (3, "Quan tâm và có nhu cầu mua"),
]
DEFAULT_CRM_COLS = {"phone": "SoDienThoai", "answers": "Ten", "score": "ChatLuongKhach",
                    "campaign_code": "CampaignID", "campaign_name": "TenChienDich"}


def now_iso(t=None):
    return datetime.datetime.fromtimestamp(t if t is not None else time.time(),
                                           datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def parse_iso(s):
    try:
        return datetime.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S").replace(
            tzinfo=datetime.timezone.utc).timestamp()
    except Exception:
        return 0.0


def norm_phone(p):
    """Về dạng 84xxxxxxxxx như cột SoDienThoai của Sheet CRM."""
    d = re.sub(r"\D", "", str(p or ""))
    if d.startswith("0"):
        d = "84" + d[1:]
    return d


def make_call_id(campaign_id, phone, called_at):
    raw = f"{campaign_id}|{norm_phone(phone)}|{str(called_at).strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


# ----------------------------------------------------------------- Kho dữ liệu trên n8n
class Store:
    """Gọi webhook "GhiAm2Text - Tự động". transport(action, body) -> dict (để thay bằng bản giả khi thử)."""

    def __init__(self, transport):
        self.t = transport

    @staticmethod
    def http(url, key, timeout=120):
        def transport(action, body):
            data = json.dumps(dict(body, key=key, action=action), ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=data, method="POST",
                                         headers={"Content-Type": "application/json", "User-Agent": "GhiAm2Text"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    res = json.loads(r.read().decode("utf-8") or "{}")
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    raise RuntimeError("sai mã ghép máy")
                raise RuntimeError(f"n8n trả lỗi {e.code}")
            if isinstance(res, list):
                res = res[0] if res else {}
            if not res.get("ok"):
                raise RuntimeError(res.get("error") or "n8n không trả kết quả")
            return res
        return transport

    @staticmethod
    def auto_url(sync_url):
        """Từ link webhook đồng bộ job suy ra link webhook tự động (cùng máy chủ n8n)."""
        base = sync_url.split("/webhook/")[0].split("/webhook-test/")[0]
        return f"{base}/webhook/{AUTO_PATH}"

    def calls(self, since=None):
        res = self.t("calls_list", {"since": since or "9999"})
        out = []
        for r in res.get("calls", []):
            try:
                r["data"] = json.loads(r.get("data") or "{}")
            except Exception:
                r["data"] = {}
            r["version"] = int(r.get("version") or 0)
            out.append(r)
        return out, res.get("now") or now_iso()

    def put(self, row, expect):
        body = {k: row.get(k, "") for k in ("call_id", "campaign_id", "status", "lock_by", "lock_at")}
        body["data"] = json.dumps(row.get("data") or {}, ensure_ascii=False)
        res = self.t("call_put", {"row": body, "expect_version": int(expect)})
        return bool(res.get("won")), int(res.get("version") or 0)

    def drive_list(self, folder_id):
        return self.t("drive_list", {"folder_id": folder_id}).get("files", [])

    def crm_stats(self, sheet_id, tab="Leads"):
        return self.t("crm_stats", {"sheet_id": sheet_id, "tab": tab or "Leads"})

    def kv(self):
        res = self.t("kv_list", {})
        out = {}
        for it in res.get("items", []):
            try:
                v = json.loads(it.get("value") or "null")
            except Exception:
                v = it.get("value")
            out[it["key"]] = (v, int(it.get("version") or 0))
        return out

    def kv_put(self, k, value, expect):
        res = self.t("kv_put", {"k": k, "value": json.dumps(value, ensure_ascii=False), "expect_version": int(expect)})
        return bool(res.get("won")), int(res.get("version") or 0)

    def crm(self, sheet_id, tab, rows):
        return int(self.t("crm_write", {"sheet_id": sheet_id, "tab": tab or "Leads", "rows": rows}).get("written", 0))

    def file(self, drive_id):
        import base64
        return base64.b64decode(self.t("file_pull", {"drive_id": drive_id}).get("data_b64") or "")

    def delete_calls(self, campaign_id):
        """Xoá mọi cuộc của một chiến dịch trên n8n (dùng khi xoá job)."""
        if not campaign_id:
            raise ValueError("thiếu mã chiến dịch")
        return self.t("calls_delete", {"campaign_id": campaign_id}).get("deleted", 0)

    def cleanup(self, days=30):
        return self.t("calls_cleanup", {"before": now_iso(time.time() - days * 86400)}).get("deleted", 0)


# ----------------------------------------------------------------- Đọc file Excel UCall
def parse_ucall_excel(path, campaign_id, sheet_name="Tất cả khách hàng"):
    """Đọc báo cáo UCall xuất Excel -> danh sách cuộc (dict) có link từng đoạn lời khách."""
    import openpyxl
    wb = openpyxl.load_workbook(path, read_only=False)
    ws = wb[sheet_name] if sheet_name in wb.sheetnames else wb.worksheets[0]
    heads = {}
    for c in ws[1]:
        if isinstance(c.value, str) and c.value.strip():
            heads[c.value.strip()] = c.column

    def col(*names, prefix=None):
        for n in names:
            if n in heads:
                return heads[n]
        if prefix:
            for h, c in heads.items():
                if h.lower().startswith(prefix):
                    return c
        return None

    c_name = col("Tên khách hàng", "name", prefix="tên khách")
    c_phone = col("Số khách hàng", "Số điện thoại", prefix="số khách")
    c_dur = col("Thời lượng gọi", prefix="thời lượng")
    c_full = col("Ghi âm đầy đủ")
    c_time = col("Thời điểm gọi", prefix="thời điểm")
    steps = [(c, h[len("Nhận diện "):].strip()) for h, c in heads.items()
             if h.startswith("Nhận diện ") and h.strip() != "Nhận diện đầy đủ"]
    steps.sort()
    if not c_phone or not steps:
        wb.close()
        raise ValueError("File Excel không giống báo cáo UCall (thiếu cột số khách hoặc các cột 'Nhận diện ...').")
    url_re = re.compile(r'https?://[^"\'\s,)]+')

    def url_of(cell):
        v = cell.value
        if cell.hyperlink is not None and cell.hyperlink.target:
            return cell.hyperlink.target
        m = url_re.search(str(v or ""))
        return m.group(0) if m else ""

    out = []
    for r in range(2, ws.max_row + 1):
        phone = norm_phone(ws.cell(r, c_phone).value)
        if not phone:
            continue
        called_at = str(ws.cell(r, c_time).value or "").strip() if c_time else ""
        segs = [{"name": name, "url": u} for c, name in steps for u in [url_of(ws.cell(r, c))] if u]
        full = url_of(ws.cell(r, c_full)) if c_full else ""
        if not segs and not full:
            continue                      # khách không nghe máy: không có gì để nghe
        try:
            dur = float(ws.cell(r, c_dur).value or 0) if c_dur else 0.0
        except Exception:
            dur = 0.0
        name = str(ws.cell(r, c_name).value or "").strip() if c_name else ""
        if name == "-":
            name = ""
        out.append({"call_id": make_call_id(campaign_id, phone, called_at), "phone": phone,
                    "name": name.title() if (name.islower() or name.isupper()) else name,
                    "called_at": called_at, "duration": dur, "full_url": full, "steps": segs})
    wb.close()
    return out


# ----------------------------------------------------------------- Máy chạy tự động
class Engine:
    """Một máy. step() làm đúng một việc nhỏ (nếu có) rồi trả về True; không có việc thì False.

    hooks (do ghiam2text.py gắn):
      hear(call, campaign) -> {"heard": {bước: {"text", "flag"}}} hoặc {"filtered": "lý do"}
      score(calls, campaign) -> {call_id: {"score": 0..3, "reason", "guess": {bước: câu}, "unsure": bool}}
      robot(campaign, moc) -> (list cuộc dạng parse_ucall_excel, mốc mới)
      log(msg)
    """

    def __init__(self, store, machine, hooks, clock=time.time):
        self.store = store
        self.me = machine
        self.h = hooks
        self.clock = clock
        self.cache = {}
        self.since = None
        self.kv = {}
        self.stop = threading.Event()
        self.state = "Chưa chạy"
        self.lock = threading.RLock()

    # ---- tiện ích
    def log(self, m):
        try:
            self.h.get("log", print)(m)
        except Exception:
            pass

    def set_state(self, s):
        self.state = s
        cb = self.h.get("state")
        if cb:
            try:
                cb(s)
            except Exception:
                pass

    def campaigns(self):
        v = (self.kv.get("campaigns") or ({}, 0))[0] or {}
        g = (self.kv.get("rules") or ({}, 0))[0] or {}
        out = {}
        for k, c in v.items():
            if isinstance(c, dict) and not c.get("deleted"):
                # chiến dịch cũ có min_call_sec/min_answers/only_reply riêng: coi như ghi đè
                out[k] = dict(c, _rules=camp_rules(c, g))
        return out

    def active_campaigns(self):
        return {k: c for k, c in self.campaigns().items() if c.get("enabled", True)}

    def refresh(self, full=False):
        first = not getattr(self, "_seen_all", False)
        rows, now = self.store.calls("0000" if first else (None if full else self.since))
        self._seen_all = True
        with self.lock:
            if full:
                self.cache = {}
            md = self.__dict__.setdefault("max_dur", {})
            for r in rows:
                dur = float((r.get("data") or {}).get("duration") or 0)
                if dur > md.get(r["campaign_id"], 0):
                    md[r["campaign_id"]] = dur
                if first and r["status"] == S_DONE:
                    continue
                self.cache[r["call_id"]] = r
            for k in [k for k, r in self.cache.items() if r["status"] == S_DONE
                      and self.clock() - parse_iso(r.get("updated_at", "")) > 86400]:
                del self.cache[k]
        self.since = now
        self.kv = self.store.kv()
        return rows

    def counts(self, campaign_id=None):
        out = {s: 0 for s in ALL_STATES}
        with self.lock:
            for r in self.cache.values():
                if campaign_id and r["campaign_id"] != campaign_id:
                    continue
                out[r["status"]] = out.get(r["status"], 0) + 1
        return out

    def _stale(self, r):
        return self.clock() - parse_iso(r.get("lock_at") or r.get("updated_at") or "") > LOCK_STALE

    def _due(self, r):
        return self.clock() >= float(r["data"].get("retry_at") or 0)

    def _save(self, r, status, lock=False, **data):
        """Ghi cuộc lên n8n kèm version cũ. Thắng thì cập nhật bộ nhớ đệm, trả True."""
        new = {"call_id": r["call_id"], "campaign_id": r["campaign_id"], "status": status,
               "lock_by": self.me if lock else "", "lock_at": now_iso(self.clock()) if lock else "",
               "data": dict(r["data"], **data)}
        won, ver = self.store.put(new, r["version"])
        if won:
            new["version"] = ver
            new["updated_at"] = now_iso(self.clock())
            with self.lock:
                self.cache[r["call_id"]] = new
            return new
        return None

    def _fail(self, r, status, err):
        tries = int(r["data"].get("tries") or 0) + 1
        wait = RETRY_BASE * (2 ** (tries - 1))
        self._save(r, status, tries=tries, error=str(err)[:300],
                   retry_at=self.clock() + wait if tries < MAX_TRIES else 1e18)
        if tries >= MAX_TRIES:
            self.log(f"⚠ Cuộc {r['data'].get('phone')} lỗi {tries} lần, dừng thử: {err}")

    # ---- robot
    def robot_due(self):
        v, _ = self.kv.get("robot") or ({}, 0)
        v = v or {}
        last = float(v.get("at") or 0)
        return self.clock() - last >= ROBOT_EVERY and bool(self.active_campaigns()) and "robot" in self.h

    def run_robot(self):
        v, ver = self.kv.get("robot") or ({}, 0)
        v = dict(v or {})
        mocs = dict(v.get("moc") or {})
        mine = {"by": self.me, "at": self.clock(), "last_ok": v.get("last_ok", 0), "moc": mocs}
        won, nv = self.store.kv_put("robot", mine, ver)
        if not won:
            return False
        self.kv["robot"] = (mine, nv)
        total_new = 0
        ok_all = True
        for cid, camp in self.active_campaigns().items():
            if self.stop.is_set():
                break
            self.set_state(f"Robot UCall · đang đọc {camp.get('name') or cid}")
            try:
                calls, moc = self.h["robot"](camp, mocs.get(cid))
            except Exception as e:
                ok_all = False
                self.log(f"Robot UCall lỗi ở chiến dịch {camp.get('name') or cid}: {e}")
                continue
            total_new += self.ingest(cid, calls)
            if moc:
                mocs[cid] = moc
            # lưu mốc ngay sau mỗi chiến dịch để máy kia không đọc lại
            mine = {"by": self.me, "at": self.clock(), "last_ok": mine["last_ok"], "moc": mocs}
            try:
                won, nv2 = self.store.kv_put("robot", mine, nv)
                if won:
                    nv = nv2
                    self.kv["robot"] = (mine, nv)
            except Exception:
                pass
        if ok_all:
            mine = {"by": self.me, "at": self.clock(), "last_ok": self.clock(), "moc": mocs}
            try:
                won, nv2 = self.store.kv_put("robot", mine, nv)
                if won:
                    self.kv["robot"] = (mine, nv2)
            except Exception:
                pass
        self.log(f"Robot UCall xong: {total_new} cuộc mới.")
        return True

    def ingest(self, campaign_id, calls):
        n = 0
        for c in calls:
            if c["call_id"] in self.cache:
                continue
            row = {"call_id": c["call_id"], "campaign_id": campaign_id, "status": S_NEW, "version": 0,
                   "data": {k: c.get(k) for k in ("phone", "name", "called_at", "duration", "full_url", "steps")}}
            won, ver = self.store.put(row, 0)
            if won:
                row["version"] = ver
                row["updated_at"] = now_iso(self.clock())
                self.cache[c["call_id"]] = row
                n += 1
        return n

    # ---- chọn việc
    def pick(self):
        with self.lock:
            rows = list(self.cache.values())
        camps = self.campaigns()
        rows = [r for r in rows if r["campaign_id"] in camps]
        push = [r for r in rows if r["status"] == S_PUSH or (r["status"] == S_ERR_PUSH and self._due(r))]
        if push:
            return "push", push
        for cid in camps:
            mine = [r for r in rows if r["campaign_id"] == cid]
            ready = [r for r in mine if r["status"] == S_HEARD or (r["status"] == S_ERR_CL and self._due(r))
                     or (r["status"] == S_SCORING and self._stale(r))]
            if not ready:
                continue
            pending = any(r["status"] in (S_NEW, S_HEARING) for r in mine)
            oldest = min(parse_iso(r.get("updated_at", "")) for r in ready)
            if len(ready) >= EVAL_BATCH or not pending or self.clock() - oldest >= EVAL_WAIT:
                return "score", ready[:EVAL_BATCH]
        hear = [r for r in rows if r["status"] == S_NEW or (r["status"] == S_ERR_DL and self._due(r))
                or (r["status"] == S_HEARING and self._stale(r))]
        if hear:
            hear.sort(key=lambda r: r["data"].get("called_at") or "")
            return "hear", hear[:1]
        return None, []

    def step(self):
        if self.robot_due():
            try:
                if self.run_robot():
                    return True
            except Exception as e:
                self.log(f"Robot UCall lỗi: {e}")
        kind, rows = self.pick()
        if kind == "push":
            return self.do_push(rows)
        if kind == "score":
            return self.do_score(rows)
        if kind == "hear":
            return self.do_hear(rows[0])
        return False

    # ---- nghe
    def do_hear(self, r):
        camp = self.campaigns().get(r["campaign_id"]) or {}
        cur = self._save(r, S_HEARING, lock=True)
        if not cur:
            return True                    # máy kia đã nhận
        self.set_state(f"Đang nghe · {cur['data'].get('phone')} ({camp.get('name') or r['campaign_id']})")
        try:
            res = self.h["hear"](cur, camp)
        except Exception as e:
            self.log(f"Nghe lỗi {cur['data'].get('phone')}: {e}")
            self._fail(cur, S_ERR_DL, e)
            return True
        if res.get("filtered"):
            self._save(cur, S_DONE, heard={}, filtered=res["filtered"], score=0, skipped=res["filtered"],
                       reason=res["filtered"], tries=0, retry_at=0)
        else:
            self._save(cur, S_HEARD, heard=res.get("heard") or {}, tries=0, retry_at=0)
        return True

    def longest_call(self, cid):
        """Cuộc dài nhất của chiến dịch (giây), tính trên mọi cuộc máy này từng thấy."""
        with self.lock:
            cur = max((float((r.get("data") or {}).get("duration") or 0) for r in self.cache.values()
                       if r["campaign_id"] == cid), default=0.0)
            return max(cur, self.__dict__.get("max_dur", {}).get(cid, 0.0))

    # ---- chấm
    def do_score(self, rows):
        camp = self.campaigns().get(rows[0]["campaign_id"]) or {}
        mine = []
        for r in rows:
            cur = self._save(r, S_SCORING, lock=True)
            if cur:
                mine.append(cur)
        if not mine:
            return True
        self.set_state(f"Claude đang chấm {len(mine)} cuộc ({camp.get('name') or rows[0]['campaign_id']})")
        try:
            res = self.h["score"](mine, camp)
        except Exception as e:
            self.log(f"Claude lỗi: {e}")
            for cur in mine:
                self._fail(cur, S_ERR_CL, e)
            cb = self.h.get("claude_error")
            if cb:
                cb(e)
            return True
        for cur in mine:
            got = res.get(cur["call_id"])
            if not got:
                self._fail(cur, S_ERR_CL, "Claude không trả kết quả cho cuộc này")
                continue
            score = max(0, min(3, int(got.get("score") or 0)))
            heard = cur["data"].get("heard") or {}
            fixed = cur["data"].get("fixed") or {}
            rl = camp.get("_rules") or DEFAULT_RULES
            hold = ((rl["hold_unsure"] and got.get("unsure")) or
                    (rl["hold_flags"] and any((v or {}).get("flag") in HOLD_FLAGS
                                              for k, v in heard.items() if k not in fixed)))
            reason_hold = ""
            pct = int(rl.get("zero_long_pct") or 0)
            if not hold and score == 0 and pct > 0:
                dur = float(cur["data"].get("duration") or 0)
                longest = self.longest_call(cur["campaign_id"])
                if longest > 0 and dur >= longest * pct / 100:
                    hold, reason_hold = True, f"0 điểm nhưng gọi {int(dur)}s (≥{pct}% cuộc dài nhất {int(longest)}s)"
            if cur["data"].get("reviewed"):
                hold = False               # sếp đã nghe rồi thì không giữ nữa
            status = S_REVIEW if hold and score not in rl["urgent_scores"] else S_PUSH
            extra = {}
            if status == S_PUSH and score not in rl["push_scores"]:
                status, extra = S_DONE, {"skipped": f"{score} điểm, quy tắc không đẩy"}
            if reason_hold and status == S_REVIEW:
                extra["hold_reason"] = reason_hold
            self._save(cur, status, score=score, reason=got.get("reason", ""), guess=got.get("guess") or {},
                       need_review=bool(hold), tries=0, retry_at=0, **extra)
        return True

    # ---- đẩy Sheet CRM
    @staticmethod
    def answers_text(d):
        """Lời khách mỗi bước: sếp sửa > Claude đoán > máy nghe."""
        if d.get("filtered"):
            return f"({d['filtered']})"
        heard, guess, fixed = d.get("heard") or {}, d.get("guess") or {}, d.get("fixed") or {}
        names = [s["name"] for s in d.get("steps") or []] or list(heard)
        lines = []
        for n in names:
            t = fixed.get(n) or guess.get(n) or (heard.get(n) or {}).get("text") or ""
            if t:
                lines.append(f"{n}: {t}")
        return "\n".join(lines) or "(khách không nói gì)"

    def crm_row(self, r, camp):
        cols = dict(DEFAULT_CRM_COLS, **(camp.get("crm_cols") or {}))
        d = r["data"]
        row = {cols["phone"]: d.get("phone", ""), cols["score"]: str(d.get("score", 0))}
        if (camp.get("_rules") or DEFAULT_RULES)["write_answers"]:
            row[cols["answers"]] = self.answers_text(d)
        if camp.get("campaign_code"):
            row[cols["campaign_code"]] = camp["campaign_code"]
        if camp.get("campaign_label"):
            row[cols["campaign_name"]] = camp["campaign_label"]
        return row

    def do_push(self, rows):
        by_camp = {}
        camps = self.campaigns()
        for r in rows:
            rl = (camps.get(r["campaign_id"]) or {}).get("_rules") or DEFAULT_RULES
            sc = int(r["data"].get("score") or 0)
            if r["data"].get("filtered") or sc not in rl["push_scores"]:
                self._save(r, S_DONE, skipped=r["data"].get("filtered") or f"{sc} điểm, quy tắc không đẩy",
                           tries=0, retry_at=0)
                continue
            by_camp.setdefault(r["campaign_id"], []).append(r)
        for cid, rs in by_camp.items():
            camp = self.campaigns().get(cid) or {}
            if not camp.get("sheet_id"):
                for r in rs:
                    self._fail(r, S_ERR_PUSH, "chiến dịch chưa khai báo Google Sheet CRM")
                continue
            self.set_state(f"Đang ghi {len(rs)} cuộc lên Google Sheet ({camp.get('name') or cid})")
            try:
                self.store.crm(camp["sheet_id"], camp.get("tab") or "Leads", [self.crm_row(r, camp) for r in rs])
            except Exception as e:
                self.log(f"Ghi Google Sheet lỗi: {e}")
                for r in rs:
                    self._fail(r, S_ERR_PUSH, e)
                continue
            for r in rs:
                self._save(r, S_DONE, pushed_at=now_iso(self.clock()), tries=0, retry_at=0)
            self.log(f"Đã ghi {len(rs)} cuộc lên Google Sheet ({camp.get('name') or cid}).")
        return True

    # ---- sếp nghe lại
    def save_review(self, call_id, fixes):
        """fixes: {bước: câu sếp nghe được}. Ghi lại rồi đưa về "Đã nghe" để Claude chấm lại."""
        with self.lock:
            r = self.cache.get(call_id)
        if not r:
            raise KeyError("không thấy cuộc này")
        for _ in range(3):
            fixed = dict(r["data"].get("fixed") or {}, **fixes)
            if self._save(r, S_HEARD, fixed=fixed, reviewed=True, tries=0, retry_at=0):
                return True
            self.refresh()
            r = self.cache.get(call_id) or r
        return False

    # ---- vòng chạy nền
    def loop(self, idle_sleep=60):
        self.set_state("Đang khởi động")
        last_full = 0
        while not self.stop.is_set():
            try:
                full = self.clock() - last_full > 30 * 60
                self.refresh(full=full)
                if full:
                    cf = (self.kv.get("crm_files") or ({}, 0))[0] or {}
                    if cf.get("auto_sync", True) and cf.get("folder_id"):
                        try:
                            sync_crm_files(self.store)
                        except Exception as e:
                            self.log(f"Đồng bộ danh sách File CRM lỗi: {e}")
                    try:
                        for cid in purge_deleted_campaigns(self.store):
                            self.log(f"Đã dọn job đã xoá quá {DELETED_KEEP_DAYS} ngày: {cid}")
                    except Exception as e:
                        self.log(f"Dọn job đã xoá lỗi: {e}")
                if full:
                    last_full = self.clock()
                did = self.step()
            except Exception as e:
                self.log(f"Lỗi chế độ tự động: {e}")
                did = False
            if not did:
                c = self.counts()
                self.set_state(f"Rảnh · chờ nghe {c[S_REVIEW]}, lỗi {c[S_ERR_DL] + c[S_ERR_CL] + c[S_ERR_PUSH]}")
                self.stop.wait(idle_sleep)
        self.set_state("Đã dừng")


# ----------------------------------------------------------------- Chấm điểm bằng Claude
def build_score_system(camp, learned_pairs=()):
    scale = "\n".join(f"- {s}: {t}" for s, t in SCORE_SCALE)
    lines = ["Bạn là người đánh giá chất lượng khách hàng tiềm năng cho đội telesale ở Việt Nam.",
             "Dữ liệu là lời khách nói trong cuộc gọi tự động (bot hỏi, khách trả lời), đã chuyển từ ghi âm "
             "sang chữ bằng máy nên có thể sai chính tả hoặc thiếu chữ. Hãy đoán ý khách hợp lý.",
             "", "THANG ĐIỂM (bắt buộc dùng đúng thang này):", scale]
    if (camp.get("prompt") or "").strip():
        lines += ["", "HƯỚNG DẪN RIÊNG CỦA CHIẾN DỊCH:", camp["prompt"].strip()]
    qs = camp.get("questions") or {}
    if qs:
        lines += ["", "Câu bot hỏi ở từng bước:"] + [f"- {k}: {v}" for k, v in qs.items() if v]
    if learned_pairs:
        lines += ["", "NHỮNG LẦN SẾP ĐÃ NGHE LẠI VÀ SỬA (bước | máy nghe thành → khách thực sự nói):"]
        lines += [f"- {s} | {h} → {f}" for s, h, f in learned_pairs]
    lines += ["", "VIỆC 1 - ĐOÁN LẠI LỜI KHÁCH từng bước, sửa chữ nghe sai cho hợp lý, không bịa thêm ý. "
              "Đoạn ghi [sếp đã sửa] thì giữ nguyên. Đoạn \"(không nghe rõ)\" không đoán được thì giữ nguyên.",
              "VIỆC 2 - CHẤM ĐIỂM 0-3 theo thang trên, nêu lý do ngắn.",
              "Nếu lời khách quá mù mờ để chấm chắc chắn thì đặt \"chac\": false.",
              "", "Trả lời CHỈ bằng JSON đúng dạng:",
              '{"ket_qua": [{"ma": "<mã cuộc>", "doan": {"<tên bước>": "<câu khách nói>"}, '
              '"diem": <0-3>, "ly_do": "<ngắn>", "chac": true}]}',
              "Mỗi cuộc đầu vào phải có đúng một kết quả."]
    return "\n".join(lines)


def build_score_input(calls):
    items = []
    for c in calls:
        d = c["data"]
        heard, fixed = d.get("heard") or {}, d.get("fixed") or {}
        names = [s["name"] for s in d.get("steps") or []] or list(heard)
        parts = []
        for n in names:
            if n in fixed:
                parts.append(f"{n}: {fixed[n]} [sếp đã sửa]")
            elif n in heard:
                parts.append(f"{n}: {heard[n].get('text', '')}")
        items.append({"ma": c["call_id"], "loi_khach": "\n".join(parts) or "(khách không nói gì)"})
    return "Chấm các cuộc sau:\n" + json.dumps(items, ensure_ascii=False, indent=0)


def parse_score_output(text):
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        raise ValueError("Claude không trả về JSON")
    data = json.loads(m.group(0))
    out = {}
    for it in data.get("ket_qua", []):
        ma = str(it.get("ma") or "").strip()
        if not ma:
            continue
        try:
            score = int(str(it.get("diem")).strip()[0])
        except Exception:
            score = 0
        g = it.get("doan") if isinstance(it.get("doan"), dict) else {}
        g = {k: str(v).replace("[sếp đã sửa]", "").strip() for k, v in g.items()}
        out[ma] = {"score": score, "reason": str(it.get("ly_do") or "").strip(), "guess": g,
                   "unsure": it.get("chac") is False}
    return out


# ----------------------------------------------------------------- Cập nhật phiên bản
APP_FILES = ("ghiam2text.py", "tu_dong.py", "tu_dong_gui.py", "robot_ucall.py", "giao_dien.py")


def ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", str(v or "0")))


def check_release(store, current):
    """Trả về thông tin bản mới (dict) nếu có bản mới hơn current, không thì None."""
    rel, _ = store.kv().get("release") or (None, 0)
    if isinstance(rel, dict) and ver_tuple(rel.get("version")) > ver_tuple(current):
        return rel
    return None


def fill_missing_files(store, code_dir, current):
    """Bản cũ chỉ chép những file nó biết; file mới thêm (vd giao_dien.py ở bản 13) thì lấy bù từ gói của
    bản đang chạy. Trả về danh sách file đã bù."""
    import io
    import zipfile
    missing = [n for n in APP_FILES if not os.path.exists(os.path.join(code_dir, n))]
    if not missing:
        return []
    rel, _ = store.kv().get("release") or (None, 0)
    if not isinstance(rel, dict) or ver_tuple(rel.get("version")) != ver_tuple(current):
        return []
    data = store.file(rel["drive_id"])
    if hashlib.sha256(data).hexdigest() != rel.get("sha256"):
        raise RuntimeError("gói tải về sai mã kiểm tra")
    z = zipfile.ZipFile(io.BytesIO(data))
    done = []
    for n in missing:
        if n in z.namelist():
            body = z.read(n)
            compile(body.decode("utf-8"), n, "exec")
            tmp = os.path.join(code_dir, n + ".moi")
            with open(tmp, "wb") as f:
                f.write(body)
            os.replace(tmp, os.path.join(code_dir, n))
            done.append(n)
    return done


def apply_release(store, rel, code_dir, launcher_version, progress=None):
    """Tải gói .zip bản mới qua n8n, kiểm sha256, sao lưu bản đang chạy rồi thay file.
    progress(bước 1..4) báo tiến trình. Trả về câu báo. Lỗi thì raise, file đang chạy giữ nguyên."""
    progress = progress or (lambda i: None)
    import io
    import shutil
    import zipfile
    need = int(rel.get("min_launcher") or 1)
    if launcher_version < need:
        raise RuntimeError(f"Bản {rel.get('version')} cần cài bản đầy đủ mới (thêm thư viện). "
                           "Sếp nhờ Claude cài lại bản đầy đủ.")
    progress(1)
    data = store.file(rel["drive_id"])
    progress(2)
    if hashlib.sha256(data).hexdigest() != rel.get("sha256"):
        raise RuntimeError("File tải về bị hỏng (sai mã kiểm tra), chưa cập nhật. Thử lại sau.")
    z = zipfile.ZipFile(io.BytesIO(data))
    names = [n for n in z.namelist() if n in APP_FILES or n == "version.json"]
    if "ghiam2text.py" not in names:
        raise RuntimeError("Gói cập nhật thiếu ghiam2text.py.")
    for n in names:
        if n.endswith(".py"):
            compile(z.read(n).decode("utf-8"), n, "exec")      # hỏng cú pháp thì không thay
    progress(3)
    os.makedirs(code_dir, exist_ok=True)
    bak = os.path.join(code_dir, "_truoc_cap_nhat")
    shutil.rmtree(bak, ignore_errors=True)
    os.makedirs(bak, exist_ok=True)
    for n in APP_FILES + ("version.json",):
        p = os.path.join(code_dir, n)
        if os.path.exists(p):
            shutil.copy2(p, os.path.join(bak, n))
    for n in names:
        tmp = os.path.join(code_dir, n + ".moi")
        with open(tmp, "wb") as f:
            f.write(z.read(n))
        os.replace(tmp, os.path.join(code_dir, n))
    progress(4)
    return f"Đã cập nhật lên bản {rel.get('version')}. Phần mềm sẽ mở lại."
