import asyncio
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import config
import core
import database
import main
import models


class HistoryApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.user_id = "history-test-user"
        self.report_id = "history-test-report"
        with self.session_factory() as session:
            session.add(models.User(
                id=self.user_id,
                username="history-test",
                email="history-test@example.test",
                password_hash="test",
                created_at="2026-01-01 00:00:00",
            ))
            session.add(models.AuditHistory(
                id=self.report_id,
                user_id=self.user_id,
                username="history-test",
                user_prompt="Kiểm chứng thông tin mẫu",
                query_input="Kiểm chứng thông tin mẫu",
                session_title="Báo cáo mẫu",
                url_titles='["Tiêu đề nguồn"]',
                created_at="2026-01-01 00:00:00",
                status=config.TASK_STATUS_COMPLETED,
                ai_analysis="Báo cáo kiểm chứng",
                report_summary="Tóm tắt",
                confidence_score=8.0,
            ))
            session.commit()

        def override_db():
            with self.session_factory() as session:
                yield session

        main.app.dependency_overrides[database.get_db] = override_db
        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: {"id": self.user_id, "username": "history-test"}
        )
        self.client = TestClient(main.app)

    def tearDown(self):
        main.app.dependency_overrides.clear()
        self.client.close()
        self.engine.dispose()

    def test_history_reads_work_without_origin_or_referer(self):
        responses = [
            self.client.get("/api/history"),
            self.client.get("/api/history/search", params={"keyword": "mẫu"}),
            self.client.get(f"/api/history/{self.report_id}"),
        ]

        self.assertEqual([response.status_code for response in responses], [200, 200, 200])
        self.assertEqual(responses[0].json()[0]["id"], self.report_id)
        self.assertEqual(responses[1].json()[0]["id"], self.report_id)
        self.assertEqual(responses[2].json()["id"], self.report_id)
        for response in responses:
            self.assertIn("application/json", response.headers["content-type"])
            self.assertIn("charset=utf-8", response.headers["content-type"])
            self.assertIn("no-store", response.headers["cache-control"])

    def test_history_reads_work_with_railway_forwarded_headers(self):
        headers = {
            "X-Forwarded-Proto": "https",
            "X-Forwarded-Host": "factaishield.example",
            "Origin": "https://factaishield.example",
        }
        responses = [
            self.client.get("/api/history", headers=headers),
            self.client.get(
                "/api/history/search",
                params={"keyword": "mẫu"},
                headers=headers,
            ),
            self.client.get(f"/api/history/{self.report_id}", headers=headers),
        ]

        self.assertEqual([response.status_code for response in responses], [200, 200, 200])

    def test_history_endpoints_wait_for_pending_report_persistence(self):
        user_wait = AsyncMock()
        report_wait = AsyncMock()
        with (
            patch.object(main, "await_pending_report_persists_for_user", user_wait),
            patch.object(main, "await_pending_report_persist", report_wait),
        ):
            responses = [
                self.client.get("/api/history"),
                self.client.get("/api/history/search", params={"keyword": "mẫu"}),
                self.client.get(f"/api/history/{self.report_id}"),
            ]

        self.assertEqual([response.status_code for response in responses], [200, 200, 200])
        self.assertEqual(user_wait.await_args_list, [
            unittest.mock.call(self.user_id),
            unittest.mock.call(self.user_id),
        ])
        report_wait.assert_awaited_once_with(self.report_id)

    def test_history_reads_skip_admin_database_lookup_for_rate_limiting(self):
        with patch.object(
            main,
            "_is_admin_session_token",
            side_effect=AssertionError("GET history must not query admin status"),
        ):
            response = self.client.get(
                "/api/history",
                headers={"Cookie": "session_token=history-session-token"},
            )

        self.assertEqual(response.status_code, 200)

    def test_chat_rejects_cross_origin_and_allows_proxy_same_origin(self):
        rejected = self.client.post(
            "/api/chat",
            data={"prompt": "test"},
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(rejected.status_code, 403)
        self.assertEqual(rejected.json()["code"], "SAME_ORIGIN_REQUIRED")

        allowed = self.client.post(
            "/api/chat",
            data={"prompt": "test"},
            headers={
                "X-Forwarded-Proto": "https",
                "X-Forwarded-Host": "factaishield.example",
                "Origin": "https://factaishield.example",
            },
        )
        self.assertNotEqual(allowed.status_code, 403)

    def test_delete_rejects_cross_origin_and_allows_same_origin(self):
        rejected = self.client.delete(
            f"/api/history/{self.report_id}",
            headers={"Origin": "https://attacker.example"},
        )
        self.assertEqual(rejected.status_code, 403)

        allowed = self.client.delete(
            f"/api/history/{self.report_id}",
            headers={"Origin": "http://testserver"},
        )
        self.assertEqual(allowed.status_code, 200)

    def test_initial_and_final_report_updates_use_committed_sessions(self):
        report_id = "background-session-report"
        with self.session_factory() as request_session:
            core.create_initial_fact_check(
                db=request_session,
                report_id=report_id,
                user_id=self.user_id,
                username="history-test",
                user_query="Nội dung kiểm chứng",
                raw_prompt="Nội dung kiểm chứng",
                urls=[],
                media_meta=[],
            )

        report_text = (
            "> - **Kết luận chung:** 🟢 [ĐÚNG]\n"
            "> - **Thang điểm độ tin cậy:** ⭐ **8/10**"
        )
        with patch.object(database, "SessionLocal", self.session_factory):
            main._persist_chat_status(
                report_id,
                config.TASK_STATUS_COMPLETED,
                report_text,
            )

        with self.session_factory() as read_session:
            report = core.get_report_by_id(read_session, report_id)
        self.assertEqual(report["status"], config.TASK_STATUS_COMPLETED)
        self.assertEqual(report["verdict_meta"]["score"], 8)

    def test_register_sets_secure_cookie_behind_https_proxy(self):
        with (
            patch.object(
                main.auth,
                "register_user",
                return_value=(True, "Registered", {"id": self.user_id}),
            ),
            patch.object(main.auth, "create_session", return_value="session-token"),
        ):
            response = self.client.post(
                "/api/auth/register",
                json={
                    "username": "new-user",
                    "email": "new-user@example.test",
                    "password": "password",
                    "confirm_password": "password",
                },
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "factaishield.example",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn("session_token=session-token", response.headers["set-cookie"])
        self.assertIn("secure", response.headers["set-cookie"].casefold())


class ScheduledReportPersistTests(unittest.IsolatedAsyncioTestCase):
    async def test_scheduled_persist_saves_integrity_data_and_can_be_shared(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        report_id = "scheduled-persist-share-report"
        user_id = "scheduled-persist-share-user"
        source = {
            "index": 1,
            "title": "Nguồn kiểm chứng",
            "url": "https://example.test/claim",
            "uri": "https://example.test/claim",
            "domain": "example.test",
            "domain_class": "GENERAL_WEB",
        }
        report_text = (
            "# Báo cáo kiểm duyệt\n"
            "> - **Kết luận chung:** 🟢 [ĐÚNG]\n"
            "> - **Thang điểm độ tin cậy:** ⭐ **8/10**\n\n"
            "---\n**⏱️ TTFT:** 0.10 giây · "
            "**Thời gian hoàn tất:** 0.20 giây\n\n"
            "---SOURCES_JSON---\n[]"
        )

        def override_db():
            with session_factory() as session:
                yield session

        main.app.dependency_overrides[database.get_db] = override_db
        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: {"id": user_id, "username": "share-user"}
        )
        client = TestClient(main.app)
        try:
            with session_factory() as session:
                core.create_initial_fact_check(
                    db=session,
                    report_id=report_id,
                    user_id=user_id,
                    username="share-user",
                    user_query="Tuyên bố cần kiểm chứng",
                    raw_prompt="Tuyên bố cần kiểm chứng",
                    urls=[],
                    media_meta=[],
                )

            with patch.object(database, "SessionLocal", session_factory):
                main._schedule_report_persist(
                    report_id,
                    config.TASK_STATUS_COMPLETED,
                    report_text,
                    sources=[source],
                )
                await main.await_pending_report_persist(report_id)
                await asyncio.sleep(0)

            self.assertNotIn(report_id, main._pending_report_persists)
            with session_factory() as session:
                report = session.get(models.AuditHistory, report_id)
                self.assertEqual(report.ai_analysis.split("---SOURCES_JSON---", 1)[0].strip(),
                                 report_text.split("---SOURCES_JSON---", 1)[0].strip())
                self.assertEqual(
                    json.loads(report.sources_verified),
                    [source],
                )
                self.assertTrue(report.verification_hash)
                self.assertEqual(
                    report.verification_hash,
                    core.generate_report_integrity_hash(
                        report_id=report.id,
                        created_at=report.created_at,
                        ai_analysis=report.ai_analysis,
                        sources_verified=[source],
                    ),
                )

            history_response = client.get("/api/history")
            self.assertEqual(history_response.status_code, 200, history_response.text)
            self.assertIn(
                report_id,
                {item["id"] for item in history_response.json()},
            )
            response = client.post(
                f"/api/history/{report_id}/share",
                headers={"Origin": "http://testserver"},
            )
            self.assertEqual(response.status_code, 200, response.text)
            with session_factory() as session:
                post = session.execute(
                    select(models.ForumPost).where(
                        models.ForumPost.origin_report_id == report_id
                    )
                ).scalar_one()
                self.assertEqual(post.ai_analysis, report.ai_analysis)
                self.assertEqual(post.sources_verified, report.sources_verified)
                self.assertEqual(post.verification_hash, report.verification_hash)
        finally:
            main.app.dependency_overrides.clear()
            client.close()
            engine.dispose()


class CacheGenerationTests(unittest.TestCase):
    def test_invalidation_during_history_query_blocks_stale_cache_write(self):
        cache = core._BoundedTTLCache(max_size=10, ttl_seconds=20)
        query_started = threading.Event()
        allow_query_return = threading.Event()
        stale_record = SimpleNamespace(
            id="old-report",
            user_id="cache-race-user",
            username="cache-race",
            created_at="2026-01-01 00:00:00",
            status=config.TASK_STATUS_COMPLETED,
            is_public=False,
            is_shareable=True,
            group_tag="FACT_CHECK",
            verdict_label="ĐÚNG",
            confidence_score=8.0,
            query_input="old query",
            user_prompt="old query",
            session_title="",
            source_url="[]",
            url_titles="[]",
            media_meta="[]",
            report_summary="old",
            sources_verified="[]",
            verification_hash=None,
        )

        class StaleReadSession:
            def execute(self, _statement):
                query_started.set()
                if not allow_query_return.wait(timeout=2):
                    raise TimeoutError("Timed out waiting to release stale history read.")
                return SimpleNamespace(all=lambda: [stale_record])

        result = []
        with (
            patch.object(core, "_data_cache", cache),
            patch.object(core, "_data_cache_scope", return_value=12345),
        ):
            reader = threading.Thread(
                target=lambda: result.append(
                    core.get_user_history(
                        StaleReadSession(),
                        "cache-race-user",
                    )
                )
            )
            reader.start()
            self.assertTrue(query_started.wait(timeout=2))
            core.invalidate_history_cache(
                user_id="cache-race-user",
                report_id="new-report",
            )
            allow_query_return.set()
            reader.join(timeout=2)

            self.assertFalse(reader.is_alive())
            self.assertEqual(result[0][0]["id"], "old-report")
            self.assertIsNone(cache.get(
                ("history", 12345, "cache-race-user", 50, 0)
            ))


class DatabaseRetryTests(unittest.TestCase):
    def test_transient_sqlite_lock_is_retried_but_nontransient_errors_are_not(self):
        attempts = 0

        def transient_operation():
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OperationalError(
                    "SELECT 1",
                    {},
                    RuntimeError("database is locked"),
                )
            return "committed read"

        self.assertEqual(
            database.run_with_transient_retry(transient_operation),
            "committed read",
        )
        self.assertEqual(attempts, 2)

        attempts = 0

        def invalid_operation():
            nonlocal attempts
            attempts += 1
            raise OperationalError("SELECT bad", {}, RuntimeError("syntax error"))

        with self.assertRaises(OperationalError):
            database.run_with_transient_retry(invalid_operation)
        self.assertEqual(attempts, 1)


class DatabaseMigrationTests(unittest.TestCase):
    def test_legacy_history_schema_is_migrated_and_remains_readable(self):
        engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        try:
            models.Base.metadata.create_all(engine)
            session_factory = sessionmaker(bind=engine, expire_on_commit=False)
            with session_factory() as session:
                session.add(models.User(
                    id="migration-user",
                    username="migration-user",
                    email="migration-user@example.test",
                    password_hash="test",
                    created_at="2026-01-01 00:00:00",
                ))
                session.add(models.AuditHistory(
                    id="migration-report",
                    user_id="migration-user",
                    username="migration-user",
                    user_prompt="Lịch sử cũ",
                    query_input="Lịch sử cũ",
                    created_at="2026-01-01 00:00:00",
                    status=config.TASK_STATUS_COMPLETED,
                    ai_analysis="Báo cáo cũ",
                    report_summary="Tóm tắt cũ",
                ))
                session.commit()

            with engine.begin() as connection:
                for index_name in (
                    "idx_audit_verification_hash",
                    "ix_audit_histories_verification_hash",
                    "idx_forum_verification_hash",
                    "ix_forum_posts_verification_hash",
                ):
                    connection.exec_driver_sql(f"DROP INDEX IF EXISTS {index_name}")
                connection.exec_driver_sql(
                    "ALTER TABLE audit_histories DROP COLUMN session_title"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE audit_histories DROP COLUMN url_titles"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE audit_histories DROP COLUMN verification_hash"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE forum_posts DROP COLUMN url_titles"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE forum_posts DROP COLUMN verification_hash"
                )
                connection.exec_driver_sql(
                    "ALTER TABLE forum_comments DROP COLUMN attachment_url_or_base64"
                )

            with (
                patch.object(database, "engine", engine),
                patch.object(database, "TURSO_URL", ""),
                patch.object(database, "TURSO_AUTH_TOKEN", ""),
            ):
                database.init_db()

            inspector = inspect(engine)
            column_defaults = {
                table: {
                    column["name"]: column
                    for column in inspector.get_columns(table)
                }
                for table in (
                    "audit_histories",
                    "forum_posts",
                    "forum_comments",
                )
            }
            for table, expected_columns in {
                "audit_histories": {"session_title", "url_titles", "verification_hash"},
                "forum_posts": {"url_titles", "verification_hash"},
                "forum_comments": {"attachment_url_or_base64"},
            }.items():
                actual_columns = {
                    column["name"] for column in inspector.get_columns(table)
                }
                self.assertTrue(expected_columns.issubset(actual_columns))
            self.assertEqual(
                column_defaults["audit_histories"]["session_title"]["default"],
                "''",
            )
            self.assertEqual(
                column_defaults["audit_histories"]["url_titles"]["default"],
                "'[]'",
            )
            self.assertEqual(
                column_defaults["forum_posts"]["url_titles"]["default"],
                "'[]'",
            )
            self.assertEqual(
                column_defaults["forum_comments"]["attachment_url_or_base64"]["default"],
                "'[]'",
            )

            audit_indexes = {
                index["name"] for index in inspector.get_indexes("audit_histories")
            }
            forum_indexes = {
                index["name"] for index in inspector.get_indexes("forum_posts")
            }
            self.assertIn("idx_audit_verification_hash", audit_indexes)
            self.assertIn("idx_forum_verification_hash", forum_indexes)

            with session_factory() as session:
                history = core.get_user_history(session, "migration-user")
                report = core.get_report_by_id(session, "migration-report")
            self.assertEqual(history[0]["id"], "migration-report")
            self.assertEqual(history[0]["session_title"], "")
            self.assertEqual(history[0]["url_titles"], [])
            self.assertEqual(report["id"], "migration-report")
        finally:
            engine.dispose()


class ConfidenceScoreSerializationTests(unittest.TestCase):
    def test_audit_history_and_forum_scores_accept_int_float_and_none(self):
        for score, expected in ((8, 8), (8.5, 8.5), (None, None)):
            with self.subTest(model="audit", score=score):
                record = models.AuditHistory(
                    id="audit",
                    created_at="2026-01-01 00:00:00",
                    confidence_score=score,
                    verdict_label="ĐÚNG",
                )
                self.assertEqual(record.to_dict()["verdict_meta"]["score"], expected)

            with self.subTest(model="forum", score=score):
                post = models.ForumPost(
                    id="forum",
                    content="Bài đăng mẫu",
                    report_summary="Tóm tắt",
                    created_at="2026-01-01 00:00:00",
                    confidence_score=score,
                    verdict_label="ĐÚNG",
                )
                self.assertEqual(post.to_dict()["verdict_meta"]["score"], expected)


class CrossUserDeduplicationTests(unittest.TestCase):
    def test_dedup_projects_light_columns_and_loads_only_the_match(self):
        engine = create_engine("sqlite://")
        models.Base.metadata.create_all(engine)
        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        statements = []

        def capture_selects(_conn, _cursor, statement, _parameters, _context, _many):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        from sqlalchemy import event

        event.listen(engine, "before_cursor_execute", capture_selects)
        try:
            with session_factory() as session:
                session.add(models.AuditHistory(
                    id="dedup-match",
                    username="dedup-user",
                    user_prompt="Bài báo cần kiểm chứng",
                    query_input="Bài báo cần kiểm chứng",
                    source_url='["https://example.test/article"]',
                    created_at="2026-01-01 00:00:00",
                    status=config.TASK_STATUS_COMPLETED,
                    is_shareable=True,
                    ai_analysis="Nội dung đầy đủ",
                    report_summary="Tóm tắt",
                ))
                session.commit()

                result = core.check_cross_user_deduplication(
                    session,
                    raw_prompt="",
                    urls=["https://example.test/article"],
                )

            self.assertTrue(result["matched"])
            self.assertEqual(result["report"]["id"], "dedup-match")
            self.assertEqual(len(statements), 2)
            projection = statements[0].casefold()
            self.assertIn("limit", projection)
            self.assertIn("audit_histories.user_prompt", projection)
            for heavy_column in (
                "ai_analysis",
                "scraped_content",
                "sources_verified",
                "media_meta",
            ):
                self.assertNotIn(heavy_column, projection)
            self.assertIn("ai_analysis", statements[1].casefold())
        finally:
            engine.dispose()


class KeepAliveTests(unittest.IsolatedAsyncioTestCase):
    async def test_keep_alive_is_disabled_on_railway_by_default(self):
        with (
            patch.dict(os.environ, {"RAILWAY_PROJECT_ID": "test-project"}, clear=True),
            patch("main.asyncio.sleep") as sleep,
        ):
            await main.render_keep_alive_loop()

        sleep.assert_not_awaited()

    async def test_keep_alive_respects_explicit_disable_setting(self):
        with (
            patch.dict(os.environ, {"DISABLE_KEEP_ALIVE": "true"}, clear=True),
            patch("main.asyncio.sleep") as sleep,
        ):
            await main.render_keep_alive_loop()

        sleep.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
