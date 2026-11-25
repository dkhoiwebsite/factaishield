"""Exa Agent integration and compact URL-content helpers."""

import asyncio
import datetime
import inspect
import time
from collections.abc import Mapping
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from exa_py import Exa

import config

AGENT_OUTPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "claim_target",
        "as_of_date",
        "verification_status",
        "current_fact_summary",
        "historical_context",
        "claim_checks",
        "limitations",
    ],
    "properties": {
        "claim_target": {"type": "string"},
        "as_of_date": {"type": "string"},
        "verification_status": {
            "type": "string",
            "enum": [
                "supported",
                "refuted",
                "partially_supported",
                "insufficient_evidence",
            ],
        },
        "current_fact_summary": {"type": "string"},
        "historical_context": {"type": ["string", "null"]},
        "claim_checks": {
            "type": "array",
            "maxItems": 6,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "sub_claim",
                    "finding",
                    "status",
                    "effective_date",
                    "wording_notes",
                ],
                "properties": {
                    "sub_claim": {"type": "string"},
                    "finding": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": [
                            "match",
                            "partial_mismatch",
                            "contradict",
                            "missing_context",
                            "unverified",
                        ],
                    },
                    "effective_date": {"type": ["string", "null"]},
                    "wording_notes": {"type": ["string", "null"]},
                },
            },
        },
        "limitations": {"type": "array", "items": {"type": "string"}},
    },
}


class ExaSearchError(RuntimeError):
    """A user-facing Exa Agent failure."""


def _value(result: Any, *names: str, default: Any = None) -> Any:
    for name in names:
        if isinstance(result, Mapping) and name in result:
            return result[name]
        value = getattr(result, name, None)
        if value is not None:
            return value
    return default


def _to_dict(value: Any) -> Any:
    if isinstance(value, Mapping):
        return dict(value)
    if hasattr(value, "model_dump"):
        return value.model_dump(by_alias=True, exclude_none=True)
    return value


def _status_code(error: Exception) -> Optional[int]:
    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None) or getattr(response, "status_code", None)
    try:
        return int(status) if status is not None else None
    except (TypeError, ValueError):
        return None


def _is_transient_network_error(error: Exception) -> bool:
    transient_markers = (
        "connection aborted",
        "connectionreseterror",
        "10054",
        "10053",
        "forcibly closed",
        "connection reset",
        "remoteprotocolerror",
        "chunkedencodingerror",
        "readtimeout",
        "connecterror",
    )
    pending = [error]
    seen = set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(
            current,
            (ConnectionError, ConnectionResetError, BrokenPipeError, TimeoutError),
        ):
            return True
        if isinstance(current, OSError) and (
            getattr(current, "errno", None) in {10054, 10053, 104, 32}
            or getattr(current, "winerror", None) in {10054, 10053}
        ):
            return True
        message = str(current).lower()
        if any(marker in message for marker in transient_markers):
            return True
        pending.extend((current.__cause__, current.__context__))
    return False


def _friendly_error(error: Exception) -> ExaSearchError:
    status = _status_code(error)
    if status in {401, 403}:
        message = "Exa API Key không hợp lệ hoặc không có quyền truy cập."
    elif status == 402:
        message = "Tài khoản Exa đã hết credit hoặc vượt giới hạn chi phí."
    elif status == 429:
        message = "Exa đang giới hạn lượt truy cập. Vui lòng thử lại sau."
    elif status is not None and status >= 500:
        message = "Dịch vụ Exa đang gặp sự cố tạm thời."
    elif status is not None:
        message = f"Exa trả về lỗi HTTP {status}."
    elif _is_transient_network_error(error):
        message = "Kết nối đến dịch vụ Exa bị gián đoạn tạm thời. Vui lòng thử lại."
    elif isinstance(error, (TimeoutError, asyncio.TimeoutError)) or "timeout" in type(error).__name__.lower():
        message = "Exa Agent đã hết thời gian chờ."
    else:
        message = f"Không thể hoàn tất yêu cầu Exa Agent: {error}"
    return ExaSearchError(message)


