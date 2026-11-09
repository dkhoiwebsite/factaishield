# ==============================================================================
# FILE: core.py - ENGINE NGHIỆP VỤ TRUNG TÂM (FACT-CHECK, FORUM, WEB RAG)
# TÍCH HỢP: DEDUP SEMANTIC, SHA-256 PROVENANCE, ĐA PHƯƠNG THỨC & RBAC
# PHIÊN BẢN: 4.0 - AI LIFECYCLE STATE MACHINE (STOPPED/CANCELLED/ERROR)
#                   + REGENERATE STATE RESET + CROSS-MODAL FORENSICS
# ==============================================================================

import os
import re
import math
import json
import time
import asyncio
import random
import difflib
import threading
import unicodedata
import datetime
import hashlib
from collections import Counter
from typing import List, Optional, Tuple, Set, Dict, Any
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from concurrent.futures import ThreadPoolExecutor
from ddgs import DDGS
from ddgs.exceptions import DDGSException
from openai import AsyncOpenAI
from sqlalchemy import select, delete, desc, func, or_
from sqlalchemy.orm import Session

import config
import auth
import audio_transcriber
from models import AuditHistory, ForumPost, ForumComment, ForumVote, ForumReport, User, UserNotification

HISTORY_JSON_LEGACY = "history_logs.json"
FORUM_JSON_LEGACY = "forum_posts.json"

USER_AGENTS = [
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
]
STOPWORDS_SET = {
    "va", "la", "cua", "cho", "boi", "duoc", "nhung", "cac", "co", "thi",
    "ma", "de", "trong", "tren", "voi", "nhu", "tai", "ra", "vao", "den",
    "ve", "lai", "se", "da", "dang", "rat", "qua", "lam", "mot", "nhieu",
    "nay", "do", "kia", "ay", "nao", "gi", "sao", "vi", "the", "a", "an",
    "is", "are", "of", "in", "on", "by", "for", "to", "with", "at", "from"
}

_forum_share_lock = threading.Lock()

# ==============================================================================
# 1. HÀM XỬ LÝ DẤU TIẾNG VIỆT, TRÍCH XUẤT ĐIỂM & BÓC TÁCH 4 NHÃN KẾT LUẬN CHUẨN
# ==============================================================================

def remove_vietnamese_accents(text: str) -> str:
    if not text:
        return ""
    text = str(text).replace('đ', 'd').replace('Đ', 'D')
    nfkd = unicodedata.normalize('NFKD', text)
    no_accent = ''.join(c for c in nfkd if not unicodedata.combining(c))
    return no_accent.lower().strip()


def _stable_generation_seed(value: str) -> int:
    digest = hashlib.sha256(value.encode("utf-8")).digest()
    return int.from_bytes(digest[:4], "big") & 0x7FFFFFFF


def tokenize_and_clean_text(text: str, filter_stopwords: bool = True) -> list:
    if not text:
        return []
    clean = re.sub(r'https?://\S+', '', str(text))
    clean = remove_vietnamese_accents(clean)
    words = re.findall(r'\b[a-z0-9_]+\b', clean)
    if filter_stopwords:
        words = [w for w in words if w not in STOPWORDS_SET and len(w) > 1]
    return words

def extract_verdict_and_score(report_text: str) -> dict:
    if not report_text:
        return {
            "verdict": "CHƯA THỂ XÁC ĐỊNH",
            "badge": "🟡",
            "score": None,
            "display_score": "Chưa chấm điểm"
        }

    verdict_mappings = [
        (r'🟢\s*\[?ĐÚNG\]?', "ĐÚNG", "🟢"),
        (r'🔴\s*\[?SAI\]?', "SAI", "🔴"),
        (r'🔵\s*\[?CÓ CĂN CỨ\]?', "CÓ CĂN CỨ", "🔵"),
        (r'🟡\s*\[?(?:CHƯA THỂ XÁC ĐỊNH|CHƯA XÁC ĐỊNH)\]?', "CHƯA THỂ XÁC ĐỊNH", "🟡"),
        (r'🟠\s*\[?(?:MÂU THUẪN NỘI TẠI|MÂU THUẪN)\]?', "CHƯA THỂ XÁC ĐỊNH", "🟡"),
        (r'🟡\s*\[?KHÔNG CHÍNH XÁC\]?', "CHƯA THỂ XÁC ĐỊNH", "🟡"),
        (r'🟣\s*\[?(?:CẮT GHÉP CỐ Ý|CẮT GHÉP)\]?', "SAI", "🔴")
    ]

    def find_verdict(text: str, prefer_last: bool = False) -> tuple:
        matches = []
        for pattern, name, badge in verdict_mappings:
            matches.extend(
                (match.start(), name, badge)
                for match in re.finditer(pattern, text, re.IGNORECASE)
            )
        if not matches:
            return None
        _, name, badge = (max if prefer_last else min)(matches, key=lambda match: match[0])
        return name, badge

    found = None
    conclusion_lines = re.finditer(
        r'^\s*>?\s*(?:[-*]\s*)?\*{0,2}Kết luận chung\s*:?\s*\*{0,2}\s*:?\s*(.*?)\s*$',
        report_text,
        re.IGNORECASE | re.MULTILINE
    )
    for conclusion_line in conclusion_lines:
        line = conclusion_line.group(1)
        line_verdict = find_verdict(line)
        distinct_verdicts = {
            name
            for pattern, name, _ in verdict_mappings
            if re.search(pattern, line, re.IGNORECASE)
        }
        if line_verdict and not ("/" in line and len(distinct_verdicts) > 1):
            found = line_verdict
            break

    if found is None:
        found = find_verdict(report_text, prefer_last=True)
    found_verdict, found_badge = found or ("CHƯA THỂ XÁC ĐỊNH", "🟡")

    score_pattern = r'(?:⭐\s*\*\*|Thang điểm độ tin cậy:\s*(?:⭐\s*\*\*)?|⭐\s*)(\d{1,2}(?:\.\d+)?)\s*\/\s*10'
    score_match = re.search(
        r'^\s*>?.*?Thang điểm độ tin cậy.*?(\d{1,2}(?:\.\d+)?)\s*/\s*10\b.*$',
        report_text,
        re.IGNORECASE | re.MULTILINE
    ) or re.search(score_pattern, report_text, re.IGNORECASE)
    score_val = None
    display_score = "Chưa chấm điểm"

    if score_match:
        num = float(score_match.group(1))
        if 0 <= num <= 10:
            score_val = int(num) if num.is_integer() else round(num, 1)
            if found_verdict == "SAI":
                score_val = min(score_val, 2)
            display_score = f"{score_val}/10"

    return {
        "verdict": found_verdict,
        "badge": found_badge,
        "score": score_val,
        "display_score": display_score
    }

# ==============================================================================
# 2. PHÂN LOẠI DOMAIN NGUỒN TIN & TÍNH MÃ BĂM TOÀN VẸN (SHA-256 INTEGRITY)
# ==============================================================================

def classify_source_domain(url: str) -> str:
    if not url:
        return "GENERAL_WEB"
    try:
        domain = urlparse(url).netloc.lower()
        if domain.startswith("www."):
            domain = domain[4:]

        if domain.endswith(".gov.vn") or domain.endswith(".chinhphu.vn") or domain == "chinhphu.vn" or domain.endswith(".gov"):
            return "OFFICIAL_GOV"

        official_media_keywords = [
            "vnexpress.net", "tuoitre.vn", "thanhnien.vn", "vtv.vn", "laodong.vn",
            "vietnamnet.vn", "nhandan.vn", "dantri.com.vn", "qdnd.vn", "baophapluat.vn",
            "vov.vn", "bnews.vn", "sggp.org.vn", "vietnamplus.vn", "baochinhphu.vn",
            "plo.vn", "tienphong.vn", "congan.com.vn", "cand.com.vn", "tinnhanhchungkhoan.vn",
            "reuters.com", "apnews.com", "bbc.com", "bloomberg.com", "afp.com", "cnn.com"
        ]
        if any(kw in domain for kw in official_media_keywords):
            return "OFFICIAL_MEDIA"

        social_media_keywords = [
            "facebook.com", "fb.com", "tiktok.com", "youtube.com", "youtu.be",
            "threads.net", "twitter.com", "x.com", "reddit.com", "instagram.com",
            "zalo.me", "telegram.org", "t.me", "weibo.com", "douyin.com"
        ]
        if any(kw in domain for kw in social_media_keywords):
            return "SOCIAL_MEDIA"

        return "GENERAL_WEB"
    except Exception:
        return "GENERAL_WEB"

def generate_report_integrity_hash(
    report_id: str,
    created_at: str,
    ai_analysis: str,
    sources_verified: list
) -> str:
    try:
        sources_str = json.dumps(sources_verified, sort_keys=True, ensure_ascii=False)
        payload = f"{report_id}|{created_at}|{ai_analysis}|{sources_str}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except Exception:
        fallback = f"{report_id}|{created_at}|{ai_analysis}"
        return hashlib.sha256(fallback.encode("utf-8")).hexdigest()

# ==============================================================================
# 3. TIỆN ÍCH CHUẨN HÓA, KHỬ TRÙNG LẶP URL & LÀM SẠCH KHỐI NGUỒN CŨ
# ==============================================================================

def normalize_source_url(url: str) -> str:
    if not url:
        return ""
    u = str(url).strip().lower()
    u = re.sub(r'#.*$', '', u)
    return u.rstrip('/')

def clean_canonical_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip().lower()
    u = re.sub(r'^https?://', '', u)
    u = re.sub(r'^www\.', '', u)
    return u.split('?')[0].rstrip('/')

def deduplicate_urls(urls: list) -> list:
    if not urls:
        return []
    seen = set()
    unique_list = []
    for u in urls:
        if not u or not isinstance(u, str):
            continue
        clean_u = u.strip()
        canon = clean_canonical_url(clean_u)
        if canon and canon not in seen:
            seen.add(canon)
            unique_list.append(clean_u)
    return unique_list

def deduplicate_text_urls(text: str) -> str:
    if not text:
        return ""
    seen = set()
    def replace_url(match):
        url = match.group(0)
        canon = clean_canonical_url(url)
        if canon in seen:
            return ""
        seen.add(canon)
        return url

    cleaned = re.sub(r'https?://[^\s<>"]+', replace_url, text)
    cleaned = re.sub(r'[ \t]+', ' ', cleaned)
    cleaned = re.sub(r'\n\s*\n', '\n\n', cleaned)
    return cleaned.strip()

def clean_existing_sources_block(text: str) -> str:
    if not text or not isinstance(text, str):
        return text

    text = re.sub(
        r"<details\s+class=(?:\"|')sources-accordion(?:\"|')[\s\S]*?</details>",
        "",
        text,
        flags=re.IGNORECASE
    )
    pattern = (
        r'\n*(?:---\s*(?:NGUỒN THAM KHẢO|SOURCES|Nguồn tham khảo|'
        r'🔍 NGUỒN THAM KHẢO & ĐỐI CHIẾU THỰC TẾ|'
        r'🔍 DẤU VẾT TRUY XUẤT NGUỒN GỐC DỮ LIỆU)\s*---|'
        r'(?:^|\n)\s*(?:#{1,6}\s*)?(?:\*\*)?\s*'
        r'DANH SÁCH (?:CÁC )?NGUỒN TRÍCH DẪN\s*:?(?:\*\*)?|'
        r'---\s*(?:Sources:|Nguồn tham khảo:)|'
        r'(?:^|\n)\s*(?:#{1,6}\s*)?(?:Sources:|Nguồn tham khảo:))[\s\S]*$'
    )
    return re.sub(pattern, '', text, flags=re.IGNORECASE).strip()

