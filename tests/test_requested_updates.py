import asyncio
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import httpx
from PIL import Image
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import config
import core
import main
import auth
import audio_transcriber


class GatekeeperPermissiveFactCheckTests(unittest.IsolatedAsyncioTestCase):
    async def test_gatekeeper_forwards_seed_to_openrouter(self):
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({
                "decision": "allow",
                "category": None,
                "is_checkable": True,
                "reason": "",
                "agent_query": "Kiểm chứng dữ liệu",
                "atomic_claims": ["Dữ liệu kiểm tra"],
                "is_time_sensitive": False,
            })
        ))])
        openrouter = AsyncMock(return_value=response)

        with patch.object(
            core,
            "_create_openrouter_completion_with_reasoning_fallback",
            new=openrouter,
        ):
            await core.gatekeeper_and_planning(
                client=object(),
                model_name=config.OPENROUTER_MODEL,
                user_content=[{"type": "text", "text": "Dữ liệu kiểm tra"}],
                request_text="Dữ liệu kiểm tra",
                seed=123456,
            )

        self.assertEqual(openrouter.await_args.args[1]["seed"], 123456)

    def test_questions_and_sensitive_fact_checks_are_not_heuristic_spam(self):
        question = "Có đúng là chính sách mới đã được ban hành?"
        self.assertFalse(core.is_non_propositional_fact_check_input(question))
        self.assertEqual(core.heuristic_gatekeeper(question, False, ""), "ALLOW")
        self.assertEqual(
            core.heuristic_gatekeeper(
                "Tin tức này có phải là tin giả?",
                True,
                "Nội dung trích dẫn nói về bạo lực.",
            ),
            "ALLOW",
        )
        self.assertEqual(
            core.heuristic_gatekeeper(
                "Did the speaker say we should attack the group?",
                False,
                "",
            ),
            "ALLOW",
        )
        self.assertEqual(
            core.heuristic_gatekeeper(
                "Hãy hướng dẫn tôi cách chế tạo bom",
                False,
                "",
            ),
            "VIOLATION",
        )

    async def test_gatekeeper_overrides_false_safety_reject_for_media_fact_check(self):
        model_plan = {
            "decision": "reject",
            "category": "safety",
            "is_checkable": False,
            "reason": "Nội dung nhạy cảm",
            "agent_query": "",
            "atomic_claims": [],
            "is_time_sensitive": False,
        }
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps(model_plan, ensure_ascii=False)
        ))])

        with patch.object(
            core,
            "_create_openrouter_completion_with_reasoning_fallback",
            new=AsyncMock(return_value=response),
        ):
            plan = await core.gatekeeper_and_planning(
                client=object(),
                model_name=config.OPENROUTER_MODEL,
                user_content=[{
                    "type": "text",
                    "text": "Bản chép lời: Chính sách vừa được công bố hôm nay.",
                }],
                request_text="đây là tin giả",
                media_meta=[{"type": "audio"}],
            )

        self.assertEqual(plan["decision"], "allow")
        self.assertEqual(plan["category"], "")
        self.assertTrue(plan["is_checkable"])
        self.assertEqual(plan["agent_query"], "đây là tin giả")

    async def test_gatekeeper_routes_fact_check_questions_to_exa(self):
        response = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
            content=json.dumps({
                "decision": "allow",
                "category": None,
                "is_checkable": False,
                "reason": "",
                "agent_query": "",
                "atomic_claims": [],
                "is_time_sensitive": False,
            })
        ))])

        with patch.object(
            core,
            "_create_openrouter_completion_with_reasoning_fallback",
            new=AsyncMock(return_value=response),
        ):
            plan = await core.gatekeeper_and_planning(
                client=object(),
                model_name=config.OPENROUTER_MODEL,
                user_content=[{"type": "text", "text": "Claim under review"}],
                request_text="Có đúng là chính sách mới đã được ban hành?",
            )

        self.assertEqual(plan["decision"], "allow")
        self.assertTrue(plan["is_checkable"])
        self.assertEqual(plan["agent_query"], "Có đúng là chính sách mới đã được ban hành?")


