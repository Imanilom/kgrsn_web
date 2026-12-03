"""
JWT Authentication utilities.
"""
from datetime import datetime, timedelta
import re
from typing import Optional
from jose import JWTError, jwt
from passlib.context import CryptContext
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy.orm import Session
from config import settings
from database import get_db
import models

pwd_context = CryptContext(schemes=["bcrypt"], deprecated="auto")
security = HTTPBearer()

_READ_METHODS = {"GET", "HEAD", "OPTIONS"}
_ROLE_READ_PATHS = (
    "/api/auth/me",
    "/api/belanja",
    "/api/config",
    "/api/dashboard",
    "/api/dapur",
    "/api/invoice",
    "/api/jadwal-pm",
    "/api/master/harga",
    "/api/master/items",
    "/api/notifikasi",
    "/api/po",
    "/api/rekap-pembelanjaan",
    "/api/rekonsiliasi-kas",
    "/api/realisasi",
    "/api/surat-jalan",
    "/api/supplier",
)
_ADMIN_KOPERASI_READ_PATHS = (
    "/api/hutang",
    "/api/analitik-dapur/bahan-baku",
    "/api/tren-harga",
)
_ADMIN_KOPERASI_WRITE_PATHS = (
    ("POST", r"/api/po/?"),
    ("POST", r"/api/po/recommendations"),
    ("POST", r"/api/po/bulk-pdf"),
    ("PUT", r"/api/po/\d+"),
    ("POST", r"/api/po/\d+/details"),
    ("POST", r"/api/po/\d+/supplier-receipts"),
    ("POST", r"/api/po/\d+/supplier-receipts/(partial|final)"),
    ("POST", r"/api/po/\d+/supplier-mappings"),
    ("PUT", r"/api/po/details/\d+"),
    ("DELETE", r"/api/po/details/\d+"),
    ("PUT", r"/api/po/\d+/details/reorder"),
    ("DELETE", r"/api/po/\d+"),
    ("POST", r"/api/tren-harga/batch"),
    ("PUT", r"/api/notifikasi/\d+/read"),
    ("PUT", r"/api/notifikasi/read-all"),
    ("POST", r"/api/supplier/?"),
    ("POST", r"/api/belanja/?"),
    ("PUT", r"/api/belanja/\d+"),
    ("POST", r"/api/jadwal-pm/?"),
    ("POST", r"/api/jadwal-pm/bulk"),
    ("PUT", r"/api/jadwal-pm/\d+"),
    ("POST", r"/api/realisasi/?"),
    ("PUT", r"/api/realisasi/\d+"),
    ("POST", r"/api/realisasi/\d+/detail"),
    ("PUT", r"/api/realisasi/\d+/detail/\d+"),
    ("POST", r"/api/realisasi/\d+/submit"),
    ("POST", r"/api/realisasi/\d+/generate-invoice"),
    ("POST", r"/api/surat-jalan/generate/\d+"),
    ("POST", r"/api/master/harga"),
    ("PUT", r"/api/master/harga/\d+"),
    ("POST", r"/api/invoice/generate/\d+"),
    ("PUT", r"/api/invoice/\d+"),
    ("POST", r"/api/invoice/\d+/details"),
    ("PUT", r"/api/invoice/details/\d+"),
    ("PUT", r"/api/invoice/\d+/details/reorder"),
    ("DELETE", r"/api/invoice/\d+"),
)
_AUDITOR_RECONCILIATION_WRITE_PATHS = (
    r"/api/rekonsiliasi-kas/import",
    r"/api/rekonsiliasi-kas/auto-match",
    r"/api/rekonsiliasi-kas/\d+/match",
    r"/api/rekonsiliasi-kas/\d+/unmatch",
)


def has_role_access(role: models.UserRole, method: str, path: str) -> bool:
    """Enforce the auditor and cooperative-admin role boundaries."""
    method = method.upper()
    path = path.rstrip("/") or "/"
    in_role_scope = any(path == prefix or path.startswith(prefix + "/") for prefix in _ROLE_READ_PATHS)

    if role == models.UserRole.auditor:
        if method in _READ_METHODS and in_role_scope:
            return True
        return method == "POST" and any(
            re.fullmatch(pattern, path)
            for pattern in _AUDITOR_RECONCILIATION_WRITE_PATHS
        )

    if role == models.UserRole.admin_koperasi:
        if method in _READ_METHODS:
            return in_role_scope or any(
                path == prefix or path.startswith(prefix + "/")
                for prefix in _ADMIN_KOPERASI_READ_PATHS
            )
        return any(
            method == allowed_method and re.fullmatch(pattern, path)
            for allowed_method, pattern in _ADMIN_KOPERASI_WRITE_PATHS
        )

    return True


def _enforce_role_access(role: models.UserRole, method: str, path: str) -> None:
    if not has_role_access(role, method, path):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Akses ditolak untuk role ini",
        )


def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    return pwd_context.verify(plain_password, hashed_password)


def create_access_token(data: dict, expires_delta: Optional[timedelta] = None) -> str:
    to_encode = data.copy()
    expire = datetime.utcnow() + (
        expires_delta or timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        return payload
    except JWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token tidak valid atau sudah expired",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: Session = Depends(get_db),
) -> models.User:
    payload = decode_token(credentials.credentials)
    user_id: int = payload.get("sub")
    if user_id is None:
        raise HTTPException(status_code=401, detail="Token tidak valid")
    user = db.query(models.User).filter(models.User.id == int(user_id)).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User tidak ditemukan atau tidak aktif")
    _enforce_role_access(user.role, request.method, request.url.path)
    return user


def require_roles(*roles: models.UserRole):
    """Factory untuk dependency yang memeriksa role."""
    def checker(
        request: Request,
        current_user: models.User = Depends(get_current_user),
    ):
        if current_user.role in (models.UserRole.auditor, models.UserRole.admin_koperasi):
            _enforce_role_access(current_user.role, request.method, request.url.path)
            return current_user
        if current_user.role not in roles and current_user.role != models.UserRole.super_admin:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Akses ditolak. Role yang dibutuhkan: {[r.value for r in roles]}"
            )
        return current_user
    return checker


# Shorthand dependencies
require_admin = require_roles(models.UserRole.admin, models.UserRole.super_admin)
require_finance = require_roles(models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin)
# Akuntan = bisa buat PO, PO Realisasi, lihat invoice mereka
require_akuntan = require_roles(
    models.UserRole.akuntan, models.UserRole.operator,
    models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin
)
require_operator = require_akuntan   # Alias untuk backward compat