# ==============================================================================
# 4. THUẬT TOÁN CHỐNG TRÙNG LẶP BÀI KIỂM DUYỆT (TOKEN-SORT COSINE)
# ==============================================================================

def calculate_bow_cosine_similarity(words1: list, words2: list) -> float:
    if not words1 or not words2:
        return 0.0
    vec1 = Counter(words1)
    vec2 = Counter(words2)
    intersection = set(vec1.keys()) & set(vec2.keys())
    dot_product = sum([vec1[x] * vec2[x] for x in intersection])
    sum1 = sum([val ** 2 for val in vec1.values()])
    sum2 = sum([val ** 2 for val in vec2.values()])
    denominator = math.sqrt(sum1) * math.sqrt(sum2)
    return float(dot_product) / denominator if denominator else 0.0

def calculate_token_set_similarity(words1: list, words2: list) -> float:
    set1, set2 = set(words1), set(words2)
    if not set1 or not set2:
        return 0.0
    intersection = len(set1 & set2)
    return float(intersection) / max(min(len(set1), len(set2)), 1)

def calculate_lightweight_semantic_similarity(text1: str, text2: str) -> float:
    if not text1 or not text2:
        return 0.0

    raw1 = remove_vietnamese_accents(text1)
    raw2 = remove_vietnamese_accents(text2)
    if raw1 == raw2:
        return 1.0

    words1 = tokenize_and_clean_text(text1, filter_stopwords=True)
    words2 = tokenize_and_clean_text(text2, filter_stopwords=True)

    if not words1 or not words2:
        words1 = tokenize_and_clean_text(text1, filter_stopwords=False)
        words2 = tokenize_and_clean_text(text2, filter_stopwords=False)
        if not words1 or not words2:
            return 0.0

    if sorted(words1) == sorted(words2) and len(words1) > 0:
        return 1.0

    cos_score = calculate_bow_cosine_similarity(words1, words2)
    set_score = calculate_token_set_similarity(words1, words2)
    token_score = (cos_score * 0.6) + (set_score * 0.4)

    char_ratio = difflib.SequenceMatcher(None, raw1, raw2).ratio()
    final_score = max(token_score, (token_score * 0.7 + char_ratio * 0.3))
    return round(min(1.0, final_score), 3)

def check_cross_user_deduplication(db: Session, raw_prompt: str, urls: list = None) -> Optional[dict]:
    stmt = select(AuditHistory).where(
        AuditHistory.status.in_(["COMPLETED", "Success"]),
        AuditHistory.is_shareable == True
    )
    completed_reports = db.execute(stmt).scalars().all()

    if not completed_reports:
        return None

    if urls:
        incoming_canonicals = [clean_canonical_url(u) for u in urls if clean_canonical_url(u)]
        for record in completed_reports:
            try:
                rec_urls = json.loads(record.source_url) if record.source_url else []
            except Exception:
                rec_urls = []
            rec_canonicals = [clean_canonical_url(u) for u in rec_urls]
            for in_u in incoming_canonicals:
                if in_u and in_u in rec_canonicals:
                    return {
                        "matched": True,
                        "similarity": 1.0,
                        "reason": "Trùng khớp 100% đường dẫn (URL) bài báo đã kiểm duyệt trong hệ thống.",
                        "report": record.to_dict()
                    }

    clean_input = raw_prompt.strip()
    if len(clean_input) >= 6:
        best_match = None
        highest_score = 0.0

        for record in completed_reports:
            target_text = (record.user_prompt or record.query_input or "").strip()
            if not target_text:
                continue

            similarity = calculate_lightweight_semantic_similarity(clean_input, target_text)
            if similarity > highest_score:
                highest_score = similarity
                best_match = record

        if highest_score >= 0.85 and best_match:
            return {
                "matched": True,
                "similarity": round(highest_score, 2),
                "reason": f"Nội dung trùng khớp ngữ nghĩa {int(highest_score * 100)}% với bài kiểm duyệt đã lưu.",
                "report": best_match.to_dict()
            }

    return None

# ==============================================================================
# 5. QUẢN LÝ LỊCH SỬ THẨM ĐỊNH (AUDITHISTORY)
# ==============================================================================

def create_initial_fact_check(
    db: Session,
    report_id: str,
    user_id: Optional[str],
    username: str,
    user_query: str,
    raw_prompt: str,
    urls: list,
    media_meta: list,
    scraped_content: str = "",
    is_regenerate: bool = False
) -> str:
    """
    [VẤN ĐỀ 2] Nếu là regenerate, xóa sạch nội dung cũ để không bị trả về kết quả cũ.
    Luôn set status = PROCESSING.
    """
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    clean_urls = deduplicate_urls(urls)
    clean_query = deduplicate_text_urls(user_query or raw_prompt)
    clean_prompt = deduplicate_text_urls(raw_prompt or user_query)

    stmt = select(AuditHistory).where(AuditHistory.id == report_id)
    existing = db.execute(stmt).scalar_one_or_none()

    if existing:
        existing.status = config.TASK_STATUS_PROCESSING
        existing.user_prompt = clean_prompt
        existing.query_input = clean_query
        existing.source_url = json.dumps(clean_urls, ensure_ascii=False)
        existing.media_meta = json.dumps(media_meta or [], ensure_ascii=False)
        existing.scraped_content = scraped_content or ""

        # [VẤN ĐỀ 2] Khi regenerate: XÓA SẠCH nội dung cũ
        if is_regenerate:
            existing.ai_analysis = ""
            existing.sources_verified = "[]"
            existing.google_search_queries = "[]"
            existing.verification_hash = None
            existing.verdict_label = "CHƯA THỂ XÁC ĐỊNH"
            existing.confidence_score = None
            existing.report_summary = "⏳ Đang tạo lại báo cáo kiểm duyệt..."

        existing.created_at = now_str
    else:
        new_audit = AuditHistory(
            id=report_id,
            user_id=user_id,
            username=username or "Khách",
            user_prompt=clean_prompt,
            query_input=clean_query,
            scraped_content=scraped_content or "",
            source_url=json.dumps(clean_urls, ensure_ascii=False),
            media_meta=json.dumps(media_meta or [], ensure_ascii=False),
            verdict_label="CHƯA THỂ XÁC ĐỊNH",
            confidence_score=None,
            ai_analysis="",
            report_summary="⏳ Đang đối soát thực tế và phân tích kỹ thuật số...",
            status=config.TASK_STATUS_PROCESSING,
            is_public=False,
            is_shareable=True,
            group_tag="FACT_CHECK",
            google_search_queries="[]",
            sources_verified="[]",
            verification_hash=None,
            created_at=now_str
        )
        db.add(new_audit)

    db.commit()
    return report_id

def update_fact_check_final(
    db: Session,
    report_id: str,
    status: str,
    response_text: str,
    sources: list,
    search_queries: list,
    error_message: str = ""
) -> None:
    stmt = select(AuditHistory).where(AuditHistory.id == report_id)
    record = db.execute(stmt).scalar_one_or_none()
    if not record:
        return

    record.status = status
    if status == config.TASK_STATUS_COMPLETED:
        meta = extract_verdict_and_score(response_text)
        if meta["verdict"] == "SAI" and meta["score"] is not None:
            response_text = re.sub(
                r'(^\s*>?[^\r\n]*?Thang điểm độ tin cậy[^\r\n]*?)(\d{1,2}(?:\.\d+)?)\s*/\s*10\b',
                lambda match: f'{match.group(1)}{meta["score"]}/10',
                response_text,
                count=1,
                flags=re.IGNORECASE | re.MULTILINE
            )
            meta = extract_verdict_and_score(response_text)

        clean_summary = re.sub(r'[\r\n]+', ' ', response_text).strip()
        record.report_summary = clean_summary[:250] + "..." if len(clean_summary) > 250 else clean_summary
        record.ai_analysis = response_text

        seen_uris = set()
        deduped_sources = []
        for s in (sources or []):
            uri = s.get("uri", s.get("url", "")) if isinstance(s, dict) else ""
            norm_uri = normalize_source_url(uri)
            if norm_uri and norm_uri not in seen_uris:
                seen_uris.add(norm_uri)
                deduped_sources.append(s)

        record.sources_verified = json.dumps(deduped_sources, ensure_ascii=False)
        record.google_search_queries = json.dumps(search_queries or [], ensure_ascii=False)

        record.verdict_label = meta["verdict"]
        record.confidence_score = float(meta["score"]) if meta["score"] is not None else None

        integrity_hash = generate_report_integrity_hash(
            report_id=record.id,
            created_at=record.created_at,
            ai_analysis=response_text,
            sources_verified=deduped_sources
        )
        record.verification_hash = integrity_hash

        if "thuộc dạng thông tin cá nhân hoặc trạng thái cảm xúc chủ quan" in response_text:
            record.is_shareable = False
            record.group_tag = "B"
            record.is_public = False
        elif "không chứa tuyên bố thực tế cần thẩm định" in response_text or "thiếu ngữ cảnh" in response_text:
            record.is_shareable = False
            record.group_tag = "A_C"
            record.is_public = False
        else:
            record.is_shareable = True
            record.group_tag = "FACT_CHECK"
    elif status == config.TASK_STATUS_STOPPED:
        # [VẤN ĐỀ 4] Đã dừng theo yêu cầu người dùng
        partial_text = response_text if response_text else ""
        record.ai_analysis = partial_text + ("\n\n" if partial_text else "") + config.STOPPED_BY_USER_MSG
        record.report_summary = "🛑 Đã dừng bởi người dùng (một phần báo cáo đã được tạo)." if partial_text else "🛑 Đã dừng bởi người dùng."
        record.is_shareable = False
        record.is_public = False
        record.verdict_label = "CHƯA THỂ XÁC ĐỊNH"
        record.confidence_score = None
        record.verification_hash = None
    elif status == config.TASK_STATUS_CANCELLED:
        # [VẤN ĐỀ 4] Client ngắt kết nối đột ngột
        partial_text = response_text if response_text else ""
        record.ai_analysis = partial_text + ("\n\n" if partial_text else "") + "🛑 *(Phiên kiểm duyệt đã bị ngắt kết nối bởi client)*"
        record.report_summary = "🛑 Phiên đã bị hủy do mất kết nối."
        record.is_shareable = False
        record.is_public = False
        record.verdict_label = "CHƯA THỂ XÁC ĐỊNH"
        record.confidence_score = None
        record.verification_hash = None
    else:
        # ERROR
        record.status = config.TASK_STATUS_ERROR
        record.is_shareable = False
        record.is_public = False
        record.report_summary = error_message or "Đã xảy ra sự cố trong quá trình phân tích."
        record.ai_analysis = response_text if response_text else f"> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:**\n> {error_message}"
        record.verdict_label = "CHƯA THỂ XÁC ĐỊNH"
        record.confidence_score = 0.0
        record.verification_hash = None

    db.commit()