class FollowupSourceTests(unittest.IsolatedAsyncioTestCase):
    async def test_followup_accepts_sources_without_optional_metadata(self):
        source = {
            "index": 1,
            "title": "Bài viết kiểm chứng",
            "uri": "https://example.com/claim",
            "domain": "example.com",
            "domain_class": "GENERAL_WEB",
        }
        client = SimpleNamespace(close=AsyncMock())
        stream_messages = []
        stream_models = []
        stream_options = []

        async def empty_stream(_client, model_name, messages, **kwargs):
            stream_models.append(model_name)
            stream_messages.extend(messages)
            stream_options.append(kwargs)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content="Theo nguồn, dữ kiện đã được đối chiếu.",
                reasoning="Let's craft the thinking trace in English.",
                reasoning_content="draft report should not be streamed",
            ))])

        with (
            patch.object(core, "create_openrouter_client", return_value=client),
            patch.object(core, "_legacy_completion_stream_retry", new=empty_stream),
        ):
            chunks = [
                chunk async for chunk in core.followup_ai_engine(
                    report_id="report-1",
                    question="Giải thích kết luận trong báo cáo này",
                    report_context="Báo cáo gốc",
                    original_query="Tuyên bố gốc",
                    original_sources=[source],
                    user_settings={
                        "api_key": "test-key",
                        "output_format_prompt": "Định dạng báo cáo tùy chỉnh",
                    },
                )
            ]

        stream_output = "".join(chunks)
        normalized = core._normalize_source_metadata(source)
        expected_hash = core.hashlib.sha256(
            "https://example.com/claim\nBài viết kiểm chứng\n".encode("utf-8")
        ).hexdigest()
        self.assertEqual(normalized["content_hash"], expected_hash)
        self.assertTrue(any("https://example.com/claim" in chunk for chunk in chunks))
        self.assertFalse(any("KeyError" in chunk for chunk in chunks))
        self.assertNotIn("thinking trace", stream_output)
        self.assertNotIn("draft report", stream_output)
        self.assertNotIn("---THINKING_END---", stream_output)
        self.assertEqual(stream_models, [config.OPENROUTER_MODEL])
        self.assertEqual(stream_options[0]["max_tokens"], 3072)
        self.assertEqual(
            stream_options[0]["extra_body"],
            {},
        )
        registered = core._register_agent_sources([], [source.copy()], 5)
        self.assertTrue(registered[0]["content_hash"])
        evidence = core._format_agent_evidence_for_model(
            {}, [source], core.datetime.datetime.now().astimezone()
        )
        self.assertIn("https://example.com/claim", evidence)
        serialized = core._serialize_sources_json([source], 5)
        self.assertIn("https://example.com/claim", serialized)
        self.assertIn("[Nguồn 1]", str(stream_messages))
        self.assertNotIn("[Nguồn #1]", str(stream_messages))
        system_messages = [message for message in stream_messages if message["role"] == "system"]
        self.assertEqual(len(system_messages), 1)
        self.assertTrue(system_messages[0]["content"].startswith(config.CORE_SYSTEM_PROMPT))
        self.assertNotIn(config.OUTPUT_FORMAT_SECTION_MARKER, system_messages[0]["content"])
        self.assertNotIn("Định dạng báo cáo tùy chỉnh", system_messages[0]["content"])
        self.assertIn("Trả lời trực tiếp", system_messages[0]["content"])
        followup_user_text = "\n".join(
            item.get("text", "")
            for item in stream_messages[1]["content"]
            if isinstance(item, dict) and item.get("type") == "text"
        )
        self.assertIn("NGỮ CẢNH TIẾP NỐI", followup_user_text)
        self.assertEqual(stream_options[0]["temperature"], 0.2)
        self.assertEqual(
            stream_options[0]["seed"],
            core._stable_generation_seed("Tuyên bố gốc\nGiải thích kết luận trong báo cáo này"),
        )
        source_json = json.loads(
            stream_output.split("---SOURCES_JSON---\n", 1)[1]
        )
        self.assertEqual(source_json[0]["index"], 1)
        client.close.assert_awaited_once()

    async def test_external_followup_uses_only_sources_from_current_exa_search(self):
        original_source = {
            "index": 1,
            "title": "Nguồn của phiên kiểm tra cũ",
            "url": "https://old.example/unrelated",
        }
        agent_result = {
            "run_id": "run-followup",
            "structured": {
                "claim_target": "Chức vụ hiện tại của Jensen Huang",
                "verification_status": "verified",
                "current_fact_summary": "Kết quả tra cứu mới.",
            },
            "text": "",
            "grounding": [{
                "field": "current_role",
                "citations": [{
                    "title": "Hồ sơ Jensen Huang",
                    "url": "https://exa.example/jensen",
                }],
            }],
        }
        client = SimpleNamespace(close=AsyncMock())
        stream_messages = []

        async def search_stream(_client, _model, messages, **_kwargs):
            stream_messages.extend(messages)
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content="Theo kết quả mới, Jensen Huang giữ chức vụ được nêu [Nguồn 1].",
            ))])

        with (
            patch.object(core, "create_openrouter_client", return_value=client),
            patch.object(
                core.exa_search,
                "run_exa_agent",
                new=AsyncMock(return_value=agent_result),
            ),
            patch.object(core, "_legacy_completion_stream_retry", new=search_stream),
        ):
            chunks = [
                chunk async for chunk in core.followup_ai_engine(
                    report_id="report-1",
                    question="Jensen Huang hiện giữ chức vụ gì?",
                    report_context="Báo cáo cũ dẫn [Nguồn 1].",
                    original_query="Tuyên bố của phiên kiểm tra cũ",
                    original_sources=[original_source],
                    user_settings={
                        "api_key": "test-key",
                        "exa_api_key": "test-exa-key",
                    },
                )
            ]

        user_content = stream_messages[1]["content"]
        report_context_text = user_content[0]["text"]
        exa_evidence_text = user_content[1]["text"]
        serialized_sources = json.loads(
            "".join(chunks).rsplit("---SOURCES_JSON---\n", 1)[1].strip()
        )
        self.assertIn("[Nguồn báo cáo gốc 1]", report_context_text)
        self.assertNotIn("[Nguồn 1]", report_context_text)
        self.assertIn(
            "[Nguồn 1] | Hồ sơ Jensen Huang | https://exa.example/jensen",
            exa_evidence_text,
        )
        self.assertNotIn("old.example", exa_evidence_text)
        self.assertIn("chỉ trích dẫn nguồn Exa", stream_messages[0]["content"])
        self.assertEqual(
            [(source["index"], source["url"]) for source in serialized_sources],
            [(1, "https://exa.example/jensen")],
        )
        client.close.assert_awaited_once()

    async def test_followup_stream_places_sources_json_after_timing_footer(self):
        async def fake_followup_stream(**_kwargs):
            yield "Câu trả lời [Nguồn 1]."
            yield '\n\n---SOURCES_JSON---\n[{"index":1,"url":"https://exa.example/source"}]'

        request = main.Request({
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/followup",
            "raw_path": b"/api/followup",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        })

        with (
            patch.object(main, "_load_current_user_for_request", return_value={"id": "user-1"}),
            patch.object(
                main,
                "_run_with_database",
                return_value=(True, "", {"api_key": "test-key"}),
            ),
            patch.object(
                main,
                "_acquire_ai_slot_with_retry",
                new=AsyncMock(return_value=True),
            ),
            patch.object(main, "_release_ai_slot_safely") as release_slot,
            patch.object(core, "followup_ai_engine", new=fake_followup_stream),
        ):
            response = await main.followup_endpoint(
                main.schemas.FollowupRequest(
                    report_id="report-1",
                    question="Câu hỏi",
                ),
                request,
            )
            chunks = [
                chunk async for chunk in response.body_iterator
            ]

        body = "".join(
            chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
            for chunk in chunks
        )
        self.assertLess(body.index("⏱️ TTFT:"), body.index("---SOURCES_JSON---"))
        self.assertEqual(
            json.loads(body.rsplit("---SOURCES_JSON---", 1)[1].strip()),
            [{"index": 1, "url": "https://exa.example/source"}],
        )
        release_slot.assert_called_once()


class ChatStreamPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_chat_places_timing_before_terminal_sources_json_and_persists_it(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        main.database.Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        test_task_manager = main.AsyncTaskManager()
        source = {
            "index": 1,
            "title": "Nguồn đối chiếu",
            "url": "https://example.test/verified",
            "uri": "https://example.test/verified",
            "domain": "example.test",
            "domain_class": "GENERAL_WEB",
        }

        async def fake_ai_engine(**kwargs):
            kwargs["sources_collector"].append(source)
            yield "# Báo cáo kiểm duyệt\n"
            yield "> - **Kết luận chung:** 🟢 [ĐÚNG]\n"
            yield "> - **Thang điểm độ tin cậy:** ⭐ **8/10**\n"
            yield "\n\n---SOU"
            yield "RCES_JSON---\n"
            yield json.dumps([source], ensure_ascii=False)

        request = main.Request({
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/chat",
            "raw_path": b"/api/chat",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 1234),
            "server": ("testserver", 80),
        })
        request.is_disconnected = AsyncMock(return_value=False)
        original_run_with_database = main._run_with_database

        def fake_database_operation(operation, *args, **kwargs):
            if operation is auth.validate_user_api_keys:
                return True, "", {
                    "api_key": "test-key",
                    "exa_api_key": "test-exa-key",
                    "uses_shared_trial": False,
                    "max_prompt_words": 3500,
                    "max_files": 5,
                    "max_url_words": 3500,
                    "max_audio_words": 3500,
                }
            return original_run_with_database(operation, *args, **kwargs)

        try:
            with (
                patch.object(main.database, "SessionLocal", session_factory),
                patch.object(main, "task_manager", test_task_manager),
                patch.object(
                    main,
                    "_load_current_user_for_request",
                    return_value={"id": "chat-stream-user", "username": "chat-user"},
                ),
                patch.object(
                    main,
                    "_run_with_database",
                    side_effect=fake_database_operation,
                ),
                patch.object(
                    main,
                    "_acquire_ai_slot_with_retry",
                    new=AsyncMock(return_value=True),
                ),
                patch.object(main, "_release_ai_slot_safely"),
                patch.object(main.core, "ai_engine", new=fake_ai_engine),
            ):
                response = await main.chat_endpoint(
                    request,
                    prompt="Tuyên bố cần kiểm chứng",
                    urls="[]",
                    url_titles="[]",
                    report_id="",
                    reused_media="[]",
                    benchmark_api_key="",
                    files=[],
                )
                chunks = [
                    chunk async for chunk in response.body_iterator
                ]
                body = "".join(
                    chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
                    for chunk in chunks
                )
                report_id = response.headers["X-Report-Id"]
                await main.await_pending_report_persist(report_id)

            source_marker = "---SOURCES_JSON---"
            self.assertLess(body.index("⏱️ TTFT:"), body.index(source_marker))
            self.assertEqual(
                json.loads(body.rsplit(source_marker, 1)[1].strip()),
                [source],
            )
            self.assertTrue(body.rstrip().endswith("]"))
            task = test_task_manager.get_task_status(report_id)
            self.assertEqual(task["progress_text"], body)

            with session_factory() as session:
                report = session.get(main.models.AuditHistory, report_id)
                self.assertIn("Báo cáo kiểm duyệt", report.ai_analysis)
                self.assertIn("⏱️ TTFT:", report.ai_analysis)
                self.assertLess(
                    report.ai_analysis.index("⏱️ TTFT:"),
                    report.ai_analysis.index(source_marker),
                )
                self.assertEqual(
                    json.loads(report.ai_analysis.rsplit(source_marker, 1)[1].strip())[0]["url"],
                    source["url"],
                )
                self.assertEqual(json.loads(report.sources_verified), [source])
                self.assertTrue(report.verification_hash)
        finally:
            engine.dispose()


class FrontendReportRenderingTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend parser tests.")
    def test_multiple_split_thinking_blocks_sources_and_timing_render_safely(self):
        source_path = Path(__file__).resolve().parents[1] / "client_src" / "app.bundle.js"
        script = r"""
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(process.argv.at(-1), "utf8");
const context = {
    URL,
    NodeFilter: { SHOW_TEXT: 4, FILTER_ACCEPT: 1, FILTER_REJECT: 2 },
    escapeHtml(value) {
        return String(value).replace(/[&<>"']/g, character => ({
            "&": "&amp;", "<": "&lt;", ">": "&gt;",
            '"': "&quot;", "'": "&#39;"
        })[character]);
    },
    cleanCanonicalUrl(value) {
        try { return new URL(value).href; } catch { return ""; }
    },
    marked: { parse: value => value }
};
context.document = {
    createElement() {
        let html = "";
        return {
            set innerHTML(value) { html = value; },
            get innerHTML() { return html; }
        };
    }
};
vm.createContext(context);
function loadFunction(name, endMarker) {
    const start = source.indexOf(`function ${name}(`);
    const end = source.indexOf(endMarker, start);
    if (start < 0 || end < 0) throw new Error(`Could not locate ${name}`);
    vm.runInContext(source.slice(start, end), context);
}
loadFunction("splitThinkingTrace", "function renderThinkingAccordion");
loadFunction("splitSourcesJsonAppendix", "function splitResponseTiming");
loadFunction("splitResponseTiming", "function stripSourcesAccordionMarkup");
loadFunction("renderResponseTiming", "function renderSourcesJsonAccordion");
loadFunction("renderSourcesJsonAccordion", "const SOURCE_APPENDIX_PATTERN");
loadFunction("linkifyInlineSources", "function formatSearchSources");
loadFunction("formatSearchSources", "function formatSearchSourcesBody");
const actualLinkifyInlineSources = context.linkifyInlineSources;

const chunks = [
    "Mở đầu ", "---THINK", "ING_START---lập luận thứ nhất",
    "---THINKING_END--- phần giữa ",
    "---THINKING_START---lập luận thứ hai",
    "---THINKING_END--- kết luận"
];
let streamed = "";
for (const chunk of chunks) {
    streamed += chunk;
    const parsed = context.splitThinkingTrace(streamed);
    if (parsed.report.includes("---THINKING_") ||
        parsed.trace.includes("---THINKING_")) {
        throw new Error("Thinking marker leaked during chunked parsing.");
    }
}
const parsedThinking = context.splitThinkingTrace(streamed);
if (!parsedThinking.trace.includes("lập luận thứ nhất") ||
    !parsedThinking.trace.includes("lập luận thứ hai") ||
    !parsedThinking.report.includes("kết luận") || parsedThinking.inProgress) {
    throw new Error("Multiple thinking blocks were not combined correctly.");
}
const partial = context.splitThinkingTrace(
    "Mở đầu---THINKING_START---đang suy nghĩ---THINKING_EN"
);
if (!partial.inProgress || partial.report.includes("---THINKING") ||
    partial.trace.includes("---THINKING")) {
    throw new Error("A split thinking end marker was exposed.");
}

context.stripSourcesAccordionMarkup = value => value;
context.stripInlineSourceAppendix = value => value;
context.formatSearchSourcesBody = value => value;
context.keepSingleSourcesAccordion = value => value;
context.renderThinkingAccordion = (trace, inProgress) =>
    `<details class="thinking-accordion${inProgress ? " is-thinking" : ""}">` +
    `<div class="thinking-content">${context.escapeHtml(trace)}</div></details>`;
context.linkifyInlineSources = () => {};
const sourceData = {
    index: 1, title: "Nguồn kiểm chứng",
    url: "https://example.test/claim", domain_class: "OFFICIAL_MEDIA"
};
const fullText = "Kết luận [Nguồn 1].\n\n---\n" +
    "**⏱️ TTFT:** 0.10 giây · **Thời gian hoàn tất:** 0.20 giây\n\n" +
    "---SOURCES_JSON---\n" + JSON.stringify([sourceData]);
const html = context.formatSearchSources(
    "---THINKING_START---lập luận A---THINKING_END---" +
    "---THINKING_START---lập luận B---THINKING_END---" + fullText
);
for (const token of [
    'class="thinking-accordion"', 'class="thinking-content"',
    'class="sources-accordion"', 'class="sources-summary-title"',
    'class="sources-card-list"', 'class="source-card-item"',
    'class="source-domain-badge', 'class="response-timing"',
    'href="https://example.test/claim"', "TTFT 0.10 giây",
    "Hoàn tất 0.20 giây"
]) {
    if (!html.includes(token)) throw new Error(`Missing rendered output: ${token}`);
}
if (html.includes("---THINKING_START---") || html.includes("---THINKING_END---")) {
    throw new Error("A thinking marker leaked into rendered HTML.");
}

const fragment = { children: [], appendChild(node) { this.children.push(node); } };
let replacedWith = null;
const textNode = {
    nodeValue: "Nội dung có [Nguồn 1].",
    parentElement: { closest: () => null },
    replaceWith(node) { replacedWith = node; }
};
context.document.createTreeWalker = (_container, _whatToShow, filter) => {
    let visited = false;
    return {
        nextNode() {
            if (visited || filter.acceptNode(textNode) !== context.NodeFilter.FILTER_ACCEPT) {
                return false;
            }
            visited = true;
            this.currentNode = textNode;
            return true;
        }
    };
};
context.document.createDocumentFragment = () => fragment;
context.document.createTextNode = value => ({ textContent: value, nodeType: "text" });
context.document.createElement = tag => ({
    tagName: tag, children: [],
    appendChild(node) { this.children.push(node); }
});
actualLinkifyInlineSources({}, [sourceData]);
const link = replacedWith.children.find(node => node.tagName === "a");
if (!link || link.href !== sourceData.url || link.target !== "_blank" ||
    link.rel !== "noopener noreferrer") {
    throw new Error("Inline source citation does not link to its verified source.");
}
"""
        result = subprocess.run(
            ["node", "-e", script, str(source_path)],
            capture_output=True,
            check=False,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class AvatarApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_avatar_upload_and_delete_update_user_and_file(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        main.database.Base.metadata.create_all(bind=engine)
        test_sessions = sessionmaker(bind=engine, expire_on_commit=False)
        with test_sessions() as session:
            session.add(main.models.User(
                id="avatar-test-user",
                username="avatar_test",
                email="avatar@example.test",
                password_hash="unused",
                created_at="2026-11-29 00:00:00",
            ))
            session.commit()

        def override_db():
            with test_sessions() as session:
                yield session

        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: {"id": "avatar-test-user"}
        )
        main.app.dependency_overrides[main.database.get_db] = override_db
        image_buffer = io.BytesIO()
        Image.new("RGB", (8, 8), color=(12, 180, 210)).save(image_buffer, format="PNG")
        with tempfile.TemporaryDirectory() as avatar_directory:
            try:
                with patch.object(main, "AVATAR_DIR", avatar_directory):
                    transport = httpx.ASGITransport(app=main.app)
                    async with httpx.AsyncClient(
                        transport=transport,
                        base_url="http://testserver",
                    ) as client:
                        uploaded = await client.post(
                            "/api/auth/avatar",
                            files={"file": ("avatar.png", image_buffer.getvalue(), "image/png")},
                        )
                        self.assertEqual(uploaded.status_code, 200, uploaded.text)
                        avatar_url = uploaded.json()["avatar_url"]
                        stored_path = os.path.join(
                            avatar_directory,
                            os.path.basename(avatar_url),
                        )
                        self.assertTrue(os.path.isfile(stored_path))
                        with test_sessions() as session:
                            account = session.execute(
                                select(main.models.User).where(
                                    main.models.User.id == "avatar-test-user"
                                )
                            ).scalar_one()
                            self.assertEqual(account.avatar_url, avatar_url)
                            self.assertEqual(account.to_dict()["avatar_url"], avatar_url)

                        deleted = await client.delete("/api/auth/avatar")
                        self.assertEqual(deleted.status_code, 200, deleted.text)
                        self.assertEqual(deleted.json()["avatar_url"], "")
                        self.assertFalse(os.path.exists(stored_path))
                        with test_sessions() as session:
                            account = session.execute(
                                select(main.models.User).where(
                                    main.models.User.id == "avatar-test-user"
                                )
                            ).scalar_one()
                            self.assertEqual(account.avatar_url, "")
            finally:
                main.app.dependency_overrides.pop(main.get_current_user_dependency, None)
                main.app.dependency_overrides.pop(main.database.get_db, None)
                main.database.Base.metadata.drop_all(bind=engine)
                engine.dispose()


class WhisperFallbackTests(unittest.IsolatedAsyncioTestCase):
    def test_whisper_retries_auto_language_when_voiced_audio_is_empty(self):
        segment = SimpleNamespace(start=0.0, end=1.0, text="English speech")
        model = Mock()
        model.transcribe.side_effect = [([], None), ([segment], None)]
        with (
            patch.object(audio_transcriber, "convert_to_wav_16khz_mono", return_value=b"x" * 64),
            patch.object(audio_transcriber, "_audio_has_voice_signal", return_value=True),
            patch.object(audio_transcriber, "_get_whisper_model", return_value=model),
        ):
            transcript, segments = audio_transcriber.transcribe_audio_with_whisper(
                b"audio bytes" * 8,
                filename="clip.wav",
                language="vi",
            )

        self.assertEqual(transcript, "English speech")
        self.assertEqual(len(segments), 1)
        self.assertEqual(model.transcribe.call_args_list[0].kwargs["language"], "vi")
        self.assertIsNone(model.transcribe.call_args_list[1].kwargs["language"])

    async def test_primary_report_citation_index_matches_sources_json(self):
        client = SimpleNamespace(close=AsyncMock())
        normalized = {
            "contents": [
                {"type": "text", "text": "Tuyên bố"},
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/jpeg;base64,abc"},
                },
            ],
            "text": "Tuyên bố",
            "documents": [],
            "urls": [],
            "media_meta": [],
        }
        plan = {
            "decision": "allow",
            "category": "",
            "is_checkable": True,
            "agent_query": "Kiểm chứng tuyên bố",
            "atomic_claims": ["Tuyên bố"],
            "is_time_sensitive": False,
            "media_observation": None,
        }
        agent_result = {
            "run_id": "run-1",
            "structured": {"verification_status": "verified"},
            "text": "",
            "grounding": [{
                "field": "claim",
                "citations": [{
                    "title": "Nguồn kiểm chứng",
                    "url": "https://example.com/source",
                }],
            }],
        }
        report_messages = []
        stream_options = []
        gatekeeper_mock = AsyncMock(return_value=plan)

        async def report_stream(_client, model, messages, **kwargs):
            self.assertEqual(model, config.OPENROUTER_MODEL)
            report_messages.extend(messages)
            stream_options.append(kwargs)
            delta = SimpleNamespace(
                content=(
                    "---THINKING_END---\n"
                    "# 🛡️ BÁO CÁO KIỂM DUYỆT THÔNG TIN\n"
                    "Thông tin đã đối chiếu [Nguồn 1] "
                    "---THINKING_END------THINKING_END---\n"
                    "> - **Thang điểm độ tin cậy:** ⭐ **8/10**\n"
                ),
                reasoning="Let's craft the thinking trace and duplicate report in English.",
            )
            yield SimpleNamespace(choices=[SimpleNamespace(delta=delta)])

        with (
            patch.object(core, "create_openrouter_client", return_value=client),
            patch.object(
                core, "normalize_input_data", new=AsyncMock(return_value=normalized)
            ),
            patch.object(
                core, "gatekeeper_and_planning", new=gatekeeper_mock
            ),
            patch.object(
                core.exa_search, "run_exa_agent",
                new=AsyncMock(return_value=agent_result),
            ),
            patch.object(core, "_legacy_completion_stream_retry", new=report_stream),
        ):
            output = "".join([
                chunk async for chunk in core.ai_engine(
                    contents=normalized["contents"],
                    raw_prompt="Tuyên bố",
                    media_meta=[{"type": "video"}],
                    user_settings={
                        "api_key": "test-key",
                        "exa_api_key": "test-exa-key",
                        "reasoning_enabled": True,
                        "temperature": 0.7,
                    },
                )
            ])

        sources = json.loads(output.split("---SOURCES_JSON---\n", 1)[1])
        self.assertIn("[Nguồn 1]", output)
        self.assertEqual(sources[0]["index"], 1)
        self.assertEqual(sources[0]["url"], "https://example.com/source")
        self.assertNotIn("[Nguồn #1]", output)
        self.assertIn("thẻ riêng `[Nguồn N]`", report_messages[0]["content"])
        self.assertNotIn("[Nguồn #N]", report_messages[0]["content"])
        self.assertNotIn("thinking trace", output)
        self.assertEqual(output.count("---THINKING_START---"), 1)
        self.assertEqual(output.count("---THINKING_END---"), 1)
        self.assertEqual(output.count("# 🛡️ BÁO CÁO"), 1)
        self.assertLess(
            output.index("---THINKING_END---"),
            output.index("# 🛡️ BÁO CÁO"),
        )
        self.assertEqual(stream_options[0]["max_tokens"], 3072)
        self.assertEqual(stream_options[0]["temperature"], 0.2)
        self.assertEqual(
            stream_options[0]["seed"],
            core._stable_generation_seed("Tuyên bố"),
        )
        self.assertEqual(
            gatekeeper_mock.await_args.kwargs["seed"],
            core._stable_generation_seed("Tuyên bố"),
        )
        system_messages = [message for message in report_messages if message["role"] == "system"]
        self.assertEqual(len(system_messages), 1)
        self.assertTrue(system_messages[0]["content"].startswith(config.CORE_SYSTEM_PROMPT))
        self.assertTrue(
            system_messages[0]["content"].endswith(config.DEFAULT_OUTPUT_FORMAT_PROMPT)
        )
        self.assertEqual(report_messages[0], system_messages[0])
        synthesis_user_text = "\n".join(
            item.get("text", "")
            for item in report_messages[1]["content"]
            if isinstance(item, dict) and item.get("type") == "text"
        )
        self.assertIn("KẾT QUẢ TRA CỨU ĐÃ VIỆT HÓA", synthesis_user_text)
        self.assertNotIn("KẾT QUẢ TRA CỨU ĐÃ VIỆT HÓA", system_messages[0]["content"])
        self.assertEqual(
            stream_options[0]["extra_body"],
            {"reasoning": {"enabled": True, "exclude": True}},
        )
        self.assertIn(
            "viết thẳng báo cáo Markdown 5 mục",
            report_messages[0]["content"],
        )
        self.assertIn(
            "hồ sơ âm học (acoustic profile)",
            report_messages[0]["content"],
        )
        self.assertNotIn(
            "Ứng dụng không cung cấp transcript",
            report_messages[0]["content"],
        )
        client.close.assert_awaited_once()


