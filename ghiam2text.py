# -*- coding: utf-8 -*-
"""
Ghi Âm -> Text
Đọc file Excel xuất từ UCall, tải các đoạn lời khách UCall đã cắt sẵn (cột "Nhận diện ..."),
chuyển giọng nói tiếng Việt thành text bằng faster-whisper (chạy CPU, offline),
rồi ghi kết quả ra một file Excel mới: <tên file>_text.xlsx.

Chạy có giao diện:   python ghiam2text.py
Chạy dòng lệnh:      python ghiam2text.py duong_dan.xlsx [--che-do nhanh|chinhxac]
"""
import argparse
import os
import queue
import re
import shutil
import sys
import tempfile
import threading
import time
import socket
import urllib.error
import urllib.request

# Khi đóng gói thành .exe (PyInstaller), thư mục app là thư mục chứa file .exe
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
    RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = APP_DIR
MODEL_DIR = os.path.join(APP_DIR, "models")

# Bản .exe không có cửa sổ đen: stdout/stderr là None, thư viện ghi ra đó sẽ lỗi
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def show_in_explorer(path):
    """Mở File Explorer và chọn sẵn file kết quả."""
    try:
        if os.name == "nt":
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    except Exception:
        pass

MODELS = {
    "nhanh": ("qbsmlabs/PhoWhisper-small", "Nhanh (PhoWhisper-small, ~1 GB)"),
    "chinhxac": ("qbsmlabs/PhoWhisper-medium", "Chính xác (PhoWhisper-medium, ~3 GB)"),
}
DEFAULT_MODE = "chinhxac"

SHEET_NAME = "Tất cả khách hàng"
LINK_HEADER = "Ghi âm đầy đủ"
# Lời khách lấy từ các đoạn UCall đã cắt sẵn (cột "Nhận diện Trả lời 1", "Nhận diện Nhu cầu"...).
# Thử nghiệm 8/12: chuyển cả cuộc gọi một lượt thì model chỉ ra lời bot (to, rõ) và bỏ lời khách
# (nhỏ hơn 5-20 dB); chuyển riêng từng đoạn lời khách thì bắt được ở cả 6/6 cuộc thử.
SEG_PREFIX = "Nhận diện "
SEG_EXCLUDE = "Nhận diện đầy đủ"
OUT_HEADERS = ["Lời khách (Whisper)", "Trạng thái lời khách"]
TOO_QUIET_DB = -40.0
JUNK_RE = re.compile(r"\b(unk|n)\b\.?", re.IGNORECASE)
REPEAT_RE = re.compile(r"\b(\w+)(?:[\s.,!?]+\1\b){2,}", re.IGNORECASE)
# Câu Whisper hay bịa khi chỉ nghe thấy tiếng ồn (học từ video/báo trên mạng)
HALLU_RE = re.compile(r"subscribe|đăng ký kênh|theo dõi kênh|ghiền mì gõ|thủ tướng|bài văn|"
                      r"bệnh viện đa khoa|cảm ơn các bạn đã|hẹn gặp lại các bạn", re.IGNORECASE)
MAX_NO_SPEECH = 0.5
MIN_AVG_LOGPROB = -1.0
MAX_COMPRESSION = 2.4
MAX_WORDS_PER_SEC = 4.0
MIN_WORDS_CHECK = 5
QUIET_TEXT = "(quá nhỏ, không nghe rõ)"
UNCLEAR_TEXT = "(không nghe rõ)"
DONE_STATUS = "Xong (v4)"   # đổi khi đổi cách chuyển, để lần chạy sau tự làm lại các dòng cũ
URL_RE = re.compile(r'https?://[^"\'\s,)]+')
AUDIO_RE = re.compile(r"\.(wav|mp3|m4a|ogg|oga|aac|flac|amr)(\?|$)", re.IGNORECASE)
# Tab cho sếp nghe lại các đoạn nghi sai, và dữ liệu để phần mềm học dần
REVIEW_SHEET = "Cần nghe lại"
REVIEW_HEADERS = ["Dòng", "Bước", "Nghe", "Whisper nghe được", "Lý do", "Sếp nghe lại (gõ vào đây)", "Đã học"]
DOUBT_LOGPROB = -0.7          # dưới mức này là nghi sai, đưa vào tab nghe lại
SCRIPT_FILE = os.path.join(APP_DIR, "kich_ban.txt")      # bản cũ (1 kịch bản), tự chuyển sang thư mục
SCRIPT_DIR = os.path.join(APP_DIR, "kich_ban")           # mỗi chiến dịch một file <tên>.txt
SCRIPT_MAP = os.path.join(SCRIPT_DIR, "_gan.json")       # chiến dịch (tên file Excel) -> kịch bản
LAYOUT_MAP = os.path.join(SCRIPT_DIR, "_cot.json")       # chiến dịch -> sheet + các cột ghi âm sếp chọn
FIX_FILE = os.path.join(APP_DIR, "sua_tu.txt")
LEARN_FILE = os.path.join(APP_DIR, "du_lieu_hoc.tsv")
CORRECTED_MARK = " ✍"
NO_HEAR_RE = re.compile(r"không nghe|nghe không rõ|^\W*$", re.IGNORECASE)
DEFAULT_SCRIPT = """# KỊCH BẢN UCALL - phần mềm dùng file này làm gợi ý để nghe đúng từ hơn.
# Dòng bắt đầu bằng # là ghi chú. Sửa xong lưu lại (Ctrl+S), lần chạy sau tự dùng.
# Chỉ ghi từ / câu thật sự hay gặp: gợi ý sai hoặc quá nhiều có thể làm phần mềm đoán bừa.
#
# TU_KHOA: tên dự án, sản phẩm, địa danh hay xuất hiện, cách nhau dấu phẩy
TU_KHOA: Vinhomes, căn hộ
#
# Mỗi bước ghi đúng tên như trong Excel (sau chữ "Nhận diện "), rồi:
#   HOI: câu bot hỏi ở bước đó
#   TRA_LOI: từ / cụm từ khách hay nói, cách nhau dấu phẩy  (phần mềm tự thêm từ câu sếp nghe lại)
[Trả lời 1]
HOI:
TRA_LOI:
[Trả lời giá]
HOI:
TRA_LOI:
[Nghe vị trí]
HOI:
TRA_LOI:
[Nhu cầu]
HOI:
TRA_LOI:
[Kết thúc]
HOI:
TRA_LOI:
"""
DEFAULT_FIX = """# BẢNG SỬA TỪ - mỗi dòng: chữ sai => chữ đúng (không phân biệt hoa thường)
# Phần mềm tự thêm dòng "# tự học" khi thấy sếp sửa cùng một lỗi từ 2 lần trở lên.
vin hôn => Vinhomes
vin hom => Vinhomes
"""
MIN_FREE_GB = 2.0


# ----------------------------------------------------------------- Excel
def extract_url(cell):
    """Lấy URL từ ô: công thức =HYPERLINK("url","Link"), hyperlink gắn ô, hoặc text."""
    if cell.hyperlink is not None and cell.hyperlink.target:
        return cell.hyperlink.target
    v = cell.value
    if isinstance(v, str):
        m = URL_RE.search(v)
        if m:
            return m.group(0)
    return None


def _col_letter(n):
    from openpyxl.utils import get_column_letter
    return get_column_letter(n)


def _detect_header_row(ws):
    """Hàng tiêu đề: hàng đầu tiên (trong 10 hàng) có từ 2 ô chữ trở lên."""
    for r in range(1, min(ws.max_row, 10) + 1):
        n = sum(1 for c in ws[r] if isinstance(c.value, str) and c.value.strip()
                and not c.value.startswith("="))
        if n >= 2:
            return r
    return 1


def col_label(header, col):
    if isinstance(header, str) and header.strip():
        h = header.strip()
        return h[len(SEG_PREFIX):].strip() if h.startswith(SEG_PREFIX) else h
    return "Cột " + _col_letter(col)


def inspect_workbook(xlsx_path):
    """Đọc file để hỏi sếp: mỗi sheet có những cột nào, cột nào chứa link ghi âm."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx_path)
    out = []
    for ws in wb.worksheets:
        if ws.title == REVIEW_SHEET:
            continue
        hr = _detect_header_row(ws)
        last = min(ws.max_row, hr + 300)
        cols = []
        for c in ws[hr]:
            links = audio = 0
            for r in range(hr + 1, last + 1):
                u = extract_url(ws.cell(r, c.column))
                if u:
                    links += 1
                    if AUDIO_RE.search(u):
                        audio += 1
            h = c.value if isinstance(c.value, str) else ""
            if h.strip() in OUT_HEADERS:
                continue
            if links or h.strip():
                cols.append({"col": c.column, "letter": _col_letter(c.column), "header": h.strip(),
                             "links": links, "audio": audio})
        out.append({"sheet": ws.title, "rows": max(ws.max_row - hr, 0), "header_row": hr, "cols": cols})
    wb.close()
    return out


def default_layout(info):
    """Gợi ý khi chưa chọn: sheet "Tất cả khách hàng" (hoặc sheet đầu có link), các cột "Nhận diện ..."."""
    if not info:
        return None
    pick = next((s for s in info if s["sheet"] == SHEET_NAME), None) \
        or next((s for s in info if any(c["links"] for c in s["cols"])), info[0])
    cols = [c["col"] for c in pick["cols"] if c["links"] and c["header"].startswith(SEG_PREFIX)
            and c["header"] != SEG_EXCLUDE]
    if not cols:
        cols = [c["col"] for c in pick["cols"] if c["links"] and c["header"] != LINK_HEADER]
    return {"sheet": pick["sheet"], "header_row": pick["header_row"], "cols": cols}


def _load_json(path):
    try:
        import json
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def load_layout(xlsx_path):
    lay = _load_json(LAYOUT_MAP).get(campaign_key(xlsx_path))
    return lay if lay and lay.get("cols") else None


def save_layout(xlsx_path, layout):
    import json
    m = _load_json(LAYOUT_MAP)
    m[campaign_key(xlsx_path)] = layout
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    with open(LAYOUT_MAP, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)


def find_sheet_and_column(wb, xlsx_path=None):
    """Trả về (sheet, cột link, hàng tiêu đề). Ưu tiên sheet/cột sếp đã chọn cho chiến dịch này."""
    lay = load_layout(xlsx_path) if xlsx_path else None
    if lay and lay["sheet"] in wb.sheetnames:
        return wb[lay["sheet"]], lay["cols"][0], lay.get("header_row", 1)
    sheets = [wb[SHEET_NAME]] if SHEET_NAME in wb.sheetnames else []
    sheets += [ws for ws in wb.worksheets if ws.title != SHEET_NAME]
    for ws in sheets:
        for row in ws.iter_rows(min_row=1, max_row=5):
            for c in row:
                if isinstance(c.value, str) and c.value.strip() == LINK_HEADER:
                    return ws, c.column, c.row
    # Không thấy tiêu đề: lấy cột đầu tiên có link http ở sheet đầu
    ws = wb.worksheets[0]
    for row in ws.iter_rows(min_row=1, max_row=20):
        for c in row:
            if extract_url(c):
                return ws, c.column, max(c.row - 1, 1)
    raise ValueError("Không tìm thấy cột chứa link ghi âm trong file Excel.")


def ensure_out_columns(ws, header_row):
    """Tìm hoặc tạo 3 cột kết quả ở cuối bảng. Trả về list số cột."""
    cols = {}
    for c in ws[header_row]:
        if isinstance(c.value, str) and c.value in OUT_HEADERS:
            cols[c.value] = c.column
    nxt = ws.max_column + 1
    out = []
    for h in OUT_HEADERS:
        if h not in cols:
            ws.cell(header_row, nxt, h)
            cols[h] = nxt
            nxt += 1
        out.append(cols[h])
    return out


def save_wb(wb, path, log):
    while True:
        try:
            wb.save(path)
            return
        except PermissionError:
            log("Không lưu được vì file kết quả đang mở trong Excel. Sếp đóng file đó, em thử lại sau 10 giây...")
            time.sleep(10)


# ----------------------------------------------------------------- Khác
def keep_awake(on):
    """Giữ máy Windows không tự ngủ khi đang chạy."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(
            ES_CONTINUOUS | (ES_SYSTEM_REQUIRED if on else 0))
    except Exception:
        pass


