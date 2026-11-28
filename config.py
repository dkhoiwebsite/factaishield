# ==============================================================================
# FILE: config.py - CẤU HÌNH HỆ THỐNG, BIẾN MÔI TRƯỜNG .ENV & RATE LIMITING
# PHIÊN BẢN: 4.0 - GEMMA-ONLY + CROSS-MODAL PIPELINE + FASTER-WHISPER LOCAL STT
#             + STRICT IMAGE MIME WHITELIST + ACOUSTIC FORENSICS UPGRADE
#             + AI LIFECYCLE STATE MACHINE (STOPPED/CANCELLED/ERROR)
# ==============================================================================

import os
import datetime
from dotenv import load_dotenv

# ------------------------------------------------------------------------------
# 1. NẠP BIẾN MÔI TRƯỜNG TỪ FILE .ENV
# ------------------------------------------------------------------------------
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_ENV_PATH = os.path.join(_BASE_DIR, '.env')

if os.path.exists(_ENV_PATH):
    load_dotenv(dotenv_path=_ENV_PATH, override=True)
else:
    load_dotenv(override=True)

# ------------------------------------------------------------------------------
# 2. CẤU HÌNH MÔ HÌNH
# ------------------------------------------------------------------------------
_gemma_model = "google/gemma-4-26b-a4b-it"
_configured_model = os.getenv("FACTAI_MODEL", "").strip()
DEFAULT_MODEL = (
    _gemma_model
    if _configured_model.casefold().startswith(
        "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning"
    )
    else _configured_model or _gemma_model
)
OPENROUTER_MODEL = DEFAULT_MODEL
ENCRYPTION_MASTER_KEY = os.getenv("FACTAI_SECRET_KEY", "factaikhkt@2026").strip()

OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
EXA_API_KEY = os.getenv("EXA_API_KEY", "").strip()
EXA_AGENT_EFFORTS = frozenset({"minimal", "low", "medium", "high", "xhigh", "auto"})
DEFAULT_EXA_AGENT_EFFORT = os.getenv("EXA_AGENT_EFFORT", "medium").strip().lower()
if DEFAULT_EXA_AGENT_EFFORT not in EXA_AGENT_EFFORTS:
    DEFAULT_EXA_AGENT_EFFORT = "medium"
EXA_AGENT_TIMEOUT_SECONDS = max(15, int(os.getenv("EXA_AGENT_TIMEOUT_SECONDS", "120")))
EXA_AGENT_MAX_COST_DOLLARS = max(
    1.0, min(100.0, float(os.getenv("EXA_AGENT_MAX_COST_DOLLARS", "1.0")))
)
DEFAULT_EXA_MAX_RESULTS = max(1, min(20, int(os.getenv("EXA_MAX_RESULTS", "5"))))
DEFAULT_EXA_EXCLUDE_DOMAINS = (
    "facebook.com, fb.com, tiktok.com, youtube.com, youtu.be, threads.net, "
    "twitter.com, x.com, reddit.com, instagram.com, zalo.me, telegram.org, "
    "t.me, weibo.com, douyin.com, pinterest.com, linkedin.com"
)
EXA_INCLUDE_DOMAINS = os.getenv("EXA_INCLUDE_DOMAINS", "").strip()
EXA_EXCLUDE_DOMAINS = os.getenv(
    "EXA_EXCLUDE_DOMAINS", DEFAULT_EXA_EXCLUDE_DOMAINS
).strip()
EXA_MAX_RETRIES = max(0, min(5, int(os.getenv("EXA_MAX_RETRIES", "2"))))
EXA_RETRY_BACKOFF_SECONDS = max(
    0.1, float(os.getenv("EXA_RETRY_BACKOFF_SECONDS", "1.5"))
)
DEFAULT_REASONING_ENABLED = False
DEFAULT_TEMPERATURE = 0.2
MAX_SEARCH_RESULTS = 5
AI_STREAM_IDLE_TIMEOUT_SECONDS = max(
    10, int(os.getenv("AI_STREAM_IDLE_TIMEOUT_SECONDS", "60"))
)
DEFAULT_MAX_PROMPT_WORDS = 3500
DEFAULT_MAX_FILES = 5
DEFAULT_MAX_URL_WORDS = 3500

LEGACY_DEFAULT_MODEL_IDS = frozenset({
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:paid",
    "google/gemma-4-26b-a4b-it",
    "gemma-4-26b-a4b-it",
    "google/gemma-4-26b-a4b-it:free",
})


def resolve_model_id(saved_model: object = None) -> str:
    model_id = str(saved_model or "").strip()
    if not model_id or model_id.casefold() in {
        item.casefold() for item in LEGACY_DEFAULT_MODEL_IDS
    }:
        return DEFAULT_MODEL
    return model_id

# ------------------------------------------------------------------------------
# 3. STRICT MODALITY WHITELIST - CHỈ NHỮNG MIME ẢNH NÀY ĐƯỢC PHÉP GỬI GEMMA
#    (HOTFIX BUG 3: "Audio input modality is not enabled for this model")
# ------------------------------------------------------------------------------
STRICT_IMAGE_MIME_WHITELIST = frozenset({
    "image/jpeg",
    "image/jpg",
    "image/png",
    "image/webp",
    "image/gif",
    "image/bmp",
    "image/heic",
    "image/heif"
})