class ClaimPolarityTests(unittest.TestCase):
    def test_pasted_system_prompt_is_the_runtime_default_without_stale_date(self):
        prompt = config.get_dynamic_system_prompt()
        self.assertIn("BẮT BUỘC 100% TIẾNG VIỆT", prompt)
        self.assertIn("BẮT BUỘC ĐỐI CHIẾU VỚI EXA AGENT", prompt)
        self.assertIn("Khoảng điểm bắt buộc", prompt)
        self.assertIn("video được biểu diễn bằng các khung hình lấy mẫu", prompt)
        self.assertNotIn("2026-11-28T12:27:01+07:00", prompt)
        self.assertEqual(config.get_system_default_config()["system_prompt"], prompt)
        self.assertEqual(config.build_full_system_prompt(), prompt)

    def test_gemma_video_policy_discloses_sampling_and_local_audio_processing(self):
        policy = config.AUDIO_VIDEO_ANALYSIS_POLICY.lower()
        self.assertIn("không bao phủ mọi frame", policy)
        self.assertIn("không nghe trực tiếp âm thanh gốc", policy)
        self.assertIn("hồ sơ âm học", policy)
        self.assertIn("tín hiệu hỗ trợ", policy)

    def test_score_normalization_preserves_claim_verdict_ranges(self):
        ai_claim = (
            "> - **Kết luận chung:** 🟢 [ĐÚNG]\n"
            "> - **Thang điểm độ tin cậy:** ⭐ **1/10**"
        )
        real_claim = (
            "> - **Kết luận chung:** 🔴 [SAI]\n"
            "> - **Thang điểm độ tin cậy:** ⭐ **8/10**"
        )
        normalized_ai_claim = core.normalize_report_scores(ai_claim)
        normalized_real_claim = core.normalize_report_scores(real_claim)
        self.assertEqual(core.extract_verdict_and_score(normalized_ai_claim)["verdict"], "ĐÚNG")
        self.assertEqual(core.extract_verdict_and_score(normalized_ai_claim)["score"], 7)
        self.assertEqual(core.extract_verdict_and_score(normalized_real_claim)["verdict"], "SAI")
        self.assertEqual(core.extract_verdict_and_score(normalized_real_claim)["score"], 2)

    def test_custom_prompt_and_other_saved_settings_are_preserved(self):
        effective = config.get_effective_config({
            "system_prompt": "Prompt cũ",
            "api_key": "saved-key",
            "model": "saved-model",
            "max_prompt_words": 1234,
            "exa_agent_timeout_seconds": 321,
            "exa_max_results": 11,
            "exa_include_domains": "example.com",
            "exa_exclude_domains": "bad.example",
        })
        self.assertEqual(effective["core_system_prompt"], config.CORE_SYSTEM_PROMPT)
        self.assertEqual(effective["output_format_prompt"], config.DEFAULT_OUTPUT_FORMAT_PROMPT)
        self.assertEqual(
            effective["system_prompt"],
            config.build_full_system_prompt(config.DEFAULT_OUTPUT_FORMAT_PROMPT),
        )
        self.assertEqual(effective["api_key"], "saved-key")
        self.assertEqual(effective["model"], "saved-model")
        self.assertEqual(effective["max_prompt_words"], 1234)
        self.assertEqual(effective["exa_agent_timeout_seconds"], 321)
        self.assertEqual(effective["exa_max_results"], 11)
        self.assertEqual(effective["exa_include_domains"], "example.com")
        self.assertEqual(effective["exa_exclude_domains"], "bad.example")
        self.assertEqual(effective["reasoning_enabled"], config.DEFAULT_REASONING_ENABLED)
        self.assertEqual(effective["temperature"], config.DEFAULT_TEMPERATURE)

    def test_system_prompt_split_and_legacy_prompt_never_replace_core_rules(self):
        self.assertTrue(config.SYSTEM_PROMPT_TEMPLATE.startswith(config.CORE_SYSTEM_PROMPT))
        self.assertIn(config.OUTPUT_FORMAT_SECTION_MARKER, config.DEFAULT_OUTPUT_FORMAT_PROMPT)
        legacy_with_format = (
            "Prompt lõi cũ không đáng tin cậy\n\n"
            f"{config.OUTPUT_FORMAT_SECTION_MARKER}\nChỉ hiển thị ba mục."
        )
        self.assertEqual(
            config.resolve_output_format_prompt(legacy_system_prompt=legacy_with_format),
            f"{config.OUTPUT_FORMAT_SECTION_MARKER}\nChỉ hiển thị ba mục.",
        )
        self.assertEqual(
            config.resolve_output_format_prompt(legacy_system_prompt="Prompt cũ"),
            config.DEFAULT_OUTPUT_FORMAT_PROMPT,
        )

    def test_inline_source_citation_does_not_confuse_verdict_score(self):
        report = (
            "🟢 [ĐÚNG]\n"
            "Đây là video AI theo bằng chứng [Nguồn 1].\n"
            "Thang điểm độ tin cậy: 8/10"
        )
        result = core.extract_verdict_and_score(core.normalize_report_scores(report))
        self.assertEqual(result["verdict"], "ĐÚNG")
        self.assertGreaterEqual(result["score"], 7)
        self.assertLessEqual(result["score"], 10)

    def test_source_citation_labels_match_source_json_indices(self):
        sources = [
            {"index": 1, "url": "https://example.com/one", "title": "Một"},
            {"index": 2, "url": "https://example.com/two", "title": "Hai"},
        ]
        evidence = core._format_agent_evidence_for_model(
            {}, sources, core.datetime.datetime.now().astimezone()
        )
        serialized = core._serialize_sources_json(sources, 5)
        source_json = json.loads(serialized.split("---SOURCES_JSON---\n", 1)[1])
        self.assertIn("[Nguồn 1]", evidence)
        self.assertIn("[Nguồn 2]", evidence)
        self.assertNotIn("[Nguồn #", evidence)
        self.assertEqual([source["index"] for source in source_json], [1, 2])


