import io
import logging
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
import uuid
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from functools import partial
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
AVATAR_DIR = os.path.join(UPLOAD_DIR, "avatars")
os.makedirs(AVATAR_DIR, exist_ok=True)
MAX_AVATAR_SIZE_BYTES = 3 * 1024 * 1024
APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, "static")
BENCHMARK_OUTPUT_DIR = os.path.abspath(os.path.join(APP_DIR, "..", "Benchmark"))
logger = logging.getLogger(__name__)


def _openai_text_content(text: str) -> dict:
    return {"type": "text", "text": text}


def _openai_image_content(data: bytes, mime_type: str) -> dict:
    encoded = base64.b64encode(data).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime_type};base64,{encoded}"}
    }


# ==============================================================================
# 0. ĐIỀU TIẾT GOOGLE API (SINGLE-FLIGHT + COOLDOWN) - CHỐNG RATE LIMIT
#    [VẤN ĐỀ 4] LUÔN ĐẢM BẢO GIẢI PHÓNG SEMAPHORE QUA try/finally
# ==============================================================================

_ai_concurrency_semaphore = asyncio.BoundedSemaphore(1)
_last_ai_call_time: float = 0.0
_ai_cooldown_lock = asyncio.Lock()
_trial_queue_tickets: List[object] = []
_trial_queue_lock = asyncio.Lock()


async def _reserve_trial_queue_ticket() -> Optional[object]:
    async with _trial_queue_lock:
        if len(_trial_queue_tickets) >= config.TRIAL_QUEUE_MAX_SIZE:
            return None
        ticket = object()
        _trial_queue_tickets.append(ticket)
        return ticket


async def _trial_queue_position(ticket: object) -> Optional[int]:
    async with _trial_queue_lock:
        try:
            return _trial_queue_tickets.index(ticket) + 1
        except ValueError:
            return None


async def _remove_trial_queue_ticket(ticket: Optional[object]) -> None:
    if ticket is None:
        return
    async with _trial_queue_lock:
        try:
            _trial_queue_tickets.remove(ticket)
        except ValueError:
            pass


async def _acquire_trial_ai_slot(ticket: object, request: Request) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + config.TRIAL_QUEUE_TIMEOUT_SECONDS
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0 or await request.is_disconnected():
            return False
        position = await _trial_queue_position(ticket)
        if position is None:
            return False
        if position == 1:
            try:
                acquired = await asyncio.wait_for(
                    _acquire_ai_slot_with_retry(
                        request.is_disconnected,
                        wait_if_busy=True,
                    ),
                    timeout=remaining,
                )
            except asyncio.TimeoutError:
                return False
            if acquired:
                try:
                    await _remove_trial_queue_ticket(ticket)
                except BaseException:
                    _release_ai_slot_safely()
                    raise
            return acquired
        await asyncio.sleep(min(0.5, remaining))


async def _apply_trial_shared_key_cooldown() -> None:
    global _last_ai_call_time

    cooldown = max(
        config.AI_CALL_COOLDOWN_SECONDS,
        config.TRIAL_SHARED_KEY_COOLDOWN_SECONDS,
    )
    async with _ai_cooldown_lock:
        elapsed = time.time() - _last_ai_call_time
        wait_time = max(0.0, cooldown - elapsed)
        if wait_time > 0:
            await asyncio.sleep(wait_time)
        _last_ai_call_time = time.time()


def _is_retryable_ai_error(err: Exception) -> bool:
    err_str = str(err).lower()
    retryable_markers = [
        "429", "resource_exhausted", "quota", "rate limit", "too many requests",
        "500", "502", "503", "504", "internal server error", "unavailable",
        "deadline exceeded", "timeout"
    ]
    return any(marker in err_str for marker in retryable_markers)


async def _acquire_ai_slot_with_retry(cancelled_check=None, wait_if_busy: bool = True) -> bool:
    """
    Chỉ có 1 slot Semaphore; callers may reject immediately instead of queueing.
    Sau khi acquire được slot, áp dụng Cooldown tối thiểu để tránh burst-rate limit.
    """
    global _last_ai_call_time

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

        cooldown = getattr(config, "AI_CALL_COOLDOWN_SECONDS", 2.5)
        async with _ai_cooldown_lock:
            now = time.time()
            elapsed = now - _last_ai_call_time
            wait_time = max(0.0, cooldown - elapsed)
            while wait_time > 0:
                if await is_cancelled():
                    _release_ai_slot_safely()
                    acquired = False
                    return False
                interval = min(1.0, wait_time)
                await asyncio.sleep(interval)
                wait_time -= interval
            if await is_cancelled():
                _release_ai_slot_safely()
                acquired = False
                return False
            _last_ai_call_time = time.time()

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

def _is_admin_session_token(token: str, request: Optional[Request] = None) -> bool:
    if not token:
        return False
    try:
        with database.SessionLocal() as _sess:
            user = auth.get_user_from_session(_sess, token)
        if request is not None:
            request.state.session_auth_checked = True
            request.state.session_auth_token = token
            request.state.session_auth_user = user
            request.state.session_auth_error = None
        return bool(user and user.get("is_admin"))
    except HTTPException as error:
        if request is not None and error.status_code == status.HTTP_403_FORBIDDEN:
            request.state.session_auth_checked = True
            request.state.session_auth_token = token
            request.state.session_auth_user = None
            request.state.session_auth_error = error.detail
        return False
    except Exception:
        return False


def _first_forwarded_value(value: str) -> str:
    return value.split(",", 1)[0].strip()


def _normalized_host(host_value: str, scheme: str) -> Optional[Tuple[str, Optional[int]]]:
    try:
        parsed = urlsplit(f"//{host_value}")
        if (
            not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.path
            or parsed.query
            or parsed.fragment
        ):
            return None
        hostname = parsed.hostname.rstrip(".").casefold()
        port = parsed.port
    except ValueError:
        return None

    default_port = 443 if scheme == "https" else 80
    return hostname, None if port == default_port else port


def _request_uses_https(request: Request) -> bool:
    forwarded_scheme = _first_forwarded_value(
        request.headers.get("x-forwarded-proto", "")
    ).casefold()
    return request.url.scheme.casefold() == "https" or forwarded_scheme == "https"


def _is_same_origin_browser_request(request: Request) -> bool:
    forwarded_host = _first_forwarded_value(
        request.headers.get("x-forwarded-host", "")
    )
    request_host = forwarded_host or request.headers.get("host", "").strip()
    forwarded_scheme = _first_forwarded_value(
        request.headers.get("x-forwarded-proto", "")
    ).casefold()
    request_scheme = (
        forwarded_scheme
        if forwarded_scheme in {"http", "https"}
        else request.url.scheme.casefold()
    )
    if request_scheme not in {"http", "https"} or not request_host:
        return False

    expected_host = _normalized_host(request_host, request_scheme)
    if expected_host is None:
        return False
    source_values = [
        value for value in (
            request.headers.get("origin"),
            request.headers.get("referer")
        ) if value
    ]
    if not source_values:
        return False

    for source in source_values:
        try:
            parsed = urlsplit(source)
        except ValueError:
            return False
        source_scheme = parsed.scheme.casefold()
        source_host = _normalized_host(parsed.netloc, source_scheme)
        if (
            source_scheme != request_scheme
            or source_scheme not in {"http", "https"}
            or source_host is None
            or source_host != expected_host
        ):
            return False
    return True

class SecurityAndRateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        method = request.method.upper()

        state_changing_methods = {"POST", "PUT", "PATCH", "DELETE"}
        same_origin_protected_paths = (
            path in {
                "/api/chat",
                "/api/files/inspect",
                "/api/followup",
                "/api/history",
                "/api/notifications",
            }
            or path.startswith("/api/history/")
            or path.startswith("/api/notifications/")
        )
        if (
            method in state_changing_methods
            and same_origin_protected_paths
            and not _is_same_origin_browser_request(request)
        ):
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

        exempt_paths = ["/api/ping", "/healthz", "/health", "/favicon.ico", "/robots.txt", "/sitemap.xml"]
        is_static = (
            path.startswith("/uploads/")
            or path.startswith("/static/")
            or path in ["/", "/about.md", "/instruction.md", "/team.json", "/stats_config.json", "/factai_benchmark_report.png", "/architecture-overview.png"]
        )

        is_read_get = (
            method == "GET" and (
                path.startswith("/api/forum")
                or path.startswith("/api/history")
                or path.startswith("/api/tasks/")
                or path.startswith("/api/verify/")
                or path in ["/api/auth/me", "/api/config", "/api/ping", "/api/notifications", "/api/benchmark-metrics"]
            )
        )

        needs_rate_limit = (
            not is_static
            and path not in exempt_paths
            and not is_read_get
        )
        session_token = request.cookies.get("session_token")
        if not session_token:
            auth_header = request.headers.get("Authorization", "")
            if auth_header.startswith("Bearer "):
                session_token = auth_header[7:].strip()

        is_admin_bypass = False
        if session_token and needs_rate_limit:
            is_admin_bypass = await anyio.to_thread.run_sync(
                _is_admin_session_token, session_token, request
            )

        if not is_admin_bypass and needs_rate_limit:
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
            response.headers["Cache-Control"] = (
                "public, max-age=3600, must-revalidate"
                if response.status_code < 400
                else "no-store"
            )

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
_pending_report_persists: Dict[str, asyncio.Task] = {}