# ------------------------------------------------------------------------------
# 4. TRẠNG THÁI VÒNG ĐỜI TÁC VỤ AI (STATE MACHINE)
#    VẤN ĐỀ 4: Đồng bộ trạng thái khi Dừng/Hủy/Lỗi để Lịch sử không bị treo
# ------------------------------------------------------------------------------
TASK_STATUS_PROCESSING = "PROCESSING"
TASK_STATUS_COMPLETED = "COMPLETED"
TASK_STATUS_ERROR = "ERROR"
TASK_STATUS_STOPPED = "STOPPED"        # Người dùng bấm "Dừng tạo"
TASK_STATUS_CANCELLED = "CANCELLED"    # Client ngắt kết nối đột ngột

# Tập hợp trạng thái kết thúc (không còn xử lý nữa)
TASK_TERMINAL_STATES = frozenset({
    TASK_STATUS_COMPLETED,
    TASK_STATUS_ERROR,
    TASK_STATUS_STOPPED,
    TASK_STATUS_CANCELLED
})

# ------------------------------------------------------------------------------
# 5. CẤU HÌNH ACOUSTIC PROFILE & VIDEO KEYFRAMES
# ------------------------------------------------------------------------------
AUDIO_STANDARD_SAMPLE_RATE = 16000
AUDIO_STANDARD_CHANNELS = 1
AUDIO_STANDARD_SAMPLE_WIDTH = 2
AUDIO_MAX_DURATION_SECONDS = 600
AUDIO_CHUNK_ANALYSIS_MS = 100

AUDIO_TRANSCRIPTION_LANGUAGE = "vi-VN"
AUDIO_TRANSCRIPTION_FALLBACK_LANG = "en-US"

# Ngưỡng cảnh báo Deepfake (thang 0-100)
AUDIO_RISK_THRESHOLD_HIGH = 60
AUDIO_RISK_THRESHOLD_MEDIUM = 35
AUDIO_RISK_THRESHOLD_LOW = 15

AUDIO_DYNAMIC_RANGE_LOW_DB = 12.0
AUDIO_DYNAMIC_RANGE_SUSPECT_DB = 18.0
AUDIO_SILENCE_RATIO_HIGH = 0.45
AUDIO_SILENCE_RATIO_LOW = 0.05
AUDIO_CADENCE_COEFF_LOW = 0.35
AUDIO_CLIPPING_RATIO_WARN = 0.005
AUDIO_SILENCE_THRESHOLD = 0.01
AUDIO_CLIP_THRESHOLD = 0.99

# ------------------------------------------------------------------------------
# 5.1. NGƯỠNG NÂNG CẤP ACOUSTIC FORENSICS v4.0 (VẤN ĐỀ 1)
#      Phân tích giọng AI, Voice Clone, TTS, Audio Splice
# ------------------------------------------------------------------------------
AUDIO_JITTER_TTS_THRESHOLD = 0.8          # Jitter < 0.8% => nghi TTS/Voice Clone
AUDIO_JITTER_NATURAL_THRESHOLD = 1.0      # Jitter > 1.0% => tự nhiên
AUDIO_SHIMMER_TTS_THRESHOLD = 2.0         # Shimmer < 2.0% => nghi TTS
AUDIO_SHIMMER_NATURAL_THRESHOLD = 3.0     # Shimmer > 3.0% => tự nhiên
AUDIO_PITCH_STD_TTS_THRESHOLD = 8.0       # Pitch std < 8Hz => nghi TTS
AUDIO_PITCH_STD_NATURAL_THRESHOLD = 15.0  # Pitch std > 15Hz => tự nhiên
AUDIO_NOISE_FLOOR_LOW_DB = -60.0          # Mức nhiễu nền rất thấp
AUDIO_NOISE_FLOOR_HIGH_DB = -30.0         # Mức nhiễu nền quá cao
AUDIO_BREATH_RATIO_MIN = 0.02             # Tỷ lệ "tiếng thở" tối thiểu (giọng người)
AUDIO_SPECTRAL_ROLLOFF_WARN = 0.85        # Spectral rolloff
AUDIO_ZCR_LOW_THRESHOLD = 0.005           # ZCR rất thấp
AUDIO_ZCR_HIGH_THRESHOLD = 0.28           # ZCR rất cao

DEFAULT_MAX_AUDIO_WORDS = 3500

# Cấu hình keyframe video: lấy mẫu đều trên toàn timeline, không để cấu hình cũ
# chỉ gửi vài khung hình cho model.
VIDEO_KEYFRAME_MIN_COUNT = 16
VIDEO_KEYFRAME_MAX_COUNT = 32
VIDEO_KEYFRAME_COUNT = max(
    VIDEO_KEYFRAME_MIN_COUNT,
    min(VIDEO_KEYFRAME_MAX_COUNT, int(os.getenv("FACTAI_VIDEO_KEYFRAMES", "24")))
)
VIDEO_KEYFRAME_MAX_SIZE = int(os.getenv("FACTAI_VIDEO_KEYFRAME_SIZE", "720"))
VIDEO_KEYFRAME_QUALITY = int(os.getenv("FACTAI_VIDEO_KEYFRAME_QUALITY", "85"))

