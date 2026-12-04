# ==============================================================================
# FILE: auth.py - HỆ THỐNG XÁC THỰC, MÃ HÓA BYOK, PHIÊN & QUẢN TRỊ RBAC
# TÍCH HỢP: FERNET AES, PBKDF2-HMAC-SHA256, SMTP GMAIL OTP & DYNAMIC ROLE GUARD
# PHIÊN BẢN: 4.0 - BẢO TOÀN 100% TÍNH NĂNG & HỖ TRỢ AI LIFECYCLE
# ==============================================================================

import os
import re
import json
import base64
import hashlib
import secrets
import datetime
import smtplib
import time
import copy
import threading
from collections import OrderedDict
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from typing import Optional, Tuple, List, Set
from fastapi import Request, Depends, HTTPException, status
from sqlalchemy import select, delete, update, desc, func, or_
from sqlalchemy.orm import Session
from cryptography.fernet import Fernet

import config
import database
from models import User, UserSession, PasswordResetToken, UserNotification

USERS_JSON_LEGACY = "users.json"
_AUTH_CACHE_TTL_SECONDS = 30
_AUTH_CACHE_MAX_SIZE = 2048
_AUTH_CACHE_LOCK = threading.RLock()
_session_user_cache = OrderedDict()
_effective_settings_cache = OrderedDict()
_ORIGINAL_SESSION_LOCAL = database.SessionLocal

# ==============================================================================
# 1. HỆ THỐNG MÃ HÓA 2 CHIỀU ĐỐI XỨNG (FERNET / AES) CHO KHÓA API CÁ NHÂN (BYOK)
# ==============================================================================

def _get_fernet_cipher() -> Fernet:
    key_bytes = hashlib.sha256(config.ENCRYPTION_MASTER_KEY.encode('utf-8')).digest()
    fernet_key = base64.urlsafe_b64encode(key_bytes)
    return Fernet(fernet_key)

def encrypt_secret(plain_text: str) -> str:
    if not plain_text or not str(plain_text).strip():
        return ""
    clean_text = str(plain_text).strip()
    cipher = _get_fernet_cipher()
    encrypted_bytes = cipher.encrypt(clean_text.encode('utf-8'))
    return "enc_fnt_" + encrypted_bytes.decode('utf-8')

def decrypt_secret(cipher_text: str) -> str:
    if not cipher_text:
        return ""
    clean_cipher = str(cipher_text).strip()

    if clean_cipher.startswith("enc_fnt_"):
        try:
            raw_token = clean_cipher[8:].encode('utf-8')
            cipher = _get_fernet_cipher()
            return cipher.decrypt(raw_token).decode('utf-8')
        except Exception:
            return ""

    if clean_cipher.startswith("enc_raw_"):
        try:
            encoded_data = clean_cipher[8:]
            key_bytes = hashlib.sha256(config.ENCRYPTION_MASTER_KEY.encode()).digest()
            cipher_bytes = base64.urlsafe_b64decode(encoded_data.encode('utf-8'))
            decrypted = bytes([b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(cipher_bytes)])
            return decrypted.decode('utf-8')
        except Exception:
            return ""

    if clean_cipher.startswith("enc_"):
        try:
            encoded_data = clean_cipher[4:]
            key_bytes = hashlib.sha256(config.ENCRYPTION_MASTER_KEY.encode()).digest()
            cipher_bytes = base64.urlsafe_b64decode(encoded_data.encode('utf-8'))
            decrypted = bytes([b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(cipher_bytes)])
            return decrypted.decode('utf-8')
        except Exception:
            return ""

    return clean_cipher

def _resolve_smtp_credentials() -> Tuple[str, str, str]:
    raw_user = str(getattr(config, "SMTP_USER", "") or "").strip()
    raw_pass = str(getattr(config, "SMTP_PASSWORD", "") or "").strip()
    raw_from = str(getattr(config, "SMTP_FROM_EMAIL", "") or "").strip()

    if raw_user.startswith("enc_fnt_") or raw_user.startswith("enc_raw_") or raw_user.startswith("enc_"):
        resolved_user = decrypt_secret(raw_user)
    else:
        resolved_user = raw_user

    if raw_pass.startswith("enc_fnt_") or raw_pass.startswith("enc_raw_") or raw_pass.startswith("enc_"):
        resolved_pass = decrypt_secret(raw_pass)
    else:
        resolved_pass = raw_pass.replace(" ", "").strip()

    if raw_from.startswith("enc_fnt_") or raw_from.startswith("enc_raw_") or raw_from.startswith("enc_"):
        resolved_from = decrypt_secret(raw_from)
    else:
        resolved_from = raw_from

    if not resolved_from:
        resolved_from = resolved_user

    return resolved_user, resolved_pass, resolved_from

# ==============================================================================
# 2. CHE MỜ (MASKING) API KEY
# ==============================================================================

def mask_api_key(key: str) -> str:
    if not key or not str(key).strip():
        return ""
    return "******"

def is_masked_key(key: str) -> bool:
    if not key:
        return False
    clean_key = str(key).strip()
    return clean_key == "******" or bool(re.match(r'^.{4,12}\.\.\..{3,8}$', clean_key))

def mask_sensitive_settings(settings: dict) -> dict:
    masked = dict(settings)
    for key in ("api_key", "exa_api_key"):
        masked[key] = mask_api_key(masked.get(key, ""))
    return masked

# ==============================================================================
# 3. BĂM MẬT KHẨU AN TOÀN BẰNG PBKDF2-HMAC-SHA256
# ==============================================================================

def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    key = hashlib.pbkdf2_hmac(
        'sha256',
        password.encode('utf-8'),
        salt.encode('utf-8'),
        100000
    )
    return f"{salt}${key.hex()}"

