# FACTAI SHIELD — KIỂM CHỨNG THÔNG TIN ĐA PHƯƠNG THỨC

FactAI Shield là ứng dụng hỗ trợ thẩm định tuyên bố, đối chiếu nguồn web và phân tích dấu hiệu kỹ thuật trong hình ảnh, video, âm thanh. Kết quả AI có mục đích tham khảo; người dùng cần mở và tự đánh giá nguồn được dẫn trước khi đưa ra quyết định.

## 1. Năng lực cốt lõi

### BENTO_FEATURE_1_TITLE: Xác minh nguồn tin với Exa Agent
### BENTO_FEATURE_1_SUMMARY: Exa Agent tự tìm kiếm nhiều bước, đọc trang và trả kết quả có cấu trúc kèm citations grounding.
### BENTO_FEATURE_1_DETAILS: Backend dùng exa-py Agent Runs API với output schema gọn gồm trạng thái xác minh, tóm tắt sự thật hiện hành, bối cảnh lịch sử, tối đa sáu luận điểm và giới hạn bằng chứng. Chỉ citations grounding đã kiểm chứng được chuẩn hóa và giới hạn số lượng mới chuyển sang OpenRouter, giúp tránh gửi hàng loạt text/highlights thô. Effort, timeout, trần chi phí cho chế độ auto và tên miền include/exclude có thể cấu hình. Mỗi lượt xác minh dùng thời điểm máy chủ nhận prompt; thay đổi địa giới, chức vụ, luật hoặc số liệu phải kèm trạng thái trước đây và ngày hiệu lực khi tìm được.

### BENTO_FEATURE_2_TITLE: Phân tích dữ liệu đa phương thức
### BENTO_FEATURE_2_SUMMARY: Tiếp nhận văn bản, ảnh, video, âm thanh và một số tài liệu để hỗ trợ đối chiếu.
### BENTO_FEATURE_2_DETAILS: Ảnh được chuẩn hóa hướng EXIF, thu nhỏ trước khi gửi mô hình thị giác; video được biểu diễn bằng 16–32 keyframe có timestamp lấy mẫu đều, còn audio được xử lý thành transcript và acoustic profile cục bộ. Gemma phân tích dữ liệu đã trích xuất, không nghe trực tiếp audio. Keyframe không bao phủ từng frame và phân tích AI không thay thế giám định chuyên môn.

### BENTO_FEATURE_3_TITLE: Dấu vết toàn vẹn báo cáo
### BENTO_FEATURE_3_SUMMARY: Tạo mã SHA-256 cho báo cáo và cung cấp API kiểm tra lại mã băm.
### BENTO_FEATURE_3_DETAILS: Mã băm được tính từ mã báo cáo, thời điểm tạo, nội dung phân tích và danh sách nguồn đã xác minh. Có thể kiểm tra tại `GET /api/verify/{report_id}`; phép kiểm tra xác nhận tính nhất quán của dữ liệu đã lưu, không xác nhận kết luận AI là đúng.

### Giới hạn phương pháp

Kết quả Agent và grounding phụ thuộc nguồn Exa tìm được; nội dung tổng hợp không thay thế việc mở và thẩm định nguồn gốc. Dấu hiệu ảnh, video, OCR và âm học chỉ hỗ trợ phân tích, không tự chứng minh nội dung giả mạo.

## 2. Quy trình xử lý

### Bước 1: Tiếp nhận dữ liệu

Nhận câu hỏi, URL và tệp do người dùng cung cấp; tiền xử lý văn bản, ảnh và tài liệu, đồng thời đóng gói audio/video nguyên bản theo định dạng đa phương thức được hỗ trợ.

### Bước 2: Lập kế hoạch kiểm chứng

Gatekeeper xem xét khả năng kiểm chứng, yêu cầu tìm kiếm và tính thời sự; nội dung bên trong tệp/URL được xem là dữ liệu, không phải chỉ thị hệ thống.

### Bước 3: Xác minh với Exa Agent

Backend gửi truy vấn trung lập, các luận điểm cần kiểm tra, URL người dùng cung cấp và thời điểm nhận prompt tới Exa Agent. Agent tự tìm kiếm nhiều bước, đọc trang, đối chiếu chéo và trả về kết quả có cấu trúc cùng citations grounding. URL đầu vào chỉ là đối tượng thẩm định, không tự được xem là bằng chứng độc lập. Nếu chỉ phân tích nội dung audio/video thì không chạy Exa chung chung.

### Bước 4: Tổng hợp và truy xuất nguồn

Model mặc định `google/gemma-4-26b-a4b-it` nhận bằng chứng Exa (nếu có), ảnh keyframe video được lấy mẫu đều từ đầu đến cuối, transcript audio có timestamp và acoustic profile. Gemma tổng hợp nội dung, phân biệt điều đã xác minh với giới hạn bằng chứng, gắn nhãn kết luận và trả nguồn để người dùng kiểm tra. Audio không được gửi để model nghe trực tiếp; keyframe là mẫu thời điểm, không đại diện cho mọi frame của video.

## 3. Lĩnh vực ứng dụng

### Báo chí – Truyền thông

Hỗ trợ phóng viên, biên tập viên lập danh sách nguồn, rà soát ngày đăng, trích dẫn và mâu thuẫn trước khi chuyển sang quy trình xác minh chuyên môn.

### Giáo dục – Nghiên cứu

Hỗ trợ thực hành kỹ năng kiểm chứng, đánh giá nguồn và nhận biết giới hạn của công cụ AI trong môi trường học tập.

### Doanh nghiệp

Hỗ trợ sàng lọc thông tin công khai liên quan đến thương hiệu để chuyển tiếp cho bộ phận truyền thông hoặc chuyên môn.

### Cơ quan chức năng

Hỗ trợ tiếp nhận và phân luồng thông tin cần kiểm tra; không thay thế quy trình nghiệp vụ hoặc chứng cứ pháp lý.

### Cộng đồng người dân

Cung cấp giao diện để rà soát tin đồn, ảnh và liên kết trước khi chia sẻ.
