# PRD — GhiAm2Text tự động (v0.3, đã duyệt 10/12/2026)

## 1. Bối cảnh và mục tiêu
Hiện sếp phải xuất Excel từ UCall, mở app, chọn file, chờ nghe, rồi tự chép kết quả sang nơi khác. Bản nâng cấp tự làm toàn bộ việc đó: **UCall gọi xong → hệ thống tự kéo kết quả → Whisper nghe lời khách → Claude chấm điểm → ghi lên Google Sheet CRM của sếp** (ví dụ file "CRM_DataTong Voucher Vinhomes", tab Leads). Sếp chỉ còn hai việc: đẩy data lên UCall và nghe lại những cuộc bị giữ.

Đo thành công:
- Cuộc gọi xong lên CRM trong ≤ 1 giờ, khi có ít nhất 1 máy bật (giả định G4).
- Sếp không phải mở file Excel nào trong một tuần chạy thật.
- Không mất cuộc nào, không có cuộc nào bị đẩy trùng: số cuộc trên CRM = số cuộc UCall báo đã gọi xong (trừ những cuộc bị lọc theo quy tắc).

## 2. Người dùng và luồng sử dụng
Người dùng duy nhất là sếp, dùng trên 2 máy Windows: máy công ty và máy nhà (S9NR82N).

**Luồng 1: tự động (không cần người)**
1. Sếp đẩy danh sách số lên một chiến dịch UCall đã khai báo, rồi bật chiến dịch.
2. Cứ 30 phút, n8n hỏi UCall các cuộc mới gọi xong. Mỗi cuộc mới được thêm vào hàng chờ chung.
3. Một trong hai máy đang bật nhận cuộc đó (khóa lại để máy kia không làm trùng), tải các đoạn ghi âm và chạy Whisper.
4. Claude (gói Max trên chính máy đó) chấm điểm theo prompt của chiến dịch.
5. Cuộc rõ ràng thì ghi ngay lên Google Sheet CRM của chiến dịch (tìm dòng theo SĐT, ghi tên + điểm). Cuộc cần nghe thì đánh dấu "Chờ nghe".

**Luồng 2: nghe lại**
1. App báo có N cuộc "Chờ nghe". Sếp mở trang Nghe lại ở máy nào cũng được.
2. Sếp nghe và sửa, hoặc bấm "Không nghe rõ".
3. Bấm xong cuộc thì Claude chấm lại cuộc đó và đẩy lên CRM. Máy kia thấy cùng trạng thái.

**Luồng 3: khai báo chiến dịch**
Trên trang "Chiến dịch", sếp thêm chiến dịch mới: mã chiến dịch UCall, kịch bản, prompt chấm điểm, link CRM, bật/tắt theo dõi. Khai báo ở máy nào thì máy kia cũng tự có theo.

## 3. Yêu cầu
| Mã | Mô tả | Ưu tiên | Tiêu chí nghiệm thu |
|---|---|---|---|
| R1 | Khai báo chiến dịch (mã UCall, kịch bản, prompt, link CRM, bật/tắt) trên app, đồng bộ 2 máy | Bắt buộc | Thêm chiến dịch X ở máy công ty → trong ≤ 5 phút máy nhà hiện X với đủ trường giống hệt |
| R2 | Tự kéo cuộc gọi mới từ UCall mỗi 30 phút, chỉ với chiến dịch đang bật theo dõi | Bắt buộc | Chiến dịch có 10 cuộc vừa gọi xong → sau ≤ 30 phút hàng chờ có đúng 10 mục mới; chạy lại lần nữa không sinh mục trùng |
| R3 | Hàng chờ chung giữa 2 máy, mỗi cuộc chỉ một máy xử lý; máy chết giữa chừng thì sau thời hạn khóa máy kia nhận làm tiếp | Bắt buộc | Bật cả 2 máy với 20 cuộc → mỗi cuộc xử lý đúng 1 lần. Tắt ngang máy A khi đang làm → sau ≤ 20 phút máy B làm tiếp cuộc đó |
| R4 | Whisper nghe từng đoạn lời khách (link ghi âm từng bước lấy từ API), dùng kịch bản + sửa từ của chiến dịch như v11 | Bắt buộc | Với 30 cuộc mẫu đã có bản sếp sửa, tỉ lệ đoạn đúng không thấp hơn bản v11l trên cùng dữ liệu |
| R5 | Claude (gói Max, `claude -p` trên máy) chấm điểm theo thang 0–3 của sếp (mục 6), kèm lý do và đoán lời khách | Bắt buộc | Mỗi cuộc đã nghe có điểm ∈ {0,1,2,3} + lý do; khách hỏi giá → 2; khách hẹn gọi lại/kết bạn Zalo → 1; Claude lỗi (hết phiên, hết hạn mức) thì cuộc chuyển "Lỗi Claude", không mất, app báo sếp đăng nhập |
| R6 | Ghi lên Google Sheet CRM của chiến dịch: tìm dòng theo SĐT (chuẩn hoá 0xxx/84xxx), ghi lời khách vào cột Ten + điểm vào ChatLuongKhach; không thấy SĐT thì thêm dòng mới | Bắt buộc | Cuộc SĐT 0985400000 chấm 2 → dòng có SoDienThoai 84985400000 có ChatLuongKhach = 2 và Ten = lời khách từng bước; ghi lại lần 2 không sinh dòng mới; không đụng các cột khác |
| R7 | Tự giữ cuộc "Chờ nghe" theo quy tắc (giả định G3), không chặn các cuộc khác | Bắt buộc | Cuộc có đoạn nghi bịa → trạng thái "Chờ nghe", không lên CRM; các cuộc khác vẫn lên CRM |
| R8 | Nghe lại cuộc "Chờ nghe" ở máy nào cũng được; xong thì Claude chấm lại và đẩy CRM | Bắt buộc | Sửa 1 cuộc ở máy nhà → ≤ 5 phút sau CRM có bản ghi; máy công ty hiện cuộc đó "Đã đẩy" |
| R9 | App chạy ẩn ở khay, tự khởi động cùng Windows, tự nhận việc khi rảnh | Bắt buộc | Khởi động lại máy, không bấm gì → app nằm ở khay và nhận việc trong ≤ 5 phút |
| R10 | Đẩy lỗi thì tự thử lại (tối đa 5 lần, giãn cách tăng dần), sau đó báo sếp | Bắt buộc | Tắt link CRM → cuộc ở "Lỗi đẩy", thử lại theo lịch; bật lại → lên CRM, không trùng |
| R11 | Trang tổng quan: số cuộc theo trạng thái (Chờ / Đang nghe / Chờ nghe / Đã đẩy / Lỗi) theo chiến dịch, máy nào đang làm gì | Nên có | Số trên trang khớp với hàng chờ trên n8n |
| R12 | Giữ lượng dữ liệu n8n nhỏ: không lưu lượt chạy thành công, xóa mục đã đẩy xong sau 30 ngày | Nên có | Sau 1 tuần chạy, số lượt chạy được lưu trên n8n chỉ gồm lượt lỗi |
| R13 | Vẫn dùng được luồng Excel tay như v11 | Nên có | Chọn file Excel UCall → chạy như v11l |
| R14 | Nhận kết quả bằng webhook UCall thay cho polling | Để sau | — |
| R15 | Tự đẩy số lên UCall và bật chiến dịch | Để sau | — |