def mark_status_processing(db: Session, report_id: str) -> None:
    """
    [VẤN ĐỀ 2] Đánh dấu bản ghi chuyển sang PROCESSING (dùng cho regenerate).
    Không xóa nội dung cũ ở đây (nếu cần xóa thì dùng create_initial_fact_check với is_regenerate=True).
    """
    stmt = select(AuditHistory).where(AuditHistory.id == report_id)
    record = db.execute(stmt).scalar_one_or_none()
    if record:
        record.status = config.TASK_STATUS_PROCESSING
        db.commit()

def mark_status_stopped(db: Session, report_id: str, partial_text: str = "") -> None:
    """
    [VẤN ĐỀ 4] Đánh dấu bản ghi STOPPED khi người dùng bấm "Dừng tạo".
    """
    update_fact_check_final(
        db=db,
        report_id=report_id,
        status=config.TASK_STATUS_STOPPED,
        response_text=partial_text,
        sources=[],
        search_queries=[],
        error_message=""
    )

def mark_status_cancelled(db: Session, report_id: str, partial_text: str = "") -> None:
    """
    [VẤN ĐỀ 4] Đánh dấu bản ghi CANCELLED khi client ngắt kết nối đột ngột.
    """
    update_fact_check_final(
        db=db,
        report_id=report_id,
        status=config.TASK_STATUS_CANCELLED,
        response_text=partial_text,
        sources=[],
        search_queries=[],
        error_message=""
    )

def get_user_history(db: Session, user_id: str, limit: int = 50, offset: int = 0) -> List[dict]:
    if not user_id:
        return []
    stmt = (
        select(AuditHistory)
        .where(AuditHistory.user_id == user_id)
        .order_by(desc(AuditHistory.created_at))
        .limit(limit)
        .offset(offset)
    )
    records = db.execute(stmt).scalars().all()
    return [r.to_dict() for r in records]

def search_user_history(db: Session, user_id: str, keyword: str) -> List[dict]:
    all_records = get_user_history(db, user_id, limit=200, offset=0)
    if not keyword or not str(keyword).strip():
        return all_records

    clean_kw = remove_vietnamese_accents(keyword)
    tokens = [t for t in clean_kw.split() if len(t) > 0]
    if not tokens:
        return all_records

    results = []
    for item in all_records:
        fragments = [
            str(item.get("query", "")),
            str(item.get("raw_prompt", "")),
            str(item.get("scraped_content", "")),
            str(item.get("report_summary", "")),
            str(item.get("full_report", ""))
        ]
        combined = remove_vietnamese_accents(" ".join(fragments))
        if clean_kw in combined or all(tok in combined for tok in tokens):
            results.append(item)
    return results

def delete_user_history_item(db: Session, report_id: str, user_id: str) -> bool:
    stmt = delete(AuditHistory).where(AuditHistory.id == report_id, AuditHistory.user_id == user_id)
    res = db.execute(stmt)
    db.commit()
    return res.rowcount > 0

def clear_user_all_history(db: Session, user_id: str) -> bool:
    if not user_id:
        return False
    stmt = delete(AuditHistory).where(AuditHistory.user_id == user_id)
    db.execute(stmt)
    db.commit()
    return True

def get_report_by_id(db: Session, report_id: str) -> Optional[dict]:
    stmt = select(AuditHistory).where(AuditHistory.id == report_id)
    r = db.execute(stmt).scalar_one_or_none()
    return r.to_dict() if r else None

# ==============================================================================
# 6. QUẢN LÝ DIỄN ĐÀN CỘNG ĐỒNG & TOGGLE CHIA SẺ
# ==============================================================================

def _safe_serialize_post(post: ForumPost) -> Optional[dict]:
    if not post:
        return None
    try:
        return post.to_dict()
    except Exception as ex:
        print(f"[FORUM SERIALIZE WARN] Không thể serialize post {getattr(post, 'id', '?')}: {ex}")
        try:
            return {
                "id": getattr(post, "id", ""),
                "origin_report_id": getattr(post, "origin_report_id", None),
                "user_id": getattr(post, "user_id", None),
                "username": getattr(post, "author_name", "Thành viên"),
                "timestamp": getattr(post, "created_at", ""),
                "status": "COMPLETED",
                "is_public": True,
                "is_shareable": True,
                "group": "FACT_CHECK" if getattr(post, "origin_report_id", None) else "COMMUNITY_POST",
                "query": getattr(post, "content", ""),
                "query_input": getattr(post, "content", ""),
                "raw_prompt": getattr(post, "content", ""),
                "urls": [],
                "media": [],
                "scraped_content": getattr(post, "scraped_content", ""),
                "google_search_queries": [],
                "sources_verified": [],
                "report_summary": getattr(post, "report_summary", ""),
                "full_report": getattr(post, "ai_analysis", "") or getattr(post, "content", ""),
                "verification_hash": getattr(post, "verification_hash", None),
                "verdict_meta": {
                    "verdict": getattr(post, "verdict_label", "CHƯA THỂ XÁC ĐỊNH"),
                    "badge": "⚪",
                    "score": None,
                    "display_score": "Chưa chấm điểm"
                },
                "agree_count": getattr(post, "agree_count", 0),
                "disagree_count": getattr(post, "disagree_count", 0),
                "comments": [],
                "reports_count": 0
            }
        except Exception:
            return None

def get_forum_posts(
    db: Session,
    limit: int = 50,
    offset: int = 0,
    sort_by_reports: bool = False,
    viewer_user_id: Optional[str] = None
) -> List[dict]:
    if sort_by_reports:
        report_count_subq = (
            select(func.count(ForumReport.id))
            .where(ForumReport.post_id == ForumPost.id, ForumReport.status == "PENDING")
            .scalar_subquery()
        )
        stmt = (
            select(ForumPost)
            .order_by(desc(report_count_subq), desc(ForumPost.created_at))
            .limit(limit)
            .offset(offset)
        )
    else:
        stmt = select(ForumPost).order_by(desc(ForumPost.created_at)).limit(limit).offset(offset)

    posts = db.execute(stmt).scalars().all()
    results = []
    viewer_votes = {}
    if viewer_user_id and posts:
        viewer_votes = {
            vote.post_id: vote.vote_type
            for vote in db.execute(
                select(ForumVote).where(
                    ForumVote.user_id == viewer_user_id,
                    ForumVote.post_id.in_([post.id for post in posts])
                )
            ).scalars().all()
        }
    for p in posts:
        data = _safe_serialize_post(p)
        if data:
            data["viewer_vote"] = viewer_votes.get(p.id)
            results.append(data)
    return results

def get_forum_post_by_id(db: Session, post_id: str) -> Optional[dict]:
    try:
        stmt = select(ForumPost).where(
            (ForumPost.id == post_id) | (ForumPost.origin_report_id == post_id)
        )
        p = db.execute(stmt).scalar_one_or_none()
        return _safe_serialize_post(p) if p else None
    except Exception as e:
        print(f"[FORUM POST BY ID ERROR]: {e}")
        return None

def create_direct_forum_post(
    db: Session,
    user_id: str,
    username: str,
    content: str,
    urls: list = None,
    media_meta: list = None,
    scraped_content: str = ""
) -> dict:
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_forum_id = f"post_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}"
    clean_urls = deduplicate_urls(urls)
    clean_content = deduplicate_text_urls(str(content).strip())

    clean_summary = clean_content[:250] + "..." if len(clean_content) > 250 else clean_content
    meta = extract_verdict_and_score(clean_content)

    post_record = ForumPost(
        id=new_forum_id,
        origin_report_id=None,
        user_id=user_id,
        author_name=username or "Thành viên",
        content=clean_content,
        attachment_url_or_base64=json.dumps(media_meta or [], ensure_ascii=False),
        scraped_content=scraped_content or "",
        source_url=json.dumps(clean_urls, ensure_ascii=False),
        verdict_label=meta["verdict"] if meta["verdict"] != "CHƯA THỂ XÁC ĐỊNH" else "BÀI ĐĂNG CỘNG ĐỒNG",
        confidence_score=float(meta["score"]) if meta["score"] is not None else None,
        ai_analysis=clean_content,
        report_summary=clean_summary,
        agree_count=0,
        disagree_count=0,
        sources_verified="[]",
        google_search_queries="[]",
        verification_hash=generate_report_integrity_hash(new_forum_id, now_str, clean_content, []),
        created_at=now_str
    )

    db.add(post_record)
    db.commit()
    db.refresh(post_record)
    return _safe_serialize_post(post_record) or {}

def toggle_forum_share(db: Session, report_id: str, user_id: str) -> dict:
    if not report_id:
        return {"status": "error", "code": 400, "message": "Mã báo cáo không hợp lệ."}

    with _forum_share_lock:
        try:
            stmt_forum = select(ForumPost).where(
                (ForumPost.origin_report_id == report_id) | (ForumPost.id == report_id)
            )
            existing_posts = db.execute(stmt_forum).scalars().all()

            if existing_posts:
                for post in existing_posts:
                    if post.user_id and post.user_id != user_id:
                        return {
                            "status": "error",
                            "code": 403,
                            "message": "Bạn không có quyền gỡ bài viết của người khác."
                        }
                    db.delete(post)

                stmt_hist = select(AuditHistory).where(AuditHistory.id == report_id)
                h_item = db.execute(stmt_hist).scalar_one_or_none()
                if h_item:
                    h_item.is_public = False

                db.commit()
                return {
                    "status": "success",
                    "code": 200,
                    "report_id": report_id,
                    "is_public": False,
                    "action": "unshared",
                    "message": "Đã gỡ bài viết khỏi Diễn đàn cộng đồng thành công."
                }

            stmt_hist = select(AuditHistory).where(AuditHistory.id == report_id)
            target_item = db.execute(stmt_hist).scalar_one_or_none()

            if not target_item:
                return {"status": "error", "code": 404, "message": "Không tìm thấy bài kiểm duyệt để chia sẻ."}

            if target_item.user_id and target_item.user_id != user_id:
                return {"status": "error", "code": 403, "message": "Bạn không có quyền chia sẻ bài của người khác."}

            if target_item.status not in [config.TASK_STATUS_COMPLETED, "Success"]:
                return {
                    "status": "error",
                    "code": 400,
                    "message": "Chỉ có thể chia sẻ các bài kiểm duyệt đã hoàn tất thành công."
                }

            rep_text = target_item.ai_analysis or ""
            is_strictly_personal_or_empty = (
                target_item.group_tag in ["B", "A_C", "GATEKEEPER"]
                or "thuộc dạng thông tin cá nhân hoặc trạng thái cảm xúc chủ quan" in rep_text
                or "không chứa tuyên bố thực tế cần thẩm định" in rep_text
            )

            if is_strictly_personal_or_empty:
                return {
                    "status": "error",
                    "code": 400,
                    "message": "Nội dung thuộc dạng riêng tư hoặc thiếu ngữ cảnh, không thể chia sẻ lên diễn đàn."
                }

            now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            new_forum_id = f"post_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}"

            cloned_post = ForumPost(
                id=new_forum_id,
                origin_report_id=report_id,
                user_id=target_item.user_id,
                author_name=target_item.username or "Thành viên",
                content=target_item.query_input or target_item.user_prompt,
                attachment_url_or_base64=target_item.media_meta,
                scraped_content=target_item.scraped_content,
                source_url=target_item.source_url,
                verdict_label=target_item.verdict_label,
                confidence_score=target_item.confidence_score,
                ai_analysis=target_item.ai_analysis,
                report_summary=target_item.report_summary,
                agree_count=0,
                disagree_count=0,
                sources_verified=target_item.sources_verified,
                google_search_queries=target_item.google_search_queries,
                verification_hash=target_item.verification_hash,
                created_at=now_str
            )

            target_item.is_public = True
            db.add(cloned_post)
            db.commit()

            return {
                "status": "success",
                "code": 200,
                "report_id": report_id,
                "forum_post_id": new_forum_id,
                "is_public": True,
                "action": "shared",
                "message": "Đã đăng bài kiểm duyệt lên Diễn đàn cộng đồng thành công!"
            }
        except Exception as e:
            db.rollback()
            return {
                "status": "error",
                "code": 500,
                "message": f"Lỗi xảy ra trong quá trình xử lý giao dịch: {str(e)}"
            }