def verify_password(password: str, hashed_password: str) -> bool:
    try:
        if not hashed_password or '$' not in hashed_password:
            return False
        salt, key = hashed_password.split('$', 1)
        new_key = hashlib.pbkdf2_hmac(
            'sha256',
            password.encode('utf-8'),
            salt.encode('utf-8'),
            100000
        ).hex()
        return secrets.compare_digest(key, new_key)
    except Exception:
        return False

# ==============================================================================
# 4. CHUẨN HÓA DỮ LIỆU USER & QUẢN TRỊ NGƯỜI DÙNG
# ==============================================================================

def clean_user_data(user: User, is_admin_session: bool = False) -> dict:
    if not user:
        return {}

    dec_api = decrypt_secret(user.openrouter_api_key or "")
    return {
        "id": user.id,
        "username": user.username,
        "email": user.email,
        "fullname": user.fullname or "",
        "avatar_url": user.avatar_url or "",
        "is_admin": bool(is_admin_session),
        "is_banned": bool(user.is_banned),
        "ban_reason": user.ban_reason or "",
        "created_at": user.created_at or "",
        "has_custom_settings": bool(user.settings_json and user.settings_json != "{}"),
        "has_configured_keys": bool(dec_api),
        "trial_uses_used": int(user.trial_uses_used or 0),
        "trial_max_uses": config.TRIAL_MAX_USES,
        "trial_remaining": max(
            0, config.TRIAL_MAX_USES - int(user.trial_uses_used or 0)
        ),
        "is_guest": False
    }

def get_user_by_id(db: Session, user_id: str) -> Optional[User]:
    if not user_id:
        return None
    stmt = select(User).where(User.id == user_id)
    return db.execute(stmt).scalar_one_or_none()


_ORIGINAL_GET_USER_BY_ID = get_user_by_id


def _production_cache_scope(db: Session) -> Optional[int]:
    try:
        if database.SessionLocal is not _ORIGINAL_SESSION_LOCAL:
            return None
        if db.get_bind() is not database.engine:
            return None
    except (AttributeError, TypeError):
        return None
    return id(database.engine)


def _cache_get(cache: OrderedDict, key):
    now = time.monotonic()
    with _AUTH_CACHE_LOCK:
        entry = cache.get(key)
        if entry is None:
            return None
        expires_at, value = entry
        if expires_at <= now:
            cache.pop(key, None)
            return None
        cache.move_to_end(key)
        return copy.deepcopy(value)


def _cache_put(cache: OrderedDict, key, value) -> None:
    with _AUTH_CACHE_LOCK:
        cache[key] = (
            time.monotonic() + _AUTH_CACHE_TTL_SECONDS,
            copy.deepcopy(value),
        )
        cache.move_to_end(key)
        while len(cache) > _AUTH_CACHE_MAX_SIZE:
            cache.popitem(last=False)


def invalidate_session_cache(token: Optional[str] = None) -> None:
    if not token:
        return
    with _AUTH_CACHE_LOCK:
        for key in list(_session_user_cache):
            if key[-1] == token:
                _session_user_cache.pop(key, None)


def invalidate_user_auth_cache(user_id: Optional[str]) -> None:
    if not user_id:
        return
    with _AUTH_CACHE_LOCK:
        for key, entry in list(_session_user_cache.items()):
            if entry[1].get("id") == user_id:
                _session_user_cache.pop(key, None)
        for key in list(_effective_settings_cache):
            if key[1] == user_id:
                _effective_settings_cache.pop(key, None)


def _invalidate_user_notifications(user_id: str) -> None:
    try:
        core_module = __import__("core")
        core_module.invalidate_user_notifications_cache(user_id)
    except ImportError:
        return

def get_user_by_username(db: Session, username: str) -> Optional[User]:
    if not username:
        return None
    clean_name = str(username).strip().lower()
    stmt = select(User).where(User.username.ilike(clean_name))
    return db.execute(stmt).scalar_one_or_none()

def get_user_by_email(db: Session, email: str) -> Optional[User]:
    if not email:
        return None
    clean_mail = str(email).strip().lower()
    stmt = select(User).where(User.email.ilike(clean_mail))
    return db.execute(stmt).scalar_one_or_none()

def register_user(
    db: Session,
    username: str,
    email: str,
    password: str,
    fullname: str = ""
) -> Tuple[bool, str, Optional[dict]]:
    clean_uname = username.strip()
    clean_email = email.strip().lower()
    clean_pass = password.strip()
    clean_fname = str(fullname).strip() if fullname else ""

    if not clean_uname or not clean_email or not clean_pass:
        return False, "Vui lòng nhập đầy đủ tên tài khoản, địa chỉ email và mật khẩu.", None

    if len(clean_uname) < 3 or len(clean_uname) > 30:
        return False, "Tên tài khoản phải có độ dài từ 3 đến 30 ký tự.", None

    if not re.match(r'^[a-zA-Z0-9_.-]+$', clean_uname):
        return False, "Tên tài khoản chỉ được chứa chữ cái, chữ số, dấu gạch dưới, gạch ngang và dấu chấm.", None

    email_pattern = r'^[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+$'
    if not re.match(email_pattern, clean_email):
        return False, "Địa chỉ email không đúng định dạng hợp lệ (ví dụ: user@example.com).", None

    if len(clean_pass) < 6:
        return False, "Mật khẩu bảo mật phải có ít nhất 6 ký tự.", None

    if get_user_by_username(db, clean_uname):
        return False, f"Tên tài khoản '{clean_uname}' đã được sử dụng. Vui lòng chọn tên khác hoặc Đăng nhập!", None

    if get_user_by_email(db, clean_email):
        return False, f"Email '{clean_email}' này đã được đăng ký tài khoản. Vui lòng sử dụng Email khác hoặc Đăng nhập!", None

    new_user = User(
        id=f"usr_{int(datetime.datetime.now().timestamp())}_{secrets.token_hex(4)}",
        username=clean_uname,
        email=clean_email,
        password_hash=hash_password(clean_pass),
        fullname=clean_fname if clean_fname else clean_uname,
        openrouter_api_key="",
        exa_api_key="",
        settings_json="{}",
        created_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        is_admin=False,
        is_banned=False
    )

    db.add(new_user)
    try:
        db.commit()
        db.refresh(new_user)
        return True, "Đăng ký tài khoản thành công!", clean_user_data(new_user, is_admin_session=False)
    except Exception as e:
        db.rollback()
        return False, f"Không thể lưu dữ liệu tài khoản vào cơ sở dữ liệu: {str(e)}", None

