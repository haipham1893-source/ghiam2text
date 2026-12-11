# PRD — GhiAm2Text tự động (v0.5, 11/12/2026 — robot web, bỏ API, thêm cập nhật phiên bản)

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
2. Cứ 30 phút, robot trên một máy đang bật tự đăng nhập web UCall (app.ucall.vn), xuất Excel báo cáo các chiến dịch đang theo dõi, đọc ra các cuộc mới và đưa vào hàng chờ chung trên n8n.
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
| R2 | Robot web trên máy tự kéo cuộc gọi mới từ UCall mỗi 30 phút (xuất Excel), chỉ với chiến dịch đang bật theo dõi; chỉ 1 máy chạy robot mỗi lượt | Bắt buộc | Chiến dịch có 10 cuộc vừa gọi xong → sau ≤ 30 phút hàng chờ có đúng 10 mục mới; chạy lại lần nữa không sinh mục trùng |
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
| R16 | Robot tự đăng nhập lại khi hết phiên (email + mật khẩu lưu trong Windows Credential Manager, sếp nhập 1 lần) | Bắt buộc | Xóa cookie phiên → lượt sau robot tự đăng nhập và xuất được file, sếp không phải làm gì |
| R17 | Robot lỗi do UCall đổi giao diện thì app gọi Claude Max trên máy sửa file robot (chỉ file robot), chạy thử; hỏng thì quay lại bản cũ và báo sếp | Bắt buộc | Đổi cố ý 1 bộ chọn trong file robot → lượt sau Claude sửa lại và xuất được file; nếu Claude không sửa được thì file robot về bản cũ và app báo trên khay |
| R13 | Vẫn dùng được luồng Excel tay như v11 | Nên có | Chọn file Excel UCall → chạy như v11l |
| R18 | Nút "Cập nhật phiên bản": xem bản mới, ghi chú thay đổi, bấm là tải về, kiểm tra, sao lưu bản cũ, khởi động lại; app tự báo khi có bản mới | Bắt buộc | Đăng bản 12.1 → app bản 12.0 hiện "Có bản 12.1"; bấm cập nhật → app mở lại ở 12.1, kịch bản/cài đặt còn nguyên; bản tải về hỏng (sai sha256) thì không thay và báo |
| R19 | Bản mới cần thêm thư viện thì app báo phải cài bản đầy đủ (không tự cập nhật nửa vời) | Nên có | Đăng bản đòi launcher mới → app bản cũ hiện thông báo cài đầy đủ, không thay file |
| R15 | Robot tự đẩy file số lên UCall | Để sau | — |

## 4. Ngoài phạm vi
- Dùng transcript của UCall thay Whisper.
- Dùng Claude API key (tính phí theo lượt).
- API UCall (UCall tính phí, sếp không dùng — 11/12/2026).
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
- G5. Nút Xuất Excel trên web tải thẳng file về (không chỉ gửi email) và file giống mẫu 7/12 (cột L–P link từng bước). **Chưa xác minh, chờ sếp đăng nhập để xem.** Tài khoản UCall đăng nhập được bằng email + mật khẩu (không chỉ Google).
- G8. Mỗi lượt xuất lấy cuộc trong khoảng thời gian gần đây (ví dụ 2 ngày) rồi lọc trùng theo SĐT + thời gian gọi, vì Excel không chắc có id cuộc.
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
