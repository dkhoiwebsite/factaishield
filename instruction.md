# 📘 HƯỚNG DẪN SỬ DỤNG VÀ QUY TRÌNH KIỂM DUYỆT - FACTAI SHIELD

---

## 🧭 1. Dữ Liệu Đầu Vào Được Hỗ Trợ
FactAI Shield tiếp nhận dữ liệu kiểm chứng dưới nhiều định dạng linh hoạt:
* **Văn bản & Liên kết:** Nhập câu tuyên bố, tin đồn hoặc dán trực tiếp đường dẫn bài báo nghi vấn vào khung nhập liệu.
* **Hình ảnh (Image / OCR):** Tải lên tệp ảnh, chụp từ Camera hoặc dán trực tiếp từ bộ nhớ tạm (`Ctrl+V`). Hệ thống tự động bóc tách chữ và rà soát lỗi chỉnh sửa.
* **Video & Âm thanh:** Tải tệp video (`.mp4`, `.mov`) hoặc ghi âm (`.mp3`, `.wav`) để phân tích tính nhất quán theo từng khung hình.
* **Tài liệu văn phòng:** Đính kèm các tệp PDF, Word (`.docx`), Excel (`.xlsx`) để trích xuất văn bản và đối soát bảng biểu.

---

## ⚡ 2. Quy Trình Kiểm Duyệt 3 Bước
1. **Bước 1 - Tiếp nhận dữ liệu:** Người dùng nhập nội dung hoặc đính kèm tệp tin vào thanh công cụ, nhấn nút **Kiểm Duyệt** (hoặc phím `Enter`).
2. **Bước 2 - Phân tích & Đối soát thực tế:**
   * Soi lỗi kỹ thuật đa phương tiện và phát hiện mâu thuẫn logic nội tại.
   * Dùng nội dung đầu vào để tìm kiếm bằng DuckDuckGo, cào các trang kết quả và đối chiếu dữ liệu từ web.
3. **Bước 3 - Xuất báo cáo & Xác minh nguồn gốc:** Hệ thống hoàn trả báo cáo Markdown gọn với một kết luận tổng quan, thang điểm độ tin cậy, thẻ nhãn phân loại, danh mục liên kết gốc và mã băm SHA-256 bảo đảm tính toàn vẹn.

---

## 🏷️ 3. Hệ Thống 4 Thẻ Nhãn Phân Loại Chuẩn

| Thẻ nhãn | Màu sắc | Ý nghĩa phân loại | Khuyến nghị hành động |
| :--- | :---: | :--- | :--- |
| **[ĐÚNG]** | 🟢 Xanh lục | Số liệu trùng khớp hoàn toàn với văn bản pháp lý, cổng thông tin chính phủ hoặc báo chí chính thống. | Thông tin có độ tin cậy rất cao. Có thể an tâm sử dụng. |
| **[SAI]** | 🔴 Đỏ | Tin giả hoàn toàn, nội dung bịa đặt, cắt ghép mạo danh hoặc có dấu hiệu trục lợi lừa đảo. | Cảnh báo nội dung sai lệch; tuyệt đối không chia sẻ. |
| **[CÓ CĂN CỨ]** | 🔵 Xanh lam | Thông tin phản ánh đúng một phần bản chất sự việc hoặc có bằng chứng xác thực một phần quan trọng. | Đọc kỹ phân tích chi tiết để nắm rõ bối cảnh cụ thể. |
| **[CHƯA THỂ XÁC ĐỊNH]** | 🟡 Vàng cam | Thiếu dữ liệu đối chứng, tin đồn mới phát sinh hoặc các nguồn tin chính thống đang mâu thuẫn lẫn nhau. | Thận trọng; theo dõi các thông cáo chính thức tiếp theo. |

---

## 📊 4. Thang Điểm Độ Tin Cậy (0/10 - 10/10)
* **[0/10 - 2/10] Rất Thấp:** Bị cơ quan chức năng bác bỏ, cắt ghép mạo danh rõ rệt. Gán nhãn 🔴 **[SAI]**.
* **[3/10 - 5/10] Thấp đến Trung Bình:** Sai lệch số liệu, suy đoán giật gân, nguồn tin không đủ độc lập. Gán nhãn 🟡 **[CHƯA THỂ XÁC ĐỊNH]**.
* **[6/10 - 8/10] Khá Cao:** Trùng khớp với phần lớn dữ liệu thực tế, logic hợp lý, có bằng chứng từ báo chí uy tín. Gán nhãn 🔵 **[CÓ CĂN CỨ]**.
* **[9/10 - 10/10] Rất Cao:** Xác thực hoàn toàn từ văn bản quy phạm pháp luật hoặc thông cáo báo chí chính thức. Gán nhãn 🟢 **[ĐÚNG]**.

---

## 🔑 5. Lấy và cấu hình OpenRouter API Key

1. Tạo hoặc sao chép API key trong tài khoản OpenRouter.
2. Trong FactAI Shield, mở **Cấu hình hệ thống** → nhập key vào ô **OpenRouter API Key** → lưu cấu hình. Khi triển khai máy chủ, có thể đặt biến môi trường `OPENROUTER_API_KEY`.

DuckDuckGo Search không yêu cầu API key và trả tối đa 5 kết quả; nội dung trang được cào trực tiếp trước khi gửi cho mô hình OpenRouter. Có thể đặt `AI_STREAM_IDLE_TIMEOUT_SECONDS` (mặc định 60 giây) để giới hạn thời gian chờ giữa các chunk.

Khóa OpenRouter được mã hóa và cấu hình riêng trong tài khoản FactAI Shield của bạn. Không gửi key cho người khác, không dán key vào bài đăng/bình luận và không đưa key vào mã nguồn, ảnh chụp màn hình hoặc kho Git công khai. Hãy thu hồi và tạo key mới nếu nghi ngờ key đã bị lộ. Việc sử dụng API có thể chịu giới hạn hoặc điều khoản của nhà cung cấp.
