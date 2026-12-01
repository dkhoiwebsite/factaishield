# ==============================================================================
# FILE: database.py - KẾT NỐI SYNCHRONOUS SQLALCHEMY ORM CHO FACTAI SHIELD
# TÍCH HỢP: TỰ ĐỘNG CẬP NHẬT CỘT SCHEMA (AUTO-MIGRATION) KHÔNG MẤT DỮ LIỆU CŨ
# PHIÊN BẢN: 4.0 - HỖ TRỢ TRẠNG THÁI STOPPED/CANCELLED CHO AI LIFECYCLE
# ==============================================================================

import os
import time
from typing import Generator
from fastapi import Request
from sqlalchemy import create_engine, Engine, inspect
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.orm import sessionmaker, Session, DeclarativeBase
from sqlalchemy.pool import NullPool

TURSO_URL = (os.getenv("TURSO_DATABASE_URL") or "").strip().strip("\"'")
TURSO_AUTH_TOKEN = (os.getenv("TURSO_AUTH_TOKEN") or "").strip().strip("\"'")

if bool(TURSO_URL) != bool(TURSO_AUTH_TOKEN):
    raise RuntimeError(
        "TURSO_DATABASE_URL and TURSO_AUTH_TOKEN must both be configured."
    )

if TURSO_URL and TURSO_AUTH_TOKEN:
    clean_host = (
        TURSO_URL.replace("sqlite+libsql://", "")
        .replace("libsql://", "")
        .replace("https://", "")
        .replace("http://", "")
        .strip("/")
    )
    DATABASE_URL = f"sqlite+libsql://{clean_host}?secure=true"
    connect_args = {
        "auth_token": TURSO_AUTH_TOKEN,
    }
    engine_options = {
        "poolclass": NullPool,
    }
else:
    DB_PATH = (os.getenv("FACTAI_DB_PATH") or "./factai_shield.db").strip()
    DATABASE_URL = f"sqlite:///{DB_PATH}"
    connect_args = {"check_same_thread": False}
    engine_options = {
        "pool_pre_ping": True,
    }

engine: Engine = create_engine(
    DATABASE_URL,
    echo=False,
    future=True,
    connect_args=connect_args,
    **engine_options
)

SessionLocal = sessionmaker(
    bind=engine,
    class_=Session,
    expire_on_commit=False,
    autocommit=False,
    autoflush=False
)


def is_transient_database_error(error: Exception) -> bool:
    current = error
    while current is not None:
        if isinstance(current, DBAPIError) and current.connection_invalidated:
            return True
        if isinstance(current, (OperationalError, InterfaceError)):
            original = getattr(current, "orig", current)
            code = getattr(original, "sqlite_errorcode", None)
            if code is not None and code & 0xFF in {5, 6}:
                return True
            message = str(original).casefold()
            if any(
                marker in message
                for marker in (
                    "database is locked",
                    "database table is locked",
                    "sqlite_busy",
                    "sqlite_locked",
                    "connection reset",
                    "connection closed",
                    "connection refused",
                    "temporarily unavailable",
                    "timed out",
                    "timeout",
                    "server closed the connection",
                )
            ):
                return True
        current = current.__cause__ or current.__context__
    return False


def run_with_transient_retry(
    operation,
    *,
    rollback=None,
    max_attempts: int = 3,
):
    for attempt in range(max_attempts):
        try:
            return operation()
        except Exception as error:
            if attempt + 1 >= max_attempts or not is_transient_database_error(error):
                raise
            if rollback is not None:
                rollback()
            time.sleep(0.05 * (2 ** attempt))


class Base(DeclarativeBase):
    pass

def get_db(request: Request) -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
        if (
            request.method not in {"GET", "HEAD", "OPTIONS"}
            and (session.new or session.dirty or session.deleted)
        ):
            session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()

