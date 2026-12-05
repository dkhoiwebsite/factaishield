# FactAI Shield

**Tên đề tài:** **FactAI Shield — Hệ thống Thẩm định Thông tin Đa phương thức**

## 1. Tổng quan đề tài, tính cấp thiết và mục tiêu nghiên cứu

Tin sai lệch ngày càng xuất hiện đồng thời dưới dạng văn bản xuyên tạc, tin cũ được gắn nhãn mới, ảnh do AI tạo, giọng nói tổng hợp/nhân bản (TTS/Voice Clone) và video có âm thanh không khớp bối cảnh. Việc kiểm chứng thủ công tốn thời gian; các hệ thống dựa hoàn toàn vào mô hình lớn lại khó triển khai trong môi trường hạn chế tài nguyên.

FactAI Shield kết hợp kiểm chứng nguồn web với phân tích trực tiếp văn bản, ảnh, âm thanh và video bằng mô hình đa phương thức. Mục tiêu nghiên cứu:

1. Tách tuyên bố thành các luận điểm có thể đối chiếu, tìm nguồn độc lập và phân biệt dữ kiện hiện hành với bối cảnh lịch sử/ngày hiệu lực.
2. Tách audio/video thành transcript có timestamp, hồ sơ âm học và keyframe có timestamp trước khi đối chiếu bằng Gemma; nêu rõ đây là phân tích mẫu, không phải giám định pháp lý.
3. Duy trì hồ sơ báo cáo có thể kiểm tra tính toàn vẹn, đồng thời hỗ trợ tài khoản, BYOK, lịch sử và cộng đồng.
4. Giới hạn media 25 MB và số keyframe để giữ chi phí xử lý có kiểm soát; video được lấy mẫu đều trên toàn thời lượng thay vì chỉ gửi ba khung hình thưa.
5. Cho phép nạp tài liệu làm ngữ cảnh đối chiếu qua quy trình kiểm tra độ tin cậy hai bước, đồng thời cấu hình giới hạn đọc tệp và xem cảnh báo dung lượng văn bản trích xuất.

### Phạm vi và giả thuyết

Đây là công cụ hỗ trợ thu thập/đối chiếu bằng chứng, không phải cơ quan xác nhận sự thật. Audio/video được giải mã và xử lý cục bộ trước khi gửi transcript, hồ sơ âm học và ảnh keyframe cần thiết tới OpenRouter; cần cân nhắc quyền riêng tư khi tải media lên. Phân tích AI không thay thế giám định chuyên môn.

## 2. Chức năng và lĩnh vực ứng dụng

### Chức năng

