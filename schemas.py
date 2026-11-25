# ==============================================================================
# FILE: schemas.py - ĐỊNH NGHĨA TOÀN BỘ PYDANTIC SCHEMAS CHO FACTAI SHIELD
# TÍCH HỢP: 4 NHÃN KẾT LUẬN CHUẨN, RESET MẬT KHẨU GMAIL 2 TRƯỜNG & METADATA
# PHIÊN BẢN: 4.0 - HỖ TRỢ TRẠNG THÁI STOPPED/CANCELLED CHO AI LIFECYCLE
# ==============================================================================

import re
from typing import List, Optional, Literal, Dict, Any, Union
from pydantic import BaseModel, Field, field_validator, model_validator

import config

# ------------------------------------------------------------------------------
# 1. SCHEMAS XÁC THỰC NGƯỜI DÙNG & TÀI KHOẢN
# ------------------------------------------------------------------------------

class RegisterRequest(BaseModel):
    username: str
    email: str
    password: str
    confirm_password: str
    fullname: Optional[str] = ""

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        clean_v = str(v).strip()
        if not clean_v:
            raise ValueError("Tên tài khoản (username) không được để trống.")
        if len(clean_v) < 3 or len(clean_v) > 30:
            raise ValueError("Tên tài khoản phải có độ dài từ 3 đến 30 ký tự.")
        if not re.match(r'^[a-zA-Z0-9_.-]+$', clean_v):
            raise ValueError("Tên tài khoản chỉ được chứa chữ cái, chữ số, dấu gạch dưới, gạch ngang và dấu chấm.")
        return clean_v

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        clean_v = str(v).strip().lower()
        if not clean_v:
            raise ValueError("Địa chỉ email không được để trống.")
        email_pattern = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$'
        if not re.match(email_pattern, clean_v):
            raise ValueError("Địa chỉ email không đúng định dạng hợp lệ (ví dụ: user@example.com).")
        return clean_v

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: str) -> str:
        clean_v = str(v).strip()
        if not clean_v:
            raise ValueError("Mật khẩu không được để trống.")
        if len(clean_v) < 6:
            raise ValueError("Mật khẩu bảo mật phải có ít nhất 6 ký tự.")
        return clean_v

    @field_validator("fullname")
    @classmethod
    def validate_fullname(cls, v: Optional[str]) -> str:
        return str(v).strip() if v else ""

    @model_validator(mode="after")
    def check_passwords_match(self):
        if self.password != self.confirm_password:
            raise ValueError("Mật khẩu xác nhận không trùng khớp với mật khẩu đã nhập.")
        return self


class LoginRequest(BaseModel):
    username_or_email: str
    password: str
    admin_key: Optional[str] = None
    is_admin_mode: bool = False


class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        clean_v = str(v).strip()
        if len(clean_v) < 6:
            raise ValueError("Mật khẩu mới phải có ít nhất 6 ký tự.")
        return clean_v


class ForgotPasswordRequest(BaseModel):
    username: str
    email: str

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        clean_v = str(v).strip()
        if not clean_v:
            raise ValueError("Tên tài khoản (username) không được để trống.")
        return clean_v

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        clean_v = str(v).strip().lower()
        if not clean_v:
            raise ValueError("Vui lòng nhập địa chỉ email đã đăng ký.")
        email_pattern = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$'
        if not re.match(email_pattern, clean_v):
            raise ValueError("Địa chỉ email không đúng định dạng hợp lệ.")
        return clean_v


class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str
    confirm_password: str

    @field_validator("token")
    @classmethod
    def validate_token(cls, v: str) -> str:
        clean_v = str(v).strip()
        if not clean_v:
            raise ValueError("Mã xác thực OTP không được để trống.")
        return clean_v

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        clean_v = str(v).strip()
        if len(clean_v) < 6:
            raise ValueError("Mật khẩu mới phải có ít nhất 6 ký tự.")
        return clean_v

    @model_validator(mode="after")
    def check_passwords_match(self):
        if self.new_password != self.confirm_password:
            raise ValueError("Mật khẩu xác nhận không trùng khớp với mật khẩu mới.")
        return self


class BanUserRequest(BaseModel):
    is_banned: bool = True
    reason: Optional[str] = ""


class DeleteForumPostRequest(BaseModel):
    reason: str = Field(min_length=1, max_length=1000)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, value: str) -> str:
        clean_value = value.strip()
        if not clean_value:
            raise ValueError("Vui lòng cung cấp lý do xóa bài viết.")
        return clean_value


# ------------------------------------------------------------------------------
# 2. SCHEMAS CẤU HÌNH HỆ THỐNG (BYOK) & QUẢN TRỊ
# ------------------------------------------------------------------------------

