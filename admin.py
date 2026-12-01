from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session
from sqlalchemy import select

import database
import auth
import core
from models import ForumComment
from schemas import BanUserRequest, DeleteForumPostRequest

admin_router = APIRouter(prefix="/api/admin", tags=["admin"])

# ==============================================================================
# 1. QUẢN LÝ NGƯỜI DÙNG (USER MANAGEMENT)
# ==============================================================================

@admin_router.get("/users")
def get_users_list(
    limit: int = 20,
    offset: int = 0,
    search: str = "",
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """
    Truy vấn danh sách người dùng cho Admin Dashboard,
    phản ánh chính xác trạng thái Admin dựa trên phiên thực tế.
    """
    return core.get_admin_users_list(db, limit=limit, offset=offset, search=search)

@admin_router.post("/users/{user_id}/ban")
def ban_user_endpoint(
    user_id: str,
    req: BanUserRequest,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """
    Khóa tài khoản thành viên vi phạm, thu hồi mọi phiên làm việc ngay lập tức.
    Quản trị viên không thể tự khóa chính tài khoản của mình.
    """
    admin_id = str(admin_user.get("id", ""))
    if user_id == admin_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Quản trị viên không thể tự khóa tài khoản của chính mình!"
        )

    success, msg = auth.set_user_ban_status(
        db=db,
        target_user_id=user_id,
        is_banned=True,
        reason=req.reason or "",
        admin_user_id=admin_id
    )
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)

    return {"status": "success", "message": msg}

@admin_router.post("/users/{user_id}/unban")
def unban_user_endpoint(
    user_id: str,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Mở khóa tài khoản thành viên sau khi xử lý khiếu nại."""
    admin_id = str(admin_user.get("id", ""))
    success, msg = auth.set_user_ban_status(
        db=db,
        target_user_id=user_id,
        is_banned=False,
        reason="",
        admin_user_id=admin_id
    )
    if not success:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=msg)
    return {"status": "success", "message": msg}

# ==============================================================================
# 2. QUẢN LÝ BÁO CÁO BÀI VIẾT VI PHẠM (FORUM REPORT MODERATION)
# ==============================================================================

@admin_router.get("/reports")
def get_forum_reports_grouped(
    limit: int = 20,
    offset: int = 0,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Lấy danh sách các bài viết bị người dùng báo cáo vi phạm (gom nhóm theo bài viết)."""
    return core.get_admin_reports_grouped(db, limit=limit, offset=offset)

@admin_router.get("/posts")
def get_admin_forum_posts(
    limit: int = 50,
    offset: int = 0,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Lấy trang bài viết Diễn đàn để quản trị viên có thể kiểm duyệt mọi bài."""
    page_size = min(max(limit, 1), 100)
    page_offset = max(offset, 0)
    posts = core.get_forum_posts(db, limit=page_size + 1, offset=page_offset)
    return {
        "items": posts[:page_size],
        "has_more": len(posts) > page_size,
        "next_offset": page_offset + page_size
    }

@admin_router.get("/reports/{post_id}")
def get_post_report_detail(
    post_id: str,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Xem chi tiết các lý do và thời điểm báo cáo của một bài viết cụ thể."""
    report_detail = core.get_admin_post_report_detail(db, post_id=post_id)
    if not report_detail:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy thông tin báo cáo hoặc bài viết tương ứng."
        )
    return {"status": "success", "data": report_detail}

@admin_router.post("/reports/{post_id}/dismiss")
def dismiss_reports_endpoint(
    post_id: str,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Bỏ qua toàn bộ báo cáo đối với bài viết này nếu xác định không vi phạm."""
    success, msg = core.dismiss_post_reports(db, post_id=post_id)
    if not success:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=msg)
    return {"status": "success", "message": msg}

@admin_router.delete("/posts/{post_id}")
def delete_violating_post_endpoint(
    post_id: str,
    req: DeleteForumPostRequest,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Xóa bài viết bất kỳ khỏi Diễn đàn và thông báo lý do cho tác giả."""
    success, msg = core.delete_reported_post_admin(db, post_id=post_id, reason=req.reason)
    if not success:
        error_status = status.HTTP_404_NOT_FOUND if msg == "Bài viết không tồn tại trên hệ thống." else status.HTTP_500_INTERNAL_SERVER_ERROR
        raise HTTPException(status_code=error_status, detail=msg)
    return {"status": "success", "message": msg}

@admin_router.delete("/comments/{comment_id}")
def delete_violating_comment_endpoint(
    comment_id: str,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """Quản trị viên xóa bình luận vi phạm khỏi Diễn đàn."""
    stmt = select(ForumComment).where(ForumComment.id == comment_id)
    comment = db.execute(stmt).scalar_one_or_none()
    if not comment:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Bình luận không tồn tại.")

    db.delete(comment)
    db.commit()
    core.invalidate_forum_cache()
    return {"status": "success", "message": "Đã xóa bình luận vi phạm thành công!"}

# ==============================================================================
# 3. THOÁT CHẾ ĐỘ QUẢN TRỊ VIÊN (EXIT ADMIN MODE)
# ==============================================================================

@admin_router.post("/exit")
def exit_admin_mode_endpoint(
    request: Request,
    response: Response,
    db: Session = Depends(database.get_db),
    admin_user: dict = Depends(auth.get_current_admin_user)
):
    """
    Hạ cấp phiên làm việc của tài khoản về chế độ thành viên thông thường.
    Đồng thời xóa sạch quyền Admin ảo trong DB và bảng session.
    """
    token = request.cookies.get("session_token")
    if not token:
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[7:].strip()

    if token:
        auth.exit_admin_session(db, token)

    return {
        "status": "success",
        "message": "Đã thoát chế độ Quản trị viên và trở về tài khoản thành viên thông thường!"
    }