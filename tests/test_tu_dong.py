# -*- coding: utf-8 -*-
"""Thử chế độ tự động với kho giả (giống luật version của workflow n8n). Chạy: python -m pytest tests"""
import json
import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tu_dong as T


class FakeN8n:
    """Giả workflow "GhiAm2Text - Tự động": call_put/kv_put chỉ thắng khi version khớp."""

    def __init__(self):
        self.calls, self.kv, self.sheet = {}, {}, {}
        self.mu = threading.Lock()
        self.fail_crm = False

    def __call__(self, action, body):
        with self.mu:
            now = T.now_iso()
            if action == "calls_list":
                since = body.get("since") or "9999"
                return {"ok": True, "now": now, "calls": [dict(r) for r in self.calls.values()
                                                           if r["status"] != T.S_DONE or r["updated_at"] > since]}
            if action == "call_put":
                row, exp = body["row"], int(body["expect_version"])
                cur = self.calls.get(row["call_id"])
                if (exp == 0 and cur) or (exp and (not cur or cur["version"] != exp)):
                    return {"ok": True, "won": False}
                self.calls[row["call_id"]] = dict(row, version=exp + 1, updated_at=now)
                return {"ok": True, "won": True, "version": exp + 1}
            if action == "kv_list":
                return {"ok": True, "items": [dict(key=k, value=v, version=n) for k, (v, n) in self.kv.items()]}
            if action == "kv_put":
                k, exp = body["k"], int(body["expect_version"])
                cur = self.kv.get(k)
                if (exp == 0 and cur) or (exp and (not cur or cur[1] != exp)):
                    return {"ok": True, "won": False}
                self.kv[k] = (body["value"], exp + 1)
                return {"ok": True, "won": True, "version": exp + 1}
            if action == "calls_delete":
                ids = [k for k, r in self.calls.items() if r["campaign_id"] == body["campaign_id"]]
                for k in ids:
                    del self.calls[k]
                return {"ok": True, "deleted": len(ids)}
            if action == "crm_write":
                if self.fail_crm:
                    raise RuntimeError("Google lỗi")
                for r in body["rows"]:
                    self.sheet[r["SoDienThoai"]] = r
                return {"ok": True, "written": len(body["rows"])}
        raise RuntimeError(action)


CAMP = {"c1": {"name": "Voucher", "enabled": True, "sheet_id": "S", "tab": "Leads",
               "campaign_code": "VCV", "campaign_label": "Voucher_Vinhomes"}}


def make_calls(n):
    return [{"call_id": f"id{i}", "phone": f"8490000000{i}", "name": f"Khách {i}", "called_at": f"2026-12-11 0{i}",
             "duration": 20, "full_url": "u", "steps": [{"name": "Trả lời 1", "url": f"a{i}"},
                                                         {"name": "Nhu cầu", "url": f"b{i}"}]} for i in range(n)]


def hooks(heard_log, flag_phone=None):
    def hear(call, camp):
        heard_log.append(call["call_id"])
        flag = "nghi bịa câu" if call["data"]["phone"] == flag_phone else None
        return {"heard": {s["name"]: {"text": "giá bao nhiêu", "flag": flag} for s in call["data"]["steps"]}}

    def score(calls, camp):
        return {c["call_id"]: {"score": 2, "reason": "hỏi giá", "guess": {"Trả lời 1": "giá bao nhiêu em"}}
                for c in calls}
    return {"hear": hear, "score": score, "robot": lambda camp, moc: (make_calls(5), "2026-12-11T10:00:00"), "log": lambda m: None}


def setup_store():
    fake = FakeN8n()
    fake.kv["campaigns"] = (json.dumps(CAMP), 1)
    return fake


def drain(engines, limit=200):
    for _ in range(limit):
        did = False
        for e in engines:
            e.refresh()
            did = e.step() or did
        if not did:
            return


def test_two_machines_no_duplicate_work():
    fake = setup_store()
    log = []
    a = T.Engine(T.Store(fake), "A", hooks(log))
    b = T.Engine(T.Store(fake), "B", hooks(log))
    drain([a, b])
    assert sorted(log) == sorted(f"id{i}" for i in range(5))        # mỗi cuộc nghe đúng 1 lần
    assert all(r["status"] == T.S_DONE for r in fake.calls.values())
    assert len(fake.sheet) == 5
    row = fake.sheet["84900000000"]
    assert row["ChatLuongKhach"] == "2" and row["CampaignID"] == "VCV"
    assert row["Ten"].startswith("Trả lời 1: giá bao nhiêu em")      # dùng câu Claude đoán
    # chạy lại robot: không sinh cuộc trùng
    fake.kv["robot"] = (json.dumps({"at": 0}), fake.kv["robot"][1])
    drain([a, b])
    assert len(fake.calls) == 5 and len(log) == 5


