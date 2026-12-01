from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from pydantic import BaseModel, ConfigDict, field_validator
from typing import List, Optional
from datetime import datetime
import models, auth
from database import get_db

router = APIRouter(tags=["Notifikasi"])

class NotificationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    message: str
    is_read: bool = False
    notif_type: str = "system"
    link: Optional[str] = None
    created_at: Optional[datetime] = None

    @field_validator("is_read", mode="before")
    @classmethod
    def _coerce_is_read(cls, value):
        return bool(value) if value is not None else False

    @field_validator("notif_type", mode="before")
    @classmethod
    def _coerce_notif_type(cls, value):
        if value is None:
            return "system"
        return value.value if hasattr(value, "value") else str(value)

@router.get("/", response_model=List[NotificationOut])
def get_my_notifications(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    notifs = (
        db.query(models.Notification)
        .filter(models.Notification.user_id == current_user.id)
        .order_by(models.Notification.created_at.desc())
        .limit(limit)
        .all()
    )
    return notifs

@router.put("/{notif_id}/read")
def mark_as_read(
    notif_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    notif = db.query(models.Notification).filter(models.Notification.id == notif_id, models.Notification.user_id == current_user.id).first()
    if notif:
        notif.is_read = True
        db.commit()
    return {"status": "ok"}

@router.put("/read-all")
def mark_all_as_read(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    db.query(models.Notification).filter(
        models.Notification.user_id == current_user.id,
        models.Notification.is_read == False
    ).update({"is_read": True})
    db.commit()
    return {"status": "ok"}

# ── Utility for sending notifications ─────────────────────────────────────
def send_notification(db: Session, user_id: int, title: str, message: str, notif_type: models.NotifType, link: str = None):
    new_notif = models.Notification(
        user_id=user_id,
        title=title,
        message=message,
        notif_type=notif_type,
        link=link
    )
    db.add(new_notif)
    db.commit()

    # Also try to send WhatsApp via wa-bot Gateway if user is admin or specified
    # Cek user
    user = db.query(models.User).filter(models.User.id == user_id).first()
    # Jika user ini admin/super_admin, atau ingin mengirim notif ke nomor tertentu, di sini tempatnya.
    # Harap perhatikan bahwa user perlu field no_wa atau semacamnya. Jika tidak ada, pakai default admin number atau simpan no HP di tabel user.
    # Karena tabel user belum ada no WA spesifik di kode saat ini, kita bisa mock ke endpoint wa-bot jika ada nomor WA.
    # Sebagai contoh, kita panggil secara sinkron/asinkron.
    # Untuk versi production, disarankan menggunakan background_tasks.