- Kiểm chứng prompt, URL, ảnh, video, âm thanh WAV/MP3, PDF, DOCX, XLSX và văn bản được hỗ trợ; Exa Agent tìm kiếm/đọc nguồn, OpenRouter/Gemma tổng hợp.
- **Context Modal + Context Card:** Tool **Thêm ngữ cảnh đối chiếu** mở cửa sổ riêng để nhập/dán văn bản và URL, dán ảnh từ clipboard, chụp camera hoặc tải nhiều ảnh, video, audio WAV/MP3, PDF, Word, Excel, TXT/CSV. Preview cho phép xem ảnh, phóng to/xóa tệp và hiển thị số ký tự/số từ trích xuất cùng cảnh báo `max_file_words`. Sau khi áp dụng, thẻ Context ở phía trên `#previews` cho biết số tệp/ký tự và cho phép mở sửa hoặc xóa nhanh. State Context cô lập theo từng phiên chat; khi chuyển phiên, thẻ và dữ liệu được đồng bộ tương ứng.
- Prompt/luận điểm và tệp cần kiểm chứng luôn tách khỏi Context/URL/tệp tham chiếu. Bước 1 kiểm tra riêng độ tin cậy Context bằng gatekeeper, Exa Agent (nếu có nội dung công khai) và AI; kết luận **SAI** dừng và trả giải thích 5 mục. Các nhãn **ĐÚNG**, **ĐÚNG MỘT PHẦN** hoặc **CHƯA THỂ XÁC ĐỊNH** tiếp tục bước 2: AI đối chiếu prompt cùng tệp prompt với Context, không chạy Exa cho prompt và không tạo nguồn web giả.
- Settings cho phép đặt `max_file_words` (mặc định 6.000 từ, 500–200.000; ước tính 1 từ ≈ 6 ký tự). Thẻ tệp PDF/Word/Excel/TXT/CSV hiển thị số ký tự/số từ thực tế và cảnh báo khi vượt giới hạn; backend cắt có ghi chú, còn AI có trần context an toàn.
- Tài khoản đăng ký/đăng nhập, đổi và khôi phục mật khẩu bằng OTP email; khóa OpenRouter và Exa theo mô hình BYOK, mã hóa trước khi lưu.
- Tác vụ AI có trạng thái `PROCESSING`, `COMPLETED`, `ERROR`, `STOPPED`, `CANCELLED`; theo dõi tiến độ, stream báo cáo, dừng tác vụ và hỏi tiếp (Follow-up).
- Lịch sử, tìm kiếm, chia sẻ báo cáo, kiểm tra SHA-256; thông báo/hộp thư và Guided Tour.
- Diễn đàn: tạo/chia sẻ bài, bình luận văn bản hoặc media, vote đồng ý/không đồng ý, báo cáo bài/bình luận.
- Quản trị viên RBAC: quản lý người dùng, khóa/mở khóa, kiểm duyệt bài/bình luận và xử lý báo cáo.
- Trích lời thoại có timestamp và hồ sơ âm học cục bộ; video được biểu diễn bằng 16–32 keyframe lấy mẫu đều từ đầu đến cuối cùng transcript âm thanh.

### Năm lĩnh vực ứng dụng thực tiễn

| Lĩnh vực | Ứng dụng phù hợp | Giới hạn cần minh bạch |
|---|---|---|
| Báo chí – Truyền thông | Lập danh sách luận điểm/nguồn cần rà soát trước khi biên tập hoặc phát hành. | Không thay thế xác minh của phóng viên, biên tập viên hay việc liên hệ nguồn gốc. |
| Giáo dục – Nghiên cứu | Thực hành kiểm chứng, đánh giá nguồn và thảo luận dấu hiệu media. | Kết quả AI không phải kết quả nghiên cứu đã bình duyệt. |
| Doanh nghiệp | Sàng lọc thông tin công khai về thương hiệu để chuyển tới bộ phận chuyên môn. | Không dùng điểm tự động làm căn cứ duy nhất cho quyết định nhân sự/pháp lý. |
| Cơ quan chức năng | Hỗ trợ tiếp nhận, phân luồng thông tin công khai cần kiểm tra. | Không thay thế nghiệp vụ điều tra, giám định hoặc chứng cứ pháp lý. |
| Cộng đồng người dân | Rà soát tin đồn, ảnh, âm thanh và liên kết trước khi chia sẻ. | Cần mở nguồn gốc, kiểm tra thời điểm và không phát tán dữ liệu cá nhân. |

## 3. Kiến trúc hệ thống và cấu trúc mã nguồn

### Sơ đồ luồng End-to-End

```mermaid
flowchart TD
    U[Người dùng / Web UI] --> API[FastAPI: main.py]
    API --> AUTH[Auth, BYOK, rate limit, RBAC]
    API --> MEDIA{Tệp đa phương thức?}
    MEDIA -->|Audio| AUDIO[Local STT + acoustic profile]
    MEDIA -->|Video| VIDEO[Uniform timestamped keyframes + local audio STT]
    MEDIA -->|Text / URL / Image / Document| NORMALIZE[Normalize & extract]
    NORMALIZE --> GATE
    GATE[Gatekeeper: atomic claims] --> EXA[Exa Agent Runs API: grounding]
    GATE --> GEMMA[OpenRouter: Gemma 4 26B A4B]
    EXA --> GEMMA
    AUDIO --> GEMMA
    VIDEO --> GEMMA
    GEMMA --> FILTER[Stream filters + verdict constraints]
    UI[Workspace: uploaded context mode] --> TRUST[Trust check: gatekeeper + optional Exa + AI]
    TRUST -->|SAI: stop| FILTER
    TRUST -->|trusted or unknown| DIRECT[AI comparison without Exa for user prompt]
    DIRECT --> FILTER
    FILTER --> DB[(SQLite / Turso: AuditHistory, Forum)]
    FILTER --> U
    DB --> VERIFY[SHA-256 provenance / history / forum]
```

