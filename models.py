# ==============================================================================
# FILE: models.py - SQLALCHEMY SYNCHRONOUS ORM MODELS CHO FACTAI SHIELD
# TÍCH HỢP: 4 NHÃN KẾT LUẬN CHUẨN, RESET TOKEN GMAIL, METADATA & SHA-256 PROVENANCE
# PHIÊN BẢN: 4.0 - HỖ TRỢ TRẠNG THÁI STOPPED/CANCELLED CHO AI LIFECYCLE
# ==============================================================================

import json
from typing import List, Optional
from sqlalchemy import (
    String,
    Text,
    Integer,
    Float,
    Boolean,
    ForeignKey,
    Index,
    UniqueConstraint
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from database import Base


def normalize_verdict_label(value: str) -> str:
    verdict = str(value or "").strip().upper()
    if "BÀI ĐĂNG CỘNG ĐỒNG" in verdict:
        return "BÀI ĐĂNG CỘNG ĐỒNG"
    if "ĐÚNG MỘT PHẦN" in verdict or "CÓ CĂN CỨ" in verdict:
        return "ĐÚNG MỘT PHẦN"
    if "CẮT GHÉP" in verdict or "SAI" in verdict:
        return "SAI"
    if (
        "CHƯA" in verdict
        or "MÂU THUẪN" in verdict
        or "KHÔNG CHÍNH XÁC" in verdict
    ):
        return "CHƯA THỂ XÁC ĐỊNH"
    if "ĐÚNG" in verdict:
        return "ĐÚNG"
    return "CHƯA THỂ XÁC ĐỊNH"


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(128), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    fullname: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    avatar_url: Mapped[str] = mapped_column(Text, default="", nullable=False)

    openrouter_api_key: Mapped[str] = mapped_column(Text, default="", nullable=False)
    exa_api_key: Mapped[str] = mapped_column(Text, default="", nullable=False)
    trial_uses_used: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    settings_json: Mapped[str] = mapped_column(Text, default="{}", nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_banned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    ban_reason: Mapped[str] = mapped_column(Text, default="", nullable=False)

    audit_histories: Mapped[List["AuditHistory"]] = relationship(
        "AuditHistory",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="select"
    )

    forum_posts: Mapped[List["ForumPost"]] = relationship(
        "ForumPost",
        back_populates="user",
        passive_deletes=True,
        lazy="select"
    )

    password_reset_tokens: Mapped[List["PasswordResetToken"]] = relationship(
        "PasswordResetToken",
        back_populates="user",
        cascade="all, delete-orphan",
        lazy="select"
    )

    def get_settings(self) -> dict:
        try:
            return json.loads(self.settings_json) if self.settings_json else {}
        except Exception:
            return {}

    def set_settings(self, settings_dict: dict) -> None:
        self.settings_json = json.dumps(settings_dict, ensure_ascii=False)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "email": self.email,
            "fullname": self.fullname or "",
            "avatar_url": self.avatar_url or "",
            "is_admin": bool(self.is_admin),
            "is_banned": bool(self.is_banned),
            "ban_reason": self.ban_reason or "",
            "created_at": self.created_at or "",
            "has_custom_settings": bool(self.settings_json and self.settings_json != "{}"),
            "has_configured_keys": bool(self.openrouter_api_key),
            "trial_uses_used": int(self.trial_uses_used or 0)
        }


class UserSession(Base):
    __tablename__ = "user_sessions"

    token: Mapped[str] = mapped_column(String(128), primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str] = mapped_column(String(128), nullable=False)
    fullname: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    expires_at: Mapped[str] = mapped_column(String(32), nullable=False)
    is_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    user: Mapped["User"] = relationship("User", back_populates="password_reset_tokens")

    __table_args__ = (
        Index("idx_pwd_reset_token_email", "token", "email"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "token": self.token,
            "user_id": self.user_id,
            "email": self.email,
            "expires_at": self.expires_at,
            "is_used": self.is_used,
            "created_at": self.created_at
        }


class AuditHistory(Base):
    __tablename__ = "audit_histories"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    username: Mapped[str] = mapped_column(String(64), default="Khách", nullable=False)

    user_prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    query_input: Mapped[str] = mapped_column(Text, default="", nullable=False)
    session_title: Mapped[str] = mapped_column(Text, default="", nullable=False)
    scraped_content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_url: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    url_titles: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    media_meta: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    verdict_label: Mapped[str] = mapped_column(String(64), default="CHƯA THỂ XÁC ĐỊNH", nullable=False)
    confidence_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ai_analysis: Mapped[str] = mapped_column(Text, default="", nullable=False)
    report_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)

    status: Mapped[str] = mapped_column(String(32), default="PROCESSING", nullable=False)
    is_public: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_shareable: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    group_tag: Mapped[str] = mapped_column(String(32), default="FACT_CHECK", nullable=False)

    google_search_queries: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    sources_verified: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    verification_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)

    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    user: Mapped[Optional["User"]] = relationship("User", back_populates="audit_histories")

    __table_args__ = (
        Index("idx_audit_user_created", "user_id", "created_at"),
        Index("idx_audit_user_status_created", "user_id", "status", "created_at"),
        Index("idx_audit_verification_hash", "verification_hash"),
    )

    def to_dict(self) -> dict:
        try:
            urls_list = json.loads(self.source_url) if self.source_url else []
        except Exception:
            urls_list = []

        try:
            url_titles_list = json.loads(self.url_titles) if self.url_titles else []
        except Exception:
            url_titles_list = []

        try:
            media_list = json.loads(self.media_meta) if self.media_meta else []
        except Exception:
            media_list = []

        try:
            sources_list = json.loads(self.sources_verified) if self.sources_verified else []
        except Exception:
            sources_list = []

        try:
            queries_list = json.loads(self.google_search_queries) if self.google_search_queries else []
        except Exception:
            queries_list = []

        cleaned_sources = []
        for s in sources_list:
            if isinstance(s, dict):
                cleaned_sources.append({
                    "index": s.get("index", 1),
                    "title": s.get("title", ""),
                    "uri": s.get("uri", s.get("url", "")),
                    "url": s.get("url", s.get("uri", "")),
                    "domain": s.get("domain", ""),
                    "domain_class": s.get("domain_class", "GENERAL_WEB")
                })

        return {
            "id": self.id,
            "user_id": self.user_id,
            "username": self.username,
            "timestamp": self.created_at,
            "status": self.status,
            "is_public": self.is_public,
            "is_shareable": self.is_shareable,
            "group": self.group_tag,
            "verdict_label": normalize_verdict_label(self.verdict_label),
            "query": self.query_input or self.user_prompt,
            "query_input": self.query_input or self.user_prompt,
            "session_title": self.session_title or "",
            "raw_prompt": self.user_prompt,
            "urls": urls_list,
            "url_titles": url_titles_list,
            "media": media_list,
            "scraped_content": self.scraped_content,
            "google_search_queries": queries_list,
            "sources_verified": cleaned_sources,
            "report_summary": self.report_summary,
            "full_report": self.ai_analysis,
            "verification_hash": self.verification_hash,
            "verdict_meta": {
                "verdict": normalize_verdict_label(self.verdict_label),
                "badge": self._get_badge_icon(),
                "score": (
                    int(self.confidence_score)
                    if self.confidence_score is not None
                    and float(self.confidence_score).is_integer()
                    else self.confidence_score
                ),
                "display_score": f"{self.confidence_score}/10" if self.confidence_score is not None else "Chưa chấm điểm"
            }
        }

    def _get_badge_icon(self) -> str:
        return {
            "ĐÚNG": "🟢",
            "SAI": "🔴",
            "ĐÚNG MỘT PHẦN": "🔵",
            "CHƯA THỂ XÁC ĐỊNH": "🟡",
            "BÀI ĐĂNG CỘNG ĐỒNG": "💬",
        }[normalize_verdict_label(self.verdict_label)]


