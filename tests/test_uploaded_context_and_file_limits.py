import asyncio
from io import BytesIO
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from starlette.datastructures import Headers, UploadFile

import auth
import config
import core
import database
import main
import schemas


def _report(verdict: str, badge: str, score: int) -> str:
    return (
        "# 🛡️ BÁO CÁO KIỂM DUYỆT THÔNG TIN - FACTAI SHIELD\n"
        "> 📊 **ĐÁNH GIÁ TỔNG QUAN**\n"
        f"> - **Kết luận chung:** {badge} [{verdict}]\n"
        f"> - **Thang điểm độ tin cậy:** ⭐ **{score}/10**\n"
        "### 📥 1. TỔNG QUAN DỮ LIỆU ĐẦU VÀO\nNội dung đầu vào.\n"
        "### 🔎 2. PHÂN TÍCH VÀ ĐỐI CHIẾU\nPhân tích bằng chứng.\n"
        "### 🔵 3. ĐÚNG Ở ĐÂU / SAI Ở ĐÂU\nCác phần được đối chiếu.\n"
        "### 📊 4. CƠ SỞ ĐIỂM SỐ & RỦI RO\nCơ sở đánh giá.\n"
        "### 🛡️ 5. KHUYẾN NGHỊ\nKhuyến nghị phù hợp.\n"
    )


