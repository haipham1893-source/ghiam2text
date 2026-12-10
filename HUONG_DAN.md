# Ghi Âm → Text: hướng dẫn chạy

Phần mềm đọc file Excel xuất từ UCall, tải ghi âm cả cuộc gọi ở cột "Ghi âm đầy đủ", chuyển thành text tiếng Việt ngay trên máy (không gửi ghi âm đi đâu), rồi lưu ra file mới `<tên file>_text.xlsx` với 3 cột thêm ở cuối sheet "Tất cả khách hàng": Text chuyển lại (Whisper), Trạng thái chuyển, Thời lượng ghi âm (giây). File Excel gốc không bị sửa.

## Cài một lần

1. Giải nén thư mục `ghiam2text` vào chỗ nào cũng được, ví dụ Documents.
2. Bấm đúp `CaiDat.bat`. Nếu máy chưa có Python, nó tự cài Python 3.12 cho riêng tài khoản (không cần admin); cài xong thì đóng cửa sổ và bấm lại `CaiDat.bat`.
3. Chờ dòng "CAI DAT XONG". Tốn khoảng 300 MB.

## Mỗi lần chạy

1. Bấm đúp `Chay.bat`.
2. Bấm "Chọn..." để chọn file Excel UCall, để chế độ "Chính xác", bấm "Bắt đầu".
3. Lần đầu phần mềm tải model về thư mục `models` (Chính xác khoảng 3 GB, Nhanh khoảng 1 GB), mất vài phút đến vài chục phút tùy mạng.
4. Chạy xong, mở file `<tên file>_text.xlsx` nằm cạnh file gốc.

Bấm "Tạm dừng" hoặc tắt máy giữa chừng cũng không sao: lần sau chọn lại đúng file gốc, phần mềm tự chạy tiếp các dòng chưa xong. Dòng nào lỗi sẽ ghi "Lỗi: ..." và được thử lại ở lần chạy sau.

## Nếu gặp lỗi

- **Windows hỏi "Windows protected your PC"**: bấm "More info" rồi "Run anyway".
- **CaiDat.bat báo lỗi khi tải thư viện, hoặc không tải được model**: mạng công ty có thể chặn pypi.org hoặc huggingface.co. Chụp màn hình gửi em.
- **"file kết quả đang mở trong Excel"**: đóng file `_text.xlsx` trong Excel, phần mềm tự lưu lại sau 10 giây.