class ConfigRequest(BaseModel):
    model: str
    api_key: str = ""
    exa_api_key: str = ""
    system_prompt: str
    max_prompt_words: int = 3500
    max_files: int = 5
    max_url_words: int = 3500
    max_audio_words: int = 3500
    audio_transcription_language: str = "vi-VN"
    exa_agent_effort: Literal[
        "minimal", "low", "medium", "high", "xhigh", "auto"
    ] = config.DEFAULT_EXA_AGENT_EFFORT
    exa_agent_timeout_seconds: int = Field(
        default=config.EXA_AGENT_TIMEOUT_SECONDS, ge=15, le=900
    )
    exa_agent_max_cost_dollars: float = Field(
        default=config.EXA_AGENT_MAX_COST_DOLLARS, ge=1, le=100
    )
    exa_max_results: int = Field(default=config.DEFAULT_EXA_MAX_RESULTS, ge=1, le=20)
    exa_include_domains: str = ""
    exa_exclude_domains: str = config.DEFAULT_EXA_EXCLUDE_DOMAINS
    exa_search_type: Optional[
        Literal["auto", "fast", "instant", "deep", "deep-reasoning"]
    ] = Field(default=None, deprecated=True)
    exa_text_max_chars: Optional[int] = Field(default=None, deprecated=True)
    exa_highlights_max_chars: Optional[int] = Field(default=None, deprecated=True)
    exa_category: Optional[
        Literal["", "news", "research paper", "company"]
    ] = Field(default=None, deprecated=True)


# ------------------------------------------------------------------------------
# 3. SCHEMAS DIỄN ĐÀN, BIỂU QUYẾT, BÌNH LUẬN & BÁO CÁO VI PHẠM
# ------------------------------------------------------------------------------

class VoteRequest(BaseModel):
    vote_type: str

    @field_validator("vote_type")
    @classmethod
    def validate_vote_type(cls, v: str) -> str:
        if v not in ["agree", "disagree"]:
            raise ValueError("Loại biểu quyết phải là 'agree' hoặc 'disagree'.")
        return v


class CommentRequest(BaseModel):
    text: str
    username: Optional[str] = ""

    @field_validator("text")
    @classmethod
    def validate_text(cls, v: str) -> str:
        clean = str(v).strip()
        if not clean:
            raise ValueError("Nội dung bình luận không được rỗng.")
        return clean





class ReportCreateRequest(BaseModel):
    reason: str
    notes: Optional[str] = ""

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        clean = str(v).strip()
        if not clean or len(clean) < 3:
            raise ValueError("Vui lòng chọn hoặc nhập lý do báo cáo cụ thể.")
        return clean


class CommentReportRequest(BaseModel):
    reason: str
    notes: Optional[str] = ""

    @field_validator("reason")
    @classmethod
    def validate_comment_report_reason(cls, v: str) -> str:
        clean = str(v).strip()
        if not clean or len(clean) < 3:
            raise ValueError("Vui lòng chọn hoặc cung cấp lý do báo cáo bình luận cụ thể.")
        return clean

    @field_validator("notes")
    @classmethod
    def validate_comment_report_notes(cls, v: Optional[str]) -> str:
        return str(v).strip() if v else ""


class ReportResolutionRequest(BaseModel):
    action: str


# ------------------------------------------------------------------------------
# 4. SCHEMAS KIỂM DUYỆT, ĐỐI SOÁT TRÙNG LẶP & TRỢ LÝ AI
# ------------------------------------------------------------------------------

class FollowupRequest(BaseModel):
    report_id: str
    question: str
    report_context: str = ""
    previous_run_id: Optional[str] = None


class DedupCheckRequest(BaseModel):
    prompt: str = ""
    urls: List[str] = []