async def await_pending_report_persist(report_id: str) -> None:
    pending = _pending_report_persists.get(report_id)
    if pending is not None:
        await asyncio.shield(pending)


async def await_pending_report_persists_for_user(user_id: str) -> None:
    pending_tasks = []
    for report_id, pending in list(_pending_report_persists.items()):
        task = task_manager.get_task_status(report_id)
        if task and task.get("user_id") == user_id:
            pending_tasks.append(asyncio.shield(pending))
    if pending_tasks:
        await asyncio.gather(*pending_tasks)


def _schedule_report_persist(
    report_id: str,
    status_value: str,
    response_text: str,
    sources: Optional[list] = None,
    error_message: str = "",
) -> None:
    async def persist():
        try:
            await _persist_chat_status_async(
                report_id,
                status_value,
                response_text,
                sources=sources,
                error_message=error_message,
            )
        except Exception:
            logger.exception(
                "[CHAT STREAM] Background persistence failed for report %s",
                report_id,
            )
            raise

    pending = asyncio.create_task(persist(), name=f"persist-report-{report_id}")
    _pending_report_persists[report_id] = pending

    def clear_finished_persist(task: asyncio.Task) -> None:
        if not task.cancelled():
            task.exception()
        if _pending_report_persists.get(report_id) is task:
            _pending_report_persists.pop(report_id, None)

    pending.add_done_callback(clear_finished_persist)


async def _iterate_with_keepalive(async_iterable, interval_seconds: float = 15.0):
    iterator = async_iterable.__aiter__()
    pending = asyncio.create_task(anext(iterator))
    try:
        while True:
            done, _ = await asyncio.wait({pending}, timeout=interval_seconds)
            if not done:
                yield None
                continue
            try:
                chunk = pending.result()
            except StopAsyncIteration:
                return
            yield chunk
            pending = asyncio.create_task(anext(iterator))
    finally:
        if not pending.done():
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)

# ==============================================================================
# 4. KEEP-ALIVE LOOP
# ==============================================================================

async def render_keep_alive_loop():
    disable_setting = os.getenv("DISABLE_KEEP_ALIVE", "").strip().casefold()
    if disable_setting in {"1", "true", "yes", "on"}:
        print("[KEEP-ALIVE] Đã tắt theo DISABLE_KEEP_ALIVE.")
        return
    if disable_setting not in {"0", "false", "no", "off"} and (
        os.getenv("RAILWAY_ENVIRONMENT", "").strip()
        or os.getenv("RAILWAY_PROJECT_ID", "").strip()
    ):
        print("[KEEP-ALIVE] Đã tắt tự động trên Railway.")
        return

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
        if (
            getattr(request.state, "session_auth_checked", False)
            and getattr(request.state, "session_auth_token", None) == token
        ):
            user = getattr(request.state, "session_auth_user", None)
            auth_error = getattr(request.state, "session_auth_error", None)
            if auth_error:
                raise HTTPException(status_code=403, detail=auth_error)
            if user and user.get("is_banned"):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tài khoản của bạn đã bị khóa quyền truy cập do vi phạm tiêu chuẩn cộng đồng."
                )
            return user
        user = auth.get_user_from_session(db, token)
        if user and user.get("is_banned"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tài khoản của bạn đã bị khóa quyền truy cập do vi phạm tiêu chuẩn cộng đồng."
            )
        return user
    return None


def _run_with_database(operation, *args, **kwargs):
    with database.SessionLocal() as db:
        return operation(db, *args, **kwargs)


def _load_current_user_for_request(request: Request) -> Optional[dict]:
    with database.SessionLocal() as db:
        return get_current_user_dependency(request, db)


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
def api_register(
    req: schemas.RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(database.get_db)
):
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
            secure=_request_uses_https(request),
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
            secure=_request_uses_https(request),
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


def _remove_managed_avatar(avatar_url: str) -> None:
    filename = os.path.basename(str(avatar_url or ""))
    if not re.fullmatch(r"avatar_[a-f0-9]{32}\.(?:jpg|png|webp|gif|bmp)", filename):
        return
    avatar_path = os.path.realpath(os.path.join(AVATAR_DIR, filename))
    if os.path.dirname(avatar_path) != os.path.realpath(AVATAR_DIR):
        return
    try:
        if os.path.isfile(avatar_path):
            os.unlink(avatar_path)
    except OSError as error:
        logger.warning("Could not remove replaced user avatar %s: %s", filename, error)


@app.post("/api/auth/avatar", response_model=schemas.AvatarResponse)
async def upload_user_avatar(
    file: UploadFile = File(...),
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db),
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để cập nhật ảnh đại diện.")

    mime = (file.content_type or "").lower().strip()
    if mime == "image/jpg":
        mime = "image/jpeg"
    extensions = {
        "image/jpeg": ("jpg", "JPEG"),
        "image/png": ("png", "PNG"),
        "image/webp": ("webp", "WEBP"),
        "image/gif": ("gif", "GIF"),
        "image/bmp": ("bmp", "BMP"),
    }
    if mime not in extensions:
        raise HTTPException(status_code=415, detail="Chỉ chấp nhận ảnh JPEG, PNG, WEBP, GIF hoặc BMP.")

    image_bytes = await file.read(MAX_AVATAR_SIZE_BYTES + 1)
    if not image_bytes:
        raise HTTPException(status_code=400, detail="Tệp ảnh tải lên đang trống.")
    if len(image_bytes) > MAX_AVATAR_SIZE_BYTES:
        raise HTTPException(status_code=413, detail="Ảnh đại diện không được vượt quá 3 MB.")

    try:
        from PIL import Image

        with Image.open(io.BytesIO(image_bytes)) as image:
            image_width, image_height = image.size
            image.verify()
            detected_format = image.format
    except Exception as error:
        raise HTTPException(status_code=400, detail="Tệp tải lên không phải ảnh hợp lệ.") from error
    if image_width > 4096 or image_height > 4096:
        raise HTTPException(
            status_code=413,
            detail="Kích thước ảnh đại diện không được vượt quá 4096 × 4096 px.",
        )
    if detected_format != extensions[mime][1]:
        raise HTTPException(status_code=415, detail="Định dạng ảnh không khớp với MIME được khai báo.")

    account = auth.get_user_by_id(db, user["id"])
    if not account:
        raise HTTPException(status_code=401, detail="Tài khoản không còn tồn tại.")

    extension = extensions[mime][0]
    filename = f"avatar_{uuid.uuid4().hex}.{extension}"
    avatar_path = os.path.join(AVATAR_DIR, filename)
    avatar_url = f"/uploads/avatars/{filename}"
    previous_avatar_url = account.avatar_url or ""
    try:
        with open(avatar_path, "xb") as avatar_file:
            avatar_file.write(image_bytes)
        account.avatar_url = avatar_url
        db.commit()
    except Exception as error:
        db.rollback()
        try:
            if os.path.isfile(avatar_path):
                os.unlink(avatar_path)
        except OSError:
            logger.exception("Could not remove uncommitted avatar upload %s", filename)
        raise HTTPException(status_code=500, detail="Không thể lưu ảnh đại diện.") from error

    auth.invalidate_user_auth_cache(user["id"])
    _remove_managed_avatar(previous_avatar_url)
    return {"status": "success", "avatar_url": avatar_url}


@app.delete("/api/auth/avatar", response_model=schemas.AvatarResponse)
def delete_user_avatar(
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db),
):
    if not user:
        raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để đặt lại ảnh đại diện.")
    account = auth.get_user_by_id(db, user["id"])
    if not account:
        raise HTTPException(status_code=401, detail="Tài khoản không còn tồn tại.")
    previous_avatar_url = account.avatar_url or ""
    account.avatar_url = ""
    try:
        db.commit()
    except Exception as error:
        db.rollback()
        raise HTTPException(status_code=500, detail="Không thể đặt lại ảnh đại diện.") from error
    auth.invalidate_user_auth_cache(user["id"])
    _remove_managed_avatar(previous_avatar_url)
    return {"status": "success", "avatar_url": ""}


