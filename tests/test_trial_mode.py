import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, delete, inspect, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth
import config
import database
import main
import models


class TrialAccountTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(
            bind=self.engine,
            expire_on_commit=False,
        )
        with self.session_factory() as session:
            session.add(models.User(
                id="trial-user",
                username="trial-user",
                email="trial-user@example.test",
                password_hash="unused",
                created_at="2026-11-30 00:00:00",
            ))
            session.commit()

    def tearDown(self):
        self.engine.dispose()

    def test_shared_default_keys_allow_two_uses_and_history_deletion_does_not_reset(self):
        with (
            patch.object(config, "OPENROUTER_API_KEY", "system-openrouter"),
            patch.object(config, "EXA_API_KEY", "system-exa"),
            patch.object(config, "TRIAL_MAX_USES", 2),
            self.session_factory() as session,
        ):
            settings = auth.get_user_effective_settings(
                session, "trial-user", mask=False
            )
            self.assertEqual(settings["api_key"], "system-openrouter")
            self.assertEqual(settings["exa_api_key"], "system-exa")
            self.assertFalse(settings["has_user_openrouter_key"])
            self.assertFalse(settings["has_user_exa_key"])
            self.assertTrue(settings["system_trial_available"])

            valid, _, validated_settings = auth.validate_user_api_keys(
                session, "trial-user"
            )
            self.assertTrue(valid)
            self.assertTrue(validated_settings["uses_shared_trial"])

            session.add(models.AuditHistory(
                id="trial-history",
                user_id="trial-user",
                username="trial-user",
                user_prompt="Bài kiểm tra",
                query_input="Bài kiểm tra",
                created_at="2026-11-30 00:00:00",
                status=config.TASK_STATUS_COMPLETED,
                ai_analysis="Kết quả",
                report_summary="Tóm tắt",
            ))
            session.commit()

            self.assertEqual(auth.consume_user_trial_use(session, "trial-user"), (True, 1))
            self.assertEqual(auth.consume_user_trial_use(session, "trial-user"), (True, 0))
            session.execute(
                delete(models.AuditHistory).where(
                    models.AuditHistory.user_id == "trial-user"
                )
            )
            session.commit()

            user = session.execute(
                select(models.User).where(models.User.id == "trial-user")
            ).scalar_one()
            self.assertEqual(user.trial_uses_used, 2)
            self.assertEqual(user.to_dict()["trial_uses_used"], 2)
            cleaned_user = auth.clean_user_data(user)
            self.assertEqual(cleaned_user["trial_uses_used"], 2)
            self.assertEqual(cleaned_user["trial_max_uses"], 2)
            self.assertEqual(cleaned_user["trial_remaining"], 0)
            valid, message, _ = auth.validate_user_api_keys(session, "trial-user")
            self.assertFalse(valid)
            self.assertIn("2 lượt dùng thử miễn phí", message)
            self.assertIn("regenerate", message)
            self.assertFalse(auth.consume_user_trial_use(session, "trial-user")[0])

    def test_personal_keys_are_masked_and_not_limited_by_trial_count(self):
        with (
            patch.object(config, "OPENROUTER_API_KEY", "system-openrouter"),
            patch.object(config, "EXA_API_KEY", "system-exa"),
            patch.object(config, "TRIAL_MAX_USES", 2),
            self.session_factory() as session,
        ):
            user = session.get(models.User, "trial-user")
            user.openrouter_api_key = auth.encrypt_secret("personal-openrouter")
            user.exa_api_key = auth.encrypt_secret("personal-exa")
            user.trial_uses_used = 8
            session.commit()

            effective = auth.get_user_effective_settings(
                session, "trial-user", mask=False
            )
            self.assertEqual(effective["api_key"], "personal-openrouter")
            self.assertEqual(effective["exa_api_key"], "personal-exa")
            valid, _, settings = auth.validate_user_api_keys(session, "trial-user")
            self.assertTrue(valid)
            self.assertFalse(settings["uses_shared_trial"])

            masked = auth.get_user_effective_settings(
                session, "trial-user", mask=True
            )
            self.assertEqual(masked["api_key"], "******")
            self.assertEqual(masked["exa_api_key"], "******")
            self.assertTrue(masked["has_user_openrouter_key"])
            self.assertTrue(masked["has_user_exa_key"])

            def override_db():
                with self.session_factory() as request_session:
                    yield request_session

            main.app.dependency_overrides[database.get_db] = override_db
            main.app.dependency_overrides[main.get_current_user_dependency] = (
                lambda: {"id": "trial-user"}
            )
            try:
                with TestClient(main.app) as client:
                    personal_key_response = client.get("/api/config")
                    self.assertEqual(
                        personal_key_response.json()["api_key"], "******"
                    )
                    self.assertEqual(
                        personal_key_response.json()["exa_api_key"], "******"
                    )

                    user.openrouter_api_key = ""
                    user.exa_api_key = ""
                    session.commit()
                    response = client.get("/api/config")
            finally:
                main.app.dependency_overrides.clear()

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["api_key"], "")
            self.assertEqual(response.json()["exa_api_key"], "")
            self.assertFalse(response.json()["has_user_openrouter_key"])
            self.assertFalse(response.json()["has_user_exa_key"])

    def test_existing_users_receive_trial_column_during_migration(self):
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "ALTER TABLE users DROP COLUMN trial_uses_used"
            )
        with (
            patch.object(database, "engine", self.engine),
            patch.object(database, "TURSO_URL", ""),
            patch.object(database, "TURSO_AUTH_TOKEN", ""),
        ):
            database.init_db()

        columns = {
            column["name"] for column in inspect(self.engine).get_columns("users")
        }
        self.assertIn("trial_uses_used", columns)
        with self.session_factory() as session:
            user = session.execute(
                select(models.User).where(models.User.id == "trial-user")
            ).scalar_one()
            self.assertEqual(user.trial_uses_used, 0)


class TrialQueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        async with main._trial_queue_lock:
            main._trial_queue_tickets.clear()

    async def asyncTearDown(self):
        async with main._trial_queue_lock:
            main._trial_queue_tickets.clear()

    async def test_queue_is_fifo_and_rejects_only_when_capacity_is_full(self):
        with patch.object(config, "TRIAL_QUEUE_MAX_SIZE", 2):
            first = await main._reserve_trial_queue_ticket()
            second = await main._reserve_trial_queue_ticket()
            rejected = await main._reserve_trial_queue_ticket()

        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertIsNone(rejected)
        self.assertEqual(await main._trial_queue_position(first), 1)
        self.assertEqual(await main._trial_queue_position(second), 2)

        acquired_order = []

        class FakeRequest:
            def __init__(self, name):
                self.name = name

            async def is_disconnected(self):
                return False

        async def fake_acquire(cancelled_check, wait_if_busy):
            self.assertTrue(wait_if_busy)
            acquired_order.append(cancelled_check.__self__.name)
            await asyncio.sleep(0)
            return True

        with (
            patch.object(config, "TRIAL_QUEUE_TIMEOUT_SECONDS", 10),
            patch.object(main, "_acquire_ai_slot_with_retry", new=fake_acquire),
        ):
            first_task = asyncio.create_task(
                main._acquire_trial_ai_slot(first, FakeRequest("first"))
            )
            second_task = asyncio.create_task(
                main._acquire_trial_ai_slot(second, FakeRequest("second"))
            )
            self.assertEqual(await asyncio.gather(first_task, second_task), [True, True])

        self.assertEqual(acquired_order, ["first", "second"])
        self.assertIsNone(await main._trial_queue_position(first))
        self.assertIsNone(await main._trial_queue_position(second))

    async def test_chat_queues_when_capacity_exists_and_refunds_on_pre_ai_cancel(self):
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
        registered_refunds = []
        acquire_started = asyncio.Event()
        cooldown_started = asyncio.Event()
        persist_status = AsyncMock()

        async def fake_slot_acquire(_cancelled_check, wait_if_busy=True):
            self.assertTrue(wait_if_busy)
            await main._ai_concurrency_semaphore.acquire()
            acquire_started.set()
            return True

        async def blocked_cooldown():
            cooldown_started.set()
            await asyncio.Event().wait()

        def fake_database_operation(operation, *args, **kwargs):
            if operation is auth.validate_user_api_keys:
                return True, "", {
                    "api_key": "shared-key",
                    "uses_shared_trial": True,
                    "max_prompt_words": 3500,
                    "max_files": 5,
                    "max_url_words": 3500,
                    "max_audio_words": 3500,
                }
            if operation is auth.consume_user_trial_use:
                return True, 1
            if operation is auth.refund_user_trial_use:
                registered_refunds.append(args[0])
                return None
            return None

        test_task_manager = main.AsyncTaskManager()
        with (
            patch.object(main, "task_manager", test_task_manager),
            patch.object(main, "_load_current_user_for_request", return_value={
                "id": "trial-user",
                "username": "trial-user",
            }),
            patch.object(main, "_run_with_database", side_effect=fake_database_operation),
            patch.object(main, "_acquire_ai_slot_with_retry", new=fake_slot_acquire),
            patch.object(main, "_apply_trial_shared_key_cooldown", new=blocked_cooldown),
            patch.object(main, "_persist_chat_status_async", new=persist_status),
            patch.object(main, "_release_ai_slot_safely", wraps=main._release_ai_slot_safely) as release_slot,
            patch.object(config, "TRIAL_QUEUE_MAX_SIZE", 1),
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
            self.assertEqual(response.status_code, 200, getattr(response, "body", b""))
            stream = response.body_iterator
            first_chunk = await anext(stream)
            first_text = (
                first_chunk.decode("utf-8")
                if isinstance(first_chunk, bytes)
                else str(first_chunk)
            )
            self.assertIn("vị trí #1", first_text)

            second_chunk = await anext(stream)
            second_text = (
                second_chunk.decode("utf-8")
                if isinstance(second_chunk, bytes)
                else str(second_chunk)
            )
            self.assertIn("---THINKING_END---", second_text)

            pending_chunk = asyncio.create_task(anext(stream))
            await asyncio.wait_for(acquire_started.wait(), timeout=1)
            await asyncio.wait_for(cooldown_started.wait(), timeout=1)
            pending_chunk.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await pending_chunk

        self.assertEqual(registered_refunds, ["trial-user"])
        release_slot.assert_called_once()
        self.assertFalse(main._ai_concurrency_semaphore.locked())
        self.assertEqual(main._trial_queue_tickets, [])
        task_id = response.headers["X-Task-Id"]
        self.assertEqual(
            test_task_manager.get_task_status(task_id)["status"],
            config.TASK_STATUS_CANCELLED,
        )
        persist_status.assert_any_await(
            task_id, config.TASK_STATUS_CANCELLED, ""
        )

    async def test_full_queue_returns_429_and_refunds_reserved_trial_use(self):
        occupied = await main._reserve_trial_queue_ticket()
        self.assertIsNotNone(occupied)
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
        refunded = []

        def fake_database_operation(operation, *args, **kwargs):
            if operation is auth.validate_user_api_keys:
                return True, "", {"api_key": "shared-key", "uses_shared_trial": True}
            if operation is auth.consume_user_trial_use:
                return True, 0
            if operation is auth.refund_user_trial_use:
                refunded.append(args[0])
            return None

        with (
            patch.object(main, "_load_current_user_for_request", return_value={"id": "trial-user"}),
            patch.object(main, "_run_with_database", side_effect=fake_database_operation),
            patch.object(config, "TRIAL_QUEUE_MAX_SIZE", 1),
        ):
            with self.assertRaises(HTTPException) as raised:
                await main.chat_endpoint(request, prompt="Tuyên bố")

        self.assertEqual(raised.exception.status_code, 429)
        self.assertIn("nhiều người xếp hàng", raised.exception.detail)
        self.assertEqual(refunded, ["trial-user"])


class TrialChatUsageTests(unittest.IsolatedAsyncioTestCase):
    async def test_new_and_regenerated_chat_requests_share_the_two_use_limit(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        with session_factory() as session:
            session.add(models.User(
                id="trial-chat-user",
                username="trial-chat-user",
                email="trial-chat-user@example.test",
                password_hash="unused",
                created_at="2026-11-30 00:00:00",
            ))
            session.commit()

        def make_request():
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
            return request

        async def fake_slot_acquire(_cancelled_check, wait_if_busy=True):
            self.assertTrue(wait_if_busy)
            await main._ai_concurrency_semaphore.acquire()
            return True

        async def fake_ai_engine(**_kwargs):
            yield "Báo cáo kiểm chứng."

        regenerate_flags = []
        test_task_manager = main.AsyncTaskManager()

        def record_initial_report(_db, **kwargs):
            regenerate_flags.append(kwargs["is_regenerate"])

        async def send_chat(report_id=""):
            return await main.chat_endpoint(
                make_request(),
                prompt="Tuyên bố cần kiểm chứng",
                urls="[]",
                url_titles="[]",
                report_id=report_id,
                reused_media="[]",
                benchmark_api_key="",
                files=[],
            )

        try:
            with (
                patch.object(database, "SessionLocal", session_factory),
                patch.object(config, "OPENROUTER_API_KEY", "system-openrouter"),
                patch.object(config, "EXA_API_KEY", "system-exa"),
                patch.object(config, "TRIAL_MAX_USES", 2),
                patch.object(main, "task_manager", test_task_manager),
                patch.object(main, "_load_current_user_for_request", return_value={
                    "id": "trial-chat-user",
                    "username": "trial-chat-user",
                }),
                patch.object(main, "_acquire_ai_slot_with_retry", new=fake_slot_acquire),
                patch.object(main, "_apply_trial_shared_key_cooldown", new=AsyncMock()),
                patch.object(main, "_persist_chat_status_async", new=AsyncMock()),
                patch.object(main.core, "create_initial_fact_check", side_effect=record_initial_report),
                patch.object(main.core, "ai_engine", new=fake_ai_engine),
            ):
                first_response = await send_chat()
                self.assertEqual(first_response.status_code, 200)
                async for _chunk in first_response.body_iterator:
                    pass

                regenerated_response = await send_chat("existing-report")
                self.assertEqual(regenerated_response.status_code, 200)
                async for _chunk in regenerated_response.body_iterator:
                    pass

                third_response = await send_chat("existing-report")
                self.assertEqual(third_response.status_code, 400)
                self.assertEqual(third_response.body.decode("utf-8").count("API_KEYS_REQUIRED"), 1)

            self.assertEqual(regenerate_flags, [False, True])
            with session_factory() as session:
                user = session.get(models.User, "trial-chat-user")
                self.assertEqual(user.trial_uses_used, 2)
        finally:
            engine.dispose()


class InstructionVideoTests(unittest.TestCase):
    def test_instruction_modal_declares_both_key_video_paths(self):
        with open(
            main.os.path.join(main.APP_DIR, "index.html"),
            encoding="utf-8",
        ) as html_file:
            html = html_file.read()
        with open(
            main.os.path.join(main.APP_DIR, "instruction.md"),
            encoding="utf-8",
        ) as instruction_file:
            instruction = instruction_file.read()
        self.assertIn(
            "/static/videos/huong-dan-lay-key-openrouter.mp4",
            html,
        )
        self.assertIn(
            "/static/videos/huong-dan-lay-key-openrouter.mp4",
            instruction,
        )
        self.assertIn(
            "/static/videos/huong-dan-lay-key-exa.mp4",
            html,
        )
        self.assertIn(
            "/static/videos/huong-dan-lay-key-exa.mp4",
            instruction,
        )
        self.assertIn('id="instructionModal"', html)
