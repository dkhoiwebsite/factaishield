# HƯỚNG DẪN SỬ DỤNG FACTAI SHIELD

FactAI Shield hỗ trợ thẩm định tuyên bố và đối chiếu dữ liệu đa phương thức. Báo cáo do AI tạo chỉ để tham khảo; hãy mở nguồn, kiểm tra ngày xuất bản và bối cảnh trước khi chia sẻ hoặc ra quyết định.

## 1. Dữ liệu có thể gửi

- **Văn bản và URL:** Nhập mệnh đề cần kiểm chứng hoặc dán đường dẫn bài viết.
- **Hình ảnh:** Tải tệp, chụp bằng camera hoặc dán ảnh từ clipboard khi giao diện hỗ trợ.
- **Video và âm thanh:** Đính kèm video hoặc âm thanh WAV/MP3 (giới hạn media 25 MB). Ứng dụng trích 16–32 keyframe có timestamp trải đều toàn video; nếu có track audio, backend lần lượt thử FFmpeg CLI, PyAV rồi pydub để tạo WAV 16 kHz mono, sau đó tạo transcript có timestamp và acoustic profile. Whisper thử ngôn ngữ cấu hình trước rồi tự nhận diện/nới VAD nếu có tín hiệu giọng nói nhưng transcript rỗng. Model Gemma phân tích dữ liệu đã trích xuất chứ không nghe trực tiếp audio. Video không có track audio được phân biệt với lỗi giải mã. Lấy mẫu có thể bỏ lỡ sự kiện rất ngắn giữa các frame. Cân nhắc quyền riêng tư trước khi tải dữ liệu lên dịch vụ AI.
- **Tài liệu PDF:** PDF có lớp văn bản được trích xuất theo từng trang, kèm nhãn `[Trang 1]`, `[Trang 2]`... Nếu văn bản trích xuất rỗng hoặc quá ít (thường là PDF scan), hệ thống thử lấy tối đa 4 ảnh nhúng từ các trang, chuẩn hóa sang JPEG và gửi cho Gemma Vision đọc trực tiếp. Việc đọc ảnh scan phụ thuộc ảnh có thể trích xuất và ngân sách context; nếu không có lớp text lẫn ảnh nhúng phù hợp, hệ thống sẽ thông báo giới hạn và cần OCR/bản PDF khác. PDF được bảo vệ bằng mật khẩu không rỗng cần được mở khóa trước khi tải lên. Hỗ trợ này không bảo đảm OCR hoàn chỉnh.
- **Tài liệu khác:** Có thể gửi một số định dạng tài liệu văn phòng được backend hỗ trợ.

## 2. Cấu hình OpenRouter và Exa

Đăng nhập rồi mở **Cấu hình hệ thống**. Khóa được mã hóa trước khi lưu vào tài khoản. Không gửi khóa API qua bài đăng, bình luận, ảnh chụp màn hình hoặc mã nguồn.

Trong Settings, **Quy tắc lõi & chính sách xác minh** được hiển thị bằng Markdown ở chế độ chỉ đọc. **Định dạng đầu ra** mặc định là Xem trước; chọn **Chỉnh sửa Markdown** để sửa nội dung, rồi lưu cấu hình. Khôi phục mặc định sẽ tải lại cả nội dung và bản xem trước từ server.

### OpenRouter — mô hình ngôn ngữ

