# -*- coding: utf-8 -*-
"""Phân tích do_bia_ketqua.csv: so Whisper với UCall (cột E), thử các ngưỡng lọc câu bịa.
Chạy: python phan_tich_bia.py <csv>"""
import csv, re, sys, itertools
from difflib import SequenceMatcher

rows = list(csv.DictReader(open(sys.argv[1], encoding="utf-8-sig")))
SIL = {"", "im lặng", "không nhận diện được"}

def norm(s):
    s = re.sub(r"\b(unk)\b", " ", s.lower())
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s)).strip()

def f(x, d=0.0):
    try: return float(x)
    except: return d

data = []
for r in rows:
    e, w = norm(r["ucall"]), norm(r["whisper_raw"])
    data.append(dict(row=r["row"], step=r["step"], e=e, w=w, e_real=e not in SIL,
                     sim=SequenceMatcher(None, e, w).ratio() if e and w else 0.0,
                     dur=f(r["dur"], 1), rms=f(r["rms_db"], -99), ns=f(r["max_no_speech"]),
                     lp=f(r["min_logprob"]), cr=f(r["max_compression"]),
                     nw=len(w.split()), wps=f(r["words_per_sec"])))

def hallu(d):
    if not d["w"]: return False
    if not d["e_real"]: return d["nw"] >= 3
    return d["sim"] < 0.25 and d["nw"] > len(d["e"].split()) + 3

def kept(d, ns, lp, wps, rms, cr=2.4):
    if d["rms"] < rms or not d["w"]: return False
    if d["ns"] > ns or d["lp"] < lp or d["cr"] > cr: return False
    if d["nw"] > max(5, d["dur"] * wps): return False
    return True

E = [d for d in data if d["e_real"]]
print(f"Tổng đoạn: {len(data)}; UCall có lời khách thật: {len(E)}; UCall im lặng/không nhận diện: {len(data)-len(E)}")
for lo, hi, lab in [(0.6, 9, "giống >=0.6"), (0.3, 0.6, "0.3-0.6"), (-1, 0.3, "<0.3")]:
    print(f"  Whisper KHÔNG lọc, {lab}: {sum(lo <= d['sim'] < hi for d in E)}")
print(f"Câu bịa (theo định nghĩa) khi không lọc: {sum(hallu(d) for d in data)}")

def report(name, ns, lp, wps, rms):
    k = [d for d in data if kept(d, ns, lp, wps, rms)]
    good = sum(1 for d in E if kept(d, ns, lp, wps, rms) and d["sim"] >= 0.5)
    lost = sum(1 for d in E if not kept(d, ns, lp, wps, rms) and d["sim"] >= 0.5)
    hal = sum(1 for d in k if hallu(d))
    print(f"{name}: giữ {len(k)} đoạn | đúng(>=0.5) giữ {good}, đúng mà bị lọc mất {lost} | câu bịa lọt {hal}")
    return good, lost, hal

print("\n== Bộ lọc v2 hiện tại ==")
report("v2 (ns0.5 lp-1.0 wps6 rms-50)", 0.5, -1.0, 6, -50)

print("\n== Thử ngưỡng (top 10 theo điểm = đúng - 3*bịa) ==")
res = []
for ns, lp, wps, rms in itertools.product([0.2, 0.3, 0.4, 0.5, 0.6], [-0.5, -0.6, -0.7, -0.8, -1.0],
                                          [3, 4, 5, 6], [-50, -45, -42, -40, -38]):
    k = [d for d in data if kept(d, ns, lp, wps, rms)]
    good = sum(1 for d in E if kept(d, ns, lp, wps, rms) and d["sim"] >= 0.5)
    hal = sum(1 for d in k if hallu(d))
    res.append((good - 3 * hal, good, hal, ns, lp, wps, rms))
for s, good, hal, ns, lp, wps, rms in sorted(res, reverse=True)[:10]:
    print(f"ns<={ns} lp>={lp} wps<={wps} rms>={rms}: đúng giữ {good}, bịa lọt {hal}")

print("\n== 20 câu bịa khi không lọc, kèm số liệu ==")
for d in [d for d in data if hallu(d)][:20]:
    print(f"dòng {d['row']} {d['step']}: E='{d['e']}' | W='{d['w'][:70]}' | dur {d['dur']} rms {d['rms']} ns {d['ns']} lp {d['lp']} cr {d['cr']} wps {d['wps']}")
print("\n== 10 đoạn UCall có lời mà Whisper lệch nhiều nhất (không phải bịa) ==")
for d in sorted([d for d in E if not hallu(d)], key=lambda d: d["sim"])[:10]:
    print(f"dòng {d['row']} {d['step']}: E='{d['e']}' | W='{d['w'][:70]}' | sim {d['sim']:.2f} rms {d['rms']} ns {d['ns']} lp {d['lp']}")
