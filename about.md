# 🛡️ FACTAI SHIELD - HỆ THỐNG THẨM ĐỊNH DỮ LIỆU ĐA PHƯƠNG THỨC & XÁC MINH NGUỒN TIN SỐ

---

## 📌 1. Tính Năng Kỹ Thuật Cốt Lõi

### BENTO_FEATURE_1_TITLE: Đối Soát Báo Chí Đa Nguồn & DuckDuckGo Search
### BENTO_FEATURE_1_SUMMARY: Tự động đối chiếu thông tin thời gian thực với hơn 50+ đầu báo chính thống và cổng thông tin chính phủ, phân tầng 4 cấp độ minh bạch.
### BENTO_FEATURE_1_DETAILS: Bóc tách thực thể nghi vấn, tìm kiếm bằng DuckDuckGo, cào nội dung gốc, phân loại tự động domain (.gov.vn, .chinhphu.vn, báo chí chính thống) và lập chỉ mục đối chiếu số liệu theo thời gian thực.

### BENTO_FEATURE_2_TITLE: Phân Tích Dữ Liệu Đa Phương Thức
### BENTO_FEATURE_2_SUMMARY: Phân tích ảnh, video và âm thanh để tìm dấu hiệu chỉnh sửa, Deepfake hoặc nội dung tổng hợp bằng AI.
### BENTO_FEATURE_2_DETAILS: Tách video thành keyframe có timestamp và hồ sơ âm học; rà soát hướng bóng đổ, cấu trúc hình ảnh, tính nhất quán khung hình, dấu hiệu lip-sync, Pitch F0, Jitter, Shimmer và nhiễu nền.

### BENTO_FEATURE_3_TITLE: Xác Minh Nguồn Gốc & Toàn Vẹn
### BENTO_FEATURE_3_SUMMARY: Ký số báo cáo bằng mã băm SHA-256 và cung cấp API công khai để bên thứ ba xác minh tính toàn vẹn.
### BENTO_FEATURE_3_DETAILS: Kết hợp report_id, thời điểm tạo, nội dung phân tích và danh sách nguồn đã xác minh để tạo hash duy nhất; kiểm chứng qua `GET /api/verify/{report_id}`.

---

## ⚙️ 2. Quy Trình Thẩm Định Kỹ Thuật 4 Bước

### Bước 1: Tiếp Nhận & Tiền Xử Lý Đa Phương Thức
Hệ thống tiếp nhận dữ liệu đầu vào linh hoạt: văn bản tuyên bố thuần túy, siêu liên kết báo chí (tự động cào dữ liệu song song qua BeautifulSoup), hình ảnh chụp tài liệu (bóc tách văn bản qua OCR Engine), video khung hình chuỗi thời gian và tài liệu văn phòng (PDF, Word, Excel).

### Bước 2: Phân Tích Logic & Dấu Vết Kỹ Thuật Số
Rà soát tính nhất quán nội tại về số liệu, phép tính, ngày tháng trong nội dung; phân tích quang học đối chiếu hướng ánh sáng, phản chiếu catchlight trong mắt; soi lỗi viền stitching artifacts, răng, ngón tay và hiện tượng lệch khẩu hình lip-sync của video.

### Bước 3: Đối Soát Báo Chí Thời Gian Thực
Tự động kích hoạt DuckDuckGo Text Search, sau đó cào nội dung các trang kết quả bằng BeautifulSoup để đối chiếu dữ liệu báo chí và cổng thông tin chính phủ (.gov.vn, .chinhphu.vn). Phân tầng nguồn tin thành 4 cấp độ minh bạch: Chính phủ / Nhà nước, Báo chí chính thống, Mạng xã hội và Website tổng hợp.