### Cây thư mục mã nguồn

```text
Fact_AI/
├── admin.py
├── architecture-overview.png
├── audio_transcriber.py
├── auth.py
├── config.py
├── core.py
├── database.py
├── DESIGN-claude.md
├── exa_search.py
├── factai_benchmark_report.png
├── index.html
├── main.py
├── models.py
├── schemas.py
├── stats_config.json
├── README.md
├── about.md
├── instruction.md
├── package.json
├── package-lock.json
├── railpack.json
├── requirements.txt
├── client_src/
│   └── app.bundle.js
├── scripts/
│   └── build_protected_assets.py
├── static/
│   ├── css/
│   │   └── styles.css
│   ├── images/
│   │   └── architecture-overview.png
│   └── js/
│       ├── app.bundle.min.js
│       └── settings.js
└── tests/
    ├── test_railway_history.py
    ├── test_requested_updates.py
    ├── test_uploaded_context_and_file_limits.py
    └── test_video_timeline.py
```

`factai_shield.db`, `.env`, `uploads/`, `node_modules/`, `.git/` và `__pycache__/` là dữ liệu cục bộ, cấu hình riêng hoặc nội dung sinh khi chạy/build; chúng không phải mã nguồn liệt kê ở trên. `static/js/app.bundle.min.js` được sinh từ `client_src/app.bundle.js` bởi `scripts/build_protected_assets.py`.

Các mô-đun chính: `main.py` cung cấp FastAPI endpoints và vòng đời tác vụ; `core.py` xử lý chuẩn hóa, gatekeeper, grounding, tổng hợp và lịch sử; `audio_transcriber.py` xử lý STT và hồ sơ âm học; `models.py`, `database.py`, `auth.py` phụ trách lưu trữ và tài khoản; `admin.py` cung cấp RBAC; `schemas.py` định nghĩa request/response; `static/js/settings.js` quản lý cấu hình và xem trước Markdown.

### API chính

| Nhóm | Endpoint tiêu biểu |
|---|---|
| Sức khỏe | `GET /api/ping`, `GET /health`, `GET /healthz` |
| Xác thực/tài khoản | `POST /api/auth/register`, `/login`, `/logout`, `/change-password`, `/forgot-password`, `/reset-password`, `/avatar`; `DELETE /api/auth/avatar`; `GET /api/auth/me` |
| BYOK/cấu hình | `GET/POST /api/config`, `POST /api/config/reset` |
| Kiểm chứng | `POST /api/chat`, `POST /api/followup`, `POST /api/check-dedup`, `POST /api/files/inspect` (yêu cầu đăng nhập và same-origin; trả số ký tự/từ trích xuất cho PDF/Word/Excel/TXT/CSV) |
| Task | `GET /api/tasks/{task_id}/status`, `GET /api/tasks/{task_id}/stream`, `POST /api/tasks/{task_id}/cancel` |
| Lịch sử/provenance | `GET /api/history`, `/api/history/search`, `/api/history/{report_id}`; `DELETE /api/history/{report_id}`; `POST /api/history/{report_id}/share`; `GET /api/verify/{report_id}` |
| Diễn đàn | `GET /api/forum`, `/api/forum/search`, `/api/forum/{post_id}`; `POST /api/forum/create`, `/{post_id}/vote`, `/{post_id}/comment`, `/{post_id}/comment-with-media`, `/{post_id}/report`, `/api/forum/comments/{comment_id}/report` |
| Thông báo | `GET /api/notifications`; `POST /api/notifications/{notification_id}/read`; `DELETE /api/notifications/{notification_id}` và `/api/notifications` |
| Quản trị | `GET /api/admin/users`, `/reports`, `/posts`; `POST /api/admin/users/{user_id}/ban|unban`; `GET /api/admin/reports/{post_id}`; `POST /api/admin/reports/{post_id}/dismiss`; `DELETE /api/admin/posts/{post_id}`, `/api/admin/comments/{comment_id}` |
| Benchmark/tài liệu | `GET /api/benchmark-metrics`, `GET /stats_config.json`, `GET /about.md`, `GET /instruction.md` |