def authenticate_user(
    db: Session,
    username_or_email: str,
    password: str,
    admin_key: Optional[str] = None,
    is_admin_mode: bool = False
) -> Tuple[bool, str, Optional[dict]]:
    clean_query = str(username_or_email).strip()
    clean_pass = str(password).strip()

    UNIFIED_AUTH_ERROR = "Tên tài khoản hoặc mật khẩu không chính xác. Vui lòng kiểm tra lại!"

    if not clean_query or not clean_pass:
        return False, "Vui lòng nhập đầy đủ tên tài khoản/email và mật khẩu.", None

    has_admin_privilege = False

    if is_admin_mode:
        clean_master_key = (admin_key or "").strip()
        expected_master_key = config.ENCRYPTION_MASTER_KEY.strip()

        try:
            input_hash = hashlib.sha256(clean_master_key.encode("utf-8")).digest()
            expected_hash = hashlib.sha256(expected_master_key.encode("utf-8")).digest()
            key_matched = secrets.compare_digest(input_hash, expected_hash)
        except Exception:
            key_matched = False

        if not clean_master_key or not key_matched:
            return False, "Khóa quản trị Master Key không chính xác. Quyền truy cập bị từ chối!", None
        has_admin_privilege = True

    user = get_user_by_username(db, clean_query)
    if not user:
        user = get_user_by_email(db, clean_query)

    if not user or not verify_password(clean_pass, user.password_hash):
        return False, UNIFIED_AUTH_ERROR, None

    if user.is_banned:
        reason = user.ban_reason or "Vi phạm chính sách cộng đồng."
        return False, f"Tài khoản của bạn đã bị khóa. Lý do: {reason}", None

    user.is_admin = bool(has_admin_privilege)
    try:
        db.commit()
        db.refresh(user)
    except Exception:
        db.rollback()

    user_data = clean_user_data(user, is_admin_session=has_admin_privilege)
    return True, "Đăng nhập thành công!", user_data

def change_password(
    db: Session,
    username: str,
    old_password: str,
    new_password: str
) -> Tuple[bool, str]:
    clean_uname = str(username).strip()
    clean_old = str(old_password).strip()
    clean_new = str(new_password).strip()

    if not clean_new or len(clean_new) < 6:
        return False, "Mật khẩu mới phải có ít nhất 6 ký tự."

    user = get_user_by_username(db, clean_uname)
    if not user:
        return False, "Không tìm thấy người dùng cần đổi mật khẩu."

    if not verify_password(clean_old, user.password_hash):
        return False, "Mật khẩu hiện tại không chính xác."

    user.password_hash = hash_password(clean_new)
    try:
        db.commit()
        invalidate_user_auth_cache(user.id)
        return True, "Đổi mật khẩu thành công!"
    except Exception as e:
        db.rollback()
        return False, f"Lỗi lưu mật khẩu mới: {str(e)}"

# ==============================================================================
# 5. KHÔI PHỤC MẬT KHẨU QUA GMAIL (SMTP .ENV & ĐỐI SOÁT USERNAME + EMAIL)
# ==============================================================================