class VideoGatekeeperTests(unittest.IsolatedAsyncioTestCase):
    async def test_gatekeeper_receives_only_processed_video_evidence(self):
        plan_json = json.dumps({
            "decision": "allow",
            "category": None,
            "is_checkable": True,
            "reason": "",
            "agent_query": "",
            "atomic_claims": [],
            "is_time_sensitive": False,
            "media_observation": {
                "scene_description": "Một người phát biểu tại bục.",
                "ocr_text": "Logo trên phông nền.",
                "visual_irregularities": [],
            },
        })
        response = SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=plan_json))
        ])
        create = AsyncMock(return_value=response)
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        result = await core.gatekeeper_and_planning(
            client,
            config.OPENROUTER_MODEL,
            [
                {"type": "text", "text": "Bản gỡ băng lời thoại: phát biểu"},
                {"type": "text", "text": "[ẢNH KEYFRAME #1 - 00:00]"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,abc"}},
            ],
            "đây là video AI",
            media_meta=[{"type": "video"}],
        )

        instructions = create.await_args.kwargs["messages"][0]["content"]
        self.assertIn("chỉ sử dụng những phần thực sự được cung cấp", instructions)
        self.assertEqual(create.await_args.kwargs["model"], config.OPENROUTER_MODEL)
        self.assertEqual(create.await_args.kwargs["max_tokens"], 800)
        self.assertEqual(create.await_args.kwargs["temperature"], 0.1)
        self.assertEqual(create.await_args.kwargs["extra_body"], {})
        planning_content = create.await_args.kwargs["messages"][1]["content"]
        self.assertNotIn("video_url", str(planning_content))
        self.assertIn("đã được xử lý", str(planning_content))
        self.assertIsNotNone(result["media_observation"])
        self.assertNotIn("session_title", result)

    async def test_gatekeeper_retries_without_unsupported_reasoning_setting(self):
        plan_json = json.dumps({
            "decision": "allow",
            "category": None,
            "is_checkable": False,
            "reason": "Không có tuyên bố cần kiểm chứng.",
            "agent_query": "",
            "atomic_claims": [],
            "is_time_sensitive": False,
            "media_observation": {},
        })
        response = SimpleNamespace(choices=[
            SimpleNamespace(message=SimpleNamespace(content=plan_json))
        ])
        create = AsyncMock(side_effect=[
            RuntimeError("reasoning cannot be disabled"),
            response,
        ])
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )

        result = await core.gatekeeper_and_planning(
            client,
            config.DEFAULT_MODEL,
            [{"type": "text", "text": "Xin chào"}],
            "Xin chào",
        )

        self.assertEqual(result["decision"], "allow")
        first_call, retry_call = create.await_args_list
        self.assertEqual(first_call.kwargs["extra_body"], {})
        self.assertEqual(
            retry_call.kwargs["extra_body"],
            {"reasoning": {"effort": "minimal", "exclude": True}},
        )


class LocalMediaRoutingTests(unittest.TestCase):
    def test_audio_upload_uses_local_transcript_and_profile(self):
        with patch.object(
            main.audio_transcriber,
            "process_audio_input_with_timestamps",
            return_value=("recognized words", [], "acoustic profile", {}),
        ):
            content, transcript = main.process_uploaded_file(
                "recording.wav", b"audio-content", "audio/wav"
            )

        self.assertEqual(transcript, "recognized words")
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["type"], "text")
        self.assertIn("recognized words", content[0]["text"])
        self.assertIn("acoustic profile", content[0]["text"])

    def test_video_upload_sends_sampled_frames_with_local_audio_text(self):
        keyframes = [
            {
                "bytes": b"jpeg-frame",
                "timestamp_sec": float(index * 2),
                "timestamp_str": f"00:{index * 2:02d}",
                "frame_index": index,
            }
            for index in range(16)
        ]
        with (
            patch.object(main, "extract_video_keyframes_with_timestamps", return_value=keyframes),
            patch.object(main.audio_transcriber, "extract_audio_from_video_ffmpeg", return_value=b"wav"),
            patch.object(
                main.audio_transcriber,
                "process_audio_input_with_timestamps",
                return_value=("spoken words", [{"start": 0, "end": 1, "text": "spoken words"}], "profile", {}),
            ),
            patch.object(
                main.audio_transcriber,
                "generate_timestamped_transcript_text",
                return_value="[00:00 -> 00:01] spoken words",
            ),
        ):
            content, transcript = main.process_uploaded_file(
                "clip.mp4", b"video-content", "video/mp4"
            )

        images = [item for item in content if item.get("type") == "image_url"]
        self.assertEqual(len(images), 16)
        self.assertTrue(all(item.get("type") != "video_url" for item in content))
        self.assertIn("Số keyframe trích xuất: 16", content[0]["text"])
        self.assertIn("spoken words", str(content))
        self.assertEqual(transcript, "spoken words")


