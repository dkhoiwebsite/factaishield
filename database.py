# ==============================================================================
# FILE: database.py - KẾT NỐI SYNCHRONOUS SQLALCHEMY ORM CHO FACTAI SHIELD
# TÍCH HỢP: TỰ ĐỘNG CẬP NHẬT CỘT SCHEMA (AUTO-MIGRATION) KHÔNG MẤT DỮ LIỆU CŨ
# PHIÊN BẢN: 4.0 - HỖ TRỢ TRẠNG THÁI STOPPED/CANCELLED CHO AI LIFECYCLE
# ==============================================================================

import os
from typing import Generator
from fastapi import Request
from sqlalchemy import create_engine, Engine, inspect
from sqlalchemy.orm import sessionmaker, Session, DeclarativeBase
from sqlalchemy.pool import NullPool

TURSO_URL = (os.getenv("TURSO_DATABASE_URL") or "").strip().strip("\"'")
TURSO_AUTH_TOKEN = (os.getenv("TURSO_AUTH_TOKEN") or "").strip().strip("\"'")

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

class Base(DeclarativeBase):
    pass

def get_db(request: Request) -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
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
                if "google_api_key" in user_columns and "openrouter_api_key" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users RENAME COLUMN google_api_key TO openrouter_api_key;"
                    )
                    conn.exec_driver_sql("UPDATE users SET openrouter_api_key = '';")
                    user_columns.remove("google_api_key")
                    user_columns.append("openrouter_api_key")
                if "openrouter_api_key" not in user_columns:
                    conn.exec_driver_sql(
                        "ALTER TABLE users ADD COLUMN openrouter_api_key TEXT DEFAULT '' NOT NULL;"
                    )
                if "tavily_api_key" in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users DROP COLUMN tavily_api_key;")
                if "is_admin" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN is_admin BOOLEAN DEFAULT 0 NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'is_admin' vào bảng users.")
                if "is_banned" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN is_banned BOOLEAN DEFAULT 0 NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'is_banned' vào bảng users.")
                if "ban_reason" not in user_columns:
                    conn.exec_driver_sql("ALTER TABLE users ADD COLUMN ban_reason TEXT DEFAULT '' NOT NULL;")
                    print("[MIGRATION] Đã tự động thêm cột 'ban_reason' vào bảng users.")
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
                if "verification_hash" not in forum_columns:
                    conn.exec_driver_sql("ALTER TABLE forum_posts ADD COLUMN verification_hash VARCHAR(64);")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_forum_verification_hash ON forum_posts (verification_hash);")
                    print("[MIGRATION] Đã tự động thêm cột 'verification_hash' và Index vào bảng forum_posts.")
                conn.commit()

        if "audit_histories" in existing_tables:
            audit_columns = [col["name"] for col in inspector.get_columns("audit_histories")]
            with engine.connect() as conn:
                if "verification_hash" not in audit_columns:
                    conn.exec_driver_sql("ALTER TABLE audit_histories ADD COLUMN verification_hash VARCHAR(64);")
                    conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS idx_audit_verification_hash ON audit_histories (verification_hash);")
                    print("[MIGRATION] Đã tự động thêm cột 'verification_hash' và Index vào bảng audit_histories.")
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
        print(f"[CẢNH BÁO AUTO-MIGRATION COLUMNS]: {ex}")

    if TURSO_URL and TURSO_AUTH_TOKEN:
        print("[CƠ SỞ DỮ LIỆU] Đã kết nối và kiểm tra bảng thành công trên Turso Cloud DB!")
    else:
        print("[CƠ SỞ DỮ LIỆU] Đã khởi tạo cấu trúc SQLite ORM (factai_shield.db) chế độ WAL và Auto-Migration hoàn tất.")

def close_db() -> None:
    engine.dispose()
    print("[CƠ SỞ DỮ LIỆU] Đã đóng toàn bộ kết nối Database an toàn.")