1. Tạo khóa tại [OpenRouter Settings → Keys](https://openrouter.ai/settings/keys).
2. Trong tab **Mô Hình & Key**, nhập OpenRouter API Key và chọn model nếu cần.
3. Bấm **Lưu Cấu Hình**. Lỗi credit/quota hoặc model không khả dụng cần được kiểm tra tại tài khoản OpenRouter.

Xem [video hướng dẫn lấy OpenRouter API Key](/static/videos/huong-dan-lay-key-openrouter.mp4) ngay bên dưới tài liệu này.

Model mặc định là `google/gemma-4-26b-a4b-it`. Có thể nhập model tương thích OpenRouter khác tại trường **Mô Hình Dự Toán** nếu cần.

### Exa Agent — xác minh nguồn

1. Tạo khóa tại [Exa Dashboard → API Keys](https://dashboard.exa.ai/api-keys).
2. Trong tab **Exa Agent**, nhập Exa API Key.
Xem [video hướng dẫn lấy Exa API Key](/static/videos/huong-dan-lay-key-exa.mp4) ngay bên dưới tài liệu này.
3. Cấu hình các trường khi cần:

| Trường | Mô tả |
|---|---|
| **Exa Agent Effort** | `minimal`, `low`, `medium` (mặc định), `high`, `xhigh` hoặc `auto`. Effort cao hơn có thể tăng chiều sâu, thời gian và chi phí. |
| **Exa Agent Timeout** | 15–900 giây; mặc định 120. Run được theo dõi định kỳ và có thể dừng khi người dùng hủy tác vụ. |
| **Max Cost Dollars** | Trần 1–100 USD áp dụng khi Effort là `auto`; mặc định 1 USD. |
| **Số nguồn trích dẫn tối đa** | Từ 1 đến 20; mặc định 5. Chỉ citations grounding đã chuẩn hóa trong giới hạn này được đánh số, gửi cho OpenRouter và hiển thị trong báo cáo. |
| **Include Domains** | Tên miền ưu tiên, phân tách bằng dấu phẩy. |
| **Exclude Domains** | Mặc định chặn Facebook, TikTok, YouTube, X/Twitter, Reddit, Instagram, Zalo, Telegram, LinkedIn và các nền tảng mạng xã hội phổ biến khác để tăng độ tin cậy nguồn đối chứng. Có thể sửa danh sách hoặc xóa trắng để bỏ loại trừ. |

4. Bấm **Lưu Cấu Hình** để lưu. Mỗi run nhận timestamp máy chủ ngay khi tiếp nhận prompt. Exa Agent được yêu cầu xác minh hiệu lực tại đúng timestamp đó, nêu trạng thái trước và ngày hiệu lực nếu sự thật thay đổi; OpenRouter nhận bản tổng hợp có cấu trúc ngắn cùng danh sách grounding giới hạn thay vì các đoạn text/highlights dài.

### Giới Hạn & Quota

Tab này chứa giới hạn xử lý prompt, tệp và URL. **Giới hạn từ tệp đọc tối đa**
(`max_file_words`, mặc định 6.000 từ, trong khoảng 500–200.000) áp dụng cho nội dung
trích xuất từ từng tài liệu; hệ thống cũng hiển thị mức ký tự ước tính (1 từ ≈ 6 ký
tự). Khi gửi, nội dung vượt giới hạn được cắt có ghi chú. Dưới thẻ PDF/Word/Excel/TXT/CSV
trong Workspace có số ký tự và số từ trích xuất thực tế. Nếu thẻ có cảnh báo vượt giới
hạn, hãy tăng mức này tại **Cấu hình hệ thống → Giới Hạn & Quota** hoặc rút gọn tệp;
phần vượt giới hạn có thể không được AI đọc và làm giảm độ chính xác.

## 3. Bắt đầu kiểm duyệt trong Workspace

1. Mở **Kiểm duyệt dữ liệu** hoặc nút mở Workspace.
2. Nhập một tuyên bố cụ thể, câu hỏi về báo cáo hoặc URL; đính kèm tệp nếu cần.
3. Nếu có tài liệu tham chiếu, bấm tool **Thêm ngữ cảnh đối chiếu** cạnh nút Đính kèm và Camera. Cửa sổ **Ngữ cảnh đối chiếu** riêng hỗ trợ nhập/dán văn bản, URL, dán ảnh bằng `Ctrl+V`, chụp camera và tải nhiều ảnh, video, audio WAV/MP3, PDF, Word, Excel, TXT/CSV. Tệp được hiển thị trong vùng xem trước; tài liệu có số ký tự/số từ trích xuất và cảnh báo theo `max_file_words`.
4. Bấm **Áp dụng ngữ cảnh** để lưu cho phiên hiện tại. Thẻ **Ngữ cảnh đối chiếu đang bật** sẽ xuất hiện phía trên `#previews` và ô prompt; bấm thẻ hoặc **Chỉnh sửa** để mở lại cửa sổ, hoặc nút `×` để xóa nhanh. Ngữ cảnh được lưu riêng theo từng phiên chat. Có thể gửi cùng lúc tệp cần kiểm chứng ở khung prompt và tệp tham chiếu trong cửa sổ Context; các tệp/ảnh ở hai vùng không bị trộn lẫn.
5. Nhập riêng ở khung chat chính **luận điểm/câu hỏi cần kiểm chứng**, đính kèm tài liệu cần kiểm tra (nếu có), rồi nhấn **Kiểm Duyệt**. Không gửi nhiều lần khi tác vụ đang chạy; dùng **Dừng tạo** nếu cần hủy.
6. Đọc nhãn, phần giải thích và nguồn grounding. Kết quả tổng hợp của Exa Agent không thay thế việc mở nguồn gốc; URL người dùng gửi trong prompt chỉ là đối tượng thẩm định, không phải xác nhận độc lập.

Khi có Context, quy trình gồm hai bước tách biệt: (1) Exa Agent (nếu có URL/luận điểm công khai) và AI chỉ kiểm tra độ tin cậy của nội dung Context; tài liệu nội bộ không có bằng chứng công khai mặc định là **CHƯA THỂ XÁC ĐỊNH**. Nếu Context bị kết luận **SAI**, hệ thống dừng và giải thích theo báo cáo 5 mục, không đối chiếu prompt. Nếu kết luận **ĐÚNG**, **ĐÚNG MỘT PHẦN** hoặc **CHƯA THỂ XÁC ĐỊNH**, bước 2 dùng AI đối chiếu prompt và tệp prompt trực tiếp với Context và các tệp Context; không chạy Exa cho prompt, đồng thời phải nêu trang/mục khi có. Không có nguồn web giả tạo trong bước 2. Không bật Context thì prompt/URL/tệp trong khung chat đi theo quy trình kiểm chứng thông thường.

7. Với câu hỏi tiếp nối, dùng chức năng hỏi đáp sâu trong báo cáo; hệ thống chạy Exa Agent mới ở effort `low` và có thể kế thừa run trước nếu có mã run.

Nếu gửi URL, hệ thống yêu cầu Exa Agent đọc và thẩm định URL đó rồi đối chiếu với nguồn độc lập khác khi có thể. Việc người dùng đưa một URL không tự biến URL đó thành nguồn xác nhận độc lập.

### Cách hiểu ngày nguồn

Đối với vấn đề thời sự, đánh giá sự thật tại thời điểm server nhận prompt; phân biệt ngày xảy ra sự kiện, ngày đăng/cập nhật và ngày bắt đầu hiệu lực. Với thay đổi địa giới, chức vụ, luật, giá hoặc số liệu, nêu hiện trạng cùng trạng thái cũ và ngày hiệu lực nếu được xác minh. Thiếu bằng chứng hoặc grounding mâu thuẫn phải được nêu rõ, không suy đoán.

## 4. Nhãn và điểm tin cậy

| Nhãn | Ý nghĩa |
|---|---|
| 🟢 **[ĐÚNG]** | Bằng chứng phù hợp xác nhận nội dung chính. |
| 🔴 **[SAI]** | Bằng chứng phù hợp bác bỏ nội dung chính. |
| 🔵 **[ĐÚNG MỘT PHẦN]** | Có phần đúng nhưng phần khác sai, thiếu hoặc gây hiểu lầm. |
| 🟡 **[CHƯA THỂ XÁC ĐỊNH]** | Bằng chứng thiếu, mâu thuẫn hoặc không đủ để kết luận. |

Điểm được trình bày trên thang 0–10. Policy hệ thống hướng dẫn các khoảng: **SAI 0–2; ĐÚNG MỘT PHẦN 3–6; CHƯA THỂ XÁC ĐỊNH tối đa 6; ĐÚNG từ 7 trở lên.** Đây là hướng dẫn để mô hình nhất quán, không phải phép đo xác suất đã được hiệu chuẩn.

## 5. Tài khoản và các khu vực khác

- **Đăng nhập / Đăng ký:** Tạo tài khoản để lưu khóa cấu hình, lịch sử và các chức năng cá nhân.
- **Quản lý tài khoản:** Mở thẻ hồ sơ ở cuối Sidebar, chọn ảnh đại diện (JPEG/PNG/WEBP/GIF/BMP, tối đa 3 MB) hoặc đặt lại về chữ cái đầu. Ảnh được xác thực và đồng bộ ngay trên hồ sơ cùng modal tài khoản.
- **Lịch sử kiểm duyệt:** Tìm kiếm, lọc theo nhãn, mở chi tiết, xóa từng báo cáo hoặc chia sẻ báo cáo lên Diễn đàn.
- **Diễn đàn cộng đồng:** Tìm bài đăng, lọc theo bốn nhãn, xem báo cáo, biểu quyết Đồng ý/Không đồng ý, bình luận hoặc tạo bài mới. Chỉ đăng nội dung bạn có quyền chia sẻ.
- **Hộp thư:** Tìm thông báo theo từ khóa, lọc theo khoảng ngày và mở nội dung liên quan.
- **Admin Dashboard:** Chỉ hiển thị với tài khoản có quyền phù hợp; thao tác quản trị có thể ảnh hưởng người dùng hoặc nội dung.
- **Trang chủ:** Có thể nhập prompt kiểm duyệt nhanh, chọn prompt mẫu, xem năng lực và sơ đồ kiến trúc.
- **Sáng/Tối:** Nút giao diện trên Header đổi chủ đề màu.
- Các nút mở modal, chuyển tab, lọc và Guided Tour chạy cục bộ ngay lập tức; chỉ thao tác gọi API mới hiển thị trạng thái đang xử lý.

## 6. Guided Tour

Mở **Hướng dẫn sử dụng** → **Bắt đầu hướng dẫn**. Tour đi theo thứ tự: (1) Tổng quan và Topbar, (2) Trang chủ — thử nhanh, (3) Sidebar, (4) Workspace (bao gồm tool **Thêm ngữ cảnh đối chiếu**, thẻ Context và số ký tự tệp), (5) Diễn đàn, (6) Lịch sử, Cài đặt và khu vực tài khoản (bao gồm `max_file_words`). Bước Context giải thích ranh giới giữa prompt cần kiểm chứng và ngữ cảnh riêng; tour không mở modal hay gửi nội dung. Trên điện thoại, tour tự mở Sidebar; khi mở từng modal, tour đi từ tổng quan đến các điều khiển bên trong. Nền giao diện được khóa để tránh bấm gửi, xóa hoặc sửa dữ liệu; dùng **Trước**, **Tiếp**, **Thoát** hoặc phím `Esc` để điều khiển. Khi thoát/hoàn tất, trạng thái giao diện ban đầu được khôi phục.

## 7. An toàn và giới hạn

- Không chia sẻ API key hoặc mật khẩu; thu hồi và tạo khóa mới nếu nghi bị lộ.
- Không xem nhận xét của mô hình về media hoặc mã SHA-256 là kết luận độc lập.
- Hash chỉ cho biết dữ liệu báo cáo có khớp với dấu vết đã lưu hay không; không chứng minh nội dung báo cáo đúng.
- Nguồn có thể thay đổi, bị gỡ hoặc thiếu ngữ cảnh. Hãy mở đường dẫn gốc và kiểm tra độc lập.
- Audio/video được gửi tới dịch vụ bên ngoài qua OpenRouter; chỉ tải lên nội dung bạn có quyền xử lý và tránh dữ liệu cá nhân/nhạy cảm.
