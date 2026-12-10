# Hướng 2 — Điều khiển web UCall thay cho API (nghiên cứu 10/12/2026)

## Đã kiểm tra
- Web quản trị là https://app.ucall.vn/dashboard. Trang này viết bằng Next.js, đăng nhập bằng email + mật khẩu hoặc Google, trang đăng nhập không thấy captcha.
- Chưa vào được bên trong vì chưa đăng nhập. Môi trường cloud của Claude bị chặn app.ucall.vn, nên robot bắt buộc phải chạy trên máy của sếp.
- Đã biết chắc từ file mẫu 7/12: file Excel xuất từ web có link ghi âm cả cuộc (cột D) và link từng đoạn lời khách (cột L–P). App v11 đã đọc được file này.

## Ba cách làm
| Cách | Mô tả | Đánh giá |
|---|---|---|
| 2a. Robot bấm xuất Excel | Playwright trên máy mở trình duyệt riêng (đăng nhập sẵn), vào báo cáo chiến dịch, bấm Xuất Excel, tải file, rồi đưa vào luồng v11 | **Đề xuất.** Dùng lại gần hết v11, link từng đoạn chắc chắn có. Chưa biết: web tải file thẳng hay gửi về email |
| 2b. Robot đọc dữ liệu nội bộ của web | Đăng nhập bằng trình duyệt, rồi đọc dữ liệu JSON mà trang web tự lấy | Nhanh và ít vỡ hơn bấm nút, nhưng là API không công khai, UCall đổi lúc nào cũng được |
| 2c. Claude điều khiển trình duyệt | Claude nhìn màn hình rồi bấm | Chậm, tốn hạn mức, không hợp chạy 30 phút một lần. Loại |

## So với hướng API
| Tiêu chí | API (hướng 1) | Web (hướng 2a) |
|---|---|---|
| Link ghi âm từng đoạn | Chưa biết (rủi ro G5) | Chắc có (cột L–P) |
| Độ bền | Cao, API chính thức | Vỡ khi UCall đổi giao diện, phải sửa robot |
| Đăng nhập | API key, không hết hạn | Phiên đăng nhập hết hạn; đăng nhập Google có thể đòi xác minh, sếp phải đăng nhập lại |
| Nơi chạy | n8n | Bắt buộc trên máy (hợp vì máy vốn luôn bật) |
| Điều khoản UCall | Được phép | Chưa rõ UCall có cấm robot hay không, cần xem điều khoản |
| Công sức | Như PLAN | Thêm 1 module "Robot UCall" trên máy, khoảng 2–3 lượt làm |
| Đẩy data lên UCall | Có endpoint | Bấm tải Excel lên được, nhưng dễ bấm nhầm (bật chiến dịch). Để giai đoạn 2 |

## Ảnh hưởng tới đặc tả
Chỉ thay module M1 (thu thập). Phần còn lại giữ nguyên: hàng chờ trên n8n, Whisper, Claude, ghi Sheet. Với hướng web, máy nào đang bật sẽ giữ "lượt robot" (khóa như claim) để 2 máy không cùng xuất một lúc.

## Việc cần làm tiếp
Sếp đăng nhập UCall một lần trong trình duyệt của app Claude. Sau đó Claude chỉ xem, không bấm thay đổi gì: (1) nút Xuất ở báo cáo chiến dịch tải file thẳng hay gửi email; (2) web lấy dữ liệu từ địa chỉ nào (để biết cách 2b có khả thi không).