def test_hold_for_review_then_fix_pushes():
    fake = setup_store()
    log = []
    a = T.Engine(T.Store(fake), "A", hooks(log, flag_phone="84900000001"))
    drain([a])
    held = fake.calls["id1"]
    assert held["status"] == T.S_REVIEW and "84900000001" not in fake.sheet
    assert len(fake.sheet) == 4
    a.refresh()
    assert a.save_review("id1", {"Trả lời 1": "để anh xem đã"})
    drain([a])
    assert fake.calls["id1"]["status"] == T.S_DONE
    assert "để anh xem đã" in fake.sheet["84900000001"]["Ten"]


def test_stale_lock_taken_over():
    fake = setup_store()
    log = []
    clock = [1_000_000.0]
    a = T.Engine(T.Store(fake), "A", hooks(log), clock=lambda: clock[0])
    a.refresh()
    a.run_robot()
    # máy A nhận nghe rồi "chết"
    a.refresh()
    r = a.cache["id0"]
    assert a._save(r, T.S_HEARING, lock=True)
    fake.calls["id0"]["lock_at"] = T.now_iso(clock[0] - T.LOCK_STALE - 5)
    b = T.Engine(T.Store(fake), "B", hooks(log))
    drain([b])
    assert fake.calls["id0"]["status"] == T.S_DONE


def test_crm_error_retries_later():
    fake = setup_store()
    fake.fail_crm = True
    a = T.Engine(T.Store(fake), "A", hooks([]))
    drain([a])
    assert all(r["status"] == T.S_ERR_PUSH for r in fake.calls.values())
    fake.fail_crm = False
    for r in fake.calls.values():
        d = json.loads(r["data"]); d["retry_at"] = 0; r["data"] = json.dumps(d)
    drain([a])
    assert all(r["status"] == T.S_DONE for r in fake.calls.values())


def test_parse_score_output_and_excel():
    out = T.parse_score_output('xx {"ket_qua":[{"ma":"id1","doan":{"A":"có [sếp đã sửa]"},"diem":3,'
                               '"ly_do":"muốn mua","chac":false}]}')
    assert out["id1"]["score"] == 3 and out["id1"]["unsure"] and out["id1"]["guess"]["A"] == "có"
    p = "/tmp/xl/a.xlsx"
    if os.path.exists(p):
        calls = T.parse_ucall_excel(p, "c1")
        assert calls and calls[0]["phone"] == "84904734688"
        assert calls[0]["steps"][0]["name"] == "Trả lời 1" and calls[0]["steps"][0]["url"].startswith("https://")
        assert len({c["call_id"] for c in calls}) == len(calls)


def test_norm_phone():
    assert T.norm_phone("+84 904 734 688") == "84904734688"
    assert T.norm_phone("0904734688") == "84904734688"


def test_row_to_call_ucall_json():
    import robot_ucall
    r = {"id": "u1", "phone_number": "+84900000123", "contact_name": "nguyễn văn a", "start_at": "2026-11-26T11:13:24.8",
         "duration": 36.0, "record": "https://x/full.wav",
         "call_results": {"b1": {"name": "Trả lời 1", "text": "có giá chưa", "audio": "https://x/1.wav"},
                          "b2": {"name": "Nhu cầu", "text": "", "audio": "https://x/2.wav"},
                          "b3": {"name": "Kết thúc", "text": "ừ"}}}
    c = robot_ucall.row_to_call(r)
    assert [s["name"] for s in c["steps"]] == ["Trả lời 1", "Nhu cầu"]
    assert c["steps"][0]["url"] == "https://x/1.wav" and c["steps"][0]["ucall_text"] == "có giá chưa"
    assert c["full_url"] == "https://x/full.wav" and c["duration"] == 36.0
    assert T.norm_phone(c["phone"]) == "84900000123"


def test_rules_score_zero_not_pushed_and_custom_rules():
    fake = setup_store()
    fake.kv["rules"] = (json.dumps({"zero_long_pct": 0}), 1)
    log = []
    h = hooks(log)
    h["score"] = lambda calls, camp: {c["call_id"]: {"score": int(c["call_id"][-1]) % 4, "reason": "x"} for c in calls}
    a = T.Engine(T.Store(fake), "A", h)
    drain([a])
    # id0 (0 điểm) và id4 (0 điểm) không lên Sheet, vẫn kết thúc
    assert set(fake.sheet) == {"84900000001", "84900000002", "84900000003"}
    assert fake.calls["id0"]["status"] == T.S_DONE and T.Store(fake).calls(None)[0] is not None
    d0 = fake.calls["id0"]["data"]
    assert (json.loads(d0) if isinstance(d0, str) else d0)["skipped"]
    # quy tắc chung: chỉ đẩy điểm 3, không ghi lời khách
    fake2 = setup_store()
    fake2.kv["rules"] = (json.dumps({"push_scores": [3], "write_answers": False, "zero_long_pct": 0}), 1)
    b = T.Engine(T.Store(fake2), "B", h)
    drain([b])
    assert set(fake2.sheet) == {"84900000003"} and "Ten" not in fake2.sheet["84900000003"]


