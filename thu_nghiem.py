# -*- coding: utf-8 -*-
"""Thử nghiệm: vì sao lời khách bị rớt. So sánh nhiều cách chuyển trên vài cuộc gọi mẫu.
Chạy: .venv\\Scripts\\python.exe thu_nghiem.py <file excel gốc> <thư mục models> [số cuộc]
Kết quả ghi ra thu_nghiem_ketqua.txt cạnh script."""
import os, sys, json, tempfile
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ghiam2text as g
import openpyxl, av
from faster_whisper import WhisperModel

xlsx, model_dir = sys.argv[1], sys.argv[2]
N = int(sys.argv[3]) if len(sys.argv) > 3 else 6
out = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "thu_nghiem_ketqua.txt"), "w", encoding="utf-8")
def P(*a):
    s = " ".join(str(x) for x in a); print(s, flush=True); out.write(s + "\n"); out.flush()

def decode_channels(path, rate=16000):
    """Trả về (list mảng float theo từng kênh ở 16 kHz, số kênh gốc, sample rate gốc)."""
    with av.open(path) as c:
        st = c.streams.audio[0]
        nch, sr = st.codec_context.channels, st.codec_context.sample_rate
    layout = "stereo" if nch >= 2 else "mono"
    rs = av.audio.resampler.AudioResampler(format="s16p", layout=layout, rate=rate)
    chunks = []
    with av.open(path) as c:
        for fr in c.decode(audio=0):
            fr.pts = None
            for f in rs.resample(fr): chunks.append(f.to_ndarray())
        for f in rs.resample(None): chunks.append(f.to_ndarray())
    a = np.concatenate(chunks, axis=1).astype(np.float32) / 32768.0
    return [a[i] for i in range(a.shape[0])], nch, sr

def db(x):
    return round(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9), 1)

def norm(x, peak=0.9):
    m = np.max(np.abs(x)) or 1.0
    return (x / m * peak).astype(np.float32)

def tx(model, audio, vad, vad_params=None):
    kw = dict(language="vi", beam_size=5, condition_on_previous_text=False, vad_filter=vad)
    if vad and vad_params: kw["vad_parameters"] = vad_params
    segs, info = model.transcribe(audio, **kw)
    return " | ".join(f"[{s.start:.1f}-{s.end:.1f}] {s.text.strip()}" for s in segs)

P("Nạp model...")
model = WhisperModel("qbsmlabs/PhoWhisper-medium", device="cpu", compute_type="int8",
                     cpu_threads=6, download_root=model_dir)
wb = openpyxl.load_workbook(xlsx)
ws, link_col, hr = g.find_sheet_and_column(wb)
seg_cols = [c.column for c in ws[hr] if isinstance(c.value, str) and c.value.startswith("Nhận diện ") and c.value != "Nhận diện đầy đủ"]
tmp = tempfile.mkdtemp()
done = 0
for r in range(hr + 1, ws.max_row + 1):
    url = g.extract_url(ws.cell(r, link_col))
    if not url: continue
    done += 1
    if done > N: break
    P("\n" + "=" * 70)
    P(f"DÒNG {r} | bot nhận diện: {ws.cell(r, link_col + 1).value!r}")
    f = os.path.join(tmp, f"{r}.wav"); g.download(url, f)
    chans, nch, sr = decode_channels(f)
    P(f"Kênh gốc: {nch}, sample rate gốc: {sr}, dài {len(chans[0])/16000:.1f}s, mức âm từng kênh (dB): {[db(c) for c in chans]}")
    mono = np.mean(np.stack(chans), axis=0).astype(np.float32)
    P("A) Hiện tại (mono, lọc im lặng VAD):", tx(model, mono, True))
    P("B) Mono tăng âm, KHÔNG VAD:", tx(model, norm(mono), False))
    P("C) Mono tăng âm, VAD nhạy (threshold 0.2):", tx(model, norm(mono), True, {"threshold": 0.2, "min_silence_duration_ms": 300, "speech_pad_ms": 300}))
    if nch >= 2:
        for i, ch in enumerate(chans):
            P(f"D{i}) Riêng kênh {i}, tăng âm, KHÔNG VAD:", tx(model, norm(ch), False))
    segtexts = []
    for c in seg_cols:
        su = g.extract_url(ws.cell(r, c))
        if not su: continue
        sf = os.path.join(tmp, f"{r}_{c}.wav"); g.download(su, sf)
        sch, _, _ = decode_channels(sf)
        sm = np.mean(np.stack(sch), axis=0).astype(np.float32)
        segtexts.append(f"{ws.cell(hr, c).value}: {tx(model, norm(sm), False)}  (dB {db(sm)})")
    P("E) Từng đoạn lời khách (cột L–P), tăng âm, KHÔNG VAD:")
    for s in segtexts: P("   ", s)
P("\nXONG")