def download(url, dest, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
                shutil.copyfileobj(r, f)
            if os.path.getsize(dest) < 100:
                raise IOError("file tải về rỗng")
            return
        except Exception as e:
            last = e
            time.sleep(2 * (i + 1))
    raise IOError(f"không tải được ({last})")


STAGE = [lambda text: None]       # giao diện gắn hàm hiện "đang làm gì"


def stage(text):
    try:
        STAGE[0](text)
    except Exception:
        pass


def load_model(mode, log):
    from faster_whisper import WhisperModel
    repo, label = MODELS[mode]
    os.makedirs(MODEL_DIR, exist_ok=True)
    log(f"Đang nạp model {label}. Lần đầu sẽ tải model về thư mục 'models', mất vài phút...")
    threads = max(1, min(6, (os.cpu_count() or 4) // 2 or 1))
    model = WhisperModel(repo, device="cpu", compute_type="int8",
                         cpu_threads=threads, download_root=MODEL_DIR)
    log("Nạp model xong.")
    return model


def decode_audio(path, rate=16000):
    """Tự giải mã ghi âm thành mảng số (16 kHz, mono).
    Không dùng hàm giải mã có sẵn của faster-whisper vì nó lỗi với PyAV bản 16 trở lên
    ("unexpected keyword argument 'metadata_errors'")."""
    import av
    import numpy as np
    resampler = av.audio.resampler.AudioResampler(format="s16", layout="mono", rate=rate)
    chunks = []
    with av.open(path, mode="r") as container:
        for frame in container.decode(audio=0):
            frame.pts = None
            for f in resampler.resample(frame):
                chunks.append(f.to_ndarray().reshape(-1))
        for f in resampler.resample(None):
            chunks.append(f.to_ndarray().reshape(-1))
    if not chunks:
        raise IOError("file ghi âm không có âm thanh")
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def find_segment_columns(ws, header_row, xlsx_path=None):
    """Các cột link đoạn lời khách: (số cột, nhãn ngắn), ví dụ (12, "Trả lời 1")."""
    lay = load_layout(xlsx_path) if xlsx_path else None
    if lay and lay["sheet"] == ws.title:
        return [(c, col_label(ws.cell(header_row, c).value, c)) for c in lay["cols"]]
    cols = []
    for c in ws[header_row]:
        v = c.value
        if isinstance(v, str) and v.startswith(SEG_PREFIX) and v.strip() != SEG_EXCLUDE:
            cols.append((c.column, v[len(SEG_PREFIX):].strip()))
    return cols


def clean_text(text):
    text = JUNK_RE.sub("", text)
    # "a. a. a. a. a" -> "a a"; giữ tối đa 2 lần lặp (khách hay nói "không không")
    text = REPEAT_RE.sub(r"\1 \1", text)
    return re.sub(r"\s+", " ", text).strip(" .,")


def transcribe_segment(model, path, prompt=None):
    """Chuyển một đoạn lời khách ngắn: tăng âm, đệm chút im lặng, không lọc im lặng.
    Chống bịa câu (8/12: đoạn chỉ có tiếng ồn bị model bịa thành câu đọc báo):
    bỏ đoạn model tự đánh giá là không có tiếng nói / độ tin cậy thấp / lặp,
    bỏ cả câu nếu số chữ quá nhiều so với độ dài đoạn ghi âm."""
    import numpy as np
    audio = decode_audio(path)
    dur = len(audio) / 16000.0
    rms_db = 20 * np.log10(np.sqrt(np.mean(audio ** 2)) + 1e-9)
    if rms_db < TOO_QUIET_DB:
        return QUIET_TEXT, "quá nhỏ"
    peak = float(np.max(np.abs(audio))) or 1.0
    audio = audio / peak * 0.9
    pad = np.zeros(4800, dtype=np.float32)  # 0,3 giây
    audio = np.concatenate([pad, audio, pad]).astype(np.float32)
    segments, _ = model.transcribe(
        audio, language="vi", beam_size=5, vad_filter=False, temperature=0.0,
        condition_on_previous_text=False, initial_prompt=prompt or None)
    kept = []
    low = 0.0
    for seg in segments:
        if seg.no_speech_prob > MAX_NO_SPEECH or seg.avg_logprob < MIN_AVG_LOGPROB \
                or seg.compression_ratio > MAX_COMPRESSION:
            continue
        if HALLU_RE.search(seg.text):
            continue
        kept.append(seg.text.strip())
        low = min(low, seg.avg_logprob)
    text = clean_text(" ".join(kept))
    if not text:
        return UNCLEAR_TEXT, "không nghe rõ"
    if len(text.split()) > max(MIN_WORDS_CHECK, dur * MAX_WORDS_PER_SEC):
        return UNCLEAR_TEXT, "nghi bịa câu"
    if prompt and len(text.split()) >= 4 and norm(text) in norm(prompt):
        return UNCLEAR_TEXT, "chỉ lặp lại kịch bản"
    if low < DOUBT_LOGPROB:
        return text, "độ tin cậy thấp"
    return text, None


# ----------------------------------------------------------------- Kịch bản và học dần
def norm(t):
    return " ".join(re.sub(r"[^\w\s]", " ", (t or "").lower()).split())


def ensure_text_file(path, default):
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write(default)


def _safe_name(name):
    return re.sub(r'[\\/:*?"<>|]+', " ", name).strip() or "Kịch bản"


def script_path(name):
    return os.path.join(SCRIPT_DIR, _safe_name(name) + ".txt")


def list_scripts():
    """Tên các kịch bản đã lưu. Lần đầu: chuyển kich_ban.txt cũ thành kịch bản "Mặc định"."""
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    names = sorted(f[:-4] for f in os.listdir(SCRIPT_DIR) if f.lower().endswith(".txt"))
    if not names:
        dst = script_path("Mặc định")
        if os.path.exists(SCRIPT_FILE):
            shutil.copyfile(SCRIPT_FILE, dst)
        else:
            ensure_text_file(dst, DEFAULT_SCRIPT)
        names = ["Mặc định"]
    return names


def campaign_key(xlsx_path):
    """Tên chiến dịch từ tên file UCall: bỏ số ngày giờ ở cuối, ví dụ incinhln420261127132512 -> incinhln."""
    base = os.path.splitext(os.path.basename(xlsx_path))[0]
    base = re.sub(r"_text$", "", base)
    return re.sub(r"\d{6,}$", "", base).rstrip("_- ") or base


def _load_map():
    try:
        import json
        with open(SCRIPT_MAP, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def remember_script(xlsx_path, name):
    import json
    m = _load_map()
    m[campaign_key(xlsx_path)] = name
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    with open(SCRIPT_MAP, "w", encoding="utf-8") as f:
        json.dump(m, f, ensure_ascii=False, indent=1)


def guess_script(xlsx_path, step_names):
    """Kịch bản đã dùng cho chiến dịch này; không có thì kịch bản có nhiều bước trùng nhất."""
    names = list_scripts()
    hit = _load_map().get(campaign_key(xlsx_path))
    if hit in names:
        return hit, True
    best, score = None, 0
    want = set(step_names)
    for n in names:
        have = set(read_script(script_path(n))[1])
        sc = len(want & have) / max(len(want | have), 1)
        if sc > score:
            best, score = n, sc
    return (best if score >= 0.6 else None), False


def split_answers(text):
    return [x.strip() for x in re.split(r"[,|;\n]", text or "") if x.strip()]


def read_script(path=None):
    """Đọc một file kịch bản -> (từ khóa, {bước: [câu hỏi, [từ / cụm từ khách hay nói]]})."""
    path = path or script_path(list_scripts()[0])
    keywords, steps, cur = "", {}, None
    if not os.path.exists(path):
        return keywords, steps
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                cur = line[1:-1].strip()
                steps[cur] = ["", []]
            elif line.upper().startswith("TU_KHOA:"):
                keywords = line.split(":", 1)[1].strip()
            elif cur and line.upper().startswith("HOI:"):
                steps[cur][0] = line.split(":", 1)[1].strip()
            elif cur and line.upper().startswith("TRA_LOI:"):
                steps[cur][1] += split_answers(line.split(":", 1)[1])
    return keywords, steps


def read_fixes():
    """Đọc sua_tu.txt -> list (regex, chữ đúng)."""
    ensure_text_file(FIX_FILE, DEFAULT_FIX)
    rules = []
    with open(FIX_FILE, encoding="utf-8-sig") as f:
        for line in f:
            line = line.split("#", 1)[0].strip()
            if "=>" not in line:
                continue
            a, b = (x.strip() for x in line.split("=>", 1))
            if a:
                rules.append((re.compile(r"(?<!\w)" + re.escape(a) + r"(?!\w)", re.IGNORECASE), b))
    return rules


def apply_fixes(text, rules):
    for rx, b in rules:
        text = rx.sub(b, text)
    return text


def read_learned():
    """du_lieu_hoc.tsv: bước \t whisper nghe \t sếp sửa."""
    out = []
    if os.path.exists(LEARN_FILE):
        with open(LEARN_FILE, encoding="utf-8") as f:
            for line in f:
                p = line.rstrip("\n").split("\t")
                if len(p) == 3:
                    out.append(tuple(p))
    return out


def learn_word_fixes(learned, log):
    """Lỗi chữ sếp sửa từ 2 lần trở lên thì tự thêm vào sua_tu.txt."""
    import difflib
    from collections import Counter
    cnt = Counter()
    for _, w, c in learned:
        if NO_HEAR_RE.search(c) or w in (QUIET_TEXT, UNCLEAR_TEXT):
            continue
        a, b = norm(w).split(), norm(c).split()
        for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
            if op == "replace" and i2 - i1 <= 3 and j2 - j1 <= 3:
                cnt[(" ".join(a[i1:i2]), " ".join(b[j1:j2]))] += 1
    ensure_text_file(FIX_FILE, DEFAULT_FIX)
    with open(FIX_FILE, encoding="utf-8-sig") as f:
        known = {norm(l.split("=>", 1)[0]) for l in f if "=>" in l}
    new = [(a, b) for (a, b), n in cnt.items() if n >= 2 and a not in known]
    if new:
        with open(FIX_FILE, "a", encoding="utf-8") as f:
            for a, b in new:
                f.write(f"{a} => {b}  # tự học\n")
        log(f"Tự học thêm {len(new)} lỗi chữ: " + ", ".join(f"{a} → {b}" for a, b in new))


def build_prompts(seg_names, keywords, steps, learned):
    """Gợi ý cho Whisper ở từng bước: từ khóa + câu bot hỏi + câu khách hay trả lời."""
    from collections import Counter
    prompts = {}
    for name in seg_names:
        q, answers = steps.get(name, ("", []))
        common = Counter(c.strip() for s, _, c in learned
                         if s == name and not NO_HEAR_RE.search(c))
        answers = list(dict.fromkeys(answers + [a for a, _ in common.most_common(5)]))
        parts = []
        if keywords:
            parts.append(keywords.rstrip(".") + ".")
        if q:
            parts.append(q.rstrip(" .?!") + "?")
        if answers:
            parts.append(" ".join(a.rstrip(".") + "." for a in answers[:8]))
        prompts[name] = " ".join(parts)[:300] or None
    return prompts


def get_review_sheet(wb):
    if REVIEW_SHEET in wb.sheetnames:
        rs = wb[REVIEW_SHEET]
    else:
        rs = wb.create_sheet(REVIEW_SHEET)
        rs.append(REVIEW_HEADERS)
        for col, w in zip("ABCDEFG", (7, 14, 8, 45, 18, 45, 9)):
            rs.column_dimensions[col].width = w
        try:
            from openpyxl.styles import Font, PatternFill
            for c in rs[1]:
                c.font = Font(bold=True)
            rs["F1"].fill = PatternFill("solid", fgColor="FFF2CC")
        except Exception:
            pass
        rs.freeze_panes = "A2"
    index = {}
    for i in range(2, rs.max_row + 1):
        r, step = rs.cell(i, 1).value, rs.cell(i, 2).value
        if r is not None and step:
            index[(int(r), str(step))] = i
    return rs, index


def upsert_review_row(rs, row, step, url, heard):
    """Số dòng ở tab nghe lại cho (dòng, bước); chưa có thì thêm (sếp sửa từ tab Kết quả)."""
    for i in range(2, rs.max_row + 1):
        r = rs.cell(i, 1).value
        if r is not None and int(r) == int(row) and str(rs.cell(i, 2).value) == step:
            return i
    i = rs.max_row + 1
    rs.cell(i, 1, int(row))
    rs.cell(i, 2, step)
    if url:
        rs.cell(i, 3, f'=HYPERLINK("{url}","Nghe")')
    rs.cell(i, 4, heard)
    rs.cell(i, 5, "sếp sửa ở Kết quả")
    return i


def set_step_line(text, step, new):
    lines = (text or "").split("\n")
    for k, line in enumerate(lines):
        if line.startswith(step + ":"):
            lines[k] = f"{step}: {new}"
            return "\n".join(lines)
    return "\n".join([l for l in lines if l] + [f"{step}: {new}"])


def absorb_corrections(ws, text_col, rs, log):
    """Đọc câu sếp đã gõ lại ở tab nghe lại: ghi vào bảng chính và lưu để học."""
    new = []
    for i in range(2, rs.max_row + 1):
        fix = rs.cell(i, 6).value
        if fix is None or not str(fix).strip() or rs.cell(i, 7).value:
            continue
        fix = str(fix).strip()
        r, step, heard = rs.cell(i, 1).value, str(rs.cell(i, 2).value), str(rs.cell(i, 4).value or "")
        try:
            ws.cell(int(r), text_col, set_step_line(ws.cell(int(r), text_col).value, step, fix + CORRECTED_MARK))
        except Exception:
            pass
        rs.cell(i, 7, "Rồi")
        new.append((step, heard.replace("\t", " ").replace("\n", " "), fix.replace("\t", " ").replace("\n", " ")))
    if new:
        with open(LEARN_FILE, "a", encoding="utf-8") as f:
            for row in new:
                f.write("\t".join(row) + "\n")
        log(f"Đã học {len(new)} câu sếp nghe lại.")
    return new


# ----------------------------------------------------------------- Xem / sửa ngay khi đang chạy
class LiveRun:
    """Trạng thái lượt chạy hiện tại, để giao diện xem kết quả và nghe lại ngay khi đang chạy.
    Chỉ luồng chạy được ghi file; câu sếp sửa được giữ ở đây rồi luồng chạy ghi vào ở lần lưu kế tiếp."""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset(None)

    def reset(self, path):
        with getattr(self, "lock", threading.Lock()):
            self.active = bool(path)
            self.path = path
            self.items = {}      # số dòng ở tab nghe lại -> dict
            self.rows = {}       # dòng Excel -> {"text", "value", "why"}
            self.fixes = {}      # số dòng ở tab nghe lại -> câu sếp gõ
            self.step_fixes = []  # (dòng, bước, url, nghe được, câu sếp gõ) sửa từ tab Kết quả
            self.version = 0

    def set_item(self, i, **kw):
        with self.lock:
            it = self.items.setdefault(i, dict(i=i, row=None, step="", url=None, heard="", reason="", fix=""))
            it.update(kw)
            self.version += 1

    def set_row(self, r, **kw):
        with self.lock:
            self.rows.setdefault(r, {"text": "", "value": "", "why": "", "guess": ""}).update(kw)
            self.version += 1

    def add_fix(self, i, text):
        with self.lock:
            self.fixes[i] = text
            if i in self.items:
                self.items[i]["fix"] = text
            self.version += 1

    def add_step_fix(self, row, step, url, heard, text):
        with self.lock:
            self.step_fixes.append((row, step, url, heard, text))
            rr = self.rows.setdefault(row, {"text": "", "value": "", "why": "", "guess": ""})
            rr["text"] = set_step_line(rr["text"], step, text + CORRECTED_MARK)
            self.version += 1

    def take_fixes(self):
        with self.lock:
            f, self.fixes = self.fixes, {}
            return f

    def take_step_fixes(self):
        with self.lock:
            f, self.step_fixes = self.step_fixes, []
            return f

    def items_snapshot(self):
        with self.lock:
            return [dict(v) for _, v in sorted(self.items.items())]

    def rows_snapshot(self):
        with self.lock:
            return [(r, dict(v)) for r, v in sorted(self.rows.items())]


LIVE = LiveRun()


def live_load(out_path, ws, text_col, rs, extra_cols=None):
    """Nạp những gì file đã có vào LIVE (lúc bắt đầu chạy)."""
    LIVE.reset(out_path)
    for i in range(2, rs.max_row + 1):
        r = rs.cell(i, 1).value
        if r is None:
            continue
        m = URL_RE.search(str(rs.cell(i, 3).value or ""))
        LIVE.set_item(i, row=r, step=str(rs.cell(i, 2).value or ""), url=m.group(0) if m else None,
                      heard=str(rs.cell(i, 4).value or ""), reason=str(rs.cell(i, 5).value or ""),
                      fix=str(rs.cell(i, 6).value or "").strip())


def apply_live_fixes(ws, text_col, rs, log):
    """Ghi các câu sếp vừa sửa (trong lúc chạy) vào bảng. Trả về True nếu có thay đổi."""
    fx = LIVE.take_fixes()
    for row, step, url, heard, t in LIVE.take_step_fixes():
        i = upsert_review_row(rs, row, step, url, heard)
        fx[i] = t
        LIVE.set_item(i, row=int(row), step=step, url=url, heard=heard, reason=str(rs.cell(i, 5).value or ""), fix=t)
    if not fx:
        return False
    for i, t in fx.items():
        rs.cell(i, 6, t)
        rs.cell(i, 7, None)
    absorb_corrections(ws, text_col, rs, log)
    for i in fx:
        try:
            r = int(rs.cell(i, 1).value)
            LIVE.set_row(r, text=str(ws.cell(r, text_col).value or ""))
        except Exception:
            pass
    return True


def read_results(xlsx_path):
    """Đọc kết quả đã có trong file *_text.xlsx để xem trên giao diện: [(dòng, {text, value, why})]."""
    import openpyxl
    op = out_path_for(xlsx_path)
    if not os.path.exists(op):
        return []
    wb = openpyxl.load_workbook(op)
    try:
        ws, _, hr = find_sheet_and_column(wb, xlsx_path)
        cols = {c.value: c.column for c in ws[hr] if isinstance(c.value, str)}
        tc, sc = cols.get(OUT_HEADERS[0]), cols.get(OUT_HEADERS[1])
        vc, yc = cols.get(EVAL_HEADERS[0]), cols.get(EVAL_HEADERS[1])
        gc = cols.get(EVAL_HEADERS[2])
        out = []
        if not tc:
            return out
        for r in range(hr + 1, ws.max_row + 1):
            if not str(ws.cell(r, sc).value or "").startswith("Xong"):
                continue
            out.append((r, {"text": str(ws.cell(r, tc).value or ""),
                            "value": str(ws.cell(r, vc).value or "") if vc else "",
                            "why": str(ws.cell(r, yc).value or "") if yc else "",
                            "guess": str(ws.cell(r, gc).value or "") if gc else ""}))
        return out
    finally:
        wb.close()


# ----------------------------------------------------------------- Lõi
SETTINGS_FILE = os.path.join(SCRIPT_DIR, "_cai_dat.json")
SHORT_TEXT = "(cuộc gọi ngắn, bỏ qua)"


def is_skipped_text(t):
    t = str(t or "").strip()
    return t == SHORT_TEXT or t.startswith("(bỏ qua")


def read_settings():
    d = _load_json(SETTINGS_FILE)
    return {"min_call_sec": int(d.get("min_call_sec") or 0)}


def write_settings(**kw):
    import json
    d = read_settings()
    d.update(kw)
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)


def _secs(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v).strip()
    try:
        if ":" in t:
            sec = 0.0
            for x in t.split(":"):
                sec = sec * 60 + float(x)
            return sec
        return float(re.sub(r"[^\d.]", "", t) or "x")
    except ValueError:
        return None


def duration_col(ws, header_row):
    for c in ws[header_row]:
        if str(c.value or "").strip().lower().startswith("thời lượng"):
            return c.column
    return None


def call_durations(xlsx_path):
    """{dòng: số giây gọi} lấy từ cột "Thời lượng gọi" của file Excel gốc."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(xlsx_path, read_only=True)
        ws, _, header_row = find_sheet_and_column(wb, xlsx_path)
        heads = next(ws.iter_rows(min_row=header_row, max_row=header_row))
        col = next((c.column for c in heads if str(c.value or "").strip().lower().startswith("thời lượng")), None)
        out = {}
        if col:
            for r, row in enumerate(ws.iter_rows(min_row=header_row + 1, min_col=col, max_col=col, values_only=True),
                                    header_row + 1):
                v = _secs(row[0])
                if v is not None:
                    out[r] = v
        wb.close()
        return out
    except Exception:
        return {}


def call_names(xlsx_path):
    """{dòng: tên khách} lấy từ cột "Tên khách hàng" (hoặc "name") của file Excel gốc."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(xlsx_path, read_only=True)
        ws, _, header_row = find_sheet_and_column(wb, xlsx_path)
        heads = [str(c.value or "").strip().lower()
                 for c in next(ws.iter_rows(min_row=header_row, max_row=header_row))]
        col = next((i for i, h in enumerate(heads) if h.startswith("tên khách") or h == "họ tên"), None)
        if col is None:
            col = next((i for i, h in enumerate(heads) if h in ("name", "tên")), None)
        out = {}
        if col is not None:
            for r, row in enumerate(ws.iter_rows(min_row=header_row + 1, min_col=col + 1, max_col=col + 1,
                                                 values_only=True), header_row + 1):
                v = str(row[0] or "").strip()
                if v and v != "-":
                    out[r] = v.title() if (v.islower() or v.isupper()) else v
        wb.close()
        return out
    except Exception:
        return {}


def run(xlsx_path, mode, log, progress, stop_event, script_name=None):
    import openpyxl
    stage("Nhận diện · đang đọc file Excel...")

    base, _ = os.path.splitext(xlsx_path)
    out_path = base + "_text.xlsx"
    src = out_path if os.path.exists(out_path) else xlsx_path
    if src == out_path:
        log(f"Thấy file kết quả cũ, chạy tiếp từ đó: {os.path.basename(out_path)}")

    free_gb = shutil.disk_usage(os.path.dirname(os.path.abspath(out_path))).free / 1e9
    if free_gb < MIN_FREE_GB:
        log(f"Ổ đĩa chỉ còn {free_gb:.1f} GB, cần ít nhất {MIN_FREE_GB} GB. Dừng.")
        return

    wb = openpyxl.load_workbook(src)
    ws, link_col, header_row = find_sheet_and_column(wb, xlsx_path)
    text_col, status_col = ensure_out_columns(ws, header_row)
    seg_cols = find_segment_columns(ws, header_row, xlsx_path)
    if not seg_cols:
        raise ValueError("Chưa chọn cột ghi âm. Bấm \"Đổi tab / cột\" để chọn.")
    log(f"Sheet '{ws.title}'. Lấy lời khách từ {len(seg_cols)} cột: "
        + ", ".join(n for _, n in seg_cols) + ". Kết quả ghi vào 2 cột cuối.")

    rs, review_index = get_review_sheet(wb)
    absorb_corrections(ws, text_col, rs, log)
    live_load(out_path, ws, text_col, rs)
    for r in range(header_row + 1, ws.max_row + 1):
        if ws.cell(r, status_col).value == DONE_STATUS:
            LIVE.set_row(r, text=str(ws.cell(r, text_col).value or ""))
    learned = read_learned()
    learn_word_fixes(learned, log)
    fixes = read_fixes()
    if script_name and os.path.exists(script_path(script_name)):
        keywords, steps = read_script(script_path(script_name))
        log(f"Kịch bản: {script_name}")
    else:
        keywords, steps = "", {}
        log("Không dùng kịch bản.")
    prompts = build_prompts([n for _, n in seg_cols], keywords, steps, learned)
    corrections = {}
    for (r, step), i in review_index.items():
        v = rs.cell(i, 6).value
        if v is not None and str(v).strip():
            corrections[(r, step)] = str(v).strip()
    if any(prompts.values()):
        log("Dùng kịch bản làm gợi ý cho phần mềm nghe.")

    check_cols = sorted({link_col} | {c for c, _ in seg_cols})

    def has_call(r):
        return any(extract_url(ws.cell(r, c)) for c in check_cols)

    min_sec = read_settings()["min_call_sec"]
    dcol = duration_col(ws, header_row) if min_sec else None
    n_short = 0
    min_ans = int((load_layout(xlsx_path) or {}).get("min_answers") or 0)
    n_few = 0
    jobs = []
    for r in range(header_row + 1, ws.max_row + 1):
        if not has_call(r):
            continue
        if ws.cell(r, status_col).value == DONE_STATUS:
            continue
        if dcol:
            d = _secs(ws.cell(r, dcol).value)
            if d is not None and d < min_sec:
                ws.cell(r, text_col, SHORT_TEXT)
                ws.cell(r, status_col, DONE_STATUS)
                LIVE.set_row(r, text=SHORT_TEXT)
                n_short += 1
                continue
        segs = [(name, u) for col, name in seg_cols
                for u in [extract_url(ws.cell(r, col))] if u]
        if min_ans and len(segs) < min_ans:
            ft = f"(bỏ qua: khách chỉ trả lời {len(segs)} câu)"
            ws.cell(r, text_col, ft)
            ws.cell(r, status_col, DONE_STATUS)
            LIVE.set_row(r, text=ft)
            n_few += 1
            continue
        jobs.append((r, segs))
    total_rows = sum(1 for r in range(header_row + 1, ws.max_row + 1) if has_call(r))
    done_before = total_rows - len(jobs)
    if n_short:
        log(f"Bỏ qua {n_short} cuộc gọi dưới {min_sec} giây (khách dập máy sớm).")
    if n_few:
        log(f"Bỏ qua {n_few} cuộc khách trả lời chưa tới {min_ans} câu (không nghe tới câu bot hỏi thứ {min_ans}).")
    log(f"Tổng {total_rows} cuộc gọi, đã xong {done_before}, còn {len(jobs)}.")
    if not jobs:
        log("Không còn gì để làm.")
        stage(f"Nhận diện · đã xong cả {total_rows} cuộc từ trước")
        progress(total_rows, total_rows, 0)
        apply_live_fixes(ws, text_col, rs, log)
        save_wb(wb, out_path, log)
        return out_path

    progress(done_before, total_rows, 0)
    stage(f"Nhận diện · đang nạp model (thường 1–8 phút) · còn {len(jobs)}/{total_rows} cuộc")
    model = load_model(mode, log)
    tmp = tempfile.mkdtemp(prefix="ghiam2text_")
    keep_awake(True)
    t0 = time.time()
    ok = err = 0
    try:
        for i, (r, segs) in enumerate(jobs, 1):
            if stop_event.is_set():
                log("Đã tạm dừng. Lần sau mở lại sẽ chạy tiếp.")
                break
            audio = os.path.join(tmp, f"row{r}.wav")
            try:
                lines = []
                for name, url in segs:
                    if (r, name) in corrections:      # sếp đã nghe lại đoạn này
                        lines.append(f"{name}: {corrections[(r, name)]}{CORRECTED_MARK}")
                        continue
                    try:
                        stage(f"Nhận diện · cuộc {done_before + i}/{total_rows} (dòng {r}) · {name}: đang tải ghi âm")
                        download(url, audio)
                        stage(f"Nhận diện · cuộc {done_before + i}/{total_rows} (dòng {r}) · {name}: đang nghe")
                        heard, reason = transcribe_segment(model, audio, prompts.get(name))
                        heard = apply_fixes(heard, fixes)
                        lines.append(f"{name}: {heard}")
                    finally:
                        if os.path.exists(audio):
                            os.remove(audio)
                    key = (r, name)
                    if reason:
                        i_rs = review_index.get(key)
                        if i_rs is None:
                            i_rs = rs.max_row + 1
                            review_index[key] = i_rs
                            rs.cell(i_rs, 1, r)
                            rs.cell(i_rs, 2, name)
                        link = rs.cell(i_rs, 3, f'=HYPERLINK("{url}","Nghe")')
                        try:
                            from openpyxl.styles import Font
                            link.font = Font(color="0563C1", underline="single")
                        except Exception:
                            pass
                        rs.cell(i_rs, 4, heard)
                        rs.cell(i_rs, 5, reason)
                        LIVE.set_item(i_rs, row=r, step=name, url=url, heard=heard, reason=reason)
                    elif key in review_index:          # lần này nghe rõ rồi
                        rs.cell(review_index[key], 5, "lần sau nghe rõ")
                        LIVE.set_item(review_index[key], reason="lần sau nghe rõ")
                text = "\n".join(lines) or "(khách không nói gì / không có đoạn lời khách)"
                ws.cell(r, text_col, text)
                ws.cell(r, status_col, DONE_STATUS)
                LIVE.set_row(r, text=text)
                ok += 1
                log(f"[{done_before + i}/{total_rows}] dòng {r}: " + text.replace("\n", " | ")[:120])
            except Exception as e:
                ws.cell(r, status_col, f"Lỗi: {e}")
                err += 1
                log(f"[{done_before + i}/{total_rows}] dòng {r}: LỖI {e}")
            apply_live_fixes(ws, text_col, rs, log)
            save_wb(wb, out_path, log)
            elapsed = time.time() - t0
            remain = elapsed / i * (len(jobs) - i)
            progress(done_before + i, total_rows, remain)
    finally:
        keep_awake(False)
        shutil.rmtree(tmp, ignore_errors=True)
        if apply_live_fixes(ws, text_col, rs, log):
            save_wb(wb, out_path, log)
            learn_word_fixes(read_learned(), log)
    log(f"Hoàn tất: {ok} xong, {err} lỗi, mất {(time.time() - t0) / 60:.1f} phút.")
    n_review = sum(1 for i in range(2, rs.max_row + 1)
                   if rs.cell(i, 5).value != "lần sau nghe rõ" and not rs.cell(i, 6).value)
    if n_review:
        log(f"Có {n_review} đoạn cần sếp nghe lại ở tab '{REVIEW_SHEET}'. Gõ câu nghe được vào cột F, "
            "lưu file, rồi chạy lại để phần mềm học.")
    log(f"File kết quả: {out_path}")
    return out_path


# ----------------------------------------------------------------- Lưu kịch bản / bảng sửa từ
def write_script(keywords, steps, name):
    """steps: list (tên bước, câu hỏi, [từ / cụm từ khách hay nói])."""
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    lines = ["# KỊCH BẢN UCALL - sửa trong phần mềm (trang Kịch bản).", ""]
    lines.append("TU_KHOA: " + (keywords or "").replace("\n", " ").strip())
    for step, q, answers in steps:
        step = step.strip()
        if not step:
            continue
        lines += ["", f"[{step}]", "HOI: " + (q or "").replace("\n", " ").strip(),
                  "TRA_LOI: " + ", ".join(a.strip() for a in answers if a.strip())]
    with open(script_path(name), "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines) + "\n")


def read_fix_rows():
    """[(chữ sai, chữ đúng, tự học?)] từ sua_tu.txt."""
    ensure_text_file(FIX_FILE, DEFAULT_FIX)
    rows = []
    with open(FIX_FILE, encoding="utf-8-sig") as f:
        for line in f:
            if line.lstrip().startswith("#") or "=>" not in line:
                continue
            body, _, comment = line.partition("#")
            a, b = (x.strip() for x in body.split("=>", 1))
            if a:
                rows.append((a, b, "tự học" in comment))
    return rows


def write_fix_rows(rows):
    out = ["# BẢNG SỬA TỪ - sửa trong phần mềm (trang Sửa từ). Mỗi dòng: chữ sai => chữ đúng"]
    for a, b, auto in rows:
        if a.strip():
            out.append(f"{a.strip()} => {b.strip()}" + ("  # tự học" if auto else ""))
    with open(FIX_FILE, "w", encoding="utf-8-sig") as f:
        f.write("\n".join(out) + "\n")


# ----------------------------------------------------------------- Đánh giá khách bằng Claude
EVAL_HEADERS = ["Giá trị KH (Claude)", "Lý do (Claude)", "Lời khách (Claude đoán)"]
LEARN_IN_PROMPT = 80
EVAL_DEFAULT_LEVELS = ["Nóng", "Ấm", "Lạnh", "Không quan tâm"]
EVAL_BATCH = 20
EVAL_MODELS = {"Haiku": "haiku", "Sonnet": "sonnet", "Opus": "opus"}
EVAL_EXAMPLE = ("Chiến dịch gọi giới thiệu căn hộ. Đánh giá mức quan tâm mua của khách:\n"
                "- Nóng: khách hỏi giá, hỏi vị trí, nói có nhu cầu, đồng ý nhận thông tin / Zalo.\n"
                "- Ấm: khách bảo đang bận, hẹn gọi lại, chưa nói rõ nhưng không từ chối.\n"
                "- Lạnh: trả lời qua loa, không hỏi gì thêm.\n"
                "- Không quan tâm: từ chối, bảo không có nhu cầu, nhầm số, chửi.")


def eval_path(script_name):
    return os.path.join(SCRIPT_DIR, _safe_name(script_name) + ".danhgia.json")


def read_eval(script_name):
    """Cài đặt đánh giá của một kịch bản: prompt, các mức, tự chạy, model."""
    d = _load_json(eval_path(script_name)) if script_name else {}
    return {"prompt": d.get("prompt", ""), "levels": d.get("levels") or list(EVAL_DEFAULT_LEVELS),
            "auto": bool(d.get("auto", True)), "model": d.get("model", "sonnet")}


def norm_eval(d):
    d = d or {}
    return {"prompt": d.get("prompt", ""), "levels": d.get("levels") or list(EVAL_DEFAULT_LEVELS),
            "auto": bool(d.get("auto", True)), "model": d.get("model", "sonnet")}


def write_eval(script_name, cfg):
    import json
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    with open(eval_path(script_name), "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)


def find_claude():
    """Đường dẫn Claude Code trên máy (cài bằng bộ cài chính thức hoặc npm)."""
    p = shutil.which("claude")
    if p:
        return p
    home = os.path.expanduser("~")
    for c in (os.path.join(home, ".local", "bin", "claude.exe"),
              os.path.join(home, ".local", "bin", "claude"),
              os.path.join(os.environ.get("APPDATA", ""), "npm", "claude.cmd"),
              os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "claude", "claude.exe")):
        if c and os.path.exists(c):
            return c
    return None


def _claude_cmd(exe, args):
    if exe.lower().endswith((".cmd", ".bat")):
        return ["cmd", "/c", exe] + args
    return [exe] + args


def ask_claude(system_text, user_text, model="sonnet", timeout=600):
    """Gọi `claude -p` (dùng tài khoản Claude đã đăng nhập trên máy). Trả về chữ Claude trả lời."""
    import json
    import subprocess
    exe = find_claude()
    if not exe:
        raise RuntimeError("Chưa cài Claude Code trên máy này.")
    work = tempfile.mkdtemp(prefix="ghiam2text_claude_")
    try:
        sp = os.path.join(work, "huong_dan.txt")
        with open(sp, "w", encoding="utf-8") as f:
            f.write(system_text)
        args = ["-p", "--output-format", "json", "--model", model, "--system-prompt-file", sp,
                "--disallowedTools", "*", "--max-turns", "1", "--no-session-persistence"]
        flags = 0x08000000 if os.name == "nt" else 0      # CREATE_NO_WINDOW
        r = subprocess.run(_claude_cmd(exe, args), input=user_text.encode("utf-8"), cwd=work,
                           capture_output=True, timeout=timeout, creationflags=flags)
        out = r.stdout.decode("utf-8", "replace").strip()
        try:
            data = json.loads(out)
        except Exception:
            raise RuntimeError((out or r.stderr.decode("utf-8", "replace")).strip()[:300] or "Claude không trả lời.")
        if data.get("is_error") or data.get("subtype", "success") != "success":
            raise RuntimeError(str(data.get("result") or data.get("subtype"))[:300])
        return data.get("result") or ""
    finally:
        shutil.rmtree(work, ignore_errors=True)


def open_claude_login():
    """Mở cửa sổ `claude auth login` để sếp đăng nhập tài khoản Claude (Max) trên trình duyệt."""
    import subprocess
    exe = find_claude()
    if not exe:
        raise RuntimeError("Chưa cài Claude Code trên máy này.")
    flags = 0x00000010 if os.name == "nt" else 0          # CREATE_NEW_CONSOLE: hiện cửa sổ riêng
    return subprocess.Popen(_claude_cmd(exe, ["auth", "login"]), creationflags=flags)


def claude_status():
    """(ok, câu mô tả) để hiện trên giao diện."""
    import subprocess
    exe = find_claude()
    if not exe:
        return False, "Chưa cài Claude Code trên máy này."
    try:
        flags = 0x08000000 if os.name == "nt" else 0
        v = subprocess.run(_claude_cmd(exe, ["--version"]), capture_output=True, timeout=60,
                           creationflags=flags).stdout.decode("utf-8", "replace").strip()
    except Exception as e:
        return False, f"Không chạy được Claude Code: {e}"
    try:
        ans = ask_claude("Trả lời đúng một chữ: OK", "Kiểm tra", model="haiku", timeout=120)
    except Exception as e:
        return False, f"Claude Code {v} đã cài nhưng chưa dùng được: {e}"
    return True, f"Claude Code {v} đã sẵn sàng (trả lời: {ans.strip()[:20]})."


def _extract_json(text):
    import json
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("Claude không trả về JSON")
    return json.loads(m.group(0))


def learned_pairs(limit=LEARN_IN_PROMPT):
    """Các cặp (bước, máy nghe, sếp sửa) gần nhất, bỏ trùng và bỏ cặp giống nhau."""
    seen, out = set(), []
    for step, heard, fixed in reversed(read_learned()):
        h, f = heard.strip(), fixed.strip()
        if not f or h.lower() == f.lower() or f.strip("() .").lower() == "không nghe rõ":
            continue
        k = (step, h.lower(), f.lower())
        if k in seen:
            continue
        seen.add(k)
        out.append((step, h, f))
        if len(out) >= limit:
            break
    return list(reversed(out))


def build_eval_system(cfg, script_name):
    levels = ", ".join(cfg["levels"])
    lines = ["Bạn là người đánh giá chất lượng khách hàng tiềm năng cho đội telesale ở Việt Nam.",
             "Dữ liệu là lời khách nói trong cuộc gọi tự động (bot hỏi, khách trả lời), đã chuyển từ ghi âm "
             "sang chữ bằng máy nên có thể sai chính tả hoặc thiếu chữ. Hãy đoán ý khách hợp lý.",
             "", "HƯỚNG DẪN ĐÁNH GIÁ CỦA CHIẾN DỊCH:", cfg["prompt"].strip() or "(không có, tự đánh giá mức quan tâm)",
             "", f"Chỉ được chọn một trong các mức: {levels}."]
    if script_name and os.path.exists(script_path(script_name)):
        _, steps = read_script(script_path(script_name))
        q = [f"- {s}: {v[0]}" for s, v in steps.items() if v[0]]
        if q:
            lines += ["", "Câu bot hỏi ở từng bước:"] + q
    pairs = learned_pairs()
    if pairs:
        lines += ["", "NHỮNG LẦN SẾP ĐÃ NGHE LẠI VÀ SỬA (bước | máy nghe thành → khách thực sự nói). "
                  "Dùng để biết máy hay nghe sai thế nào ở chiến dịch này:"]
        lines += [f"- {st_} | {h} → {f}" for st_, h, f in pairs]
    lines += ["", "VIỆC 1 - ĐOÁN LẠI LỜI KHÁCH: với từng bước, đoán câu khách thực sự nói, dựa vào câu bot hỏi, "
              "các lần sếp đã sửa ở trên và các câu trả lời khác của chính khách đó. Sửa chữ nghe sai cho hợp lý, "
              "không bịa thêm ý. Đoạn có ghi [sếp đã sửa] thì giữ nguyên. Đoạn \"(không nghe rõ)\" mà không đoán "
              "được thì giữ nguyên \"(không nghe rõ)\".",
              "VIỆC 2 - ĐÁNH GIÁ: dựa trên lời đã đoán lại, chọn mức và nêu lý do.",
              "", "Trả lời CHỈ bằng JSON, không giải thích thêm, đúng dạng:",
              '{"ket_qua": [{"dong": <số dòng>, "doan": {"<tên bước>": "<câu khách nói>"}, '
              '"muc": "<một mức ở trên>", "ly_do": "<lý do ngắn, tiếng Việt>"}]}',
              "Mỗi dòng đầu vào phải có đúng một kết quả, \"doan\" giữ đúng tên các bước của dòng đó."]
    return "\n".join(lines)


def evaluate(xlsx_path, script_name, log, progress, stop_event, force=False, cfg=None):
    """Đánh giá giá trị khách cho file *_text.xlsx bằng Claude. Ghi 2 cột cuối, lưu sau mỗi lượt."""
    import json
    import openpyxl
    out_path = out_path_for(xlsx_path)
    if not os.path.exists(out_path):
        raise ValueError("Chưa có file kết quả, sếp chạy chuyển đổi trước.")
    cfg = norm_eval(cfg) if cfg else read_eval(script_name)
    wb = openpyxl.load_workbook(out_path)
    ws, _, header_row = find_sheet_and_column(wb, xlsx_path)
    text_col, status_col = ensure_out_columns(ws, header_row)
    cols = {}
    for c in ws[header_row]:
        if c.value in EVAL_HEADERS:
            cols[c.value] = c.column
    nxt = ws.max_column + 1
    for h in EVAL_HEADERS:
        if h not in cols:
            ws.cell(header_row, nxt, h)
            cols[h] = nxt
            nxt += 1
    lvl_col, why_col, guess_col = cols[EVAL_HEADERS[0]], cols[EVAL_HEADERS[1]], cols[EVAL_HEADERS[2]]
    rs, _ = get_review_sheet(wb)
    if not (LIVE.active and LIVE.path == out_path):
        live_load(out_path, ws, text_col, rs)
    for r in range(header_row + 1, ws.max_row + 1):
        if str(ws.cell(r, status_col).value or "").startswith("Xong"):
            LIVE.set_row(r, text=str(ws.cell(r, text_col).value or ""),
                         value=str(ws.cell(r, lvl_col).value or ""), why=str(ws.cell(r, why_col).value or ""),
                         guess=str(ws.cell(r, guess_col).value or ""))
    todo = []
    for r in range(header_row + 1, ws.max_row + 1):
        if not str(ws.cell(r, status_col).value or "").startswith("Xong"):
            continue
        if ws.cell(r, lvl_col).value and ws.cell(r, guess_col).value and not force:
            continue
        t = str(ws.cell(r, text_col).value or "")
        if is_skipped_text(t):
            continue
        todo.append((r, t.replace(CORRECTED_MARK, " [sếp đã sửa]")))
    if not todo:
        log("Đánh giá: không còn khách nào cần đánh giá.")
        apply_live_fixes(ws, text_col, rs, log)
        save_wb(wb, out_path, log)
        return out_path
    stage(f"Claude đánh giá · chuẩn bị {len(todo)} khách")
    if force:
        progress(0, len(todo), (len(todo) + EVAL_BATCH - 1) // EVAL_BATCH * 60)
    last_err = None
    log(f"Đánh giá bằng Claude ({cfg['model']}): {len(todo)} khách, mỗi lượt {EVAL_BATCH} khách, "
        f"kèm {len(learned_pairs())} câu sếp đã sửa để Claude đoán lại lời khách.")
    system = build_eval_system(cfg, script_name)
    levels = cfg["levels"]
    done = 0
    t0 = time.time()
    for b in range(0, len(todo), EVAL_BATCH):
        if stop_event.is_set():
            log("Đánh giá: đã tạm dừng.")
            break
        batch = todo[b:b + EVAL_BATCH]
        nb = (len(todo) + EVAL_BATCH - 1) // EVAL_BATCH
        stage(f"Claude đánh giá · lượt {b // EVAL_BATCH + 1}/{nb} (khách {b + 1}–{b + len(batch)}/{len(todo)}) "
              f"· đang chờ Claude trả lời")
        payload = json.dumps([{"dong": r, "loi_khach": t} for r, t in batch], ensure_ascii=False, indent=0)
        res = None
        for attempt in range(2):
            try:
                res = _extract_json(ask_claude(system, "Đánh giá các khách sau:\n" + payload, cfg["model"]))
                break
            except Exception as e:
                last_err = e
                log(f"Đánh giá: lượt {b // EVAL_BATCH + 1} lỗi ({e})" + (", thử lại..." if attempt == 0 else ""))
        if res is None:
            if done:
                save_wb(wb, out_path, log)
            raise RuntimeError(f"Claude lỗi ở lượt {b // EVAL_BATCH + 1}/{nb}, đã xong {done}/{len(todo)} khách: "
                               f"{last_err}")
        got = 0
        for item in res.get("ket_qua", []):
            try:
                r = int(item.get("dong"))
            except Exception:
                continue
            if r not in {x[0] for x in batch}:
                continue
            muc = str(item.get("muc", "")).strip()
            match = next((l for l in levels if l.lower() == muc.lower()), muc)
            ws.cell(r, lvl_col, match)
            ws.cell(r, why_col, str(item.get("ly_do", "")).strip())
            dg = item.get("doan")
            if isinstance(dg, dict):
                guess = "\n".join(f"{k}: {str(v).strip()}" for k, v in dg.items())
            else:
                guess = str(dg or "").strip()
            guess = guess.replace(" [sếp đã sửa]", "").replace("[sếp đã sửa]", "")
            ws.cell(r, guess_col, guess)
            LIVE.set_row(r, value=match, why=str(item.get("ly_do", "")).strip(), guess=guess)
            got += 1
        done += len(batch)
        apply_live_fixes(ws, text_col, rs, log)
        save_wb(wb, out_path, log)
        log(f"Đánh giá: {min(b + EVAL_BATCH, len(todo))}/{len(todo)} khách (lượt này nhận {got}/{len(batch)}).")
        el = time.time() - t0
        progress(done, len(todo), el / done * (len(todo) - done))
    counts = {}
    for r in range(header_row + 1, ws.max_row + 1):
        v = ws.cell(r, lvl_col).value
        if v:
            counts[v] = counts.get(v, 0) + 1
    if counts:
        log("Kết quả đánh giá: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    if apply_live_fixes(ws, text_col, rs, log):
        save_wb(wb, out_path, log)
    return out_path


# ----------------------------------------------------------------- Job: xuất / nhập để máy khác chạy tiếp
JOB_EXT = ".ghiamjob"
JOB_DIR = os.path.join(APP_DIR, "job_nhan")


def export_job(item, dest):
    """Đóng gói 1 job (file Excel gốc + file kết quả đang làm dở + tab/cột + kịch bản + prompt đánh giá)."""
    import json
    import zipfile
    p = item["path"]
    sname = item.get("script") or ""
    meta = {"version": 1, "job_id": item.get("job_id", ""), "file": os.path.basename(p), "script": sname,
            "eval": item.get("eval"),
            "layout": load_layout(p), "status": item.get("status", ""), "from": os.environ.get("COMPUTERNAME", ""),
            "time": time.strftime("%Y-%m-%d %H:%M")}
    if sname and os.path.exists(script_path(sname)):
        with open(script_path(sname), encoding="utf-8") as f:
            meta["script_text"] = f.read()
    if sname and os.path.exists(eval_path(sname)):
        meta["script_eval"] = read_eval(sname)
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("job.json", json.dumps(meta, ensure_ascii=False, indent=1))
        z.write(p, "goc/" + os.path.basename(p))
        op = out_path_for(p)
        if os.path.exists(op):
            z.write(op, "ket_qua/" + os.path.basename(op))
    return dest


def read_job(zpath):
    import json
    import zipfile
    with zipfile.ZipFile(zpath) as z:
        meta = json.loads(z.read("job.json").decode("utf-8"))
        meta["has_result"] = any(n.startswith("ket_qua/") for n in z.namelist())
    return meta


def import_job(zpath, target_path=None, log=lambda m: None):
    """Giải nén job. target_path: file Excel gốc đã có trên máy này (để ghi kết quả đè lên), None thì tạo thư mục mới.
    Trả về dict job cho danh sách."""
    import zipfile
    meta = read_job(zpath)
    with zipfile.ZipFile(zpath) as z:
        names = z.namelist()
        if target_path is None:
            folder = os.path.join(JOB_DIR, campaign_key(meta["file"]) + "_" + time.strftime("%Y%m%d_%H%M%S"))
            os.makedirs(folder, exist_ok=True)
            target_path = os.path.join(folder, meta["file"])
            with open(target_path, "wb") as f:
                f.write(z.read("goc/" + meta["file"]))
        res = [n for n in names if n.startswith("ket_qua/") and not n.endswith("/")]
        if res:
            with open(out_path_for(target_path), "wb") as f:
                f.write(z.read(res[0]))
    if meta.get("layout"):
        save_layout(target_path, meta["layout"])
    sname = meta.get("script") or ""
    if sname and meta.get("script_text") is not None:
        old = None
        if os.path.exists(script_path(sname)):
            with open(script_path(sname), encoding="utf-8") as f:
                old = f.read()
        if old is None:
            os.makedirs(SCRIPT_DIR, exist_ok=True)
            with open(script_path(sname), "w", encoding="utf-8") as f:
                f.write(meta["script_text"])
            log(f"Nhận kịch bản mới \"{sname}\" từ job.")
        elif old.strip() != meta["script_text"].strip():
            sname2 = sname + " (máy " + (meta.get("from") or "khác") + ")"
            with open(script_path(sname2), "w", encoding="utf-8") as f:
                f.write(meta["script_text"])
            log(f"Kịch bản \"{sname}\" trên máy này khác bản trong job, lưu bản trong job thành \"{sname2}\".")
            sname = sname2
        if meta.get("script_eval") and not os.path.exists(eval_path(sname)):
            write_eval(sname, meta["script_eval"])
    if sname:
        remember_script(target_path, sname)
    st = meta.get("status", "")
    return {"path": target_path, "script": sname, "eval": meta.get("eval"), "job_id": meta.get("job_id") or new_job_id(),
            "status": "Xong" if st.startswith("Xong") else "Chờ", "no_script": not sname}


# ----------------------------------------------------------------- Đồng bộ job giữa các máy qua n8n
SYNC_FILE = os.path.join(SCRIPT_DIR, "_dong_bo.json")
SYNC_EVERY = 300          # giây: đang chạy thì 5 phút đẩy một lần; lúc rảnh 5 phút xem máy kia một lần
LOCK_STALE = 20 * 60      # khóa quá 20 phút không cập nhật coi như máy kia đã tắt


def new_job_id():
    import uuid
    return uuid.uuid4().hex[:12]


def machine_name():
    return os.environ.get("COMPUTERNAME") or socket.gethostname()


def read_sync():
    d = _load_json(SYNC_FILE)
    return d if d.get("url") and d.get("key") else None


def write_sync(link):
    """link dạng https://.../webhook/...#MÃ. Trả về dict đã lưu, hoặc None nếu xóa ghép."""
    import json
    link = (link or "").strip()
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    if not link:
        if os.path.exists(SYNC_FILE):
            os.remove(SYNC_FILE)
        return None
    if "#" not in link or not link.startswith("http"):
        raise ValueError("Link ghép máy phải có dạng https://...#mã")
    url, key = link.split("#", 1)
    d = {"url": url.strip(), "key": key.strip()}
    with open(SYNC_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    return d


def sync_link(cfg):
    return f"{cfg['url']}#{cfg['key']}" if cfg else ""


def sync_call(action, cfg=None, timeout=120, **body):
    import json
    cfg = cfg or read_sync()
    if not cfg:
        raise RuntimeError("chưa ghép máy")
    data = json.dumps(dict(body, key=cfg["key"], action=action), ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(cfg["url"], data=data, method="POST",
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


def job_progress(xlsx):
    """(số dòng đã xong, tổng số cuộc) đọc từ file kết quả, nhanh, chỉ đọc."""
    import openpyxl
    op = out_path_for(xlsx)
    if not os.path.exists(op):
        return 0, 0
    try:
        wb = openpyxl.load_workbook(op, read_only=True)
        ws, _, header_row = find_sheet_and_column(wb, xlsx)
        heads = [c.value for c in next(ws.iter_rows(min_row=header_row, max_row=header_row))]
        sc = heads.index(OUT_HEADERS[1]) if OUT_HEADERS[1] in heads else None
        done = total = 0
        for row in ws.iter_rows(min_row=header_row + 1, values_only=True):
            if not any(v not in (None, "") for v in row):
                continue
            total += 1
            if sc is not None and sc < len(row) and str(row[sc] or "").startswith("Xong"):
                done += 1
        wb.close()
        return done, total
    except Exception:
        return 0, 0


def job_meta(item, status=None, lock=None):
    done, total = job_progress(item["path"])
    m = machine_name()
    return {"job_id": item["job_id"], "file": os.path.basename(item["path"]), "script": item.get("script") or "",
            "status": status or item.get("status", "Chờ"), "done": done, "total": total, "machine": m,
            "lock_by": m if lock else "", "lock_at": time.strftime("%Y-%m-%d %H:%M:%S") if lock else "",
            "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"), "drive_id": item.get("drive_id", ""),
            "version": int(item.get("sync_ver", 0)) + 1, "deleted": False}


def push_job(item, status=None, lock=False, log=lambda m: None):
    """Đẩy gói job lên n8n/Drive. Cập nhật item (drive_id, sync_ver, synced_mtime)."""
    import base64
    import tempfile
    if not item.get("job_id"):
        item["job_id"] = new_job_id()
    tmp = os.path.join(tempfile.gettempdir(), f"ghiam_{item['job_id']}{JOB_EXT}")
    export_job(item, tmp)
    with open(tmp, "rb") as f:
        b64 = base64.b64encode(f.read()).decode("ascii")
    os.remove(tmp)
    job = job_meta(item, status, lock)
    try:
        res = sync_call("push", job=job, data_b64=b64)
    except RuntimeError:
        if not job["drive_id"]:
            raise
        job["drive_id"] = ""            # file trên Drive bị xóa tay: tải lên file mới
        res = sync_call("push", job=job, data_b64=b64)
    item["drive_id"] = res.get("drive_id") or job["drive_id"]
    item["sync_ver"] = job["version"]
    item["synced_mtime"] = _job_mtime(item["path"])
    return job


def set_lock(item, lock, status=None):
    job = job_meta(item, status, lock)
    job["version"] = int(item.get("sync_ver", 0))      # chỉ đổi khóa/trạng thái, file không đổi
    sync_call("meta", job=job)


def delete_remote(item):
    sync_call("delete", job={"job_id": item.get("job_id", ""), "drive_id": item.get("drive_id", "")})


def pull_job(row, target_path=None, log=lambda m: None):
    import base64
    import tempfile
    res = sync_call("pull", drive_id=row["drive_id"])
    tmp = os.path.join(tempfile.gettempdir(), f"ghiam_pull_{row['job_id']}{JOB_EXT}")
    with open(tmp, "wb") as f:
        f.write(base64.b64decode(res["data_b64"]))
    try:
        it = import_job(tmp, target_path, log)
    finally:
        os.remove(tmp)
    it["job_id"] = row["job_id"]
    it["drive_id"] = row["drive_id"]
    it["sync_ver"] = int(row.get("version") or 0)
    it["synced_mtime"] = _job_mtime(it["path"])
    st = str(row.get("status") or "")
    it["status"] = "Xong" if st.startswith("Xong") else "Chờ"
    return it


def _job_mtime(p):
    op = out_path_for(p)
    return max(os.path.getmtime(x) for x in (p, op) if os.path.exists(x))


def lock_owner(row):
    """Tên máy khác đang giữ job (khóa còn hiệu lực), hoặc None."""
    if not row or not row.get("lock_by") or row["lock_by"] == machine_name():
        return None
    try:
        t = time.mktime(time.strptime(row.get("lock_at", ""), "%Y-%m-%d %H:%M:%S"))
        if time.time() - t > LOCK_STALE:
            return None
    except Exception:
        return None
    return row["lock_by"]


def out_path_for(xlsx_path):
    base, _ = os.path.splitext(xlsx_path)
    return xlsx_path if base.endswith("_text") else base + "_text.xlsx"


def segment_names_in(xlsx_path):
    import openpyxl
    wb = openpyxl.load_workbook(xlsx_path)
    try:
        ws, _, header_row = find_sheet_and_column(wb, xlsx_path)
        return [n for _, n in find_segment_columns(ws, header_row, xlsx_path)]
    finally:
        wb.close()


class Player:
    """Phát âm thanh đã tăng âm, tua được tới giây bất kỳ (winsound không tua được nên ghi lại
    phần còn lại thành file wav mới rồi phát từ đó)."""
    SR = 16000

    def __init__(self):
        self.pcm = None
        self.url = None
        self.offset = 0.0
        self.start_t = None
        self.playing = False
        self.n = 0
        self.lock = threading.Lock()

    @property
    def dur(self):
        return len(self.pcm) / self.SR if self.pcm is not None else 0.0

    def position(self):
        if self.playing and self.start_t is not None:
            p = self.offset + (time.monotonic() - self.start_t)
            if p >= self.dur:
                self.playing = False
                self.offset = self.dur
                return self.dur
            return p
        return self.offset

    def load(self, pcm, url=None):
        with self.lock:
            self.pcm = pcm
            self.url = url
            self.offset = 0.0
            self.playing = False

    def _purge(self):
        if os.name == "nt":
            try:
                import winsound
                winsound.PlaySound(None, 0)
            except Exception:
                pass

    def play_from(self, sec=None):
        import wave
        with self.lock:
            if self.pcm is None:
                return
            sec = self.offset if sec is None else sec
            sec = max(0.0, min(float(sec), self.dur))
            if sec >= self.dur - 0.05:
                sec = 0.0
            self._purge()
            self.n += 1
            tmp = os.path.join(tempfile.gettempdir(), "ghiam2text_nghe")
            os.makedirs(tmp, exist_ok=True)
            dst = os.path.join(tmp, f"seek_{self.n % 3}.wav")
            part = self.pcm[int(sec * self.SR):]
            try:
                with wave.open(dst, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(self.SR)
                    w.writeframes(part.tobytes())
            except OSError:
                return
            if os.name == "nt":
                import winsound
                winsound.PlaySound(dst, winsound.SND_FILENAME | winsound.SND_ASYNC)
            self.offset = sec
            self.start_t = time.monotonic()
            self.playing = True

    def pause(self):
        with self.lock:
            self.offset = self.position()
            self.playing = False
            self._purge()

    def stop(self):
        with self.lock:
            self.playing = False
            self._purge()


PLAYER = Player()


def stop_audio():
    PLAYER.stop()


def row_media(xlsx_path):
    """{dòng: {"full": link ghi âm cả cuộc, "segs": [(bước, link)]}} từ file Excel gốc."""
    import openpyxl
    wb = openpyxl.load_workbook(xlsx_path)
    ws, _, header_row = find_sheet_and_column(wb, xlsx_path)
    seg_cols = find_segment_columns(ws, header_row, xlsx_path)
    full_col = next((c.column for c in ws[header_row] if str(c.value or "").strip().lower() == LINK_HEADER.lower()), None)
    out = {}
    for r in range(header_row + 1, ws.max_row + 1):
        full = extract_url(ws.cell(r, full_col)) if full_col else None
        segs = [(n, u) for c, n in seg_cols for u in [extract_url(ws.cell(r, c))] if u]
        if full or segs:
            out[r] = {"full": full, "segs": segs}
    return out


def step_text(text, step):
    for line in (text or "").split("\n"):
        if line.startswith(step + ":"):
            return line[len(step) + 1:].replace(CORRECTED_MARK, "").strip()
    return ""


def play_url(url, log=lambda m: None, wanted=lambda: True):
    """Tải đoạn ghi âm, tăng âm cho dễ nghe rồi phát (Windows)."""
    import numpy as np
    tmp = os.path.join(tempfile.gettempdir(), "ghiam2text_nghe")
    os.makedirs(tmp, exist_ok=True)
    if PLAYER.url == url and PLAYER.pcm is not None:
        if wanted():
            PLAYER.play_from(0)
        return PLAYER.dur
    tag = f"{threading.get_ident()}"
    src = os.path.join(tmp, f"src_{tag}.wav")
    download(url, src)
    if not wanted():
        return 0.0
    audio = decode_audio(src)
    peak = float(np.max(np.abs(audio))) or 1.0
    pcm = (audio / peak * 0.9 * 32767).astype("<i2")
    if not wanted():
        return 0.0
    PLAYER.load(pcm, url)
    PLAYER.play_from(0)
    return len(audio) / 16000.0


class ReviewBook:
    """Mở file kết quả để nghe lại / sửa câu ngay trong phần mềm."""

    def __init__(self, path):
        import openpyxl
        self.path = path
        self.wb = openpyxl.load_workbook(path)
        self.ws, _, self.header_row = find_sheet_and_column(self.wb, path)
        self.text_col, self.status_col = ensure_out_columns(self.ws, self.header_row)
        self.rs, _ = get_review_sheet(self.wb)

    def items(self):
        out = []
        for i in range(2, self.rs.max_row + 1):
            r = self.rs.cell(i, 1).value
            if r is None:
                continue
            link = str(self.rs.cell(i, 3).value or "")
            m = URL_RE.search(link)
            out.append(dict(i=i, row=r, step=str(self.rs.cell(i, 2).value or ""),
                            url=m.group(0) if m else None,
                            heard=str(self.rs.cell(i, 4).value or ""),
                            reason=str(self.rs.cell(i, 5).value or ""),
                            fix=str(self.rs.cell(i, 6).value or "").strip()))
        return out

    def save_step_fixes(self, fixes, log=lambda m: None):
        """fixes: [(dòng, bước, url, nghe được, câu sếp gõ)]"""
        self.save_fixes([(upsert_review_row(self.rs, r, st_, u, h), t) for r, st_, u, h, t in fixes], log)

    def apply_fixes(self, pairs, log=lambda m: None):
        """Chỉ ghi vào bảng trong bộ nhớ (không lưu file)."""
        for i, text in pairs:
            self.rs.cell(i, 6, text)
            self.rs.cell(i, 7, None)
        absorb_corrections(self.ws, self.text_col, self.rs, log)

    def apply_step_fixes(self, fixes, log=lambda m: None):
        self.apply_fixes([(upsert_review_row(self.rs, r, st_, u, h), t) for r, st_, u, h, t in fixes], log)

    def save_fixes(self, pairs, log=lambda m: None):
        for i, text in pairs:
            self.rs.cell(i, 6, text)
            self.rs.cell(i, 7, None)
        absorb_corrections(self.ws, self.text_col, self.rs, log)
        save_wb(self.wb, self.path, log)
        learn_word_fixes(read_learned(), log)

    def save_fix(self, i, text, log=lambda m: None):
        self.rs.cell(i, 6, text)
        self.rs.cell(i, 7, None)
        absorb_corrections(self.ws, self.text_col, self.rs, log)
        save_wb(self.wb, self.path, log)
        learn_word_fixes(read_learned(), log)


# ----------------------------------------------------------------- Giao diện mới
# ----------------------------------------------------------------- Chế độ tự động (robot UCall → Sheet CRM)
APP_VERSION = "13.7"
AUTO_FILE = os.path.join(SCRIPT_DIR, "_tu_dong.json")       # bật/tắt tự động trên máy này
ROBOT_PROFILE = os.path.join(APP_DIR, "robot_profile")       # trình duyệt riêng của robot (giữ phiên đăng nhập)
ROBOT_FAIL_DIR = os.path.join(APP_DIR, "robot_loi")


def code_dir():
    """Nơi chứa mã phần mềm được cập nhật (APP\\app khi chạy bằng vỏ GhiAm2Text.exe)."""
    d = os.path.join(APP_DIR, "app")
    return d if os.environ.get("GHIAM_LAUNCHER") else os.path.dirname(os.path.abspath(__file__))


def launcher_version():
    try:
        return int(os.environ.get("GHIAM_LAUNCHER") or 0)
    except Exception:
        return 0


def read_auto():
    d = _load_json(AUTO_FILE)
    return {"enabled": bool(d.get("enabled", False)), "startup": bool(d.get("startup", True))}


def write_auto(**kw):
    import json
    d = read_auto()
    d.update(kw)
    os.makedirs(SCRIPT_DIR, exist_ok=True)
    with open(AUTO_FILE, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    return d


def auto_store():
    import tu_dong
    cfg = read_sync()
    if not cfg:
        raise RuntimeError("Máy này chưa ghép máy (nút 🔗 Ghép máy ở trang Chuyển đổi).")
    return tu_dong.Store(tu_dong.Store.http(tu_dong.Store.auto_url(cfg["url"]), cfg["key"]))


def sheet_id_from(link):
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", link or "")
    return m.group(1) if m else (link or "").strip()


def set_startup(on):
    """Tự mở phần mềm (ẩn dưới khay) khi Windows khởi động: shortcut trong thư mục Startup."""
    if os.name != "nt":
        return
    import subprocess
    startup = os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")
    lnk = os.path.join(startup, "GhiAm2Text.lnk")
    if not on:
        if os.path.exists(lnk):
            os.remove(lnk)
        return
    exe = sys.executable if getattr(sys, "frozen", False) else sys.executable.replace("python.exe", "pythonw.exe")
    args = "--an" if getattr(sys, "frozen", False) else f'"{os.path.abspath(__file__)}" --an'
    ps = (f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{lnk}');$s.TargetPath='{exe}';"
          f"$s.Arguments='{args}';$s.WorkingDirectory='{APP_DIR}';$s.Save()")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, creationflags=0x08000000)


def sync_learn(store, log=lambda m: None):
    """Gộp dữ liệu học (du_lieu_hoc.tsv) và bảng sửa từ (sua_tu.txt) của 2 máy qua n8n."""
    kv = store.kv()
    val, ver = kv.get("learn") or ({}, 0)
    val = val if isinstance(val, dict) else {}
    remote_pairs = [tuple(x) for x in val.get("pairs", []) if isinstance(x, list) and len(x) == 3]
    remote_fix = [x for x in val.get("fixes", []) if isinstance(x, str)]
    local_pairs = read_learned()
    ensure_text_file(FIX_FILE, DEFAULT_FIX)
    with open(FIX_FILE, encoding="utf-8-sig") as f:
        local_fix = [l.rstrip("\n") for l in f if "=>" in l.split("#", 1)[0]]
    pairs = list(dict.fromkeys(remote_pairs + [tuple(p) for p in local_pairs]))[-2000:]
    fixes = list(dict.fromkeys(remote_fix + local_fix))
    new_pairs = [p for p in pairs if p not in set(local_pairs)]
    new_fix = [x for x in fixes if x not in set(local_fix)]
    if new_pairs:
        with open(LEARN_FILE, "a", encoding="utf-8") as f:
            for p in new_pairs:
                f.write("\t".join(p) + "\n")
    if new_fix:
        with open(FIX_FILE, "a", encoding="utf-8") as f:
            for x in new_fix:
                f.write(x + "\n")
    if len(pairs) != len(remote_pairs) or len(fixes) != len(remote_fix):
        store.kv_put("learn", {"pairs": [list(p) for p in pairs], "fixes": fixes}, ver)
    if new_pairs or new_fix:
        log(f"Nhận thêm dữ liệu học từ máy kia: {len(new_pairs)} câu sửa, {len(new_fix)} lỗi chữ.")


def campaign_script(camp):
    """Ghi kịch bản của chiến dịch (đồng bộ từ n8n) ra file để dùng như kịch bản thường."""
    name = (camp.get("script") or "").strip()
    text = camp.get("script_text") or ""
    if name and text:
        p = script_path(name)
        old = open(p, encoding="utf-8-sig").read() if os.path.exists(p) else None
        if old != text:
            os.makedirs(SCRIPT_DIR, exist_ok=True)
            with open(p, "w", encoding="utf-8-sig") as f:
                f.write(text)
    return name if name and os.path.exists(script_path(name)) else None


class AutoHooks:
    """Các việc thật (nghe, chấm, robot) cho tu_dong.Engine."""

    def __init__(self, log, state=None, claude_error=None, mode=DEFAULT_MODE):
        self.log_fn, self.mode = log, mode
        self.model = None
        self.d = {"hear": self.hear, "score": self.score, "robot": self.robot, "log": log,
                  "learn_rules": self.learn_rules}
        if state:
            self.d["state"] = state
        if claude_error:
            self.d["claude_error"] = claude_error

    def get_model(self):
        if self.model is None:
            self.model = load_model(self.mode, self.log_fn)
        return self.model

    def hear(self, call, camp):
        d = call["data"]
        import tu_dong
        rl = camp.get("_rules") or tu_dong.DEFAULT_RULES
        min_sec = int(rl.get("min_call_sec") or 0)
        if min_sec and float(d.get("duration") or 0) < min_sec:
            return {"filtered": f"cuộc gọi dưới {min_sec} giây"}
        steps = d.get("steps") or []
        min_ans = int(rl.get("min_answers") or 0)
        if min_ans and len(steps) < min_ans:
            return {"filtered": f"khách chỉ trả lời {len(steps)} câu"}
        name = campaign_script(camp)
        keywords, script_steps = read_script(script_path(name)) if name else ("", {})
        learned = read_learned()
        prompts = build_prompts([s["name"] for s in steps], keywords, script_steps, learned)
        fixes = read_fixes()
        model = self.get_model()
        tmp = tempfile.mkdtemp(prefix="ghiam_auto_")
        heard = {}
        try:
            for s in steps:
                p = os.path.join(tmp, "doan.wav")
                download(s["url"], p)
                text, reason = transcribe_segment(model, p, prompts.get(s["name"]))
                heard[s["name"]] = {"text": apply_fixes(text, fixes), "flag": reason}
                os.remove(p)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return {"heard": heard}

    def score(self, calls, camp):
        import tu_dong
        name = campaign_script(camp)
        qs = {k: v[0] for k, v in read_script(script_path(name))[1].items()} if name else {}
        examples, ref = None, {}
        try:
            kv = auto_store().kv()
            learn = (kv.get(tu_dong.LEARN_KEY) or ({}, 0))[0] or {}
            rules = [r for r in ((kv.get(tu_dong.RULES_KEY) or ({}, 0))[0] or {}).get("rules", []) if r.get("on", True)]
            text, score = tu_dong.pick_examples(learn, calls[0]["campaign_id"], learned_pairs())
            if text or score or rules:
                examples, ref = tu_dong.example_lines(text, score, rules)
        except Exception as e:
            self.d["log"](f"Không đọc được mẫu học, chấm như cũ: {e}")
        system = tu_dong.build_score_system(dict(camp, questions=qs), learned_pairs(), examples)
        out = ask_claude(system, tu_dong.build_score_input(calls), camp.get("model") or "sonnet")
        res = tu_dong.parse_score_output(out)
        res["__ref__"] = ref
        return res

    def learn_rules(self, prompt):
        return ask_claude("Bạn rút quy luật từ dữ liệu, trả lời bằng JSON.", prompt, "sonnet")

    def robot(self, camp, moc=None):
        import tu_dong
        import robot_ucall
        url = (camp.get("report_url") or "").strip()
        if not url:
            raise RuntimeError("chiến dịch chưa có link trang báo cáo UCall")
        quality = "REPLY" if (camp.get("_rules") or {}).get("only_reply", True) else ""
        try:
            rows, newest = robot_ucall.pull_leads(url, ROBOT_PROFILE, ROBOT_FAIL_DIR, moc, quality, self.log_fn)
        except robot_ucall.RobotNeedsFix as e:
            rows, newest = self.robot_self_fix(url, moc, quality, e)
        calls = []
        for r in rows:
            c = robot_ucall.row_to_call(r)
            c["phone"] = tu_dong.norm_phone(c["phone"])
            if not c["phone"] or (not c["steps"] and not c["full_url"]):
                continue
            c["call_id"] = tu_dong.make_call_id(camp.get("id") or "", c["phone"], c["called_at"])
            calls.append(c)
        return calls, newest

    def robot_self_fix(self, url, moc, quality, err):
        """Robot lỗi: nhờ Claude sửa robot_ucall.py, chạy thử; được thì giữ, không thì khôi phục."""
        import importlib
        import robot_ucall
        if "Chưa lưu tài khoản" in str(err):
            raise err
        self.log_fn(f"Robot UCall lỗi ({err}). Đang nhờ Claude sửa robot...")
        fixed, summary = robot_ucall.tu_sua_bang_claude(APP_DIR, ROBOT_FAIL_DIR, err, find_claude, _claude_cmd,
                                                        self.log_fn)
        target = os.path.join(code_dir(), "robot_ucall.py")
        bak = target + ".truoc_khi_sua"
        if os.path.exists(target):
            shutil.copy2(target, bak)
        shutil.copy2(fixed, target)
        importlib.reload(robot_ucall)
        try:
            res = robot_ucall.pull_leads(url, ROBOT_PROFILE, ROBOT_FAIL_DIR, moc, quality, self.log_fn)
        except Exception as e2:
            if os.path.exists(bak):
                shutil.copy2(bak, target)
                importlib.reload(robot_ucall)
            raise RuntimeError(f"Claude sửa robot chưa được, đã quay lại bản cũ. Lỗi: {e2}")
        self.log_fn(f"✓ Claude đã sửa robot UCall: {summary}")
        return res


def start_auto_engine(log, state=None, claude_error=None):
    """Chạy chế độ tự động ở luồng nền. Trả về Engine (có .stop để dừng)."""
    import tu_dong
    store = auto_store()
    hooks = AutoHooks(log, state, claude_error)
    eng = tu_dong.Engine(store, machine_name(), hooks.d)
    eng.hooks_obj = hooks

    def run():
        last_learn = 0
        orig_refresh = eng.refresh

        def refresh(full=False):
            nonlocal last_learn
            rows = orig_refresh(full)
            if time.time() - last_learn > 300:
                last_learn = time.time()
                try:
                    sync_learn(store, log)
                except Exception as e:
                    log(f"Đồng bộ dữ liệu học lỗi: {e}")
            return rows
        eng.refresh = refresh
        keep_awake(True)
        try:
            eng.loop()
        finally:
            keep_awake(False)
    th = threading.Thread(target=run, daemon=True)
    th.start()
    eng.thread = th
    return eng


def gui():
    try:
        import customtkinter as ctk
    except Exception:
        return gui_basic()
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    FAM = "Segoe UI" if os.name == "nt" else "DejaVu Sans"
    F = lambda size=13, w="normal": ctk.CTkFont(family=FAM, size=size, weight=w)
    ACCENT, ACCENT2 = "#2563EB", "#1D4ED8"
    SIDEBAR, CARD, BG = "#0F172A", ("#FFFFFF", "#1E293B"), ("#F1F5F9", "#0B1220")
    MUTED = ("#64748B", "#94A3B8")

    root = ctk.CTk(fg_color=BG)
    root.title("Ghi Âm → Text")
    root.geometry("1180x760")
    root.minsize(1000, 650)
    if os.name == "nt":
        root.after(50, lambda: root.state("zoomed"))
    ico = next((x for x in (os.path.join(RES_DIR, "ghiam2text.ico"),
                            os.path.join(APP_DIR, "ghiam2text.ico")) if os.path.exists(x)), "")
    if os.name == "nt" and ico:
        try:
            root.iconbitmap(ico)
        except Exception:
            pass

    q = queue.Queue()
    stop_event = threading.Event()
    st = {"thread": None, "out": None, "running": False, "book": None, "items": [], "cur": None}

    # ---- Lưu câu sửa ở luồng nền để giao diện không bị đứng (file lớn / Excel đang mở file)
    st["wq"] = queue.Queue()
    st["w_pending"] = 0
    st["w_book"] = None
    st["book_lock"] = threading.Lock()

    def bg_save(book, fn):
        st["w_pending"] += 1
        st["w_book"] = book
        st["wq"].put((book, fn))

    def writer_loop():
        while True:
            jobs = [st["wq"].get()]
            time.sleep(0.4)                     # gom các lần sửa liên tiếp vào một lần lưu
            while True:
                try:
                    jobs.append(st["wq"].get_nowait())
                except queue.Empty:
                    break
            books = []
            for book, fn in jobs:
                try:
                    with st["book_lock"]:
                        fn(book)
                except Exception as e:
                    q.put(("savemsg", f"Lỗi ghi câu sửa: {e}"))
                if book not in books:
                    books.append(book)
            for book in books:
                warned = False
                while True:
                    try:
                        book.wb.save(book.path)
                        break
                    except PermissionError:
                        if not warned:
                            q.put(("blocked", True))
                            q.put(("savemsg", "⚠ File kết quả đang mở trong Excel nên chưa lưu được câu sửa. "
                                              "Sếp đóng file đó, phần mềm tự lưu lại (vẫn sửa tiếp được)."))
                            warned = True
                        time.sleep(5)
                    except Exception as e:
                        q.put(("savemsg", f"Lỗi lưu file: {e}"))
                        break
                try:
                    learn_word_fixes(read_learned(), lambda m: q.put(("log", m)))
                except Exception:
                    pass
            st["w_pending"] = max(0, st["w_pending"] - len(jobs))
            q.put(("saved", len(jobs)))
    threading.Thread(target=writer_loop, daemon=True).start()
    path_var = tk.StringVar(value=os.environ.get("GHIAM2TEXT_FILE", ""))
    mode_var = tk.StringVar(value="   Chính xác   ")

    def card(parent, **kw):
        return ctk.CTkFrame(parent, fg_color=CARD, corner_radius=14, **kw)

    def title(parent, text, sub=None):
        box = ctk.CTkFrame(parent, fg_color="transparent")
        box.pack(fill="x", padx=28, pady=(24, 12))
        ctk.CTkLabel(box, text=text, font=F(24, "bold"), anchor="w").pack(fill="x")
        if sub:
            ctk.CTkLabel(box, text=sub, font=F(13), text_color=MUTED, anchor="w",
                         justify="left", wraplength=880).pack(fill="x", pady=(2, 0))
        return box

    # ---------------- thanh bên
    root.grid_columnconfigure(1, weight=1)
    root.grid_rowconfigure(0, weight=1)
    side = ctk.CTkFrame(root, fg_color=SIDEBAR, corner_radius=0, width=220)
    side.grid(row=0, column=0, sticky="nsw")
    side.grid_propagate(False)
    ctk.CTkLabel(side, text="🎙  Ghi Âm → Text", font=F(18, "bold"), text_color="white",
                 anchor="w").pack(fill="x", padx=20, pady=(26, 2))
    ctk.CTkLabel(side, text="Lời khách UCall thành chữ", font=F(12), text_color="#94A3B8",
                 anchor="w").pack(fill="x", padx=20, pady=(0, 24))

    main = ctk.CTkFrame(root, fg_color="transparent", corner_radius=0)
    main.grid(row=0, column=1, sticky="nsew")
    statusbar = ctk.CTkFrame(root, fg_color=("#E2E8F0", "#0B1220"), corner_radius=0, height=28)
    statusbar.grid(row=1, column=0, columnspan=2, sticky="ew")
    main.grid_rowconfigure(0, weight=1)
    main.grid_columnconfigure(0, weight=1)
    pages, nav_btns = {}, {}
    gui_fn = {}

    def show(name):
        for n, p in pages.items():
            p.grid_remove()
        pages[name].grid(row=0, column=0, sticky="nsew")
        hl = NAV_OF.get(name, name)
        if name == "detail" and gui_fn.get("detail_is_review"):
            hl = "review"
        for n, b in nav_btns.items():
            b.configure(fg_color=ACCENT if n == hl else "transparent")
        if "on_show" in gui_fn:
            try:
                gui_fn["on_show"](name)
            except Exception:
                pass
        if name == "review":
            load_review()
        if name == "eval" and "load_eval" in gui_fn:
            gui_fn["load_eval"](script_var.get() or None)

    NAV_OF = {"detail": "jobs", "run": "jobs", "auto": "settings", "script": "settings", "eval": "settings",
              "fix": "settings"}
    for key, label in (("overview", "📊   Tổng quan"), ("jobs", "🗂   Công việc"), ("review", "🎧   Nghe lại"),
                       ("learn", "📈   Học từ sếp"), ("settings", "⚙   Cài đặt")):
        b = ctk.CTkButton(side, text=label, anchor="w", font=F(14), height=42, corner_radius=10,
                          fg_color="transparent", hover_color="#1E293B", text_color="white",
                          command=lambda k=key: nav_click(k))
        b.pack(fill="x", padx=12, pady=3)
        nav_btns[key] = b
    for key in ("overview", "jobs", "detail", "learn", "settings", "auto", "run", "review", "script", "eval", "fix"):
        pages[key] = ctk.CTkFrame(main, fg_color="transparent", corner_radius=0)

    def nav_click(k):
        if k == "review" and "open_review_auto" in gui_fn:
            gui_fn["open_review_auto"]()
        else:
            show(k)

    def toggle_theme():
        ctk.set_appearance_mode("dark" if theme_sw.get() else "light")
        style_tree()
    theme_sw = ctk.CTkSwitch(side, text="Giao diện tối", font=F(12), text_color="#CBD5E1",
                             command=toggle_theme, progress_color=ACCENT)
    theme_sw.pack(side="bottom", anchor="w", padx=20, pady=20)
    tray_btn = ctk.CTkButton(side, text="⬇  Ẩn xuống khay", height=34, font=F(12, "bold"), fg_color="#334155",
                             hover_color="#475569", command=lambda: hide_to_tray())
    tray_btn.pack(side="bottom", fill="x", padx=16, pady=(0, 4))
    login_btn = ctk.CTkButton(side, text="🔑  Đăng nhập Claude", height=34, font=F(12, "bold"),
                              fg_color="#6D28D9", hover_color="#5B21B6", command=lambda: login_claude())
    login_btn.pack(side="bottom", fill="x", padx=16, pady=(0, 6))

    # Treeview cho hợp giao diện
    style = ttk.Style()
    style.theme_use("clam")

    def style_tree():
        dark = ctk.get_appearance_mode() == "Dark"
        bg, fg, sel = ("#1E293B", "#E2E8F0", "#1D4ED8") if dark else ("#FFFFFF", "#0F172A", "#DBEAFE")
        style.configure("G.Treeview", background=bg, fieldbackground=bg, foreground=fg,
                        rowheight=34, borderwidth=0, font=(FAM, 11))
        style.configure("G.Treeview.Heading", background="#334155" if dark else "#E2E8F0",
                        foreground=fg, font=(FAM, 11, "bold"), relief="flat", padding=6)
        style.map("G.Treeview", background=[("selected", sel)],
                  foreground=[("selected", "white" if dark else "#0F172A")])
    style_tree()

    # ================================================= Trang CHUYỂN ĐỔI
    pg = pages["run"]
    title(pg, "Chuyển đổi", "Thêm file Excel UCall: mỗi file chọn tab/cột, kịch bản và hướng dẫn đánh giá khách, rồi vào "
          "danh sách job. Phần mềm chạy lần lượt. Đang chạy vẫn xem kết quả bên dưới và nghe lại / sửa được ngay.")
    script_var = tk.StringVar(value="")
    QUEUE_FILE = os.path.join(SCRIPT_DIR, "_hang_cho.json")
    _qd = _load_json(QUEUE_FILE)
    st["queue"] = [it for it in _qd.get("items", []) if os.path.exists(it.get("path", ""))]
    st["ignored"] = list(_qd.get("ignored", []))
    for _it in st["queue"]:
        _it.setdefault("job_id", new_job_id())
        if str(_it.get("status", "")).startswith(("Đang", "Nhận diện", "Claude", "Nạp", "Đồng bộ", "bắt đầu")):
            _it["status"] = "Tạm dừng"      # lần trước tắt app khi đang chạy
    st["sync_lock"] = threading.Lock()
    st["sync_wake"] = threading.Event()

    def save_queue():
        import json
        os.makedirs(SCRIPT_DIR, exist_ok=True)
        with open(QUEUE_FILE, "w", encoding="utf-8") as f:
            json.dump({"items": st["queue"], "ignored": st["ignored"]}, f, ensure_ascii=False, indent=1)

    c1 = card(pg)
    c1.pack(fill="x", padx=28, pady=(0, 6))
    tb = ctk.CTkFrame(c1, fg_color="transparent")
    tb.pack(fill="x", padx=14, pady=(12, 6))
    ctk.CTkLabel(tb, text="Danh sách job", font=F(14, "bold")).pack(side="left", padx=(4, 12))
    ctk.CTkButton(tb, text="＋ Thêm file...", height=34, width=130, font=F(13, "bold"), fg_color=ACCENT,
                  hover_color=ACCENT2, command=lambda: add_files()).pack(side="left")
    ctk.CTkButton(tb, text="📥 Nhận job từ máy khác...", height=34, width=190, font=F(12), fg_color="#475569",
                  hover_color="#334155", command=lambda: import_jobs()).pack(side="left", padx=(8, 0))
    ctk.CTkButton(tb, text="📤 Gửi job sang máy khác...", height=34, width=190, font=F(12), fg_color="#475569",
                  hover_color="#334155", command=lambda: export_selected()).pack(side="left", padx=8)
    ctk.CTkSegmentedButton(tb, values=["  Nhanh  ", "  Chính xác  "], variable=mode_var, font=F(13),
                           height=34, selected_color=ACCENT).pack(side="right", padx=4)
    qbox = tk.Frame(c1, bd=0, highlightthickness=0)
    qbox.pack(fill="x", padx=14, pady=(0, 12))
    qtree = ttk.Treeview(qbox, columns=("file", "lay", "script", "eval", "status"), show="headings",
                         style="G.Treeview", selectmode="browse", height=4)
    for col, txt, w in (("file", "File", 260), ("lay", "Tab / cột ghi âm", 220), ("script", "Kịch bản", 130),
                        ("eval", "Đánh giá KH", 120), ("status", "Trạng thái", 150)):
        qtree.heading(col, text=txt, anchor="w")
        qtree.column(col, width=w, anchor="w", stretch=(col == "file"))
    qtree.tag_configure("run", foreground="#2563EB")
    qtree.tag_configure("ok", foreground="#16A34A")
    qsb = ctk.CTkScrollbar(qbox, command=qtree.yview)
    qtree.configure(yscrollcommand=qsb.set)
    qtree.pack(side="left", fill="x", expand=True)
    qsb.pack(side="right", fill="y")
    tb2 = ctk.CTkFrame(c1, fg_color="transparent")
    tb2.pack(fill="x", padx=14, pady=(0, 12))
    ctk.CTkLabel(tb2, text="Job đang chọn:", font=F(12), text_color=MUTED).pack(side="left", padx=(4, 8))
    for txt, fn in (("Đổi tab / cột", lambda: edit_item("layout")), ("Đổi kịch bản", lambda: edit_item("script")),
                    ("Sửa đánh giá KH", lambda: edit_item("eval"))):
        ctk.CTkButton(tb2, text=txt, height=30, width=120, font=F(12), fg_color="#475569",
                      hover_color="#334155", command=fn).pack(side="left", padx=(0, 8))
    ctk.CTkButton(tb2, text="🤖 Chạy lại Claude", height=30, width=140, font=F(12, "bold"), fg_color="#7C3AED",
                  hover_color="#6D28D9", command=lambda: edit_item("rerun")).pack(side="left", padx=(0, 8))
    ctk.CTkButton(tb2, text="Bỏ khỏi danh sách", height=30, width=140, font=F(12), fg_color="transparent",
                  text_color="#DC2626", border_width=1, border_color="#FCA5A5", hover_color=("#FEE2E2", "#7F1D1D"),
                  command=lambda: remove_item()).pack(side="left")
    ctk.CTkButton(tb2, text="🔗 Ghép máy", height=30, width=110, font=F(12, "bold"), fg_color=ACCENT,
                  hover_color=ACCENT2, command=lambda: ask_pair()).pack(side="right")
    sync_lbl = ctk.CTkLabel(tb2, text="", font=F(12), text_color=MUTED)
    sync_lbl.pack(side="right", padx=10)

    def find_item(p):
        return next((it for it in st["queue"] if it["path"] == p), None)

    def lay_text(p):
        lay = load_layout(p)
        if not lay:
            return "Chưa chọn (tự lấy mặc định)"
        try:
            names = segment_names_in(p)
        except Exception:
            names = []
        ma = int(lay.get("min_answers") or 0)
        return f"{lay['sheet']}: " + ", ".join(names) + (f"  ·  chỉ lấy khách trả lời ≥{ma} câu" if ma else "")

    def item_eval(it):
        """Hướng dẫn đánh giá gắn với job; job cũ chưa có thì lấy mẫu của kịch bản."""
        if it.get("eval") is not None:
            return norm_eval(it["eval"])
        return read_eval(it.get("script")) if it.get("script") else norm_eval({})

    def fill_queue():
        sel = path_var.get()
        qtree.delete(*qtree.get_children())
        for n, it in enumerate(st["queue"]):
            s = it.get("status", "Chờ")
            if it.get("remote") and not s.startswith("Đang"):
                s = it["remote"]
            ev = item_eval(it)
            evt = ("✓ " + ("tự chạy" if ev["auto"] else "chạy tay")) if ev["prompt"].strip() else "—"
            qtree.insert("", "end", iid=str(n), values=(os.path.basename(it["path"]), lay_text(it["path"]),
                                                       it.get("script") or "—", evt, s),
                         tags=("run",) if s.startswith("Đang") else ("ok",) if s.startswith("Xong") else ())
            if it["path"] == sel:
                qtree.selection_set(str(n))

    def on_qselect(_e=None):
        s = qtree.selection()
        if not s:
            return
        it = st["queue"][int(s[0])]
        if path_var.get() != it["path"]:
            path_var.set(it["path"])
            script_var.set(it.get("script") or "")
            st["book"] = None
            st["results_for"] = None
            refresh_results(force=True)
    qtree.bind("<<TreeviewSelect>>", on_qselect)

    def refresh_layout_lbl():
        fill_queue()

    def set_script(name, remember=True):
        script_var.set(name or "")
        p = path_var.get()
        it = find_item(p)
        if it is not None:
            it["script"] = name or ""
            it["no_script"] = not name
            save_queue()
        if remember and name and p:
            remember_script(p, name)
        fill_queue()

    def setup_file(p, after=None):
        """3 bước cho một file: tab/cột -> kịch bản -> hướng dẫn đánh giá, xong thì đưa vào danh sách job."""
        def done(cfg):
            it = find_item(p)
            if it is None:
                it = {"path": p, "status": "Chờ", "job_id": new_job_id()}
                st["queue"].append(it)
            it["script"] = script_var.get()
            it["no_script"] = not script_var.get()
            it["eval"] = cfg
            save_queue()
            path_var.set(p)
            fill_queue()
            refresh_results(force=True)
            log(f"Đã thêm job: {os.path.basename(p)}")
            st["sync_wake"].set()
            if after:
                after()
        script_var.set("")
        ask_layout(p, after=lambda: ask_script(p, after=lambda: ask_eval(p, script_var.get(), done)))

    def add_files():
        files = [p for p in filedialog.askopenfilenames(filetypes=[("Excel", "*.xlsx")])
                 if not p.lower().endswith("_text.xlsx") and not find_item(p)]

        def ask_next():
            if files:
                setup_file(files.pop(0), after=ask_next)
        root.after(100, ask_next)

    def selected_item():
        s = qtree.selection()
        return st["queue"][int(s[0])] if s else None

    def edit_item(what):
        it = selected_item()
        if not it:
            messagebox.showinfo("Ghi Âm → Text", "Chọn một job trong danh sách trước.")
            return
        if it.get("status", "").startswith("Đang"):
            messagebox.showinfo("Ghi Âm → Text", "Job này đang chạy, bấm Tạm dừng trước.")
            return
        p = it["path"]
        path_var.set(p)
        script_var.set(it.get("script") or "")
        if what == "layout":
            ask_layout(p)
        elif what == "script":
            ask_script(p)
        else:
            def done(cfg):
                it["eval"] = cfg
                save_queue()
                fill_queue()
            has_out = os.path.exists(out_path_for(p))
            if what == "rerun" and not has_out:
                messagebox.showinfo("Ghi Âm → Text", "Job này chưa có kết quả nhận diện, bấm Chạy danh sách trước.")
                return
            ask_eval(p, it.get("script") or "", done, cur=item_eval(it),
                     rerun=(lambda cfg: rerun_claude(it, cfg)) if has_out else None, focus_rerun=what == "rerun")

    def rerun_claude(it, cfg):
        """Chỉ chạy lại Claude đoán lời + phân loại khách cho job, không nghe lại ghi âm."""
        if st["running"]:
            messagebox.showinfo("Ghi Âm → Text", "Phần mềm đang chạy, bấm Tạm dừng rồi chạy lại Claude.")
            return
        if not cfg["prompt"].strip():
            messagebox.showinfo("Ghi Âm → Text", "Hướng dẫn đánh giá đang trống, sếp gõ vào rồi bấm lại.")
            return
        p = it["path"]
        path_var.set(p)
        stop_event.clear()
        st["running"] = True
        start_btn.configure(state="disabled")
        stop_btn.configure(state="normal")
        q.put(("filelabel", (p, "Chạy lại Claude: " + os.path.basename(p))))
        q.put(("qstatus", (p, "Claude...")))
        info.configure(text="Đang chạy lại Claude phân loại khách...")

        def job():
            out = None
            try:
                out = evaluate(p, it.get("script") or "", log, progress, stop_event, force=True, cfg=cfg)
                q.put(("qstatus", (p, "Tạm dừng" if stop_event.is_set() else "Xong")))
                st["end_msg"] = ("Đã dừng chạy lại Claude." if stop_event.is_set() else
                                 "Xong chạy lại Claude cho " + os.path.basename(p) + ". Xem cột Giá trị / Claude đoán ở Kết quả.")
            except Exception as e:
                log(f"LỖI chạy lại Claude: {e}")
                q.put(("qstatus", (p, "Xong")))
                st["end_msg"] = "Chạy lại Claude bị lỗi, xem hộp thông báo / Nhật ký."
                q.put(("claude_err", str(e)))
            q.put(("end", out))
        st["thread"] = threading.Thread(target=job, daemon=True)
        st["thread"].start()

    def export_selected():
        it = selected_item()
        if not it:
            messagebox.showinfo("Ghi Âm → Text", "Chọn job cần gửi trong danh sách trước.")
            return
        if it.get("status", "").startswith("Đang"):
            messagebox.showinfo("Ghi Âm → Text", "Job này đang chạy, bấm Tạm dừng rồi hãy gửi.")
            return
        base = os.path.splitext(os.path.basename(it["path"]))[0]
        dest = filedialog.asksaveasfilename(defaultextension=JOB_EXT, initialfile=base + JOB_EXT,
                                            filetypes=[("Job Ghi Âm", "*" + JOB_EXT)])
        if not dest:
            return
        try:
            export_job(dict(it, eval=item_eval(it)), dest)
        except Exception as e:
            messagebox.showerror("Ghi Âm → Text", f"Không tạo được file job: {e}")
            return
        it["status"] = "Đã gửi máy khác"
        save_queue()
        fill_queue()
        log(f"Đã đóng gói job: {dest}")
        messagebox.showinfo("Ghi Âm → Text", "Đã tạo file job:\n\n" + os.path.normpath(dest) +
                            "\n\nGửi file này sang máy kia (Zalo, USB, Google Drive...), mở phần mềm bên đó, bấm "
                            "\"📥 Nhận job từ máy khác...\". Máy kia chạy tiếp từ chỗ đang dở. Chạy xong gửi job ngược "
                            "lại là kết quả ghi đè vào file ở máy này.")
        show_in_explorer(dest)

    def import_jobs():
        files = filedialog.askopenfilenames(filetypes=[("Job Ghi Âm", "*" + JOB_EXT)])
        added = 0
        for z in files:
            try:
                meta = read_job(z)
                same = next((it for it in st["queue"] if os.path.basename(it["path"]) == meta["file"]), None)
                if same and same.get("status", "").startswith("Đang"):
                    messagebox.showinfo("Ghi Âm → Text", f"{meta['file']} đang chạy ở máy này, bấm Tạm dừng trước.")
                    continue
                target = None
                if same and messagebox.askyesno(
                        "Ghi Âm → Text", f"Máy này đã có job {meta['file']}.\n\nGhi kết quả trong file job "
                        f"(từ máy {meta.get('from') or 'khác'}, {meta.get('time', '')}) đè lên kết quả ở máy này?"):
                    target = same["path"]
                new = import_job(z, target, log)
                it = find_item(new["path"])
                if it:
                    it.update(new)
                else:
                    st["queue"].append(new)
                path_var.set(new["path"])
                script_var.set(new["script"])
                added += 1
            except Exception as e:
                messagebox.showerror("Ghi Âm → Text", f"Không mở được {os.path.basename(z)}: {e}")
        if added:
            save_queue()
            fill_queue()
            st["results_for"] = None
            refresh_results(force=True)
            log(f"Đã nhận {added} job.")

    def remove_item(it=None, both=None):
        it = it or selected_item()
        if not it:
            return False
        if it.get("status", "").startswith("Đang"):
            messagebox.showinfo("Ghi Âm → Text", "File này đang chạy, bấm Tạm dừng trước.")
            return False
        if it.get("drive_id") and read_sync():
            ans = both if both is not None else messagebox.askyesnocancel(
                "Ghi Âm → Text", "Job này đang đồng bộ với máy khác.\n\nCó: xóa ở cả máy khác (bỏ file trên Drive vào "
                "thùng rác).\nKhông: chỉ bỏ khỏi máy này.")
            if ans is None:
                return False
            if ans:
                def job(it_=dict(it)):
                    try:
                        with st["sync_lock"]:
                            delete_remote(it_)
                        log(f"Đã xóa job {os.path.basename(it_['path'])} ở cả máy khác.")
                    except Exception as e:
                        log(f"Đồng bộ: chưa xóa được trên n8n ({e}).")
                threading.Thread(target=job, daemon=True).start()
            else:
                st["ignored"].append(it["job_id"])
        st["queue"].remove(it)
        save_queue()
        if path_var.get() == it["path"]:
            path_var.set(st["queue"][0]["path"] if st["queue"] else "")
        fill_queue()
        return True

    bar_row = ctk.CTkFrame(pg, fg_color="transparent")
    bar_row.pack(fill="x", padx=28, pady=6)
    start_btn = ctk.CTkButton(bar_row, text="▶  Chạy danh sách", height=44, width=190, font=F(15, "bold"),
                              fg_color="#16A34A", hover_color="#15803D")
    stop_btn = ctk.CTkButton(bar_row, text="⏸  Tạm dừng", height=44, width=140, font=F(14),
                             fg_color="#F59E0B", hover_color="#D97706", state="disabled")
    open_btn = ctk.CTkButton(bar_row, text="📂  Mở file kết quả", height=44, width=180, font=F(14),
                             fg_color="#475569", hover_color="#334155",
                             command=lambda: path_var.get() and os.path.exists(out_path_for(path_var.get()))
                             and show_in_explorer(out_path_for(path_var.get())))
    start_btn.pack(side="left")
    stop_btn.pack(side="left", padx=10)
    open_btn.pack(side="left")
    stat_vals = {}
    for k, lbl in (("remain", "Còn lại"), ("review", "Cần nghe lại"), ("done", "Đã xong")):
        box = ctk.CTkFrame(bar_row, fg_color=CARD, corner_radius=12)
        box.pack(side="right", padx=(8, 0))
        ctk.CTkLabel(box, text=lbl, font=F(11), text_color=MUTED).pack(anchor="w", padx=12, pady=(6, 0))
        v = ctk.CTkLabel(box, text="–", font=F(17, "bold"))
        v.pack(anchor="w", padx=12, pady=(0, 6))
        stat_vals[k] = v
    prog = ctk.CTkProgressBar(pg, height=10, progress_color=ACCENT)
    prog.set(0)
    prog.pack(fill="x", padx=28, pady=(6, 2))
    info = ctk.CTkLabel(pg, text="Sẵn sàng.", font=F(12), text_color=MUTED, anchor="w")
    info.pack(fill="x", padx=28)

    def _select_all(e):
        try:
            e.widget.select_range(0, "end")
            e.widget.icursor("end")
        except Exception:
            pass
        return "break"
    root.bind_class("Entry", "<Control-a>", _select_all)
    root.bind_class("Entry", "<Control-A>", _select_all)
    tabs = ctk.CTkTabview(pg, corner_radius=12, fg_color=CARD, segmented_button_selected_color=ACCENT)
    tabs.pack(fill="both", expand=True, padx=28, pady=(4, 18))
    t_res = tabs.add("Kết quả")
    t_log = tabs.add("Nhật ký")
    # Bảng kết quả: mỗi đoạn lời khách một dòng, có sẵn cột nghe và cột sửa
    rtop = ctk.CTkFrame(t_res, fg_color="transparent")
    rtop.pack(fill="x", pady=(0, 4))
    ctk.CTkLabel(rtop, text="Bấm ▶ để nghe · bấm ô \"✎ Sửa\" để gõ câu đúng (Enter: lưu và sang đoạn sau, "
                 "Esc: bỏ) · bấm đúp để mở trang Nghe lại.", font=F(11), text_color=MUTED,
                 anchor="w").pack(side="left")
    rdet_msg = ctk.CTkLabel(rtop, text="", font=F(11, "bold"), text_color=ACCENT, anchor="e")
    rdet_msg.pack(side="right")
    rbox = tk.Frame(t_res, bd=0, highlightthickness=0)
    rbox.pack(fill="both", expand=True)
    RCOLS = (("row", "Dòng", 62, False), ("dur", "Gọi", 50, False), ("full", "Cả cuộc", 104, False),
             ("step", "Bước", 110, False), ("play", "Nghe", 84, False), ("text", "Máy nghe", 250, True),
             ("guess", "Claude đoán", 220, True), ("fix", "Sửa", 120, False), ("value", "Giá trị KH", 100, False),
             ("why", "Lý do", 160, True))
    rtree = ttk.Treeview(rbox, columns=[c[0] for c in RCOLS], show="headings", style="G.Treeview",
                         selectmode="browse")
    for col, txt, w, stretch in RCOLS:
        rtree.heading(col, text=txt, anchor="w")
        rtree.column(col, width=w, minwidth=40, anchor="center" if col in ("full", "play") else "w",
                     stretch=stretch)
    rtree.tag_configure("fixed", foreground="#16A34A")
    rtree.tag_configure("first", background=("#FFFFFF"))
    rtree.tag_configure("cont", background="#F8FAFC")
    rsb = ctk.CTkScrollbar(rbox, command=rtree.yview)
    rtree.configure(yscrollcommand=rsb.set)
    rtree.pack(side="left", fill="both", expand=True)
    rsb.pack(side="right", fill="y")
    st["rows_text"] = {}
    st["rows_guess"] = {}
    st["media_for"] = None
    st["rinfo"] = {}          # iid -> (dòng, bước, url đoạn, url cả cuộc, câu hiện tại)
    st["editing"] = None

    def media_of(p, r):
        if st["media_for"] != p:
            try:
                st["media"] = row_media(p)
            except Exception:
                st["media"] = {}
            st["media_for"] = p
        return st["media"].get(r, {"full": None, "segs": []})

    def play_link(url, label):
        if not url:
            rdet_msg.configure(text="Đoạn này không có link ghi âm.")
            return
        st["play_tok"] += 1
        tok = st["play_tok"]
        stop_audio()
        rdet_msg.configure(text="⏳ Đang tải " + label + "...")

        def job():
            try:
                d = play_url(url, wanted=lambda: st["play_tok"] == tok)
                if st["play_tok"] == tok:
                    q.put(("detmsg", f"▶ {label}: {d:.1f} giây (đã tăng âm)"))
            except Exception as e:
                if st["play_tok"] == tok:
                    q.put(("detmsg", f"Không phát được: {e}"))
        threading.Thread(target=job, daemon=True).start()

    def save_step(r, step, url, heard, text):
        text = text.strip()
        if not text:
            return False
        p = path_var.get().strip()
        op = out_path_for(p)
        try:
            if LIVE.active and LIVE.path == op:
                LIVE.add_step_fix(r, step, url, heard, text)
            else:
                book = st["book"] if st["book"] is not None and st["book"].path == op else None
                if book is None and st["w_book"] is not None and st["w_book"].path == op:
                    book = st["w_book"]
                if book is None:
                    book = ReviewBook(op)
                st["book"] = book
                fx_ = [(r, step, url, heard, text)]
                bg_save(book, lambda b, f=fx_: b.apply_step_fixes(f, log))
        except Exception as e:
            rdet_msg.configure(text=f"Chưa lưu được: {e}")
            return False
        rdet_msg.configure(text=f"✓ Đã lưu dòng {r} · {step}" + (" (ghi vào file ở lần lưu kế tiếp)"
                                                                if LIVE.active and LIVE.path == op else ""))
        return True

    def close_editor():
        ed = st.get("editing")
        st["editing"] = None
        if ed:
            try:
                ed[0].destroy()
            except Exception:
                pass

    def next_seg_iid(iid):
        kids = list(rtree.get_children())
        try:
            i = kids.index(iid)
        except ValueError:
            return None
        for k in kids[i + 1:]:
            if st["rinfo"].get(k, (None, None))[1]:
                return k
        return None

    def start_edit(iid):
        close_editor()
        info_ = st["rinfo"].get(iid)
        if not info_ or not info_[1]:
            return
        r, step, url, _full, cur, guess = info_
        rtree.see(iid)
        rtree.update_idletasks()
        bb = rtree.bbox(iid, "fix")
        if not bb:
            return
        x, y, w, h = bb
        ent = tk.Entry(rtree, font=("Segoe UI", 11), relief="solid", bd=1)
        ent.place(x=x, y=y, width=max(w, 220), height=h)
        ent.insert(0, guess or cur)
        ent.select_range(0, "end")
        ent.focus_set()
        st["editing"] = (ent, iid)
        st["edit_y"] = rtree.yview()
        st["playing"] = url
        play_link(url, f"dòng {r} · {step}")      # mở ô sửa là phát luôn đoạn đó
        layout_buttons()

        def commit(_e=None, go_next=True):
            if st.get("editing") is None or st["editing"][1] != iid:
                return "break"
            txt = ent.get()
            close_editor()
            if txt.strip() and txt.strip() != cur.strip():
                if save_step(r, step, url, cur, txt):
                    p_ = path_var.get().strip()
                    if LIVE.active and LIVE.path == out_path_for(p_):
                        refresh_results(force=True)
                    else:                       # hiện ngay, file được lưu ở luồng nền
                        rtree.set(iid, "text", txt.strip())
                        rtree.set(iid, "guess", "")
                        st["rfixed"].add(iid)
                        rtree.item(iid, tags=tuple(rtree.item(iid, "tags")) + ("fixed",))
                        st["rinfo"][iid] = (r, step, url, info_[3], txt.strip(), "")
                        layout_buttons()
            if go_next:
                nx = next_seg_iid(iid)
                if nx:
                    rtree.selection_set(nx)
                    start_edit(nx)
            return "break"
        ent.bind("<Return>", commit)
        ent.bind("<Escape>", lambda _e: (close_editor(), "break")[1])
        ent.bind("<Tab>", commit)
        ent.bind("<FocusOut>", lambda _e: root.after(150, lambda: close_editor()
                                                      if st.get("editing") and st["editing"][1] == iid
                                                      and root.focus_get() is not ent else None))

    def on_rclick(e):
        iid = rtree.identify_row(e.y)
        if not iid or rtree.identify_region(e.x, e.y) != "cell":
            return
        col = RCOLS[int(rtree.identify_column(e.x)[1:]) - 1][0]
        info_ = st["rinfo"].get(iid)
        if not info_:
            return
        r, step, url, full, _cur, _g = info_
        if col == "play" and step:
            play_link(url, f"dòng {r} · {step}")
        elif col == "full" and full:
            play_link(full, f"cả cuộc dòng {r}")
        elif col == "fix" and step:
            root.after(10, lambda: start_edit(iid))
    rtree.bind("<ButtonRelease-1>", on_rclick)

    # ---- Nút bấm thật đặt chồng lên các ô Cả cuộc / Nghe / Sửa (chỉ cho các dòng đang thấy)
    st["rfixed"] = set()
    st["btn_pool"] = {"full": [], "play": [], "fix": []}
    st["playing"] = None

    def toggle_play(url, label):
        if st.get("playing") == url:
            st["play_tok"] += 1
            stop_audio()
            st["playing"] = None
            rdet_msg.configure(text="Đã dừng.")
            layout_buttons()
            return
        st["playing"] = url
        play_link(url, label)
        layout_buttons()

    def _pool_btn(col, i):
        pool = st["btn_pool"][col]
        while len(pool) <= i:
            b = ctk.CTkButton(rtree, text="", height=24, corner_radius=12, font=F(11, "bold"), border_width=0)
            pool.append(b)
        return pool[i]

    def row_bg(iid):
        dark_ = ctk.get_appearance_mode() == "Dark"
        if iid in rtree.selection():
            return "#1D4ED8" if dark_ else "#DBEAFE"
        if "cont" in rtree.item(iid, "tags"):
            return "#172033" if dark_ else "#F8FAFC"
        return "#1E293B" if dark_ else "#FFFFFF"

    def visible_iids():
        first = rtree.identify_row(40)
        kids = rtree.get_children()
        if not kids:
            return []
        out, started = [], False
        h = rtree.winfo_height()
        start = first or kids[0]
        try:
            i0 = kids.index(start)
        except ValueError:
            i0 = 0
        for iid in kids[max(0, i0 - 1):]:
            bb = rtree.bbox(iid)
            if not bb:
                if started:
                    break
                continue
            started = True
            if bb[1] > h:
                break
            out.append((iid, bb))
        return out

    def layout_buttons(_e=None):
        used = {"full": 0, "play": 0, "fix": 0}
        ed = st.get("editing")
        try:
            vis = visible_iids()
        except Exception:
            vis = []
        for iid, _bb in vis:
            info_ = st["rinfo"].get(iid)
            if not info_:
                continue
            r, step, url, full, _cur, _g = info_
            bg = row_bg(iid)
            for col in ("full", "play", "fix"):
                if col == "full" and not full:
                    continue
                if col in ("play", "fix") and not step:
                    continue
                if col == "fix" and ed and ed[1] == iid:
                    continue
                cb = rtree.bbox(iid, col)
                if not cb:
                    continue
                x, y, w, h = cb
                b = _pool_btn(col, used[col])
                used[col] += 1
                if col == "fix":
                    fixed = iid in st["rfixed"]
                    b.configure(text="✍ Đã sửa" if fixed else "✎  Sửa", bg_color=bg,
                                fg_color=("#DCFCE7" if fixed else "#E2E8F0"),
                                hover_color=("#BBF7D0" if fixed else "#CBD5E1"),
                                text_color=("#15803D" if fixed else "#334155"),
                                command=lambda i_=iid: start_edit(i_))
                else:
                    u = full if col == "full" else url
                    playing = st.get("playing") == u
                    label = f"cả cuộc dòng {r}" if col == "full" else f"dòng {r} · {step}"
                    if col == "full":
                        txt = "■  Dừng" if playing else "▶  Cả cuộc"
                        fg, hv = ("#F59E0B", "#D97706") if playing else ("#0F766E", "#115E59")
                    else:
                        txt = "■  Dừng" if playing else "▶  Nghe"
                        fg, hv = ("#F59E0B", "#D97706") if playing else (ACCENT, ACCENT2)
                    b.configure(text=txt, bg_color=bg, fg_color=fg, hover_color=hv, text_color="white",
                                command=lambda u_=u, l_=label: toggle_play(u_, l_))
                if getattr(b, "_gw", None) != w - 10:
                    b._gw = w - 10
                    b.configure(width=w - 10, height=26)
                b.place(x=x + 5, y=y + (h - 26) // 2)
        for col, n in used.items():
            for b in st["btn_pool"][col][n:]:
                b.place_forget()
        if ed:
            try:
                ed[0].lift()
            except Exception:
                pass

    def _on_yscroll(*a):
        rsb.set(*a)
        if st.get("editing") and rtree.yview() != st.get("edit_y"):
            close_editor()
        root.after_idle(layout_buttons)
    rtree.configure(yscrollcommand=_on_yscroll)
    rtree.bind("<Configure>", lambda _e: root.after_idle(layout_buttons), add="+")
    rtree.bind("<<TreeviewSelect>>", lambda _e: root.after_idle(layout_buttons), add="+")
    rtree.bind("<B1-Motion>", lambda _e: root.after_idle(layout_buttons), add="+")
    rtree.bind("<<TreeSorted>>", lambda _e: root.after_idle(layout_buttons), add="+")
    rtree.bind("<MouseWheel>", lambda _e: close_editor(), add="+")
    rtree.bind("<Button-4>", lambda _e: close_editor(), add="+")
    rtree.bind("<Button-5>", lambda _e: close_editor(), add="+")
    logbox = ctk.CTkTextbox(t_log, font=ctk.CTkFont(family="Consolas" if os.name == "nt" else "DejaVu Sans Mono",
                                                    size=12), corner_radius=8)
    logbox.pack(fill="both", expand=True)
    st["results_ver"] = -1
    st["results_for"] = None

    def refresh_results(force=False):
        if st.get("editing"):
            return          # đang gõ sửa thì không vẽ lại bảng
        p = path_var.get().strip()
        op = out_path_for(p) if p else None
        live = LIVE.active and op and LIVE.path == op
        if live:
            if not force and st["results_ver"] == LIVE.version and st["results_for"] == op:
                return
            st["results_ver"] = LIVE.version
            rows = LIVE.rows_snapshot()
        else:
            if not force and st["results_for"] == op:
                return
            try:
                rows = read_results(p) if p else []
            except Exception:
                rows = []
        same_file = st["results_for"] == op
        st["results_for"] = op
        y0, at_end = rtree.yview()[0], rtree.yview()[1] > 0.98
        sel = rtree.selection()
        if not same_file:
            st["media_for"] = None
        load_durs(p)
        durs = st.get("durs", {})
        st["rows_text"] = {r: v["text"] for r, v in rows}
        st["rows_guess"] = {r: v.get("guess", "") for r, v in rows}
        rtree.delete(*rtree.get_children())
        st["rinfo"] = {}
        st["rfixed"] = set()
        dark_ = ctk.get_appearance_mode() == "Dark"
        rtree.tag_configure("first", background="#1E293B" if dark_ else "#FFFFFF")
        rtree.tag_configure("cont", background="#172033" if dark_ else "#F8FAFC")
        last_iid = None
        for r, v in rows:
            d = durs.get(r)
            ds = f"{d:.0f}" if d is not None else ""
            med = media_of(p, r) if p else {"full": None, "segs": []}
            text, guess = v["text"], v.get("guess") or ""
            segs = med["segs"]
            if not segs or is_skipped_text(text):
                iid = f"{r}|-"
                rtree.insert("", "end", iid=iid, values=(r, ds, "", "", "",
                                                         text.replace("\n", "  |  "), guess.replace("\n", "  |  "),
                                                         "", v.get("value", ""), v.get("why", "")), tags=("first",))
                st["rinfo"][iid] = (r, "", None, med["full"], "", "")
                last_iid = iid
                continue
            for k, (step, url) in enumerate(segs):
                raw = ""
                for line in text.split("\n"):
                    if line.startswith(step + ":"):
                        raw = line[len(step) + 1:].strip()
                fixed = CORRECTED_MARK in raw
                cur = raw.replace(CORRECTED_MARK, "").strip()
                g_ = step_text(guess, step)
                iid = f"{r}|{k}"
                first = k == 0
                rtree.insert("", "end", iid=iid,
                             values=(r if first else "", ds if first else "", "",
                                     step, "", cur, g_ if g_ and g_.lower() != cur.lower() else "",
                                     "",
                                     v.get("value", "") if first else "", v.get("why", "") if first else ""),
                             tags=(("first",) if first else ("cont",)) + (("fixed",) if fixed else ()))
                st["rinfo"][iid] = (r, step, url, med["full"] if first else None, cur,
                                    g_ if g_ and g_.lower() != cur.lower() else "")
                if fixed:
                    st["rfixed"].add(iid)
                last_iid = iid
        if sel and rtree.exists(sel[0]):
            rtree.selection_set(sel[0])
        if live:
            n = sum(1 for it in LIVE.items_snapshot() if not it["fix"])
            stat_vals["review"].configure(text=str(n))
        if last_iid and live and at_end:
            rtree.see(last_iid)
        elif same_file:
            rtree.yview_moveto(y0)
        root.after_idle(layout_buttons)

    def open_row_review(_e=None):
        s = rtree.selection()
        if not s:
            return
        close_editor()
        st["jump_row"] = int(s[0].split("|")[0])
        show("review")
    rtree.bind("<Double-1>", open_row_review)

    def log(msg):
        q.put(("log", msg))

    def progress(done, total, remain):
        q.put(("prog", (done, total, remain)))

    STAGE[0] = lambda text: q.put(("stage", text))

    def sync_push(it, status, lock):
        """Chạy trong luồng chạy: đẩy job lên n8n, lỗi mạng thì ghi nhật ký rồi chạy tiếp."""
        if read_sync():
            stage("Đồng bộ · đang gửi job lên n8n" + (" (file lớn có thể mất 1–2 phút)" if lock else ""))
        if not read_sync():
            return
        cp = dict(it)
        try:
            with st["sync_lock"]:
                push_job(cp, status, lock)
            q.put(("sync_fields", (it["path"], {k: cp.get(k) for k in ("job_id", "drive_id", "sync_ver", "synced_mtime")})))
            q.put(("sync_ok", time.strftime("%H:%M")))
        except Exception as e:
            log(f"Đồng bộ: chưa đẩy được lên n8n ({e}). Phần mềm vẫn chạy tiếp.")
            q.put(("sync_err", str(e)))

    def worker(items, mode):
        last = None
        for k_, it in enumerate(items, 1):
            if stop_event.is_set():
                break
            p, sname = it["path"], it.get("script") or None
            q.put(("filelabel", (p, f"File {k_}/{len(items)}: {os.path.basename(p)}")))
            if read_sync():
                try:
                    with st["sync_lock"]:
                        rows = {r["job_id"]: r for r in sync_call("list").get("jobs", [])}
                    owner = lock_owner(rows.get(it.get("job_id")))
                    if owner:
                        log(f"{os.path.basename(p)}: máy {owner} đang chạy job này, bỏ qua.")
                        q.put(("qstatus", (p, f"🔒 {owner} đang chạy")))
                        continue
                except Exception as e:
                    log(f"Đồng bộ: không xem được danh sách trên n8n ({e}), vẫn chạy trên máy này.")
            q.put(("qstatus", (p, "Đang chạy...")))
            q.put(("current", p))
            sync_push(it, "Đang chạy", True)
            st["last_push"] = time.time()

            def progress_sync(done, total, remain, it=it):
                progress(done, total, remain)
                if read_sync() and time.time() - st.get("last_push", 0) > SYNC_EVERY:
                    st["last_push"] = time.time()
                    sync_push(it, "Đang chạy", True)
            out = None
            try:
                if not load_layout(p):
                    lay = default_layout(inspect_workbook(p))
                    if lay and lay["cols"]:
                        save_layout(p, lay)
                        log(f"{os.path.basename(p)}: chưa chọn cột, tự lấy tab \"{lay['sheet']}\".")
                log(f"===== {os.path.basename(p)} · kịch bản: {sname or 'không'} =====")
                out = run(p, mode, log, progress_sync, stop_event, sname)
                if out and not stop_event.is_set():
                    cfg = item_eval(it)
                    if cfg["auto"] and cfg["prompt"].strip():
                        q.put(("qstatus", (p, "Đang đánh giá...")))
                        try:
                            evaluate(p, sname, log, progress_sync, stop_event, cfg=cfg)
                        except Exception as e:
                            log(f"LỖI đánh giá: {e}")
                            q.put(("claude_err", str(e)))
                    elif not cfg["prompt"].strip():
                        log("Job này chưa có hướng dẫn đánh giá khách (bấm \"Sửa đánh giá KH\").")
                fin = "Tạm dừng" if stop_event.is_set() else "Xong"
                q.put(("qstatus", (p, fin)))
                sync_push(it, fin, False)
                last = out
            except Exception as e:
                log(f"LỖI: {e}")
                q.put(("qstatus", (p, f"Lỗi: {e}"[:60])))
                sync_push(it, "Lỗi", False)
        LIVE.active = False
        q.put(("end", last))

    def start():
        items = [it for it in st["queue"] if not it.get("status", "").startswith(("Xong", "Đã gửi"))]
        if not items:
            if not st["queue"]:
                messagebox.showwarning("Ghi Âm → Text", "Sếp bấm \"＋ Thêm file...\" để đưa file vào danh sách job trước nhé.")
            elif messagebox.askyesno("Ghi Âm → Text", "Các job trong danh sách đã xong (hoặc đã gửi máy khác). "
                                     "Chạy lại job đang chọn?"):
                it = find_item(path_var.get())
                if it:
                    it["status"] = "Chờ"
                    return start()
            return
        mode = "nhanh" if "Nhanh" in mode_var.get() else "chinhxac"
        stop_event.clear()
        st["running"] = True
        st["book"] = None
        start_btn.configure(state="disabled")
        stop_btn.configure(state="normal")
        info.configure(text=f"Đang chạy danh sách job: {len(items)} file.")
        st["thread"] = threading.Thread(target=worker, args=(items, mode), daemon=True)
        st["thread"].start()

    def stop():
        stop_event.set()
        info.configure(text="Đang dừng sau cuộc gọi hiện tại...")
    start_btn.configure(command=start)
    stop_btn.configure(command=stop)
    if st["queue"]:
        path_var.set(path_var.get() or st["queue"][0]["path"])
    if path_var.get() and not find_item(path_var.get()):
        _p0 = path_var.get()
        path_var.set(st["queue"][0]["path"] if st["queue"] else "")
        if os.path.exists(_p0):
            root.after(700, lambda: setup_file(_p0))
    it0 = find_item(path_var.get())
    if it0:
        script_var.set(it0.get("script") or "")
    fill_queue()


    # ================================================= Trang NGHE LẠI
    pg = pages["review"]
    title(pg, "Nghe lại", "Các đoạn phần mềm nghe không chắc. Gõ câu sếp nghe được rồi Enter: phần mềm lưu, chuyển sang "
          "đoạn sau và tự phát luôn. Giữ Ctrl hoặc Shift để chọn nhiều đoạn rồi sửa một lần.")
    body = ctk.CTkFrame(pg, fg_color="transparent")
    body.pack(fill="both", expand=True, padx=28, pady=(0, 24))
    body.grid_columnconfigure(0, weight=3)
    body.grid_columnconfigure(1, weight=4)
    body.grid_rowconfigure(0, weight=1)

    left = card(body)
    left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))
    topl = ctk.CTkFrame(left, fg_color="transparent")
    topl.pack(fill="x", padx=14, pady=(14, 4))
    filt_var = tk.StringVar(value="Chưa nghe")
    ctk.CTkSegmentedButton(topl, values=["Chưa nghe", "Tất cả"], variable=filt_var, font=F(13), height=34,
                           selected_color=ACCENT, command=lambda _v: fill_list()).pack(side="left")
    step_var = tk.StringVar(value="Mọi bước")
    step_menu = ctk.CTkOptionMenu(topl, variable=step_var, values=["Mọi bước"], width=170, height=34, font=F(13),
                                  dropdown_font=F(13), fg_color="#475569", button_color="#334155",
                                  command=lambda _v: fill_list())
    step_menu.pack(side="left", padx=10)
    topl2 = ctk.CTkFrame(left, fg_color="transparent")
    topl2.pack(fill="x", padx=14, pady=(0, 6))
    count_lbl = ctk.CTkLabel(topl2, text="", font=F(12), text_color=MUTED)
    count_lbl.pack(side="right")
    ctk.CTkLabel(topl2, text="Bỏ qua cuộc gọi dưới", font=F(12)).pack(side="left")
    min_var = tk.StringVar(value=str(read_settings()["min_call_sec"] or ""))
    min_ent = ctk.CTkEntry(topl2, textvariable=min_var, width=52, height=30, font=F(12), justify="center",
                           placeholder_text="0")
    min_ent.pack(side="left", padx=6)
    ctk.CTkLabel(topl2, text="giây", font=F(12)).pack(side="left")
    short_lbl = ctk.CTkLabel(topl2, text="", font=F(11), text_color=MUTED)
    short_lbl.pack(side="left", padx=10)

    def set_min(_e=None):
        try:
            n = max(0, int(float(min_var.get().strip() or 0)))
        except ValueError:
            n = 0
        if n != read_settings()["min_call_sec"]:
            write_settings(min_call_sec=n)
            log(f"Bỏ qua cuộc gọi dưới {n} giây." if n else "Không bỏ qua cuộc gọi ngắn nữa.")
        fill_list()
    min_ent.bind("<Return>", set_min)
    min_ent.bind("<FocusOut>", set_min)

    tree_box = tk.Frame(left, bd=0, highlightthickness=0)
    tree_box.pack(fill="both", expand=True, padx=14, pady=(0, 14))
    tree = ttk.Treeview(tree_box, columns=("row", "name", "dur", "step", "heard"), show="headings",
                        style="G.Treeview", selectmode="extended")
    for col, txt, w in (("row", "Dòng", 55), ("name", "Khách hàng", 170), ("dur", "Gọi (s)", 70),
                        ("step", "Bước", 110), ("heard", "Phần mềm nghe", 220)):
        tree.heading(col, text=txt, anchor="w")
        tree.column(col, width=w, anchor="w", stretch=(col == "heard"))
    tree.tag_configure("done", foreground="#16A34A")
    tree.tag_configure("short", foreground="#94A3B8")
    sb = ctk.CTkScrollbar(tree_box, command=tree.yview)
    tree.configure(yscrollcommand=sb.set)
    tree.pack(side="left", fill="both", expand=True)
    sb.pack(side="right", fill="y")

    right = card(body)
    right.grid(row=0, column=1, sticky="nsew")
    r_head = ctk.CTkLabel(right, text="Chọn một đoạn bên trái", font=F(20, "bold"), anchor="w", justify="left",
                          wraplength=520)
    r_head.pack(fill="x", padx=24, pady=(22, 0))
    r_reason = ctk.CTkLabel(right, text="", font=F(12), text_color="#B45309", anchor="w", justify="left",
                            wraplength=520)
    r_reason.pack(fill="x", padx=24)
    ctk.CTkLabel(right, text="Phần mềm nghe được", font=F(12, "bold"), text_color=MUTED,
                 anchor="w").pack(fill="x", padx=24, pady=(16, 2))
    r_heard = ctk.CTkLabel(right, text="", font=F(16), anchor="w", justify="left", wraplength=520)
    r_heard.pack(fill="x", padx=24)
    ctk.CTkLabel(right, text="Sếp nghe được", font=F(12, "bold"), text_color=MUTED,
                 anchor="w").pack(fill="x", padx=24, pady=(16, 2))
    fix_entry = ctk.CTkEntry(right, height=48, font=F(16), placeholder_text="Gõ câu khách nói rồi Enter...")
    fix_entry.pack(fill="x", padx=24)
    rb = ctk.CTkFrame(right, fg_color="transparent")
    rb.pack(fill="x", padx=24, pady=(12, 2))
    play_btn = ctk.CTkButton(rb, text="▶  Nghe", height=44, width=110, font=F(14, "bold"),
                             fg_color=ACCENT, hover_color=ACCENT2)
    full_btn = ctk.CTkButton(rb, text="▶  Cả cuộc", height=44, width=118, font=F(13, "bold"),
                             fg_color="#0F766E", hover_color="#115E59")
    save_btn = ctk.CTkButton(rb, text="✓  Lưu (Enter)", height=44, width=140, font=F(14, "bold"),
                             fg_color="#16A34A", hover_color="#15803D")
    unclear_btn = ctk.CTkButton(rb, text="Không nghe rõ", height=44, width=125, font=F(13),
                                fg_color="#64748B", hover_color="#475569")
    skip_btn = ctk.CTkButton(rb, text="Bỏ qua →", height=44, width=100, font=F(13),
                             fg_color="transparent", border_width=1, text_color=("#334155", "#CBD5E1"),
                             border_color=("#CBD5E1", "#475569"), hover_color=("#E2E8F0", "#334155"))
    for c_ in range(6):
        rb.grid_columnconfigure(c_, weight=1, uniform="rb")
    for b_, r_, c_ in ((play_btn, 0, 0), (full_btn, 0, 3), (save_btn, 1, 0), (unclear_btn, 1, 2), (skip_btn, 1, 4)):
        b_.configure(width=60)
        b_.grid(row=r_, column=c_, columnspan=3 if r_ == 0 else 2, sticky="ew",
                padx=(0 if c_ == 0 else 3, 0 if c_ + (3 if r_ == 0 else 2) >= 6 else 3), pady=(0, 6))
    # Thanh thời gian: kéo/bấm để tua, nút tạm dừng / phát tiếp, nhảy lùi/tới 3 giây
    pbar = ctk.CTkFrame(right, fg_color=("#EEF2F7", "#1E293B"), corner_radius=10)
    pbar.pack(fill="x", padx=24, pady=(4, 2))
    pp_btn = ctk.CTkButton(pbar, text="▶", width=40, height=32, font=F(15, "bold"),
                           fg_color="#0F766E", hover_color="#115E59")
    pp_btn.pack(side="left", padx=(8, 4), pady=6)
    back_btn = ctk.CTkButton(pbar, text="↺ 3s", width=48, height=32, font=F(11),
                             fg_color="#64748B", hover_color="#475569")
    back_btn.pack(side="left", padx=2, pady=6)
    fwd_btn = ctk.CTkButton(pbar, text="3s ↻", width=48, height=32, font=F(11),
                            fg_color="#64748B", hover_color="#475569")
    fwd_btn.pack(side="left", padx=(2, 8), pady=6)
    time_lbl = ctk.CTkLabel(pbar, text="0:00 / 0:00", font=F(12), width=86)
    time_lbl.pack(side="right", padx=(4, 10))
    seek = ctk.CTkSlider(pbar, from_=0, to=1, number_of_steps=None, height=18,
                         button_color="#0F766E", progress_color="#14B8A6", button_hover_color="#115E59")
    seek.set(0)
    seek.pack(side="left", fill="x", expand=True, padx=4)
    st["seek_drag"] = False

    def mmss(x):
        x = max(0, int(round(x)))
        return f"{x // 60}:{x % 60:02d}"

    def seek_press(_e=None):
        st["seek_drag"] = True

    def seek_release(_e=None):
        st["seek_drag"] = False
        if PLAYER.pcm is not None:
            PLAYER.play_from(seek.get() * PLAYER.dur)

    def seek_move(v):
        if PLAYER.dur:
            time_lbl.configure(text=f"{mmss(float(v) * PLAYER.dur)} / {mmss(PLAYER.dur)}")
    seek.configure(command=seek_move)
    seek.bind("<ButtonPress-1>", seek_press, add="+")
    seek.bind("<ButtonRelease-1>", seek_release, add="+")

    def toggle_pause():
        if PLAYER.pcm is None:
            return
        if PLAYER.playing:
            PLAYER.pause()
        else:
            PLAYER.play_from(None)

    def jump(dsec):
        if PLAYER.pcm is None:
            return
        PLAYER.play_from(max(0.0, PLAYER.position() + dsec))
    pp_btn.configure(command=toggle_pause)
    back_btn.configure(command=lambda: jump(-3))
    fwd_btn.configure(command=lambda: jump(3))

    def tick_player():
        try:
            if not right.winfo_exists():
                return
            d = PLAYER.dur
            pos = PLAYER.position()
            want = "❚❚" if PLAYER.playing else "▶"
            if pp_btn.cget("text") != want:
                pp_btn.configure(text=want)
            if not st["seek_drag"]:
                seek.set(pos / d if d else 0)
                time_lbl.configure(text=f"{mmss(pos)} / {mmss(d)}")
        except Exception:
            pass
        right.after(200, tick_player)
    right.after(300, tick_player)

    play_lbl = ctk.CTkLabel(right, text="Ctrl+Space: nghe lại   ·   Enter: lưu và sang đoạn sau", font=F(11),
                            text_color=MUTED, anchor="w")
    play_lbl.pack(fill="x", padx=24, pady=(4, 0))
    r_msg = ctk.CTkLabel(right, text="", font=F(12), text_color=MUTED, anchor="w", justify="left",
                         wraplength=520)
    r_msg.pack(fill="x", padx=24, pady=(8, 18))
    st["play_tok"] = 0
    st["batch"] = []

    def dur_of(it):
        return st.get("durs", {}).get(it["row"])

    def load_durs(p):
        if st.get("durs_for") != p:
            st["durs"] = call_durations(p) if p else {}
            st["names"] = call_names(p) if p else {}
            st["durs_for"] = p

    def load_review(force=False):
        p = path_var.get().strip()
        load_durs(p)
        op_ = out_path_for(p) if p else None
        if LIVE.active and op_ and LIVE.path == op_:
            items = LIVE.items_snapshot()
            if not force and st.get("live") and len(items) == len(st["items"]) and not st.get("jump_row"):
                return
            fixed = {it["i"]: it["fix"] for it in st["items"]} if st.get("live") else {}
            for it in items:
                if fixed.get(it["i"]) and not it["fix"]:
                    it["fix"] = fixed[it["i"]]
            st["live"] = True
            st["items"] = items
            fill_list(keep=True)
            if not st["cur"] and not st["batch"]:
                r_msg.configure(text="Đang chạy: đoạn mới hiện thêm ở danh sách. Sửa ngay được, "
                                "phần mềm ghi vào file ở lần lưu kế tiếp.")
            return
        if st.get("live"):
            st["live"] = False
            force = True
        if st["running"] and not (op_ and os.path.exists(op_)):
            r_msg.configure(text="Phần mềm đang chạy file khác, file này chưa có kết quả.")
            return
        if not p:
            r_head.configure(text="Chưa chọn file")
            r_msg.configure(text="Sang trang Chuyển đổi chọn file Excel trước.")
            return
        op = out_path_for(p)
        if not os.path.exists(op):
            r_head.configure(text="Chưa có file kết quả")
            r_msg.configure(text="Chạy chuyển đổi file này trước, rồi quay lại đây.")
            return
        if st["w_pending"] and st["w_book"] is not None and st["w_book"].path == op:
            st["book"] = st["w_book"]           # còn câu sửa chưa lưu xong: dùng bản trong bộ nhớ
        elif st["book"] is None or st["book"].path != op or force:
            try:
                st["book"] = ReviewBook(op)
            except Exception as e:
                r_msg.configure(text=f"Không mở được file kết quả: {e}")
                return
        st["items"] = st["book"].items()
        fill_list()

    def is_short(it, min_sec):
        d = dur_of(it)
        return bool(min_sec) and d is not None and d < min_sec

    def fill_list(select_after=None, keep=False, autoplay=False):
        jr = st.pop("jump_row", None)
        if jr is not None:
            hit = next((it for it in st["items"] if it["row"] == jr), None)
            if hit:
                if hit["fix"]:
                    filt_var.set("Tất cả")
                select_after, keep = str(hit["i"]), False
        old_sel = list(tree.selection())
        y0 = tree.yview()[0]
        tree.delete(*tree.get_children())
        items = st["items"]
        steps_ = []
        for it in items:
            if it["step"] and it["step"] not in steps_:
                steps_.append(it["step"])
        if step_menu.cget("values") != ["Mọi bước"] + steps_:
            step_menu.configure(values=["Mọi bước"] + steps_)
        if step_var.get() != "Mọi bước" and step_var.get() not in steps_:
            step_var.set("Mọi bước")
        sf = step_var.get()
        if sf != "Mọi bước":
            items = [it for it in items if it["step"] == sf]
        min_sec = read_settings()["min_call_sec"]
        n_short = 0
        for it in items:
            if is_short(it, min_sec):
                n_short += 1
                continue
            if filt_var.get() != "Tất cả" and it["fix"]:
                continue
            d = dur_of(it)
            tree.insert("", "end", iid=str(it["i"]),
                        values=(it["row"], st.get("names", {}).get(it["row"], ""),
                                f"{d:.0f}" if d is not None else "", it["step"], (("✓ " + it["fix"]) if it["fix"] else it["heard"])),
                        tags=("done",) if it["fix"] else ())
        shown_items = [it for it in items if not is_short(it, min_sec)]
        done = sum(1 for it in shown_items if it["fix"])
        count_lbl.configure(text=f"Đã nghe {done}/{len(shown_items)}")
        short_lbl.configure(text=f"(đang ẩn {n_short} đoạn của cuộc ngắn)" if n_short else
                            ("" if st.get("durs") else "(file không có cột Thời lượng gọi)"))
        kids = tree.get_children()
        if not kids:
            r_head.configure(text="Không còn đoạn nào cần nghe 🎉" if items else "Không có đoạn nào cần nghe")
            r_reason.configure(text="")
            r_heard.configure(text="")
            st["cur"] = None
            st["batch"] = []
            return
        if keep and old_sel:
            still = [x for x in old_sel if x in kids]
            if still:
                st["quiet_select"] = True
                tree.selection_set(still)
                tree.yview_moveto(y0)
                return
        target = select_after if select_after in kids else kids[0]
        select_one(target, autoplay)

    def select_one(iid, autoplay=False):
        st["quiet_select"] = True
        tree.selection_set(iid)
        tree.see(iid)
        it = next((x for x in st["items"] if str(x["i"]) == iid), None)
        if it:
            show_item(it)
            if autoplay:
                play()

    def show_item(it):
        if it is not st["cur"] or st["batch"]:
            st["play_tok"] += 1
            stop_audio()
        st["cur"] = it
        st["batch"] = []
        d = dur_of(it)
        nm = st.get("names", {}).get(it["row"], "")
        r_head.configure(text=(nm + "\n" if nm else "") + f"Dòng {it['row']}  ·  {it['step']}")
        r_reason.configure(text="   ·   ".join(x for x in (
            ("Lý do: " + it["reason"]) if it["reason"] else "",
            f"Cuộc gọi dài {d:.0f} giây" if d is not None else "") if x))
        r_heard.configure(text=it["heard"] or "—")
        fix_entry.delete(0, "end")
        if it["fix"]:
            fix_entry.insert(0, it["fix"])
        play_btn.configure(state="normal", text="▶  Nghe")
        full_btn.configure(text="▶  Cả cuộc")
        r_msg.configure(text="")
        fix_entry.focus_set()

    def show_batch(sel_items):
        st["play_tok"] += 1
        stop_audio()
        st["cur"] = None
        st["batch"] = sel_items
        rows = sorted({it["row"] for it in sel_items})
        r_head.configure(text=f"Đã chọn {len(sel_items)} đoạn")
        r_reason.configure(text="Dòng " + ", ".join(str(r) for r in rows[:30]) + (" ..." if len(rows) > 30 else ""))
        r_heard.configure(text="Gõ một câu rồi Enter để ghi cho cả nhóm, hoặc bấm \"Không nghe rõ\".")
        fix_entry.delete(0, "end")
        play_btn.configure(state="disabled")
        r_msg.configure(text="")
        fix_entry.focus_set()

    def on_select(_e=None):
        if st.pop("quiet_select", False):
            return
        sel = tree.selection()
        if not sel:
            return
        items = [x for x in st["items"] if str(x["i"]) in sel]
        if len(items) > 1:
            show_batch(items)
        elif items and (items[0] is not st["cur"] or st["batch"]):
            show_item(items[0])
    tree.bind("<<TreeviewSelect>>", on_select)

    def play():
        it = st["cur"]
        if not it or not it["url"]:
            return
        st["play_tok"] += 1
        tok = st["play_tok"]
        stop_audio()
        play_btn.configure(text="⏳  Đang tải")

        def job():
            try:
                d = play_url(it["url"], wanted=lambda: st["play_tok"] == tok)
                if st["play_tok"] == tok:
                    q.put(("played", f"Đoạn dài {d:.1f} giây (đã tăng âm)."))
            except Exception as e:
                if st["play_tok"] == tok:
                    q.put(("played", f"Không phát được: {e}"))
        threading.Thread(target=job, daemon=True).start()
    play_btn.configure(command=play)

    def play_full():
        it = st["cur"] or (st["batch"][0] if st["batch"] else None)
        if not it:
            return
        p = path_var.get().strip()
        url = media_of(p, int(it["row"]))["full"] if p else None
        if not url:
            play_lbl.configure(text="Dòng này không có ghi âm cả cuộc.")
            return
        st["play_tok"] += 1
        tok = st["play_tok"]
        stop_audio()
        full_btn.configure(text="⏳  Đang tải")

        def job():
            try:
                d = play_url(url, wanted=lambda: st["play_tok"] == tok)
                if st["play_tok"] == tok:
                    q.put(("played", f"Cả cuộc dòng {it['row']}: {d:.0f} giây (đã tăng âm)."))
            except Exception as e:
                if st["play_tok"] == tok:
                    q.put(("played", f"Không phát được: {e}"))
        threading.Thread(target=job, daemon=True).start()
    full_btn.configure(command=play_full)

    def next_after(iids):
        kids = list(tree.get_children())
        idx = [kids.index(x) for x in iids if x in kids]
        if idx and max(idx) + 1 < len(kids):
            return kids[max(idx) + 1]
        return None

    def save(text=None):
        group = st["batch"] or ([st["cur"]] if st["cur"] else [])
        if not group or (st["book"] is None and not st.get("live")):
            return
        text = (text if text is not None else fix_entry.get()).strip()
        if not text:
            r_msg.configure(text="Sếp gõ câu nghe được, hoặc bấm \"Không nghe rõ\".")
            return
        nxt = next_after([str(it["i"]) for it in group])
        try:
            if st.get("live") and LIVE.active:
                for it in group:
                    LIVE.add_fix(it["i"], text)
            else:
                pairs_ = [(it["i"], text) for it in group]
                bg_save(st["book"], lambda b, pr=pairs_: b.apply_fixes(pr, log))
        except Exception as e:
            r_msg.configure(text=f"Chưa lưu được: {e}")
            return
        for it in group:
            it["fix"] = text
        st["cur"] = None
        st["batch"] = []
        if filt_var.get() == "Chưa nghe":
            fill_list(select_after=nxt, autoplay=bool(nxt))
        else:
            fill_list(select_after=nxt or str(group[-1]["i"]), autoplay=bool(nxt))
        r_msg.configure(text=(f"Đã lưu {len(group)} đoạn." if len(group) > 1
                              else f"Đã lưu dòng {group[0]['row']} · {group[0]['step']}.")
                        + ("  ⚠ Chưa ghi được vào file vì file đang mở trong Excel, sếp đóng Excel giúp."
                           if st.get("save_blocked") else ""))
    save_btn.configure(command=save)
    unclear_btn.configure(command=lambda: save("không nghe rõ"))

    def skip():
        nxt = next_after(list(tree.selection()))
        if nxt:
            select_one(nxt, autoplay=True)
    skip_btn.configure(command=skip)
    fix_entry.bind("<Return>", lambda e: save())
    root.bind("<Control-space>", lambda e: play())

    # ================================================= Trang KỊCH BẢN
    pg = pages["script"]
    title(pg, "Kịch bản", "Mỗi chiến dịch một kịch bản. Ghi câu bot hỏi và các từ, cụm từ khách hay nói ở từng "
          "bước (cách nhau dấu phẩy) để phần mềm nghe đúng hơn.")
    pick_row = card(pg)
    pick_row.pack(fill="x", padx=28, pady=(0, 6))
    ctk.CTkLabel(pick_row, text="Kịch bản", font=F(13, "bold")).pack(side="left", padx=(18, 10), pady=14)
    edit_var = tk.StringVar(value="")
    script_menu = ctk.CTkOptionMenu(pick_row, variable=edit_var, values=list_scripts(), width=260, height=36,
                                    font=F(13), dropdown_font=F(13), fg_color=ACCENT, button_color=ACCENT2,
                                    command=lambda n: load_script(n))
    script_menu.pack(side="left", pady=14)
    kc = card(pg)
    kc.pack(fill="x", padx=28, pady=6)
    ctk.CTkLabel(kc, text="Từ hay xuất hiện (tên dự án, sản phẩm, địa danh...)", font=F(13, "bold"),
                 anchor="w").pack(fill="x", padx=18, pady=(14, 4))
    kw_entry = ctk.CTkEntry(kc, height=40, font=F(13), placeholder_text="Ví dụ: Vinhomes, căn hộ, Ocean Park")
    kw_entry.pack(fill="x", padx=18, pady=(0, 16))
    tools = ctk.CTkFrame(pg, fg_color="transparent")
    tools.pack(fill="x", padx=28, pady=(6, 0))
    steps_box = ctk.CTkScrollableFrame(pg, fg_color="transparent")
    steps_box.pack(fill="both", expand=True, padx=20, pady=(6, 0))
    step_rows = []

    def add_step(name="", qtext="", answers=()):
        sc = card(steps_box)
        sc.pack(fill="x", padx=8, pady=6)
        sc.grid_columnconfigure(1, weight=1)
        ne = ctk.CTkEntry(sc, height=36, font=F(14, "bold"), width=200, placeholder_text="Tên bước")
        ne.insert(0, name)
        ne.grid(row=0, column=0, padx=(16, 8), pady=(14, 6), sticky="w")
        rec = {}

        def remove():
            step_rows.remove(rec)
            sc.destroy()
        ctk.CTkButton(sc, text="✕", width=34, height=34, fg_color="transparent", text_color=MUTED,
                      hover_color=("#FEE2E2", "#7F1D1D"), command=remove).grid(row=0, column=2, padx=12, pady=(14, 6))
        ctk.CTkLabel(sc, text="Bot hỏi", font=F(12), text_color=MUTED).grid(row=1, column=0, sticky="w", padx=16)
        qe = ctk.CTkEntry(sc, height=36, font=F(13), placeholder_text="Câu bot hỏi ở bước này")
        qe.insert(0, qtext)
        qe.grid(row=1, column=1, columnspan=2, sticky="we", padx=(0, 16), pady=4)
        ctk.CTkLabel(sc, text="Khách hay nói", font=F(12), text_color=MUTED).grid(row=2, column=0, sticky="w", padx=16)
        ae = ctk.CTkEntry(sc, height=36, font=F(13), placeholder_text="Từ, cụm từ cách nhau dấu phẩy   ví dụ: có, không, để anh suy nghĩ")
        ae.insert(0, ", ".join(answers))
        ae.grid(row=2, column=1, columnspan=2, sticky="we", padx=(0, 16), pady=(4, 14))
        rec.update(name=ne, q=qe, a=ae)
        step_rows.append(rec)

    def clear_steps():
        for rec in list(step_rows):
            rec["name"].master.destroy()
        step_rows.clear()

    def load_script(name=None):
        names = list_scripts()
        script_menu.configure(values=names)
        name = name if name in names else (edit_var.get() if edit_var.get() in names else names[0])
        edit_var.set(name)
        clear_steps()
        kw, steps = read_script(script_path(name))
        kw_entry.delete(0, "end")
        kw_entry.insert(0, kw)
        for sname, (qt, ans) in steps.items():
            add_step(sname, qt, ans)
        script_msg.configure(text="")

    def new_script(prefill_steps=(), suggested=""):
        d = ctk.CTkInputDialog(title="Kịch bản mới", text="Tên kịch bản (ví dụ tên chiến dịch):")
        name = (d.get_input() or "").strip()
        if not name:
            return None
        name = _safe_name(name)
        if os.path.exists(script_path(name)) and not messagebox.askyesno(
                "Ghi Âm → Text", f"Đã có kịch bản \"{name}\". Mở kịch bản đó?"):
            return None
        if not os.path.exists(script_path(name)):
            write_script("", [(n, "", []) for n in prefill_steps], name)
        load_script(name)
        return name

    def delete_script():
        name = edit_var.get()
        if not name or not messagebox.askyesno("Ghi Âm → Text", f"Xóa kịch bản \"{name}\"?"):
            return
        for fp in (script_path(name), eval_path(name)):
            try:
                os.remove(fp)
            except Exception:
                pass
        if script_var.get() == name:
            set_script(None)
        edit_var.set("")
        load_script()

    ctk.CTkButton(pick_row, text="＋ Kịch bản mới", height=36, font=F(13), fg_color="#16A34A",
                  hover_color="#15803D", command=lambda: new_script(
                      segment_names_in(path_var.get()) if path_var.get() and os.path.exists(path_var.get()) else ())
                  ).pack(side="left", padx=10)
    ctk.CTkButton(pick_row, text="Xóa", height=36, width=70, font=F(13), fg_color="transparent",
                  text_color="#DC2626", border_width=1, border_color="#FCA5A5", hover_color=("#FEE2E2", "#7F1D1D"),
                  command=delete_script).pack(side="left")

    def from_excel():
        p = path_var.get().strip()
        if not p or not os.path.exists(p):
            messagebox.showinfo("Ghi Âm → Text", "Chọn file Excel ở trang Chuyển đổi trước.")
            return
        try:
            names = segment_names_in(p)
        except Exception as e:
            messagebox.showerror("Ghi Âm → Text", f"Không đọc được file: {e}")
            return
        have = {r["name"].get().strip() for r in step_rows}
        added = [n for n in names if n not in have]
        for n in added:
            add_step(n)
        script_msg.configure(text=f"Thêm {len(added)} bước từ file Excel." if added
                             else "Các bước trong file Excel đã có đủ.")

    def save_script():
        name = edit_var.get() or new_script()
        if not name:
            return
        steps = [(r["name"].get(), r["q"].get(), split_answers(r["a"].get())) for r in step_rows]
        write_script(kw_entry.get(), steps, name)
        msg = f"✓ Đã lưu kịch bản \"{name}\"."
        pa = st.get("pending_after")
        if pa and pa[0] == name:
            st["pending_after"] = None
            set_script(name)
            show("run")
            script_msg.configure(text=msg)
            pa[1]()
            return
        if st.get("pending_start") == name:
            st["pending_start"] = None
            set_script(name)
            show("run")
            msg += " Đang chạy..."
            start()
        script_msg.configure(text=msg)

    ctk.CTkButton(tools, text="＋ Thêm bước", height=36, font=F(13), fg_color="#475569",
                  hover_color="#334155", command=lambda: add_step()).pack(side="left")
    ctk.CTkButton(tools, text="Lấy các bước từ file Excel", height=36, font=F(13), fg_color="#475569",
                  hover_color="#334155", command=from_excel).pack(side="left", padx=8)
    ctk.CTkButton(tools, text="💾  Lưu kịch bản", height=36, font=F(13, "bold"), fg_color=ACCENT,
                  hover_color=ACCENT2, command=save_script).pack(side="right")
    script_msg = ctk.CTkLabel(pg, text="", font=F(12), text_color="#16A34A", anchor="w")
    script_msg.pack(fill="x", padx=28, pady=(4, 18))
    load_script()

    # ================================================= Trang SỬA TỪ
    pg = pages["fix"]
    title(pg, "Sửa từ", "Phần mềm tự thay chữ sai bằng chữ đúng sau khi nghe. Dòng \"tự học\" là phần mềm "
          "tự thêm khi sếp sửa cùng một lỗi từ 2 lần trở lên.")
    fc = card(pg)
    fc.pack(fill="x", padx=28, pady=6)
    fc.grid_columnconfigure((0, 1), weight=1)
    ctk.CTkLabel(fc, text="Chữ sai", font=F(12), text_color=MUTED).grid(row=0, column=0, sticky="w", padx=18, pady=(14, 0))
    ctk.CTkLabel(fc, text="Chữ đúng", font=F(12), text_color=MUTED).grid(row=0, column=1, sticky="w", padx=8, pady=(14, 0))
    wa = ctk.CTkEntry(fc, height=40, font=F(13), placeholder_text="vin hôn")
    wb_ = ctk.CTkEntry(fc, height=40, font=F(13), placeholder_text="Vinhomes")
    wa.grid(row=1, column=0, sticky="we", padx=(18, 8), pady=(2, 16))
    wb_.grid(row=1, column=1, sticky="we", padx=8, pady=(2, 16))
    fbox = card(pg)
    fbox.pack(fill="both", expand=True, padx=28, pady=(10, 0))
    ftree_box = tk.Frame(fbox, bd=0, highlightthickness=0)
    ftree_box.pack(fill="both", expand=True, padx=14, pady=14)
    ftree = ttk.Treeview(ftree_box, columns=("a", "b", "src"), show="headings", style="G.Treeview")
    for col, txt, w in (("a", "Chữ sai", 300), ("b", "Chữ đúng", 300), ("src", "Nguồn", 120)):
        ftree.heading(col, text=txt, anchor="w")
        ftree.column(col, width=w, anchor="w")
    fsb = ctk.CTkScrollbar(ftree_box, command=ftree.yview)
    ftree.configure(yscrollcommand=fsb.set)
    ftree.pack(side="left", fill="both", expand=True)
    fsb.pack(side="right", fill="y")
    fix_msg = ctk.CTkLabel(pg, text="", font=F(12), text_color="#16A34A", anchor="w")

    def load_fixes():
        ftree.delete(*ftree.get_children())
        for a, b, auto in read_fix_rows():
            ftree.insert("", "end", values=(a, b, "tự học" if auto else "sếp thêm"))

    def save_fixes(msg):
        rows = [(v[0], v[1], v[2] == "tự học") for v in (ftree.item(k, "values") for k in ftree.get_children())]
        write_fix_rows(rows)
        fix_msg.configure(text=msg)

    def add_fix():
        a, b = wa.get().strip(), wb_.get().strip()
        if not a:
            return
        for k in ftree.get_children():
            if ftree.item(k, "values")[0].lower() == a.lower():
                ftree.delete(k)
        ftree.insert("", 0, values=(a, b, "sếp thêm"))
        wa.delete(0, "end")
        wb_.delete(0, "end")
        save_fixes(f"✓ Đã thêm: {a} → {b}")
        wa.focus_set()

    def del_fix():
        for k in ftree.selection():
            ftree.delete(k)
        save_fixes("✓ Đã xóa.")

    def edit_fix(_e=None):
        sel = ftree.selection()
        if sel:
            a, b, _ = ftree.item(sel[0], "values")
            wa.delete(0, "end")
            wa.insert(0, a)
            wb_.delete(0, "end")
            wb_.insert(0, b)
    ftree.bind("<Double-1>", edit_fix)
    ctk.CTkButton(fc, text="＋ Thêm", height=40, width=110, font=F(13, "bold"), fg_color=ACCENT,
                  hover_color=ACCENT2, command=add_fix).grid(row=1, column=2, padx=(8, 8), pady=(2, 16))
    ctk.CTkButton(fc, text="Xóa dòng chọn", height=40, width=130, font=F(13), fg_color="#DC2626",
                  hover_color="#B91C1C", command=del_fix).grid(row=1, column=3, padx=(0, 18), pady=(2, 16))
    wb_.bind("<Return>", lambda e: add_fix())
    fix_msg.pack(fill="x", padx=28, pady=(6, 18))
    load_fixes()

    # ================================================= Trang ĐÁNH GIÁ KHÁCH (Claude)
    pg = pages["eval"]
    title(pg, "Đánh giá giá trị khách", "Mẫu hướng dẫn đánh giá cho từng kịch bản. Khi thêm file, mẫu này được "
          "điền sẵn ở bước 3 để sếp sửa riêng cho file đó. Phần mềm gửi lời khách sang Claude (tài khoản Claude Max "
          "đã đăng nhập trên máy), kết quả ghi vào 2 cột cuối file *_text.xlsx.")
    ev_top = card(pg)
    ev_top.pack(fill="x", padx=28, pady=6)
    ev_row = ctk.CTkFrame(ev_top, fg_color="transparent")
    ev_row.pack(fill="x", padx=18, pady=(14, 6))
    ctk.CTkLabel(ev_row, text="Chiến dịch (kịch bản)", font=F(13, "bold")).pack(side="left")
    ev_var = tk.StringVar(value="")
    ev_menu = ctk.CTkOptionMenu(ev_row, variable=ev_var, values=list_scripts(), width=260, height=36, font=F(13),
                                dropdown_font=F(13), fg_color=ACCENT, button_color=ACCENT2,
                                command=lambda n: load_eval(n))
    ev_menu.pack(side="left", padx=12)
    ev_auto = ctk.CTkSwitch(ev_row, text="Tự chạy sau khi chuyển xong", font=F(13), progress_color="#16A34A")
    ev_auto.pack(side="left", padx=12)
    ctk.CTkLabel(ev_top, text="Hướng dẫn cho Claude: khách thế nào là mức nào", font=F(13, "bold"),
                 anchor="w").pack(fill="x", padx=18, pady=(8, 2))
    ev_prompt = ctk.CTkTextbox(ev_top, height=190, font=F(13), corner_radius=10, border_width=1,
                               border_color=("#CBD5E1", "#475569"), wrap="word")
    ev_prompt.pack(fill="x", padx=18)
    lv = ctk.CTkFrame(ev_top, fg_color="transparent")
    lv.pack(fill="x", padx=18, pady=(10, 4))
    ctk.CTkLabel(lv, text="Các mức (cách nhau dấu phẩy)", font=F(13, "bold")).pack(side="left")
    ev_levels = ctk.CTkEntry(lv, height=36, width=330, font=F(13))
    ev_levels.pack(side="left", padx=12)
    ev_model = tk.StringVar(value="Sonnet")
    ctk.CTkLabel(lv, text="Model", font=F(13, "bold")).pack(side="left", padx=(8, 4))
    ctk.CTkSegmentedButton(lv, values=list(EVAL_MODELS), variable=ev_model, font=F(12), height=34,
                           selected_color=ACCENT).pack(side="left", padx=6)
    eb = ctk.CTkFrame(ev_top, fg_color="transparent")
    eb.pack(fill="x", padx=18, pady=(8, 16))
    ev_msg = ctk.CTkLabel(ev_top, text="", font=F(12), text_color="#16A34A", anchor="w")

    def load_eval(name=None):
        names = list_scripts()
        ev_menu.configure(values=names)
        name = name if name in names else (script_var.get() if script_var.get() in names else names[0])
        ev_var.set(name)
        cfg = read_eval(name)
        ev_prompt.delete("1.0", "end")
        ev_prompt.insert("1.0", cfg["prompt"])
        ev_levels.delete(0, "end")
        ev_levels.insert(0, ", ".join(cfg["levels"]))
        ev_auto.select() if cfg["auto"] else ev_auto.deselect()
        ev_model.set(next((k for k, v in EVAL_MODELS.items() if v == cfg["model"]), "Sonnet"))
        ev_msg.configure(text="" if cfg["prompt"] else "Chưa có hướng dẫn. Bấm \"Điền mẫu\" để xem ví dụ rồi sửa lại.",
                         text_color="#B45309")

    def save_eval():
        name = ev_var.get()
        if not name:
            return
        levels = [x.strip() for x in re.split(r"[,;\n]", ev_levels.get()) if x.strip()] or list(EVAL_DEFAULT_LEVELS)
        write_eval(name, {"prompt": ev_prompt.get("1.0", "end").strip(), "levels": levels,
                          "auto": bool(ev_auto.get()), "model": EVAL_MODELS.get(ev_model.get(), "sonnet")})
        ev_msg.configure(text=f"Đã lưu cách đánh giá cho \"{name}\".", text_color="#16A34A")

    def fill_example():
        if ev_prompt.get("1.0", "end").strip() and not messagebox.askyesno(
                "Ghi Âm → Text", "Thay hướng dẫn đang có bằng ví dụ mẫu?"):
            return
        ev_prompt.delete("1.0", "end")
        ev_prompt.insert("1.0", EVAL_EXAMPLE)
        ev_levels.delete(0, "end")
        ev_levels.insert(0, ", ".join(EVAL_DEFAULT_LEVELS))

    def login_claude():
        if st.get("login_proc") is not None and st["login_proc"].poll() is None:
            messagebox.showinfo("Ghi Âm → Text", "Cửa sổ đăng nhập Claude đang mở, sếp làm tiếp trong cửa sổ đó.")
            return
        try:
            proc = open_claude_login()
        except Exception as e:
            messagebox.showerror("Ghi Âm → Text", f"Không mở được đăng nhập Claude: {e}\n\n"
                                 "Cài Claude Code: mở PowerShell, chạy  irm https://claude.ai/install.ps1 | iex")
            return
        st["login_proc"] = proc
        log("Đã mở cửa sổ đăng nhập Claude.")
        messagebox.showinfo("Ghi Âm → Text", "Em đã mở cửa sổ đăng nhập Claude.\n\n"
                            "Trình duyệt sẽ mở trang đăng nhập: chọn tài khoản Claude (Max) rồi bấm Cho phép "
                            "(Authorize). Nếu cửa sổ hỏi chọn kiểu tài khoản, chọn Claude account with subscription. "
                            "Đăng nhập xong cửa sổ đen sẽ báo thành công, phần mềm tự kiểm tra lại.")

        def job():
            proc.wait()
            ok, msg = claude_status()
            q.put(("loginres", (ok, msg)))
        threading.Thread(target=job, daemon=True).start()

    def check_claude():
        ev_msg.configure(text="Đang kiểm tra Claude...", text_color=MUTED)

        def job():
            ok, msg = claude_status()
            q.put(("evmsg", (ok, msg)))
        threading.Thread(target=job, daemon=True).start()

    def eval_now():
        p = path_var.get().strip()
        if not p or not os.path.exists(out_path_for(p)):
            messagebox.showinfo("Ghi Âm → Text", "Chọn file Excel đã chuyển xong ở trang Chuyển đổi trước.")
            return
        if st["running"]:
            return
        save_eval()
        force = messagebox.askyesno("Ghi Âm → Text", "Đánh giá lại cả những khách đã có kết quả?\n\n"
                                    "Có: chạy lại tất cả.   Không: chỉ những khách chưa đánh giá.")
        stop_event.clear()
        st["running"] = True
        start_btn.configure(state="disabled")
        stop_btn.configure(state="normal")
        show("run")
        info.configure(text="Đang đánh giá bằng Claude...")

        def job():
            out = None
            try:
                it_ = find_item(p)
                out = evaluate(p, ev_var.get(), log, progress, stop_event, force=force,
                               cfg=item_eval(it_) if it_ and it_.get("eval") is not None else None)
            except Exception as e:
                log(f"LỖI đánh giá: {e}")
                q.put(("claude_err", str(e)))
            q.put(("end", out))
        st["thread"] = threading.Thread(target=job, daemon=True)
        st["thread"].start()

    ctk.CTkButton(eb, text="💾  Lưu", height=38, width=110, font=F(13, "bold"), fg_color=ACCENT,
                  hover_color=ACCENT2, command=save_eval).pack(side="left")
    ctk.CTkButton(eb, text="Điền mẫu", height=38, width=100, font=F(13), fg_color="#475569",
                  hover_color="#334155", command=fill_example).pack(side="left", padx=8)
    ctk.CTkButton(eb, text="Kiểm tra Claude", height=38, width=140, font=F(13), fg_color="#475569",
                  hover_color="#334155", command=check_claude).pack(side="left")
    ctk.CTkButton(eb, text="🔑  Đăng nhập Claude", height=38, width=170, font=F(13), fg_color="#6D28D9",
                  hover_color="#5B21B6", command=login_claude).pack(side="left", padx=8)
    ctk.CTkButton(eb, text="⭐  Đánh giá file đang chọn", height=38, width=210, font=F(13, "bold"),
                  fg_color="#16A34A", hover_color="#15803D", command=eval_now).pack(side="right")
    ev_msg.pack(fill="x", padx=18, pady=(0, 14))
    hint = card(pg)
    hint.pack(fill="x", padx=28, pady=(10, 24))
    ctk.CTkLabel(hint, text="Lần đầu trên mỗi máy: cài Claude Code rồi đăng nhập tài khoản Claude Max một lần "
                 "(mở PowerShell, gõ  claude  và làm theo hướng dẫn đăng nhập). Bấm \"Kiểm tra Claude\" để thử. "
                 "Mỗi lượt gửi khoảng 20 khách, trừ vào hạn mức của gói Max.",
                 font=F(12), text_color=MUTED, anchor="w", justify="left", wraplength=860).pack(fill="x", padx=18, pady=14)
    load_eval()
    gui_fn["load_eval"] = load_eval

    # ================================================= Hỏi tab + cột ghi âm khi thêm file
    def ask_layout(xlsx, after=None):
        try:
            info = inspect_workbook(xlsx)
        except Exception as e:
            messagebox.showerror("Ghi Âm → Text", f"Không đọc được file: {e}")
            return
        if not info:
            messagebox.showerror("Ghi Âm → Text", "File không có sheet nào.")
            return
        cur = load_layout(xlsx) or default_layout(info)
        by_name = {s["sheet"]: s for s in info}
        if cur["sheet"] not in by_name:
            cur = default_layout(info)
        W, H = 640, 690
        win = ctk.CTkToplevel(root)
        win.title("Lấy dữ liệu từ đâu?")
        root.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - W) // 2
        y = root.winfo_rooty() + (root.winfo_height() - H) // 3
        win.geometry(f"{W}x{H}+{max(x, 0)}+{max(y, 0)}")
        win.transient(root)
        win.after(150, win.grab_set)
        ctk.CTkLabel(win, text="Lấy dữ liệu từ tab nào, cột nào?", font=F(20, "bold"), anchor="w").pack(
            fill="x", padx=24, pady=(22, 2))
        ctk.CTkLabel(win, text=os.path.basename(xlsx), font=F(12), text_color=MUTED, anchor="w").pack(fill="x", padx=24)

        ctk.CTkLabel(win, text="1. Tab (sheet) chứa danh sách cuộc gọi", font=F(13, "bold"), anchor="w").pack(
            fill="x", padx=24, pady=(16, 4))
        label_of = {s["sheet"]: f"{s['sheet']}   ({s['rows']} dòng)" for s in info}
        name_of = {v: k for k, v in label_of.items()}
        sheet_var = tk.StringVar(value=label_of[cur["sheet"]])
        ctk.CTkOptionMenu(win, variable=sheet_var, values=list(label_of.values()), width=420, height=38,
                          font=F(13), dropdown_font=F(13), fg_color=ACCENT, button_color=ACCENT2,
                          command=lambda _v: fill_cols()).pack(anchor="w", padx=24)

        ctk.CTkLabel(win, text="2. Tick các cột chứa file ghi âm lời khách (mỗi cột là một bước)",
                     font=F(13, "bold"), anchor="w").pack(fill="x", padx=24, pady=(16, 2))
        ctk.CTkLabel(win, text="Cột ghi âm cả cuộc gọi thường chỉ nghe ra lời bot, vì khách nói nhỏ hơn bot nhiều.",
                     font=F(12), text_color=MUTED, anchor="w", justify="left", wraplength=580).pack(fill="x", padx=24)
        box = ctk.CTkScrollableFrame(win, fg_color=CARD, corner_radius=12)
        box.pack(fill="both", expand=True, padx=24, pady=(8, 6))
        msg = ctk.CTkLabel(win, text="", font=F(12), text_color="#B45309", anchor="w")
        msg.pack(fill="x", padx=24)
        checks = []
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=24, pady=(6, 20), side="bottom")
        FILTERS = ["Lấy tất cả cuộc gọi",
                   "Bỏ cuộc khách không trả lời tới câu thứ 2",
                   "Bỏ cuộc khách không trả lời tới câu thứ 3"]
        fbox = ctk.CTkFrame(win, fg_color="transparent")
        fbox.pack(fill="x", padx=24, pady=(4, 0), side="bottom")
        ctk.CTkLabel(fbox, text="3. Lọc khách", font=F(13, "bold"), anchor="w").pack(fill="x")
        ctk.CTkLabel(fbox, text="Khách không nghe tới câu bot hỏi thứ 2 thường không có giá trị. Các cuộc bị bỏ "
                     "không đem đi nghe, không gửi Claude, chỉ ghi \"(bỏ qua: ...)\".", font=F(12), text_color=MUTED,
                     anchor="w", justify="left", wraplength=580).pack(fill="x", pady=(0, 4))
        filt_var = tk.StringVar(value=FILTERS[min(2, max(0, int(cur.get("min_answers") or 0) - 1))]
                                if int(cur.get("min_answers") or 0) >= 2 else FILTERS[0])
        ctk.CTkOptionMenu(fbox, variable=filt_var, values=FILTERS, width=420, height=36, font=F(13),
                          dropdown_font=F(13), fg_color=ACCENT, button_color=ACCENT2).pack(anchor="w")

        def fill_cols():
            for w in box.winfo_children():
                w.destroy()
            checks.clear()
            s = by_name[name_of[sheet_var.get()]]
            chosen = set(cur["cols"]) if s["sheet"] == cur["sheet"] else set(default_layout([s])["cols"])
            link_cols = [c for c in s["cols"] if c["audio"]] or [c for c in s["cols"] if c["links"]]
            if not link_cols:
                ctk.CTkLabel(box, text="Tab này không có cột nào chứa link ghi âm. Sếp chọn tab khác.",
                             font=F(13), text_color="#B45309").pack(anchor="w", padx=10, pady=10)
            for c in link_cols:
                v = tk.BooleanVar(value=c["col"] in chosen)
                head = c["header"] or "(không có tiêu đề)"
                ctk.CTkCheckBox(box, text=f"Cột {c['letter']}  ·  {head}   —  {c['audio'] or c['links']} {'file ghi âm' if c['audio'] else 'link'}",
                                variable=v, font=F(13)).pack(anchor="w", padx=10, pady=5)
                checks.append((c["col"], v))
            msg.configure(text="")
        fill_cols()

        def ok():
            cols = [c for c, v in checks if v.get()]
            if not cols:
                msg.configure(text="Sếp tick ít nhất một cột ghi âm nhé.")
                return
            s = by_name[name_of[sheet_var.get()]]
            save_layout(xlsx, {"sheet": s["sheet"], "header_row": s["header_row"], "cols": cols,
                               "min_answers": FILTERS.index(filt_var.get()) + 1 if filt_var.get() != FILTERS[0] else 0})
            win.destroy()
            refresh_layout_lbl()
            if after:
                after()
        ctk.CTkButton(btns, text="Tiếp tục  ›", height=40, width=150, font=F(13, "bold"), fg_color=ACCENT,
                      hover_color=ACCENT2, command=ok).pack(side="right")
        ctk.CTkButton(btns, text="Hủy", height=40, width=80, font=F(13), fg_color="transparent",
                      border_width=1, text_color=("#334155", "#CBD5E1"), border_color=("#CBD5E1", "#475569"),
                      hover_color=("#E2E8F0", "#334155"), command=win.destroy).pack(side="right", padx=8)

    # ================================================= Hỏi kịch bản khi chọn file
    def ask_script(xlsx, then_start=False, after=None):
        try:
            steps_in_file = segment_names_in(xlsx)
        except Exception as e:
            messagebox.showerror("Ghi Âm → Text", f"Không đọc được file: {e}")
            return
        guess, remembered = guess_script(xlsx, steps_in_file)
        win = ctk.CTkToplevel(root)
        win.title("Chọn kịch bản")
        root.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - 600) // 2
        y = root.winfo_rooty() + (root.winfo_height() - 420) // 3
        win.geometry(f"600x{360 if after else 420}+{max(x, 0)}+{max(y, 0)}")
        win.resizable(False, False)
        win.transient(root)
        win.after(150, win.grab_set)
        ctk.CTkLabel(win, text="Kịch bản cho file này", font=F(20, "bold"), anchor="w").pack(
            fill="x", padx=24, pady=(22, 2))
        ctk.CTkLabel(win, text=os.path.basename(xlsx), font=F(12), text_color=MUTED, anchor="w").pack(fill="x", padx=24)
        ctk.CTkLabel(win, text="Các bước trong file: " + (", ".join(steps_in_file) or "không thấy"),
                     font=F(12), text_color=MUTED, anchor="w", justify="left", wraplength=510).pack(
            fill="x", padx=24, pady=(6, 14))
        names = list_scripts()
        choice = tk.StringVar(value=guess or names[0])
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=24)
        ctk.CTkOptionMenu(row, variable=choice, values=names, width=300, height=38, font=F(13),
                          dropdown_font=F(13), fg_color=ACCENT, button_color=ACCENT2,
                          command=lambda _n: ev_state()).pack(side="left")
        hint = ("Chiến dịch này lần trước dùng kịch bản trên." if remembered else
                "Kịch bản trên có các bước giống file này." if guess else
                "Chưa có kịch bản khớp với file này. Sếp nên tạo kịch bản mới.")
        ctk.CTkLabel(win, text=hint, font=F(12), text_color="#16A34A" if guess else "#B45309",
                     anchor="w").pack(fill="x", padx=24, pady=(8, 6))
        if after:
            ctk.CTkLabel(win, text="Bước tiếp theo: điền hướng dẫn để Claude đánh giá khách của file này.",
                         font=F(12), text_color=MUTED, anchor="w").pack(fill="x", padx=24, pady=(0, 10))

        def ev_state():
            pass
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=24, pady=(4, 20), side="bottom")

        def use():
            set_script(choice.get())
            win.destroy()
            if after:
                after()
            elif then_start:
                start()

        def create():
            win.destroy()
            show("script")
            name = new_script(steps_in_file)
            if name:
                set_script(name)
                if after:
                    st["pending_after"] = (name, after)
                elif then_start:
                    st["pending_start"] = name
                script_msg.configure(text="Điền câu bot hỏi và các từ khách hay nói ở từng bước, rồi bấm Lưu kịch bản."
                                     + (" Lưu xong sang bước đánh giá khách." if after else
                                        " Lưu xong phần mềm sẽ chạy luôn." if then_start else ""),
                                     text_color="#B45309")

        def edit():
            set_script(choice.get())
            win.destroy()
            show("script")
            load_script(choice.get())
            if after:
                st["pending_after"] = (choice.get(), after)
                script_msg.configure(text="Sửa xong bấm Lưu kịch bản để sang bước đánh giá khách.",
                                     text_color="#B45309")

        def skip():
            set_script(None)
            st["no_script_ok"] = True
            win.destroy()
            if after:
                after()
            elif then_start:
                start()
        ctk.CTkButton(btns, text="✓  Dùng kịch bản này", height=40, font=F(13, "bold"), fg_color=ACCENT,
                      hover_color=ACCENT2, command=use).pack(side="left")
        ctk.CTkButton(btns, text="＋ Tạo kịch bản mới", height=40, font=F(13), fg_color="#16A34A",
                      hover_color="#15803D", command=create).pack(side="left", padx=8)
        ctk.CTkButton(btns, text="Sửa", height=40, width=70, font=F(13), fg_color="#475569",
                      hover_color="#334155", command=edit).pack(side="left")
        ctk.CTkButton(btns, text="Bỏ qua", height=40, width=80, font=F(13), fg_color="transparent",
                      border_width=1, text_color=("#334155", "#CBD5E1"), border_color=("#CBD5E1", "#475569"),
                      hover_color=("#E2E8F0", "#334155"), command=skip).pack(side="right")

    # ================================================= Hướng dẫn đánh giá khách cho từng file (bước 3)
    def ask_eval(xlsx, sname, after, cur=None, rerun=None, focus_rerun=False):
        if cur is None:
            cur = read_eval(sname) if sname else norm_eval({})
        W, H = 700, 600
        win = ctk.CTkToplevel(root)
        win.title("Đánh giá khách")
        root.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - W) // 2
        y = root.winfo_rooty() + (root.winfo_height() - H) // 3
        win.geometry(f"{W}x{H}+{max(x, 0)}+{max(y, 0)}")
        win.transient(root)
        win.after(150, win.grab_set)
        ctk.CTkLabel(win, text="Claude đánh giá khách của file này thế nào?", font=F(20, "bold"), anchor="w").pack(
            fill="x", padx=24, pady=(22, 2))
        ctk.CTkLabel(win, text=os.path.basename(xlsx) + (f"   ·   kịch bản: {sname}" if sname else ""), font=F(12),
                     text_color=MUTED, anchor="w").pack(fill="x", padx=24)
        ctk.CTkLabel(win, text="Hướng dẫn cho Claude: khách thế nào là mức nào (để trống nếu không cần đánh giá)",
                     font=F(13, "bold"), anchor="w").pack(fill="x", padx=24, pady=(14, 4))
        tb_ = ctk.CTkTextbox(win, height=210, font=F(13), corner_radius=10, border_width=1,
                             border_color=("#CBD5E1", "#475569"), wrap="word")
        tb_.pack(fill="both", expand=True, padx=24)
        tb_.insert("1.0", cur["prompt"])
        lv_ = ctk.CTkFrame(win, fg_color="transparent")
        lv_.pack(fill="x", padx=24, pady=(10, 0))
        ctk.CTkLabel(lv_, text="Các mức", font=F(13, "bold")).pack(side="left")
        lev = ctk.CTkEntry(lv_, height=36, font=F(13))
        lev.pack(side="left", fill="x", expand=True, padx=(10, 12))
        lev.insert(0, ", ".join(cur["levels"]))
        mvar = tk.StringVar(value=next((k for k, v in EVAL_MODELS.items() if v == cur["model"]), "Sonnet"))
        ctk.CTkSegmentedButton(lv_, values=list(EVAL_MODELS), variable=mvar, font=F(12), height=34,
                               selected_color=ACCENT).pack(side="left")
        opt = ctk.CTkFrame(win, fg_color="transparent")
        opt.pack(fill="x", padx=24, pady=(10, 0))
        auto_v = tk.BooleanVar(value=cur["auto"])
        ctk.CTkCheckBox(opt, text="Tự chạy ngay sau khi chuyển xong", variable=auto_v, font=F(13)).pack(side="left")
        tpl_v = tk.BooleanVar(value=bool(sname) and not read_eval(sname)["prompt"].strip())
        if sname:
            ctk.CTkCheckBox(opt, text=f"Lưu làm mẫu cho kịch bản \"{sname}\"", variable=tpl_v,
                            font=F(13)).pack(side="left", padx=16)
        msg = ctk.CTkLabel(win, text="", font=F(12), text_color="#B45309", anchor="w")
        msg.pack(fill="x", padx=24, pady=(6, 0))
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=24, pady=(8, 20))

        def collect():
            levels = [x.strip() for x in lev.get().split(",") if x.strip()] or list(EVAL_DEFAULT_LEVELS)
            return {"prompt": tb_.get("1.0", "end").strip(), "levels": levels, "auto": bool(auto_v.get()),
                    "model": EVAL_MODELS.get(mvar.get(), "sonnet")}

        def ok():
            cfg = collect()
            if sname and tpl_v.get() and cfg["prompt"]:
                write_eval(sname, cfg)
            win.destroy()
            after(cfg)

        def ok_rerun():
            cfg = collect()
            if not cfg["prompt"]:
                msg.configure(text="Sếp gõ hướng dẫn đánh giá trước nhé.")
                return
            if sname and tpl_v.get():
                write_eval(sname, cfg)
            win.destroy()
            after(cfg)
            rerun(cfg)

        def example():
            if tb_.get("1.0", "end").strip() and not messagebox.askyesno(
                    "Ghi Âm → Text", "Thay nội dung đang gõ bằng mẫu?", parent=win):
                return
            tb_.delete("1.0", "end")
            tb_.insert("1.0", EVAL_EXAMPLE)

        def from_script():
            c = read_eval(sname)
            if not c["prompt"].strip():
                msg.configure(text="Kịch bản này chưa có mẫu đánh giá.")
                return
            tb_.delete("1.0", "end")
            tb_.insert("1.0", c["prompt"])
            lev.delete(0, "end")
            lev.insert(0, ", ".join(c["levels"]))
        if rerun:
            ctk.CTkButton(btns, text="🤖  Lưu và chạy lại Claude", height=40, font=F(13, "bold"),
                          fg_color="#7C3AED", hover_color="#6D28D9", command=ok_rerun).pack(side="right")
        ctk.CTkButton(btns, text="✓  Thêm vào danh sách job" if find_item(xlsx) is None else "✓  Chỉ lưu",
                      height=40, font=F(13, "bold"), fg_color=ACCENT if not rerun else "#475569",
                      hover_color=ACCENT2 if not rerun else "#334155", command=ok).pack(side="right", padx=(0, 8))
        if rerun:
            ctk.CTkLabel(win, text="Chạy lại Claude: chỉ đoán lại lời khách và phân loại lại tất cả khách theo hướng "
                         "dẫn mới (có dùng các câu sếp đã sửa), không nghe lại ghi âm.", font=F(12), text_color=MUTED,
                         anchor="w", justify="left", wraplength=640).pack(fill="x", padx=24, pady=(0, 6),
                                                                         before=btns)
        ctk.CTkButton(btns, text="Điền mẫu", height=40, width=100, font=F(13), fg_color="#475569",
                      hover_color="#334155", command=example).pack(side="left")
        if sname:
            ctk.CTkButton(btns, text="Lấy mẫu của kịch bản", height=40, width=170, font=F(13), fg_color="#475569",
                          hover_color="#334155", command=from_script).pack(side="left", padx=8)
        tb_.focus_set()


    # ================================================= Ghép máy + đồng bộ job qua n8n
    def ask_pair():
        cfg = read_sync()
        W, H = 640, 350
        win = ctk.CTkToplevel(root)
        win.title("Ghép máy")
        root.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - W) // 2
        y = root.winfo_rooty() + (root.winfo_height() - H) // 3
        win.geometry(f"{W}x{H}+{max(x, 0)}+{max(y, 0)}")
        win.resizable(False, False)
        win.transient(root)
        win.after(150, win.grab_set)
        ctk.CTkLabel(win, text="Ghép máy để đồng bộ danh sách job", font=F(20, "bold"), anchor="w").pack(
            fill="x", padx=24, pady=(22, 2))
        ctk.CTkLabel(win, text="Dán cùng một link ghép máy vào phần mềm ở mỗi máy. Các máy sẽ thấy chung danh sách job, "
                     "máy này chạy dở thì máy kia chạy tiếp được. File job cất trong Google Drive của sếp, n8n làm cổng.",
                     font=F(12), text_color=MUTED, anchor="w", justify="left", wraplength=590).pack(fill="x", padx=24)
        ctk.CTkLabel(win, text="Link ghép máy", font=F(13, "bold"), anchor="w").pack(fill="x", padx=24, pady=(16, 4))
        ent = ctk.CTkEntry(win, height=40, font=F(12), placeholder_text="https://...#mã")
        ent.pack(fill="x", padx=24)
        if cfg:
            ent.insert(0, sync_link(cfg))
        ctk.CTkLabel(win, text=f"Tên máy này: {machine_name()}", font=F(12), text_color=MUTED, anchor="w").pack(
            fill="x", padx=24, pady=(8, 0))
        msg = ctk.CTkLabel(win, text="", font=F(12), anchor="w", justify="left", wraplength=590)
        msg.pack(fill="x", padx=24, pady=(8, 0))
        btns = ctk.CTkFrame(win, fg_color="transparent")
        btns.pack(fill="x", padx=24, pady=(10, 20), side="bottom")

        def test_then(save):
            link = ent.get().strip()
            if not link:
                if save:
                    write_sync("")
                    sync_lbl.configure(text="Chưa ghép máy")
                    win.destroy()
                return
            try:
                url, key = link.split("#", 1)
            except ValueError:
                msg.configure(text="Link phải có dạng https://...#mã", text_color="#DC2626")
                return
            msg.configure(text="Đang thử kết nối...", text_color=MUTED)

            def job():
                try:
                    n = len(sync_call("list", cfg={"url": url.strip(), "key": key.strip()}, timeout=40).get("jobs", []))
                    q.put(("pairmsg", (True, f"Kết nối được. Trên n8n đang có {n} job.", save, link, win, msg)))
                except Exception as e:
                    q.put(("pairmsg", (False, f"Chưa kết nối được: {e}", False, link, win, msg)))
            threading.Thread(target=job, daemon=True).start()

        def copy():
            root.clipboard_clear()
            root.clipboard_append(ent.get().strip())
            msg.configure(text="Đã chép link. Dán vào phần mềm ở máy kia (nút Ghép máy).", text_color="#16A34A")
        ctk.CTkButton(btns, text="✓  Lưu và đồng bộ", height=40, font=F(13, "bold"), fg_color=ACCENT,
                      hover_color=ACCENT2, command=lambda: test_then(True)).pack(side="right")
        ctk.CTkButton(btns, text="Thử kết nối", height=40, width=110, font=F(13), fg_color="#475569",
                      hover_color="#334155", command=lambda: test_then(False)).pack(side="left")
        ctk.CTkButton(btns, text="Chép link", height=40, width=100, font=F(13), fg_color="#475569",
                      hover_color="#334155", command=copy).pack(side="left", padx=8)

    def sync_once():
        """Chạy trong luồng riêng: kéo job mới/đã đổi từ máy khác về, đẩy job của máy này lên."""
        if not read_sync():
            return
        with st["sync_lock"]:
            rows = {r["job_id"]: r for r in sync_call("list").get("jobs", []) if r.get("job_id")}
            local = [dict(it) for it in st["queue"]]
            ids = {it.get("job_id") for it in local}
            for it in local:
                r = rows.get(it.get("job_id"))
                if it.get("status", "").startswith("Đang"):
                    continue
                owner = lock_owner(r)
                if owner:
                    q.put(("sync_remote", (it["path"], f"🔒 {owner} đang chạy {r.get('done', 0)}/{r.get('total', 0)}")))
                    continue
                q.put(("sync_remote", (it["path"], "")))
                changed = not it.get("drive_id") or _job_mtime(it["path"]) > float(it.get("synced_mtime") or 0) + 2
                if r and int(r.get("version") or 0) > int(it.get("sync_ver") or 0) and r.get("drive_id"):
                    op = out_path_for(it["path"])
                    if changed and os.path.exists(op):
                        shutil.copy2(op, op[:-5] + "_ban_truoc_dong_bo.xlsx")
                    new = pull_job(r, it["path"], log)
                    log(f"Đồng bộ: nhận bản mới của {os.path.basename(it['path'])} từ máy {r.get('machine', '')}"
                        f" ({r.get('done', 0)}/{r.get('total', 0)} cuộc).")
                    q.put(("sync_update", (it["path"], new)))
                elif changed or (r and r.get("lock_by") == machine_name() and not st["running"]):
                    st_ = it.get("status", "Chờ")
                    push_job(it, st_, False)      # cũng để mở khóa cũ của máy này (lần trước tắt khi đang chạy)
                    q.put(("sync_fields", (it["path"], {k: it.get(k) for k in ("job_id", "drive_id", "sync_ver",
                                                                               "synced_mtime")})))
            for jid, r in rows.items():
                if jid in ids or jid in st["ignored"] or not r.get("drive_id"):
                    continue
                new = pull_job(r, None, log)
                log(f"Đồng bộ: nhận job mới {r.get('file')} từ máy {r.get('machine', '')}.")
                q.put(("sync_new", new))
        q.put(("sync_ok", time.strftime("%H:%M")))

    def sync_loop():
        while True:
            st["sync_wake"].wait(SYNC_EVERY)
            st["sync_wake"].clear()
            if st["running"] or not read_sync():
                continue
            try:
                sync_once()
            except Exception as e:
                q.put(("sync_err", str(e)))
    threading.Thread(target=sync_loop, daemon=True).start()
    if read_sync():
        sync_lbl.configure(text="Đồng bộ: đang kết nối...")
        root.after(1500, st["sync_wake"].set)
    else:
        sync_lbl.configure(text="Chưa ghép máy")

    def short_stage(t):
        m = re.match(r"Nhận diện · cuộc (\d+/\d+)", t)
        if m:
            return "Nhận diện " + m.group(1)
        m = re.match(r"Claude đánh giá · lượt (\d+/\d+)", t)
        if m:
            return "Claude lượt " + m.group(1)
        if "nạp model" in t:
            return "Nạp model..."
        if t.startswith("Đồng bộ"):
            return "Đồng bộ..."
        return t.split(" · ")[0] + "..."

    def show_stage():
        if not st.get("running") or not st.get("stage"):
            return
        el = int(time.time() - st.get("stage_t0", time.time()))
        el_s = f"{el // 60} phút {el % 60:02d} giây" if el >= 60 else f"{el} giây"
        fl = st.get("file_label", "")
        info.configure(text=(fl + "   ›   " if fl else "") + st["stage"] + f"   ({el_s})")
        p_ = st.get("stage_path")
        if p_:
            sh = short_stage(st["stage"])
            if st.get("stage_short") != (p_, sh):
                st["stage_short"] = (p_, sh)
                q.put(("qstatus", (p_, sh)))

    # ================================================= Vòng lặp nhận tin từ luồng chạy
    def poll():
        try:
            while True:
                kind, val = q.get_nowait()
                if kind == "log":
                    logbox.insert("end", time.strftime("%H:%M:%S  ") + val + "\n")
                    logbox.see("end")
                    m = re.search(r"Có (\d+) đoạn cần sếp nghe lại", val)
                    if m:
                        stat_vals["review"].configure(text=m.group(1))
                elif kind == "prog":
                    done, total, remain = val
                    prog.set(done / max(total, 1))
                    stat_vals["done"].configure(text=f"{done}/{total}")
                    stat_vals["remain"].configure(text=f"{remain / 60:.0f} phút")
                elif kind == "pairmsg":
                    ok_, text_, save_, link_, win_, msg_ = val
                    try:
                        msg_.configure(text=text_, text_color="#16A34A" if ok_ else "#DC2626")
                        if ok_ and save_:
                            write_sync(link_)
                            win_.destroy()
                            sync_lbl.configure(text="Đồng bộ: đang chạy lần đầu...")
                            st["sync_wake"].set()
                    except Exception:
                        pass
                elif kind == "sync_ok":
                    sync_lbl.configure(text=f"Đồng bộ ✓ {val}", text_color="#16A34A")
                elif kind == "sync_err":
                    sync_lbl.configure(text="Đồng bộ lỗi, sẽ thử lại", text_color="#DC2626")
                    logbox.insert("end", time.strftime("%H:%M:%S  ") + f"Đồng bộ lỗi: {val}\n")
                elif kind in ("sync_fields", "sync_remote", "sync_update"):
                    p_, d_ = val
                    it = find_item(p_)
                    if it is not None:
                        if kind == "sync_remote":
                            it["remote"] = d_
                        else:
                            it.update(d_)
                        save_queue()
                        fill_queue()
                        if kind == "sync_update" and path_var.get() == p_:
                            st["book"] = None
                            refresh_results(force=True)
                elif kind == "sync_new":
                    if not any(x.get("job_id") == val["job_id"] for x in st["queue"]):
                        st["queue"].append(val)
                        save_queue()
                        fill_queue()
                elif kind == "loginres":
                    ok_, msg_ = val
                    ev_msg.configure(text=msg_, text_color="#16A34A" if ok_ else "#DC2626")
                    log(("Đăng nhập Claude xong: " if ok_ else "Claude chưa dùng được: ") + msg_)
                    (messagebox.showinfo if ok_ else messagebox.showwarning)("Ghi Âm → Text", msg_)
                elif kind == "ui":
                    try:
                        val()
                    except Exception as e_:
                        import traceback
                        traceback.print_exc()
                        log(f"Lỗi giao diện tự động: {e_}")
                elif kind == "evmsg":
                    ok_, msg_ = val
                    ev_msg.configure(text=msg_, text_color="#16A34A" if ok_ else "#DC2626")
                elif kind == "savemsg":
                    r_msg.configure(text=val)
                    rdet_msg.configure(text=val)
                elif kind == "blocked":
                    st["save_blocked"] = True
                elif kind == "saved":
                    if st.get("save_blocked"):
                        st["save_blocked"] = False
                        r_msg.configure(text="✓ Đã lưu các câu sửa vào file.")
                    if not st["w_pending"]:
                        st["results_for"] = None if not st.get("editing") else st["results_for"]
                elif kind == "detmsg":
                    rdet_msg.configure(text=val)
                    if st.get("playing"):
                        st["playing"] = None
                        layout_buttons()
                elif kind == "played":
                    play_btn.configure(text="▶  Nghe", state="normal")
                    full_btn.configure(text="▶  Cả cuộc", state="normal")
                    play_lbl.configure(text=val + "   ·   Ctrl+Space để nghe lại")
                elif kind == "qstatus":
                    p_, s_ = val
                    it = find_item(p_)
                    if it is not None:
                        it["status"] = s_
                        save_queue()
                    fill_queue()
                elif kind == "current":
                    if path_var.get() != val:
                        path_var.set(val)
                        it = find_item(val)
                        script_var.set((it or {}).get("script") or "")
                        st["book"] = None
                    stat_vals["review"].configure(text="–")
                    fill_queue()
                    refresh_results(force=True)
                    if pages["review"].winfo_ismapped():
                        load_review(force=True)
                elif kind == "stage":
                    st["stage"], st["stage_t0"] = val, time.time()
                    show_stage()
                elif kind == "claude_err":
                    low_ = val.lower()
                    hint_ = ("\n\nClaude trên máy này chưa đăng nhập hoặc phiên đăng nhập đã hết hạn. Mở Command Prompt, "
                             "gõ  claude  rồi Enter, làm theo hướng dẫn để đăng nhập tài khoản Max, xong bấm lại "
                             "\"Chạy lại Claude\"." if any(k in low_ for k in ("oauth", "login", "log in", "expired",
                                                                             "api key", "authenticat", "đăng nhập"))
                             else "")
                    if hint_:
                        if messagebox.askyesno("Ghi Âm → Text", "Claude đánh giá bị lỗi:\n\n" + val[:300] +
                                               "\n\nClaude trên máy này chưa đăng nhập hoặc phiên đăng nhập đã "
                                               "hết hạn. Mở cửa sổ đăng nhập Claude ngay?"):
                            login_claude()
                    else:
                        messagebox.showerror("Ghi Âm → Text", "Claude đánh giá bị lỗi:\n\n" + val[:400])
                elif kind == "filelabel":
                    st["stage_path"], st["file_label"] = val
                    st["stage"], st["stage_t0"] = "bắt đầu", time.time()
                elif kind == "tray_show":
                    show_from_tray()
                elif kind == "tray_quit":
                    show_from_tray()
                    quit_app()
                elif kind == "end":
                    st["running"] = False
                    start_btn.configure(state="normal")
                    stop_btn.configure(state="disabled")
                    load_fixes()
                    fill_queue()
                    st["book"] = None
                    st["sync_wake"].set()
                    refresh_results(force=True)
                    if pages["review"].winfo_ismapped():
                        load_review(force=True)
                    if st.get("tray") is not None:
                        try:
                            st["tray"].notify("Đã dừng." if stop_event.is_set() else "Xong danh sách job.",
                                              "Ghi Âm → Text")
                        except Exception:
                            pass
                    em_ = st.pop("end_msg", None)
                    if em_:
                        info.configure(text=em_)
                    elif stop_event.is_set():
                        info.configure(text="Đã dừng. Bấm Chạy danh sách để chạy tiếp từ chỗ dở.")
                    else:
                        stat_vals["remain"].configure(text="0 phút")
                        info.configure(text="Xong danh sách job." + (" File cuối: " + os.path.normpath(val)
                                                                     if val else ""))
        except queue.Empty:
            pass
        st["tick"] = st.get("tick", 0) + 1
        if st["tick"] % 6 == 0:
            show_stage()
        if st["tick"] % 20 == 0:
            tray_tick()
        if st["tick"] % 7 == 0 and st.get("tray") is None:
            try:
                refresh_results()
                if st.get("live") and pages["review"].winfo_ismapped():
                    load_review()
            except Exception:
                pass
        root.after(150, poll)

    # ---- Chạy ẩn dưới khay hệ thống ----
    st["tray"] = None

    def tray_image():
        from PIL import Image
        try:
            if ico:
                return Image.open(ico)
        except Exception:
            pass
        return Image.new("RGB", (64, 64), "#2563EB")

    def hide_to_tray():
        try:
            import pystray
        except Exception:
            root.iconify()
            info.configure(text="Máy này chưa có thư viện khay hệ thống, đã thu nhỏ cửa sổ xuống thanh tác vụ.")
            return
        if st["tray"] is None:
            menu = pystray.Menu(
                pystray.MenuItem("Mở lại cửa sổ", lambda *_: q.put(("tray_show", None)), default=True),
                pystray.MenuItem("Tắt phần mềm", lambda *_: q.put(("tray_quit", None))))
            try:
                icon = pystray.Icon("GhiAm2Text", tray_image(), "GhiAm2Text", menu)
                threading.Thread(target=icon.run, daemon=True).start()
            except Exception as e:
                root.iconify()
                info.configure(text=f"Không tạo được biểu tượng ở khay ({e}), đã thu nhỏ cửa sổ.")
                return
            st["tray"] = icon
        root.withdraw()
        try:
            st["tray"].notify("Phần mềm vẫn chạy ở đây. Bấm đúp biểu tượng để mở lại.", "Ghi Âm → Text")
        except Exception:
            pass

    def show_from_tray():
        icon, st["tray"] = st["tray"], None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        root.deiconify()
        try:
            root.state("zoomed") if sys.platform.startswith("win") else None
        except Exception:
            pass
        root.lift()
        root.focus_force()

    def tray_tick():
        icon = st.get("tray")
        if icon is None:
            return
        try:
            t = info.cget("text")
            icon.title = ("Ghi Âm → Text — " + t)[:120]
        except Exception:
            pass

    def really_quit():
        if st["w_pending"]:
            t0 = st.setdefault("quit_wait_t0", time.time())
            if time.time() - t0 < 30:
                info.configure(text="Đang lưu nốt các câu sửa... app sẽ tự tắt.")
                root.after(300, really_quit)
                return
            if not messagebox.askyesno("Ghi Âm → Text", f"Còn {st['w_pending']} câu sửa chưa lưu được (có thể file "
                                       "kết quả đang mở trong Excel). Vẫn tắt và bỏ các câu đó?"):
                st.pop("quit_wait_t0", None)
                return
        try:
            if st.get("auto"):
                st["auto"]["stop"]()
        except Exception:
            pass
        icon, st["tray"] = st.get("tray"), None
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        try:
            stop_audio()
        except Exception:
            pass
        root.destroy()

    def quit_app():
        th = st.get("thread")
        if st.get("running") and th is not None and th.is_alive():
            stop_event.set()
            info.configure(text="Đang dừng an toàn (lưu nốt dòng đang làm)... app sẽ tự tắt.")
            t0 = time.time()

            def wait_end():
                if th.is_alive() and time.time() - t0 < 180:
                    root.after(300, wait_end)
                else:
                    really_quit()
            wait_end()
        else:
            really_quit()

    def on_close():
        running = st.get("running") and st.get("thread") is not None and st["thread"].is_alive()
        win = ctk.CTkToplevel(root)
        win.title("Ghi Âm → Text")
        try:
            root.update_idletasks()
            x = root.winfo_rootx() + max(0, (root.winfo_width() - 460) // 2)
            y = root.winfo_rooty() + max(0, (root.winfo_height() - 210) // 3)
            win.geometry(f"460x210+{x}+{y}")
        except Exception:
            win.geometry("460x210")
        win.resizable(False, False)
        win.transient(root)
        win.grab_set()
        msg = ("Phần mềm đang chạy.\n\nChạy ẩn: cửa sổ xuống khay hệ thống (góc phải dưới), vẫn chạy tiếp.\n"
               "Tắt: dừng hẳn, phần đã xong được giữ, lần sau chạy tiếp từ chỗ dở."
               if running else "Sếp muốn tắt hẳn hay ẩn xuống khay hệ thống (góc phải dưới)?")
        ctk.CTkLabel(win, text=msg, font=F(13), justify="left", wraplength=420, anchor="w").pack(
            fill="x", padx=20, pady=(18, 10))
        row_ = ctk.CTkFrame(win, fg_color="transparent")
        row_.pack(side="bottom", fill="x", padx=20, pady=16)

        def pick(what):
            win.grab_release()
            win.destroy()
            if what == "hide":
                hide_to_tray()
            elif what == "quit":
                quit_app()
        ctk.CTkButton(row_, text="⬇  Chạy ẩn", width=130, height=36, font=F(13, "bold"), fg_color=ACCENT,
                      hover_color=ACCENT2, command=lambda: pick("hide")).pack(side="left")
        ctk.CTkButton(row_, text="Tắt", width=100, height=36, font=F(13, "bold"), fg_color="#DC2626",
                      hover_color="#B91C1C", command=lambda: pick("quit")).pack(side="left", padx=10)
        ctk.CTkButton(row_, text="Huỷ", width=90, height=36, font=F(13), fg_color="transparent", border_width=1,
                      text_color=("#334155", "#E2E8F0"), command=lambda: pick(None)).pack(side="right")
        win.bind("<Escape>", lambda _e: pick(None))
        win.after(50, win.lift)

    root.protocol("WM_DELETE_WINDOW", on_close)
    try:
        import tu_dong_gui
        st["auto"] = tu_dong_gui.build(sys.modules[__name__], {
            "ctk": ctk, "tk": tk, "ttk": ttk, "messagebox": messagebox, "root": root, "page": pages["auto"],
            "side": side, "F": F, "card": card, "title": title, "q": q, "ACCENT": ACCENT, "ACCENT2": ACCENT2,
            "MUTED": MUTED, "log": lambda m: q.put(("log", m))})
    except Exception as e_:
        ctk.CTkLabel(pages["auto"], text=f"Chưa mở được trang Tự động: {e_}", font=F(13),
                     text_color="#DC2626").pack(padx=28, pady=28, anchor="w")
    gui_fn["add_files"] = add_files

    def select_job(path):
        for n, it in enumerate(st["queue"]):
            if it["path"] == path:
                show("run")
                qtree.selection_set(str(n))
                qtree.see(str(n))
                on_qselect()
                return
    gui_fn["select_job"] = select_job

    def remove_job(path, both=True):
        it = next((x for x in st["queue"] if x["path"] == path), None)
        return bool(it) and remove_item(it, both)
    gui_fn["remove_job"] = remove_job
    try:
        try:
            import giao_dien
        except ImportError:
            import tu_dong
            got = tu_dong.fill_missing_files(auto_store(), code_dir(), APP_VERSION)
            log(f"Đã lấy bù file của bản {APP_VERSION}: {', '.join(got) or 'không có'}")
            if code_dir() not in sys.path:
                sys.path.insert(0, code_dir())
            import giao_dien
        gd = giao_dien.build(sys.modules[__name__], {
            "ctk": ctk, "tk": tk, "ttk": ttk, "messagebox": messagebox, "root": root, "pages": pages,
            "show": show, "F": F, "card": card, "title": title, "q": q, "ACCENT": ACCENT, "ACCENT2": ACCENT2,
            "MUTED": MUTED, "auto": st.get("auto") or {}, "gui_fn": gui_fn, "st": st, "statusbar": statusbar,
            "nav_btns": nav_btns})
        gui_fn.update(gd)
        giao_dien.enhance_all(root, tk, ttk)
        show("overview")
    except Exception as e_:
        import traceback
        traceback.print_exc()
        ctk.CTkLabel(pages["overview"], text=f"Chưa mở được giao diện mới: {e_}", font=F(13),
                     text_color="#DC2626", wraplength=800).pack(padx=28, pady=28, anchor="w")
        show("overview")
    if "--an" in sys.argv:
        root.after(800, hide_to_tray)
    poll()
    root.mainloop()


# ----------------------------------------------------------------- Giao diện cũ (dự phòng)
def gui_basic():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title("Ghi Âm → Text")
    root.geometry("760x520")
    ico = next((x for x in (os.path.join(RES_DIR, "ghiam2text.ico"),
                            os.path.join(APP_DIR, "ghiam2text.ico")) if os.path.exists(x)), "")
    if os.name == "nt" and ico:
        try:
            root.iconbitmap(ico)
        except Exception:
            pass
    q = queue.Queue()
    stop_event = threading.Event()
    state = {"thread": None, "out": None}

    path_var = tk.StringVar()
    mode_var = tk.StringVar(value=MODELS[DEFAULT_MODE][1])
    info_var = tk.StringVar(value="Chọn file Excel xuất từ UCall rồi bấm Bắt đầu.")

    frm = ttk.Frame(root, padding=12)
    frm.pack(fill="both", expand=True)

    ttk.Label(frm, text="File Excel:").grid(row=0, column=0, sticky="w")
    ttk.Entry(frm, textvariable=path_var, width=70).grid(row=0, column=1, sticky="we", padx=6)

    def pick():
        p = filedialog.askopenfilename(filetypes=[("Excel", "*.xlsx")])
        if p:
            path_var.set(p)
    ttk.Button(frm, text="Chọn...", command=pick).grid(row=0, column=2)

    ttk.Label(frm, text="Chế độ:").grid(row=1, column=0, sticky="w", pady=8)
    ttk.Combobox(frm, textvariable=mode_var, state="readonly", width=40,
                 values=[v[1] for v in MODELS.values()]).grid(row=1, column=1, sticky="w", padx=6)

    btns = ttk.Frame(frm)
    btns.grid(row=2, column=0, columnspan=3, sticky="w")
    start_btn = ttk.Button(btns, text="Bắt đầu")
    stop_btn = ttk.Button(btns, text="Tạm dừng", state="disabled")
    open_btn = ttk.Button(btns, text="Mở thư mục kết quả", state="disabled",
                          command=lambda: state["out"] and show_in_explorer(state["out"]))
    def open_file(path, default):
        ensure_text_file(path, default)
        try:
            os.startfile(path)
        except Exception:
            messagebox.showinfo("Ghi Âm → Text", path)
    script_btn = ttk.Button(btns, text="Sửa kịch bản",
                            command=lambda: open_file(SCRIPT_FILE, DEFAULT_SCRIPT))
    fix_btn = ttk.Button(btns, text="Bảng sửa từ",
                         command=lambda: open_file(FIX_FILE, DEFAULT_FIX))
    start_btn.pack(side="left")
    stop_btn.pack(side="left", padx=6)
    open_btn.pack(side="left")
    script_btn.pack(side="left", padx=(18, 6))
    fix_btn.pack(side="left")

    bar = ttk.Progressbar(frm, mode="determinate")
    bar.grid(row=3, column=0, columnspan=3, sticky="we", pady=8)
    ttk.Label(frm, textvariable=info_var).grid(row=4, column=0, columnspan=3, sticky="w")

    logbox = tk.Text(frm, height=18, wrap="word")
    logbox.grid(row=5, column=0, columnspan=3, sticky="nsew", pady=(8, 0))
    frm.columnconfigure(1, weight=1)
    frm.rowconfigure(5, weight=1)

    def log(msg):
        q.put(("log", msg))

    def progress(done, total, remain):
        q.put(("prog", (done, total, remain)))

    def worker(path, mode):
        out = None
        try:
            out = run(path, mode, log, progress, stop_event)
        except Exception as e:
            log(f"LỖI: {e}")
        q.put(("end", out))

    def start():
        p = path_var.get().strip()
        if not p or not os.path.exists(p):
            messagebox.showwarning("Ghi Âm → Text", "Sếp chọn file Excel trước nhé.")
            return
        mode = next(k for k, v in MODELS.items() if v[1] == mode_var.get())
        stop_event.clear()
        start_btn.config(state="disabled")
        stop_btn.config(state="normal")
        state["thread"] = threading.Thread(target=worker, args=(p, mode), daemon=True)
        state["thread"].start()

    def stop():
        stop_event.set()
        info_var.set("Đang dừng sau file hiện tại...")

    start_btn.config(command=start)
    stop_btn.config(command=stop)

    def poll():
        try:
            while True:
                kind, val = q.get_nowait()
                if kind == "log":
                    logbox.insert("end", time.strftime("%H:%M:%S ") + val + "\n")
                    logbox.see("end")
                elif kind == "prog":
                    done, total, remain = val
                    bar["maximum"] = total
                    bar["value"] = done
                    info_var.set(f"Đã xong {done}/{total}, còn khoảng {remain / 60:.0f} phút.")
                elif kind == "end":
                    start_btn.config(state="normal")
                    stop_btn.config(state="disabled")
                    if val and os.path.exists(val):
                        state["out"] = val
                        open_btn.config(state="normal")
                        info_var.set("File kết quả: " + os.path.normpath(val))
                        if not stop_event.is_set():
                            show_in_explorer(val)
                            messagebox.showinfo(
                                "Ghi Âm → Text",
                                "Xong! File kết quả nằm ở:\n\n" + os.path.normpath(val)
                                + "\n\nEm đã mở thư mục và chọn sẵn file đó.")
        except queue.Empty:
            pass
        root.after(200, poll)

    poll()
    root.mainloop()


def main():
    ap = argparse.ArgumentParser(description="Chuyển ghi âm trong Excel UCall thành text")
    ap.add_argument("excel", nargs="?", help="đường dẫn file .xlsx (bỏ trống để mở giao diện)")
    ap.add_argument("--che-do", choices=list(MODELS), default=DEFAULT_MODE)
    ap.add_argument("--an", action="store_true", help="mở ẩn dưới khay (khi tự mở cùng Windows)")
    a = ap.parse_args()
    if not a.excel:
        gui()
        return
    stop_event = threading.Event()

    def progress(done, total, remain):
        pass
    try:
        run(a.excel, a.che_do, lambda m: print(m, flush=True), progress, stop_event)
    except KeyboardInterrupt:
        print("Đã dừng.")


if __name__ == "__main__":
    main()
