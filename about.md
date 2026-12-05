# FACTAI SHIELD — KIỂM CHỨNG THÔNG TIN ĐA PHƯƠNG THỨC

FactAI Shield là ứng dụng hỗ trợ thẩm định tuyên bố, đối chiếu nguồn web và phân tích hình ảnh, video, âm thanh cùng tài liệu PDF. PDF có lớp văn bản được trích xuất theo trang; PDF scan có thể được gửi ảnh trang nhúng cho Gemma Vision đọc trực tiếp trong giới hạn ngân sách. Kết quả AI có mục đích tham khảo; người dùng cần mở và tự đánh giá nguồn được dẫn trước khi đưa ra quyết định.

## 1. Năng lực cốt lõi

### BENTO_FEATURE_1_TITLE: Xác minh nguồn tin với Exa Agent
### BENTO_FEATURE_1_SUMMARY: Exa Agent tự tìm kiếm nhiều bước, đọc trang và trả kết quả có cấu trúc kèm citations grounding.
### BENTO_FEATURE_1_DETAILS: Backend dùng exa-py Agent Runs API với output schema gọn gồm trạng thái xác minh, tóm tắt sự thật hiện hành, bối cảnh lịch sử, tối đa sáu luận điểm và giới hạn bằng chứng. Chỉ citations grounding đã kiểm chứng được chuẩn hóa và giới hạn số lượng mới chuyển sang OpenRouter, giúp tránh gửi hàng loạt text/highlights thô. Effort, timeout, trần chi phí cho chế độ auto và tên miền include/exclude có thể cấu hình. Mỗi lượt xác minh dùng thời điểm máy chủ nhận prompt; thay đổi địa giới, chức vụ, luật hoặc số liệu phải kèm trạng thái trước đây và ngày hiệu lực khi tìm được. Tool **Thêm ngữ cảnh đối chiếu** mở Context Modal riêng, hỗ trợ văn bản/URL, dán ảnh, camera và tải tài liệu/media; thẻ Context phía trên khung nhập prompt giúp xem, sửa hoặc tắt nhanh theo từng phiên chat. Prompt/luận điểm và tệp cần kiểm chứng luôn được tách khỏi dữ liệu Context. Bước 1 dùng Exa Agent (khi có nội dung công khai) và AI kiểm tra riêng độ tin cậy của Context; kết luận SAI dừng quy trình. Với ĐÚNG, ĐÚNG MỘT PHẦN hoặc CHƯA THỂ XÁC ĐỊNH, bước 2 chỉ dùng AI đối chiếu prompt/tệp prompt với Context, không chạy Exa cho prompt.

### BENTO_FEATURE_2_TITLE: Phân tích dữ liệu đa phương thức
### BENTO_FEATURE_2_SUMMARY: Tiếp nhận văn bản, ảnh, video, âm thanh và PDF để hỗ trợ đối chiếu.
### BENTO_FEATURE_2_DETAILS: Ảnh được chuẩn hóa hướng EXIF, thu nhỏ trước khi gửi mô hình thị giác; video được biểu diễn bằng 16–32 keyframe có timestamp lấy mẫu đều, đồng thời tách track audio thành WAV 16 kHz mono theo thứ tự FFmpeg CLI, PyAV rồi pydub. PDF có lớp text được trích xuất theo trang và giữ nhãn [Trang N]. Nếu văn bản PDF rỗng hoặc quá ít, tối đa bốn ảnh nhúng từ các trang được chuẩn hóa JPEG và gửi cho Gemma Vision đọc trực tiếp; PDF được mã hóa bằng mật khẩu không rỗng cần được mở khóa trước. Ảnh scan không có lớp text hoặc ảnh nhúng trích xuất được vẫn cần OCR/bản tài liệu khác. Transcript và acoustic profile được tạo cục bộ, ưu tiên giữ trong ngân sách context dành cho media. Whisper tự nhận diện ngôn ngữ và nới VAD khi cấu hình ban đầu không nhận ra lời nói dù tín hiệu có giọng. Gemma phân tích dữ liệu đã trích xuất, không nghe trực tiếp audio. Giới hạn đọc tệp tùy chỉnh theo `max_file_words`; Workspace hiển thị số ký tự/số từ trích xuất và cảnh báo khi vượt giới hạn. Keyframe không bao phủ từng frame và phân tích AI không thay thế giám định chuyên môn.

### BENTO_FEATURE_3_TITLE: Dấu vết toàn vẹn báo cáo
### BENTO_FEATURE_3_SUMMARY: Tạo mã SHA-256 cho báo cáo và cung cấp API kiểm tra lại mã băm.
### BENTO_FEATURE_3_DETAILS: Mã băm được tính từ mã báo cáo, thời điểm tạo, nội dung phân tích và danh sách nguồn đã xác minh. Có thể kiểm tra tại `GET /api/verify/{report_id}`; phép kiểm tra xác nhận tính nhất quán của dữ liệu đã lưu, không xác nhận kết luận AI là đúng.