## 4. Thuật toán và giải pháp công nghệ

### 4.1. Kiểm chứng nhiều bước và grounding

1. **Chuẩn hóa:** `normalize_input_data` làm sạch prompt, chuẩn hóa URL và tệp; giới hạn tệp dùng `max_file_words` theo từng tài liệu, ghi chú minh bạch khi cắt và áp dụng trần context của model. Endpoint `POST /api/files/inspect` báo số ký tự/từ trước khi gửi. Nội dung URL/tệp được coi là dữ liệu không đáng tin cậy, không phải chỉ thị.
2. **Gatekeeper:** bước phân loại kiểm tra nội dung đã giải mã. Với nhiều ảnh/keyframe, `_gatekeeper_media_content` chỉ giữ tối đa bốn ảnh đại diện để giảm độ trễ; các keyframe còn lại vẫn được chuyển tới bước tổng hợp cuối.
3. **Exa Agent:** `exa_search.AGENT_OUTPUT_SCHEMA` ràng buộc `as_of_date`, trạng thái xác minh, tóm tắt hiện hành, lịch sử, tối đa sáu `claim_checks` và giới hạn. Agent Runs nhận timestamp lúc tiếp nhận prompt, đọc/truy vấn nguồn và phân biệt ngày xảy ra, ngày đăng/cập nhật, ngày hiệu lực. URL do người dùng cung cấp là đối tượng thẩm định, không tự được xem là xác nhận độc lập; danh sách domain loại trừ có thể chặn các mạng xã hội phổ biến.
4. **Video lấy mẫu:** `extract_video_keyframes_with_timestamps` tạo tối thiểu 16 và tối đa 32 frame, có timestamp, trải đều từ frame đầu tới frame cuối. Với video dài, số frame tăng theo thời lượng đến giới hạn cấu hình; đây không phải phân tích mọi frame, vì vậy không thể đảm bảo bắt được mọi sự kiện ngắn.
5. **Tổng hợp/stream:** `google/gemma-4-26b-a4b-it` được gọi qua OpenRouter làm model mặc định. Gemma nhận các ảnh keyframe, transcript và acoustic profile; model không nhận hay nghe trực tiếp âm thanh gốc. Các bộ lọc `GeneratedSourceMarkupFilter`, `VietnameseCJKOutputFilter`, `ReportScoreStreamNormalizer` và `SourceJsonStreamSplitter` xử lý marker nguồn, văn bản đầu ra, điểm số và khối JSON citations. Retry của OpenRouter dùng exponential backoff có jitter; retry Exa có exponential backoff giới hạn.
6. **Nhãn:** hệ thống chuẩn hóa bốn kết luận và khoảng điểm: `ĐÚNG` 7–10, `SAI` 0–2, `ĐÚNG MỘT PHẦN` 3–6, `CHƯA THỂ XÁC ĐỊNH` 0–6. Điểm là hướng dẫn nhất quán cho mô hình, không phải xác suất đã hiệu chuẩn.

Context Modal gửi dữ liệu riêng qua multipart `POST /api/chat`: các trường `context_text`, `context_urls`, `context_files` và `reused_context_media` dành cho ngữ cảnh đối chiếu; `prompt`, `urls`, `files` và `reused_media` tiếp tục dành cho prompt/luận điểm cùng tệp cần kiểm chứng. Các phần media được phân biệt trong metadata JSON hiện có; không thêm hoặc đổi schema bảng DB. Caller cũ vẫn tương thích: nếu gửi `use_uploaded_context=true` nhưng không gửi trường Context mới, `files`/`reused_media` cũ được xử lý như ngữ cảnh như trước.

