import datetime
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import auth
import core
import database
import main
import models


class ForumNotificationAndCommentDeleteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite://",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(self.engine)
        self.session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)
        self.current_user = None
        now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.session_factory() as session:
            for user_id, username, is_admin in (
                ("forum-owner", "forum-owner", False),
                ("forum-voter", "forum-voter", False),
                ("forum-commenter", "forum-commenter", False),
                ("forum-other", "forum-other", False),
                ("forum-admin", "forum-admin", True),
            ):
                session.add(models.User(
                    id=user_id,
                    username=username,
                    email=f"{username}@example.test",
                    password_hash="unused",
                    created_at=now,
                    is_admin=is_admin,
                ))
            session.add(models.AuditHistory(
                id="forum-origin-report",
                user_id="forum-owner",
                username="forum-owner",
                user_prompt="Bài đăng chia sẻ",
                query_input="Bài đăng chia sẻ",
                created_at=now,
            ))
            session.add_all([
                models.ForumPost(
                    id="forum-direct-post",
                    user_id="forum-owner",
                    author_name="forum-owner",
                    created_at=now,
                ),
                models.ForumPost(
                    id="forum-null-owner-post",
                    origin_report_id="forum-origin-report",
                    user_id=None,
                    author_name="forum-owner",
                    created_at=now,
                ),
                models.ForumComment(
                    id="comment-owner",
                    post_id="forum-direct-post",
                    user_id="forum-commenter",
                    author_name="forum-commenter",
                    content="Xóa bởi tác giả",
                    created_at=now,
                ),
                models.ForumComment(
                    id="comment-admin",
                    post_id="forum-direct-post",
                    user_id="forum-commenter",
                    author_name="forum-commenter",
                    content="Xóa bởi quản trị viên",
                    created_at=now,
                ),
                models.ForumComment(
                    id="comment-forbidden",
                    post_id="forum-direct-post",
                    user_id="forum-commenter",
                    author_name="forum-commenter",
                    content="Không được xóa",
                    created_at=now,
                ),
            ])
            session.commit()

        def override_db():
            with self.session_factory() as session:
                yield session

        main.app.dependency_overrides[database.get_db] = override_db
        main.app.dependency_overrides[main.get_current_user_dependency] = (
            lambda: self.current_user
        )
        self.client = TestClient(main.app)

    def tearDown(self):
        main.app.dependency_overrides.clear()
        self.client.close()
        self.engine.dispose()

    def _set_user(self, user_id):
        self.current_user = None if user_id is None else {
            "id": user_id,
            "username": user_id,
            "fullname": user_id,
            "is_admin": user_id == "forum-admin",
        }

    def test_vote_and_comments_notify_direct_and_fallback_owners(self):
        self._set_user("forum-owner")
        with patch.object(core, "_data_cache_scope", return_value=51937):
            empty = self.client.get("/api/notifications")
            self.assertEqual(empty.status_code, 200)
            self.assertEqual(empty.json(), {"items": [], "unread_count": 0})

            self._set_user("forum-voter")
            vote = self.client.post(
                "/api/forum/forum-null-owner-post/vote",
                json={"vote_type": "agree"},
            )
            self.assertEqual(vote.status_code, 200, vote.text)

            self._set_user("forum-commenter")
            comment = self.client.post(
                "/api/forum/forum-direct-post/comment",
                json={"text": "Bình luận mới"},
            )
            self.assertEqual(comment.status_code, 200, comment.text)

            media_comment = self.client.post(
                "/api/forum/forum-null-owner-post/comment-with-media",
                data={"text": "Bình luận kèm media route"},
            )
            self.assertEqual(media_comment.status_code, 200, media_comment.text)

            self._set_user("forum-owner")
            response = self.client.get("/api/notifications")
            self.assertEqual(response.status_code, 200, response.text)
            payload = response.json()
            self.assertEqual(payload["unread_count"], 3)
            self.assertEqual(len(payload["items"]), 3)
            self.assertEqual(
                {item["type"] for item in payload["items"]},
                {"vote", "comment"},
            )
            self.assertTrue(all(not item["is_read"] for item in payload["items"]))
            self.assertEqual(
                {item["post_id"] for item in payload["items"]},
                {"forum-direct-post", "forum-null-owner-post"},
            )

            filtered = self.client.get(
                "/api/notifications",
                params={
                    "keyword": "bình luận",
                    "start_date": datetime.datetime.now().strftime("%Y-%m-%d"),
                    "end_date": datetime.datetime.now().strftime("%Y-%m-%d"),
                    "is_read": "false",
                },
            )
            self.assertEqual(filtered.status_code, 200, filtered.text)
            self.assertEqual(len(filtered.json()["items"]), 2)
            self.assertEqual(filtered.json()["unread_count"], 2)

            notification_id = filtered.json()["items"][0]["id"]
            mark_read = self.client.post(
                f"/api/notifications/{notification_id}/read",
                headers={"Origin": "http://testserver"},
            )
            self.assertEqual(mark_read.status_code, 200, mark_read.text)
            read_items = self.client.get(
                "/api/notifications", params={"is_read": "true"}
            )
            self.assertEqual(read_items.status_code, 200, read_items.text)
            self.assertEqual(len(read_items.json()["items"]), 1)
            self.assertEqual(read_items.json()["unread_count"], 0)

        with self.session_factory() as session:
            notifications = session.execute(
                select(models.UserNotification).where(
                    models.UserNotification.user_id == "forum-owner"
                )
            ).scalars().all()
            self.assertEqual(len(notifications), 3)

    def test_forum_comment_delete_authorization_and_admin_route(self):
        self._set_user("forum-commenter")
        own_delete = self.client.delete("/api/forum/comments/comment-owner")
        self.assertEqual(own_delete.status_code, 200, own_delete.text)
        self.assertEqual(own_delete.json()["comment_id"], "comment-owner")
        self.assertEqual(own_delete.json()["post_id"], "forum-direct-post")
        self.assertEqual(own_delete.json()["total_comments"], 2)

        self._set_user("forum-other")
        forbidden = self.client.delete("/api/forum/comments/comment-forbidden")
        self.assertEqual(forbidden.status_code, 403, forbidden.text)

        self._set_user(None)
        unauthorized = self.client.delete("/api/forum/comments/comment-forbidden")
        self.assertEqual(unauthorized.status_code, 401, unauthorized.text)

        self._set_user("forum-commenter")
        missing = self.client.delete("/api/forum/comments/comment-missing")
        self.assertEqual(missing.status_code, 404, missing.text)

        self._set_user("forum-admin")
        admin_delete = self.client.delete("/api/forum/comments/comment-forbidden")
        self.assertEqual(admin_delete.status_code, 200, admin_delete.text)

        main.app.dependency_overrides[auth.get_current_admin_user] = (
            lambda: self.current_user
        )
        existing_admin_route = self.client.delete("/api/admin/comments/comment-admin")
        self.assertEqual(existing_admin_route.status_code, 200, existing_admin_route.text)

        with self.session_factory() as session:
            remaining_ids = {
                comment.id
                for comment in session.execute(
                    select(models.ForumComment)
                ).scalars().all()
            }
        self.assertEqual(remaining_ids, set())


if __name__ == "__main__":
    unittest.main()