def send_password_reset_email(to_email: str, reset_code: str, username: str) -> Tuple[bool, str]:
    smtp_user, smtp_password, smtp_from_email = _resolve_smtp_credentials()

    if not smtp_user or not smtp_password:
        err_msg = (
            "Máy chủ chưa được cấu hình FACTAI_SMTP_USER hoặc FACTAI_SMTP_PASSWORD trong tệp .env. "
            "Vui lòng thiết lập biến môi trường với Mật khẩu ứng dụng 16 ký tự của Google!"
        )
        print(f"[SMTP ERROR]: {err_msg}")
        return False, err_msg

    try:
        msg = MIMEMultipart("alternative")
        msg["Subject"] = f"[{config.SMTP_FROM_NAME}] Mã Xác Thực Đặt Lại Mật Khẩu: {reset_code}"
        msg["From"] = f"{config.SMTP_FROM_NAME} <{smtp_from_email}>"
        msg["To"] = to_email

        html_content = f"""
        <!DOCTYPE html>
        <html lang="vi">
        <head>
            <meta charset="UTF-8">
            <meta name="viewport" content="width=device-width, initial-scale=1.0">
            <style>
                body {{ font-family: 'Segoe UI', Tahoma, Geneva, Verdana, sans-serif; background-color: #0b0f17; color: #f8fafc; margin: 0; padding: 24px; }}
                .container {{ max-width: 580px; margin: 0 auto; background-color: #151b27; border: 1px solid #242c3f; border-radius: 14px; overflow: hidden; box-shadow: 0 16px 40px rgba(0,0,0,0.5); }}
                .header {{ background: linear-gradient(135deg, #06b6d4 0%, #6366f1 100%); padding: 28px 24px; text-align: center; color: #ffffff; }}
                .header h1 {{ margin: 0; font-size: 24px; font-weight: 800; letter-spacing: 0.5px; }}
                .body {{ padding: 28px 24px; background-color: #151b27; }}
                .greeting {{ font-size: 16px; margin-bottom: 16px; color: #f8fafc; font-weight: 600; }}
                .desc {{ font-size: 14px; line-height: 1.6; color: #94a3b8; margin-bottom: 24px; }}
                .code-box {{ text-align: center; background-color: #0b0f17; border: 2px dashed #06b6d4; border-radius: 12px; padding: 20px; margin-bottom: 24px; }}
                .code-number {{ font-family: 'Courier New', Courier, monospace; font-size: 38px; font-weight: 800; color: #06b6d4; letter-spacing: 10px; }}
                .warning {{ font-size: 13px; color: #f59e0b; background-color: rgba(245, 158, 11, 0.12); border-left: 3px solid #f59e0b; padding: 12px 14px; border-radius: 4px; margin-bottom: 20px; line-height: 1.5; }}
                .footer {{ border-top: 1px solid #242c3f; padding: 18px 24px; text-align: center; font-size: 12px; color: #64748b; background-color: #0f172a; }}
            </style>
        </head>
        <body>
            <div class="container">
                <div class="header">
                    <h1>🛡️ FACTAI SHIELD SECURITY</h1>
                </div>
                <div class="body">
                    <p class="greeting">Xin chào <strong>{username}</strong>,</p>
                    <p class="desc">
                        Hệ thống FactAI Shield nhận được yêu cầu đặt lại mật khẩu cho tài khoản liên kết với địa chỉ Gmail này.
                        Vui lòng nhập mã xác thực OTP gồm 6 chữ số dưới đây vào giao diện để tiến hành thiết lập mật khẩu mới:
                    </p>
                    <div class="code-box">
                        <div class="code-number">{reset_code}</div>
                    </div>
                    <div class="warning">
                        ⏰ <strong>Lưu ý bảo mật:</strong> Mã xác thực có hiệu lực trong <strong>10 phút</strong>.
                        Tuyệt đối không chia sẻ mã này cho bất kỳ ai để bảo vệ an toàn tài khoản và khóa API cá nhân của bạn.
                    </div>
                </div>
                <div class="footer">
                    FactAI Shield - Hệ Thống Thẩm Định Dữ Liệu & Xác Minh Nguồn Tin Số<br>
                    Email tự động gửi từ hệ thống bảo mật qua Gmail SMTP. Vui lòng không trả lời thư này.
                </div>
            </div>
        </body>
        </html>
        """

        part_html = MIMEText(html_content, "html", "utf-8")
        msg.attach(part_html)

        if config.SMTP_USE_SSL or config.SMTP_PORT == 465:
            server = smtplib.SMTP_SSL(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
        else:
            server = smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=15)
            server.ehlo()
            server.starttls()
            server.ehlo()

        server.login(smtp_user, smtp_password)
        server.sendmail(smtp_from_email, to_email, msg.as_string())
        server.quit()

        success_log = f"[SMTP SUCCESS]: Đã gửi OTP ({reset_code}) tới {to_email}"
        print(success_log)
        return True, "Đã gửi mã xác thực OTP 6 số thành công vào hòm thư Gmail của bạn!"

    except smtplib.SMTPAuthenticationError as auth_err:
        err_msg = (
            f"[SMTP ERROR]: Lỗi xác thực tài khoản Gmail (Mã lỗi: {auth_err.smtp_code}). "
            f"Vui lòng kiểm tra lại FACTAI_SMTP_USER và Mật khẩu ứng dụng 16 ký tự Google (App Password) trong file .env!"
        )
        print(err_msg)
        return False, err_msg
    except Exception as e:
        err_msg = f"[SMTP ERROR]: Không thể gửi email tới {to_email} qua {config.SMTP_HOST}:{config.SMTP_PORT} - Lỗi: {str(e)}"
        print(err_msg)
        return False, f"Không thể gửi email qua SMTP: {str(e)}"

def request_password_reset(db: Session, username: str, email: str) -> Tuple[bool, str]:
    clean_uname = str(username).strip().lower()
    clean_email = str(email).strip().lower()

    if not clean_uname or not clean_email:
        return False, "Vui lòng nhập đầy đủ Tên tài khoản và Địa chỉ Gmail đã đăng ký."

    user = get_user_by_username(db, clean_uname)
    if not user:
        user = get_user_by_email(db, clean_uname)

    if not user:
        return False, f"Tài khoản '{username}' không tồn tại trong hệ thống FactAI Shield."

    if user.email.lower() != clean_email:
        err_msg = f"[SMTP ERROR]: Địa chỉ Gmail '{clean_email}' không trùng khớp với tài khoản '{user.username}'."
        print(err_msg)
        return False, "Tên tài khoản và địa chỉ Gmail không trùng khớp. Vui lòng kiểm tra lại thông tin bảo mật!"

    if user.is_banned:
        reason = user.ban_reason or "Vi phạm chính sách cộng đồng."
        return False, f"Tài khoản liên kết đã bị khóa. Lý do: {reason}"

    now = datetime.datetime.now()
    expires_at = (now + datetime.timedelta(minutes=10)).strftime("%Y-%m-%d %H:%M:%S")
    created_at = now.strftime("%Y-%m-%d %H:%M:%S")

    reset_code = f"{secrets.randbelow(900000) + 100000}"

    db.execute(
        update(PasswordResetToken)
        .where(PasswordResetToken.email == clean_email, PasswordResetToken.is_used == False)
        .values(is_used=True)
    )

    token_record = PasswordResetToken(
        id=f"rst_{int(now.timestamp())}_{secrets.token_hex(4)}",
        token=reset_code,
        user_id=user.id,
        email=clean_email,
        expires_at=expires_at,
        is_used=False,
        created_at=created_at
    )
    db.add(token_record)

    try:
        db.commit()
    except Exception as e:
        db.rollback()
        return False, f"Lỗi lưu trữ phiên khôi phục: {str(e)}"

    email_success, email_msg = send_password_reset_email(
        to_email=clean_email,
        reset_code=reset_code,
        username=user.fullname or user.username
    )

    if not email_success:
        return False, email_msg

    return True, "Mã xác thực OTP 6 chữ số đã được gửi tới Gmail. Vui lòng kiểm tra hộp thư đến (hoặc hòm thư Spam)!"