def init_db() -> None:
    """
    Khởi tạo bảng trong cơ sở dữ liệu và tự động kiểm tra, bổ sung
    các cột còn thiếu (Auto-Migration) trên các tệp database cũ
    mà không làm gián đoạn hay mất mát dữ liệu của người dùng.
    """
    import models  # noqa: F401

    target = "Turso Cloud DB (sqlite+libsql)" if TURSO_URL else "local SQLite"
    print(f"[CƠ SỞ DỮ LIỆU] Đang khởi tạo kết nối tới {target}.")
    with engine.connect() as conn:
        connection_check = conn.exec_driver_sql("SELECT 1").scalar_one()
        if connection_check != 1:
            raise RuntimeError("Database connectivity check (SELECT 1) failed.")

    if not (TURSO_URL and TURSO_AUTH_TOKEN):
        with engine.connect() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys = ON;")
            conn.exec_driver_sql("PRAGMA journal_mode = WAL;")
            conn.exec_driver_sql("PRAGMA synchronous = NORMAL;")
            conn.commit()

    Base.metadata.create_all(bind=engine)

    try:
        inspector = inspect(engine)
        existing_tables = inspector.get_table_names()

        if "users" in existing_tables:
            user_columns = [col["name"] for col in inspector.get_columns("users")]
            with engine.connect() as conn:
                if "openrouter_api_key" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users ADD COLUMN openrouter_api_key TEXT DEFAULT '' NOT NULL;"
                    )
                    user_columns.append("openrouter_api_key")
                if "exa_api_key" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users ADD COLUMN exa_api_key TEXT DEFAULT '' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'exa_api_key' vào bảng users.")
                if "trial_uses_used" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users ADD COLUMN trial_uses_used INTEGER DEFAULT 0 NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'trial_uses_used' vào bảng users.")
                if "is_admin" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT 0 NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'is_admin' vào bảng users.")
                if "is_banned" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN is_banned BOOLEAN DEFAULT 0 NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'is_banned' vào bảng users.")
                if "ban_reason" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT '' NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'ban_reason' vào bảng users.")
                if "avatar_url" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users ADD COLUMN avatar_url TEXT DEFAULT '' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'avatar_url' vào bảng users.")
                conn.commit()

        if "user_sessions" in existing_tables:
            session_columns = [col["name"] for col in inspector.get_columns("user_sessions")]
            with engine.connect() as conn:
                if "is_admin" not in session_columns:
                    conn.exec_driver_sql("ALTER TABLE user_sessions ADD COLUMN is_admin BOOLEAN DEFAULT 0 NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'is_admin' vào bảng user_sessions.")
                conn.commit()

        if "forum_posts" in existing_tables:
            forum_columns = [col["name"] for col in inspector.get_columns("forum_posts")]
            with engine.connect() as conn:
                if "url_titles" not in forum_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE forum_posts ADD COLUMN url_titles TEXT DEFAULT '[]' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'url_titles' vào bảng forum_posts.")
                if "verification_hash" not in forum_columns:
                    conn.exec_driver_sql("ALTER TABLE forum_posts ADD COLUMN verification_hash VARCHAR(64);")
                    print("[MIGRATION] Đã tự động thêm cột 'verification_hash' vào bảng forum_posts.")
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_forum_verification_hash "
                    "ON forum_posts (verification_hash);"
                )
                conn.commit()

        if "audit_histories" in existing_tables:
            audit_columns = [col["name"] for col in inspector.get_columns("audit_histories")]
            with engine.connect() as conn:
                if "session_title" not in audit_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE audit_histories ADD COLUMN session_title TEXT DEFAULT '' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'session_title' vào bảng audit_histories.")
                if "url_titles" not in audit_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE audit_histories ADD COLUMN url_titles TEXT DEFAULT '[]' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'url_titles' vào bảng audit_histories.")
                if "verification_hash" not in audit_columns:
                    conn.exec_driver_sql("ALTER TABLE audit_histories ADD COLUMN verification_hash VARCHAR(64);")
                    print("[MIGRATION] Đã tự động thêm cột 'verification_hash' vào bảng audit_histories.")
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_audit_verification_hash "
                    "ON audit_histories (verification_hash);"
                )
                conn.commit()

        if "audit_history" in existing_tables:
            legacy_audit_columns = [col["name"] for col in inspector.get_columns("audit_history")]
            with engine.connect() as conn:
                if "verification_hash" not in legacy_audit_columns:
                    conn.exec_driver_sql("ALTER TABLE audit_history ADD COLUMN verification_hash VARCHAR(64);")
                    print("[MIGRATION] Đã tự động thêm cột 'verification_hash' vào bảng audit_history (legacy).")
                conn.commit()

        if "forum_reports" in existing_tables:
            report_columns = [col["name"] for col in inspector.get_columns("forum_reports")]
            with engine.connect() as conn:
                if "comment_id" not in report_columns:
                    conn.exec_driver_sql("ALTER TABLE forum_reports ADD COLUMN comment_id VARCHAR(64);")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_forum_report_comment ON forum_reports (comment_id);")
                    print("[MIGRATION] Đã tự động thêm cột 'comment_id' vào bảng forum_reports.")
                conn.commit()

        if "forum_comments" in existing_tables:
            comment_columns = [col["name"] for col in inspector.get_columns("forum_comments")]
            if "attachment_url_or_base64" not in comment_columns:
                with engine.begin() as conn:
                    conn.exec_driver_sql(
                        "ALTER TABLE forum_comments ADD COLUMN attachment_url_or_base64 TEXT DEFAULT '[]' NOT NULL;"
                    )
                    print("[MIGRATION] Đã tự động thêm cột 'attachment_url_or_base64' vào bảng forum_comments.")

        with engine.begin() as conn:
            if "audit_histories" in existing_tables:
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_audit_user_status_created "
                    "ON audit_histories (user_id, status, created_at);"
                )
            if "forum_reports" in existing_tables:
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_forum_reports_post_status "
                    "ON forum_reports (post_id, status);"
                )
            if "user_notifications" in existing_tables:
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_user_notifications_user_created "
                    "ON user_notifications (user_id, created_at);"
                )
            if "forum_comments" in existing_tables:
                conn.exec_driver_sql(
                    "CREATE INDEX IF NOT EXISTS idx_forum_comments_post_created "
                    "ON forum_comments (post_id, created_at);"
                )

        if "forum_votes" in existing_tables:
            with engine.begin() as conn:
                conn.exec_driver_sql(
                    "DELETE FROM forum_votes WHERE user_id IS NOT NULL AND id NOT IN "
                    "(SELECT MAX(id) FROM forum_votes WHERE user_id IS NOT NULL GROUP BY post_id, user_id);"
                )
                conn.exec_driver_sql(
                    "CREATE UNIQUE INDEX IF NOT EXISTS uq_forum_vote_user_post "
                    "ON forum_votes (post_id, user_id) WHERE user_id IS NOT NULL;"
                )
                conn.exec_driver_sql(
                    "UPDATE forum_posts SET agree_count = (SELECT COUNT(*) FROM forum_votes "
                    "WHERE forum_votes.post_id = forum_posts.id AND vote_type = 'agree'), "
                    "disagree_count = (SELECT COUNT(*) FROM forum_votes "
                    "WHERE forum_votes.post_id = forum_posts.id AND vote_type = 'disagree');"
                )

    except Exception as ex:
        print(f"[LỖI AUTO-MIGRATION COLUMNS]: {ex}")
        raise

    if TURSO_URL and TURSO_AUTH_TOKEN:
        print("[CƠ SỞ DỮ LIỆU] Turso Cloud DB đã qua kiểm tra kết nối và migration.")
    else:
        print("[CƠ SỞ DỮ LIỆU] Đã khởi tạo cấu trúc SQLite ORM (factai_shield.db) chế độ WAL và Auto-Migration hoàn tất.")

def close_db() -> None:
    engine.dispose()
    print("[CƠ SỞ DỮ LIỆU] Đã đóng toàn bộ kết nối Database an toàn.")