@app.get("/api/notifications")
def get_notifications(
    keyword: str = "",
    start_date: str = "",
    end_date: str = "",
    is_read: Optional[bool] = None,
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
        end_date=end_date,
        is_read=is_read,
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
        anyio.from_thread.run(await_pending_report_persist, clean_id)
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

def _history_json_response(
    content: Any,
    status_code: int = 200,
    headers: Optional[dict] = None,
) -> JSONResponse:
    response_headers = {"Cache-Control": "no-store"}
    if headers:
        response_headers.update(headers)
    return JSONResponse(
        content=content,
        status_code=status_code,
        media_type="application/json; charset=utf-8",
        headers=response_headers,
    )


def _overlay_in_memory_task_state(report: dict) -> dict:
    task = task_manager.get_task_status(str(report.get("id") or ""))
    if not task or task.get("status") not in config.TASK_TERMINAL_STATES:
        return report

    status_value = task["status"]
    text = task.get("progress_text") or ""
    report["status"] = status_value
    if status_value == config.TASK_STATUS_COMPLETED:
        report["full_report"] = text
        report["ai_analysis"] = text
        body = re.sub(r"(?s)---SOURCES_JSON---\s*.*$", "", text).strip()
        report["report_summary"] = body[:250] + "..." if len(body) > 250 else body
        if "thuộc dạng thông tin cá nhân hoặc trạng thái cảm xúc chủ quan" in text:
            report["group"] = "B"
            report["is_shareable"] = False
        elif "không chứa tuyên bố thực tế cần thẩm định" in text or "thiếu ngữ cảnh" in text:
            report["group"] = "A_C"
            report["is_shareable"] = False
    elif status_value == config.TASK_STATUS_ERROR:
        report["report_summary"] = task.get("error") or report.get("report_summary", "")
        report["full_report"] = text
        report["ai_analysis"] = text
    elif status_value in {config.TASK_STATUS_STOPPED, config.TASK_STATUS_CANCELLED}:
        report["full_report"] = text
        report["ai_analysis"] = text
    return report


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
        anyio.from_thread.run(
            await_pending_report_persists_for_user,
            user["id"],
        )
        history_items = database.run_with_transient_retry(
            lambda: core.get_user_history(
                db,
                user["id"],
                limit=limit,
                offset=offset,
            ),
            rollback=db.rollback,
        )
        return _history_json_response([
            _overlay_in_memory_task_state(item)
            for item in history_items
        ])
    except HTTPException as exc:
        return _history_json_response(
            {"detail": exc.detail}, exc.status_code, exc.headers
        )
    except Exception as e:
        return _history_json_response(
            {"status": "error", "message": str(e)}, status_code=500
        )

@app.get("/api/history/search")
def search_history(
    keyword: str = "",
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để tìm kiếm trong lịch sử.")
        anyio.from_thread.run(
            await_pending_report_persists_for_user,
            user["id"],
        )
        history_items = database.run_with_transient_retry(
            lambda: core.search_user_history(db, user["id"], keyword),
            rollback=db.rollback,
        )
        return _history_json_response([
            _overlay_in_memory_task_state(item)
            for item in history_items
        ])
    except HTTPException as exc:
        return _history_json_response(
            {"detail": exc.detail}, exc.status_code, exc.headers
        )
    except Exception as e:
        return _history_json_response(
            {"status": "error", "message": str(e)}, status_code=500
        )

@app.get("/api/history/{report_id}")
def get_history_detail(
    report_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        anyio.from_thread.run(await_pending_report_persist, report_id)
        rep = database.run_with_transient_retry(
            lambda: core.get_report_by_id(db, report_id),
            rollback=db.rollback,
        )
        if not rep:
            raise HTTPException(status_code=404, detail="Bản ghi lịch sử kiểm duyệt không tồn tại.")
        rep = _overlay_in_memory_task_state(rep)
        if rep.get("user_id") != (user or {}).get("id") and not rep.get("is_public"):
            if not user:
                raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để xem báo cáo riêng tư.")
            raise HTTPException(status_code=404, detail="Bản ghi lịch sử kiểm duyệt không tồn tại.")
        return _history_json_response(rep)
    except HTTPException as exc:
        return _history_json_response(
            {"detail": exc.detail}, exc.status_code, exc.headers
        )
    except Exception as e:
        return _history_json_response(
            {"status": "error", "message": str(e)}, status_code=500
        )

@app.delete("/api/history/{report_id}")
def delete_single_report(
    report_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db)
):
    try:
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để thao tác.")
        anyio.from_thread.run(await_pending_report_persist, report_id)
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
        anyio.from_thread.run(await_pending_report_persists_for_user, user["id"])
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

        anyio.from_thread.run(await_pending_report_persist, report_id)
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


@app.delete("/api/forum/comments/{comment_id}")
def delete_forum_comment_endpoint(
    comment_id: str,
    user: Optional[dict] = Depends(get_current_user_dependency),
    db: Session = Depends(database.get_db),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Vui lòng đăng nhập để xóa bình luận.",
        )

    comment = db.get(models.ForumComment, comment_id)
    if not comment:
        raise HTTPException(status_code=404, detail="Bình luận không tồn tại.")
    if (
        str(comment.user_id or "") != str(user.get("id") or "")
        and not user.get("is_admin")
    ):
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền xóa bình luận này.",
        )

    result = core.delete_forum_comment(db, comment_id, comment=comment)
    if result is None:
        raise HTTPException(status_code=404, detail="Bình luận không tồn tại.")
    return result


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
):
    slot_acquired = False
    slot_transferred_to_stream = False
    try:
        user = await anyio.to_thread.run_sync(
            _load_current_user_for_request, request
        )
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để sử dụng tính năng này.")

        valid_keys, key_err, user_cfg = await anyio.to_thread.run_sync(
            partial(
                _run_with_database,
                auth.validate_user_api_keys,
                user["id"],
            )
        )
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
            sources_appendix = []
            try:
                if user_cfg.get("uses_shared_trial"):
                    await _apply_trial_shared_key_cooldown()
                async for chunk in core.followup_ai_engine(
                    report_id=req.report_id,
                    question=req.question,
                    report_context=req.report_context,
                    user_settings=user_cfg
                ):
                    if sources_appendix:
                        sources_appendix.append(chunk)
                        continue
                    if isinstance(chunk, str) and chunk.startswith(
                        "\n\n---SOURCES_JSON---\n"
                    ):
                        sources_appendix.append(chunk)
                        continue
                    if first_token_at is None and chunk:
                        first_token_at = time.perf_counter()
                    yield chunk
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
                if sources_appendix:
                    yield "".join(sources_appendix)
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
        with zipfile.ZipFile(io.BytesIO(content)) as z:
            for filename in z.namelist():
                if filename.startswith('word/') and filename.endswith('.xml'):
                    try:
                        xml_data = z.read(filename)
                        tree = ET.fromstring(xml_data)
                        texts = [node.text for node in tree.iter() if node.tag.endswith('}t') and node.text]
                        if texts:
                            text_chunks.append("".join(texts))
                    except Exception:
                        continue

            mime_map = {
                "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "png": "image/png", "webp": "image/webp",
                "gif": "image/gif", "bmp": "image/bmp"
            }
            for filename in z.namelist():
                if filename.startswith('word/media/'):
                    ext = filename.split('.')[-1].lower()
                    if ext in mime_map:
                        img_bytes = z.read(filename)
                        images.append(_openai_image_content(img_bytes, mime_map[ext]))
    except Exception:
        pass

    full_text = "\n".join(text_chunks).strip()
    return full_text, images


