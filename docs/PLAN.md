# PLAN — GhiAm2Text tự động

## Đợt 0: xác minh rủi ro (trước khi code)
| Mã | Việc | R | Phụ thuộc | Kiểm tra xong khi |
|---|---|---|---|---|
| T0 | Có API key UCall + slug; gọi `customer_report` của 1 chiến dịch thật, lưu response mẫu, xem có link ghi âm từng bước không, link có hết hạn không | R2, R4 | API key | Có file JSON mẫu; trả lời được G5. Nếu không có link từng bước thì dừng, sửa đặc tả |
| T0b | Kiểm credential Google trên n8n có quyền Sheets, đọc/ghi thử 1 ô trên bản sao của file CRM | R6 | — | Ghi được ô trên bản sao |

## Đợt 1: lát cắt mỏng, 1 máy, 1 chiến dịch
| Mã | Việc | R | Phụ thuộc | Kiểm tra xong khi |
|---|---|---|---|---|
| T1 | Tạo Data Table Campaigns, Calls, Learn trên n8n | R1, R3 | T0 | 3 bảng có đủ trường theo TECH-SPEC §2 |
| T2 | Workflow M1: Schedule 30' kéo cuộc mới vào Calls, không trùng | R2 | T1 | Chạy 2 lần liên tiếp: lần 2 không thêm dòng |
| T3 | Workflow M2: webhook action config / claim / heartbeat / report, khóa 20' | R3 | T1 | Gọi claim 2 lần song song chỉ 1 lần nhận được cuộc |
| T4 | Workflow M3: ghi Google Sheet (tìm SĐT, ghi Ten + ChatLuongKhach, thêm dòng khi chưa có), thử lại 5 lần | R6, R10 | T0b, T1 | Test trên bản sao file CRM: cập nhật đúng dòng, lần 2 không thêm dòng |
| T5 | App M4 thợ nghe: vòng claim → tải → Whisper → report (dùng lại transcribe_segment, bộ lọc v3) | R4 | T3 | 10 cuộc thật lên trạng thái Đã nghe với text từng bước |
| T6 | App M5 thợ chấm: lô ≤ 20, prompt thang 0–3, report; giữ "Chờ nghe" theo G3 | R5, R7 | T5 | 10 cuộc có điểm 0–3; cuộc nghi bịa ở Chờ nghe |
| T7 | Thử trọn luồng: 1 chiến dịch thật → Sheet bản sao | R2–R7 | T2–T6 | Số cuộc trên Sheet = số cuộc UCall (trừ bị giữ) |

## Đợt 2: 2 máy, nghe lại, chạy ẩn
| Mã | Việc | R | Phụ thuộc | Kiểm tra xong khi |
|---|---|---|---|---|
| T8 | Trang Chiến dịch trong app (thêm/sửa, đồng bộ qua n8n) | R1 | T3 | Thêm ở máy A → máy B thấy trong ≤ 5' |
| T9 | Trang Nghe lại đọc cuộc Chờ nghe từ n8n, lưu → chấm lại → ghi Sheet | R8 | T6 | Sửa ở máy nhà → Sheet có điểm trong ≤ 5' |
| T10 | Đồng bộ dữ liệu học (sửa từ, cặp gốc→sửa) qua bảng Learn | R8 | T1 | Sửa từ ở máy A có hiệu lực ở máy B |
| T11 | Tự khởi động cùng Windows, ẩn xuống khay, giữ model trong RAM | R9 | T5 | Khởi động lại máy → app ở khay, nhận việc ≤ 5' |
| T12 | Thử 2 máy cùng lúc + tắt ngang 1 máy | R3 | T5–T11 | Không cuộc nào làm 2 lần; cuộc dở được máy kia làm tiếp |

## Đợt 3: hoàn thiện
| Mã | Việc | R | Phụ thuộc | Kiểm tra xong khi |
|---|---|---|---|---|
| T13 | Trang Tổng quan (đếm theo trạng thái, máy đang làm gì) | R11 | T3 | Số khớp với bảng Calls |
| T14 | Dọn dữ liệu: tắt lưu lượt chạy thành công, xóa cuộc đã đẩy sau 30 ngày | R12 | T2–T4 | Sau 1 tuần chỉ còn lượt lỗi |
| T15 | Kiểm luồng Excel tay v11 vẫn chạy | R13 | T5 | Chạy 1 file Excel cũ như v11l |
| T16 | Chuyển sang file CRM thật, build exe, cài 2 máy | tất cả | T12 | 1 ngày chạy thật không lỗi |

Rà: R1–R10 (Bắt buộc) đều có task.