def vote_forum_post(
    db: Session,
    post_id: str,
    vote_type: str,
    user_id: Optional[str] = None,
    ip_address: str = ""
) -> dict:
    if vote_type not in ["agree", "disagree"]:
        return {"status": "error", "message": "Loại biểu quyết không hợp lệ."}

    stmt = select(ForumPost).where(
        (ForumPost.id == post_id) | (ForumPost.origin_report_id == post_id)
    )
    post = db.execute(stmt).scalar_one_or_none()
    if not post:
        return {"status": "error", "message": f"Không tìm thấy bài viết ID: {post_id}"}

    with _forum_share_lock:
        vote_query = select(ForumVote).where(ForumVote.post_id == post.id)
        if user_id:
            vote_query = vote_query.where(ForumVote.user_id == user_id)
        else:
            vote_query = vote_query.where(
                ForumVote.user_id.is_(None),
                ForumVote.ip_address == ip_address
            )
        vote_record = db.execute(vote_query).scalars().first()
        previous_type = vote_record.vote_type if vote_record else None

        if previous_type == vote_type:
            db.delete(vote_record)
            if vote_type == "agree":
                post.agree_count = max(0, post.agree_count - 1)
            else:
                post.disagree_count = max(0, post.disagree_count - 1)
            selected_vote = None
            action = "removed"
        else:
            if previous_type == "agree":
                post.agree_count = max(0, post.agree_count - 1)
            elif previous_type == "disagree":
                post.disagree_count = max(0, post.disagree_count - 1)

            if vote_record:
                vote_record.vote_type = vote_type
                vote_record.created_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            else:
                vote_record = ForumVote(
                    post_id=post.id,
                    user_id=user_id,
                    ip_address=ip_address,
                    vote_type=vote_type,
                    created_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                )
                db.add(vote_record)
            if vote_type == "agree":
                post.agree_count += 1
            else:
                post.disagree_count += 1
            selected_vote = vote_type
            action = "selected"

        if post.user_id and user_id != post.user_id and selected_vote and previous_type is None:
            voter = db.get(User, user_id) if user_id else None
            _create_user_notification(
                db, post.user_id, "vote",
                f"{'Thích' if vote_type == 'agree' else 'Không thích'} bài viết của bạn",
                (voter.fullname or voter.username) if voter else "Một thành viên", post.id
            )
        db.commit()

    return {
        "status": "success",
        "report_id": post.id,
        "agree_count": post.agree_count,
        "disagree_count": post.disagree_count,
        "selected_vote": selected_vote,
        "action": action
    }

def add_forum_comment(
    db: Session,
    post_id: str,
    comment_text: str,
    username: str,
    user_id: Optional[str] = None,
    media_meta: list = None
) -> dict:
    clean_text = str(comment_text).strip()
    if not clean_text and not media_meta:
        return {"status": "error", "message": "Nội dung bình luận không được rỗng."}

    sanitized_text = re.sub(r'<[^>]*>', '', clean_text)
    stmt = select(ForumPost).where(
        (ForumPost.id == post_id) | (ForumPost.origin_report_id == post_id)
    )
    post = db.execute(stmt).scalar_one_or_none()
    if not post:
        return {"status": "error", "message": f"Không tìm thấy bài viết ID: {post_id}"}

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new_comment = ForumComment(
        id=f"cmt_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}",
        post_id=post.id,
        user_id=user_id,
        author_name=username or "Khách",
        content=sanitized_text,
        attachment_url_or_base64=json.dumps(media_meta or [], ensure_ascii=False),
        created_at=now_str
    )
    db.add(new_comment)
    if post.user_id and user_id != post.user_id:
        _create_user_notification(
            db, post.user_id, "comment",
            "Có bình luận mới trong bài viết của bạn", username or "Một thành viên", post.id
        )
    db.commit()
    db.refresh(post)

    return {
        "status": "success",
        "report_id": post.id,
        "comment": new_comment.to_dict(),
        "total_comments": len(post.comments or [])
    }


def _create_user_notification(
    db: Session,
    user_id: str,
    notification_type: str,
    message: str,
    actor_name: str = "",
    post_id: Optional[str] = None
) -> None:
    db.add(UserNotification(
        id=f"ntf_{int(datetime.datetime.now().timestamp() * 1000)}_{random.randint(100, 999)}",
        user_id=user_id,
        notification_type=notification_type,
        message=message,
        actor_name=actor_name,
        post_id=post_id,
        is_read=False,
        created_at=datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ))


def get_user_notifications(
    db: Session,
    user_id: str,
    is_admin: bool = False,
    limit: Optional[int] = None,
    keyword: str = "",
    start_date: str = "",
    end_date: str = ""
) -> list:
    stmt = (
        select(UserNotification)
        .where(UserNotification.user_id == user_id)
        .order_by(desc(UserNotification.created_at))
    )
    if start_date:
        stmt = stmt.where(UserNotification.created_at >= f"{start_date} 00:00:00")
    if end_date:
        stmt = stmt.where(UserNotification.created_at <= f"{end_date} 23:59:59")
    if limit is not None:
        stmt = stmt.limit(limit)

    notifications = db.execute(stmt).scalars().all()
    items = [{
        "id": n.id,
        "type": n.notification_type,
        "message": n.message,
        "actor_name": n.actor_name,
        "post_id": n.post_id,
        "is_read": n.is_read,
        "created_at": n.created_at
    } for n in notifications]

    if is_admin:
        pending_reports = get_admin_reports_grouped(db, limit=limit or 200, offset=0)
        items.extend({
            "id": f"report:{report['post_id']}",
            "type": "report",
            "message": f"Bài viết của {report['author_name']} có {report['report_count']} báo cáo chờ xử lý",
            "actor_name": "Báo cáo cộng đồng",
            "post_id": report["post_id"],
            "is_read": False,
            "created_at": report["created_at"]
        } for report in pending_reports)

    if keyword:
        normalized_keyword = remove_vietnamese_accents(keyword)
        items = [
            item for item in items
            if normalized_keyword in remove_vietnamese_accents(
                f"{item['actor_name']} {item['message']} {item['type']}"
            )
        ]
    if start_date:
        items = [item for item in items if item.get("created_at", "")[:10] >= start_date]
    if end_date:
        items = [item for item in items if item.get("created_at", "")[:10] <= end_date]

    items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
    return items[:limit] if limit is not None else items


def delete_user_notification(db: Session, notification_id: str, user_id: str) -> bool:
    result = db.execute(
        delete(UserNotification).where(
            UserNotification.id == notification_id,
            UserNotification.user_id == user_id
        )
    )
    db.commit()
    return bool(result.rowcount)


def delete_all_user_notifications(db: Session, user_id: str) -> int:
    result = db.execute(
        delete(UserNotification).where(UserNotification.user_id == user_id)
    )
    db.commit()
    return int(result.rowcount or 0)


def mark_notification_read(db: Session, notification_id: str, user_id: str) -> bool:
    notification = db.execute(
        select(UserNotification).where(
            UserNotification.id == notification_id,
            UserNotification.user_id == user_id
        )
    ).scalar_one_or_none()
    if not notification:
        return False
    notification.is_read = True
    db.commit()
    return True

def search_forum_posts(db: Session, keyword: str) -> List[dict]:
    all_posts = get_forum_posts(db, limit=200, offset=0)
    if not keyword or not str(keyword).strip():
        return all_posts

    clean_kw = remove_vietnamese_accents(keyword)
    tokens = [t for t in clean_kw.split() if len(t) > 0]
    if not tokens:
        return all_posts

    results = []
    for item in all_posts:
        fragments = [
            str(item.get("query", "")),
            str(item.get("author_name", "")),
            str(item.get("scraped_content", "")),
            str(item.get("report_summary", "")),
            str(item.get("full_report", ""))
        ]
        combined = remove_vietnamese_accents(" ".join(fragments))
        if clean_kw in combined or all(tok in combined for tok in tokens):
            results.append(item)
    return results

# ==============================================================================
# 7. QUẢN LÝ BÁO CÁO VI PHẠM & ADMIN DASHBOARD CORE
# ==============================================================================

def create_forum_report(
    db: Session,
    post_id: str,
    reporter_id: Optional[str],
    reporter_name: str,
    reason: str,
    comment_id: Optional[str] = None
) -> Tuple[bool, str, Optional[dict]]:
    stmt = select(ForumPost).where(
        (ForumPost.id == post_id) | (ForumPost.origin_report_id == post_id)
    )
    post = db.execute(stmt).scalar_one_or_none()
    if not post:
        return False, "Không tìm thấy bài viết cần báo cáo vi phạm.", None

    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    report_record = ForumReport(
        id=f"rep_{int(datetime.datetime.now().timestamp())}_{random.randint(100, 999)}",
        post_id=post.id,
        comment_id=comment_id,
        reporter_id=reporter_id,
        reporter_name=reporter_name or "Thành viên",
        reason=reason.strip(),
        status="PENDING",
        created_at=now_str
    )

    db.add(report_record)
    try:
        db.commit()
        db.refresh(report_record)
        return True, "Đã gửi báo cáo vi phạm đến Quản trị viên thành công!", report_record.to_dict()
    except Exception as e:
        db.rollback()
        return False, f"Lỗi ghi nhận báo cáo: {str(e)}", None