class ForumPost(Base):
    __tablename__ = "forum_posts"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    origin_report_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    author_name: Mapped[str] = mapped_column(String(128), default="Thành viên", nullable=False)

    content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    attachment_url_or_base64: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    scraped_content: Mapped[str] = mapped_column(Text, default="", nullable=False)
    source_url: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    url_titles: Mapped[str] = mapped_column(Text, default="[]", nullable=False)

    verdict_label: Mapped[str] = mapped_column(String(64), default="BÀI ĐĂNG CỘNG ĐỒNG", nullable=False)
    confidence_score: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    ai_analysis: Mapped[str] = mapped_column(Text, default="", nullable=False)
    report_summary: Mapped[str] = mapped_column(Text, default="", nullable=False)

    agree_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    disagree_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    sources_verified: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    google_search_queries: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    verification_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)

    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    user: Mapped[Optional["User"]] = relationship("User", back_populates="forum_posts")
    comments: Mapped[List["ForumComment"]] = relationship(
        "ForumComment",
        back_populates="post",
        cascade="all, delete-orphan",
        order_by="ForumComment.created_at.asc()",
        lazy="selectin"
    )
    reports: Mapped[List["ForumReport"]] = relationship(
        "ForumReport",
        back_populates="post",
        cascade="all, delete-orphan",
        order_by="ForumReport.created_at.desc()",
        lazy="select"
    )

    __table_args__ = (
        Index("idx_forum_created", "created_at"),
        Index("idx_forum_verification_hash", "verification_hash"),
    )

    def to_dict(self) -> dict:
        try:
            urls_list = json.loads(self.source_url) if self.source_url else []
        except Exception:
            urls_list = []

        try:
            url_titles_list = json.loads(self.url_titles) if self.url_titles else []
        except Exception:
            url_titles_list = []

        try:
            media_list = json.loads(self.attachment_url_or_base64) if self.attachment_url_or_base64 else []
        except Exception:
            media_list = []

        try:
            sources_list = json.loads(self.sources_verified) if self.sources_verified else []
        except Exception:
            sources_list = []

        try:
            queries_list = json.loads(self.google_search_queries) if self.google_search_queries else []
        except Exception:
            queries_list = []

        cleaned_sources = []
        for s in sources_list:
            if isinstance(s, dict):
                cleaned_sources.append({
                    "index": s.get("index", 1),
                    "title": s.get("title", ""),
                    "uri": s.get("uri", s.get("url", "")),
                    "url": s.get("url", s.get("uri", "")),
                    "domain": s.get("domain", ""),
                    "domain_class": s.get("domain_class", "GENERAL_WEB")
                })

        comments_data = [c.to_dict() for c in (self.comments or [])]
        report_count = getattr(self, "_reports_count", None)
        if report_count is None:
            loaded_reports = self.__dict__.get("reports", [])
            report_count = sum(1 for report in loaded_reports if report.status == "PENDING")

        return {
            "id": self.id,
            "origin_report_id": self.origin_report_id,
            "user_id": self.user_id,
            "username": self.author_name,
            "timestamp": self.created_at,
            "status": "COMPLETED",
            "is_public": True,
            "is_shareable": True,
            "group": "FACT_CHECK" if self.origin_report_id else "COMMUNITY_POST",
            "query": self.content,
            "query_input": self.content,
            "raw_prompt": self.content,
            "urls": urls_list,
            "url_titles": url_titles_list,
            "media": media_list,
            "scraped_content": self.scraped_content,
            "google_search_queries": queries_list,
            "sources_verified": cleaned_sources,
            "report_summary": self.report_summary or (self.content[:250] + "..."),
            "full_report": self.ai_analysis or self.content,
            "verification_hash": self.verification_hash,
            "verdict_meta": {
                "verdict": normalize_verdict_label(self.verdict_label),
                "badge": self._get_badge_icon(),
                "score": (
                    int(self.confidence_score)
                    if self.confidence_score is not None
                    and float(self.confidence_score).is_integer()
                    else self.confidence_score
                ),
                "display_score": f"{self.confidence_score}/10" if self.confidence_score is not None else ("Thảo luận" if not self.origin_report_id else "Chưa chấm điểm")
            },
            "agree_count": self.agree_count,
            "disagree_count": self.disagree_count,
            "comments": comments_data,
            "reports_count": report_count
        }

    def _get_badge_icon(self) -> str:
        return {
            "ĐÚNG": "🟢",
            "SAI": "🔴",
            "ĐÚNG MỘT PHẦN": "🔵",
            "CHƯA THỂ XÁC ĐỊNH": "🟡",
            "BÀI ĐĂNG CỘNG ĐỒNG": "💬",
        }[normalize_verdict_label(self.verdict_label)]