def test_act_on_calls():
    fake = setup_store()
    log = []
    a = T.Engine(T.Store(fake), "A", hooks(log))
    drain([a])
    store = T.Store(fake)
    rows, _ = store.calls("0000")
    assert len(rows) == 5
    ok, bad = T.act_on_calls(store, rows[:2], "rescore")
    assert ok == 2 and fake.calls[rows[0]["call_id"]]["status"] == T.S_HEARD
    drain([a])
    assert all(r["status"] == T.S_DONE for r in fake.calls.values())
    rows, _ = store.calls("0000")
    ok, bad = T.act_on_calls(store, rows, "retry")
    assert ok == 0 and bad == 5
    ok, _ = T.act_on_calls(store, rows[:1], "review")
    assert ok == 1 and fake.calls[rows[0]["call_id"]]["status"] == T.S_REVIEW


def test_fill_missing_files(tmp_path):
    import hashlib
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in T.APP_FILES:
            z.writestr(n, f"X = '{n}'\n")
    data = buf.getvalue()

    class S:
        def kv(self):
            return {"release": ({"version": "13.0", "drive_id": "d", "sha256": hashlib.sha256(data).hexdigest()}, 5)}

        def file(self, _id):
            return data
    for n in T.APP_FILES:
        if n != "giao_dien.py":
            (tmp_path / n).write_text("cu")
    assert T.fill_missing_files(S(), str(tmp_path), "13.0") == ["giao_dien.py"]
    assert (tmp_path / "giao_dien.py").read_text() == "X = 'giao_dien.py'\n"
    assert (tmp_path / "ghiam2text.py").read_text() == "cu"
    assert T.fill_missing_files(S(), str(tmp_path), "13.0") == []


def test_delete_campaign():
    fake = FakeN8n()
    st = T.Store(fake)
    st.kv_put("campaigns", {"a": {"name": "A"}, "b": {"name": "B"}}, 0)
    for i, cid in enumerate("aab"):
        st.put({"call_id": f"x{i}", "campaign_id": cid, "status": T.S_REVIEW, "data": {}}, 0)
    assert T.delete_campaign(st, "a", False, now="2026-11-01T00:00:00Z") == 0
    v = st.kv()["campaigns"][0]
    assert v["a"]["deleted"] and v["a"]["enabled"] is False and len(fake.calls) == 3
    e = T.Engine(st, "M", {})
    e.kv = st.kv()
    assert list(e.campaigns()) == ["b"]
    assert T.purge_deleted_campaigns(st, now=T.parse_iso("2026-12-12T00:00:00Z")) == ["a"]
    assert "a" not in st.kv()["campaigns"][0] and len(fake.calls) == 1
    assert T.delete_campaign(st, "b", True) == 1 and not fake.calls


def test_zero_long_call_held_for_review_and_bulk_score():
    fake = setup_store()
    log = []
    h = hooks(log)
    h["score"] = lambda calls, camp: {c["call_id"]: {"score": 0, "reason": "x"} for c in calls}
    a = T.Engine(T.Store(fake), "A", h)
    drain([a])
    st = {k: r["status"] for k, r in fake.calls.items()}
    # mọi cuộc dài bằng nhau (= 100% cuộc dài nhất) nên 0 điểm vẫn vào hàng chờ nghe
    assert set(st.values()) == {T.S_REVIEW}
    d = fake.calls["id0"]["data"]
    assert "0 điểm nhưng gọi" in (json.loads(d) if isinstance(d, str) else d)["hold_reason"]
    store = T.Store(fake)
    rows = [r for r in store.calls("0000")[0] if r["call_id"] in ("id1", "id2")]
    assert T.act_on_calls(store, rows[:1], "score0")[0] == 1
    assert T.act_on_calls(store, rows[1:], "score2")[0] == 1
    drain([a])
    assert fake.calls["id1"]["status"] == T.S_DONE and "84900000001" not in fake.sheet
    assert fake.calls["id2"]["status"] == T.S_DONE and fake.sheet["84900000002"]["ChatLuongKhach"] in (2, "2")


