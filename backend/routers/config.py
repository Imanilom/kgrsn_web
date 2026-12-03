"""
Router untuk Konfigurasi System (margin, tarif, dll).
Hanya admin/super_admin yang bisa mengubah.
"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from typing import Optional
from decimal import Decimal, InvalidOperation
import models, auth
from database import get_db
from config import settings

router = APIRouter()

# Default values jika belum diisi di DB
DEFAULTS = {
    "tarif_porsi_kecil": {"nilai": str(settings.TARIF_PORSI_KECIL), "deskripsi": "Tarif per penerima manfaat porsi kecil (Rp)"},
    "tarif_porsi_besar": {"nilai": str(settings.TARIF_PORSI_BESAR), "deskripsi": "Tarif per penerima manfaat porsi besar (Rp)"},
    "margin_min_persen": {"nilai": "15", "deskripsi": "Ambang minimal margin harga jual terhadap harga beli (%)"},
}


def get_config(db: Session, kunci: str) -> str:
    """Ambil nilai konfigurasi dari DB. Fallback ke default jika belum diisi."""
    row = db.query(models.KonfigurasiSystem).filter(
        models.KonfigurasiSystem.kunci == kunci
    ).first()
    if row:
        return row.nilai
    return DEFAULTS.get(kunci, {}).get("nilai", "")


def get_margin_persen(db: Session = None) -> Decimal:
    """Harga jual ditentukan manual per produk, bukan kalkulasi otomatis margin."""
    return Decimal("0.0")


def get_margin_min_persen(db: Session) -> Decimal:
    try:
        value = Decimal(get_config(db, "margin_min_persen"))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError("Konfigurasi margin_min_persen harus berupa angka valid.") from exc
    if not value.is_finite() or value < 0:
        raise ValueError("Konfigurasi margin_min_persen harus angka finite dan tidak negatif.")
    return value



@router.get("/")
def list_config(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Ambil semua konfigurasi sistem."""
    result = []
    for kunci, default in DEFAULTS.items():
        row = db.query(models.KonfigurasiSystem).filter(
            models.KonfigurasiSystem.kunci == kunci
        ).first()
        result.append({
            "kunci": kunci,
            "nilai": row.nilai if row else default["nilai"],
            "deskripsi": default["deskripsi"],
            "updated_at": row.updated_at if row else None,
        })
    return result


@router.put("/{kunci}")
def update_config(
    kunci: str,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    """Update nilai konfigurasi. Hanya admin."""
    if kunci not in DEFAULTS:
        raise HTTPException(status_code=404, detail=f"Konfigurasi '{kunci}' tidak dikenal")

    nilai = str(payload.get("nilai", "")).strip()
    if not nilai:
        raise HTTPException(status_code=400, detail="Nilai tidak boleh kosong")

    # Validasi tipe data
    try:
        numeric_value = Decimal(nilai)
    except ValueError:
        raise HTTPException(status_code=400, detail="Nilai harus berupa angka")
    except InvalidOperation as exc:
        raise HTTPException(status_code=400, detail="Nilai harus berupa angka") from exc
    if kunci == "margin_min_persen" and (not numeric_value.is_finite() or numeric_value < 0):
        raise HTTPException(status_code=400, detail="Margin minimum harus angka finite dan tidak negatif.")

    row = db.query(models.KonfigurasiSystem).filter(
        models.KonfigurasiSystem.kunci == kunci
    ).first()
    if row:
        row.nilai = nilai
    else:
        row = models.KonfigurasiSystem(
            kunci=kunci,
            nilai=nilai,
            deskripsi=DEFAULTS[kunci]["deskripsi"]
        )
        db.add(row)
    db.commit()
    db.refresh(row)
    return {"kunci": kunci, "nilai": row.nilai, "message": "Konfigurasi berhasil diperbarui"}