class ForumComment(Base):
    __tablename__ = "forum_comments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    post_id: Mapped[str] = mapped_column(String(64), ForeignKey("forum_posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    author_name: Mapped[str] = mapped_column(String(128), default="Thành viên", nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    attachment_url_or_base64: Mapped[str] = mapped_column(Text, default="[]", nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    post: Mapped["ForumPost"] = relationship("ForumPost", back_populates="comments")

    __table_args__ = (
        Index("idx_forum_comments_post_created", "post_id", "created_at"),
    )

    def to_dict(self) -> dict:
        try:
            media = json.loads(self.attachment_url_or_base64) if self.attachment_url_or_base64 else []
        except (TypeError, json.JSONDecodeError):
            media = []
        return {
            "id": self.id,
            "post_id": self.post_id,
            "user_id": self.user_id,
            "username": self.author_name,
            "timestamp": self.created_at,
            "text": self.content,
            "media": media
        }


class ForumVote(Base):
    __tablename__ = "forum_votes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    post_id: Mapped[str] = mapped_column(String(64), ForeignKey("forum_posts.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    vote_type: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        UniqueConstraint("post_id", "user_id", name="uq_forum_vote_user_post"),
    )


class UserNotification(Base):
    __tablename__ = "user_notifications"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    user_id: Mapped[str] = mapped_column(String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    notification_type: Mapped[str] = mapped_column(String(32), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    actor_name: Mapped[str] = mapped_column(String(128), default="", nullable=False)
    post_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    __table_args__ = (
        Index("idx_user_notifications_user_created", "user_id", "created_at"),
    )


class ForumReport(Base):
    __tablename__ = "forum_reports"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, index=True)
    post_id: Mapped[str] = mapped_column(String(64), ForeignKey("forum_posts.id", ondelete="CASCADE"), nullable=False, index=True)
    comment_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    reporter_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True, index=True)
    reporter_name: Mapped[str] = mapped_column(String(128), default="Thành viên", nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="PENDING", nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False)

    post: Mapped["ForumPost"] = relationship("ForumPost", back_populates="reports")

    __table_args__ = (
        Index("idx_forum_reports_post_status", "post_id", "status"),
    )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "post_id": self.post_id,
            "comment_id": self.comment_id,
            "reporter_id": self.reporter_id,
            "reporter_name": self.reporter_name,
            "reason": self.reason,
            "status": self.status,
            "created_at": self.created_at,
            "post_summary": self.post.report_summary if self.post else "Bài viết không còn tồn tại",
            "post_author": self.post.author_name if self.post else "Không xác định"
        }