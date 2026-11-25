# FactAI Shield

Tài liệu hồ sơ đề tài KHKT, kiến trúc, thuật toán, giới hạn phương pháp, benchmark, cấu hình và hướng dẫn cài đặt được duy trì tại [README ở repository root](../../../README.md).

## Chạy ứng dụng từ thư mục này

```powershell
python -m pip install -r requirements.txt
python -m uvicorn main:app --reload
```

Sau khi chỉnh `client_src\app.bundle.js`, chạy `npm ci` (khi cần cài dependency) rồi `npm run build:protected-assets` để cập nhật `static\js\app.bundle.min.js`.

Exa Search/Contents dùng SDK `exa-py` (`exa-py>=2.29,<3`); mặc định gửi text 1.400 ký tự, Highlights 320 ký tự và loại trừ các nền tảng mạng xã hội. Người dùng có thể chỉnh các giới hạn và danh sách domain trong Cài đặt. Các khóa OpenRouter và Exa có thể cấu hình qua `.env` cạnh `config.py` hoặc qua Cài đặt sau khi đăng nhập. Không đưa secret vào Git. Xem [`instruction.md`](instruction.md) để biết các thao tác chính trên giao diện.