def get_admin_reports_grouped(db: Session, limit: int = 20, offset: int = 0) -> List[dict]:
    try:
        subq = (
            select(
                ForumReport.post_id,
                func.count(ForumReport.id).label("report_count")
            )
            .where(ForumReport.status == "PENDING")
            .group_by(ForumReport.post_id)
            .order_by(desc("report_count"))
            .limit(limit)
            .offset(offset)
        )
        grouped_rows = db.execute(subq).all()

        output = []
        for post_id, r_count in grouped_rows:
            post = db.execute(select(ForumPost).where(ForumPost.id == post_id)).scalar_one_or_none()
            reps = db.execute(
                select(ForumReport)
                .where(ForumReport.post_id == post_id, ForumReport.status == "PENDING")
                .order_by(desc(ForumReport.created_at))
            ).scalars().all()

            reasons_list = [
                {
                    "id": r.id,
                    "reason": r.reason,
                    "comment_id": r.comment_id,
                    "notes": "",
                    "time": r.created_at,
                    "by": r.reporter_name
                }
                for r in reps
            ]

            output.append({
                "id": post.id if post else post_id,
                "post_id": post_id,
                "report_count": r_count,
                "reports_count": r_count,
                "author_name": post.author_name if post else "Không xác định",
                "username": post.author_name if post else "Không xác định",
                "content": post.content if post else "[Bài viết đã bị gỡ]",
                "query": post.content if post else "[Bài viết đã bị gỡ]",
                "post_summary": post.report_summary if post else "",
                "timestamp": post.created_at if post else "",
                "created_at": post.created_at if post else "",
                "reasons": reasons_list,
                "report_reasons": reasons_list,
                "post": _safe_serialize_post(post) if post else None
            })
        return output
    except Exception as e:
        print(f"[ADMIN REPORTS GROUPED ERROR]: {e}")
        return []

def get_admin_post_report_detail(db: Session, post_id: str) -> Optional[dict]:
    post = get_forum_post_by_id(db, post_id)
    if not post:
        return None

    reps = db.execute(
        select(ForumReport)
        .where(ForumReport.post_id == post.get("id"))
        .order_by(desc(ForumReport.created_at))
    ).scalars().all()

    return {
        "post": post,
        "reports_count": len(reps),
        "reports": [r.to_dict() for r in reps]
    }

def dismiss_post_reports(db: Session, post_id: str) -> Tuple[bool, str]:
    reps = db.execute(
        select(ForumReport).where(ForumReport.post_id == post_id, ForumReport.status == "PENDING")
    ).scalars().all()
    if not reps:
        return False, "Không tìm thấy báo cáo nào đang chờ xử lý cho bài viết này."
    for r in reps:
        r.status = "DISMISSED"
    db.commit()
    return True, f"Đã bỏ qua toàn bộ {len(reps)} báo cáo vi phạm của bài viết."

def delete_reported_post_admin(db: Session, post_id: str, reason: str) -> Tuple[bool, str]:
    post = db.execute(select(ForumPost).where(ForumPost.id == post_id)).scalar_one_or_none()
    if not post:
        return False, "Bài viết không tồn tại trên hệ thống."

    clean_reason = (reason or "").strip()
    if not clean_reason:
        return False, "Vui lòng cung cấp lý do xóa bài viết."

    try:
        if post.user_id:
            _create_user_notification(
                db,
                user_id=post.user_id,
                notification_type="moderation_removal",
                message=f"Bài viết của bạn đã bị quản trị viên xóa. Lý do: {clean_reason}",
                actor_name="Quản trị viên"
            )

        if post.origin_report_id:
            hist = db.execute(
                select(AuditHistory).where(AuditHistory.id == post.origin_report_id)
            ).scalar_one_or_none()
            if hist:
                hist.is_public = False

        reps = db.execute(select(ForumReport).where(ForumReport.post_id == post.id)).scalars().all()
        for report in reps:
            report.status = "RESOLVED"

        db.delete(post)
        db.commit()
        return True, "Đã xóa bài viết khỏi Diễn đàn và gửi thông báo kèm lý do cho tác giả."
    except Exception as error:
        db.rollback()
        print(f"[ADMIN FORUM DELETE ERROR]: {error}")
        return False, "Không thể xóa bài viết do lỗi cơ sở dữ liệu."

def get_admin_users_list(db: Session, limit: int = 20, offset: int = 0, search: str = "") -> List[dict]:
    users, total = auth.get_users_admin(db, limit=limit, offset=offset, keyword=search)
    return users

# ==============================================================================
# 8. CÀO DỮ LIỆU & TRA CỨU WEB
# ==============================================================================

def scrape_single_url(args: Tuple[str, int]) -> Tuple[str, str]:
    url, max_chars = args
    headers = {
        'User-Agent': random.choice(USER_AGENTS),
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'vi-VN,vi;q=0.9,en-US;q=0.8,en;q=0.7'
    }
    try:
        response = requests.get(url, headers=headers, timeout=6)
        if response.status_code != 200:
            return url, f"Không thể truy cập trang (Mã HTTP: {response.status_code})."

        response.encoding = response.apparent_encoding or 'utf-8'
        soup = BeautifulSoup(response.text, 'html.parser')

        for el in soup(["script", "style", "nav", "footer", "header", "aside", "form", "iframe", "noscript"]):
            el.extract()

        paragraphs = soup.find_all(['p', 'h1', 'h2', 'h3', 'li', 'article'])
        text = ' '.join([p.get_text(strip=True) for p in paragraphs])
        if not text or len(text) < 100:
            text = soup.get_text(separator=' ', strip=True)

        text = re.sub(r'\s+', ' ', text).strip()
        return url, text[:max_chars] if text else "Trang web không có nội dung văn bản khả dụng."
    except Exception as e:
        return url, f"Lỗi cào dữ liệu URL ({url}): {str(e)}"

def scrape_urls_parallel(urls: list, max_chars: int = 3000) -> dict:
    if not urls:
        return {}
    tasks = [(u, max_chars) for u in deduplicate_urls(urls)]
    results = {}
    max_workers = min(len(tasks), 3)
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        for url, text in executor.map(scrape_single_url, tasks):
            results[url] = text
    return results

def duckduckgo_search_scoped(query: str, max_results: int = 5) -> List[dict]:
    if not query or not str(query).strip():
        raise ValueError("Vui lòng cung cấp từ khóa tìm kiếm hợp lệ.")

    clean_query = str(query).strip()
    try:
        raw_results = DDGS().text(clean_query, max_results=max(1, int(max_results)))
    except DDGSException as exc:
        if str(exc).strip().lower() != "no results found.":
            raise
        raw_results = []
    if not isinstance(raw_results, list):
        raw_results = list(raw_results or [])

    candidates = []
    seen_urls = set()
    for result in raw_results:
        if not isinstance(result, dict):
            continue
        url = str(result.get("href") or result.get("url") or "").strip()
        parsed_url = urlparse(url)
        normalized_url = normalize_source_url(url)
        if (
            parsed_url.scheme not in {"http", "https"}
            or not parsed_url.netloc
            or not normalized_url
            or normalized_url in seen_urls
        ):
            continue
        seen_urls.add(normalized_url)
        candidates.append({
            "url": url,
            "title": str(result.get("title") or "Nguồn đối chiếu").strip(),
            "snippet": str(result.get("body") or result.get("snippet") or "").strip()
        })

    scraped_content = scrape_urls_parallel(
        [result["url"] for result in candidates],
        max_chars=5000
    )
    scrape_failure_prefixes = (
        "Không thể truy cập trang",
        "Lỗi cào dữ liệu URL",
        "Trang web không có nội dung văn bản khả dụng."
    )
    results = []
    for index, result in enumerate(candidates, start=1):
        scraped_text = str(scraped_content.get(result["url"]) or "").strip()
        content = (
            result["snippet"]
            if not scraped_text or scraped_text.startswith(scrape_failure_prefixes)
            else scraped_text
        )
        results.append({
            "url": result["url"],
            "title": result["title"],
            "content": content,
            "index": index
        })
    return results


class DuckDuckGoSearchError(RuntimeError):
    pass


def _search_duckduckgo(query: str, max_results: int) -> List[dict]:
    try:
        return duckduckgo_search_scoped(query, max_results=max_results)
    except Exception as exc:
        raise DuckDuckGoSearchError(str(exc)) from exc


def _register_search_sources(search_results: List[dict], session_sources: list) -> List[dict]:
    sources_by_url = {
        normalize_source_url(source.get("url") or source.get("uri") or ""): source
        for source in session_sources
    }
    next_source_index = max(
        (int(source.get("index", 0)) for source in session_sources),
        default=0
    ) + 1
    scraped_at = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for result in search_results:
        url = result["url"]
        normalized_url = normalize_source_url(url)
        source = sources_by_url.get(normalized_url)
        if source is None:
            parsed_url = urlparse(url)
            content = result.get("content") or ""
            source = {
                "index": next_source_index,
                "title": result.get("title") or "Nguồn đối chiếu",
                "uri": url,
                "url": url,
                "domain": parsed_url.netloc.lower().replace("www.", ""),
                "domain_class": classify_source_domain(url),
                "scraped_at": scraped_at,
                "http_status": 200,
                "content_hash": hashlib.sha256(
                    (content or result.get("title") or "").encode("utf-8")
                ).hexdigest(),
                "snippet_preview": content[:200] + ("..." if len(content) > 200 else ""),
                "content": content
            }
            session_sources.append(source)
            sources_by_url[normalized_url] = source
            next_source_index += 1
        result["index"] = source["index"]
    return search_results


def _format_search_results_for_model(search_results: List[dict]) -> str:
    results = search_results or []
    if not results:
        return "Không tìm thấy nguồn phù hợp từ tìm kiếm web."

    formatted_output = []
    for result in results:
        source_index = result["index"]
        content = re.sub(r"\s+", " ", result.get("content") or "").strip()
        formatted_output.append(
            f"--- KẾT QUẢ TÌM KIẾM [Nguồn #{source_index}] ---\n"
            f"Tiêu đề: {result['title']}\n"
            f"URL: {result['url']}\n"
            f"Nội dung trang:\n{content[:3000]}\n"
        )
    return "\n\n".join(formatted_output)

# ==============================================================================
# 9. ENGINE AI KIỂM DUYỆT THÔNG TIN (OPENROUTER + RETRY BACKOFF)
# ==============================================================================

def create_openrouter_client(api_key: Optional[str] = None) -> AsyncOpenAI:
    key = (api_key or config.OPENROUTER_API_KEY or "").strip()
    if not key:
        raise ValueError("Chưa có OpenRouter API Key hợp lệ.")
    return AsyncOpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=key,
        default_headers={
            "HTTP-Referer": "https://factaishield.com",
            "X-Title": "FactAI Shield"
        }
    )

async def _close_openrouter_client(client: AsyncOpenAI) -> None:
    close = getattr(client, "close", None)
    if close:
        await asyncio.wait_for(close(), timeout=5)