## 4. Ngoài phạm vi
- Dùng transcript của UCall thay Whisper.
- Dùng Claude API key (tính phí theo lượt).
- Chạy Whisper trên cloud hoặc trên server n8n.
- Huấn luyện lại model Whisper. Việc "học" vẫn chỉ qua sửa từ + gợi ý prompt như v11.
- Adahub CRM.
- Ghi lời khách, lý do, link ghi âm lên Sheet (vẫn có trong app, sếp chỉ cần 3 trường).
- Đụng vào logic phân nhánh A/B/C (tab Nhanh, Rules) của Sheet.
- Điện thoại / web để nghe lại; chỉ trên app Windows.

## 5. Giả định chờ duyệt
- G1. CRM là Google Sheet. Mỗi chiến dịch khai báo: link file + tên tab (mặc định "Leads"). Khóa tìm = cột SoDienThoai, so sau khi chuẩn hoá (0xxx ↔ 84xxx).
- G2 (sếp chốt). Cột **Ten** ghi lời khách theo dạng hiện có, mỗi bước một dòng `Tên bước: lời khách` (ghi đè). Cột **ChatLuongKhach** ghi điểm 0–3. Không thấy SĐT thì thêm dòng mới (Ten, SoDienThoai, CampaignID/TenChienDich, ChatLuongKhach); LeadID, nhánh A/B… để hệ thống phân lead của sếp tự điền.
- G3. Giữ lại "Chờ nghe" khi: có đoạn bị bộ lọc nghi bịa hoặc quá nhỏ, hoặc Claude trả "không đủ thông tin". Khách điểm 3 vẫn đẩy ngay, kèm cờ "cần nghe".
- G4. Độ trễ ≤ 1 giờ chỉ khi có ít nhất 1 máy bật. Hai máy đều tắt thì việc nằm chờ.
- G5. API UCall `customer_report` trả được link ghi âm từng bước (listen_blocks), giống cột L–P của file Excel. **Chưa xác minh được, cần API key.** Nếu không có thì phải tách lời khách từ file ghi âm cả cuộc, việc này khó hơn nhiều.
- G6. Bộ lọc cuộc như v11 (bỏ cuộc dưới N giây, bỏ khách trả lời dưới N câu) đặt theo từng chiến dịch. Cuộc bị lọc vẫn đẩy CRM, chỉ không chấm điểm.
- G7. Mỗi máy chỉ xử lý 1 cuộc một lúc (CPU yếu); Claude chấm theo lô tối đa 20 cuộc hoặc mỗi 10 phút.

## 6. Thang điểm (sếp quy định 10/12/2026)
| Điểm | Ý nghĩa |
|---|---|
| 0 | Bỏ đi: không quan tâm, không trả lời, máy bận… |
| 1 | Quan tâm hời hợt: kết bạn Zalo, hẹn gọi lại sau |
| 2 | Có quan tâm: hỏi giá cả, vị trí |
| 3 | Quan tâm và có nhu cầu mua |
Thang này là mặc định cho mọi chiến dịch; prompt từng chiến dịch có thể thêm ví dụ riêng nhưng không đổi thang.
