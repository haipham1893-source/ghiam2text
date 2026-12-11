# TECH-SPEC — GhiAm2Text tự động (v0.5, 11/12/2026)

## 1. Kiến trúc tổng thể

```
 Web UCall ◄──(robot trên máy, 30 phút)── máy giữ lượt robot ──► n8n "Điều phối"
                                        │  Data Table: Chiến dịch, Cuộc gọi, Cấu hình
                                        │  webhook /ghiam2text-auto (máy gọi vào)
            ┌───────────────────────────┴───────────────────────────┐
     Máy công ty (app chạy ẩn)                              Máy nhà S9 (app chạy ẩn)
     nhận cuộc → tải đoạn → Whisper → Claude Max            như máy công ty
            └──────────── gửi kết quả về n8n ───────────────────────┘
                                        │
                     n8n ghi lên Google Sheet CRM của chiến dịch (thử lại khi lỗi)
```

Nguyên tắc: **n8n giữ sự thật**. Hàng chờ, trạng thái, cấu hình chiến dịch và dữ liệu học đều nằm trên n8n. Máy chỉ giữ bản sao để chạy và để nghe lại, nên "2 máy luôn đồng nhất" là nhờ cùng đọc một nguồn. Việc Whisper và Claude Max chạy trên máy (theo quyết định 1 và 4).

### Module
| Module | Nơi chạy | Trách nhiệm |
|---|---|---|
| M1 Robot UCall | App (luồng nền) | Mỗi 30': giành lượt robot (claim kind=robot trên n8n); Playwright + Chromium có sẵn, profile riêng trong APP\\robot_profile; tự đăng nhập; với mỗi chiến dịch đang theo dõi: mở báo cáo, xuất Excel, đọc bằng code v11 (inspect_workbook, cột L–P), gửi cuộc mới lên n8n (action `ingest`). Các bộ chọn và bước bấm nằm riêng trong `robot_ucall.py` để AI sửa được |
| M1b Tự sửa robot | App | Robot lỗi 2 lượt liền: lưu ảnh chụp + HTML trang + log, sao lưu `robot_ucall.py`, gọi `claude -p` (gói Max, chỉ cho phép đọc/sửa thư mục robot) để sửa, chạy thử 1 chiến dịch; được thì giữ, không được thì khôi phục và báo khay |
| M2 API điều phối | n8n (Webhook) | Các action cho máy: `config`, `ingest` (thêm cuộc, lọc trùng), `claim` (kind = nghe/chấm/robot), `heartbeat`, `report`, `review_list`, `review_save`, `campaign_save`, `learn_push/pull` |
| M3 Ghi CRM | n8n (gọi từ M2 + Schedule thử lại) | Node Google Sheets: đọc cột SoDienThoai của tab chiến dịch, tìm dòng, ghi Ten (lời khách) + ChatLuongKhach, hoặc thêm dòng; thử lại tối đa 5 lần |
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
| eval_cfg | text (JSON) | prompt riêng + ví dụ, model (thang điểm cố định 0–3) |
| filters | text (JSON) | `min_call_sec`, `min_answers` |
| crm_sheet_id, crm_tab | string | file Google Sheet CRM + tab (mặc định Leads) |
| crm_cols | text (JSON) | tên cột: `{"phone":"SoDienThoai","answers":"Ten","score":"ChatLuongKhach"}` để đổi được khi file khác cấu trúc |
| last_polled_at | datetime | lần robot xuất gần nhất |
| ucall_report_url | string | đường dẫn trang báo cáo chiến dịch trên app.ucall.vn |
| updated_at | datetime | |

**GhiAm2Text_Calls** (mỗi cuộc gọi một dòng)
| Trường | Kiểu | Ghi chú |
|---|---|---|
| call_id | string | khóa chính = hash(campaign + SĐT + thời gian gọi) vì Excel không chắc có id cuộc |
| campaign_id | string | |
| phone, customer_name | string | |
| called_at, duration_sec | datetime, int | |
| full_audio_url | string | ghi âm cả cuộc |
| steps | text (JSON) | `[{"name":"Trả lời giá","url":"…"}]` |
| status | string | xem máy trạng thái bên dưới |
| lock_by, lock_at | string, datetime | máy đang giữ, hết hạn 20 phút |
| heard | text (JSON) | `{"Trả lời giá":{"text":"…","flag":"nghi_bia"}}` |
| fixed | text (JSON) | lời sếp sửa từng bước |
| score, reason, guess | int (0–3), text, text | kết quả Claude (thang PRD mục 6) |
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

Ghi CRM (G2), ví dụ: cuộc SĐT `0985400000`, điểm 2 → tìm dòng có `SoDienThoai` = `84985400000` trong tab Leads → ghi `Ten` = `Trả lời giá: giá bao nhiêu em
Nhu cầu: để anh xem`, `ChatLuongKhach` = 2. Không thấy thì thêm dòng với `SoDienThoai`, `Ten`, `CampaignID`/`TenChienDich` của chiến dịch, `ChatLuongKhach`.