Chế độ Context dùng luồng riêng: bước 1 gatekeeper và AI chỉ nhận nội dung Context; Exa Agent chỉ chạy nếu Context có URL hoặc luận điểm công khai kiểm chứng được. AI đánh giá độ tin cậy Context theo báo cáo 5 mục. Chỉ nhãn **SAI** dừng quy trình; các nhãn **ĐÚNG**, **ĐÚNG MỘT PHẦN** và **CHƯA THỂ XÁC ĐỊNH** đều cho phép bước 2: AI nhận riêng prompt/tệp prompt cùng Context đã tin cậy để đối chiếu trực tiếp, không gọi Exa với prompt và trả `SOURCES_JSON` rỗng. Không có Context thì luồng kiểm chứng bình thường giữ nguyên.

### 4.2. Phân tích audio/video trước khi gửi Gemma

- `process_uploaded_file` giữ giới hạn media 25 MB. Video được giải mã thành keyframe JPEG; audio được trích theo thứ tự FFmpeg CLI, PyAV và pydub rồi chuẩn hóa thành WAV 16 kHz mono. Video không có track audio được ghi nhận riêng với lỗi giải mã. Transcript có timestamp và acoustic profile được đưa vào cùng nội dung keyframe.
- `extract_video_keyframes_with_timestamps` chọn các chỉ số frame đều từ đầu tới cuối video, mặc định 24, tối thiểu 16 và tối đa 32. Keyframe được resize và gửi xen kẽ với nhãn timestamp để Gemma có thể so sánh các thời điểm.
- Gatekeeper chỉ nhận tối đa bốn frame đại diện; bước tổng hợp cuối nhận toàn bộ keyframe đã chọn. Điều này tránh gửi đi toàn bộ ảnh nhiều lần trong cùng một lần phân tích.
- Gemma không nghe trực tiếp audio; STT và acoustic profile được tạo cục bộ. Kết luận về TTS, voice clone, cắt ghép hay đồng bộ hình–tiếng chỉ là dấu hiệu hỗ trợ, không thay thế giám định chuyên môn.
- Whisper thử nhận diện theo ngôn ngữ cấu hình trước; khi không ra transcript dù tín hiệu có giọng nói, hệ thống thử tự nhận diện ngôn ngữ và giảm ràng buộc VAD. Transcript/profil âm học được ưu tiên trong giới hạn ký tự và ngân sách context dành cho video.

### Tài khoản và Settings

- Người dùng có thể tải avatar JPEG/PNG/WEBP/GIF/BMP tối đa 3 MB hoặc đặt lại avatar chữ cái mặc định; backend kiểm tra MIME, nội dung ảnh và lưu bằng tên tệp ngẫu nhiên trong `uploads/avatars/`.
- Quy tắc lõi hệ thống trong Settings được render Markdown ở chế độ chỉ đọc. Định dạng đầu ra có chế độ xem trước/chỉnh sửa Markdown; dữ liệu gửi/lấy vẫn đồng bộ qua `/api/config`.
- `max_file_words` được lưu trong JSON cài đặt người dùng, không thêm cột DB; giới hạn từ 500 đến 200.000, mặc định 6.000. Giao diện quy đổi xấp xỉ sang ký tự, cảnh báo ngay sau khi kiểm tra tệp, và backend ghi rõ phần bị cắt nếu vượt cấu hình.
- Loading chỉ gắn với thao tác API. Nội dung `instruction.md` được cache trong trình duyệt sau lần tải đầu; Guided Tour và các thao tác UI cục bộ không dùng cooldown chung.

### 4.3. Khử trùng lặp ngữ nghĩa