def _call_with_retry(operation: Callable[[], Any]) -> Any:
    last_error = None
    for attempt in range(config.EXA_MAX_RETRIES + 1):
        try:
            return operation()
        except Exception as exc:
            last_error = exc
            status = _status_code(exc)
            should_retry = (
                status == 429
                or (status is not None and status >= 500)
                or _is_transient_network_error(exc)
            )
            if should_retry and attempt < config.EXA_MAX_RETRIES:
                time.sleep(min(2.0, config.EXA_RETRY_BACKOFF_SECONDS * (2**attempt)))
                continue
            raise _friendly_error(exc) from exc
    raise _friendly_error(last_error or RuntimeError("Unknown Exa error"))


def _api_key(api_key: str) -> str:
    key = str(api_key or "").strip()
    if not key:
        raise ExaSearchError("Thiếu Exa API Key. Vui lòng nhập khóa trong Cài đặt.")
    return key


def _domains(value: Any) -> list[str]:
    if isinstance(value, str):
        values = value.split(",")
    elif isinstance(value, (list, tuple)):
        values = value
    else:
        values = []
    domains = []
    for item in values:
        domain = str(item or "").strip().lower()
        domain = domain.removeprefix("https://").removeprefix("http://").strip("/")
        if domain:
            domains.append(domain)
    return list(dict.fromkeys(domains))


def _as_of(request_received_at: datetime.datetime) -> tuple[datetime.datetime, str]:
    received_at = request_received_at
    if received_at.tzinfo is None:
        received_at = received_at.astimezone()
    local_iso = received_at.isoformat(timespec="seconds")
    return received_at, local_iso


def _agent_instructions(
    as_of_iso: str,
    include_domains: list[str],
    exclude_domains: list[str],
    urls: list[str],
) -> str:
    domains = (
        f"Include domains: {', '.join(include_domains)}."
        if include_domains
        else "Không có tên miền include riêng."
    )
    excluded = (
        f"Exclude domains: {', '.join(exclude_domains)}."
        if exclude_domains
        else "Người dùng đã chủ động bỏ danh sách domain loại trừ."
    )
    supplied_urls = (
        "URL do người dùng cung cấp cần được đọc và thẩm định, không được xem "
        "là xác nhận độc lập: " + ", ".join(urls)
        if urls
        else "Không có URL người dùng cung cấp."
    )
    return f"""Bạn là tác nhân xác minh dữ kiện cho FactAI Shield.
MỐC KIỂM CHỨNG BẮT BUỘC: {as_of_iso}. Chỉ kết luận trạng thái có hiệu lực tại đúng thời điểm này.
Tự tìm kiếm nhiều bước, đọc các trang nguồn và đối chiếu chéo nguồn gốc/độc lập. Với mỗi mệnh đề, tên riêng, địa danh, con số và ngày tháng, kiểm tra nội dung nguồn trực tiếp thay vì chỉ dựa tiêu đề.
ĐỐI CHIẾU NGUYÊN VĂN BẮT BUỘC: so sánh chính xác câu chữ người dùng với tên riêng/tên chính thức, loại thực thể, cấp học hoặc cấp hành chính, phạm vi (một phần/bậc học so với toàn bộ/thực thể độc lập), con số, lượng từ tuyệt đối như "tất cả", "chỉ", "duy nhất", "không còn", cùng điều kiện và trạng thái hiệu lực ("đề xuất/thử nghiệm" khác "đã ban hành/chính thức/đã xảy ra"). Không rút gọn hoặc coi các cách gọi liên quan là đồng nhất.
Nếu khác loại thực thể, khác tên chính thức, hoặc nhầm một bộ phận/bậc học thành toàn bộ thực thể độc lập thì TUYỆT ĐỐI KHÔNG gán status "match"; chọn "partial_mismatch" nếu có liên quan nhưng thiếu/sai phạm vi, hoặc "contradict" nếu mệnh đề cốt lõi bị bác bỏ. Mỗi khác biệt phải được ghi cụ thể vào wording_notes, ví dụ: "Prompt nêu 'Trường THCS X' nhưng thực tế là 'Trường TH và THCS X' (cơ sở liên cấp có bậc THCS)".
Nếu sự thật thay đổi theo thời gian, nêu trạng thái tại mốc trên, trạng thái cũ và ngày có hiệu lực. Không để thông tin lịch sử ghi đè trạng thái hiện hành.
{domains} {excluded} Tuân thủ các miền này khi tìm và chọn nguồn.
{supplied_urls} Đối chiếu URL được đưa với ít nhất một nguồn độc lập khác khi có thể.
Không bịa. Nếu thiếu chứng cứ, nguồn mâu thuẫn hoặc không tìm thấy ngày hiệu lực, thể hiện giới hạn; dùng trạng thái insufficient_evidence/unverified và giá trị null khi phù hợp.
Trả lời ngắn gọn theo output schema, không chép dài nội dung trang."""