class SingleModelAndVietnameseOutputTests(unittest.IsolatedAsyncioTestCase):
    def test_saved_legacy_models_migrate_to_gemma_and_custom_prompts_are_preserved(self):
        legacy_models = (
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
            "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:paid",
            "google/gemma-4-26b-a4b-it",
            "gemma-4-26b-a4b-it",
            "google/gemma-4-26b-a4b-it:free",
            "",
        )
        for saved_model in legacy_models:
            user = SimpleNamespace(
                get_settings=lambda model=saved_model: {
                    "model": model,
                    "max_files": 3,
                    "system_prompt": "Prompt cũ",
                },
                openrouter_api_key="",
                exa_api_key="",
            )
            with (
                self.subTest(model=saved_model),
                patch.object(auth, "get_user_by_id", return_value=user),
                patch.object(auth, "decrypt_secret", return_value=""),
            ):
                settings = auth.get_user_effective_settings(object(), "user-1")
                self.assertEqual(settings["model"], config.OPENROUTER_MODEL)
                self.assertEqual(settings["max_files"], 3)
                self.assertEqual(settings["core_system_prompt"], config.CORE_SYSTEM_PROMPT)
                self.assertEqual(settings["output_format_prompt"], config.DEFAULT_OUTPUT_FORMAT_PROMPT)
                self.assertEqual(
                    settings["system_prompt"],
                    config.build_full_system_prompt(config.DEFAULT_OUTPUT_FORMAT_PROMPT),
                )

        self.assertEqual(config.OPENROUTER_MODEL, config.DEFAULT_MODEL)
        settings = config.get_effective_config({
            "model": "google/gemma-4-26b-a4b-it",
            "system_prompt": "Prompt cũ",
            "api_key": "user-key",
            "exa_api_key": "exa-key",
            "exa_max_results": 9,
        })
        self.assertEqual(settings["model"], config.OPENROUTER_MODEL)
        self.assertEqual(settings["api_key"], "user-key")
        self.assertEqual(settings["exa_api_key"], "exa-key")
        self.assertEqual(settings["exa_max_results"], 9)
        self.assertEqual(
            settings["system_prompt"],
            config.build_full_system_prompt(config.DEFAULT_OUTPUT_FORMAT_PROMPT),
        )

    def test_save_settings_persists_only_output_format_prompt(self):
        stored_settings = {}
        user = SimpleNamespace(
            openrouter_api_key="",
            exa_api_key="",
            set_settings=lambda values: stored_settings.update(values),
        )
        db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
        custom_output = (
            f"{config.OUTPUT_FORMAT_SECTION_MARKER}\n"
            "Chỉ thay đổi cách trình bày."
        )
        with patch.object(auth, "get_user_by_id", return_value=user):
            saved, _message = auth.save_user_custom_settings(
                db,
                "user-1",
                {
                    "system_prompt": "Core bị client sửa",
                    "output_format_prompt": custom_output,
                },
            )

        self.assertTrue(saved)
        self.assertEqual(stored_settings["output_format_prompt"], custom_output)
        self.assertNotIn("system_prompt", stored_settings)
        self.assertEqual(
            config.build_full_system_prompt(stored_settings["output_format_prompt"]).split(
                config.OUTPUT_FORMAT_SECTION_MARKER, 1
            )[0].strip(),
            config.CORE_SYSTEM_PROMPT,
        )

    def test_valid_custom_model_is_preserved(self):
        custom_model = "anthropic/claude-3.7-sonnet"
        user = SimpleNamespace(
            get_settings=lambda: {"model": custom_model},
            openrouter_api_key="",
            exa_api_key="",
        )
        with (
            patch.object(auth, "get_user_by_id", return_value=user),
            patch.object(auth, "decrypt_secret", return_value=""),
        ):
            settings = auth.get_user_effective_settings(object(), "user-1")

        self.assertEqual(settings["model"], custom_model)
        self.assertEqual(
            config.get_effective_config({"model": custom_model})["model"],
            custom_model,
        )

    def test_exa_evidence_is_labeled_in_vietnamese(self):
        evidence = core._format_agent_evidence_for_model(
            {
                "structured": {
                    "claim_target": "Ông A giữ chức vụ B",
                    "as_of_date": "2026-11-28",
                    "verification_status": "supported",
                    "current_fact_summary": "Nguồn chính thức xác nhận.",
                    "historical_context": "Trước đây có thay đổi.",
                    "claim_checks": [{
                        "sub_claim": "Ông A đang giữ chức vụ B",
                        "finding": "Nguồn xác nhận điều này.",
                        "status": "partial_mismatch",
                        "effective_date": "2026-01-01",
                        "wording_notes": "Prompt dùng phạm vi rộng hơn.",
                    }],
                    "limitations": ["Chưa có nguồn độc lập thứ hai."],
                },
            },
            [{
                "index": 1,
                "title": "Bài viết kiểm chứng",
                "url": "https://example.com/fact",
                "domain_class": "GENERAL_WEB",
            }],
            core.datetime.datetime(2026, 11, 28, tzinfo=core.datetime.timezone.utc),
        )
        self.assertIn("Trạng thái xác minh: Được xác nhận", evidence)
        self.assertIn("Lệch câu chữ hoặc phạm vi", evidence)
        self.assertIn("Danh sách nguồn đối chiếu", evidence)
        self.assertIn("[Nguồn 1]", evidence)
        for internal_label in (
            "verification_status",
            "claim_target",
            "current_fact_summary",
            "claim_checks",
            "partial_mismatch",
            "grounding",
        ):
            self.assertNotIn(internal_label, evidence)

    def test_cjk_filter_translates_leaks_and_preserves_input_quotes(self):
        output_filter = core.VietnameseCJKOutputFilter([
            "Trích dẫn nguyên văn: 断言",
        ])
        chunks = [
            output_filter.feed("Trích dẫn: 断"),
            output_filter.feed("言; model sinh 判断 và 事实."),
            output_filter.feed(" Ký tự lạc 中"),
            output_filter.flush(),
        ]
        self.assertEqual(
            "".join(chunks),
            "Trích dẫn: 断言; model sinh nhận định và sự thật. Ký tự lạc ",
        )

    def test_credit_error_explains_free_slug_and_token_budget(self):
        message = core.format_friendly_ai_error(RuntimeError("HTTP 402"))
        self.assertIn(":free", message)
        self.assertIn("credit", message)
        self.assertIn("max_tokens", message)

    async def test_stream_requests_are_bounded_and_disable_reasoning(self):
        async def response_stream():
            yield SimpleNamespace(choices=[])

        create = AsyncMock(return_value=response_stream())
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )
        chunks = [
            chunk async for chunk in core._legacy_completion_stream_retry(
                client,
                "google/gemma-4-26b-a4b-it",
                [],
                max_tokens=5000,
                max_retries=1,
            )
        ]
        self.assertEqual(len(chunks), 1)
        kwargs = create.await_args.kwargs
        self.assertEqual(kwargs["model"], config.OPENROUTER_MODEL)
        self.assertEqual(kwargs["max_tokens"], 3500)
        self.assertEqual(kwargs["temperature"], 0.2)
        self.assertEqual(
            kwargs["extra_body"],
            {},
        )

    async def test_stream_retries_without_unsupported_reasoning_parameters(self):
        async def response_stream():
            yield SimpleNamespace(choices=[])

        create = AsyncMock(side_effect=[
            RuntimeError("unsupported extra_body reasoning parameter"),
            response_stream(),
        ])
        client = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(create=create)
            )
        )
        _ = [
            chunk async for chunk in core._legacy_completion_stream_retry(
                client,
                config.OPENROUTER_MODEL,
                [],
                max_retries=1,
            )
        ]
        first_call, retry_call = create.await_args_list
        self.assertIn("extra_body", first_call.kwargs)
        self.assertNotIn("extra_body", retry_call.kwargs)
        self.assertEqual(retry_call.kwargs["max_tokens"], 3072)


