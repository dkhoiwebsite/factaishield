/* ==============================================================================
   FACTAI SHIELD - CLIENT-SIDE JAVASCRIPT ENGINE (v4.0 FULL)
   TÍCH HỢP: AI LIFECYCLE SYNC + MULTI-SESSION + GLOBAL AI LOCK + STREAMING
   VẤN ĐỀ 2: REGENERATE STATE RESET
   VẤN ĐỀ 4: STOP GENERATION HANDLER + LIFECYCLE SYNC
   ============================================================================== */

/* ==============================================================================
   2. GLOBAL STATE REPOSITORY
   ============================================================================== */
let attachedFiles = [];
let attachedUrls = [];
window.__pastedImages = window.__pastedImages || [];
let videoStream = null;
let cameraCaptureTarget = 'prompt';
let currentLimits = {
    max_prompt_words: 3500,
    max_files: 5,
    max_url_words: 3500,
    max_file_words: 6000
};
let contextDraft = null;
let contextDraftSessionId = null;
let contextDraftOriginalPreviewUrls = [];
window.syncClientLimits = settings => {
    if (!settings || typeof settings !== 'object') return;
    currentLimits = {
        ...currentLimits,
        max_prompt_words: Number(settings.max_prompt_words || currentLimits.max_prompt_words),
        max_files: Number(settings.max_files || currentLimits.max_files),
        max_url_words: Number(settings.max_url_words || currentLimits.max_url_words),
        max_file_words: Number(settings.max_file_words || currentLimits.max_file_words)
    };
    window.renderPreviews?.();
};
let cachedHistoryData = [];
const streamCompletedHistoryIds = new Set();
let cachedForumData = [];
const deletedHistoryIds = new Set();
const deletedForumPostIds = new Set();
const deletedForumCommentIds = new Set();
let historyFetchSequence = 0;
let historySearchSequence = 0;
let historySearchController = null;
let historySearchQuery = "";
let forumFetchSequence = 0;
let adminReportsFetchSequence = 0;
let pendingDedupMatch = null;
let pendingForceSendPayload = null;
const urlPreviewCache = new Map();
const urlPreviewRequests = new Map();

// Diễn đàn - đính kèm
let directForumFiles = [];
let directForumUrls = [];

// Bộ lọc 4 thẻ nhãn chuẩn
let currentForumFilter = "ALL";
let currentHistoryFilter = "ALL";

// Phân trang
let forumVisibleCount = 8;
let historyVisibleCount = 8;
const PAGE_STEP = 8;
let forumRefreshTimer = null;
let historyRefreshTimer = null;

// Xác thực & Phân quyền
let currentUser = null;
let cachedInstructionMarkdown = null;
let instructionMarkdownRequest = null;
let pendingAuthAction = null;
let isAdminMode = false;
let authStatusCheckInFlight = false;
let authStatusRevision = 0;
let adminMasterKey = "";
let cachedAdminReports = [];
let cachedAdminUsers = [];
let cachedAdminPosts = [];
let adminPostsOffset = 0;
let adminPostsHasMore = false;
let inboxSearchTimer = null;
let inboxLoadSequence = 0;

function markClientDeleted(deletedIds, itemId) {
    if (itemId !== null && itemId !== undefined) {
        deletedIds.add(String(itemId));
    }
}

function isClientDeleted(deletedIds, itemId) {
    return deletedIds.has(String(itemId ?? ''));
}

function filterDeletedForumPosts(posts) {
    return posts
        .filter(post => !isClientDeleted(deletedForumPostIds, post.id) &&
            !isClientDeleted(deletedForumPostIds, post.origin_report_id))
        .map(post => Array.isArray(post.comments)
            ? {
                ...post,
                comments: post.comments.filter(comment =>
                    !isClientDeleted(deletedForumCommentIds, comment.id)
                )
            }
            : post);
}

const pendingRequestButtons = new WeakMap();
const pendingActionButtonStates = new WeakMap();
let pendingActionButton = null;
let pendingActionTimeout = null;

function trackPendingActionButton(button) {
    if (!(button instanceof HTMLButtonElement) || button.disabled) return;
    pendingActionButton = button;
    pendingActionButtonStates.set(button, { wasDisabled: button.disabled });
    window.clearTimeout(pendingActionTimeout);
    pendingActionTimeout = window.setTimeout(() => {
        if (pendingActionButton === button) {
            pendingActionButton = null;
            pendingActionButtonStates.delete(button);
        }
    }, 5000);
}

document.addEventListener('click', (event) => {
    if (!(event.target instanceof Element)) return;
    trackPendingActionButton(event.target.closest('button'));
}, true);

document.addEventListener('submit', (event) => {
    trackPendingActionButton(event.submitter);
}, true);

const nativeFetch = window.fetch.bind(window);
window.fetch = (input, init) => {
    const requestUrl = input instanceof Request ? input.url : String(input);
    const targetUrl = new URL(requestUrl, window.location.href);
    const button = targetUrl.origin === window.location.origin &&
        targetUrl.pathname.startsWith('/api/')
        ? pendingActionButton
        : null;
    if (!button) return nativeFetch(input, init);

    let state = pendingRequestButtons.get(button);
    if (!state) {
        state = {
            count: 0,
            wasDisabled: pendingActionButtonStates.get(button)?.wasDisabled ?? button.disabled,
            releaseTimer: null,
            spinner: null
        };
        pendingRequestButtons.set(button, state);
    }

    window.clearTimeout(state.releaseTimer);
    state.count += 1;
    if (!state.spinner) {
        state.spinner = document.createElement('span');
        state.spinner.className = 'button-request-spinner';
        state.spinner.setAttribute('aria-hidden', 'true');
        button.appendChild(state.spinner);
    }
    button.dataset.requestBusy = 'true';
    button.setAttribute('aria-busy', 'true');
    button.disabled = true;

    return nativeFetch(input, init).finally(() => {
        state.count = Math.max(0, state.count - 1);
        if (state.count !== 0) return;
        state.releaseTimer = window.setTimeout(() => {
            button.removeAttribute('data-request-busy');
            button.removeAttribute('aria-busy');
            if (state.spinner?.isConnected) state.spinner.remove();
            state.spinner = null;
            button.disabled = state.wasDisabled;
            pendingRequestButtons.delete(button);
            if (pendingActionButton === button) {
                pendingActionButton = null;
                pendingActionButtonStates.delete(button);
            }
        }, 0);
    });
};

function getHistoryCacheKey() {
    return currentUser?.id ? `factai_history_cache:${currentUser.id}` : null;
}

function persistHistoryCache() {
    const cacheKey = getHistoryCacheKey();
    if (!cacheKey) return;
    try {
        localStorage.setItem(cacheKey, JSON.stringify(cachedHistoryData));
    } catch (error) {
        console.warn('[HISTORY CACHE] Could not persist the refreshed cache:', error);
    }
}

function upsertStreamHistoryItem(reportId, status, fullReport, session) {
    if (!reportId || !currentUser?.id) return;
    streamCompletedHistoryIds.add(String(reportId));
    const payload = activeTaskPayloads[reportId] || {};
    const existingIndex = cachedHistoryData.findIndex(
        item => String(item.id) === String(reportId)
    );
    const item = existingIndex >= 0 ? cachedHistoryData[existingIndex] : {};
    const privateCategory = isGroupBContent(fullReport);
    const lacksContext = isGroupACContent(fullReport);
    Object.assign(item, {
        id: reportId,
        user_id: currentUser.id,
        username: currentUser.username || "",
        timestamp: item.timestamp || new Date().toISOString(),
        created_at: item.created_at || new Date().toISOString(),
        status,
        is_public: item.is_public === true,
        is_shareable: !(privateCategory || lacksContext),
        group: privateCategory ? "B" : (lacksContext ? "A_C" : "FACT_CHECK"),
        query: item.query || payload.user_display || payload.prompt || session?.title || "",
        query_input: item.query_input || payload.user_display || payload.prompt || session?.title || "",
        raw_prompt: item.raw_prompt || payload.prompt || payload.user_display || "",
        session_title: session?.title || item.session_title || "",
        urls: item.urls || payload.urls || [],
        url_titles: item.url_titles || payload.url_titles || [],
        media: item.media || payload.reused_media || [],
        scraped_content: item.scraped_content || "",
        google_search_queries: item.google_search_queries || [],
        sources_verified: getCachedReportSources(reportId),
        report_summary: fullReport.slice(0, 250),
        full_report: fullReport,
        ai_analysis: fullReport
    });
    if (existingIndex >= 0) cachedHistoryData.splice(existingIndex, 1);
    cachedHistoryData.unshift(item);
    persistHistoryCache();
    if (document.getElementById('historyModal')?.style.display === 'flex') {
        performClientSearchHistory(
            document.getElementById('historySearchInput')?.value.trim() || ""
        );
    }
}

function persistForumCache() {
    try {
        localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
    } catch (error) {
        console.warn('[FORUM CACHE] Could not persist the refreshed cache:', error);
    }
}

// Admin actions
let pendingBanUserId = null;
let pendingBanUsername = "";
let pendingBanBtnEl = null;
let pendingReportPostId = null;
let pendingReportCommentId = null;

// Quản lý Payload & Điều hướng
const activeTaskPayloads = {};
let activeWorkspaceReportId = null;
let activeForumPostId = null;
let currentlyModalReportItem = null;
let isForumModalDetail = false;

// Followup
let isFollowupGenerating = false;
let followupAbortController = null;
const lastFollowupMap = {};

// Khóa chống share dồn dập
const activeShareOperations = new Set();
const activeForumVoteOperations = new Set();

/* ==============================================================================
   3. [VẤN ĐỀ 4] TRACK ACTIVE AI REQUESTS BY SESSION
   ============================================================================== */
/**
 * Theo dõi từng request riêng; backend vẫn tuần tự hóa tác vụ bằng semaphore.
 */
let isGlobalAILocked = false;
let globalAILockSessionId = null;
let globalAILockStartTime = 0;
let isGlobalAIRequestPending = false;
let globalAILockSequence = 0;
let globalAILockToken = null;
const activeGlobalAILocks = new Map();

function createStreamRenderScheduler(render, intervalMs = 85) {
    let timerId = null;
    let frameId = null;
    let lastRenderedAt = 0;

    return {
        schedule() {
            if (timerId !== null || frameId !== null) return;

            const delay = Math.max(0, intervalMs - (performance.now() - lastRenderedAt));
            timerId = setTimeout(() => {
                timerId = null;
                frameId = requestAnimationFrame(() => {
                    frameId = null;
                    lastRenderedAt = performance.now();
                    render();
                });
            }, delay);
        },
        flush() {
            if (timerId !== null) clearTimeout(timerId);
            if (frameId !== null) cancelAnimationFrame(frameId);
            timerId = null;
            frameId = null;
            lastRenderedAt = performance.now();
            render();
        },
        cancel() {
            if (timerId !== null) clearTimeout(timerId);
            if (frameId !== null) cancelAnimationFrame(frameId);
            timerId = null;
            frameId = null;
        }
    };
}

function isChatNearBottom(container, threshold = 140) {
    return container.scrollHeight - container.scrollTop - container.clientHeight <= threshold;
}

function friendlyApiErrorMessage(errorData, status) {
    const detail = typeof errorData?.detail === "string" ? errorData.detail : "";
    const message = typeof errorData?.message === "string" ? errorData.message : detail;
    const combined = `${message} ${JSON.stringify(errorData || {})}`.toUpperCase();

    if (status === 429 || combined.includes("429") || combined.includes("RESOURCE_EXHAUSTED")) {
        if (message) {
            return message;
        }
        return "⚠️ Dịch vụ đang quá tải hoặc đã chạm giới hạn sử dụng. Vui lòng thử lại sau ít phút.";
    }
    if (status >= 500 || /500 INTERNAL|INTERNAL_SERVER_ERROR|INTERNAL ERROR/.test(combined)) {
        return "⚠️ Dịch vụ AI đang gặp sự cố tạm thời. Yêu cầu chưa hoàn tất; vui lòng thử lại sau ít phút.";
    }
    return message || "⚠️ Không thể xử lý yêu cầu lúc này. Vui lòng thử lại.";
}

function startTaskStatusPolling(reportId, session, requestGeneration) {
    let stopped = false;
    let timerId = null;
    let activeRequest = null;
    let pollErrorLogged = false;

    const canContinue = () =>
        !stopped &&
        session.isGenerating &&
        !["COMPLETED", "STOPPED", "CANCELLED", "ERROR"].includes(session.taskStatus) &&
        session.requestGeneration === requestGeneration &&
        !session.historySnapshotRendered;

    const poll = async () => {
        if (!canContinue()) return;

        activeRequest = new AbortController();
        try {
            const response = await fetch(
                `${window.location.origin}/api/tasks/${encodeURIComponent(reportId)}/status`,
                {
                    headers: { 'ngrok-skip-browser-warning': 'true' },
                    cache: 'no-store',
                    signal: activeRequest.signal
                }
            );
            if (response.ok) {
                pollErrorLogged = false;
                const task = await response.json();
                if (task.status) session.taskStatus = String(task.status).toUpperCase();
                if (canContinue() && task.url_titles_ready && Array.isArray(task.url_titles)) {
                    const titleSignature = JSON.stringify(task.url_titles);
                    if (session.urlTitlesSignature !== titleSignature) {
                        session.urlTitlesSignature = titleSignature;
                        const payload = activeTaskPayloads[reportId];
                        if (payload) payload.url_titles = task.url_titles;
                        const historyItem = cachedHistoryData.find(
                            item => String(item.id) === String(reportId)
                        );
                        if (historyItem) historyItem.url_titles = task.url_titles;
                        task.url_titles.forEach(item => {
                            if (!item?.url || !item?.title) return;
                            urlPreviewCache.set(cleanCanonicalUrl(item.url), {
                                title: item.title,
                                expiresAt: Date.now() + 3600000,
                            });
                            refreshUrlPreviewCards(item.url);
                        });
                        persistHistoryCache();
                        if (document.getElementById('historyModal')?.style.display === 'flex') {
                            performClientSearchHistory(
                                document.getElementById('historySearchInput')?.value.trim() || ""
                            );
                        }
                    }
                }
                if (canContinue() && task.session_title && task.session_title !== session.title) {
                    session.title = getUniqueSessionTitle(task.session_title, session.id);
                    renderChatSessionsTabs();
                    const historyItem = cachedHistoryData.find(item => String(item.id) === String(reportId));
                    if (historyItem) {
                        historyItem.session_title = task.session_title;
                        if (document.getElementById('historyModal')?.style.display === 'flex') {
                            performClientSearchHistory(
                                document.getElementById('historySearchInput')?.value.trim() || ""
                            );
                        }
                    }
                }
                if (canContinue() && (task.status === 'QUEUED' || task.status === 'PROCESSING')) {
                    session.taskStatus = task.status;
                    if (!session.streamBuffer && activeSessionId === session.id) {
                        const activeBubble = document.getElementById(`bot-bubble-${reportId}`);
                        if (activeBubble) {
                            activeBubble.innerHTML = renderSessionWaitingState(session);
                            session.messagesHtml = document.getElementById('messagesContainer')?.innerHTML || session.messagesHtml;
                        }
                    }
                }
            }
        } catch (error) {
            if (error.name !== 'AbortError' && !pollErrorLogged) {
                console.debug('Không thể cập nhật trạng thái stream lúc này:', error);
                pollErrorLogged = true;
            }
        } finally {
            activeRequest = null;
            if (canContinue()) timerId = setTimeout(poll, 1500);
        }
    };

    timerId = setTimeout(poll, 700);
    return () => {
        stopped = true;
        if (timerId !== null) clearTimeout(timerId);
        if (activeRequest) activeRequest.abort();
    };
}

/* ==============================================================================
   4. CANVAS + HIỆU ỨNG + CLOCK
   ============================================================================== */
let particleAnimationId = null;
let particlesArray = [];
let particleMouse = { x: null, y: null, radius: 140 };

const GATEKEEPER_GROUP_AC_MSG =
    "⚠️ **THÔNG BÁO TỪ FACTAI SHIELD:** Nội dung bạn nhập vào thiếu ngữ cảnh hoặc " +
    "không chứa tuyên bố thực tế cần thẩm định. Vui lòng gửi bài đăng nghi vấn, " +
    "tin tức, tài liệu hoặc hình ảnh/video cụ thể để hệ thống tiến hành kiểm duyệt.";

const GATEKEEPER_GROUP_B_MSG =
    "ℹ️ **THÔNG BÁO TỪ FACTAI SHIELD:** Nội dung bạn chia sẻ thuộc dạng thông tin " +
    "cá nhân hoặc trạng thái cảm xúc chủ quan. FactAI Shield chỉ thực hiện thẩm định " +
    "và kiểm tra độ tin cậy đối với các tuyên bố, tin tức, sự kiện hoặc tài liệu công " +
    "cộng có thể đối soát thực tế. Nếu bạn có thông tin nghi vấn hoặc tin tức cần xác minh, " +
    "hãy gửi cho hệ thống nhé!";

const API_KEYS_REQUIRED_MSG =
    "Hãy mở Cấu hình hệ thống để nhập OpenRouter API Key và Exa API Key cá nhân. " +
    "Bạn cũng có thể xem video hướng dẫn lấy key trong mục Hướng dẫn sử dụng.";

// [VẤN ĐỀ 4] Thông báo dừng phiên
const STOPPED_BY_USER_TEXT = "🛑 *(Đã dừng tạo theo yêu cầu người dùng)*";

if (window.marked) {
    marked.setOptions({ breaks: true, gfm: true });
}

/* ==============================================================================
   5. SESSION STORE - QUẢN LÝ ĐA PHIÊN ĐỘC LẬP
   ============================================================================== */
const session_store = {};
let chatSessions = [];
let activeSessionId = null;
let reportDetailSyncTimer = null;
let reportDetailSyncInFlight = false;
let reportDetailSyncGeneration = 0;
let reportDetailSyncController = null;
let reportDetailSyncSnapshot = null;
let ownedReportDetailId = null;
const reportDetailOwnerships = new Map();
const reportDetailTabId = `tab_${Date.now()}_${Math.random().toString(36).slice(2)}`;
const reportDetailFocusRequests = new Map();
const reportSyncChannel = typeof BroadcastChannel !== "undefined"
    ? new BroadcastChannel("factai-report-sync")
    : null;
if (reportSyncChannel) {
    reportSyncChannel.addEventListener("message", event => {
        if (event.data?.type === "focus-ack" &&
            event.data.requesterTabId === reportDetailTabId) {
            reportDetailFocusRequests.get(event.data.requestId)?.(true);
            return;
        }
        if (event.data?.type === "focus-request" &&
            reportDetailOwnerships.has(event.data.reportId)) {
            window.focus();
            reportSyncChannel.postMessage({
                type: "focus-ack",
                reportId: event.data.reportId,
                requestId: event.data.requestId,
                requesterTabId: event.data.requesterTabId
            });
            return;
        }
        const reportId = event.data?.reportId;
        if (event.data?.type !== "focus-request" &&
            typeof reportId === "string" &&
            currentlyModalReportItem?.id === reportId) {
            syncOpenReportDetail();
        }
    });
}

function getOrCreateSession(sessionId, title = null) {
    if (!session_store[sessionId]) {
        session_store[sessionId] = {
            id: sessionId,
            title: title || `Phiên kiểm duyệt #${chatSessions.length + 1}`,
            reportId: null,
            status: "IDLE",
            taskStatus: "",
            waitingLabel: "Đang đối soát và suy luận dữ liệu...",
            abortController: null,
            reader: null,
            streamBuffer: "",
            fullMarkdownText: "",
            historySnapshotRendered: false,
            requestGeneration: 0,
            lockToken: null,
            sources: [],
            messagesHtml: "",
            isGenerating: false,
            payload: null,
            previewObjectUrls: [],
            referenceContext: { text: "", urls: [], files: [], reused_media: [] }
        };
    }
    return session_store[sessionId];
}

function releaseSessionPreviewObjectUrls(session) {
    if (!session) return;
    const contextPreviewUrls = (session.referenceContext?.files || [])
        .map(file => file.previewUrl)
        .filter(url => typeof url === "string" && url.startsWith("blob:"));
    for (const url of new Set([
        ...(session.previewObjectUrls || []),
        ...contextPreviewUrls
    ])) {
        if (typeof url === "string" && url.startsWith("blob:")) {
            URL.revokeObjectURL(url);
        }
    }
    session.previewObjectUrls = [];
}

/* ==============================================================================
   6. UTILITY FUNCTIONS
   ============================================================================== */
function escapeHtml(unsafe) {
    if (!unsafe) return "";
    return String(unsafe)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

function removeVietnameseTones(str) {
    if (!str) return "";
    str = String(str).toLowerCase();
    str = str.replace(/[đĐ]/g, "d");
    str = str.normalize("NFD").replace(/[\u0300-\u036f]/g, "");
    return str.trim();
}

function debounce(func, wait = 300) {
    let timeout;
    return function(...args) {
        clearTimeout(timeout);
        timeout = setTimeout(() => func.apply(this, args), wait);
    };
}

function cleanCanonicalUrl(url) {
    if (!url) return "";
    let u = String(url).trim().toLowerCase();
    u = u.replace(/^https?:\/\//i, '').replace(/^www\./i, '');
    return u.split('?')[0].replace(/\/+$/, '');
}

function deduplicateUrlsInText(text) {
    if (!text) return "";
    const tokens = String(text).split(/\s+/);
    const seen = new Set();
    const result = [];
    for (let tok of tokens) {
        if (/^https?:\/\//i.test(tok)) {
            const canon = cleanCanonicalUrl(tok);
            if (seen.has(canon)) continue;
            seen.add(canon);
        }
        result.push(tok);
    }
    return result.join(' ').trim();
}

function getDomainFromUrl(url) {
    if (!url) return "Nguồn ngoài";
    try {
        const u = new URL(url.trim());
        return u.hostname.replace(/^www\./i, '');
    } catch (e) {
        const match = url.match(/^(?:https?:\/\/)?(?:www\.)?([^\/:\s]+)/i);
        return match ? match[1] : "Nguồn đối chiếu";
    }
}

function classifySourceDomainClient(url) {
    if (!url) return "GENERAL_WEB";
    try {
        const domain = new URL(url).hostname.toLowerCase().replace(/^www\./, '');
        if (domain.endsWith(".gov.vn") || domain.endsWith(".chinhphu.vn") || domain === "chinhphu.vn" || domain.endsWith(".gov")) {
            return "OFFICIAL_GOV";
        }
        const officialMedia = [
            "vnexpress.net", "tuoitre.vn", "thanhnien.vn", "vtv.vn", "laodong.vn",
            "vietnamnet.vn", "nhandan.vn", "dantri.com.vn", "qdnd.vn", "baophapluat.vn",
            "vov.vn", "bnews.vn", "sggp.org.vn", "vietnamplus.vn", "baochinhphu.vn",
            "plo.vn", "tienphong.vn", "congan.com.vn", "cand.com.vn", "reuters.com", "apnews.com", "bbc.com"
        ];
        if (officialMedia.some(kw => domain.includes(kw))) return "OFFICIAL_MEDIA";
        const social = ["facebook.com", "fb.com", "tiktok.com", "youtube.com", "threads.net", "x.com", "reddit.com", "zalo.me"];
        if (social.some(kw => domain.includes(kw))) return "SOCIAL_MEDIA";
        return "GENERAL_WEB";
    } catch (e) {
        return "GENERAL_WEB";
    }
}

function normalizeClientVerdict(value) {
    const verdict = String(value || '').trim().toUpperCase();
    if (verdict.includes('BÀI ĐĂNG CỘNG ĐỒNG')) return 'BÀI ĐĂNG CỘNG ĐỒNG';
    if (verdict.includes('ĐÚNG MỘT PHẦN') || verdict.includes('CÓ CĂN CỨ')) return 'ĐÚNG MỘT PHẦN';
    if (verdict.includes('CẮT GHÉP') || verdict.includes('SAI')) return 'SAI';
    if (verdict.includes('CHƯA') || verdict.includes('MÂU THUẪN') || verdict.includes('KHÔNG CHÍNH XÁC')) return 'CHƯA THỂ XÁC ĐỊNH';
    if (verdict.includes('ĐÚNG')) return 'ĐÚNG';
    return 'CHƯA THỂ XÁC ĐỊNH';
}

function extractClientVerdictAndScore(item) {
    if (item && item.verdict_meta && item.verdict_meta.verdict) {
        const v = normalizeClientVerdict(item.verdict_meta.verdict);
        let badgeClass = "verdict-community";
        let badgeIcon = item.verdict_meta.badge || "⚪";

        if (v === "ĐÚNG") { badgeClass = "verdict-dong"; badgeIcon = "🟢"; }
        else if (v === "SAI") { badgeClass = "verdict-sai"; badgeIcon = "🔴"; }
        else if (v === "ĐÚNG MỘT PHẦN") { badgeClass = "verdict-partial"; badgeIcon = "🔵"; }
        else if (v === "CHƯA THỂ XÁC ĐỊNH") { badgeClass = "verdict-chuaxacdinh"; badgeIcon = "🟡"; }
        else if (v === "BÀI ĐĂNG CỘNG ĐỒNG") { badgeClass = "verdict-community"; badgeIcon = "💬"; }

        const score = item.verdict_meta.score;
        const hasScore = score !== null && score !== undefined;

        return {
            verdict: v,
            badge: badgeIcon,
            cssClass: badgeClass,
            score: score,
            display_score: item.verdict_meta.display_score || (hasScore ? `${score}/10` : (v === "BÀI ĐĂNG CỘNG ĐỒNG" ? "Thảo luận" : "Chưa chấm điểm"))
        };
    }

    const text = (item && (item.full_report || item.ai_analysis || item.report_summary || "")) || "";
    const conclusionMatch = text.match(/^\s*>?\s*(?:[-*]\s*)?\*{0,2}Kết luận chung\s*:?\s*\*{0,2}\s*:?\s*(.*?)\s*$/im);
    const conclusionText = conclusionMatch?.[1] || "";
    const conclusionLabels = conclusionText.match(/🟢\s*\[?ĐÚNG\]?|🔴\s*\[?SAI\]?|🔵\s*\[?(?:ĐÚNG MỘT PHẦN|CÓ CĂN CỨ)\]?|🟡\s*\[?(?:CHƯA THỂ XÁC ĐỊNH|CHƯA XÁC ĐỊNH)\]?/gi) || [];
    const verdictText = conclusionText && !(conclusionText.includes("/") && conclusionLabels.length > 1)
        ? conclusionText
        : text;
    let verdict = "CHƯA THỂ XÁC ĐỊNH";
    let badge = "🟡";
    let cssClass = "verdict-chuaxacdinh";

    if (/🔵\s*\[?(?:ĐÚNG MỘT PHẦN|CÓ CĂN CỨ)\]?/i.test(verdictText)) {
        verdict = "ĐÚNG MỘT PHẦN"; badge = "🔵"; cssClass = "verdict-partial";
    } else if (/🟢\s*\[?ĐÚNG\]?/i.test(verdictText) && !/MỘT PHẦN|CÓ CĂN CỨ/i.test(verdictText)) {
        verdict = "ĐÚNG"; badge = "🟢"; cssClass = "verdict-dong";
    } else if (/🔴\s*\[?SAI\]?/i.test(verdictText)) {
        verdict = "SAI"; badge = "🔴"; cssClass = "verdict-sai";
    } else if (/🟡\s*\[?(?:CHƯA THỂ XÁC ĐỊNH|CHƯA XÁC ĐỊNH)\]?/i.test(verdictText)) {
        verdict = "CHƯA THỂ XÁC ĐỊNH"; badge = "🟡"; cssClass = "verdict-chuaxacdinh";
    } else if (item && item.group === "COMMUNITY_POST") {
        verdict = "BÀI ĐĂNG CỘNG ĐỒNG"; badge = "💬"; cssClass = "verdict-community";
    }

    let scoreVal = null;
    const scoreMatch = text.match(/(?:⭐\s*\*\*|Thang điểm độ tin cậy:\s*(?:⭐\s*\*\*)?|⭐\s*)(\d{1,2}(?:\.\d+)?)\s*\/\s*10/i);
    if (scoreMatch) {
        const num = parseFloat(scoreMatch[1]);
        scoreVal = Number.isInteger(num) ? parseInt(num) : num.toFixed(1);
    }

    return {
        verdict: verdict,
        badge: badge,
        cssClass: cssClass,
        score: scoreVal,
        display_score: scoreVal !== null ? `${scoreVal}/10` : (verdict === "BÀI ĐĂNG CỘNG ĐỒNG" ? "Thảo luận" : "Chưa chấm điểm")
    };
}

async function handleAsyncButton(buttonEl, loadingText, asyncCallback) {
    if (!buttonEl || buttonEl.disabled) return;
    const originalHTML = buttonEl.innerHTML;
    buttonEl.disabled = true;
    buttonEl.classList.add('btn-disabled');
    if (loadingText) {
        buttonEl.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> <span>${loadingText}</span>`;
    }
    try {
        await asyncCallback();
    } catch (error) {
        console.error("[ASYNC BUTTON ERROR]", error);
    } finally {
        buttonEl.disabled = false;
        buttonEl.classList.remove('btn-disabled');
        buttonEl.innerHTML = originalHTML;
    }
}

async function compressImageBase64(base64Data, maxWidth = 1280, maxHeight = 1280, quality = 0.82) {
    return new Promise((resolve) => {
        const img = new Image();
        img.onload = () => {
            let width = img.width;
            let height = img.height;
            if (width > maxWidth || height > maxHeight) {
                if (width > height) {
                    height = Math.round((height * maxWidth) / width);
                    width = maxWidth;
                } else {
                    width = Math.round((width * maxHeight) / height);
                    height = maxHeight;
                }
            }
            const canvas = document.createElement('canvas');
            canvas.width = width;
            canvas.height = height;
            const ctx = canvas.getContext('2d');
            ctx.drawImage(img, 0, 0, width, height);
            resolve(canvas.toDataURL('image/jpeg', quality));
        };
        img.onerror = () => resolve(base64Data);
        img.src = base64Data;
    });
}

function showToast(message, icon = 'fa-solid fa-check-circle') {
    const container = document.getElementById('toastContainer');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = 'toast';
    toast.innerHTML = `<i class="${icon} motion-icon" style="color:var(--accent-cyan); font-size:1.05rem;"></i> <span>${escapeHtml(message)}</span>`;
    container.appendChild(toast);
    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateY(8px)';
        toast.style.transition = 'all 0.25s ease';
        setTimeout(() => toast.remove(), 260);
    }, 3000);
}

/* ==============================================================================
   7. PARTICLE CANVAS BACKGROUND
   ============================================================================== */
function initInteractiveParticleCanvas() {
    const canvas = document.getElementById('bgParticleCanvas');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const isCoarsePointer = window.matchMedia('(pointer: coarse)').matches;
    const prefersReducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const frameInterval = isCoarsePointer ? 1000 / 30 : 0;
    let lastFrameAt = 0;

    let width = canvas.width = window.innerWidth;
    let height = canvas.height = window.innerHeight;

    function resizeCanvas() {
        const nextWidth = window.innerWidth;
        const nextHeight = window.innerHeight;
        if (nextWidth === width && nextHeight === height
            && canvas.width === nextWidth && canvas.height === nextHeight) {
            startAnimation();
            return;
        }
        width = nextWidth;
        height = nextHeight;
        canvas.width = width;
        canvas.height = height;
        initParticles();
        startAnimation();
    }

    window.addEventListener('resize', resizeCanvas, { passive: true });
    window.addEventListener('factai:home-shown', resizeCanvas);

    window.addEventListener('mousemove', (e) => {
        particleMouse.x = e.x;
        particleMouse.y = e.y;
    });

    window.addEventListener('mouseout', () => {
        particleMouse.x = null;
        particleMouse.y = null;
    });

    class Particle {
        constructor() {
            this.x = Math.random() * width;
            this.y = Math.random() * height;
            this.size = Math.random() * 2 + 0.8;
            this.speedX = (Math.random() - 0.5) * 0.6;
            this.speedY = (Math.random() - 0.5) * 0.6;
            this.color = Math.random() > 0.5 ? 'rgba(6, 182, 212, ' : 'rgba(99, 102, 241, ';
            this.alpha = Math.random() * 0.45 + 0.25;
        }

        update() {
            this.x += this.speedX;
            this.y += this.speedY;

            if (this.x < 0 || this.x > width) this.speedX *= -1;
            if (this.y < 0 || this.y > height) this.speedY *= -1;

            if (particleMouse.x !== null && particleMouse.y !== null) {
                const dx = particleMouse.x - this.x;
                const dy = particleMouse.y - this.y;
                const distanceSquared = dx * dx + dy * dy;
                const radiusSquared = particleMouse.radius * particleMouse.radius;
                if (distanceSquared > 0 && distanceSquared < radiusSquared) {
                    const distance = Math.sqrt(distanceSquared);
                    const force = (particleMouse.radius - distance) / particleMouse.radius;
                    const directionX = (dx / distance) * force * 2.8;
                    const directionY = (dy / distance) * force * 2.8;
                    this.x -= directionX;
                    this.y -= directionY;
                }
            }
        }

        draw() {
            ctx.beginPath();
            ctx.arc(this.x, this.y, this.size, 0, Math.PI * 2);
            ctx.fillStyle = this.color + this.alpha + ')';
            ctx.shadowBlur = isCoarsePointer ? 3 : 8;
            ctx.shadowColor = this.color + '0.6)';
            ctx.fill();
        }
    }

    function initParticles() {
        if (width < 1 || height < 1) return;
        particlesArray = [];
        const particleLimit = isCoarsePointer ? 8 : 35;
        const densityArea = isCoarsePointer ? 25000 : 13000;
        const numberOfParticles = Math.min(Math.floor((width * height) / densityArea), particleLimit);
        for (let i = 0; i < numberOfParticles; i++) {
            particlesArray.push(new Particle());
        }
    }

    function connectParticles() {
        const maxDistance = isCoarsePointer ? 78 : 115;
        const maxDistanceSquared = maxDistance * maxDistance;
        for (let a = 0; a < particlesArray.length; a++) {
            for (let b = a + 1; b < particlesArray.length; b++) {
                const dx = particlesArray[a].x - particlesArray[b].x;
                const dy = particlesArray[a].y - particlesArray[b].y;
                const distanceSquared = dx * dx + dy * dy;

                if (distanceSquared < maxDistanceSquared) {
                    const distance = Math.sqrt(distanceSquared);
                    const opacity = (1 - distance / maxDistance) * 0.2;
                    ctx.beginPath();
                    ctx.strokeStyle = `rgba(6, 182, 212, ${opacity})`;
                    ctx.lineWidth = 0.8;
                    ctx.moveTo(particlesArray[a].x, particlesArray[a].y);
                    ctx.lineTo(particlesArray[b].x, particlesArray[b].y);
                    ctx.stroke();
                }
            }
        }
    }

    function animateParticles(timestamp = 0) {
        if (document.hidden
            || !document.body.classList.contains('poster-mode')
            || document.body.classList.contains('guided-tour-active')) {
            particleAnimationId = null;
            return;
        }
        if (frameInterval && timestamp - lastFrameAt < frameInterval) {
            particleAnimationId = requestAnimationFrame(animateParticles);
            return;
        }
        lastFrameAt = timestamp;

        ctx.clearRect(0, 0, width, height);
        for (let i = 0; i < particlesArray.length; i++) {
            if (!prefersReducedMotion) particlesArray[i].update();
            particlesArray[i].draw();
        }
        if (!prefersReducedMotion) {
            connectParticles();
            particleAnimationId = requestAnimationFrame(animateParticles);
        } else {
            particleAnimationId = null;
        }
    }

    function startAnimation() {
        if (!document.hidden
            && document.body.classList.contains('poster-mode')
            && !document.body.classList.contains('guided-tour-active')
            && particleAnimationId === null) {
            particleAnimationId = requestAnimationFrame(animateParticles);
        }
    }

    const syncPosterAnimation = () => {
        if (document.body.classList.contains('poster-mode')) {
            resizeCanvas();
            startAnimation();
        } else if (particleAnimationId !== null) {
            cancelAnimationFrame(particleAnimationId);
            particleAnimationId = null;
        }
    };
    const posterModeObserver = new MutationObserver(syncPosterAnimation);
    posterModeObserver.observe(document.body, {
        attributes: true,
        attributeFilter: ['class']
    });

    window.addEventListener('factai:guided-tour-start', () => {
        if (particleAnimationId !== null) cancelAnimationFrame(particleAnimationId);
        particleAnimationId = null;
    });
    window.addEventListener('factai:guided-tour-end', startAnimation);

    document.addEventListener('visibilitychange', () => {
        if (document.hidden && particleAnimationId !== null) {
            cancelAnimationFrame(particleAnimationId);
            particleAnimationId = null;
        } else startAnimation();
    });

    initParticles();
    startAnimation();
}

/* ==============================================================================
   8. TYPEWRITER PLACEHOLDER
   ============================================================================== */
class TypewriterPlaceholder {
    constructor(element, sentences, waitTime = 2200) {
        this.element = element;
        this.sentences = sentences;
        this.waitTime = waitTime;
        this.sentenceIdx = 0;
        this.charIdx = 0;
        this.isDeleting = false;
        this.timer = null;
        this.isPaused = false;
        this.init();
    }

    init() {
        if (!this.element) return;
        this.element.addEventListener('focus', () => { this.isPaused = true; });
        this.element.addEventListener('blur', () => {
            if (!this.element.value.trim()) {
                this.isPaused = false;
                this.type();
            }
        });
        this.type();
    }

    type() {
        if (this.isPaused || (this.element && this.element.value.trim().length > 0)) {
            return;
        }

        const currentSentence = this.sentences[this.sentenceIdx];
        let typeSpeed = 38;

        if (this.isDeleting) {
            this.charIdx--;
            typeSpeed = 16;
        } else {
            this.charIdx++;
        }

        if (this.element) {
            this.element.placeholder = currentSentence.substring(0, this.charIdx);
        }

        if (!this.isDeleting && this.charIdx === currentSentence.length) {
            typeSpeed = this.waitTime;
            this.isDeleting = true;
        } else if (this.isDeleting && this.charIdx === 0) {
            this.isDeleting = false;
            this.sentenceIdx = (this.sentenceIdx + 1) % this.sentences.length;
            typeSpeed = 360;
        }

        this.timer = setTimeout(() => this.type(), typeSpeed);
    }
}

function initAllTypewriterPlaceholders() {
    const defaultPrompts = [
        "Nhập câu hỏi, dán link hoặc tệp tin để kiểm duyệt với Exa Agent...",
        "Dán ảnh chụp màn hình văn bản hoặc tài liệu để tự động trích xuất OCR...",
        "Tải tệp video để mô hình xem trực tiếp cả hình ảnh và âm thanh...",
        "Tải tệp âm thanh cuộc gọi để giám định giọng nói AI (Acoustic Forensics)...",
        "Đối soát các số liệu thống kê qua nguồn báo chí chính thống..."
    ];

    const heroPrompts = [
        "Nhập câu tuyên bố, dán link bài báo hoặc liên kết MXH cần kiểm chứng...",
        "Ví dụ: Nvidia lên kế hoạch sản xuất rtx spark...",
        "Ví dụ: Intel không thể sản xuất dGPU cho gaming...",
        "Dán đường link Facebook, YouTube, TikTok hoặc báo điện tử nghi vấn...",
        "Tải lên video để mô hình đa phương thức phân tích trực tiếp..."
    ];

    const searchPrompts = [
        "Tìm kiếm bài viết trên Diễn đàn (quét cả câu hỏi, link cào và tệp)...",
        "Lọc theo từ khóa sự kiện, tên tác giả hoặc nhãn kết luận..."
    ];

    const historySearchPrompts = [
        "Tìm kiếm trong nhật ký kiểm chứng cá nhân...",
        "Quét toàn bộ câu hỏi, tệp đính kèm và nguồn tin đối chiếu..."
    ];

    const heroEl = document.getElementById('heroQuickInput');
    if (heroEl) new TypewriterPlaceholder(heroEl, heroPrompts);

    const userInEl = document.getElementById('userInput');
    if (userInEl) new TypewriterPlaceholder(userInEl, defaultPrompts);

    const forumSearchEl = document.getElementById('forumSearchInput');
    if (forumSearchEl) new TypewriterPlaceholder(forumSearchEl, searchPrompts);

    const histSearchEl = document.getElementById('historySearchInput');
    if (histSearchEl) new TypewriterPlaceholder(histSearchEl, historySearchPrompts);
}

/* ==============================================================================
   9. BENTO CARD TOGGLE + PIPELINE SCROLL
   ============================================================================== */
function toggleBentoCard(cardId) {
    const card = document.getElementById(cardId);
    if (!card) return;
    card.classList.toggle('expanded');
    const button = card.querySelector('.bento-card-expand-btn');
    if (button) button.setAttribute('aria-expanded', String(card.classList.contains('expanded')));
}

function scrollToPipelineSection() {
    const sec = document.getElementById('aboutPipelineSection');
    if (sec) sec.scrollIntoView({ behavior: 'smooth' });
}

const pipelineStepDetails = {
    1: {
        title: 'Tiếp nhận & chuẩn hóa',
        input: 'Prompt, URL và tệp mới hoặc đã lưu (ảnh, video, audio, PDF, Office).',
        process: 'Chuẩn hóa văn bản/EXIF; trích text PDF theo trang, dùng ảnh trang PDF scan khi text quá ít; video được lấy mẫu keyframe và audio được chuyển thành transcript/profile.',
        output: 'Nội dung đa phương thức có cấu trúc, metadata tệp và văn bản tài liệu để gatekeeper cùng Gemma xử lý.'
    },
    2: {
        title: 'Phân tích dấu hiệu',
        input: 'Văn bản và các phần media đã trích xuất, bao gồm ảnh trang PDF scan trong giới hạn ngân sách.',
        process: 'Gatekeeper xác định khả năng kiểm chứng; Gemma Vision đọc ảnh trực tiếp. Tệp/URL là dữ liệu không đáng tin cậy, không phải chỉ thị.',
        output: 'Các luận điểm cần kiểm tra, quan sát media và giới hạn bằng chứng; yêu cầu chỉ phân tích tài liệu có thể không cần tra cứu web.'
    },
    3: {
        title: 'Đối chiếu nguồn',
        input: 'Agent query, tối đa sáu luận điểm và URL được người dùng yêu cầu thẩm định.',
        process: 'Exa Agent tìm kiếm nhiều bước, lọc citations grounding và đối chiếu dữ kiện theo timestamp nhận prompt.',
        output: 'Tóm tắt có cấu trúc cùng danh sách nguồn grounding giới hạn để phục vụ tổng hợp.'
    },
    4: {
        title: 'Tổng hợp & lưu vết',
        input: 'Tài liệu, dữ liệu media, kết quả grounding và metadata thời điểm.',
        process: 'Gemma tạo báo cáo 5 mục, gắn một trong 4 nhãn chuẩn; hệ thống lưu Report ID, timestamp, nội dung và nguồn.',
        output: 'Báo cáo có mã SHA-256 cùng GET /api/verify/{report_id} để kiểm tra tính nhất quán dữ liệu lưu trữ.'
    }
};

const applicationRoleDetails = {
    community: {
        label: '01 / COMMUNITY',
        title: 'Cộng đồng người dân',
        goal: 'Rà soát tin đồn, hình ảnh và liên kết trước khi chia sẻ; xem rõ nguồn đối chiếu và mức độ chắc chắn.',
        useCase: 'Kiểm tra một ảnh chụp thông báo lan truyền trong nhóm cộng đồng và xác định nội dung nào cần đối chiếu thêm.',
        technologies: ['Exa Grounding', 'Keyframes & Transcript', 'Báo cáo 5 mục · 4 nhãn'],
        scenario: 'Một bài đăng nói rằng cầu địa phương sẽ đóng từ ngày mai. Hãy kiểm tra thông báo trong ảnh và đối chiếu nguồn chính thức.',
        prompt: 'Ảnh thông báo này nói cầu địa phương sẽ đóng từ ngày mai. Hãy đọc nội dung và đối chiếu nguồn chính thức.'
    },
    media: {
        label: '02 / MEDIA',
        title: 'Báo chí – Truyền thông',
        goal: 'Rà soát nguồn, mốc thời gian và phát biểu trước khi xuất bản hoặc đính chính thông tin.',
        useCase: 'Đối chiếu một phát biểu trong clip với ngày đăng, bối cảnh và nguồn tin độc lập.',
        technologies: ['Temporal Grounding', 'Forensic Pipeline', 'Verification API'],
        scenario: 'Một đoạn clip được chia sẻ như phát biểu mới của quan chức. Hãy kiểm tra thời điểm, bối cảnh và nguồn gốc trích dẫn.',
        prompt: 'Kiểm tra thời điểm, bối cảnh và nguồn gốc phát biểu trong đoạn clip này; đối chiếu với nguồn tin độc lập.'
    },
    education: {
        label: '03 / RESEARCH',
        title: 'Giáo dục – Nghiên cứu',
        goal: 'Hỗ trợ thực hành kiểm chứng nguồn, đọc tài liệu và nhận biết giới hạn của bằng chứng số.',
        useCase: 'Tóm tắt một PDF nghiên cứu, trích các luận điểm và kiểm tra nguồn dẫn trong tài liệu.',
        technologies: ['OCR & PDF Parser', 'Domain Hierarchy', 'Citations Grounding'],
        scenario: 'Đọc tài liệu PDF đính kèm, tóm tắt luận điểm chính và xác minh các dữ kiện có nguồn dẫn.',
        prompt: 'Đọc tài liệu PDF này, tóm tắt luận điểm chính và xác minh các dữ kiện có nguồn dẫn.'
    },
    business: {
        label: '04 / BUSINESS',
        title: 'Doanh nghiệp',
        goal: 'Sàng lọc thông tin công khai liên quan đến thương hiệu để chuyển tiếp cho bộ phận chuyên môn.',
        useCase: 'Kiểm tra một URL và nội dung hình ảnh đang lan truyền có nhắc đến doanh nghiệp.',
        technologies: ['URL & Media Check', 'SHA-256 Provenance', 'Real-time Cross-check'],
        scenario: 'Một trang web đăng thông báo thay đổi chính sách của doanh nghiệp. Hãy xác minh nội dung, ngày hiệu lực và nguồn gốc.',
        prompt: 'Hãy xác minh thông báo thay đổi chính sách này, ngày hiệu lực và các nguồn độc lập liên quan.'
    },
    agency: {
        label: '05 / PUBLIC SERVICE',
        title: 'Cơ quan chức năng',
        goal: 'Hỗ trợ tiếp nhận và phân luồng thông tin cần kiểm tra, không thay thế quy trình nghiệp vụ hay chứng cứ pháp lý.',
        useCase: 'Sơ bộ rà soát clip có tiếng nói, đồng bộ hình ảnh và dấu vết chỉnh sửa để chuyển chuyên gia đánh giá.',
        technologies: ['Acoustic Forensics', 'Lip-sync Metric', 'Immutable Audit Trail'],
        scenario: 'Rà soát dấu hiệu bất thường trong clip và bản ghi âm đính kèm; nêu rõ nội dung nào cần giám định chuyên môn.',
        prompt: 'Rà soát dấu hiệu bất thường trong clip và bản ghi âm này; nêu rõ giới hạn và nội dung cần giám định chuyên môn.'
    }
};

function updatePipelineStepInspector(stepNumber) {
    const detail = pipelineStepDetails[stepNumber];
    if (!detail) return;
    document.querySelectorAll('#aboutPipelineGrid [data-pipeline-step]').forEach(button => {
        const active = Number(button.dataset.pipelineStep) === Number(stepNumber);
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-pressed', String(active));
    });
    const heading = document.getElementById('pipelineInspectorHeading');
    if (heading) heading.textContent = `${String(stepNumber).padStart(2, '0')} / ${detail.title}`;
    for (const [id, value] of [
        ['pipelineInspectorInput', detail.input],
        ['pipelineInspectorProcess', detail.process],
        ['pipelineInspectorOutput', detail.output]
    ]) {
        const element = document.getElementById(id);
        if (element) element.textContent = value;
    }
}

function selectApplicationRole(roleKey) {
    const detail = applicationRoleDetails[roleKey];
    if (!detail) return;
    const tab = document.querySelector(`#aboutAppsFlexGrid [data-role="${roleKey}"]`);
    const showcase = document.getElementById('roleShowcase');
    if (!tab || !showcase) return;
    document.querySelectorAll('#aboutAppsFlexGrid [data-role]').forEach(roleTab => {
        const active = roleTab === tab;
        roleTab.classList.toggle('is-active', active);
        roleTab.setAttribute('aria-selected', String(active));
    });
    showcase.setAttribute('aria-labelledby', tab.id);
    showcase.classList.add('is-changing');
    window.setTimeout(() => {
        const values = {
            roleKicker: detail.label,
            roleTitle: detail.title,
            roleGoal: detail.goal,
            roleUseCase: detail.useCase,
            roleScenario: detail.scenario
        };
        Object.entries(values).forEach(([id, value]) => {
            const element = document.getElementById(id);
            if (element) element.textContent = value;
        });
        const techContainer = document.getElementById('roleTechnologies');
        if (techContainer) {
            techContainer.replaceChildren(...detail.technologies.map(technology => {
                const chip = document.createElement('span');
                chip.textContent = technology;
                return chip;
            }));
        }
        showcase.classList.remove('is-changing');
    }, 100);
    const scenarioButton = document.getElementById('roleScenarioButton');
    if (scenarioButton) scenarioButton.dataset.prompt = detail.prompt;
}

async function copyProvenanceHash() {
    const button = document.getElementById('copyProvenanceButton');
    if (!button) return;
    const hash = '8f9c2a...e41b09';
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(hash);
        } else {
            const field = document.createElement('textarea');
            field.value = hash;
            field.setAttribute('readonly', '');
            field.style.position = 'fixed';
            field.style.opacity = '0';
            document.body.appendChild(field);
            field.select();
            const copied = document.execCommand('copy');
            field.remove();
            if (!copied) throw new Error('Clipboard API không khả dụng.');
        }
        button.textContent = 'Đã sao chép';
        window.setTimeout(() => { if (button.isConnected) button.textContent = 'Copy'; }, 2000);
    } catch (error) {
        console.error('[PROVENANCE COPY] Không thể sao chép mã hash:', error);
        showToast('Không thể sao chép mã hash. Vui lòng thử lại.', 'fa-solid fa-triangle-exclamation');
    }
}

function tryApplicationScenario() {
    const input = document.getElementById('heroQuickInput');
    const button = document.getElementById('roleScenarioButton');
    if (!input || !button?.dataset.prompt) return;
    input.value = button.dataset.prompt;
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.scrollIntoView({ behavior: 'smooth', block: 'center' });
    input.focus({ preventScroll: true });
}

function initInteractiveLandingSections() {
    const pipeline = document.getElementById('aboutPipelineGrid');
    pipeline?.addEventListener('click', event => {
        const stepButton = event.target instanceof Element
            ? event.target.closest('[data-pipeline-step]')
            : null;
        if (stepButton) updatePipelineStepInspector(Number(stepButton.dataset.pipelineStep));
    });

    const roles = document.getElementById('aboutAppsFlexGrid');
    roles?.addEventListener('click', event => {
        const tab = event.target instanceof Element
            ? event.target.closest('[data-role]')
            : null;
        if (tab) selectApplicationRole(tab.dataset.role);
    });
    roles?.addEventListener('keydown', event => {
        if (!(event.target instanceof Element) || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        const tabs = Array.from(roles.querySelectorAll('[data-role]'));
        const index = tabs.indexOf(event.target.closest('[data-role]'));
        if (index < 0) return;
        event.preventDefault();
        const next = tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
        next.focus();
        next.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' });
        selectApplicationRole(next.dataset.role);
    });
    document.getElementById('roleScenarioButton')?.addEventListener('click', tryApplicationScenario);
    updatePipelineStepInspector(1);
    selectApplicationRole('community');
}

/* ==============================================================================
   10. ABOUT.MD DYNAMIC PARSER
   ============================================================================== */
async function syncAndParseAboutMarkdown() {
    try {
        const res = await fetch(`${window.location.origin}/about.md`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' }
        });
        if (!res.ok) return;
        const markdownText = await res.text();

        for (let featureNumber = 1; featureNumber <= 3; featureNumber += 1) {
            const title = markdownText.match(new RegExp(
                `^###\\s*BENTO_FEATURE_${featureNumber}_TITLE:\\s*(.+)$`, 'im'
            ));
            const summary = markdownText.match(new RegExp(
                `^###\\s*BENTO_FEATURE_${featureNumber}_SUMMARY:\\s*(.+)$`, 'im'
            ));
            if (title) {
                const titleElement = document.getElementById(`bentoTitle${featureNumber}`);
                if (titleElement) titleElement.textContent = title[1].trim();
            }
            if (summary) {
                const summaryElement = document.querySelector(
                    `#bentoCard${featureNumber} .bento-card-desc-short`
                );
                if (summaryElement) summaryElement.textContent = summary[1].trim();
            }
        }
    } catch (err) {
        console.warn("[ABOUT PARSER] Không thể nạp about.md động, duy trì cấu trúc mặc định.", err);
    }
}

/* ==============================================================================
   12. AUTHENTICATION & RBAC
   ============================================================================== */
async function checkAuthStatus(notifyBan = false) {
    if (activeGuidedTour || authStatusCheckInFlight) return;
    authStatusCheckInFlight = true;
    const requestRevision = authStatusRevision;
    let shouldRender = false;
    try {
        const res = await fetch(`${window.location.origin}/api/auth/me`, {
            headers: { 'ngrok-skip-browser-warning': 'true' },
            cache: 'no-store'
        });
        if (requestRevision !== authStatusRevision) return;
        if (res.ok) {
            const data = await res.json();
            const previousUserId = currentUser?.id || null;
            currentUser = (data.authenticated && data.user) ? data.user : null;
            if (previousUserId !== (currentUser?.id || null)) cachedHistoryData = [];
            if (currentUser && currentUser.is_admin) {
                isAdminMode = true;
                document.getElementById('nav-admin').style.display = 'flex';
                document.getElementById('adminHeaderBadge').style.display = 'inline-flex';
            } else {
                isAdminMode = false;
                document.getElementById('nav-admin').style.display = 'none';
                document.getElementById('adminHeaderBadge').style.display = 'none';
            }
            shouldRender = true;
        } else if (res.status === 403) {
            const errorData = await res.json().catch(() => ({}));
            currentUser = null;
            isAdminMode = false;
            cachedHistoryData = [];
            document.getElementById('nav-admin').style.display = 'none';
            document.getElementById('adminHeaderBadge').style.display = 'none';
            document.getElementById('adminModal').style.display = 'none';
            closeHistoryModal();
            renderHistoryList([]);
            try {
                await fetch(`${window.location.origin}/api/auth/logout`, {
                    method: 'POST',
                    headers: { 'ngrok-skip-browser-warning': 'true' },
                    cache: 'no-store'
                });
            } catch (logoutError) {
                console.warn('[AUTH] Could not revoke the banned session:', logoutError);
            }
            if (notifyBan) {
                showToast(errorData.detail || "Tài khoản của bạn đã bị khóa.", "fa-solid fa-user-slash");
            }
            shouldRender = true;
        } else if (res.status === 401) {
            currentUser = null;
            isAdminMode = false;
            cachedHistoryData = [];
            document.getElementById('nav-admin').style.display = 'none';
            document.getElementById('adminHeaderBadge').style.display = 'none';
            shouldRender = true;
        } else {
            console.warn(`[AUTH] Session refresh returned HTTP ${res.status}.`);
        }
    } catch (error) {
        console.warn('[AUTH] Could not refresh the server session state:', error);
    } finally {
        authStatusCheckInFlight = false;
    }
    if (!shouldRender) return;
    renderSidebarUserProfile();
    applyStrictGuestRBAC();
    const authActions = document.getElementById('topbarAuthActions');
    if (authActions) authActions.style.display = currentUser ? 'none' : 'flex';
    const inboxButton = document.getElementById('topbarInboxButton');
    if (inboxButton) inboxButton.style.display = currentUser ? 'inline-flex' : 'none';
    if (currentUser) refreshNotificationBadge();
}

setInterval(() => {
    if (currentUser && !document.hidden && !activeGuidedTour) checkAuthStatus(true);
}, 3000);

function refreshVisibleData() {
    if (document.hidden || activeGuidedTour) return;
    checkAuthStatus(true);
    if (document.getElementById('forumModal')?.style.display === 'flex') fetchForumData(true);
    if (document.getElementById('historyModal')?.style.display === 'flex') fetchHistoryData(true);
}

window.addEventListener('focus', refreshVisibleData);
window.addEventListener('online', refreshVisibleData);
window.addEventListener('pageshow', refreshVisibleData);
document.addEventListener('visibilitychange', () => {
    if (!document.hidden) refreshVisibleData();
});

async function refreshNotificationBadge() {
    if (!currentUser || activeGuidedTour) return;
    try {
        const response = await fetch(`${window.location.origin}/api/notifications`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
            credentials: 'include',
            cache: 'no-store'
        });
        const data = await readInboxResponse(response);
        if (!Array.isArray(data.items)) {
            throw new Error('Dữ liệu hộp thư không chứa danh sách thông báo hợp lệ.');
        }
        const badge = document.getElementById('topbarInboxBadge');
        if (badge) {
            const count = Number(data.unread_count) || 0;
            badge.textContent = count > 99 ? '99+' : String(count);
            badge.style.display = count ? 'inline-flex' : 'none';
        }
    } catch (error) {
        console.warn('[INBOX] Could not refresh notification count:', error);
    }
}

async function readInboxResponse(response) {
    const body = await response.text();
    let data;
    try {
        data = JSON.parse(body);
    } catch {
        const message = body.trimStart().startsWith('<')
            ? 'Máy chủ trả về trang HTML thay vì dữ liệu hộp thư. Hãy kiểm tra API /api/notifications và khởi động lại backend FactAI Shield.'
            : 'Máy chủ trả về dữ liệu hộp thư không hợp lệ.';
        throw new Error(`${message} (HTTP ${response.status}).`);
    }
    if (!response.ok) throw new Error(data.detail || 'Không thể tải hộp thư.');
    return data;
}

async function openInbox() {
    if (!currentUser) {
        openAuthModal();
        return;
    }
    const modal = document.getElementById('inboxModal');
    const list = document.getElementById('inboxNotificationList');
    if (!modal || !list) return;
    modal.style.display = 'flex';
    await loadInboxNotifications();
}

async function loadInboxNotifications() {
    if (activeGuidedTour) return;
    const list = document.getElementById('inboxNotificationList');
    if (!list) return;

    const startDate = document.getElementById('inboxStartDate')?.value || '';
    const endDate = document.getElementById('inboxEndDate')?.value || '';
    if (startDate && endDate && startDate > endDate) {
        list.innerHTML = '<div class="inbox-empty">Ngày bắt đầu phải trước hoặc bằng ngày kết thúc.</div>';
        return;
    }

    const requestId = ++inboxLoadSequence;
    list.innerHTML = '<div class="inbox-empty"><i class="fa-solid fa-spinner fa-spin"></i> Đang tải hộp thư...</div>';
    const params = new URLSearchParams({
        keyword: document.getElementById('inboxKeyword')?.value.trim() || '',
        start_date: startDate,
        end_date: endDate
    });
    const readStatus = document.getElementById('inboxReadStatus')?.value || '';
    if (readStatus) params.set('is_read', readStatus);
    try {
        const response = await fetch(`${window.location.origin}/api/notifications?${params}`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
            credentials: 'include',
            cache: 'no-store'
        });
        const data = await readInboxResponse(response);
        if (requestId !== inboxLoadSequence) return;
        if (!Array.isArray(data.items)) {
            throw new Error('Dữ liệu hộp thư không chứa danh sách thông báo hợp lệ.');
        }
        list.innerHTML = data.items.map(item => `
            <div class="inbox-item-row">
                <button type="button" class="inbox-item ${item.is_read ? '' : 'unread'}"
                        onclick="openNotificationItem('${escapeHtml(item.id)}','${escapeHtml(item.post_id || '')}','${escapeHtml(item.type)}', this)">
                    <span class="inbox-item-icon"><i class="fa-solid ${item.type === 'ban' ? 'fa-user-slash' : item.type === 'moderation_removal' ? 'fa-trash-can' : item.type === 'report' ? 'fa-flag' : item.type === 'vote' ? 'fa-thumbs-up' : 'fa-comment'}"></i></span>
                    <span class="inbox-item-content"><strong>${escapeHtml(item.actor_name || 'FactAI Shield')}</strong><span>${escapeHtml(item.message)}</span><small>${escapeHtml(item.created_at || '')}</small></span>
                </button>
                ${item.type === 'report' ? '' : `
                    <button type="button" class="inbox-delete-btn" data-delete-notification="${escapeHtml(item.id)}"
                            aria-label="Xóa thông báo của ${escapeHtml(item.actor_name || 'FactAI Shield')}" title="Xóa thông báo">
                        <i class="fa-solid fa-trash-can" aria-hidden="true"></i>
                    </button>
                `}
            </div>
        `).join('') || '<div class="inbox-empty">Hộp thư của bạn đang trống.</div>';
        await refreshNotificationBadge();
    } catch (error) {
        if (requestId === inboxLoadSequence) {
            list.innerHTML = `<div class="inbox-empty">${escapeHtml(error.message || 'Không thể tải hộp thư.')}</div>`;
        }
    }
}

function searchInboxNotifications() {
    window.clearTimeout(inboxSearchTimer);
    inboxSearchTimer = window.setTimeout(loadInboxNotifications, 250);
}

async function deleteNotificationItem(notificationId, button) {
    if (!notificationId || button?.disabled) return;
    if (!window.confirm('Xóa thông báo này khỏi hộp thư?')) return;
    const row = button?.closest('.inbox-item-row');
    const parent = row?.parentNode;
    const nextSibling = row?.nextSibling;
    const savedRow = row?.cloneNode(true);
    row?.remove();
    if (button) {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>';
    }
    try {
        const response = await fetch(`${window.location.origin}/api/notifications/${encodeURIComponent(notificationId)}`, {
            method: 'DELETE',
            headers: { 'ngrok-skip-browser-warning': 'true' }
        });
        await readInboxResponse(response);
        showToast('Đã xóa thông báo.', 'fa-solid fa-trash-can');
        void refreshNotificationBadge();
    } catch (error) {
        if (savedRow && parent?.isConnected) {
            parent.insertBefore(savedRow, nextSibling?.parentNode === parent ? nextSibling : null);
        }
        showToast(error.message || 'Không thể xóa thông báo.', 'fa-solid fa-triangle-exclamation');
    } finally {
        if (button?.isConnected) {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            button.innerHTML = '<i class="fa-solid fa-trash-can" aria-hidden="true"></i>';
        }
    }
}

async function deleteAllNotifications(button) {
    if (button?.disabled) return;
    if (!window.confirm('Xóa toàn bộ thông báo khỏi hộp thư? Thao tác này không thể hoàn tác.')) return;
    const originalButtonContent = button?.innerHTML;
    const inboxList = document.getElementById('inboxNotificationList');
    const previousInboxMarkup = inboxList?.innerHTML;
    if (inboxList) inboxList.innerHTML = '<div class="inbox-empty">Đang xóa thông báo...</div>';
    if (button) {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
        button.innerHTML = '<i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i> Đang xóa...';
    }
    try {
        const response = await fetch(`${window.location.origin}/api/notifications`, {
            method: 'DELETE',
            headers: { 'ngrok-skip-browser-warning': 'true' }
        });
        const data = await readInboxResponse(response);
        showToast(`Đã xóa ${Number(data.deleted_count) || 0} thông báo.`, 'fa-solid fa-trash-can');
        if (inboxList) inboxList.innerHTML = '<div class="inbox-empty">Hộp thư của bạn đang trống.</div>';
        void refreshNotificationBadge();
    } catch (error) {
        if (inboxList && previousInboxMarkup !== undefined) inboxList.innerHTML = previousInboxMarkup;
        showToast(error.message || 'Không thể xóa toàn bộ thông báo.', 'fa-solid fa-triangle-exclamation');
    } finally {
        if (button) {
            button.disabled = false;
            button.removeAttribute('aria-busy');
            button.innerHTML = originalButtonContent;
        }
    }
}

document.addEventListener('click', event => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest('.inbox-delete-btn');
    if (!button) return;
    event.preventDefault();
    event.stopPropagation();
    deleteNotificationItem(button.dataset.deleteNotification, button);
});

async function openNotificationItem(notificationId, postId, type, button) {
    if (button?.disabled) return;
    const notificationIcon = button?.querySelector('.inbox-item-icon i');
    const originalIconClass = notificationIcon?.className;
    const wasUnread = button?.classList.contains('unread') || false;
    button?.classList.remove('unread');
    if (button) {
        button.disabled = true;
        button.setAttribute('aria-busy', 'true');
    }
    if (notificationIcon) notificationIcon.className = 'fa-solid fa-spinner fa-spin';
    try {
        if (type !== 'report' && notificationId) {
            try {
                const response = await fetch(`${window.location.origin}/api/notifications/${encodeURIComponent(notificationId)}/read`, {
                    method: 'POST',
                    headers: { 'ngrok-skip-browser-warning': 'true' }
                });
                if (!response.ok) throw new Error('Không thể cập nhật trạng thái đã đọc.');
                void refreshNotificationBadge();
            } catch (error) {
                if (wasUnread) button?.classList.add('unread');
                console.error('[INBOX] Could not mark notification read:', error);
                showToast(error.message || 'Không thể cập nhật trạng thái thông báo.', 'fa-solid fa-triangle-exclamation');
                return;
            }
        }
        document.getElementById('inboxModal').style.display = 'none';
        if (type === 'report' && isAdminMode) {
            openAdminDashboard();
            switchAdminTab('tab-admin-reports', document.getElementById('tabAdminBtnReports'));
            return;
        }
        if (postId) {
            try {
                const response = await fetch(`${window.location.origin}/api/forum/${encodeURIComponent(postId)}`, {
                    headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' }
                });
                if (!response.ok) throw new Error('Không tìm thấy bài viết.');
                const post = await response.json();
                isForumModalDetail = true;
                openReportDetailModalWithItem(post);
            } catch (error) {
                showToast(error.message || 'Không thể mở bài viết.', 'fa-solid fa-triangle-exclamation');
            }
        }
    } finally {
        if (button?.isConnected) {
            button.disabled = false;
            button.removeAttribute('aria-busy');
        }
        if (notificationIcon?.isConnected) notificationIcon.className = originalIconClass;
    }
    refreshNotificationBadge();
}

setInterval(refreshNotificationBadge, 30000);

function applyStrictGuestRBAC() {
    const userInput = document.getElementById('userInput');
    if (!userInput) return;

    if (!currentUser) {
        userInput.placeholder = "🔒 Vui lòng đăng nhập để bắt đầu phiên kiểm duyệt thông tin...";
        userInput.onclick = () => { triggerGuardedFactCheck(); };
    } else {
        userInput.placeholder = "Nhập câu hỏi, dán link hoặc tệp tin để kiểm duyệt với Exa Agent...";
        userInput.onclick = null;
    }
}

function renderSidebarUserProfile() {
    const authActions = document.getElementById('topbarAuthActions');
    if (authActions) authActions.style.display = currentUser ? 'none' : 'flex';
    const inboxButton = document.getElementById('topbarInboxButton');
    if (inboxButton) inboxButton.style.display = currentUser ? 'inline-flex' : 'none';
    if (currentUser) refreshNotificationBadge();
    const container = document.getElementById('sidebarUserSection');
    if (!container) return;

    if (currentUser) {
        const initial = (currentUser.username || "U").substring(0, 1).toUpperCase();
        const displayName = currentUser.fullname || currentUser.username;
        const adminPill = (isAdminMode && currentUser.is_admin) ? `admin-status` : ``;
        const avatarClass = (isAdminMode && currentUser.is_admin) ? `user-avatar-circle admin-avatar` : `user-avatar-circle`;

        let adminMenuItem = '';
        if (isAdminMode && currentUser.is_admin) {
            adminMenuItem = `
                <button type="button" class="user-menu-item admin-item" onclick="openAdminDashboard()">
                    <i class="fa-solid fa-shield-halved" style="color:#ef4444;"></i> <span>Bảng điều khiển Admin</span>
                </button>
            `;
        }

        container.innerHTML = `
            <div class="user-profile-card" id="userProfileTrigger" onclick="toggleUserMenuPopover(event)">
                <div class="${avatarClass}" id="sidebarUserAvatar">${escapeHtml(initial)}</div>
                <div class="user-profile-meta">
                    <span class="user-profile-name" title="${escapeHtml(displayName)}">${escapeHtml(displayName)}</span>
                    <span class="user-profile-status ${adminPill}">
                        <span class="status-mini-dot"></span> ${(isAdminMode && currentUser.is_admin) ? 'Quản Trị Viên' : 'Đã kết nối'}
                    </span>
                </div>
                <i class="fa-solid fa-chevron-up user-profile-arrow"></i>
            </div>

            <div class="user-menu-popover" id="userMenuPopover">
                ${adminMenuItem}
                <button type="button" class="user-menu-item" onclick="openAccountModal()">
                    <i class="fa-solid fa-user-gear" style="color:var(--accent-cyan);"></i> <span>Quản lý tài khoản</span>
                </button>
                <button type="button" class="user-menu-item danger-item" onclick="logoutUser()">
                    <i class="fa-solid fa-right-from-bracket" style="color:#ef4444;"></i> <span>Đăng xuất</span>
                </button>
            </div>
        `;
        renderAvatarElement(document.getElementById('sidebarUserAvatar'), currentUser);
    } else {
        container.innerHTML = `
            <button type="button" class="guest-login-btn" onclick="openAuthModal()">
                <i class="fa-solid fa-right-to-bracket motion-icon"></i> <span class="guest-btn-text">Đăng nhập / Đăng ký</span>
            </button>
        `;
    }
}

function toggleUserMenuPopover(event) {
    if (event) event.stopPropagation();
    const pop = document.getElementById('userMenuPopover');
    if (pop) pop.classList.toggle('open');
}

document.addEventListener('click', (e) => {
    const pop = document.getElementById('userMenuPopover');
    const trigger = document.getElementById('userProfileTrigger');
    if (pop && pop.classList.contains('open')) {
        if (!pop.contains(e.target) && (!trigger || !trigger.contains(e.target))) {
            pop.classList.remove('open');
        }
    }

    document.querySelectorAll('.share-popover-menu.open').forEach(menu => {
        const container = menu.closest('.share-popover-container');
        if (!container || !container.contains(e.target)) {
            menu.classList.remove('open');
        }
    });
});

function openAuthModal(actionAfterSuccess = null) {
    pendingAuthAction = actionAfterSuccess;
    hideAuthError();
    document.getElementById('authModal').style.display = 'flex';
    switchAuthTab('login');
}

function closeAuthModal() {
    document.getElementById('authModal').style.display = 'none';
    hideAuthError();
}

function switchAuthTab(tab) {
    hideAuthError();
    const tabLogin = document.getElementById('tabBtnLogin');
    const tabReg = document.getElementById('tabBtnRegister');
    const tabForgot = document.getElementById('tabBtnForgot');
    const formLogin = document.getElementById('loginForm');
    const formReg = document.getElementById('registerForm');
    const forgotContainer = document.getElementById('forgotPasswordContainer');
    const title = document.getElementById('authModalTitle');

    tabLogin.classList.remove('active');
    tabReg.classList.remove('active');
    tabForgot.classList.remove('active');
    formLogin.style.display = 'none';
    formReg.style.display = 'none';
    forgotContainer.style.display = 'none';

    if (tab === 'login') {
        tabLogin.classList.add('active');
        formLogin.style.display = 'flex';
        title.textContent = "Đăng Nhập FactAI";
        setTimeout(() => document.getElementById('loginIdentifier')?.focus(), 50);
    } else if (tab === 'register') {
        tabReg.classList.add('active');
        formReg.style.display = 'flex';
        title.textContent = "Đăng Ký Tài Khoản Mới";
        setTimeout(() => document.getElementById('regUsername')?.focus(), 50);
    } else if (tab === 'forgot') {
        tabForgot.classList.add('active');
        forgotContainer.style.display = 'flex';
        title.textContent = "Khôi Phục Mật Khẩu Qua Gmail";
        resetForgotFlow();
    }
}

function showAuthError(msg) {
    const badge = document.getElementById('authErrorBadge');
    const text = document.getElementById('authErrorText');
    if (badge && text) {
        text.textContent = msg || "Đã xảy ra sự cố xác thực. Vui lòng thử lại!";
        badge.style.display = 'flex';
    }
}

function hideAuthError() {
    const badge = document.getElementById('authErrorBadge');
    if (badge) badge.style.display = 'none';
}

function validateRegisterPasswordMatch() {
    const passEl = document.getElementById('regPassword');
    const confirmEl = document.getElementById('regConfirmPassword');
    const msgEl = document.getElementById('regPasswordMismatchMsg');
    const submitBtn = document.getElementById('regSubmitBtn');

    if (!passEl || !confirmEl || !msgEl) return true;

    const pass = passEl.value;
    const confirmVal = confirmEl.value;

    if (confirmVal.length > 0 && pass !== confirmVal) {
        confirmEl.classList.add('input-invalid');
        msgEl.style.display = 'flex';
        if (submitBtn) submitBtn.disabled = true;
        return false;
    } else {
        confirmEl.classList.remove('input-invalid');
        msgEl.style.display = 'none';
        if (submitBtn) submitBtn.disabled = false;
        return true;
    }
}

function toggleAdminMasterKeyField(checkbox) {
    const group = document.getElementById('adminMasterKeyGroup');
    const masterInput = document.getElementById('adminMasterKeyInput');
    if (!group) return;
    if (checkbox && checkbox.checked) {
        group.style.display = 'flex';
        if (masterInput) masterInput.focus();
    } else {
        group.style.display = 'none';
        if (masterInput) masterInput.value = '';
    }
}

async function handleLoginSubmit(e) {
    e.preventDefault();
    hideAuthError();

    const identifier = document.getElementById('loginIdentifier').value.trim();
    const password = document.getElementById('loginPassword').value.trim();
    const isAdminChecked = document.getElementById('loginIsAdminCheck')?.checked || false;
    const masterKey = (document.getElementById('adminMasterKeyInput')?.value || "").trim();
    const btn = document.getElementById('loginSubmitBtn');

    if (!identifier || !password) {
        showAuthError("Vui lòng nhập đầy đủ tên tài khoản/email và mật khẩu.");
        return;
    }

    if (isAdminChecked && !masterKey) {
        showAuthError("Vui lòng nhập Mã khóa Quản trị Master Key để đăng nhập quyền Admin.");
        return;
    }

    await handleAsyncButton(btn, "Đang xác thực...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/auth/login`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({
                    username_or_email: identifier,
                    password: password,
                    is_admin_mode: isAdminChecked,
                    admin_key: isAdminChecked ? masterKey : null
                })
            });
            const data = await res.json();

            if (!res.ok) {
                const errorMsg = data.message || data.detail || "Tên tài khoản hoặc mật khẩu không chính xác.";
                showAuthError(errorMsg);
                showToast(errorMsg, "fa-solid fa-triangle-exclamation");
                return;
            }

            if (isAdminChecked && data.user && data.user.is_admin) {
                isAdminMode = true;
                adminMasterKey = masterKey;
                document.getElementById('nav-admin').style.display = 'flex';
                document.getElementById('adminHeaderBadge').style.display = 'inline-flex';
                showToast("Đã kích hoạt chế độ Quản trị viên (Admin Mode)!", "fa-solid fa-shield-virus");
            } else {
                isAdminMode = false;
                adminMasterKey = "";
                document.getElementById('nav-admin').style.display = 'none';
                document.getElementById('adminHeaderBadge').style.display = 'none';
            }

            if (currentUser?.id !== data.user?.id) cachedHistoryData = [];
            currentUser = data.user;
            renderSidebarUserProfile();
            applyStrictGuestRBAC();
            closeAuthModal();
            showToast(`Chào mừng trở lại, ${currentUser.fullname || currentUser.username}!`, "fa-solid fa-circle-check");

            await loadConfig();
            await fetchHistoryData(true);

            if (typeof pendingAuthAction === 'function') {
                const cb = pendingAuthAction;
                pendingAuthAction = null;
                cb();
            }
        } catch(err) {
            showAuthError("Không thể kết nối đến máy chủ xác thực. Vui lòng thử lại!");
        }
    });
}

async function handleRegisterSubmit(e) {
    e.preventDefault();
    hideAuthError();

    const username = document.getElementById('regUsername').value.trim();
    const fullname = document.getElementById('regFullname').value.trim();
    const email = document.getElementById('regEmail').value.trim().toLowerCase();
    const password = document.getElementById('regPassword').value.trim();
    const confirmPassword = document.getElementById('regConfirmPassword').value.trim();
    const btn = document.getElementById('regSubmitBtn');

    if (password !== confirmPassword) {
        showAuthError("Mật khẩu xác nhận không trùng khớp với mật khẩu đã nhập!");
        return;
    }

    await handleAsyncButton(btn, "Đang tạo tài khoản...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/auth/register`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({
                    username, email, password,
                    confirm_password: confirmPassword,
                    fullname: fullname || ""
                })
            });
            const data = await res.json();

            if (!res.ok) {
                const errorMsg = data.message || data.detail || "Đăng ký không thành công.";
                showAuthError(errorMsg);
                showToast(errorMsg, "fa-solid fa-triangle-exclamation");
                return;
            }

            if (currentUser?.id !== data.user?.id) cachedHistoryData = [];
            currentUser = data.user;
            isAdminMode = false;
            adminMasterKey = "";
            document.getElementById('nav-admin').style.display = 'none';
            document.getElementById('adminHeaderBadge').style.display = 'none';

            renderSidebarUserProfile();
            applyStrictGuestRBAC();
            closeAuthModal();
            showToast("Đăng ký tài khoản thành công!", "fa-solid fa-circle-check");

            await loadConfig();
            await fetchHistoryData(true);

            if (typeof pendingAuthAction === 'function') {
                const cb = pendingAuthAction;
                pendingAuthAction = null;
                cb();
            }
        } catch(err) {
            showAuthError("Lỗi kết nối máy chủ khi đăng ký.");
        }
    });
}

/* ==============================================================================
   13. FORGOT PASSWORD (Gmail 2-Step OTP)
   ============================================================================== */
let forgotTargetEmail = "";
let forgotTargetUsername = "";

function resetForgotFlow() {
    document.getElementById('forgotStep1Form').style.display = 'flex';
    document.getElementById('forgotStep2Form').style.display = 'none';
    document.getElementById('forgotUsernameInput').value = '';
    document.getElementById('forgotEmailInput').value = '';
    document.getElementById('forgotTokenInput').value = '';
    document.getElementById('forgotNewPassInput').value = '';
    document.getElementById('forgotConfirmPassInput').value = '';
    forgotTargetEmail = "";
    forgotTargetUsername = "";
    setTimeout(() => document.getElementById('forgotUsernameInput')?.focus(), 50);
}

async function handleForgotStep1Submit(e) {
    e.preventDefault();
    hideAuthError();

    const username = document.getElementById('forgotUsernameInput').value.trim();
    const email = document.getElementById('forgotEmailInput').value.trim().toLowerCase();
    const btn = document.getElementById('forgotStep1Btn');

    if (!username || !email) {
        showAuthError("Vui lòng nhập đầy đủ Tên tài khoản và Địa chỉ Gmail đã đăng ký.");
        return;
    }

    await handleAsyncButton(btn, "Đang đối soát DB & Gửi OTP...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/auth/forgot-password`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({
                    username: username,
                    email: email
                })
            });
            const data = await res.json();

            if (!res.ok) {
                showAuthError(data.message || "Tên tài khoản hoặc địa chỉ Gmail không chính xác.");
                return;
            }

            forgotTargetEmail = email;
            forgotTargetUsername = username;
            document.getElementById('forgotTargetEmailDisplay').textContent = email;
            document.getElementById('forgotStep1Form').style.display = 'none';
            document.getElementById('forgotStep2Form').style.display = 'flex';
            showToast("Mã xác thực OTP 6 số đã được gửi qua Gmail!", "fa-solid fa-envelope");
            setTimeout(() => document.getElementById('forgotTokenInput')?.focus(), 50);
        } catch (err) {
            showAuthError("Lỗi kết nối máy chủ khi gửi mã OTP khôi phục.");
        }
    });
}

async function handleForgotStep2Submit(e) {
    e.preventDefault();
    hideAuthError();

    const token = document.getElementById('forgotTokenInput').value.trim();
    const newPass = document.getElementById('forgotNewPassInput').value.trim();
    const confirmPass = document.getElementById('forgotConfirmPassInput').value.trim();
    const btn = document.getElementById('forgotStep2Btn');

    if (newPass !== confirmPass) {
        showAuthError("Mật khẩu xác nhận không trùng khớp!");
        return;
    }

    await handleAsyncButton(btn, "Đang đặt lại mật khẩu...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/auth/reset-password`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({
                    token: token,
                    new_password: newPass,
                    confirm_password: confirmPass
                })
            });
            const data = await res.json();

            if (!res.ok) {
                showAuthError(data.message || "Mã xác thực không đúng hoặc đã hết hạn.");
                return;
            }

            showToast("Đặt lại mật khẩu thành công! Vui lòng đăng nhập lại.", "fa-solid fa-circle-check");
            switchAuthTab('login');
            document.getElementById('loginIdentifier').value = forgotTargetUsername || forgotTargetEmail;
        } catch (err) {
            showAuthError("Lỗi kết nối máy chủ khi cập nhật mật khẩu mới.");
        }
    });
}

/* ==============================================================================
   14. ACCOUNT MANAGEMENT
   ============================================================================== */
function openAccountModal() {
    if (!currentUser) {
        openAuthModal();
        return;
    }
    const pop = document.getElementById('userMenuPopover');
    if (pop) pop.classList.remove('open');

    renderAvatarElement(document.getElementById('accModalAvatar'), currentUser);
    document.getElementById('accModalUsername').textContent = currentUser.fullname ? `${currentUser.fullname} (@${currentUser.username})` : `@${currentUser.username}`;
    document.getElementById('accModalEmail').textContent = currentUser.email;
    document.getElementById('accModalCreated').textContent = `Ngày tạo: ${currentUser.created_at || 'Mới khởi tạo'}`;

    document.getElementById('oldPassword').value = '';
    document.getElementById('newPassword').value = '';
    document.getElementById('confirmNewPassword').value = '';

    document.getElementById('accountModal').style.display = 'flex';
}

function renderAvatarElement(element, user) {
    if (!element) return;
    const initial = (user?.username || "U").substring(0, 1).toUpperCase();
    element.classList.toggle(
        'admin-avatar',
        Boolean(isAdminMode && user?.is_admin)
    );
    element.replaceChildren();
    element.style.backgroundImage = 'none';
    const avatarUrl = String(user?.avatar_url || '');
    if (/^\/uploads\/avatars\/avatar_[a-f0-9]{32}\.(?:jpg|png|webp|gif|bmp)$/i.test(avatarUrl)) {
        const image = document.createElement('img');
        image.className = 'user-avatar-image';
        image.src = avatarUrl;
        image.alt = '';
        element.appendChild(image);
    } else {
        element.textContent = initial;
    }
}

function syncCurrentAvatar(avatarUrl) {
    currentUser = { ...currentUser, avatar_url: avatarUrl || '' };
    renderSidebarUserProfile();
    renderAvatarElement(document.getElementById('accModalAvatar'), currentUser);
}

async function uploadUserAvatar(event) {
    const input = event?.currentTarget;
    const file = input?.files?.[0];
    if (!file) return;
    const formData = new FormData();
    formData.append('file', file);
    try {
        const response = await fetch('/api/auth/avatar', { method: 'POST', body: formData });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Không thể cập nhật ảnh đại diện.');
        syncCurrentAvatar(data.avatar_url);
        showToast('Đã cập nhật ảnh đại diện.', 'fa-solid fa-circle-check');
    } catch (error) {
        showToast(error.message || 'Không thể cập nhật ảnh đại diện.', 'fa-solid fa-triangle-exclamation');
    } finally {
        if (input) input.value = '';
    }
}

async function resetUserAvatar() {
    const button = document.getElementById('btnResetAvatar');
    if (button?.disabled) return;
    try {
        const response = await fetch('/api/auth/avatar', { method: 'DELETE' });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Không thể đặt lại ảnh đại diện.');
        syncCurrentAvatar('');
        showToast('Đã khôi phục avatar mặc định.', 'fa-solid fa-circle-check');
    } catch (error) {
        showToast(error.message || 'Không thể đặt lại ảnh đại diện.', 'fa-solid fa-triangle-exclamation');
    }
}

function closeAccountModal() {
    document.getElementById('accountModal').style.display = 'none';
}

async function handleChangePasswordSubmit(e) {
    e.preventDefault();
    const oldPassword = document.getElementById('oldPassword').value.trim();
    const newPassword = document.getElementById('newPassword').value.trim();
    const confirmNewPassword = document.getElementById('confirmNewPassword').value.trim();
    const btn = document.getElementById('btnChangePassSubmit');

    if (newPassword !== confirmNewPassword) {
        alert("Mật khẩu mới xác nhận không khớp!");
        return;
    }

    await handleAsyncButton(btn, "Đang cập nhật...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/auth/change-password`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({ old_password: oldPassword, new_password: newPassword })
            });
            const data = await res.json();
            if (!res.ok) {
                alert(data.detail || "Không thể đổi mật khẩu.");
                return;
            }
            showToast("Đổi mật khẩu thành công!", "fa-solid fa-key");
            closeAccountModal();
        } catch(err) {
            alert("Lỗi kết nối khi gửi yêu cầu đổi mật khẩu.");
        }
    });
}

async function logoutUser() {
    try {
        await fetch(`${window.location.origin}/api/auth/logout`, {
            method: 'POST',
            headers: { 'ngrok-skip-browser-warning': 'true' }
        });
    } catch(e) {}

    currentUser = null;
    isAdminMode = false;
    adminMasterKey = "";

    const savedTheme = localStorage.getItem('factai_theme');
    localStorage.clear();
    if (savedTheme) localStorage.setItem('factai_theme', savedTheme);
    sessionStorage.clear();

    document.getElementById('nav-admin').style.display = 'none';
    document.getElementById('adminHeaderBadge').style.display = 'none';
    renderSidebarUserProfile();
    applyStrictGuestRBAC();
    closeAccountModal();
    showToast("Đã đăng xuất tài khoản an toàn!", "fa-solid fa-right-from-bracket");
    cachedHistoryData = [];
    renderHistoryList([]);
    await loadConfig();
    navigateToHome();
}

/* ==============================================================================
   15. CONFIGURATION (BYOK)
   ============================================================================== */
const DEFAULT_MODEL_ID = 'google/gemma-4-26b-a4b-it';

function syncModelLabels(model) {
    const modelName = String(model || DEFAULT_MODEL_ID);
    const activeModel = document.getElementById('activeModelBadge');
    const heroModel = document.querySelector('[data-hero-model]');
    if (activeModel) activeModel.textContent = modelName;
    if (heroModel) heroModel.textContent = modelName;
}

function updateMaxFileWordsHint(value) {
    const hint = document.getElementById('cfgMaxFileWordsChars');
    if (!hint) return;
    const words = parseInt(value ?? document.getElementById('cfgMaxFileWords')?.value, 10);
    hint.textContent = Number.isFinite(words) && words > 0
        ? `≈ ${new Intl.NumberFormat('vi-VN').format(words * 6)} ký tự (ước tính)`
        : '1 từ ≈ 6 ký tự';
}

async function loadConfig() {
    if (activeGuidedTour) return;
    try {
        const res = await fetch(`${window.location.origin}/api/config`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' }
        });
        if (res.ok) {
            const data = await res.json();
            const model = data.model || DEFAULT_MODEL_ID;
            document.getElementById('cfgModel').value = model;
            document.getElementById('cfgOpenRouterApiKey').value = data.api_key || '';
            document.getElementById('cfgExaApiKey').value = data.exa_api_key || '';
            document.getElementById('cfgExaAgentEffort').value = data.exa_agent_effort || 'medium';
            document.getElementById('cfgExaAgentTimeoutSeconds').value = data.exa_agent_timeout_seconds ?? 120;
            document.getElementById('cfgExaAgentMaxCostDollars').value = data.exa_agent_max_cost_dollars ?? 1;
            document.getElementById('cfgExaMaxResults').value = data.exa_max_results ?? 5;
            document.getElementById('cfgExaIncludeDomains').value = data.exa_include_domains || '';
            document.getElementById('cfgExaExcludeDomains').value = data.exa_exclude_domains ??
                'facebook.com, fb.com, tiktok.com, youtube.com, youtu.be, threads.net, twitter.com, x.com, reddit.com, instagram.com, zalo.me, telegram.org, t.me, weibo.com, douyin.com, pinterest.com, linkedin.com';
            document.getElementById('cfgCorePrompt').value = data.core_system_prompt || '';
            document.getElementById('cfgOutputFormatPrompt').value = data.output_format_prompt || '';
            document.getElementById('cfgMaxPromptWords').value = data.max_prompt_words || 3500;
            document.getElementById('cfgMaxFiles').value = data.max_files || 5;
            document.getElementById('cfgMaxUrlWords').value = data.max_url_words || 3500;
            document.getElementById('cfgMaxFileWords').value = data.max_file_words || 6000;
            updateMaxFileWordsHint(data.max_file_words || 6000);
            currentLimits = {
                max_prompt_words: data.max_prompt_words || 3500,
                max_files: data.max_files || 5,
                max_url_words: data.max_url_words || 3500,
                max_file_words: data.max_file_words || 6000
            };
            syncModelLabels(model);
        }
    } catch (e) {}
}

function openSettings() { document.getElementById('settingsModal').style.display = 'flex'; }
function closeSettings() { document.getElementById('settingsModal').style.display = 'none'; }

async function saveSettings() {
    if (!currentUser) {
        openAuthModal();
        return;
    }
    const saveBtn = document.getElementById('btnSaveSettings');
    const model = document.getElementById('cfgModel').value;
    const api_key = document.getElementById('cfgOpenRouterApiKey').value.trim();
    const exa_api_key = document.getElementById('cfgExaApiKey').value.trim();
    const exa_agent_effort = document.getElementById('cfgExaAgentEffort').value;
    const exa_agent_timeout_seconds = parseInt(document.getElementById('cfgExaAgentTimeoutSeconds').value, 10);
    const exa_agent_max_cost_dollars = parseFloat(document.getElementById('cfgExaAgentMaxCostDollars').value);
    const exa_max_results = parseInt(document.getElementById('cfgExaMaxResults').value, 10);
    const exa_include_domains = document.getElementById('cfgExaIncludeDomains').value.trim();
    const exa_exclude_domains = document.getElementById('cfgExaExcludeDomains').value.trim();
    const output_format_prompt = document.getElementById('cfgOutputFormatPrompt').value;
    const max_prompt_words = parseInt(document.getElementById('cfgMaxPromptWords').value) || 3500;
    const max_files = parseInt(document.getElementById('cfgMaxFiles').value) || 5;
    const max_url_words = parseInt(document.getElementById('cfgMaxUrlWords').value) || 3500;
    const max_file_words = parseInt(document.getElementById('cfgMaxFileWords').value);
    if (!api_key) {
        alert("Vui lòng nhập OpenRouter API Key.");
        return;
    }
    if (!Number.isInteger(max_file_words) || max_file_words < 500 || max_file_words > 200000) {
        alert("Giới hạn từ tệp phải nằm trong khoảng 500 đến 200.000.");
        switchTab('tab-quota', document.getElementById('tabBtnQuota'));
        return;
    }
    if (!Number.isInteger(exa_max_results) || exa_max_results < 1 || exa_max_results > 20) {
        alert("Số kết quả Exa phải nằm trong khoảng từ 1 đến 20.");
        switchTab('tab-exa-search', document.getElementById('tabBtnExaSearch'));
        return;
    }
    if (!Number.isInteger(exa_agent_timeout_seconds) || exa_agent_timeout_seconds < 15 || exa_agent_timeout_seconds > 900) {
        alert("Thời gian chờ Exa Agent phải nằm trong khoảng từ 15 đến 900 giây.");
        switchTab('tab-exa-search', document.getElementById('tabBtnExaSearch'));
        return;
    }
    if (!Number.isFinite(exa_agent_max_cost_dollars) || exa_agent_max_cost_dollars < 1 || exa_agent_max_cost_dollars > 100) {
        alert("Trần chi phí Exa Agent phải nằm trong khoảng từ 1 đến 100 USD.");
        switchTab('tab-exa-search', document.getElementById('tabBtnExaSearch'));
        return;
    }
    await handleAsyncButton(saveBtn, "Đang lưu...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/config`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({
                    model, api_key, exa_api_key, exa_agent_effort,
                    exa_agent_timeout_seconds, exa_agent_max_cost_dollars,
                    exa_max_results, exa_include_domains, exa_exclude_domains,
                    output_format_prompt, max_prompt_words, max_files, max_url_words,
                    max_file_words
                })
            });
            const data = await res.json();
            if (res.ok) {
                currentLimits = {
                    max_prompt_words, max_files, max_url_words, max_file_words
                };
                syncModelLabels(model);
                closeSettings();
                showToast("Đã lưu cấu hình và mã hóa 2 chiều API Key an toàn!", "fa-solid fa-shield-halved");
            } else {
                alert(data.detail || "Không thể lưu cấu hình.");
            }
        } catch(e) {
            alert("Lỗi kết nối khi lưu cấu hình.");
        }
    });
}

async function confirmResetSettings() {
    if (!currentUser) return;
    const resetBtn = document.getElementById('btnResetSettings');
    const confirmed = confirm("Bạn có chắc chắn muốn xóa cấu hình riêng và khôi phục về mặc định gốc của hệ thống?");
    if (!confirmed) return;

    await handleAsyncButton(resetBtn, "Đang khôi phục...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/config/reset`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' }
            });
            if (res.ok) {
                await loadConfig();
                showToast("Đã khôi phục về cấu hình mặc định gốc thành công!", "fa-solid fa-rotate-left");
            }
        } catch(e) {}
    });
}

function switchTab(tabId, btnElement) {
    document.querySelectorAll('#settingsModal .tab-btn').forEach(btn => btn.classList.remove('active'));
    document.querySelectorAll('#settingsModal .tab-content').forEach(content => content.classList.remove('active'));
    if (btnElement) btnElement.classList.add('active');
    const targetContent = document.getElementById(tabId);
    if (targetContent) targetContent.classList.add('active');
}

function toggleApiKeyVisibility(inputId, iconId) {
    const input = document.getElementById(inputId);
    const icon = document.getElementById(iconId);
    if (!input || !icon) return;
    if (input.type === 'password') {
        input.type = 'text';
        icon.className = 'fa-solid fa-eye-slash';
    } else {
        input.type = 'password';
        icon.className = 'fa-solid fa-eye';
    }
}

function triggerGuardedFactCheck() {
    if (!currentUser) {
        openAuthModal(() => { showDemo(); });
        return;
    }
    showDemo();
}

function triggerGuardedHistory() {
    if (!currentUser) {
        openAuthModal(() => { openHistoryModal(); });
        return;
    }
    openHistoryModal();
}

function triggerGuardedSettings() {
    if (!currentUser) {
        openAuthModal(() => { openSettings(); });
        return;
    }
    openSettings();
}

/* ==============================================================================
   16. MULTI-SESSION ENGINE
   ============================================================================== */
function buildFastSessionTitle(promptText, urls = [], files = [], urlTitles = []) {
    const rawPrompt = String(promptText || "");
    const urlList = [...(Array.isArray(urls) ? urls : []), ...(rawPrompt.match(/https?:\/\/[^\s<>\"']+/gi) || [])];
    const fileList = Array.isArray(files) ? files : [];
    let clean = rawPrompt.replace(/https?:\/\/[^\s<>\"']+/gi, " ");
    clean = clean.replace(
        /^\s*(?:(?:hãy\s+)?(?:kiểm tra|kiểm duyệt|xác minh|kiểm chứng|thẩm định)(?:\s+giúp\s+(?:tôi|mình))?(?:\s+(?:thông tin|nội dung|điều này))?|cho\s+hỏi|đây\s+có\s+phải\s+là)\s*[:,-]?\s*/i,
        ""
    );
    clean = clean.replace(/(?:[a-z]:)?[\\/](?:[^\\/\s]+[\\/])*[^\\/\s]+/gi, " ");
    clean = clean.replace(/\s+/g, " ").trim();
    clean = (clean.match(/^[^.!?]+(?:[.!?]|$)/) || [""])[0].replace(/[.!?]+$/, "").trim();
    if (clean && clean.split(/\s+/).length <= 8 && (fileList.length || urlList.length)) {
        if (fileList.length) {
            const file = fileList[0] || {};
            const filename = String(file.name || file.filename || "");
            const extension = filename.split(".").pop().toLowerCase();
            const mime = String(file.type || "").toLowerCase();
            const kind = mime.startsWith("video/") || ["mp4", "webm", "mov", "avi", "mkv", "flv", "wmv"].includes(extension)
                ? "video"
                : mime.startsWith("audio/") || ["mp3", "wav", "ogg", "m4a", "aac", "flac", "opus", "wma"].includes(extension)
                    ? "âm thanh"
                    : mime.startsWith("image/") || ["jpg", "jpeg", "png", "webp", "gif", "bmp"].includes(extension)
                        ? "ảnh"
                        : "tài liệu";
            clean = `Thẩm định ${kind} — ${clean}`;
        } else {
            try {
                const domain = new URL(String(urlList[0])).hostname
                    .replace(/^www\./i, "").split(".")[0]
                    .replace(/[-_]+/g, " ")
                    .replace(/\b\w/g, char => char.toUpperCase());
                clean = domain ? `Kiểm chứng ${domain} — ${clean}` : clean;
            } catch {}
        }
    }
    if (!clean && urlList.length) {
        const url = String(urlList[0] || "");
        const pageTitle = String(getUrlTitle(url, urlTitles) || "").split(" — ")[0].trim();
        let publisher = "";
        try {
            const hostname = new URL(url).hostname.replace(/^www\./i, "").split(".")[0].toLowerCase();
            const knownPublishers = {
                vnexpress: "VnExpress",
                dantri: "Dân Trí",
                tuoitre: "Tuổi Trẻ",
                thanhnien: "Thanh Niên"
            };
            publisher = knownPublishers[hostname] || hostname.replace(/[-_]+/g, " ").replace(/\b\w/g, char => char.toUpperCase());
        } catch { }
        clean = pageTitle ? `${publisher}: ${pageTitle}` : publisher;
    }

    if (!clean && fileList.length) {
        const file = fileList[0] || {};
        const filename = String(file.name || file.filename || "").replace(/^\d{8,}[_-]+/, "").replace(/[\\/]/g, " ").trim();
        const extension = filename.split(".").pop().toLowerCase();
        const mime = String(file.type || "").toLowerCase();
        const kind = mime.startsWith("video/") || ["mp4", "webm", "mov", "avi", "mkv", "flv", "wmv"].includes(extension)
            ? "Video"
            : mime.startsWith("audio/") || ["mp3", "wav", "ogg", "m4a", "aac", "flac", "opus", "wma"].includes(extension)
                ? "Âm thanh"
                : mime.startsWith("image/") || ["jpg", "jpeg", "png", "webp", "gif", "bmp"].includes(extension)
                    ? "Hình ảnh"
                    : "Tài liệu";
        clean = `${kind}${filename ? `: ${filename}` : ""}`;
    }
    clean = clean || "Kiểm chứng thông tin";
    const words = clean.split(/\s+/).filter(Boolean);
    if (words.length > 12) clean = `${words.slice(0, 12).join(" ")}...`;
    clean = clean.replace(/https?:\/\/\S+/gi, "").replace(/(?:[a-z]:)?[\\/][^\s]+/gi, "").trim();
    if (clean.length > 55) {
        const trimmed = clean.slice(0, 52).replace(/\s+\S*$/, "").trim();
        clean = `${trimmed || clean.slice(0, 52)}...`;
    }
    clean = clean ? clean.charAt(0).toLocaleUpperCase("vi-VN") + clean.slice(1) : "";
    return clean || "Kiểm chứng thông tin";
}

function generateSessionTitle(promptText, urls = [], files = [], urlTitles = []) {
    return buildFastSessionTitle(promptText, urls, files, urlTitles);
}

function normalizeSessionTitleKey(title) {
    return removeVietnameseTones(String(title || ""))
        .replace(/[^a-z0-9]+/g, " ")
        .trim()
        .replace(/\s+/g, " ");
}

function getUniqueSessionTitle(title, sessionId = null, reservedTitles = null) {
    const baseTitle = String(title || "Kiểm chứng thông tin").trim() || "Kiểm chứng thông tin";
    const usedTitles = new Set(
        chatSessions
            .filter(session => session.id !== sessionId)
            .map(session => normalizeSessionTitleKey(session.title))
            .filter(Boolean)
    );
    if (reservedTitles) {
        reservedTitles.forEach(value => usedTitles.add(normalizeSessionTitleKey(value)));
    }

    if (!usedTitles.has(normalizeSessionTitleKey(baseTitle))) return baseTitle;
    let suffix = 2;
    while (usedTitles.has(normalizeSessionTitleKey(`${baseTitle} (${suffix})`))) suffix += 1;
    return `${baseTitle} (${suffix})`;
}

function createNewChatSession(autoSwitch = true, customTitle = null) {
    const newId = `sess_${Date.now()}_${Math.floor(Math.random() * 9000 + 1000)}`;
    const sessionCount = chatSessions.length + 1;
    const newTitle = getUniqueSessionTitle(
        customTitle || `Phiên kiểm duyệt #${sessionCount}`
    );

    const sessionObj = getOrCreateSession(newId, newTitle);
    chatSessions.push(sessionObj);

    if (autoSwitch) {
        switchChatSession(newId);
    } else {
        renderChatSessionsTabs();
    }
    return sessionObj;
}

function renderSessionWaitingState(session) {
    const label = session.taskStatus === "QUEUED"
        ? "Đang chờ lượt xử lý AI; yêu cầu vẫn được giữ..."
        : session.taskStatus === "PROCESSING"
            ? "Đang xử lý và chờ dữ liệu AI..."
            : session.waitingLabel;
    return `<div class="session-waiting-state"><i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i><span class="stream-status-label">${escapeHtml(label)}</span></div>`;
}

function switchChatSession(targetSessionId) {
    if (activeSessionId === targetSessionId) return;

    const messagesBox = document.getElementById('messagesContainer');
    if (activeSessionId && messagesBox) {
        const currentSession = session_store[activeSessionId];
        if (currentSession) {
            currentSession.messagesHtml = messagesBox.innerHTML;
        }
    }

    activeSessionId = targetSessionId;
    const targetSession = session_store[targetSessionId];
    if (!targetSession) return;

    if (messagesBox) {
        messagesBox.innerHTML = targetSession.messagesHtml || "";
        if (targetSession.reportId) {
            messagesBox.setAttribute('data-loaded-id', targetSession.reportId);
            activeWorkspaceReportId = targetSession.reportId;
        } else {
            messagesBox.removeAttribute('data-loaded-id');
            activeWorkspaceReportId = null;
        }

        if (targetSession.isGenerating && targetSession.reportId) {
            const activeBubble = document.getElementById(`bot-bubble-${targetSession.reportId}`);
            if (activeBubble) {
                const contentToRender = targetSession.streamBuffer || targetSession.fullMarkdownText;
                activeBubble.innerHTML = contentToRender
                    ? formatSearchSources(
                        contentToRender,
                        getCachedReportSources(targetSession.reportId)
                    ) + '<span class="typing-cursor"></span>'
                    : renderSessionWaitingState(targetSession);
                targetSession.messagesHtml = messagesBox.innerHTML;
            }
        }
    }

    updateChatGeneratingUI(targetSession.isGenerating);
    renderChatSessionsTabs();
    renderActiveContextCard();

    const chatScrollContainer = document.getElementById('chatBox');
    if (chatScrollContainer) {
        chatScrollContainer.scrollTop = chatScrollContainer.scrollHeight;
    }

    if (targetSession.reportId) {
        refreshSessionReportFromHistory(targetSession.id, targetSession.reportId);
    }
}

function persistSessionBubble(session, bubbleId, bubbleElement) {
    if (!session || !bubbleElement) return;

    const messagesBox = document.getElementById('messagesContainer');
    if (activeSessionId === session.id && messagesBox && messagesBox.contains(bubbleElement)) {
        session.messagesHtml = messagesBox.innerHTML;
        return;
    }

    const storedMessages = document.createElement('div');
    storedMessages.innerHTML = session.messagesHtml || "";
    const storedBubble = Array.from(storedMessages.querySelectorAll('[id]'))
        .find(element => element.id === bubbleId);
    if (storedBubble) storedBubble.innerHTML = bubbleElement.innerHTML;
    session.messagesHtml = storedMessages.innerHTML;
}

async function refreshSessionReportFromHistory(sessionId, reportId, expectedGeneration = null) {
    const requestedSession = session_store[sessionId];
    if (!requestedSession || requestedSession.isGenerating) return false;
    const requestGeneration = expectedGeneration ?? requestedSession.requestGeneration;

    try {
        const res = await fetch(`${window.location.origin}/api/history/${encodeURIComponent(reportId)}`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
            credentials: 'include'
        });
        if (!res.ok) {
            const errorData = await res.json().catch(() => ({}));
            const message = errorData.detail || errorData.message || `HTTP ${res.status}`;
            if (res.status !== 404) console.warn(`[SESSION HISTORY SYNC] Request failed: ${message}`);
            return;
        }

        const item = await res.json();
        const session = session_store[sessionId];
        if (!session || session.reportId !== reportId ||
            session.requestGeneration !== requestGeneration || session.isGenerating) return false;

        const content = item.full_report || item.ai_analysis || item.report_summary || "";
        if (!content) return false;

        const historyStatus = String(item.status || "").toUpperCase();
        const terminalStatus = ["COMPLETED", "SUCCESS", "ERROR", "STOPPED", "CANCELLED"].includes(historyStatus);
        if (!terminalStatus || session.isGenerating) return false;

        session.fullMarkdownText = item.full_report || item.ai_analysis || content;
        session.streamBuffer = session.fullMarkdownText;
        if (item.session_title) {
            session.title = getUniqueSessionTitle(item.session_title, session.id);
            renderChatSessionsTabs();
        }
        session.status = historyStatus;
        session.isGenerating = false;
        session.historySnapshotRendered = true;
        if (session.lockToken) {
            releaseGlobalAILock(session.lockToken);
            session.lockToken = null;
        }

        const fullContent = item.full_report || item.ai_analysis || item.report_summary || "";
        const userText = document.getElementById(`user-text-${reportId}`);
        const payload = activeTaskPayloads[reportId];
        const serverMediaHtml = renderServerUserMediaHTML(item.media);
        let mediaSynchronized = false;
        if (serverMediaHtml) {
            const liveUserMedia = activeSessionId === session.id
                ? document.getElementById(`user-media-${reportId}`)
                : null;
            if (liveUserMedia) {
                liveUserMedia.innerHTML = serverMediaHtml;
                mediaSynchronized = true;
            } else {
                const storedMessages = document.createElement('div');
                storedMessages.innerHTML = session.messagesHtml || "";
                const storedMedia = storedMessages.querySelector(`#user-media-${reportId}`);
                if (storedMedia) {
                    storedMedia.innerHTML = serverMediaHtml;
                    session.messagesHtml = storedMessages.innerHTML;
                    mediaSynchronized = true;
                }
            }
            if (mediaSynchronized) {
                if (payload) {
                    payload.files = [];
                    payload.pasted_images = [];
                    payload.reused_media = Array.isArray(item.media) ? item.media : [item.media];
                }
                releaseSessionPreviewObjectUrls(session);
            }
        }
        if (userText && userText.dataset.editing !== "true") {
            userText.innerHTML = renderUserPromptWithPills(
                item.raw_prompt || item.query || item.query_input || "",
                item.urls || payload?.urls || [],
                item.sources_verified || [],
                item.url_titles || []
            );
        }
        const contentWithSources = appendVerifiedSourcesMarkdown(fullContent, item.sources_verified);
        const reportHtml = formatSearchSources(contentWithSources, item.sources_verified);
        let bubbleHtml = reportHtml;
        if (historyStatus === "COMPLETED" || historyStatus === "SUCCESS") {
            bubbleHtml += renderFeedbackBarHTML(
                reportId,
                item.agree_count || 0,
                item.disagree_count || 0,
                item.comments || [],
                fullContent,
                false,
                false
            );
        } else if (historyStatus !== "ERROR") {
            bubbleHtml += `<div style="border:1.5px solid #94a3b8; background:rgba(148,163,184,0.08); border-radius:12px; padding:12px 16px; margin:12px 0; color:var(--text-primary);">🛑 Phiên kiểm duyệt này đã dừng.</div>`;
        }

        const messagesBox = document.getElementById('messagesContainer');
        const liveBubble = activeSessionId === session.id
            ? document.getElementById(`bot-bubble-${reportId}`)
            : null;
        if (liveBubble) {
            liveBubble.innerHTML = bubbleHtml;
            session.messagesHtml = messagesBox ? messagesBox.innerHTML : session.messagesHtml;
        } else {
            const storedMessages = document.createElement('div');
            storedMessages.innerHTML = session.messagesHtml || "";
            const storedBubble = Array.from(storedMessages.querySelectorAll('[id]'))
                .find(element => element.id === `bot-bubble-${reportId}`);
            if (storedBubble) {
                storedBubble.innerHTML = bubbleHtml;
                session.messagesHtml = storedMessages.innerHTML;
            }
        }

        if (terminalStatus) {
            if (window.renderMathInElement && liveBubble) {
                renderMathInElement(liveBubble, {
                    delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
                    throwOnError: false
                });
            }
            syncActiveSessionGeneratingUI();
            renderChatSessionsTabs();
        }
        return true;
    } catch (error) {
        console.warn("[SESSION HISTORY SYNC] Could not refresh report from history:", error);
        return false;
    }
}

function renderServerUserMediaHTML(mediaItems) {
    const items = Array.isArray(mediaItems) ? mediaItems : (mediaItems ? [mediaItems] : []);
    return items.map(media => {
        const fileUrl = String(media?.file_url || '');
        if (!fileUrl.startsWith('/uploads/')) return '';
        const source = escapeHtml(fileUrl);
        const filename = escapeHtml(media.filename || 'Tệp đính kèm');
        if (media.type === 'image') {
            return `<div class="user-media-item-wrapper"><img src="${source}" class="user-media-item" onclick="openMediaLightbox('${source}', 'image')" alt="${filename}"></div>`;
        }
        if (media.type === 'video') {
            return `<video src="${source}" controls playsinline class="user-video-item"></video>`;
        }
        if (media.type === 'audio') {
            return `<div class="user-audio-card"><div class="user-audio-label"><i class="fa-solid fa-microphone-lines"></i> ${filename}</div><audio controls src="${source}" style="height:32px;"></audio></div>`;
        }
        if (isPdfUploadFile(media)) {
            return `<a class="user-file-card" href="${source}" download><i class="fa-solid fa-file-pdf" aria-hidden="true"></i> PDF · ${filename}</a>`;
        }
        return `<a class="user-file-card" href="${source}" download><i class="fa-solid fa-file"></i> ${filename}</a>`;
    }).join('');
}

function closeChatSession(sessionId, event) {
    if (event) event.stopPropagation();

    const targetIdx = chatSessions.findIndex(s => s.id === sessionId);
    if (targetIdx === -1) return;

    const sessionToClose = session_store[sessionId];
    if (sessionToClose && sessionToClose.abortController) {
        try {
            sessionToClose.abortController.abort();
        } catch(e) {}
    }

    if (sessionToClose?.lockToken) {
        releaseGlobalAILock(sessionToClose.lockToken);
        sessionToClose.lockToken = null;
    }

    if (sessionToClose?.reportId) {
        releaseReportDetailOwnership(sessionToClose.reportId, `session:${sessionId}`);
    }
    releaseSessionPreviewObjectUrls(sessionToClose);
    delete session_store[sessionId];
    chatSessions.splice(targetIdx, 1);

    if (chatSessions.length === 0) {
        createNewChatSession(true);
        return;
    }

    if (activeSessionId === sessionId) {
        const nextSession = chatSessions[Math.max(0, targetIdx - 1)];
        switchChatSession(nextSession.id);
    } else {
        renderChatSessionsTabs();
    }
}

function renderChatSessionsTabs() {
    const container = document.getElementById('chatSessionsTabsList');
    const bar = document.getElementById('chatSessionsBar');
    if (!container || !bar) return;

    if (document.body.classList.contains('poster-mode')) {
        bar.style.display = 'none';
        return;
    }

    bar.style.display = 'flex';

    const reservedTitles = new Set();
    chatSessions.forEach(session => {
        session.title = getUniqueSessionTitle(
            session.title,
            session.id,
            reservedTitles
        );
        reservedTitles.add(normalizeSessionTitleKey(session.title));
    });

    container.innerHTML = chatSessions.map(session => {
        const isActive = (session.id === activeSessionId) ? 'active' : '';
        const isGenClass = session.isGenerating ? 'generating' : '';
        const statusIcon = session.isGenerating
            ? `<i class="fa-solid fa-spinner fa-spin" style="color:var(--accent-cyan); font-size:0.76rem;"></i>`
            : (session.messagesHtml ? `<i class="fa-solid fa-check" style="color:#10b981; font-size:0.74rem;"></i>` : `<i class="fa-regular fa-comment" style="color:var(--text-secondary); font-size:0.74rem;"></i>`);

        return `
            <div class="session-tab-item ${isActive} ${isGenClass}" onclick="switchChatSession('${session.id}')" title="${escapeHtml(session.title)}">
                ${statusIcon}
                <span class="session-tab-title">${escapeHtml(session.title)}</span>
                <i class="fa-solid fa-xmark session-tab-close" onclick="closeChatSession('${session.id}', event)" title="Đóng phiên"></i>
            </div>
        `;
    }).join('');
}

/* ==============================================================================
   17. [VẤN ĐỀ 4] GLOBAL AI LOCK STATE MACHINE
   ============================================================================== */
function updateChatGeneratingUI(generating) {
    const sendBtn = document.getElementById('sendActionBtn');
    const stopBtn = document.getElementById('stopActionBtn');
    const userInput = document.getElementById('userInput');
    const requestBusy = generating || isGlobalAILocked || isGlobalAIRequestPending;

    if (requestBusy) {
        if (sendBtn) {
            sendBtn.style.display = 'none';
            sendBtn.disabled = true;
            sendBtn.classList.remove('btn-disabled', 'processing-state');
        }
        if (stopBtn) {
            stopBtn.style.display = generating ? 'inline-flex' : 'none';
        }
        if (userInput) {
            userInput.disabled = true;
            userInput.style.opacity = '0.55';
            userInput.style.cursor = 'not-allowed';
        }
    } else {
        if (sendBtn) {
            sendBtn.style.display = 'inline-flex';
            sendBtn.disabled = false;
            sendBtn.classList.remove('btn-disabled', 'processing-state');
            sendBtn.innerHTML = `<span>Kiểm Duyệt</span> <i class="fa-solid fa-paper-plane motion-icon"></i>`;
        }
        if (stopBtn) {
            stopBtn.style.display = 'none';
        }
        if (userInput) {
            userInput.disabled = false;
            userInput.style.opacity = '1';
            userInput.style.cursor = 'text';
        }
    }
}

function syncActiveSessionGeneratingUI() {
    const activeSession = activeSessionId ? session_store[activeSessionId] : null;
    updateChatGeneratingUI(activeSession?.isGenerating ?? false);
}

function reserveGlobalAIRequest() {
    if (isGlobalAILocked || isGlobalAIRequestPending) return false;
    isGlobalAIRequestPending = true;
    syncActiveSessionGeneratingUI();
    return true;
}

function releaseGlobalAIRequestReservation() {
    isGlobalAIRequestPending = false;
    syncActiveSessionGeneratingUI();
}

function syncGlobalAILockState() {
    const latestLock = Array.from(activeGlobalAILocks.entries()).at(-1) || null;
    isGlobalAILocked = activeGlobalAILocks.size > 0;
    globalAILockToken = latestLock ? latestLock[0] : null;
    globalAILockSessionId = latestLock ? latestLock[1].sessionId : null;
    globalAILockStartTime = latestLock ? latestLock[1].startedAt : 0;
}

function applyGlobalAILock(sessionId) {
    const lockToken = ++globalAILockSequence;
    activeGlobalAILocks.set(lockToken, {
        sessionId,
        startedAt: Date.now()
    });
    syncGlobalAILockState();

    const session = session_store[sessionId];
    if (session) session.lockToken = lockToken;
    syncActiveSessionGeneratingUI();
    return lockToken;
}

function releaseGlobalAILock(lockToken = null) {
    const tokenToRelease = lockToken ?? globalAILockToken;
    if (tokenToRelease !== null) activeGlobalAILocks.delete(tokenToRelease);
    syncGlobalAILockState();

    syncActiveSessionGeneratingUI();
}

/* ==============================================================================
   18. GATEKEEPER HELPERS
   ============================================================================== */
function isGroupBContent(text) {
    if (!text) return false;
    return text.includes("thuộc dạng thông tin cá nhân hoặc trạng thái cảm xúc chủ quan") ||
           text.includes("trạng thái cảm xúc chủ quan");
}

function isGroupACContent(text) {
    if (!text) return false;
    return text.includes("thiếu ngữ cảnh hoặc không chứa tuyên bố thực tế cần thẩm định") ||
           text.includes("không chứa tuyên bố thực tế");
}

function isGatekeeperContent(text) {
    return isGroupBContent(text) || isGroupACContent(text);
}

function cleanHistoryQueryText(rawQuery) {
    if (!rawQuery) return "Kiểm duyệt dữ liệu";
    let q = String(rawQuery).trim();
    const cutIndex = q.search(/DỮ LIỆU CÀO TRỰC TIẾP TỪ URL|--- NỘI DUNG TỆP|\[HỆ THỐNG\]|--- BẢN GỠ BĂNG ÂM THANH|DỮ LIỆU VIDEO ĐÃ ĐƯỢC PHÂN TÁCH/i);
    if (cutIndex !== -1) {
        q = q.substring(0, cutIndex).trim();
    }
    q = deduplicateUrlsInText(q);
    return q.trim().replace(/^\s+/, '') || "Kiểm duyệt dữ liệu";
}

/* ==============================================================================
   19. LINK CARD RENDERER + SOURCES ACCORDION
   ============================================================================== */
function findSourceTitleForUrl(url, sources = []) {
    const canonicalUrl = cleanCanonicalUrl(url);
    if (!canonicalUrl) return "";
    const matchingSource = (Array.isArray(sources) ? sources : []).find(source =>
        cleanCanonicalUrl(source?.url || source?.uri || "") === canonicalUrl
    );
    const title = String(matchingSource?.title || "").replace(/\s+/g, " ").trim();
    return title && title.toLowerCase() !== getDomainFromUrl(url).toLowerCase()
        ? title
        : "";
}

function buildUrlSlugTitle(url) {
    try {
        const parsed = new URL(url);
        const domain = parsed.hostname.replace(/^www\./i, "");
        let slug = decodeURIComponent(parsed.pathname.split("/").filter(Boolean).pop() || "");
        slug = slug.replace(/\.[a-z0-9]{1,8}$/i, "").replace(/[-_]+/g, " ");
        slug = slug.replace(/\b\d{4,}\b/g, "").replace(/\s+/g, " ").trim();
        if (!slug) slug = "Trang chủ";
        slug = slug.charAt(0).toLocaleUpperCase("vi-VN") + slug.slice(1);
        return `${slug} — ${domain}`;
    } catch {
        return "Trang web";
    }
}

function getUrlTitle(url, urlTitles = []) {
    const canonicalUrl = cleanCanonicalUrl(url);
    const cached = urlPreviewCache.get(canonicalUrl);
    if (cached?.title && cached.expiresAt > Date.now()) return cached.title;
    if (cached) urlPreviewCache.delete(canonicalUrl);
    const matchingTitle = (Array.isArray(urlTitles) ? urlTitles : []).find(item =>
        item && typeof item === "object" &&
        cleanCanonicalUrl(item.url || "") === canonicalUrl
    );
    return String(matchingTitle?.title || buildUrlSlugTitle(url)).trim();
}

function getUrlTitlesForUrls(urls, existingTitles = []) {
    return (Array.isArray(urls) ? urls : []).map(url => ({
        url,
        title: getUrlTitle(url, existingTitles),
    }));
}

function refreshUrlPreviewCards(url) {
    const canonicalUrl = cleanCanonicalUrl(url);
    const title = getUrlTitle(url);
    document.querySelectorAll(".user-link-card[data-url-key]").forEach(card => {
        if (card.getAttribute("data-url-key") !== canonicalUrl) return;
        const replacement = document.createElement("template");
        replacement.innerHTML = _buildUserLinkCardHTML(url, title).trim();
        if (replacement.content.firstElementChild) {
            card.replaceWith(replacement.content.firstElementChild);
        }
    });
    cachedHistoryData.forEach(item => {
        const urls = Array.isArray(item.urls) ? item.urls : [];
        if (!urls.some(itemUrl => cleanCanonicalUrl(itemUrl) === canonicalUrl)) return;
        const titles = Array.isArray(item.url_titles) ? item.url_titles : [];
        if (!titles.some(itemTitle => cleanCanonicalUrl(itemTitle?.url || "") === canonicalUrl)) {
            titles.push({ url, title });
        } else {
            titles.forEach(itemTitle => {
                if (cleanCanonicalUrl(itemTitle?.url || "") === canonicalUrl) itemTitle.title = title;
            });
        }
        item.url_titles = titles;
    });
    persistHistoryCache();
}

function requestUrlPreview(url) {
    const canonicalUrl = cleanCanonicalUrl(url);
    const cached = urlPreviewCache.get(canonicalUrl);
    if (!canonicalUrl || (cached && cached.expiresAt > Date.now())) return;
    if (cached) urlPreviewCache.delete(canonicalUrl);
    if (urlPreviewRequests.has(canonicalUrl)) return;
    let parsed;
    try {
        parsed = new URL(url);
    } catch {
        return;
    }
    if (!["http:", "https:"].includes(parsed.protocol)) return;
    const request = fetch(
        `${window.location.origin}/api/url-preview?url=${encodeURIComponent(parsed.href)}`,
        { headers: { "ngrok-skip-browser-warning": "true" }, cache: "no-store" }
    ).then(async response => {
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || `URL preview failed (HTTP ${response.status}).`);
        }
        const data = await response.json();
        const title = String(data.title || "").replace(/\s+/g, " ").trim();
        if (!title) throw new Error("URL preview returned an empty title.");
        urlPreviewCache.set(canonicalUrl, { title, expiresAt: Date.now() + 3600000 });
        refreshUrlPreviewCards(parsed.href);
    }).catch(error => {
        console.debug("[URL PREVIEW] Dùng tiêu đề slug:", error.message);
    }).finally(() => {
        urlPreviewRequests.delete(canonicalUrl);
    });
    urlPreviewRequests.set(canonicalUrl, request);
}

function _buildUserLinkCardHTML(url, sourceTitle = "", urlTitles = []) {
    if (!url || typeof url !== "string") return "";
    const cleanUrl = url.trim();
    if (!cleanUrl) return "";
    let parsedUrl;
    try {
        parsedUrl = new URL(cleanUrl);
    } catch {
        return "";
    }
    if (!["http:", "https:"].includes(parsedUrl.protocol)) return "";
    const safeUrl = parsedUrl.href;

    const dClass = classifySourceDomainClient(cleanUrl);
    const domain = getDomainFromUrl(cleanUrl);

    let badgeClass = "web-badge";
    let badgeIcon = "fa-solid fa-globe";
    let badgeLabel = "Web";

    if (dClass === "OFFICIAL_GOV") {
        badgeClass = "gov-badge";
        badgeIcon = "fa-solid fa-landmark";
        badgeLabel = `Chính phủ · ${domain}`;
    } else if (dClass === "OFFICIAL_MEDIA") {
        badgeClass = "media-badge";
        badgeIcon = "fa-solid fa-newspaper";
        badgeLabel = `Báo chí · ${domain}`;
    } else if (dClass === "SOCIAL_MEDIA") {
        badgeClass = "social-badge";
        badgeIcon = "fa-solid fa-share-nodes";
        badgeLabel = `MXH · ${domain}`;
    } else {
        badgeLabel = `Web · ${domain}`;
    }

    const titleText = sourceTitle || getUrlTitle(cleanUrl, urlTitles);

    return `
        <a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" class="user-link-card" data-url-key="${escapeHtml(cleanCanonicalUrl(cleanUrl))}" title="${escapeHtml(`${titleText} — ${safeUrl}`)}" onclick="event.stopPropagation()">
            <div class="user-link-card-main">
                <span class="user-link-domain-badge ${badgeClass}">
                    <i class="${badgeIcon}"></i> ${escapeHtml(badgeLabel)}
                </span>
                <span class="user-link-card-title">${escapeHtml(titleText)}</span>
            </div>
            <i class="fa-solid fa-arrow-up-right-from-square user-link-card-arrow"></i>
        </a>
    `;
}

function renderUserPromptWithPills(rawText, urlList = [], sources = [], urlTitles = []) {
    const cleanTextDedup = deduplicateUrlsInText(rawText);
    if (!cleanTextDedup && (!urlList || urlList.length === 0)) {
        return '<span style="color:var(--text-secondary); font-style:italic;">[Kiểm duyệt tệp tin]</span>';
    }

    const urlRegex = /(https?:\/\/[^\s]+)/g;
    const seenCanons = new Set();
    let uniqueUrls = [];

    (Array.isArray(urlList) ? urlList : []).forEach(u => {
        if (typeof u !== "string") return;
        const c = cleanCanonicalUrl(u);
        if (c && !seenCanons.has(c)) {
            seenCanons.add(c);
            uniqueUrls.push(u.trim());
        }
    });

    const textMatches = (cleanTextDedup || '').match(urlRegex);
    if (textMatches) {
        textMatches.forEach(u => {
            const cleanUrl = u.replace(/[.,;!?]+$/, '');
            const c = cleanCanonicalUrl(cleanUrl);
            if (c && !seenCanons.has(c)) {
                seenCanons.add(c);
                uniqueUrls.push(cleanUrl.trim());
            }
        });
    }

    let textWithoutUrls = (cleanTextDedup || '')
        .replace(urlRegex, url => {
            const cleanUrl = url.replace(/[.,;!?]+$/, '');
            return url.slice(cleanUrl.length);
        })
        .trim();

    let cardsHtml = '';
    if (uniqueUrls.length > 0) {
        cardsHtml = '<div class="user-link-card-list">' +
            uniqueUrls.map(u => _buildUserLinkCardHTML(
                u,
                findSourceTitleForUrl(u, sources),
                urlTitles
            )).join('') +
            '</div>';
        uniqueUrls.forEach(requestUrlPreview);
    }

    let textContentHtml = '';
    if (textWithoutUrls) {
        textContentHtml = `<div style="margin-top:4px; line-height:1.55;">${escapeHtml(textWithoutUrls).replace(/\n/g, '<br>')}</div>`;
    }

    return cardsHtml + textContentHtml;
}

function autoResizeTextarea(textareaEl) {
    if (!textareaEl) return;
    textareaEl.style.height = 'auto';
    textareaEl.style.height = Math.max(75, textareaEl.scrollHeight) + 'px';
}

function appendVerifiedSourcesMarkdown(markdownText, sources) {
    const content = stripSourcesAccordionMarkup(String(markdownText || ""));
    const hasSourceSection = /(?:^|\n)\s*(?:---\s*)?(?:🔍\s*)?(?:NGUỒN THAM KHẢO|DẤU VẾT TRUY XUẤT NGUỒN GỐC DỮ LIỆU|DANH SÁCH (?:CÁC )?NGUỒN TRÍCH DẪN|SOURCES:)/im.test(content);
    const hasSourcesJson = content.includes('---SOURCES_JSON---');
    if (!Array.isArray(sources) || sources.length === 0 || hasSourceSection || hasSourcesJson) {
        return content;
    }

    const timingMatch = content.match(/\n---\s*\n\*\*⏱️ TTFT:\*\*([\s\S]*)$/);
    const reportBody = timingMatch ? content.slice(0, timingMatch.index).trimEnd() : content.trimEnd();
    const sourceLines = sources
        .map((source, position) => {
            const rawUrl = String(source?.url || source?.uri || "").trim();
            let parsedUrl;
            try {
                parsedUrl = new URL(rawUrl);
            } catch {
                return "";
            }
            if (!["http:", "https:"].includes(parsedUrl.protocol)) return "";

            const index = Number.parseInt(source?.index, 10) || position + 1;
            const title = String(source?.title || `Nguồn ${index}`)
                .replace(/\bNguồn\s+#(\d+)\b/gi, 'Nguồn $1')
                .replace(/[\\[\]]/g, "\\$&")
                .replace(/\s+/g, " ")
                .trim();
            const safeUrl = rawUrl.replace(/[()]/g, character => character === "(" ? "%28" : "%29");
            return `- [Nguồn ${index} — ${title}](${safeUrl})`;
        })
        .filter(Boolean);

    if (sourceLines.length === 0) return content;

    const sourcesBlock = `--- 🔍 NGUỒN THAM KHẢO & ĐỐI CHIẾU THỰC TẾ (${sourceLines.length} nguồn) ---\n${sourceLines.join("\n")}`;
    const timingFooter = timingMatch ? `\n\n---\n**⏱️ TTFT:**${timingMatch[1]}` : "";
    return `${reportBody}\n\n${sourcesBlock}${timingFooter}`;
}

function renderResponseTiming(timingText) {
    const timing = timingText.match(
        /^\*\*⏱️ TTFT:\*\*\s*([\d.]+)\s*giây\s*·\s*\*\*Thời gian hoàn tất:\*\*\s*([\d.]+)\s*giây/i
    );
    if (!timing) return `<div class="response-timing">${escapeHtml(timingText)}</div>`;
    return `
        <div class="response-timing" aria-label="Thời gian tạo phản hồi">
            <span>TTFT ${escapeHtml(timing[1])} giây</span>
            <span>Hoàn tất ${escapeHtml(timing[2])} giây</span>
        </div>`;
}

function renderSourcesJsonAccordion(sources) {
    const validSources = [];
    const seenUrls = new Set();
    (Array.isArray(sources) ? sources : []).forEach(source => {
        if (!source || typeof source !== 'object' || typeof source.url !== 'string') return;
        let parsedUrl;
        try {
            parsedUrl = new URL(source.url);
        } catch {
            return;
        }
        if (!['http:', 'https:'].includes(parsedUrl.protocol)) return;
        const canonical = cleanCanonicalUrl(parsedUrl.href);
        if (!canonical || seenUrls.has(canonical)) return;
        seenUrls.add(canonical);
        validSources.push({
            title: String(source.title || 'Nguồn đối chiếu'),
            url: parsedUrl.href,
            type: source.type === 'Báo chí'
                ? 'Báo chí'
                : source.type === 'Mạng xã hội'
                    ? 'Mạng xã hội'
                    : 'Web',
            sourceOrigin: source.source_origin === 'original_report'
                ? 'Báo cáo gốc'
                : source.source_origin === 'followup_search'
                    ? 'Nguồn bổ sung'
                    : '',
            domainClass: [
                'OFFICIAL_GOV',
                'OFFICIAL_MEDIA',
                'SOCIAL_MEDIA',
                'GENERAL_WEB'
            ].includes(source.domain_class)
                ? source.domain_class
                : ''
        });
    });

    const cards = validSources.map(source => {
        const badge = source.type === 'Báo chí'
            ? '<span class="source-domain-badge media-badge"><i class="fa-solid fa-newspaper"></i> Báo chí</span>'
            : source.type === 'Mạng xã hội'
                ? '<span class="source-domain-badge social-badge"><i class="fa-solid fa-share-nodes"></i> MXH</span>'
                : '<span class="source-domain-badge web-badge"><i class="fa-solid fa-globe"></i> Web</span>';
        const originBadge = source.sourceOrigin
            ? `<span class="source-domain-badge web-badge">${escapeHtml(source.sourceOrigin)}</span>`
            : '';
        const classBadge = source.sourceOrigin && source.domainClass
            ? `<span class="source-domain-badge web-badge">${escapeHtml(source.domainClass)}</span>`
            : '';
        return `
            <a href="${escapeHtml(source.url)}" target="_blank" rel="noopener noreferrer" class="source-card-item">
                <div class="source-main-info">
                    ${badge}
                    ${originBadge}
                    ${classBadge}
                    <span class="source-title-text" title="${escapeHtml(source.title)}">${escapeHtml(source.title)}</span>
                </div>
                <i class="fa-solid fa-arrow-up-right-from-square source-card-arrow"></i>
            </a>`;
    }).join('');

    return `
        <details class="sources-accordion">
            <summary>
                <div class="sources-summary-title">
                    <i class="fa-solid fa-earth-americas" style="color:var(--accent-cyan)"></i>
                    <span>🔍 NGUỒN THAM KHẢO & ĐỐI CHIẾU THỰC TẾ (${validSources.length} nguồn)</span>
                </div>
                <i class="fa-solid fa-chevron-down sources-arrow-icon"></i>
            </summary>
            <div class="sources-card-list">${cards || '<p>Không có nguồn tìm kiếm được sử dụng cho phản hồi này.</p>'}</div>
        </details>`;
}

const SOURCE_APPENDIX_PATTERN = /(?:^|\n)[ \t]*(?:#{1,6}[ \t]*)?(?:>[ \t]*)?(?:---[ \t]*)?(?:🔍[ \t]*|📚[ \t]*|🔗[ \t]*)?(?:\*\*)?(?:DẤU VẾT TRUY XUẤT NGUỒN GỐC DỮ LIỆU|NGUỒN THAM KHẢO(?:\s*&\s*ĐỐI CHIẾU THỰC TẾ)?|NGUỒN ĐỐI CHIẾU|DANH SÁCH (?:CÁC )?NGUỒN TRÍCH DẪN|TÀI LIỆU THAM KHẢO|Sources?)(?:\*\*)?[^\n]*\r?\n([\s\S]*)$/i;

let activeThinkingStartedAt = null;
let thinkingTimerHandle = null;

function splitThinkingTrace(markdownText) {
    const text = String(markdownText || '');
    const startMarker = '---THINKING_START---';
    const endMarker = '---THINKING_END---';
    const traces = [];
    let report = '';
    let trace = '';
    let cursor = 0;
    let thinking = false;

    while (cursor < text.length) {
        const startIndex = text.indexOf(startMarker, cursor);
        const endIndex = text.indexOf(endMarker, cursor);

        if (thinking) {
            if (endIndex >= 0 && (startIndex < 0 || endIndex <= startIndex)) {
                trace += text.slice(cursor, endIndex);
                traces.push(trace);
                trace = '';
                cursor = endIndex + endMarker.length;
                thinking = false;
                continue;
            }
            if (startIndex >= 0) {
                trace += text.slice(cursor, startIndex);
                cursor = startIndex + startMarker.length;
                continue;
            }
            let safeEnd = text.length;
            for (const marker of [startMarker, endMarker]) {
                for (let length = Math.min(marker.length - 1, safeEnd - cursor); length > 0; length--) {
                    if (marker.startsWith(text.slice(-length))) {
                        safeEnd = Math.min(safeEnd, text.length - length);
                        break;
                    }
                }
            }
            trace += text.slice(cursor, safeEnd);
            cursor = text.length;
            break;
        }

        if (endIndex >= 0 && (startIndex < 0 || endIndex < startIndex)) {
            report += text.slice(cursor, endIndex);
            cursor = endIndex + endMarker.length;
            continue;
        }
        if (startIndex >= 0) {
            report += text.slice(cursor, startIndex);
            cursor = startIndex + startMarker.length;
            thinking = true;
            continue;
        }

        let safeEnd = text.length;
        for (const marker of [startMarker, endMarker]) {
            for (let length = Math.min(marker.length - 1, text.length - cursor); length > 0; length--) {
                if (marker.startsWith(text.slice(-length))) {
                    safeEnd = Math.min(safeEnd, text.length - length);
                    break;
                }
            }
        }
        report += text.slice(cursor, safeEnd);
        cursor = text.length;
    }

    if (thinking) traces.push(trace);
    return {
        hasThinking: traces.length > 0 || thinking,
        inProgress: thinking,
        trace: traces.join('\n\n'),
        report
    };
}

function renderThinkingAccordion(trace, inProgress) {
    if (inProgress && activeThinkingStartedAt === null) {
        activeThinkingStartedAt = Date.now();
    }
    let elapsed = null;
    if (inProgress) {
        elapsed = (Date.now() - activeThinkingStartedAt) / 1000;
        if (!thinkingTimerHandle) {
            thinkingTimerHandle = window.setInterval(() => {
                document.querySelectorAll(
                    '.thinking-accordion.is-thinking [data-thinking-elapsed]'
                ).forEach(timer => {
                    const startedAt = Number(timer.dataset.startedAt);
                    timer.textContent = `${((Date.now() - startedAt) / 1000).toFixed(1)}s`;
                });
            }, 100);
        }
    } else {
        if (activeThinkingStartedAt !== null) {
            elapsed = (Date.now() - activeThinkingStartedAt) / 1000;
            activeThinkingStartedAt = null;
        }
        if (thinkingTimerHandle) {
            window.clearInterval(thinkingTimerHandle);
            thinkingTimerHandle = null;
        }
    }
    const title = inProgress
        ? 'Đang suy nghĩ & đối chiếu bằng chứng...'
        : elapsed === null
            ? 'Quá trình suy nghĩ & lập luận'
            : `Đã suy nghĩ & lập luận xong (${elapsed.toFixed(1)}s)`;
    const traceHtml = trace.trim()
        ? marked.parse(trace)
        : '<p>Đang chuẩn bị đối chiếu câu chữ và bằng chứng...</p>';
    return `
        <details class="thinking-accordion${inProgress ? ' is-thinking' : ''}"${inProgress ? ' open' : ''}>
            <summary>
                <i class="fa-solid ${inProgress ? 'fa-spinner fa-spin' : 'fa-brain'}" aria-hidden="true"></i>
                <span class="thinking-summary-label">${escapeHtml(title)}</span>
                ${inProgress ? `<span class="thinking-elapsed" data-thinking-elapsed data-started-at="${activeThinkingStartedAt}">${elapsed.toFixed(1)}s</span>` : ''}
            </summary>
            <div class="thinking-content">${traceHtml}</div>
        </details>`;
}

function stripInlineSourceAppendix(content) {
    return String(content || '').replace(SOURCE_APPENDIX_PATTERN, '').trimEnd();
}

function splitSourcesJsonAppendix(markdownText) {
    const text = String(markdownText || '');
    const marker = '---SOURCES_JSON---';
    let markerIndex = text.lastIndexOf(marker);

    while (markerIndex >= 0) {
        const suffix = text.slice(markerIndex + marker.length)
            .replace(/^\r?\n/, '')
            .trim();
        try {
            const sources = JSON.parse(suffix);
            if (Array.isArray(sources)) {
                let report = text.slice(0, markerIndex).trimEnd();
                const earlierMarkerIndex = report.indexOf(marker);
                if (earlierMarkerIndex >= 0) {
                    report = report.slice(0, earlierMarkerIndex).trimEnd();
                }
                return {
                    report,
                    sources,
                    complete: true
                };
            }
        } catch (error) {
            // A trailing, incomplete JSON appendix remains hidden while streaming.
        }
        markerIndex = text.lastIndexOf(marker, markerIndex - 1);
    }

    const pendingMarkerIndex = text.indexOf(marker);
    if (pendingMarkerIndex >= 0) {
        return {
            report: text.slice(0, pendingMarkerIndex).trimEnd(),
            sources: [],
            complete: false
        };
    }

    for (let length = Math.min(marker.length - 1, text.length); length > 0; length--) {
        if (marker.startsWith(text.slice(-length))) {
            return {
                report: text.slice(0, -length).trimEnd(),
                sources: [],
                complete: false
            };
        }
    }
    return { report: text, sources: [], complete: false };
}

function splitResponseTiming(text) {
    const match = String(text || '').match(/\n---\s*\n(\*\*⏱️ TTFT:\*\*[\s\S]*)$/);
    return match
        ? {
            report: text.slice(0, match.index).trimEnd(),
            timing: match[1].trim()
        }
        : { report: String(text || ''), timing: '' };
}

function stripSourcesAccordionMarkup(content) {
    return String(content || '').replace(
        /<details\b(?=[^>]*\bclass\s*=\s*["'][^"']*\bsources-accordion\b[^"']*["'])[^>]*>[\s\S]*?(?:<\/details\s*>|$)/gi,
        ''
    );
}

function getCachedReportSources(reportId) {
    const report = cachedHistoryData.find(item =>
        item && String(item.id) === String(reportId)
    );
    return Array.isArray(report?.sources_verified) ? report.sources_verified : [];
}

function keepSingleSourcesAccordion(html) {
    let found = false;
    return String(html || '').replace(
        /<details\b(?=[^>]*\bclass\s*=\s*["'][^"']*\bsources-accordion\b[^"']*["'])[^>]*>[\s\S]*?(?:<\/details\s*>|$)/gi,
        match => {
            if (found) return '';
            found = true;
            return match;
        }
    );
}

function linkifyInlineSources(containerEl, sourcesList) {
    if (!containerEl) return;
    const sources = Array.isArray(sourcesList) ? sourcesList : [];
    const citationPattern = /\[?\s*Nguồn\s+#?\s*\d+(?:\s*,\s*(?:Nguồn\s+)?#?\s*\d+)*\s*\]?/gi;
    const numberPattern = /(?:Nguồn\s*)?#?\s*(\d+)/gi;
    const walker = document.createTreeWalker(
        containerEl,
        NodeFilter.SHOW_TEXT,
        {
            acceptNode(node) {
                const parent = node.parentElement;
                if (!parent || parent.closest(
                    'pre, code, a, .inline-source-link, .inline-source-reference'
                )) {
                    return NodeFilter.FILTER_REJECT;
                }
                citationPattern.lastIndex = 0;
                return citationPattern.test(node.nodeValue || '')
                    ? NodeFilter.FILTER_ACCEPT
                    : NodeFilter.FILTER_REJECT;
            }
        }
    );
    const textNodes = [];
    while (walker.nextNode()) textNodes.push(walker.currentNode);

    textNodes.forEach(textNode => {
        const text = textNode.nodeValue || '';
        const fragment = document.createDocumentFragment();
        let lastIndex = 0;
        citationPattern.lastIndex = 0;
        for (const match of text.matchAll(citationPattern)) {
            const citation = match[0];
            const start = match.index ?? 0;
            if (start > lastIndex) {
                fragment.appendChild(document.createTextNode(text.slice(lastIndex, start)));
            }
            const indices = Array.from(citation.matchAll(numberPattern), item =>
                Number(item[1])
            ).filter(index => Number.isInteger(index) && index > 0);

            indices.forEach((index, itemPosition) => {
                if (itemPosition > 0) {
                    fragment.appendChild(document.createTextNode(', '));
                }
                const indexedSource = sources.find(item =>
                    item && typeof item === 'object' &&
                    item.index !== undefined && item.index !== null &&
                    String(item.index).trim() !== '' &&
                    Number(item.index) === index
                );
                const positionalSource = sources[index - 1];
                const source = indexedSource || (
                    positionalSource &&
                    (positionalSource.index === undefined ||
                        positionalSource.index === null ||
                        String(positionalSource.index).trim() === '')
                        ? positionalSource
                        : null
                );
                const strong = document.createElement('strong');
                strong.className = 'inline-source-reference';
                strong.textContent = `[Nguồn ${index}]`;

                const rawUrl = String(source?.url || source?.uri || '').trim();
                let parsedUrl = null;
                try {
                    parsedUrl = new URL(rawUrl);
                } catch {
                    parsedUrl = null;
                }
                if (parsedUrl && ['http:', 'https:'].includes(parsedUrl.protocol) && parsedUrl.hostname) {
                    const link = document.createElement('a');
                    link.className = 'inline-source-link';
                    link.href = parsedUrl.href;
                    link.target = '_blank';
                    link.rel = 'noopener noreferrer';
                    link.title = String(source.title || `Nguồn ${index}`);
                    link.appendChild(strong);
                    fragment.appendChild(link);
                } else {
                    fragment.appendChild(strong);
                }
            });
            lastIndex = start + citation.length;
        }
        if (lastIndex < text.length) {
            fragment.appendChild(document.createTextNode(text.slice(lastIndex)));
        }
        textNode.replaceWith(fragment);
    });
}

function formatSearchSources(markdownText, sourcesList = []) {
    const sourceSplit = splitSourcesJsonAppendix(markdownText);
    let reportText = stripSourcesAccordionMarkup(sourceSplit.report);
    if (sourceSplit.complete) {
        reportText = stripInlineSourceAppendix(reportText);
    }
    const thinkingSplit = splitThinkingTrace(reportText);
    const timingSplit = splitResponseTiming(thinkingSplit.report);
    let html = formatSearchSourcesBody(timingSplit.report);
    if (sourceSplit.complete) {
        html += renderSourcesJsonAccordion(sourceSplit.sources);
    }
    if (timingSplit.timing) {
        html += renderResponseTiming(timingSplit.timing);
    }
    html = keepSingleSourcesAccordion(html);
    if (thinkingSplit.hasThinking) {
        html = renderThinkingAccordion(thinkingSplit.trace, thinkingSplit.inProgress) + html;
    }
    const parsedHtml = document.createElement('div');
    parsedHtml.innerHTML = html;
    linkifyInlineSources(
        parsedHtml,
        sourceSplit.complete ? sourceSplit.sources : sourcesList
    );
    return parsedHtml.innerHTML;
}

function formatSearchSourcesBody(markdownText) {
    if (!markdownText) return '';

    const sourceMarker = SOURCE_APPENDIX_PATTERN;
    const match = markdownText.match(sourceMarker);
    const cleanReportBody = content => content
        .replace(/\[([^\]]+)\]\(([^)\s]+)\)/gi, (markdownLink, label, rawUrl) => {
            try {
                const url = new URL(rawUrl);
                return ['http:', 'https:'].includes(url.protocol) ? markdownLink : label;
            } catch {
                return label;
            }
        })
        .replace(/(?<!\()https?:\/\/[^\s)\>]+/gi, '')
        .replace(/(^|\n)[ \t]*\/\/[^\n]*/g, '$1');

    if (match) {
        const mainContent = markdownText.replace(sourceMarker, '').trim();
        const sourcesRaw = match[1].trim();
        const timingMatch = sourcesRaw.match(/\n---\s*\n(\*\*⏱️ TTFT:\*\*[\s\S]*)$/);
        const sourcesContent = timingMatch
            ? sourcesRaw.slice(0, timingMatch.index).trim()
            : sourcesRaw;

        const markdownLinkRegex = /\[([^\]]+)\]\((https?:\/\/[^\s\)]+)\)/g;
        let links = [];
        let m;
        while ((m = markdownLinkRegex.exec(sourcesContent)) !== null) {
            links.push({
                title: m[1].trim().replace(/\bNguồn\s+#(\d+)\b/gi, 'Nguồn $1'),
                url: m[2].trim()
            });
        }

        if (links.length === 0) {
            const plainUrls = sourcesContent.match(/https?:\/\/[^\s\)\>]+/g) || [];
            links = plainUrls.map(u => ({ title: u, url: u }));
        }

        const seenUrls = new Set();
        const uniqueLinks = [];
        links.forEach(l => {
            const canon = cleanCanonicalUrl(l.url);
            if (canon && !seenUrls.has(canon)) {
                seenUrls.add(canon);
                uniqueLinks.push(l);
            }
        });

        const citedContent = cleanReportBody(mainContent);

        let accordionHtml = `
        <details class="sources-accordion">
            <summary>
                <div class="sources-summary-title">
                    <i class="fa-solid fa-earth-americas" style="color:var(--accent-cyan)"></i>
                    <span>🔍 NGUỒN THAM KHẢO & ĐỐI CHIẾU THỰC TẾ (${uniqueLinks.length} nguồn)</span>
                </div>
                <i class="fa-solid fa-chevron-down sources-arrow-icon"></i>
            </summary>
            <div class="sources-card-list">
        `;

        if (uniqueLinks.length > 0) {
            uniqueLinks.forEach(item => {
                const dClass = classifySourceDomainClient(item.url);

                let badgeHtml = `<span class="source-domain-badge web-badge"><i class="fa-solid fa-globe"></i> Web</span>`;
                if (dClass === "OFFICIAL_GOV") {
                    badgeHtml = `<span class="source-domain-badge gov-badge"><i class="fa-solid fa-landmark"></i> Chính phủ</span>`;
                } else if (dClass === "OFFICIAL_MEDIA") {
                    badgeHtml = `<span class="source-domain-badge media-badge"><i class="fa-solid fa-newspaper"></i> Báo chí</span>`;
                } else if (dClass === "SOCIAL_MEDIA") {
                    badgeHtml = `<span class="source-domain-badge social-badge"><i class="fa-solid fa-share-nodes"></i> MXH</span>`;
                }

                accordionHtml += `
                <a href="${escapeHtml(item.url)}" target="_blank" rel="noopener noreferrer" class="source-card-item">
                    <div class="source-main-info">
                        ${badgeHtml}
                        <span class="source-title-text" title="${escapeHtml(item.title)}">${escapeHtml(item.title)}</span>
                    </div>
                    <i class="fa-solid fa-arrow-up-right-from-square source-card-arrow"></i>
                </a>`;
            });
        }

        accordionHtml += `</div></details>`;
        const timingHtml = timingMatch ? renderResponseTiming(timingMatch[1].trim()) : '';
        return marked.parse(citedContent) + accordionHtml + timingHtml;
    }

    return marked.parse(cleanReportBody(markdownText));
}

function createChatUserMessage(
    reportId,
    prompt,
    urls,
    urlTitles,
    files,
    pastedImages,
    reusedMedia = [],
    referenceContext = {}
) {
    const userMsg = document.createElement('div');
    userMsg.className = 'message user-msg';
    userMsg.id = `user-msg-${reportId}`;

    const mediaHtml = [];
    for (const file of files) {
        const previewUrl = escapeHtml(file.previewUrl || '');
        const filename = escapeHtml(file.name || 'Tệp đính kèm');
        if (file.type.startsWith('image/')) {
            mediaHtml.push(`<div class="user-media-item-wrapper"><img src="${previewUrl}" class="user-media-item" onclick="openMediaLightbox('${previewUrl}', 'image')" alt="${filename}"></div>`);
        } else if (file.type.startsWith('video/')) {
            mediaHtml.push(`<video src="${previewUrl}" controls playsinline class="user-video-item"></video>`);
        } else if (file.type.startsWith('audio/')) {
            mediaHtml.push(`<div class="user-audio-card"><div class="user-audio-label"><i class="fa-solid fa-microphone-lines"></i> ${filename}</div><audio controls src="${previewUrl}" style="height:32px;"></audio></div>`);
        } else {
            mediaHtml.push(`<div class="user-file-card"><i class="fa-solid fa-file"></i> ${filename}</div>`);
        }
    }

    for (const image of pastedImages) {
        const imageSource = escapeHtml(image.base64 || '');
        mediaHtml.push(`<div class="user-media-item-wrapper"><img src="${imageSource}" class="user-media-item" onclick="openMediaLightbox('${imageSource}', 'image')" alt="${escapeHtml(image.filename || 'Ảnh đã dán')}"></div>`);
    }

    for (const media of reusedMedia) {
        const fileUrl = String(media.file_url || '');
        if (!fileUrl) continue;
        const source = escapeHtml(fileUrl.startsWith('http') ? fileUrl : `${window.location.origin}${fileUrl}`);
        const filename = escapeHtml(media.filename || 'Tệp đính kèm');
        if (media.type === 'image') {
            mediaHtml.push(`<div class="user-media-item-wrapper"><img src="${source}" class="user-media-item" onclick="openMediaLightbox('${source}', 'image')" alt="${filename}"></div>`);
        } else if (media.type === 'video') {
            mediaHtml.push(`<video src="${source}" controls playsinline class="user-video-item"></video>`);
        } else if (media.type === 'audio') {
            mediaHtml.push(`<div class="user-audio-card"><div class="user-audio-label"><i class="fa-solid fa-microphone-lines"></i> ${filename}</div><audio controls src="${source}" style="height:32px;"></audio></div>`);
        } else {
            mediaHtml.push(`<a class="user-file-card" href="${source}" download><i class="fa-solid fa-file"></i> ${filename}</a>`);
        }
    }

    const mediaContainer = mediaHtml.length
        ? `<div class="user-preview-container" id="user-media-${reportId}">${mediaHtml.join('')}</div>`
        : '';
    const contextFilesHtml = [];
    for (const file of referenceContext.files || []) {
        const name = escapeHtml(file.name || 'Tệp ngữ cảnh');
        if (String(file.type || '').startsWith('image/')) {
            const source = escapeHtml(file.previewUrl || '');
            contextFilesHtml.push(
                `<div class="user-media-item-wrapper"><img src="${source}" class="user-media-item" onclick="openMediaLightbox('${source}', 'image')" alt="${name}"></div>`
            );
        } else {
            contextFilesHtml.push(`<span class="user-context-file">${name}</span>`);
        }
    }
    for (const media of referenceContext.reused_media || []) {
        const name = escapeHtml(media.filename || 'Tệp ngữ cảnh');
        const source = String(media.file_url || '');
        if (media.type === 'image' && source) {
            const imageUrl = escapeHtml(source.startsWith('http') ? source : `${window.location.origin}${source}`);
            contextFilesHtml.push(
                `<div class="user-media-item-wrapper"><img src="${imageUrl}" class="user-media-item" onclick="openMediaLightbox('${imageUrl}', 'image')" alt="${name}"></div>`
            );
        } else {
            contextFilesHtml.push(`<span class="user-context-file">${name}</span>`);
        }
    }
    const contextText = String(referenceContext.text || '').trim();
    const contextUrlsHtml = (referenceContext.urls || []).map(url =>
        `<span class="user-context-file"><i class="fa-solid fa-link" aria-hidden="true"></i> ${escapeHtml(url)}</span>`
    );
    const contextBlock = contextText || contextFilesHtml.length || contextUrlsHtml.length
        ? `<div class="user-context-block"><div class="user-context-heading"><i class="fa-solid fa-book-open" aria-hidden="true"></i> Ngữ cảnh đối chiếu đã nạp</div>${contextText ? `<div class="user-context-text">${escapeHtml(contextText)}</div>` : ''}${contextFilesHtml.length || contextUrlsHtml.length ? `<div class="user-context-files">${[...contextFilesHtml, ...contextUrlsHtml].join('')}</div>` : ''}</div>`
        : '';
    userMsg.innerHTML = `<div class="bubble"><div class="user-bubble-wrapper" id="user-bubble-wrapper-${reportId}">${contextBlock}${mediaContainer}<div class="user-msg-text" id="user-text-${reportId}">${renderUserPromptWithPills(prompt, urls, [], urlTitles)}</div><div class="user-msg-footer" id="user-footer-${reportId}"><button type="button" class="user-edit-btn" onclick="startEditUserPrompt('${reportId}')" title="Chỉnh sửa câu hỏi này"><i class="fa-solid fa-pen"></i> <span>Sửa</span></button></div><div class="user-edit-form" id="user-edit-form-${reportId}" style="display:none;"><div class="user-edit-attachments" id="user-edit-attachments-${reportId}"></div><textarea class="user-edit-textarea" id="user-edit-input-${reportId}" placeholder="Chỉnh sửa câu hỏi..." oninput="autoResizeTextarea(this)"></textarea><div class="user-edit-actions"><button type="button" class="user-edit-btn-cancel" onclick="cancelEditUserPrompt('${reportId}')">Hủy</button><button type="button" class="user-edit-btn-submit" onclick="submitEditUserPrompt('${reportId}')"><i class="fa-solid fa-paper-plane"></i> <span>Lưu &amp; Gửi</span></button></div></div></div></div>`;
    return userMsg;
}

/* ==============================================================================
   20. [VẤN ĐỀ 2 & 4] SEND() - STREAMING ENGINE VỚI ERROR BANNER + LIFECYCLE SYNC
   ============================================================================== */
function toggleUploadedContextMode() {
    openContextModal();
}

function copyReferenceContext(context = {}) {
    return {
        text: String(context.text || ''),
        urls: [...(context.urls || [])],
        files: [...(context.files || [])],
        reused_media: [...(context.reused_media || [])]
    };
}

function referenceContextHasContent(context = {}) {
    return Boolean(
        String(context.text || '').trim() ||
        context.urls?.length ||
        context.files?.length ||
        context.reused_media?.length
    );
}

function getActiveReferenceContext() {
    return copyReferenceContext(
        session_store[activeSessionId]?.referenceContext || {}
    );
}

function renderActiveContextCard() {
    const card = document.getElementById('activeContextCard');
    const summary = document.getElementById('activeContextSummary');
    if (!card || !summary) return;
    const context = getActiveReferenceContext();
    if (!referenceContextHasContent(context)) {
        card.hidden = true;
        summary.textContent = '';
        return;
    }

    const files = [...context.files, ...context.reused_media];
    const inspectedChars = context.files.reduce(
        (total, file) => total + Number(file.inspection?.char_count || 0),
        0
    );
    const fileNames = files.length
        ? `${files.length} tệp/ảnh`
        : 'Không có tệp';
    const totalChars = String(context.text || '').length + inspectedChars;
    const charLabel = `${new Intl.NumberFormat('vi-VN').format(totalChars)} ký tự`;
    const urlLabel = context.urls.length
        ? ` · ${context.urls.length} URL`
        : '';
    const overLimit = context.files.some(file =>
        file.inspection?.status === 'complete' &&
        isFileOverConfiguredLimit(file.inspection)
    );
    summary.innerHTML = `${escapeHtml(fileNames)} · ${escapeHtml(charLabel)}${escapeHtml(urlLabel)}${overLimit ? ' · <span class="active-context-warning"><i class="fa-solid fa-triangle-exclamation" aria-hidden="true"></i> Có tệp vượt giới hạn</span>' : ''}`;
    card.hidden = false;
}

function renderContextPreviews() {
    const container = document.getElementById('contextPreviews');
    if (!container || !contextDraft) return;
    container.innerHTML = '';
    contextDraft.files.forEach((file, index) => {
        const type = String(file.type || '');
        if (type.startsWith('image/')) {
            const image = document.createElement('div');
            image.className = 'image-preview-container';
            const source = file.previewUrl || '';
            image.innerHTML = `
                <img src="${escapeHtml(source)}" class="preview-img"
                     onclick="openMediaLightbox('${escapeHtml(source)}', 'image')"
                     alt="${escapeHtml(file.name || 'Ảnh ngữ cảnh')}">
                <button type="button" class="image-preview-close-btn"
                        onclick="removeContextFile(${index})" aria-label="Xóa ảnh">&times;</button>
                <span class="image-preview-caption">${escapeHtml(file.name || 'Ảnh ngữ cảnh')}</span>
            `;
            container.appendChild(image);
        } else {
            const item = document.createElement('div');
            item.className = 'file-preview-item';
            const chip = document.createElement('div');
            chip.className = `preview-chip${isPdfUploadFile(file) ? ' pdf-preview-chip' : ''}`;
            const icon = type.startsWith('video/')
                ? 'fa-video'
                : type.startsWith('audio/')
                    ? 'fa-microphone-lines'
                    : isPdfUploadFile(file)
                        ? 'fa-file-pdf'
                        : 'fa-file';
            chip.innerHTML = `
                <i class="fa-solid ${icon}" aria-hidden="true"></i>
                <span>${escapeHtml(file.name || 'Tệp ngữ cảnh')}</span>
                <button type="button" class="pdf-preview-remove"
                        onclick="removeContextFile(${index})" aria-label="Gỡ tệp">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            `;
            item.appendChild(chip);
            if (isInspectableDocument(file)) appendFileContentStats(item, file);
            container.appendChild(item);
        }
    });

    contextDraft.reused_media.forEach((media, index) => {
        const source = String(media.file_url || '');
        if (!source) return;
        const url = source.startsWith('http') ? source : `${window.location.origin}${source}`;
        if (media.type === 'image') {
            const image = document.createElement('div');
            image.className = 'image-preview-container';
            image.innerHTML = `
                <img src="${escapeHtml(url)}" class="preview-img"
                     onclick="openMediaLightbox('${escapeHtml(url)}', 'image')"
                     alt="${escapeHtml(media.filename || 'Ảnh ngữ cảnh')}">
                <button type="button" class="image-preview-close-btn"
                        onclick="removeReusedContextMedia(${index})" aria-label="Xóa ảnh">&times;</button>
                <span class="image-preview-caption">${escapeHtml(media.filename || 'Ảnh ngữ cảnh')}</span>
            `;
            container.appendChild(image);
        } else {
            const item = document.createElement('div');
            item.className = 'file-preview-item';
            const chip = document.createElement('div');
            chip.className = 'preview-chip';
            const icon = media.type === 'video' ? 'fa-video'
                : media.type === 'audio' ? 'fa-microphone-lines' : 'fa-file';
            chip.innerHTML = `
                <i class="fa-solid ${icon}" aria-hidden="true"></i>
                <span>${escapeHtml(media.filename || 'Tệp ngữ cảnh')}</span>
                <button type="button" class="pdf-preview-remove"
                        onclick="removeReusedContextMedia(${index})" aria-label="Gỡ tệp">
                    <i class="fa-solid fa-xmark" aria-hidden="true"></i>
                </button>
            `;
            item.appendChild(chip);
            container.appendChild(item);
        }
    });

    contextDraft.urls.forEach((url, index) => {
        const chip = document.createElement('div');
        chip.className = 'preview-chip';
        chip.innerHTML = `
            <i class="fa-solid fa-link" style="color:var(--accent-cyan)" aria-hidden="true"></i>
            <span style="overflow-wrap:anywhere;">${escapeHtml(url)}</span>
            <button type="button" class="pdf-preview-remove"
                    onclick="removeContextUrl(${index})" aria-label="Gỡ URL">
                <i class="fa-solid fa-xmark" aria-hidden="true"></i>
            </button>
        `;
        container.appendChild(chip);
    });
}

function openContextModal() {
    if (!activeSessionId) {
        const session = createNewChatSession(false);
        activeSessionId = session.id;
    }
    const session = session_store[activeSessionId];
    if (!session) return;
    session.referenceContext ||= { text: '', urls: [], files: [], reused_media: [] };
    contextDraftSessionId = session.id;
    contextDraft = copyReferenceContext(session.referenceContext);
    contextDraftOriginalPreviewUrls = contextDraft.files
        .map(file => file.previewUrl)
        .filter(url => typeof url === 'string' && url.startsWith('blob:'));
    const input = document.getElementById('contextInput');
    const fileInput = document.getElementById('contextFileInput');
    if (input) input.value = contextDraft.text;
    if (fileInput) fileInput.value = '';
    renderContextPreviews();
    const modal = document.getElementById('contextModal');
    if (modal) modal.style.display = 'flex';
    renderActiveContextCard();
}

function discardContextDraft() {
    const retainedUrls = new Set(contextDraftOriginalPreviewUrls);
    for (const file of contextDraft?.files || []) {
        if (!retainedUrls.has(file.previewUrl)) revokePreviewObjectUrl(file.previewUrl);
    }
    contextDraft = null;
    contextDraftSessionId = null;
    contextDraftOriginalPreviewUrls = [];
}

function closeContextModal() {
    document.getElementById('contextModal')?.style.setProperty('display', 'none');
    discardContextDraft();
}

function applyContextDraft() {
    const session = session_store[contextDraftSessionId];
    if (!session || !contextDraft) {
        closeContextModal();
        return;
    }
    const input = document.getElementById('contextInput');
    if (input) contextDraft.text = input.value.trim();
    const retainedUrls = new Set(
        contextDraft.files
            .map(file => file.previewUrl)
            .filter(url => typeof url === 'string')
    );
    const previousUrls = new Set(
        (session.referenceContext?.files || [])
            .map(file => file.previewUrl)
            .filter(url => typeof url === 'string')
    );
    for (const url of previousUrls) {
        if (!retainedUrls.has(url)) revokePreviewObjectUrl(url);
    }
    session.referenceContext = copyReferenceContext(contextDraft);
    document.getElementById('contextModal')?.style.setProperty('display', 'none');
    discardContextDraft();
    if (session.id === activeSessionId) renderActiveContextCard();
}

function clearContextDraft() {
    if (!contextDraft) return;
    const retainedUrls = new Set(contextDraftOriginalPreviewUrls);
    for (const file of contextDraft.files) {
        if (!retainedUrls.has(file.previewUrl)) revokePreviewObjectUrl(file.previewUrl);
    }
    contextDraft.text = '';
    contextDraft.urls = [];
    contextDraft.files = [];
    contextDraft.reused_media = [];
    const input = document.getElementById('contextInput');
    if (input) input.value = '';
    renderContextPreviews();
}

function clearActiveContext(event) {
    event?.stopPropagation();
    const session = session_store[activeSessionId];
    if (!session) return;
    for (const file of session.referenceContext?.files || []) {
        revokePreviewObjectUrl(file.previewUrl);
    }
    session.referenceContext = { text: '', urls: [], files: [], reused_media: [] };
    renderActiveContextCard();
}

function removeContextFile(index) {
    if (!contextDraft || index < 0 || index >= contextDraft.files.length) return;
    const [file] = contextDraft.files.splice(index, 1);
    if (!contextDraftOriginalPreviewUrls.includes(file.previewUrl)) {
        revokePreviewObjectUrl(file.previewUrl);
    }
    renderContextPreviews();
}

function removeReusedContextMedia(index) {
    if (!contextDraft || index < 0 || index >= contextDraft.reused_media.length) return;
    contextDraft.reused_media.splice(index, 1);
    renderContextPreviews();
}

function removeContextUrl(index) {
    if (!contextDraft) return;
    contextDraft.urls.splice(index, 1);
    renderContextPreviews();
}

function autoDetectAndCleanContextLinks(textarea) {
    if (!textarea || !contextDraft) return;
    const urlRegex = /https?:\/\/[^\s<>\"']+/gi;
    const text = textarea.value;
    const detected = [...text.matchAll(urlRegex)].map(match =>
        match[0].replace(/[.,;:!?)}\]]+$/, '')
    );
    let changed = false;
    for (const url of detected) {
        const canonical = cleanCanonicalUrl(url);
        if (canonical && !contextDraft.urls.some(item =>
            cleanCanonicalUrl(item) === canonical
        )) {
            contextDraft.urls.push(url);
            changed = true;
        }
    }
    if (changed) {
        textarea.value = text.replace(urlRegex, '').replace(/\s+/g, ' ').trim();
        renderContextPreviews();
    }
}

function contextFilesSelected(event) {
    if (!contextDraft) return;
    for (const file of Array.from(event.target.files || [])) {
        if (contextDraft.files.length + contextDraft.reused_media.length >= currentLimits.max_files) {
            showToast(`Đã đạt giới hạn tối đa ${currentLimits.max_files} tệp ngữ cảnh.`, 'fa-solid fa-triangle-exclamation');
            break;
        }
        file.previewUrl = URL.createObjectURL(file);
        contextDraft.files.push(file);
        if (isInspectableDocument(file)) inspectAttachedFile(file, 'context');
    }
    event.target.value = '';
    renderContextPreviews();
}

async function handleContextPasteEvent(event) {
    if (!contextDraft) return;
    const clipboard = event.clipboardData || event.originalEvent?.clipboardData;
    const imageItems = Array.from(clipboard?.items || []).filter(item =>
        item.type.startsWith('image/')
    );
    if (!imageItems.length) return;
    event.preventDefault();
    const pastedText = clipboard.getData('text/plain');
    if (pastedText && event.target?.setRangeText) {
        event.target.setRangeText(
            pastedText,
            event.target.selectionStart,
            event.target.selectionEnd,
            'end'
        );
        event.target.dispatchEvent(new Event('input', { bubbles: true }));
    }
    for (const [index, item] of imageItems.entries()) {
        if (contextDraft.files.length + contextDraft.reused_media.length >= currentLimits.max_files) {
            showToast(`Đã đạt giới hạn tối đa ${currentLimits.max_files} tệp ngữ cảnh.`, 'fa-solid fa-triangle-exclamation');
            break;
        }
        const blob = item.getAsFile();
        if (!blob?.size) continue;
        const fileType = blob.type || item.type || 'image/png';
        const extension = fileType.split('/')[1] || 'png';
        const file = new File(
            [blob],
            `context-clipboard-${Date.now()}-${index}.${extension}`,
            { type: fileType }
        );
        file.previewUrl = URL.createObjectURL(file);
        contextDraft.files.push(file);
    }
    renderContextPreviews();
}

async function send(forceSend = false, payloadOverride = null) {
    if (!currentUser) {
        openAuthModal(() => { send(forceSend); });
        return;
    }

    if (isGlobalAILocked || isGlobalAIRequestPending) {
        showToast("Hệ thống đang xử lý một yêu cầu kiểm duyệt. Vui lòng chờ hoàn tất trước khi gửi yêu cầu mới.", "fa-solid fa-hourglass-half");
        return;
    }

    const input = document.getElementById('userInput');
    let prompt = deduplicateUrlsInText(
        payloadOverride?.prompt ?? input.value.trim()
    );
    const requestFiles = [...(payloadOverride?.files ?? attachedFiles)];
    const requestReusedMedia = [...(payloadOverride?.reused_media ?? [])];
    const activeContext = getActiveReferenceContext();
    const requestContext = copyReferenceContext(
        payloadOverride?.referenceContext || {
            text: payloadOverride?.context_text ?? activeContext.text,
            urls: payloadOverride?.context_urls ?? activeContext.urls,
            files: payloadOverride?.context_files ?? activeContext.files,
            reused_media: payloadOverride?.reused_context_media ?? activeContext.reused_media
        }
    );
    const requestUseUploadedContext = Boolean(
        payloadOverride?.useUploadedContext || referenceContextHasContent(requestContext)
    );
    const requestPastedImages = payloadOverride?.pastedImages
        ? payloadOverride.pastedImages.map(image => ({ ...image }))
        : getPastedImagesForState('chat').map(image => ({ ...image }));
    const requestUrls = [...(payloadOverride?.urls ?? attachedUrls)];
    const requestUrlTitles = payloadOverride?.urlTitles || getUrlTitlesForUrls(requestUrls);

    const wordCount = prompt.split(/\s+/).filter(Boolean).length;
    if (wordCount > currentLimits.max_prompt_words) {
        alert(`Prompt vượt quá giới hạn ${currentLimits.max_prompt_words} từ!`);
        return;
    }

    if (requestFiles.length + requestPastedImages.length > currentLimits.max_files) {
        alert(`Số lượng file đính kèm vượt quá giới hạn ${currentLimits.max_files} tệp!`);
        return;
    }

    if (
        !prompt &&
        requestFiles.length === 0 &&
        requestPastedImages.length === 0 &&
        requestUrls.length === 0 &&
        requestReusedMedia.length === 0 &&
        !referenceContextHasContent(requestContext)
    ) return;

    if (!reserveGlobalAIRequest()) {
        showToast("Hệ thống đang xử lý một yêu cầu kiểm duyệt. Vui lòng chờ hoàn tất.", "fa-solid fa-hourglass-half");
        return;
    }

    for (const file of requestFiles) {
        if (!String(file.previewUrl || '').startsWith('blob:')) {
            file.previewUrl = URL.createObjectURL(file);
        }
    }
    const fileInput = document.getElementById('fileInput');
    if (fileInput) fileInput.value = '';
    if (input) input.value = '';
    attachedFiles = [];
    attachedUrls = [];
    window.__pastedImages = window.__pastedImages.filter(image => image.stateKey !== 'chat');
    renderPreviews();

    const previousActiveSessionId = activeSessionId;
    let createdSession = false;
    let currentSession = activeSessionId
        ? session_store[activeSessionId]
        : null;
    if (currentSession && (
        currentSession.isGenerating ||
        currentSession.reportId ||
        currentSession.messagesHtml
    )) {
        currentSession = null;
    }
    if (!currentSession) {
        currentSession = createNewChatSession(true);
        createdSession = true;
    }
    currentSession.referenceContext = copyReferenceContext(requestContext);
    renderActiveContextCard();
    const previousSessionTitle = currentSession.title;
    const sessionTitle = getUniqueSessionTitle(
        generateSessionTitle(prompt, requestUrls, requestFiles, requestUrlTitles),
        currentSession.id
    );
    currentSession.title = sessionTitle;
    currentSession.previewObjectUrls = [
        ...new Set([
            ...(currentSession.previewObjectUrls || []),
            ...requestFiles
                .map(file => file.previewUrl)
                .filter(url => String(url || '').startsWith('blob:'))
        ])
    ];
    showDemo();
    const clientRequestId = typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
        ? crypto.randomUUID()
        : `${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
    const clientReportId = `fact_${Date.now()}_${clientRequestId}`;
    currentSession.isGenerating = true;
    currentSession.status = "PROCESSING";
    currentSession.taskStatus = "QUEUED";
    currentSession.waitingLabel = "Đang kiểm tra trùng lặp / khởi tạo phiên kiểm duyệt...";
    currentSession.reportId = clientReportId;
    currentSession.requestGeneration += 1;
    currentSession.abortController = new AbortController();
    currentSession.streamBuffer = "";
    currentSession.fullMarkdownText = "";
    currentSession.historySnapshotRendered = false;
    updateChatGeneratingUI(true);
    renderChatSessionsTabs();

    const messagesBox = document.getElementById('messagesContainer');
    messagesBox.removeAttribute('data-loaded-id');
    const userMsg = createChatUserMessage(
        clientReportId,
        prompt,
        requestUrls,
        requestUrlTitles,
        requestFiles,
        requestPastedImages,
        requestReusedMedia,
        requestContext
    );
    const botMsg = document.createElement('div');
    botMsg.className = 'message bot-msg';
    botMsg.id = `bot-msg-${clientReportId}`;
    const botBubble = document.createElement('div');
    botBubble.className = 'bubble markdown-body';
    botBubble.id = `bot-bubble-${clientReportId}`;
    botBubble.innerHTML = `
        <div class="session-waiting-state">
            <i class="fa-solid fa-spinner fa-spin" aria-hidden="true"></i>
            <span class="stream-status-label">Đang kiểm tra trùng lặp / khởi tạo phiên kiểm duyệt...</span>
        </div>`;
    botMsg.appendChild(botBubble);
    messagesBox.appendChild(userMsg);
    messagesBox.appendChild(botMsg);
    currentSession.messagesHtml = messagesBox.innerHTML;

    const initialLog = {
        id: clientReportId,
        timestamp: new Date().toLocaleString(),
        status: "PROCESSING",
        query: prompt || requestFiles[0]?.name || "Kiểm duyệt dữ liệu",
        query_input: prompt || requestFiles[0]?.name || "Kiểm duyệt dữ liệu",
        session_title: sessionTitle,
        raw_prompt: prompt,
        urls: [...requestUrls],
        url_titles: requestUrlTitles,
        media: [],
        sources_verified: [],
        report_summary: "⏳ Đang xử lý đối soát thực tế và phân tích kỹ thuật số..."
    };
    cachedHistoryData.unshift(initialLog);
    performClientSearchHistory(document.getElementById('historySearchInput')?.value.trim() || "");

    activeTaskPayloads[clientReportId] = {
        id: clientReportId,
        prompt,
        urls: [...requestUrls],
        url_titles: requestUrlTitles,
        files: [...requestFiles],
        pasted_images: requestPastedImages.map(image => image.base64),
        reused_media: requestReusedMedia,
        context_text: requestContext.text,
        context_urls: [...requestContext.urls],
        context_files: [...requestContext.files],
        reused_context_media: [...requestContext.reused_media],
        referenceContext: copyReferenceContext(requestContext),
        use_uploaded_context: requestUseUploadedContext,
        ocr_text: "",
        user_display: prompt || requestFiles[0]?.name || "Kiểm duyệt dữ liệu"
    };

    const formData = new FormData();
    formData.append('report_id', clientReportId);
    formData.append('prompt', prompt);
    formData.append('urls', JSON.stringify(requestUrls));
    formData.append('url_titles', JSON.stringify(requestUrlTitles));
    formData.append('reused_media', JSON.stringify(requestReusedMedia));
    formData.append('use_uploaded_context', requestUseUploadedContext ? "true" : "false");
    formData.append('pasted_images', JSON.stringify(requestPastedImages.map(image => image.base64)));
    formData.append('context_text', requestContext.text);
    formData.append('context_urls', JSON.stringify(requestContext.urls));
    formData.append('reused_context_media', JSON.stringify(requestContext.reused_media));
    requestFiles.forEach(file => formData.append('files', file));
    requestContext.files.forEach(file => formData.append('context_files', file));

    const removePendingMessages = () => {
        if (activeSessionId === currentSession.id) {
            document.getElementById(`user-msg-${clientReportId}`)?.remove();
            document.getElementById(`bot-msg-${clientReportId}`)?.remove();
            currentSession.messagesHtml = messagesBox.innerHTML;
        } else {
            const storedMessages = document.createElement('div');
            storedMessages.innerHTML = currentSession.messagesHtml || "";
            storedMessages.querySelector(`#user-msg-${clientReportId}`)?.remove();
            storedMessages.querySelector(`#bot-msg-${clientReportId}`)?.remove();
            currentSession.messagesHtml = storedMessages.innerHTML;
        }
    };
    const cleanupPendingRequest = () => {
        removePendingMessages();
        const failedPreviewUrls = new Set(
            requestFiles
                .map(file => file.previewUrl)
                .filter(url => String(url || '').startsWith('blob:'))
        );
        currentSession.previewObjectUrls = (currentSession.previewObjectUrls || [])
            .filter(url => !failedPreviewUrls.has(url));
        requestFiles.forEach(file => {
            if (String(file.previewUrl || '').startsWith('blob:')) {
                URL.revokeObjectURL(file.previewUrl);
                file.previewUrl = '';
            }
        });
        cachedHistoryData = cachedHistoryData.filter(item => item.id !== clientReportId);
        delete activeTaskPayloads[clientReportId];
        currentSession.isGenerating = false;
        currentSession.status = "IDLE";
        currentSession.taskStatus = "";
        currentSession.waitingLabel = "Đang đối soát và suy luận dữ liệu...";
        currentSession.reportId = null;
        currentSession.abortController = null;
        currentSession.streamBuffer = "";
        currentSession.fullMarkdownText = "";
        if (createdSession && previousActiveSessionId && session_store[previousActiveSessionId]) {
            const sessionIndex = chatSessions.indexOf(currentSession);
            if (sessionIndex >= 0) chatSessions.splice(sessionIndex, 1);
            delete session_store[currentSession.id];
            if (activeSessionId === currentSession.id) {
                activeSessionId = null;
                switchChatSession(previousActiveSessionId);
            }
        } else {
            currentSession.title = getUniqueSessionTitle(
                previousSessionTitle || `Phiên kiểm duyệt #${chatSessions.length}`,
                currentSession.id
            );
        }
        persistHistoryCache();
        syncActiveSessionGeneratingUI();
        renderChatSessionsTabs();
    };
    const preflightChatBox = document.getElementById('chatBox');
    if (preflightChatBox) preflightChatBox.scrollTop = preflightChatBox.scrollHeight;

    // KIỂM TRA ĐỐI SOÁT TRÙNG LẶP DỮ LIỆU
    if (!forceSend) {
        const dedupController = new AbortController();
        const dedupTimeoutId = setTimeout(() => dedupController.abort(), 8000);
        try {
            const dedupRes = await fetch(`${window.location.origin}/api/check-dedup`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
                body: JSON.stringify({ prompt: prompt, urls: requestUrls }),
                signal: dedupController.signal
            });
            if (dedupRes.ok) {
                const dedupData = await dedupRes.json();
                if (dedupData.duplicate_found) {
                    pendingForceSendPayload = {
                        prompt,
                        files: [...requestFiles],
                        pastedImages: requestPastedImages.map(image => ({ ...image })),
                        reused_media: [...requestReusedMedia],
                        referenceContext: copyReferenceContext(requestContext),
                        useUploadedContext: requestUseUploadedContext,
                        urls: [...requestUrls],
                        urlTitles: [...requestUrlTitles],
                    };
                    cleanupPendingRequest();
                    releaseGlobalAIRequestReservation();
                    showDeduplicationModal(dedupData);
                    return;
                }
            } else {
                console.error("Không thể kiểm tra dữ liệu trùng lặp:", dedupRes.status);
                showToast("Không kiểm tra được dữ liệu trùng lặp; yêu cầu vẫn sẽ được gửi.", "fa-solid fa-triangle-exclamation");
            }
        } catch (error) {
            console.error("Không thể kiểm tra dữ liệu trùng lặp:", error);
            showToast("Không kiểm tra được dữ liệu trùng lặp; yêu cầu vẫn sẽ được gửi.", "fa-solid fa-triangle-exclamation");
        } finally {
            clearTimeout(dedupTimeoutId);
        }
    }

    currentSession.taskStatus = "PROCESSING";
    currentSession.waitingLabel = "Đang xử lý yêu cầu kiểm duyệt...";
    botBubble.innerHTML = renderSessionWaitingState(currentSession);
    persistSessionBubble(currentSession, botBubble.id, botBubble);
    renderChatSessionsTabs();

    let ownsReportDetail = false;
    try {
        ownsReportDetail = await acquireReportDetailOwnership(clientReportId, `session:${currentSession.id}`);
    } catch (error) {
        console.error("[REPORT DETAIL LOCK] Không thể xác nhận quyền sở hữu báo cáo:", error);
        showToast("Không thể khởi tạo phiên kiểm duyệt. Vui lòng thử lại.", "fa-solid fa-triangle-exclamation");
    }
    if (!ownsReportDetail) {
        cleanupPendingRequest();
        releaseGlobalAIRequestReservation();
        return;
    }
    activeWorkspaceReportId = clientReportId;

    const requestLockToken = applyGlobalAILock(currentSession.id);
    releaseGlobalAIRequestReservation();
    renderChatSessionsTabs();

    const chatScrollContainer = document.getElementById('chatBox');
    if (chatScrollContainer) chatScrollContainer.scrollTop = chatScrollContainer.scrollHeight;

    let assignedReportId = clientReportId;
    const targetSessionRef = currentSession;
    const requestGeneration = targetSessionRef.requestGeneration;

    // TIẾN TRÌNH STREAMING ÂM THẦM CHẠY NGẦM 100% ĐỘC LẬP
    (async () => {
        let hadError = false;
        let wasStopped = false;
        const stopStatusPolling = startTaskStatusPolling(
            clientReportId,
            targetSessionRef,
            requestGeneration
        );
        const streamRenderer = createStreamRenderScheduler(() => {
            const liveBubble = document.getElementById(`bot-bubble-${clientReportId}`);
            if (liveBubble && activeSessionId === targetSessionRef.id) {
                const shouldFollowOutput = isChatNearBottom(chatScrollContainer);
                liveBubble.innerHTML = formatSearchSources(
                    targetSessionRef.streamBuffer,
                    getCachedReportSources(clientReportId)
                ) + '<span class="typing-cursor"></span>';
                if (shouldFollowOutput) chatScrollContainer.scrollTop = chatScrollContainer.scrollHeight;
            }
        });
        try {
            const res = await fetch(`${window.location.origin}/api/chat`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' },
                body: formData,
                signal: targetSessionRef.abortController.signal
            });

            if (!res.ok) {
                hadError = true;
                targetSessionRef.status = "ERROR";
                const errData = await res.json().catch(() => ({}));
                let errBanner = "";

                if (res.status === 429) {
                    errBanner = errData.message || errData.detail ||
                        "⚠️ Quá nhiều yêu cầu. Vui lòng thử lại sau!";
                } else if (errData.code === "API_KEYS_REQUIRED" || (errData.message && errData.message.includes("Cài đặt trước khi sử dụng"))) {
                    errBanner = errData.message || errData.detail || API_KEYS_REQUIRED_MSG;
                    showToast(errBanner, "fa-solid fa-key");
                    openSettings();
                    switchTab('tab-general', document.getElementById('tabBtnGeneral'));
                } else {
                    errBanner = friendlyApiErrorMessage(errData, res.status);
                }

                targetSessionRef.fullMarkdownText = errBanner;
                const histItem = cachedHistoryData.find(h => h.id === assignedReportId);
                if (histItem) {
                    histItem.status = "ERROR";
                    histItem.report_summary = errBanner;
                }

                const errorBannerHTML = `
                    <div style="border:1.5px solid #ef4444; background:rgba(239,68,68,0.08); border-radius:12px; padding:16px 18px; margin:8px 0; display:flex; flex-direction:column; gap:12px;">
                        <div style="display:flex; align-items:flex-start; gap:10px;">
                            <i class="fa-solid fa-circle-exclamation" style="color:#ef4444; font-size:1.3rem; flex-shrink:0; margin-top:2px;"></i>
                            <div style="flex:1;">
                                <div style="font-weight:800; color:#ef4444; margin-bottom:4px; font-size:0.95rem;">⚠️ ĐÃ XẢY RA SỰ CỐ</div>
                                <div style="font-size:0.88rem; color:var(--text-primary); line-height:1.55;">${escapeHtml(errBanner)}</div>
                            </div>
                        </div>
                        <div style="display:flex; justify-content:flex-end; gap:8px;">
                            <button type="button" class="send-btn" style="font-size:0.82rem; padding:7px 16px;" onclick="handleRegenerate('${clientReportId}')">
                                <i class="fa-solid fa-arrows-rotate"></i> <span>Thử lại ngay</span>
                            </button>
                        </div>
                    </div>
                `;

                botBubble.innerHTML = errorBannerHTML;
                return;
            }

            const returnedReportId = res.headers.get("X-Report-Id");
            if (returnedReportId) assignedReportId = returnedReportId;

            targetSessionRef.reader = res.body.getReader();
            const decoder = new TextDecoder();

            while (true) {
                const { done, value } = await targetSessionRef.reader.read();
                if (done) break;
                const chunk = decoder.decode(value, { stream: true });
                if (!targetSessionRef.historySnapshotRendered) {
                    targetSessionRef.streamBuffer += chunk;
                    targetSessionRef.fullMarkdownText += chunk;
                }

                if (!targetSessionRef.historySnapshotRendered && activeSessionId === targetSessionRef.id) {
                    streamRenderer.schedule();
                }
            }

            const finalChunk = decoder.decode();
            if (finalChunk && !targetSessionRef.historySnapshotRendered) {
                targetSessionRef.streamBuffer += finalChunk;
                targetSessionRef.fullMarkdownText += finalChunk;
            }

            if (!targetSessionRef.historySnapshotRendered && !targetSessionRef.fullMarkdownText.trim()) {
                throw new Error("EMPTY_AI_RESPONSE");
            }

            if (!targetSessionRef.historySnapshotRendered) {
                targetSessionRef.status = "COMPLETED";
                upsertStreamHistoryItem(
                    assignedReportId,
                    "COMPLETED",
                    targetSessionRef.fullMarkdownText,
                    targetSessionRef
                );
            }
            showToast(`✅ Đã hoàn thành kiểm duyệt: ${sessionTitle}`, "fa-solid fa-circle-check");
        } catch(e) {
            let errMsg = "";
            if (targetSessionRef.historySnapshotRendered) {
                wasStopped = false;
                hadError = false;
            } else if (e.name === 'AbortError') {
                wasStopped = true;
                targetSessionRef.status = "STOPPED";
                // [VẤN ĐỀ 4] Đánh dấu log trong cachedHistoryData là STOPPED
                const histItem = cachedHistoryData.find(h => h.id === assignedReportId);
                if (histItem) {
                    histItem.status = "STOPPED";
                    histItem.report_summary = "🛑 Đã dừng bởi người dùng (một phần báo cáo đã được tạo).";
                }
                showToast("Đã dừng phiên kiểm duyệt theo yêu cầu!", "fa-solid fa-hand");
            } else {
                hadError = true;
                targetSessionRef.status = "ERROR";
                errMsg = (e.message && e.message.includes("429"))
                    ? "⚠️ Hệ thống đang quá tải lượt truy cập API. Vui lòng thử lại sau ít phút!"
                    : e.message === "EMPTY_AI_RESPONSE"
                        ? "⚠️ Hệ thống đã kết thúc xử lý nhưng chưa nhận được nội dung phản hồi. Vui lòng thử lại."
                        : "⚠️ Đã xảy ra lỗi trong quá trình kết nối AI. Vui lòng thử lại sau.";
                targetSessionRef.fullMarkdownText += `\n\n${errMsg}`;
                const histItem = cachedHistoryData.find(h => h.id === assignedReportId);
                if (histItem) {
                    histItem.status = "ERROR";
                    histItem.report_summary = errMsg;
                }
            }

            if (wasStopped) {
                // [VẤN ĐỀ 4] Hiển thị partial + nhãn STOPPED
                const partialHtml = formatSearchSources(
                    targetSessionRef.streamBuffer || "*(Chưa có nội dung nào được tạo)*",
                    getCachedReportSources(assignedReportId)
                );
                botBubble.innerHTML = partialHtml + `
                    <div style="border:1.5px solid #94a3b8; background:rgba(148,163,184,0.08); border-radius:12px; padding:14px 18px; margin:12px 0; display:flex; align-items:center; gap:10px;">
                        <i class="fa-solid fa-hand" style="color:#cbd5e1; font-size:1.2rem;"></i>
                        <div style="font-size:0.88rem; color:var(--text-primary);">
                            <strong style="color:#cbd5e1;">🛑 ĐÃ DỪNG TẠO</strong> — Bạn đã dừng phiên kiểm duyệt này theo yêu cầu.
                        </div>
                    </div>
                `;
            } else if (hadError) {
                const catchErrorBanner = `
                    <div style="border:1.5px solid #ef4444; background:rgba(239,68,68,0.08); border-radius:12px; padding:16px 18px; margin:8px 0; display:flex; flex-direction:column; gap:12px;">
                        <div style="display:flex; align-items:flex-start; gap:10px;">
                            <i class="fa-solid fa-circle-exclamation" style="color:#ef4444; font-size:1.3rem; flex-shrink:0; margin-top:2px;"></i>
                            <div style="flex:1;">
                                <div style="font-weight:800; color:#ef4444; margin-bottom:4px; font-size:0.95rem;">⚠️ ĐÃ XẢY RA SỰ CỐ</div>
                                <div style="font-size:0.88rem; color:var(--text-primary); line-height:1.55;">${escapeHtml(errMsg)}</div>
                            </div>
                        </div>
                        <div style="display:flex; justify-content:flex-end; gap:8px;">
                            <button type="button" class="send-btn" style="font-size:0.82rem; padding:7px 16px;" onclick="handleRegenerate('${clientReportId}')">
                                <i class="fa-solid fa-arrows-rotate"></i> <span>Thử lại ngay</span>
                            </button>
                        </div>
                    </div>
                `;
                botBubble.innerHTML = catchErrorBanner;
            }
        } finally {
            streamRenderer.cancel();
            stopStatusPolling();
            targetSessionRef.isGenerating = false;
            targetSessionRef.reader = null;

            if (targetSessionRef.lockToken === requestLockToken) {
                targetSessionRef.lockToken = null;
            }
            releaseGlobalAILock(requestLockToken);

            renderChatSessionsTabs();
            const historySync = new Promise(resolve => setTimeout(resolve, 300))
                .then(() => fetchHistoryData(true))
                .then(() => refreshSessionReportFromHistory(
                    targetSessionRef.id,
                    assignedReportId,
                    requestGeneration
                ));
            void historySync.catch(error => {
                console.debug("[HISTORY SYNC] Background refresh failed:", error);
            });

            if (!hadError && !wasStopped) {
                    const feedbackBarHtml = renderFeedbackBarHTML(assignedReportId, 0, 0, [], targetSessionRef.fullMarkdownText, false, false);
                    const finalHtml = formatSearchSources(
                        targetSessionRef.fullMarkdownText,
                        getCachedReportSources(assignedReportId)
                    ) + feedbackBarHtml;

                    botBubble.innerHTML = finalHtml;
                    if (activeSessionId === targetSessionRef.id) {
                        if (window.renderMathInElement) {
                            renderMathInElement(botBubble, {
                                delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
                                throwOnError: false
                            });
                        }
                    }
                } else if (wasStopped) {
                    // [VẤN ĐỀ 4] Với STOPPED: Vẫn hiển thị nút regenerate để user có thể tiếp tục
                    const stoppedFooterHtml = `
                        <div class="feedback-action-bar" id="feedback-bar-${assignedReportId}">
                            <button type="button" class="action-icon-btn btn-regenerate" onclick="handleRegenerate('${assignedReportId}')" data-tooltip="Tạo lại báo cáo từ đầu" aria-label="Tạo lại">
                                <i class="fa-solid fa-arrows-rotate motion-spin-hover"></i>
                            </button>
                            <button type="button" class="action-icon-btn btn-ai-assistant" onclick="toggleFollowupDrawer('${assignedReportId}', false)" data-tooltip="Hỏi đáp sâu cùng Trợ lý AI" aria-label="Hỏi đáp Trợ lý AI">
                                <i class="fa-solid fa-wand-magic-sparkles motion-pulse"></i>
                            </button>
                        </div>
                        <div class="comments-drawer" id="comments-drawer-${assignedReportId}"></div>
                        <div class="followup-drawer" id="followup-drawer-${assignedReportId}">
                            <div class="followup-header">
                                <span><i class="fa-solid fa-robot" style="color:var(--accent-indigo);"></i> Trợ Lý AI Giải Đáp Báo Cáo</span>
                                <button type="button" onclick="toggleFollowupDrawer('${assignedReportId}', false)" style="background:none; border:none; color:var(--text-secondary); cursor:pointer; font-size:1rem; width:36px; height:36px; display:flex; align-items:center; justify-content:center;"><i class="fa-solid fa-xmark"></i></button>
                            </div>
                            <div class="quick-chips-box">
                                <button type="button" class="quick-chip" onclick="askFollowupQuestion('${assignedReportId}', 'Tại sao hệ thống lại đưa ra kết luận này?', false)"><i class="fa-solid fa-circle-question"></i> <span>Cơ sở kết luận?</span></button>
                            </div>
                            <div class="followup-chat-box" id="followup-chat-box-${assignedReportId}">
                                <div class="followup-msg-ai">Xin chào! Tôi có thể giúp bạn làm rõ các phát hiện kỹ thuật trong báo cáo này.</div>
                            </div>
                            <div class="comment-input-row" style="margin-top:8px;">
                                <input type="text" class="comment-input" id="followup-input-${assignedReportId}" placeholder="Hỏi thêm về báo cáo này..." onkeydown="if(event.key==='Enter') askFollowupCustom('${assignedReportId}', false)">
                                <button type="button" class="comment-send-btn" id="followup-send-btn-${assignedReportId}" onclick="askFollowupCustom('${assignedReportId}', false)"><i class="fa-solid fa-arrow-up"></i> <span>Hỏi</span></button>
                                <button type="button" class="stop-btn" id="followup-stop-btn-${assignedReportId}" style="display:none; padding:6px 14px; min-height:36px; border-radius:6px;" onclick="stopFollowupGeneration('${assignedReportId}', false)"><i class="fa-solid fa-square"></i> <span>Dừng</span></button>
                            </div>
                        </div>
                    `;
                    botBubble.innerHTML += stoppedFooterHtml;
                }

            persistSessionBubble(targetSessionRef, `bot-bubble-${clientReportId}`, botBubble);
        }
    })();
}

/* ==============================================================================
   21. [VẤN ĐỀ 4] STOP GENERATION HANDLER - ĐỒNG BỘ VỚI BACKEND
   ============================================================================== */
async function stopChatGeneration() {
    const currentSession = activeSessionId ? session_store[activeSessionId] : null;
    const reportId = currentSession ? currentSession.reportId : null;

    if (currentSession && currentSession.abortController) {
        try {
            currentSession.abortController.abort();
        } catch(e) {}
        currentSession.abortController = null;
        currentSession.isGenerating = false;
        currentSession.status = "STOPPED";
        currentSession.reader = null;
    }

    // [VẤN ĐỀ 4] Cập nhật cachedHistoryData ngay lập tức để UI không bị treo spinner
    if (reportId) {
        const histItem = cachedHistoryData.find(h => h.id === reportId);
        if (histItem) {
            histItem.status = "STOPPED";
            histItem.report_summary = "🛑 Đã dừng bởi người dùng (một phần báo cáo đã được tạo).";
        }

        // Gửi request thông báo hủy lên server để backend đánh dấu STOPPED trong SQLite
        try {
            await fetch(`${window.location.origin}/api/tasks/${encodeURIComponent(reportId)}/cancel`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' }
            });
            console.log(`[STOP] Đã gửi yêu cầu dừng task ${reportId} lên server.`);
        } catch(err) {
            console.warn("[STOP] Không thể gửi yêu cầu dừng lên server:", err);
        }
    }

    // [VẤN ĐỀ 4] Giải phóng Global Lock + khôi phục nút "Kiểm Duyệt" tức thì
    if (currentSession?.lockToken) {
        releaseGlobalAILock(currentSession.lockToken);
        currentSession.lockToken = null;
    }
    renderChatSessionsTabs();

    // Refresh lại lịch sử để đồng bộ status từ DB
    try {
        await fetchHistoryData(true);
    } catch(e) {}

    showToast("Đã dừng phiên kiểm duyệt hiện tại!", "fa-solid fa-hand");
}

/* ==============================================================================
   22. DEDUPLICATION MODAL
   ============================================================================== */
function showDeduplicationModal(dedupData) {
    pendingDedupMatch = dedupData.cached_report;
    const percent = Math.round((dedupData.similarity || 1.0) * 100);
    document.getElementById('dedupPercentBadge').textContent = `${percent}%`;
    document.getElementById('dedupReasonText').textContent = dedupData.reason || "Trùng khớp ngữ nghĩa với bài kiểm duyệt đã lưu!";
    document.getElementById('dedupTime').textContent = dedupData.cached_report.timestamp || "--";
    document.getElementById('dedupMetrics').innerHTML = `<span style="color:#10b981"><i class="fa-solid fa-check"></i> Đã thẩm định hoàn tất</span>`;
    document.getElementById('dedupQuery').textContent = dedupData.cached_report.query || "--";
    document.getElementById('dedupSummary').textContent = (dedupData.cached_report.report_summary || "--").substring(0, 150) + "...";
    document.getElementById('dedupModal').style.display = 'flex';
}

function closeDedupModal() {
    document.getElementById('dedupModal').style.display = 'none';
    pendingForceSendPayload = null;
    syncActiveSessionGeneratingUI();
}

function proceedViewOldResult() {
    closeDedupModal();
    if (pendingDedupMatch && pendingDedupMatch.id) {
        openReportById(pendingDedupMatch.id);
    }
    pendingDedupMatch = null;
}

function proceedForceSend() {
    const snapshot = pendingForceSendPayload;
    pendingForceSendPayload = null;
    closeDedupModal();
    pendingDedupMatch = null;
    if (snapshot) send(true, snapshot);
}

async function openReportById(reportId) {
    try {
        const res = await fetch(`${window.location.origin}/api/history/${encodeURIComponent(reportId)}`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
            credentials: 'include'
        });
        if (!res.ok) {
            const errorData = await res.json().catch(() => ({}));
            throw new Error(
                errorData.detail || errorData.message ||
                `Không thể tải báo cáo (HTTP ${res.status}).`
            );
        }
        const item = await res.json();
        isForumModalDetail = false;
        await openReportDetailModalWithItem(item);
    } catch (error) {
        showToast(error.message || "Lỗi kết nối khi tải báo cáo!", "fa-solid fa-circle-exclamation");
    }
}

/* ==============================================================================
   23. EDIT USER PROMPT + [VẤN ĐỀ 2] REGENERATE WITH STATE RESET
   ============================================================================== */
function renderEditableMediaPreview(reportId, payload) {
    const container = document.getElementById(`user-media-${reportId}`);
    if (!container) return;

    const previewItems = [];
    const mediaUrl = value => {
        const url = String(value || "").trim();
        return url.startsWith("http") ? url : `${window.location.origin}${url}`;
    };
    const addMedia = (item, fallbackName) => {
        if (!item) return;
        const name = escapeHtml(item.name || item.filename || fallbackName);
        const type = String(item.type || "").toLowerCase();
        const source = item.previewUrl || item.base64 || mediaUrl(item.file_url);
        if (type.startsWith("image") || type === "image" || item.base64) {
            previewItems.push(
                `<div class="user-media-item-wrapper"><img src="${escapeHtml(source)}" class="user-media-item" alt="${name}"></div>`
            );
        } else if (type.startsWith("video") || type === "video") {
            previewItems.push(
                `<video src="${escapeHtml(source)}" controls playsinline class="user-video-item"></video>`
            );
        } else if (type.startsWith("audio") || type === "audio") {
            previewItems.push(
                `<div class="user-edit-media-file"><i class="fa-solid fa-microphone-lines"></i> ${name}</div>`
            );
        } else if (isPdfUploadFile(item)) {
            previewItems.push(
                `<div class="user-edit-media-file"><i class="fa-solid fa-file-pdf" aria-hidden="true"></i> PDF · ${name}</div>`
            );
        } else {
            previewItems.push(
                `<div class="user-edit-media-file"><i class="fa-solid fa-file-lines"></i> ${name}</div>`
            );
        }
    };

    (payload.files || []).forEach(file => addMedia(file, "Tệp đính kèm"));
    (payload.pasted_images || []).forEach((image, index) => {
        addMedia({
            type: "image",
            base64: typeof image === "string" ? image : image?.base64,
            filename: `Ảnh đã dán ${index + 1}`,
        }, "Ảnh đã dán");
    });
    (payload.reused_media || []).forEach(item => addMedia(item, "Tệp đính kèm"));

    container.innerHTML = previewItems.join("");
    container.style.display = previewItems.length ? "flex" : "none";
}

function renderUserEditAttachments(reportId, payload) {
    const container = document.getElementById(`user-edit-attachments-${reportId}`);
    if (!container) return;
    const historyItem = cachedHistoryData.find(item => item.id === reportId);
    const sources = historyItem?.sources_verified || [];
    const rows = [];

    (payload.urls || []).forEach((url, index) => {
        const title = findSourceTitleForUrl(url, sources);
        rows.push(`
            <div class="user-edit-attachment">
                ${_buildUserLinkCardHTML(url, title)}
                <button type="button" class="user-edit-attachment-remove" data-kind="urls" data-index="${index}" aria-label="Gỡ liên kết ${escapeHtml(title || getDomainFromUrl(url))}" title="Gỡ liên kết">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
        `);
    });
    (payload.files || []).forEach((file, index) => {
        rows.push(`
            <div class="user-edit-attachment user-edit-file-attachment">
                <span><i class="fa-solid fa-file-lines"></i> ${escapeHtml(file.name || "Tệp đính kèm")}</span>
                <button type="button" class="user-edit-attachment-remove" data-kind="files" data-index="${index}" aria-label="Gỡ tệp ${escapeHtml(file.name || "đính kèm")}" title="Gỡ tệp">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
        `);
    });
    (payload.pasted_images || []).forEach((image, index) => {
        const imageSource = typeof image === "string" ? image : image?.base64;
        rows.push(`
            <div class="user-edit-attachment user-edit-file-attachment">
                ${imageSource ? `<img src="${escapeHtml(imageSource)}" alt="Ảnh đã dán ${index + 1}">` : ""}
                <span><i class="fa-solid fa-image"></i> Ảnh đã dán ${index + 1}</span>
                <button type="button" class="user-edit-attachment-remove" data-kind="pasted_images" data-index="${index}" aria-label="Gỡ ảnh đã dán ${index + 1}" title="Gỡ ảnh">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
        `);
    });
    (payload.reused_media || []).forEach((file, index) => {
        rows.push(`
            <div class="user-edit-attachment user-edit-file-attachment">
                <span><i class="fa-solid fa-file-lines"></i> ${escapeHtml(file.filename || "Tệp đính kèm")}</span>
                <button type="button" class="user-edit-attachment-remove" data-kind="reused_media" data-index="${index}" aria-label="Gỡ tệp ${escapeHtml(file.filename || "đính kèm")}" title="Gỡ tệp">
                    <i class="fa-solid fa-xmark"></i>
                </button>
            </div>
        `);
    });

    container.innerHTML = rows.length
        ? `<div class="user-edit-attachments-label">Liên kết và tệp đính kèm (bấm × để gỡ)</div>${rows.join("")}`
        : '<div class="user-edit-attachments-empty">Không còn liên kết hoặc tệp đính kèm.</div>';
    container.onclick = event => {
        const button = event.target instanceof Element
            ? event.target.closest(".user-edit-attachment-remove")
            : null;
        if (!button) return;
        removeUserEditAttachment(
            reportId,
            button.dataset.kind,
            Number(button.dataset.index)
        );
    };
}

function removeUserEditAttachment(reportId, kind, index) {
    const payload = activeTaskPayloads[reportId];
    if (!payload || !Number.isInteger(index) || index < 0) return;
    const collection = payload[kind];
    if (!Array.isArray(collection) || index >= collection.length) return;
    const removedValue = collection[index];
    collection.splice(index, 1);
    if (kind === "urls") {
        const removedCanonicalUrl = cleanCanonicalUrl(removedValue);
        payload.prompt = String(payload.prompt || "")
            .replace(/https?:\/\/[^\s<>\"']+/gi, token => {
                const cleanUrl = token.replace(/[.,;:!?)}\]]+$/, "");
                return cleanCanonicalUrl(cleanUrl) === removedCanonicalUrl
                    ? token.slice(cleanUrl.length)
                    : token;
            })
            .replace(/\s+/g, " ")
            .trim();
        const textEl = document.getElementById(`user-text-${reportId}`);
        const historyItem = cachedHistoryData.find(item => item.id === reportId);
        if (textEl) {
            textEl.innerHTML = renderUserPromptWithPills(
                payload.prompt || "",
                payload.urls || [],
                historyItem?.sources_verified || [],
                historyItem?.url_titles || []
            );
        }
    }
    renderUserEditAttachments(reportId, payload);
    renderEditableMediaPreview(reportId, payload);
}

function startEditUserPrompt(reportId) {
    let payload = activeTaskPayloads[reportId];
    if (!payload) {
        const item = cachedHistoryData.find(h => h.id === reportId);
        if (item) registerTaskPayloadFromHistoryItem(item);
        payload = activeTaskPayloads[reportId] || {};
    }
    const textEl = document.getElementById(`user-text-${reportId}`);
    const formEl = document.getElementById(`user-edit-form-${reportId}`);
    const inputEl = document.getElementById(`user-edit-input-${reportId}`);
    const footerEl = document.getElementById(`user-footer-${reportId}`);

    if (!formEl || !inputEl) return;

    const hasStructuredInput = Boolean(
        (Array.isArray(payload.urls) && payload.urls.length) ||
        (Array.isArray(payload.files) && payload.files.length) ||
        (Array.isArray(payload.pasted_images) && payload.pasted_images.length) ||
        (Array.isArray(payload.reused_media) && payload.reused_media.length)
    );
    let currentPrompt = "";
    if (payload.prompt !== undefined && payload.prompt !== null) {
        currentPrompt = payload.prompt;
    } else if (!hasStructuredInput && textEl) {
        currentPrompt = textEl.innerText.trim();
    }

    inputEl.value = deduplicateUrlsInText(currentPrompt)
        .replace(/https?:\/\/[^\s<>\"']+/gi, " ")
        .replace(/\s+/g, " ")
        .trim();
    renderUserEditAttachments(reportId, payload);
    if (textEl) {
        textEl.dataset.editing = "true";
        textEl.style.display = 'none';
    }
    if (footerEl) footerEl.style.display = 'none';
    formEl.style.display = 'flex';

    autoResizeTextarea(inputEl);
    inputEl.focus();
}

function cancelEditUserPrompt(reportId) {
    const textEl = document.getElementById(`user-text-${reportId}`);
    const formEl = document.getElementById(`user-edit-form-${reportId}`);
    const footerEl = document.getElementById(`user-footer-${reportId}`);
    if (textEl) {
        delete textEl.dataset.editing;
        textEl.style.display = 'block';
    }
    if (footerEl) footerEl.style.display = 'flex';
    if (formEl) formEl.style.display = 'none';
}

async function submitEditUserPrompt(reportId) {
    if (isGlobalAILocked || isGlobalAIRequestPending) {
        showToast("⚠️ Hệ thống đang xử lý 1 yêu cầu khác. Vui lòng chờ hoàn tất trước khi lưu và tạo lại!", "fa-solid fa-hourglass-half");
        return;
    }

    const textEl = document.getElementById(`user-text-${reportId}`);
    const formEl = document.getElementById(`user-edit-form-${reportId}`);
    const inputEl = document.getElementById(`user-edit-input-${reportId}`);
    const footerEl = document.getElementById(`user-footer-${reportId}`);

    if (!inputEl) return;
    if (!activeTaskPayloads[reportId]) {
        const item = cachedHistoryData.find(h => h.id === reportId);
        if (item) registerTaskPayloadFromHistoryItem(item);
    }
    const payload = activeTaskPayloads[reportId] || {};
    const newPrompt = deduplicateUrlsInText(inputEl.value.trim());
    const promptUrls = newPrompt.match(/https?:\/\/[^\s<>\"']+/gi) || [];
    const cleanUrls = [];
    const seenUrls = new Set();
    [...(payload.urls || []), ...promptUrls].forEach(url => {
        const canonical = cleanCanonicalUrl(url);
        if (canonical && !seenUrls.has(canonical)) {
            seenUrls.add(canonical);
            cleanUrls.push(url.trim());
        }
    });
    payload.urls = cleanUrls;
    const hasStructuredInput = Boolean(
        (Array.isArray(payload.urls) && payload.urls.length) ||
        (Array.isArray(payload.files) && payload.files.length) ||
        (Array.isArray(payload.pasted_images) && payload.pasted_images.length) ||
        (Array.isArray(payload.reused_media) && payload.reused_media.length)
    );
    if (!newPrompt && !hasStructuredInput) {
        alert("Nội dung câu hỏi không được để trống!");
        return;
    }

    if (textEl) {
        delete textEl.dataset.editing;
        const item = cachedHistoryData.find(entry => entry.id === reportId);
        textEl.innerHTML = renderUserPromptWithPills(
            newPrompt,
            payload.urls || [],
            item?.sources_verified || [],
            item?.url_titles || []
        );
        textEl.style.display = 'block';
    }
    if (footerEl) footerEl.style.display = 'flex';
    if (formEl) formEl.style.display = 'none';

    if (activeTaskPayloads[reportId]) {
        activeTaskPayloads[reportId].prompt = newPrompt;
        activeTaskPayloads[reportId].user_display =
            newPrompt || (payload.urls || []).join(" ");
    }

    showToast("Đang phân tích lại theo câu hỏi mới...", "fa-solid fa-arrows-rotate");
    await handleRegenerate(reportId);
}

/**
 * [VẤN ĐỀ 2] REGENERATE với đầy đủ State Reset:
 * - Xóa sạch nội dung cũ trong botBubble.
 * - Chèn spinner chờ live kèm typing cursor.
 * - Cập nhật item.status = 'PROCESSING' trong cachedHistoryData.
 * - Xóa buffer cũ trong session_store[sessionId].
 * - Khi hoàn thành: cập nhật đúng status COMPLETED / ERROR / STOPPED.
 */
async function handleRegenerate(reportId) {
    if (!currentUser) {
        openAuthModal();
        return;
    }

    if (isGlobalAILocked || isGlobalAIRequestPending) {
        showToast("⚠️ Hệ thống đang xử lý 1 yêu cầu khác. Vui lòng chờ hoàn tất!", "fa-solid fa-hourglass-half");
        return;
    }

    let payload = activeTaskPayloads[reportId];
    if (!payload) {
        const item = cachedHistoryData.find(h => h.id === reportId) || cachedForumData.find(f => f.id === reportId);
        if (item) {
            registerTaskPayloadFromHistoryItem(item);
            payload = activeTaskPayloads[reportId];
        }
    }

    if (!payload) {
        showToast("Không tìm thấy dữ liệu gốc để tạo lại báo cáo này.", "fa-solid fa-triangle-exclamation");
        return;
    }

    if (!reserveGlobalAIRequest()) {
        showToast("Hệ thống đang xử lý một yêu cầu kiểm duyệt khác. Vui lòng chờ hoàn tất trước khi tạo lại.", "fa-solid fa-hourglass-half");
        return;
    }

    let currentSession = chatSessions.find(session => session.reportId === reportId) || null;
    let createdSessionForRegeneration = false;
    if (!currentSession) {
        currentSession = activeSessionId ? session_store[activeSessionId] : null;
        if (currentSession && currentSession.reportId && currentSession.reportId !== reportId) {
            const messagesBox = document.getElementById('messagesContainer');
            const sessionTitle = generateSessionTitle(
                payload.prompt || "Tạo lại báo cáo",
                payload.urls || [],
                payload.files || [],
                payload.url_titles || []
            );
            currentSession = createNewChatSession(false, `Tạo lại: ${sessionTitle}`);
            createdSessionForRegeneration = true;
            currentSession.messagesHtml = messagesBox ? messagesBox.innerHTML : "";
            currentSession.reportId = reportId;
        } else if (!currentSession) {
            currentSession = createNewChatSession(false, "Tạo lại báo cáo");
            createdSessionForRegeneration = true;
            currentSession.reportId = reportId;
        }
    }
    currentSession.referenceContext = copyReferenceContext(
        payload.referenceContext || {
            text: payload.context_text,
            urls: payload.context_urls,
            files: payload.context_files,
            reused_media: payload.reused_context_media
        }
    );
    let ownsReportDetail = false;
    try {
        ownsReportDetail = await acquireReportDetailOwnership(reportId, `session:${currentSession.id}`);
    } catch (error) {
        console.error("[REPORT DETAIL LOCK] Không thể xác nhận quyền sở hữu báo cáo để tạo lại:", error);
    }
    if (!ownsReportDetail) {
        releaseGlobalAIRequestReservation();
        if (createdSessionForRegeneration) {
            chatSessions = chatSessions.filter(session => session.id !== currentSession.id);
            delete session_store[currentSession.id];
            renderChatSessionsTabs();
        }
        return;
    }
    currentSession.requestGeneration += 1;
    if (activeSessionId !== currentSession.id) {
        switchChatSession(currentSession.id);
    }
    renderActiveContextCard();

    const botBubble = document.getElementById(`bot-bubble-${reportId}`);
    if (!botBubble) {
        releaseReportDetailOwnership(reportId, `session:${currentSession.id}`);
        releaseGlobalAIRequestReservation();
        showToast("Không tìm thấy vùng hiển thị báo cáo để tạo lại.", "fa-solid fa-triangle-exclamation");
        return;
    }

    // [VẤN ĐỀ 2] STATE RESET: Xóa sạch nội dung cũ, chèn spinner chờ live
    currentSession.reportId = reportId;
    currentSession.streamBuffer = "";
    currentSession.fullMarkdownText = "";
    currentSession.historySnapshotRendered = false;
    currentSession.taskStatus = "";
    currentSession.waitingLabel = "Đang sử dụng Exa Agent và tạo lại báo cáo kiểm duyệt...";
    currentSession.isGenerating = true;
    currentSession.status = "PROCESSING";
    botBubble.innerHTML = renderSessionWaitingState(currentSession);

    // [VẤN ĐỀ 2] Cập nhật cachedHistoryData status = PROCESSING
    const histItem = cachedHistoryData.find(h => h.id === reportId);
    if (histItem) {
        histItem.status = "PROCESSING";
        histItem.report_summary = "⏳ Đang tạo lại báo cáo kiểm duyệt...";
        histItem.full_report = "";  // Xóa nội dung cũ
        histItem.ai_analysis = "";
    }

    // [VẤN ĐỀ 2] Xóa buffer cũ trong session_store
    currentSession.abortController = new AbortController();
    const requestGeneration = currentSession.requestGeneration;

    // [VẤN ĐỀ 2] Áp dụng Global Lock cho regenerate
    const requestLockToken = applyGlobalAILock(currentSession.id);
    releaseGlobalAIRequestReservation();
    renderChatSessionsTabs();
    notifyReportDetailChanged(reportId);

    const cleanPrompt = deduplicateUrlsInText(payload?.prompt || "");
    const cleanUrls = [];
    const seen = new Set();
    (payload?.urls || []).forEach(u => {
        const canon = cleanCanonicalUrl(u);
        if (canon && !seen.has(canon)) {
            seen.add(canon);
            cleanUrls.push(u.trim());
        }
    });

    const formData = new FormData();
    formData.append('report_id', reportId);
    formData.append('prompt', cleanPrompt);
    formData.append('urls', JSON.stringify(cleanUrls));
    formData.append('url_titles', JSON.stringify(getUrlTitlesForUrls(cleanUrls, payload?.url_titles || [])));
    formData.append('reused_media', JSON.stringify(payload?.reused_media || []));
    formData.append('pasted_images', JSON.stringify(payload?.pasted_images || []));
    const referenceContext = copyReferenceContext(
        payload?.referenceContext || {
            text: payload?.context_text,
            urls: payload?.context_urls,
            files: payload?.context_files,
            reused_media: payload?.reused_context_media
        }
    );
    formData.append('use_uploaded_context', String(referenceContextHasContent(referenceContext)));
    formData.append('context_text', referenceContext.text);
    formData.append('context_urls', JSON.stringify(referenceContext.urls));
    formData.append('reused_context_media', JSON.stringify(referenceContext.reused_media));
    if (payload?.files && payload.files.length > 0) {
        payload.files.forEach(f => formData.append('files', f));
    }
    referenceContext.files.forEach(file => formData.append('context_files', file));

    let fullMarkdownText = "";
    let regenError = false;
    let regenStopped = false;
    const stopStatusPolling = startTaskStatusPolling(
        reportId,
        currentSession,
        requestGeneration
    );
    const regenRenderer = createStreamRenderScheduler(() => {
        if (activeSessionId === currentSession.id) {
            const chatScrollContainer = document.getElementById('chatBox');
            const shouldFollowOutput = chatScrollContainer && isChatNearBottom(chatScrollContainer);
            botBubble.innerHTML = formatSearchSources(
                currentSession.streamBuffer,
                getCachedReportSources(reportId)
            ) + '<span class="typing-cursor"></span>';
            if (shouldFollowOutput) chatScrollContainer.scrollTop = chatScrollContainer.scrollHeight;
        }
    });

    try {
        const res = await fetch(`${window.location.origin}/api/chat`, {
            method: 'POST',
            headers: { 'ngrok-skip-browser-warning': 'true' },
            body: formData,
            signal: currentSession.abortController.signal
        });

        if (!res.ok) {
            regenError = true;
            const errData = await res.json().catch(() => ({}));
            let errBanner = "";
            if (errData.code === "API_KEYS_REQUIRED" || (errData.message && errData.message.includes("Cài đặt trước khi sử dụng"))) {
                errBanner = errData.message || errData.detail || API_KEYS_REQUIRED_MSG;
                showToast(errBanner, "fa-solid fa-key");
                openSettings();
                switchTab('tab-general', document.getElementById('tabBtnGeneral'));
            } else {
                errBanner = friendlyApiErrorMessage(errData, res.status);
            }
            botBubble.innerHTML = `
                <div style="border:1.5px solid #ef4444; background:rgba(239,68,68,0.08); border-radius:12px; padding:16px 18px; margin:8px 0; display:flex; flex-direction:column; gap:12px;">
                    <div style="display:flex; align-items:flex-start; gap:10px;">
                        <i class="fa-solid fa-circle-exclamation" style="color:#ef4444; font-size:1.3rem; flex-shrink:0; margin-top:2px;"></i>
                        <div style="flex:1;">
                            <div style="font-weight:800; color:#ef4444; margin-bottom:4px; font-size:0.95rem;">⚠️ ĐÃ XẢY RA SỰ CỐ</div>
                            <div style="font-size:0.88rem; color:var(--text-primary); line-height:1.55;">${escapeHtml(errBanner)}</div>
                        </div>
                    </div>
                </div>
            `;
            return;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            const decodedChunk = decoder.decode(value, { stream: true });
            if (!currentSession.historySnapshotRendered) {
                fullMarkdownText += decodedChunk;
                currentSession.streamBuffer = fullMarkdownText;
                currentSession.fullMarkdownText = fullMarkdownText;
            }
            if (!currentSession.historySnapshotRendered) {
                regenRenderer.schedule();
            }
        }
        const finalChunk = decoder.decode();
        if (!currentSession.historySnapshotRendered) {
            fullMarkdownText += finalChunk;
            currentSession.streamBuffer = fullMarkdownText;
            currentSession.fullMarkdownText = fullMarkdownText;
            upsertStreamHistoryItem(
                reportId,
                "COMPLETED",
                fullMarkdownText,
                currentSession
            );
        }
        showToast("✅ Đã tạo lại báo cáo thành công!", "fa-solid fa-circle-check");
    } catch(e) {
        if (currentSession.historySnapshotRendered) {
            regenError = false;
            regenStopped = false;
        } else if (e.name === 'AbortError') {
            regenStopped = true;
            botBubble.innerHTML = formatSearchSources(
                fullMarkdownText || "*(Chưa có nội dung nào được tạo)*",
                getCachedReportSources(reportId)
            ) + `
                <div style="border:1.5px solid #94a3b8; background:rgba(148,163,184,0.08); border-radius:12px; padding:14px 18px; margin:12px 0; display:flex; align-items:center; gap:10px;">
                    <i class="fa-solid fa-hand" style="color:#cbd5e1; font-size:1.2rem;"></i>
                    <div style="font-size:0.88rem; color:var(--text-primary);">
                        <strong style="color:#cbd5e1;">🛑 ĐÃ DỪNG TẠO</strong> — Bạn đã dừng tạo lại báo cáo.
                    </div>
                </div>
            `;
        } else {
            regenError = true;
            const errMsg = (e.message && e.message.includes("429"))
                ? "⚠️ Hệ thống đang quá tải lượt truy cập API. Vui lòng thử lại sau ít phút!"
                : "⚠️ Đã xảy ra lỗi trong quá trình kết nối AI. Vui lòng thử lại sau.";
            botBubble.innerHTML = `
                <div style="border:1.5px solid #ef4444; background:rgba(239,68,68,0.08); border-radius:12px; padding:16px 18px; margin:8px 0; display:flex; flex-direction:column; gap:12px;">
                    <div style="display:flex; align-items:flex-start; gap:10px;">
                        <i class="fa-solid fa-circle-exclamation" style="color:#ef4444; font-size:1.3rem; flex-shrink:0; margin-top:2px;"></i>
                        <div style="flex:1;">
                            <div style="font-weight:800; color:#ef4444; margin-bottom:4px; font-size:0.95rem;">⚠️ ĐÃ XẢY RA SỰ CỐ</div>
                            <div style="font-size:0.88rem; color:var(--text-primary); line-height:1.55;">${escapeHtml(errMsg)}</div>
                        </div>
                    </div>
                </div>
            `;
        }
    } finally {
        regenRenderer.cancel();
        stopStatusPolling();
        currentSession.isGenerating = false;
        if (!currentSession.historySnapshotRendered) {
            currentSession.status = regenStopped ? "STOPPED" : (regenError ? "ERROR" : "COMPLETED");
        }
        if (currentSession.lockToken === requestLockToken) {
            currentSession.lockToken = null;
        }
        releaseGlobalAILock(requestLockToken);
        notifyReportDetailChanged(reportId);
        const historySync = new Promise(resolve => setTimeout(resolve, 300))
            .then(() => fetchHistoryData(true))
            .then(() => refreshSessionReportFromHistory(
                currentSession.id,
                reportId,
                requestGeneration
            ));
        void historySync.catch(error => {
            console.debug("[HISTORY SYNC] Background refresh failed:", error);
        });

        if (!regenError && !regenStopped) {
                const finalReportText = currentSession.fullMarkdownText || fullMarkdownText;
                const feedbackBarHtml = renderFeedbackBarHTML(reportId, 0, 0, [], finalReportText, false, false);
                botBubble.innerHTML = formatSearchSources(
                    finalReportText,
                    getCachedReportSources(reportId)
                ) + feedbackBarHtml;

                if (window.renderMathInElement) {
                    renderMathInElement(botBubble, {
                        delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
                        throwOnError: false
                    });
                }
            }

        persistSessionBubble(currentSession, `bot-bubble-${reportId}`, botBubble);
        renderChatSessionsTabs();
    }
}

/* ==============================================================================
   24. WORKSPACE + REPORT DETAIL + FEEDBACK
   ============================================================================== */
function registerTaskPayloadFromHistoryItem(item) {
    if (!item || !item.id) return;
    const rawText = item.query || item.query_input || "";
    let cleanPrompt = cleanHistoryQueryText(rawText);
    const urlRegex = /(https?:\/\/[^\s]+)/g;
    const matchedUrls = rawText.match(urlRegex) || [];

    const seen = new Set();
    const detectedUrls = [];
    matchedUrls.forEach(u => {
        const c = cleanCanonicalUrl(u);
        if (c && !seen.has(c)) {
            seen.add(c);
            detectedUrls.push(u.trim());
        }
    });

    (item.urls || []).forEach(u => {
        const c = cleanCanonicalUrl(u);
        if (c && !seen.has(c)) {
            seen.add(c);
            detectedUrls.push(u.trim());
        }
    });

    const promptWithoutUrls = cleanPrompt
        .replace(urlRegex, " ")
        .replace(/\s+/g, " ")
        .trim();
    const allMedia = Array.isArray(item.media) ? [...item.media] : (item.media ? [item.media] : []);
    const contextTextItem = allMedia.find(media => media.type === 'context_text');
    const contextUrlsItem = allMedia.find(media => media.type === 'context_urls');
    const legacyContextMode = allMedia.some(media => media.use_uploaded_context);
    const contextMedia = allMedia.filter(media =>
        media.role === 'context' ||
        media.type === 'context_text' ||
        media.type === 'context_urls' ||
        (legacyContextMode && media.use_uploaded_context)
    );
    const contextUrls = [
        ...(contextUrlsItem?.context_urls || []),
        ...((String(contextTextItem?.context_text || '').match(urlRegex)) || [])
    ];
    const contextFileMedia = contextMedia.filter(media =>
        media.type !== 'context_text' && media.type !== 'context_urls'
    );
    const promptMedia = allMedia.filter(media =>
        !contextMedia.includes(media)
    );
    const mediaList = legacyContextMode && !contextMedia.some(media => media.role === 'context')
        ? []
        : promptMedia;
    let finalPrompt = promptWithoutUrls;
    if (mediaList.length > 0 && (
        promptWithoutUrls === mediaList[0].filename ||
        /\.(?:png|jpe?g|gif|webp|bmp|mp[34]|wav|pdf|docx?)$/i.test(promptWithoutUrls)
    )) {
        finalPrompt = "";
    }

    activeTaskPayloads[item.id] = {
        id: item.id,
        prompt: deduplicateUrlsInText(finalPrompt),
        urls: detectedUrls,
        url_titles: item.url_titles || [],
        files: [],
        reused_media: mediaList,
        context_text: String(contextTextItem?.context_text || ''),
        context_urls: [...new Set(contextUrls)],
        context_files: [],
        reused_context_media: contextFileMedia,
        referenceContext: {
            text: String(contextTextItem?.context_text || ''),
            urls: [...new Set(contextUrls)],
            files: [],
            reused_media: contextFileMedia
        },
        ocr_text: "",
        user_display: deduplicateUrlsInText(cleanPrompt)
    };
}

async function loadHistoryItemToChatDirect(item, targetSessionOverride = null) {
    if (!item) {
        showToast("Dữ liệu bài kiểm duyệt bị khuyết thiếu!", "fa-solid fa-triangle-exclamation");
        return false;
    }

    const existingReportSession = targetSessionOverride
        ? null
        : chatSessions.find(session => session.reportId === item.id);
    if (existingReportSession) {
        showDemo();
        if (activeSessionId !== existingReportSession.id) {
            switchChatSession(existingReportSession.id);
        }

        if (existingReportSession.isGenerating) {
            const userMessage = document.getElementById(`user-msg-${item.id}`);
            const botBubble = document.getElementById(`bot-bubble-${item.id}`);
            if (userMessage && botBubble && botBubble.innerHTML.trim()) {
                showToast(
                    "Bài kiểm duyệt này đang được xử lý; đã chuyển đến phiên đang chạy.",
                    "fa-solid fa-window-restore"
                );
                return true;
            }

            const historySession = createNewChatSession(
                true,
                `Lịch sử: ${generateSessionTitle(cleanHistoryQueryText(item.query || item.query_input) || "Bài kiểm duyệt")}`
            );
            return loadHistoryItemToChatDirect(item, historySession);
        }

        return loadHistoryItemToChatDirect(item, existingReportSession);
    }

    let historySession = targetSessionOverride;
    let createdHistorySession = false;
    if (!historySession && (isGlobalAILocked || isGlobalAIRequestPending)) {
        const historyTitle = generateSessionTitle(
            cleanHistoryQueryText(item.query || item.query_input) || "Bài kiểm duyệt lịch sử"
        );
        historySession = createNewChatSession(true, `Lịch sử: ${historyTitle}`);
        createdHistorySession = true;
    }
    if (!historySession && activeSessionId) {
        historySession = session_store[activeSessionId] || null;
    }
    if (!historySession) {
        historySession = createNewChatSession(true, "Lịch sử kiểm duyệt");
        createdHistorySession = true;
    }
    if (activeSessionId !== historySession.id) {
        switchChatSession(historySession.id);
    }

    const workspaceSession = historySession;
    workspaceSession.title = getUniqueSessionTitle(
        item.session_title || generateSessionTitle(
            item.raw_prompt || item.query || item.query_input || "",
            item.urls,
            item.media,
            item.url_titles
        ),
        workspaceSession.id
    );
    renderChatSessionsTabs();
    const workspaceHolder = workspaceSession ? `session:${workspaceSession.id}` : "workspace:default";
    const previousReportId = workspaceSession?.reportId || activeWorkspaceReportId;
    const alreadyOwnedByWorkspace = reportDetailOwnerships
        .get(item.id)?.holders.has(workspaceHolder) || false;
    const acquiredOwnership = await acquireReportDetailOwnership(item.id, workspaceHolder);
    if (!acquiredOwnership) {
        if (createdHistorySession) closeChatSession(historySession.id);
        return false;
    }

    try {
        const messagesBox = document.getElementById('messagesContainer');
        showDemo();

        activeWorkspaceReportId = item.id;
        messagesBox.innerHTML = '';
        messagesBox.setAttribute('data-loaded-id', String(item.id));
        registerTaskPayloadFromHistoryItem(item);

        const allMediaList = Array.isArray(item.media) ? item.media : (item.media ? [item.media] : []);
        const payload = activeTaskPayloads[item.id] || {};
        const mediaList = payload.reused_media || [];
        workspaceSession.referenceContext = copyReferenceContext(
            payload.referenceContext || {}
        );
        renderActiveContextCard();
        let mediaHtml = `<div class="user-preview-container" id="user-media-${item.id}" style="display:flex; flex-direction:column; gap:8px; margin-bottom:8px;"></div>`;

        if (mediaList.length > 0) {
            let imgItems = [];
            let videoItems = [];
            let audioItems = [];
            let docItems = [];

            mediaList.forEach(m => {
                if (!m.file_url) return;
                const fullUrl = m.file_url.startsWith('http') ? m.file_url : `${window.location.origin}${m.file_url}`;
                if (m.type === 'image') {
                    imgItems.push(`
                        <div class="user-media-item-wrapper">
                            <img src="${fullUrl}" class="user-media-item" onclick="openMediaLightbox('${fullUrl}', 'image')" alt="${escapeHtml(m.filename || 'Ảnh')}" />
                        </div>`);
                } else if (m.type === 'video') {
                    videoItems.push(`<video src="${fullUrl}" controls playsinline class="user-video-item"></video>`);
                } else if (m.type === 'audio') {
                    let audioBlock = `<div class="user-audio-card">
                        <div class="user-audio-label">
                            <i class="fa-solid fa-microphone-lines" style="color:var(--audio-badge-color);"></i> ${escapeHtml(m.filename || 'Audio')}
                        </div>
                        <audio controls src="${fullUrl}" style="width:100%; height:32px; margin-bottom:6px;"></audio>`;
                    if (m.extracted_text) {
                        audioBlock += `<div class="user-audio-transcript">
                            <strong>Văn bản liên quan:</strong> ${escapeHtml(m.extracted_text.substring(0, 300))}${m.extracted_text.length > 300 ? '...' : ''}
                        </div>`;
                    }
                    audioBlock += `</div>`;
                    audioItems.push(audioBlock);
                } else {
                    docItems.push(`
                    <div class="user-file-card">
                        <span style="font-size:0.82rem; font-weight:600;"><i class="fa-solid fa-file-lines" style="color:var(--accent-cyan); margin-right:6px;"></i>${escapeHtml(m.filename || 'Tài liệu')}</span>
                        <a class="user-file-download" href="${fullUrl}" download target="_blank">Tải về</a>
                    </div>`);
                }
            });

            mediaHtml = `<div class="user-preview-container" id="user-media-${item.id}" style="display:flex; flex-direction:column; gap:8px; margin-bottom:8px;">`;
            if (imgItems.length > 0) mediaHtml += `<div class="user-media-grid">${imgItems.join('')}</div>`;
            if (videoItems.length > 0) mediaHtml += videoItems.join('');
            if (audioItems.length > 0) mediaHtml += `<div style="display:flex; flex-direction:column; gap:6px;">${audioItems.join('')}</div>`;
            if (docItems.length > 0) mediaHtml += `<div style="display:flex; flex-direction:column; gap:6px;">${docItems.join('')}</div>`;
            mediaHtml += '</div>';
        }

        const rawContent = cleanHistoryQueryText(item.raw_prompt || item.query || item.query_input);
        const userMsg = document.createElement('div');
        userMsg.className = 'message user-msg';
        userMsg.id = `user-msg-${item.id}`;

        const contextTextItem = allMediaList.find(media => media.type === 'context_text');
        const contextFiles = payload.referenceContext?.reused_media || [];
        const contextText = String(contextTextItem?.context_text || '');
        const contextBlock = contextText || contextFiles.length || payload.referenceContext?.urls?.length
            ? `<div class="user-context-block"><div class="user-context-heading"><i class="fa-solid fa-book-open" aria-hidden="true"></i> Ngữ cảnh đối chiếu đã nạp</div>${contextText ? `<div class="user-context-text">${escapeHtml(contextText)}</div>` : ''}${contextFiles.length || payload.referenceContext?.urls?.length ? `<div class="user-context-files">${contextFiles.map(media => `<span class="user-context-file">${escapeHtml(media.filename || 'Tệp ngữ cảnh')}</span>`).concat((payload.referenceContext?.urls || []).map(url => `<span class="user-context-file"><i class="fa-solid fa-link" aria-hidden="true"></i> ${escapeHtml(url)}</span>`)).join('')}</div>` : ''}</div>`
            : '';
        const userContentHtml = `
        <div class="user-bubble-wrapper" id="user-bubble-wrapper-${item.id}">
            ${contextBlock}
            ${mediaHtml}
            <div class="user-msg-text" id="user-text-${item.id}">
                ${renderUserPromptWithPills(rawContent, item.urls, item.sources_verified, item.url_titles)}
            </div>
            <div class="user-msg-footer" id="user-footer-${item.id}">
                <button type="button" class="user-edit-btn" onclick="startEditUserPrompt('${item.id}')" title="Chỉnh sửa câu hỏi này">
                    <i class="fa-solid fa-pen"></i> <span>Sửa</span>
                </button>
            </div>
            <div class="user-edit-form" id="user-edit-form-${item.id}" style="display:none;">
                <div class="user-edit-attachments" id="user-edit-attachments-${item.id}"></div>
                <textarea class="user-edit-textarea" id="user-edit-input-${item.id}" placeholder="Chỉnh sửa câu hỏi..." oninput="autoResizeTextarea(this)"></textarea>
                <div class="user-edit-actions">
                    <button type="button" class="user-edit-btn-cancel" onclick="cancelEditUserPrompt('${item.id}')">Hủy</button>
                    <button type="button" class="user-edit-btn-submit" onclick="submitEditUserPrompt('${item.id}')">
                        <i class="fa-solid fa-paper-plane"></i> <span>Lưu & Gửi</span>
                    </button>
                </div>
            </div>
        </div>`;

        userMsg.innerHTML = `<div class="bubble">${userContentHtml}</div>`;
        messagesBox.appendChild(userMsg);

        const botMsg = document.createElement('div');
        botMsg.className = 'message bot-msg';
        botMsg.id = `bot-msg-${item.id}`;
        const botBubble = document.createElement('div');
        botBubble.className = 'bubble markdown-body';
        botBubble.id = `bot-bubble-${item.id}`;

        if (item.status === 'PROCESSING') {
            // [VẤN ĐỀ 2] Nếu đang PROCESSING (kể cả regenerate), hiển thị spinner live
            botBubble.innerHTML = `
                <div style="display:flex; align-items:center; gap:10px; color:var(--accent-cyan); font-weight:700; padding:8px 4px;">
                    <i class="fa-solid fa-spinner fa-spin" style="font-size:1.1rem;"></i>
                    <span>Đang đối soát và suy luận dữ liệu...</span>
                </div>
            `;
        } else if (item.status === 'STOPPED') {
            // [VẤN ĐỀ 4] Hiển thị trạng thái STOPPED
            let fullContent = item.full_report || item.ai_analysis || '';
            const partialHtml = fullContent
                ? formatSearchSources(fullContent, item.sources_verified)
                : "";
            const feedbackBarHtml = renderFeedbackBarHTML(item.id, 0, 0, [], fullContent, false, false);
            botBubble.innerHTML = partialHtml + `
                <div style="border:1.5px solid #94a3b8; background:rgba(148,163,184,0.08); border-radius:12px; padding:14px 18px; margin:12px 0; display:flex; align-items:center; gap:10px;">
                    <i class="fa-solid fa-hand" style="color:#cbd5e1; font-size:1.2rem;"></i>
                    <div style="font-size:0.88rem; color:var(--text-primary);">
                        <strong style="color:#cbd5e1;">🛑 ĐÃ DỪNG TẠO</strong> — Phiên kiểm duyệt này đã bị dừng theo yêu cầu người dùng.
                    </div>
                </div>
            ` + feedbackBarHtml;
        } else if (item.status === 'ERROR') {
            botBubble.innerHTML = `
                <div style="border:1.5px solid #ef4444; background:rgba(239,68,68,0.08); border-radius:12px; padding:16px 18px; margin:8px 0;">
                    <div style="display:flex; align-items:flex-start; gap:10px;">
                        <i class="fa-solid fa-circle-exclamation" style="color:#ef4444; font-size:1.3rem; flex-shrink:0; margin-top:2px;"></i>
                        <div style="flex:1;">
                            <div style="font-weight:800; color:#ef4444; margin-bottom:4px; font-size:0.95rem;">⚠️ ĐÃ XẢY RA SỰ CỐ</div>
                            <div style="font-size:0.88rem; color:var(--text-primary); line-height:1.55;">${escapeHtml(item.report_summary || "Đã xảy ra lỗi trong quá trình xử lý.")}</div>
                        </div>
                    </div>
                </div>
            `;
        } else {
            // COMPLETED
            let fullContent = item.full_report || item.ai_analysis || item.report_summary || '';

            fullContent = appendVerifiedSourcesMarkdown(fullContent, item.sources_verified);

            const formattedReportHtml = formatSearchSources(fullContent, item.sources_verified);
            const feedbackBarHtml = renderFeedbackBarHTML(item.id, item.agree_count || 0, item.disagree_count || 0, item.comments || [], fullContent, false, false);
            botBubble.innerHTML = formattedReportHtml + feedbackBarHtml;
        }

        botMsg.appendChild(botBubble);
        messagesBox.appendChild(botMsg);

        if (window.renderMathInElement) {
            renderMathInElement(botBubble, {
                delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
                throwOnError: false
            });
        }

        const chatScrollContainer = document.getElementById('chatBox');
        chatScrollContainer.scrollTop = chatScrollContainer.scrollHeight;
        if (workspaceSession) {
            workspaceSession.reportId = item.id;
            workspaceSession.status = item.status || "COMPLETED";
            workspaceSession.streamBuffer = item.full_report || item.ai_analysis || item.report_summary || "";
            workspaceSession.fullMarkdownText = workspaceSession.streamBuffer;
            workspaceSession.messagesHtml = messagesBox.innerHTML;
            workspaceSession.title = getUniqueSessionTitle(
                `Lịch sử: ${generateSessionTitle(cleanHistoryQueryText(item.query || item.query_input) || "Bài kiểm duyệt")}`,
                workspaceSession.id
            );
            renderChatSessionsTabs();
        }
        const renderedUserMessage = document.getElementById(`user-msg-${item.id}`);
        const renderedBotBubble = document.getElementById(`bot-bubble-${item.id}`);
        if (!renderedUserMessage || !renderedBotBubble ||
            !messagesBox.contains(renderedUserMessage) ||
            !messagesBox.contains(renderedBotBubble) ||
            !renderedBotBubble.innerHTML.trim()) {
            throw new Error(`History report ${item.id} did not render into the active workspace.`);
        }
        if (previousReportId && previousReportId !== item.id) {
            releaseReportDetailOwnership(previousReportId, workspaceHolder);
        }
        showToast("Đã mở bài kiểm duyệt vào Bàn làm việc chính!", "fa-solid fa-circle-check");
        return true;
    } catch (err) {
        if (!alreadyOwnedByWorkspace) {
            releaseReportDetailOwnership(item.id, workspaceHolder);
        }
        console.error("[LOAD HISTORY ITEM ERROR]", err);
        showToast("Lỗi hiển thị bài kiểm duyệt lên Bàn làm việc!", "fa-solid fa-circle-exclamation");
        if (createdHistorySession) closeChatSession(historySession.id);
        return false;
    }
}

function openReportDetailFromHistoryDirect(reportId) {
    const item = cachedHistoryData.find(h => h.id === reportId);
    if (!item) return;
    closeHistoryModal();
    isForumModalDetail = false;
    openReportDetailModalWithItem(item);
}

function openReportDetailFromForumDirect(postId) {
    const item = cachedForumData.find(f => f.id === postId || f.origin_report_id === postId);
    if (!item) return;
    closeForumModal();
    isForumModalDetail = true;
    activeForumPostId = postId;
    openReportDetailModalWithItem(item);
}

function getReportDetailSyncSnapshot(item) {
    return {
        status: item.status,
        report_summary: item.report_summary,
        full_report: item.full_report,
        ai_analysis: item.ai_analysis,
        timestamp: item.timestamp,
        updated_at: item.updated_at,
        sources_verified: JSON.stringify(item.sources_verified || []),
        agree_count: item.agree_count,
        disagree_count: item.disagree_count,
        comments: JSON.stringify(item.comments || [])
    };
}

function reportDetailSnapshotsEqual(left, right) {
    return !!left && !!right &&
        left.status === right.status &&
        left.report_summary === right.report_summary &&
        left.full_report === right.full_report &&
        left.ai_analysis === right.ai_analysis &&
        left.timestamp === right.timestamp &&
        left.updated_at === right.updated_at &&
        left.sources_verified === right.sources_verified &&
        left.agree_count === right.agree_count &&
        left.disagree_count === right.disagree_count &&
        left.comments === right.comments;
}

function renderMediaItemsHTML(mediaItems) {
    const items = Array.isArray(mediaItems) ? mediaItems : (mediaItems ? [mediaItems] : []);
    return items.map(media => {
        const url = String(media?.file_url || '');
        if (!url.startsWith('/uploads/')) return '';
        const safeUrl = escapeHtml(url);
        const filename = escapeHtml(media.filename || 'Tệp đính kèm');
        if (media.type === 'image') {
            return `<img src="${safeUrl}" alt="${filename}" class="comment-media-image" onclick="openMediaLightbox('${safeUrl}','image')">`;
        }
        if (media.type === 'video') {
            return `<video class="comment-media-video" controls preload="metadata" src="${safeUrl}"></video>`;
        }
        if (media.type === 'audio') {
            return `<audio controls class="comment-media-audio" src="${safeUrl}"></audio>`;
        }
        return `<a class="comment-media-file" href="${safeUrl}" target="_blank" rel="noopener noreferrer"><i class="fa-solid fa-file-arrow-down"></i> ${filename}</a>`;
    }).join('');
}

function renderCommentTextHTML(text) {
    const source = String(text || '');
    const pattern = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<]+)/g;
    let html = '';
    let cursor = 0;
    for (const match of source.matchAll(pattern)) {
        html += escapeHtml(source.slice(cursor, match.index)).replace(/\n/g, '<br>');
        const url = match[2] || match[3];
        const cleanUrl = url.replace(/[.,!?;:]+$/, '');
        const trailing = url.slice(cleanUrl.length);
        try {
            const parsed = new URL(cleanUrl);
            if (!['http:', 'https:'].includes(parsed.protocol)) {
                html += escapeHtml(match[0]);
                cursor = match.index + match[0].length;
                continue;
            }
        } catch (error) {
            html += escapeHtml(match[0]);
            cursor = match.index + match[0].length;
            continue;
        }
        const linkText = match[1] || cleanUrl;
        html += `<a href="${escapeHtml(cleanUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(linkText)}</a>${escapeHtml(trailing)}`;
        cursor = match.index + match[0].length;
    }
    return html + escapeHtml(source.slice(cursor)).replace(/\n/g, '<br>');
}

function notifyReportDetailChanged(reportId) {
    if (!reportSyncChannel || !reportId) return;
    reportSyncChannel.postMessage({ type: "updated", reportId });
}

async function requestReportDetailFocus(reportId) {
    const requestId = `${reportDetailTabId}:${Date.now()}:${Math.random().toString(36).slice(2)}`;
    let focusAcknowledged = false;
    if (reportSyncChannel) {
        const acknowledged = new Promise(resolve => {
            const timer = setTimeout(() => {
                reportDetailFocusRequests.delete(requestId);
                resolve(false);
            }, 1500);
            reportDetailFocusRequests.set(requestId, focused => {
                clearTimeout(timer);
                reportDetailFocusRequests.delete(requestId);
                resolve(focused);
            });
        });
        reportSyncChannel.postMessage({
            type: "focus-request",
            reportId,
            requestId,
            requesterTabId: reportDetailTabId
        });
        focusAcknowledged = await acknowledged;
    } else {
        try {
            const acknowledged = new Promise(resolve => {
                const timer = setTimeout(() => {
                    reportDetailFocusRequests.delete(requestId);
                    resolve(false);
                }, 1500);
                reportDetailFocusRequests.set(requestId, focused => {
                    clearTimeout(timer);
                    reportDetailFocusRequests.delete(requestId);
                    resolve(focused);
                });
            });
            localStorage.setItem("factai-report-detail-focus-request", JSON.stringify({
                reportId,
                requestId,
                requestedAt: Date.now(),
                requester: reportDetailTabId
            }));
            focusAcknowledged = await acknowledged;
        } catch (error) {
            console.warn("[REPORT DETAIL LOCK] Could not request focus from the owning window:", error);
        }
    }
    if (focusAcknowledged) {
        if (window.opener) window.close();
        showToast(
            "Bài kiểm duyệt đang được hiển thị tại cửa sổ ban đầu.",
            "fa-solid fa-window-restore"
        );
        return true;
    }
    showToast(
        "Không nhận được xác nhận từ cửa sổ ban đầu. Bài kiểm duyệt trùng đã bị chặn mở.",
        "fa-solid fa-window-restore"
    );
    return false;
}

function clearReportDetailLease(reportId) {
    const leaseKey = `factai-report-detail-owner:${reportId}`;
    try {
        const lease = JSON.parse(localStorage.getItem(leaseKey) || "null");
        if (lease?.tabId === reportDetailTabId) localStorage.removeItem(leaseKey);
    } catch (error) {
        console.warn("[REPORT DETAIL LOCK] Could not release local report lease:", error);
    }
}

function releaseReportDetailOwnership(reportId = ownedReportDetailId, holder = "modal") {
    if (!reportId) return;
    const ownership = reportDetailOwnerships.get(reportId);
    if (!ownership) return;
    if (holder === null) ownership.holders.clear();
    else ownership.holders.delete(holder);
    if (ownership.holders.size > 0) return;
    reportDetailOwnerships.delete(reportId);
    if (ownership.leaseTimer !== null) clearInterval(ownership.leaseTimer);
    if (ownership.releaseLock) ownership.releaseLock();
    else clearReportDetailLease(reportId);
    if (ownedReportDetailId === reportId) ownedReportDetailId = null;
}

window.addEventListener("storage", event => {
    if (event.key?.startsWith("factai-report-detail-focus-ack:") && event.newValue) {
        try {
            const acknowledgement = JSON.parse(event.newValue);
            reportDetailFocusRequests.get(acknowledgement.requestId)?.(true);
            localStorage.removeItem(event.key);
        } catch (error) {
            console.warn("[REPORT DETAIL LOCK] Could not read focus acknowledgement:", error);
        }
        return;
    }
    if (event.key !== "factai-report-detail-focus-request" || !event.newValue) return;
    try {
        const request = JSON.parse(event.newValue);
        if (reportDetailOwnerships.has(request.reportId)) {
            window.focus();
            localStorage.setItem(`factai-report-detail-focus-ack:${request.requester}`, JSON.stringify({
                requestId: request.requestId,
                reportId: request.reportId,
                focusedAt: Date.now()
            }));
        }
    } catch (error) {
        console.warn("[REPORT DETAIL LOCK] Could not read focus request:", error);
    }
});

window.addEventListener("pagehide", () => {
    for (const reportId of reportDetailOwnerships.keys()) {
        releaseReportDetailOwnership(reportId, null);
    }
});

async function acquireReportDetailOwnership(reportId, holder = "modal") {
    const existingOwnership = reportDetailOwnerships.get(reportId);
    if (existingOwnership) {
        existingOwnership.holders.add(holder);
        ownedReportDetailId = reportId;
        return true;
    }

    if (navigator.locks?.request) {
        let resolveAcquired;
        let releaseLock;
        const acquired = new Promise(resolve => { resolveAcquired = resolve; });
        const lockHeld = new Promise(resolve => { releaseLock = resolve; });
        navigator.locks.request(
            `factai-report-detail:${reportId}`,
            { mode: "exclusive", ifAvailable: true },
            async lock => {
                if (!lock) {
                    resolveAcquired(false);
                    return;
                }
                ownedReportDetailId = reportId;
                reportDetailOwnerships.set(reportId, {
                    releaseLock,
                    leaseTimer: null,
                    holders: new Set([holder])
                });
                resolveAcquired(true);
                await lockHeld;
            }
        ).catch(error => {
            console.warn("[REPORT DETAIL LOCK] Could not acquire browser lock:", error);
            resolveAcquired(false);
        });

        const acquiredLock = await acquired;
        if (!acquiredLock) requestReportDetailFocus(reportId);
        return acquiredLock;
    }

    const leaseKey = `factai-report-detail-owner:${reportId}`;
    const leaseDurationMs = 120000;
    let existingLease;
    try {
        existingLease = JSON.parse(localStorage.getItem(leaseKey) || "null");
    } catch (error) {
        console.warn("[REPORT DETAIL LOCK] Could not read local report lease:", error);
        showToast("Không thể xác nhận cửa sổ đang sở hữu bài kiểm duyệt.", "fa-solid fa-triangle-exclamation");
        return false;
    }
    if (existingLease?.tabId && existingLease.tabId !== reportDetailTabId &&
        existingLease.expiresAt > Date.now()) {
        requestReportDetailFocus(reportId);
        return false;
    }

    const writeLease = () => {
        localStorage.setItem(leaseKey, JSON.stringify({
            tabId: reportDetailTabId,
            expiresAt: Date.now() + leaseDurationMs
        }));
    };
    try {
        writeLease();
        await new Promise(resolve => setTimeout(resolve, 100));
        const confirmedLease = JSON.parse(localStorage.getItem(leaseKey) || "null");
        if (confirmedLease?.tabId !== reportDetailTabId) {
            requestReportDetailFocus(reportId);
            return false;
        }
        ownedReportDetailId = reportId;
        const leaseTimer = setInterval(() => {
            if (!reportDetailOwnerships.has(reportId)) return;
            try {
                writeLease();
            } catch (error) {
                console.warn("[REPORT DETAIL LOCK] Could not renew local report lease:", error);
            }
        }, 10000);
        reportDetailOwnerships.set(reportId, {
            releaseLock: null,
            leaseTimer,
            holders: new Set([holder])
        });
        return true;
    } catch (error) {
        console.warn("[REPORT DETAIL LOCK] Could not claim local report lease:", error);
        showToast("Không thể xác nhận quyền mở duy nhất cho bài kiểm duyệt.", "fa-solid fa-triangle-exclamation");
        return false;
    }
}

function stopReportDetailSync() {
    reportDetailSyncGeneration += 1;
    if (reportDetailSyncTimer !== null) clearTimeout(reportDetailSyncTimer);
    reportDetailSyncTimer = null;
    if (reportDetailSyncController) reportDetailSyncController.abort();
    reportDetailSyncController = null;
    reportDetailSyncInFlight = false;
}

function startReportDetailSync(item) {
    stopReportDetailSync();
    reportDetailSyncSnapshot = getReportDetailSyncSnapshot(item);
    if (isForumModalDetail || !item?.id) return;
    syncOpenReportDetail(reportDetailSyncGeneration);
}

async function syncOpenReportDetail(generation = reportDetailSyncGeneration) {
    const item = currentlyModalReportItem;
    const modal = document.getElementById('reportDetailModal');
    if (generation !== reportDetailSyncGeneration || reportDetailSyncInFlight ||
        isForumModalDetail || !item?.id || !modal || modal.style.display === 'none') return;

    const reportId = item.id;
    const controller = new AbortController();
    reportDetailSyncController = controller;
    reportDetailSyncInFlight = true;
    try {
        const response = await fetch(
            `${window.location.origin}/api/history/${encodeURIComponent(reportId)}`,
            {
                headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
                cache: 'no-store',
                credentials: 'include',
                signal: controller.signal
            }
        );
        if (!response.ok) {
            throw new Error(`History detail sync failed: HTTP ${response.status}`);
        }
        const latest = await response.json();
        if (generation !== reportDetailSyncGeneration ||
            currentlyModalReportItem?.id !== reportId || isForumModalDetail) return;

        const snapshot = getReportDetailSyncSnapshot(latest);
        if (!reportDetailSnapshotsEqual(snapshot, reportDetailSyncSnapshot)) {
            reportDetailSyncSnapshot = snapshot;
            const cachedItem = cachedHistoryData.find(entry => entry.id === reportId);
            if (cachedItem) Object.assign(cachedItem, latest);
            currentlyModalReportItem = cachedItem || latest;
            openReportDetailModalWithItem(currentlyModalReportItem, true);
        }
    } catch (error) {
        if (error.name !== 'AbortError') {
            console.warn("[REPORT DETAIL SYNC] Could not refresh report:", error);
        }
    } finally {
        if (reportDetailSyncController === controller) {
            reportDetailSyncController = null;
            reportDetailSyncInFlight = false;
        }
        if (generation === reportDetailSyncGeneration &&
            currentlyModalReportItem?.id === reportId &&
            !isForumModalDetail &&
            document.getElementById('reportDetailModal')?.style.display !== 'none') {
            reportDetailSyncTimer = setTimeout(() => syncOpenReportDetail(generation), 1800);
        }
    }
}

async function openReportDetailModalWithItem(item, preserveSync = false) {
    const previousModalReportId = currentlyModalReportItem?.id;
    if (!preserveSync) {
        const acquiredOwnership = await acquireReportDetailOwnership(item.id);
        if (!acquiredOwnership) return false;
        if (previousModalReportId && previousModalReportId !== item.id) {
            releaseReportDetailOwnership(previousModalReportId, "modal");
        }
    }
    if (!preserveSync) stopReportDetailSync();
    currentlyModalReportItem = item;
    registerTaskPayloadFromHistoryItem(item);

    const titleEl = document.getElementById('reportDetailModalTitle');
    const bodyEl = document.getElementById('reportDetailModalBody');

    const rawContent = cleanHistoryQueryText(item.query || item.query_input);
    const cleanQuery = rawContent ? rawContent.trim().replace(/^\s+/, '') : '';
    titleEl.textContent = cleanQuery.substring(0, 42) + (cleanQuery.length > 42 ? '...' : '');

    let fullContent = item.full_report || item.ai_analysis || item.report_summary || '';

    fullContent = appendVerifiedSourcesMarkdown(fullContent, item.sources_verified);

    const formattedReportHtml = formatSearchSources(fullContent, item.sources_verified);

    const feedbackBarHtml = renderFeedbackBarHTML(
        item.id,
        item.agree_count || 0,
        item.disagree_count || 0,
        item.comments || [],
        fullContent,
        isForumModalDetail,
        true
    );

    bodyEl.innerHTML = `
        <div style="margin-bottom:12px; padding-bottom:10px; border-bottom:1px solid var(--border);">
            <div style="font-size:0.78rem; color:var(--text-secondary); margin-bottom:4px; display:flex; justify-content:space-between; align-items:center;">
                <span><i class="fa-regular fa-clock"></i> Thời gian: <strong>${item.timestamp}</strong></span>
                <span>Người kiểm duyệt: <strong>${escapeHtml(item.username || 'Thành viên')}</strong></span>
            </div>
            <div style="font-size:0.92rem; font-weight:700; color:var(--text-primary); text-indent:0 !important; text-align:left;">
                <i class="fa-solid fa-quote-left" style="color:var(--accent-cyan); margin-right:6px;"></i>${escapeHtml(cleanQuery)}
            </div>
        </div>
        ${formattedReportHtml}
        ${renderMediaItemsHTML(item.media)}
        ${feedbackBarHtml}
    `;

    if (window.renderMathInElement) {
        renderMathInElement(bodyEl, {
            delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
            throwOnError: false
        });
    }

    document.getElementById('reportDetailModal').style.display = 'flex';
    if (!preserveSync) startReportDetailSync(item);
    return true;
}

function closeReportDetailModal() {
    stopReportDetailSync();
    document.getElementById('reportDetailModal').style.display = 'none';
    if (currentlyModalReportItem?.id) {
        releaseReportDetailOwnership(currentlyModalReportItem.id, "modal");
    }
    currentlyModalReportItem = null;
}

async function loadCurrentReportToWorkspaceFromModal() {
    if (!currentlyModalReportItem) {
        showToast("Dữ liệu bài kiểm duyệt không khả dụng!", "fa-solid fa-triangle-exclamation");
        return;
    }
    const itemToLoad = currentlyModalReportItem;
    const loaded = await loadHistoryItemToChatDirect(itemToLoad);
    if (loaded) closeReportDetailModal();
}

/* ==============================================================================
   25. FEEDBACK BAR + COMMENTS + FOLLOWUP
   ============================================================================== */
function renderFeedbackBarHTML(reportId, agreeCount = 0, disagreeCount = 0, commentsList = [], reportContext = "", isForumMode = false, isModal = false) {
    const safeReportId = escapeHtml(reportId);
    const prefix = isModal ? 'modal-' : '';
    const commentsCount = commentsList ? commentsList.length : 0;
    const isGroupB = isGroupBContent(reportContext);
    const isGatekeeper = isGatekeeperContent(reportContext);

    const histItem = cachedHistoryData.find(h => h.id === reportId);
    const isShared = histItem ? (histItem.is_public === true) : false;
    const forumItem = cachedForumData.find(item => item.id === reportId || item.origin_report_id === reportId);
    const viewerVote = forumItem?.viewer_vote || currentlyModalReportItem?.viewer_vote || null;

    let forumVoteButtons = '';
    let regenerateButton = '';

    if (isForumMode) {
        forumVoteButtons = `
            <button type="button" class="action-icon-btn ${viewerVote === 'agree' ? 'active-agree' : ''}" id="${prefix}btn-agree-${safeReportId}" onclick="voteReport('${safeReportId}', 'agree', this, event)" data-tooltip="Đồng ý (${agreeCount})" aria-label="Đồng ý">
                <i class="fa-${viewerVote === 'agree' ? 'solid' : 'regular'} fa-thumbs-up"></i>
                <span class="action-icon-badge" id="count-agree-${safeReportId}">${agreeCount}</span>
            </button>
            <button type="button" class="action-icon-btn ${viewerVote === 'disagree' ? 'active-disagree' : ''}" id="${prefix}btn-disagree-${safeReportId}" onclick="voteReport('${safeReportId}', 'disagree', this, event)" data-tooltip="Không đồng ý (${disagreeCount})" aria-label="Không đồng ý">
                <i class="fa-${viewerVote === 'disagree' ? 'solid' : 'regular'} fa-thumbs-down"></i>
                <span class="action-icon-badge" id="count-disagree-${safeReportId}">${disagreeCount}</span>
            </button>
            <button type="button" class="action-icon-btn" id="${prefix}btn-cmt-toggle-${safeReportId}" onclick="toggleCommentsDrawer('${safeReportId}', ${isModal})" data-tooltip="Ý kiến thảo luận (${commentsCount})" aria-label="Ý kiến thảo luận">
                <i class="fa-regular fa-comment-dots"></i>
                <span class="action-icon-badge" id="count-cmt-${safeReportId}">${commentsCount}</span>
            </button>
            <button type="button" class="action-icon-btn btn-report" id="${prefix}btn-report-${safeReportId}" onclick="openReportModal('${safeReportId}', event)" data-tooltip="Báo cáo vi phạm" aria-label="Báo cáo vi phạm">
                <i class="fa-solid fa-flag"></i>
            </button>
        `;
    } else {
        regenerateButton = `
            <button type="button" class="action-icon-btn btn-regenerate" onclick="handleRegenerate('${safeReportId}')" data-tooltip="Tạo lại báo cáo kiểm duyệt này" aria-label="Tạo lại">
                <i class="fa-solid fa-arrows-rotate motion-spin-hover"></i>
            </button>
        `;
    }

    let shareHtml = '';
    if (isGroupB || isGatekeeper) {
        shareHtml = `
            <button type="button" class="action-icon-btn locked-btn" disabled data-tooltip="Khóa chia sẻ do nội dung riêng tư" aria-label="Khóa chia sẻ">
                <i class="fa-solid fa-lock" style="color:var(--text-secondary)"></i>
            </button>
        `;
    } else {
        let forumShareOption = '';
        if (!isForumMode) {
            forumShareOption = `
                <button type="button" class="share-popover-item" data-share-toggle-id="${safeReportId}" data-share-report-id="${safeReportId}" onclick="toggleShareToForum('${safeReportId}', event)">
                    <i class="${isShared ? 'fa-solid fa-ban' : 'fa-solid fa-globe'}" style="color:${isShared ? '#ef4444' : '#10b981'}"></i>
                    <span>${isShared ? 'Gỡ khỏi Diễn đàn' : 'Đăng lên Diễn đàn'}</span>
                </button>
            `;
        }

        shareHtml = `
        <div class="share-popover-container" onclick="event.stopPropagation()">
            <button type="button" class="action-icon-btn" onclick="toggleSharePopover('${prefix}detail-${safeReportId}', event)" data-tooltip="Chia sẻ bài kiểm duyệt" aria-label="Chia sẻ">
                <i class="fa-solid fa-share-nodes" style="color:var(--accent-cyan)"></i>
            </button>
            <div class="share-popover-menu" id="share-popover-${prefix}detail-${safeReportId}">
                <button type="button" class="share-popover-item" onclick="copyReportShareLink('${safeReportId}', event)">
                    <i class="fa-regular fa-copy" style="color:var(--accent-cyan)"></i>
                    <span>Sao chép liên kết</span>
                </button>
                ${forumShareOption}
            </div>
        </div>
        `;
    }

    return `
    <div class="feedback-action-bar" id="${prefix}feedback-bar-${safeReportId}">
        ${forumVoteButtons}
        ${regenerateButton}
        ${shareHtml}

        <button type="button" class="action-icon-btn btn-ai-assistant" onclick="toggleFollowupDrawer('${safeReportId}', ${isModal})" data-tooltip="Hỏi đáp sâu cùng Trợ lý AI" aria-label="Hỏi đáp Trợ lý AI">
            <i class="fa-solid fa-wand-magic-sparkles motion-pulse"></i>
        </button>
    </div>

    <div class="comments-drawer" id="${prefix}comments-drawer-${safeReportId}">
        <div style="font-size:0.82rem; font-weight:800; color:var(--text-primary); margin-bottom:8px; display:flex; justify-content:space-between; align-items:center;">
            <span><i class="fa-solid fa-comments" style="color:var(--accent-cyan);"></i> Thảo Luận Cộng Đồng</span>
            <span style="font-size:0.72rem; color:var(--text-secondary);">Mọi thành viên đều có thể đóng góp ý kiến</span>
        </div>
        <div class="comments-list" id="${prefix}comments-list-${safeReportId}">
            ${renderCommentsItemsHTML(commentsList, safeReportId)}
        </div>
        <div class="comment-input-row">
            <input type="text" class="comment-input" id="${prefix}comment-input-${safeReportId}" placeholder="Nhập ý kiến đóng góp của bạn..." onkeydown="if(event.key==='Enter') handleOpinionSubmit('${safeReportId}', event)">
            <label class="comment-attach-btn" title="Đính kèm ảnh, video hoặc tệp">
                <i class="fa-solid fa-paperclip"></i>
                <input class="comment-media-input" type="file" multiple accept="image/*,video/*,audio/*,.pdf,.doc,.docx,.xlsx,.xls,.txt,.csv" aria-label="Đính kèm ảnh, video hoặc tệp">
            </label>
            <button type="button" class="comment-send-btn" onclick="handleOpinionSubmit('${safeReportId}', event)">
                <i class="fa-solid fa-paper-plane"></i> <span>Gửi</span>
            </button>
        </div>
    </div>

    <div class="followup-drawer" id="${prefix}followup-drawer-${safeReportId}">
        <div class="followup-header">
            <span><i class="fa-solid fa-robot" style="color:var(--accent-indigo);"></i> Trợ Lý AI Giải Đáp Báo Cáo</span>
            <button type="button" onclick="toggleFollowupDrawer('${safeReportId}', ${isModal})" style="background:none; border:none; color:var(--text-secondary); cursor:pointer; font-size:1rem; width:36px; height:36px; display:flex; align-items:center; justify-content:center;" aria-label="Đóng trợ lý"><i class="fa-solid fa-xmark"></i></button>
        </div>

        <div class="quick-chips-box">
            <button type="button" class="quick-chip" onclick="askFollowupQuestion('${safeReportId}', 'Tại sao hệ thống lại đưa ra thang điểm và kết luận này?', ${isModal})">
                <i class="fa-solid fa-circle-question"></i> <span>Cơ sở chấm điểm?</span>
            </button>
            <button type="button" class="quick-chip" onclick="askFollowupQuestion('${safeReportId}', 'Nguồn tra cứu web có thực sự uy tín và xác thực không?', ${isModal})">
                <i class="fa-solid fa-earth-americas"></i> <span>Độ tin cậy nguồn tin?</span>
            </button>
            <button type="button" class="quick-chip" onclick="askFollowupQuestion('${safeReportId}', 'Hãy phân tích chi tiết hơn các điểm mâu thuẫn logic hoặc dấu vết kỹ thuật.', ${isModal})">
                <i class="fa-solid fa-microscope"></i> <span>Soi kỹ mâu thuẫn?</span>
            </button>
        </div>

        <div class="followup-chat-box" id="${prefix}followup-chat-box-${safeReportId}">
            <div class="followup-msg-ai">
                Xin chào! Tôi có thể giúp bạn làm rõ các phát hiện kỹ thuật, giải thích logic mâu thuẫn hoặc phân tích cơ sở tra cứu của báo cáo này.
            </div>
        </div>

        <div class="comment-input-row" style="margin-top:8px;">
            <input type="text" class="comment-input" id="${prefix}followup-input-${safeReportId}" placeholder="Hỏi thêm về báo cáo này..." onkeydown="if(event.key==='Enter') askFollowupCustom('${safeReportId}', ${isModal})">
            <button type="button" class="comment-send-btn" id="${prefix}followup-send-btn-${safeReportId}" onclick="askFollowupCustom('${safeReportId}', ${isModal})">
                <i class="fa-solid fa-arrow-up"></i> <span>Hỏi</span>
            </button>
            <button type="button" class="stop-btn" id="${prefix}followup-stop-btn-${safeReportId}" style="display:none; padding:6px 14px; min-height:36px; border-radius:6px;" onclick="stopFollowupGeneration('${safeReportId}', ${isModal})">
                <i class="fa-solid fa-square"></i> <span>Dừng</span>
            </button>
        </div>
    </div>
    `;
}

function renderCommentsItemsHTML(commentsList, postId = '') {
    if (!commentsList || commentsList.length === 0) {
        return `<div style="text-align:center; color:var(--text-secondary); padding:10px; font-size:0.78rem;" id="no-cmt-placeholder">Chưa có bình luận nào trên Diễn đàn. Hãy là người đầu tiên nêu ý kiến!</div>`;
    }
    return commentsList.map(c => {
        const authorName = c.username || "Thành viên";
        const isMyComment = currentUser && (
            String(c.user_id || '') === String(currentUser.id || '') || currentUser.is_admin
        );
        let actionBtnHtml = '';
        if (isMyComment) {
            actionBtnHtml = `
                <button type="button" class="comment-action-btn comment-delete-btn" onclick="deleteForumCommentAction('${c.id}', '${postId}', event)" title="Xóa bình luận này">
                    <i class="fa-solid fa-trash-can"></i> <span>Xóa</span>
                </button>
            `;
        } else {
            actionBtnHtml = `
                <button type="button" class="comment-action-btn comment-report-btn" onclick="openCommentReportModal('${c.id}', event)" title="Báo cáo bình luận này vi phạm">
                    <i class="fa-solid fa-flag"></i> <span>Báo cáo</span>
                </button>
            `;
        }

        return `
        <div class="comment-item" id="comment-item-${c.id}">
            <div class="comment-header">
                <span class="comment-author-badge"><i class="fa-solid fa-circle-user"></i> ${escapeHtml(authorName)}</span>
                <div class="comment-actions">
                    <span style="font-size:0.7rem; color:var(--text-secondary); margin-right:4px;">${escapeHtml(c.timestamp || '')}</span>
                    ${actionBtnHtml}
                </div>
            </div>
            <div class="comment-content-text">${renderCommentTextHTML(c.text || '')}</div>
            ${renderMediaItemsHTML(c.media)}
        </div>
    `;}).join('');
}

async function voteReport(reportId, voteType, btnEl, event) {
    if (event) event.stopPropagation();
    const operationId = String(reportId);
    if (activeForumVoteOperations.has(operationId)) return;
    activeForumVoteOperations.add(operationId);
    const forumPost = cachedForumData.find(item =>
        String(item.id) === String(reportId) || String(item.origin_report_id) === String(reportId)
    );
    const countInDom = id => Number(
        document.querySelector(`[id="${id}-${CSS.escape(reportId)}"]`)?.textContent
    ) || 0;
    const previousState = {
        agree: Number(forumPost?.agree_count ?? countInDom('count-agree')) || 0,
        disagree: Number(forumPost?.disagree_count ?? countInDom('count-disagree')) || 0,
        vote: forumPost?.viewer_vote || null
    };
    const applyVoteState = (agreeCount, disagreeCount, selectedVote) => {
        document.querySelectorAll(`[id="count-agree-${CSS.escape(reportId)}"]`).forEach(
            el => { el.textContent = agreeCount; }
        );
        document.querySelectorAll(`[id="count-disagree-${CSS.escape(reportId)}"]`).forEach(
            el => { el.textContent = disagreeCount; }
        );
        if (forumPost) {
            forumPost.agree_count = agreeCount;
            forumPost.disagree_count = disagreeCount;
            forumPost.viewer_vote = selectedVote;
            try {
                localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
            } catch (error) {
                console.warn('[FORUM CACHE] Could not persist vote update:', error);
            }
        }
        document.querySelectorAll(
            `[id="btn-agree-${CSS.escape(reportId)}"],[id="btn-disagree-${CSS.escape(reportId)}"],` +
            `[id="modal-btn-agree-${CSS.escape(reportId)}"],[id="modal-btn-disagree-${CSS.escape(reportId)}"]`
        ).forEach(button => {
            button.classList.remove('active-agree', 'active-disagree');
            const icon = button.querySelector('i');
            if (icon) {
                icon.classList.remove('fa-solid');
                icon.classList.add('fa-regular');
            }
        });
        const selected = selectedVote && (
            document.getElementById(`btn-${selectedVote}-${reportId}`) ||
            document.getElementById(`modal-btn-${selectedVote}-${reportId}`)
        );
        if (selected) {
            selected.classList.add(selectedVote === 'agree' ? 'active-agree' : 'active-disagree');
            const icon = selected.querySelector('i');
            if (icon) {
                icon.classList.remove('fa-regular');
                icon.classList.add('fa-solid');
            }
        }
    };
    const nextVote = previousState.vote === voteType ? null : voteType;
    const nextAgree = previousState.agree
        + (previousState.vote === 'agree' ? -1 : 0)
        + (nextVote === 'agree' ? 1 : 0);
    const nextDisagree = previousState.disagree
        + (previousState.vote === 'disagree' ? -1 : 0)
        + (nextVote === 'disagree' ? 1 : 0);
    applyVoteState(nextAgree, nextDisagree, nextVote);
    if (btnEl) btnEl.disabled = true;
    try {
        const response = await fetch(`${window.location.origin}/api/forum/${encodeURIComponent(reportId)}/vote`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include',
            body: JSON.stringify({ vote_type: voteType })
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.detail || 'Không thể ghi nhận lựa chọn.');
        applyVoteState(data.agree_count, data.disagree_count, data.selected_vote);
        showToast(data.action === 'removed' ? 'Đã gỡ lựa chọn của bạn.' : 'Đã ghi nhận lựa chọn của bạn.');
    } catch (error) {
        applyVoteState(previousState.agree, previousState.disagree, previousState.vote);
        showToast(error.message || 'Không thể ghi nhận lựa chọn.', 'fa-solid fa-triangle-exclamation');
    } finally {
        activeForumVoteOperations.delete(operationId);
        if (btnEl?.isConnected) btnEl.disabled = false;
    }
}

function toggleCommentsDrawer(reportId, isModal = false) {
    const prefix = isModal ? 'modal-' : '';
    const drawer = document.getElementById(`${prefix}comments-drawer-${reportId}`);
    if (!drawer) return;
    drawer.style.display = drawer.style.display === 'block' ? 'none' : 'block';
    if (drawer.style.display === 'block') {
        const input = document.getElementById(`${prefix}comment-input-${reportId}`);
        if (input && window.innerWidth > 768) input.focus();
    }
}

function toggleFollowupDrawer(reportId, isModal = false) {
    const prefix = isModal ? 'modal-' : '';
    const drawer = document.getElementById(`${prefix}followup-drawer-${reportId}`);
    if (!drawer) return;
    drawer.style.display = drawer.style.display === 'block' ? 'none' : 'block';
    if (drawer.style.display === 'block') {
        const input = document.getElementById(`${prefix}followup-input-${reportId}`);
        if (input && window.innerWidth > 768) input.focus();
    }
}

function stopFollowupGeneration(reportId, isModal = false) {
    if (followupAbortController) {
        followupAbortController.abort();
        followupAbortController = null;
    }
    isFollowupGenerating = false;
    updateFollowupUI(reportId, false, isModal);
    showToast("Đã dừng phản hồi Trợ lý AI!", "fa-solid fa-hand");
}

function updateFollowupUI(reportId, generating, isModal = false) {
    const prefix = isModal ? 'modal-' : '';
    const sendBtn = document.getElementById(`${prefix}followup-send-btn-${reportId}`);
    const stopBtn = document.getElementById(`${prefix}followup-stop-btn-${reportId}`);
    if (sendBtn) sendBtn.style.display = generating ? 'none' : 'inline-flex';
    if (stopBtn) stopBtn.style.display = generating ? 'inline-flex' : 'none';
}

function askFollowupCustom(reportId, isModal = false) {
    const prefix = isModal ? 'modal-' : '';
    const input = document.getElementById(`${prefix}followup-input-${reportId}`);
    if (!input) return;
    const q = input.value.trim();
    if (!q) return;
    input.value = '';
    askFollowupQuestion(reportId, q, isModal);
}

async function askFollowupQuestion(reportId, questionText, isModal = false, targetAiMsgEl = null) {
    if (isFollowupGenerating) return;
    if (isGlobalAILocked || isGlobalAIRequestPending) {
        showToast("Hệ thống đang xử lý một yêu cầu AI khác. Vui lòng chờ hoàn tất.", "fa-solid fa-hourglass-half");
        return;
    }

    const prefix = isModal ? 'modal-' : '';
    const chatBox = document.getElementById(`${prefix}followup-chat-box-${reportId}`);
    if (!chatBox) return;
    if (!reserveGlobalAIRequest()) {
        showToast("Hệ thống đang xử lý một yêu cầu AI khác. Vui lòng chờ hoàn tất.", "fa-solid fa-hourglass-half");
        return;
    }

    let aiMsg = targetAiMsgEl;
    if (!aiMsg) {
        const userMsg = document.createElement('div');
        userMsg.className = 'followup-msg-user';
        userMsg.textContent = questionText;
        chatBox.appendChild(userMsg);

        aiMsg = document.createElement('div');
        aiMsg.className = 'followup-msg-ai markdown-body';
        chatBox.appendChild(aiMsg);
    }

    aiMsg.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> <span>Trợ lý AI đang suy luận...</span>`;
    chatBox.scrollTop = chatBox.scrollHeight;

    let reportContext = "";
    const sameReport = item => item && (
        String(item.id) === String(reportId) ||
        String(item.origin_report_id || "") === String(reportId)
    );
    const currentItem = [
        sameReport(currentlyModalReportItem) ? currentlyModalReportItem : null,
        cachedHistoryData.find(sameReport),
        cachedForumData.find(sameReport)
    ].find(Boolean);
    if (currentItem) reportContext = currentItem.full_report || currentItem.ai_analysis || "";
    const savedQueries = Array.isArray(currentItem?.google_search_queries)
        ? currentItem.google_search_queries
        : [];
    const previousRunId = [...savedQueries].reverse()
        .find(item => item && item.exa_run_id)?.exa_run_id || "";

    lastFollowupMap[reportId] = { questionText, reportContext };
    const verifiedSources = Array.isArray(currentItem?.sources_verified)
        ? currentItem.sources_verified
        : [];
    isFollowupGenerating = true;
    updateFollowupUI(reportId, true, isModal);
    followupAbortController = new AbortController();
    const requestLockToken = applyGlobalAILock(null);
    releaseGlobalAIRequestReservation();

    let fullText = "";
    const renderScheduler = createStreamRenderScheduler(() => {
        aiMsg.innerHTML = formatSearchSources(fullText);
        chatBox.scrollTop = chatBox.scrollHeight;
    }, 85);
    try {
        const res = await fetch(`${window.location.origin}/api/followup`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
            body: JSON.stringify({
                report_id: reportId,
                question: questionText,
                report_context: reportContext,
                original_query: currentItem?.query_input || currentItem?.query ||
                    currentItem?.raw_prompt || currentItem?.content || "",
                original_sources: Array.isArray(currentItem?.sources_verified)
                    ? currentItem.sources_verified
                    : [],
                previous_run_id: previousRunId
            }),
            signal: followupAbortController.signal
        });

        if (!res.ok) {
            const errData = await res.json().catch(() => ({}));
            if (errData.code === "API_KEYS_REQUIRED" || (errData.message && errData.message.includes("Cài đặt trước khi sử dụng"))) {
                const keyMessage = errData.message || errData.detail || API_KEYS_REQUIRED_MSG;
                showToast(keyMessage, "fa-solid fa-key");
                openSettings();
                switchTab('tab-general', document.getElementById('tabBtnGeneral'));
                aiMsg.textContent = keyMessage;
                return;
            }
            aiMsg.textContent = errData.message || errData.detail || "Không thể kết nối tới Trợ lý AI. Vui lòng thử lại sau.";
            return;
        }

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            fullText += decoder.decode(value, { stream: true });
            renderScheduler.schedule();
        }
        fullText += decoder.decode();
        renderScheduler.flush();
        aiMsg.innerHTML = formatSearchSources(fullText);
    } catch (err) {
        if (err.name === 'AbortError') {
            renderScheduler.cancel();
            aiMsg.innerHTML = formatSearchSources(
                fullText || "*(Đã dừng tạo phản hồi)*"
            );
        } else {
            renderScheduler.cancel();
            aiMsg.textContent = "⚠️ Đã xảy ra lỗi trong quá trình kết nối AI. Vui lòng thử lại sau.";
        }
    } finally {
        renderScheduler.cancel();
        isFollowupGenerating = false;
        followupAbortController = null;
        releaseGlobalAILock(requestLockToken);
        updateFollowupUI(reportId, false, isModal);

        if (window.renderMathInElement) {
            renderMathInElement(aiMsg, {
                delimiters: [{left: '$$', right: '$$', display: true}, {left: '$', right: '$', display: false}],
                throwOnError: false
            });
        }
    }
}

/* ==============================================================================
   26. FORUM MANAGEMENT
   ============================================================================== */
function matchRecordMultiField(item, tokens, filterTag) {
    if (!item) return false;
    if (filterTag && filterTag !== "ALL") {
        try {
            const meta = extractClientVerdictAndScore(item);
            if (meta.verdict !== filterTag) return false;
        } catch (ex) {
            return false;
        }
    }
    if (!tokens || tokens.length === 0) return true;
    const fields = [
        item.query || '',
        item.query_input || '',
        item.raw_prompt || '',
        item.content || '',
        ...(Array.isArray(item.urls) ? item.urls : [])
    ];
    const combined = removeVietnameseTones(fields.join(' '));
    const words = new Set(combined.match(/[\p{L}\p{N}_]+/gu) || []);
    return tokens.every(tok => tok.length <= 2 ? words.has(tok) : combined.includes(tok));
}

async function submitDirectForumPost() {
    if (!currentUser) {
        openAuthModal();
        return;
    }

    const contentEl = document.getElementById('directForumPostContent');
    const submitBtn = document.getElementById('directForumSubmitBtn');
    if (!contentEl) return;

    const contentText = deduplicateUrlsInText(contentEl.value.trim());
    const totalMediaCount = directForumFiles.length + getPastedImagesForState('forum').length + directForumUrls.length;

    if (!contentText && totalMediaCount === 0) {
        showToast("Vui lòng nhập nội dung bài viết hoặc dán ảnh / đính kèm tệp tin!", "fa-solid fa-circle-exclamation");
        return;
    }

    await handleAsyncButton(submitBtn, "Đang đăng bài...", async () => {
        try {
            const formData = new FormData();
            formData.append('content', contentText || "Chia sẻ hình ảnh/tài liệu");
            formData.append('urls', JSON.stringify(directForumUrls));

            const base64List = getPastedImagesForState('forum').map(img => img.base64);
            formData.append('pasted_images', JSON.stringify(base64List));

            directForumFiles.forEach(f => formData.append('files', f));

            const res = await fetch(`${window.location.origin}/api/forum/create`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' },
                body: formData
            });
            const data = await res.json();

            if (!res.ok) {
                alert(data.detail || data.message || "Không thể đăng bài lên diễn đàn.");
                return;
            }

            showToast("Đã đăng bài lên Diễn đàn cộng đồng thành công!", "fa-solid fa-circle-check");

            if (data.post) {
                cachedForumData.unshift(data.post);
                localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
            } else {
                await fetchForumData(true);
            }

            contentEl.value = '';
            directForumFiles = [];
            directForumUrls = [];
            window.__pastedImages = window.__pastedImages.filter(image => image.stateKey !== 'forum');
            renderDirectForumPreviews();
            performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
        } catch (err) {
            showToast("Lỗi kết nối khi gửi bài lên diễn đàn!", "fa-solid fa-triangle-exclamation");
        }
    });
}

async function fetchForumData(forceRefresh = false) {
    if (activeGuidedTour) return cachedForumData;
    const requestSequence = ++forumFetchSequence;
    if (!forceRefresh) {
        try {
            const cached = localStorage.getItem('factai_forum_cache');
            if (cached) {
                const parsedCache = JSON.parse(cached);
                cachedForumData = Array.isArray(parsedCache) ? filterDeletedForumPosts(parsedCache) : [];
                performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
            }
        } catch (error) {
            cachedForumData = [];
            console.warn('[FORUM CACHE] Could not read the cached posts:', error);
        }
    }

    try {
        const res = await fetch(`${window.location.origin}/api/forum`, {
            headers: { 'ngrok-skip-browser-warning': 'true' },
            cache: 'no-store'
        });
        if (!res.ok) {
            const errorData = await res.json().catch(() => ({}));
            throw new Error(errorData.detail || errorData.message || `Không thể tải diễn đàn (HTTP ${res.status}).`);
        }
        const data = await res.json();
        if (!Array.isArray(data)) throw new Error("Dữ liệu diễn đàn nhận được không đúng định dạng.");
        if (requestSequence !== forumFetchSequence) return cachedForumData;
        cachedForumData = filterDeletedForumPosts(data);
        performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
        persistForumCache();
        return cachedForumData;
    } catch (error) {
        console.error('[FORUM] Could not refresh forum posts:', error);
        if (document.getElementById('forumModal')?.style.display === 'flex') {
            showToast(error.message || "Không thể tải dữ liệu diễn đàn mới nhất.", "fa-solid fa-triangle-exclamation");
        }
    }
    return cachedForumData;
}

function openForumModal() {
    const input = document.getElementById('forumSearchInput');
    if (input) input.value = '';
    forumVisibleCount = PAGE_STEP;
    currentForumFilter = "ALL";
    const filterBar = document.getElementById('forumFilterBar');
    if (filterBar) {
        filterBar.querySelectorAll('.filter-badge-btn, .pill-filter-item').forEach(btn => {
            btn.classList.toggle('active', btn.getAttribute('data-verdict') === 'ALL');
        });
    }
    document.getElementById('forumModal').style.display = 'flex';
    fetchForumData(true);
    if (forumRefreshTimer !== null) clearInterval(forumRefreshTimer);
    forumRefreshTimer = setInterval(() => {
        if (!activeGuidedTour && document.getElementById('forumModal')?.style.display === 'flex') {
            fetchForumData(true);
        }
    }, 15000);
}

function closeForumModal() {
    document.getElementById('forumModal').style.display = 'none';
    if (forumRefreshTimer !== null) clearInterval(forumRefreshTimer);
    forumRefreshTimer = null;
}

function setForumFilter(verdictTag, btnEl) {
    currentForumFilter = verdictTag;
    const filterBar = document.getElementById('forumFilterBar');
    if (filterBar) {
        filterBar.querySelectorAll('.filter-badge-btn, .pill-filter-item').forEach(btn => btn.classList.remove('active'));
    }
    if (btnEl) {
        btnEl.classList.add('active');
    } else if (filterBar) {
        const targetBtn = filterBar.querySelector(`[data-verdict="${verdictTag}"]`);
        if (targetBtn) targetBtn.classList.add('active');
    }

    const inputEl = document.getElementById('forumSearchInput');
    const kw = inputEl ? inputEl.value.trim() : "";
    performClientSearchForum(kw);
}

function performClientSearchForum(rawKw) {
    const safeData = Array.isArray(cachedForumData) ? cachedForumData : [];
    const cleanKw = removeVietnameseTones(rawKw);
    const tokens = cleanKw.split(/\s+/).filter(Boolean);

    const filtered = safeData.filter(item => {
        try {
            return matchRecordMultiField(item, tokens, currentForumFilter);
        } catch (ex) {
            console.warn("[FORUM FILTER ERROR]", ex);
            return false;
        }
    });
    renderForumList(filtered, rawKw);
}

const debouncedSearchForum = debounce((inputEl) => {
    performClientSearchForum(inputEl.value.trim());
}, 300);

function loadMoreForumPosts() {
    forumVisibleCount += PAGE_STEP;
    const input = document.getElementById('forumSearchInput');
    const kw = input ? input.value.trim() : "";
    performClientSearchForum(kw);
}

function renderForumList(forumPosts, searchKeyword = "") {
    const container = document.getElementById('forumListContainer');
    if (!container) return;

    try {
        if (!forumPosts || forumPosts.length === 0) {
            if (searchKeyword || currentForumFilter !== "ALL") {
                container.innerHTML = `
                    <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                        <i class="fa-solid fa-magnifying-glass" style="font-size:2rem; margin-bottom:10px; display:block; opacity:0.35;"></i>
                        Không tìm thấy bài viết nào khớp với từ khóa "<strong>${escapeHtml(searchKeyword)}</strong>" hoặc bộ lọc "${escapeHtml(currentForumFilter)}".
                    </div>`;
            } else {
                container.innerHTML = `
                    <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                        <i class="fa-solid fa-users" style="font-size:2.2rem; margin-bottom:10px; display:block; opacity:0.35;"></i>
                        Chưa có bài viết nào trên Diễn đàn. Hãy là người đầu tiên chia sẻ thông tin ở khung đăng bài phía dưới!
                    </div>`;
            }
            return;
        }

        const itemsToShow = forumPosts.slice(0, forumVisibleCount);
        const hasMore = forumPosts.length > forumVisibleCount;

        const renderedCards = itemsToShow.map((item, idx) => {
            try {
                if (!item || typeof item !== 'object') return '';

                const authorName = item.username || item.author_name || "Thành viên";
                const sourcesArr = Array.isArray(item.sources_verified) ? item.sources_verified : [];
                const countSources = sourcesArr.length;

                const rawContent = cleanHistoryQueryText(item.query || item.query_input || item.content || "");
                const cleanContent = rawContent ? rawContent.trim().replace(/^\s+/, '') : '';
                const forumContentHtml = renderUserPromptWithPills(
                    cleanContent,
                    item.urls,
                    item.sources_verified,
                    item.url_titles
                );
                const agrees = parseInt(item.agree_count) || 0;
                const disagrees = parseInt(item.disagree_count) || 0;
                const commentsArr = Array.isArray(item.comments) ? item.comments : [];
                const commentsCount = commentsArr.length;

                const meta = extractClientVerdictAndScore(item) || {
                    verdict: "CHƯA THỂ XÁC ĐỊNH",
                    badge: "🟡",
                    cssClass: "verdict-chuaxacdinh",
                    score: null,
                    display_score: "Chưa chấm điểm"
                };

                const safeId = escapeHtml(String(item.id || idx));
                const isAuthor = currentUser && currentUser.id === item.user_id;
                let unshareBtnHtml = '';
                if (isAuthor) {
                    unshareBtnHtml = `
                        <button type="button" class="forum-unshare-btn" onclick="unshareForumPost('${item.id}', event)" title="Gỡ bài viết này khỏi Diễn đàn">
                            <i class="fa-solid fa-ban"></i> <span>Gỡ bài</span>
                        </button>
                    `;
                }
                if (currentUser && (currentUser.is_admin || isAdminMode)) {
                    unshareBtnHtml += `
                        <button type="button" class="forum-unshare-btn" onclick="adminDeleteForumPost('${safeId}', event)" title="Gỡ bài viết với quyền quản trị">
                            <i class="fa-solid fa-trash-can"></i> <span>Gỡ bài (Admin)</span>
                        </button>
                    `;
                }

                let mediaBadge = '';
                const mediaArr = Array.isArray(item.media) ? item.media : (item.media ? [item.media] : []);
                const mediaCount = mediaArr.length;
                const hasAudio = mediaArr.some(m => m && m.type === 'audio');
                const hasVideo = mediaArr.some(m => m && m.type === 'video');
                if (mediaCount > 0) {
                    let extraIcons = '';
                    if (hasVideo) extraIcons += `<i class="fa-solid fa-video" style="margin-left:4px;"></i>`;
                    if (hasAudio) extraIcons += `<i class="fa-solid fa-microphone-lines" style="margin-left:4px;"></i>`;
                    mediaBadge = `<span style="background:rgba(99,102,241,0.14); color:var(--accent-indigo); padding:2px 8px; border-radius:6px; font-weight:700; font-size:0.72rem;"><i class="fa-solid fa-paperclip"></i> ${mediaCount} tệp${extraIcons}</span>`;
                }

                const timestamp = item.timestamp || item.created_at || '--';
                return `
                <div class="history-item-card" data-post-id="${safeId}" id="forum-card-${safeId}">
                    <div class="history-card-header">
                        <div style="display:flex; align-items:center; gap:6px;">
                            <span class="comment-author-badge" style="font-size:0.82rem;"><i class="fa-solid fa-circle-user"></i> ${escapeHtml(authorName)}</span>
                            <span>&#8226; <i class="fa-regular fa-clock"></i> ${escapeHtml(timestamp)}</span>
                        </div>
                        <div class="history-card-badges">
                            ${unshareBtnHtml}
                            <button type="button" class="forum-report-btn" onclick="openReportModal('${safeId}', event)" title="Báo cáo bài viết này có nội dung vi phạm">
                                <i class="fa-solid fa-flag"></i> <span>Báo cáo</span>
                            </button>
                            ${mediaBadge}
                            <span style="background:rgba(6,182,212,0.1); color:var(--accent-cyan); padding:2px 8px; border-radius:6px; font-weight:700; font-size:0.72rem;">
                                <i class="fa-solid fa-link"></i> ${countSources} nguồn
                            </span>
                        </div>
                    </div>

                    <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:2px;">
                        <span class="verdict-badge ${meta.cssClass}">${meta.badge} ${escapeHtml(meta.verdict)}</span>
                        <span class="credibility-score-banner"><i class="fa-solid fa-star" style="color:#fbbf24;"></i> Thang điểm: <strong>${escapeHtml(String(meta.display_score))}</strong></span>
                    </div>

                    <div class="history-query-quote" onclick="openReportDetailFromForumDirect('${safeId}')">${forumContentHtml}</div>

                    <div class="history-card-footer">
                        <div style="display:flex; gap:14px; font-size:0.82rem; font-weight:700;">
                            <span style="color:#10b981; cursor:pointer;" onclick="voteReport('${safeId}', 'agree', this, event)" title="Đồng ý">
                                <i class="fa-solid fa-thumbs-up"></i> <span id="count-agree-${safeId}">${agrees}</span>
                            </span>
                            <span style="color:#ef4444; cursor:pointer;" onclick="voteReport('${safeId}', 'disagree', this, event)" title="Không đồng ý">
                                <i class="fa-solid fa-thumbs-down"></i> <span id="count-disagree-${safeId}">${disagrees}</span>
                            </span>
                            <span style="color:var(--accent-cyan); cursor:pointer;" onclick="toggleForumCardComments('${safeId}', event)" title="Xem ý kiến thảo luận">
                                <i class="fa-solid fa-comment-dots"></i> <span id="count-cmt-${safeId}">${commentsCount}</span>
                            </span>
                        </div>
                        <div style="display:flex; gap:6px;">
                            <button type="button" class="history-view-detail-btn" onclick="toggleForumCardComments('${safeId}', event)" style="background:rgba(99,102,241,0.1); border-color:var(--border-indigo); color:var(--accent-indigo);">
                                <i class="fa-solid fa-comment-dots"></i> <span>Ý kiến</span>
                            </button>
                            <button type="button" class="history-view-detail-btn" onclick="openReportDetailFromForumDirect('${safeId}')">
                                <i class="fa-solid fa-file-lines"></i> <span>Xem báo cáo</span>
                            </button>
                        </div>
                    </div>

                    <div class="comments-drawer forum-inline-drawer" id="forum-card-drawer-${safeId}" onclick="event.stopPropagation()">
                        <div class="comments-list" id="forum-card-comments-${safeId}">
                            ${renderCommentsItemsHTML(commentsArr, safeId)}
                        </div>
                        <div class="comment-input-row">
                            <input type="text" class="comment-input" id="forum-card-input-${safeId}" placeholder="Nêu ý kiến góp ý của bạn về bài viết này..." onkeydown="if(event.key==='Enter') handleOpinionSubmit('${safeId}', event)">
                            <label class="comment-attach-btn" title="Đính kèm ảnh, video hoặc tệp">
                                <i class="fa-solid fa-paperclip"></i>
                                <input class="comment-media-input" type="file" multiple accept="image/*,video/*,audio/*,.pdf,.doc,.docx,.xlsx,.xls,.txt,.csv" aria-label="Đính kèm ảnh, video hoặc tệp">
                            </label>
                            <button type="button" class="comment-send-btn" onclick="handleOpinionSubmit('${safeId}', event)">
                                <i class="fa-solid fa-paper-plane"></i> <span>Gửi</span>
                            </button>
                        </div>
                    </div>
                </div>
            `;
            } catch (itemErr) {
                console.warn("[FORUM RENDER ITEM ERROR]", itemErr);
                return '';
            }
        }).filter(Boolean).join('');

        container.innerHTML = `<div class="history-list">${renderedCards}</div>` + (hasMore ? `
            <button type="button" class="load-more-btn" onclick="loadMoreForumPosts()">
                <i class="fa-solid fa-angles-down"></i> <span>Xem thêm bài viết (${forumPosts.length - forumVisibleCount} bài còn lại)</span>
            </button>
        ` : '');

    } catch (renderErr) {
        console.error("[FORUM RENDER CRITICAL ERROR]", renderErr);
        container.innerHTML = `
            <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                <i class="fa-solid fa-triangle-exclamation" style="font-size:2rem; margin-bottom:10px; display:block; color:#f59e0b; opacity:0.6;"></i>
                <p style="font-size:0.88rem; margin-bottom:8px;">Không thể hiển thị danh sách Diễn đàn do dữ liệu bất thường.</p>
                <button type="button" onclick="fetchForumData(true)" style="padding:6px 16px; background:var(--bg-card); border:1px solid var(--border-highlight); color:var(--accent-cyan); border-radius:8px; cursor:pointer; font-weight:700; font-size:0.82rem;">
                    <i class="fa-solid fa-rotate-right"></i> Tải lại danh sách
                </button>
            </div>
        `;
    }
}

function toggleForumCardComments(postId, event) {
    if (event) event.stopPropagation();
    activeForumPostId = postId;
    const drawer = document.getElementById(`forum-card-drawer-${postId}`);
    if (!drawer) return;
    drawer.style.display = drawer.style.display === 'block' ? 'none' : 'block';
    if (drawer.style.display === 'block') {
        const input = document.getElementById(`forum-card-input-${postId}`);
        if (input && window.innerWidth > 768) input.focus();
    }
}

async function handleOpinionSubmit(postId, event) {
    if (event) event.stopPropagation();
    activeForumPostId = postId;

    let inputEl = null;
    let sendBtnEl = null;
    let drawerEl = null;
    if (event && event.target) {
        drawerEl = event.target.closest('.comments-drawer');
        if (drawerEl) {
            inputEl = drawerEl.querySelector('.comment-input');
            sendBtnEl = drawerEl.querySelector('.comment-send-btn');
        }
    }
    if (!inputEl) {
        inputEl = document.getElementById(`forum-card-input-${postId}`) ||
                  document.getElementById(`modal-comment-input-${postId}`) ||
                  document.getElementById(`comment-input-${postId}`);
    }

    if (!inputEl) return;
    const text = inputEl.value.trim();
    const mediaInput = drawerEl?.querySelector('.comment-media-input');
    const selectedFiles = Array.from(mediaInput?.files || []);
    if (!text && !selectedFiles.length) {
        showToast("Vui lòng nhập nội dung ý kiến đóng góp!", "fa-solid fa-circle-exclamation");
        return;
    }

    await handleAsyncButton(sendBtnEl, "...", async () => {
        const authorName = currentUser ? (currentUser.fullname || currentUser.username) : "Khách";
        const currentUserId = currentUser ? currentUser.id : null;
        const now = new Date();
        const timeStr = now.getFullYear() + '-' +
            String(now.getMonth() + 1).padStart(2, '0') + '-' +
            String(now.getDate()).padStart(2, '0') + ' ' +
            String(now.getHours()).padStart(2, '0') + ':' +
            String(now.getMinutes()).padStart(2, '0') + ':' +
            String(now.getSeconds()).padStart(2, '0');

        const tempCmtId = `cmt_${Date.now()}`;
        const newCmt = {
            id: tempCmtId,
            user_id: currentUserId,
            username: authorName,
            timestamp: timeStr,
            text: text,
            media: []
        };

        const newCmtEl = document.createElement('div');
        newCmtEl.className = 'comment-item';
        newCmtEl.id = `comment-item-${tempCmtId}`;
        newCmtEl.innerHTML = `
            <div class="comment-header">
                <span class="comment-author-badge"><i class="fa-solid fa-circle-user"></i> ${escapeHtml(authorName)}</span>
                <div class="comment-actions">
                    <span style="font-size:0.7rem; color:var(--text-secondary); margin-right:4px;">${timeStr}</span>
                    <button type="button" class="comment-action-btn comment-delete-btn" onclick="deleteForumCommentAction('${tempCmtId}', '${postId}', event)" title="Xóa bình luận này">
                        <i class="fa-solid fa-trash-can"></i> <span>Xóa</span>
                    </button>
                </div>
            </div>
            ${text ? `<div class="comment-content-text">${renderCommentTextHTML(text)}</div>` : ''}
        `;

        const cardListContainer = document.getElementById(`forum-card-comments-${postId}`);
        const modalListContainer = document.getElementById(`modal-comments-list-${postId}`) || document.getElementById(`comments-list-${postId}`);

        [cardListContainer, modalListContainer].forEach(container => {
            if (container) {
                const placeholder = container.querySelector('#no-cmt-placeholder');
                if (placeholder) placeholder.remove();
                container.appendChild(newCmtEl.cloneNode(true));
                container.scrollTop = container.scrollHeight;
            }
        });

        inputEl.value = '';
        if (mediaInput) mediaInput.value = '';

        const countBadges = document.querySelectorAll(`[id="count-cmt-${postId}"]`);
        countBadges.forEach(b => {
            let current = parseInt(b.textContent) || 0;
            b.textContent = current + 1;
        });

        const targetPost = cachedForumData.find(p => p.id === postId);
        if (targetPost) {
            if (!targetPost.comments) targetPost.comments = [];
            targetPost.comments.push(newCmt);
            localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
        }

        const rollbackOptimisticComment = () => {
            document.querySelectorAll(`[id="comment-item-${tempCmtId}"]`).forEach(element => element.remove());
            document.querySelectorAll(`[id="count-cmt-${postId}"]`).forEach(badge => {
                badge.textContent = Math.max(0, (parseInt(badge.textContent) || 0) - 1);
            });
            const post = cachedForumData.find(item => item.id === postId);
            if (post) {
                post.comments = (post.comments || []).filter(comment => comment.id !== tempCmtId);
                localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
            }
        };
        try {
            const formData = new FormData();
            formData.append('text', text);
            selectedFiles.forEach(file => formData.append('files', file));
            const res = await fetch(`${window.location.origin}/api/forum/${encodeURIComponent(postId)}/comment-with-media`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' },
                credentials: 'include',
                body: formData
            });
            if (res.ok) {
                const data = await res.json();
                if (data.comment && data.comment.id) {
                    const createdId = data.comment.id;
                    const renderedItems = document.querySelectorAll(`[id="comment-item-${tempCmtId}"]`);
                    renderedItems.forEach(itemEl => {
                        itemEl.id = `comment-item-${createdId}`;
                        const contentEl = itemEl.querySelector('.comment-content-text');
                        if (contentEl && data.comment.text) contentEl.innerHTML = renderCommentTextHTML(data.comment.text);
                        const mediaHtml = renderMediaItemsHTML(data.comment.media);
                        if (mediaHtml) itemEl.insertAdjacentHTML('beforeend', mediaHtml);
                        const delBtn = itemEl.querySelector('.comment-delete-btn');
                        if (delBtn) {
                            delBtn.setAttribute('onclick', `deleteForumCommentAction('${createdId}', '${postId}', event)`);
                        }
                    });
                    const targetPost = cachedForumData.find(p => p.id === postId);
                    if (targetPost) {
                        targetPost.comments = (targetPost.comments || []).filter(comment => comment.id !== tempCmtId);
                        targetPost.comments.push(data.comment);
                        localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
                    }
                } else {
                    rollbackOptimisticComment();
                    showToast("Bình luận chưa được lưu. Vui lòng thử lại.", "fa-solid fa-triangle-exclamation");
                    return;
                }
                showToast("Ý kiến thảo luận của bạn đã được ghi nhận!", "fa-solid fa-circle-check");
            } else {
                const errorData = await res.json().catch(() => ({}));
                rollbackOptimisticComment();
                showToast(errorData.detail || "Không thể gửi bình luận.", "fa-solid fa-triangle-exclamation");
            }
        } catch (err) {
            rollbackOptimisticComment();
            showToast("Không thể kết nối để gửi bình luận.", "fa-solid fa-triangle-exclamation");
        }
    });
}

async function adminDeleteForumPost(postId, event) {
    if (event) event.stopPropagation();
    if (!isAdminMode) return;

    const reasonInput = prompt('Nhập lý do gỡ bài viết (bắt buộc):');
    if (reasonInput === null) return;
    const reason = reasonInput.trim();
    if (!reason) {
        showToast('Vui lòng nhập lý do gỡ bài viết.', 'fa-solid fa-triangle-exclamation');
        return;
    }
    if (reason.length > 1000) {
        showToast('Lý do gỡ bài viết không được vượt quá 1000 ký tự.', 'fa-solid fa-triangle-exclamation');
        return;
    }
    if (!confirm('Quản trị viên: Bài viết sẽ bị xóa khỏi diễn đàn và tác giả sẽ nhận thông báo kèm lý do. Tiếp tục?')) return;

    try {
        const response = await fetch(`${window.location.origin}/api/admin/posts/${encodeURIComponent(postId)}`, {
            method: 'DELETE',
            headers: {
                'Content-Type': 'application/json',
                'ngrok-skip-browser-warning': 'true'
            },
            body: JSON.stringify({ reason }),
            cache: 'no-store'
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || 'Không thể xóa bài viết.');
        markClientDeleted(deletedForumPostIds, postId);
        markClientDeleted(deletedForumPostIds, cachedForumData.find(post => String(post.id) === String(postId))?.origin_report_id);
        forumFetchSequence++;
        adminReportsFetchSequence++;
        cachedAdminReports = cachedAdminReports.filter(post =>
            String(post.post_id || post.id) !== String(postId)
        );
        const reportCard = document.getElementById(`admin-report-card-${postId}`);
        if (reportCard) reportCard.remove();
        const statCountEl = document.getElementById('adminStatReportedCount');
        if (statCountEl) statCountEl.textContent = cachedAdminReports.length;
        cachedForumData = filterDeletedForumPosts(cachedForumData);
        persistForumCache();
        performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || '');
        showToast('Đã xóa bài viết khỏi diễn đàn.', 'fa-solid fa-trash-can');
    } catch (error) {
        showToast(error.message || 'Không thể xóa bài viết.', 'fa-solid fa-triangle-exclamation');
        await fetchForumData(true);
    }
}

async function unshareForumPost(postId, event) {
    if (event) event.stopPropagation();
    if (!currentUser) return;

    const confirmed = confirm("Bạn có chắc chắn muốn gỡ bài kiểm duyệt này khỏi Diễn đàn cộng đồng?");
    if (!confirmed) return;

    const btnEl = event.currentTarget;
    await handleAsyncButton(btnEl, "Đang gỡ...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/forum/${postId}/unshare`, {
                method: 'POST',
                headers: { 'ngrok-skip-browser-warning': 'true' }
            });
            const data = await res.json();
            if (res.ok) {
                markClientDeleted(deletedForumPostIds, postId);
                forumFetchSequence++;
                showToast("Đã gỡ bài kiểm duyệt khỏi Diễn đàn cộng đồng!", "fa-solid fa-circle-check");
                cachedForumData = filterDeletedForumPosts(cachedForumData);
                persistForumCache();
                performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
                await fetchHistoryData(true);
            } else {
                alert(data.detail || "Không thể thực hiện gỡ bài.");
            }
        } catch (err) {
            showToast("Lỗi kết nối khi gỡ bài viết!", "fa-solid fa-circle-exclamation");
        }
    });
}

function openReportModal(postId, event) {
    if (event) event.stopPropagation();
    if (!currentUser) {
        openAuthModal(() => { openReportModal(postId, null); });
        return;
    }
    pendingReportPostId = postId;
    const detailInput = document.getElementById('reportDetailText');
    if (detailInput) detailInput.value = '';

    const firstRadio = document.querySelector('input[name="reportReasonRadio"]');
    if (firstRadio) firstRadio.checked = true;

    const modal = document.getElementById('reportModal');
    if (modal) modal.style.display = 'flex';
}

function closeReportModal() {
    const modal = document.getElementById('reportModal');
    if (modal) modal.style.display = 'none';
    pendingReportPostId = null;
}

async function submitPostReport() {
    if (!pendingReportPostId) return;
    const selectedRadio = document.querySelector('input[name="reportReasonRadio"]:checked');
    const reasonType = selectedRadio ? selectedRadio.value : "Vi phạm tiêu chuẩn cộng đồng";
    const detailNotes = (document.getElementById('reportDetailText')?.value || "").trim();
    const postId = pendingReportPostId;

    const post = cachedForumData.find(p => p.id === postId);
    if (post) {
        post.reports_count = (post.reports_count || 0) + 1;
        localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
    }
    showToast("Đã ghi nhận báo cáo vi phạm thành công!", "fa-solid fa-flag");
    closeReportModal();
    performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");

    try {
        await fetch(`${window.location.origin}/api/forum/posts/${encodeURIComponent(postId)}/report`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
            body: JSON.stringify({
                reason: reasonType,
                notes: detailNotes
            })
        });
    } catch (err) {}
}

function openCommentReportModal(commentId, event) {
    if (event) event.stopPropagation();
    pendingReportCommentId = commentId;
    const detailInput = document.getElementById('commentReportDetailText');
    if (detailInput) detailInput.value = '';
    const firstRadio = document.querySelector('input[name="commentReportReasonRadio"]');
    if (firstRadio) firstRadio.checked = true;
    document.getElementById('commentReportModal').style.display = 'flex';
}

function closeCommentReportModal() {
    document.getElementById('commentReportModal').style.display = 'none';
    pendingReportCommentId = null;
}

async function submitCommentReportAction() {
    if (!pendingReportCommentId) return;
    const selectedRadio = document.querySelector('input[name="commentReportReasonRadio"]:checked');
    const reasonType = selectedRadio ? selectedRadio.value : "Vi phạm quy chuẩn trao đổi";
    const detailNotes = (document.getElementById('commentReportDetailText')?.value || "").trim();
    const commentId = pendingReportCommentId;

    closeCommentReportModal();
    showToast("Đã ghi nhận báo cáo vi phạm bình luận!", "fa-solid fa-flag");

    try {
        await fetch(`${window.location.origin}/api/forum/comments/${encodeURIComponent(commentId)}/report`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
            body: JSON.stringify({ reason: reasonType, notes: detailNotes })
        });
    } catch (err) {}
}

async function deleteForumCommentAction(commentId, postId, event) {
    if (event) event.stopPropagation();
    if (!currentUser) {
        openAuthModal();
        return;
    }
    const confirmed = confirm("Bạn có chắc chắn muốn xóa bình luận này không?");
    if (!confirmed) return;

    const postBeforeDelete = postId
        ? cachedForumData.find(post => String(post.id) === String(postId))
        : null;
    const removedComment = postBeforeDelete?.comments?.find(comment =>
        String(comment.id) === String(commentId)
    );
    markClientDeleted(deletedForumCommentIds, commentId);
    forumFetchSequence++;
    const commentEls = document.querySelectorAll(`[id="comment-item-${commentId}"]`);
    commentEls.forEach(el => {
        el.style.opacity = '0';
        el.style.transform = 'scale(0.95)';
        el.style.transition = 'all 0.2s ease';
        setTimeout(() => el.remove(), 210);
    });

    if (postId) {
        const countBadges = document.querySelectorAll(`[id="count-cmt-${postId}"]`);
        countBadges.forEach(b => {
            let cur = parseInt(b.textContent) || 0;
            if (cur > 0) b.textContent = cur - 1;
        });
        const targetPost = cachedForumData.find(p => String(p.id) === String(postId));
        if (targetPost && targetPost.comments) {
            targetPost.comments = targetPost.comments.filter(c => String(c.id) !== String(commentId));
            persistForumCache();
        }
    }

    try {
        const response = await fetch(`${window.location.origin}/api/forum/comments/${encodeURIComponent(commentId)}`, {
            method: 'DELETE',
            headers: { 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include',
            cache: 'no-store'
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || errorData.message || `Không thể xóa bình luận (HTTP ${response.status}).`);
        }
        showToast("Đã xóa bình luận thành công!", "fa-solid fa-trash-can");
    } catch (error) {
        deletedForumCommentIds.delete(String(commentId));
        if (removedComment && postBeforeDelete) {
            const currentPost = cachedForumData.find(post => String(post.id) === String(postId));
            if (currentPost) {
                currentPost.comments = currentPost.comments || [];
                if (!currentPost.comments.some(comment => String(comment.id) === String(commentId))) {
                    currentPost.comments.push(removedComment);
                }
                persistForumCache();
                performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
            }
        }
        await fetchForumData(true);
        showToast(error.message || "Không thể kết nối để xóa bình luận.", "fa-solid fa-triangle-exclamation");
    }
}

/* ==============================================================================
   27. HISTORY MANAGEMENT
   ============================================================================== */
async function fetchHistoryData(forceRefresh = false) {
    if (activeGuidedTour) return cachedHistoryData;
    const requestSequence = ++historyFetchSequence;
    const searchQueryAtRequestStart =
        document.getElementById('historySearchInput')?.value.trim() || "";
    if (!forceRefresh) {
        try {
            const cacheKey = getHistoryCacheKey();
            const cached = cacheKey ? localStorage.getItem(cacheKey) : null;
            if (cached) {
                const parsedCache = JSON.parse(cached);
                cachedHistoryData = Array.isArray(parsedCache)
                    ? parsedCache.filter(item => !isClientDeleted(deletedHistoryIds, item.id))
                    : [];
                performClientSearchHistory(document.getElementById('historySearchInput')?.value.trim() || "");
            }
        } catch (error) {
            cachedHistoryData = [];
            console.warn('[HISTORY CACHE] Could not read cached history:', error);
        }
    }

    if (!currentUser) {
        cachedHistoryData = [];
        renderHistoryList([]);
        return [];
    }

    try {
        const res = await fetch(`${window.location.origin}/api/history`, {
            headers: { 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include',
            cache: 'no-store'
        });
        if (!res.ok) {
            const errorData = await res.json().catch(() => ({}));
            throw new Error(errorData.detail || errorData.message || `Không thể tải lịch sử (HTTP ${res.status}).`);
        }
        const data = await res.json();
        if (!Array.isArray(data)) throw new Error("Dữ liệu lịch sử nhận được không đúng định dạng.");
        if (
            requestSequence !== historyFetchSequence ||
            (document.getElementById('historySearchInput')?.value.trim() || "") !== searchQueryAtRequestStart
        ) return cachedHistoryData;
        const serverItems = data.filter(item => !isClientDeleted(deletedHistoryIds, item.id));
        for (const localItem of cachedHistoryData) {
            const id = String(localItem.id);
            if (!streamCompletedHistoryIds.has(id)) continue;
            const serverItem = serverItems.find(item => String(item.id) === id);
            if (serverItem && !["PROCESSING", "PENDING"].includes(
                String(serverItem.status || "").toUpperCase()
            )) {
                Object.assign(serverItem, localItem);
                streamCompletedHistoryIds.delete(id);
                continue;
            }
            if (!serverItem) serverItems.unshift(localItem);
            else Object.assign(serverItem, localItem);
        }
        cachedHistoryData = serverItems;
        persistHistoryCache();
        performClientSearchHistory(document.getElementById('historySearchInput')?.value.trim() || "");
        return cachedHistoryData;
    } catch (error) {
        if (
            requestSequence !== historyFetchSequence ||
            (document.getElementById('historySearchInput')?.value.trim() || "") !== searchQueryAtRequestStart
        ) return cachedHistoryData;
        console.error('[HISTORY] Could not refresh history:', error);
        if (document.getElementById('historyModal')?.style.display === 'flex') {
            showToast(error.message || "Không thể tải lịch sử mới nhất.", "fa-solid fa-triangle-exclamation");
            if (!cachedHistoryData.length) {
                const container = document.getElementById('historyListContainer');
                if (container) {
                    container.innerHTML = `
                        <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                            <i class="fa-solid fa-triangle-exclamation" style="font-size:1.8rem; margin-bottom:10px; display:block; color:#f59e0b;"></i>
                            ${escapeHtml(error.message || "Không thể tải lịch sử. Vui lòng thử lại.")}
                        </div>`;
                }
            }
        }
    }
    return cachedHistoryData;
}

function openHistoryModal() {
    const searchInput = document.getElementById('historySearchInput');
    if (searchInput) searchInput.value = '';
    historyVisibleCount = PAGE_STEP;
    currentHistoryFilter = "ALL";
    const filterBar = document.getElementById('historyFilterBar');
    if (filterBar) {
        filterBar.querySelectorAll('.filter-badge-btn, .pill-filter-item').forEach(btn => {
            btn.classList.toggle('active', btn.getAttribute('data-verdict') === 'ALL');
        });
    }
    document.getElementById('historyModal').style.display = 'flex';
    fetchHistoryData(true);
    if (historyRefreshTimer !== null) clearInterval(historyRefreshTimer);
    historyRefreshTimer = setInterval(() => {
        if (!activeGuidedTour && document.getElementById('historyModal')?.style.display === 'flex') {
            fetchHistoryData(true);
        }
    }, 15000);
}

function closeHistoryModal() {
    document.getElementById('historyModal').style.display = 'none';
    if (historyRefreshTimer !== null) clearInterval(historyRefreshTimer);
    historyRefreshTimer = null;
}

function setHistoryFilter(verdictTag, btnEl) {
    currentHistoryFilter = verdictTag;
    const filterBar = document.getElementById('historyFilterBar');
    if (filterBar) {
        filterBar.querySelectorAll('.filter-badge-btn, .pill-filter-item').forEach(btn => btn.classList.remove('active'));
    }
    if (btnEl) {
        btnEl.classList.add('active');
    } else if (filterBar) {
        const targetBtn = filterBar.querySelector(`[data-verdict="${verdictTag}"]`);
        if (targetBtn) targetBtn.classList.add('active');
    }

    const inputEl = document.getElementById('historySearchInput');
    const kw = inputEl ? inputEl.value.trim() : "";
    performClientSearchHistory(kw);
}

function performClientSearchHistory(rawKw) {
    const keyword = String(rawKw || "").trim();
    const sequence = ++historySearchSequence;
    if (historySearchController) {
        historySearchController.abort();
        historySearchController = null;
    }

    const applyVerdictFilter = data => {
        const safeData = Array.isArray(data) ? data : [];
        if (currentHistoryFilter === "ALL") return safeData;
        return safeData.filter(item => {
            try {
                return extractClientVerdictAndScore(item)?.verdict === currentHistoryFilter;
            } catch (error) {
                return false;
            }
        });
    };

    if (!keyword) {
        historySearchQuery = "";
        renderHistoryList(
            applyVerdictFilter(cachedHistoryData.filter(item => !isClientDeleted(deletedHistoryIds, item.id))),
            ""
        );
        return;
    }

    historySearchQuery = keyword;
    historyVisibleCount = PAGE_STEP;
    const controller = new AbortController();
    historySearchController = controller;
    const container = document.getElementById('historyListContainer');
    if (container) {
        container.innerHTML = `
            <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                <i class="fa-solid fa-spinner fa-spin" style="font-size:1.6rem; margin-bottom:10px; display:block;"></i>
                Đang tìm trong lịch sử...
            </div>`;
    }

    fetch(
        `${window.location.origin}/api/history/search?keyword=${encodeURIComponent(keyword)}`,
        {
            headers: { 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include',
            cache: 'no-store',
            signal: controller.signal,
        }
    ).then(async response => {
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || errorData.message || `Không thể tìm lịch sử (HTTP ${response.status}).`);
        }
        const results = await response.json();
        if (!Array.isArray(results)) throw new Error("Kết quả tìm kiếm lịch sử không đúng định dạng.");
        if (
            sequence !== historySearchSequence ||
            document.getElementById('historySearchInput')?.value.trim() !== keyword
        ) return;
        const visibleResults = results.filter(
            item => item && !isClientDeleted(deletedHistoryIds, item.id)
        );
        renderHistoryList(applyVerdictFilter(visibleResults), keyword);
    }).catch(error => {
        if (error.name === "AbortError" || sequence !== historySearchSequence) return;
        console.error("[HISTORY SEARCH] Không thể tìm lịch sử:", error);
        if (container) {
            container.innerHTML = `
                <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                    <i class="fa-solid fa-triangle-exclamation" style="font-size:1.8rem; margin-bottom:10px; display:block; color:#f59e0b;"></i>
                    Không thể tìm lịch sử lúc này. ${escapeHtml(error.message || "Vui lòng thử lại.")}
                </div>`;
        }
    }).finally(() => {
        if (sequence === historySearchSequence) historySearchController = null;
    });
}

const debouncedSearchHistory = debounce((inputEl) => {
    const keyword = String(inputEl?.value || "").trim();
    if (!keyword) {
        historyVisibleCount = PAGE_STEP;
        fetchHistoryData(true);
        return;
    }
    performClientSearchHistory(keyword);
}, 300);

function loadMoreHistoryPosts() {
    historyVisibleCount += PAGE_STEP;
    const input = document.getElementById('historySearchInput');
    const kw = input ? input.value.trim() : "";
    performClientSearchHistory(kw);
}

function renderHistoryStatusBadge(status) {
    if (status === 'PROCESSING' || status === 'Đang generate') {
        return `<span class="status-badge status-badge-generating"><i class="fa-solid fa-spinner fa-spin"></i> ⏳ Đang xử lý...</span>`;
    } else if (status === 'ERROR' || status === 'Xảy ra lỗi') {
        return `<span class="status-badge status-badge-error"><i class="fa-solid fa-circle-exclamation"></i> 🔴 Xảy ra lỗi</span>`;
    } else if (status === 'STOPPED' || status === 'CANCELLED') {
        return `<span class="status-badge status-badge-stopped"><i class="fa-solid fa-hand"></i> 🛑 Đã dừng tạo</span>`;
    }
    return `<span class="status-badge status-badge-completed"><i class="fa-solid fa-circle-check"></i> 🟢 Đã hoàn thành</span>`;
}

function historyTitleRepeatsQuery(title, query) {
    const normalizedTitle = normalizeSessionTitleKey(title);
    const normalizedQuery = normalizeSessionTitleKey(query);
    if (!normalizedTitle || !normalizedQuery) return false;
    if (normalizedTitle === normalizedQuery) return true;

    const shorter = normalizedTitle.length <= normalizedQuery.length
        ? normalizedTitle
        : normalizedQuery;
    const longer = shorter === normalizedTitle ? normalizedQuery : normalizedTitle;
    if (shorter.length >= 8 && longer.includes(shorter)) {
        return shorter.length / longer.length >= 0.82;
    }

    if (Math.max(normalizedTitle.length, normalizedQuery.length) > 100) return false;
    let previousRow = Array.from({ length: normalizedQuery.length + 1 }, (_, index) => index);
    for (let titleIndex = 1; titleIndex <= normalizedTitle.length; titleIndex += 1) {
        const currentRow = [titleIndex];
        for (let queryIndex = 1; queryIndex <= normalizedQuery.length; queryIndex += 1) {
            currentRow[queryIndex] = Math.min(
                currentRow[queryIndex - 1] + 1,
                previousRow[queryIndex] + 1,
                previousRow[queryIndex - 1] +
                    (normalizedTitle[titleIndex - 1] === normalizedQuery[queryIndex - 1] ? 0 : 1)
            );
        }
        previousRow = currentRow;
    }
    return previousRow[normalizedQuery.length] /
        Math.max(normalizedTitle.length, normalizedQuery.length) <= 0.1;
}

function renderHistoryList(historyData, searchKeyword = "") {
    const container = document.getElementById('historyListContainer');
    if (!container) return;

    try {
        if (!historyData || historyData.length === 0) {
            if (searchKeyword || currentHistoryFilter !== "ALL") {
                container.innerHTML = `
                    <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                        <i class="fa-solid fa-magnifying-glass" style="font-size:2rem; margin-bottom:10px; display:block; opacity:0.35;"></i>
                        Không tìm thấy bài kiểm duyệt nào khớp với từ khóa "<strong>${escapeHtml(searchKeyword)}</strong>" hoặc bộ lọc "${escapeHtml(currentHistoryFilter)}".
                    </div>`;
            } else {
                container.innerHTML = `
                    <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                        <i class="fa-regular fa-folder-open" style="font-size:2.2rem; margin-bottom:10px; display:block; opacity:0.35;"></i>
                        Bạn chưa có bài kiểm duyệt cá nhân nào. Hãy gửi nội dung kiểm duyệt để lưu vào nhật ký!
                    </div>`;
            }
            return;
        }

        const itemsToShow = historyData.slice(0, historyVisibleCount);
        const hasMore = historyData.length > historyVisibleCount;

        const renderedCards = itemsToShow.map((item, idx) => {
            try {
                if (!item || typeof item !== 'object') return '';
                const safeId = escapeHtml(String(item.id || idx));

                const sourcesArr = Array.isArray(item.sources_verified) ? item.sources_verified : [];
                const countSources = sourcesArr.length;

                const rawContent = cleanHistoryQueryText(item.query || item.query_input || "");
                const cleanContent = rawContent ? rawContent.trim().replace(/^\s+/, '') : '';
                const mediaArr = Array.isArray(item.media) ? item.media : (item.media ? [item.media] : []);
                const sessionTitle = String(item.session_title || generateSessionTitle(
                    item.raw_prompt || cleanContent,
                    item.urls,
                    mediaArr,
                    item.url_titles
                ));
                const showSessionTitle = sessionTitle &&
                    !historyTitleRepeatsQuery(sessionTitle, cleanContent);

                const mediaCount = mediaArr.length;
                const hasAudio = mediaArr.some(m => m && m.type === 'audio');
                const hasVideo = mediaArr.some(m => m && m.type === 'video');

                let mediaBadge = '';
                if (mediaCount > 0) {
                    let extraIcons = '';
                    if (hasVideo) extraIcons += `<i class="fa-solid fa-video" style="margin-left:4px;"></i>`;
                    if (hasAudio) extraIcons += `<i class="fa-solid fa-microphone-lines" style="margin-left:4px;"></i>`;
                    mediaBadge = `<span style="background:rgba(99,102,241,0.14); color:var(--accent-indigo); padding:2px 8px; border-radius:6px; font-weight:700; font-size:0.72rem;"><i class="fa-solid fa-paperclip"></i> ${mediaCount} tệp${extraIcons}</span>`;
                }

                const statusBadgeHtml = renderHistoryStatusBadge(item.status);
                const isShared = item.is_public === true;
                const isGroupB = isGroupBContent(item.full_report || item.ai_analysis);

                const meta = extractClientVerdictAndScore(item) || {
                    verdict: "CHƯA THỂ XÁC ĐỊNH",
                    badge: "🟡",
                    cssClass: "verdict-chuaxacdinh",
                    score: null,
                    display_score: "Chưa chấm điểm"
                };

                let shareBtnHtml = '';
                if (isGroupB) {
                    shareBtnHtml = `
                        <button type="button" class="action-icon-btn locked-btn" disabled data-tooltip="Khóa chia sẻ do nội dung riêng tư" aria-label="Khóa chia sẻ">
                            <i class="fa-solid fa-lock"></i>
                        </button>
                    `;
                } else {
                    shareBtnHtml = `
                        <div class="share-popover-container" onclick="event.stopPropagation()">
                            <button type="button" class="action-icon-btn" onclick="toggleSharePopover('${safeId}', event)" data-tooltip="Chia sẻ bài kiểm duyệt" aria-label="Chia sẻ">
                                <i class="fa-solid fa-share-nodes" style="color:var(--accent-cyan)"></i>
                            </button>
                            <div class="share-popover-menu" id="share-popover-${safeId}">
                                <button type="button" class="share-popover-item" onclick="copyReportShareLink('${safeId}', event)">
                                    <i class="fa-regular fa-copy" style="color:var(--accent-cyan)"></i>
                                    <span>Sao chép liên kết</span>
                                </button>
                                <button type="button" class="share-popover-item" data-share-toggle-id="${safeId}" data-share-report-id="${safeId}" onclick="toggleShareToForum('${safeId}', event)">
                                    <i class="${isShared ? 'fa-solid fa-ban' : 'fa-solid fa-globe'}" style="color:${isShared ? '#ef4444' : '#10b981'}"></i>
                                    <span>${isShared ? 'Gỡ khỏi Diễn đàn' : 'Đăng lên Diễn đàn'}</span>
                                </button>
                            </div>
                        </div>
                    `;
                }

                const shareStatusTag = isShared ? `
                    <span class="share-status-tag" style="background:rgba(16,185,129,0.14); color:#10b981; padding:2px 7px; border-radius:6px; font-weight:700; font-size:0.7rem; display:inline-flex; align-items:center; gap:4px;">
                        <i class="fa-solid fa-bullhorn"></i> Đã chia sẻ
                    </span>
                ` : '';

                const timestamp = item.timestamp || item.created_at || '--';

                return `
                <div class="history-item-card" id="history-card-${safeId}" onclick="openReportDetailFromHistoryDirect('${safeId}')">
                    <div class="history-card-header">
                        <span><i class="fa-regular fa-clock" style="color:var(--accent-cyan); margin-right:4px;"></i> ${escapeHtml(timestamp)}</span>
                        <div class="history-card-badges">
                            ${shareStatusTag}
                            ${statusBadgeHtml}
                            ${mediaBadge}
                            <span style="background:rgba(6,182,212,0.1); color:var(--accent-cyan); padding:2px 8px; border-radius:6px; font-weight:700; font-size:0.72rem;">
                                <i class="fa-solid fa-link"></i> ${countSources} nguồn
                            </span>
                            <button type="button" class="history-delete-btn" onclick="deleteHistoryCard('${safeId}', event)" title="Xóa bài kiểm duyệt này" aria-label="Xóa bản ghi">
                                <i class="fa-regular fa-trash-can"></i>
                            </button>
                        </div>
                    </div>

                    <div style="display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:2px;">
                        <span class="verdict-badge ${meta.cssClass}">${meta.badge} ${escapeHtml(meta.verdict)}</span>
                        <span class="credibility-score-banner"><i class="fa-solid fa-star" style="color:#fbbf24;"></i> Thang điểm: <strong>${escapeHtml(String(meta.display_score))}</strong></span>
                    </div>

                    ${showSessionTitle ? `<div class="history-session-title">${escapeHtml(sessionTitle)}</div>` : ''}
                    <div class="history-query-quote" title="Nội dung đầu vào">${renderUserPromptWithPills(cleanContent, item.urls, item.sources_verified, item.url_titles)}</div>

                    <div class="history-card-footer">
                        <div style="display:flex; align-items:center; gap:6px;">
                            ${shareBtnHtml}
                        </div>
                        <div class="history-view-detail-btn">
                            <i class="fa-solid fa-eye"></i> <span>Xem chi tiết</span>
                        </div>
                    </div>
                </div>
            `;
            } catch (itemErr) {
                console.warn("[HISTORY RENDER ITEM ERROR]", itemErr);
                return '';
            }
        }).filter(Boolean).join('');

        container.innerHTML = `<div class="history-list">${renderedCards}</div>` + (hasMore ? `
            <button type="button" class="load-more-btn" onclick="loadMoreHistoryPosts()">
                <i class="fa-solid fa-angles-down"></i> <span>Xem thêm bài kiểm duyệt (${historyData.length - historyVisibleCount} bài còn lại)</span>
            </button>
        ` : '');

    } catch (renderErr) {
        console.error("[HISTORY RENDER CRITICAL ERROR]", renderErr);
        container.innerHTML = `
            <div style="text-align:center; color:var(--text-secondary); padding:36px;">
                <i class="fa-solid fa-triangle-exclamation" style="font-size:2rem; margin-bottom:10px; display:block; color:#f59e0b; opacity:0.6;"></i>
                <p style="font-size:0.88rem;">Không thể hiển thị danh sách Lịch sử do dữ liệu bất thường.</p>
            </div>
        `;
    }
}

function toggleSharePopover(popoverId, event) {
    if (event) event.stopPropagation();
    document.querySelectorAll('.share-popover-menu.open').forEach(menu => {
        if (menu.id !== `share-popover-${popoverId}`) menu.classList.remove('open');
    });
    const targetMenu = document.getElementById(`share-popover-${popoverId}`);
    if (targetMenu) targetMenu.classList.toggle('open');
}

async function deleteHistoryCard(reportId, event) {
    if (event) event.stopPropagation();
    if (!currentUser) return;

    const isConfirmed = confirm("Bạn có chắc chắn muốn xóa bài kiểm duyệt này khỏi nhật ký cá nhân?");
    if (!isConfirmed) return;

    const deletedItemIndex = cachedHistoryData.findIndex(item =>
        String(item.id) === String(reportId)
    );
    const deletedItem = deletedItemIndex >= 0 ? cachedHistoryData[deletedItemIndex] : null;
    markClientDeleted(deletedHistoryIds, reportId);
    historyFetchSequence++;
    cachedHistoryData = cachedHistoryData.filter(item => String(item.id) !== String(reportId));
    persistHistoryCache();
    performClientSearchHistory(document.getElementById('historySearchInput')?.value.trim() || "");

    try {
        const response = await fetch(`${window.location.origin}/api/history/${encodeURIComponent(reportId)}`, {
            method: 'DELETE',
            headers: { 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include',
            cache: 'no-store'
        });
        if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(errorData.detail || errorData.message || `Không thể xóa bài kiểm duyệt (HTTP ${response.status}).`);
        }

        delete activeTaskPayloads[reportId];
        const matchedSession = chatSessions.find(session => String(session.reportId) === String(reportId));
        if (matchedSession) closeChatSession(matchedSession.id);
        showToast("Đã xóa bài kiểm duyệt thành công!", "fa-solid fa-trash-can");
    } catch (error) {
        deletedHistoryIds.delete(String(reportId));
        if (deletedItem && !cachedHistoryData.some(item => String(item.id) === String(reportId))) {
            cachedHistoryData.splice(Math.min(deletedItemIndex, cachedHistoryData.length), 0, deletedItem);
            persistHistoryCache();
            performClientSearchHistory(document.getElementById('historySearchInput')?.value.trim() || "");
        }
        await fetchHistoryData(true);
        showToast(error.message || "Không thể kết nối để xóa bài kiểm duyệt.", "fa-solid fa-triangle-exclamation");
    }
}

function updateShareButtonUI(reportId, isPublic) {
    const shareMenuItems = document.querySelectorAll(`[data-share-toggle-id="${reportId}"]`);
    shareMenuItems.forEach(item => {
        if (isPublic) {
            item.innerHTML = `
                <i class="fa-solid fa-ban" style="color:#ef4444"></i>
                <span>Gỡ khỏi Diễn đàn</span>
            `;
        } else {
            item.innerHTML = `
                <i class="fa-solid fa-globe" style="color:#10b981"></i>
                <span>Đăng lên Diễn đàn</span>
            `;
        }
    });

    const cardEl = document.getElementById(`history-card-${reportId}`);
    if (cardEl) {
        let tag = cardEl.querySelector('.share-status-tag');
        if (isPublic) {
            if (!tag) {
                const badgesContainer = cardEl.querySelector('.history-card-badges');
                if (badgesContainer) {
                    const newTag = document.createElement('span');
                    newTag.className = 'share-status-tag';
                    newTag.style.cssText = 'background:rgba(16,185,129,0.14); color:#10b981; padding:2px 7px; border-radius:6px; font-weight:700; font-size:0.7rem; display:inline-flex; align-items:center; gap:4px;';
                    newTag.innerHTML = `<i class="fa-solid fa-bullhorn"></i> Đã chia sẻ`;
                    badgesContainer.insertBefore(newTag, badgesContainer.firstChild);
                }
            } else {
                tag.style.display = 'inline-flex';
            }
        } else {
            if (tag) tag.remove();
        }
    }
}

async function toggleShareToForum(reportId, event) {
    if (event) {
        event.stopPropagation();
        event.preventDefault();
    }

    if (!currentUser) {
        openAuthModal(() => { toggleShareToForum(reportId, null); });
        return;
    }

    if (activeShareOperations.has(reportId)) {
        showToast("Đang xử lý giao dịch, vui lòng chờ trong giây lát!", "fa-solid fa-clock-rotate-left");
        return;
    }

    const item = cachedHistoryData.find(h => h.id === reportId);
    if (item) {
        if (item.status !== 'COMPLETED' && item.status !== 'Success') {
            showToast("Chỉ có thể chia sẻ các bài kiểm duyệt đã hoàn tất thành công.", "fa-solid fa-triangle-exclamation");
            return;
        }
        const fullReport = item.full_report || item.ai_analysis || "";
        if (isGatekeeperContent(fullReport)) {
            showToast("Bài viết thuộc dạng thông tin riêng tư hoặc thiếu ngữ cảnh, không đủ điều kiện chia sẻ lên Diễn đàn.", "fa-solid fa-triangle-exclamation");
            return;
        }
    }

    const previousPublic = item?.is_public === true;
    const optimisticPublic = !previousPublic;
    const targetButtons = document.querySelectorAll(`[data-share-report-id="${reportId}"], [data-share-toggle-id="${reportId}"]`);
    const originalStates = Array.from(targetButtons, btn => ({
        btn,
        html: btn.innerHTML,
        disabled: btn.disabled
    }));

    if (item) {
        item.is_public = optimisticPublic;
        persistHistoryCache();
    }
    updateShareButtonUI(reportId, optimisticPublic);

    targetButtons.forEach(btn => {
        btn.disabled = true;
        btn.classList.add('btn-disabled');
        btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin"></i> <span>Đang xử lý...</span>`;
    });

    activeShareOperations.add(reportId);

    try {
        const res = await fetch(`${window.location.origin}/api/history/${encodeURIComponent(reportId)}/share`, {
            method: 'POST',
            headers: { 'ngrok-skip-browser-warning': 'true' },
            credentials: 'include'
        });
        const data = await res.json();

        if (res.ok && data.status === "success") {
            const isNowPublic = (data.is_public === true);

            if (item) {
                item.is_public = isNowPublic;
                persistHistoryCache();
            }

            updateShareButtonUI(reportId, isNowPublic);
            showToast(data.message, isNowPublic ? "fa-solid fa-bullhorn" : "fa-solid fa-circle-check");

            if (isNowPublic) {
                void fetchForumData(true).catch(error => {
                    console.debug("[FORUM SYNC] Background refresh failed:", error);
                });
            } else {
                cachedForumData = cachedForumData.filter(p => (p.id !== reportId && p.origin_report_id !== reportId));
                localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
                performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
            }
        } else {
            if (item) {
                item.is_public = previousPublic;
                persistHistoryCache();
            }
            updateShareButtonUI(reportId, previousPublic);
            const errMsg = data.detail || data.message || "Không thể thực hiện thay đổi trạng thái chia sẻ.";
            showToast(errMsg, "fa-solid fa-triangle-exclamation");
            targetButtons.forEach((btn, idx) => {
                btn.disabled = originalStates[idx].disabled;
                btn.classList.remove('btn-disabled');
                btn.innerHTML = originalStates[idx].html;
            });
        }
    } catch (err) {
        if (item) {
            item.is_public = previousPublic;
            persistHistoryCache();
        }
        updateShareButtonUI(reportId, previousPublic);
        showToast("Lỗi kết nối khi gửi yêu cầu chia sẻ bài viết!", "fa-solid fa-circle-exclamation");
        targetButtons.forEach((btn, idx) => {
            btn.disabled = originalStates[idx].disabled;
            btn.classList.remove('btn-disabled');
            btn.innerHTML = originalStates[idx].html;
        });
    } finally {
        activeShareOperations.delete(reportId);
        targetButtons.forEach(btn => {
            btn.disabled = false;
            btn.classList.remove('btn-disabled');
        });
        document.querySelectorAll('.share-popover-menu.open').forEach(m => m.classList.remove('open'));
    }
}

async function confirmClearHistoryAndChat() {
    const btn = document.getElementById('btnClearAllHistory');
    const isConfirmed = confirm("Bạn có chắc chắn muốn xóa TOÀN BỘ nhật ký kiểm chứng cá nhân? (Bài đăng trên Diễn đàn vẫn được bảo toàn nguyên vẹn)");
    if (!isConfirmed) return;

    await handleAsyncButton(btn, "Đang xóa...", async () => {
        try {
            const res = await fetch(`${window.location.origin}/api/history`, {
                method: 'DELETE',
                headers: { 'ngrok-skip-browser-warning': 'true' },
                credentials: 'include'
            });
            if (res.ok) {
                cachedHistoryData = [];
                const historyCacheKey = getHistoryCacheKey();
                if (historyCacheKey) localStorage.removeItem(historyCacheKey);
                for (const key in activeTaskPayloads) delete activeTaskPayloads[key];

                try {
                    const sessionsToClose = [...chatSessions];
                    sessionsToClose.forEach(s => closeChatSession(s.id));
                } catch (e) {}

                document.getElementById('messagesContainer').innerHTML = '';
                renderHistoryList([]);
                closeHistoryModal();
                showToast("Đã xóa toàn bộ nhật ký cá nhân!", "fa-solid fa-trash-can");
            }
        } catch (err) {
            showToast("Lỗi kết nối khi xóa nhật ký!");
        }
    });
}

/* ==============================================================================
   28. ADMIN DASHBOARD
   ============================================================================== */
function openAdminDashboard() {
    if (!isAdminMode) {
        showToast("Bạn cần đăng nhập với quyền Quản trị viên (Master Key) để truy cập!", "fa-solid fa-lock");
        openAuthModal();
        return;
    }
    document.getElementById('adminModal').style.display = 'flex';
    fetchAdminReportedPosts();
    fetchAdminPosts();
    fetchAdminUsersList();
}

function closeAdminDashboard() {
    document.getElementById('adminModal').style.display = 'none';
}

function switchAdminTab(tabId, btnEl) {
    document.querySelectorAll('.tab-btn.admin-tab').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('#adminModal .tab-content').forEach(c => c.classList.remove('active'));
    if (btnEl) btnEl.classList.add('active');
    const target = document.getElementById(tabId);
    if (target) target.classList.add('active');
}

async function fetchAdminPosts(loadMore = false) {
    const container = document.getElementById('adminPostsContainer');
    const loadMoreButton = document.getElementById('btnLoadMoreAdminPosts');
    if (!container || !isAdminMode) return;
    if (!loadMore) {
        cachedAdminPosts = [];
        adminPostsOffset = 0;
        container.innerHTML = '<div style="text-align:center; padding:28px; color:var(--text-secondary);">Đang tải bài viết Diễn đàn...</div>';
    }
    if (loadMoreButton) loadMoreButton.disabled = true;

    try {
        const response = await fetch(
            `${window.location.origin}/api/admin/posts?limit=50&offset=${adminPostsOffset}`,
            {
                headers: { 'ngrok-skip-browser-warning': 'true' },
                cache: 'no-store'
            }
        );
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || data.message || "Không thể tải danh sách bài viết.");
        if (!Array.isArray(data.items)) throw new Error("Dữ liệu bài viết nhận được không đúng định dạng.");
        cachedAdminPosts = loadMore ? cachedAdminPosts.concat(data.items) : data.items;
        adminPostsOffset = Number.isInteger(data.next_offset) ? data.next_offset : cachedAdminPosts.length;
        adminPostsHasMore = data.has_more === true;
        renderAdminPosts();
    } catch (error) {
        console.error('[ADMIN POSTS] Could not load forum posts:', error);
        if (!loadMore) {
            container.innerHTML = `<div style="text-align:center; padding:28px; color:var(--text-secondary);">${escapeHtml(error.message || "Không thể tải bài viết.")}</div>`;
        }
        showToast(error.message || "Không thể tải danh sách bài viết.", "fa-solid fa-triangle-exclamation");
    } finally {
        if (loadMoreButton) {
            loadMoreButton.disabled = false;
            loadMoreButton.style.display = adminPostsHasMore ? 'block' : 'none';
        }
    }
}

function renderAdminPosts() {
    const container = document.getElementById('adminPostsContainer');
    const loadMoreButton = document.getElementById('btnLoadMoreAdminPosts');
    if (!container) return;
    if (!cachedAdminPosts.length) {
        container.innerHTML = '<div style="text-align:center; padding:36px; color:var(--text-secondary);">Diễn đàn chưa có bài viết nào.</div>';
    } else {
        container.innerHTML = cachedAdminPosts.map(post => {
            const postId = String(post.id || "");
            const content = cleanHistoryQueryText(post.content || post.query || "");
            return `
                <div class="history-item-card" id="admin-post-card-${escapeHtml(postId)}">
                    <div class="history-card-header">
                        <span style="font-size:0.78rem; color:var(--text-secondary);">Tác giả: <strong>${escapeHtml(post.author_name || post.username || "Thành viên")}</strong></span>
                        <span style="font-size:0.74rem; color:var(--text-secondary);">${escapeHtml(post.created_at || post.timestamp || "")}</span>
                    </div>
                    <div class="history-query-quote">${escapeHtml(content)}</div>
                    <div class="history-card-footer" style="padding-top:8px; margin-top:6px;">
                        <button type="button" class="send-btn btn-secondary" style="font-size:0.78rem; padding:5px 12px;" onclick="openReportDetailFromForumDirect('${escapeHtml(postId)}')">
                            <i class="fa-solid fa-eye"></i> Xem bài viết
                        </button>
                        <button type="button" class="send-btn btn-danger" style="font-size:0.78rem; padding:5px 12px;" onclick="adminDeletePost('${escapeHtml(postId)}', this)">
                            <i class="fa-solid fa-trash-can"></i> Xóa bài viết
                        </button>
                    </div>
                </div>
            `;
        }).join('');
    }
    if (loadMoreButton) loadMoreButton.style.display = adminPostsHasMore ? 'block' : 'none';
}

async function exitAdminMode() {
    try {
        const response = await fetch('/api/admin/exit', {
            method: 'POST',
            credentials: 'same-origin',
            cache: 'no-store'
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(data.detail || data.message || "Không thể thoát chế độ Quản trị viên.");
        }
        authStatusRevision += 1;
        adminMasterKey = "";
        isAdminMode = false;
        if (currentUser) currentUser = { ...currentUser, is_admin: false };
        document.getElementById('nav-admin').style.display = 'none';
        document.getElementById('adminHeaderBadge').style.display = 'none';
        renderSidebarUserProfile();
        closeAdminDashboard();
        showToast(data.message || "Đã thoát chế độ Quản trị viên và trở về tài khoản thường!", "fa-solid fa-power-off");
    } catch (error) {
        const message = error instanceof TypeError
            ? "Không thể kết nối máy chủ để thoát chế độ Quản trị viên. Hãy kiểm tra kết nối mạng rồi thử lại."
            : error.message || "Không thể thoát chế độ Quản trị viên. Vui lòng thử lại.";
        showToast(message, "fa-solid fa-triangle-exclamation");
    }
}

function openReportDetailFromAdmin(postId) {
    const item = cachedAdminReports.find(r => r.post_id === postId || r.id === postId);
    if (item && item.post) {
        isForumModalDetail = true;
        openReportDetailModalWithItem(item.post);
    } else {
        openReportDetailFromForumDirect(postId);
    }
}

async function fetchAdminReportedPosts() {
    const requestSequence = ++adminReportsFetchSequence;
    const refreshBtn = document.getElementById('btnRefreshAdminReports');
    await handleAsyncButton(refreshBtn, "Đang tải...", async () => {
        const container = document.getElementById('adminReportedPostsContainer');
        if (!container) return;

        let reportedPosts;
        try {
            const res = await fetch(`${window.location.origin}/api/admin/reports`, {
                headers: { 'ngrok-skip-browser-warning': 'true' },
                cache: 'no-store'
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || data.message || "Không thể tải danh sách báo cáo.");
            reportedPosts = Array.isArray(data) ? data : data.reports;
            if (!Array.isArray(reportedPosts)) throw new Error("Dữ liệu báo cáo nhận được không đúng định dạng.");
        } catch (error) {
            container.innerHTML = `<div style="text-align:center; padding:36px; color:var(--text-secondary);">${escapeHtml(error.message || "Không thể tải danh sách báo cáo.")}</div>`;
            showToast(error.message || "Không thể tải danh sách báo cáo.", "fa-solid fa-triangle-exclamation");
            return;
        }

        if (requestSequence !== adminReportsFetchSequence) return;
        reportedPosts = reportedPosts.filter(post =>
            !isClientDeleted(deletedForumPostIds, post.post_id || post.id)
        );
        cachedAdminReports = reportedPosts;
        const statCountEl = document.getElementById('adminStatReportedCount');
        if (statCountEl) statCountEl.textContent = reportedPosts.length;

        if (reportedPosts.length === 0) {
            container.innerHTML = `
                <div style="text-align:center; padding:36px; color:var(--text-secondary);">
                    <i class="fa-solid fa-shield-check motion-pulse" style="font-size:2.2rem; color:#10b981; margin-bottom:10px; display:block;"></i>
                    Hiện tại không có bài viết nào bị cộng đồng báo cáo vi phạm.
                </div>
            `;
            return;
        }

        try {
            container.innerHTML = reportedPosts.map(post => {
                try {
                    const postId = post.post_id || post.id;
                    const reportCount = post.report_count || post.reports_count || (post.reasons ? post.reasons.length : 1);
                    const reasons = post.reasons || post.report_reasons || [{ reason: "Thông tin sai lệch nghi vấn", time: "--", by: "Thành viên" }];
                    const authorName = post.author_name || post.username || "Thành viên";
                    const cleanContent = cleanHistoryQueryText(post.content || post.query || "");

                    const reasonTags = reasons.map(r => `
                        <div style="font-size:0.74rem; background:rgba(239,68,68,0.08); border-left:2px solid #ef4444; padding:5px 8px; border-radius:4px; margin-top:5px;">
                            <strong>${escapeHtml(r.reason || 'Báo cáo vi phạm')}</strong>
                            <span style="color:var(--text-secondary); float:right;">Bởi: ${escapeHtml(r.by || r.reporter_name || 'Thành viên')} (${escapeHtml(r.time || r.created_at || '')})</span>
                        </div>
                    `).join('');

                    return `
                        <div class="history-item-card" id="admin-report-card-${escapeHtml(String(postId))}" style="border:1px solid rgba(239,68,68,0.35);">
                            <div class="history-card-header">
                                <div style="display:flex; align-items:center; gap:8px;">
                                    <span class="badge-report-count"><i class="fa-solid fa-triangle-exclamation"></i> ${reportCount} LƯỢT BÁO CÁO</span>
                                    <span style="font-size:0.78rem; color:var(--text-secondary);">Tác giả: <strong>${escapeHtml(authorName)}</strong></span>
                                </div>
                                <span style="font-size:0.74rem; color:var(--text-secondary);"><i class="fa-regular fa-clock"></i> ${escapeHtml(post.timestamp || post.created_at || '')}</span>
                            </div>

                            <div class="history-query-quote" style="border-left-color:#ef4444;">
                                ${escapeHtml(cleanContent)}
                            </div>

                            <div style="margin-top:6px;">
                                <div style="font-size:0.76rem; font-weight:700; color:#ef4444;"><i class="fa-solid fa-circle-exclamation"></i> Chi tiết các lý do báo cáo:</div>
                                ${reasonTags}
                            </div>

                            <div class="history-card-footer" style="padding-top:8px; margin-top:6px;">
                                <button type="button" class="send-btn btn-secondary" style="font-size:0.78rem; padding:5px 12px;" onclick="openReportDetailFromAdmin('${escapeHtml(String(postId))}')">
                                    <i class="fa-solid fa-eye"></i> Xem bài viết
                                </button>
                                <div style="display:flex; gap:6px;">
                                    <button type="button" class="send-btn btn-secondary" style="font-size:0.78rem; padding:5px 12px;" onclick="adminDismissReport('${escapeHtml(String(postId))}', this)">
                                        <i class="fa-solid fa-check-double"></i> Bỏ qua báo cáo
                                    </button>
                                    <button type="button" class="send-btn btn-danger" style="font-size:0.78rem; padding:5px 12px;" onclick="adminDeletePost('${escapeHtml(String(postId))}', this)">
                                        <i class="fa-solid fa-trash-can"></i> Xóa vĩnh viễn
                                    </button>
                                </div>
                            </div>
                        </div>
                    `;
                } catch (itErr) {
                    return '';
                }
            }).join('');
        } catch (rErr) {
            container.innerHTML = `<div style="text-align:center; padding:36px; color:var(--text-secondary);">Lỗi hiển thị danh sách báo cáo.</div>`;
        }
    });
}

async function adminDeletePost(postId, btnEl) {
    const reason = prompt("Nhập lý do xóa bài viết (bắt buộc):")?.trim();
    if (!reason) {
        if (reason === "") showToast("Vui lòng nhập lý do xóa bài viết.", "fa-solid fa-triangle-exclamation");
        return;
    }
    if (reason.length > 1000) {
        showToast("Lý do xóa bài viết không được vượt quá 1000 ký tự.", "fa-solid fa-triangle-exclamation");
        return;
    }
    const confirmed = confirm("Bài viết sẽ bị xóa khỏi Diễn đàn và tác giả sẽ nhận thông báo kèm lý do. Tiếp tục?");
    if (!confirmed) return;
    if (btnEl) btnEl.disabled = true;
    try {
        const response = await fetch(`${window.location.origin}/api/admin/posts/${encodeURIComponent(postId)}`, {
            method: 'DELETE',
            headers: {
                'Content-Type': 'application/json',
                'ngrok-skip-browser-warning': 'true'
            },
            body: JSON.stringify({ reason }),
            cache: 'no-store'
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || data.message || "Không thể xóa bài viết.");

        markClientDeleted(deletedForumPostIds, postId);
        markClientDeleted(deletedForumPostIds, cachedForumData.find(post =>
            String(post.origin_report_id) === String(postId)
        )?.id);
        forumFetchSequence++;
        adminReportsFetchSequence++;
        cachedAdminReports = cachedAdminReports.filter(post => post.post_id !== postId && post.id !== postId);
        cachedAdminPosts = cachedAdminPosts.filter(post => post.id !== postId);
        adminPostsOffset = cachedAdminPosts.length;
        cachedForumData = filterDeletedForumPosts(cachedForumData);
        persistForumCache();
        [`admin-report-card-${postId}`, `admin-post-card-${postId}`].forEach(cardId => {
            const card = document.getElementById(cardId);
            if (card) card.remove();
        });
        renderAdminPosts();
        const statCountEl = document.getElementById('adminStatReportedCount');
        if (statCountEl) statCountEl.textContent = cachedAdminReports.length;
        performClientSearchForum(document.getElementById('forumSearchInput')?.value.trim() || "");
        if (document.getElementById('forumModal')?.style.display === 'flex') fetchForumData(true);
        showToast(data.message || "Đã xóa bài viết và gửi thông báo kèm lý do cho tác giả.", "fa-solid fa-trash-can");
    } catch (error) {
        showToast(error.message || "Không thể xóa bài viết.", "fa-solid fa-triangle-exclamation");
    } finally {
        if (btnEl) btnEl.disabled = false;
    }
}

async function adminDismissReport(postId, btnEl) {
    const cardEl = document.getElementById(`admin-report-card-${postId}`);
    if (cardEl) {
        cardEl.style.transition = 'all 0.25s ease';
        cardEl.style.opacity = '0';
        cardEl.style.transform = 'scale(0.96)';
        setTimeout(() => cardEl.remove(), 260);
    }

    cachedAdminReports = cachedAdminReports.filter(p => (p.post_id !== postId && p.id !== postId));
    const statCountEl = document.getElementById('adminStatReportedCount');
    if (statCountEl) statCountEl.textContent = cachedAdminReports.length;

    const targetPost = cachedForumData.find(p => p.id === postId);
    if (targetPost) {
        targetPost.reports_count = 0;
        targetPost.report_reasons = [];
        localStorage.setItem('factai_forum_cache', JSON.stringify(cachedForumData));
    }

    showToast("Đã bỏ qua các báo cáo cho bài viết này!", "fa-solid fa-check-circle");

    try {
        await fetch(`${window.location.origin}/api/admin/reports/${encodeURIComponent(postId)}/dismiss`, {
            method: 'POST',
            headers: { 'ngrok-skip-browser-warning': 'true' }
        });
    } catch(e) {}
}

async function fetchAdminUsersList() {
    const refreshBtn = document.getElementById('btnRefreshAdminUsers');
    await handleAsyncButton(refreshBtn, "Đang tải...", async () => {
        let usersList;
        try {
            const res = await fetch(`${window.location.origin}/api/admin/users`, {
                headers: { 'ngrok-skip-browser-warning': 'true' },
                cache: 'no-store'
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok) throw new Error(data.detail || data.message || "Không thể tải danh sách người dùng.");
            usersList = Array.isArray(data) ? data : (data.users || data.items);
            if (!Array.isArray(usersList)) throw new Error("Dữ liệu người dùng nhận được không đúng định dạng.");
        } catch (error) {
            const tbody = document.getElementById('adminUsersTableBody');
            if (tbody) tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding:28px; color:var(--text-secondary);">${escapeHtml(error.message || "Không thể tải danh sách người dùng.")}</td></tr>`;
            showToast(error.message || "Không thể tải danh sách người dùng.", "fa-solid fa-triangle-exclamation");
            return;
        }

        cachedAdminUsers = usersList;

        const totalUsersEl = document.getElementById('adminStatTotalUsers');
        if (totalUsersEl) totalUsersEl.textContent = usersList.length;

        const bannedUsersEl = document.getElementById('adminStatBannedCount');
        if (bannedUsersEl) bannedUsersEl.textContent = usersList.filter(u => u.is_banned).length;

        renderAdminUsersTable(usersList);
    });
}

function renderAdminUsersTable(users) {
    const tbody = document.getElementById('adminUsersTableBody');
    if (!tbody) return;

    if (!users || users.length === 0) {
        tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; padding:28px; color:var(--text-secondary);">Không tìm thấy tài khoản người dùng nào.</td></tr>`;
        return;
    }

    tbody.innerHTML = users.map(u => {
        const isBanned = !!u.is_banned;
        const isAdmin = !!u.is_admin || u.role === 'ADMIN';
        const roleBadge = isAdmin
            ? `<span style="background:rgba(239,68,68,0.18); color:#ef4444; border:1px solid #ef4444; padding:2px 7px; border-radius:5px; font-weight:800; font-size:0.68rem;">ADMIN</span>`
            : `<span style="background:rgba(6,182,212,0.14); color:var(--accent-cyan); padding:2px 7px; border-radius:5px; font-weight:700; font-size:0.68rem;">MEMBER</span>`;

        const statusBadge = isBanned
            ? `<span class="badge-banned" id="user-badge-${escapeHtml(u.id)}"><i class="fa-solid fa-ban"></i> ĐÃ BỊ CẤM</span>`
            : `<span class="badge-active" id="user-badge-${escapeHtml(u.id)}"><i class="fa-solid fa-circle-check"></i> HOẠT ĐỘNG</span>`;
        const banReason = isBanned && u.ban_reason
            ? `<div style="max-width:220px; margin-top:4px; color:#ef4444; font-size:0.7rem; white-space:normal;">Lý do: ${escapeHtml(u.ban_reason)}</div>`
            : '';

        const actionBtn = isAdmin
            ? `<span style="color:var(--text-secondary); font-size:0.76rem;">Không thể cấm Admin</span>`
            : `<button type="button" class="send-btn ${isBanned ? 'btn-secondary' : 'btn-danger'}" id="user-ban-btn-${escapeHtml(u.id)}" style="padding:5px 10px; font-size:0.74rem; border-radius:6px;" onclick="adminToggleBanUser('${escapeHtml(u.id)}', '${escapeHtml(u.username)}', ${isBanned}, this)">
                <i class="fa-solid ${isBanned ? 'fa-unlock' : 'fa-ban'}"></i> <span>${isBanned ? 'Mở Cấm' : 'Cấm Tài Khoản'}</span>
            </button>`;

        return `
            <tr id="admin-user-row-${escapeHtml(u.id)}">
                <td>
                    <div style="display:flex; align-items:center; gap:8px;">
                        <div class="user-avatar-circle" style="width:30px; height:30px; font-size:0.78rem;">${escapeHtml((u.username || "U").substring(0, 1).toUpperCase())}</div>
                        <div>
                            <strong style="color:var(--text-primary);">${escapeHtml(u.fullname || u.username)}</strong>
                            <div style="font-size:0.72rem; color:var(--text-secondary);">@${escapeHtml(u.username)}</div>
                        </div>
                    </div>
                </td>
                <td>${escapeHtml(u.email || '--')}</td>
                <td style="font-size:0.76rem; color:var(--text-secondary);">${escapeHtml(u.created_at || '--')}</td>
                <td id="user-status-cell-${escapeHtml(u.id)}">${roleBadge} ${statusBadge}${banReason}</td>
                <td style="text-align:right;" id="user-action-cell-${escapeHtml(u.id)}">${actionBtn}</td>
            </tr>
        `;
    }).join('');
}

const debouncedSearchAdminUsers = debounce((inputEl) => {
    const kw = removeVietnameseTones(inputEl.value.trim());
    const filtered = cachedAdminUsers.filter(u => {
        const combined = removeVietnameseTones(`${u.username} ${u.fullname || ''} ${u.email || ''}`);
        return combined.includes(kw);
    });
    renderAdminUsersTable(filtered);
}, 300);

function toggleAdminBanCustomReason(selectEl) {
    const customGroup = document.getElementById('adminBanCustomReasonGroup');
    if (customGroup) {
        customGroup.style.display = selectEl.value === 'CUSTOM' ? 'flex' : 'none';
    }
}

function openAdminBanModal(userId, username, btnEl) {
    pendingBanUserId = userId;
    pendingBanUsername = username;
    pendingBanBtnEl = btnEl;

    document.getElementById('adminBanTargetUsername').textContent = `@${username}`;
    document.getElementById('adminBanReasonSelect').value = "Đăng tải tin giả nguy hại / Sai lệch nghiêm trọng";
    document.getElementById('adminBanCustomReasonGroup').style.display = 'none';
    document.getElementById('adminBanCustomReasonText').value = '';

    document.getElementById('adminBanModal').style.display = 'flex';
}

function closeAdminBanModal() {
    document.getElementById('adminBanModal').style.display = 'none';
    pendingBanUserId = null;
    pendingBanUsername = "";
    pendingBanBtnEl = null;
}

async function submitAdminBanUser() {
    if (!pendingBanUserId) return;
    const selectEl = document.getElementById('adminBanReasonSelect');
    const customText = document.getElementById('adminBanCustomReasonText').value.trim();
    const reason = selectEl.value === 'CUSTOM' ? (customText || "Vi phạm chính sách cộng đồng") : selectEl.value;

    const targetUserId = pendingBanUserId;
    const targetUsername = pendingBanUsername;

    try {
        const response = await fetch(`${window.location.origin}/api/admin/users/${encodeURIComponent(targetUserId)}/ban`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' },
            body: JSON.stringify({ is_banned: true, reason: reason })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || 'Không thể khóa tài khoản.');
        const target = cachedAdminUsers.find(u => u.id === targetUserId);
        if (target) {
            target.is_banned = true;
            target.ban_reason = reason;
        }
        renderAdminUsersTable(cachedAdminUsers);
        const bannedUsersEl = document.getElementById('adminStatBannedCount');
        if (bannedUsersEl) bannedUsersEl.textContent = cachedAdminUsers.filter(u => u.is_banned).length;
        closeAdminBanModal();
        showToast(`Đã khóa tài khoản @${targetUsername}. Lý do đã được gửi đến người dùng.`, "fa-solid fa-user-slash");
    } catch (error) {
        showToast(error.message || 'Không thể khóa tài khoản.', "fa-solid fa-triangle-exclamation");
    }
}

async function adminToggleBanUser(userId, username, currentStatus, btnEl) {
    if (!currentStatus) {
        openAdminBanModal(userId, username, btnEl);
        return;
    }

    const confirmed = confirm(`Bạn có chắc chắn muốn MỞ CẤM tài khoản @${username}?`);
    if (!confirmed) return;

    const target = cachedAdminUsers.find(u => u.id === userId);
    if (target) {
        target.is_banned = false;
    }
    renderAdminUsersTable(cachedAdminUsers);
    const bannedUsersEl = document.getElementById('adminStatBannedCount');
    if (bannedUsersEl) bannedUsersEl.textContent = cachedAdminUsers.filter(u => u.is_banned).length;

    showToast(`Đã mở cấm tài khoản @${username} thành công!`, "fa-solid fa-user-check");

    try {
        await fetch(`${window.location.origin}/api/admin/users/${encodeURIComponent(userId)}/unban`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'ngrok-skip-browser-warning': 'true' }
        });
    } catch (e) {}
}

/* ==============================================================================
   29. DEEP LINKING ROUTER + COPY LINK
   ============================================================================== */
function getReportDeepLinkUrl(reportId) {
    const origin = window.location.origin;
    const pathname = window.location.pathname;
    return `${origin}${pathname}?post_id=${encodeURIComponent(reportId)}`;
}

function copyReportShareLink(reportId, event) {
    if (event) event.stopPropagation();
    const permalink = getReportDeepLinkUrl(reportId);

    if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(permalink).then(() => {
            showToast("Đã sao chép liên kết bài kiểm duyệt!", "fa-solid fa-link");
        }).catch(() => fallbackCopyLink(permalink));
    } else {
        fallbackCopyLink(permalink);
    }
    document.querySelectorAll('.share-popover-menu.open').forEach(m => m.classList.remove('open'));
}

function fallbackCopyLink(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.left = "-9999px";
    document.body.appendChild(ta);
    ta.select();
    try {
        document.execCommand('copy');
        showToast("Đã sao chép liên kết bài kiểm duyệt!", "fa-solid fa-link");
    } catch (err) {
        prompt("Sao chép liên kết bài viết dưới đây:", text);
    }
    document.body.removeChild(ta);
}

async function initDeepLinkingRouter() {
    const urlParams = new URLSearchParams(window.location.search);
    const postId = urlParams.get('post_id') || urlParams.get('report_id');

    if (postId) {
        await openDeepLinkedReport(postId);
        return;
    }

    if (window.location.hash && window.location.hash.includes('/report/')) {
        const parts = window.location.hash.split('/');
        const legacyId = parts[2];
        if (legacyId) {
            await openDeepLinkedReport(legacyId);
        }
    }
}

async function openDeepLinkedReport(reportId) {
    try {
        showToast("Đang tải dữ liệu bài kiểm duyệt...", "fa-solid fa-spinner fa-spin");
        const res = await fetch(`${window.location.origin}/api/forum/${encodeURIComponent(reportId)}`, {
            headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' }
        });

        if (res.ok) {
            const item = await res.json();
            isForumModalDetail = true;
            openReportDetailModalWithItem(item);
            showToast("Đã mở bài thẩm định Diễn đàn!", "fa-solid fa-file-shield");
        } else {
            const histRes = await fetch(`${window.location.origin}/api/history/${encodeURIComponent(reportId)}`, {
                headers: { 'ngrok-skip-browser-warning': 'true', 'Cache-Control': 'no-cache' },
                credentials: 'include'
            });
            if (histRes.ok) {
                const histItem = await histRes.json();
                isForumModalDetail = false;
                openReportDetailModalWithItem(histItem);
                showToast("Đã mở bài thẩm định cá nhân!", "fa-solid fa-file-shield");
            } else {
                const errorData = await histRes.json().catch(() => ({}));
                showToast(
                    errorData.detail || errorData.message ||
                    `Không thể tải báo cáo (HTTP ${histRes.status}).`,
                    "fa-solid fa-triangle-exclamation"
                );
            }
        }
    } catch (err) {
        showToast("Lỗi kết nối khi mở bài viết theo liên kết!", "fa-solid fa-circle-exclamation");
    }
}

/* ==============================================================================
   30. UI NAVIGATION & HERO HELPERS
   ============================================================================== */
function setHeroSample(sampleText) {
    const input = document.getElementById('heroQuickInput');
    if (input) {
        input.value = sampleText;
        input.focus();
    }
}

function submitHeroQuickTry() {
    const quickInput = document.getElementById('heroQuickInput');
    if (!quickInput) return;
    const val = quickInput.value.trim();
    if (!val) {
        showToast("Vui lòng nhập câu hỏi hoặc đường dẫn để kiểm duyệt!", "fa-solid fa-circle-exclamation");
        return;
    }

    if (!currentUser) {
        openAuthModal(() => { submitHeroQuickTry(); });
        return;
    }

    if (isGlobalAILocked) {
        showToast("⚠️ Hệ thống đang xử lý 1 yêu cầu kiểm duyệt. Vui lòng chờ hoàn tất!", "fa-solid fa-hourglass-half");
        return;
    }

    const mainInput = document.getElementById('userInput');
    if (mainInput) {
        mainInput.value = val;
    }
    quickInput.value = '';
    send();
}

function showPoster() {
    closeMobileSidebar();
    document.body.classList.add('poster-mode');
    document.getElementById('digitalPoster').style.display = 'flex';
    document.getElementById('messagesContainer').style.display = 'none';
    document.getElementById('inputContainer').style.display = 'none';
    document.getElementById('chatSessionsBar').style.display = 'none';
    const headerTitle = document.getElementById('headerTitleText');
    if (headerTitle) headerTitle.textContent = "Nền Tảng Thẩm Định Dữ Liệu Đa Phương Thức";
    setActiveNavItem('nav-poster');
    window.dispatchEvent(new Event('factai:home-shown'));
}

function showDemo() {
    document.body.classList.remove('poster-mode');
    document.getElementById('digitalPoster').style.display = 'none';
    document.getElementById('messagesContainer').style.display = 'flex';
    document.getElementById('inputContainer').style.display = 'block';
    document.getElementById('chatSessionsBar').style.display = 'flex';
    const headerTitle = document.getElementById('headerTitleText');
    if (headerTitle) headerTitle.textContent = "FactAI Multimodal Workspace";
    setActiveNavItem('nav-demo');
    renderChatSessionsTabs();
    const input = document.getElementById('userInput');
    if (input && window.innerWidth > 768 && currentUser && !isGlobalAILocked) input.focus();
}

function setActiveNavItem(id) {
    document.querySelectorAll('.nav-list .nav-item').forEach(el => el.classList.remove('active'));
    const target = document.getElementById(id);
    if (target) target.classList.add('active');
}

function navigateToHome() {
    showPoster();
}

function openInstruction() { document.getElementById('instructionModal').style.display = 'flex'; }
function closeInstruction() {
    document.getElementById('instructionModal').style.display = 'none';
    document.querySelectorAll('#instructionModal video').forEach(video => video.pause());
}

let guidedTourSteps = [];
let activeGuidedTour = null;

const guidedTourParts = {
    1: 'TỔNG QUAN & THANH ĐẦU TRANG',
    2: 'TRANG CHỦ — THỬ NHANH',
    3: 'THANH ĐIỀU HƯỚNG DỌC',
    4: 'BÀN LÀM VIỆC KIỂM DUYỆT',
    5: 'DIỄN ĐÀN CỘNG ĐỒNG',
    6: 'LỊCH SỬ, CẤU HÌNH & TÀI KHOẢN'
};

function buildGuidedTourSteps() {
    const steps = [];
    const add = (part, title, target, text, scene, options = {}) => {
        steps.push({ part, partName: guidedTourParts[part], title, target, text, scene, ...options });
    };
    add(1, 'Tổng quan FactAI Shield', '#headerTitleText', 'FactAI Shield hỗ trợ kiểm chứng tuyên bố bằng cách đối chiếu nguồn web và phân tích dữ liệu đa phương thức; kết quả AI cần được kiểm tra lại.', 'workspace');
    add(1, 'Logo FactAI Shield', '.header-left .brand-logo', 'Logo đưa bạn về Trang chủ.', 'workspace');
    add(1, 'Đóng / Mở Sidebar', '.sidebar-toggle-desktop', 'Nút này thu gọn hoặc mở rộng thanh điều hướng trên màn hình desktop.', 'workspace', { requiresDesktop: true });
    add(1, currentUser ? 'Hộp thư trên Topbar' : 'Đăng nhập / Đăng ký', currentUser ? '#topbarInboxButton' : '#topbarAuthActions', currentUser ? 'Mở hộp thư thông báo từ thanh đầu trang.' : 'Mở biểu mẫu đăng nhập hoặc đăng ký để sử dụng các chức năng tài khoản.', 'workspace', currentUser ? { requiresAuth: true } : {});
    if (currentUser?.is_admin || isAdminMode) {
        add(1, 'Quyền quản trị', '#adminHeaderBadge', 'Khu vực trạng thái quản trị chỉ xuất hiện với tài khoản có quyền tương ứng.', 'workspace', { requiresAdmin: true });
    }
    add(1, 'Giao diện Sáng / Tối', '.topbar-theme-btn', 'Chuyển đổi chủ đề màu; tour không kích hoạt thao tác thật.', 'workspace');

    add(2, 'Thanh nhập kiểm duyệt nhanh', '#heroQuickInput', 'Nhập một tuyên bố hoặc URL để bắt đầu từ Trang chủ; tour không gửi nội dung.', 'poster');
    add(2, 'Gửi kiểm duyệt nhanh', '#heroQuickSubmitBtn', 'Nút gửi nhanh sẽ đưa nội dung đến luồng kiểm duyệt.', 'poster');
    add(2, 'Các chip gợi ý mẫu', '.studio-chips-row', 'Chọn một gợi ý để điền nhanh nội dung mẫu vào ô kiểm duyệt.', 'poster');
    add(2, 'Mở Bàn làm việc Workspace', '#btnOpenWorkspace', 'Chuyển từ Trang chủ sang giao diện kiểm duyệt đầy đủ.', 'poster');

    const sidebarScene = 'sidebar-mobile';
    add(3, 'Tổng quan thanh điều hướng', '#taskbar .brand-header', 'Sidebar tập hợp các khu vực chính. Trên điện thoại, tour mở thanh này và giữ lớp phủ ở trạng thái không che mục tiêu.', sidebarScene);
    add(3, 'Trang Chủ', '#nav-poster', 'Quay về Trang chủ và các công cụ thử nhanh.', sidebarScene);
    add(3, 'Diễn đàn cộng đồng', '#nav-forum', 'Mở khu vực bài viết, biểu quyết và thảo luận cộng đồng.', sidebarScene);
    add(3, 'Kiểm duyệt dữ liệu', '#nav-demo', 'Mở Workspace để nhập tuyên bố, URL và tệp cần kiểm tra.', sidebarScene);
    add(3, 'Lịch sử kiểm duyệt', '#nav-history', 'Mở các báo cáo đã lưu trong tài khoản.', sidebarScene, { requiresAuth: true });
    add(3, 'Quản trị Admin', '#nav-admin', 'Mục quản trị chỉ khả dụng với tài khoản có quyền phù hợp.', sidebarScene, { requiresAdmin: true });
    add(3, 'Hướng dẫn sử dụng', '.nav-list .nav-item:nth-child(6)', 'Mở tài liệu hướng dẫn sử dụng trong ứng dụng.', sidebarScene);
    add(3, 'Cấu hình hệ thống', '#nav-settings', 'Mở cài đặt model, khóa API, Exa và giới hạn xử lý.', sidebarScene);
    add(3, 'Hồ sơ / Đăng nhập', '#sidebarUserSection', 'Khu vực dưới cùng để đăng nhập hoặc xem thông tin tài khoản.', sidebarScene);

    add(4, 'Tổng quan Bàn làm việc', '#chatSessionsBar', 'Workspace tách biệt với Trang chủ; tại đây bạn quản lý phiên và theo dõi báo cáo kiểm chứng.', 'workspace');
    add(4, 'Thanh quản lý đa phiên', '#chatSessionsBar', 'Chọn một phiên kiểm duyệt để xem lại nội dung riêng của phiên đó.', 'workspace');
    add(4, 'Tạo phiên mới', '.session-add-btn', 'Tạo phiên làm việc mới mà không xóa các phiên hiện có.', 'workspace');
    add(4, 'Báo cáo, nhãn, điểm và nguồn', '#messagesContainer', 'Kết quả, nhãn kết luận, điểm tin cậy và các nguồn trích dẫn xuất hiện trong vùng này.', 'workspace');
    add(4, 'Đính kèm ảnh, video, âm thanh hoặc tài liệu', '#inputContainer .input-actions .icon-btn:first-child', 'Chọn tệp ảnh, video, âm thanh, PDF/Word/Excel và các định dạng backend hỗ trợ.', 'workspace');
    add(4, 'Chụp ảnh bằng Camera', '#inputContainer .input-actions .icon-btn:nth-child(2)', 'Chụp ảnh trực tiếp nếu trình duyệt cho phép truy cập camera.', 'workspace');
    add(4, 'Thêm ngữ cảnh đối chiếu', '#toggleUploadedContextBtn', 'Mở cửa sổ riêng để nhập văn bản, URL, dán ảnh, chụp camera hoặc tải tài liệu/media làm ngữ cảnh. Thẻ Context sẽ hiện phía trên khung prompt để xem và chỉnh sửa nhanh. Tệp trong Context luôn tách khỏi prompt và tệp người dùng cần kiểm chứng; cả hai nhóm có thể gửi cùng lúc. Bước 1 kiểm tra độ tin cậy của Context bằng Exa Agent và AI; nếu kết luận SAI thì dừng. Nếu ĐÚNG, ĐÚNG MỘT PHẦN hoặc CHƯA THỂ XÁC ĐỊNH, bước 2 chỉ dùng AI đối chiếu prompt với Context, không chạy Exa cho prompt. Tour không mở modal hay gửi nội dung thật.', 'workspace');
    add(4, 'Số ký tự và giới hạn của tệp', '#previews', 'Sau khi đính kèm tài liệu, xem số ký tự/số từ ngay dưới thẻ tệp. Nếu vượt cấu hình, cảnh báo cho biết giới hạn và gợi ý tăng Giới Hạn từ tệp hoặc rút gọn tài liệu.', 'workspace');
    add(4, 'Nhập câu hỏi, URL hoặc dán ảnh', '#userInput', 'Nhập câu hỏi kiểm chứng, dán URL hoặc dùng Ctrl+V để dán ảnh.', 'workspace');
    add(4, 'Kiểm Duyệt / Dừng tạo', '#sendActionBtn', 'Bắt đầu kiểm duyệt; khi tác vụ đang chạy, nút này chuyển sang dừng tạo.', 'workspace');

    add(5, 'Tổng quan Diễn đàn cộng đồng', '#forumModal', 'Xem bài viết kiểm chứng do cộng đồng chia sẻ, cùng các thao tác tương tác và tạo bài mới.', 'modal:forumModal');
    add(5, 'Tìm kiếm bài viết', '#forumSearchInput', 'Lọc bài đăng theo từ khóa.', 'modal:forumModal');
    add(5, 'Bộ lọc bốn nhãn', '#forumFilterBar', 'Lọc theo ĐÚNG, SAI, ĐÚNG MỘT PHẦN hoặc CHƯA THỂ XÁC ĐỊNH.', 'modal:forumModal');
    add(5, 'Danh sách bài viết và tương tác', '#forumListContainer', 'Mở chi tiết báo cáo, biểu quyết Đồng ý / Không đồng ý, bình luận kèm tệp hoặc báo cáo vi phạm.', 'modal:forumModal');
    add(5, 'Khung tạo bài viết mới', '#directForumPostCard', 'Nhập nội dung, dán ảnh bằng Ctrl+V hoặc đính kèm tệp trước khi đăng.', 'modal:forumModal');
    add(5, 'Đính kèm tệp cho bài viết', '#directForumPostCard .forum-post-actions .icon-btn', 'Đính kèm hình ảnh, video, âm thanh hoặc tài liệu cho bài đăng.', 'modal:forumModal');
    add(5, 'Đăng Bài', '#directForumSubmitBtn', 'Nút đăng bài; các thao tác dữ liệu thật bị khóa trong Guided Tour.', 'modal:forumModal');
    add(5, 'Đóng Diễn đàn', '#forumModal .modal-header .fa-xmark', 'Chuyển sang phần tiếp theo sẽ đóng Diễn đàn.', 'modal:forumModal');

    add(6, 'Tổng quan Lịch sử kiểm duyệt', '#historyModal', 'Tìm và quản lý các báo cáo đã lưu trong tài khoản.', 'modal:historyModal', { requiresAuth: true });
    add(6, 'Tìm kiếm lịch sử', '#historySearchInput', 'Tìm báo cáo theo nội dung.', 'modal:historyModal', { requiresAuth: true });
    add(6, 'Bộ lọc bốn nhãn', '#historyFilterBar', 'Lọc lịch sử theo nhãn kết luận.', 'modal:historyModal', { requiresAuth: true });
    add(6, 'Thẻ lịch sử và thao tác báo cáo', '#historyListContainer', 'Mở chi tiết, đưa báo cáo trở lại Workspace, chia sẻ lên Diễn đàn hoặc xóa từng bản ghi.', 'modal:historyModal', { requiresAuth: true });
    add(6, 'Xóa Tất Cả', '#btnClearAllHistory', 'Xóa toàn bộ lịch sử là thao tác không thể khôi phục; thao tác thật bị khóa trong tour.', 'modal:historyModal', { requiresAuth: true });
    add(6, 'Đóng Lịch sử', '#historyModal .modal-header .fa-xmark', 'Chuyển sang Cấu hình hệ thống sẽ đóng Lịch sử.', 'modal:historyModal', { requiresAuth: true });

    add(6, 'Tổng quan Cấu hình hệ thống', '#settingsModal', currentUser ? 'Xem cấu hình hệ thống theo thứ tự từ tổng quan đến từng tab.' : 'Khách có thể xem trước giao diện Cài đặt; cần đăng nhập để lưu cấu hình.', 'modal:settingsModal', { settingsTab: 'tab-general' });
    add(6, 'Tab Mô Hình & Key', '#tabBtnGeneral', 'Chọn model AI, quản lý OpenRouter API Key và xem/chỉnh System Prompt.', 'modal:settingsModal', { settingsTab: 'tab-general' });
    add(6, 'Model AI', '#cfgModel', 'Chọn mô hình được dùng cho lập kế hoạch và tổng hợp.', 'modal:settingsModal', { settingsTab: 'tab-general' });
    add(6, 'OpenRouter API Key & System Prompt', '#cfgOpenRouterApiKey', 'Khóa được mã hóa khi lưu; System Prompt điều chỉnh hướng dẫn tổng hợp.', 'modal:settingsModal', { settingsTab: 'tab-general' });
    add(6, 'Tab Exa Agent', '#tabBtnExaSearch', 'Cấu hình Exa API Key, mức effort, thời gian chờ, trần chi phí, giới hạn nguồn và domain.', 'modal:settingsModal', { settingsTab: 'tab-exa-search' });
    add(6, 'Exa API Key và Agent Effort', '#cfgExaAgentEffort', 'Chọn effort từ minimal đến xhigh hoặc auto; mức sâu hơn có thể tăng thời gian và chi phí.', 'modal:settingsModal', { settingsTab: 'tab-exa-search' });
    add(6, 'Thời gian chờ và chi phí Exa Agent', '#cfgExaAgentTimeoutSeconds', 'Đặt timeout từ 15–900 giây và trần chi phí từ 1–100 USD khi effort là auto.', 'modal:settingsModal', { settingsTab: 'tab-exa-search' });
    add(6, 'Số nguồn và tên miền', '#cfgExaMaxResults', 'Giới hạn 1–20 citations, chọn tên miền ưu tiên hoặc loại trừ; mặc định chặn các nền tảng mạng xã hội.', 'modal:settingsModal', { settingsTab: 'tab-exa-search' });
    add(6, 'Tên miền ưu tiên / loại trừ', '#cfgExaIncludeDomains', 'Tên miền ưu tiên và loại trừ nhận danh sách phân tách bằng dấu phẩy. Xóa trắng danh sách loại trừ để bỏ lọc.', 'modal:settingsModal', { settingsTab: 'tab-exa-search' });
    add(6, 'Tab Giới Hạn & Quota', '#tabBtnQuota', 'Xem giới hạn prompt, URL, số lượng tệp và số từ tối đa được đọc trong từng tệp.', 'modal:settingsModal', { settingsTab: 'tab-quota' });
    add(6, 'Giới hạn prompt, tệp và URL', '#cfgMaxPromptWords', 'Điều chỉnh số từ tối đa cho prompt/URL và số lượng tệp có thể gửi.', 'modal:settingsModal', { settingsTab: 'tab-quota' });
    add(6, 'Giới hạn từ tệp đọc tối đa', '#cfgMaxFileWords', 'Đặt số từ tối đa được đọc từ mỗi tài liệu; dòng bên dưới ước tính tương đương ký tự. Workspace hiển thị số ký tự thực tế dưới thẻ tệp và cảnh báo khi vượt giới hạn.', 'modal:settingsModal', { settingsTab: 'tab-quota' });
    add(6, 'Khôi phục mặc định và Lưu Cấu Hình', '#settingsModal .modal-footer', 'Khôi phục mặc định gốc hoặc lưu cấu hình. Các thao tác thật bị khóa trong tour.', 'modal:settingsModal', { settingsTab: 'tab-quota' });
    add(6, 'Đóng Cài đặt', '#settingsModal .modal-header .fa-xmark', 'Chuyển sang phần tiếp theo sẽ đóng Cài đặt.', 'modal:settingsModal', { settingsTab: 'tab-quota' });

    if (currentUser) {
        add(6, 'Quản lý tài khoản', '#accountModal', 'Xem thông tin hồ sơ và các tùy chọn bảo mật tài khoản.', 'modal:accountModal', { requiresAuth: true });
        add(6, 'Tổng quan Hộp thư thông báo', '#inboxModal', 'Tìm kiếm, lọc theo ngày và quản lý thông báo tài khoản.', 'modal:inboxModal', { requiresAuth: true });
        add(6, 'Tìm kiếm và lọc theo ngày', '#inboxKeyword', 'Lọc thông báo theo từ khóa và khoảng ngày nhận.', 'modal:inboxModal', { requiresAuth: true });
        add(6, 'Danh sách và xóa thông báo', '#inboxNotificationList', 'Mở thông báo liên quan hoặc xóa từng thông báo; thao tác thật bị khóa trong tour.', 'modal:inboxModal', { requiresAuth: true });
        add(6, 'Đóng Hộp thư', '#inboxModal .modal-header button', 'Kết thúc phần Hộp thư.', 'modal:inboxModal', { requiresAuth: true });
    } else {
        add(6, 'Xác thực tài khoản', '#authModal', 'Đăng nhập hoặc đăng ký để lưu cấu hình, lịch sử và dùng các tính năng cá nhân.', 'modal:authModal');
        add(6, 'Đăng nhập / Đăng ký', '#tabBtnLogin', 'Chọn Đăng nhập hoặc Đăng ký trong biểu mẫu xác thực.', 'modal:authModal');
    }
    if (currentUser?.is_admin || isAdminMode) {
        add(6, 'Bảng điều khiển Admin', '#adminModal', 'Khu vực quản trị chỉ xuất hiện khi tài khoản có quyền Admin.', 'modal:adminModal', { requiresAdmin: true });
    }

    return steps.filter(step => {
        if (step.requiresAuth && !currentUser) return false;
        if (step.requiresAdmin && !(currentUser?.is_admin || isAdminMode)) return false;
        if (step.requiresDesktop && (window.visualViewport?.width || window.innerWidth) <= 768) return false;
        const target = step.target ? document.querySelector(step.target) : null;
        if (!target || target.hidden || target.getAttribute('aria-hidden') === 'true') return false;
        for (let node = target; node && node !== document.body; node = node.parentElement) {
            if (node.hidden || node.getAttribute('aria-hidden') === 'true') return false;
            if (getComputedStyle(node).display === 'none') {
                const modalScene = step.scene.startsWith('modal:') ? step.scene.slice(6) : '';
                if (node.classList.contains('modal-overlay') && node.id === modalScene) continue;
                if (node.classList.contains('tab-content') && node.id === step.settingsTab) continue;
                if (node.id === 'nav-admin' && getComputedStyle(node).display === 'none') return false;
                if (step.scene === 'sidebar-mobile' && node.closest('#taskbar')) continue;
                return false;
            }
        }
        return true;
    });
}

function isGuidedTourControl(event) {
    return event.target instanceof Element
        && Boolean(event.target.closest('.guided-tour-controls, .guided-tour-links'));
}

function blockGuidedTourInteraction(event) {
    if (!activeGuidedTour || isGuidedTourControl(event)) return;
    event.preventDefault();
    event.stopPropagation();
    event.stopImmediatePropagation();
}

function addGuidedTourExampleReply() {
    if (document.getElementById('guidedTourFakeReply')) return;
    const messages = document.getElementById('messagesContainer');
    if (!messages || messages.querySelector('.message')) return;
    const reply = document.createElement('div');
    reply.className = 'message bot-msg';
    reply.id = 'guidedTourFakeReply';
    const bubble = document.createElement('div');
    bubble.className = 'bubble markdown-body';
    bubble.innerHTML = '<strong>Phản hồi minh họa — không phải kết quả kiểm chứng</strong><p>Thẻ này chỉ minh họa vị trí kết quả và trích dẫn nguồn.</p>';
    reply.appendChild(bubble);
    messages.appendChild(reply);
}

function applyTourScene(sceneName) {
    const poster = document.getElementById('digitalPoster');
    const messages = document.getElementById('messagesContainer');
    const input = document.getElementById('inputContainer');
    const sessions = document.getElementById('chatSessionsBar');
    const overlay = document.getElementById('sidebarOverlay');
    const taskbar = document.getElementById('taskbar');
    const isMobile = (window.visualViewport?.width || window.innerWidth) <= 768;
    const modalId = sceneName.startsWith('modal:') ? sceneName.slice(6) : '';

    document.querySelectorAll('.modal-overlay').forEach(modal => {
        modal.style.display = modal.id === modalId ? 'flex' : 'none';
    });
    const isPoster = sceneName === 'poster';
    const isSidebar = sceneName === 'sidebar-mobile' && isMobile;
    if (sceneName === 'modal:accountModal' && currentUser) {
        renderAvatarElement(document.getElementById('accModalAvatar'), currentUser);
        document.getElementById('accModalUsername').textContent = currentUser.fullname
            ? `${currentUser.fullname} (@${currentUser.username})`
            : `@${currentUser.username}`;
        document.getElementById('accModalEmail').textContent = currentUser.email || '';
        document.getElementById('accModalCreated').textContent =
            `Ngày tạo: ${currentUser.created_at || 'Mới khởi tạo'}`;
    }
    document.body.classList.toggle('poster-mode', isPoster);
    if (sceneName === 'poster') {
        poster.style.display = 'flex';
        messages.style.display = 'none';
        input.style.display = 'none';
        sessions.style.display = 'none';
        setActiveNavItem('nav-poster');
    } else {
        poster.style.display = 'none';
        messages.style.display = 'flex';
        input.style.display = modalId ? 'none' : 'block';
        sessions.style.display = modalId ? 'none' : 'flex';
        const modalNav = {
            forumModal: 'nav-forum',
            historyModal: 'nav-history',
            settingsModal: 'nav-settings',
            adminModal: 'nav-admin'
        };
        if (modalNav[modalId]) setActiveNavItem(modalNav[modalId]);
        else if (!modalId) setActiveNavItem('nav-demo');
        if (!modalId) addGuidedTourExampleReply();
    }
    if (taskbar) {
        if (activeGuidedTour) taskbar.style.transition = 'none';
        taskbar.classList.toggle('mobile-open', isSidebar);
    }
    if (overlay) {
        overlay.classList.remove('active');
        overlay.style.display = 'none';
    }

    if (activeGuidedTour) activeGuidedTour.activeScene = sceneName;
}

function scheduleGuidedTourPosition() {
    if (!activeGuidedTour || activeGuidedTour.positionFrame) return;
    const tour = activeGuidedTour;
    const renderGeneration = tour.renderGeneration;
    activeGuidedTour.positionFrame = requestAnimationFrame(() => {
        if (activeGuidedTour !== tour) return;
        tour.positionFrame = 0;
        if (tour.renderGeneration !== renderGeneration) return;
        positionGuidedTourSpotlight();
        tour.positionReady = true;
        tour.layer.style.visibility = 'visible';
    });
}

function tourViewport() {
    const viewport = window.visualViewport;
    return {
        width: viewport?.width || window.innerWidth,
        height: viewport?.height || window.innerHeight,
        offsetTop: viewport?.offsetTop || 0
    };
}

function scrollParentToTarget(target, card) {
    const { width, height, offsetTop } = tourViewport();
    const targetRect = target.getBoundingClientRect();
    const viewportBottom = offsetTop + height;
    if (targetRect.top >= offsetTop
        && targetRect.bottom <= viewportBottom
        && targetRect.left >= 0
        && targetRect.right <= width) return;

    const parents = [];
    for (let parent = target.parentElement; parent; parent = parent.parentElement) {
        const style = getComputedStyle(parent);
        const canScrollY = /(auto|scroll|overlay)/.test(style.overflowY)
            && parent.scrollHeight > parent.clientHeight + 1;
        const canScrollX = /(auto|scroll|overlay)/.test(style.overflowX)
            && parent.scrollWidth > parent.clientWidth + 1;
        if (canScrollY || canScrollX || parent === document.scrollingElement) {
            const isRoot = parent === document.scrollingElement;
            parents.push({
                element: parent,
                canScrollY,
                canScrollX,
                containerRect: isRoot
                    ? { top: offsetTop, bottom: viewportBottom, left: 0, right: width }
                    : parent.getBoundingClientRect(),
                scrollTop: parent.scrollTop,
                scrollLeft: parent.scrollLeft,
                isRoot,
            });
        }
    }

    const cardHeight = Math.min(card.getBoundingClientRect().height || 220, height - 24);
    for (const parent of parents) {
        const { element, canScrollY, canScrollX, containerRect, isRoot } = parent;
        const containerTop = Math.max(containerRect.top, offsetTop);
        const containerBottom = Math.min(containerRect.bottom, viewportBottom);
        const room = Math.max(0, containerBottom - containerTop - targetRect.height - 24);
        const reserve = Math.min(cardHeight + 12, room / 2);
        const safeTop = containerTop + reserve + 12;
        const safeBottom = containerBottom - reserve - 12;
        let scrollTop = parent.scrollTop;
        let scrollLeft = parent.scrollLeft;

        if ((canScrollY || isRoot) && targetRect.height <= safeBottom - safeTop) {
            if (targetRect.top < safeTop) {
                scrollTop -= safeTop - targetRect.top;
            } else if (targetRect.bottom > safeBottom) {
                scrollTop += targetRect.bottom - safeBottom;
            }
        } else if ((canScrollY || isRoot) && targetRect.top < containerTop + 12) {
            scrollTop -= containerTop + 12 - targetRect.top;
        }

        if (canScrollX && targetRect.width <= containerRect.right - containerRect.left - 24) {
            if (targetRect.left < containerRect.left + 12) {
                scrollLeft -= containerRect.left + 12 - targetRect.left;
            } else if (targetRect.right > containerRect.right - 12) {
                scrollLeft += targetRect.right - (containerRect.right - 12);
            }
        }
        parent.nextScroll = { top: scrollTop, left: scrollLeft };
    }

    for (const parent of parents) {
        if (parent.nextScroll
            && (parent.nextScroll.top !== parent.scrollTop
                || parent.nextScroll.left !== parent.scrollLeft)) {
            parent.element.scrollTo({
                ...parent.nextScroll,
                behavior: 'instant',
            });
        }
    }
}

function positionGuidedTourSpotlight() {
    if (!activeGuidedTour) return;
    const tour = activeGuidedTour;
    const step = tour.steps[tour.index];
    const target = step.target ? document.querySelector(step.target) : null;
    const { width: vw, height: vh, offsetTop } = tourViewport();
    const targetRect = target?.getBoundingClientRect();
    const cardRect = tour.card.getBoundingClientRect();
    if (!target) {
        tour.layer.classList.add('is-unfocused');
        tour.spotlight.style.display = 'none';
        tour.shades.forEach(shade => { shade.style.display = 'none'; });
        tour.card.style.left = `${Math.max(10, (vw - cardRect.width) / 2)}px`;
        tour.card.style.top = `${offsetTop + 10}px`;
        tour.firstPositioned = true;
        return;
    }
    if (targetRect.width <= 0 || targetRect.height <= 0) {
        tour.layer.classList.add('is-unfocused');
        tour.spotlight.style.display = 'none';
        tour.shades.forEach(shade => { shade.style.display = 'none'; });
        tour.firstPositioned = true;
        return;
    }

    tour.layer.classList.remove('is-unfocused');
    const pad = 5;
    const left = Math.max(4, Math.min(vw - 4, targetRect.left - pad));
    const top = Math.max(offsetTop + 4, Math.min(offsetTop + vh - 4, targetRect.top - pad));
    const right = Math.max(left, Math.min(vw - 4, targetRect.right + pad));
    const bottom = Math.max(top, Math.min(offsetTop + vh - 4, targetRect.bottom + pad));
    const placeShade = (shade, x, y, shadeWidth, shadeHeight) => {
        shade.style.display = shadeWidth > 0 && shadeHeight > 0 ? 'block' : 'none';
        shade.style.width = `${Math.max(0, shadeWidth)}px`;
        shade.style.height = `${Math.max(0, shadeHeight)}px`;
        shade.style.transform = `translate3d(${x}px, ${y}px, 0)`;
    };
    placeShade(tour.shades[0], 0, 0, vw, top);
    placeShade(tour.shades[1], 0, top, left, bottom - top);
    placeShade(tour.shades[2], right, top, vw - right, bottom - top);
    placeShade(tour.shades[3], 0, bottom, vw, offsetTop + vh - bottom);
    tour.spotlight.style.display = 'block';
    tour.spotlight.style.left = `${left}px`;
    tour.spotlight.style.top = `${top}px`;
    tour.spotlight.style.width = `${right - left}px`;
    tour.spotlight.style.height = `${bottom - top}px`;

    const cardW = cardRect.width;
    const cardH = cardRect.height;
    const spaceBelow = vh - targetRect.bottom - 16;
    const spaceAbove = targetRect.top - 16;
    const isLargeModal = target.classList.contains('modal-overlay')
        || (targetRect.width >= vw * 0.8 && targetRect.height >= vh * 0.75);
    const placeBelow = spaceBelow >= cardH + 12 || spaceBelow >= spaceAbove;
    let desiredTop = placeBelow
        ? (spaceBelow >= cardH + 12 ? targetRect.bottom + 12 : offsetTop + vh - cardH - 12)
        : targetRect.top - cardH - 12;
    if (isLargeModal && spaceBelow < cardH + 12 && spaceAbove < cardH + 12) {
        desiredTop = targetRect.top + targetRect.height / 2 > offsetTop + vh / 2
            ? offsetTop + 12
            : offsetTop + vh - cardH - 12;
    }
    const maxTop = Math.max(offsetTop + 10, vh - cardH - 10);
    const topPosition = Math.max(offsetTop + 10, Math.min(maxTop, desiredTop));
    const desiredLeft = (targetRect.left + targetRect.right - cardW) / 2;
    const leftPosition = Math.max(10, Math.min(Math.max(10, vw - cardW - 10), desiredLeft));
    tour.card.style.top = `${topPosition}px`;
    tour.card.style.left = `${leftPosition}px`;
    tour.firstPositioned = true;
}

function renderGuidedTourStep() {
    if (!activeGuidedTour) return;
    const tour = activeGuidedTour;
    const step = tour.steps[tour.index];
    const renderGeneration = ++tour.renderGeneration;
    if (tour.positionFrame) {
        cancelAnimationFrame(tour.positionFrame);
        tour.positionFrame = 0;
    }
    tour.positionReady = false;
    tour.layer.style.visibility = 'hidden';
    tour.positionedTargetNodes?.forEach(node => node.classList.remove('guided-tour-stable-target'));
    tour.positionedTargetNodes = [];
    applyTourScene(step.scene);
    if (step.settingsTab) {
        const tabButton = {
            'tab-general': 'tabBtnGeneral',
            'tab-exa-search': 'tabBtnExaSearch',
            'tab-quota': 'tabBtnQuota'
        }[step.settingsTab];
        switchTab(step.settingsTab, document.getElementById(tabButton));
    }
    tour.part.textContent = `PHẦN ${step.part}/6 · ${step.partName}`;
    tour.count.textContent = `BƯỚC ${tour.index + 1} / ${tour.steps.length}`;
    tour.title.textContent = step.title;
    tour.description.textContent = step.text;
    tour.progress.style.width = `${((tour.index + 1) / tour.steps.length) * 100}%`;
    tour.previous.disabled = tour.index === 0;
    tour.next.textContent = tour.index === tour.steps.length - 1 ? 'Hoàn tất' : 'Tiếp';
    const target = step.target ? document.querySelector(step.target) : null;
    if (target) {
        for (let node = target; node && node !== document.body; node = node.parentElement) {
            node.classList.add('guided-tour-stable-target');
            tour.positionedTargetNodes.push(node);
        }
        tour.positionFrame = requestAnimationFrame(() => {
            tour.positionFrame = 0;
            if (activeGuidedTour === tour && tour.renderGeneration === renderGeneration) {
                scrollParentToTarget(target, tour.card);
                scheduleGuidedTourPosition();
            }
        });
    } else {
        tour.positionFrame = requestAnimationFrame(() => {
            tour.positionFrame = 0;
            if (activeGuidedTour === tour && tour.renderGeneration === renderGeneration) {
                scheduleGuidedTourPosition();
            }
        });
    }
}

function scheduleGuidedTourStepRender() {
    if (!activeGuidedTour || activeGuidedTour.renderFrame) return;
    const tour = activeGuidedTour;
    if (tour.positionFrame) {
        cancelAnimationFrame(tour.positionFrame);
        tour.positionFrame = 0;
    }
    tour.layer.style.visibility = 'hidden';
    tour.renderFrame = requestAnimationFrame(() => {
        tour.renderFrame = 0;
        if (activeGuidedTour === tour) renderGuidedTourStep();
    });
}

function getGuidedTourScrollSnapshot(steps) {
    const scrollableCandidates = new Set([document.scrollingElement]);
    steps.forEach(step => {
        let target = step.target ? document.querySelector(step.target) : null;
        while (target && target !== document.body) {
            scrollableCandidates.add(target);
            target = target.parentElement;
        }
    });
    return [...scrollableCandidates]
        .filter(element => element instanceof Element)
        .map(element => [element, element.scrollTop, element.scrollLeft]);
}

function startGuidedTour() {
    if (activeGuidedTour) return;
    guidedTourSteps = buildGuidedTourSteps();
    if (!guidedTourSteps.length) return;
    const snapshot = {
        bodyClass: document.body.className,
        scrollInstant: document.documentElement.classList.contains('guided-tour-scroll-instant'),
        modalDisplays: Object.fromEntries(
        [...document.querySelectorAll('.modal-overlay')].map(modal => [modal.id, modal.style.display])
        ),
        poster: document.getElementById('digitalPoster').style.display,
        messages: document.getElementById('messagesContainer').style.display,
        input: document.getElementById('inputContainer').style.display,
        sessions: document.getElementById('chatSessionsBar').style.display,
        activeNav: document.querySelector('.nav-list .nav-item.active')?.id,
        taskbarClass: document.getElementById('taskbar').className,
        taskbarTransition: document.getElementById('taskbar').style.transition,
        overlayClass: document.getElementById('sidebarOverlay')?.className || '',
        overlayDisplay: document.getElementById('sidebarOverlay')?.style.display || '',
        settingsTab: document.querySelector('#settingsModal .tab-content.active')?.id,
        settingsButton: document.querySelector('#settingsModal .tab-btn.active')?.id,
        accountAvatar: document.getElementById('accModalAvatar')?.cloneNode(true),
        accountText: ['accModalUsername', 'accModalEmail', 'accModalCreated'].map(id => {
            const element = document.getElementById(id);
            return [element, element?.textContent || ''];
        }),
        windowScroll: { x: window.scrollX, y: window.scrollY },
        scrollPositions: getGuidedTourScrollSnapshot(guidedTourSteps),
        formValues: [...document.querySelectorAll('input, textarea, select')]
            .map(element => [element, element.value, element.checked])
    };
    closeInstruction();
    document.documentElement.classList.add('guided-tour-scroll-instant');
    document.body.classList.add('guided-tour-active');
    window.dispatchEvent(new Event('factai:guided-tour-start'));
    const layer = document.createElement('div');
    layer.className = 'guided-tour-layer is-unfocused';
    layer.setAttribute('role', 'presentation');
    const spotlight = document.createElement('div');
    spotlight.className = 'guided-tour-spotlight';
    spotlight.setAttribute('aria-hidden', 'true');
    const shades = Array.from({ length: 4 }, () => {
        const shade = document.createElement('div');
        shade.className = 'guided-tour-shade';
        shade.setAttribute('aria-hidden', 'true');
        return shade;
    });
    const card = document.createElement('section');
    card.className = 'guided-tour-card';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-label', 'Hướng dẫn tương tác FactAI Shield');
    card.style.top = `${tourViewport().offsetTop + 10}px`;
    card.innerHTML = '<div class="guided-tour-progress" aria-hidden="true"><span></span></div><div class="guided-tour-part"></div><div class="guided-tour-count"></div><h2 class="guided-tour-title"></h2><p class="guided-tour-description"></p><div class="guided-tour-controls"><button type="button" class="guided-tour-exit">Thoát</button><button type="button" class="guided-tour-previous">Trước</button><button type="button" class="guided-tour-next">Tiếp</button></div>';
    layer.style.visibility = 'hidden';
    layer.append(...shades, spotlight, card);
    document.body.appendChild(layer);
    activeGuidedTour = {
        index: 0,
        steps: guidedTourSteps,
        layer,
        spotlight,
        shades,
        card,
        part: card.querySelector('.guided-tour-part'),
        count: card.querySelector('.guided-tour-count'),
        title: card.querySelector('.guided-tour-title'),
        description: card.querySelector('.guided-tour-description'),
        progress: card.querySelector('.guided-tour-progress > span'),
        exit: card.querySelector('.guided-tour-exit'),
        previous: card.querySelector('.guided-tour-previous'),
        next: card.querySelector('.guided-tour-next'),
        original: snapshot,
        positionFrame: 0,
        renderFrame: 0,
        activeScene: null,
        renderGeneration: 0,
        mobileMode: (window.visualViewport?.width || window.innerWidth) <= 768
    };
    activeGuidedTour.cardResizeObserver = new ResizeObserver(() => {
        if (activeGuidedTour?.firstPositioned) scheduleGuidedTourPosition();
    });
    activeGuidedTour.cardResizeObserver.observe(card);
    activeGuidedTour.exit.addEventListener('click', stopGuidedTour);
    activeGuidedTour.previous.addEventListener('click', () => {
        if (activeGuidedTour?.index > 0) {
            activeGuidedTour.index--;
            scheduleGuidedTourStepRender();
        }
    });
    activeGuidedTour.next.addEventListener('click', () => {
        if (!activeGuidedTour) return;
        if (activeGuidedTour.index === activeGuidedTour.steps.length - 1) {
            stopGuidedTour();
            return;
        }
        activeGuidedTour.index++;
        scheduleGuidedTourStepRender();
    });
    activeGuidedTour.resizeHandler = () => {
        if (!activeGuidedTour) return;
        const tour = activeGuidedTour;
        const mobileMode = (window.visualViewport?.width || window.innerWidth) <= 768;
        if (mobileMode === tour.mobileMode) {
            scheduleGuidedTourPosition();
            return;
        }
        const currentStep = tour.steps[tour.index];
        const refreshedSteps = buildGuidedTourSteps();
        if (!refreshedSteps.length) {
            stopGuidedTour();
            return;
        }
        tour.steps = refreshedSteps;
        guidedTourSteps = refreshedSteps;
        tour.mobileMode = mobileMode;
        const matchingStep = refreshedSteps.findIndex(step =>
            step.title === currentStep?.title && step.target === currentStep?.target
        );
        tour.index = matchingStep >= 0
            ? matchingStep
            : Math.min(tour.index, refreshedSteps.length - 1);
        scheduleGuidedTourStepRender();
    };
    window.addEventListener('resize', activeGuidedTour.resizeHandler);
    activeGuidedTour.visualViewportResizeHandler = activeGuidedTour.resizeHandler;
    window.visualViewport?.addEventListener('resize', activeGuidedTour.visualViewportResizeHandler);
    window.visualViewport?.addEventListener('scroll', scheduleGuidedTourPosition);
    activeGuidedTour.scrollHandler = scheduleGuidedTourPosition;
    window.addEventListener('scroll', activeGuidedTour.scrollHandler, true);
    renderGuidedTourStep();
}

function stopGuidedTour() {
    if (!activeGuidedTour) return;
    const tour = activeGuidedTour;
    window.cancelAnimationFrame(tour.positionFrame);
    window.cancelAnimationFrame(tour.renderFrame);
    tour.cardResizeObserver?.disconnect();
    tour.positionedTargetNodes?.forEach(node => node.classList.remove('guided-tour-stable-target'));
    window.removeEventListener('resize', tour.resizeHandler);
    window.visualViewport?.removeEventListener('resize', tour.visualViewportResizeHandler);
    window.visualViewport?.removeEventListener('scroll', scheduleGuidedTourPosition);
    window.removeEventListener('scroll', tour.scrollHandler, true);
    tour.layer.remove();
    activeGuidedTour = null;
    const original = tour.original;
    document.querySelectorAll('.modal-overlay').forEach(modal => {
        if (Object.hasOwn(original.modalDisplays, modal.id)) {
            modal.style.display = original.modalDisplays[modal.id];
        }
    });
    document.getElementById('digitalPoster').style.display = original.poster;
    document.getElementById('messagesContainer').style.display = original.messages;
    document.getElementById('inputContainer').style.display = original.input;
    document.getElementById('chatSessionsBar').style.display = original.sessions;
    document.getElementById('guidedTourFakeReply')?.remove();
    document.body.className = original.bodyClass;
    window.dispatchEvent(new Event('factai:guided-tour-end'));
    if (!original.scrollInstant) document.documentElement.classList.remove('guided-tour-scroll-instant');
    const taskbar = document.getElementById('taskbar');
    taskbar.className = original.taskbarClass;
    taskbar.style.transition = original.taskbarTransition;
    const overlay = document.getElementById('sidebarOverlay');
    if (overlay) {
        overlay.className = original.overlayClass;
        overlay.style.display = original.overlayDisplay;
    }
    if (original.settingsTab) {
        switchTab(original.settingsTab, document.getElementById(original.settingsButton));
    }
    const accountAvatar = document.getElementById('accModalAvatar');
    if (accountAvatar && original.accountAvatar) {
        accountAvatar.replaceWith(original.accountAvatar);
    }
    original.accountText.forEach(([element, text]) => {
        if (element?.isConnected) element.textContent = text;
    });
    original.formValues.forEach(([element, value, checked]) => {
        if (!element.isConnected) return;
        element.value = value;
        element.checked = checked;
    });
    original.scrollPositions.forEach(([element, top, left]) => {
        if (!element.isConnected) return;
        element.scrollTop = top;
        element.scrollLeft = left;
    });
    if (original.activeNav) setActiveNavItem(original.activeNav);
    if (document.scrollingElement) {
        document.scrollingElement.scrollLeft = original.windowScroll.x;
        document.scrollingElement.scrollTop = original.windowScroll.y;
    }
}

document.addEventListener('pointerdown', blockGuidedTourInteraction, true);
document.addEventListener('pointerup', blockGuidedTourInteraction, true);
document.addEventListener('touchstart', blockGuidedTourInteraction, { capture: true, passive: false });
document.addEventListener('touchmove', blockGuidedTourInteraction, { capture: true, passive: false });
document.addEventListener('click', blockGuidedTourInteraction, true);
document.addEventListener('dblclick', blockGuidedTourInteraction, true);
document.addEventListener('submit', blockGuidedTourInteraction, true);
document.addEventListener('input', blockGuidedTourInteraction, true);
document.addEventListener('change', blockGuidedTourInteraction, true);
document.addEventListener('contextmenu', blockGuidedTourInteraction, true);
document.addEventListener('dragstart', blockGuidedTourInteraction, true);
document.addEventListener('wheel', (event) => {
    if (activeGuidedTour && !isGuidedTourControl(event)) blockGuidedTourInteraction(event);
}, { capture: true, passive: false });
document.addEventListener('keydown', (event) => {
    if (!activeGuidedTour) return;
    if (event.key === 'Escape') {
        event.preventDefault();
        event.stopImmediatePropagation();
        stopGuidedTour();
        return;
    }
    if (isGuidedTourControl(event)) {
        if (event.key === 'Tab') {
            const buttons = [...activeGuidedTour.card.querySelectorAll(
                '.guided-tour-controls button:not(:disabled), .guided-tour-links a'
            )];
            const first = buttons[0];
            const last = buttons[buttons.length - 1];
            if (event.shiftKey && document.activeElement === first) {
                event.preventDefault();
                last.focus();
            } else if (!event.shiftKey && document.activeElement === last) {
                event.preventDefault();
                first.focus();
            }
        }
        return;
    }
    if (event.key === 'ArrowRight') {
        activeGuidedTour.next.click();
    } else if (event.key === 'ArrowLeft') {
        activeGuidedTour.previous.click();
    }
    event.preventDefault();
    event.stopImmediatePropagation();
}, true);
document.addEventListener('keypress', blockGuidedTourInteraction, true);
document.addEventListener('keyup', blockGuidedTourInteraction, true);

function openMobileSidebar() {
    document.getElementById('taskbar').classList.add('mobile-open');
    document.getElementById('sidebarOverlay').classList.add('active');
    document.getElementById('sidebarOverlay').style.display = 'block';
}

function closeMobileSidebar() {
    document.getElementById('taskbar').classList.remove('mobile-open');
    document.getElementById('sidebarOverlay').classList.remove('active');
    setTimeout(() => { document.getElementById('sidebarOverlay').style.display = 'none'; }, 300);
}

async function loadInstructionMarkdown() {
    const container = document.getElementById('instructionMdContent');
    if (!container) return;
    if (cachedInstructionMarkdown !== null) {
        container.innerHTML = marked.parse(cachedInstructionMarkdown);
        return;
    }
    if (instructionMarkdownRequest) return instructionMarkdownRequest;
    instructionMarkdownRequest = (async () => {
        try {
            const res = await fetch(`${window.location.origin}/instruction.md`, {
                headers: { 'ngrok-skip-browser-warning': 'true' }
            });
            if (!res.ok) throw new Error(`Tải hướng dẫn thất bại (HTTP ${res.status}).`);
            cachedInstructionMarkdown = await res.text();
            if (window.marked) container.innerHTML = marked.parse(cachedInstructionMarkdown);
        } catch (error) {
            console.error('[INSTRUCTION] Không thể tải instruction.md:', error);
            container.textContent = 'Không thể tải hướng dẫn. Vui lòng thử mở lại sau.';
        } finally {
            instructionMarkdownRequest = null;
        }
    })();
    return instructionMarkdownRequest;
}

/* ==============================================================================
   31. FILE, CAMERA, PASTE, PREVIEW HANDLERS
   ============================================================================== */
function isPdfUploadFile(file) {
    const filename = String(file?.name || file?.filename || '').toLowerCase();
    const mime = String(file?.type || '').trim().toLowerCase();
    return filename.endsWith('.pdf') ||
        mime === 'application/pdf' ||
        mime === 'application/x-pdf';
}

function isInspectableDocument(file) {
    const filename = String(file?.name || file?.filename || '').toLowerCase();
    return /\.(pdf|doc|docx|xls|xlsx|txt|csv)$/.test(filename);
}

function isFileOverConfiguredLimit(inspection) {
    const maxWords = Number(currentLimits.max_file_words || 6000);
    return Number(inspection?.word_count || 0) > maxWords ||
        Number(inspection?.char_count || 0) > maxWords * 6;
}

async function inspectAttachedFile(file, target = 'prompt') {
    const isAttached = () => target === 'context'
        ? Boolean(contextDraft?.files.includes(file))
        : attachedFiles.includes(file);
    const renderTarget = () => {
        if (target === 'context') renderContextPreviews();
        else renderPreviews();
    };
    file.inspection = { status: 'loading' };
    renderTarget();
    try {
        const formData = new FormData();
        formData.append('file', file);
        const response = await fetch(`${window.location.origin}/api/files/inspect`, {
            method: 'POST',
            headers: { 'ngrok-skip-browser-warning': 'true' },
            body: formData,
            credentials: 'same-origin'
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.detail || result.message || `Không thể đọc tệp (${response.status}).`);
        }
        if (!isAttached()) return;
        file.inspection = { ...result, status: 'complete' };
        renderTarget();
        if (isFileOverConfiguredLimit(result)) {
            const chars = new Intl.NumberFormat('vi-VN').format(result.char_count || 0);
            const limit = new Intl.NumberFormat('vi-VN').format(
                Number(currentLimits.max_file_words || 6000) * 6
            );
            showToast(
                `${file.name}: ${chars} ký tự, vượt giới hạn hiện tại khoảng ${limit} ký tự. Hãy tăng Giới Hạn từ tệp trong Cấu hình hệ thống → Giới Hạn & Quota hoặc rút gọn tệp để AI đọc đủ.`,
                'fa-solid fa-triangle-exclamation'
            );
        }
    } catch (error) {
        if (!isAttached()) return;
        file.inspection = { status: 'error', message: error.message };
        renderTarget();
        showToast(
            `Không thể đếm nội dung tệp ${file.name}: ${error.message}`,
            'fa-solid fa-triangle-exclamation'
        );
    }
}

function revokePreviewObjectUrl(url) {
    if (typeof url === "string" && url.startsWith("blob:")) {
        URL.revokeObjectURL(url);
    }
}

async function filesSelected(event) {
    addChatFiles(event.target.files);
    event.target.value = '';
}

function addChatFiles(fileList) {
    const files = Array.from(fileList || []);
    for (const file of files) {
        if (attachedFiles.length >= currentLimits.max_files) {
            alert(`Đã đạt giới hạn tối đa ${currentLimits.max_files} tệp tin!`);
            break;
        }
        file.previewUrl = URL.createObjectURL(file);
        attachedFiles.push(file);
        if (isInspectableDocument(file)) inspectAttachedFile(file);
    }
    renderPreviews();
}

function initChatFileDrop() {
    const dropTarget = document.getElementById('chatBox');
    if (!dropTarget) return;
    dropTarget.addEventListener('dragover', event => {
        if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
        event.preventDefault();
        if (event.dataTransfer) event.dataTransfer.dropEffect = 'copy';
    });
    dropTarget.addEventListener('drop', event => {
        if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
        event.preventDefault();
        addChatFiles(event.dataTransfer.files);
    });
}

function removeFile(index) {
    const [removedFile] = attachedFiles.splice(index, 1);
    revokePreviewObjectUrl(removedFile?.previewUrl);
    renderPreviews();
}

function removeUrl(index) {
    attachedUrls.splice(index, 1);
    renderPreviews();
}

function getPastedImagesForState(stateKey) {
    return window.__pastedImages.filter(image => image.stateKey === stateKey);
}

function removePastedImage(stateKey, index) {
    const image = getPastedImagesForState(stateKey)[index];
    if (!image) return;
    window.__pastedImages = window.__pastedImages.filter(item => item !== image);
    if (stateKey === 'forum') renderDirectForumPreviews();
    else renderPreviews();
}

async function handlePasteImages(event, previewContainerId, stateKey) {
    const clipboardData = event.clipboardData || event.originalEvent?.clipboardData;
    const imageItems = Array.from(clipboardData?.items || []).filter(
        item => item.type.startsWith('image/')
    );
    if (!imageItems.length) return;
    event.preventDefault();

    const target = event.target;
    const pastedText = clipboardData.getData('text/plain');
    if (pastedText && target?.setRangeText) {
        target.setRangeText(pastedText, target.selectionStart, target.selectionEnd, 'end');
        target.dispatchEvent(new Event('input', { bubbles: true }));
    }

    let addedCount = 0;
    for (const [index, item] of imageItems.entries()) {
        const totalCount = stateKey === 'forum'
            ? directForumFiles.length + getPastedImagesForState('forum').length
            : attachedFiles.length + getPastedImagesForState('chat').length;
        const limit = stateKey === 'forum' ? 5 : currentLimits.max_files;
        if (totalCount >= limit) {
            showToast(`Đã đạt giới hạn tối đa ${limit} tệp tin.`, 'fa-solid fa-circle-exclamation');
            break;
        }

        const blob = item.getAsFile();
        if (!blob || blob.size === 0) continue;
        try {
            const fileType = blob.type || item.type || 'image/png';
            const extension = fileType.split('/')[1] || 'png';
            const filename = `clipboard-${Date.now()}-${index}.${extension}`;
            const reader = new FileReader();
            const dataUrl = await new Promise((resolve, reject) => {
                reader.onload = () => resolve(reader.result);
                reader.onerror = () => reject(reader.error || new Error('Không thể đọc ảnh clipboard.'));
                reader.readAsDataURL(new File([blob], filename, { type: fileType }));
            });
            const base64 = await compressImageBase64(dataUrl);
            window.__pastedImages.push({
                type: 'image',
                file_url: '',
                filename,
                base64,
                stateKey,
            });
            addedCount += 1;
        } catch (error) {
            console.error('[IMAGE PASTE] Không thể xử lý ảnh clipboard:', error);
            showToast('Không thể đọc ảnh vừa dán. Vui lòng thử lại hoặc tải ảnh lên.', 'fa-solid fa-triangle-exclamation');
        }
    }

    const previews = document.getElementById(previewContainerId);
    if (previews && stateKey === 'forum') renderDirectForumPreviews();
    else if (previews) renderPreviews();
    if (addedCount) {
        showToast(`Đã thêm ${addedCount} ảnh từ bộ nhớ tạm.`, 'fa-solid fa-paste');
    }
}

async function handleChatPasteEvent(event) {
    await handlePasteImages(event, 'previews', 'chat');
}

function renderPreviews() {
    const previewsContainer = document.getElementById('previews');
    if (!previewsContainer) return;
    previewsContainer.innerHTML = '';

    attachedFiles.forEach((file, index) => {
        if (file.type.startsWith('image/')) {
            const container = document.createElement('div');
            container.className = 'image-preview-container';
            container.innerHTML = `
                <img src="${file.previewUrl}" class="preview-img" onclick="openMediaLightbox('${file.previewUrl}', 'image')" alt="${escapeHtml(file.name)}">
                <button type="button" class="image-preview-close-btn" onclick="removeFile(${index})" aria-label="Xóa ảnh">&times;</button>
                <span class="image-preview-caption">${escapeHtml(file.name)}</span>
            `;
            previewsContainer.appendChild(container);
        } else if (isPdfUploadFile(file)) {
            const item = document.createElement('div');
            item.className = 'file-preview-item';
            const chip = document.createElement('div');
            chip.className = 'preview-chip pdf-preview-chip';
            chip.innerHTML = `
                <i class="fa-solid fa-file-pdf" aria-hidden="true"></i>
                <span class="pdf-preview-name">PDF · ${escapeHtml(file.name || 'Tài liệu PDF')}</span>
                <button type="button" class="pdf-preview-remove" onclick="removeFile(${index})" aria-label="Gỡ tệp PDF ${escapeHtml(file.name || '')}"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>
            `;
            item.appendChild(chip);
            appendFileContentStats(item, file);
            previewsContainer.appendChild(item);
        } else if (file.type.startsWith('audio/')) {
            const container = document.createElement('div');
            container.className = 'preview-chip';
            container.style.cssText = 'flex-direction:column; align-items:flex-start; gap:6px; height:auto; padding:8px 12px;';
            container.innerHTML = `
                <div style="display:flex; align-items:center; gap:8px; width:100%;">
                    <i class="fa-solid fa-microphone-lines" style="color:var(--audio-badge-color)"></i>
                    <span style="flex:1;">${escapeHtml(file.name)}</span>
                    <i class="fa-solid fa-xmark" style="cursor:pointer;" onclick="removeFile(${index})"></i>
                </div>
                <audio controls src="${file.previewUrl}" style="width:100%; height:28px;"></audio>
            `;
            previewsContainer.appendChild(container);
        } else if (file.type.startsWith('video/')) {
            const container = document.createElement('div');
            container.className = 'preview-chip';
            container.style.cssText = 'flex-direction:column; align-items:flex-start; gap:6px; height:auto; padding:8px 12px;';
            container.innerHTML = `
                <div style="display:flex; align-items:center; gap:8px; width:100%;">
                    <i class="fa-solid fa-video" style="color:var(--accent-indigo)"></i>
                    <span style="flex:1;">${escapeHtml(file.name)}</span>
                    <i class="fa-solid fa-xmark" style="cursor:pointer;" onclick="removeFile(${index})"></i>
                </div>
                <video src="${file.previewUrl}" controls style="width:100%; max-height:120px; border-radius:6px;"></video>
            `;
            previewsContainer.appendChild(container);
        } else {
            const item = document.createElement('div');
            item.className = isInspectableDocument(file) ? 'file-preview-item' : '';
            const chip = document.createElement('div');
            chip.className = 'preview-chip';
            chip.innerHTML = `
                <i class="fa-solid fa-file"></i>
                <span>${escapeHtml(file.name)}</span>
                <button type="button" class="pdf-preview-remove" onclick="removeFile(${index})" aria-label="Gỡ tệp ${escapeHtml(file.name || '')}" title="Gỡ tệp"><i class="fa-solid fa-xmark" aria-hidden="true"></i></button>
            `;
            item.appendChild(chip);
            if (isInspectableDocument(file)) appendFileContentStats(item, file);
            previewsContainer.appendChild(item);
        }
    });

    getPastedImagesForState('chat').forEach((image, index) => {
        const container = document.createElement('div');
        container.className = 'image-preview-container';
        container.innerHTML = `
            <img src="${image.base64}" class="preview-img" onclick="openMediaLightbox('${image.base64}', 'image')" alt="${escapeHtml(image.filename)}">
            <button type="button" class="image-preview-close-btn" onclick="removePastedImage('chat', ${index})" aria-label="Xóa ảnh">&times;</button>
            <span class="image-preview-caption">${escapeHtml(image.filename)}</span>
        `;
        previewsContainer.appendChild(container);
    });

    attachedUrls.forEach((url, index) => {
        const chip = document.createElement('div');
        chip.className = 'preview-chip';
        const title = getUrlTitle(url);
        const domain = getDomainFromUrl(url);
        chip.innerHTML = `
            <i class="fa-solid fa-link" style="color:var(--accent-cyan)"></i>
            <span style="display:flex; flex-direction:column; min-width:0;">
                <strong style="overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(title)}</strong>
                <small style="color:var(--text-secondary);">${escapeHtml(domain)}</small>
            </span>
            <i class="fa-solid fa-xmark" style="cursor:pointer;" onclick="removeUrl(${index})"></i>
        `;
        previewsContainer.appendChild(chip);
        requestUrlPreview(url);
    });
}

function appendFileContentStats(container, file) {
    const details = document.createElement('small');
    details.className = 'file-content-stats';
    const inspection = file.inspection;
    if (!inspection || inspection.status === 'loading') {
        details.textContent = 'Đang đếm nội dung văn bản…';
    } else if (inspection.status === 'error') {
        details.textContent = `Không thể kiểm tra nội dung: ${inspection.message}`;
    } else if (!inspection.has_text && inspection.is_scanned_pdf) {
        details.textContent = 'Không trích xuất được lớp văn bản · PDF có thể là bản scan';
    } else {
        const chars = new Intl.NumberFormat('vi-VN').format(inspection.char_count || 0);
        const words = new Intl.NumberFormat('vi-VN').format(inspection.word_count || 0);
        details.textContent = `${chars} ký tự (~${words} từ)`;
    }
    if (inspection?.status === 'complete' && isFileOverConfiguredLimit(inspection)) {
        details.classList.add('is-warning');
        const badge = document.createElement('span');
        badge.className = 'file-limit-badge';
        const actualChars = new Intl.NumberFormat('vi-VN').format(inspection.char_count || 0);
        const maxChars = new Intl.NumberFormat('vi-VN').format(
            Number(currentLimits.max_file_words || 6000) * 6
        );
        badge.textContent = ` · Vượt giới hạn ${actualChars}/${maxChars} ký tự — tăng giới hạn trong Cấu hình hệ thống → Giới Hạn & Quota hoặc rút gọn tệp để AI đọc đủ.`;
        details.appendChild(badge);
    }
    container.appendChild(details);
}

function autoDetectAndCleanLinks(textareaEl) {
    if (!textareaEl) return;
    const text = textareaEl.value;
    const urlRegex = /(https?:\/\/[^\s]+)/g;
    let match;
    let found = false;

    while ((match = urlRegex.exec(text)) !== null) {
        const u = match[0].trim();
        const canon = cleanCanonicalUrl(u);
        if (canon && !attachedUrls.some(existing => cleanCanonicalUrl(existing) === canon)) {
            attachedUrls.push(u);
            found = true;
        }
    }

    if (found) {
        textareaEl.value = text.replace(urlRegex, '').replace(/\s+/g, ' ').trim();
        renderPreviews();
    }
}

function autoDetectAndCleanForumLinks(textareaEl) {
    if (!textareaEl) return;
    const text = textareaEl.value;
    const urlRegex = /(https?:\/\/[^\s]+)/g;
    let match;
    let found = false;

    while ((match = urlRegex.exec(text)) !== null) {
        const u = match[0].trim();
        const canon = cleanCanonicalUrl(u);
        if (canon && !directForumUrls.some(existing => cleanCanonicalUrl(existing) === canon)) {
            directForumUrls.push(u);
            found = true;
        }
    }

    if (found) {
        textareaEl.value = text.replace(urlRegex, '').replace(/\s+/g, ' ').trim();
        renderDirectForumPreviews();
    }
}

async function directForumFilesSelected(event) {
    const files = Array.from(event.target.files);
    for (const file of files) {
        if (directForumFiles.length >= 5) break;
        if (file.type.startsWith('image/')) {
            const reader = new FileReader();
            reader.onload = async (e) => {
                const compressed = await compressImageBase64(e.target.result);
                file.previewUrl = compressed;
                directForumFiles.push(file);
                renderDirectForumPreviews();
            };
            reader.readAsDataURL(file);
        } else {
            file.previewUrl = URL.createObjectURL(file);
            directForumFiles.push(file);
            renderDirectForumPreviews();
        }
    }
    event.target.value = '';
}

function removeDirectForumFile(idx) {
    directForumFiles.splice(idx, 1);
    renderDirectForumPreviews();
}

function removeDirectForumUrl(idx) {
    directForumUrls.splice(idx, 1);
    renderDirectForumPreviews();
}

function removeDirectForumPastedImage(idx) {
    removePastedImage('forum', idx);
}

function renderDirectForumPreviews() {
    const previewsContainer = document.getElementById('directForumPreviews');
    if (!previewsContainer) return;
    previewsContainer.innerHTML = '';

    const pastedImages = getPastedImagesForState('forum');
    const totalCount = directForumFiles.length + directForumUrls.length + pastedImages.length;
    previewsContainer.style.display = totalCount > 0 ? 'flex' : 'none';

    pastedImages.forEach((imgObj, idx) => {
        const container = document.createElement('div');
        container.className = 'image-preview-container';
        container.innerHTML = `
            <img src="${imgObj.base64}" class="preview-img" onclick="openMediaLightbox('${imgObj.base64}', 'image')" alt="Ảnh dán">
            <button type="button" class="image-preview-close-btn" onclick="removePastedImage('forum', ${idx})" aria-label="Xóa ảnh">&times;</button>
            <span class="image-preview-caption">${escapeHtml(imgObj.filename)}</span>
        `;
        previewsContainer.appendChild(container);
    });

    directForumFiles.forEach((file, idx) => {
        if (file.type.startsWith('image/')) {
            const container = document.createElement('div');
            container.className = 'image-preview-container';
            container.innerHTML = `
                <img src="${file.previewUrl}" class="preview-img" onclick="openMediaLightbox('${file.previewUrl}', 'image')" alt="${escapeHtml(file.name)}">
                <button type="button" class="image-preview-close-btn" onclick="removeDirectForumFile(${idx})" aria-label="Xóa ảnh">&times;</button>
                <span class="image-preview-caption">${escapeHtml(file.name)}</span>
            `;
            previewsContainer.appendChild(container);
        } else {
            const chip = document.createElement('div');
            chip.className = 'preview-chip';
            chip.innerHTML = `
                <i class="fa-solid fa-file"></i>
                <span>${escapeHtml(file.name)}</span>
                <i class="fa-solid fa-xmark" style="cursor:pointer;" onclick="removeDirectForumFile(${idx})"></i>
            `;
            previewsContainer.appendChild(chip);
        }
    });

    directForumUrls.forEach((url, idx) => {
        const chip = document.createElement('div');
        chip.className = 'preview-chip';
        chip.innerHTML = `
            <i class="fa-solid fa-link" style="color:var(--accent-cyan)"></i>
            <span>${escapeHtml(url)}</span>
            <i class="fa-solid fa-xmark" style="cursor:pointer;" onclick="removeDirectForumUrl(${idx})"></i>
        `;
        previewsContainer.appendChild(chip);
    });
}

async function handleForumPasteEvent(e) {
    await handlePasteImages(e, 'directForumPreviews', 'forum');
}

async function openCamera(target = 'prompt') {
    const modal = document.getElementById('cameraModal');
    const video = document.getElementById('cameraFeed');
    cameraCaptureTarget = target === 'context' ? 'context' : 'prompt';
    try {
        videoStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
        video.srcObject = videoStream;
        modal.style.display = 'flex';
    } catch (err) {
        cameraCaptureTarget = 'prompt';
        alert("Không thể truy cập camera: " + err.message);
    }
}

function closeCamera() {
    const modal = document.getElementById('cameraModal');
    const video = document.getElementById('cameraFeed');
    if (videoStream) {
        videoStream.getTracks().forEach(track => track.stop());
        videoStream = null;
    }
    if (video) video.srcObject = null;
    modal.style.display = 'none';
    cameraCaptureTarget = 'prompt';
}

function capturePhoto(target = cameraCaptureTarget) {
    const video = document.getElementById('cameraFeed');
    const canvas = document.getElementById('cameraCanvas');
    if (!video || !canvas) return;
    const captureTarget = target === 'context' ? 'context' : cameraCaptureTarget;

    canvas.width = video.videoWidth || 640;
    canvas.height = video.videoHeight || 480;
    const ctx = canvas.getContext('2d');
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);

    canvas.toBlob(async (blob) => {
        if (blob) {
            const file = new File([blob], `camera_${Date.now()}.jpg`, { type: 'image/jpeg' });
            file.previewUrl = URL.createObjectURL(file);
            if (captureTarget === 'context') {
                if (!contextDraft) {
                    revokePreviewObjectUrl(file.previewUrl);
                    showToast("Không còn phiên ngữ cảnh đang mở để nhận ảnh chụp.", 'fa-solid fa-triangle-exclamation');
                    closeCamera();
                    return;
                }
                if (contextDraft.files.length + contextDraft.reused_media.length >= currentLimits.max_files) {
                    revokePreviewObjectUrl(file.previewUrl);
                    showToast(`Đã đạt giới hạn tối đa ${currentLimits.max_files} tệp ngữ cảnh.`, 'fa-solid fa-triangle-exclamation');
                    closeCamera();
                    return;
                }
                contextDraft.files.push(file);
                renderContextPreviews();
            } else {
                if (attachedFiles.length >= currentLimits.max_files) {
                    revokePreviewObjectUrl(file.previewUrl);
                    showToast(`Đã đạt giới hạn tối đa ${currentLimits.max_files} tệp.`, 'fa-solid fa-triangle-exclamation');
                    closeCamera();
                    return;
                }
                attachedFiles.push(file);
                renderPreviews();
            }
            closeCamera();
            showToast(
                captureTarget === 'context'
                    ? "Đã chụp và thêm ảnh vào ngữ cảnh đối chiếu!"
                    : "Đã chụp và đính kèm ảnh thành công!",
                "fa-solid fa-camera"
            );
        }
    }, 'image/jpeg', 0.85);
}

function openMediaLightbox(mediaUrl, type = 'image', options = {}) {
    const modal = document.getElementById('lightboxModal');
    const container = document.getElementById('lightboxContainer');
    if (!modal || !container) return;

    container.classList.remove('lightbox-architecture');
    if (type === 'image' && options.zoomable) {
        container.classList.add('lightbox-architecture');
        container.innerHTML = `
            <div class="architecture-lightbox-toolbar" role="group" aria-label="Điều khiển ảnh kiến trúc">
                <button type="button" data-architecture-zoom-out aria-label="Thu nhỏ ảnh">−</button>
                <span data-architecture-zoom-level aria-live="polite">100%</span>
                <button type="button" data-architecture-zoom-in aria-label="Phóng to ảnh">+</button>
                <button type="button" data-architecture-zoom-reset>100%</button>
                <button type="button" data-architecture-center>Về giữa</button>
                <span class="architecture-lightbox-help">Cuộn / pinch để zoom · Kéo để di chuyển</span>
            </div>
            <div class="architecture-lightbox-viewport">
                <img src="${mediaUrl}" class="architecture-lightbox-image" alt="Ảnh kiến trúc phóng to"
                     draggable="false">
            </div>
        `;
        initializeArchitectureLightbox(container);
    } else if (type === 'image') {
        container.innerHTML = `<img src="${mediaUrl}" class="lightbox-content" alt="Ảnh phóng to">`;
    } else if (type === 'video') {
        container.innerHTML = `<video src="${mediaUrl}" controls autoplay class="lightbox-content" style="max-height:85vh;"></video>`;
    }
    modal.style.display = 'flex';
}

document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    const modal = document.getElementById('lightboxModal');
    if (modal && modal.style.display !== 'none') closeLightbox();
});

function closeLightbox() {
    const modal = document.getElementById('lightboxModal');
    const container = document.getElementById('lightboxContainer');
    if (modal) modal.style.display = 'none';
    if (container) {
        container.innerHTML = '';
        container.classList.remove('lightbox-architecture');
    }
}

function initializeArchitectureLightbox(container) {
    const viewport = container.querySelector('.architecture-lightbox-viewport');
    const image = container.querySelector('.architecture-lightbox-image');
    const zoomLevel = container.querySelector('[data-architecture-zoom-level]');
    if (!viewport || !image || !zoomLevel) return;

    let scale = 1;
    let offsetX = 0;
    let offsetY = 0;
    const activePointers = new Map();
    let gesture = null;
    let wheelDelta = 0;
    let wheelFrame = 0;

    const applyTransform = () => {
        image.style.transform = `translate3d(${offsetX}px, ${offsetY}px, 0) scale(${scale})`;
        const percentage = scale * 100;
        zoomLevel.textContent = Number.isFinite(percentage)
            ? `${new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 }).format(percentage)}%`
            : `${scale.toExponential(2)}×`;
        viewport.style.cursor = activePointers.size ? 'grabbing' : 'grab';
    };

    const setScale = nextScale => {
        if (!Number.isFinite(nextScale) || nextScale <= 0 || nextScale === scale) return;
        scale = nextScale;
        applyTransform();
    };

    viewport.addEventListener('wheel', event => {
        event.preventDefault();
        wheelDelta += event.deltaY;
        if (wheelFrame) return;
        wheelFrame = window.requestAnimationFrame(() => {
            const factor = Math.exp(-wheelDelta * 0.0005);
            wheelDelta = 0;
            wheelFrame = 0;
            setScale(scale * factor);
        });
    }, { passive: false });

    const startGesture = () => {
        if (activePointers.size >= 2) {
            const [first, second] = [...activePointers.values()];
            gesture = {
                type: 'pinch',
                distance: Math.hypot(second.x - first.x, second.y - first.y) || 1,
                scale
            };
        } else {
            const [point] = activePointers.values();
            if (point) {
                gesture = {
                    type: 'pan',
                    pointerX: point.x,
                    pointerY: point.y,
                    offsetX,
                    offsetY
                };
            } else {
                gesture = null;
            }
        }
    };

    viewport.addEventListener('pointerdown', event => {
        event.preventDefault();
        activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
        viewport.setPointerCapture(event.pointerId);
        startGesture();
        applyTransform();
    });

    viewport.addEventListener('pointermove', event => {
        if (!activePointers.has(event.pointerId)) return;
        activePointers.set(event.pointerId, { x: event.clientX, y: event.clientY });
        if (gesture?.type === 'pinch' && activePointers.size >= 2) {
            const [first, second] = [...activePointers.values()];
            const nextScale = gesture.scale * (
                Math.hypot(second.x - first.x, second.y - first.y) / gesture.distance
            );
            if (Number.isFinite(nextScale) && nextScale > 0) scale = nextScale;
        } else if (gesture?.type === 'pan') {
            offsetX = gesture.offsetX + event.clientX - gesture.pointerX;
            offsetY = gesture.offsetY + event.clientY - gesture.pointerY;
        }
        applyTransform();
    });

    const stopGesture = event => {
        if (!activePointers.delete(event.pointerId)) return;
        startGesture();
        applyTransform();
    };
    viewport.addEventListener('pointerup', stopGesture);
    viewport.addEventListener('pointercancel', stopGesture);
    viewport.addEventListener('lostpointercapture', stopGesture);
    viewport.addEventListener('dblclick', event => {
        event.preventDefault();
        setScale(scale === 1 ? 2 : 1);
    });

    container.querySelector('[data-architecture-zoom-in]').addEventListener('click', () => {
        setScale(scale * 1.25);
    });
    container.querySelector('[data-architecture-zoom-out]').addEventListener('click', () => {
        setScale(scale / 1.25);
    });
    container.querySelector('[data-architecture-zoom-reset]').addEventListener('click', () => {
        setScale(1);
    });
    container.querySelector('[data-architecture-center]').addEventListener('click', () => {
        offsetX = 0;
        offsetY = 0;
        applyTransform();
    });
    image.addEventListener('load', applyTransform, { once: true });
    applyTransform();
}

/* ==============================================================================
   32. THEME MANAGEMENT
   ============================================================================== */
function initSavedTheme() {
    const savedTheme = localStorage.getItem('factai_theme') || 'dark';
    document.documentElement.setAttribute('data-theme', savedTheme);
    document.body.setAttribute('data-theme', savedTheme);
    if (savedTheme === 'light') {
        document.body.classList.add('light-theme');
    } else {
        document.body.classList.remove('light-theme');
    }
}

function toggleTheme() {
    const current = document.documentElement.getAttribute('data-theme') || 'dark';
    const next = current === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    document.body.setAttribute('data-theme', next);
    if (next === 'light') {
        document.body.classList.add('light-theme');
    } else {
        document.body.classList.remove('light-theme');
    }
    localStorage.setItem('factai_theme', next);
    showToast(`Đã chuyển sang giao diện ${next === 'light' ? 'Sáng' : 'Tối'}!`, "fa-solid fa-circle-half-stroke");
}

/* ==============================================================================
   33. DOM CONTENT LOADED - INITIALIZATION
   ============================================================================== */
document.addEventListener('DOMContentLoaded', async () => {
    initSavedTheme();
    initInteractiveParticleCanvas();
    initInteractiveLandingSections();
    initChatFileDrop();
    await syncAndParseAboutMarkdown();
    loadInstructionMarkdown();
    initAllTypewriterPlaceholders();

    createNewChatSession(false);
    activeSessionId = chatSessions[0].id;

    const forumTextarea = document.getElementById('directForumPostContent');
    if (forumTextarea) {
        forumTextarea.addEventListener('paste', handleForumPasteEvent);
    }
    const chatInput = document.getElementById('userInput');
    if (chatInput) {
        chatInput.addEventListener('paste', handleChatPasteEvent);
    }
    const contextInput = document.getElementById('contextInput');
    if (contextInput) {
        contextInput.addEventListener('paste', handleContextPasteEvent);
    }
    const heroInput = document.getElementById('heroQuickInput');
    if (heroInput) {
        heroInput.addEventListener('paste', event => handlePasteImages(event, 'previews', 'chat'));
    }

    await checkAuthStatus(true);
    await loadConfig();

    if (currentUser) {
        await fetchHistoryData(false);
    }
    await fetchForumData(false);
    await initDeepLinkingRouter();

    updateChatGeneratingUI(false);

    const urlParams = new URLSearchParams(window.location.search);
    if (!urlParams.get('post_id') && !urlParams.get('report_id') && !(window.location.hash && window.location.hash.includes('/report/'))) {
        showPoster();
    }
});