### Bước 4: Lập Báo Cáo 7 Mục & Ký Số SHA-256
Mô hình ngôn ngữ lớn (LLM Reasoning) tổng hợp báo cáo kiểm duyệt theo chuẩn 7 mục Markdown: Đánh giá tổng quan, Phân tích logic, Soi lỗi kỹ thuật media, Đối chiếu thực tế, Đánh giá độ tin cậy, Kết luận và Khuyến nghị pháp lý. Đồng thời gắn mã băm toàn vẹn SHA-256 bảo đảm độ tin cậy.

---

## 🌐 3. Ứng Dụng Thực Tiễn Trong Đời Sống Số

### 📰 Báo chí & Truyền thông
Hỗ trợ phóng viên, biên tập viên rút ngắn 80% thời gian xác minh nguồn tin nóng, kiểm tra tính xác thực của thông tin sự kiện và bóc tách tài liệu số trước khi xuất bản tin bài.

### 🎓 Giáo dục & Nghiên cứu Khoa học
Giúp giảng viên, học sinh và sinh viên thẩm định độ tin cậy của tài liệu tham khảo học thuật; phát hiện các mâu thuẫn số liệu và cảnh báo hiện tượng ảo giác thông tin do AI tự sinh (Hallucinations).

### 🏢 Doanh nghiệp & Kiểm toán Thông tin
Hỗ trợ phòng truyền thông rà soát thông cáo báo chí, phát hiện sớm các chiến dịch bôi nhọ thương hiệu, tin đồn tài chính thất thiệt và ngăn chặn các hành vi giả mạo doanh nghiệp để trục lợi.

### ⚖️ Cơ quan Chức năng & Thực thi Pháp luật
Đóng vai trò như lá chắn kỹ thuật số ban đầu hỗ trợ chuyên viên an ninh mạng phát hiện các trang tin giả mạo cơ quan công quyền, bẫy lừa đảo đầu tư trực tuyến và các thông tin gây hoang mang dư luận.

### 🛡️ Phòng chống Lừa đảo
Cung cấp công cụ tự kiểm chứng trực quan giúp người dân nhận biết tin tức giả mạo, phòng chống các thủ đoạn lừa đảo Deepfake gọi video mượn tiền, biên lai chuyển khoản giả và cảnh báo tin đồn thất thiệt.

---

## 📊 4. Tiêu Chuẩn Đánh Giá & Hệ Thống 4 Thẻ Nhãn Chuẩn

### Bộ 4 Thẻ Nhãn Phân Loại Kết Luận
* 🟢 **[ĐÚNG]:** Dữ liệu trùng khớp hoàn toàn với văn bản quy phạm pháp luật, cổng thông tin chính phủ hoặc báo chí chính thống.
* 🔴 **[SAI]:** Tin giả hoàn toàn, sự kiện bịa đặt, cắt ghép cố ý hoặc mạo danh tổ chức/cá nhân nhằm trục lợi.
* 🔵 **[CÓ CĂN CỨ]:** Thông tin phản ánh đúng một phần bản chất sự việc hoặc có bằng chứng khách quan xác thực một phần quan trọng.
* 🟡 **[CHƯA THỂ XÁC ĐỊNH]:** Thiếu dữ liệu đối chứng, tin đồn mới phát sinh hoặc các nguồn tin chính thống đang mâu thuẫn lẫn nhau.

### Thang Điểm Độ Tin Cậy Định Lượng (0 - 10/10)
* **[0/10 - 2/10] Rất Thấp:** Bị cơ quan chức năng bác bỏ, cắt ghép Deepfake rõ rệt, nguy cơ thao túng nghiêm trọng.
* **[3/10 - 5/10] Thấp đến Trung Bình:** Sai lệch số liệu, suy đoán giật gân, thiếu căn cứ xác thực độc lập.
* **[6/10 - 8/10] Khá Cao:** Trùng khớp với phần lớn dữ liệu thực tế, logic hợp lý, có bằng chứng từ các hãng thông tấn uy tín.
* **[9/10 - 10/10] Rất Cao:** Xác thực hoàn toàn từ văn bản pháp luật, cổng thông tin bộ ngành hoặc thông cáo báo chí chính thức.