def test_bulk_score0_marks_skip_at_once_with_progress():
    fake = setup_store()
    log = []
    h = hooks(log)
    h["score"] = lambda calls, camp: {c["call_id"]: {"score": 0, "reason": "x"} for c in calls}
    drain([T.Engine(T.Store(fake), "A", h)])
    store = T.Store(fake)
    rows = store.calls("0000")[0]
    assert len(rows) >= 3
    seen = []
    ok, bad = T.act_on_calls(store, rows, "score0", rules_of=lambda cid: T.camp_rules({}, {}),
                             progress=lambda n, t: seen.append((n, t)))
    assert ok == len(rows) and bad == 0
    assert sorted(seen)[-1] == (len(rows), len(rows))
    for r in store.calls("0000")[0]:
        d = r["data"] if isinstance(r["data"], dict) else json.loads(r["data"])
        assert r["status"] == T.S_DONE and d["skipped"] and d["score"] == 0


def test_learning_samples_examples_log_and_rules():
    fake = setup_store()
    log = []
    h = hooks(log)
    h["score"] = lambda calls, camp: {c["call_id"]: {"score": 1, "reason": "x"} for c in calls}
    a = T.Engine(T.Store(fake), "A", h)
    drain([a])
    store = T.Store(fake)
    rows = store.calls("0000")[0]
    r0 = rows[0]
    d0 = r0["data"] if isinstance(r0["data"], dict) else json.loads(r0["data"])
    assert d0["ai_score"] == 1
    # sếp đặt 0 điểm -> mẫu điểm (Claude 1 -> sếp 0)
    T.act_on_calls(store, [r0], "score0")
    learn = store.kv()[T.LEARN_KEY][0]
    sm = [s for s in learn["samples"] if s["kind"] == "score"]
    assert len(sm) == 1 and sm[0]["ai"] == 1 and sm[0]["fixed"] == 0
    # sếp sửa câu -> mẫu câu, sửa lại lần nữa không đếm 2 lần
    r1 = dict(rows[1], data=rows[1]["data"] if isinstance(rows[1]["data"], dict) else json.loads(rows[1]["data"]))
    step = r1["data"]["steps"][0]["name"]
    r1["data"]["heard"] = {step: {"text": "con hộ chung cư"}}
    T.add_samples(store, T.text_samples(r1, {step: "căn hộ chung cư"}))
    T.add_samples(store, T.text_samples(r1, {step: "căn hộ chung cư ạ"}))
    learn = store.kv()[T.LEARN_KEY][0]
    st = T.learn_stats(learn)
    assert st["tot"]["text_n"] == 1 and st["tot"]["score_n"] == 1 and st["tot"]["score_ok"] == 0
    assert st["matrix"][1][0] == 1
    text, score = T.pick_examples(learn, r1["campaign_id"])
    lines, ref = T.example_lines(text, score, [{"id": "R1", "text": "con hộ là căn hộ"}])
    assert "#T1" in ref and "R1" in ref and any("căn hộ" in l for l in lines)
    sysmsg = T.build_score_system({}, examples=lines)
    assert "ap_dung" in sysmsg
    out = T.parse_score_output('{"ket_qua": [{"ma": "c1", "diem": 2, "ly_do": "a", "doan": {}, '
                               '"ap_dung": [{"mau": "#T1", "buoc": "Nhu cầu", "truoc": "con hộ", "sau": "căn hộ", '
                               '"vi_sao": "sếp đã sửa"}]}]}')
    ent = T.log_entries({"call_id": "c1", "campaign_id": "x", "data": {}}, out["c1"]["applied"], ref)
    assert ent and ent[0]["used"][0]["code"] == "#T1"
    T.add_log(store, ent)
    assert len(store.kv()[T.LOG_KEY][0]["items"]) == 1
    # rút quy luật
    got = T.update_rules(store, lambda p: '{"quy_luat": [{"noi_dung": "con hộ là căn hộ", "mau": ["a"]}]}', force=True)
    assert got is None or got["rules"][0]["text"] == "con hộ là căn hộ"


def test_engine_writes_learn_log_from_ref():
    fake = setup_store()
    log = []
    h = hooks(log)
    ref = {"#T1": {"kind": "text", "id": "x:Nhu cầu", "step": "Nhu cầu", "heard": "con hộ", "fixed": "căn hộ"}}
    h["score"] = lambda calls, camp: dict({c["call_id"]: {"score": 2, "reason": "x", "applied": [
        {"mau": "#T1", "buoc": "Nhu cầu", "truoc": "con hộ", "sau": "căn hộ", "vi_sao": "mẫu"}]} for c in calls},
        __ref__=ref)
    drain([T.Engine(T.Store(fake), "A", h)])
    items = T.Store(fake).kv()[T.LOG_KEY][0]["items"]
    assert items and items[0]["after"] == "căn hộ"
