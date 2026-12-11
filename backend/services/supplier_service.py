import re
import unicodedata

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session

import models


def normalize_supplier_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name or "")
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", ascii_name)


def find_supplier_by_name(db: Session, name: str) -> models.Supplier | None:
    normalized_name = normalize_supplier_name(name)
    if not normalized_name:
        return None

    matches = [
        supplier
        for supplier in db.query(models.Supplier).order_by(models.Supplier.id).all()
        if normalize_supplier_name(supplier.nama) == normalized_name
    ]
    return min(matches, key=lambda supplier: (not supplier.is_active, supplier.id), default=None)


def generate_supplier_code(db: Session) -> str:
    sequence = (db.query(func.count(models.Supplier.id)).scalar() or 0) + 1
    while True:
        candidate = f"SUP{sequence:04d}"
        exists = db.query(models.Supplier.id).filter(
            models.Supplier.kode == candidate
        ).first()
        if not exists:
            return candidate
        sequence += 1


def get_or_create_supplier(
    db: Session,
    name: str,
    **attributes,
) -> models.Supplier:
    cleaned_name = (name or "").strip()
    if not cleaned_name:
        raise HTTPException(status_code=400, detail="Nama supplier wajib diisi")
    supplier = find_supplier_by_name(db, cleaned_name)
    if supplier:
        supplier.is_active = True
        for field in ("alamat", "kontak", "email", "kategori", "rekening", "nama_bank"):
            value = attributes.get(field)
            if value and not getattr(supplier, field):
                setattr(supplier, field, value)
        if attributes.get("terms_pembayaran") and not supplier.terms_pembayaran:
            supplier.terms_pembayaran = attributes["terms_pembayaran"]
        return supplier

    attributes.pop("kode", None)
    supplier = models.Supplier(
        kode=generate_supplier_code(db),
        nama=cleaned_name,
        is_active=True,
        **attributes,
    )
    db.add(supplier)
    db.flush()
    return supplier