def verify_and_reset_password(
    db: Session,
    token: str,
    new_password: str
) -> Tuple[bool, str]:
    clean_token = token.strip()
    clean_pass = new_password.strip()

    if not clean_token:
        return False, "Vui lòng nhập mã xác thực OTP gồm 6 chữ số."

    if len(clean_pass) < 6:
        return False, "Mật khẩu mới phải có ít nhất 6 ký tự."

    stmt = select(PasswordResetToken).where(
        PasswordResetToken.token == clean_token,
        PasswordResetToken.is_used == False
    )
    token_record = db.execute(stmt).scalar_one_or_none()

    if not token_record:
        return False, "Mã xác thực không chính xác hoặc đã được sử dụng trước đó."

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if token_record.expires_at < now_str:
        token_record.is_used = True
        db.commit()
        return False, "Mã xác thực OTP đã hết hạn (quá 10 phút). Vui lòng yêu cầu cấp mã mới!"

    user = get_user_by_id(db, token_record.user_id)
    if not user:
        return False, "Không tìm thấy tài khoản người dùng tương ứng với phiên xác thực."

    user.password_hash = hash_password(clean_pass)
    token_record.is_used = True

    delete_user_all_sessions(db, user.id)

    try:
        db.commit()
        return True, "Đặt lại mật khẩu thành công! Bạn có thể sử dụng mật khẩu mới để đăng nhập."
    except Exception as e:
        db.rollback()
        return False, f"Lỗi cập nhật mật khẩu mới vào cơ sở dữ liệu: {str(e)}"

# ==============================================================================
# 6. QUẢN LÝ PHIÊN ĐĂNG NHẬP & PHÂN QUYỀN RBAC (USER / ADMIN)
# ==============================================================================

def create_session(db: Session, user_data: dict) -> str:
    token = secrets.token_urlsafe(32)
    session_record = UserSession(
        token=token,
        user_id=user_data.get("id"),
        username=user_data.get("username"),
        email=user_data.get("email"),
        fullname=user_data.get("fullname", ""),
        created_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        is_admin=bool(user_data.get("is_admin", False))
    )
    db.add(session_record)
    db.commit()
    return token

def get_user_from_session(db: Session, token: str) -> Optional[dict]:
    if not token:
        return None
    cache_scope = _production_cache_scope(db)
    cache_key = (cache_scope, token) if cache_scope is not None else None
    if cache_key is not None:
        cached = _cache_get(_session_user_cache, cache_key)
        if cached is not None:
            if cached.get("is_banned"):
                reason = cached.get("ban_reason") or "Vi phạm chính sách cộng đồng."
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail=f"Tài khoản của bạn đã bị khóa. Lý do: {reason}"
                )
            return cached

    stmt = (
        select(UserSession, User)
        .join(User, User.id == UserSession.user_id)
        .where(UserSession.token == token)
    )
    row = db.execute(stmt).one_or_none()
    if not row:
        return None
    session_record, user = row

    if user.is_banned:
        reason = user.ban_reason or "Vi phạm chính sách cộng đồng."
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Tài khoản của bạn đã bị khóa. Lý do: {reason}"
        )

    user_dict = clean_user_data(user, is_admin_session=bool(session_record.is_admin))
    user_dict["session_token"] = token
    if cache_key is not None:
        _cache_put(_session_user_cache, cache_key, user_dict)
    return user_dict

def delete_session(db: Session, token: str) -> bool:
    if not token:
        return False
    invalidate_session_cache(token)
    stmt = select(UserSession).where(UserSession.token == token)
    session_record = db.execute(stmt).scalar_one_or_none()
    if session_record:
        user_id = session_record.user_id
        db.delete(session_record)

        other_admin_session = db.execute(
            select(UserSession.token).where(
                UserSession.user_id == user_id,
                UserSession.is_admin == True,
                UserSession.token != token
            ).limit(1)
        ).scalar_one_or_none()

        if other_admin_session is None:
            user = get_user_by_id(db, user_id)
            if user and user.is_admin:
                user.is_admin = False

        db.commit()
        invalidate_user_auth_cache(user_id)
        return True
    return False

def delete_user_all_sessions(db: Session, user_id: str) -> bool:
    if not user_id:
        return False
    stmt = delete(UserSession).where(UserSession.user_id == user_id)
    db.execute(stmt)

    user = get_user_by_id(db, user_id)
    if user and user.is_admin:
        user.is_admin = False

    db.commit()
    invalidate_user_auth_cache(user_id)
    return True

def exit_admin_session(db: Session, token: str) -> bool:
    if not token:
        return False
    invalidate_session_cache(token)
    stmt = select(UserSession).where(UserSession.token == token)
    sess = db.execute(stmt).scalar_one_or_none()
    if sess:
        sess.is_admin = False
        user_id = sess.user_id

        remaining_admin_session = db.execute(
            select(UserSession.token).where(
                UserSession.user_id == user_id,
                UserSession.is_admin == True,
                UserSession.token != token
            ).limit(1)
        ).scalar_one_or_none()

        if remaining_admin_session is None:
            user = get_user_by_id(db, user_id)
            if user:
                user.is_admin = False

        db.commit()
        invalidate_user_auth_cache(user_id)
        return True
    return False

