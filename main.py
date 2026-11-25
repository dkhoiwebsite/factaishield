import io
import os
import re
import time
import json
import html
import base64
import random
import datetime
import asyncio
import zipfile
import tempfile
import subprocess
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from typing import List, Optional, Set, Dict, Any, Tuple
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

import anyio
from fastapi import (
    FastAPI,
    HTTPException,
    UploadFile,
    File,
    Form,
    Request,
    Response,
    Depends,
    status
)
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import StreamingResponse, FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session
from sqlalchemy import select, func, desc

import config
import database
import models
import auth
import core
import schemas
import admin
import audio_transcriber

UPLOAD_DIR = "uploads"
os.makedirs(UPLOAD_DIR, exist_ok=True)
APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")
BENCHMARK_OUTPUT_DIR = os.path.abspath(os.path.join(APP_DIR, "..", "Benchmark"))


def _openai_text_content(text: str) -> dict:
    return {"type": "text", "text": text}


def _openai_image_content(data: bytes, mime_type: str) -> dict:
    try:
        from PIL import Image, ImageOps

        with Image.open(io.BytesIO(data)) as original:
            image = ImageOps.exif_transpose(original)
            if image.width > 1024:
                target_height = max(1, round(image.height * 1024 / image.width))
                image = image.resize((1024, target_height), Image.Resampling.LANCZOS)
            if image.mode != "RGB":
                image = image.convert("RGB")
            output = io.BytesIO()
            image.save(output, format="JPEG", quality=85, optimize=True)
            data = output.getvalue()
            mime_type = "image/jpeg"
    except Exception as exc:
        raise ValueError(f"Không thể xử lý định dạng ảnh: {exc}") from exc
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime_type};base64,{encoded}"}
    }


# ==============================================================================
# 0. ĐIỀU TIẾT OPENROUTER API
#    [VẤN ĐỀ 4] LUÔN ĐẢM BẢO GIẢI PHÓNG SEMAPHORE QUA try/finally
# ==============================================================================

_ai_concurrency_semaphore = asyncio.BoundedSemaphore(2)


def _is_retryable_ai_error(err: Exception) -> bool:
    err_str = str(err).lower()
    retryable_markers = [
        "429", "resource_exhausted", "quota", "rate limit", "too many requests",
        "500", "502", "503", "504", "internal server error", "unavailable",
        "deadline exceeded", "timeout"
    ]
    return any(marker in err_str for marker in retryable_markers)


async def _acquire_ai_slot_with_retry(cancelled_check=None, wait_if_busy: bool = True) -> bool:
    loop = asyncio.get_running_loop()
    async def is_cancelled() -> bool:
        return bool(await cancelled_check()) if cancelled_check else False

    timeout_sec = getattr(config, "AI_SEMAPHORE_TIMEOUT_SECONDS", 300.0)
    deadline = loop.time() + timeout_sec
    acquired = False
    try:
        while True:
            if await is_cancelled():
                return False
            if not wait_if_busy:
                if _ai_concurrency_semaphore.locked():
                    return False
                await _ai_concurrency_semaphore.acquire()
                acquired = True
                break

            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            try:
                await asyncio.wait_for(
                    _ai_concurrency_semaphore.acquire(),
                    timeout=min(1.0, remaining)
                )
                acquired = True
                break
            except asyncio.TimeoutError:
                continue

        if await is_cancelled():
            if acquired:
                _release_ai_slot_safely()
            return False

        return True
    except asyncio.CancelledError:
        if acquired:
            _release_ai_slot_safely()
        raise


def _release_ai_slot_safely():
    """[VẤN ĐỀ 4] Giải phóng Semaphore an toàn, chống rò rỉ 100%."""
    try:
        _ai_concurrency_semaphore.release()
    except ValueError as ex:
        print(f"[AI SEMAPHORE RELEASE WARN]: {ex}")


# ==============================================================================
# 1. BỘ ĐỆM KIỂM SOÁT TẦN SUẤT TRUY CẬP (IN-MEMORY SLIDING WINDOW RATE LIMITER)
# ==============================================================================

class SlidingWindowRateLimiter:
    def __init__(self):
        self._requests: Dict[str, List[float]] = defaultdict(list)
        self._lock = asyncio.Lock()

    async def is_allowed(self, client_key: str, limit: int, window_seconds: int = 60) -> Tuple[bool, int]:
        now = time.time()
        cutoff = now - window_seconds
        async with self._lock:
            timestamps = self._requests[client_key]
            valid_timestamps = [t for t in timestamps if t > cutoff]
            self._requests[client_key] = valid_timestamps

            if len(valid_timestamps) >= limit:
                retry_after = int(window_seconds - (now - valid_timestamps[0])) + 1
                return False, max(retry_after, 1)

            self._requests[client_key].append(now)
            return True, 0

    async def cleanup_stale_entries(self):
        now = time.time()
        cutoff = now - 180
        async with self._lock:
            stale_keys = [k for k, v in self._requests.items() if not v or v[-1] < cutoff]
            for k in stale_keys:
                del self._requests[k]

rate_limiter = SlidingWindowRateLimiter()

# ==============================================================================
# 2. RATE LIMITING, ANTI-SPAM & SECURITY HEADERS MIDDLEWARE
# ==============================================================================

def _is_admin_session_token(token: str) -> bool:
    if not token:
        return False
    try:
        with database.SessionLocal() as _sess:
            record = _sess.execute(
                select(models.UserSession).where(
                    models.UserSession.token == token,
                    models.UserSession.is_admin == True
                )
            ).scalar_one_or_none()
            return record is not None
    except Exception:
        return False

def _is_same_origin_browser_request(request: Request) -> bool:
    request_host = request.headers.get("host", "").casefold()
    if not request_host:
        return False
    forwarded_scheme = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    request_scheme = forwarded_scheme if forwarded_scheme in {"http", "https"} else request.url.scheme

    source_values = [
        value for value in (
            request.headers.get("origin"),
            request.headers.get("referer")
        ) if value
    ]
    if not source_values:
        return False

    for source in source_values:
        parsed = urlsplit(source)
        if (
            parsed.scheme.casefold() != request_scheme.casefold()
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.netloc.casefold() != request_host
        ):
            return False
    return True

class SecurityAndRateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        method = request.method.upper()

        if (
            path in {"/api/chat", "/api/followup", "/api/history"}
            or path.startswith("/api/history/")
            or (
                path == "/api/notifications" or path.startswith("/api/notifications/")
            ) and method in {"POST", "PUT", "PATCH", "DELETE"}
        ) and not _is_same_origin_browser_request(request):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={
                    "status": "error",
                    "code": "SAME_ORIGIN_REQUIRED",
                    "message": "Yêu cầu phải xuất phát từ giao diện FactAI Shield."
                }
            )

        blocked_extensions = [".env", ".git", ".py", ".pyc", ".db", ".sqlite", ".db-wal", ".db-shm"]
        lower_path = path.lower()
        blocked_source_prefixes = ("/client_src", "/scripts", "/node_modules")
        if any(
            lower_path == prefix or lower_path.startswith(f"{prefix}/")
            for prefix in blocked_source_prefixes
        ) or lower_path.endswith((".js.map", ".map")):
            return Response(status_code=status.HTTP_404_NOT_FOUND)

        if any(lower_path.endswith(ext) or f"{ext}/" in lower_path for ext in blocked_extensions):
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"status": "error", "message": "Truy cập bị từ chối: Tệp tin được bảo vệ bởi FactAI Shield."}
            )

        if ".." in path or "%2e%2e" in lower_path:
            return JSONResponse(
                status_code=status.HTTP_403_FORBIDDEN,
                content={"status": "error", "message": "Phát hiện hành vi Path Traversal trái phép."}
            )

        if lower_path in {
            "/static/js/app.js",
            "/static/js/app.bundle.js",
            "/static/js/app.bundle.js.map",
            "/static/js/app.bundle.min.js.map"
        }:
            return Response(status_code=status.HTTP_404_NOT_FOUND)

        session_token = request.cookies.get("session_token")
        if not session_token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                session_token = auth_header[7:].strip()

        is_admin_bypass = False
        if session_token:
            is_admin_bypass = _is_admin_session_token(session_token)

        exempt_paths = ["/api/ping", "/healthz", "/health", "/favicon.ico"]
        is_static = (
            path.startswith("/uploads/")
            or path.startswith("/static/")
            or path in ["/", "/about.md", "/instruction.md", "/stats_config.json", "/factai_benchmark_report.png", "/architecture-overview.png"]
        )

        if (
            method in {"POST", "PUT", "DELETE"}
            and not is_admin_bypass
            and not is_static
            and path not in exempt_paths
        ):
            client_ip = request.client.host if request.client else "unknown"
            identifier = f"{client_ip}:{session_token[:10]}" if session_token else client_ip

            burst_key = f"burst:{identifier}"
            burst_allowed, burst_retry = await rate_limiter.is_allowed(
                burst_key,
                limit=config.RATE_LIMIT_F5_BURST,
                window_seconds=config.RATE_LIMIT_F5_WINDOW
            )
            if not burst_allowed:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": str(burst_retry)},
                    content={
                        "status": "error",
                        "code": "F5_SPAM_DETECTED",
                        "message": f"⚠️ Phát hiện thao tác F5/gửi yêu cầu dồn dập. Vui lòng thử lại sau {burst_retry} giây!",
                        "retry_after": burst_retry
                    }
                )

            if path in ["/api/chat", "/api/followup"]:
                limit = config.RATE_LIMIT_STRICT_PER_MINUTE
                rate_key = f"ai_chat:{identifier}"
            elif path in ["/api/auth/forgot-password", "/api/auth/reset-password"]:
                limit = config.RATE_LIMIT_STRICT_PER_MINUTE
                rate_key = f"auth_pwd:{identifier}"
            elif path in ["/api/auth/login", "/api/auth/register"]:
                limit = config.RATE_LIMIT_AUTH_PER_MINUTE
                rate_key = f"auth_log:{identifier}"
            else:
                limit = config.RATE_LIMIT_DEFAULT_PER_MINUTE
                rate_key = f"general:{identifier}"

            allowed, retry_after = await rate_limiter.is_allowed(rate_key, limit=limit, window_seconds=60)
            if not allowed:
                return JSONResponse(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    headers={"Retry-After": str(retry_after)},
                    content={
                        "status": "error",
                        "code": "RATE_LIMIT_EXCEEDED",
                        "message": f"⚠️ Bạn đang thao tác quá nhanh hoặc gửi yêu cầu vượt hạn mức. Vui lòng thử lại sau {retry_after} giây!",
                        "retry_after": retry_after
                    }
                )

        response: Response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # Inline event handlers and style attributes remain part of the existing UI.
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "base-uri 'self'; object-src 'none'; frame-ancestors 'none'; form-action 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net; "
            "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net data:; "
            "img-src 'self' https: data: blob:; media-src 'self' https: data: blob:; "
            "connect-src 'self' https://fonts.googleapis.com https://fonts.gstatic.com;"
        )
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        elif path.startswith("/static/js/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        elif path.startswith("/static/"):
            response.headers["Cache-Control"] = "public, max-age=3600, must-revalidate"

        return response

# ==============================================================================
# 3. ASYNC TASK MANAGER (NÂNG CẤP VẤN ĐỀ 4)
# ==============================================================================

class AsyncTaskManager:
    def __init__(self):
        self._tasks: Dict[str, Dict[str, Any]] = {}
        self._lock = asyncio.Lock()

    async def register_task(self, task_id: str, user_id: str, prompt: str) -> None:
        async with self._lock:
            self._tasks[task_id] = {
                "task_id": task_id,
                "user_id": user_id,
                "prompt": prompt,
                "status": "QUEUED",
                "created_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "chunks": [],
                "subscribers": set(),
                "error": None,
                "is_cancelled": False
            }

    @staticmethod
    def _notify_subscribers(subscribers, item) -> None:
        for q in subscribers:
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                while not q.empty():
                    q.get_nowait()
                q.put_nowait(Exception(
                    "Luồng nhận dữ liệu bị chậm. Hãy kết nối lại để phát lại nội dung đã lưu."
                ))

    async def start_task(self, task_id: str) -> None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if task and not task.get("is_cancelled"):
                task["status"] = config.TASK_STATUS_PROCESSING

    async def append_chunk(self, task_id: str, chunk: str) -> None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task or task.get("is_cancelled"):
                return
            task["chunks"].append(chunk)
            subs = list(task["subscribers"])

        self._notify_subscribers(subs, chunk)

    async def complete_task(self, task_id: str, full_text: str) -> None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task["status"] = config.TASK_STATUS_COMPLETED
            task["chunks"] = [full_text]
            subs = list(task["subscribers"])

        self._notify_subscribers(subs, None)

    async def fail_task(self, task_id: str, error_msg: str) -> None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return
            task["status"] = config.TASK_STATUS_ERROR
            task["error"] = error_msg
            subs = list(task["subscribers"])

        self._notify_subscribers(subs, Exception(error_msg))

    async def stop_task(self, task_id: str, partial_text: str = "") -> bool:
        """[VẤN ĐỀ 4] Đánh dấu task bị người dùng dừng."""
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task["is_cancelled"] = True
            task["status"] = config.TASK_STATUS_STOPPED
            if partial_text:
                task["chunks"] = [partial_text]
            subs = list(task["subscribers"])

        self._notify_subscribers(subs, None)
        return True

    async def cancel_task(self, task_id: str) -> bool:
        """[VẤN ĐỀ 4] Đánh dấu task bị hủy do mất kết nối."""
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task["is_cancelled"] = True
            task["status"] = config.TASK_STATUS_CANCELLED
            subs = list(task["subscribers"])

        self._notify_subscribers(subs, None)
        return True

    def get_task_status(self, task_id: str) -> Optional[Dict[str, Any]]:
        task = self._tasks.get(task_id)
        if not task:
            return None
        return {
            "task_id": task["task_id"],
            "user_id": task["user_id"],
            "prompt": task["prompt"],
            "status": task["status"],
            "created_at": task["created_at"],
            "progress_text": "".join(task["chunks"]),
            "error": task["error"],
            "is_active_memory": True
        }

    def get_task_partial_text(self, task_id: str) -> str:
        """[VẤN ĐỀ 4] Lấy nội dung partial đã stream được (dùng khi stop)."""
        task = self._tasks.get(task_id)
        if not task:
            return ""
        return "".join(task["chunks"])

    async def subscribe(self, task_id: str) -> Tuple[Optional[asyncio.Queue], List[str], str]:
        async with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return None, [], ""
            q = asyncio.Queue(maxsize=64)
            task["subscribers"].add(q)
            current_chunks = list(task["chunks"])
            status = task["status"]
            return q, current_chunks, status

    async def unsubscribe(self, task_id: str, q: asyncio.Queue) -> None:
        async with self._lock:
            task = self._tasks.get(task_id)
            if task and q in task["subscribers"]:
                task["subscribers"].remove(q)

task_manager = AsyncTaskManager()

# ==============================================================================
# 4. KEEP-ALIVE LOOP
# ==============================================================================

async def render_keep_alive_loop():
    await asyncio.sleep(30)
    raw_url = os.getenv("RENDER_EXTERNAL_URL", "https://factaishield-api.onrender.com").strip().rstrip('/')
    ping_endpoint = f"{raw_url}/api/ping"
    print(f"[KEEP-ALIVE] Đã kích hoạt cơ chế Self-Ping định kỳ chống ngủ đông tới: {ping_endpoint}")

    while True:
        try:
            await asyncio.sleep(300)
            def _execute_ping():
                req = urllib.request.Request(
                    ping_endpoint,
                    headers={"User-Agent": "FactAI-Shield-KeepAlive/4.0"}
                )
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status

            status_code = await anyio.to_thread.run_sync(_execute_ping)
            print(f"[KEEP-ALIVE] Self-Ping tới {ping_endpoint} thành công (HTTP {status_code}) lúc {datetime.datetime.now().strftime('%H:%M:%S')}")
            await rate_limiter.cleanup_stale_entries()
        except asyncio.CancelledError:
            print("[KEEP-ALIVE] Tiến trình Self-Ping đã được dừng an toàn.")
            break
        except Exception as ex:
            print(f"[KEEP-ALIVE CẢNH BÁO]: Không thể ping máy chủ ({ping_endpoint}): {ex}")

# ==============================================================================
# 5. LIFESPAN
# ==============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    database.init_db()
    with database.SessionLocal() as session:
        try:
            auth.auto_migrate_json_auth(session)
            core.auto_migrate_json_records(session)
            auth.migrate_user_api_keys_to_fernet(session)
        except Exception as e:
            session.rollback()
            print(f"[CẢNH BÁO LIFESPAN MIGRATION]: {e}")

    try:
        status_info = audio_transcriber.get_module_status()
        print(f"[ACOUSTIC FORENSICS v4.0] Module status: pydub={status_info.get('pydub_available')}, "
              f"SpeechRecognition={status_info.get('speech_recognition_available')}, "
              f"Whisper={status_info.get('whisper_available')} "
              f"(model={status_info.get('whisper_model_name')}, device={status_info.get('whisper_device')}), "
              f"sample_rate={status_info.get('standard_sample_rate')}Hz")
    except Exception as e:
        print(f"[ACOUSTIC FORENSICS WARN]: {e}")

    ping_task = asyncio.create_task(render_keep_alive_loop())
    yield
    ping_task.cancel()
    try:
        await ping_task
    except asyncio.CancelledError:
        pass
    database.close_db()

app = FastAPI(title="FactAI Workspace", lifespan=lifespan)

app.add_middleware(SecurityAndRateLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://.*",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Report-Id", "X-Task-Id", "Retry-After", "Set-Cookie"]
)

app.mount("/uploads", StaticFiles(directory=UPLOAD_DIR), name="uploads")
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
app.include_router(admin.admin_router)

# ==============================================================================
# 6. GLOBAL EXCEPTION HANDLERS
# ==============================================================================

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    err_text = str(exc)
    print(f"[GLOBAL UNHANDLED ERROR] {request.method} {request.url.path} - Chi tiết: {err_text}")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={
            "status": "error",
            "message": "Đã xảy ra sự cố trong quá trình xử lý trên máy chủ.",
            "detail": err_text
        }
    )

@app.exception_handler(RequestValidationError)
async def custom_validation_exception_handler(request: Request, exc: RequestValidationError):
    field_map = {
        "username": "Tên tài khoản",
        "email": "Địa chỉ email",
        "password": "Mật khẩu",
        "confirm_password": "Xác nhận mật khẩu",
        "fullname": "Họ và tên",
        "username_or_email": "Tên tài khoản hoặc email",
        "old_password": "Mật khẩu hiện tại",
        "new_password": "Mật khẩu mới",
        "vote_type": "Loại biểu quyết",
        "text": "Nội dung bình luận",
        "prompt": "Nội dung câu hỏi",
        "content": "Nội dung bài viết",
        "reason": "Lý do báo cáo",
        "token": "Mã xác thực"
    }

    error_messages = []
    for err in exc.errors():
        msg = err.get("msg", "")
        err_type = err.get("type", "")
        loc = err.get("loc", [])
        field = str(loc[-1]) if loc else ""
        field_vi = field_map.get(field, field)

        if err_type == "missing":
            error_messages.append(f"Vui lòng không để trống trường '{field_vi}'.")
        elif msg.startswith("Value error, "):
            error_messages.append(msg[len("Value error, "):])
        else:
            error_messages.append(f"Lỗi tại '{field_vi}': {msg}")

    clean_message = " | ".join(error_messages) if error_messages else "Dữ liệu gửi lên không đúng định dạng chuẩn."
    return JSONResponse(
        status_code=400,
        content={"status": "error", "message": clean_message, "detail": clean_message}
    )

# ==============================================================================
# 8. RBAC DEPENDENCIES
# ==============================================================================

def get_current_user_dependency(request: Request, db: Session = Depends(database.get_db)) -> Optional[dict]:
    token = request.cookies.get("session_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()
    if token:
        user = auth.get_user_from_session(db, token)
        if user and user.get("is_banned"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tài khoản của bạn đã bị khóa quyền truy cập do vi phạm tiêu chuẩn cộng đồng."
            )
        return user
    return None

def get_current_admin_user(current_user: Optional[dict] = Depends(get_current_user_dependency)) -> dict:
    if not current_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bạn cần đăng nhập với quyền Quản trị viên để thực hiện hành động này."
        )
    if not current_user.get("is_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Quyền truy cập bị từ chối: Yêu cầu quyền Quản trị viên (Admin)."
        )
    return current_user

def require_owned_task(task_id: str, user: Optional[dict], db: Session) -> dict:
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để truy cập tác vụ này.")

    task = task_manager.get_task_status(task_id)
    if task:
        if task.get("user_id") != user["id"]:
            raise HTTPException(status_code=404, detail="Tác vụ không tồn tại.")
        return task

    report = core.get_report_by_id(db, task_id)
    if not report or report.get("user_id") != user["id"]:
        raise HTTPException(status_code=404, detail="Tác vụ không tồn tại.")
    return report

# ==============================================================================
# 9. AUTH APIS
# ==============================================================================

@app.post("/api/auth/register")
def api_register(req: schemas.RegisterRequest, response: Response, db: Session = Depends(database.get_db)):
    try:
        success, msg, user_data = auth.register_user(
            db=db,
            username=req.username,
            email=req.email,
            password=req.password,
            fullname=req.fullname or ""
        )
        if not success:
            return JSONResponse(
                status_code=400,
                content={"status": "error", "message": msg, "detail": msg}
            )

        token = auth.create_session(db, user_data)
        response.set_cookie(
            key="session_token",
            value=token,
            httponly=True,
            max_age=86400 * 30,
            samesite="lax"
        )
        return {"status": "success", "message": msg, "token": token, "user": user_data}
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": f"Lỗi đăng ký tài khoản: {str(e)}"}
        )

@app.post("/api/auth/login")
def api_login(
    req: schemas.LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(database.get_db)
):
    try:
        success, msg, user_data = auth.authenticate_user(
            db=db,
            username_or_email=req.username_or_email,
            password=req.password,
            admin_key=req.admin_key,
            is_admin_mode=req.is_admin_mode
        )
        if not success:
            status_code = 400
            if "Master Key" in msg:
                status_code = 401
            elif "khóa" in msg.lower() or "bị khóa" in msg.lower():
                status_code = 403

            return JSONResponse(
                status_code=status_code,
                content={"status": "error", "message": msg, "detail": msg}
            )

        token = auth.create_session(db, user_data)
        response.set_cookie(
            key="session_token",
            value=token,
            httponly=True,
            max_age=None if user_data.get("is_admin") else 86400 * 30,
            secure=(
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower() == "https"
            ),
            samesite="lax"
        )
        return {"status": "success", "message": msg, "token": token, "user": user_data}
    except Exception as e:
        return JSONResponse(
            status_code=500,
            content={"status": "error", "message": f"Lỗi đăng nhập: {str(e)}"}
        )

@app.post("/api/auth/logout")
def api_logout(request: Request, response: Response, db: Session = Depends(database.get_db)):
    try:
        token = request.cookies.get("session_token")
        if not token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                token = auth_header[7:].strip()
        if token:
            auth.delete_session(db, token)
        response.delete_cookie("session_token")
        return {"status": "success", "message": "Đã đăng xuất thành công."}
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/auth/me")
def api_me(user: Optional[dict] = Depends(get_current_user_dependency)):
    if user:
        return {"authenticated": True, "user": user}
    return {"authenticated": False, "user": None}