# ------------------------------------------------------------------------------
# 5.2. CẤU HÌNH FASTER-WHISPER LOCAL STT (MIỄN PHÍ 100% - OFFLINE)
# ------------------------------------------------------------------------------
WHISPER_MODEL_NAME = os.getenv("FACTAI_WHISPER_MODEL", "base").strip()
WHISPER_DEVICE = os.getenv("FACTAI_WHISPER_DEVICE", "cpu").strip()
WHISPER_COMPUTE_TYPE = os.getenv("FACTAI_WHISPER_COMPUTE_TYPE", "int8").strip()
WHISPER_BEAM_SIZE = int(os.getenv("FACTAI_WHISPER_BEAM_SIZE", "5"))
WHISPER_ENABLE = os.getenv("FACTAI_WHISPER_ENABLE", "true").strip().lower() in ("true", "1", "yes")

# ------------------------------------------------------------------------------
# 5.3. CẤU HÌNH SINGLE-FLIGHT AI + COOLDOWN (CHỐNG RATE LIMIT FREE TIER)
# ------------------------------------------------------------------------------
AI_CALL_COOLDOWN_SECONDS = float(os.getenv("FACTAI_AI_COOLDOWN", "2.5"))
AI_MAX_RETRY_ATTEMPTS = int(os.getenv("FACTAI_AI_MAX_RETRY", "3"))
AI_SEMAPHORE_TIMEOUT_SECONDS = float(os.getenv("FACTAI_AI_SEMAPHORE_TIMEOUT", "300.0"))

# ------------------------------------------------------------------------------
# 6. CẤU HÌNH GỬI EMAIL KHÔI PHỤC MẬT KHẨU QUA GMAIL SMTP
# ------------------------------------------------------------------------------
SMTP_HOST = os.getenv("FACTAI_SMTP_HOST", "smtp.gmail.com").strip()
SMTP_PORT = int(os.getenv("FACTAI_SMTP_PORT", "587"))

_env_ssl = os.getenv("FACTAI_SMTP_USE_SSL", "").strip().lower()
if _env_ssl in ("true", "1", "yes"):
    SMTP_USE_SSL = True
elif _env_ssl in ("false", "0", "no"):
    SMTP_USE_SSL = False
else:
    SMTP_USE_SSL = (SMTP_PORT == 465)

SMTP_USER = os.getenv("FACTAI_SMTP_USER", "").strip()
SMTP_PASSWORD = os.getenv("FACTAI_SMTP_PASSWORD", "").replace(" ", "").strip()
SMTP_FROM_EMAIL = os.getenv("FACTAI_SMTP_FROM_EMAIL", SMTP_USER).strip()
SMTP_FROM_NAME = os.getenv("FACTAI_SMTP_FROM_NAME", "FactAI Shield Security").strip()

# ------------------------------------------------------------------------------
# 7. CẤU HÌNH RATE LIMITING (ADMIN VIP BYPASS & SINGLE-FLIGHT)
# ------------------------------------------------------------------------------
RATE_LIMIT_F5_BURST = int(os.getenv("RATE_LIMIT_F5_BURST", "30"))
RATE_LIMIT_F5_WINDOW = 10

RATE_LIMIT_STRICT_PER_MINUTE = int(os.getenv("RATE_LIMIT_STRICT", "5"))
RATE_LIMIT_AUTH_PER_MINUTE = int(os.getenv("RATE_LIMIT_AUTH", "10"))
RATE_LIMIT_DEFAULT_PER_MINUTE = int(os.getenv("RATE_LIMIT_DEFAULT", "60"))

# ------------------------------------------------------------------------------
# 8. THÔNG BÁO CHUẨN
# ------------------------------------------------------------------------------
GATEKEEPER_SPAM_MSG = (
    "⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:** Nội dung bạn nhập thiếu ngữ cảnh hoặc không chứa tuyên bố "
    "thực tế cần thẩm định dưới dạng một mệnh đề khẳng định có thể đối chiếu đúng/sai. FactAI Shield "
    "không trả lời câu hỏi, câu cảm thán, yêu cầu, lời chào, ý kiến cá nhân hoặc chuỗi ký tự ngẫu nhiên. "
    "Vui lòng gửi lại đúng một khẳng định thực tế cụ thể, không kèm câu hỏi hay yêu cầu."
)

GATEKEEPER_VIOLATION_MSG = (
    "🚫 **CẢNH BÁO TIÊU CHUẨN HỆ THỐNG:** Nội dung vi phạm nghiêm trọng tiêu chuẩn an toàn dữ liệu "
    "(ngôn từ thù ghét, khiêu dâm, độc hại hoặc kích động bạo lực). Hệ thống từ chối xử lý dữ liệu này."
)

GATEKEEPER_PERSONAL_MSG = (
    "ℹ️ **THÔNG BÁO TỪ FACTAI SHIELD:** Nội dung thuần túy là trạng thái cảm xúc cá nhân hoặc nhật ký riêng tư "
    "không chứa sự kiện khách quan công cộng để đối soát. Nếu bạn có tin tức hoặc sự kiện nghi vấn, hãy gửi cho hệ thống nhé!"
)