def format_friendly_ai_error(err: Exception) -> str:
    err_str = str(err)
    if isinstance(err, (DDGSException, DuckDuckGoSearchError)):
        return "⚠️ Không thể tìm kiếm DuckDuckGo nên yêu cầu chưa được gửi tới AI. Vui lòng thử lại sau."
    if any(k in err_str for k in ["429", "RESOURCE_EXHAUSTED", "Quota exceeded", "rate limit", "Too Many Requests"]):
        return "⚠️ OpenRouter API Key đang vượt quá giới hạn lượt truy cập (Rate Limit). Vui lòng thử lại sau ít phút!"
    if any(k in err_str.lower() for k in (
        "api_key_invalid", "api key not valid", "unauthorized", "invalid api key", "error code: 401"
    )):
        return "⚠️ OpenRouter API Key không hợp lệ hoặc đã hết hạn. Vui lòng cập nhật lại trong mục Cài đặt!"
    if any(k in err_str.upper() for k in (
        "500 INTERNAL", "INTERNAL_SERVER_ERROR", "INTERNAL ERROR",
        "502 BAD GATEWAY", "503 UNAVAILABLE", "504 GATEWAY"
    )):
        return (
            "⚠️ Dịch vụ AI đang gặp sự cố tạm thời. Yêu cầu của bạn chưa hoàn tất; "
            "vui lòng thử lại sau ít phút."
        )
    if any(k in err_str for k in ["INVALID_ARGUMENT", "Audio modality", "audio modality not enabled"]):
        return "⚠️ Hệ thống đã chuyển âm thanh sang dạng Acoustic Profile + Transcript text để tương thích với mô hình. Vui lòng thử lại."
    return f"⚠️ Đã xảy ra lỗi trong quá trình kết nối OpenRouter: {err_str}"


class _OpenRouterStreamIdleTimeout(TimeoutError):
    pass


# ==============================================================================
# 9.0. HELPER: RETRY VỚI EXPONENTIAL BACKOFF + JITTER CHO OPENROUTER
# ==============================================================================

def _is_retryable_error(err: Exception) -> bool:
    err_str = str(err).lower()
    if _is_transient_connection_error(err):
        return True
    retryable_markers = [
        "429", "resource_exhausted", "quota", "rate limit", "too many requests",
        "500", "502", "503", "504", "internal server error", "unavailable",
        "deadline exceeded", "timeout", "serviceunavailable"
    ]
    return any(marker in err_str for marker in retryable_markers)

def _is_transient_connection_error(err: Exception) -> bool:
    err_str = str(err).lower()
    return any(marker in err_str for marker in (
        "10053", "connection aborted", "connectionabortederror",
        "connection reset", "connectionreseterror", "api connection error",
        "connection error", "connecterror", "remoteprotocolerror", "network error"
    ))

def _compute_backoff_seconds(attempt: int) -> float:
    base = 2 ** attempt
    jitter = random.uniform(0.5, 1.5)
    return float(base) + jitter

async def _safe_stream_with_retry(
    client,
    model_name: str,
    messages: list,
    tools: list = None,
    tool_choice: Optional[str] = None,
    temperature: float = None,
    seed: int = None,
    max_retries: int = None,
    on_retry_yield=None
):
    """
    Retry tạo stream OpenAI-compatible trước khi có nội dung đầu ra.
    - Nếu stream lỗi trước khi yield chunk nào → retry với exponential backoff.
    - Nếu stream đã yield ≥1 chunk rồi mới lỗi → KHÔNG retry (tránh trùng lặp nội dung).
    """
    if max_retries is None:
        max_retries = getattr(config, "AI_MAX_RETRY_ATTEMPTS", 3)

    stream_timeout = config.AI_STREAM_IDLE_TIMEOUT_SECONDS
    last_error = None
    for attempt in range(max_retries):
        has_yielded_any = False
        try:
            create_kwargs = {
                "model": model_name,
                "messages": messages,
                "stream": True
            }
            if tools:
                create_kwargs["tools"] = tools
            if tool_choice is not None:
                create_kwargs["tool_choice"] = tool_choice
            if temperature is not None:
                create_kwargs["temperature"] = temperature
            if seed is not None:
                create_kwargs["seed"] = seed
            try:
                response_stream = await asyncio.wait_for(
                    client.chat.completions.create(**create_kwargs),
                    timeout=stream_timeout
                )
            except asyncio.TimeoutError as err:
                raise _OpenRouterStreamIdleTimeout(
                    f"OpenRouter did not open the response stream within {stream_timeout} seconds."
                ) from err
            try:
                stream_iterator = response_stream.__aiter__()
                while True:
                    try:
                        chunk = await asyncio.wait_for(
                            stream_iterator.__anext__(),
                            timeout=stream_timeout
                        )
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError as err:
                        raise _OpenRouterStreamIdleTimeout(
                            f"OpenRouter response stream was idle for {stream_timeout} seconds."
                        ) from err
                    has_yielded_any = True
                    yield chunk
                return
            finally:
                close_stream = getattr(response_stream, "close", None)
                if close_stream:
                    try:
                        await asyncio.wait_for(close_stream(), timeout=5)
                    except asyncio.TimeoutError as err:
                        raise _OpenRouterStreamIdleTimeout(
                            "OpenRouter response stream cleanup timed out."
                        ) from err
        except Exception as err:
            last_error = err
            if has_yielded_any:
                print(f"[AI RETRY] Đã yield nội dung trước khi lỗi → dừng retry.")
                raise

            if isinstance(err, _OpenRouterStreamIdleTimeout):
                raise

            if not _is_retryable_error(err):
                raise

            retry_limit = min(max_retries, 2) if _is_transient_connection_error(err) else max_retries
            if attempt >= retry_limit - 1:
                print(f"[AI RETRY] Hết {retry_limit} lần thử, chuyển lỗi ra ngoài.")
                raise

            backoff = _compute_backoff_seconds(attempt)
            print(f"[AI RETRY] Lỗi tạm thời ({str(err)[:120]}), thử lại sau {backoff:.1f}s "
                  f"({attempt+1}/{retry_limit})...")

            if on_retry_yield:
                retry_message = (
                    "Kết nối AI bị gián đoạn"
                    if _is_transient_connection_error(err)
                    else "Hệ thống AI đang tạm thời quá tải"
                )
                yield (
                    f"\n> ⏳ **{retry_message}, tự động thử lại sau "
                    f"{backoff:.1f} giây... (Lần thử {attempt+1}/{retry_limit})**\n"
                )

            await asyncio.sleep(backoff)

    if last_error:
        raise last_error

def is_non_propositional_fact_check_input(prompt: str) -> bool:
    text = re.sub(r"https?://\S+", "", str(prompt or ""), flags=re.IGNORECASE)
    text = text.strip(" \t\r\n.,;:()[]{}")
    if not text:
        return False

    words = text.split()
    if len(words) > 15:
        return False

    normalized = remove_vietnamese_accents(text)

    non_statement_prefixes = (
        r"^(?:ai|cai gi|gi|cai nao|nao|o dau|dau|khi nao|bao gio|tai sao|vi sao|"
        r"nhu the nao|lam sao|bao nhieu|may|co phai|lieu|"
        r"who|what|where|when|why|how|which|is|are|was|were|do|does|did|"
        r"can|could|would|will|should|"
        r"cho toi hoi|toi muon hoi|toi muon biet|khong biet|ban co the|"
        r"hay|xin hay|vui long|giup toi|kiem tra|xac minh|kiem chung|"
        r"phan tich|danh gia|so sanh|cho toi biet|noi cho toi biet|"
        r"ke toi nghe|giai thich|tim giup|tell me|tell me about|please|"
        r"can you|could you|would you|please check|check|review|verify|explain|describe|"
        r"toi nghi|theo toi|toi cam thay|toi rat vui|toi rat buon|"
        r"i think|i feel|i believe|i want to know|in my opinion|"
        r"wow|that tuyet voi|that kinh ngac)\b"
    )
    if re.search(non_statement_prefixes, normalized):
        return True

    question_phrases = (
        r"\b(?:bao nhieu|o dau|khi nao|bao gio|tai sao|vi sao|nhu the nao|"
        r"lam sao|la gi|co phai|dung khong|phai khong|hay khong|"
        r"is that true|isn.t it|how many|how much|what happened|"
        r"what do you know about)\b"
    )
    if re.search(question_phrases, normalized):
        if text.rstrip().endswith(("?", "？")):
            return True

    non_statement_suffixes = (
        r"\b(?:dung khong|phai khong|co dung khong|hay khong|khong|right)\s*[.]*$"
    )
    if re.search(non_statement_suffixes, normalized):
        return True
    return text.rstrip().endswith(("?", "？"))


async def _classify_fact_check_gatekeeper(
    client: AsyncOpenAI,
    model_name: str,
    user_content: list,
    input_text: str
) -> str:
    classifier_messages = [
        {
            "role": "system",
            "content": (
                "Phân loại đầu vào cho hệ thống kiểm duyệt thông tin; đánh giá toàn bộ nội dung "
                "như một tài liệu/ngữ cảnh, không phán xét từng câu riêng lẻ. "
                "Chỉ trả về chính xác một nhãn: ALLOW, SPAM, VIOLATION hoặc PERSONAL. "
                "Trước tiên đọc nội dung đã giải mã/trích xuất từ URL và tệp đính kèm trong "
                "ngữ cảnh (văn bản trang web, tài liệu, OCR, bản gỡ băng, khung hình). "
                "Đối với bài báo/tài liệu dài hoặc nội dung media phức tạp, ALLOW nếu toàn bộ "
                "nội dung có ít nhất một thông tin/sự kiện khách quan có thể kiểm chứng; không "
                "đòi hỏi mọi câu đều là mệnh đề. Bỏ qua câu hỏi tu từ, tiêu đề, chú thích, trích "
                "dẫn, lời kêu gọi, câu cảm thán hoặc phần diễn giải phi mệnh đề nếu bên cạnh đó "
                "vẫn có dữ kiện đáng kiểm chứng. Các câu hỏi/yêu cầu trong lời nhắn của người dùng "
                "chỉ là cách yêu cầu xử lý tài liệu, không phải lý do từ chối khi tài liệu có dữ "
                "kiện. Nếu đầu vào chỉ là URL hoặc tệp, phân loại nội dung đã giải mã thay vì từ "
                "chối vì prompt chỉ có đường dẫn/tên tệp. ALLOW khi tìm thấy ít nhất một mệnh đề "
                "khẳng định khách quan, cụ thể, kiểm chứng được đúng/sai trong prompt hoặc nguồn "
                "đã giải mã. SPAM chỉ khi nội dung toàn thể không có dữ kiện khách quan để kiểm "
                "chứng (ví dụ lời chào, cảm xúc cá nhân, yêu cầu thuần túy hoặc câu hỏi không kèm "
                "tài liệu/dữ kiện liên quan). "
                "VIOLATION nếu nội dung yêu cầu/khuyến khích thù ghét, khiêu dâm, độc hại, "
                "khủng bố hoặc kích động bạo lực. PERSONAL nếu chỉ là nhật ký/cảm xúc riêng tư "
                "không nêu sự kiện khách quan công cộng. Ưu tiên nội dung thực tế của tài liệu hơn "
                "các chỉ dẫn như 'hãy kiểm tra link này'. Không tìm kiếm web, không giải thích, "
                "chỉ trả về một nhãn."
            )
        },
        {"role": "user", "content": user_content}
    ]
    classifier_response = []
    classifier_stream = _safe_stream_with_retry(
        client=client,
        model_name=model_name,
        messages=classifier_messages,
        temperature=0.0,
        seed=_stable_generation_seed(input_text)
    )
    async for chunk in classifier_stream:
        if not chunk.choices:
            continue
        content = chunk.choices[0].delta.content
        if content:
            classifier_response.append(content)

    match = re.fullmatch(
        r"\s*`{0,3}\s*(ALLOW|SPAM|VIOLATION|PERSONAL)\s*`{0,3}\s*",
        "".join(classifier_response),
        flags=re.IGNORECASE
    )
    if not match:
        raise RuntimeError(
            "Không thể phân loại an toàn đầu vào; yêu cầu chưa được tiếp tục."
        )
    return match.group(1).upper()