@app.get("/api/notifications")
def get_notifications(
    keyword: str = "",
    start_date: str = "",
    end_date: str = "",
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để xem hộp thư.")
    for label, date_value in (("Từ ngày", start_date), ("Đến ngày", end_date)):
        if date_value:
            try:
                datetime.datetime.strptime(date_value, "%Y-%m-%d")
            except ValueError as error:
                raise HTTPException(status_code=422, detail=f"{label} không hợp lệ.") from error
    if start_date and end_date and start_date > end_date:
        raise HTTPException(status_code=422, detail="Khoảng thời gian lọc không hợp lệ.")

    items = core.get_user_notifications(
        db,
        user["id"],
        is_admin=bool(user.get("is_admin")),
        keyword=keyword.strip(),
        start_date=start_date,
        end_date=end_date
    )
    return {
        "items": items,
        "unread_count": sum(1 for item in items if not item["is_read"])
    }


@app.delete("/api/notifications/{notification_id}")
def delete_notification(
    notification_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
    if not core.delete_user_notification(db, notification_id, user["id"]):
        raise HTTPException(status_code=404, detail="Không tìm thấy thông báo hoặc bạn không có quyền xóa.")
    return {"status": "success", "deleted_count": 1}


@app.delete("/api/notifications")
def delete_all_notifications(
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
    deleted_count = core.delete_all_user_notifications(db, user["id"])
    return {"status": "success", "deleted_count": deleted_count}


@app.post("/api/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
    if not core.mark_notification_read(db, notification_id, user["id"]):
        raise HTTPException(status_code=404, detail="Không tìm thấy thông báo.")
    return {"status": "success"}

@app.post("/api/auth/change-password")
def api_change_password(
    req: schemas.ChangePasswordRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Bạn cần đăng nhập để thực hiện đổi mật khẩu.")
        success, msg = auth.change_password(
            db=db,
            username=user["username"],
            old_password=req.old_password,
            new_password=req.new_password
        )
        if not success:
            raise HTTPException(status_code=400, detail=msg)
        return {"status": "success", "message": msg}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/auth/forgot-password")
def api_forgot_password(
    req: schemas.ForgotPasswordRequest,
    db: Session = Depends(database.get_db)
):
    try:
        success, msg = auth.request_password_reset(
            db=db,
            username=req.username,
            email=req.email
        )
        if not success:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"status": "error", "message": msg}
            )
        return {"status": "success", "message": msg}
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "error", "message": f"Lỗi yêu cầu khôi phục mật khẩu: {str(e)}"}
        )

@app.post("/api/auth/reset-password")
def api_reset_password(
    req: schemas.ResetPasswordRequest,
    db: Session = Depends(database.get_db)
):
    try:
        success, msg = auth.verify_and_reset_password(
            db=db,
            token=req.token,
            new_password=req.new_password
        )
        if not success:
            return JSONResponse(
                status_code=status.HTTP_400_BAD_REQUEST,
                content={"status": "error", "message": msg}
            )
        return {"status": "success", "message": msg}
    except Exception as e:
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={"status": "error", "message": f"Lỗi đặt lại mật khẩu: {str(e)}"}
        )

# ==============================================================================
# 10. CONFIG APIS
# ==============================================================================