class PaginationQuery(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    keyword: Optional[str] = ""


# ------------------------------------------------------------------------------
# 5. SCHEMAS TRUY XUẤT NGUỒN GỐC DỮ LIỆU & XÁC MINH BĂM TOÀN VẸN
# ------------------------------------------------------------------------------

DomainClassificationType = Literal[
    "OFFICIAL_GOV",
    "OFFICIAL_MEDIA",
    "SOCIAL_MEDIA",
    "GENERAL_WEB"
]

StandardVerdictType = Literal[
    "ĐÚNG",
    "SAI",
    "ĐÚNG MỘT PHẦN",
    "CHƯA THỂ XÁC ĐỊNH",
    "BÀI ĐĂNG CỘNG ĐỒNG"
]

# [VẤN ĐỀ 4] Bổ sung các trạng thái vòng đời tác vụ AI
TaskLifecycleStatusType = Literal[
    "PROCESSING",
    "COMPLETED",
    "ERROR",
    "STOPPED",
    "CANCELLED",
    "IDLE"
]


class SourceVerifiedItem(BaseModel):
    index: int = 1
    title: str = ""
    uri: str = ""
    url: str = ""
    domain: str = ""
    domain_class: DomainClassificationType = "GENERAL_WEB"
    scraped_at: str = ""
    http_status: int = 200
    content_hash: str = ""
    snippet_preview: str = ""
    confidence: Optional[Union[str, float]] = None
    field: Optional[str] = None


class VerdictItem(BaseModel):
    verdict: StandardVerdictType = "CHƯA THỂ XÁC ĐỊNH"
    badge: str = "🟡"
    score: Optional[float] = None
    display_score: str = "Chưa chấm điểm"


class VerificationReportResponse(BaseModel):
    report_id: str
    is_valid: bool
    calculated_hash: str
    stored_hash: Optional[str] = None
    created_at: str
    verdict: str
    badge: str
    sources_count: int
    sources: List[SourceVerifiedItem] = []
    message: str


# ------------------------------------------------------------------------------
# 6. SCHEMAS ACOUSTIC FORENSICS & SPEECH-TO-TEXT
#    [VẤN ĐỀ 1] Mở rộng cho Soundscape & Non-Verbal Forensics
# ------------------------------------------------------------------------------

AudioRiskLevelType = Literal[
    "NATURAL_LIKELY",
    "LOW_RISK_MILD_ANOMALY",
    "MEDIUM_RISK_SUSPICIOUS",
    "HIGH_RISK_DEEPFAKE",
    "UNKNOWN"
]


class AudioForensicMetrics(BaseModel):
    duration_seconds: float = 0.0
    sample_rate: int = 16000
    channels: int = 1
    sample_width: int = 2
    rms_energy: float = 0.0
    peak_amplitude: float = 0.0
    dynamic_range_db: float = 0.0
    silence_ratio: float = 0.0
    cadence_coefficient: float = 0.0
    clipping_ratio: float = 0.0
    zero_crossing_rate: float = 0.0
    spectral_centroid_hz: float = 0.0
    spectral_rolloff_hz: float = 0.0
    noise_floor_db: float = 0.0
    breath_ratio: float = 0.0
    pitch_mean_hz: float = 0.0
    pitch_std_hz: float = 0.0
    pitch_min_hz: float = 0.0
    pitch_max_hz: float = 0.0
    voiced_ratio: float = 0.0
    jitter_percent: float = 0.0
    shimmer_percent: float = 0.0
    risk_score: float = 0.0
    risk_level: AudioRiskLevelType = "UNKNOWN"
    anomaly_details: List[str] = []


class AudioForensicReport(BaseModel):
    filename: str = ""
    transcript: str = ""
    transcript_language: str = "vi-VN"
    transcript_word_count: int = 0
    forensic_metrics: AudioForensicMetrics = Field(default_factory=AudioForensicMetrics)
    acoustic_profile_text: str = ""
    processing_status: str = "PENDING"
    error_message: str = ""


class AudioTranscriptResponse(BaseModel):
    status: str = "success"
    filename: str = ""
    transcript: str = ""
    language: str = "vi-VN"
    word_count: int = 0
    forensics: Optional[AudioForensicMetrics] = None
    message: str = ""


# ------------------------------------------------------------------------------
# 7. SCHEMAS MỞ RỘNG MEDIA METADATA
# ------------------------------------------------------------------------------

class MediaMetadataItem(BaseModel):
    type: Literal["image", "video", "audio", "document"] = "document"
    file_url: str = ""
    filename: str = ""
    extracted_text: str = ""
    forensics: Optional[AudioForensicMetrics] = None


class FactCheckRequestPayload(BaseModel):
    prompt: str = ""
    report_id: str = ""
    urls: List[str] = []
    reused_media: List[MediaMetadataItem] = []


# ------------------------------------------------------------------------------
# 8. [VẤN ĐỀ 4] SCHEMA CHO TÁC VỤ & TRẠNG THÁI AI LIFECYCLE
# ------------------------------------------------------------------------------

class TaskStatusResponse(BaseModel):
    task_id: str
    user_id: Optional[str] = None
    prompt: str = ""
    status: TaskLifecycleStatusType = "PROCESSING"
    created_at: str = ""
    progress_text: str = ""
    error: Optional[str] = None
    is_active_memory: bool = True
    report: Optional[Dict[str, Any]] = None


class CancelTaskResponse(BaseModel):
    status: str = "success"
    message: str = ""
    task_id: str = ""
    new_status: TaskLifecycleStatusType = "STOPPED"