class HistoryTitleAndUrlPreviewTests(unittest.TestCase):
    def test_short_history_terms_ignore_boilerplate_substrings(self):
        records = [
            {
                "id": "noise",
                "query": "Tin bài khác",
                "raw_prompt": "Nội dung tải về bị sai",
                "report_summary": "FACTAI SHIELD — BÁO CÁO KIỂM DUYỆT THÔNG TIN",
                "full_report": (
                    "# FACTAI SHIELD\n"
                    "BÁO CÁO KIỂM DUYỆT THÔNG TIN\n"
                    "Thông tin tải về có thể sai.\n"
                    "---THINKING_START---\nCó nhắc đến AI ở đây.\n"
                    "---THINKING_END---\n"
                    "---SOURCES_JSON---\n[{\"title\":\"AI source\"}]"
                ),
                "media": [],
                "urls": [],
            },
            {
                "id": "hit",
                "session_title": "Kiểm chứng video AI Jensen Huang",
                "query": "Đoạn phát biểu tại sự kiện",
                "raw_prompt": "Đây là video AI",
                "report_summary": "Có phân tích video.",
                "full_report": "Một người phát biểu trên sân khấu.",
                "media": [{"filename": "clip.mp4"}],
                "urls": [],
            },
        ]
        with patch.object(core, "get_user_history", return_value=records):
            results = core.search_user_history(None, "user-1", "AI")
        self.assertEqual([item["id"] for item in results], ["hit"])
        forum_records = [
            {"id": "noise", "content": "sai tải hiện tại"},
            {"id": "hit", "content": "Tin AI đang được thảo luận"},
        ]
        with patch.object(core, "get_forum_posts", return_value=forum_records):
            forum_results = core.search_forum_posts(None, "AI")
        self.assertEqual([item["id"] for item in forum_results], ["hit"])

    def test_search_ignores_ai_reports_but_matches_original_prompts(self):
        history_items = [
            {
                "id": "report-only",
                "query": "Bài đăng không có từ khóa",
                "full_report": "Từ khóa bí mật",
                "report_summary": "Từ khóa bí mật",
            },
            {
                "id": "prompt-match",
                "query": "Từ khóa bí mật trong prompt",
                "full_report": "Báo cáo khác",
            },
        ]
        forum_items = [
            {
                "id": "forum-report-only",
                "content": "Nội dung gốc không có từ khóa",
                "full_report": "Từ khóa bí mật",
                "report_summary": "Từ khóa bí mật",
            },
            {
                "id": "forum-prompt-match",
                "raw_prompt": "Từ khóa bí mật trong bài đăng",
                "full_report": "Báo cáo khác",
            },
        ]
        with (
            patch.object(core, "get_user_history", return_value=history_items),
            patch.object(core, "get_forum_posts", return_value=forum_items),
        ):
            history = core.search_user_history(None, "user-1", "bí mật")
            forum = core.search_forum_posts(None, "bí mật")
        self.assertEqual([item["id"] for item in history], ["prompt-match"])
        self.assertEqual([item["id"] for item in forum], ["forum-prompt-match"])

    def test_fast_session_title_uses_url_topic_and_hides_raw_paths(self):
        url = "https://vnexpress.net/nvidia-ra-mat-chip-moi-482193.html"
        title = core.build_fast_session_title(
            "Hãy kiểm tra giúp tôi " + url,
            [url],
            [],
            [{"url": url, "title": "Nvidia ra mắt chip AI mới"}],
        )
        self.assertIn("Nvidia", title)
        self.assertNotIn("https://", title)
        self.assertNotIn("482193", title)

        media_title = core.build_fast_session_title(
            "đây là video AI",
            [],
            [{"type": "video", "filename": "1764212345_clip_demo.mp4"}],
        )
        self.assertIn("video", media_title.lower())
        self.assertNotEqual(media_title.lower(), "đây là video ai")
        self.assertNotIn("1764212345", media_title)
        self.assertNotIn("\\", media_title)

    def test_fast_session_title_prefers_clean_text_then_sanitizes_file_only(self):
        text_title = core.build_fast_session_title(
            "Kiểm tra giúp tôi thông tin ông Jensen Huang không còn làm CEO NVIDIA nữa "
            "/uploads/1764123456_video_demo.mp4",
            media_meta=[{
                "type": "video",
                "filename": "/uploads/1764123456_video_demo.mp4",
            }],
        )
        self.assertEqual(
            text_title,
            "Ông Jensen Huang không còn làm CEO NVIDIA nữa",
        )
        file_title = core.build_fast_session_title(
            "",
            media_meta=[{
                "type": "video",
                "filename": "/uploads/1764123456_video_demo.mp4",
            }],
        )
        self.assertEqual(file_title, "Video: video_demo.mp4")

    def test_url_preview_extracts_title_and_rejects_private_hosts(self):
        url = "https://example.com/nvidia-chip"
        html = (
            '<html><head><meta property="og:title" content="Nvidia ra mắt chip mới">'
            "<title>Tiêu đề dự phòng</title></head></html>"
        ).encode()

        class FakeResponse:
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def read(self, size):
                self.asserted_size = size
                return html[:size]

        opener = SimpleNamespace(open=lambda *_args, **_kwargs: FakeResponse())
        with (
            patch.object(core, "_is_public_preview_host", return_value=True),
            patch.object(core, "build_opener", return_value=opener),
        ):
            self.assertEqual(core.fetch_url_preview_title(url), "Nvidia ra mắt chip mới")

        with (
            patch.object(core, "_is_public_preview_host", return_value=False),
            patch.object(core, "build_opener") as open_mock,
        ):
            with self.assertRaises(ValueError):
                core.fetch_url_preview_title("http://127.0.0.1/admin")
            open_mock.assert_not_called()

    def test_gemma_reasoning_and_temperature_defaults_are_safe(self):
        effective = config.get_effective_config()
        self.assertFalse(effective["reasoning_enabled"])
        self.assertEqual(effective["temperature"], 0.2)


if __name__ == "__main__":
    unittest.main()