def get_current_user(request: Request, db: Session = Depends(database.get_db)) -> Optional[dict]:
    token = request.cookies.get("session_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if token:
        if (
            getattr(request.state, "session_auth_checked", False)
            and getattr(request.state, "session_auth_token", None) == token
        ):
            cached_user = getattr(request.state, "session_auth_user", None)
            auth_error = getattr(request.state, "session_auth_error", None)
            if auth_error:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=auth_error)
            if cached_user and cached_user.get("is_banned"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tài khoản của bạn đã bị khóa do vi phạm tiêu chuẩn cộng đồng."
                )
            return cached_user
        user = get_user_from_session(db, token)
        if user and user.get("is_banned"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tài khoản của bạn đã bị khóa do vi phạm tiêu chuẩn cộng đồng."
            )
        return user
    return None

def get_current_admin_user(current_user: Optional[dict] = Depends(get_current_user)) -> dict:
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bạn cần đăng nhập với quyền Quản trị viên để thực hiện thao tác này."
        )
    if not current_user.get("is_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Quyền truy cập bị từ chối: Yêu cầu quyền Quản trị viên (Admin)."
        )
    return current_user

# ==============================================================================
# 7. CẤU HÌNH CÁ NHÂN & GIẢI MÃ IN-MEMORY (BYOK)
# ==============================================================================

def get_user_effective_settings(db: Session, user_id: Optional[str], mask: bool = False) -> dict:
    cache_scope = (
        _production_cache_scope(db)
        if user_id and get_user_by_id is _ORIGINAL_GET_USER_BY_ID
        else None
    )
    cache_key = (
        (cache_scope, user_id, bool(mask))
        if cache_scope is not None
        else None
    )
    if cache_key is not None:
        cached = _cache_get(_effective_settings_cache, cache_key)
        if cached is not None:
            return cached
    result = _build_user_effective_settings(db, user_id, mask)
    if cache_key is not None:
        _cache_put(_effective_settings_cache, cache_key, result)
    return result


def _build_user_effective_settings(db: Session, user_id: Optional[str], mask: bool) -> dict:
    def add_trial_metadata(settings: dict, user: Optional[User] = None) -> dict:
        trial_uses_used = int(getattr(user, "trial_uses_used", 0) or 0) if user else 0
        settings["has_user_openrouter_key"] = bool(
            decrypt_secret(user.openrouter_api_key or "") if user else ""
        )
        settings["has_user_exa_key"] = bool(
            decrypt_secret(user.exa_api_key or "") if user else ""
        )
        settings["trial_uses_used"] = trial_uses_used
        settings["trial_max_uses"] = config.TRIAL_MAX_USES
        settings["trial_remaining"] = max(
            0, config.TRIAL_MAX_USES - trial_uses_used
        )
        settings["system_trial_available"] = bool(
            config.OPENROUTER_API_KEY and config.EXA_API_KEY
        )
        return settings

    if not user_id:
        system_settings = config.get_system_default_config()
        if mask:
            system_settings["api_key"] = ""
            system_settings["exa_api_key"] = ""
        return add_trial_metadata(system_settings)

    user = get_user_by_id(db, user_id)
    if not user:
        system_settings = config.get_system_default_config()
        if mask:
            system_settings["api_key"] = ""
            system_settings["exa_api_key"] = ""
        return add_trial_metadata(system_settings)

    user_settings = user.get_settings()
    saved_model = str(user_settings.get("model") or "").strip()
    user_settings["model"] = config.resolve_model_id(saved_model)
    user_settings.pop("reasoning_enabled", None)
    user_settings.pop("temperature", None)
    user_openrouter_key = decrypt_secret(user.openrouter_api_key or "")
    user_exa_key = decrypt_secret(user.exa_api_key or "")
    decrypted_settings = dict(user_settings)
    decrypted_settings["api_key"] = user_openrouter_key or config.OPENROUTER_API_KEY
    decrypted_settings["exa_api_key"] = user_exa_key or config.EXA_API_KEY

    effective_settings = config.get_effective_config(decrypted_settings)
    effective_settings["api_key"] = (
        mask_api_key(user_openrouter_key)
        if mask
        else user_openrouter_key or config.OPENROUTER_API_KEY
    )
    effective_settings["exa_api_key"] = (
        mask_api_key(user_exa_key)
        if mask
        else user_exa_key or config.EXA_API_KEY
    )
    effective_settings["core_system_prompt"] = config.CORE_SYSTEM_PROMPT
    effective_settings["output_format_prompt"] = config.resolve_output_format_prompt(
        user_settings.get("output_format_prompt"),
        user_settings.get("system_prompt"),
    )
    effective_settings["system_prompt"] = config.build_full_system_prompt(
        effective_settings["output_format_prompt"]
    )
    return add_trial_metadata(effective_settings, user)

def migrate_user_api_keys_to_fernet(db: Session) -> None:
    try:
        users = db.execute(select(User)).scalars().all()
        changed = False
        for user in users:
            for attribute in ("openrouter_api_key", "exa_api_key"):
                stored_value = getattr(user, attribute) or ""
                if not stored_value or stored_value.startswith("enc_fnt_"):
                    continue
                plain_value = decrypt_secret(stored_value)
                if not plain_value:
                    raise ValueError(
                        f"Could not decrypt legacy {attribute} for user {user.id}; "
                        "refusing to start with a non-Fernet API key."
                    )
                setattr(user, attribute, encrypt_secret(plain_value))
                changed = True

        if changed:
            db.commit()
    except Exception:
        db.rollback()
        raise