def extract_video_keyframes_with_timestamps(
    video_bytes: bytes,
    num_frames: int = 8,
    max_size: int = 720,
    quality: int = 85
) -> List[Dict[str, Any]]:
    """
    Trích xuất keyframe phân bố đều trên toàn timeline kèm timestamp chính xác.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        print("[VIDEO KEYFRAME] OpenCV chưa cài. Bỏ qua trích xuất.")
        return []

    tmp_path = None
    cap = None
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
            return []

        min_frames = config.VIDEO_KEYFRAME_MIN_COUNT
        max_frames = config.VIDEO_KEYFRAME_MAX_COUNT
        configured_limit = max(min_frames, min(max_frames, int(num_frames)))
        duration_sec = (total_frames - 1) / float(fps)
        duration_based_count = max(
            min_frames,
            min(max_frames, int(np.ceil(duration_sec / 2.0)) + 1)
        )
        target_count = min(
            total_frames,
            max(min_frames, min(configured_limit, duration_based_count))
        )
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

        print(
            f"[VIDEO KEYFRAME] Đã trích xuất {len(results)} keyframes "
            f"phân bố trên {duration_sec:.1f}s video."
        )
        return results

    except Exception as e:
        print(f"[VIDEO KEYFRAME ERROR]: {e}")
        return []
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception as ex:
                print(f"[VIDEO KEYFRAME RELEASE WARN]: {ex}")
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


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
    pdf_mime_types = {
        "application/pdf",
        "application/x-pdf",
        "application/octet-stream",
    }
    is_pdf_upload = (
        ext == "pdf"
        or content_type.strip().lower() in pdf_mime_types
    )

    # IMAGE - Gemma hỗ trợ native vision - STRICT WHITELIST
    if not is_pdf_upload and (
        content_type.startswith("image/")
        or ext in ["jpg", "jpeg", "png", "webp", "gif", "bmp"]
    ):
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
    if not is_pdf_upload and (
        content_type.startswith("video/")
        or audio_transcriber.is_video_extension(ext)
    ):
        parts: List[Any] = []

        keyframes = extract_video_keyframes_with_timestamps(
            content,
            num_frames=config.VIDEO_KEYFRAME_COUNT,
            max_size=config.VIDEO_KEYFRAME_MAX_SIZE,
            quality=config.VIDEO_KEYFRAME_QUALITY
        )

        total_duration_sec = 0.0
        if keyframes:
            total_duration_sec = keyframes[-1]["timestamp_sec"]

        video_audio_error = ""
        try:
            video_audio_wav = audio_transcriber.extract_audio_from_video_ffmpeg(
                content, video_ext=ext
            )
        except Exception as ex:
            video_audio_wav = None
            video_audio_error = f"Lỗi giải mã audio: {ex}"
            print(f"[VIDEO AUDIO PROCESS ERROR]: {video_audio_error}")
        transcript_video = ""
        timestamped_segments: List[Dict[str, Any]] = []
        profile_text = ""
        audio_analysis_error = ""

        if video_audio_wav:
            try:
                transcript_video, timestamped_segments, profile_text, _metrics = \
                    audio_transcriber.process_audio_input_with_timestamps(
                        audio_bytes=video_audio_wav,
                        filename=f"{safe_name}.wav",
                        language=config.AUDIO_TRANSCRIPTION_LANGUAGE
                    )
            except Exception as ex:
                audio_analysis_error = f"Không phân tích được track audio: {ex}"
                print(f"[VIDEO AUDIO PROCESS ERROR]: {ex}")

        extracted_text = transcript_video or ""
        if video_audio_wav:
            video_audio_status = "Đã giải mã được track audio."
            video_audio_status += (
                " Đã nhận diện lời thoại."
                if transcript_video.strip()
                else " Có track audio nhưng không nhận diện được lời thoại rõ ràng."
            )
            video_audio_status += (
                " Đã tạo hồ sơ âm học."
                if profile_text.strip()
                else f" Hồ sơ âm học không khả dụng{': ' + audio_analysis_error if audio_analysis_error else '.'}"
            )
        else:
            video_audio_status = (
                video_audio_error
                if video_audio_error
                else "Video không có track audio."
            )

        header_text = (
            f"=== 🎥 DỮ LIỆU VIDEO ĐÃ ĐƯỢC PHÂN TÁCH ĐA PHƯƠNG THỨC: {safe_name} ===\n"
            f"- Tổng thời lượng ước tính: {total_duration_sec:.1f} giây\n"
            f"- Số keyframe trích xuất: {len(keyframes)}\n"
            f"- Keyframe được lấy mẫu đều từ đầu đến cuối video; đây không phải phân tích mọi frame.\n"
            f"- Trạng thái audio: {video_audio_status}\n"
            f"\n"
            f"⚠️ **HƯỚNG DẪN PHÂN TÍCH ĐỐI SOÁT CHÉO (CROSS-MODAL FORENSICS):**\n"
            f"- Bạn đang XEM các khung hình ảnh (keyframes) bên dưới, mỗi khung có timestamp cụ thể.\n"
            f"- Bạn cũng đọc BẢN GỠ BĂNG LỜI THOẠI có mốc thời gian tương ứng.\n"
            f"- BẮT BUỘC đối chiếu: Khẩu hình miệng tại mỗi keyframe có khớp với âm tiết được nói tại giây đó không?\n"
            f"- Kiểm tra biểu cảm cơ mặt có biến đổi theo ngữ điệu giọng nói không?\n"
            f"- Kiểm tra viền cằm, chân tóc, ánh sáng có flickering giữa các keyframe không?\n"
            f"=== KẾT THÚC HEADER VIDEO ===\n"
        )
        parts.append(_openai_text_content(header_text))

        for idx, kf in enumerate(keyframes, start=1):
            parts.append(_openai_text_content(
                f"\n📸 **[ẢNH KEYFRAME #{idx} - Mốc thời gian: {kf['timestamp_str']}s]** "
                f"(frame_index={kf['frame_index']}):"
            ))
            try:
                parts.append(_openai_image_content(kf["bytes"], "image/jpeg"))
            except Exception as ex:
                print(f"[VIDEO KEYFRAME STRICT GUARD WARN]: Bỏ qua keyframe #{idx} do lỗi mã hóa - {ex}")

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
                "(Có track audio nhưng không nhận diện được lời thoại rõ ràng; có thể là nhạc nền, tiếng ồn, tín hiệu nhỏ hoặc ngôn ngữ chưa nhận diện được.)\n"
                "=== HẾT ===\n"
            ))

        if profile_text:
            parts.append(_openai_text_content(f"\n{profile_text}\n"))
        elif video_audio_wav:
            parts.append(_openai_text_content(
                "\n=== HỒ SƠ ÂM HỌC ===\n"
                f"{video_audio_status}\n"
                "=== HẾT HỒ SƠ ÂM HỌC ===\n"
            ))

        parts.append(_openai_text_content("\n=== 🏁 KẾT THÚC DỮ LIỆU VIDEO ĐA PHƯƠNG THỨC ===\n"))

        return parts, extracted_text

    # AUDIO - CHUYỂN 100% SANG TEXT + ACOUSTIC PROFILE
    if not is_pdf_upload and (
        content_type.startswith("audio/")
        or audio_transcriber.is_audio_extension(ext)
    ):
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

    # PDF text is preferred; scan pages are sent as bounded JPEG vision inputs.
    if is_pdf_upload:
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(content))
            if reader.is_encrypted:
                try:
                    decrypted = reader.decrypt("")
                except Exception:
                    decrypted = 0
                if not decrypted:
                    password_notice = (
                        f"[PDF '{safe_name}' được bảo vệ bằng mật khẩu. "
                        "Hãy tải lên bản PDF đã mở khóa để hệ thống có thể đọc nội dung.]"
                    )
                    return [_openai_text_content(password_notice)], password_notice

            page_texts = []
            page_image_parts = []
            image_limit = 4
            minimum_text_chars = 80
            for page_number, page in enumerate(reader.pages, start=1):
                try:
                    page_text = (page.extract_text() or "").strip()
                except Exception as exc:
                    logger.warning(
                        "Không trích xuất được text PDF %s trang %s: %s",
                        safe_name,
                        page_number,
                        exc,
                    )
                    page_text = ""
                if page_text:
                    page_texts.append(f"[Trang {page_number}]\n{page_text}")

            pdf_text = "\n\n".join(page_texts).strip()
            if len(pdf_text) < minimum_text_chars:
                from PIL import Image, ImageOps

                for page_number, page in enumerate(reader.pages, start=1):
                    if len(page_image_parts) >= image_limit:
                        break
                    try:
                        embedded_images = page.images
                    except Exception as exc:
                        logger.warning(
                            "Không đọc được ảnh nhúng trong PDF %s trang %s: %s",
                            safe_name,
                            page_number,
                            exc,
                        )
                        continue
                    for embedded_image in embedded_images:
                        if len(page_image_parts) >= image_limit:
                            break
                        try:
                            with Image.open(io.BytesIO(embedded_image.data)) as source_image:
                                image = ImageOps.exif_transpose(source_image)
                                image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
                                if image.mode != "RGB":
                                    if "A" in image.getbands():
                                        background = Image.new("RGB", image.size, "white")
                                        background.paste(image, mask=image.getchannel("A"))
                                        image = background
                                    else:
                                        image = image.convert("RGB")
                                image_buffer = io.BytesIO()
                                image.save(image_buffer, format="JPEG", quality=82, optimize=True)
                            jpeg_bytes = image_buffer.getvalue()
                            if _is_allowed_image_mime("image/jpeg"):
                                page_image_parts.append((
                                    page_number,
                                    _openai_image_content(jpeg_bytes, "image/jpeg"),
                                ))
                        except Exception as exc:
                            logger.warning(
                                "Bỏ qua ảnh PDF không hợp lệ trong %s trang %s: %s",
                                safe_name,
                                page_number,
                                exc,
                            )

            parts = [
                _openai_text_content(
                    f"--- NỘI DUNG TỆP PDF ({safe_name}) ---\n"
                    f"{pdf_text or '[Không có lớp văn bản PDF đọc được.]'}\n"
                    "--- KẾT THÚC TỆP PDF ---"
                )
            ]
            if page_image_parts:
                parts.append(_openai_text_content(
                    "[PDF scan/image-based: các ảnh trang bên dưới được trích từ PDF. "
                    "Gemma Vision hãy đọc trực tiếp chữ, bảng và nội dung nhìn thấy; "
                    "đối chiếu với phần văn bản trích xuất nếu có.]"
                ))
                for page_number, image_part in page_image_parts:
                    parts.append(_openai_text_content(
                        f"[Ảnh trang PDF {page_number} — đọc nội dung trực tiếp từ ảnh]"
                    ))
                    parts.append(image_part)
            elif len(pdf_text) < minimum_text_chars:
                parts.append(_openai_text_content(
                    "[Giới hạn PDF scan: không trích xuất được đủ văn bản và cũng không "
                    "tìm thấy ảnh nhúng có thể đọc trong PDF; nội dung này cần OCR hoặc "
                    "bản PDF khác để phân tích đầy đủ.]"
                ))

            extracted_text = pdf_text or (
                f"[Tệp PDF {safe_name}; "
                f"{len(page_image_parts)} ảnh trang đã trích xuất để phân tích thị giác.]"
                if page_image_parts
                else f"[Tệp PDF {safe_name}; không trích xuất được text hoặc ảnh trang.]"
            )
            return parts, extracted_text
        except Exception as ex:
            logger.exception("Lỗi xử lý PDF %s", safe_name)
            error_text = (
                f"[Không thể đọc PDF '{safe_name}'. Tệp có thể bị hỏng hoặc không đúng "
                f"định dạng PDF: {ex}]"
            )
            return [_openai_text_content(error_text)], error_text
        except Exception as ex:
            print(f"[PDF PROCESS ERROR]: {ex}")
            return [_openai_text_content(f"[Không thể trích xuất văn bản PDF '{safe_name}': {ex}]")], "[Tệp tài liệu PDF]"

    # WORD (DOCX/DOC)
    if ext in ["docx", "doc"]:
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
        try:
            import openpyxl
            wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
            sheets_text = []
            for sheet in wb.sheetnames:
                ws = wb[sheet]
                sheets_text.append(f"[Trang tính: {sheet}]")
                for row in ws.iter_rows(values_only=True):
                    row_vals = [str(cell).strip() for cell in row if cell is not None and str(cell).strip()]
                    if row_vals:
                        sheets_text.append(" | ".join(row_vals))
            full_sheet_txt = "\n".join(sheets_text)
            return [_openai_text_content(
                f"--- NỘI DUNG TỆP EXCEL ({safe_name}) ---\n{full_sheet_txt}\n--- KẾT THÚC TỆP ---"
            )], full_sheet_txt
        except Exception:
            pass

    # TEXT/CSV/PLAIN
    try:
        decoded_txt = content.decode("utf-8")
        return [_openai_text_content(
            f"--- NỘI DUNG TỆP ({safe_name}) ---\n{decoded_txt}\n--- KẾT THÚC TỆP ---"
        )], decoded_txt
    except Exception:
        decoded_latin = content.decode("latin-1", errors="ignore")
        return [_openai_text_content(
            f"--- NỘI DUNG TỆP ({safe_name}) ---\n{decoded_latin}\n--- KẾT THÚC TỆP ---"
        )], decoded_latin


def truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    if len(words) > max_words:
        return " ".join(words[:max_words]) + f"\n\n[HỆ THỐNG]: Đã cắt bớt nội dung vượt quá giới hạn {max_words} từ."
    return text


def _countable_file_text(filename: str, parts: list, extracted_text: str) -> str:
    if os.path.splitext(filename)[1].lower() != ".pdf":
        return str(extracted_text or "")
    for part in parts:
        if not isinstance(part, dict) or part.get("type") != "text":
            continue
        match = re.search(
            r"--- NỘI DUNG TỆP PDF \([^\r\n]*\) ---\s*(.*?)\s*"
            r"--- KẾT THÚC TỆP PDF ---",
            str(part.get("text") or ""),
            re.DOTALL,
        )
        if match:
            body = match.group(1).strip()
            return "" if body == "[Không có lớp văn bản PDF đọc được.]" else body
    return ""


def _limit_uploaded_document(
    parts: list,
    extracted_text: str,
    filename: str,
    max_file_words: int,
) -> tuple:
    source_text = str(extracted_text or "")
    words = source_text.split()
    max_chars = max_file_words * config.MAX_FILE_CHARS_PER_WORD
    if len(words) <= max_file_words and len(source_text) <= max_chars:
        return parts, source_text

    limited_text = " ".join(words[:max_file_words])
    if len(limited_text) > max_chars:
        limited_text = limited_text[:max_chars].rsplit(" ", 1)[0].rstrip()
    notice = (
        f"\n\n[HỆ THỐNG]: Đã giới hạn nội dung tệp {filename} ở tối đa "
        f"{max_file_words:,} từ hoặc {max_chars:,} ký tự; bản trích xuất ban đầu "
        f"có {len(words):,} từ và {len(source_text):,} ký tự."
    )
    for part in parts:
        if (
            isinstance(part, dict)
            and part.get("type") == "text"
            and source_text
            and source_text in str(part.get("text") or "")
        ):
            part["text"] = str(part["text"]).replace(
                source_text, limited_text + notice, 1
            )
    return parts, limited_text + notice


@app.post("/api/files/inspect")
async def inspect_uploaded_file(
    file: UploadFile = File(...),
    user: Optional[dict] = Depends(get_current_user_dependency),
):
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Vui lòng đăng nhập để kiểm tra nội dung tệp.",
        )

    filename = os.path.basename((file.filename or "").replace("\\", "/"))
    extension = os.path.splitext(filename)[1].lower()
    if extension not in {".pdf", ".doc", ".docx", ".xls", ".xlsx", ".txt", ".csv"}:
        raise HTTPException(
            status_code=415,
            detail="Chỉ hỗ trợ kiểm tra PDF, Word, Excel, TXT và CSV.",
        )

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Tệp tải lên đang rỗng.")
    parts, extracted_text = await anyio.to_thread.run_sync(
        process_uploaded_file,
        filename,
        contents,
        file.content_type or "",
    )
    text = _countable_file_text(filename, parts, extracted_text)
    return {
        "filename": filename,
        "char_count": len(text),
        "word_count": len(text.split()),
        "has_text": bool(text.strip()),
        "is_scanned_pdf": extension == ".pdf" and len(text.strip()) < 80,
    }


def _persist_chat_status(
    report_id: str,
    status_value: str,
    response_text: str,
    sources: Optional[list] = None,
    error_message: str = "",
) -> None:
    try:
        def persist_once():
            with database.SessionLocal() as bg_session:
                if status_value == config.TASK_STATUS_STOPPED:
                    core.mark_status_stopped(
                        bg_session, report_id, partial_text=response_text
                    )
                elif status_value == config.TASK_STATUS_CANCELLED:
                    core.mark_status_cancelled(
                        bg_session, report_id, partial_text=response_text
                    )
                else:
                    core.update_fact_check_final(
                        db=bg_session,
                        report_id=report_id,
                        status=status_value,
                        response_text=response_text,
                        sources=sources or [],
                        search_queries=[],
                        error_message=error_message,
                    )

        database.run_with_transient_retry(persist_once)
    except Exception:
        logger.exception(
            "[CHAT STREAM] Failed to persist report %s with status %s",
            report_id,
            status_value,
        )
        raise


async def _persist_chat_status_async(*args, **kwargs) -> None:
    await anyio.to_thread.run_sync(
        partial(_persist_chat_status, *args, **kwargs)
    )


# ==============================================================================
# 17. CHAT ENDPOINT (MAIN AI FACT-CHECK)
#     [VẤN ĐỀ 4] SEMAPHORE LUÔN ĐƯỢC RELEASE + ĐỒNG BỘ TRẠNG THÁI STOPPED/ERROR
# ==============================================================================

@app.post("/api/chat")
async def chat_endpoint(
    request: Request,
    prompt: str = Form(""),
    urls: str = Form("[]"),
    url_titles: str = Form("[]"),
    report_id: str = Form(""),
    reused_media: str = Form("[]"),
    use_uploaded_context: str = Form("false"),
    context_text: str = Form(""),
    context_urls: str = Form("[]"),
    reused_context_media: str = Form("[]"),
    benchmark_api_key: str = Form(""),
    files: List[UploadFile] = File(None),
    context_files: List[UploadFile] = File(None),
):
    slot_acquired = False
    slot_transferred_to_stream = False
    trial_use_consumed = False
    trial_pipeline_started = False
    trial_queue_ticket: Optional[object] = None
    user_id: Optional[str] = None

    async def refund_trial_use_if_pending() -> None:
        nonlocal trial_use_consumed
        if trial_use_consumed and not trial_pipeline_started:
            if user_id is None:
                raise RuntimeError("Cannot refund a trial use without an authenticated user.")
            await anyio.to_thread.run_sync(
                partial(
                    _run_with_database,
                    auth.refund_user_trial_use,
                    user_id,
                )
            )
            trial_use_consumed = False

    try:
        user = await anyio.to_thread.run_sync(
            _load_current_user_for_request, request
        )
        if not user:
            raise HTTPException(status_code=401, detail="Vui lòng đăng nhập để bắt đầu phiên kiểm duyệt thông tin.")

        user_id = user["id"]
        username = user.get("fullname") or user.get("username")

        valid_keys, key_err, user_cfg = await anyio.to_thread.run_sync(
            partial(
                _run_with_database,
                auth.validate_user_api_keys,
                user_id,
            )
        )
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
        if user_cfg.get("uses_shared_trial"):
            trial_use_consumed, _remaining_uses = await anyio.to_thread.run_sync(
                partial(
                    _run_with_database,
                    auth.consume_user_trial_use,
                    user_id,
                )
            )
            if not trial_use_consumed:
                message = auth.get_trial_limit_message()
                return JSONResponse(
                    status_code=400,
                    content={
                        "status": "error",
                        "code": "API_KEYS_REQUIRED",
                        "message": message,
                        "detail": message,
                    },
                )
            trial_queue_ticket = await _reserve_trial_queue_ticket()
            if trial_queue_ticket is None:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        "Hệ thống dùng thử đang có nhiều người xếp hàng, vui lòng thử lại "
                        "sau ít phút hoặc nhập API Key cá nhân để chạy ngay."
                    ),
                )
        if benchmark_api_key.strip():
            if request.client is None or request.client.host not in {"127.0.0.1", "::1"}:
                raise HTTPException(
                    status_code=403,
                    detail="Chỉ cho phép API key benchmark tạm thời từ kết nối loopback."
                )
            user_cfg = {**user_cfg, "api_key": benchmark_api_key.strip()}

        if not trial_use_consumed:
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
        max_url_words = user_cfg.get("max_url_words", 3500)
        max_audio_words = user_cfg.get("max_audio_words", 3500)
        max_file_words = int(
            user_cfg.get("max_file_words", config.DEFAULT_MAX_FILE_WORDS)
        )
        use_uploaded_context = (
            isinstance(use_uploaded_context, str)
            and use_uploaded_context.strip().lower() in {"true", "1", "yes", "on"}
        )
        context_text = context_text if isinstance(context_text, str) else ""
        files = files if isinstance(files, list) else []
        context_files = context_files if isinstance(context_files, list) else []

        def parse_form_list(
            raw_value: str,
            field_name: str,
            item_type: Optional[type] = None,
        ) -> list:
            if not isinstance(raw_value, str):
                return []
            try:
                value = json.loads(raw_value) if raw_value else []
            except json.JSONDecodeError as exc:
                raise HTTPException(
                    status_code=400,
                    detail=f"Trường {field_name} không chứa danh sách JSON hợp lệ.",
                ) from exc
            if not isinstance(value, list):
                raise HTTPException(
                    status_code=400,
                    detail=f"Trường {field_name} phải là một danh sách.",
                )
            if item_type and any(not isinstance(item, item_type) for item in value):
                raise HTTPException(
                    status_code=400,
                    detail=f"Các phần tử trong {field_name} không hợp lệ.",
                )
            return value

        parsed_reused_media = parse_form_list(
            reused_media, "reused_media", dict
        )
        parsed_context_media = parse_form_list(
            reused_context_media, "reused_context_media", dict
        )
        parsed_context_urls = parse_form_list(
            context_urls, "context_urls", str
        )
        parsed_urls = parse_form_list(urls, "urls", str)
        parsed_url_titles = parse_form_list(url_titles, "url_titles")
        context_text = str(context_text or "").strip()
        has_separate_context = bool(
            context_text
            or parsed_context_urls
            or context_files
            or parsed_context_media
        )
        legacy_uploaded_context = bool(
            use_uploaded_context
            and not has_separate_context
            and (files or parsed_reused_media)
        )
        use_uploaded_context = bool(has_separate_context or legacy_uploaded_context)
        if use_uploaded_context and not has_separate_context and not legacy_uploaded_context:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Hãy nhập văn bản, URL hoặc đính kèm ít nhất một tệp ngữ cảnh "
                    "trước khi gửi."
                ),
            )

        raw_prompt_text = core.clean_existing_sources_block(prompt.strip())
        raw_prompt_text = core.deduplicate_text_urls(raw_prompt_text)

        prompt_word_count = len(raw_prompt_text.split())
        if prompt_word_count > max_prompt_words:
            raise HTTPException(status_code=400, detail=f"Nội dung prompt vượt quá giới hạn {max_prompt_words} từ.")

        if not legacy_uploaded_context and files and len(files) > max_files:
            raise HTTPException(status_code=400, detail=f"Chỉ cho phép tải lên tối đa {max_files} tệp cùng lúc.")
        if context_files and len(context_files) > max_files:
            raise HTTPException(status_code=400, detail=f"Chỉ cho phép tải lên tối đa {max_files} tệp ngữ cảnh cùng lúc.")
        if legacy_uploaded_context and files and len(files) > max_files:
            raise HTTPException(status_code=400, detail=f"Chỉ cho phép tải lên tối đa {max_files} tệp ngữ cảnh cùng lúc.")

        context_data = []
        context_files_content = []
        reference_context_parts = []
        reference_context_text = context_text
        user_display_parts = []
        media_metadata_list = []
        context_media_meta = []
        crawled_url_text = ""

        if raw_prompt_text:
            context_data.append(raw_prompt_text)
            user_display_parts.append(raw_prompt_text)

        prompt_urls = [
            match.rstrip(".,;:!?)]}")
            for match in re.findall(r"https?://[^\s<>\"']+", raw_prompt_text, flags=re.IGNORECASE)
        ]
        clean_parsed_urls = core.deduplicate_urls(
            [*(parsed_urls if isinstance(parsed_urls, list) else []), *prompt_urls]
        )
        for u in clean_parsed_urls:
            canon = core.clean_canonical_url(u)
            if canon not in raw_prompt_text.lower():
                user_display_parts.append(u)

        if clean_parsed_urls and not use_uploaded_context:
            crawled_dict = await anyio.to_thread.run_sync(
                core.scrape_urls_parallel,
                clean_parsed_urls,
                max(3000, max_url_words * 20)
            )
            crawled_results = [f"DỮ LIỆU CÀO TRỰC TIẾP TỪ URL ({u}):\n{txt}" for u, txt in crawled_dict.items()]
            crawled_url_text = "\n\n".join(crawled_results)
            url_text_limited = truncate_words(crawled_url_text, max_url_words)
            context_data.append(url_text_limited)

        async def append_existing_media(media: dict, role: str) -> None:
            file_url = str(media.get("file_url") or "")
            filename = os.path.basename(str(media.get("filename") or ""))
            media_type = str(media.get("type") or "document")
            extracted_text = str(media.get("extracted_text") or "")
            relative_path = file_url.lstrip("/")
            if not os.path.exists(relative_path):
                alternate_path = os.path.join(UPLOAD_DIR, filename)
                if os.path.exists(alternate_path):
                    relative_path = alternate_path
            if not os.path.exists(relative_path):
                return

            with open(relative_path, "rb") as media_file:
                file_bytes = media_file.read()
            extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
            content_type = ""
            if media_type == "image":
                content_type = f"image/{extension or 'png'}"
            elif media_type == "video":
                content_type = f"video/{extension or 'mp4'}"
            elif media_type == "audio":
                content_type = f"audio/{extension or 'mp3'}"
            processed_parts, new_extracted_text = await anyio.to_thread.run_sync(
                process_uploaded_file, filename, file_bytes, content_type
            )
            if media_type == "document":
                processed_parts, new_extracted_text = _limit_uploaded_document(
                    processed_parts, new_extracted_text, filename, max_file_words
                )
            if media_type == "audio" and new_extracted_text:
                new_extracted_text = truncate_words(new_extracted_text, max_audio_words)

            metadata = {
                **media,
                "type": media_type,
                "file_url": file_url,
                "filename": filename,
                "extracted_text": (
                    new_extracted_text[:1500]
                    if new_extracted_text else extracted_text[:1500]
                ),
                "role": role,
                "use_uploaded_context": role == "context",
            }
            if role == "context":
                reference_context_parts.extend(processed_parts)
                context_files_content.extend(processed_parts)
                context_media_meta.append(metadata)
            else:
                context_data.extend(processed_parts)
                media_metadata_list.append(metadata)

        async def append_uploaded_file(upload: UploadFile, role: str) -> None:
            if not upload.filename:
                return
            file_bytes = await upload.read()
            original_filename = os.path.basename(upload.filename.replace("\\", "/"))
            safe_filename = re.sub(
                r'[<>:"/\\|?*\x00-\x1f]',
                "_",
                original_filename,
            ).strip(" .") or "tep_tai_len"
            unique_filename = (
                f"{int(datetime.datetime.now().timestamp())}_{uuid.uuid4().hex[:8]}_"
                f"{safe_filename}"
            )
            with open(os.path.join(UPLOAD_DIR, unique_filename), "wb") as output_file:
                output_file.write(file_bytes)

            extension = safe_filename.rsplit(".", 1)[-1].lower() if "." in safe_filename else ""
            content_type = upload.content_type or ""
            media_type = "document"
            if content_type.startswith("image/") or extension in {
                "jpg", "jpeg", "png", "webp", "gif", "bmp"
            }:
                media_type = "image"
            elif content_type.startswith("video/") or audio_transcriber.is_video_extension(extension):
                media_type = "video"
            elif content_type.startswith("audio/") or audio_transcriber.is_audio_extension(extension):
                media_type = "audio"

            processed_parts, extracted_text = await anyio.to_thread.run_sync(
                process_uploaded_file, safe_filename, file_bytes, content_type
            )
            if media_type == "document":
                processed_parts, extracted_text = _limit_uploaded_document(
                    processed_parts,
                    extracted_text,
                    original_filename,
                    max_file_words,
                )
            if media_type == "audio" and extracted_text:
                extracted_text = truncate_words(extracted_text, max_audio_words)

            metadata = {
                "type": media_type,
                "file_url": f"/uploads/{unique_filename}",
                "filename": original_filename,
                "extracted_text": extracted_text[:1500] if extracted_text else "",
                "role": role,
                "use_uploaded_context": role == "context",
            }
            if role == "context":
                reference_context_parts.extend(processed_parts)
                context_files_content.extend(processed_parts)
                context_media_meta.append(metadata)
            else:
                context_data.extend(processed_parts)
                media_metadata_list.append(metadata)

        for media in parsed_reused_media:
            role = (
                "context"
                if legacy_uploaded_context
                or media.get("role") == "context"
                or media.get("use_uploaded_context")
                else "prompt"
            )
            await append_existing_media(media, role)
        for media in parsed_context_media:
            await append_existing_media(media, "context")

        for upload in files or []:
            await append_uploaded_file(
                upload,
                "context" if legacy_uploaded_context else "prompt",
            )
        for upload in context_files or []:
            await append_uploaded_file(upload, "context")

        context_text_urls = [
            match.rstrip(".,;:!?)]}")
            for match in re.findall(
                r"https?://[^\s<>\"']+", reference_context_text, flags=re.IGNORECASE
            )
        ]
        clean_context_urls = core.deduplicate_urls([
            *(url for url in parsed_context_urls if isinstance(url, str)),
            *context_text_urls,
        ])
        if reference_context_text:
            context_media_meta.append({
                "type": "context_text",
                "role": "context",
                "filename": "Văn bản ngữ cảnh đối chiếu",
                "extracted_text": reference_context_text[:1500],
                "context_text": reference_context_text,
            })
        if clean_context_urls:
            context_media_meta.append({
                "type": "context_urls",
                "role": "context",
                "context_urls": clean_context_urls,
            })
            context_url_results = await anyio.to_thread.run_sync(
                core.scrape_urls_parallel,
                clean_context_urls,
                max(3000, max_url_words * 20),
            )
            for context_url, scraped_text in context_url_results.items():
                if scraped_text:
                    reference_context_parts.append({
                        "type": "text",
                        "text": (
                            f"=== NỘI DUNG URL NGỮ CẢNH ({context_url}) ===\n"
                            f"{truncate_words(scraped_text, max_url_words)}\n"
                            "=== HẾT NỘI DUNG URL NGỮ CẢNH ==="
                        ),
                    })

        final_report_id = report_id.strip() if report_id and report_id.strip() else f"fact_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}"

        if (
            not context_data
            and not reference_context_parts
            and not reference_context_text
            and not clean_context_urls
            and report_id
        ):
            old_record = await anyio.to_thread.run_sync(
                _run_with_database, core.get_report_by_id, report_id
            )
            if old_record:
                if old_record.get("raw_prompt"):
                    cleaned_old_prompt = core.clean_existing_sources_block(old_record["raw_prompt"])
                    cleaned_old_prompt = core.deduplicate_text_urls(cleaned_old_prompt)
                    context_data.append(cleaned_old_prompt)
                    user_display_parts.append(cleaned_old_prompt)
                if old_record.get("urls"):
                    clean_old_urls = core.deduplicate_urls(old_record["urls"])
                    crawled_dict = await anyio.to_thread.run_sync(core.scrape_urls_parallel, clean_old_urls, 3000)
                    crawled_results = [f"DỮ LIỆU CÀO TRỰC TIẾP TỪ URL ({u}):\n{txt}" for u, txt in crawled_dict.items()]
                    context_data.append("\n\n".join(crawled_results))
                if old_record.get("media"):
                    for om in old_record["media"]:
                        media_role = (
                            "context"
                            if om.get("role") == "context"
                            or om.get("use_uploaded_context")
                            else "prompt"
                        )
                        rel_p = om.get("file_url", "").lstrip("/")
                        if os.path.exists(rel_p):
                            with open(rel_p, "rb") as fl:
                                fb = fl.read()
                            pp, _ = await anyio.to_thread.run_sync(
                                process_uploaded_file, om.get("filename", "file"), fb, ""
                            )
                            target_parts = (
                                reference_context_parts
                                if media_role == "context" else context_data
                            )
                            target_parts.extend(pp)
                            if media_role == "context":
                                context_files_content.extend(pp)
                            target_metadata = (
                                context_media_meta
                                if media_role == "context" else media_metadata_list
                            )
                            target_metadata.append({
                                **om,
                                "role": media_role,
                                "use_uploaded_context": media_role == "context",
                            })

        if (
            not context_data
            and not reference_context_parts
            and not reference_context_text
            and not clean_context_urls
        ):
            raise HTTPException(status_code=400, detail="Không có dữ liệu đầu vào để phân tích.")
        if (
            use_uploaded_context
            and not reference_context_parts
            and not reference_context_text
            and not clean_context_urls
        ):
            raise HTTPException(
                status_code=400,
                detail=(
                    "Không thể đọc nội dung ngữ cảnh đã chọn. Hãy kiểm tra văn bản, "
                    "URL hoặc tải lại tệp."
                ),
            )

        clean_user_display = core.deduplicate_text_urls("\n".join(user_display_parts).strip()) or (
            media_metadata_list[0]["filename"] if media_metadata_list else "Kiểm duyệt dữ liệu"
        )
        all_media_metadata = [*media_metadata_list, *context_media_meta]
        session_title = core.build_fast_session_title(
            raw_prompt_text or clean_user_display,
            clean_parsed_urls,
            media_metadata_list,
            parsed_url_titles,
        )

        # [VẤN ĐỀ 2] Xác định đây có phải là regenerate không (report_id đã tồn tại)
        is_regenerate = bool(report_id and report_id.strip())

        await await_pending_report_persist(final_report_id)
        await anyio.to_thread.run_sync(
            partial(
                _run_with_database,
                core.create_initial_fact_check,
                report_id=final_report_id,
                user_id=user_id,
                username=username,
                user_query=clean_user_display,
                raw_prompt=raw_prompt_text,
                urls=clean_parsed_urls,
                media_meta=all_media_metadata,
                scraped_content=crawled_url_text,
                session_title=session_title,
                url_titles=parsed_url_titles,
                is_regenerate=is_regenerate,
            )
        )

        await task_manager.register_task(final_report_id, user_id, clean_user_display)

        async def chat_stream_and_persist():
            nonlocal slot_acquired, trial_pipeline_started
            response_started_at = time.perf_counter()
            first_token_at = None
            full_text_buffer = []
            source_collector = []
            sources_appendix = []
            source_json_splitter = core.SourceJsonStreamSplitter()
            final_status_set = False
            ai_generator = None

            try:
                await task_manager.start_task(final_report_id)
                if trial_queue_ticket is not None:
                    position = await _trial_queue_position(trial_queue_ticket) or 1
                    yield (
                        "---THINKING_START---\n"
                        f"- Đang xếp hàng chờ lượt xử lý dùng thử (vị trí #{position})... "
                        "Đừng đóng trang.\n"
                    )
                    acquisition_task = asyncio.create_task(
                        _acquire_trial_ai_slot(trial_queue_ticket, request)
                    )
                    try:
                        while not acquisition_task.done():
                            try:
                                await asyncio.wait_for(
                                    asyncio.shield(acquisition_task),
                                    timeout=15.0,
                                )
                            except asyncio.TimeoutError:
                                position = await _trial_queue_position(
                                    trial_queue_ticket
                                )
                                if position is None:
                                    break
                                yield (
                                    f"- Đang xếp hàng chờ lượt xử lý dùng thử "
                                    f"(vị trí #{position})... Đừng đóng trang.\n"
                                )
                        slot_acquired = await acquisition_task
                    except asyncio.CancelledError:
                        if acquisition_task.done():
                            if not acquisition_task.cancelled():
                                slot_acquired = acquisition_task.result()
                        else:
                            acquisition_task.cancel()
                            await asyncio.gather(
                                acquisition_task, return_exceptions=True
                            )
                        raise
                    if not slot_acquired:
                        disconnected = await request.is_disconnected()
                        if disconnected:
                            await task_manager.cancel_task(final_report_id)
                            final_status = config.TASK_STATUS_CANCELLED
                            message = "Yêu cầu dùng thử đã được hủy khi đang chờ."
                        else:
                            await task_manager.stop_task(final_report_id)
                            final_status = config.TASK_STATUS_STOPPED
                            message = (
                                "Đã hết thời gian chờ hàng đợi dùng thử. "
                                "Vui lòng thử lại sau hoặc nhập API Key cá nhân."
                            )
                        await _persist_chat_status_async(
                            final_report_id, final_status, ""
                        )
                        await _remove_trial_queue_ticket(trial_queue_ticket)
                        await refund_trial_use_if_pending()
                        final_status_set = True
                        yield f"\n\n> {message}\n"
                        return
                    yield "---THINKING_END---\n"
                    await _apply_trial_shared_key_cooldown()

                trial_pipeline_started = trial_use_consumed

                def cancellation_requested() -> bool:
                    state = task_manager.get_task_status(final_report_id)
                    return bool(
                        state
                        and state.get("status") in {
                            config.TASK_STATUS_STOPPED,
                            config.TASK_STATUS_CANCELLED,
                        }
                    )

                ai_generator = core.ai_engine(
                    contents=context_data,
                    context_files_content=context_files_content,
                    use_uploaded_context=use_uploaded_context,
                    reference_context_parts=reference_context_parts,
                    reference_context_text=reference_context_text,
                    context_urls=clean_context_urls,
                    context_media_meta=context_media_meta,
                    user_display_query=clean_user_display,
                    media_meta=all_media_metadata,
                    report_id=final_report_id,
                    raw_prompt=raw_prompt_text,
                    urls=clean_parsed_urls,
                    user_settings=user_cfg,
                    user_id=user_id,
                    username=username,
                    sources_collector=source_collector,
                    cancel_check=cancellation_requested,
                )

                thinking_open = False
                async for chunk in _iterate_with_keepalive(ai_generator):
                    if chunk is None:
                        if cancellation_requested():
                            break
                        if thinking_open:
                            yield "\n"
                        continue
                    report_chunk, sources_chunk = source_json_splitter.feed(chunk)
                    if sources_chunk:
                        sources_appendix.append(sources_chunk)
                    if not report_chunk:
                        continue
                    if first_token_at is None and report_chunk:
                        first_token_at = time.perf_counter()
                    # [VẤN ĐỀ 4] Kiểm tra xem task có bị đánh dấu cancel chưa
                    task_state = task_manager.get_task_status(final_report_id)
                    if task_state and task_state.get("status") in (config.TASK_STATUS_STOPPED, config.TASK_STATUS_CANCELLED):
                        # Người dùng đã dừng => Ngừng stream
                        break

                    full_text_buffer.append(report_chunk)
                    if "---THINKING_START---" in report_chunk:
                        thinking_open = True
                    if "---THINKING_END---" in report_chunk:
                        thinking_open = False
                    await task_manager.append_chunk(final_report_id, report_chunk)
                    yield report_chunk

                report_tail = source_json_splitter.flush()
                if report_tail:
                    full_text_buffer.append(report_tail)
                    await task_manager.append_chunk(final_report_id, report_tail)
                    yield report_tail

                # Kiểm tra trạng thái cuối
                final_task_state = task_manager.get_task_status(final_report_id)
                final_status = final_task_state.get("status") if final_task_state else config.TASK_STATUS_COMPLETED

                complete_response = "".join(full_text_buffer)

                if final_status == config.TASK_STATUS_STOPPED:
                    # [VẤN ĐỀ 4] Đã dừng bởi người dùng
                    await task_manager.stop_task(final_report_id, partial_text=complete_response)
                    await _persist_chat_status_async(
                        final_report_id, config.TASK_STATUS_STOPPED, complete_response
                    )
                    yield f"\n\n{config.STOPPED_BY_USER_MSG}"
                    final_status_set = True
                elif final_status == config.TASK_STATUS_CANCELLED:
                    # [VẤN ĐỀ 4] Bị hủy do mất kết nối
                    await _persist_chat_status_async(
                        final_report_id, config.TASK_STATUS_CANCELLED, complete_response
                    )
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
                    sources_text = "".join(sources_appendix)
                    if sources_text:
                        await task_manager.append_chunk(final_report_id, sources_text)
                        yield sources_text
                        complete_response += sources_text

                    # Hoàn tất thành công
                    await task_manager.complete_task(final_report_id, complete_response)

                    _schedule_report_persist(
                        final_report_id,
                        config.TASK_STATUS_COMPLETED,
                        complete_response,
                        sources=source_collector,
                    )
                    final_status_set = True

            except asyncio.CancelledError:
                # [VẤN ĐỀ 4] Client ngắt kết nối
                print(f"[CHAT STREAM] Client ngắt kết nối cho report {final_report_id}")
                partial = "".join(full_text_buffer)
                task_state = task_manager.get_task_status(final_report_id)
                if task_state and task_state.get("status") == config.TASK_STATUS_STOPPED:
                    await _persist_chat_status_async(
                        final_report_id, config.TASK_STATUS_STOPPED, partial
                    )
                else:
                    await task_manager.cancel_task(final_report_id)
                    await _persist_chat_status_async(
                        final_report_id, config.TASK_STATUS_CANCELLED, partial
                    )
                await refund_trial_use_if_pending()
                final_status_set = True
                raise

            except Exception as ex:
                logger.exception(
                    "[CHAT STREAM] Failed while generating or persisting report %s",
                    final_report_id,
                )
                friendly_err = core.format_friendly_ai_error(ex)
                await task_manager.fail_task(final_report_id, friendly_err)
                await _persist_chat_status_async(
                    final_report_id,
                    config.TASK_STATUS_ERROR,
                    "".join(full_text_buffer),
                    error_message=friendly_err,
                )
                final_status_set = True
                yield f"\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:**\n> {friendly_err}\n"

            finally:
                try:
                    # [VẤN ĐỀ 4] LUÔN đảm bảo task được đánh dấu kết thúc nếu chưa
                    if not final_status_set:
                        task_state = task_manager.get_task_status(final_report_id)
                        partial = "".join(full_text_buffer)
                        if task_state and task_state.get("status") == config.TASK_STATUS_STOPPED:
                            await _persist_chat_status_async(
                                final_report_id, config.TASK_STATUS_STOPPED, partial
                            )
                        else:
                            await task_manager.cancel_task(final_report_id)
                            await _persist_chat_status_async(
                                final_report_id, config.TASK_STATUS_CANCELLED, partial
                            )
                    if ai_generator is not None:
                        await ai_generator.aclose()
                finally:
                    if slot_acquired:
                        _release_ai_slot_safely()
                        slot_acquired = False
                    await _remove_trial_queue_ticket(trial_queue_ticket)
                    await refund_trial_use_if_pending()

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
        if not slot_transferred_to_stream:
            await _remove_trial_queue_ticket(trial_queue_ticket)
            await refund_trial_use_if_pending()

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

@app.get("/team.json")
def get_team():
    fallback = {
        "project_name": "FactAI Shield",
        "project_title": "Hệ Thống Xác Minh Dữ Liệu & Kiểm Chứng Nguồn Tin Số",
        "institution": "Trường THPT số 1 Đức Phổ",
        "academic_year": "2025 - 2026",
        "profiles": [
            {
                "id": "author_1",
                "type": "author",
                "role": "Tác giả dự án",
                "name": "Võ Nguyễn Đăng Khôi",
                "organization": "Trường THPT số 1 Đức Phổ",
                "department": "",
                "avatar_initial": "K",
                "avatar_gradient": "linear-gradient(135deg, #06b6d4 0%, #6366f1 100%)",
                "badge": "Lập trình viên & Thiết kế Kiến trúc",
                "badge_class": "badge-developer",
                "expertise": "Phát triển hệ thống Backend (FastAPI / Synchronous ORM), Xây dựng Pipeline AI Đa phương thức và Công cụ đối soát nguồn tin thời gian thực.",
                "contact": "dangkhoiquangngai@gmail.com"
            },
            {
                "id": "advisor_1",
                "type": "advisor",
                "role": "Cố vấn chuyên môn",
                "name": "Giáo Viên Hướng Dẫn KHKT",
                "organization": "Trường THPT số 1 Đức Phổ",
                "department": "",
                "avatar_initial": "GV",
                "avatar_gradient": "linear-gradient(135deg, #6366f1 0%, #a855f7 100%)",
                "badge": "Giáo viên hướng dẫn",
                "badge_class": "badge-advisor",
                "expertise": "Định hướng phương pháp luận nghiên cứu khoa học, chuẩn hóa hồ sơ kỹ thuật và giám sát quy chuẩn an toàn đạo đức thông tin của dự án.",
                "contact": "contact@thptso1ducpho.edu.vn"
            }
        ]
    }
    team_path = os.path.join(APP_DIR, "team.json")
    if os.path.isfile(team_path):
        with open(team_path, "r", encoding="utf-8") as f:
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

## Code thêm robots.txt và sitemap.xml
@app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
def get_robots_txt():
    robots_path = os.path.join(APP_DIR, "robots.txt")
    if os.path.isfile(robots_path):
        return FileResponse(robots_path, media_type="text/plain; charset=utf-8")
    fallback_robots = (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /static/\n"
        "Disallow: /api/\n"
        "Disallow: /uploads/\n"
        "Sitemap: https://factaishield.dpdns.org/sitemap.xml\n"
    )
    return Response(content=fallback_robots, media_type="text/plain; charset=utf-8")


@app.api_route("/sitemap.xml", methods=["GET", "HEAD"], include_in_schema=False)
def get_sitemap_xml():
    sitemap_path = os.path.join(APP_DIR, "sitemap.xml")
    if os.path.isfile(sitemap_path):
        return FileResponse(sitemap_path, media_type="application/xml; charset=utf-8")
    return Response(status_code=404)


@app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
def get_favicon():
    svg_icon = (
        "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 120 120'>"
        "<path fill='#e8a55a' d='M25 25 108 4v23L45 45c-5 2-7 5-7 10v12L19 80"
        "V39c0-7 2-12 6-14Z'/>"
        "<path fill='#cc785c' d='M38 59 91 43v23L61 75c-4 1-6 4-6 8v14L38 110Z'/>"
        "<path fill='#a9583e' d='M55 84 79 76v22l-13 14c-3 3-7 3-10 0l-1-2Z'/>"
        "</svg>"
    )
    return Response(content=svg_icon, media_type="image/svg+xml")
## Code mới

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)