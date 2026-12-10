# -*- coding: utf-8 -*-
"""Đo câu bịa: chuyển mọi đoạn lời khách KHÔNG lọc, ghi số liệu từng đoạn + text UCall (cột E) ra CSV.
Chạy: python do_bia.py <file excel UCall> <thư mục models> <file csv ra>"""
import csv, os, re, sys, tempfile
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ghiam2text as g
import openpyxl
from faster_whisper import WhisperModel

xlsx, model_dir, out_csv = sys.argv[1:4]
model = WhisperModel("qbsmlabs/PhoWhisper-medium", device="cpu", compute_type="int8",
                     cpu_threads=max(1, min(6, (os.cpu_count() or 4) // 2)), download_root=model_dir)
wb = openpyxl.load_workbook(xlsx)
ws, link_col, hr = g.find_sheet_and_column(wb)
seg_cols = g.find_segment_columns(ws, hr)
e_col = next(c.column for c in ws[hr] if c.value == "Nhận diện đầy đủ")
tmp = tempfile.mkdtemp()
f = open(out_csv, "w", encoding="utf-8-sig", newline="")
w = csv.writer(f)
w.writerow(["row", "step", "ucall", "dur", "rms_db", "n_seg", "max_no_speech", "min_logprob",
            "avg_logprob", "max_compression", "words", "words_per_sec", "whisper_raw"])
for r in range(hr + 1, ws.max_row + 1):
    if not g.extract_url(ws.cell(r, link_col)):
        continue
    e = str(ws.cell(r, e_col).value or "")
    e_map = {}
    for line in e.splitlines():
        parts = line.split(":", 2)
        if len(parts) == 3:
            e_map[parts[0].strip()] = parts[2].strip()
    for col, name in seg_cols:
        url = g.extract_url(ws.cell(r, col))
        if not url:
            continue
        p = os.path.join(tmp, "s.wav")
        try:
            g.download(url, p)
            a = g.decode_audio(p)
        except Exception as ex:
            w.writerow([r, name, e_map.get(name, ""), "", "", "", "", "", "", "", "", "", f"LỖI {ex}"])
            continue
        dur = len(a) / 16000
        rms = 20 * np.log10(np.sqrt(np.mean(a ** 2)) + 1e-9)
        a = a / (float(np.max(np.abs(a))) or 1.0) * 0.9
        pad = np.zeros(4800, dtype=np.float32)
        segs, _ = model.transcribe(np.concatenate([pad, a, pad]).astype(np.float32), language="vi",
                                   beam_size=5, vad_filter=False, temperature=0.0,
                                   condition_on_previous_text=False)
        segs = list(segs)
        text = " ".join(s.text.strip() for s in segs).strip()
        nw = len(text.split())
        w.writerow([r, name, e_map.get(name, ""), round(dur, 2), round(rms, 1), len(segs),
                    round(max((s.no_speech_prob for s in segs), default=0), 3),
                    round(min((s.avg_logprob for s in segs), default=0), 3),
                    round(float(np.mean([s.avg_logprob for s in segs])) if segs else 0, 3),
                    round(max((s.compression_ratio for s in segs), default=0), 2),
                    nw, round(nw / dur, 2) if dur else "", text])
        f.flush()
        print(r, name, "|", e_map.get(name, ""), "|", text, flush=True)
f.close()
print("XONG", out_csv)