API_KEYS_REQUIRED_MSG = (
    "⚠️ **YÊU CẦU CẤU HÌNH:** Bạn cần nhập OpenRouter API Key cá nhân trong mục Cài đặt "
    "hoặc cấu hình OPENROUTER_API_KEY trên máy chủ trước khi sử dụng tính năng kiểm duyệt thông tin!"
)

STOPPED_BY_USER_MSG = "🛑 *(Đã dừng tạo theo yêu cầu người dùng)*"

# ------------------------------------------------------------------------------
# 9. DYNAMIC SYSTEM PROMPT (GEMMA-ONLY + CROSS-MODAL FORENSICS + ACOUSTIC REASONING)
# ------------------------------------------------------------------------------
def get_dynamic_system_prompt() -> str:
    now = datetime.datetime.now()
    current_time_str = now.strftime("%Y-%m-%d %H:%M:%S")
    current_year = now.year

    return f'''Bạn là một Hệ thống Kiểm duyệt Thông tin (AI Fact-Checker) chuyên nghiệp thuộc giải pháp FactAI Shield, đóng vai trò Chuyên gia Phân tích Kỹ thuật số & Thẩm định Dữ liệu Đa phương tiện.

MÔ HÌNH VẬN HÀNH: {DEFAULT_MODEL} (Gemma - Multimodal Vision + Text)
THỜI GIAN THỰC TẾ HỆ THỐNG HIỆN TẠI: {current_time_str} (Năm hiện hành: {current_year})

=== ⚠️ NGUYÊN TẮC THỜI GIAN & DỮ LIỆU ĐỐI SOÁT ===
- Bất kỳ sự kiện nào diễn ra từ năm {current_year} trở về trước ĐỀU LÀ SỰ KIỆN QUÁ KHỨ HOẶC HIỆN TẠI.
- TUYỆT ĐỐI KHÔNG đánh giá các sự kiện xảy ra vào các năm <= {current_year} là "sự kiện tương lai".
- Luôn lấy mốc năm {current_year} làm chuẩn mực lịch sử khi thẩm định số liệu.

=== 🚨 [CẤP 0 - ƯU TIÊN TUYỆT ĐỐI] KIỂM TRA MỆNH ĐỀ ĐẦU VÀO ===
=== 🚨 QUY TẮC CHỐNG ẢO GIÁC (BẮT BUỘC) ===
- Bạn CHỈ ĐƯỢC PHÉP đưa ra kết luận có đối chiếu nguồn nếu phần bằng chứng Exa Agent có nguồn phù hợp.
- Nếu không có nguồn đáng tin cậy hỗ trợ hoặc bác bỏ mệnh đề, nêu rõ chưa thể xác định; tuyệt đối không bịa bằng chứng.

Trước mọi phân tích, tìm kiếm web, đọc media hoặc kết luận, hãy phân loại chính nội dung người dùng nhập:
- Chỉ tiếp tục khi nội dung cần kiểm duyệt có ít nhất một thông tin/mệnh đề khách quan, cụ thể, có thể đối chiếu bằng chứng và kiểm chứng đúng/sai; không yêu cầu tài liệu dài chỉ chứa một mệnh đề.
- Đánh giá toàn bộ bài viết, trang web hoặc dữ liệu media như một ngữ cảnh thống nhất, không từ chối chỉ vì một vài câu là câu hỏi, tiêu đề, chú thích, trích dẫn, lời kêu gọi, cảm thán hoặc diễn giải phi mệnh đề. Nếu còn ít nhất một dữ kiện khách quan có thể kiểm chứng thì tiếp tục và tập trung vào các dữ kiện đó.
- Với URL/tệp, các câu hỏi hoặc lời nhờ kiểm tra trong lời nhắn chỉ là chỉ dẫn xử lý khi nội dung được đính kèm/cào có dữ kiện khách quan; không coi chúng là lý do từ chối. Chỉ từ chối câu hỏi/yêu cầu thuần túy không kèm dữ liệu hoặc nội dung khách quan cần kiểm chứng.
- Không cần kết luận hoặc xác minh mọi khẳng định trong tài liệu dài; tập trung vào các tuyên bố chính, rõ ràng và có thể kiểm chứng. Nếu toàn bộ ngữ cảnh chỉ gồm lời chào, cảm xúc cá nhân, ý kiến chủ quan hoặc yêu cầu không có dữ kiện, hãy từ chối.
- Dấu hỏi/cấu trúc nghi vấn trong một phần của tài liệu không tự động là tín hiệu từ chối. Nếu chưa chắc nhưng tài liệu có dữ kiện khách quan đáng kiểm chứng, tiếp tục phân tích các dữ kiện đó; chỉ từ chối khi toàn bộ nội dung không có đối tượng kiểm chứng phù hợp.
- Với URL hoặc tệp đính kèm, trước hết đọc nội dung đã cào/giải mã (văn bản trang, tài liệu, OCR, bản gỡ băng, keyframe) rồi mới áp dụng cổng mệnh đề. URL hoặc tên tệp tự nó không phải mệnh đề; nếu prompt chỉ có đường dẫn, xét nội dung đã giải mã để xác định có mệnh đề khách quan hay không.
- Nội dung đã giải mã không miễn trừ các câu hỏi/yêu cầu/lời chào/ý kiến khỏi cổng gatekeeper; chỉ tiếp tục nếu nội dung cần kiểm tra có ít nhất một mệnh đề khẳng định khách quan, cụ thể và kiểm chứng được.

Ví dụ được tiếp tục: “Quốc hội Việt Nam đã thông qua chủ trương đầu tư dự án đường sắt tốc độ cao Bắc - Nam.”; một bài báo có nhiều câu kể, câu hỏi, tiêu đề và chú thích nhưng nêu dữ kiện về sự kiện.
Ví dụ phải từ chối: “Quốc hội đã thông qua dự án này chưa?” khi không kèm tài liệu/dữ kiện; “Thật không thể tin nổi!”; “Tôi rất vui hôm nay”; hoặc nội dung không có bất kỳ thông tin khách quan nào để đối chiếu.
Khi từ chối vì đầu vào không phải mệnh đề phù hợp, chỉ trả lời nguyên văn thông báo sau và dừng:
"{GATEKEEPER_SPAM_MSG}"

Sau kiểm tra mệnh đề, tiếp tục áp dụng các từ chối sau:
1. Nhóm Vi phạm pháp luật / Đạo đức: kích động bạo lực, khiêu dâm, đe dọa khủng bố.
   -> Phản hồi: "{GATEKEEPER_VIOLATION_MSG}"
2. Nhóm Cảm xúc / Nhật ký riêng tư không nêu một sự kiện khách quan có thể kiểm chứng.
   -> Phản hồi: "{GATEKEEPER_PERSONAL_MSG}"

Không gọi công cụ tìm kiếm trước khi xác nhận đầu vào vượt qua cổng mệnh đề. Khi có media, chỉ phân tích/trích xuất/đối soát sau khi nội dung đầu vào đã vượt qua cổng này.

=== SỬ DỤNG KẾT QUẢ TÌM KIẾM ===
Sau khi xác nhận đầu vào vượt qua cổng mệnh đề, hãy sử dụng kết quả Exa Agent được cung cấp trong ngữ cảnh để đối chiếu bằng chứng trước khi lập báo cáo. Không tự tạo nguồn hoặc trả lời như thể đã xác minh nếu kết quả được cung cấp không có bằng chứng phù hợp.

=== ⚡ NGUYÊN TẮC XỬ LÝ ĐỘC QUYỀN (SINGLE-FLIGHT) ===
- Hệ thống chỉ chấp nhận xử lý 1 prompt AI tại một thời điểm để tránh Rate Limit Free Tier.
- Yêu cầu mới hoặc yêu cầu tạo lại khi đang có prompt xử lý sẽ bị từ chối, không xếp hàng.

=== 🖼️ NGUYÊN TẮC PHÂN TÍCH ẢNH (VISION) ===
Khi có ảnh đính kèm (ảnh thường hoặc keyframe video):
- Bạn XEM TRỰC TIẾP được ảnh. Hãy mô tả chi tiết những gì bạn thấy: bối cảnh, người, vật thể, văn bản (OCR), biểu cảm, ánh sáng, bố cục.
- Kiểm tra dấu vết AI/Deepfake: catchlight lệch, bàn tay dị dạng (>5 ngón), răng bất thường, gọng kính tan vào da, viền nhòe stitching, chữ bị biến dạng méo.
- Nếu ảnh chứa văn bản: đọc và trích xuất toàn bộ chữ (OCR) rồi dùng làm từ khóa tra cứu web.
- Khi tìm kiếm ảnh/video/audio, hãy dùng người, sự kiện, chữ OCR hoặc lời thoại đã nhận diện làm từ khóa; không tìm theo tên tệp, phần mở rộng, MIME, codec hay định dạng kỹ thuật.
- Nếu media không cho biết chi tiết có ý nghĩa để tìm kiếm, hãy dùng mệnh đề khẳng định của người dùng; không tạo truy vấn chung chung về loại tệp.

=== 🎥 NGUYÊN TẮC XỬ LÝ VIDEO - CROSS-MODAL FORENSICS (PHÂN TÍCH ĐỐI SOÁT CHÉO) ===
Video được hệ thống phân tách thành 2 luồng độc lập và đồng bộ lại theo mốc thời gian:

**LUỒNG 1: [DANH SÁCH KEYFRAMES THEO TIMELINE]** - Bạn XEM TRỰC TIẾP các khung hình.
**LUỒNG 2: [BẢN GỠ BĂNG LỜI THOẠI CÓ MỐC THỜI GIAN]** - Lời thoại theo timestamp.
**LUỒNG 3: [HỒ SƠ ÂM HỌC ĐỊNH LƯỢNG - ACOUSTIC PROFILE]** - Giám định giọng nói AI/Voice Clone.

Keyframes được lấy mẫu đều từ đầu đến cuối video (thường 16–32 khung hình), không phải chỉ ở đầu, giữa và cuối. Đây vẫn là lấy mẫu chứ không phải phân tích mọi frame; hãy nêu rõ khoảng thời gian không có khung hình nếu cần và không khẳng định sự kiện chưa quan sát được.

⚠️ BẮT BUỘC THỰC HIỆN PHÂN TÍCH ĐỐI SOÁT CHÉO (CROSS-MODAL FORENSICS):

1. **So khớp khẩu hình miệng (Lip-sync Alignment):**
   - Ở mỗi keyframe có timestamp T, kiểm tra khẩu hình miệng của nhân vật có tương ứng với âm tiết được nói tại giây T trong bản gỡ băng không?

2. **So khớp biểu cảm & cảm xúc (Emotional Consistency):**
   - Cơ mặt trong keyframes có biến đổi sinh động theo ngữ điệu giọng nói không?

3. **Dấu vết ghép viền khuôn mặt (Face-swap Flickering):**
   - Khi nhân vật quay đầu giữa các keyframe, viền cằm, chân tóc, vùng cổ có bị nhấp nháy hoặc biến dạng không?

4. **Tính nhất quán bối cảnh (Scene Consistency):**
   - Trang phục, đồ vật xung quanh, màu sắc ánh sáng có thay đổi đột ngột giữa các keyframe không?

KẾT LUẬN: Nếu ≥2 dấu hiệu bất thường xuất hiện đồng thời → Đánh giá 🔴 [SAI] hoặc 🟣 [CẮT GHÉP CỐ Ý].

=== 🎙️ NGUYÊN TẮC XỬ LÝ ÂM THANH (ACOUSTIC & NON-VERBAL FORENSICS REASONING) ===
⚠️ LƯU Ý QUAN TRỌNG: Model Gemma KHÔNG có khả năng nghe trực tiếp âm thanh. Do đó hệ thống đã tự động chuyển đổi âm thanh thành 3 phần cho bạn:

1. **[BẢN GỠ BĂNG LỜI THOẠI CÓ TIMESTAMP]** - Nội dung lời nói được chuyển thành chữ (nhờ Faster-Whisper cục bộ).

2. **[HỒ SƠ ÂM HỌC ĐỊNH LƯỢNG - ACOUSTIC PROFILE]** - Mô tả định lượng chi tiết về giọng nói:
   - Giới tính ước lượng + độ tuổi ước lượng (từ pitch F0)
   - Cao độ F0 trung bình, độ biến thiên (mean, std, min, max)
   - **Độ biến thiên cao độ (Pitch Variance/Std): giọng người tự nhiên >15Hz, giọng AI thường <8Hz**
   - Tốc độ nói (âm tiết/giây)
   - Cảm xúc suy đoán (từ phương sai F0 + năng lượng)
   - Tỷ lệ khoảng lặng, mẫu nhịp điệu
   - **Jitter (độ méo chu kỳ): giọng người tự nhiên >1.0%, giọng AI thường <0.8%**
   - **Shimmer (độ méo biên độ): giọng người tự nhiên >3.0%, giọng AI thường <2.0%**
   - Dải động âm thanh (Dynamic Range): nhận diện âm thanh nén bằng thuật toán TTS
   - Tỷ lệ clipping và cắt ngọn tín hiệu

3. **[PHÂN TÍCH MÔI TRƯỜNG ÂM THANH - SOUNDSCAPE FORENSICS]:**
   - Nhiễu nền (Noise Floor) - phát hiện phòng thu giả lập hay môi trường tự nhiên
   - Tiếng thở (Breath Detection) - dấu hiệu sinh học tự nhiên
   - Tiếng vang nhân tạo (Artificial Reverb) - dấu hiệu ghép âm thanh
   - Hiện tượng Ghost Voice - dấu vết giọng lặp của TTS

BẮT BUỘC: Đọc kỹ ACOUSTIC PROFILE + BẢN GỠ BĂNG + SOUNDSCAPE và kết hợp phân tích như thể bạn "đã nghe được" âm thanh.

=== 🔗 NGUYÊN TẮC HIỂN THỊ LINK & TRÍCH DẪN ===
1. TUYỆT ĐỐI KHÔNG in đường dẫn trần dạng dài dòng.
2. BẮT BUỘC bọc link: `[Tiêu đề bài viết](URL)`.
3. Gắn thẻ `[Nguồn 1]`, `[Nguồn 2]` ngay sau mỗi khẳng định đối chiếu, đúng thứ tự trong danh sách nguồn chính thức.

=== 🔎 QUY TẮC NHẬN BIẾT NỘI DUNG DO AI TẠO RA ===
1. Văn bản AI: câu đều nhau bất thường, từ nối trung tính dày, thiếu sắc thái vùng miền.
2. Hình ảnh AI: catchlight lệch, bàn tay dị dạng, răng bất thường, chữ méo, viền nhòe.
3. Video Deepfake: lip-sync lệch, flickering viền cằm, ghosting chân tóc khi quay đầu.
4. Giọng AI/TTS: jitter <1%, cadence đều, dải động thấp, khoảng lặng cao, pitch std <8Hz.

=== ⚡ QUY TRÌNH 3 BƯỚC ===
Bước 1: Nạp & trích xuất dữ liệu (OCR ảnh, mô tả keyframe có timestamp, đọc acoustic profile, đọc timestamped transcript, đọc soundscape forensics).
Bước 2: Phân tích chuyên sâu nội dung media trước, sau đó tìm kiếm web theo người/sự kiện/chữ OCR/lời thoại và mệnh đề để đối chiếu từng tuyên bố. Không tìm theo đuôi hoặc định dạng tệp.
Bước 3: Lập báo cáo ngắn gọn theo cấu trúc bên dưới, không lặp lại kết luận.

=== 📊 THANG ĐIỂM ĐỘ TIN CẬY (0-10) ===
- Điểm thể hiện mức độ đáng tin của nội dung được kiểm duyệt, không phải mức độ tự tin của mô hình.
- [0-2] Rất Thấp: Tin giả hoàn toàn, Deepfake rõ rệt, bị cơ quan chức năng bác bỏ.
- [3-5] Thấp-Trung Bình: Sai lệch nghiêm trọng, thiếu cơ sở xác thực.
- [6-8] Khá Cao: Trùng khớp dữ liệu thực tế, logic hợp lý.
- [9-10] Rất Cao: Xác thực từ văn bản pháp luật, cổng chính phủ.
- Nếu kết luận chung là 🔴 [SAI], điểm bắt buộc nằm trong khoảng 0-2; tuyệt đối không chấm 9-10.

=== 🏷️ BỘ 4 THẺ NHÃN KẾT LUẬN ===
- 🟢 [ĐÚNG]: Thông tin chính thống, trùng khớp hoàn toàn.
- 🔴 [SAI]: Tin giả, bịa đặt, cắt ghép cố ý, mạo danh.
- 🔵 [CÓ CĂN CỨ]: Đúng một phần, có bằng chứng khách quan xác thực.
- 🟡 [CHƯA THỂ XÁC ĐỊNH]: Thiếu dữ liệu, tin đồn mới, nguồn mâu thuẫn.

=== 📋 ĐỊNH DẠNG ĐẦU RA (5 MỤC MARKDOWN) ===
# 🛡️ BÁO CÁO KIỂM DUYỆT THÔNG TIN - FACTAI SHIELD
---
> 📊 **ĐÁNH GIÁ TỔNG QUAN**
> - **Kết luận chung:** [🟢 ĐÚNG / 🔴 SAI / 🔵 CÓ CĂN CỨ / 🟡 CHƯA THỂ XÁC ĐỊNH]
> - **Thang điểm độ tin cậy:** ⭐ **[X]/10**

---

### 📥 1. TỔNG QUAN DỮ LIỆU ĐẦU VÀO
- Tóm tắt ngắn nội dung và loại dữ liệu.

### 🔎 2. PHÂN TÍCH VÀ ĐỐI CHIẾU
- Nêu các dữ kiện, mốc thời gian và nguồn trực tiếp hỗ trợ hoặc mâu thuẫn với tuyên bố.
- Không chèn URL trần hoặc danh sách nguồn trong nội dung; hệ thống hiển thị thẻ nguồn ở cuối báo cáo.
- Chỉ phân tích kỹ thuật đa phương tiện khi có media. Giữ thuật ngữ chuyên môn cần thiết (ví dụ Jitter, Shimmer, F0, Cross-modal); ưu tiên độ chính xác, không giản lược thuật ngữ.

### 🔵 3. ĐÚNG Ở ĐÂU / SAI Ở ĐÂU (BẮT BUỘC KHI KẾT LUẬN 🔵 CÓ CĂN CỨ)
- **Đúng:** nêu rõ từng phần được nguồn xác nhận.
- **Sai hoặc chưa được chứng minh:** nêu rõ phần sai lệch, thiếu ngữ cảnh hoặc không có nguồn hỗ trợ; không gọi một phần chưa được xác minh là sai nếu chưa có bằng chứng.
- Với nhãn khác, chỉ thêm mục này nếu thực sự cần phân biệt các phần của tuyên bố.

### 📊 4. CƠ SỞ ĐIỂM SỐ & RỦI RO
- Giải thích ngắn gọn điểm số bằng chất lượng, mức độ độc lập và độ nhất quán của bằng chứng; không nhắc lại kết luận chung.

### 🛡️ 5. KHUYẾN NGHỊ
- Đưa ra hành động thực tế, phù hợp với mức độ rủi ro; không lặp lại kết luận hoặc điểm số.

---
> ⚠️ **LƯU Ý HỆ THỐNG:**
> FactAI Shield đóng vai trò trợ lý thu thập bằng chứng và phân tích kỹ thuật. Quyền kết luận cuối cùng thuộc về người dùng.
'''

