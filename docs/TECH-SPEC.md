# TECH-SPEC — GhiAm2Text tự động (v0.1, bản nháp chờ duyệt)

## 1. Kiến trúc tổng thể

```
 UCall API ──(n8n hỏi mỗi 30 phút)──► n8n "Điều phối"
                                        │  Data Table: Chiến dịch, Cuộc gọi, Cấu hình
                                        │  webhook /ghiam2text-auto (máy gọi vào)
            ┌───────────────────────────┴───────────────────────────┐
     Máy công ty (app chạy ẩn)                              Máy nhà S9 (app chạy ẩn)
     nhận cuộc → tải đoạn → Whisper → Claude Max            như máy công ty
            └──────────── gửi kết quả về n8n ───────────────────────┘
                                        │
                     n8n đẩy lên link CRM của chiến dịch (thử lại khi lỗi)
```

Nguyên tắc: **n8n giữ sự thật**. Hàng chờ, trạng thái, cấu hình chiến dịch và dữ liệu học đều nằm trên n8n. Máy chỉ giữ bản sao để chạy và để nghe lại, nên "2 máy luôn đồng nhất" là nhờ cùng đọc một nguồn. Việc Whisper và Claude Max chạy trên máy (theo quyết định 1 và 4).

### Module
| Module | Nơi chạy | Trách nhiệm |
|---|---|---|
| M1 Thu thập UCall | n8n (Schedule 30') | Gọi `customer_report` cho các chiến dịch đang bật, thêm cuộc mới vào bảng Cuộc gọi (khóa trùng = id cuộc UCall) |
| M2 API điều phối | n8n (Webhook) | Các action cho máy: `config`, `claim`, `heartbeat`, `report`, `review_list`, `review_save`, `campaign_save`, `learn_push/pull` |
| M3 Đẩy CRM | n8n (gọi từ M2 + Schedule thử lại) | Gửi bản ghi lên link CRM của chiến dịch, ghi kết quả, thử lại tối đa 5 lần |
| M4 Thợ nghe | App (luồng nền) | Vòng lặp: claim → tải đoạn → Whisper (dùng lại `transcribe_segment`, bộ lọc v3, kịch bản, sửa từ) → báo cáo |
| M5 Thợ chấm | App (luồng nền) | Gom cuộc đã nghe (≤ 20 hoặc 10 phút), gọi `claude -p` (dùng lại `build_eval_system`/`ask_claude`), báo cáo điểm |
| M6 Giao diện | App | Thêm trang Tổng quan, trang Chiến dịch; trang Nghe lại đọc từ hàng "Chờ nghe" thay vì file Excel |
| M7 Khởi động | App | Chạy cùng Windows (shortcut trong thư mục Startup), mặc định ẩn xuống khay |

Luồng Excel tay của v11 (R13) giữ nguyên, tách khỏi luồng tự động.

## 2. Mô hình dữ liệu (n8n Data Table)

**GhiAm2Text_Campaigns**
| Trường | Kiểu | Ghi chú |
|---|---|---|
| ucall_campaign_id | string | mã chiến dịch UCall, khóa chính |
| name | string | tên hiển thị |
| enabled | bool | đang theo dõi |
| script | text | nội dung kịch bản (TU_KHOA/HOI/TRA_LOI như v11) |
| eval_cfg | text (JSON) | prompt, levels, model như `.danhgia.json` |
| filters | text (JSON) | `min_call_sec`, `min_answers` |
| crm_url | string | link CRM (G1: webhook) |
| last_polled_at | datetime | mốc `start_at__gt` cho lần hỏi sau |
| updated_at | datetime | |

**GhiAm2Text_Calls** (mỗi cuộc gọi một dòng)
| Trường | Kiểu | Ghi chú |
|---|---|---|
| call_id | string | id customer_report UCall, khóa chính |
| campaign_id | string | |
| phone, customer_name | string | |
| called_at, duration_sec | datetime, int | |
| full_audio_url | string | ghi âm cả cuộc |
| steps | text (JSON) | `[{"name":"Trả lời giá","url":"…"}]` |
| status | string | xem máy trạng thái bên dưới |
| lock_by, lock_at | string, datetime | máy đang giữ, hết hạn 20 phút |
| heard | text (JSON) | `{"Trả lời giá":{"text":"…","flag":"nghi_bia"}}` |
| fixed | text (JSON) | lời sếp sửa từng bước |
| score, level, reason, guess | int, string, text, text | kết quả Claude |
| hold_reason | string | lý do giữ "Chờ nghe" |
| crm_tries, crm_error, pushed_at | int, string, datetime | |
| updated_at | datetime | |

**GhiAm2Text_Learn**: các cặp gốc → sửa (thay `du_lieu_hoc.tsv`) và bảng sửa từ (thay `sua_tu.txt`) dùng chung 2 máy.

### Máy trạng thái của một cuộc
```
Mới ─claim─► Đang nghe ─► Đã nghe ─claim─► Đang chấm ─► ┬─ rõ ──────► Chờ đẩy ─► Đã đẩy
                                                          └─ cần nghe ─► Chờ nghe ─sếp sửa─► Đã nghe (chấm lại)
Bị lọc (cuộc ngắn / ít câu) ─────────────────────────────────────────► Chờ đẩy (không điểm)
Lỗi: Lỗi tải / Lỗi Claude / Lỗi đẩy → tự thử lại theo lịch, quá 5 lần thì giữ và báo
```
Khóa quá hạn 20 phút (không có heartbeat) thì cuộc trở về trạng thái trước để máy khác nhận.

## 3. Giao diện máy ↔ n8n
Một webhook duy nhất `POST /webhook/ghiam2text-auto-<bí mật>`, body JSON có `key` (mã ghép máy như v10) và `action`.

Ví dụ nhận việc:
```json
{"key":"…","action":"claim","machine":"DESKTOP-S9NR82N","kind":"nghe","limit":1}
→ {"calls":[{"call_id":"88123","campaign_id":"5521","steps":[{"name":"Trả lời giá","url":"https://storage004.ucall.vn/…wav"}],"script_version":"2026-12-10T14:00"}]}
```
Ví dụ báo kết quả nghe:
```json
{"key":"…","action":"report","machine":"…","call_id":"88123","stage":"nghe",
 "heard":{"Trả lời giá":{"text":"giá bao nhiêu em","flag":""}}}
```
Máy gọi `config` khi khởi động và mỗi 5 phút để lấy chiến dịch, kịch bản, prompt, dữ liệu học (chỉ tải lại khi `updated_at` đổi).

Bản ghi đẩy CRM (G2):
```json
{"phone":"0912xxxxxx","name":"Anh Nam","campaign":"Vinhomes T12","called_at":"2026-12-10T09:31:00+07:00",
 "duration_sec":34,"answers":{"Trả lời giá":"giá bao nhiêu em"},"score":8,"level":"Nóng",
 "reason":"Hỏi giá, hẹn xem nhà","recording":"https://…","source":"Tự động","need_review":false}
```

## 4. Tích hợp ngoài
- **UCall**: `GET https://admin.ucall.vn/api/company/{slug}/call_campaign/{id}/customer_report?start_at__gt=…&size=100&page=N`, header `x-api-key`. Key lưu thành credential trên n8n, không nằm trong app. Chưa có response mẫu, nên việc lấy link ghi âm từng bước (G5) là rủi ro số 1.
- **Claude**: `claude -p` gói Max trên từng máy, như v11l. Hết phiên thì app hiện thông báo khay và nút "🔑 Đăng nhập Claude". Nếu cả 2 máy hết phiên thì cuộc dừng ở "Đã nghe", không mất.
- **CRM**: theo G1. Module M3 tách riêng, nên đổi sang Google Sheet hay API có key chỉ là thay M3.
- **n8n**: tự host, đã có workflow đồng bộ job v10. Workflow mới tắt lưu lượt chạy thành công.

## 5. Lỗi, log, trường hợp biên
- Tải ghi âm lỗi: thử 3 lần trong máy; vẫn lỗi thì cuộc chuyển "Lỗi tải", 1 giờ sau thử lại.
- UCall chưa có ghi âm ngay khi cuộc vừa xong: chỉ nhận cuộc đã kết thúc quá 5 phút.
- App tắt giữa chừng: khóa hết hạn, máy kia nhận lại; dữ liệu đã báo cáo không mất.
- Cùng một cuộc có 2 báo cáo (máy chết rồi sống lại): n8n chỉ nhận báo cáo của máy đang giữ khóa.
- Log: mỗi máy ghi `logs\auto_YYYYMMDD.log` (giữ 14 ngày); n8n chỉ lưu lượt chạy lỗi.
- Ổ đĩa: tải file tạm, nghe xong xóa ngay như v11.

## 6. Cấu hình (một chỗ)
- Trên n8n: UCall key + slug (credential), mã ghép máy, chu kỳ hỏi (30 phút), thời hạn khóa (20 phút), số lần thử lại CRM (5).
- Trên máy, file `kich_ban\_tu_dong.json`: bật/tắt chế độ tự động, model Whisper, số cuộc mỗi lô Claude, tự khởi động cùng Windows.

## 7. Quyết định kỹ thuật
| # | Chọn | Loại | Lý do |
|---|---|---|---|
| D1 | Whisper trên máy | Transcript UCall | Sếp chốt; chất lượng đang ổn, còn tinh chỉnh được |
| D2 | Claude Max qua `claude -p` | API key trong n8n | Sếp chốt; không tốn thêm tiền. Đổi lại: cần máy bật và còn phiên đăng nhập |
| D3 | n8n hỏi UCall mỗi 30' | Webhook UCall | Tài liệu không mô tả payload webhook; polling dễ kiểm soát |
| D4 | Hàng chờ theo từng cuộc trên Data Table | Job theo file Excel như v10 | Cuộc đến rải rác, chia việc theo cuộc thì 2 máy chia đều, nghe lại từng cuộc |
| D5 | n8n đẩy CRM | Máy đẩy CRM | Thử lại tập trung, link/khóa CRM không phải lưu trên máy |
| D6 | Máy giữ model Whisper trong RAM khi chạy ẩn | Nạp lại mỗi lần | Nạp model mất vài phút; RAM 16 GB đủ |

## 8. Rủi ro và điểm chưa chắc
1. **G5**: API có trả link từng đoạn lời khách không. Nếu không, Whisper trên file cả cuộc chỉ ra lời bot (đã đo 8/12) → phải tìm cách khác. Cần API key để thử **trước khi làm gì khác**.
2. Hạn mức gói Max khi chấm liên tục: cần đo số cuộc/ngày. Lô 20 cuộc/lượt giúp giảm số lần gọi.
3. Kích thước Data Table khi số cuộc lớn (nghìn cuộc/tháng): R12 xóa sau 30 ngày; dữ liệu cũ vẫn còn trên CRM.
4. Máy công ty tắt ngoài giờ, máy nhà có thể tắt: có lúc không máy nào bật, nên độ trễ không đảm bảo.
5. Link ghi âm UCall có thể hết hạn: cần kiểm thời hạn khi có API.