async def _is_cancelled(cancel_check: Optional[Callable[[], Any]]) -> bool:
    if cancel_check is None:
        return False
    result = cancel_check()
    if inspect.isawaitable(result):
        result = await result
    return bool(result)


async def _sleep_with_cancel(
    seconds: float,
    cancel_check: Optional[Callable[[], Any]],
) -> bool:
    deadline = asyncio.get_running_loop().time() + max(0.0, seconds)
    while True:
        if await _is_cancelled(cancel_check):
            return False
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            return True
        await asyncio.sleep(min(0.4, remaining))


async def _stop_run(exa: Exa, run_id: str) -> None:
    runs = exa.agent.runs
    stop = getattr(runs, "stop", None) or getattr(runs, "cancel", None)
    if not callable(stop):
        return
    try:
        await asyncio.wait_for(asyncio.to_thread(stop, run_id), timeout=1.0)
    except asyncio.TimeoutError:
        print(f"[EXA AGENT STOP] Hết thời gian chờ khi dừng run {run_id}.")
    except Exception as exc:
        print(f"[EXA AGENT STOP] Không thể dừng run {run_id}: {exc}")


async def run_exa_agent(
    query: str,
    api_key: str,
    settings: Optional[dict] = None,
    request_received_at: Optional[datetime.datetime] = None,
    urls: Optional[list[str]] = None,
    atomic_claims: Optional[list[str]] = None,
    previous_run_id: Optional[str] = None,
    cancel_check: Optional[Callable[[], Any]] = None,
    effort: Optional[str] = None,
) -> dict:
    clean_query = str(query or "").strip()
    if not clean_query:
        raise ValueError("Vui lòng cung cấp mệnh đề cần xác minh.")

    settings = settings or {}
    received_at, as_of_iso = _as_of(
        request_received_at or datetime.datetime.now().astimezone()
    )
    del received_at
    include_domains = _domains(
        settings.get("exa_include_domains", config.EXA_INCLUDE_DOMAINS)
    )
    exclude_domains = _domains(
        settings.get("exa_exclude_domains", config.DEFAULT_EXA_EXCLUDE_DOMAINS)
    )
    normalized_urls = []
    for value in urls or []:
        url = str(value or "").strip()
        parsed = urlparse(url)
        if parsed.scheme in {"http", "https"} and parsed.netloc and url not in normalized_urls:
            normalized_urls.append(url)

    try:
        timeout_seconds = max(
            15,
            int(settings.get("exa_agent_timeout_seconds", config.EXA_AGENT_TIMEOUT_SECONDS)),
        )
    except (TypeError, ValueError):
        timeout_seconds = config.EXA_AGENT_TIMEOUT_SECONDS
    timeout_seconds = min(timeout_seconds, 900)
    selected_effort = str(
        effort or settings.get("exa_agent_effort", config.DEFAULT_EXA_AGENT_EFFORT)
    ).strip().lower()
    if selected_effort not in config.EXA_AGENT_EFFORTS:
        selected_effort = config.DEFAULT_EXA_AGENT_EFFORT

    query_parts = [
        clean_query[:2000],
        f"Xác minh tính đến đúng {as_of_iso} (giờ địa phương của máy chủ).",
    ]
    claims = [str(item).strip() for item in (atomic_claims or []) if str(item).strip()]
    if claims:
        query_parts.append("Các luận điểm cần kiểm tra: " + " | ".join(claims[:6]))
    if normalized_urls:
        query_parts.append("URL cần đọc và đối chiếu, không phải bằng chứng độc lập: " + " ".join(normalized_urls[:10]))
    query_parts.append(
        "Ưu tiên domain: "
        + (", ".join(include_domains) if include_domains else "(không giới hạn)")
        + "; loại trừ domain: "
        + (", ".join(exclude_domains) if exclude_domains else "(không có)")
        + "."
    )
    agent_query = "\n".join(query_parts)
    system_prompt = _agent_instructions(
        as_of_iso, include_domains, exclude_domains, normalized_urls
    )
    run_options = {
        "query": agent_query,
        "system_prompt": system_prompt,
        "output_schema": AGENT_OUTPUT_SCHEMA,
        "effort": selected_effort,
    }
    if previous_run_id:
        run_options["previous_run_id"] = str(previous_run_id)
    if selected_effort == "auto":
        try:
            max_cost = float(
                settings.get(
                    "exa_agent_max_cost_dollars",
                    config.EXA_AGENT_MAX_COST_DOLLARS,
                )
            )
        except (TypeError, ValueError):
            max_cost = config.EXA_AGENT_MAX_COST_DOLLARS
        run_options["budget"] = {"max_cost_dollars": max(1.0, min(100.0, max_cost))}

    clean_api_key = _api_key(api_key)
    client_timeout = min(30.0, float(timeout_seconds))

    def create_exa_client() -> Exa:
        return Exa(api_key=clean_api_key, timeout=client_timeout)

    exa = create_exa_client()
    run = None
    run_stopped = False
    started = time.monotonic()
    consecutive_network_errors = 0
    try:
        if await _is_cancelled(cancel_check):
            raise asyncio.CancelledError
        run = await asyncio.wait_for(
            asyncio.to_thread(
                _call_with_retry,
                lambda: exa.agent.runs.create(**run_options),
            ),
            timeout=timeout_seconds,
        )
        run_id = str(_value(run, "id", default="") or "")
        if not run_id:
            raise ExaSearchError("Exa Agent không trả về mã run hợp lệ.")

        while True:
            if await _is_cancelled(cancel_check):
                await _stop_run(exa, run_id)
                run_stopped = True
                raise asyncio.CancelledError
            remaining = timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                await _stop_run(exa, run_id)
                raise ExaSearchError("Exa Agent đã hết thời gian chờ.")

            poll_task = asyncio.create_task(
                asyncio.to_thread(exa.agent.runs.get, run_id)
            )
            while not poll_task.done():
                done, _ = await asyncio.wait({poll_task}, timeout=min(0.5, remaining))
                if done:
                    break
                if await _is_cancelled(cancel_check):
                    await _stop_run(exa, run_id)
                    run_stopped = True
                    poll_task.cancel()
                    raise asyncio.CancelledError
                remaining = timeout_seconds - (time.monotonic() - started)
                if remaining <= 0:
                    await _stop_run(exa, run_id)
                    poll_task.cancel()
                    raise ExaSearchError("Exa Agent đã hết thời gian chờ.")
            try:
                completed = await poll_task
            except Exception as exc:
                if _is_transient_network_error(exc):
                    consecutive_network_errors += 1
                    remaining = timeout_seconds - (time.monotonic() - started)
                    if consecutive_network_errors >= 5 or remaining <= 0:
                        raise _friendly_error(exc) from exc
                    exa = create_exa_client()
                    backoff = min(3.0, float(consecutive_network_errors))
                    if not await _sleep_with_cancel(min(backoff, remaining), cancel_check):
                        await _stop_run(exa, run_id)
                        run_stopped = True
                        raise asyncio.CancelledError
                    continue
                raise _friendly_error(exc) from exc
            consecutive_network_errors = 0

            status = str(_value(completed, "status", default="") or "").lower()
            if status == "completed":
                output = _value(completed, "output", default=None)
                structured = _to_dict(_value(output, "structured", default=None))
                text = _value(output, "text", default=None)
                grounding = _value(output, "grounding", default=[]) or []
                cost = _to_dict(_value(completed, "cost_dollars", "costDollars"))
                if cost:
                    print(f"[EXA AGENT COST] run={run_id} cost={cost}")
                return {
                    "run_id": run_id,
                    "status": status,
                    "stop_reason": _value(completed, "stop_reason", "stopReason"),
                    "structured": structured,
                    "text": str(text or "").strip(),
                    "grounding": [_to_dict(item) for item in grounding],
                    "cost_dollars": cost,
                    "agent_query": agent_query,
                    "request_received_at": as_of_iso,
                }
            if status in {"failed", "cancelled", "canceled"}:
                if status in {"cancelled", "canceled"}:
                    raise ExaSearchError("Lượt xác minh Exa Agent đã bị hủy.")
                error = _value(completed, "error", default=None)
                detail = _value(error, "message", default="") if error else ""
                raise ExaSearchError(
                    f"Exa Agent không hoàn tất lượt xác minh{': ' + str(detail) if detail else '.'}"
                )
            if status not in {"queued", "running", "in_progress", "pending"}:
                raise ExaSearchError(
                    f"Exa Agent trả về trạng thái run không hợp lệ: {status or 'trống'}."
                )
            if not await _sleep_with_cancel(min(1.5, remaining), cancel_check):
                await _stop_run(exa, run_id)
                run_stopped = True
                raise asyncio.CancelledError
    except asyncio.CancelledError:
        if run is not None and not run_stopped:
            run_id = str(_value(run, "id", default="") or "")
            if run_id:
                await _stop_run(exa, run_id)
        raise
    except ExaSearchError:
        raise
    except (asyncio.TimeoutError, TimeoutError) as exc:
        if run is not None:
            run_id = str(_value(run, "id", default="") or "")
            if run_id:
                await _stop_run(exa, run_id)
        raise ExaSearchError("Exa Agent đã hết thời gian chờ.") from exc
    except Exception as exc:
        raise _friendly_error(exc) from exc