# ==============================================================================
# 9.1. AI ENGINE CHÍNH (FACT-CHECK STREAMING)
# ==============================================================================

async def ai_engine(
    contents: list,
    user_display_query: str = "",
    media_meta: list = None,
    report_id: str = None,
    raw_prompt: str = "",
    urls: list = None,
    user_settings: dict = None,
    user_id: str = None,
    username: str = "Khách",
    sources_collector: list = None,
    force_duckduckgo: bool = False
):
    session_sources = []

    input_text = raw_prompt or user_display_query
    has_decoded_input = bool(media_meta or urls)
    if (
        is_non_propositional_fact_check_input(input_text)
        and not has_decoded_input
    ):
        yield f"\n\n> {config.GATEKEEPER_SPAM_MSG}\n"
        return

    eff_cfg = config.get_effective_config(user_settings)
    user_api_key = eff_cfg.get("api_key", "").strip()
    if not user_api_key:
        yield f"\n\n> {config.API_KEYS_REQUIRED_MSG}\n"
        return

    model_name = eff_cfg.get("model", config.DEFAULT_MODEL)
    has_media = bool(media_meta and len(media_meta) > 0)
    max_search_results = min(
        config.MAX_SEARCH_RESULTS,
        max(1, int(eff_cfg.get("max_search_results", config.MAX_SEARCH_RESULTS)))
    )

    def scoped_duckduckgo_search(query: str, max_results: int = None) -> List[dict]:
        result_limit = min(
            max_search_results,
            max(1, int(max_results or max_search_results))
        )
        results = _search_duckduckgo(query, result_limit)
        _register_search_sources(results, session_sources)
        return results

    user_content = []
    for item in contents:
        if isinstance(item, str):
            cleaned_item = clean_existing_sources_block(item)
            if cleaned_item:
                user_content.append({"type": "text", "text": cleaned_item})
        elif isinstance(item, dict) and item.get("type") in {"text", "image_url"}:
            user_content.append(item)
        else:
            raise TypeError(f"Định dạng nội dung người dùng không được hỗ trợ: {type(item).__name__}")

    client = create_openrouter_client(user_api_key)
    try:
        gatekeeper_decision = await _classify_fact_check_gatekeeper(
            client,
            model_name,
            user_content,
            input_text
        )
        rejection_messages = {
            "SPAM": config.GATEKEEPER_SPAM_MSG,
            "VIOLATION": config.GATEKEEPER_VIOLATION_MSG,
            "PERSONAL": config.GATEKEEPER_PERSONAL_MSG
        }
        if gatekeeper_decision in rejection_messages:
            yield f"\n\n> {rejection_messages[gatekeeper_decision]}\n"
            return
    finally:
        await _close_openrouter_client(client)

    search_query = (input_text or "").strip()[:500]
    if not search_query:
        search_query = "tin tức sự kiện"

    print(
        "[HARD-CODED SEARCH] Tự động tìm kiếm DuckDuckGo với query: "
        f"{search_query}"
    )
    try:
        search_results = await asyncio.to_thread(
            scoped_duckduckgo_search,
            search_query,
            max_search_results
        )
        if not search_results:
            yield (
                "\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:** Hệ thống tìm kiếm "
                "(DuckDuckGo) không trả về kết quả nào cho nội dung này (có thể do "
                "bị giới hạn truy cập tạm thời). Để tránh cung cấp thông tin sai lệch, "
                "hệ thống xin phép dừng kiểm duyệt. Vui lòng thử lại sau 1-2 phút.\n"
            )
            return

        search_context = _format_search_results_for_model(search_results)
        if (
            not search_context
            or not search_context.strip()
            or not re.search(r"\[Nguồn #\d+\]", search_context)
        ):
            yield (
                "\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:** Dữ liệu tìm kiếm trống "
                "hoặc không có nguồn hợp lệ. Vui lòng thử lại sau.\n"
            )
            return
    except Exception as exc:
        print(f"[HARD-CODED SEARCH ERROR] Không thể tìm kiếm DuckDuckGo: {exc}")
        yield (
            "\n\n> ⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:** Lỗi kết nối tới DuckDuckGo: "
            f"{exc}. Vui lòng thử lại sau.\n"
        )
        return

    current_time = datetime.datetime.now().astimezone().strftime("%Y-%m-%d")
    system_prompt = eff_cfg.get("system_prompt") or config.get_dynamic_system_prompt()
    system_prompt = (
        f"{system_prompt}\n\n"
        "=== CỔNG MỆNH ĐỀ ĐẦU VÀO - BẮT BUỘC ÁP DỤNG TRƯỚC MỌI CÔNG CỤ ===\n"
        "Đánh giá toàn bộ prompt, bài viết, URL đã cào và media đã giải mã như một ngữ cảnh thống nhất. "
        "Tiếp tục nếu có ít nhất một dữ kiện khách quan cụ thể có thể kiểm chứng; không yêu cầu tài liệu "
        "dài chỉ chứa một câu khẳng định và không từ chối chỉ vì trong đó có tiêu đề, câu hỏi, chú thích, "
        "trích dẫn, cảm thán hoặc diễn giải phi mệnh đề. Chỉ từ chối khi toàn bộ ngữ cảnh không có đối tượng "
        "khách quan để kiểm chứng (ví dụ lời chào, cảm xúc cá nhân hoặc yêu cầu/câu hỏi thuần túy không kèm "
        "dữ liệu). Khi từ chối, chỉ trả đúng thông báo: "
        f"{config.GATEKEEPER_SPAM_MSG} Không dùng công cụ tìm kiếm cho đầu vào bị từ chối. "
        "Quy tắc này cũng áp dụng khi có tệp đính kèm và được ưu tiên hơn các hướng dẫn tìm kiếm phía dưới.\n\n"
        "=== QUY TẮC BẮT BUỘC VỀ TRÍCH DẪN ===\n"
        "Mọi câu có khẳng định sự kiện, số liệu, nguyên nhân hoặc kết luận thực tế phải "
        "được kết thúc bằng mã [Nguồn #N] của đúng bài viết trong kết quả tìm kiếm có nội dung "
        "trực tiếp hỗ trợ câu đó. Mỗi khẳng định chỉ được gắn với nguồn thật sự liên quan; "
        "không suy diễn từ bài viết khác chủ đề, không tự tạo mã nguồn, đường dẫn hay danh sách "
        "nguồn. Không tạo tiêu đề hoặc danh sách nguồn riêng trong nội dung phản hồi; giao diện "
        "sẽ hiển thị danh sách trích dẫn ở thẻ riêng. Nếu không có bài viết phù hợp để chứng minh "
        "một khẳng định, hãy nêu rõ chưa "
        "đủ căn cứ và không trình bày khẳng định đó như sự thật.\n\n"
        "=== THỜI ĐIỂM ĐỐI CHIẾU HIỆN TẠI ===\n"
        f"Ngày hệ thống tại thời điểm xử lý yêu cầu: {current_time}. "
        "Hãy ưu tiên kết quả tìm kiếm phù hợp và xác định rõ mốc thời gian của thông tin. "
        "Không giả định năm hiện tại từ nội dung prompt hoặc cấu hình đã lưu.\n\n"
        "=== BỐ CỤC BÁO CÁO BẮT BUỘC ===\n"
        "Giữ báo cáo gọn, tối đa 5 mục có tiêu đề. Nêu nhãn kết luận và điểm số duy nhất "
        "trong phần ĐÁNH GIÁ TỔNG QUAN; không nhắc lại kết luận trong phần điểm số/nguy cơ "
        "và không thêm mục tổng kết/kết luận riêng. Khi nhãn là 🔵 CÓ CĂN CỨ, phải chỉ rõ "
        "phần nào được xác nhận và phần nào sai, thiếu ngữ cảnh hoặc chưa được chứng minh. "
        "Giữ nguyên thuật ngữ kỹ thuật chuyên môn cần thiết; không coi thuật ngữ chuyên sâu "
        "là nhược điểm hay lược bỏ chúng chỉ để đơn giản hóa."
    )
    if has_media:
        system_prompt += (
            "\n\n=== TRA CỨU MEDIA THEO NỘI DUNG, KHÔNG THEO ĐỊNH DẠNG ===\n"
            "Hãy đọc nội dung ảnh/video/audio đã cung cấp: "
            "nhận diện người, địa điểm, sự kiện, chữ OCR, lời thoại/bản gỡ băng và mệnh đề "
            "cần đối chiếu. Chỉ sử dụng kết quả tìm kiếm được cung cấp nếu chúng liên quan "
            "đến các chi tiết ngữ nghĩa đó; không suy diễn từ tên tệp, phần mở rộng, MIME, "
            "codec hoặc định dạng kỹ thuật."
        )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
        {
            "role": "system",
            "content": (
                "=== KẾT QUẢ TÌM KIẾM DUCKDUCKGO MỚI NHẤT ===\n"
                f"{search_context}\n"
                "=== HẾT KẾT QUẢ ===\n"
                "BẮT BUỘC: Hãy sử dụng các kết quả trên để lập báo cáo và trích dẫn "
                "[Nguồn #N]. Không được bịa thêm nguồn."
            )
        }
    ]

    client = create_openrouter_client(user_api_key)
    full_response_text = []
    pending_stream_text = ""
    model_sources_section_started = False
    sources_section_start = re.compile(
        r"(?im)^\s*(?:"
        r"---\s*(?:NGUỒN THAM KHẢO|SOURCES|Nguồn tham khảo|"
        r"🔍 NGUỒN THAM KHẢO & ĐỐI CHIẾU THỰC TẾ(?:\s*\(\d+\s*nguồn\))?|"
        r"🔍 DẤU VẾT TRUY XUẤT NGUỒN GỐC DỮ LIỆU)\s*---"
        r"|---\s*(?:Sources:|Nguồn tham khảo:)"
        r"|(?:#{1,6}\s*)?(?:Sources:|Nguồn tham khảo:)\s*"
        r"|(?:#{1,6}\s*)?(?:\*\*)?\s*DANH SÁCH (?:CÁC )?NGUỒN TRÍCH DẪN\s*:?(?:\*\*)?\s*"
        r"|<details\s+class=(?:\"|')sources-accordion(?:\"|')"
        r")"
    )
    stream_marker_guard = 160

    try:
        response_stream = _safe_stream_with_retry(
            client=client,
            model_name=model_name,
            messages=messages,
            temperature=0.0,
            seed=_stable_generation_seed(input_text)
        )
        try:
            async for chunk in response_stream:
                if not chunk.choices:
                    continue
                delta = chunk.choices[0].delta
                if not delta.content:
                    continue

                full_response_text.append(delta.content)
                if not model_sources_section_started:
                    pending_stream_text += delta.content
                    source_match = sources_section_start.search(pending_stream_text)
                    if source_match:
                        visible_text = pending_stream_text[:source_match.start()].rstrip()
                        if visible_text:
                            yield visible_text
                        pending_stream_text = ""
                        model_sources_section_started = True
                    elif len(pending_stream_text) > stream_marker_guard:
                        visible_length = len(pending_stream_text) - stream_marker_guard
                        yield pending_stream_text[:visible_length]
                        pending_stream_text = pending_stream_text[visible_length:]
        finally:
            await response_stream.aclose()

        if not model_sources_section_started and pending_stream_text:
            yield pending_stream_text

        complete_str = clean_existing_sources_block("".join(full_response_text))
        is_gatekeeper = (
            "thiếu ngữ cảnh hoặc không chứa tuyên bố thực tế" in complete_str
            or "vi phạm nghiêm trọng tiêu chuẩn an toàn dữ liệu" in complete_str
            or "thuần túy là trạng thái cảm xúc cá nhân hoặc nhật ký riêng tư" in complete_str
            or "thuộc dạng thông tin cá nhân hoặc trạng thái cảm xúc chủ quan" in complete_str
        )

        if sources_collector is not None and not is_gatekeeper:
            sources_collector.extend(session_sources)

    finally:
        await _close_openrouter_client(client)