`clean_canonical_url` bỏ scheme, `www`, query, fragment/trailing slash để đối chiếu canonical URL. Với prompt, `tokenize_and_clean_text` bỏ dấu tiếng Việt, tách token chữ/số và loại `STOPWORDS_SET`. Điểm token kết hợp Bag-of-Words cosine (`0,6`) và Token-Set (`0,4`); sau đó kết hợp với `difflib.SequenceMatcher` theo tỷ lệ `0,7/0,3`, lấy giá trị lớn hơn giữa token score và score kết hợp. Báo cáo hoàn tất có URL canonical trùng khớp hoặc semantic similarity `>=0,85` được trả như kết quả trùng.

### 4.4. Truy xuất nguồn gốc và toàn vẹn dữ liệu

`classify_source_domain` gán một trong bốn nhóm: `OFFICIAL_GOV`, `OFFICIAL_MEDIA`, `SOCIAL_MEDIA`, `GENERAL_WEB`. Hash báo cáo được tính bằng:

```text
SHA-256(report_id | created_at | ai_analysis | JSON(sources_verified, sort_keys=True))
```

`GET /api/verify/{report_id}` tính lại hash so với hash đã lưu. Nó phát hiện thay đổi dữ liệu được băm, nhưng không chứng minh báo cáo đúng hoặc nguồn ban đầu đáng tin cậy.

### 4.5. Bảo mật và điều phối

- Fernet với prefix `enc_fnt_` bảo vệ API key theo định dạng Fernet (AES-128-CBC + HMAC-SHA256); khóa gốc lấy từ `FACTAI_SECRET_KEY`.
- Mật khẩu dùng PBKDF2-HMAC-SHA256 100.000 vòng; so sánh bí mật/admin key dùng `secrets.compare_digest`.
- OTP khôi phục mật khẩu sáu chữ số gửi qua Gmail SMTP; cấu hình bằng các biến `FACTAI_SMTP_*`.
- Sliding-window limiter kết hợp giới hạn burst/F5 và giới hạn endpoint; middleware kiểm tra same-origin, xác thực session/RBAC và bảo vệ tệp/đường dẫn upload.
- `AsyncTaskManager` theo dõi vòng đời task; `asyncio.BoundedSemaphore(1)` giới hạn đồng thời một tác vụ AI. Stream có cơ chế dừng/hủy và giải phóng semaphore.

## 5. Hướng dẫn triển khai

### Chạy local

1. Cài Python tương thích với phiên bản FastAPI/Pydantic trong `requirements.txt`.
2. Từ thư mục dự án:

   ```powershell
   python -m pip install -r requirements.txt
   python -m uvicorn main:app --reload
   ```

3. Frontend đã có bundle tĩnh. Khi sửa `client_src/app.bundle.js`, chạy `npm ci` nếu chưa có dependencies, sau đó `npm run build:protected-assets`.

Chạy kiểm thử từ thư mục dự án bằng `python -m unittest discover -s tests` (hoặc chọn riêng `test_railway_history`, `test_video_timeline`, `test_requested_updates`, `test_uploaded_context_and_file_limits`). Bộ test video kiểm tra fallback PyAV khi thiếu FFmpeg; test tài khoản kiểm tra tải/xóa avatar.

### Railway Free (khuyến nghị)

Triển khai native bằng Railpack (không dùng Docker). `railpack.json` ép provider Python 3.13 để Railway không chọn nhầm Node do dự án có `package.json`; frontend production đã được đóng gói sẵn trong `static/js/app.bundle.min.js`. Start command lấy cổng từ `PORT`, bật proxy headers và chỉ chạy một worker vì task manager, rate limiter và semaphore lưu trạng thái trong RAM. Có thể cài FFmpeg CLI để ưu tiên giải mã nhanh; PyAV/pydub là các fallback nếu FFmpeg không dùng được.

Đặt các biến môi trường ứng dụng trên Railway (không đưa secret thật vào Git):

```dotenv
FACTAI_MODEL=google/gemma-4-26b-a4b-it
FACTAI_VIDEO_KEYFRAMES=24
DISABLE_KEEP_ALIVE=true
FACTAI_SECRET_KEY=<random-secret>
OPENROUTER_API_KEY=<your-key>
EXA_API_KEY=<your-key>
TURSO_DATABASE_URL=<libsql-url>
TURSO_AUTH_TOKEN=<database-token>
```