class UploadedContextReviewTests(unittest.IsolatedAsyncioTestCase):
    async def _run_context_case(
        self,
        verdict: str,
        badge: str,
        score: int,
        public_claim: bool = True,
    ):
        prompt = "PROMPT_PRIVATE_USER_CLAIM"
        prompt_attachment = "PROMPT_ATTACHMENT_PRIVATE"
        context = (
            "--- NỘI DUNG TỆP (report.txt) ---\n"
            "Tài liệu công bố số liệu năm 2025.\n"
            "--- KẾT THÚC TỆP ---"
        )
        plan = {
            "decision": "allow",
            "category": "",
            "is_checkable": True,
            "agent_query": "Kiểm chứng số liệu công bố năm 2025" if public_claim else "",
            "atomic_claims": ["Số liệu công bố năm 2025"] if public_claim else [],
            "is_time_sensitive": False,
        }
        source = {
            "field": "số liệu năm 2025",
            "citations": [{
                "url": "https://example.com/report",
                "title": "Báo cáo công khai",
            }],
        }
        exa_mock = AsyncMock(return_value={
            "run_id": "exa-context-run",
            "structured": {"verification_status": "verified"},
            "text": "Bằng chứng công khai",
            "grounding": [source],
        })
        ai_messages = []
        trust_report = _report(verdict, badge, score)
        comparison_report = _report("ĐÚNG", "🟢", 8)

        def fake_stream(_client, _model, messages, **_kwargs):
            ai_messages.append(messages)
            report = trust_report if len(ai_messages) == 1 else comparison_report

            async def stream():
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content=report)
                )])

            return stream()

        with (
            patch.object(core, "create_openrouter_client", return_value=object()),
            patch.object(
                core,
                "gatekeeper_and_planning",
                new=AsyncMock(return_value=plan),
            ) as gatekeeper,
            patch.object(core.exa_search, "run_exa_agent", new=exa_mock),
            patch.object(core, "_legacy_completion_stream_retry", side_effect=fake_stream),
        ):
            chunks = [
                chunk async for chunk in core.ai_engine(
                    contents=[{"type": "text", "text": prompt_attachment}],
                    context_files_content=[{"type": "text", "text": context}],
                    use_uploaded_context=True,
                    raw_prompt=prompt,
                    media_meta=[{
                        "type": "document",
                        "filename": "report.txt",
                        "role": "context",
                    }],
                    reference_context_parts=[{
                        "type": "text",
                        "text": context,
                    }],
                    reference_context_text="CONTEXT_TEXT_PRIVATE",
                    context_media_meta=[{
                        "type": "document",
                        "filename": "report.txt",
                        "role": "context",
                    }],
                    user_settings={
                        "api_key": "test-key",
                        "exa_api_key": "test-exa-key",
                    },
                )
            ]

        return "".join(chunks), ai_messages, exa_mock, gatekeeper, prompt

    async def test_false_context_stops_before_prompt_comparison(self):
        output, messages, exa, _gatekeeper, prompt = await self._run_context_case(
            "SAI", "🔴", 1
        )

        self.assertEqual(len(messages), 1)
        self.assertEqual(exa.await_count, 1)
        self.assertNotIn(prompt, json.dumps(messages[0], ensure_ascii=False))
        self.assertNotIn("PROMPT_ATTACHMENT_PRIVATE", json.dumps(messages[0], ensure_ascii=False))
        self.assertIn("CONTEXT_TEXT_PRIVATE", json.dumps(messages[0], ensure_ascii=False))
        self.assertIn("Ngữ cảnh được nạp bị phát hiện SAI", output)
        self.assertIn("từ chối", output.lower())
        self.assertNotIn("được xem là nguồn đủ tin cậy", output)
        self.assertIn("### 📥 1.", output)
        self.assertIn("### 🛡️ 5.", output)
        self.assertIn("---SOURCES_JSON---", output)

    async def test_unknown_partial_and_true_contexts_continue_without_prompt_exa(self):
        cases = [
            ("CHƯA THỂ XÁC ĐỊNH", "🟡", 5),
            ("ĐÚNG MỘT PHẦN", "🔵", 5),
            ("ĐÚNG", "🟢", 8),
        ]
        for verdict, badge, score in cases:
            with self.subTest(verdict=verdict):
                output, messages, exa, gatekeeper, prompt = await self._run_context_case(
                    verdict, badge, score
                )
                self.assertEqual(len(messages), 2)
                self.assertEqual(exa.await_count, 1)
                self.assertEqual(gatekeeper.await_count, 1)
                self.assertIn(prompt, json.dumps(messages[1], ensure_ascii=False))
                self.assertIn("PROMPT_ATTACHMENT_PRIVATE", json.dumps(messages[1], ensure_ascii=False))
                self.assertIn("CONTEXT_TEXT_PRIVATE", json.dumps(messages[1], ensure_ascii=False))
                self.assertNotIn(prompt, exa.await_args.args[0])
                self.assertIn("không chạy Exa cho prompt", output)
                self.assertTrue(output.endswith("---SOURCES_JSON---\n[]"))

    async def test_internal_context_defaults_unknown_and_skips_exa(self):
        output, messages, exa, _gatekeeper, _prompt = await self._run_context_case(
            "CHƯA THỂ XÁC ĐỊNH", "🟡", 5, public_claim=False
        )
        self.assertEqual(len(messages), 2)
        self.assertEqual(exa.await_count, 0)
        self.assertIn("tài liệu nội bộ", output)

    async def _run_chat_upload_case(
        self,
        *,
        use_uploaded_context,
        context_text="",
        include_context_file=False,
    ):
        captured = {}

        async def fake_ai_engine(**kwargs):
            captured["ai"] = kwargs
            yield "# Báo cáo kiểm duyệt\n"
            yield "---SOURCES_JSON---\n[]"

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
                    "max_file_words": 6000,
                }
            if operation is core.create_initial_fact_check:
                captured["initial_metadata"] = kwargs["media_meta"]
            return None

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
        prompt_file = UploadFile(
            filename="prompt.txt",
            file=BytesIO(b"prompt file"),
            headers=Headers({"content-type": "text/plain"}),
        )
        context_file = UploadFile(
            filename="context.txt",
            file=BytesIO(b"context file"),
            headers=Headers({"content-type": "text/plain"}),
        )

        def process_file(filename, _data, _content_type):
            return ([{"type": "text", "text": f"FILE_CONTENT:{filename}"}], filename)

        with tempfile.TemporaryDirectory() as upload_dir:
            os.makedirs(upload_dir, exist_ok=True)
            with (
                patch.object(main, "UPLOAD_DIR", upload_dir),
                patch.object(main, "task_manager", main.AsyncTaskManager()),
                patch.object(
                    main,
                    "_load_current_user_for_request",
                    return_value={"id": "context-isolation-user", "username": "tester"},
                ),
                patch.object(main, "_run_with_database", side_effect=fake_database_operation),
                patch.object(
                    main,
                    "_acquire_ai_slot_with_retry",
                    new=AsyncMock(return_value=True),
                ),
                patch.object(main, "_release_ai_slot_safely"),
                patch.object(main, "_persist_chat_status_async", new=AsyncMock()),
                patch.object(main, "_schedule_report_persist"),
                patch.object(main.core, "ai_engine", new=fake_ai_engine),
                patch.object(main, "process_uploaded_file", side_effect=process_file),
                patch.object(
                    main,
                    "_limit_uploaded_document",
                    side_effect=lambda parts, text, *_args: (parts, text),
                ),
            ):
                response = await main.chat_endpoint(
                    request,
                    prompt="PROMPT_CLAIM",
                    urls="[]",
                    url_titles="[]",
                    report_id="",
                    reused_media="[]",
                    use_uploaded_context="true" if use_uploaded_context else "false",
                    context_text=context_text,
                    context_urls="[]",
                    reused_context_media="[]",
                    benchmark_api_key="",
                    files=[prompt_file],
                    context_files=[context_file] if include_context_file else [],
                )
                chunks = [chunk async for chunk in response.body_iterator]
                self.assertTrue(chunks)
        return captured

    async def test_chat_keeps_prompt_upload_and_explicit_context_separate(self):
        captured = await self._run_chat_upload_case(
            use_uploaded_context=True,
            context_text="CONTEXT_TEXT_PRIVATE",
            include_context_file=True,
        )
        ai_args = captured["ai"]
        prompt_contents = json.dumps(ai_args["contents"], ensure_ascii=False)
        context_parts = json.dumps(ai_args["reference_context_parts"], ensure_ascii=False)
        self.assertIn("PROMPT_CLAIM", prompt_contents)
        self.assertIn("FILE_CONTENT:prompt.txt", prompt_contents)
        self.assertNotIn("CONTEXT_TEXT_PRIVATE", prompt_contents)
        self.assertNotIn("FILE_CONTENT:context.txt", prompt_contents)
        self.assertIn("CONTEXT_TEXT_PRIVATE", ai_args["reference_context_text"])
        self.assertIn("FILE_CONTENT:context.txt", context_parts)
        roles = {item["filename"]: item["role"] for item in captured["initial_metadata"]}
        self.assertEqual(roles["prompt.txt"], "prompt")
        self.assertEqual(roles["context.txt"], "context")
        self.assertEqual(roles["Văn bản ngữ cảnh đối chiếu"], "context")

    async def test_legacy_uploaded_context_falls_back_to_prompt_files(self):
        captured = await self._run_chat_upload_case(
            use_uploaded_context=True,
            include_context_file=False,
        )
        ai_args = captured["ai"]
        self.assertNotIn("FILE_CONTENT:prompt.txt", json.dumps(ai_args["contents"]))
        self.assertIn(
            "FILE_CONTENT:prompt.txt",
            json.dumps(ai_args["reference_context_parts"]),
        )
        self.assertEqual(
            captured["initial_metadata"][0]["role"],
            "context",
        )

    async def test_file_word_setting_expands_core_context_budget(self):
        document_text = "Nội dung dài " * 3000
        normalized = {
            "contents": [{
                "type": "text",
                "text": (
                    "--- NỘI DUNG TỆP (long.txt) ---\n"
                    f"{document_text}\n--- KẾT THÚC TỆP ---"
                ),
            }],
            "documents": [{"title": "long.txt", "content": document_text}],
            "urls": [],
            "media_meta": [{"type": "document", "filename": "long.txt"}],
            "truncated": False,
        }
        plan = {
            "decision": "allow",
            "category": "",
            "is_checkable": True,
            "agent_query": "",
            "atomic_claims": [],
            "is_time_sensitive": False,
        }

        async def report_stream(_client, _model, _messages, **_kwargs):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(
                content=_report("CHƯA THỂ XÁC ĐỊNH", "🟡", 5)
            ))])

        with (
            patch.object(core, "create_openrouter_client", return_value=object()),
            patch.object(
                core,
                "normalize_input_data",
                new=AsyncMock(return_value=normalized),
            ) as normalize,
            patch.object(
                core,
                "gatekeeper_and_planning",
                new=AsyncMock(return_value=plan),
            ),
            patch.object(core, "_legacy_completion_stream_retry", new=report_stream),
            patch.object(
                core,
                "_fit_context_to_token_budget",
                wraps=core._fit_context_to_token_budget,
            ) as fit_context,
        ):
            _output = "".join([
                chunk async for chunk in core.ai_engine(
                    contents=normalized["contents"],
                    raw_prompt="Summarize this document",
                    media_meta=normalized["media_meta"],
                    user_settings={
                        "api_key": "test-key",
                        "max_file_words": 20000,
                    },
                )
            ])

        self.assertGreaterEqual(normalize.await_args.kwargs["max_chars"], 120000)
        self.assertEqual(fit_context.call_args.kwargs["max_tokens"], 48000)