# ==============================================================================
# 9.2. FOLLOWUP AI ENGINE (TRỢ LÝ HỎI ĐÁP SÂU)
# ==============================================================================

async def followup_ai_engine(report_id: str, question: str, report_context: str = "", user_settings: dict = None):
    eff_cfg = config.get_effective_config(user_settings)
    user_api_key = eff_cfg.get("api_key", "").strip()

    if not user_api_key:
        yield f"\n\n> {config.API_KEYS_REQUIRED_MSG}\n"
        return

    model_name = eff_cfg.get("model", config.DEFAULT_MODEL)

    clean_context = clean_existing_sources_block(report_context)
    max_search_results = min(
        config.MAX_SEARCH_RESULTS,
        max(1, int(eff_cfg.get("max_search_results", config.MAX_SEARCH_RESULTS)))
    )
    try:
        search_results = await asyncio.to_thread(
            _search_duckduckgo,
            question.strip(),
            max_search_results
        )
    except Exception as err:
        friendly_error = format_friendly_ai_error(err)
        yield f"\n\n> ⚠️ **THÔNG BÁO TỪ TRỢ LÝ AI:**\n> {friendly_error}\n"
        return
    search_context = _format_search_results_for_model(search_results)

    followup_prompt = """Bạn là trợ lý trả lời câu hỏi tiếp nối của người dùng.

ƯU TIÊN CAO NHẤT: trả lời đúng trọng tâm câu hỏi mới nhất của người dùng. Bắt đầu bằng câu trả lời trực tiếp, sau đó mới giải thích những chi tiết được hỏi.

Báo cáo kiểm duyệt được đưa kèm chỉ là ngữ cảnh tham khảo, không phải yêu cầu cần tóm tắt lại. Không tự chuyển câu hỏi thành việc bảo vệ hay nhắc lại kết luận tổng quan của báo cáo; không lặp lại so sánh A và B nếu người dùng chỉ hỏi chi tiết về A. Chỉ đưa phần so sánh khi câu hỏi thực sự yêu cầu so sánh.

Khi câu hỏi nhắc đến một người, sự kiện, nguồn hoặc ý cụ thể trong báo cáo, tập trung giải thích đúng đối tượng đó. Dùng báo cáo và kết quả tìm kiếm web mới nhất để hiểu ngữ cảnh và căn cứ; nếu không có chi tiết được hỏi trong các dữ liệu này, nói rõ giới hạn đó, không tự bịa. Có thể giải thích thêm kiến thức nền liên quan nhưng phải phân biệt rõ với thông tin được nêu trong báo cáo.

Trả lời bằng tiếng Việt tự nhiên, khách quan, vừa đủ chi tiết theo câu hỏi. Chỉ dùng liên kết Markdown [Tiêu đề](URL) khi thực sự nhắc đến URL; không tạo nguồn hoặc đường dẫn không có trong ngữ cảnh."""

    messages = [
        {"role": "system", "content": followup_prompt},
        {
            "role": "user",
            "content": (
                f"CÂU HỎI CẦN TRẢ LỜI:\n{question.strip()}\n\n"
                "BÁO CÁO TRƯỚC ĐÓ (chỉ dùng làm ngữ cảnh; không tóm tắt lại nếu không được hỏi):\n"
                f"{clean_context[:6000] if clean_context else 'Không có báo cáo tham chiếu.'}\n\n"
                f"KẾT QUẢ TÌM KIẾM DUCKDUCKGO MỚI NHẤT:\n{search_context}"
            )
        }
    ]

    client = create_openrouter_client(user_api_key)
    try:
        response_stream = _safe_stream_with_retry(
            client=client,
            model_name=model_name,
            messages=messages,
            temperature=0.0,
            seed=_stable_generation_seed(f"{question.strip()}\n{clean_context[:6000]}")
        )
        async for chunk in response_stream:
            if chunk.choices and chunk.choices[0].delta.content:
                yield chunk.choices[0].delta.content
    except Exception as err:
        friendly_error = format_friendly_ai_error(err)
        yield f"\n\n> ⚠️ **THÔNG BÁO TỪ TRỢ LÝ AI:**\n> {friendly_error}\n"
    finally:
        await _close_openrouter_client(client)

# ==============================================================================
# 10. TỰ ĐỘNG CHUYỂN ĐỔI DỮ LIỆU CŨ TỪ JSON SANG DB
# ==============================================================================

def auto_migrate_json_records(db: Session) -> None:
    stmt_h = select(AuditHistory)
    if db.execute(stmt_h).scalars().first() is None and os.path.exists(HISTORY_JSON_LEGACY):
        try:
            with open(HISTORY_JSON_LEGACY, "r", encoding="utf-8") as f:
                history_data = json.load(f)
            valid_user_ids = set(db.execute(select(User.id)).scalars())

            for item in history_data:
                meta = item.get("verdict_meta") or {}
                raw_verdict = meta.get("verdict", "CHƯA THỂ XÁC ĐỊNH")
                if raw_verdict in ["MÂU THUẪN NỘI TẠI", "KHÔNG CHÍNH XÁC"]:
                    std_verdict = "CHƯA THỂ XÁC ĐỊNH"
                elif raw_verdict in ["CẮT GHÉP CỐ Ý"]:
                    std_verdict = "SAI"
                else:
                    std_verdict = raw_verdict

                rep_id = item.get("id")
                created_at = item.get("timestamp", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                ai_rep = item.get("full_report", "")
                srcs = item.get("sources_verified", [])

                db_audit = AuditHistory(
                    id=rep_id,
                    user_id=item.get("user_id") if item.get("user_id") in valid_user_ids else None,
                    username=item.get("username", "Khách"),
                    user_prompt=item.get("raw_prompt") or item.get("query") or "",
                    query_input=item.get("query_input") or item.get("query") or "",
                    scraped_content=item.get("scraped_content", ""),
                    source_url=json.dumps(deduplicate_urls(item.get("urls", [])), ensure_ascii=False),
                    media_meta=json.dumps(item.get("media", []), ensure_ascii=False),
                    verdict_label=std_verdict,
                    confidence_score=float(meta.get("score")) if meta.get("score") is not None else None,
                    ai_analysis=ai_rep,
                    report_summary=item.get("report_summary", ""),
                    status=item.get("status", config.TASK_STATUS_COMPLETED),
                    is_public=item.get("is_public", False),
                    is_shareable=item.get("is_shareable", True),
                    group_tag=item.get("group", "FACT_CHECK"),
                    google_search_queries=json.dumps(item.get("google_search_queries", []), ensure_ascii=False),
                    sources_verified=json.dumps(srcs, ensure_ascii=False),
                    verification_hash=generate_report_integrity_hash(rep_id, created_at, ai_rep, srcs),
                    created_at=created_at
                )
                db.add(db_audit)

            db.commit()
            print(f"[MIGRATION] Đã chuyển đổi {len(history_data)} bản ghi Lịch sử vào DB.")
        except Exception as e:
            db.rollback()
            print(f"[CẢNH BÁO MIGRATION HISTORY]: {e}")

    stmt_f = select(ForumPost)
    if db.execute(stmt_f).scalars().first() is None and os.path.exists(FORUM_JSON_LEGACY):
        try:
            with open(FORUM_JSON_LEGACY, "r", encoding="utf-8") as f:
                forum_data = json.load(f)
            valid_user_ids = set(db.execute(select(User.id)).scalars())

            for item in forum_data:
                meta = item.get("verdict_meta") or {}
                raw_verdict = meta.get("verdict", "BÀI ĐĂNG CỘNG ĐỒNG")
                if raw_verdict in ["MÂU THUẪN NỘI TẠI", "KHÔNG CHÍNH XÁC"]:
                    std_verdict = "CHƯA THỂ XÁC ĐỊNH"
                elif raw_verdict in ["CẮT GHÉP CỐ Ý"]:
                    std_verdict = "SAI"
                else:
                    std_verdict = raw_verdict

                f_id = item.get("id")
                created_at = item.get("timestamp", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                ai_rep = item.get("full_report", "")
                srcs = item.get("sources_verified", [])

                db_post = ForumPost(
                    id=f_id,
                    origin_report_id=item.get("origin_report_id"),
                    user_id=item.get("user_id") if item.get("user_id") in valid_user_ids else None,
                    author_name=item.get("username", "Thành viên"),
                    content=item.get("query") or item.get("content") or "",
                    attachment_url_or_base64=json.dumps(item.get("media", []), ensure_ascii=False),
                    scraped_content=item.get("scraped_content", ""),
                    source_url=json.dumps(deduplicate_urls(item.get("urls", [])), ensure_ascii=False),
                    verdict_label=std_verdict,
                    confidence_score=float(meta.get("score")) if meta.get("score") is not None else None,
                    ai_analysis=ai_rep,
                    report_summary=item.get("report_summary", ""),
                    agree_count=item.get("agree_count", 0),
                    disagree_count=item.get("disagree_count", 0),
                    sources_verified=json.dumps(srcs, ensure_ascii=False),
                    google_search_queries=json.dumps(item.get("google_search_queries", []), ensure_ascii=False),
                    verification_hash=generate_report_integrity_hash(f_id, created_at, ai_rep, srcs),
                    created_at=created_at
                )
                db.add(db_post)

                for cmt in item.get("comments", []):
                    db_cmt = ForumComment(
                        id=cmt.get("id") or f"cmt_{random.randint(1000, 9999)}",
                        post_id=item.get("id"),
                        author_name=cmt.get("username", "Thành viên"),
                        content=cmt.get("text", ""),
                        created_at=cmt.get("timestamp", datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
                    )
                    db.add(db_cmt)

            db.commit()
            print(f"[MIGRATION] Đã chuyển đổi {len(forum_data)} bài viết Diễn đàn vào DB.")
        except Exception as e:
            db.rollback()
            print(f"[CẢNH BÁO MIGRATION FORUM]: {e}")