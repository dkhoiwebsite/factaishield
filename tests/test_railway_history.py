import os
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect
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