def validate_user_api_keys(db: Session, user_id: Optional[str]) -> Tuple[bool, str, dict]:
    if not user_id:
        return False, "Yêu cầu đăng nhập để sử dụng tính năng kiểm duyệt.", {}

    user = get_user_by_id(db, user_id)
    if not user:
        return False, "Không tìm thấy thông tin tài khoản.", {}

    settings = get_user_effective_settings(db, user_id, mask=False)
    api_key = (settings.get("api_key") or "").strip()
    if not api_key:
        return False, "Vui lòng cấu hình OpenRouter API Key trong Cài đặt.", {}
    uses_shared_openrouter = not settings["has_user_openrouter_key"]
    uses_shared_exa = not settings["has_user_exa_key"]
    uses_shared_trial = uses_shared_openrouter or uses_shared_exa
    if (
        uses_shared_trial
        and int(getattr(user, "trial_uses_used", 0) or 0) >= config.TRIAL_MAX_USES
    ):
        return False, get_trial_limit_message(), {}
    settings["uses_shared_openrouter"] = uses_shared_openrouter
    settings["uses_shared_exa"] = uses_shared_exa
    settings["uses_shared_trial"] = uses_shared_trial
    return True, "", settings


def get_trial_limit_message() -> str:
    return (
        f"Bạn đã hết {config.TRIAL_MAX_USES} lượt dùng thử miễn phí "
        "(bao gồm cả tạo lại/regenerate báo cáo). Vui lòng mở Cấu hình hệ thống, "
        "tab Mô Hình & Key và Exa Agent, để nhập OpenRouter API Key cùng Exa API Key "
        "cá nhân. Nếu chưa biết cách lấy key, hãy xem video hướng dẫn trong mục "
        "Hướng dẫn sử dụng."
    )


def consume_user_trial_use(db: Session, user_id: str) -> Tuple[bool, int]:
    if not user_id or config.TRIAL_MAX_USES <= 0:
        return False, 0
    try:
        result = db.execute(
            update(User)
            .where(
                User.id == user_id,
                User.trial_uses_used < config.TRIAL_MAX_USES,
            )
            .values(trial_uses_used=User.trial_uses_used + 1)
        )
        if result.rowcount != 1:
            db.rollback()
            return False, 0
        db.commit()
        invalidate_user_auth_cache(user_id)
        uses_used = db.execute(
            select(User.trial_uses_used).where(User.id == user_id)
        ).scalar_one_or_none()
        if uses_used is None:
            return False, 0
        return True, max(0, config.TRIAL_MAX_USES - int(uses_used))
    except Exception:
        db.rollback()
        raise


def refund_user_trial_use(db: Session, user_id: str) -> None:
    if not user_id:
        return
    try:
        db.execute(
            update(User)
            .where(User.id == user_id, User.trial_uses_used > 0)
            .values(trial_uses_used=User.trial_uses_used - 1)
        )
        db.commit()
        invalidate_user_auth_cache(user_id)
    except Exception:
        db.rollback()
        raise

def save_user_custom_settings(db: Session, user_id: str, new_settings: dict) -> Tuple[bool, str]:
    if not user_id:
        return False, "Yêu cầu đăng nhập để lưu cấu hình cá nhân."

    user = get_user_by_id(db, user_id)
    if not user:
        return False, "Không tìm thấy thông tin tài khoản."

    raw_api_key = (new_settings.get("api_key") or "").strip()
    raw_exa_api_key = (new_settings.get("exa_api_key") or "").strip()
    if is_masked_key(raw_api_key) or not raw_api_key:
        final_enc_api_key = user.openrouter_api_key
    else:
        final_enc_api_key = encrypt_secret(raw_api_key)
    if is_masked_key(raw_exa_api_key) or not raw_exa_api_key:
        final_enc_exa_api_key = user.exa_api_key
    else:
        final_enc_exa_api_key = encrypt_secret(raw_exa_api_key)

    user.openrouter_api_key = final_enc_api_key
    user.exa_api_key = final_enc_exa_api_key

    output_format_prompt = config.resolve_output_format_prompt(
        new_settings.get("output_format_prompt"),
        new_settings.get("system_prompt"),
    )
    settings_to_store = {
        "model": new_settings.get("model", config.DEFAULT_MODEL),
        "output_format_prompt": output_format_prompt,
        "max_prompt_words": int(new_settings.get("max_prompt_words", config.DEFAULT_MAX_PROMPT_WORDS)),
        "max_files": int(new_settings.get("max_files", config.DEFAULT_MAX_FILES)),
        "max_url_words": int(new_settings.get("max_url_words", config.DEFAULT_MAX_URL_WORDS)),
        "max_file_words": int(
            new_settings.get("max_file_words", config.DEFAULT_MAX_FILE_WORDS)
        ),
        "exa_agent_effort": new_settings.get(
            "exa_agent_effort", config.DEFAULT_EXA_AGENT_EFFORT
        ),
        "exa_agent_timeout_seconds": max(
            15,
            min(
                900,
                int(new_settings.get(
                    "exa_agent_timeout_seconds",
                    config.EXA_AGENT_TIMEOUT_SECONDS,
                )),
            ),
        ),
        "exa_agent_max_cost_dollars": max(
            1.0,
            min(
                100.0,
                float(new_settings.get(
                    "exa_agent_max_cost_dollars",
                    config.EXA_AGENT_MAX_COST_DOLLARS,
                )),
            ),
        ),
        "exa_max_results": max(
            1, min(20, int(new_settings.get("exa_max_results", config.DEFAULT_EXA_MAX_RESULTS)))
        ),
        "exa_include_domains": str(new_settings.get("exa_include_domains") or "").strip(),
        "exa_exclude_domains": str(
            new_settings.get("exa_exclude_domains", config.DEFAULT_EXA_EXCLUDE_DOMAINS) or ""
        ).strip(),
    }
    user.set_settings(settings_to_store)

    try:
        db.commit()
        invalidate_user_auth_cache(user_id)
        return True, "Đã lưu cấu hình và mã hóa OpenRouter, Exa API Key an toàn vào cơ sở dữ liệu!"
    except Exception as e:
        db.rollback()
        return False, f"Không thể ghi dữ liệu cấu hình: {str(e)}"

