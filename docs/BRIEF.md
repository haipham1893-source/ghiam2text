# BRIEF — Nâng cấp GhiAm2Text thành hệ thống tự động

## Ý tưởng gốc (sếp, 10/12/2026)
> Tao sẽ đẩy data lên UCall. Mày sẽ dùng API để kéo kết quả về, nghe dịch ra text, sau đó dùng Claude để đánh giá, chấm điểm, đẩy ngược lên file Google Sheet của tao.

## Hiện trạng (bản v11l)
- App Windows GhiAm2Text (`ghiam2text.py`, đóng gói PyInstaller), chạy trên 2 máy: máy công ty (i5-12400, 16 GB, không GPU) và máy nhà S9NR82N.
- Đầu vào là file Excel xuất tay từ UCall. faster-whisper CPU nghe từng đoạn lời khách (các cột L–P), có kịch bản, sửa từ, tự học.
- Trang Nghe lại để sếp sửa. Claude (gói Max, qua `claude -p`) đánh giá giá trị khách theo prompt riêng từng chiến dịch.
- Hai máy đồng bộ job qua n8n tự host (n8n.duan-batdongsan.com) + Drive.

## Câu trả lời lượt 1 (10/12/2026)
| # | Câu hỏi | Sếp chốt |
|---|---|---|
| 1 | Lấy text từ đâu | Whisper (không dùng transcript UCall); sẽ tinh chỉnh nghe kỹ hơn |
| 2 | Chạy ở đâu | n8n điều phối, máy làm phần nghe |
| 3 | Kéo kết quả | Polling ~30 phút/lần; webhook để sau |
| 4 | Claude | Gói Max qua Claude Code trên máy, không dùng API key. App luôn chạy ẩn ở máy nhà hoặc máy công ty; 2 máy tự chia việc, dữ liệu luôn đồng nhất |
| 5 | Nơi đẩy kết quả | CRM của sếp; mỗi chiến dịch sếp gắn một link để đẩy đúng chỗ |
| 6 | Bước nghe lại | Không chặn luồng: cuộc rõ thì đẩy ngay, cuộc cần nghe tạm giữ; sếp sửa xong tự đẩy tiếp |
| 7 | Phạm vi | Sếp tự đẩy data lên UCall bằng tay; chỉ theo dõi chiến dịch sếp khai báo |

## Câu hỏi lượt 2 — sếp trả lời 10/12 14:27
- A. CRM là Google Sheet (mẫu: CRM_DataTong Voucher Vinhomes, tab Leads).
- B. Chỉ gửi tên, SĐT, điểm.
- C, D, E: đồng ý đề xuất.

### Nội dung đã hỏi
- A. Loại link CRM: webhook (đề xuất) / Google Sheet / API có key. Tên CRM, các trường cần.
- B. Dữ liệu gửi mỗi cuộc; trùng SĐT thì cập nhật.
- C. Tiêu chí tạm giữ để nghe; khách Nóng vẫn đẩy ngay.
- D. Độ trễ ≤ 1 giờ khi có ít nhất 1 máy bật.
- E. Trang "Chiến dịch" trong app, đồng bộ 2 máy.
- Cần: API key UCall + slug công ty.