`FACTAI_VIDEO_KEYFRAMES` được giới hạn trong khoảng 16–32; `DISABLE_KEEP_ALIVE` tự tắt keep-alive trên Railway khi phát hiện `RAILWAY_ENVIRONMENT` hoặc `RAILWAY_PROJECT_ID`; chỉ đặt rõ `DISABLE_KEEP_ALIVE=false` nếu chủ động muốn bật ping. Tạo `FACTAI_SECRET_KEY` ổn định và bảo mật; thay khóa có thể khiến BYOK đã mã hóa không giải mã được. Có thể dùng `FACTAI_DB_PATH` cho SQLite thay Turso.

Startup kiểm tra `SELECT 1` và dừng nếu kết nối Turso/SQLite hoặc auto-migration thất bại; không bỏ qua lỗi schema. Khi dùng Turso, cung cấp cả `TURSO_DATABASE_URL` và `TURSO_AUTH_TOKEN`; giữ token, API keys và `FACTAI_SECRET_KEY` trong Railway Variables, không commit vào repository.

## 6. Giới hạn, đánh giá và hướng phát triển

- STT và acoustic profile phụ thuộc chất lượng audio, bộ nhận dạng và môi trường chạy. Keyframe chỉ lấy mẫu 16–32 thời điểm; sự kiện ngắn giữa các mẫu có thể bị bỏ lỡ, và kết quả không phải giám định pháp lý.
- Transcript, acoustic profile, keyframe và dữ liệu cần thiết được gửi tới OpenRouter; chính sách lưu/log của provider và endpoint miễn phí có thể khác nhau. Không tải lên nội dung cá nhân hoặc nhạy cảm nếu chưa đánh giá rủi ro quyền riêng tư.
- Exa có thể thiếu nguồn, chậm hoặc gặp nguồn mâu thuẫn. Hash chỉ bảo đảm so khớp bản ghi đã lưu; không chứng nhận tính đúng đắn. DB/media cũng phải được bảo vệ như dữ liệu người dùng.
- `stats_config.json` hiện khai báo các nhãn hiển thị như `60+` mẫu, `90.5%` và `< 2 phút`; đây là cấu hình UI, **không đủ để khẳng định benchmark đã được tái lập**. Endpoint `GET /api/benchmark-metrics` đọc tệp `../Benchmark/factai_benchmark_results.json`, trả 404 nếu chưa có kết quả. Báo cáo KHKT cần ghi rõ tập dữ liệu, phiên bản model, phần cứng, số lần chạy và phép đo RAM/độ trễ; không suy diễn benchmark từ giá trị UI.
- Hướng phát triển: xây dựng tập kiểm thử audio/video tiếng Việt có nhãn và quyền sử dụng rõ ràng; đo độ chính xác theo loại tác vụ, độ trễ, kích thước payload và tỷ lệ lỗi provider; so sánh model có kiểm soát và đánh giá độc lập trên Railway.

### Tiêu chí đánh giá đề xuất

| Khía cạnh | Đo lường cần ghi nhận |
|---|---|
| Hiệu năng | Peak RSS (MB), độ trễ, kích thước payload media, băng thông và tỷ lệ timeout/provider error. |
| Phân tích audio/video | Độ chính xác theo nhãn người đánh giá, loại nội dung và chất lượng tệp; tách riêng suy luận trực tiếp với dữ kiện cần nguồn web. |
| Kiểm chứng nguồn | Tỷ lệ citation mở được, độ phủ claim, tỷ lệ nguồn độc lập và mức nhất quán nhãn của người đánh giá. |
| Tính toàn vẹn | Tỷ lệ phát hiện thay đổi sau khi sửa từng trường được đưa vào hash. |

Chỉ công bố số đo sau khi chạy đúng quy trình và lưu dữ liệu kiểm thử, môi trường, cấu hình cùng kết quả thô.