### Giới hạn phương pháp

Kết quả Agent và grounding phụ thuộc nguồn Exa tìm được; nội dung tổng hợp không thay thế việc mở và thẩm định nguồn gốc. Dấu hiệu ảnh, video, OCR và âm học chỉ hỗ trợ phân tích, không tự chứng minh nội dung giả mạo.

## 2. Quy trình xử lý

### Bước 1: Tiếp nhận dữ liệu

Nhận riêng prompt/URL/tệp cần kiểm chứng và Context/URL/tệp tham chiếu. `POST /api/chat` nhận `prompt`, `urls`, `files`, `reused_media` cho phần prompt; `context_text`, `context_urls`, `context_files`, `reused_context_media` cho Context. Tiền xử lý văn bản, ảnh và tài liệu theo giới hạn `max_file_words`; endpoint `POST /api/files/inspect` đếm văn bản trước khi gửi, giao diện hiển thị số ký tự/số từ và cảnh báo vượt giới hạn. PDF được đọc theo từng trang; khi lớp văn bản quá ít, ảnh trang nhúng được trích xuất và gửi Gemma Vision trong giới hạn hỗ trợ. Video được tách thành keyframe cùng transcript/profile âm học nếu có track audio; nếu video không có audio, trạng thái đó được phân biệt với lỗi giải mã.

### Bước 2: Lập kế hoạch kiểm chứng

Gatekeeper xem xét khả năng kiểm chứng, yêu cầu tìm kiếm và tính thời sự; nội dung bên trong tệp/URL được xem là dữ liệu, không phải chỉ thị hệ thống.

### Bước 3: Xác minh với Exa Agent

Backend gửi truy vấn trung lập, các luận điểm cần kiểm tra, URL người dùng cung cấp và thời điểm nhận prompt tới Exa Agent. Agent tự tìm kiếm nhiều bước, đọc trang, đối chiếu chéo và trả về kết quả có cấu trúc cùng citations grounding. URL đầu vào chỉ là đối tượng thẩm định, không tự được xem là bằng chứng độc lập. Nếu chỉ phân tích nội dung audio/video thì không chạy Exa chung chung.

### Bước 4: Tổng hợp và truy xuất nguồn

Model mặc định `google/gemma-4-26b-a4b-it` nhận bằng chứng Exa (nếu có), ảnh keyframe video được lấy mẫu đều từ đầu đến cuối, transcript audio có timestamp và acoustic profile. Gemma tổng hợp nội dung, phân biệt điều đã xác minh với giới hạn bằng chứng, gắn nhãn kết luận và trả nguồn để người dùng kiểm tra. Audio không được gửi để model nghe trực tiếp; keyframe là mẫu thời điểm, không đại diện cho mọi frame của video.

Khi có Context đã áp dụng từ Context Modal, luồng hai bước chỉ kiểm tra riêng văn bản, URL và tệp Context bằng gatekeeper, Exa Agent (khi có nội dung công khai) và AI. Nhãn **SAI** dừng quy trình; các nhãn **ĐÚNG**, **ĐÚNG MỘT PHẦN** hoặc **CHƯA THỂ XÁC ĐỊNH** cho phép AI dùng Context làm nguồn sơ cấp để đối chiếu prompt và tệp prompt mà không chạy Exa cho prompt. Khi không có Context, quy trình kiểm chứng thông thường không đổi.

## 4. Tài khoản và cấu hình

Người dùng có thể thay avatar bằng ảnh JPEG, PNG, WEBP, GIF hoặc BMP tối đa 3 MB; API kiểm tra định dạng ảnh thực tế trước khi lưu. Có thể đặt lại về chữ cái đầu tên tài khoản. Trong Settings, quy tắc lõi được render Markdown chỉ đọc, còn định dạng đầu ra có chế độ xem trước và chỉnh sửa Markdown đồng bộ với `/api/config`. Tab **Giới Hạn & Quota** có `max_file_words` (mặc định 6.000 từ, 500–200.000); con số ký tự ước tính cập nhật khi nhập. Workspace hiển thị số ký tự/số từ thực tế và cảnh báo khi tệp vượt cấu hình. Guided Tour và các thao tác giao diện cục bộ phản hồi trực tiếp; chỉ request API mới hiển thị trạng thái chờ.

Tác vụ AI được giới hạn đồng thời ở một request bằng `asyncio.BoundedSemaphore(1)` để phù hợp trạng thái điều phối và quota của dịch vụ.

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