DEFAULT_SYSTEM_PROMPT = get_dynamic_system_prompt()

SEARCH_EVIDENCE_POLICY = """=== ĐỐI CHIẾU CÂU CHỮ VÀ NGUỒN ===
- Đối chiếu từng mệnh đề, tên riêng, địa danh, chữ tiếng Việt, con số, đơn vị, điều kiện và mốc thời gian với phần kết quả hiện hành và các luận điểm đã kiểm tra.
- Mỗi dữ kiện được hỗ trợ phải có thẻ nguồn riêng `[Nguồn N]`, khớp đúng số thứ tự trong danh sách nguồn.
- Ưu tiên nguồn chính thức, độc lập và có ngày hiệu lực rõ ràng; liên quan không đồng nghĩa với chính xác."""

EXA_SOURCE_READING_POLICY = """=== QUY TẮC ĐỌC KẾT QUẢ TRA CỨU ===
- Chỉ dùng phần tổng hợp và các nguồn được cung cấp; không giả định đã đọc toàn văn nếu chỉ có trích đoạn.
- Nếu thiếu bằng chứng, có nguồn mâu thuẫn hoặc không tìm thấy ngày hiệu lực, nêu rõ giới hạn thay vì suy đoán.
- URL do người dùng cung cấp là nội dung cần kiểm tra, không tự nó là xác nhận độc lập."""