def reset_user_custom_settings(db: Session, user_id: str) -> Tuple[bool, str]:
    if not user_id:
        return False, "Yêu cầu đăng nhập để đặt lại cấu hình."

    user = get_user_by_id(db, user_id)
    if not user:
        return False, "Không tìm thấy người dùng."

    user.openrouter_api_key = ""
    user.exa_api_key = ""
    user.settings_json = "{}"

    try:
        db.commit()
        invalidate_user_auth_cache(user_id)
        return True, "Đã khôi phục cấu hình về mặc định gốc của hệ thống."
    except Exception as e:
        db.rollback()
        return False, f"Lỗi khi cập nhật hồ sơ người dùng: {str(e)}"

# ==============================================================================
# 8. QUẢN LÝ DANH SÁCH USER CHO ADMIN
# ==============================================================================

def get_users_admin(
    db: Session,
    limit: int = 20,
    offset: int = 0,
    keyword: str = ""
) -> Tuple[List[dict], int]:
    stmt = select(User)
    count_stmt = select(func.count(User.id))

    clean_kw = keyword.strip().lower()
    if clean_kw:
        search_filter = or_(
            User.username.ilike(f"%{clean_kw}%"),
            User.email.ilike(f"%{clean_kw}%"),
            User.fullname.ilike(f"%{clean_kw}%")
        )
        stmt = stmt.where(search_filter)
        count_stmt = count_stmt.where(search_filter)

    total_count = db.execute(count_stmt).scalar() or 0
    stmt = stmt.order_by(desc(User.created_at)).limit(limit).offset(offset)
    users = db.execute(stmt).scalars().all()

    active_admin_user_ids: Set[str] = set(
        db.execute(
            select(UserSession.user_id).where(UserSession.is_admin == True)
        ).scalars().all()
    )

    result_list = []
    for u in users:
        d = u.to_dict()
        d["is_admin"] = bool(u.is_admin or u.id in active_admin_user_ids)
        result_list.append(d)

    return result_list, total_count

def set_user_ban_status(
    db: Session,
    target_user_id: str,
    is_banned: bool,
    admin_user_id: str = "",
    reason: str = ""
) -> Tuple[bool, str]:
    if target_user_id == admin_user_id:
        return False, "Bạn không thể tự khóa tài khoản quản trị viên của chính mình!"

    user = get_user_by_id(db, target_user_id)
    if not user:
        return False, "Không tìm thấy tài khoản người dùng cần thao tác."

    user.is_banned = is_banned
    user.ban_reason = (reason or "").strip() if is_banned else ""

    try:
        if is_banned:
            db.add(UserNotification(
                id=f"ntf_{int(datetime.datetime.now().timestamp() * 1000)}_{secrets.randbelow(900) + 100}",
                user_id=target_user_id,
                notification_type="ban",
                message=f"Tài khoản của bạn đã bị khóa. Lý do: {user.ban_reason or 'Vi phạm chính sách cộng đồng.'}",
                actor_name="Quản trị viên",
                post_id=None,
                is_read=False,
                created_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ))
        else:
            db.execute(delete(UserSession).where(UserSession.user_id == target_user_id))
            user.is_admin = False
        db.commit()
        invalidate_user_auth_cache(target_user_id)
        if is_banned:
            _invalidate_user_notifications(target_user_id)
        status_text = "khóa" if is_banned else "mở khóa"
        msg = f"Đã {status_text} tài khoản '{user.username}' thành công!"
        if reason and is_banned:
            msg += f" (Lý do: {reason})"
        return True, msg
    except Exception as e:
        db.rollback()
        return False, f"Lỗi cập nhật trạng thái người dùng: {str(e)}"

def auto_migrate_json_auth(db: Session) -> None:
    try:
        stmt_count = select(User)
        if db.execute(stmt_count).scalars().first() is not None:
            return
    except Exception:
        db.rollback()
        raise

    if os.path.exists(USERS_JSON_LEGACY):
        try:
            with open(USERS_JSON_LEGACY, "r", encoding="utf-8") as f:
                users_data = json.load(f)

            for u in users_data:
                st = dict(u.get("user_settings") or {})
                st.pop("api_key", None)
                exa_api_key = u.get("exa_api_key") or st.get("exa_api_key") or ""
                st.pop("exa_api_key", None)

                db_user = User(
                    id=u.get("id"),
                    username=u.get("username"),
                    email=u.get("email"),
                    password_hash=u.get("password_hash"),
                    fullname=u.get("fullname", ""),
                    openrouter_api_key="",
                    exa_api_key=exa_api_key,
                    settings_json=json.dumps(st, ensure_ascii=False) if st else "{}",
                    created_at=u.get("created_at", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                    is_admin=False,
                    is_banned=False
                )
                db.add(db_user)

            db.commit()
            print(f"[MIGRATION] Đã chuyển đổi thành công {len(users_data)} tài khoản từ users.json sang DB.")
        except Exception as e:
            db.rollback()
            print(f"[CẢNH BÁO MIGRATION AUTH]: {e}")