@app.get("/api/config")
def get_config(
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        user_id = user["id"] if user else None
        return auth.get_user_effective_settings(db, user_id, mask=True)
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/config")
def update_config(
    req: schemas.ConfigRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để lưu cấu hình cá nhân.")

        success, msg = auth.save_user_custom_settings(db, user["id"], req.model_dump())
        if not success:
            raise HTTPException(status_code=500, detail=msg)
        return {"status": "success", "message": msg}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/config/reset")
def reset_config_to_defaults(
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")

        success, msg = auth.reset_user_custom_settings(db, user["id"])
        if not success:
            raise HTTPException(status_code=500, detail=msg)
        return {
            "status": "success",
            "message": msg,
            "default_config": auth.mask_sensitive_settings(config.get_system_default_config())
        }
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/check-dedup")
def check_dedup_api(
    req: schemas.DedupCheckRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để kiểm tra nội dung trùng lặp.")
        match_result = core.check_cross_user_deduplication(db, raw_prompt=req.prompt, urls=req.urls)
        if match_result:
            rep = match_result["report"]
            return {
                "duplicate_found": True,
                "similarity": match_result["similarity"],
                "reason": match_result["reason"],
                "cached_report": {
                    "id": rep.get("id"),
                    "timestamp": rep.get("timestamp"),
                    "query": rep.get("query"),
                    "report_summary": rep.get("report_summary")
                }
            }
        return {"duplicate_found": False}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

# ==============================================================================
# 11. TASK APIS (NÂNG CẤP VẤN ĐỀ 4)
# ==============================================================================

@app.get("/api/tasks/{task_id}/status")
def get_task_status_endpoint(
    task_id: str,
    response: Response,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    response.headers["Cache-Control"] = "no-store"
    require_owned_task(task_id, user, db)
    mem_status = task_manager.get_task_status(task_id)
    if mem_status:
        return mem_status

    rep = core.get_report_by_id(db, task_id)
    if rep:
        return {
            "task_id": rep["id"],
            "user_id": rep.get("user_id"),
            "prompt": rep.get("query", ""),
            "status": rep["status"],
            "created_at": rep.get("timestamp", ""),
            "progress_text": rep.get("full_report", "") or rep.get("report_summary", ""),
            "report": rep,
            "is_active_memory": False
        }
    raise HTTPException(status_code=404, detail=f"Không tìm thấy tác vụ kiểm duyệt ID: '{task_id}'")

@app.get("/api/tasks/{task_id}/stream")
async def stream_task_endpoint(
    task_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    require_owned_task(task_id, user, db)
    q, past_chunks, current_status = await task_manager.subscribe(task_id)
    if q is None:
        rep = core.get_report_by_id(db, task_id)
        if rep:
            async def single_chunk_generator():
                yield rep.get("full_report", "") or rep.get("report_summary", "")
            return StreamingResponse(single_chunk_generator(), media_type="text/plain; charset=utf-8")
        raise HTTPException(status_code=404, detail="Tác vụ không tồn tại trong bộ nhớ hoặc cơ sở dữ liệu.")

    async def live_sub_generator():
        try:
            for c in past_chunks:
                yield c
            if current_status in config.TASK_TERMINAL_STATES:
                return

            while True:
                item = await q.get()
                if item is None:
                    break
                if isinstance(item, Exception):
                    yield f"\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:**\n> {str(item)}\n"
                    break
                yield item
        finally:
            await task_manager.unsubscribe(task_id, q)

    return StreamingResponse(
        live_sub_generator(),
        media_type="text/plain; charset=utf-8",
        headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
    )

@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task_endpoint(
    task_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    """
    [VẤN ĐỀ 4] Hủy tác vụ đang xử lý.
    - Cập nhật task_manager in-memory => STOPPED.
    - Cập nhật SQLite AuditHistory.status = STOPPED (không treo spinner).
    """
    task_record = require_owned_task(task_id, user, db)
    if task_record.get("status") in config.TASK_TERMINAL_STATES:
        raise HTTPException(status_code=409, detail="Tác vụ đã kết thúc và không thể dừng.")
    partial_text = task_manager.get_task_partial_text(task_id)

    stopped = await task_manager.stop_task(task_id, partial_text=partial_text)

    # Luôn cập nhật DB dù task có tồn tại trong memory hay không
    try:
        core.mark_status_stopped(db, task_id, partial_text=partial_text)
    except Exception as e:
        print(f"[CANCEL TASK DB WARN]: {e}")

    if not stopped:
        # Vẫn trả success nếu đã cập nhật DB (tránh user bị lỗi 404 khi task đã chạy xong nhưng status còn treo)
        rep = core.get_report_by_id(db, task_id)
        if rep:
            return {
                "status": "success",
                "message": f"Đã đánh dấu dừng tác vụ {task_id}.",
                "task_id": task_id,
                "new_status": config.TASK_STATUS_STOPPED
            }
        raise HTTPException(status_code=404, detail="Tác vụ không tồn tại hoặc đã hoàn tất.")

    return {
        "status": "success",
        "message": f"Đã dừng tác vụ {task_id}.",
        "task_id": task_id,
        "new_status": config.TASK_STATUS_STOPPED
    }

# ==============================================================================
# 12. VERIFY INTEGRITY
# ==============================================================================

@app.get("/api/verify/{report_id}")
def verify_report_integrity(report_id: str, db: Session = Depends(database.get_db)):
    try:
        clean_id = report_id.strip()
        stmt = select(models.AuditHistory).where(models.AuditHistory.id == clean_id)
        report = db.execute(stmt).scalar_one_or_none()

        if not report:
            stmt_post = select(models.ForumPost).where(
                (models.ForumPost.id == clean_id) | (models.ForumPost.origin_report_id == clean_id)
            )
            post = db.execute(stmt_post).scalar_one_or_none()
            if not post:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Không tìm thấy báo cáo kiểm duyệt có mã định danh: '{clean_id}'"
                )

            raw_sources = []
            try:
                raw_sources = json.loads(post.sources_verified) if post.sources_verified else []
            except Exception:
                raw_sources = []

            calculated_hash = core.generate_report_integrity_hash(
                report_id=post.id,
                created_at=post.created_at,
                ai_analysis=post.ai_analysis,
                sources_verified=raw_sources
            )

            stored_hash = post.verification_hash
            is_valid = bool(stored_hash and stored_hash == calculated_hash)

            return {
                "report_id": post.id,
                "is_valid": is_valid,
                "calculated_hash": calculated_hash,
                "stored_hash": stored_hash,
                "created_at": post.created_at,
                "verdict": post.verdict_label,
                "badge": post._get_badge_icon(),
                "sources_count": len(raw_sources),
                "sources": raw_sources,
                "message": "Báo cáo nguyên bản toàn vẹn 100% từ thời điểm xuất bản." if is_valid else "Mã băm không khớp hoặc báo cáo chưa được ký số toàn vẹn."
            }

        raw_sources = []
        try:
            raw_sources = json.loads(report.sources_verified) if report.sources_verified else []
        except Exception:
            raw_sources = []

        calculated_hash = core.generate_report_integrity_hash(
            report_id=report.id,
            created_at=report.created_at,
            ai_analysis=report.ai_analysis,
            sources_verified=raw_sources
        )

        stored_hash = report.verification_hash
        is_valid = bool(stored_hash and stored_hash == calculated_hash)

        return {
            "report_id": report.id,
            "is_valid": is_valid,
            "calculated_hash": calculated_hash,
            "stored_hash": stored_hash,
            "created_at": report.created_at,
            "verdict": report.verdict_label,
            "badge": report._get_badge_icon(),
            "sources_count": len(raw_sources),
            "sources": raw_sources,
            "message": "Báo cáo nguyên bản toàn vẹn 100% từ thời điểm thẩm định." if is_valid else "Mã băm không khớp hoặc báo cáo chưa được ký số toàn vẹn."
        }
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

# ==============================================================================
# 13. HISTORY APIS
# ==============================================================================

@app.get("/api/history")
def get_history(
    limit: int = 50,
    offset: int = 0,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để xem lịch sử kiểm duyệt cá nhân.")
        return core.get_user_history(db, user["id"], limit=limit, offset=offset)
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/history/search")
def search_history(
    keyword: str = "",
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để tìm kiếm trong lịch sử.")
        return core.search_user_history(db, user["id"], keyword)
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/history/{report_id}")
def get_history_detail(
    report_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        rep = core.get_report_by_id(db, report_id)
        if not rep:
            raise HTTPException(status_code=404, detail="Bản ghi lịch sử kiểm duyệt không tồn tại.")
        if rep.get("user_id") != (user or {}).get("id") and not rep.get("is_public"):
            if not user:
                raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để xem báo cáo riêng tư.")
            raise HTTPException(status_code=404, detail="Bản ghi lịch sử kiểm duyệt không tồn tại.")
        return rep
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.delete("/api/history/{report_id}")
def delete_single_report(
    report_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
        success = core.delete_user_history_item(db, report_id, user["id"])
        if not success:
            raise HTTPException(status_code=404, detail="Không tìm thấy bài kiểm duyệt hoặc bạn không có quyền xóa.")
        return {"status": "success", "message": f"Đã xóa phiên kiểm duyệt cá nhân {report_id}."}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.delete("/api/history")
def clear_all_history(
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
        core.clear_user_all_history(db, user["id"])
        return {"status": "success", "message": "Đã xóa toàn bộ lịch sử cá nhân (bài đăng trên Diễn đàn vẫn được bảo toàn)."}
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/history/{report_id}/share")
def toggle_share_report(
    report_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thực hiện hành động này.")

        res = core.toggle_forum_share(db, report_id, user["id"])
        if res.get("code") == 403:
            raise HTTPException(status_code=403, detail=res.get("message"))
        if res.get("status") == "error":
            raise HTTPException(status_code=res.get("code", 400), detail=res.get("message"))
        return res
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

# ==============================================================================
# 14. FORUM APIS
# ==============================================================================

@app.get("/api/forum")
def get_forum_list(
    limit: int = 50,
    offset: int = 0,
    sort_by_reports: bool = False,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        posts = core.get_forum_posts(
            db, limit=limit, offset=offset, sort_by_reports=sort_by_reports,
            viewer_user_id=user["id"] if user else None
        )
        return JSONResponse(
            content=posts,
            media_type="application/json; charset=utf-8",
            headers={
                "ngrok-skip-browser-warning": "true",
                "Cache-Control": "no-cache"
            }
        )
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/forum/search")
def search_forum(keyword: str = "", db: Session = Depends(database.get_db)):
    try:
        return core.search_forum_posts(db, keyword)
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.get("/api/forum/{post_id}")
def get_forum_post_detail(
    post_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        post = core.get_forum_post_by_id(db, post_id)
        if not post:
            post = core.get_report_by_id(db, post_id)
        if not post:
            raise HTTPException(status_code=404, detail="Bài viết Diễn đàn không tồn tại hoặc đã bị gỡ bỏ.")
        if user:
            forum_post = db.execute(
                select(models.ForumPost).where(
                    (models.ForumPost.id == post_id) | (models.ForumPost.origin_report_id == post_id)
                )
            ).scalar_one_or_none()
            if forum_post:
                vote = db.execute(
                    select(models.ForumVote).where(
                        models.ForumVote.post_id == forum_post.id,
                        models.ForumVote.user_id == user["id"]
                    )
                ).scalars().first()
                post["viewer_vote"] = vote.vote_type if vote else None
        return post
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/forum/create")
async def create_forum_post_endpoint(
    content: str = Form(...),
    urls: str = Form("[]"),
    files: List[UploadFile] = File(None),
    pasted_images: str = Form("[]"),
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để đăng bài lên Diễn đàn cộng đồng.")

        clean_content = str(content).strip()
        try:
            parsed_pasted_images = json.loads(pasted_images) if pasted_images else []
        except Exception:
            parsed_pasted_images = []

        if not clean_content and not files and not parsed_pasted_images:
            raise HTTPException(status_code=400, detail="Nội dung bài viết hoặc tệp đính kèm không được để trống.")

        user_id = user["id"]
        username = user.get("fullname") or user.get("username")

        try:
            parsed_urls = json.loads(urls) if urls else []
        except Exception:
            parsed_urls = []

        clean_urls = core.deduplicate_urls(parsed_urls)
        scraped_content_chunks = []

        if clean_urls:
            crawled_dict = await anyio.to_thread.run_sync(core.scrape_urls_parallel, clean_urls, 3000)
            for u, txt in crawled_dict.items():
                scraped_content_chunks.append(f"DỮ LIỆU TỪ LINK ({u}):\n{txt}")

        media_metadata_list = []

        if parsed_pasted_images:
            for idx, img_b64 in enumerate(parsed_pasted_images):
                if not img_b64:
                    continue
                if "," in img_b64:
                    _, b64_data = img_b64.split(",", 1)
                else:
                    b64_data = img_b64

                try:
                    raw_bytes = base64.b64decode(b64_data)
                    timestamp_prefix = int(datetime.datetime.now().timestamp())
                    unique_filename = f"{timestamp_prefix}_clipboard_paste_{idx}.png"
                    saved_filepath = os.path.join(UPLOAD_DIR, unique_filename)

                    with open(saved_filepath, "wb") as f_out:
                        f_out.write(raw_bytes)

                    media_metadata_list.append({
                        "type": "image",
                        "file_url": f"/uploads/{unique_filename}",
                        "filename": unique_filename,
                        "extracted_text": ""
                    })
                except Exception as ex:
                    print(f"[CẢNH BÁO CLIPBOARD IMAGE]: {ex}")

        if files:
            for file in files:
                if not file.filename:
                    continue
                file_bytes = await file.read()
                timestamp_prefix = int(datetime.datetime.now().timestamp())
                original_filename = os.path.basename(file.filename.replace("\\", "/"))
                safe_filename = re.sub(
                    r'[<>:"/\\|?*\x00-\x1f]',
                    "_",
                    original_filename
                ).strip(" .") or "tep_tai_len"
                unique_filename = f"{timestamp_prefix}_{safe_filename}"
                saved_filepath = os.path.join(UPLOAD_DIR, unique_filename)

                with open(saved_filepath, "wb") as f_out:
                    f_out.write(file_bytes)

                ext = safe_filename.split('.')[-1].lower() if '.' in safe_filename else ""
                c_type = file.content_type or ""
                media_type = "document"
                if c_type.startswith("image/") or ext in ["jpg", "jpeg", "png", "webp", "gif", "bmp"]:
                    media_type = "image"
                elif c_type.startswith("video/") or audio_transcriber.is_video_extension(ext):
                    media_type = "video"
                elif c_type.startswith("audio/") or audio_transcriber.is_audio_extension(ext):
                    media_type = "audio"

                processed_parts, extracted_txt = await anyio.to_thread.run_sync(
                    process_uploaded_file, safe_filename, file_bytes, c_type
                )
                if extracted_txt:
                    scraped_content_chunks.append(f"DỮ LIỆU TỪ FILE ({safe_filename}):\n{extracted_txt}")

                media_metadata_list.append({
                    "type": media_type,
                    "file_url": f"/uploads/{unique_filename}",
                    "filename": original_filename,
                    "extracted_text": extracted_txt[:1500] if extracted_txt else ""
                })

        full_scraped_content = "\n\n".join(scraped_content_chunks)

        post_record = core.create_direct_forum_post(
            db=db,
            user_id=user_id,
            username=username,
            content=clean_content or "Chia sẻ hình ảnh/tài liệu",
            urls=clean_urls,
            media_meta=media_metadata_list,
            scraped_content=full_scraped_content
        )

        return {
            "status": "success",
            "message": "Đăng bài lên Diễn đàn cộng đồng thành công!",
            "post": post_record
        }
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/forum/{post_id}/vote")
def vote_forum_endpoint(
    post_id: str,
    req: schemas.VoteRequest,
    request: Request,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        ip_addr = request.client.host if request.client else ""
        user_id = user["id"] if user else None
        res = core.vote_forum_post(db, post_id, req.vote_type, user_id=user_id, ip_address=ip_addr)
        if res.get("status") == "error":
            raise HTTPException(status_code=404, detail=res.get("message"))
        return res
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/forum/{post_id}/comment")
def comment_forum_endpoint(
    post_id: str,
    req: schemas.CommentRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        author_name = user.get("fullname") or user.get("username") if user else (req.username.strip() if req.username else "Khách")
        user_id = user["id"] if user else None

        res = core.add_forum_comment(db, post_id, req.text, username=author_name, user_id=user_id)
        if res.get("status") == "error":
            raise HTTPException(status_code=400, detail=res.get("message"))
        return res
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})


@app.post("/api/forum/{post_id}/comment-with-media")
async def comment_forum_with_media_endpoint(
    post_id: str,
    text: str = Form(""),
    files: List[UploadFile] = File(None),
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        media_items = []
        for file in files or []:
            if not file.filename:
                continue
            file_bytes = await file.read()
            safe_name = re.sub(
                r'[<>:"/\\|?*\x00-\x1f]',
                "_",
                os.path.basename(file.filename.replace("\\", "/"))
            ).strip(" .") or "tep_tai_len"
            stored_name = f"{int(datetime.datetime.now().timestamp())}_{random.randint(1000, 9999)}_{safe_name}"
            with open(os.path.join(UPLOAD_DIR, stored_name), "wb") as output_file:
                output_file.write(file_bytes)
            extension = safe_name.rsplit(".", 1)[-1].lower() if "." in safe_name else ""
            content_type = file.content_type or ""
            media_type = "document"
            if content_type.startswith("image/") or extension in {"jpg", "jpeg", "png", "webp", "gif", "bmp"}:
                media_type = "image"
            elif content_type.startswith("video/") or audio_transcriber.is_video_extension(extension):
                media_type = "video"
            elif content_type.startswith("audio/") or audio_transcriber.is_audio_extension(extension):
                media_type = "audio"
            media_items.append({
                "type": media_type,
                "file_url": f"/uploads/{stored_name}",
                "filename": safe_name
            })

        author_name = user.get("fullname") or user.get("username") if user else "Khách"
        user_id = user["id"] if user else None
        result = core.add_forum_comment(
            db, post_id, text, username=author_name, user_id=user_id, media_meta=media_items
        )
        if result.get("status") == "error":
            raise HTTPException(status_code=400, detail=result.get("message"))
        return result
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/forum/{post_id}/unshare")
def unshare_forum_endpoint(
    post_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thực hiện hành động này.")
        res = core.toggle_forum_share(db, post_id, user["id"])
        if res.get("code") == 403:
            raise HTTPException(status_code=403, detail=res.get("message"))
        if res.get("status") == "error":
            raise HTTPException(status_code=res.get("code", 400), detail=res.get("message"))
        return res
    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})

@app.post("/api/forum/posts/{post_id}/report")
@app.post("/api/forum/{post_id}/report")
def report_forum_post(
    post_id: str,
    req: schemas.ReportCreateRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    reporter_id = user["id"] if user else None
    reporter_name = (user.get("fullname") or user.get("username")) if user else "Ẩn danh"

    full_reason = req.reason
    if req.notes:
        full_reason += f" - Ghi chú: {req.notes.strip()}"

    success, msg, report_data = core.create_forum_report(
        db=db,
        post_id=post_id,
        reporter_id=reporter_id,
        reporter_name=reporter_name,
        reason=full_reason
    )
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    return {"status": "success", "message": msg, "report": report_data}

@app.post("/api/forum/comments/{comment_id}/report")
def report_forum_comment_endpoint(
    comment_id: str,
    req: schemas.CommentReportRequest,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    reporter_id = user["id"] if user else None
    reporter_name = (user.get("fullname") or user.get("username")) if user else "Ẩn danh"

    stmt = select(models.ForumComment).where(models.ForumComment.id == comment_id)
    comment = db.execute(stmt).scalar_one_or_none()
    if not comment:
        raise HTTPException(status_code=404, detail="Không tìm thấy bình luận cần báo cáo.")

    full_reason = f"[Bình luận]: {req.reason}"
    if req.notes:
        full_reason += f" - Ghi chú: {req.notes.strip()}"

    success, msg, report_data = core.create_forum_report(
        db=db,
        post_id=comment.post_id,
        reporter_id=reporter_id,
        reporter_name=reporter_name,
        reason=full_reason,
        comment_id=comment_id
    )
    if not success:
        raise HTTPException(status_code=400, detail=msg)
    return {"status": "success", "message": "Đã ghi nhận báo cáo bình luận vi phạm thành công!", "report": report_data}

# ==============================================================================
# 15. FOLLOWUP
# ==============================================================================

@app.post("/api/followup")
async def followup_endpoint(
    req: schemas.FollowupRequest,
    request: Request,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    request_received_at = datetime.datetime.now().astimezone()
    slot_acquired = False
    slot_transferred_to_stream = False
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để sử dụng tính năng này.")

        valid_keys, key_err, user_cfg = auth.validate_user_api_keys(db, user["id"])
        if not valid_keys:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "code": "API_KEYS_REQUIRED",
                    "message": key_err,
                    "detail": key_err
                }
            )

        slot_acquired = await _acquire_ai_slot_with_retry(
            request.is_disconnected,
            wait_if_busy=False
        )
        if not slot_acquired:
            raise HTTPException(
                status_code=429,
                detail="Một yêu cầu AI khác đang được xử lý. Hãy đợi yêu cầu đó hoàn tất trước khi gửi câu hỏi tiếp theo."
            )

        async def managed_stream():
            nonlocal slot_acquired
            response_started_at = time.perf_counter()
            first_token_at = None
            pending_sources_block = ""
            source_json_splitter = core.SourceJsonStreamSplitter()
            async def cancel_check():
                return await request.is_disconnected()

            try:
                async for chunk in core.followup_ai_engine(
                    report_id=req.report_id,
                    question=req.question,
                    report_context=req.report_context,
                    user_settings=user_cfg,
                    previous_run_id=req.previous_run_id,
                    request_received_at=request_received_at,
                    cancel_check=cancel_check,
                ):
                    report_chunk, source_chunk = source_json_splitter.feed(chunk)
                    pending_sources_block += source_chunk
                    if first_token_at is None and report_chunk:
                        first_token_at = time.perf_counter()
                    if report_chunk:
                        yield report_chunk
                final_report_chunk = source_json_splitter.flush()
                if final_report_chunk:
                    if first_token_at is None:
                        first_token_at = time.perf_counter()
                    yield final_report_chunk
                completed_at = time.perf_counter()
                first_token_seconds = (
                    first_token_at - response_started_at
                    if first_token_at is not None
                    else completed_at - response_started_at
                )
                yield (
                    "\n\n---\n"
                    f"**⏱️ TTFT:** {first_token_seconds:.2f} giây · "
                    f"**Thời gian hoàn tất:** "
                    f"{completed_at - response_started_at:.2f} giây\n"
                )
                if pending_sources_block:
                    yield pending_sources_block
            except asyncio.CancelledError:
                raise
            finally:
                if slot_acquired:
                    _release_ai_slot_safely()
                    slot_acquired = False

        stream_response = StreamingResponse(
            managed_stream(),
            media_type="text/plain; charset=utf-8",
            headers={
                "X-Task-Status": "PROCESSING",
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no"
            }
        )
        slot_transferred_to_stream = True
        return stream_response
    except HTTPException:
        raise
    except Exception as e:
        if slot_acquired:
            _release_ai_slot_safely()
            slot_acquired = False
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})
    finally:
        if slot_acquired and not slot_transferred_to_stream:
            _release_ai_slot_safely()

# ==============================================================================
# 16. FILE PROCESSING - CROSS-MODAL PIPELINE (VIDEO/AUDIO/IMAGE/DOC)
#     [STRICT IMAGE MIME WHITELIST]
# ==============================================================================

def extract_docx_data(content: bytes):
    text_chunks = []
    images = []
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            document_xml = archive.read("word/document.xml")
            tree = ET.fromstring(document_xml)
            body = next(
                (node for node in tree.iter() if node.tag.endswith("}body")),
                None,
            )
            if body is None:
                raise ValueError("Tệp Word không có phần nội dung chính.")

            def read_element(element):
                parts = []
                for node in element.iter():
                    local_name = node.tag.rsplit("}", 1)[-1]
                    if local_name == "t" and node.text:
                        parts.append(node.text)
                    elif local_name == "tab":
                        parts.append("\t")
                    elif local_name in {"br", "cr"}:
                        parts.append("\n")
                return "".join(parts).strip()

            for block in body:
                local_name = block.tag.rsplit("}", 1)[-1]
                if local_name == "p":
                    paragraph = read_element(block)
                    if paragraph:
                        text_chunks.append(paragraph)
                elif local_name == "tbl":
                    for row in block:
                        if not row.tag.endswith("}tr"):
                            continue
                        cells = [
                            read_element(cell)
                            for cell in row
                            if cell.tag.endswith("}tc")
                        ]
                        if any(cells):
                            text_chunks.append(" | ".join(cells))

            mime_map = {
                "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "png": "image/png", "webp": "image/webp",
                "gif": "image/gif", "bmp": "image/bmp"
            }
            for filename in archive.namelist():
                if filename.startswith("word/media/"):
                    ext = filename.split('.')[-1].lower()
                    if ext in mime_map:
                        img_bytes = archive.read(filename)
                        images.append(_openai_image_content(img_bytes, mime_map[ext]))
    except (OSError, ValueError, KeyError, zipfile.BadZipFile, ET.ParseError) as exc:
        print(f"[DOCX PROCESS ERROR] Không thể đọc nội dung Word: {exc}")
        return f"[Không thể trích xuất nội dung Word: {exc}]", []

    full_text = "\n".join(text_chunks).strip()
    return full_text, images


def extract_video_keyframes_with_timestamps(
    video_bytes: bytes,
    num_frames: int = 8,
    max_size: int = 720,
    quality: int = 85
) -> List[Dict[str, Any]]:
    """
    Trích xuất N keyframe phân bố đều kèm MỐC THỜI GIAN chính xác.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("[VIDEO KEYFRAME] OpenCV chưa cài. Bỏ qua trích xuất.")
        return []

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tmp:
            tmp.write(video_bytes)
            tmp_path = tmp.name

        cap = cv2.VideoCapture(tmp_path)
        if not cap.isOpened():
            print(f"[VIDEO KEYFRAME] Không mở được video.")
            return []

        total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = cap.get(cv2.CAP_PROP_FPS)
        if fps is None or fps <= 0:
            fps = 30.0

        if total_frames <= 0:
            cap.release()
            return []

        target_count = max(1, min(num_frames, total_frames))
        indices = np.linspace(0, total_frames - 1, num=target_count, dtype=int)

        results: List[Dict[str, Any]] = []
        for idx in indices:
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(idx))
            ret, frame = cap.read()
            if not ret:
                continue

            h, w = frame.shape[:2]
            if max(h, w) > max_size:
                scale = max_size / max(h, w)
                frame = cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)

            ok, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
            if not ok:
                continue

            timestamp_sec = float(idx) / float(fps) if fps > 0 else 0.0
            timestamp_str = f"{int(timestamp_sec // 60):02d}:{int(timestamp_sec % 60):02d}"

            results.append({
                "bytes": buf.tobytes(),
                "timestamp_sec": round(timestamp_sec, 2),
                "timestamp_str": timestamp_str,
                "frame_index": int(idx)
            })

        cap.release()
        print(f"[VIDEO KEYFRAME] Đã trích xuất {len(results)} keyframes có timestamp.")
        return results

    except Exception as e:
        print(f"[VIDEO KEYFRAME ERROR]: {e}")
        return []
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def extract_video_grid(video_bytes: bytes, video_ext: str) -> tuple[bytes, list[str]]:
    import cv2
    from PIL import Image, ImageDraw, ImageOps

    safe_ext = re.sub(r"[^a-zA-Z0-9]", "", str(video_ext or "mp4")) or "mp4"
    temp_path = None
    capture = None
    try:
        with tempfile.NamedTemporaryFile(suffix=f".{safe_ext}", delete=False) as temp_file:
            temp_file.write(video_bytes)
            temp_path = temp_file.name

        capture = cv2.VideoCapture(temp_path)
        if not capture.isOpened():
            raise ValueError("Không thể mở tệp video để trích xuất khung hình.")
        frame_count = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        fps = float(capture.get(cv2.CAP_PROP_FPS) or 0)
        if frame_count <= 0:
            raise ValueError("Video không có khung hình hợp lệ.")

        tile_width, tile_height = 320, 180
        grid = Image.new("RGB", (tile_width * 3, tile_height), color=(18, 24, 35))
        draw = ImageDraw.Draw(grid)
        timestamps = []
        for index, percentage in enumerate((0.15, 0.50, 0.85)):
            frame_index = min(frame_count - 1, round((frame_count - 1) * percentage))
            capture.set(cv2.CAP_PROP_POS_FRAMES, frame_index)
            success, frame = capture.read()
            if not success:
                continue
            timestamp_seconds = frame_index / fps if fps > 0 else 0
            timestamp = f"{timestamp_seconds:.2f}s ({int(percentage * 100)}%)"
            timestamps.append(timestamp)
            rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            tile = Image.fromarray(rgb_frame)
            tile = ImageOps.contain(tile, (tile_width, tile_height), Image.Resampling.LANCZOS)
            x = index * tile_width + (tile_width - tile.width) // 2
            y = (tile_height - tile.height) // 2
            grid.paste(tile, (x, y))
            draw.rectangle(
                (index * tile_width, tile_height - 25, (index + 1) * tile_width, tile_height),
                fill=(0, 0, 0)
            )
            draw.text((index * tile_width + 8, tile_height - 21), timestamp, fill=(255, 255, 255))

        if not timestamps:
            raise ValueError("Không trích xuất được khung hình đại diện từ video.")
        output = io.BytesIO()
        grid.save(output, format="JPEG", quality=85, optimize=True)
        return output.getvalue(), timestamps
    finally:
        if capture is not None:
            capture.release()
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)


def _is_allowed_image_mime(mime: str) -> bool:
    """[STRICT GUARD] Chỉ cho phép các mime ảnh đã hỗ trợ."""
    if not mime:
        return False
    clean = mime.strip().lower()
    if clean == "image/jpg":
        clean = "image/jpeg"
    return clean in config.STRICT_IMAGE_MIME_WHITELIST


def process_uploaded_file(file_name: str, content: bytes, content_type: str) -> tuple:
    """
    Xử lý file đa phương thức thành content parts theo chuẩn OpenAI.
    """
    safe_name = os.path.basename(file_name)
    ext = safe_name.split('.')[-1].lower() if '.' in safe_name else ""
    extracted_text = ""

    # IMAGE - Gemma hỗ trợ native vision - STRICT WHITELIST
    if content_type.startswith("image/") or ext in ["jpg", "jpeg", "png", "webp", "gif", "bmp"]:
        mime = content_type if content_type.startswith("image/") else f"image/{ext}"
        if mime == "image/jpg":
            mime = "image/jpeg"

        if not _is_allowed_image_mime(mime):
            print(f"[STRICT GUARD] Từ chối mime ảnh không hợp lệ: {mime}")
            return [], f"[Ảnh không được hỗ trợ định dạng: {mime}]"

        try:
            return [_openai_image_content(content, mime)], ""
        except Exception as ex:
            print(f"[STRICT GUARD] Lỗi mã hóa ảnh: {ex}")
            return [], f"[Lỗi xử lý ảnh: {str(ex)}]"

    # VIDEO - CROSS-MODAL DECOMPOSITION PIPELINE
    if content_type.startswith("video/") or audio_transcriber.is_video_extension(ext):
        parts: List[Any] = []
        grid_image = None
        frame_timestamps = []
        try:
            grid_image, frame_timestamps = extract_video_grid(content, ext)
        except Exception as ex:
            print(f"[VIDEO GRID ERROR]: {ex}")

        video_audio_wav = audio_transcriber.extract_audio_from_video_ffmpeg(content, video_ext=ext)
        transcript_video = ""
        timestamped_segments: List[Dict[str, Any]] = []
        profile_text = ""

        if video_audio_wav:
            try:
                transcript_video, timestamped_segments, profile_text, _metrics = \
                    audio_transcriber.process_audio_input_with_timestamps(
                        audio_bytes=video_audio_wav,
                        filename=f"{safe_name}.wav",
                        language=config.AUDIO_TRANSCRIPTION_LANGUAGE
                    )
            except Exception as ex:
                print(f"[VIDEO AUDIO PROCESS ERROR]: {ex}")

        extracted_text = transcript_video or ""

        header_text = (
            f"=== 🎥 DỮ LIỆU VIDEO ĐÃ ĐƯỢC PHÂN TÁCH ĐA PHƯƠNG THỨC: {safe_name} ===\n"
            f"- Khung hình đại diện: {', '.join(frame_timestamps) or 'không trích xuất được'}\n"
            f"- Các khung hình được ghép thành một ảnh lưới duy nhất.\n"
            f"- Có luồng âm thanh: {'Có' if video_audio_wav else 'Không'}\n"
            f"\n"
            f"- Quan sát ảnh lưới để mô tả khách quan bối cảnh và dấu hiệu chỉnh sửa.\n"
            f"- Đối chiếu hình ảnh với transcript/audio profile nếu có.\n"
            f"=== KẾT THÚC HEADER VIDEO ===\n"
        )
        parts.append(_openai_text_content(header_text))
        if grid_image:
            parts.append(_openai_image_content(grid_image, "image/jpeg"))
        else:
            parts.append(_openai_text_content(
                "[Không trích xuất được ảnh lưới video; chỉ có thể phân tích transcript/audio nếu có.]"
            ))

        if timestamped_segments:
            ts_transcript_text = audio_transcriber.generate_timestamped_transcript_text(
                timestamped_segments, fallback_text=transcript_video
            )
            parts.append(_openai_text_content(f"\n{ts_transcript_text}\n"))
        elif transcript_video:
            parts.append(_openai_text_content(
                f"\n=== 📝 BẢN GỠ BĂNG LỜI THOẠI (không có mốc thời gian) ===\n{transcript_video}\n=== HẾT ===\n"
            ))
        else:
            parts.append(_openai_text_content(
                "\n=== 📝 BẢN GỠ BĂNG LỜI THOẠI ===\n"
                "(Không nhận diện được lời thoại rõ ràng. Có thể là nhạc nền, tiếng ồn hoặc audio không có tiếng người.)\n"
                "=== HẾT ===\n"
            ))

        if profile_text:
            parts.append(_openai_text_content(f"\n{profile_text}\n"))

        parts.append(_openai_text_content("\n=== 🏁 KẾT THÚC DỮ LIỆU VIDEO ĐA PHƯƠNG THỨC ===\n"))

        return parts, extracted_text

    # AUDIO - CHUYỂN 100% SANG TEXT + ACOUSTIC PROFILE
    if content_type.startswith("audio/") or audio_transcriber.is_audio_extension(ext):
        try:
            transcript, timestamped_segments, profile_text, _metrics = \
                audio_transcriber.process_audio_input_with_timestamps(
                    audio_bytes=content,
                    filename=safe_name,
                    language=config.AUDIO_TRANSCRIPTION_LANGUAGE
                )
        except Exception as ex:
            print(f"[AUDIO PROCESS ERROR]: {ex}")
            transcript = ""
            timestamped_segments = []
            profile_text = f"Không thể phân tích âm thanh: {str(ex)}"

        combined = f"=== 🎙️ DỮ LIỆU ÂM THANH ĐẦU VÀO: {safe_name} ===\n\n"

        if timestamped_segments:
            combined += audio_transcriber.generate_timestamped_transcript_text(
                timestamped_segments, fallback_text=transcript
            ) + "\n\n"
        else:
            combined += "📝 **[BẢN GỠ BĂNG LỜI THOẠI]:**\n"
            combined += f"{transcript if transcript else '(Không nhận diện được lời thoại rõ ràng.)'}\n\n"

        if profile_text:
            combined += profile_text + "\n"

        combined += "=== KẾT THÚC DỮ LIỆU ÂM THANH ==="

        return [_openai_text_content(combined)], transcript

    # PDF - extract text for chat-completion APIs
    if ext == "pdf" or content_type == "application/pdf":
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            page_texts = []
            has_extractable_text = False
            for page_number, page in enumerate(reader.pages, start=1):
                page_text = (page.extract_text() or "").strip()
                has_extractable_text = has_extractable_text or bool(page_text)
                page_texts.append(
                    f"[Trang {page_number}]\n{page_text}"
                    if page_text
                    else f"[Trang {page_number}: không trích xuất được lớp văn bản.]"
                )
            pdf_text = "\n\n".join(page_texts).strip()
            if not has_extractable_text:
                pdf_text += (
                    "\n\n[HỆ THỐNG]: PDF này có thể là bản scan hoặc không có lớp "
                    "văn bản; nội dung hình ảnh chưa được OCR."
                )
            return [
                _openai_text_content(
                    f"--- NỘI DUNG TỆP PDF ({safe_name}) ---\n{pdf_text}\n--- KẾT THÚC TỆP PDF ---"
                )
            ], pdf_text[:1500] or "[Tệp tài liệu PDF]"
        except Exception as ex:
            print(f"[PDF PROCESS ERROR]: {ex}")
            return [_openai_text_content(f"[Không thể trích xuất văn bản PDF '{safe_name}': {ex}]")], "[Tệp tài liệu PDF]"

    # WORD (DOCX/DOC)
    if ext in ["docx", "doc"]:
        if ext == "doc":
            message = (
                f"[Không thể đọc tệp Word cũ '{safe_name}'. "
                "Hãy lưu tệp dưới định dạng .docx rồi tải lại.]"
            )
            return [_openai_text_content(message)], message
        text, images = extract_docx_data(content)
        parts = []
        extracted_text = text
        if text:
            parts.append(_openai_text_content(
                f"--- NỘI DUNG VĂN BẢN TRONG TỆP WORD ({safe_name}) ---\n{text}\n--- KẾT THÚC VĂN BẢN ---"
            ))
        if images:
            parts.append(_openai_text_content(
                f"[HỆ THỐNG]: Phát hiện {len(images)} hình ảnh nhúng trong tệp Word '{safe_name}':"
            ))
            parts.extend(images)
        return parts, extracted_text

    # EXCEL
    if ext in ["xlsx", "xls"]:
        workbook = None
        try:
            import openpyxl
            workbook = openpyxl.load_workbook(
                io.BytesIO(content),
                data_only=True,
                read_only=True,
            )
            sheets_text = []
            for sheet in workbook.sheetnames:
                ws = workbook[sheet]
                sheets_text.append(f"[Trang tính: {sheet}]")
                for row in ws.iter_rows():
                    last_nonempty = max(
                        (
                            index
                            for index, cell in enumerate(row)
                            if cell.value is not None and str(cell.value).strip()
                        ),
                        default=-1,
                    )
                    row_vals = [
                        str(cell.value).strip() if cell.value is not None else ""
                        for cell in row[:last_nonempty + 1]
                    ]
                    if row_vals:
                        sheets_text.append(
                            f"[Hàng {row[0].row}] " + "\t".join(row_vals)
                        )
            full_sheet_txt = "\n".join(sheets_text)
            return [_openai_text_content(
                f"--- NỘI DUNG TỆP EXCEL ({safe_name}) ---\n{full_sheet_txt}\n--- KẾT THÚC TỆP ---"
            )], full_sheet_txt
        except Exception as ex:
            print(f"[EXCEL PROCESS ERROR] Không thể đọc '{safe_name}': {ex}")
            message = (
                f"[Không thể trích xuất bảng tính '{safe_name}': {ex}. "
                "Hãy tải lại tệp .xlsx hợp lệ.]"
            )
            return [_openai_text_content(message)], message
        finally:
            if workbook is not None:
                workbook.close()

    # TEXT/CSV/PLAIN
    text_extensions = {
        "txt", "md", "csv", "tsv", "json", "xml", "html", "htm",
        "log", "yaml", "yml", "ini",
    }
    if ext not in text_extensions and not content_type.startswith("text/"):
        message = f"[Định dạng tệp '{safe_name}' chưa được hỗ trợ để trích xuất nội dung.]"
        return [_openai_text_content(message)], message

    encodings = []
    if content.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings.append("utf-16")
    elif len(content) >= 4 and len(content) % 2 == 0:
        even_nulls = content[0::2].count(0)
        odd_nulls = content[1::2].count(0)
        null_ratio = max(even_nulls, odd_nulls) / (len(content) / 2)
        if null_ratio >= 0.3:
            encodings.append("utf-16-le" if odd_nulls > even_nulls else "utf-16-be")
    encodings.append("utf-8-sig")
    encodings.extend(("cp1258", "cp1252"))

    decoded_text = None
    for encoding in encodings:
        try:
            decoded_text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if decoded_text is None:
        message = f"[Không thể giải mã văn bản trong tệp '{safe_name}'.]"
        return [_openai_text_content(message)], message
    return [_openai_text_content(
        f"--- NỘI DUNG TỆP ({safe_name}) ---\n{decoded_text}\n--- KẾT THÚC TỆP ---"
    )], decoded_text


def truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) > max_words:
        return " ".join(words[:max_words]) + f"\n\n[HỆ THỐNG]: Đã cắt bớt nội dung vượt quá giới hạn {max_words} từ."
    return text

# ==============================================================================
# 17. CHAT ENDPOINT (MAIN AI FACT-CHECK)
#     [VẤN ĐỀ 4] SEMAPHORE LUÔN ĐƯỢC RELEASE + ĐỒNG BỘ TRẠNG THÁI STOPPED/ERROR
# ==============================================================================

@app.post("/api/chat")
async def chat_endpoint(
    request: Request,
    prompt: str = Form(""),
    urls: str = Form("[]"),
    report_id: str = Form(""),
    reused_media: str = Form("[]"),
    pasted_images: str = Form("[]"),
    max_results: int = Form(0),
    files: List[UploadFile] = File(None),
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    request_received_at = datetime.datetime.now().astimezone()
    slot_acquired = False
    slot_transferred_to_stream = False
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để bắt đầu phiên kiểm duyệt thông tin.")

        user_id = user["id"]
        username = user.get("fullname") or user.get("username")

        valid_keys, key_err, user_cfg = auth.validate_user_api_keys(db, user_id)
        if not valid_keys:
            return JSONResponse(
                status_code=400,
                content={
                    "status": "error",
                    "code": "API_KEYS_REQUIRED",
                    "message": key_err,
                    "detail": key_err
                }
            )
        slot_acquired = await _acquire_ai_slot_with_retry(
            request.is_disconnected,
            wait_if_busy=False
        )
        if not slot_acquired:
            raise HTTPException(
                status_code=429,
                detail="Một yêu cầu kiểm duyệt khác đang được xử lý. Hãy đợi yêu cầu đó hoàn tất trước khi gửi hoặc tạo lại bài khác."
            )

        max_prompt_words = user_cfg.get("max_prompt_words", 3500)
        max_files = user_cfg.get("max_files", 5)
        max_audio_words = user_cfg.get("max_audio_words", 3500)
        configured_max_results = max_results or user_cfg.get(
            "exa_max_results", config.DEFAULT_EXA_MAX_RESULTS
        )
        configured_max_results = max(1, min(20, int(configured_max_results)))

        raw_prompt_text = unicodedata.normalize(
            "NFC",
            core.clean_existing_sources_block(prompt.strip())
        )
        raw_prompt_text = re.sub(r"[^\S\n]+", " ", raw_prompt_text)
        raw_prompt_text = re.sub(r"\n{3,}", "\n\n", raw_prompt_text)
        raw_prompt_text = core.deduplicate_text_urls(raw_prompt_text)
        if len(raw_prompt_text) > 10000:
            truncation_notice = (
                "\n\n[HỆ THỐNG]: Nội dung đã được cắt tại giới hạn 10.000 ký tự."
            )
            raw_prompt_text = (
                raw_prompt_text[:10000 - len(truncation_notice)].rstrip()
                + truncation_notice
            )

        prompt_word_count = len(raw_prompt_text.split())
        if prompt_word_count > max_prompt_words:
            raise HTTPException(status_code=400, detail=f"Nội dung prompt vượt quá giới hạn {max_prompt_words} từ.")

        if files and len(files) > max_files:
            raise HTTPException(status_code=400, detail=f"Chỉ cho phép tải lên tối đa {max_files} tệp cùng lúc.")

        context_data = []
        user_display_parts = []
        media_metadata_list = []
        crawled_url_text = ""

        if raw_prompt_text:
            context_data.append({"type": "text", "text": raw_prompt_text})
            user_display_parts.append(raw_prompt_text)

        try:
            parsed_pasted_images = json.loads(pasted_images) if pasted_images else []
        except json.JSONDecodeError:
            parsed_pasted_images = []
        if not isinstance(parsed_pasted_images, list):
            parsed_pasted_images = []

        for idx, image_data in enumerate(parsed_pasted_images):
            if not isinstance(image_data, str) or not image_data.strip():
                continue
            encoded_data = image_data.split(",", 1)[1] if image_data.startswith("data:") and "," in image_data else image_data
            try:
                image_bytes = base64.b64decode(encoded_data, validate=True)
                from PIL import Image, ImageOps

                with Image.open(io.BytesIO(image_bytes)) as pasted_image:
                    normalized_image = ImageOps.exif_transpose(pasted_image).convert("RGBA")
                    png_buffer = io.BytesIO()
                    normalized_image.save(png_buffer, format="PNG", optimize=True)
                    image_bytes = png_buffer.getvalue()
                unique_filename = (
                    f"{int(datetime.datetime.now().timestamp())}_clipboard_"
                    f"{random.randint(100000, 999999)}_{idx}.png"
                )
                saved_filepath = os.path.join(UPLOAD_DIR, unique_filename)
                with open(saved_filepath, "wb") as file_out:
                    file_out.write(image_bytes)

                processed_parts, extracted_text = await anyio.to_thread.run_sync(
                    process_uploaded_file,
                    unique_filename,
                    image_bytes,
                    "image/png"
                )
                context_data.extend(processed_parts)
                media_metadata_list.append({
                    "type": "image",
                    "file_url": f"/uploads/{unique_filename}",
                    "filename": unique_filename,
                    "extracted_text": extracted_text[:1500] if extracted_text else ""
                })
            except Exception as exc:
                print(f"[CHAT CLIPBOARD IMAGE] Không thể lưu ảnh dán: {exc}")

        try:
            parsed_urls = json.loads(urls) if urls else []
        except Exception:
            parsed_urls = []

        prompt_urls = [
            match.rstrip(".,;:!?)]}")
            for match in re.findall(r"https?://[^\s<>\"']+", raw_prompt_text, flags=re.IGNORECASE)
        ]
        clean_parsed_urls = core.deduplicate_urls(
            [*(parsed_urls if isinstance(parsed_urls, list) else []), *prompt_urls]
        )
        for u in clean_parsed_urls:
            canon = core.clean_canonical_url(u)
            if u not in raw_prompt_text:
                context_data.append({
                    "type": "text",
                    "text": f"URL người dùng cung cấp để kiểm tra: {u}",
                })
            if canon not in raw_prompt_text.lower():
                user_display_parts.append(u)

        try:
            parsed_reused_media = json.loads(reused_media) if reused_media else []
        except Exception:
            parsed_reused_media = []

        if parsed_reused_media:
            for m in parsed_reused_media:
                file_url = m.get("file_url", "")
                filename = os.path.basename(m.get("filename", ""))
                media_type = m.get("type", "document")
                extracted_txt = m.get("extracted_text", "")

                rel_path = file_url.lstrip("/")
                if not os.path.exists(rel_path):
                    alt_path = os.path.join(UPLOAD_DIR, filename)
                    if os.path.exists(alt_path):
                        rel_path = alt_path

                if os.path.exists(rel_path):
                    with open(rel_path, "rb") as f_in:
                        file_bytes = f_in.read()

                    ext = filename.split('.')[-1].lower() if '.' in filename else ""
                    c_type = ""
                    if media_type == "image":
                        c_type = f"image/{ext if ext else 'png'}"
                    elif media_type == "video":
                        c_type = f"video/{ext if ext else 'mp4'}"
                    elif media_type == "audio":
                        c_type = f"audio/{ext if ext else 'mp3'}"

                    processed_parts, new_extracted_txt = await anyio.to_thread.run_sync(
                        process_uploaded_file, filename, file_bytes, c_type
                    )
                    context_data.extend(processed_parts)

                    if media_type == "audio" and new_extracted_txt:
                        new_extracted_txt = truncate_words(new_extracted_txt, max_audio_words)

                    media_metadata_list.append({
                        "type": media_type,
                        "file_url": file_url,
                        "filename": filename,
                        "extracted_text": new_extracted_txt[:1500] if new_extracted_txt else extracted_txt[:1500]
                    })

        if files:
            for file in files:
                if not file.filename:
                    continue
                file_bytes = await file.read()
                timestamp_prefix = int(datetime.datetime.now().timestamp())
                original_filename = os.path.basename(file.filename.replace("\\", "/"))
                safe_filename = re.sub(
                    r'[<>:"/\\|?*\x00-\x1f]',
                    "_",
                    original_filename
                ).strip(" .") or "tep_tai_len"
                unique_filename = f"{timestamp_prefix}_{safe_filename}"
                saved_filepath = os.path.join(UPLOAD_DIR, unique_filename)

                with open(saved_filepath, "wb") as f_out:
                    f_out.write(file_bytes)

                ext = safe_filename.split('.')[-1].lower() if '.' in safe_filename else ""
                c_type = file.content_type or ""
                media_type = "document"
                if c_type.startswith("image/") or ext in ["jpg", "jpeg", "png", "webp", "gif", "bmp"]:
                    media_type = "image"
                elif c_type.startswith("video/") or audio_transcriber.is_video_extension(ext):
                    media_type = "video"
                elif c_type.startswith("audio/") or audio_transcriber.is_audio_extension(ext):
                    media_type = "audio"

                processed_parts, extracted_txt = await anyio.to_thread.run_sync(
                    process_uploaded_file, safe_filename, file_bytes, c_type
                )
                context_data.extend(processed_parts)

                if media_type == "audio" and extracted_txt:
                    extracted_txt = truncate_words(extracted_txt, max_audio_words)

                media_metadata_list.append({
                    "type": media_type,
                    "file_url": f"/uploads/{unique_filename}",
                    "filename": original_filename,
                    "extracted_text": extracted_txt[:1500] if extracted_txt else ""
                })

        final_report_id = report_id.strip() if report_id and report_id.strip() else f"fact_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}"

        if not context_data:
            raise HTTPException(status_code=400, detail="Không có dữ liệu đầu vào để phân tích.")

        clean_user_display = core.deduplicate_text_urls("\n".join(user_display_parts).strip()) or (
            media_metadata_list[0]["filename"] if media_metadata_list else "Kiểm duyệt dữ liệu"
        )

        # [VẤN ĐỀ 2] Xác định đây có phải là regenerate không (report_id đã tồn tại)
        is_regenerate = bool(report_id and report_id.strip())

        core.create_initial_fact_check(
            db=db,
            report_id=final_report_id,
            user_id=user_id,
            username=username,
            user_query=clean_user_display,
            raw_prompt=raw_prompt_text,
            urls=clean_parsed_urls,
            media_meta=media_metadata_list,
            scraped_content=crawled_url_text,
            is_regenerate=is_regenerate
        )

        await task_manager.register_task(final_report_id, user_id, clean_user_display)

        async def chat_stream_and_persist():
            nonlocal slot_acquired
            response_started_at = time.perf_counter()
            first_token_at = None
            full_text_buffer = []
            source_collector = []
            search_queries_collector = []
            pending_sources_block = ""
            final_status_set = False
            ai_generator = None
            score_stream_normalizer = core.ReportScoreStreamNormalizer()
            source_json_splitter = core.SourceJsonStreamSplitter()

            async def forward_stream_chunk(text):
                nonlocal first_token_at
                if first_token_at is None and text:
                    first_token_at = time.perf_counter()
                full_text_buffer.append(text)
                await task_manager.append_chunk(final_report_id, text)
                yield text

            async def handle_generated_chunk(chunk):
                nonlocal pending_sources_block
                report_chunk, source_chunk = source_json_splitter.feed(chunk)
                if source_chunk:
                    pending_sources_block += source_chunk
                if report_chunk:
                    for ready_chunk in score_stream_normalizer.feed(report_chunk):
                        async for output_chunk in forward_stream_chunk(ready_chunk):
                            yield output_chunk

            try:
                await task_manager.start_task(final_report_id)
                async def cancel_check():
                    task_state = task_manager.get_task_status(final_report_id)
                    if task_state and task_state.get("status") in (
                        config.TASK_STATUS_STOPPED,
                        config.TASK_STATUS_CANCELLED,
                    ):
                        return True
                    return await request.is_disconnected()

                ai_generator = core.ai_engine(
                    contents=context_data,
                    user_display_query=clean_user_display,
                    media_meta=media_metadata_list,
                    report_id=final_report_id,
                    raw_prompt=raw_prompt_text,
                    urls=clean_parsed_urls,
                    user_settings=user_cfg,
                    user_id=user_id,
                    username=username,
                    sources_collector=source_collector,
                    max_results=configured_max_results,
                    request_received_at=request_received_at,
                    cancel_check=cancel_check,
                    search_queries_collector=search_queries_collector,
                )

                async for chunk in ai_generator:
                    task_state = task_manager.get_task_status(final_report_id)
                    if task_state and task_state.get("status") in (
                        config.TASK_STATUS_STOPPED,
                        config.TASK_STATUS_CANCELLED,
                    ):
                        break
                    async for output_chunk in handle_generated_chunk(chunk):
                        yield output_chunk

                final_report_chunk = source_json_splitter.flush()
                if final_report_chunk:
                    for ready_chunk in score_stream_normalizer.feed(final_report_chunk):
                        async for output_chunk in forward_stream_chunk(ready_chunk):
                            yield output_chunk
                for ready_chunk in score_stream_normalizer.flush():
                    async for output_chunk in forward_stream_chunk(ready_chunk):
                        yield output_chunk

                # Kiểm tra trạng thái cuối
                final_task_state = task_manager.get_task_status(final_report_id)
                final_status = final_task_state.get("status") if final_task_state else config.TASK_STATUS_COMPLETED

                complete_response = "".join(full_text_buffer)

                if final_status == config.TASK_STATUS_STOPPED:
                    closed_response = core.close_thinking_block(complete_response)
                    thinking_end = closed_response[len(complete_response):]
                    if thinking_end:
                        full_text_buffer.append(thinking_end)
                        await task_manager.append_chunk(final_report_id, thinking_end)
                        yield thinking_end
                        complete_response = closed_response
                    # [VẤN ĐỀ 4] Đã dừng bởi người dùng
                    await task_manager.stop_task(final_report_id, partial_text=complete_response)
                    with database.SessionLocal() as bg_session:
                        core.mark_status_stopped(bg_session, final_report_id, partial_text=complete_response)
                    yield f"\n\n{config.STOPPED_BY_USER_MSG}"
                    final_status_set = True
                elif final_status == config.TASK_STATUS_CANCELLED:
                    closed_response = core.close_thinking_block(complete_response)
                    thinking_end = closed_response[len(complete_response):]
                    if thinking_end:
                        full_text_buffer.append(thinking_end)
                        await task_manager.append_chunk(final_report_id, thinking_end)
                        complete_response += thinking_end
                    # [VẤN ĐỀ 4] Bị hủy do mất kết nối
                    with database.SessionLocal() as bg_session:
                        core.mark_status_cancelled(bg_session, final_report_id, partial_text=complete_response)
                    final_status_set = True
                else:
                    if not complete_response.strip():
                        raise RuntimeError("AI đã kết thúc xử lý nhưng không tạo ra nội dung phản hồi.")

                    completed_at = time.perf_counter()
                    first_token_seconds = (
                        first_token_at - response_started_at
                        if first_token_at is not None
                        else completed_at - response_started_at
                    )
                    completion_seconds = completed_at - response_started_at
                    timing_footer = (
                        "\n\n---\n"
                        f"**⏱️ TTFT:** {first_token_seconds:.2f} giây · "
                        f"**Thời gian hoàn tất:** {completion_seconds:.2f} giây\n"
                    )
                    full_text_buffer.append(timing_footer)
                    await task_manager.append_chunk(final_report_id, timing_footer)
                    yield timing_footer
                    complete_response += timing_footer

                    if pending_sources_block:
                        full_text_buffer.append(pending_sources_block)
                        await task_manager.append_chunk(final_report_id, pending_sources_block)
                        yield pending_sources_block
                        complete_response += pending_sources_block
                    else:
                        pending_sources_block = core._serialize_sources_json(
                            source_collector,
                            configured_max_results
                        )
                        full_text_buffer.append(pending_sources_block)
                        await task_manager.append_chunk(final_report_id, pending_sources_block)
                        yield pending_sources_block
                        complete_response += pending_sources_block

                    # Hoàn tất thành công
                    await task_manager.complete_task(final_report_id, complete_response)

                    with database.SessionLocal() as bg_session:
                        core.update_fact_check_final(
                            db=bg_session,
                            report_id=final_report_id,
                            status=config.TASK_STATUS_COMPLETED,
                            response_text=complete_response,
                            sources=source_collector,
                            search_queries=search_queries_collector
                        )
                    final_status_set = True

            except asyncio.CancelledError:
                # [VẤN ĐỀ 4] Client ngắt kết nối
                print(f"[CHAT STREAM] Client ngắt kết nối cho report {final_report_id}")
                final_report_chunk = source_json_splitter.flush()
                if final_report_chunk:
                    for ready_chunk in score_stream_normalizer.feed(final_report_chunk):
                        full_text_buffer.append(ready_chunk)
                        await task_manager.append_chunk(final_report_id, ready_chunk)
                for ready_chunk in score_stream_normalizer.flush():
                    full_text_buffer.append(ready_chunk)
                    await task_manager.append_chunk(final_report_id, ready_chunk)
                partial = "".join(full_text_buffer)
                closed_partial = core.close_thinking_block(partial)
                closure = closed_partial[len(partial):]
                if closure:
                    partial = closed_partial
                    full_text_buffer.append(closure)
                    await task_manager.append_chunk(
                        final_report_id, closure
                    )
                task_state = task_manager.get_task_status(final_report_id)
                if task_state and task_state.get("status") == config.TASK_STATUS_STOPPED:
                    with database.SessionLocal() as bg_session:
                        core.mark_status_stopped(bg_session, final_report_id, partial_text=partial)
                else:
                    await task_manager.cancel_task(final_report_id)
                    with database.SessionLocal() as bg_session:
                        core.mark_status_cancelled(bg_session, final_report_id, partial_text=partial)
                final_status_set = True
                raise

            except Exception as ex:
                friendly_err = core.format_friendly_ai_error(ex)
                final_report_chunk = source_json_splitter.flush()
                if final_report_chunk:
                    for ready_chunk in score_stream_normalizer.feed(final_report_chunk):
                        full_text_buffer.append(ready_chunk)
                        await task_manager.append_chunk(final_report_id, ready_chunk)
                for ready_chunk in score_stream_normalizer.flush():
                    full_text_buffer.append(ready_chunk)
                    await task_manager.append_chunk(final_report_id, ready_chunk)
                partial = "".join(full_text_buffer)
                closure_chunk = ""
                closed_partial = core.close_thinking_block(partial)
                closure_chunk = closed_partial[len(partial):]
                if closure_chunk:
                    full_text_buffer.append(closure_chunk)
                    await task_manager.append_chunk(final_report_id, closure_chunk)
                await task_manager.fail_task(final_report_id, friendly_err)
                final_status_set = True
                error_chunk = f"\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:**\n> {friendly_err}\n"
                source_chunk = core._serialize_sources_json([], configured_max_results)
                full_text_buffer.extend((error_chunk, source_chunk))
                await task_manager.append_chunk(final_report_id, error_chunk + source_chunk)
                with database.SessionLocal() as bg_session:
                    core.update_fact_check_final(
                        db=bg_session,
                        report_id=final_report_id,
                        status=config.TASK_STATUS_ERROR,
                        response_text="".join(full_text_buffer),
                        sources=[],
                        search_queries=search_queries_collector,
                        error_message=friendly_err
                    )
                yield closure_chunk + error_chunk + source_chunk

            finally:
                # [VẤN ĐỀ 4] LUÔN đảm bảo task được đánh dấu kết thúc nếu chưa
                if not final_status_set:
                    task_state = task_manager.get_task_status(final_report_id)
                    partial = "".join(full_text_buffer)
                    with database.SessionLocal() as bg_session:
                        if task_state and task_state.get("status") == config.TASK_STATUS_STOPPED:
                            core.mark_status_stopped(bg_session, final_report_id, partial_text=partial)
                        else:
                            await task_manager.cancel_task(final_report_id)
                            core.mark_status_cancelled(bg_session, final_report_id, partial_text=partial)
                try:
                    if ai_generator is not None:
                        await ai_generator.aclose()
                finally:
                    if slot_acquired:
                        _release_ai_slot_safely()
                        slot_acquired = False

        stream_response = StreamingResponse(
            chat_stream_and_persist(),
            media_type="text/plain; charset=utf-8",
            headers={
                "X-Report-Id": final_report_id,
                "X-Task-Id": final_report_id,
                "X-Task-Status": "PROCESSING",
                "Access-Control-Expose-Headers": "X-Report-Id, X-Task-Id",
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no"
            }
        )
        slot_transferred_to_stream = True
        return stream_response

    except HTTPException:
        raise
    except Exception as e:
        return JSONResponse(status_code=500, content={"status": "error", "message": str(e)})
    finally:
        if slot_acquired and not slot_transferred_to_stream:
            _release_ai_slot_safely()

# ==============================================================================
# 18. STATIC FILES & HEALTH PING
# ==============================================================================

@app.get("/api/ping")
@app.get("/healthz")
@app.get("/health")
def api_ping():
    return {
        "status": "alive",
        "timestamp": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "service": "FactAI Shield Cloud Service v4.0",
        "acoustic_forensics": audio_transcriber.get_module_status(),
        "strict_image_mime_whitelist": list(config.STRICT_IMAGE_MIME_WHITELIST),
        "ai_lifecycle_states": list(config.TASK_TERMINAL_STATES),
        "ai_cooldown_seconds": config.AI_CALL_COOLDOWN_SECONDS,
        "render_url": os.getenv("RENDER_EXTERNAL_URL", "https://factaishield-api.onrender.com")
    }

def _extract_about_section(markdown: str, section_number: int) -> tuple[str, list[tuple[str, str]]]:
    section = re.search(
        rf"^##[^\r\n]*\b{section_number}\.\s*(.*?)\s*\r?\n(.*?)(?=^##\s|\Z)",
        markdown,
        re.MULTILINE | re.DOTALL
    )
    if not section:
        return "", []

    subsections = []
    for subsection in re.finditer(
        r"^###\s*(.+?)\s*\r?\n(.*?)(?=^###\s|^##\s|\Z)",
        section.group(2),
        re.MULTILINE | re.DOTALL
    ):
        body = " ".join(
            line.strip()
            for line in subsection.group(2).splitlines()
            if line.strip() and line.strip() != "---"
        )
        subsections.append((subsection.group(1).strip(), body))
    return section.group(1).strip(), subsections

@app.get("/")
def serve_frontend(request: Request, db: Session = Depends(database.get_db)):
    index_path = os.path.join(APP_DIR, "index.html")
    if os.path.exists(index_path):
        session_token = request.cookies.get("session_token")
        if session_token:
            admin_session = db.execute(
                select(models.UserSession.is_admin).where(
                    models.UserSession.token == session_token
                )
            ).scalar_one_or_none()
            if admin_session:
                auth.exit_admin_session(db, session_token)

        with open(index_path, "r", encoding="utf-8") as index_file:
            content = index_file.read()

        about_path = os.path.join(APP_DIR, "about.md")
        if os.path.exists(about_path):
            with open(about_path, "r", encoding="utf-8") as about_file:
                about_markdown = about_file.read()
        else:
            about_markdown = ""

        about_fields = {
            match.group(1): match.group(2).strip()
            for match in re.finditer(
                r"^###\s*(BENTO_FEATURE_[1-3]_(?:TITLE|SUMMARY|DETAILS)):\s*(.*)$",
                about_markdown,
                re.MULTILINE
            )
        }
        feature_heading, _ = _extract_about_section(about_markdown, 1)
        pipeline_heading, pipeline_steps = _extract_about_section(about_markdown, 2)
        applications_heading, applications = _extract_about_section(about_markdown, 3)
        about_fields["ABOUT_FEATURES_TITLE"] = feature_heading
        about_fields["ABOUT_PIPELINE_TITLE"] = pipeline_heading
        about_fields["ABOUT_APPLICATIONS_TITLE"] = applications_heading
        for index, (title, body) in enumerate(pipeline_steps, start=1):
            step_title = re.sub(r"^Bước\s+\d+:\s*", "", title)
            about_fields[f"ABOUT_STEP_{index}_TITLE"] = step_title
            about_fields[f"ABOUT_STEP_{index}_BODY"] = body
        for index, (title, body) in enumerate(applications, start=1):
            about_fields[f"ABOUT_APP_{index}_TITLE"] = title
            about_fields[f"ABOUT_APP_{index}_BODY"] = body
        content = re.sub(
            r"\{\{([A-Z0-9_]+)\}\}",
            lambda match: html.escape(about_fields.get(match.group(1), "")),
            content
        )
        return Response(
            content=content,
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store"}
        )
    return {"status": "FactAI Shield Backend is running on Synchronous SQLAlchemy ORM"}

@app.get("/factai_benchmark_report.png")
def get_benchmark_report_image():
    results_path = os.path.join(BENCHMARK_OUTPUT_DIR, "factai_benchmark_results.json")
    if not os.path.isfile(results_path):
        return Response(status_code=404)
    with open(results_path, "r", encoding="utf-8") as results_file:
        payload = json.load(results_file)
    charts = payload.get("charts") if isinstance(payload, dict) else None
    if not isinstance(charts, dict) or not charts.get("confusion_matrix"):
        return Response(status_code=404)
    image_path = os.path.join(BENCHMARK_OUTPUT_DIR, "factai_benchmark_report.png")
    if os.path.isfile(image_path):
        return FileResponse(image_path, media_type="image/png")
    return Response(status_code=404)

@app.get("/api/benchmark-metrics")
def get_benchmark_metrics():
    results_path = os.path.join(BENCHMARK_OUTPUT_DIR, "factai_benchmark_results.json")
    if not os.path.isfile(results_path):
        return JSONResponse(status_code=404, content={"message": "Chưa có kết quả benchmark."})
    with open(results_path, "r", encoding="utf-8") as results_file:
        payload = json.load(results_file)
    if not isinstance(payload, dict) or not isinstance(payload.get("metrics"), dict):
        return JSONResponse(status_code=500, content={"message": "Tệp kết quả benchmark không có metrics hợp lệ."})
    metrics = payload["metrics"]
    charts = payload.get("charts")
    return JSONResponse(
        content={
            "generated_at": payload.get("generated_at"),
            "evaluated": metrics.get("evaluated", 0),
            "total_cases": metrics.get("total_cases", 0),
            "macro_f1_score": metrics.get("macro_f1_score"),
            "balanced_accuracy": metrics.get("balanced_accuracy"),
            "mae_score": metrics.get("mae_score"),
            "quadratic_weighted_kappa": metrics.get("quadratic_weighted_kappa"),
            "average_response_time_seconds": metrics.get("average_response_time_seconds"),
            "has_confusion_matrix": isinstance(charts, dict) and bool(charts.get("confusion_matrix"))
        },
        headers={"Cache-Control": "no-store"}
    )

@app.get("/architecture-overview.png")
def get_architecture_overview_image():
    image_path = os.path.join(APP_DIR, "architecture-overview.png")
    if not os.path.isfile(image_path):
        image_path = os.path.join(STATIC_DIR, "images", "architecture-overview.png")
    if os.path.isfile(image_path):
        return FileResponse(image_path, media_type="image/png")
    return Response(status_code=404)

@app.get("/stats_config.json")
def get_stats():
    fallback = {
        "stats": [
            {"icon": "fa-solid fa-database", "value": "60+", "label": "Mẫu Kiểm Thử Dữ Liệu", "color": "var(--accent-cyan)", "bg": "rgba(6, 182, 212, 0.12)"},
            {"icon": "fa-solid fa-bullseye", "value": "89.4%", "label": "Độ Chính Xác Hệ Thống", "color": "var(--accent-indigo)", "bg": "rgba(99, 102, 241, 0.12)"},
            {"icon": "fa-solid fa-gauge-high", "value": "< 2 phút", "label": "Thời Gian Phản Hồi TB", "color": "var(--accent-emerald)", "bg": "rgba(16, 185, 129, 0.12)"}
        ]
    }
    if os.path.exists("stats_config.json"):
        with open("stats_config.json", "r", encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = fallback
    return Response(content=json.dumps(data, ensure_ascii=False), media_type="application/json; charset=utf-8", headers={"Cache-Control": "no-cache"})

@app.get("/about.md")
def get_about():
    about_path = os.path.join(APP_DIR, "about.md")
    if os.path.exists(about_path):
        with open(about_path, "r", encoding="utf-8") as f:
            content = f.read()
    else:
        content = "# 🛡️ FACTAI SHIELD\n\nHệ thống hỗ trợ kiểm duyệt thông tin và dữ liệu đa phương tiện."
    return Response(content=content, media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-store"})

@app.get("/instruction.md")
def get_instruction():
    if os.path.exists("instruction.md"):
        with open("instruction.md", "r", encoding="utf-8") as f:
            content = f.read()
    else:
        content = "# 📘 HƯỚNG DẪN SỬ DỤNG - FACTAI SHIELD\n\nQuy trình kiểm duyệt 3 bước."
    return Response(content=content, media_type="text/markdown; charset=utf-8", headers={"Cache-Control": "no-cache"})

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)