# CHANGES
- v0.1 (10/12): bản nháp theo 7 điểm sếp chốt.
- v0.2 (10/12): CRM là Google Sheet, chỉ ghi tên/SĐT/điểm.
- v0.3 (10/12): thang điểm 0–3 của sếp; cột Ten ghi lời khách (ghi đè); SĐT chưa có thì thêm dòng.
- v0.4 (10/12): C1 — sếp chọn robot web làm chính thay API (tự đăng nhập lại, AI tự sửa khi UCall đổi giao diện). Thay M1, thêm R16, R17, T12b; API để sau (R14, R15).
- v0.5 (11/12): C2 — bỏ hẳn API UCall (tính phí). C3 — nút Cập nhật phiên bản (R18, R19, TECH-SPEC §9). D8: n8n làm kho mỏng, logic trong app.
- v0.6 (11/12): C4 — robot không xuất Excel (UCall gửi báo cáo qua email, file lớn mất ~10'), đọc thẳng bảng Chi tiết: bắt yêu cầu advance_filter trang tự gửi, 500 dòng/lượt, dừng ở mốc thời gian (mốc chung 2 máy trong Config "robot"). Link từng bước = call_results[].audio. Bản 12.0–12.3 đã cài 2 máy; cập nhật qua nút (release ở Config "release").
- C5 (11/12, chờ sếp duyệt bố cục): tổ chức lại job — gộp job tự động và job import file vào một trang quản lý, tiến trình theo từng công đoạn, trang Tổng quan thống kê theo từng Sheet CRM (kéo về / đã nghe / đã chấm / đã đẩy, đọc lại từ Sheet).