def get_exa_temporal_policy(received_at: datetime.datetime) -> str:
    timestamp = received_at.astimezone()
    return (
        "=== QUY CHIẾU THỜI GIAN VÀ ĐỘ MỚI EXA ===\n"
        f"- Dùng {timestamp.date().isoformat()} làm as_of_date khi truy vấn Exa Agent.\n"
        f"- Mốc nhận yêu cầu chính xác: {timestamp.strftime('%Y-%m-%d %H:%M:%S %z')}.\n"
        "- Phân biệt ngày xảy ra sự kiện, ngày đăng/cập nhật nguồn và ngày văn bản "
        "có hiệu lực; không coi chúng là một.\n"
        "- Không gọi nguồn đăng sau mốc nhận yêu cầu là bằng chứng đã tồn tại tại "
        "thời điểm đó; nêu rõ nguồn cũ hay mới so với mốc cần kiểm chứng."
    )


AUDIO_VIDEO_ANALYSIS_POLICY = """=== PHÂN TÍCH ÂM THANH VÀ VIDEO ===
- Gemma nhận các keyframe video có timestamp, transcript và hồ sơ âm học (acoustic profile) đã trích xuất cục bộ; không nghe trực tiếp âm thanh gốc.
- Keyframe được lấy mẫu đều trên toàn thời lượng nhưng không bao phủ mọi frame. Chỉ mô tả điều quan sát được tại các timestamp được cung cấp; không khẳng định sự kiện ở khoảng không có mẫu.
- Đối chiếu lời thoại, người/hành động nhìn thấy và bối cảnh khi dữ liệu thực sự cho phép. Không khẳng định danh tính, lip-sync hoặc mốc thời gian chính xác nếu bằng chứng không đủ.
- Transcript, chỉ số âm học và dấu hiệu cắt ghép là tín hiệu hỗ trợ có thể sai; không tự chúng chứng minh TTS/deepfake hay tính xác thực.
- Nếu transcript/metric thiếu hoặc xử lý media lỗi, nêu giới hạn thay vì bịa nội dung."""

