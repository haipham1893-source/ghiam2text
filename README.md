# GhiAm2Text

Phần mềm Windows chạy offline, chuyển lời khách trong file Excel báo cáo cuộc gọi UCall thành chữ (faster-whisper / PhoWhisper, chạy CPU), cho nghe lại và sửa ngay trong app, rồi nhờ Claude Code (`claude -p`) đoán lại lời khách và phân loại khách.

## Tính năng chính
- Danh sách job: mỗi file chọn tab/cột ghi âm, lọc khách (bỏ khách không trả lời tới câu 2/3), kịch bản, hướng dẫn đánh giá.
- Nhận diện từng đoạn lời khách, bỏ qua cuộc gọi ngắn, chạy tiếp từ chỗ dở.
- Bảng Kết quả: nút ▶ Cả cuộc / ▶ Nghe / ✎ Sửa trên từng dòng; trang Nghe lại sửa hàng loạt.
- Học từ các lần sửa (sua_tu.txt, du_lieu_hoc.tsv) và đưa cặp gốc → sửa vào prompt Claude.
- "🤖 Chạy lại Claude" với hướng dẫn mới; cột "Claude đoán".
- Đồng bộ job giữa các máy qua n8n + Google Drive (link ghép máy lưu ở `kich_ban/_dong_bo.json`, không đưa lên repo).
- Chạy ẩn xuống khay hệ thống.

## Chạy từ mã nguồn
```
CaiDat.bat          :: tạo .venv, cài faster-whisper, openpyxl
.venv\Scripts\python.exe -m pip install customtkinter==5.2.2 pystray pillow
Chay.bat
```

## Đóng gói .exe
`DongGoiExe.bat` (PyInstaller, thư mục `dist\GhiAm2Text`). Thư mục `models` đặt cạnh exe.

Các script `thu_nghiem.py`, `do_bia.py`, `phan_tich_bia.py` dùng để đo chất lượng nhận diện.