## 4. Tích hợp ngoài
- **UCall (web)**: https://app.ucall.vn/dashboard, Next.js, đăng nhập email + mật khẩu (Google không tự động được). Mật khẩu ở Windows Credential Manager (thư viện `keyring`), không ghi ra file, không gửi lên n8n. Robot dùng Playwright + Chromium cài kèm app (~150 MB). Môi trường cloud của Claude bị chặn app.ucall.vn nên mọi thử nghiệm robot làm trên máy sếp.
- **UCall API**: không dùng (tính phí).
- **Claude**: `claude -p` gói Max trên từng máy, như v11l. Hết phiên thì app hiện thông báo khay và nút "🔑 Đăng nhập Claude". Nếu cả 2 máy hết phiên thì cuộc dừng ở "Đã nghe", không mất.
- **CRM = Google Sheet**: n8n dùng credential Google (cần cấp quyền Sheets nếu credential hiện tại chỉ có Drive). Sheet có hệ thống phân lead riêng chạy mỗi 15 phút (tab Rules), nên M3 chỉ ghi đúng 2 ô của một dòng, hoặc thêm 1 dòng. Ghi theo lô (gom các cuộc trong 1 lượt) để không chạm hạn mức API Google (60 lần ghi/phút/người dùng).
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
| D3 | Robot web xuất Excel mỗi 30' (sếp chọn 10/12) | API customer_report; webhook | File Excel web chắc có link từng bước; không phải chờ API key. Đổi lại: kém bền, cần tự đăng nhập + AI tự sửa (R16, R17) |
| D7 | Đẩy số lên UCall (giai đoạn 2) bằng robot | API | API tính phí |
| D8 | n8n chỉ là kho dữ liệu mỏng (đọc/ghi bảng có số version, ghi Sheet, tải file); máy trạng thái + khóa nằm trong app | Logic trên n8n | Logic Python thử được trên máy/cloud, n8n ít node, ít lỗi; khóa dùng version (ghi kèm version cũ, lệch thì thua) |
| D9 | Cập nhật: exe "vỏ" chứa mọi thư viện, mã app (ghiam2text.py) nằm ngoài ở APP\\app\\, cập nhật chỉ tải file .py (~250 KB) qua n8n từ Drive | Tải lại cả exe (~300 MB) | Nhẹ, nhanh, qua được webhook; bản cần thư viện mới thì đòi cài đầy đủ (R19) |
| D4 | Hàng chờ theo từng cuộc trên Data Table | Job theo file Excel như v10 | Cuộc đến rải rác, chia việc theo cuộc thì 2 máy chia đều, nghe lại từng cuộc |
| D5 | n8n ghi Google Sheet | Máy ghi Sheet | Thử lại tập trung, quyền Google chỉ cấp cho n8n, không lưu trên máy |
| D6 | Máy giữ model Whisper trong RAM khi chạy ẩn | Nạp lại mỗi lần | Nạp model mất vài phút; RAM 16 GB đủ |

## 8. Rủi ro và điểm chưa chắc
1. **G5**: nút Xuất trên web tải thẳng hay gửi email. Nếu chỉ gửi email thì robot phải đọc email (Gmail) hoặc chuyển sang cách 2b (đọc dữ liệu nội bộ web). Cần sếp đăng nhập 1 lần để xem **trước khi làm gì khác**.
1b. UCall có thể cấm robot trong điều khoản; tài khoản có thể bị khóa. Nên chạy thưa (30') và chỉ đọc.
1c. AI tự sửa có thể sửa sai mà chạy thử vẫn qua: luôn so số cuộc xuất được với lượt trước, lệch bất thường thì báo.
2. Hạn mức gói Max khi chấm liên tục: cần đo số cuộc/ngày. Lô 20 cuộc/lượt giúp giảm số lần gọi.
3. Kích thước Data Table khi số cuộc lớn (nghìn cuộc/tháng): R12 xóa sau 30 ngày; dữ liệu cũ vẫn còn trên CRM.
4. Máy công ty tắt ngoài giờ, máy nhà có thể tắt: có lúc không máy nào bật, nên độ trễ không đảm bảo.
5. Link ghi âm UCall có thể hết hạn: cần kiểm thời hạn khi có API.
6. SĐT trùng nhiều dòng trong Sheet (cột TrungLap): ghi vào dòng mới nhất (giả định, chờ duyệt).
7. Hệ thống phân lead của sếp có thể đọc/ghi cùng lúc: chỉ ghi ô, không chèn/xoá dòng giữa bảng.

## 9. Cập nhật phiên bản (R18, R19)
- `GhiAm2Text.exe` build từ `launcher.py`: import sẵn mọi thư viện (faster_whisper, ctranslate2, av, customtkinter, pystray, playwright, keyring…), rồi nạp `APP\app\ghiam2text.py` nếu có, không thì dùng bản đóng gói kèm. `LAUNCHER_VERSION` là số nguyên.
- Thông tin bản mới nằm trong bảng Config trên n8n, khóa `release`: `{"version":"12.1","min_launcher":1,"drive_id":"…","sha256":"…","notes":"…"}`.
- App kiểm khi mở và mỗi 6 giờ; có bản mới thì hiện nút cam "⬆ Cập nhật 12.1" ở thanh bên. Bấm: tải qua action `file_pull`, so sha256, chép bản cũ sang `app\_backup\<version>.py`, ghi file mới, khởi động lại. Nếu `min_launcher` > LAUNCHER_VERSION thì báo phải cài bản đầy đủ.
- Phát hành (Claude làm): commit, tải .py lên Drive thư mục GhiAm2Text_Jobs, cập nhật khóa `release`.