def extract_exa_input_sources(
    urls: list,
    api_key: str,
    request_context: str = "",
    settings: Optional[dict] = None,
) -> list[dict]:
    """Fetch short user-supplied URL previews; these are not independent evidence."""
    del request_context, settings
    normalized_urls = list(dict.fromkeys(
        str(url or "").strip()
        for url in urls
        if str(url or "").strip()
        and urlparse(str(url).strip()).scheme in {"http", "https"}
    ))
    if not normalized_urls:
        return []
    exa = Exa(api_key=_api_key(api_key))
    try:
        response = _call_with_retry(
            lambda: exa.get_contents(
                normalized_urls,
                text={"max_characters": 800},
            )
        )
    except ExaSearchError:
        raise
    results = _value(response, "results", default=None)
    if not isinstance(results, (list, tuple)):
        raise ExaSearchError("Exa Contents trả về danh sách kết quả không hợp lệ.")
    normalized = []
    for item in results:
        url = str(_value(item, "url", default="") or "").strip()
        if urlparse(url).scheme not in {"http", "https"}:
            continue
        content = str(_value(item, "text", default="") or "").strip()[:800]
        normalized.append({
            "title": str(_value(item, "title", default="") or url).strip(),
            "url": url,
            "content": content,
            "snippet_preview": content[:200],
            "score": None,
            "source_type": "user_supplied_url",
        })
    return normalized