class FileLimitAndInspectTests(unittest.TestCase):
    def test_document_truncation_uses_word_limit_and_reports_actual_size(self):
        source = " ".join("w" for _ in range(501))
        parts = [{
            "type": "text",
            "text": f"--- NỘI DUNG TỆP (large.txt) ---\n{source}\n--- KẾT THÚC TỆP ---",
        }]

        limited_parts, limited_text = main._limit_uploaded_document(
            parts, source, "large.txt", 500
        )

        self.assertEqual(len(limited_text.split("[HỆ THỐNG]")[0].split()), 500)
        self.assertIn("có 501 từ", limited_text)
        self.assertIn("đã giới hạn nội dung tệp", limited_parts[0]["text"].lower())

    def test_file_word_setting_round_trips_config_api_and_reset(self):
        saved = {}
        original_overrides = dict(main.app.dependency_overrides)
        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: {"id": "settings-user"}
        )
        main.app.dependency_overrides[database.get_db] = lambda: object()

        def get_settings(_db, _user_id, mask):
            settings = config.get_effective_config(saved)
            if mask:
                settings["api_key"] = ""
                settings["exa_api_key"] = ""
            return settings

        def save_settings(_db, _user_id, values):
            saved.update(values)
            return True, "saved"

        def reset_settings(_db, _user_id):
            saved.clear()
            return True, "reset"

        async def exercise_api():
            with (
                patch.object(auth, "get_user_effective_settings", side_effect=get_settings),
                patch.object(auth, "save_user_custom_settings", side_effect=save_settings),
                patch.object(auth, "reset_user_custom_settings", side_effect=reset_settings),
            ):
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=main.app),
                    base_url="http://testserver",
                ) as client:
                    initial = await client.get("/api/config")
                    self.assertEqual(
                        initial.json()["max_file_words"],
                        config.DEFAULT_MAX_FILE_WORDS,
                    )
                    response = await client.post(
                        "/api/config",
                        json={"model": config.DEFAULT_MODEL, "max_file_words": 12345},
                    )
                    self.assertEqual(response.status_code, 200)
                    current = await client.get("/api/config")
                    self.assertEqual(current.json()["max_file_words"], 12345)

                    reset = await client.post("/api/config/reset")
                    self.assertEqual(reset.status_code, 200)
                    self.assertEqual(
                        reset.json()["default_config"]["max_file_words"],
                        config.DEFAULT_MAX_FILE_WORDS,
                    )

        try:
            asyncio.run(exercise_api())
        finally:
            main.app.dependency_overrides.clear()
            main.app.dependency_overrides.update(original_overrides)

    def test_auth_settings_uses_default_file_limit_for_legacy_payloads(self):
        stored = {}
        user = SimpleNamespace(
            openrouter_api_key="",
            exa_api_key="",
            set_settings=lambda values: stored.update(values),
        )
        db = SimpleNamespace(commit=lambda: None, rollback=lambda: None)
        with patch.object(auth, "get_user_by_id", return_value=user):
            success, _message = auth.save_user_custom_settings(db, "user-1", {})
        self.assertTrue(success)
        self.assertEqual(
            stored["max_file_words"],
            config.DEFAULT_MAX_FILE_WORDS,
        )

    def test_file_inspect_counts_extracted_pdf_text_and_requires_same_origin(self):
        pdf_body = "[Trang 1]\n" + ("Nội dung có thể đọc được. " * 5)
        pdf_parts = [{
            "type": "text",
            "text": (
                "--- NỘI DUNG TỆP PDF (report.pdf) ---\n"
                f"{pdf_body}\n"
                "--- KẾT THÚC TỆP PDF ---"
            ),
        }]
        extracted = "[Tệp PDF report.pdf; 1 ảnh trang đã trích xuất để phân tích thị giác.]"
        original_overrides = dict(main.app.dependency_overrides)
        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: {"id": "inspect-user"}
        )
        try:
            with patch.object(
                main,
                "process_uploaded_file",
                return_value=(pdf_parts, extracted),
            ):
                async def exercise_api():
                    async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=main.app),
                        base_url="http://testserver",
                    ) as client:
                        denied = await client.post(
                            "/api/files/inspect",
                            files={"file": ("report.pdf", b"pdf", "application/pdf")},
                        )
                        self.assertEqual(denied.status_code, 403)

                        response = await client.post(
                            "/api/files/inspect",
                            headers={"Origin": "http://testserver"},
                            files={"file": ("report.pdf", b"pdf", "application/pdf")},
                        )
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(
                            response.json()["char_count"],
                            len(pdf_body.rstrip()),
                        )
                        self.assertTrue(response.json()["has_text"])
                        self.assertFalse(response.json()["is_scanned_pdf"])

                asyncio.run(exercise_api())
        finally:
            main.app.dependency_overrides.clear()
            main.app.dependency_overrides.update(original_overrides)


if __name__ == "__main__":
    unittest.main()