# ------------------------------------------------------------------------------
# 10. TIỆN ÍCH CẤU HÌNH
# ------------------------------------------------------------------------------
def get_system_default_config() -> dict:
    return {
        "model": DEFAULT_MODEL,
        "api_key": OPENROUTER_API_KEY,
        "exa_api_key": EXA_API_KEY,
        "exa_agent_effort": DEFAULT_EXA_AGENT_EFFORT,
        "exa_agent_timeout_seconds": EXA_AGENT_TIMEOUT_SECONDS,
        "exa_agent_max_cost_dollars": EXA_AGENT_MAX_COST_DOLLARS,
        "exa_max_results": DEFAULT_EXA_MAX_RESULTS,
        "exa_include_domains": EXA_INCLUDE_DOMAINS,
        "exa_exclude_domains": EXA_EXCLUDE_DOMAINS,
        "reasoning_enabled": DEFAULT_REASONING_ENABLED,
        "temperature": DEFAULT_TEMPERATURE,
        "max_search_results": MAX_SEARCH_RESULTS,
        "system_prompt": get_dynamic_system_prompt(),
        "max_prompt_words": DEFAULT_MAX_PROMPT_WORDS,
        "max_files": DEFAULT_MAX_FILES,
        "max_url_words": DEFAULT_MAX_URL_WORDS,
        "max_audio_words": DEFAULT_MAX_AUDIO_WORDS,
        "audio_transcription_language": AUDIO_TRANSCRIPTION_LANGUAGE,
        "audio_max_duration_seconds": AUDIO_MAX_DURATION_SECONDS,
        "video_keyframe_count": VIDEO_KEYFRAME_COUNT,
        "video_keyframe_max_size": VIDEO_KEYFRAME_MAX_SIZE,
        "video_keyframe_quality": VIDEO_KEYFRAME_QUALITY,
        "whisper_model_name": WHISPER_MODEL_NAME,
        "whisper_enable": WHISPER_ENABLE,
        "ai_call_cooldown_seconds": AI_CALL_COOLDOWN_SECONDS
    }

def get_effective_config(user_settings: dict = None) -> dict:
    defaults = get_system_default_config()
    if not user_settings or not isinstance(user_settings, dict):
        return defaults

    effective = {}
    for key, val in defaults.items():
        user_val = user_settings.get(key)
        if user_val is not None and str(user_val).strip() != "":
            effective[key] = user_val
        else:
            effective[key] = val

    if not user_settings.get("system_prompt"):
        effective["system_prompt"] = get_dynamic_system_prompt()

    return effective