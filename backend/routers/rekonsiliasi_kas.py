"""Impor dan pencocokan mutasi kas dengan transaksi belanja."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
import base64
import hmac
from hashlib import sha256
import json
import re
import time
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from rapidfuzz import fuzz

import auth
import models
import schemas
from config import settings
from database import get_db
from services.mutasi_kas import (
    normalize_mutasi_description,
    parse_mutasi_pdf,
    parse_mutasi_xlsx,
)
from services.po_supplier_debt import (
    _po_supplier_group_data,
    _supplier_key as _po_supplier_key,
    record_po_supplier_receipt,
    reconcile_po_supplier_transactions,
)
from services.laporan_keuangan import (
    is_period_marked_reported,
    month_bounds,
    pending_transfers_without_actual_note,
)
from services.rekonsiliasi_engine import (
    get_mutation_clues,
    suggest_reconciliation,
)

router = APIRouter()
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
CLASSIFICATION_CATEGORIES = {
    "transfer_internal": "Transfer internal",
    "prive": "Prive",
    "biaya_bank": "Biaya bank",
    "refund_non_supplier": "Refund non-supplier",
    "setoran_bukan_pembelian": "Setoran bukan pembelian",
    "lain_lain": "Lain-lain",
    "direimburse_pihak_lain": "Direimburse pihak lain",
}


def _fingerprint(mutasi: dict) -> str:
    amount = Decimal(str(mutasi["jumlah"])).quantize(Decimal("0.01"))
    balance = (
        Decimal(str(mutasi["saldo"])).quantize(Decimal("0.01"))
        if mutasi["saldo"] is not None else None
    )
    stable_values = {
        "rekening_key": _normalize_rekening_key(mutasi.get("rekening_key") or ""),
        "tanggal": mutasi["tanggal"].isoformat(),
        "jumlah": str(amount),
        "jenis": mutasi.get("jenis", "debit"),
        "saldo": str(balance) if balance is not None else None,
    }
    encoded = json.dumps(stable_values, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return sha256(encoded).hexdigest()


def _extract_transfer_reference(description: str) -> str | None:
    matches = re.findall(r"\b(?:\d{12}|TRF[A-Z0-9]{6,})\b", description or "", re.IGNORECASE)
    return matches[-1].upper() if matches else None


def _normalize_rekening_key(value: str) -> str:
    return " ".join(str(value or "").split()).upper()


def _validate_rekening_key(value: str) -> str:
    normalized = _normalize_rekening_key(value)
    if not normalized or len(normalized) > 100:
        raise HTTPException(
            status_code=422,
            detail="Isi kode rekening (bukan nomor rekening lengkap), maksimal 100 karakter.",
        )
    return normalized


def _import_preview_token(content: bytes, rekening_key: str) -> str:
    payload = json.dumps({
        "file_sha256": sha256(content).hexdigest(),
        "rekening_sha256": sha256(rekening_key.encode("utf-8")).hexdigest(),
        "expires_at": int(time.time()) + 15 * 60,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")
    encoded = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    signature = hmac.new(
        settings.SECRET_KEY.encode("utf-8"),
        encoded.encode("ascii"),
        sha256,
    ).hexdigest()
    return f"{encoded}.{signature}"


def _verify_import_preview_token(
    token: str,
    content: bytes,
    rekening_key: str,
) -> None:
    try:
        encoded, signature = token.rsplit(".", 1)
        expected = hmac.new(
            settings.SECRET_KEY.encode("utf-8"),
            encoded.encode("ascii"),
            sha256,
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        payload_bytes = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
        payload = json.loads(payload_bytes.decode("utf-8"))
        if int(payload["expires_at"]) < int(time.time()):
            raise ValueError
        if payload["file_sha256"] != sha256(content).hexdigest():
            raise ValueError
        if payload["rekening_sha256"] != sha256(rekening_key.encode("utf-8")).hexdigest():
            raise ValueError
    except (ValueError, KeyError, TypeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=409,
            detail="Pratinjau impor tidak berlaku atau file/kode rekening berubah. Buat pratinjau baru.",
        ) from None


def _parse_import_file(extension: str, content: bytes) -> dict:
    try:
        return (
            parse_mutasi_pdf(content, include_report=True)
            if extension == "pdf"
            else parse_mutasi_xlsx(content, include_report=True)
        )
    except (ValueError, OSError, BadZipFile, InvalidFileException) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error


def _classify_import_rows(db: Session, mutasis: list[dict], rekening_key: str) -> dict:
    prepared = []
    fingerprints = set()
    for row in mutasis:
        row_with_account = {**row, "rekening_key": rekening_key}
        fingerprint = _fingerprint(row_with_account)
        prepared.append((row_with_account, fingerprint))
        fingerprints.add(fingerprint)

    existing_fingerprints = set()
    if fingerprints:
        existing_fingerprints = {
            fingerprint
            for (fingerprint,) in db.query(models.MutasiKas.fingerprint)
            .filter(models.MutasiKas.fingerprint.in_(fingerprints))
            .all()
        }

    legacy_identities = set()
    dates = [row["tanggal"] for row, _ in prepared]
    if dates:
        for row in db.query(models.MutasiKas).filter(
            models.MutasiKas.rekening_key.is_(None),
            models.MutasiKas.duplicate_of_id.is_(None),
            models.MutasiKas.tanggal >= min(dates),
            models.MutasiKas.tanggal <= max(dates),
        ).all():
            legacy_identities.add((
                row.tanggal,
                row.jenis,
                Decimal(str(row.jumlah)).quantize(Decimal("0.01")),
                (
                    Decimal(str(row.saldo)).quantize(Decimal("0.01"))
                    if row.saldo is not None else None
                ),
            ))

    seen = set()
    new_rows = []
    preview_rows = []
    duplicate_count = 0
    legacy_ambiguous_count = 0
    incomplete_identity_count = 0
    for row, fingerprint in prepared:
        identity = (
            row["tanggal"],
            row.get("jenis", "debit"),
            Decimal(str(row["jumlah"])).quantize(Decimal("0.01")),
            (
                Decimal(str(row["saldo"])).quantize(Decimal("0.01"))
                if row.get("saldo") is not None else None
            ),
        )
        if row.get("saldo") is None:
            status = "identitas_tidak_lengkap"
            incomplete_identity_count += 1
        elif fingerprint in seen or fingerprint in existing_fingerprints:
            status = "duplikat"
            duplicate_count += 1
        elif identity in legacy_identities:
            status = "perlu_tinjauan"
            legacy_ambiguous_count += 1
        else:
            status = "baru"
            new_rows.append((row, fingerprint))
        seen.add(fingerprint)
        preview_rows.append({
            "tanggal": row["tanggal"].isoformat(),
            "keterangan": row.get("deskripsi", ""),
            "jenis": row.get("jenis", "debit"),
            "jumlah": float(row["jumlah"]),
            "status": status,
        })

    return {
        "new_rows": new_rows,
        "baru": len(new_rows),
        "duplikat": duplicate_count,
        "duplikat_lama_perlu_tinjauan": legacy_ambiguous_count,
        "identitas_tidak_lengkap": incomplete_identity_count,
        "baris": preview_rows,
    }


async def _read_import_upload(file: UploadFile) -> tuple[str, bytes]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="Pilih file mutasi berformat .xlsx atau .pdf.")
    extension = file.filename.lower().rsplit(".", 1)[-1]
    if extension not in {"xlsx", "pdf"}:
        raise HTTPException(status_code=400, detail="Pilih file mutasi berformat .xlsx atau .pdf.")
    content = await file.read(MAX_UPLOAD_BYTES + 1)
    await file.close()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Ukuran file mutasi maksimal 20 MB.")
    if not content:
        raise HTTPException(status_code=400, detail="File mutasi kosong.")
    return extension, content


def _normalize_supplier_alias(value: str) -> str:
    normalized = normalize_mutasi_description(value or "")
    normalized = re.sub(r"\bTO\b", " ", normalized)
    normalized = re.sub(r"\bTRF[A-Z0-9]{6,}\b.*$", "", normalized)
    normalized = re.sub(r"\s+\d{5,}.*$", "", normalized)
    normalized = re.sub(
        r"\s+(?:CENAIDJA|BMRIIDJA|BNINIDJA|BRINIDJA|BCAIDJA|"
        r"MANDIRIIDJA|PERMATAIDJA|CITIIDJX)$",
        "",
        normalized,
    )
    return " ".join(normalized.split()).strip(" -")


_BANK_LABELS = {
    "BBBAIDJA": "Permata",
    "BMRIIDJA": "Mandiri",
    "BNINIDJA": "BNI",
    "BRINIDJA": "BRI",
    "BTANIDJA": "BTN",
    "CENAIDJA": "BCA",
    "CITIIDJX": "Citi",
}
_BANK_KEYS_BY_LABEL = {
    label.upper(): key for key, label in _BANK_LABELS.items()
}


def _normalize_bank_key(bank_key: str) -> str:
    normalized = str(bank_key or "").strip().upper()
    return _BANK_KEYS_BY_LABEL.get(normalized, normalized)


def _extract_bank_key(description: str) -> str:
    matches = re.findall(r"\b[A-Z]{4}ID[A-Z0-9]{2,3}\b", description or "", re.IGNORECASE)
    if matches:
        return matches[-1].upper()
    tokens = set(_match_tokens(description))
    for label, key in _BANK_KEYS_BY_LABEL.items():
        if label.casefold() in tokens:
            return key
    return ""


def _bank_label(bank_key: str) -> str:
    normalized = (bank_key or "").upper()
    return _BANK_LABELS.get(normalized, normalized or "Bank tidak diketahui")


def _alias_matches_bank(
    alias: models.MutasiKasSupplierAlias,
    bank_key: str,
) -> bool:
    return not alias.bank_key or bool(bank_key and alias.bank_key == bank_key)


def _extract_recipient_alias(description: str) -> str:
    matches = list(re.finditer(r"\bTO\s+", description or "", re.IGNORECASE))
    recipient = (
        description[matches[-1].end():]
        if matches
        else re.sub(
            r"^\s*(?:(?:TR\s+TO\s+REMITT|TRANSFER)\s+)?(?:OCTOMOBILE\s+)?",
            "",
            description or "",
            flags=re.IGNORECASE,
        )
    )
    recipient = re.split(
        r"\s+(?:TRF[A-Z0-9]{6,}|\d{5,}|[A-Z]{4}ID[A-Z0-9]{2,3})\b",
        recipient,
        maxsplit=1,
        flags=re.IGNORECASE,
    )[0]
    return _normalize_supplier_alias(recipient)


def _extract_legacy_recipient_alias(description: str) -> str:
    matches = list(re.finditer(r"\bTO\s+", description or "", re.IGNORECASE))
    if not matches:
        return ""
    recipient = description[matches[-1].end():]
    recipient = re.split(r"\s+\d{5,}\b", recipient, maxsplit=1)[0]
    normalized = normalize_mutasi_description(recipient)
    normalized = re.sub(r"\bTO\b", " ", normalized)
    normalized = re.sub(
        r"\s+(?:CENAIDJA|BMRIIDJA|BNINIDJA|BRINIDJA|BCAIDJA|"
        r"MANDIRIIDJA|PERMATAIDJA|CITIIDJX)$",
        "",
        normalized,
    )
    return " ".join(normalized.split()).strip(" -")


def _supplier_aliases_by_name(db: Session) -> dict[str, list[models.MutasiKasSupplierAlias]]:
    aliases = db.query(models.MutasiKasSupplierAlias).options(
        joinedload(models.MutasiKasSupplierAlias.supplier),
        joinedload(models.MutasiKasSupplierAlias.created_by_user),
        joinedload(models.MutasiKasSupplierAlias.updated_by_user),
    ).filter(
        models.MutasiKasSupplierAlias.is_active.is_(True),
    ).all()
    result = {}
    for alias in aliases:
        result.setdefault(alias.alias_normalized, []).append(alias)
    return result


def _memory_matches_tokens(memory, tokens: set[str]) -> bool:
    memory_tokens = set(_match_tokens(memory.alias))
    return bool(memory_tokens) and all(
        memory_token in tokens
        or (
            memory.memory_kind in {"item", "location"}
            and len(memory_token) >= 4
            and any(memory_token in token for token in tokens)
        )
        or (
            memory.memory_kind == "po_day"
            and any(token.endswith(memory_token) for token in tokens)
        )
        for memory_token in memory_tokens
    )


def _matching_context_memories(
    description: str,
    supplier_id: int,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None,
) -> list[models.MutasiKasSupplierAlias]:
    tokens = set(_match_tokens(description))
    return [
        memory
        for entries in (supplier_aliases or {}).values()
        for memory in entries
        if (
            memory.supplier_id == supplier_id
            and memory.memory_kind != "recipient"
            and memory.is_active
            and _memory_matches_tokens(memory, tokens)
        )
    ]


def _supplier_memory_suggestions(
    description: str,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None,
) -> list[dict]:
    recipient = _extract_recipient_alias(description)
    bank_key = _extract_bank_key(description)
    by_supplier = {}
    tokens = set(_match_tokens(description))
    all_memories = [
        memory
        for entries in (supplier_aliases or {}).values()
        for memory in entries
        if memory.is_active and memory.supplier is not None
    ]
    for memory in all_memories:
        if (
            memory.memory_kind == "recipient"
            or not _memory_matches_tokens(memory, tokens)
        ):
            continue
        entry = by_supplier.setdefault(memory.supplier_id, {
            "supplier_id": memory.supplier_id,
            "supplier_nama": memory.supplier.nama,
            "penerima": recipient,
            "bank_key": bank_key,
            "bank": _bank_label(bank_key),
            "confirmation_count": 0,
            "memori_penerima": False,
            "konteks": [],
            "source": memory.source,
            "is_locked": False,
        })
        entry["konteks"].append({
            "kata": memory.alias,
            "jenis": memory.memory_kind,
            "arti": memory.meaning,
            "frekuensi": memory.confirmation_count,
        })
    for memory in all_memories:
        if (
            memory.memory_kind != "recipient"
            or memory.alias_normalized != recipient
            or not _alias_matches_bank(memory, bank_key)
        ):
            continue
        entry = by_supplier.setdefault(memory.supplier_id, {
            "supplier_id": memory.supplier_id,
            "supplier_nama": memory.supplier.nama,
            "penerima": recipient,
            "bank_key": bank_key,
            "bank": _bank_label(bank_key),
            "confirmation_count": 0,
            "memori_penerima": False,
            "konteks": [],
            "source": memory.source,
            "is_locked": False,
        })
        entry["confirmation_count"] = max(
            entry["confirmation_count"], memory.confirmation_count
        )
        entry["memori_penerima"] = True
        entry["is_locked"] = entry["is_locked"] or memory.is_locked
        entry["source"] = memory.source
    return sorted(
        by_supplier.values(),
        key=lambda item: (
            not item["is_locked"],
            -item["confirmation_count"],
            -len(item["konteks"]),
            item["supplier_nama"].casefold(),
        ),
    )


def _learn_supplier_alias(
    db: Session,
    description: str,
    supplier_id: int,
    created_by: int | None,
) -> None:
    alias_text = _extract_recipient_alias(description)
    alias_normalized = _normalize_supplier_alias(alias_text)
    if not alias_normalized:
        return
    supplier = db.get(models.Supplier, supplier_id)
    if supplier and alias_normalized == _normalize_supplier_alias(supplier.nama):
        return
    alias = db.query(models.MutasiKasSupplierAlias).filter(
        models.MutasiKasSupplierAlias.alias_normalized == alias_normalized,
        models.MutasiKasSupplierAlias.supplier_id == supplier_id,
        models.MutasiKasSupplierAlias.memory_kind == "recipient",
    ).first()
    if alias:
        if alias.source == "learned":
            alias.confirmation_count += 1
            alias.alias = alias_text
            bank_key = _extract_bank_key(description)
            if bank_key and alias.bank_key and alias.bank_key != bank_key:
                alias.bank_key = ""
            elif bank_key and not alias.bank_key:
                alias.bank_key = bank_key
            alias.updated_by = created_by
            alias.is_active = True
        return
    db.add(models.MutasiKasSupplierAlias(
        alias=alias_text,
        alias_normalized=alias_normalized,
        supplier_id=supplier_id,
        bank_key=_extract_bank_key(description),
        memory_kind="recipient",
        source="learned",
        confirmation_count=1,
        is_locked=False,
        is_active=True,
        created_by=created_by,
        updated_by=created_by,
    ))


def _learn_supplier_alias_for_transactions(
    db: Session,
    description: str,
    transactions: list[models.TransaksiBelanja],
    created_by: int | None,
) -> None:
    supplier_ids = {
        transaction.supplier_id for transaction in transactions
        if transaction.supplier_id is not None
    }
    unresolved_names = [
        transaction.supplier_nama
        for transaction in transactions
        if transaction.supplier_id is None and transaction.supplier_nama
    ]
    if unresolved_names:
        suppliers = db.query(models.Supplier).all()
        suppliers_by_key = {}
        for supplier in suppliers:
            suppliers_by_key.setdefault(_po_supplier_key(supplier.nama), []).append(supplier.id)
        for supplier_name in unresolved_names:
            matches = suppliers_by_key.get(_po_supplier_key(supplier_name), [])
            if len(matches) == 1:
                supplier_ids.add(matches[0])
            else:
                return
    if len(supplier_ids) == 1 and all(
        transaction.supplier_id is not None or transaction.supplier_nama
        for transaction in transactions
    ):
        _learn_supplier_alias(
            db,
            description,
            next(iter(supplier_ids)),
            created_by,
        )


def _serialize_supplier_alias(alias: models.MutasiKasSupplierAlias) -> dict:
    return {
        "id": alias.id,
        "alias": alias.alias,
        "supplier_id": alias.supplier_id,
        "supplier_nama": alias.supplier.nama if alias.supplier else "Supplier tidak diketahui",
        "bank_key": alias.bank_key or "",
        "bank": _bank_label(alias.bank_key or ""),
        "memory_kind": alias.memory_kind or "recipient",
        "meaning": alias.meaning,
        "source": alias.source,
        "confirmation_count": alias.confirmation_count,
        "is_locked": alias.is_locked,
        "is_active": alias.is_active,
        "created_by": alias.created_by,
        "created_by_name": (
            alias.created_by_user.nama if alias.created_by_user else None
        ),
        "updated_by": alias.updated_by,
        "updated_by_name": (
            alias.updated_by_user.nama if alias.updated_by_user else None
        ),
        "created_at": alias.created_at.isoformat() if alias.created_at else None,
        "updated_at": alias.updated_at.isoformat() if alias.updated_at else None,
        "is_confirmed": alias.is_locked or alias.confirmation_count >= 2,
    }


def _memory_alias_normalized(alias_text: str, memory_kind: str) -> str:
    normalized = _normalize_supplier_alias(alias_text)
    if memory_kind == "recipient":
        return normalized
    return f"CTX:{memory_kind}:{normalized}"


def _write_supplier_memory_audit(
    db: Session,
    alias: models.MutasiKasSupplierAlias,
    actor_id: int,
    action: str,
    before: dict | None,
    after: dict | None,
) -> None:
    db.add(models.MutasiKasAuditLog(
        mutasi_kas_id=None,
        mutasi_fingerprint=f"supplier-memory:{alias.id}",
        action=action,
        source="manual",
        actor_id=actor_id,
        details=json.dumps(
            {"before": before, "after": after},
            ensure_ascii=True,
            default=str,
        ),
    ))


def _memory_kinds() -> set[str]:
    return {"recipient", "item", "location", "po_day"}


@router.get("/supplier-aliases")
def list_supplier_aliases(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    aliases = db.query(models.MutasiKasSupplierAlias).options(
        joinedload(models.MutasiKasSupplierAlias.supplier)
    ).order_by(
        models.MutasiKasSupplierAlias.alias_normalized,
        models.MutasiKasSupplierAlias.id,
    ).all()
    return [_serialize_supplier_alias(alias) for alias in aliases]


@router.post("/supplier-aliases")
def create_supplier_alias(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    alias_text = str(payload.get("alias") or "").strip()
    memory_kind = str(payload.get("memory_kind") or "recipient").strip().lower()
    if memory_kind not in _memory_kinds():
        raise HTTPException(status_code=422, detail="Jenis memori supplier tidak valid.")
    alias_normalized = _memory_alias_normalized(alias_text, memory_kind)
    bank_key = _normalize_bank_key(payload.get("bank_key") or "")
    meaning = str(payload.get("meaning") or "").strip() or None
    try:
        supplier_id = int(payload["supplier_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilih supplier yang valid.") from None
    if not _normalize_supplier_alias(alias_text):
        raise HTTPException(status_code=422, detail="Nama alias penerima wajib diisi.")
    if len(bank_key) > 80 or (meaning and len(meaning) > 120):
        raise HTTPException(status_code=422, detail="Konteks memori terlalu panjang.")
    supplier = db.query(models.Supplier).filter(
        models.Supplier.id == supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier aktif tidak ditemukan.")

    alias = db.query(models.MutasiKasSupplierAlias).filter(
        models.MutasiKasSupplierAlias.alias_normalized == alias_normalized,
        models.MutasiKasSupplierAlias.supplier_id == supplier_id,
    ).first()
    if alias:
        before = _serialize_supplier_alias(alias)
        alias.alias = alias_text
        alias.source = "manual"
        alias.is_locked = True
        alias.bank_key = bank_key
        alias.memory_kind = memory_kind
        alias.meaning = meaning
        alias.is_active = True
        alias.updated_by = current_user.id
    else:
        alias = models.MutasiKasSupplierAlias(
            alias=alias_text,
            alias_normalized=alias_normalized,
            supplier_id=supplier_id,
            bank_key=bank_key,
            memory_kind=memory_kind,
            meaning=meaning,
            source="manual",
            confirmation_count=0,
            is_locked=True,
            is_active=True,
            created_by=current_user.id,
            updated_by=current_user.id,
        )
        db.add(alias)
        before = None
    db.flush()
    _write_supplier_memory_audit(
        db, alias, current_user.id, "supplier_memory_create", before,
        _serialize_supplier_alias(alias),
    )
    db.commit()
    db.refresh(alias)
    return _serialize_supplier_alias(alias)


@router.put("/supplier-aliases/{alias_id}")
def update_supplier_alias(
    alias_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    alias = db.query(models.MutasiKasSupplierAlias).filter(
        models.MutasiKasSupplierAlias.id == alias_id
    ).first()
    if not alias:
        raise HTTPException(status_code=404, detail="Alias penerima tidak ditemukan.")
    before = _serialize_supplier_alias(alias)
    if "alias" in payload:
        alias_text = str(payload.get("alias") or "").strip()
        if not _normalize_supplier_alias(alias_text):
            raise HTTPException(status_code=422, detail="Nama alias penerima wajib diisi.")
        alias.alias = alias_text
    memory_kind = str(payload.get("memory_kind") or alias.memory_kind).strip().lower()
    if memory_kind not in _memory_kinds():
        raise HTTPException(status_code=422, detail="Jenis memori supplier tidak valid.")
    alias.memory_kind = memory_kind
    alias.alias_normalized = _memory_alias_normalized(alias.alias, memory_kind)
    if "supplier_id" in payload:
        try:
            supplier_id = int(payload["supplier_id"])
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="Pilih supplier yang valid.") from None
        if not db.query(models.Supplier.id).filter(
            models.Supplier.id == supplier_id,
            models.Supplier.is_active.is_(True),
        ).first():
            raise HTTPException(status_code=404, detail="Supplier aktif tidak ditemukan.")
        alias.supplier_id = supplier_id
    if "bank_key" in payload:
        bank_key = _normalize_bank_key(payload.get("bank_key") or "")
        if len(bank_key) > 80:
            raise HTTPException(status_code=422, detail="Kode bank terlalu panjang.")
        alias.bank_key = bank_key
    if "meaning" in payload:
        meaning = str(payload.get("meaning") or "").strip() or None
        if meaning and len(meaning) > 120:
            raise HTTPException(status_code=422, detail="Arti memori terlalu panjang.")
        alias.meaning = meaning
    if "is_locked" in payload:
        alias.is_locked = bool(payload["is_locked"])
    if "is_active" in payload:
        alias.is_active = bool(payload["is_active"])
    alias.updated_by = current_user.id
    duplicate = db.query(models.MutasiKasSupplierAlias.id).filter(
        models.MutasiKasSupplierAlias.alias_normalized == alias.alias_normalized,
        models.MutasiKasSupplierAlias.supplier_id == alias.supplier_id,
        models.MutasiKasSupplierAlias.id != alias.id,
    ).first()
    if duplicate:
        raise HTTPException(
            status_code=409,
            detail="Memori dengan kata, jenis, dan supplier tersebut sudah ada.",
        )
    db.flush()
    after = _serialize_supplier_alias(alias)
    _write_supplier_memory_audit(
        db, alias, current_user.id, "supplier_memory_update", before, after
    )
    db.commit()
    db.refresh(alias)
    return _serialize_supplier_alias(alias)


@router.delete("/supplier-aliases/{alias_id}")
def delete_supplier_alias(
    alias_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    alias = db.query(models.MutasiKasSupplierAlias).filter(
        models.MutasiKasSupplierAlias.id == alias_id
    ).first()
    if not alias:
        raise HTTPException(status_code=404, detail="Alias penerima tidak ditemukan.")
    before = _serialize_supplier_alias(alias)
    _write_supplier_memory_audit(
        db, alias, current_user.id, "supplier_memory_delete", before, None
    )
    db.delete(alias)
    db.commit()
    return {"message": "Alias penerima dihapus."}


def _confirmed_supplier_evidence(db: Session) -> list[dict]:
    suppliers = db.query(models.Supplier).all()
    suppliers_by_name = {}
    for supplier in suppliers:
        suppliers_by_name.setdefault(
            _po_supplier_key(supplier.nama), []
        ).append(supplier)

    evidence = []
    seen = set()

    def add(mutasi_id, description, transaction_date, amount, supplier_id, supplier_name):
        if supplier_id is None and supplier_name:
            matches = suppliers_by_name.get(_po_supplier_key(supplier_name), [])
            if len(matches) == 1:
                supplier_id = matches[0].id
                supplier_name = matches[0].nama
        if supplier_id is None:
            return
        key = (mutasi_id, supplier_id)
        if key in seen:
            return
        seen.add(key)
        evidence.append({
            "mutasi_id": mutasi_id,
            "deskripsi": description or "",
            "tanggal": transaction_date.isoformat() if transaction_date else None,
            "jumlah": float(amount or 0),
            "supplier_id": supplier_id,
            "supplier_nama": supplier_name or "Supplier tidak diketahui",
        })

    transaction_rows = db.query(
        models.MutasiKas.id,
        models.MutasiKas.deskripsi,
        models.MutasiKas.tanggal,
        models.MutasiKas.jumlah,
        models.TransaksiBelanja.supplier_id,
        models.TransaksiBelanja.supplier_nama,
    ).join(
        models.MutasiKasTransaksi,
        models.MutasiKasTransaksi.mutasi_kas_id == models.MutasiKas.id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id
        == models.MutasiKasTransaksi.transaksi_belanja_id,
    ).filter(
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.jenis == "debit",
    ).all()
    for row in transaction_rows:
        add(*row)

    legacy_rows = db.query(
        models.MutasiKas.id,
        models.MutasiKas.deskripsi,
        models.MutasiKas.tanggal,
        models.MutasiKas.jumlah,
        models.TransaksiBelanja.supplier_id,
        models.TransaksiBelanja.supplier_nama,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.MutasiKas.transaksi_belanja_id,
    ).filter(
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.jenis == "debit",
    ).all()
    for row in legacy_rows:
        add(*row)

    po_rows = db.query(
        models.MutasiKas.id,
        models.MutasiKas.deskripsi,
        models.MutasiKas.tanggal,
        models.MutasiKas.jumlah,
        models.MutasiKasPO.supplier_id,
        models.Supplier.nama,
    ).join(
        models.MutasiKasPO,
        models.MutasiKasPO.mutasi_kas_id == models.MutasiKas.id,
    ).join(
        models.Supplier,
        models.Supplier.id == models.MutasiKasPO.supplier_id,
    ).filter(
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.jenis == "debit",
    ).all()
    for row in po_rows:
        add(*row)
    return evidence


def _history_alias_proposals(db: Session) -> dict[str, dict]:
    proposals = {}
    for evidence in _confirmed_supplier_evidence(db):
        alias_text = _extract_recipient_alias(evidence["deskripsi"])
        alias_normalized = _normalize_supplier_alias(alias_text)
        if not alias_normalized:
            continue
        bank_key = _extract_bank_key(evidence["deskripsi"])
        key = f"{alias_normalized}|{bank_key}|{evidence['supplier_id']}"
        proposal = proposals.setdefault(key, {
            "key": key,
            "alias": alias_text,
            "alias_normalized": alias_normalized,
            "bank_key": bank_key,
            "bank": _bank_label(bank_key),
            "supplier_id": evidence["supplier_id"],
            "supplier_nama": evidence["supplier_nama"],
            "mutasi_ids": set(),
            "examples": [],
        })
        proposal["mutasi_ids"].add(evidence["mutasi_id"])
        if len(proposal["examples"]) < 5:
            proposal["examples"].append({
                "mutasi_id": evidence["mutasi_id"],
                "tanggal": evidence["tanggal"],
                "jumlah": evidence["jumlah"],
                "deskripsi": evidence["deskripsi"],
            })
    for proposal in proposals.values():
        proposal["confirmation_count"] = len(proposal.pop("mutasi_ids"))
    return proposals


@router.get("/supplier-aliases/history-preview")
def preview_supplier_alias_history(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    proposals = _history_alias_proposals(db)
    existing = db.query(models.MutasiKasSupplierAlias).filter(
        models.MutasiKasSupplierAlias.memory_kind == "recipient",
    ).all()
    existing_by_key = {
        (
            alias.alias_normalized,
            alias.bank_key or "",
            alias.supplier_id,
        ): alias
        for alias in existing
    }
    results = []
    for proposal in proposals.values():
        existing_alias = existing_by_key.get((
            proposal["alias_normalized"],
            proposal["bank_key"],
            proposal["supplier_id"],
        ))
        proposal["already_exists"] = existing_alias is not None
        proposal["already_active"] = bool(
            existing_alias and existing_alias.is_active
        )
        results.append(proposal)
    results.sort(key=lambda item: (
        -item["confirmation_count"],
        item["alias"].casefold(),
        item["supplier_nama"].casefold(),
    ))
    return {"jumlah": len(results), "items": results}


@router.post("/supplier-aliases/history-activate")
def activate_supplier_alias_history(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    keys = payload.get("keys")
    if not isinstance(keys, list) or not keys:
        raise HTTPException(status_code=422, detail="Pilih memori riwayat yang akan diaktifkan.")
    if len(keys) > 500:
        raise HTTPException(status_code=422, detail="Tinjau maksimal 500 memori sekaligus.")
    proposals = _history_alias_proposals(db)
    selected = list(dict.fromkeys(str(key) for key in keys))
    if any(key not in proposals for key in selected):
        raise HTTPException(
            status_code=409,
            detail="Sebagian bukti historis berubah. Muat ulang pratinjau.",
        )
    combined_counts = {}
    for key in selected:
        proposal = proposals[key]
        identity = (proposal["alias_normalized"], proposal["supplier_id"])
        combined_counts[identity] = combined_counts.get(identity, 0) + proposal["confirmation_count"]
    try:
        for key in selected:
            proposal = proposals[key]
            alias = db.query(models.MutasiKasSupplierAlias).filter(
                models.MutasiKasSupplierAlias.alias_normalized
                == proposal["alias_normalized"],
                models.MutasiKasSupplierAlias.supplier_id
                == proposal["supplier_id"],
                models.MutasiKasSupplierAlias.memory_kind == "recipient",
            ).with_for_update().first()
            before = _serialize_supplier_alias(alias) if alias else None
            if alias is None:
                alias = models.MutasiKasSupplierAlias(
                    alias=proposal["alias"],
                    alias_normalized=proposal["alias_normalized"],
                    supplier_id=proposal["supplier_id"],
                    bank_key=proposal["bank_key"],
                    memory_kind="recipient",
                    source="history",
                    confirmation_count=proposal["confirmation_count"],
                    is_locked=False,
                    is_active=True,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                )
                db.add(alias)
                db.flush()
            else:
                alias.alias = proposal["alias"]
                if alias.bank_key and proposal["bank_key"] and alias.bank_key != proposal["bank_key"]:
                    alias.bank_key = ""
                elif not alias.bank_key:
                    alias.bank_key = proposal["bank_key"]
                alias.confirmation_count = max(
                    alias.confirmation_count,
                    combined_counts[
                        (proposal["alias_normalized"], proposal["supplier_id"])
                    ],
                )
                alias.is_active = True
                alias.updated_by = current_user.id
                db.flush()
            _write_supplier_memory_audit(
                db,
                alias,
                current_user.id,
                "supplier_memory_history_activate",
                before,
                _serialize_supplier_alias(alias),
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Memori berubah saat disimpan. Muat ulang pratinjau.",
        ) from error
    return {"activated": len(selected), "message": f"{len(selected)} memori supplier diaktifkan."}


def _context_history_proposals(db: Session) -> list[dict]:
    evidence = _confirmed_supplier_evidence(db)
    known_items = {
        token
        for item in db.query(models.MasterItem.nama_item).all()
        for token in _match_tokens(item[0] or "")
    }
    known_locations = {
        token
        for location in db.query(models.Dapur.nama).all()
        for token in _match_tokens(location[0] or "")
    }
    generic_tokens = {
        "transfer", "tr", "to", "remitt", "octomobile", "mobile", "bank",
        "payment", "purchase", "qrs", "qrd", "qr", "trx", "ops",
    }
    known_context_tokens = {
        token for token in known_items | known_locations if len(token) >= 4
    }
    counts = {}
    examples = {}
    for row in evidence:
        recipient_tokens = set(_match_tokens(_extract_recipient_alias(row["deskripsi"])))
        tokens = set(_match_tokens(row["deskripsi"]))
        bank_key = _extract_bank_key(row["deskripsi"])
        if bank_key:
            tokens -= set(_match_tokens(bank_key))
        tokens -= recipient_tokens
        for token in tokens:
            if re.fullmatch(r"trf[a-z0-9]*\d{5,}", token):
                continue
            inferred_terms = {
                known
                for known in known_context_tokens
                if known in token
            }
            trailing_day = re.search(r"(\d{1,2})$", token)
            if trailing_day and 1 <= int(trailing_day.group(1)) <= 31:
                inferred_terms.add(trailing_day.group(1))
            terms = inferred_terms or {token}
            for term in terms:
                if term in generic_tokens or (len(term) < 3 and not term.isdigit()):
                    continue
                if term.isdigit() and not 1 <= int(term) <= 31:
                    continue
                key = (row["supplier_id"], term)
                counts[key] = counts.get(key, 0) + 1
                examples.setdefault(key, row)

    proposals = []
    for (supplier_id, token), count in counts.items():
        if token in known_items:
            suggested_kind, meaning = "item", "Nama barang"
        elif token in known_locations:
            suggested_kind, meaning = "location", "Nama lokasi"
        elif token.isdigit():
            suggested_kind, meaning = "po_day", "Kemungkinan tanggal PO"
        else:
            suggested_kind, meaning = "unclassified", "Belum diklasifikasikan"
        row = examples[(supplier_id, token)]
        proposals.append({
            "key": f"{supplier_id}|{token}",
            "alias": token.upper(),
            "supplier_id": supplier_id,
            "supplier_nama": row["supplier_nama"],
            "frequency": count,
            "suggested_kind": suggested_kind,
            "suggested_meaning": meaning,
            "example_mutasi_id": row["mutasi_id"],
            "example": row["deskripsi"],
        })
    proposals.sort(key=lambda item: (
        -item["frequency"],
        item["supplier_nama"].casefold(),
        item["alias"],
    ))
    return proposals[:500]


@router.get("/supplier-aliases/context-preview")
def preview_supplier_context_history(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    proposals = _context_history_proposals(db)
    return {"jumlah": len(proposals), "items": proposals}


@router.post("/supplier-aliases/context-activate")
def activate_supplier_context_history(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    selections = payload.get("memories")
    if not isinstance(selections, list) or not selections:
        raise HTTPException(status_code=422, detail="Pilih kata konteks yang akan diaktifkan.")
    if len(selections) > 500:
        raise HTTPException(status_code=422, detail="Tinjau maksimal 500 kata sekaligus.")
    proposals = {
        item["key"]: item
        for item in _context_history_proposals(db)
    }
    if any(not isinstance(selection, dict) for selection in selections):
        raise HTTPException(status_code=422, detail="Pilihan memori konteks tidak valid.")
    normalized_selections = []
    seen_keys = set()
    for selection in selections:
        key = str(selection.get("key") or "")
        if key not in proposals:
            raise HTTPException(
                status_code=409,
                detail="Sebagian kata konteks berubah. Muat ulang pratinjau.",
            )
        memory_kind = str(selection.get("memory_kind") or "").strip().lower()
        if memory_kind not in {"item", "location", "po_day"}:
            raise HTTPException(status_code=422, detail="Pilih arti kata sebagai barang, lokasi, atau tanggal PO.")
        meaning = str(selection.get("meaning") or "").strip()
        if len(meaning) > 120:
            raise HTTPException(status_code=422, detail="Arti memori terlalu panjang.")
        if key not in seen_keys:
            seen_keys.add(key)
            normalized_selections.append((key, memory_kind, meaning))
    try:
        for key, memory_kind, meaning in normalized_selections:
            proposal = proposals[key]
            alias_text = proposal["alias"]
            alias_normalized = _memory_alias_normalized(alias_text, memory_kind)
            alias = db.query(models.MutasiKasSupplierAlias).filter(
                models.MutasiKasSupplierAlias.alias_normalized == alias_normalized,
                models.MutasiKasSupplierAlias.supplier_id == proposal["supplier_id"],
            ).with_for_update().first()
            before = _serialize_supplier_alias(alias) if alias else None
            if alias is None:
                alias = models.MutasiKasSupplierAlias(
                    alias=alias_text,
                    alias_normalized=alias_normalized,
                    supplier_id=proposal["supplier_id"],
                    bank_key="",
                    memory_kind=memory_kind,
                    meaning=meaning or proposal["suggested_meaning"],
                    source="history",
                    confirmation_count=proposal["frequency"],
                    is_locked=False,
                    is_active=True,
                    created_by=current_user.id,
                    updated_by=current_user.id,
                )
                db.add(alias)
                db.flush()
            else:
                alias.alias = alias_text
                alias.memory_kind = memory_kind
                alias.meaning = meaning or proposal["suggested_meaning"]
                alias.confirmation_count = max(alias.confirmation_count, proposal["frequency"])
                alias.is_active = True
                alias.updated_by = current_user.id
            _write_supplier_memory_audit(
                db,
                alias,
                current_user.id,
                "supplier_context_history_activate",
                before,
                _serialize_supplier_alias(alias),
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Memori konteks berubah saat disimpan.") from error
    return {
        "activated": len(normalized_selections),
        "message": f"{len(normalized_selections)} memori konteks diaktifkan.",
    }


@router.get("/supplier-aliases/recipient-preview")
def preview_recipient_reparse(
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    query = db.query(models.MutasiKas).filter(
        models.MutasiKas.jenis == "debit",
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.non_pembelian_kategori.is_(None),
        models.MutasiKas.transaksi_belanja_id.is_(None),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasTransaksi.mutasi_kas_id)),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasPO.mutasi_kas_id)),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasInvoiceItem.mutasi_kas_id)),
    )
    if tanggal_mulai:
        query = query.filter(models.MutasiKas.tanggal >= tanggal_mulai)
    if tanggal_selesai:
        query = query.filter(models.MutasiKas.tanggal <= tanggal_selesai)
    rows = query.order_by(models.MutasiKas.tanggal, models.MutasiKas.id).limit(2000).all()
    return {
        "jumlah": len(rows),
        "items": [{
            "mutasi_id": row.id,
            "tanggal": row.tanggal.isoformat(),
            "jumlah": float(row.jumlah),
            "penerima_lama": _extract_legacy_recipient_alias(row.deskripsi or ""),
            "penerima_baru": _extract_recipient_alias(row.deskripsi or ""),
            "bank_key": _extract_bank_key(row.deskripsi or ""),
            "berubah": (
                _extract_legacy_recipient_alias(row.deskripsi or "")
                != _extract_recipient_alias(row.deskripsi or "")
            ),
            "deskripsi": row.deskripsi,
        } for row in rows],
    }


@router.post("/supplier-aliases/recipient-apply")
def apply_recipient_reparse(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_ids = payload.get("mutasi_ids")
    if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 2000:
        raise HTTPException(status_code=422, detail="Pilih mutasi yang valid untuk diperbarui.")
    try:
        mutasi_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="ID mutasi tidak valid.") from None
    rows = db.query(models.MutasiKas).filter(
        models.MutasiKas.id.in_(mutasi_ids),
        models.MutasiKas.jenis == "debit",
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.non_pembelian_kategori.is_(None),
        models.MutasiKas.transaksi_belanja_id.is_(None),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasTransaksi.mutasi_kas_id)),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasPO.mutasi_kas_id)),
        ~models.MutasiKas.id.in_(db.query(models.MutasiKasInvoiceItem.mutasi_kas_id)),
    ).with_for_update().all()
    if len(rows) != len(mutasi_ids):
        raise HTTPException(
            status_code=409,
            detail="Sebagian mutasi tidak lagi memenuhi syarat. Muat ulang pratinjau.",
        )
    audit_ids = []
    for row in rows:
        before = {
            "penerima_bank": row.penerima_bank,
            "bank_tujuan_key": row.bank_tujuan_key,
        }
        row.penerima_bank = _extract_recipient_alias(row.deskripsi or "")
        row.bank_tujuan_key = _extract_bank_key(row.deskripsi or "")
        entry = _write_audit(
            db, row, "refresh_recipient_parse", "manual", current_user.id,
            {
                "before": before,
                "after": {
                    "penerima_bank": row.penerima_bank,
                    "bank_tujuan_key": row.bank_tujuan_key,
                },
            },
        )
        db.flush()
        audit_ids.append(entry.id)
    db.commit()
    return {"updated": len(rows), "audit_ids": audit_ids}


@router.post("/supplier-aliases/recipient-undo")
def undo_recipient_reparse(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_ids = payload.get("audit_ids")
    if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 2000:
        raise HTTPException(status_code=422, detail="Pilih riwayat parse yang valid.")
    try:
        audit_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="ID audit tidak valid.") from None
    entries = db.query(models.MutasiKasAuditLog).filter(
        models.MutasiKasAuditLog.id.in_(audit_ids),
        models.MutasiKasAuditLog.action == "refresh_recipient_parse",
    ).with_for_update().all()
    if len(entries) != len(audit_ids):
        raise HTTPException(status_code=404, detail="Sebagian riwayat parse tidak ditemukan.")
    restore_rows = []
    for entry in entries:
        details = json.loads(entry.details or "{}")
        mutation = db.query(models.MutasiKas).filter(
            models.MutasiKas.id == entry.mutasi_kas_id
        ).with_for_update().first()
        after = details.get("after") or {}
        if (
            mutation is None
            or mutation.penerima_bank != after.get("penerima_bank")
            or mutation.bank_tujuan_key != after.get("bank_tujuan_key")
        ):
            raise HTTPException(
                status_code=409,
                detail="Data penerima berubah setelah pratinjau; pembatalan aman tidak dapat dilakukan.",
            )
        restore_rows.append((entry, mutation, details.get("before") or {}))
    try:
        for entry, mutation, before in restore_rows:
            current = {
                "penerima_bank": mutation.penerima_bank,
                "bank_tujuan_key": mutation.bank_tujuan_key,
            }
            mutation.penerima_bank = before.get("penerima_bank")
            mutation.bank_tujuan_key = before.get("bank_tujuan_key")
            _write_audit(
                db,
                mutation,
                "undo_recipient_parse",
                "manual",
                current_user.id,
                {
                    "original_audit_id": entry.id,
                    "before": current,
                    "after": before,
                },
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Parse mutasi berubah saat dibatalkan.") from error
    return {"undone": len(restore_rows)}


@router.get("/supplier-aliases/{alias_id}/audit")
def list_supplier_alias_audit(
    alias_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    entries = db.query(models.MutasiKasAuditLog).filter(
        models.MutasiKasAuditLog.mutasi_fingerprint == f"supplier-memory:{alias_id}",
    ).options(
        joinedload(models.MutasiKasAuditLog.actor),
    ).order_by(
        models.MutasiKasAuditLog.created_at.desc(),
        models.MutasiKasAuditLog.id.desc(),
    ).limit(100).all()
    return [_serialize_audit_log(entry) for entry in entries]


def _update_existing_mutasi_description(
    db: Session,
    mutasi: dict,
    fingerprint: str,
) -> bool:
    query = db.query(models.MutasiKas).filter(
        models.MutasiKas.tanggal == mutasi["tanggal"],
        models.MutasiKas.jumlah == mutasi["jumlah"],
        models.MutasiKas.jenis == mutasi.get("jenis", "debit"),
        models.MutasiKas.duplicate_of_id.is_(None),
    )
    if mutasi["saldo"] is None:
        query = query.filter(models.MutasiKas.saldo.is_(None))
    else:
        query = query.filter(models.MutasiKas.saldo == mutasi["saldo"])

    incoming_time = mutasi.get("waktu")
    incoming_description = normalize_mutasi_description(mutasi.get("deskripsi", ""))
    for existing in query.order_by(models.MutasiKas.id).all():
        incoming_reference = _extract_transfer_reference(mutasi.get("deskripsi", ""))
        existing_reference = _extract_transfer_reference(existing.deskripsi or "")
        if existing.waktu != incoming_time and not (
            incoming_reference
            and existing_reference
            and incoming_reference == existing_reference
        ):
            continue
        if (
            incoming_reference
            and existing_reference
            and incoming_reference != existing_reference
        ):
            continue
        old_description = normalize_mutasi_description(existing.deskripsi or "")
        related_descriptions = (
            not old_description
            or not incoming_description
            or old_description in incoming_description
            or incoming_description in old_description
        )
        if existing.waktu is None and incoming_time is not None:
            existing.waktu = incoming_time
        if (
            related_descriptions
            and len(incoming_description) > len(old_description)
        ):
            existing.deskripsi = mutasi.get("deskripsi", "")
            existing.penerima_bank = _extract_recipient_alias(existing.deskripsi)
            existing.bank_tujuan_key = _extract_bank_key(existing.deskripsi)
            existing.sumber_sheet = mutasi.get("sumber_sheet") or existing.sumber_sheet
        return True
    return False


def _serialize_transaksi(transaksi: models.TransaksiBelanja) -> dict:
    return {
        "id": transaksi.id,
        "nomor_transaksi": transaksi.nomor_transaksi,
        "tanggal_belanja": transaksi.tanggal_belanja.isoformat(),
        "supplier_nama": transaksi.supplier.nama if transaksi.supplier else transaksi.supplier_nama,
        "total": float(transaksi.total or 0),
        "is_estimasi": (
            getattr(transaksi, "auto_po_id", None) is not None
            and getattr(transaksi, "receipt_confirmed_at", None) is None
        ),
        "po_receipt_confirmed": (
            getattr(transaksi, "auto_po_id", None) is not None
            and getattr(transaksi, "receipt_confirmed_at", None) is not None
        ),
    }


def _transaction_balance_map(
    db: Session,
    transactions: list[models.TransaksiBelanja],
) -> dict[int, dict]:
    transaction_ids = [transaction.id for transaction in transactions]
    if not transaction_ids:
        return {}
    links = db.query(
        models.MutasiKasTransaksi.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id,
        models.MutasiKasTransaksi.jumlah_dialokasikan,
        models.MutasiKas.jumlah,
    ).join(
        models.MutasiKas,
        models.MutasiKas.id == models.MutasiKasTransaksi.mutasi_kas_id,
    ).filter(
        models.MutasiKasTransaksi.transaksi_belanja_id.in_(transaction_ids),
        models.MutasiKas.duplicate_of_id.is_(None),
    ).all()
    link_counts = {}
    mutation_ids = {row.mutasi_kas_id for row in links}
    if mutation_ids:
        link_counts = dict(db.query(
            models.MutasiKasTransaksi.mutasi_kas_id,
            func.count(models.MutasiKasTransaksi.transaksi_belanja_id),
        ).filter(
            models.MutasiKasTransaksi.mutasi_kas_id.in_(mutation_ids)
        ).group_by(models.MutasiKasTransaksi.mutasi_kas_id).all())

    links_by_transaction = {}
    for link in links:
        links_by_transaction.setdefault(link.transaksi_belanja_id, []).append(link)
    debt_ids = {
        transaction.hutang_id for transaction in transactions
        if transaction.hutang_id is not None
    }
    debts = {}
    if debt_ids:
        debts = dict(db.query(
            models.HutangSupplier.id,
            models.HutangSupplier.sisa,
        ).filter(models.HutangSupplier.id.in_(debt_ids)).all())

    result = {}
    for transaction in transactions:
        total = max(Decimal(str(transaction.total or 0)), Decimal(0))
        allocated = Decimal(0)
        has_ambiguous_legacy_link = False
        for link in links_by_transaction.get(transaction.id, []):
            if link.jumlah_dialokasikan is not None:
                allocated += Decimal(str(link.jumlah_dialokasikan))
            elif link_counts.get(link.mutasi_kas_id) == 1:
                allocated += Decimal(str(link.jumlah))
            else:
                has_ambiguous_legacy_link = True

        remaining_from_links = max(total - allocated, Decimal(0))
        remaining_from_debt = None
        if transaction.hutang_id in debts:
            remaining_from_debt = max(
                Decimal(str(debts[transaction.hutang_id] or 0)),
                Decimal(0),
            )
        if transaction.status == models.BelanjaStatus.lunas:
            remaining = Decimal(0)
        elif has_ambiguous_legacy_link:
            remaining = min(total, remaining_from_debt) if remaining_from_debt is not None else None
        elif remaining_from_debt is not None:
            remaining = min(remaining_from_links, remaining_from_debt)
        else:
            remaining = remaining_from_links
        result[transaction.id] = {
            "jumlah_terbayar": (
                float(max(total - remaining, Decimal(0)))
                if remaining is not None else None
            ),
            "sisa_belum_dibayar": (
                float(remaining) if remaining is not None else None
            ),
            "alokasi_perlu_diperiksa": has_ambiguous_legacy_link,
        }
    return result


def _week_range(value: date) -> tuple[date, date]:
    start = value - timedelta(days=(value.weekday() + 1) % 7)
    return start, start + timedelta(days=6)


def _serialize_po_supplier(
    po: models.PurchaseOrder,
    supplier_id: int,
    db: Session,
    supplier_data=None,
) -> dict:
    if supplier_data:
        supplier_by_detail, canonical_by_key = supplier_data
        selected_supplier = next(
            (
                supplier for supplier in canonical_by_key.values()
                if supplier.id == supplier_id
            ),
            None,
        )
        if selected_supplier is None:
            selected_supplier = db.get(models.Supplier, supplier_id)
    else:
        selected_supplier = db.get(models.Supplier, supplier_id)
    if selected_supplier:
        supplier_key = _po_supplier_key(selected_supplier.nama)
        if not supplier_data:
            supplier_by_detail, canonical_by_key, _ = _po_supplier_group_data(db, po)
        supplier = canonical_by_key.get(supplier_key, selected_supplier)
        supplier_details = [
            detail for detail in po.details
            if (
                detail_supplier := supplier_by_detail.get(detail.id)
            )
            and _po_supplier_key(detail_supplier.nama) == supplier_key
        ]
    else:
        supplier = None
        supplier_details = [
            detail for detail in po.details
            if detail.supplier_id == supplier_id
        ]
    items = [
        {
            "nama_item": detail.nama_item_raw or (
                detail.item.nama_item if detail.item else "Item PO"
            ),
            "qty": float(detail.qty or 0),
            "satuan": detail.satuan,
            "harga_satuan": float(detail.harga_satuan or 0),
            "subtotal_estimasi": float(
                Decimal(str(detail.qty or 0)) * Decimal(str(detail.harga_satuan or 0))
            ),
        }
        for detail in supplier_details
    ]
    return {
        "po_id": po.id,
        "nomor_po": po.nomor_po,
        "tanggal_po": po.tanggal_po.isoformat(),
        "status": po.status.value if hasattr(po.status, "value") else str(po.status),
        "dapur": po.dapur.nama if po.dapur else "Dapur tidak diketahui",
        "supplier_id": supplier.id,
        "supplier_nama": supplier.nama if supplier else "Supplier tidak diketahui",
        "total_estimasi": sum(item["subtotal_estimasi"] for item in items),
        "items": items,
    }


def _rank_po_candidates(
    mutasi: models.MutasiKas,
    purchase_orders: list[models.PurchaseOrder],
    db: Session,
    supplier_data_by_po=None,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None = None,
    require_supplier_match: bool = True,
    limit: int | None = 30,
) -> list[dict]:
    candidates = []
    recipient_alias = _extract_recipient_alias(mutasi.deskripsi)
    for po in purchase_orders:
        supplier_data = (
            supplier_data_by_po.get(po.id)
            if supplier_data_by_po is not None else None
        )
        if supplier_data is None:
            supplier_by_detail, canonical_by_key, _ = _po_supplier_group_data(db, po)
            supplier_data = (supplier_by_detail, canonical_by_key)
            if supplier_data_by_po is not None:
                supplier_data_by_po[po.id] = supplier_data
        _, canonical_by_key = supplier_data
        for supplier_id in {
            supplier.id for supplier in canonical_by_key.values()
        }:
            candidate = _serialize_po_supplier(
                po, supplier_id, db, supplier_data=supplier_data
            )
            matching_aliases = [
                alias for alias in (supplier_aliases or {}).get(recipient_alias, [])
                if (
                    alias.supplier_id == supplier_id
                    and alias.memory_kind == "recipient"
                    and _alias_matches_bank(alias, _extract_bank_key(mutasi.deskripsi))
                )
            ]
            context_memories = _matching_context_memories(
                mutasi.deskripsi, supplier_id, supplier_aliases
            )
            candidate["penerima_cocok"] = bool(matching_aliases)
            candidate["alias_terkonfirmasi"] = any(
                alias.is_locked or alias.confirmation_count >= 2
                for alias in matching_aliases
            )
            candidate["alias_penerima"] = recipient_alias if matching_aliases else None
            candidate["memori_konteks"] = [
                {
                    "kata": memory.alias,
                    "jenis": memory.memory_kind,
                    "arti": memory.meaning,
                    "frekuensi": memory.confirmation_count,
                }
                for memory in context_memories
            ]
            candidate["memori_konteks_cocok"] = bool(context_memories)
            candidate["kemiripan_supplier"] = max(
                100 if matching_aliases else 0,
                85 if context_memories else 0,
                _text_similarity(
                    candidate["supplier_nama"], mutasi.deskripsi
                ),
            )
            if require_supplier_match:
                supplier_matches = (
                    bool(matching_aliases)
                    or bool(context_memories)
                    or candidate["kemiripan_supplier"] >= 65
                )
                if not supplier_matches:
                    continue
            candidate["selisih_nominal"] = round(
                candidate["total_estimasi"] - float(mutasi.jumlah), 2
            )
            candidates.append(candidate)

    candidates.sort(key=lambda item: (
        -item["kemiripan_supplier"],
        abs(item["selisih_nominal"]),
        item["supplier_nama"].casefold(),
        item["tanggal_po"],
        item["nomor_po"],
    ))
    return candidates if limit is None else candidates[:limit]


def _match_tokens(value: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (value or "").casefold())


def _text_similarity(left: str, right: str) -> int:
    left_text = " ".join(_match_tokens(left))
    right_text = " ".join(_match_tokens(right))
    if not left_text or not right_text:
        return 0
    return round(fuzz.token_set_ratio(left_text, right_text))


def _transaction_in_payment_window(
    mutasi: models.MutasiKas,
    transaksi: models.TransaksiBelanja,
) -> bool:
    return (
        mutasi.tanggal - timedelta(days=9)
        <= transaksi.tanggal_belanja
        <= mutasi.tanggal
    )


def _reference_found(reference: list[str], description_tokens: list[str]) -> bool:
    return bool(reference) and any(
        description_tokens[index:index + len(reference)] == reference
        for index in range(len(description_tokens) - len(reference) + 1)
    )


def _candidate_signals(
    mutasi: models.MutasiKas,
    transaksi: models.TransaksiBelanja,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None = None,
    balance_by_transaction: dict[int, dict] | None = None,
) -> dict:
    description = " ".join(_match_tokens(mutasi.deskripsi))
    supplier_name = transaksi.supplier.nama if transaksi.supplier else transaksi.supplier_nama or ""
    name_similarity = _text_similarity(supplier_name, description)
    recipient_alias = _extract_recipient_alias(mutasi.deskripsi)
    bank_key = _extract_bank_key(mutasi.deskripsi)
    recipient_similarity = _text_similarity(supplier_name, recipient_alias)
    alias_record = next(
        (
            alias for alias in (supplier_aliases or {}).get(recipient_alias, [])
            if alias.memory_kind == "recipient"
            and _alias_matches_bank(alias, bank_key)
            and ((
                transaksi.supplier_id is not None
                and alias.supplier_id == transaksi.supplier_id
            ) or (
                transaksi.supplier_id is None
                and getattr(alias, "supplier", None) is not None
                and _po_supplier_key(alias.supplier.nama)
                == _po_supplier_key(supplier_name)
            ))
        ),
        None,
    )
    context_memories = _matching_context_memories(
        mutasi.deskripsi,
        transaksi.supplier_id or -1,
        supplier_aliases,
    )
    transaction_balance = (balance_by_transaction or {}).get(transaksi.id) or {
        "jumlah_terbayar": 0.0,
        "sisa_belum_dibayar": float(transaksi.total or 0),
        "alokasi_perlu_diperiksa": False,
    }
    remaining_amount = transaction_balance["sisa_belum_dibayar"]
    if remaining_amount is None:
        remaining_amount = float(transaksi.total or 0)
    remaining_decimal = Decimal(str(remaining_amount))
    mutation_amount = Decimal(str(mutasi.jumlah))
    amount_difference = remaining_decimal - mutation_amount
    date_difference = (transaksi.tanggal_belanja - mutasi.tanggal).days

    reference = _match_tokens(transaksi.nomor_transaksi or "")
    description_tokens = description.split()

    related_items = {}
    po_references = set()
    po_dates = set()
    item_details = []
    nominal_per_po = {}
    item_similarity = 0
    location_similarity = 0
    for detail in getattr(transaksi, "details", []) or []:
        detail_data = {
            "nama_item": getattr(detail, "nama_item", "") or "",
            "qty": float(getattr(detail, "qty_beli", 0) or 0),
            "satuan": getattr(detail, "satuan", None),
            "harga_satuan": float(getattr(detail, "harga_satuan", 0) or 0),
            "subtotal": float(getattr(detail, "subtotal", 0) or 0),
            "alokasi": [],
        }
        base_item_names = {
            name for name in (
                getattr(detail, "nama_item", None),
                getattr(getattr(detail, "item", None), "nama_item", None),
            )
            if name
        }
        allocations = getattr(detail, "alokasi", []) or []
        if not allocations:
            for item_name in base_item_names:
                related_items[(item_name, None, None)] = {
                    "nama_item": item_name,
                    "nomor_po": None,
                    "dapur": None,
                }

        for allocation in allocations:
            po = getattr(allocation, "po", None)
            po_detail = getattr(allocation, "po_detail", None)
            item_names = base_item_names | {
                name for name in (
                    getattr(po_detail, "nama_item_raw", None),
                    getattr(getattr(po_detail, "item", None), "nama_item", None),
                )
                if name
            }
            location_name = getattr(getattr(po, "dapur", None), "nama", None)
            po_number = getattr(po, "nomor_po", None)
            if po_number:
                po_references.add(po_number)
            po_date = getattr(po, "tanggal_po", None)
            if po_date:
                po_dates.add(po_date)
            allocation_subtotal = Decimal(str(getattr(allocation, "subtotal", 0) or 0))
            allocation_data = {
                "nomor_po": po_number,
                "tanggal_po": po_date.isoformat() if po_date else None,
                "dapur": location_name,
                "qty": float(getattr(allocation, "qty_alokasi", 0) or 0),
                "subtotal": float(allocation_subtotal),
            }
            detail_data["alokasi"].append(allocation_data)
            if po_number:
                po_key = (po_number, po_date.isoformat() if po_date else None, location_name)
                nominal_per_po.setdefault(po_key, Decimal(0))
                nominal_per_po[po_key] += allocation_subtotal
            location_similarity = max(
                location_similarity,
                _text_similarity(location_name or "", description),
            )
            for item_name in item_names:
                key = (item_name, po_number, location_name)
                related_items[key] = {
                    "nama_item": item_name,
                    "nomor_po": po_number,
                    "dapur": location_name,
                }

        for item_name in base_item_names:
            item_similarity = max(
                item_similarity,
                _text_similarity(item_name, description),
            )
        for allocation in allocations:
            po_detail = getattr(allocation, "po_detail", None)
            for item_name in (
                getattr(po_detail, "nama_item_raw", None),
                getattr(getattr(po_detail, "item", None), "nama_item", None),
            ):
                if item_name:
                    item_similarity = max(
                        item_similarity,
                        _text_similarity(item_name, description),
                    )
        item_details.append(detail_data)

    related_items = sorted(
        related_items.values(),
        key=lambda item: (
            -_text_similarity(item["nama_item"], description),
            item["nomor_po"] or "",
        ),
    )[:5]

    return {
        **_serialize_transaksi(transaksi),
        **transaction_balance,
        "selisih_nominal": float(amount_difference),
        "nominal_sama": amount_difference.quantize(Decimal("0.01")) == Decimal("0.00"),
        "selisih_tanggal_hari": date_difference,
        "kemiripan_nama": name_similarity,
        "kemiripan_penerima": recipient_similarity,
        "penerima_cocok": alias_record is not None or recipient_similarity >= 95,
        "alias_terkonfirmasi": bool(
            alias_record
            and (alias_record.is_locked or alias_record.confirmation_count >= 2)
        ),
        "alias_penerima": alias_record.alias if alias_record else None,
        "memori_konteks": [
            {
                "kata": memory.alias,
                "jenis": memory.memory_kind,
                "arti": memory.meaning,
                "frekuensi": memory.confirmation_count,
            }
            for memory in context_memories
        ],
        "memori_konteks_cocok": bool(context_memories),
        "nomor_referensi_cocok": _reference_found(reference, description_tokens),
        "nomor_po_cocok": any(
            _reference_found(_match_tokens(po_number), description_tokens)
            for po_number in po_references
        ),
        "kemiripan_item": item_similarity,
        "kemiripan_lokasi_po": location_similarity,
        "item_terkait": related_items,
        "tanggal_po": sorted(po_date.isoformat() for po_date in po_dates),
        "item_detail": item_details,
        "nominal_per_po": [
            {
                "nomor_po": po_number,
                "tanggal_po": po_date,
                "dapur": dapur,
                "subtotal": float(subtotal),
            }
            for (po_number, po_date, dapur), subtotal in sorted(
                nominal_per_po.items(),
                key=lambda pair: (pair[0][1] or "", pair[0][0] or ""),
            )
        ],
    }


def _rank_candidates(
    mutasi: models.MutasiKas,
    transactions: list,
    limit: int = 20,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None = None,
    balance_by_transaction: dict[int, dict] | None = None,
    allow_any_date: bool = False,
) -> list[dict]:
    ranked = []
    for item in transactions:
        if not (
            allow_any_date or _transaction_in_payment_window(mutasi, item)
        ):
            continue
        if (
            getattr(item, "auto_po_id", None) is not None
            and getattr(item, "receipt_confirmed_at", None) is None
        ):
            continue
        candidate = _candidate_signals(
            mutasi,
            item,
            supplier_aliases,
            balance_by_transaction,
        )
        remaining = candidate.get("sisa_belum_dibayar")
        if remaining is None or remaining <= 0:
            continue
        ranked.append((candidate, item))
    ranked.sort(key=lambda pair: (
        not pair[0]["nominal_sama"],
        abs(pair[0]["selisih_tanggal_hari"]),
        not pair[0]["alias_terkonfirmasi"],
        not pair[0]["penerima_cocok"],
        not pair[0].get("memori_konteks_cocok"),
        not (pair[0]["nomor_referensi_cocok"] or pair[0]["nomor_po_cocok"]),
        not pair[0]["nomor_referensi_cocok"],
        -pair[0]["kemiripan_nama"],
        -pair[0]["kemiripan_item"],
        -pair[0]["kemiripan_lokasi_po"],
        abs(Decimal(str(pair[0]["selisih_nominal"]))),
        abs((pair[1].tanggal_belanja - mutasi.tanggal).days),
        pair[1].id,
    ))
    return [candidate for candidate, _ in ranked[:limit]]


def _has_relevant_transaction_candidate(candidates: list[dict]) -> bool:
    signal_keys = (
        "penerima_cocok",
        "nomor_referensi_cocok",
        "nomor_po_cocok",
        "kemiripan_nama",
        "kemiripan_item",
        "kemiripan_lokasi_po",
        "memori_konteks_cocok",
        "nominal_sama",
    )
    for candidate in candidates:
        if not any(key in candidate for key in signal_keys):
            return True
        if (
            candidate.get("penerima_cocok")
            or candidate.get("nomor_referensi_cocok")
            or candidate.get("nomor_po_cocok")
            or candidate.get("kemiripan_nama", 0) >= 65
            or candidate.get("kemiripan_item", 0) >= 70
            or candidate.get("kemiripan_lokasi_po", 0) >= 85
            or candidate.get("memori_konteks_cocok")
            or candidate.get("nominal_sama")
        ):
            return True
    return False


def _exact_amount_combinations(
    candidates: list[dict],
    target: Decimal,
    max_candidates: int = 12,
    max_states: int = 1000,
    max_results: int = 3,
) -> list[list[int]]:
    target_cents = int(target.quantize(Decimal("0.01")) * 100)
    if target_cents <= 0:
        return []
    eligible = []
    for candidate in candidates:
        reconciliation_amount = candidate.get("nominal_rekonsiliasi")
        if reconciliation_amount is None:
            reconciliation_amount = candidate.get("sisa_belum_dibayar")
        if (
            reconciliation_amount is not None
            and Decimal(str(reconciliation_amount)) > 0
            and not candidate.get("alokasi_perlu_diperiksa")
            and (
                candidate.get("penerima_cocok")
                or candidate.get("nomor_referensi_cocok")
                or candidate.get("nomor_po_cocok")
                or candidate.get("kemiripan_nama", 0) >= 65
                or candidate.get("kemiripan_item", 0) >= 70
                or candidate.get("kemiripan_lokasi_po", 0) >= 85
                or candidate.get("memori_konteks_cocok")
                or candidate.get("nominal_sama")
            )
        ):
            eligible.append(candidate)
    eligible = eligible[:max_candidates]
    states: dict[int, list[list[int]]] = {0: [[]]}
    exact_combinations = []
    for candidate in eligible:
        amount = Decimal(str(
            candidate.get("nominal_rekonsiliasi")
            or candidate["sisa_belum_dibayar"]
        ))
        cents = int(amount.quantize(Decimal("0.01")) * 100)
        if cents <= 0 or cents > target_cents:
            continue
        state_snapshot = [
            (subtotal, list(combinations))
            for subtotal, combinations in states.items()
        ]
        for subtotal, combinations in state_snapshot:
            new_total = subtotal + cents
            if new_total > target_cents:
                continue
            new_combinations = [
                combination + [candidate["id"]]
                for combination in combinations
            ]
            if new_total == target_cents:
                exact_combinations.extend(new_combinations)
                exact_combinations = exact_combinations[:max_results]
            else:
                existing = states.setdefault(new_total, [])
                for combination in new_combinations:
                    if len(existing) < max_results:
                        existing.append(combination)
        if len(states) > max_states:
            retained_totals = sorted(
                (subtotal for subtotal in states if subtotal != 0),
                key=lambda subtotal: target_cents - subtotal,
            )[:max_states - 1]
            retained_states = {
                subtotal: states[subtotal]
                for subtotal in retained_totals
            }
            states = {0: states[0]}
            states.update(retained_states)
        if len(exact_combinations) >= max_results:
            break
    unique = []
    seen = set()
    for combination in exact_combinations:
        key = tuple(combination)
        if key not in seen:
            seen.add(key)
            unique.append(combination)
    return unique


def _exact_po_supplier_combinations(
    candidates: list[dict],
    target: Decimal,
) -> list[list[dict]]:
    grouped = {}
    for candidate in candidates:
        grouped.setdefault(candidate["supplier_id"], []).append(candidate)
    results = []
    for supplier_candidates in grouped.values():
        mapped = [
            {
                "id": index,
                "sisa_belum_dibayar": candidate["total_estimasi"],
                "penerima_cocok": candidate.get("penerima_cocok"),
                "kemiripan_nama": candidate.get("kemiripan_supplier", 0),
            }
            for index, candidate in enumerate(supplier_candidates)
        ]
        combinations = _exact_amount_combinations(mapped, target)
        for combination in combinations:
            results.append([supplier_candidates[index] for index in combination])
            if len(results) >= 3:
                return results
    return results


def _serialize_mutasi(
    mutasi: models.MutasiKas,
    transaksi_map: dict,
    candidates: list,
    linked_transactions: list | None = None,
    linked_pos: list | None = None,
    po_candidates: list | None = None,
    linked_allocations: dict | None = None,
    balance_by_transaction: dict | None = None,
    classification_rules: list | None = None,
    linked_invoice_items: list[dict] | None = None,
) -> dict:
    if linked_transactions is None:
        legacy_transaction = transaksi_map.get(mutasi.transaksi_belanja_id)
        linked_transactions = [legacy_transaction] if legacy_transaction else []
    linked_pos = linked_pos or []
    linked_invoice_items = linked_invoice_items or []
    po_candidates = po_candidates or []
    po_combinations = (
        _exact_po_supplier_combinations(po_candidates, Decimal(str(mutasi.jumlah)))
        if po_candidates else []
    )
    non_purchase_category = getattr(mutasi, "non_pembelian_kategori", None)
    non_purchase_note = getattr(mutasi, "non_pembelian_catatan", None)
    if mutasi.jenis == "kredit":
        status_pencocokan = "arus_masuk"
    elif linked_transactions or linked_pos or linked_invoice_items or mutasi.transaksi_belanja_id is not None:
        status_pencocokan = "cocok"
    else:
        status_pencocokan = (
            "belum_cocok"
            if _has_relevant_transaction_candidate(candidates) or po_candidates
            else "tidak_cocok"
        )
    linked_allocations = linked_allocations or {}
    serialized_transactions = []
    for transaksi in linked_transactions:
        if transaksi is None:
            continue
        serialized = _serialize_transaksi(transaksi)
        serialized.update((balance_by_transaction or {}).get(transaksi.id, {}))
        amount, note = linked_allocations.get((mutasi.id, transaksi.id), (None, None))
        serialized["jumlah_dialokasikan"] = float(amount) if amount is not None else None
        serialized["catatan_selisih"] = note
        serialized_transactions.append(serialized)

    exact_combinations = _exact_amount_combinations(
        candidates,
        Decimal(str(mutasi.jumlah)),
    ) if mutasi.jenis == "debit" and not serialized_transactions and not linked_pos else []
    if mutasi.jenis == "kredit":
        status_final = "arus_masuk"
        follow_up_reason = None
    elif linked_transactions or linked_pos or linked_invoice_items or mutasi.transaksi_belanja_id is not None:
        status_final = (
            "cocok_blj" if linked_transactions
            else "cocok_po" if linked_pos
            else "cocok_invoice"
        )
        follow_up_reason = None
    elif non_purchase_category:
        status_final = "non_pembelian"
        follow_up_reason = None
    else:
        status_final = "perlu_tindak_lanjut"
        exact_amount_candidates = [
            item for item in candidates
            if (
                item.get("nominal_rekonsiliasi")
                or item.get("sisa_belum_dibayar")
            ) is not None
            and Decimal(str(
                item.get("nominal_rekonsiliasi")
                or item.get("sisa_belum_dibayar")
            )).quantize(Decimal("0.01"))
            == Decimal(str(mutasi.jumlah)).quantize(Decimal("0.01"))
            and (
                item.get("penerima_cocok")
                or item.get("kemiripan_nama", 0) >= 65
                or item.get("nomor_referensi_cocok")
                or item.get("nomor_po_cocok")
                or item.get("nominal_sama")
            )
        ]
        if any(item.get("alokasi_perlu_diperiksa") for item in candidates):
            follow_up_reason = (
                "Riwayat alokasi pembayaran BLJ lama belum lengkap; periksa manual sebelum mencocokkan."
            )
        elif len(exact_combinations) > 1 or len(exact_amount_candidates) > 1:
            follow_up_reason = (
                "Ada beberapa pilihan BLJ/kombinasi dengan nominal pas; pastikan supplier dan referensi sebelum memilih."
            )
        elif exact_amount_candidates or exact_combinations:
            follow_up_reason = (
                "Ada BLJ dengan nominal pas; periksa supplier dan referensi lalu cocokkan."
            )
        elif po_candidates:
            follow_up_reason = (
                "Ada beberapa kombinasi estimasi PO dengan nominal pas; pastikan supplier dan nota."
                if len(po_combinations) > 1
                else (
                    "Ada kombinasi estimasi PO dengan nominal pas; pastikan supplier dan nota."
                    if po_combinations else
                    "BLJ aktual belum tersedia; tinjau PO minggu ini per supplier."
                )
            )
        elif candidates:
            follow_up_reason = (
                "Ada BLJ dalam rentang tanggal; periksa supplier, nominal, dan sisa hutang."
            )
        else:
            follow_up_reason = (
                "Tidak ada kandidat BLJ atau PO; periksa nota/PO atau klasifikasikan arus non-pembelian."
            )

    normalized_description = normalize_mutasi_description(mutasi.deskripsi or "")
    matching_rules = [
        rule for rule in (classification_rules or [])
        if rule.is_active
        and rule.keyword_normalized
        and rule.keyword_normalized in normalized_description
    ]
    matching_rules.sort(key=lambda rule: len(rule.keyword_normalized), reverse=True)
    suggestion = None
    if matching_rules:
        strongest_length = len(matching_rules[0].keyword_normalized)
        strongest_rules = [
            rule for rule in matching_rules
            if len(rule.keyword_normalized) == strongest_length
        ]
        if len({rule.kategori for rule in strongest_rules}) == 1:
            rule = strongest_rules[0]
            suggestion = {"kategori": rule.kategori, "keyword": rule.keyword}

    return {
        "id": mutasi.id,
        "tanggal": mutasi.tanggal.isoformat(),
        "waktu": mutasi.waktu.isoformat() if mutasi.waktu else None,
        "deskripsi": mutasi.deskripsi,
        "penerima_bank": (
            mutasi.penerima_bank or _extract_recipient_alias(mutasi.deskripsi or "")
        ),
        "bank_tujuan_key": (
            mutasi.bank_tujuan_key or _extract_bank_key(mutasi.deskripsi or "")
        ),
        "jenis": mutasi.jenis,
        "jumlah": float(mutasi.jumlah),
        "saldo": float(mutasi.saldo) if mutasi.saldo is not None else None,
        "sumber_sheet": mutasi.sumber_sheet,
        "status_pencocokan": status_pencocokan,
        "status_final": status_final,
        "status_final_label": {
            "cocok_blj": "Cocok dengan BLJ",
            "cocok_po": "Cocok dengan PO",
            "cocok_invoice": "Cocok invoice (BLJ belum ada)",
            "non_pembelian": "Non-pembelian",
            "perlu_tindak_lanjut": "Perlu tindak lanjut",
            "arus_masuk": "Arus kas masuk",
        }[status_final],
        "alasan_tindak_lanjut": follow_up_reason,
        "non_pembelian_kategori": non_purchase_category,
        "non_pembelian_label": CLASSIFICATION_CATEGORIES.get(
            non_purchase_category
        ),
        "non_pembelian_catatan": non_purchase_note,
        "saran_klasifikasi": suggestion,
        "kombinasi_nominal_pas": exact_combinations,
        "transaksi_belanja": serialized_transactions[0] if serialized_transactions else None,
        "transaksi_belanja_list": serialized_transactions,
        "po_list": linked_pos,
        "invoice_item_matches": linked_invoice_items,
        "po_kandidat": po_candidates,
        "kombinasi_po_nominal_pas": [
            [
                {"po_id": po["po_id"], "supplier_id": po["supplier_id"]}
                for po in combination
            ]
            for combination in po_combinations
        ],
        "kandidat": candidates,
    }


def _write_audit(
    db: Session,
    mutasi: models.MutasiKas,
    action: str,
    source: str,
    actor_id: int | None,
    details: dict | None = None,
) -> models.MutasiKasAuditLog:
    entry = models.MutasiKasAuditLog(
        mutasi_kas_id=mutasi.id,
        mutasi_fingerprint=mutasi.fingerprint,
        action=action,
        source=source,
        actor_id=actor_id,
        jumlah=mutasi.jumlah,
        details=json.dumps(details or {}, ensure_ascii=True, default=str),
    )
    db.add(entry)
    return entry


def _serialize_audit_log(entry: models.MutasiKasAuditLog) -> dict:
    try:
        details = json.loads(entry.details or "{}")
    except json.JSONDecodeError:
        details = {"raw": entry.details}
    return {
        "id": entry.id,
        "mutasi_kas_id": entry.mutasi_kas_id,
        "mutasi_fingerprint": entry.mutasi_fingerprint,
        "action": entry.action,
        "source": entry.source,
        "actor_id": entry.actor_id,
        "actor_name": entry.actor.nama if entry.actor else None,
        "jumlah": float(entry.jumlah) if entry.jumlah is not None else None,
        "details": details,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


def _classification_keyword(value: str) -> tuple[str, str]:
    if not isinstance(value, str):
        raise HTTPException(status_code=422, detail="Kata kunci aturan tidak valid.")
    keyword = " ".join(value.split()).strip()
    normalized = normalize_mutasi_description(keyword)
    if len(normalized) < 3:
        raise HTTPException(
            status_code=422,
            detail="Kata kunci aturan minimal harus terdiri dari 3 karakter.",
        )
    return keyword, normalized


@router.get("/classification-categories")
def list_classification_categories(
    _: models.User = Depends(auth.require_finance),
):
    return [
        {"value": value, "label": label}
        for value, label in CLASSIFICATION_CATEGORIES.items()
    ]


@router.get("/classification-rules")
def list_classification_rules(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    rules = db.query(models.MutasiKasClassificationRule).order_by(
        models.MutasiKasClassificationRule.keyword_normalized
    ).all()
    return [
        {
            "id": rule.id,
            "keyword": rule.keyword,
            "kategori": rule.kategori,
            "is_active": rule.is_active,
        }
        for rule in rules
    ]


@router.post("/classification-rules")
def create_classification_rule(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    try:
        keyword, normalized = _classification_keyword(payload.get("keyword", ""))
    except HTTPException:
        raise
    kategori = payload.get("kategori")
    if not isinstance(kategori, str) or kategori not in CLASSIFICATION_CATEGORIES:
        raise HTTPException(status_code=422, detail="Kategori klasifikasi tidak valid.")
    rule = models.MutasiKasClassificationRule(
        keyword=keyword,
        keyword_normalized=normalized,
        kategori=kategori,
        is_active=True,
        created_by=current_user.id,
    )
    db.add(rule)
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Aturan dengan kata kunci tersebut sudah ada.",
        ) from error
    db.refresh(rule)
    return {"id": rule.id, "keyword": rule.keyword, "kategori": rule.kategori, "is_active": rule.is_active}


@router.put("/classification-rules/{rule_id}")
def update_classification_rule(
    rule_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    rule = db.get(models.MutasiKasClassificationRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Aturan klasifikasi tidak ditemukan.")
    if "keyword" in payload:
        rule.keyword, rule.keyword_normalized = _classification_keyword(payload["keyword"])
    if "kategori" in payload:
        if (
            not isinstance(payload["kategori"], str)
            or payload["kategori"] not in CLASSIFICATION_CATEGORIES
        ):
            raise HTTPException(status_code=422, detail="Kategori klasifikasi tidak valid.")
        rule.kategori = payload["kategori"]
    if "is_active" in payload:
        if not isinstance(payload["is_active"], bool):
            raise HTTPException(status_code=422, detail="Status aturan tidak valid.")
        rule.is_active = payload["is_active"]
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Aturan dengan kata kunci tersebut sudah ada.",
        ) from error
    return {"id": rule.id, "keyword": rule.keyword, "kategori": rule.kategori, "is_active": rule.is_active}


@router.delete("/classification-rules/{rule_id}")
def delete_classification_rule(
    rule_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    rule = db.get(models.MutasiKasClassificationRule, rule_id)
    if not rule:
        raise HTTPException(status_code=404, detail="Aturan klasifikasi tidak ditemukan.")
    db.delete(rule)
    db.commit()
    return {"message": "Aturan klasifikasi dihapus."}


def _explicit_allocation_overallocations(db: Session) -> dict:
    links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.jumlah_dialokasikan.is_not(None)
    ).all()
    totals_by_transaction = {}
    totals_by_mutation = {}
    transaction_ids = {link.transaksi_belanja_id for link in links}
    mutation_ids = {link.mutasi_kas_id for link in links}
    for link in links:
        amount = Decimal(str(link.jumlah_dialokasikan))
        totals_by_transaction[link.transaksi_belanja_id] = (
            totals_by_transaction.get(link.transaksi_belanja_id, Decimal(0)) + amount
        )
        totals_by_mutation[link.mutasi_kas_id] = (
            totals_by_mutation.get(link.mutasi_kas_id, Decimal(0)) + amount
        )
    transactions = {
        row.id: row
        for row in db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.id.in_(transaction_ids or {-1})
        ).all()
    }
    mutations = {
        row.id: row
        for row in db.query(models.MutasiKas).filter(
            models.MutasiKas.id.in_(mutation_ids or {-1})
        ).all()
    }
    transaction_overallocations = [
        {
            "transaksi_belanja_id": transaction_id,
            "nomor_transaksi": transactions[transaction_id].nomor_transaksi,
            "alokasi_tercatat": float(total),
            "total_blj": float(transactions[transaction_id].total or 0),
        }
        for transaction_id, total in totals_by_transaction.items()
        if transaction_id in transactions
        and total > Decimal(str(transactions[transaction_id].total or 0))
    ]
    mutation_overallocations = [
        {
            "mutasi_kas_id": mutation_id,
            "alokasi_tercatat": float(total),
            "nominal_mutasi": float(mutations[mutation_id].jumlah),
        }
        for mutation_id, total in totals_by_mutation.items()
        if mutation_id in mutations and total > Decimal(str(mutations[mutation_id].jumlah))
    ]
    return {
        "transaksi_belanja": transaction_overallocations,
        "mutasi_kas": mutation_overallocations,
    }


def _legacy_allocation_review(db: Session) -> dict:
    unknown_links = db.query(models.MutasiKasTransaksi).join(
        models.MutasiKas,
        models.MutasiKas.id == models.MutasiKasTransaksi.mutasi_kas_id,
    ).filter(
        models.MutasiKasTransaksi.jumlah_dialokasikan.is_(None)
    ).filter(
        models.MutasiKas.duplicate_of_id.is_(None)
    ).order_by(
        models.MutasiKasTransaksi.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id,
    ).all()
    explicit_overallocations = _explicit_allocation_overallocations(db)
    if not unknown_links:
        return {
            "items": [],
            "explicit_overallocations": explicit_overallocations,
            "unknown_count": 0,
            "suggested_count": 0,
        }

    mutation_ids = {link.mutasi_kas_id for link in unknown_links}
    transaction_ids = {link.transaksi_belanja_id for link in unknown_links}
    related_links = db.query(models.MutasiKasTransaksi).filter(or_(
        models.MutasiKasTransaksi.mutasi_kas_id.in_(mutation_ids),
        models.MutasiKasTransaksi.transaksi_belanja_id.in_(transaction_ids),
    )).all()
    links_by_mutation = {}
    links_by_transaction = {}
    for link in related_links:
        links_by_mutation.setdefault(link.mutasi_kas_id, []).append(link)
        links_by_transaction.setdefault(link.transaksi_belanja_id, []).append(link)

    mutations = {
        row.id: row
        for row in db.query(models.MutasiKas).filter(
            models.MutasiKas.id.in_(mutation_ids)
        ).all()
    }
    transactions = {
        row.id: row
        for row in db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.id.in_(transaction_ids)
        ).all()
    }
    debt_ids = {
        row.hutang_id for row in transactions.values()
        if row.hutang_id is not None
    }
    debts = {}
    payments_by_reference = {}
    transaction_count_by_debt = {}
    if debt_ids:
        debts = dict(db.query(
            models.HutangSupplier.id,
            models.HutangSupplier.sisa,
        ).filter(models.HutangSupplier.id.in_(debt_ids)).all())
        transaction_count_by_debt = dict(db.query(
            models.TransaksiBelanja.hutang_id,
            func.count(models.TransaksiBelanja.id),
        ).filter(
            models.TransaksiBelanja.hutang_id.in_(debt_ids)
        ).group_by(models.TransaksiBelanja.hutang_id).all())
        payment_rows = db.query(models.PembayaranHutang).filter(
            models.PembayaranHutang.hutang_id.in_(debt_ids)
        ).all()
        for payment in payment_rows:
            payments_by_reference.setdefault(
                (payment.hutang_id, payment.referensi),
                Decimal(0),
            )
            payments_by_reference[(payment.hutang_id, payment.referensi)] += Decimal(
                str(payment.jumlah_bayar or 0)
            )

    suggestions = {}
    for mutasi_id, mutation_links in links_by_mutation.items():
        mutation = mutations.get(mutasi_id)
        if not mutation or not mutation_links:
            continue
        all_unallocated = all(link.jumlah_dialokasikan is None for link in mutation_links)
        unique_transaction_links = all(
            len(links_by_transaction.get(link.transaksi_belanja_id, [])) == 1
            for link in mutation_links
        )
        total = sum(
            (
                Decimal(str(transactions[link.transaksi_belanja_id].total or 0))
                for link in mutation_links
                if link.transaksi_belanja_id in transactions
            ),
            Decimal(0),
        )
        paid = all(
            (
                transactions[link.transaksi_belanja_id].status == models.BelanjaStatus.lunas
                or (
                    transactions[link.transaksi_belanja_id].hutang_id in debts
                    and Decimal(str(debts[transactions[link.transaksi_belanja_id].hutang_id] or 0)) <= 0
                )
            )
            for link in mutation_links
            if link.transaksi_belanja_id in transactions
        )
        if (
            all_unallocated
            and unique_transaction_links
            and paid
            and total > 0
            and total == Decimal(str(mutation.jumlah))
            and all(link.transaksi_belanja_id in transactions for link in mutation_links)
        ):
            for link in mutation_links:
                transaction = transactions[link.transaksi_belanja_id]
                suggestions[(link.mutasi_kas_id, link.transaksi_belanja_id)] = (
                    Decimal(str(transaction.total or 0)),
                    "Total BLJ pada transfer sama persis; setiap BLJ hanya tertaut ke mutasi ini dan berstatus lunas.",
                )

    items = []
    for link in unknown_links:
        mutation = mutations.get(link.mutasi_kas_id)
        transaction = transactions.get(link.transaksi_belanja_id)
        if not mutation or not transaction:
            continue
        ref = f"Mutasi kas #{mutation.id}"
        debt_id = transaction.hutang_id
        payment_amount = payments_by_reference.get((debt_id, ref), Decimal(0))
        if (
            debt_id is not None
            and transaction_count_by_debt.get(debt_id) == 1
            and payment_amount > 0
            and payment_amount <= Decimal(str(transaction.total or 0))
        ):
            suggestion = (
                payment_amount,
                "Jumlah pembayaran tercatat dengan referensi mutasi ini.",
            )
        else:
            suggestion = suggestions.get((link.mutasi_kas_id, link.transaksi_belanja_id))
        items.append({
            "mutasi_kas_id": mutation.id,
            "transaksi_belanja_id": transaction.id,
            "nomor_transaksi": transaction.nomor_transaksi,
            "nominal_mutasi": float(mutation.jumlah),
            "total_blj": float(transaction.total or 0),
            "jumlah_dialokasikan": float(suggestion[0]) if suggestion else None,
            "status": "saran" if suggestion else "perlu_tinjauan",
            "dasar": suggestion[1] if suggestion else "Tidak ada bukti yang cukup untuk menetapkan nominal alokasi.",
        })

    return {
        "items": items,
        "explicit_overallocations": explicit_overallocations,
        "unknown_count": len(unknown_links),
        "suggested_count": sum(item["status"] == "saran" for item in items),
    }


@router.get("/allocation-backfill/preview")
def preview_legacy_allocations(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    return _legacy_allocation_review(db)


@router.post("/allocation-backfill/apply")
def apply_legacy_allocation_suggestions(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_items = payload.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        raise HTTPException(status_code=422, detail="Pilih saran alokasi yang telah ditinjau.")
    try:
        selected = {
            (int(item["mutasi_kas_id"]), int(item["transaksi_belanja_id"])): Decimal(
                str(item["jumlah_dialokasikan"])
            ).quantize(Decimal("0.01"))
            for item in raw_items
        }
    except (KeyError, TypeError, ValueError, InvalidOperation):
        raise HTTPException(status_code=422, detail="Pilihan alokasi tidak valid.") from None
    if len(selected) != len(raw_items) or any(amount <= 0 for amount in selected.values()):
        raise HTTPException(status_code=422, detail="Setiap alokasi harus unik dan positif.")

    review = _legacy_allocation_review(db)
    suggested = {
        (item["mutasi_kas_id"], item["transaksi_belanja_id"]): Decimal(
            str(item["jumlah_dialokasikan"])
        ).quantize(Decimal("0.01"))
        for item in review["items"]
        if item["status"] == "saran"
    }
    if any(suggested.get(key) != amount for key, amount in selected.items()):
        raise HTTPException(
            status_code=409,
            detail="Saran berubah atau tidak memiliki bukti yang cukup. Muat ulang pratinjau.",
        )

    selected_mutation_ids = {mutation_id for mutation_id, _ in selected}
    selected_transaction_ids = {transaction_id for _, transaction_id in selected}
    unresolved_links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.jumlah_dialokasikan.is_(None),
        or_(
            models.MutasiKasTransaksi.mutasi_kas_id.in_(selected_mutation_ids),
            models.MutasiKasTransaksi.transaksi_belanja_id.in_(selected_transaction_ids),
        ),
    ).all()
    if any(
        (link.mutasi_kas_id, link.transaksi_belanja_id) not in selected
        for link in unresolved_links
    ):
        raise HTTPException(
            status_code=409,
            detail="Selesaikan semua tautan alokasi yang belum diketahui pada mutasi/BLJ terkait terlebih dahulu.",
        )

    locked_mutations = db.query(models.MutasiKas).filter(
        models.MutasiKas.id.in_(selected_mutation_ids)
    ).with_for_update().all()
    locked_transactions = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.id.in_(selected_transaction_ids)
    ).with_for_update().all()
    if (
        len(locked_mutations) != len(selected_mutation_ids)
        or len(locked_transactions) != len(selected_transaction_ids)
    ):
        raise HTTPException(status_code=409, detail="Mutasi atau BLJ berubah. Muat ulang pratinjau.")
    selected_links = db.query(models.MutasiKasTransaksi).filter(
        or_(
            *[
                (models.MutasiKasTransaksi.mutasi_kas_id == mutation_id)
                & (models.MutasiKasTransaksi.transaksi_belanja_id == transaction_id)
                for mutation_id, transaction_id in selected
            ]
        )
    ).with_for_update().all()
    if len(selected_links) != len(selected) or any(
        link.jumlah_dialokasikan is not None
        for link in selected_links
    ):
        raise HTTPException(status_code=409, detail="Tautan alokasi berubah. Muat ulang pratinjau.")
    mutation_amounts = {
        row.id: Decimal(str(row.jumlah))
        for row in locked_mutations
    }
    transaction_totals = {
        row.id: Decimal(str(row.total or 0))
        for row in locked_transactions
    }
    known_links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.jumlah_dialokasikan.is_not(None),
        or_(
            models.MutasiKasTransaksi.mutasi_kas_id.in_(selected_mutation_ids),
            models.MutasiKasTransaksi.transaksi_belanja_id.in_(selected_transaction_ids),
        ),
    ).all()
    for mutation_id in selected_mutation_ids:
        total = sum(
            (
                Decimal(str(link.jumlah_dialokasikan))
                for link in known_links
                if link.mutasi_kas_id == mutation_id
            ),
            Decimal(0),
        ) + sum(
            (amount for (candidate_id, _), amount in selected.items() if candidate_id == mutation_id),
            Decimal(0),
        )
        if total > mutation_amounts.get(mutation_id, Decimal(0)):
            raise HTTPException(status_code=409, detail=f"Alokasi mutasi #{mutation_id} melebihi nominal transfer.")
    for transaction_id in selected_transaction_ids:
        total = sum(
            (
                Decimal(str(link.jumlah_dialokasikan))
                for link in known_links
                if link.transaksi_belanja_id == transaction_id
            ),
            Decimal(0),
        ) + sum(
            (amount for (_, candidate_id), amount in selected.items() if candidate_id == transaction_id),
            Decimal(0),
        )
        if total > transaction_totals.get(transaction_id, Decimal(0)):
            raise HTTPException(
                status_code=409,
                detail=f"Total alokasi {transaction_id} melebihi total BLJ.",
            )

    link_by_identity = {
        (link.mutasi_kas_id, link.transaksi_belanja_id): link
        for link in selected_links
    }
    mutation_by_id = {mutation.id: mutation for mutation in locked_mutations}
    audit_entries = []
    try:
        for key, amount in selected.items():
            link = link_by_identity[key]
            mutation = mutation_by_id[link.mutasi_kas_id]
            link.jumlah_dialokasikan = amount
            audit_entries.append(_write_audit(
                db,
                mutation,
                "backfill_allocation",
                "manual",
                current_user.id,
                {
                    "transaksi_belanja_id": link.transaksi_belanja_id,
                    "before": None,
                    "after": str(amount),
                    "evidence": "reviewed_legacy_allocation_suggestion",
                },
            ))
        db.flush()
        audit_ids = [entry.id for entry in audit_entries]
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Alokasi berubah saat disimpan. Muat ulang pratinjau.") from error

    return {
        "updated": len(selected),
        "audit_ids": sorted(audit_ids),
        "message": "Alokasi tersimpan dan tercatat di riwayat audit.",
    }


@router.post("/allocation-backfill/{audit_id}/undo")
def undo_legacy_allocation_backfill(
    audit_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    audit = db.query(models.MutasiKasAuditLog).filter(
        models.MutasiKasAuditLog.id == audit_id,
        models.MutasiKasAuditLog.action == "backfill_allocation",
    ).first()
    if not audit or audit.mutasi_kas_id is None:
        raise HTTPException(status_code=404, detail="Riwayat alokasi yang dapat dibatalkan tidak ditemukan.")
    try:
        details = json.loads(audit.details or "{}")
        transaction_id = int(details["transaksi_belanja_id"])
        before = details["before"]
        after = Decimal(str(details["after"])).quantize(Decimal("0.01"))
    except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
        raise HTTPException(status_code=409, detail="Detail audit alokasi tidak valid.") from None
    if before is not None:
        raise HTTPException(status_code=409, detail="Riwayat bukan koreksi alokasi yang dapat dibatalkan.")

    transaction = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.id == transaction_id
    ).with_for_update().first()
    mutation = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == audit.mutasi_kas_id
    ).with_for_update().first()
    if not transaction or not mutation:
        raise HTTPException(status_code=409, detail="Mutasi atau BLJ sudah tidak tersedia.")
    link = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == audit.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id == transaction_id,
    ).with_for_update().first()
    if not link or link.jumlah_dialokasikan is None or Decimal(
        str(link.jumlah_dialokasikan)
    ).quantize(Decimal("0.01")) != after:
        raise HTTPException(
            status_code=409,
            detail="Alokasi sudah berubah; pembatalan aman tidak dapat dilakukan.",
        )
    link.jumlah_dialokasikan = None
    _write_audit(
        db,
        mutation,
        "undo_allocation_backfill",
        "manual",
        current_user.id,
        {
            "original_audit_id": audit.id,
            "transaksi_belanja_id": transaction_id,
            "before": str(after),
            "after": None,
        },
    )
    db.commit()
    return {"message": "Koreksi dibatalkan; nilai alokasi kembali tidak diketahui."}


@router.get("/audit")
def list_reconciliation_audit(
    mutasi_id: int | None = None,
    limit: int = 100,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    if limit < 1 or limit > 500:
        raise HTTPException(status_code=422, detail="Batas audit harus antara 1 dan 500.")
    query = db.query(models.MutasiKasAuditLog)
    if mutasi_id is not None:
        query = query.filter(models.MutasiKasAuditLog.mutasi_kas_id == mutasi_id)
    entries = query.options(
        joinedload(models.MutasiKasAuditLog.actor)
    ).order_by(
        models.MutasiKasAuditLog.created_at.desc(),
        models.MutasiKasAuditLog.id.desc(),
    ).limit(limit).all()
    return [_serialize_audit_log(entry) for entry in entries]


def _supplier_key(transaksi: models.TransaksiBelanja) -> str:
    supplier_name = (
        transaksi.supplier.nama
        if transaksi.supplier else transaksi.supplier_nama
    )
    return " ".join(_match_tokens(supplier_name or ""))


def _auto_match_pairs(
    unmatched: list,
    transactions: list,
    supplier_aliases: dict[str, list[models.MutasiKasSupplierAlias]] | None = None,
    balance_by_transaction: dict[int, dict] | None = None,
) -> list[tuple]:
    transactions_by_key = {}
    for transaksi in transactions:
        if getattr(transaksi, "status", None) == models.BelanjaStatus.lunas:
            continue
        balance = (balance_by_transaction or {}).get(transaksi.id)
        if balance is not None and (
            balance["sisa_belum_dibayar"] is None
            or Decimal(str(balance["sisa_belum_dibayar"]))
            != Decimal(str(transaksi.total or 0))
        ):
            continue
        supplier_key = _supplier_key(transaksi)
        if not supplier_key:
            continue
        key = (Decimal(str(transaksi.total or 0)), supplier_key)
        transactions_by_key.setdefault(key, []).append(transaksi)

    mutasis_by_key = {}
    for mutasi in unmatched:
        description_tokens = _match_tokens(mutasi.deskripsi)
        matching_keys = [
            key for key in transactions_by_key
            if key[0] == Decimal(str(mutasi.jumlah))
            and _reference_found(key[1].split(), description_tokens)
        ]
        if len(matching_keys) == 1:
            mutasis_by_key.setdefault(matching_keys[0], []).append(mutasi)

    pairs = []
    for key, matching_mutasis in mutasis_by_key.items():
        matching_transactions = transactions_by_key[key]
        if len(matching_mutasis) != len(matching_transactions):
            continue
        matching_mutasis.sort(key=lambda item: (item.tanggal, item.id))
        matching_transactions.sort(
            key=lambda item: (item.tanggal_belanja, item.id)
        )
        valid_pairs = [
            (mutasi, transaksi)
            for mutasi, transaksi in zip(matching_mutasis, matching_transactions)
            if _transaction_in_payment_window(mutasi, transaksi)
        ]
        if len(valid_pairs) == len(matching_mutasis):
            pairs.extend(valid_pairs)
    return pairs


def _auto_match_unambiguous(db: Session) -> int:
    matched_mutasi_ids = {
        mutasi_id
        for (mutasi_id,) in db.query(models.MutasiKasTransaksi.mutasi_kas_id).all()
    }
    matched_mutasi_ids.update(
        mutasi_id
        for (mutasi_id,) in db.query(models.MutasiKasPO.mutasi_kas_id).all()
    )
    unmatched_query = db.query(models.MutasiKas).filter(
        models.MutasiKas.jenis == "debit",
        models.MutasiKas.transaksi_belanja_id.is_(None),
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.non_pembelian_kategori.is_(None),
    )
    if matched_mutasi_ids:
        unmatched_query = unmatched_query.filter(
            ~models.MutasiKas.id.in_(matched_mutasi_ids)
        )
    unmatched = unmatched_query.order_by(
        models.MutasiKas.tanggal, models.MutasiKas.id
    ).all()
    if not unmatched:
        return 0

    used_ids = {
        transaction_id
        for (transaction_id,) in db.query(models.MutasiKas.transaksi_belanja_id)
        .filter(models.MutasiKas.transaksi_belanja_id.isnot(None))
        .all()
    }
    used_ids.update(
        transaction_id
        for (transaction_id,) in db.query(models.MutasiKasTransaksi.transaksi_belanja_id).all()
    )
    amounts = {Decimal(str(mutasi.jumlah)) for mutasi in unmatched}
    transaction_query = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.total.in_(amounts),
        or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
    ).options(joinedload(models.TransaksiBelanja.supplier))
    if used_ids:
        transaction_query = transaction_query.filter(
            ~models.TransaksiBelanja.id.in_(used_ids)
        )

    candidate_transactions = transaction_query.with_for_update().all()
    candidate_ids = {transaction.id for transaction in candidate_transactions}
    if candidate_ids:
        currently_linked_ids = {
            transaction_id
            for (transaction_id,) in db.query(
                models.MutasiKasTransaksi.transaksi_belanja_id
            ).filter(
                models.MutasiKasTransaksi.transaksi_belanja_id.in_(candidate_ids)
            ).with_for_update().all()
        }
        candidate_transactions = [
            transaction for transaction in candidate_transactions
            if transaction.id not in currently_linked_ids
        ]
    balance_by_transaction = _transaction_balance_map(db, candidate_transactions)
    pairs = _auto_match_pairs(
        unmatched,
        candidate_transactions,
        supplier_aliases=_supplier_aliases_by_name(db),
        balance_by_transaction=balance_by_transaction,
    )
    for mutasi, transaksi in pairs:
        db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaksi.id,
            jumlah_dialokasikan=Decimal(str(mutasi.jumlah)),
        ))
        _write_audit(
            db,
            mutasi,
            "match_blj",
            "automatic",
            None,
            {
                "transaksi_ids": [transaksi.id],
                "alokasi": {str(transaksi.id): str(mutasi.jumlah)},
            },
        )
    return len(pairs)


@router.post("/import")
async def import_mutasi(
    file: UploadFile = File(...),
    rekening_key: str = Form(...),
    preview_token: str = Form(...),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    extension, content = await _read_import_upload(file)
    rekening_key = _validate_rekening_key(rekening_key)
    _verify_import_preview_token(preview_token, content, rekening_key)
    parse_report = _parse_import_file(extension, content)
    mutasis = parse_report["mutasi"]

    if parse_report["peringatan_integritas"]:
        raise HTTPException(
            status_code=422,
            detail={
                "message": (
                    "Rekening koran ditolak karena pemeriksaan saldo atau total "
                    "debit/kredit tidak konsisten."
                ),
                "peringatan": parse_report["peringatan_integritas"],
            },
        )
    if parse_report.get("baris_gagal"):
        raise HTTPException(
            status_code=422,
            detail={
                "message": "Sebagian baris transaksi tidak terbaca. Periksa file sebelum mengimpor.",
                "baris_gagal": parse_report["baris_gagal_detail"],
            },
        )

    classified = _classify_import_rows(db, mutasis, rekening_key)
    created_mutations = []
    imported_totals = {"debit": Decimal(0), "kredit": Decimal(0)}
    for mutasi, fingerprint in classified["new_rows"]:
        saved_mutasi = models.MutasiKas(
            **mutasi,
            penerima_bank=_extract_recipient_alias(mutasi.get("deskripsi") or ""),
            bank_tujuan_key=_extract_bank_key(mutasi.get("deskripsi") or ""),
            fingerprint=fingerprint,
        )
        db.add(saved_mutasi)
        created_mutations.append(saved_mutasi)
        imported_totals[mutasi.get("jenis", "debit")] += Decimal(str(mutasi["jumlah"]))

    try:
        db.flush()
        for saved_mutasi in created_mutations:
            _write_audit(
                db,
                saved_mutasi,
                "import_mutasi",
                "import",
                current_user.id,
                {
                    "rekening_key": rekening_key,
                    "tanggal": saved_mutasi.tanggal.isoformat(),
                    "jenis": saved_mutasi.jenis,
                    "jumlah": str(saved_mutasi.jumlah),
                    "saldo": str(saved_mutasi.saldo) if saved_mutasi.saldo is not None else None,
                },
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Sebagian mutasi sudah diimpor oleh pengguna lain. Muat ulang halaman lalu coba lagi.",
        ) from error

    return {
        "total_mutasi": parse_report["baris_terbaca"],
        "baris_digabung": parse_report["baris_digabung"],
        "diimpor": len(created_mutations),
        "sudah_pernah_diimpor": classified["duplikat"],
        "duplikat": classified["duplikat"],
        "duplikat_dilewati": classified["duplikat"],
        "duplikat_lama_perlu_tinjauan": classified["duplikat_lama_perlu_tinjauan"],
        "identitas_tidak_lengkap": classified["identitas_tidak_lengkap"],
        "total_debit": float(parse_report["total_debit"]),
        "total_kredit": float(parse_report["total_kredit"]),
        "debit_baru": float(imported_totals["debit"]),
        "kredit_baru": float(imported_totals["kredit"]),
        "peringatan_integritas": parse_report["peringatan_integritas"],
        "cocok_otomatis": 0,
    }


@router.post("/import/preview")
async def preview_import_mutasi(
    file: UploadFile = File(...),
    rekening_key: str = Form(...),
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    extension, content = await _read_import_upload(file)
    rekening_key = _validate_rekening_key(rekening_key)
    try:
        parse_report = _parse_import_file(extension, content)
    except HTTPException as error:
        if error.status_code != 400:
            raise
        return {
            "dapat_diimpor": False,
            "baru": 0,
            "duplikat": 0,
            "duplikat_lama_perlu_tinjauan": 0,
            "identitas_tidak_lengkap": 0,
            "gagal_dibaca": 1,
            "kesalahan": [error.detail],
            "baris": [],
            "token": None,
        }

    classified = _classify_import_rows(db, parse_report["mutasi"], rekening_key)
    warnings = parse_report["peringatan_integritas"]
    return {
        "dapat_diimpor": not warnings and not parse_report.get("baris_gagal"),
        "baru": classified["baru"],
        "duplikat": classified["duplikat"],
        "duplikat_lama_perlu_tinjauan": classified["duplikat_lama_perlu_tinjauan"],
        "identitas_tidak_lengkap": classified["identitas_tidak_lengkap"],
        "gagal_dibaca": parse_report.get("baris_gagal", 0),
        "kesalahan": parse_report.get("baris_gagal_detail", []),
        "baris": classified["baris"],
        "baris_digabung": parse_report["baris_digabung"],
        "total_debit": float(parse_report["total_debit"]),
        "total_kredit": float(parse_report["total_kredit"]),
        "peringatan_integritas": warnings,
        "token": (
            _import_preview_token(content, rekening_key)
            if not warnings and not parse_report.get("baris_gagal") else None
        ),
    }


def _find_certain_matches(
    db: Session,
    tanggal_mulai: date,
    tanggal_selesai: date,
    toleransi_rupiah: Decimal,
    *,
    lock: bool = False,
) -> list[dict]:
    mutation_query = db.query(models.MutasiKas).filter(
        models.MutasiKas.tanggal >= tanggal_mulai,
        models.MutasiKas.tanggal <= tanggal_selesai,
        models.MutasiKas.jenis == "debit",
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.non_pembelian_kategori.is_(None),
        models.MutasiKas.transaksi_belanja_id.is_(None),
        ~models.MutasiKas.id.in_(
            db.query(models.MutasiKasTransaksi.mutasi_kas_id)
        ),
        ~models.MutasiKas.id.in_(
            db.query(models.MutasiKasPO.mutasi_kas_id)
        ),
        ~models.MutasiKas.id.in_(
            db.query(models.MutasiKasInvoiceItem.mutasi_kas_id)
        ),
    ).order_by(models.MutasiKas.tanggal, models.MutasiKas.id)
    if lock:
        mutation_query = mutation_query.with_for_update()
    mutations = mutation_query.all()
    if not mutations:
        return []

    transaction_query = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.tanggal_belanja >= tanggal_mulai - timedelta(days=9),
        models.TransaksiBelanja.tanggal_belanja <= tanggal_selesai,
        models.TransaksiBelanja.status != models.BelanjaStatus.lunas,
        or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
        ~models.TransaksiBelanja.id.in_(
            db.query(models.MutasiKasTransaksi.transaksi_belanja_id)
        ),
        ~models.TransaksiBelanja.id.in_(
            db.query(models.MutasiKas.transaksi_belanja_id).filter(
                models.MutasiKas.transaksi_belanja_id.isnot(None)
            )
        ),
    ).options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details)
        .joinedload(models.TransaksiBelanjDetail.item),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po)
        .joinedload(models.PurchaseOrder.dapur),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po_detail)
        .joinedload(models.PODetail.item),
    )
    if lock:
        transaction_query = transaction_query.with_for_update()
    transactions = transaction_query.all()
    balances = _transaction_balance_map(db, transactions)
    aliases = _supplier_aliases_by_name(db)

    possible = []
    for mutasi in mutations:
        candidates = _rank_candidates(
            mutasi,
            transactions,
            limit=None,
            supplier_aliases=aliases,
            balance_by_transaction=balances,
        )
        recipient_candidates = [
            item for item in candidates
            if item.get("penerima_cocok")
        ]
        if len(recipient_candidates) != 1:
            continue
        candidate = recipient_candidates[0]
        if not (
            candidate.get("alias_terkonfirmasi")
            or candidate.get("kemiripan_penerima") == 100
        ):
            continue
        difference = abs(
            Decimal(str(candidate["sisa_belum_dibayar"]))
            - Decimal(str(mutasi.jumlah))
        )
        if difference > toleransi_rupiah or candidate.get("alokasi_perlu_diperiksa"):
            continue
        allocated = min(
            Decimal(str(candidate["sisa_belum_dibayar"])),
            Decimal(str(mutasi.jumlah)),
        ).quantize(Decimal("0.01"))
        possible.append({
            "mutasi_id": mutasi.id,
            "tanggal": mutasi.tanggal.isoformat(),
            "penerima": _extract_recipient_alias(mutasi.deskripsi or ""),
            "deskripsi": mutasi.deskripsi,
            "nominal_mutasi": float(mutasi.jumlah),
            "transaksi_id": candidate["id"],
            "nomor_transaksi": candidate["nomor_transaksi"],
            "supplier_nama": candidate.get("supplier_nama"),
            "tanggal_belanja": candidate["tanggal_belanja"],
            "nominal_alokasi": float(allocated),
            "selisih": float(Decimal(str(mutasi.jumlah)) - allocated),
            "alasan": (
                "Penerima bank cocok dengan alias terkonfirmasi/nama supplier; "
                "nominal sesuai toleransi; tanggal transaksi berada dalam 9 hari sebelum pembayaran."
            ),
        })

    use_counts = {}
    for item in possible:
        use_counts[item["transaksi_id"]] = use_counts.get(item["transaksi_id"], 0) + 1
    return [
        item for item in possible
        if use_counts[item["transaksi_id"]] == 1
    ]


@router.get("/certain-matches/preview")
def preview_certain_matches(
    tanggal_mulai: date,
    tanggal_selesai: date,
    toleransi_rupiah: int = 0,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    if tanggal_mulai > tanggal_selesai:
        raise HTTPException(status_code=422, detail="Rentang tanggal tidak valid.")
    if toleransi_rupiah < 0 or toleransi_rupiah > 100_000:
        raise HTTPException(status_code=422, detail="Toleransi harus antara Rp0 dan Rp100.000.")
    matches = _find_certain_matches(
        db,
        tanggal_mulai,
        tanggal_selesai,
        Decimal(toleransi_rupiah),
    )
    return {
        "jumlah": len(matches),
        "toleransi_rupiah": toleransi_rupiah,
        "items": matches,
    }


@router.post("/certain-matches/confirm")
def confirm_certain_matches(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    try:
        tanggal_mulai = date.fromisoformat(str(payload["tanggal_mulai"]))
        tanggal_selesai = date.fromisoformat(str(payload["tanggal_selesai"]))
        toleransi = int(payload.get("toleransi_rupiah", 0))
        mutation_ids = list(dict.fromkeys(int(value) for value in payload["mutasi_ids"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pratinjau atau pilihan konfirmasi tidak valid.") from None
    if (
        tanggal_mulai > tanggal_selesai
        or not mutation_ids
        or toleransi < 0
        or toleransi > 100_000
    ):
        raise HTTPException(status_code=422, detail="Isi mutasi, tanggal, dan toleransi yang valid.")

    current_suggestions = _find_certain_matches(
        db,
        tanggal_mulai,
        tanggal_selesai,
        Decimal(toleransi),
        lock=True,
    )
    suggestions_by_mutation = {item["mutasi_id"]: item for item in current_suggestions}
    if any(mutasi_id not in suggestions_by_mutation for mutasi_id in mutation_ids):
        raise HTTPException(
            status_code=409,
            detail="Saran berubah atau tidak lagi pasti. Muat ulang pratinjau.",
        )

    selected = [suggestions_by_mutation[mutasi_id] for mutasi_id in mutation_ids]
    transaction_ids = {item["transaksi_id"] for item in selected}
    if len(transaction_ids) != len(selected):
        raise HTTPException(status_code=409, detail="Satu BLJ tidak dapat dipakai untuk beberapa saran Pasti.")
    transaction_rows = {
        row.id: row
        for row in db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.id.in_(transaction_ids)
        ).with_for_update().all()
    }
    mutation_rows = {
        row.id: row
        for row in db.query(models.MutasiKas).filter(
            models.MutasiKas.id.in_(mutation_ids)
        ).with_for_update().all()
    }
    if len(transaction_rows) != len(transaction_ids) or len(mutation_rows) != len(mutation_ids):
        raise HTTPException(status_code=409, detail="Mutasi atau BLJ berubah. Muat ulang pratinjau.")

    balances = _transaction_balance_map(db, list(transaction_rows.values()))
    audit_entries = []
    try:
        for suggestion in selected:
            mutasi = mutation_rows[suggestion["mutasi_id"]]
            transaction = transaction_rows[suggestion["transaksi_id"]]
            balance = balances[transaction.id]
            remaining = balance["sisa_belum_dibayar"]
            if remaining is None or Decimal(str(remaining)) < Decimal(str(suggestion["nominal_alokasi"])):
                raise HTTPException(
                    status_code=409,
                    detail=f"Sisa {transaction.nomor_transaksi} berubah; muat ulang pratinjau.",
                )
            allocated = Decimal(str(suggestion["nominal_alokasi"])).quantize(Decimal("0.01"))
            difference = Decimal(str(mutasi.jumlah)) - allocated
            db.add(models.MutasiKasTransaksi(
                mutasi_kas_id=mutasi.id,
                transaksi_belanja_id=transaction.id,
                jumlah_dialokasikan=allocated,
                catatan_selisih=(
                    f"Selisih Rp {abs(difference):.2f}; dalam toleransi pembulatan yang dikonfirmasi."
                    if difference else None
                ),
            ))
            audit_entries.append(_write_audit(
                db,
                mutasi,
                "confirm_certain",
                "manual",
                current_user.id,
                {
                    "transaksi_belanja_id": transaction.id,
                    "nomor_transaksi": transaction.nomor_transaksi,
                    "jumlah_dialokasikan": str(allocated),
                    "selisih": str(difference),
                    "toleransi_rupiah": toleransi,
                    "before": None,
                },
            ))
        db.flush()
        audit_ids = [entry.id for entry in audit_entries]
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Saran sudah dipakai atau berubah. Muat ulang pratinjau.") from error
    return {
        "confirmed": len(selected),
        "audit_ids": audit_ids,
        "message": f"{len(selected)} saran Pasti dikonfirmasi dan dicatat di audit.",
    }


@router.post("/certain-matches/undo")
def undo_certain_matches(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    try:
        audit_ids = list(dict.fromkeys(int(value) for value in payload["audit_ids"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilih riwayat konfirmasi yang valid.") from None
    if not audit_ids:
        raise HTTPException(status_code=422, detail="Pilih riwayat konfirmasi yang akan dibatalkan.")

    entries = db.query(models.MutasiKasAuditLog).filter(
        models.MutasiKasAuditLog.id.in_(audit_ids),
        models.MutasiKasAuditLog.action == "confirm_certain",
    ).with_for_update().all()
    if len(entries) != len(audit_ids):
        raise HTTPException(status_code=404, detail="Sebagian riwayat konfirmasi tidak ditemukan.")
    links_to_remove = []
    for entry in entries:
        try:
            details = json.loads(entry.details or "{}")
            transaction_id = int(details["transaksi_belanja_id"])
            expected_amount = Decimal(str(details["jumlah_dialokasikan"])).quantize(
                Decimal("0.01")
            )
        except (KeyError, TypeError, ValueError, InvalidOperation, json.JSONDecodeError):
            raise HTTPException(status_code=409, detail="Rincian audit tidak valid.") from None
        mutation = db.query(models.MutasiKas).filter(
            models.MutasiKas.id == entry.mutasi_kas_id
        ).with_for_update().first()
        link = db.query(models.MutasiKasTransaksi).filter(
            models.MutasiKasTransaksi.mutasi_kas_id == entry.mutasi_kas_id,
            models.MutasiKasTransaksi.transaksi_belanja_id == transaction_id,
        ).with_for_update().first()
        if not mutation or not link or Decimal(
            str(link.jumlah_dialokasikan or 0)
        ).quantize(Decimal("0.01")) != expected_amount:
            raise HTTPException(
                status_code=409,
                detail="Sebagian pencocokan telah berubah; pembatalan aman tidak dapat dilakukan.",
            )
        links_to_remove.append((entry, mutation, link, transaction_id, expected_amount))

    try:
        for entry, mutation, link, transaction_id, expected_amount in links_to_remove:
            db.delete(link)
            _write_audit(
                db,
                mutation,
                "undo_confirm_certain",
                "manual",
                current_user.id,
                {
                    "original_audit_id": entry.id,
                    "transaksi_belanja_id": transaction_id,
                    "before": str(expected_amount),
                    "after": None,
                },
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Pencocokan berubah. Muat ulang daftar.") from error
    return {"undone": len(links_to_remove), "message": "Pencocokan Pasti yang dipilih berhasil dibatalkan."}


@router.post("/auto-match")
def cocokkan_otomatis(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    cocok = _auto_match_unambiguous(db)
    db.commit()
    return {"cocok_otomatis": cocok}


@router.get("/arus-kas")
def ringkasan_arus_kas(
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    query = db.query(models.MutasiKas)
    query = query.filter(models.MutasiKas.duplicate_of_id.is_(None))
    if tanggal_mulai:
        query = query.filter(models.MutasiKas.tanggal >= tanggal_mulai)
    if tanggal_selesai:
        query = query.filter(models.MutasiKas.tanggal <= tanggal_selesai)

    daily = {}
    mutasis = query.order_by(models.MutasiKas.tanggal, models.MutasiKas.id).all()
    mutasi_ids = [mutasi.id for mutasi in mutasis]
    matched_mutasi_ids = set()
    if mutasi_ids:
        matched_mutasi_ids.update(
            mutasi_id
            for (mutasi_id,) in db.query(models.MutasiKasTransaksi.mutasi_kas_id)
            .filter(models.MutasiKasTransaksi.mutasi_kas_id.in_(mutasi_ids))
            .all()
        )
        matched_mutasi_ids.update(
            mutasi_id
            for (mutasi_id,) in db.query(models.MutasiKasPO.mutasi_kas_id)
            .filter(models.MutasiKasPO.mutasi_kas_id.in_(mutasi_ids))
            .all()
        )
    for mutasi in mutasis:
        row = daily.setdefault(mutasi.tanggal, {
            "tanggal": mutasi.tanggal.isoformat(),
            "debit": Decimal(0),
            "kredit": Decimal(0),
            "jumlah_debit": 0,
            "jumlah_kredit": 0,
            "debit_belum_cocok": Decimal(0),
            "jumlah_belum_cocok": 0,
            "debit_non_pembelian": Decimal(0),
            "jumlah_non_pembelian": 0,
            "saldo_akhir": None,
        })
        if mutasi.jenis == "kredit":
            row["kredit"] += Decimal(str(mutasi.jumlah))
            row["jumlah_kredit"] += 1
        else:
            row["debit"] += Decimal(str(mutasi.jumlah))
            row["jumlah_debit"] += 1
            if mutasi.non_pembelian_kategori:
                row["debit_non_pembelian"] += Decimal(str(mutasi.jumlah))
                row["jumlah_non_pembelian"] += 1
            elif (
                mutasi.transaksi_belanja_id is None
                and mutasi.id not in matched_mutasi_ids
            ):
                row["debit_belum_cocok"] += Decimal(str(mutasi.jumlah))
                row["jumlah_belum_cocok"] += 1
        if mutasi.saldo is not None:
            row["saldo_akhir"] = Decimal(str(mutasi.saldo))

    results = []
    for row in daily.values():
        arus_bersih = row["kredit"] - row["debit"]
        saldo_awal = (
            row["saldo_akhir"] - arus_bersih
            if row["saldo_akhir"] is not None else None
        )
        results.append({
            **row,
            "debit": float(row["debit"]),
            "kredit": float(row["kredit"]),
            "arus_bersih": float(arus_bersih),
            "debit_belum_cocok": float(row["debit_belum_cocok"]),
            "debit_non_pembelian": float(row["debit_non_pembelian"]),
            "saldo_awal": float(saldo_awal) if saldo_awal is not None else None,
            "saldo_akhir": float(row["saldo_akhir"]) if row["saldo_akhir"] is not None else None,
        })
    return results


@router.get("/")
def list_mutasi(
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    if status not in (
        None, "cocok", "belum_cocok", "tidak_cocok", "arus_masuk",
        "non_pembelian", "perlu_tindak_lanjut",
    ):
        raise HTTPException(status_code=400, detail="Filter status tidak valid.")

    query = db.query(models.MutasiKas)
    query = query.filter(models.MutasiKas.duplicate_of_id.is_(None))
    if tanggal_mulai:
        query = query.filter(models.MutasiKas.tanggal >= tanggal_mulai)
    if tanggal_selesai:
        query = query.filter(models.MutasiKas.tanggal <= tanggal_selesai)
    has_transaction_link = db.query(
        models.MutasiKasTransaksi.mutasi_kas_id
    ).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == models.MutasiKas.id
    ).exists()
    has_po_link = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == models.MutasiKas.id
    ).exists()
    has_invoice_item_link = db.query(
        models.MutasiKasInvoiceItem.mutasi_kas_id
    ).filter(
        models.MutasiKasInvoiceItem.mutasi_kas_id == models.MutasiKas.id
    ).exists()
    is_matched = or_(
        models.MutasiKas.transaksi_belanja_id.isnot(None),
        has_transaction_link,
        has_po_link,
        has_invoice_item_link,
    )
    if status == "cocok":
        query = query.filter(is_matched)
    elif status == "arus_masuk":
        query = query.filter(models.MutasiKas.jenis == "kredit")
    elif status == "non_pembelian":
        query = query.filter(models.MutasiKas.non_pembelian_kategori.isnot(None))
    elif status in ("belum_cocok", "tidak_cocok"):
        query = query.filter(models.MutasiKas.jenis == "debit")
        query = query.filter(~is_matched)
        query = query.filter(models.MutasiKas.non_pembelian_kategori.is_(None))
    mutasis = query.order_by(models.MutasiKas.tanggal.desc(), models.MutasiKas.id.desc()).all()

    if not mutasis:
        return []

    mutasi_ids = [mutasi.id for mutasi in mutasis]
    linked_invoice_items = {}
    invoice_item_rows = db.query(
        models.MutasiKasInvoiceItem.mutasi_kas_id,
        models.MutasiKasInvoiceItem.nilai_beli,
        models.InvoiceDetail,
        models.Invoice,
        models.Supplier.nama,
    ).join(
        models.InvoiceDetail,
        models.InvoiceDetail.id == models.MutasiKasInvoiceItem.invoice_detail_id,
    ).join(
        models.Invoice,
        models.Invoice.id == models.InvoiceDetail.invoice_id,
    ).outerjoin(
        models.PODetail,
        models.PODetail.id == models.InvoiceDetail.po_detail_id,
    ).outerjoin(
        models.Supplier,
        models.Supplier.id == func.coalesce(
            models.InvoiceDetail.supplier_id,
            models.PODetail.supplier_id,
        ),
    ).filter(
        models.MutasiKasInvoiceItem.mutasi_kas_id.in_(mutasi_ids)
    ).all()
    for mutasi_id, buy_value, detail, invoice, supplier_name in invoice_item_rows:
        quantity = (
            detail.qty_realisasi
            if detail.qty_realisasi is not None
            else detail.qty
        )
        linked_invoice_items.setdefault(mutasi_id, []).append({
            "invoice_detail_id": detail.id,
            "invoice": invoice.nomor_invoice,
            "nama_item": detail.nama_item,
            "qty_realisasi": str(quantity or 0),
            "harga_beli": float(detail.harga_beli or 0),
            "nilai_beli": float(buy_value),
            "supplier_sumber": supplier_name or "—",
            "blj_status": "Belum ada",
        })

    linked_transactions = {}
    linked_allocations = {}
    transaction_ids = set()
    for mutasi_id, transaksi_id, amount, note in db.query(
        models.MutasiKasTransaksi.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id,
        models.MutasiKasTransaksi.jumlah_dialokasikan,
        models.MutasiKasTransaksi.catatan_selisih,
    ).filter(
        models.MutasiKasTransaksi.mutasi_kas_id.in_(mutasi_ids)
    ).all():
        linked_transactions.setdefault(mutasi_id, []).append(transaksi_id)
        transaction_ids.add(transaksi_id)
        linked_allocations[(mutasi_id, transaksi_id)] = (amount, note)
    for mutasi in mutasis:
        if mutasi.transaksi_belanja_id is not None:
            transaction_ids.add(mutasi.transaksi_belanja_id)
            if not linked_transactions.get(mutasi.id):
                linked_transactions[mutasi.id] = [mutasi.transaksi_belanja_id]
                linked_allocations[(mutasi.id, mutasi.transaksi_belanja_id)] = (
                    mutasi.jumlah,
                    None,
                )

    linked_po_rows = db.query(
        models.MutasiKasPO.mutasi_kas_id,
        models.MutasiKasPO.po_id,
        models.MutasiKasPO.supplier_id,
    ).filter(
        models.MutasiKasPO.mutasi_kas_id.in_(mutasi_ids)
    ).all()
    linked_po_ids = {po_id for _, po_id, _ in linked_po_rows}

    candidate_mutasis = [
        mutasi for mutasi in mutasis
        if (
            mutasi.jenis == "debit"
            and not mutasi.non_pembelian_kategori
            and not linked_transactions.get(mutasi.id)
            and not linked_invoice_items.get(mutasi.id)
        )
    ]
    candidate_transaction_ids = set()
    if candidate_mutasis:
        candidate_start = min(
            mutasi.tanggal - timedelta(days=9) for mutasi in candidate_mutasis
        )
        candidate_end = max(mutasi.tanggal for mutasi in candidate_mutasis)
        candidate_transaction_ids = {
            transaction_id
            for (transaction_id,) in db.query(models.TransaksiBelanja.id).filter(
                models.TransaksiBelanja.tanggal_belanja >= candidate_start,
                models.TransaksiBelanja.tanggal_belanja <= candidate_end,
                or_(
                    models.TransaksiBelanja.auto_po_id.is_(None),
                    models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
                ),
            ).all()
        }
    transaction_ids.update(candidate_transaction_ids)

    all_transactions = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.id.in_(transaction_ids)
    ).options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details)
        .joinedload(models.TransaksiBelanjDetail.item),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po)
        .joinedload(models.PurchaseOrder.dapur),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po_detail)
        .joinedload(models.PODetail.item),
    ).all()
    transaction_map = {transaction.id: transaction for transaction in all_transactions}
    transactions_by_date = {}
    for transaction in all_transactions:
        transactions_by_date.setdefault(transaction.tanggal_belanja, []).append(transaction)
    balance_by_transaction = _transaction_balance_map(db, all_transactions)
    linked_transactions = {
        mutasi_id: [
            transaction_map[transaction_id]
            for transaction_id in linked_ids
            if transaction_id in transaction_map
        ]
        for mutasi_id, linked_ids in linked_transactions.items()
    }

    if tanggal_mulai and tanggal_selesai:
        po_start, po_end = tanggal_mulai, tanggal_selesai
    elif mutasis:
        week_ranges = [_week_range(mutasi.tanggal) for mutasi in mutasis]
        po_start = min(start for start, _ in week_ranges)
        po_end = max(end for _, end in week_ranges)
    else:
        po_start = po_end = None

    purchase_orders = []
    if po_start and po_end:
        purchase_orders = db.query(models.PurchaseOrder).filter(
            models.PurchaseOrder.tanggal_po >= po_start,
            models.PurchaseOrder.tanggal_po <= po_end,
            models.PurchaseOrder.status.in_((
                models.POStatus.approved,
                models.POStatus.delivered,
                models.POStatus.invoiced,
            )),
        ).options(
            joinedload(models.PurchaseOrder.dapur),
            selectinload(models.PurchaseOrder.details)
            .joinedload(models.PODetail.supplier),
            selectinload(models.PurchaseOrder.details)
            .joinedload(models.PODetail.item),
        ).all()
    po_map = {po.id: po for po in purchase_orders}
    missing_linked_po_ids = linked_po_ids - po_map.keys()
    if missing_linked_po_ids:
        linked_purchase_orders = db.query(models.PurchaseOrder).filter(
            models.PurchaseOrder.id.in_(missing_linked_po_ids)
        ).options(
            joinedload(models.PurchaseOrder.dapur),
            selectinload(models.PurchaseOrder.details)
            .joinedload(models.PODetail.supplier),
            selectinload(models.PurchaseOrder.details)
            .joinedload(models.PODetail.item),
        ).all()
        po_map.update({po.id: po for po in linked_purchase_orders})
    linked_pos = {}
    supplier_data_by_po = {}

    def get_supplier_data(po):
        if po.id not in supplier_data_by_po:
            supplier_by_detail, canonical_by_key, _ = _po_supplier_group_data(db, po)
            supplier_data_by_po[po.id] = (supplier_by_detail, canonical_by_key)
        return supplier_data_by_po[po.id]

    for mutasi_id, po_id, supplier_id in linked_po_rows:
        po = po_map.get(po_id)
        if po is not None:
            linked_pos.setdefault(mutasi_id, []).append(
                _serialize_po_supplier(
                    po, supplier_id, db, supplier_data=get_supplier_data(po)
                )
            )

    supplier_aliases = _supplier_aliases_by_name(db)
    classification_rules = db.query(
        models.MutasiKasClassificationRule
    ).filter(
        models.MutasiKasClassificationRule.is_active.is_(True)
    ).all()
    result = []
    for mutasi in mutasis:
        candidates = []
        if (
            mutasi.jenis == "debit"
            and not mutasi.non_pembelian_kategori
            and not linked_transactions.get(mutasi.id)
        ):
            window_transactions = []
            period_start = mutasi.tanggal - timedelta(days=9)
            for transaction_date in sorted(
                date
                for date in transactions_by_date
                if period_start <= date <= mutasi.tanggal
            ):
                window_transactions.extend(transactions_by_date[transaction_date])
            candidates = _rank_candidates(
                mutasi,
                window_transactions,
                supplier_aliases=supplier_aliases,
                balance_by_transaction=balance_by_transaction,
            )
        po_candidates = []
        if (
            mutasi.jenis == "debit"
            and not mutasi.non_pembelian_kategori
            and not linked_transactions.get(mutasi.id)
            and not linked_invoice_items.get(mutasi.id)
            and not linked_pos.get(mutasi.id)
            and not _has_relevant_transaction_candidate(candidates)
        ):
            start, end = _week_range(mutasi.tanggal)
            po_candidates = _rank_po_candidates(
                mutasi,
                [po for po in purchase_orders if start <= po.tanggal_po <= end],
                db,
                supplier_data_by_po=supplier_data_by_po,
                supplier_aliases=supplier_aliases,
            )
        relevant_transaction = _has_relevant_transaction_candidate(candidates)
        if status == "belum_cocok" and not (relevant_transaction or po_candidates):
            continue
        if status == "tidak_cocok" and (relevant_transaction or po_candidates):
            continue
        serialized = _serialize_mutasi(
            mutasi,
            transaction_map,
            candidates,
            linked_transactions.get(mutasi.id, []),
            linked_pos.get(mutasi.id, []),
            po_candidates,
            linked_allocations,
            balance_by_transaction,
            classification_rules,
            linked_invoice_items.get(mutasi.id, []),
        )
        serialized["supplier_saran_memori"] = _supplier_memory_suggestions(
            mutasi.deskripsi or "", supplier_aliases
        )
        if status == "perlu_tindak_lanjut" and serialized["status_final"] != "perlu_tindak_lanjut":
            continue
        result.append(serialized)
    return result


def _classify_unmatched_mutation(
    db: Session,
    mutasi: models.MutasiKas,
    category: str,
    note: str,
    current_user: models.User,
    source: str = "manual",
) -> None:
    if not isinstance(category, str) or category not in CLASSIFICATION_CATEGORIES:
        raise HTTPException(status_code=422, detail="Kategori klasifikasi tidak valid.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak diklasifikasikan sebagai belanja.")
    if not note:
        raise HTTPException(status_code=422, detail="Catatan klasifikasi wajib diisi.")
    has_transaction_link = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi.id
    ).first()
    has_po_link = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi.id
    ).first()
    if mutasi.transaksi_belanja_id is not None or has_transaction_link or has_po_link:
        raise HTTPException(
            status_code=409,
            detail="Mutasi sudah dicocokkan. Batalkan pencocokan sebelum mengklasifikasikannya.",
        )
    previous_category = mutasi.non_pembelian_kategori
    mutasi.non_pembelian_kategori = category
    mutasi.non_pembelian_catatan = note
    mutasi.non_pembelian_oleh = current_user.id
    mutasi.non_pembelian_pada = datetime.now(timezone.utc).replace(tzinfo=None)
    _write_audit(
        db,
        mutasi,
        "classify_non_purchase",
        source,
        current_user.id,
        {
            "kategori": category,
            "catatan": note,
            "kategori_sebelumnya": previous_category,
        },
    )


@router.post("/{mutasi_id}/classify")
def classify_non_purchase(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    category = payload.get("kategori")
    note = str(payload.get("catatan") or "").strip()
    _classify_unmatched_mutation(db, mutasi, category, note, current_user)
    db.commit()
    return {"message": "Mutasi diklasifikasikan sebagai non-pembelian."}


@router.post("/classify-bulk")
def classify_non_purchase_bulk(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_ids = payload.get("mutasi_ids")
    if not isinstance(raw_ids, list) or not raw_ids or len(raw_ids) > 100:
        raise HTTPException(status_code=422, detail="Pilih 1 sampai 100 mutasi untuk klasifikasi.")
    try:
        mutasi_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Daftar mutasi tidak valid.") from None
    category = payload.get("kategori")
    note = str(payload.get("catatan") or "").strip()
    if not isinstance(category, str) or category not in CLASSIFICATION_CATEGORIES:
        raise HTTPException(status_code=422, detail="Kategori klasifikasi tidak valid.")
    if not note:
        raise HTTPException(status_code=422, detail="Catatan klasifikasi wajib diisi.")
    mutations = db.query(models.MutasiKas).filter(
        models.MutasiKas.id.in_(mutasi_ids),
        models.MutasiKas.duplicate_of_id.is_(None),
    ).all()
    if len(mutations) != len(mutasi_ids):
        raise HTTPException(status_code=404, detail="Satu atau beberapa mutasi tidak ditemukan.")
    try:
        for mutasi in mutations:
            _classify_unmatched_mutation(
                db, mutasi, category, note, current_user, source="bulk"
            )
    except HTTPException:
        db.rollback()
        raise
    db.commit()
    return {"jumlah_diklasifikasikan": len(mutations)}


@router.delete("/{mutasi_id}/classify")
def clear_non_purchase_classification(
    mutasi_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if not mutasi.non_pembelian_kategori:
        raise HTTPException(status_code=409, detail="Mutasi belum memiliki klasifikasi non-pembelian.")
    _write_audit(
        db,
        mutasi,
        "clear_non_purchase",
        "manual",
        current_user.id,
        {
            "kategori": mutasi.non_pembelian_kategori,
            "catatan": mutasi.non_pembelian_catatan,
        },
    )
    mutasi.non_pembelian_kategori = None
    mutasi.non_pembelian_catatan = None
    mutasi.non_pembelian_oleh = None
    mutasi.non_pembelian_pada = None
    db.commit()
    return {"message": "Klasifikasi non-pembelian dihapus."}


@router.get("/unmatched-transactions")
def list_unmatched_transactions(
    tanggal_mulai: date,
    tanggal_selesai: date,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    if tanggal_selesai < tanggal_mulai:
        raise HTTPException(status_code=422, detail="Rentang tanggal tidak valid.")
    period_start = tanggal_mulai
    period_end = tanggal_selesai
    transactions = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.tanggal_belanja >= period_start,
        models.TransaksiBelanja.tanggal_belanja <= period_end,
        or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
    ).options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details)
        .joinedload(models.TransaksiBelanjDetail.item),
    ).all()
    balances = _transaction_balance_map(db, transactions)
    results = []
    for transaction in transactions:
        balance = balances[transaction.id]
        remaining = balance["sisa_belum_dibayar"]
        if remaining is None or remaining <= 0:
            continue
        results.append({
            "id": transaction.id,
            "nomor_transaksi": transaction.nomor_transaksi,
            "tanggal_belanja": transaction.tanggal_belanja.isoformat(),
            "supplier_nama": (
                transaction.supplier.nama
                if transaction.supplier else transaction.supplier_nama
            ),
            "total": float(transaction.total or 0),
            "jumlah_terbayar": balance["jumlah_terbayar"],
            "sisa_belum_dibayar": remaining,
            "alokasi_perlu_diperiksa": balance["alokasi_perlu_diperiksa"],
            "items": [
                {
                    "nama_item": detail.nama_item,
                    "qty": float(detail.qty_beli or 0),
                    "satuan": detail.satuan,
                    "subtotal": float(detail.subtotal or 0),
                }
                for detail in transaction.details
            ],
        })
    return sorted(
        results,
        key=lambda item: (-item["sisa_belum_dibayar"], item["tanggal_belanja"], item["id"]),
    )


@router.get("/transfers-without-note")
def list_transfers_without_note(
    bulan: str | None = None,
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    """List supplier debits without an actual note within the selected period."""
    if tanggal_mulai is not None or tanggal_selesai is not None:
        if not tanggal_mulai or not tanggal_selesai or tanggal_mulai > tanggal_selesai:
            raise HTTPException(status_code=422, detail="Rentang tanggal transfer tidak valid.")
        start_date, end_date = tanggal_mulai, tanggal_selesai
        period_label = f"{start_date.isoformat()}..{end_date.isoformat()}"
    elif bulan:
        try:
            start_date, end_date = month_bounds(bulan)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        period_label = bulan
    else:
        raise HTTPException(status_code=422, detail="Pilih periode tanggal atau bulan.")

    mutasis = pending_transfers_without_actual_note(db, start_date, end_date)
    if not mutasis:
        return {
            "periode": period_label,
            "jumlah": 0,
            "total": 0,
            "items": [],
        }

    mutasi_ids = [mutasi.id for mutasi in mutasis]
    legacy_transaction_ids = {
        mutasi.transaksi_belanja_id
        for mutasi in mutasis
        if mutasi.transaksi_belanja_id is not None
    }
    link_rows = db.query(
        models.MutasiKasTransaksi.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id,
    ).filter(
        models.MutasiKasTransaksi.mutasi_kas_id.in_(mutasi_ids)
    ).all()
    transaction_ids = legacy_transaction_ids | {
        transaction_id for _, transaction_id in link_rows
    }
    transactions_by_id = {
        transaction.id: transaction
        for transaction in db.query(models.TransaksiBelanja)
        .options(joinedload(models.TransaksiBelanja.auto_po))
        .filter(models.TransaksiBelanja.id.in_(transaction_ids))
        .all()
    } if transaction_ids else {}
    transaction_ids_by_mutasi = {}
    for mutasi in mutasis:
        transaction_ids_by_mutasi[mutasi.id] = set()
        if mutasi.transaksi_belanja_id is not None:
            transaction_ids_by_mutasi[mutasi.id].add(mutasi.transaksi_belanja_id)
    for mutasi_id, transaction_id in link_rows:
        transaction_ids_by_mutasi.setdefault(mutasi_id, set()).add(transaction_id)

    po_rows = db.query(
        models.MutasiKasPO.mutasi_kas_id,
        models.PurchaseOrder.id,
        models.PurchaseOrder.nomor_po,
        models.PurchaseOrder.tanggal_po,
        models.MutasiKasPO.supplier_id,
        models.Supplier.nama,
    ).join(
        models.PurchaseOrder,
        models.PurchaseOrder.id == models.MutasiKasPO.po_id,
    ).outerjoin(
        models.Supplier,
        models.Supplier.id == models.MutasiKasPO.supplier_id,
    ).filter(
        models.MutasiKasPO.mutasi_kas_id.in_(mutasi_ids)
    ).all()
    po_links_by_mutasi = {}
    for mutasi_id, po_id, po_number, po_date, supplier_id, supplier_name in po_rows:
        po_links_by_mutasi.setdefault(mutasi_id, []).append({
            "po_id": po_id,
            "nomor_po": po_number,
            "tanggal_po": po_date.isoformat() if po_date else None,
            "supplier_id": supplier_id,
            "supplier_nama": supplier_name,
        })

    confirmed_aliases = _supplier_aliases_by_name(db)
    reported_months = {
        month: is_period_marked_reported(db, month)
        for month in {mutasi.tanggal.strftime("%Y-%m") for mutasi in mutasis}
    }
    results = []
    for mutasi in mutasis:
        memory_suggestions = _supplier_memory_suggestions(
            mutasi.deskripsi or "", confirmed_aliases
        )
        supplier_ids = {
            item["supplier_id"] for item in memory_suggestions
        }
        supplier_names = {
            item["supplier_nama"] for item in memory_suggestions
        }
        po_links = po_links_by_mutasi.get(mutasi.id, [])
        if not supplier_ids:
            supplier_ids = {
                link["supplier_id"] for link in po_links
                if link["supplier_id"] is not None
            }
            supplier_names = {
                link["supplier_nama"] for link in po_links
                if link["supplier_id"] in supplier_ids and link["supplier_nama"]
            }
        supplier_id = next(iter(supplier_ids)) if len(supplier_ids) == 1 else None
        supplier_name = next(iter(supplier_names)) if len(supplier_names) == 1 else None
        linked_estimates = []
        for transaction_id in sorted(transaction_ids_by_mutasi[mutasi.id]):
            transaction = transactions_by_id.get(transaction_id)
            if (
                transaction is not None
                and transaction.auto_po_id is not None
                and transaction.receipt_confirmed_at is None
            ):
                linked_estimates.append({
                    "transaksi_id": transaction.id,
                    "nomor_transaksi": transaction.nomor_transaksi,
                    "po_id": transaction.auto_po_id,
                })
        results.append({
            "id": mutasi.id,
            "tanggal": mutasi.tanggal.isoformat(),
            "deskripsi": mutasi.deskripsi,
            "penerima_bank": (
                mutasi.penerima_bank
                or _extract_recipient_alias(mutasi.deskripsi or "")
            ),
            "bank_tujuan_key": (
                mutasi.bank_tujuan_key
                or _extract_bank_key(mutasi.deskripsi or "")
            ),
            "jumlah": float(mutasi.jumlah),
            "supplier_id": supplier_id,
            "supplier_nama": supplier_name,
            "supplier_saran_memori": memory_suggestions,
            "po_links": po_links,
            "transaksi_estimasi": linked_estimates,
            "bulan_sudah_dilaporkan": reported_months[mutasi.tanggal.strftime("%Y-%m")],
        })

    return {
        "periode": period_label,
        "jumlah": len(results),
        "total": float(sum((Decimal(str(item["jumlah"])) for item in results), Decimal(0))),
        "items": results,
    }


@router.post("/{mutasi_id}/match-po")
def cocokkan_mutasi_po(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_pos = payload.get("pos")
    if not isinstance(raw_pos, list) or not raw_pos:
        raise HTTPException(status_code=422, detail="Pilih setidaknya satu PO dan supplier.")

    selections = []
    try:
        for item in raw_pos:
            po_id = int(item["po_id"])
            supplier_id = int(item["supplier_id"])
            pair = (po_id, supplier_id)
            if pair not in selections:
                selections.append(pair)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilihan PO atau supplier tidak valid.") from None
    if len({supplier_id for _, supplier_id in selections}) != 1:
        raise HTTPException(
            status_code=400,
            detail="Satu transfer hanya dapat menyetujui transaksi untuk satu supplier. Cocokkan supplier lain dari mutasi terpisah.",
        )

    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak dicocokkan dengan PO.")
    if mutasi.non_pembelian_kategori:
        raise HTTPException(
            status_code=409,
            detail="Mutasi sudah diklasifikasikan non-pembelian. Hapus klasifikasi sebelum mencocokkan.",
        )
    if mutasi.transaksi_belanja_id is not None:
        raise HTTPException(status_code=409, detail="Mutasi ini sudah dicocokkan dengan transaksi belanja.")
    has_transaction_links = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).first()
    has_po_links = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).first()
    if has_transaction_links or has_po_links:
        raise HTTPException(status_code=409, detail="Mutasi ini sudah dicocokkan.")

    week_start, week_end = _week_range(mutasi.tanggal)
    po_ids = list({po_id for po_id, _ in selections})
    pos = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id.in_(po_ids),
        models.PurchaseOrder.tanggal_po >= week_start,
        models.PurchaseOrder.tanggal_po <= week_end,
        models.PurchaseOrder.status.in_((
            models.POStatus.approved,
            models.POStatus.delivered,
            models.POStatus.invoiced,
        )),
    ).options(selectinload(models.PurchaseOrder.details)).all()
    po_map = {po.id: po for po in pos}
    if len(po_map) != len(po_ids):
        raise HTTPException(
            status_code=400,
            detail="PO harus berasal dari minggu yang sama dan sudah disetujui.",
        )

    valid_supplier_pairs = set()
    for po in pos:
        _, canonical_by_key, _ = _po_supplier_group_data(db, po)
        valid_supplier_pairs.update(
            (po.id, supplier.id)
            for supplier in canonical_by_key.values()
        )
    if any(pair not in valid_supplier_pairs for pair in selections):
        raise HTTPException(status_code=400, detail="Supplier tidak terdaftar pada PO yang dipilih.")

    try:
        transactions = []
        for po_id, supplier_id in sorted(
            selections,
            key=lambda pair: (po_map[pair[0]].tanggal_po, pair[0]),
        ):
            po = po_map[po_id]
            reconcile_po_supplier_transactions(db, po)
            transaction = db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.auto_po_id == po_id,
                models.TransaksiBelanja.supplier_id == supplier_id,
            ).with_for_update().first()
            if not transaction:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Transaksi belanja supplier untuk PO {po.nomor_po} tidak ditemukan. "
                        "Periksa kembali pencatatan belanja supplier ini."
                    ),
                )
            receipt_status = transaction.receipt_status or (
                "confirmed" if transaction.receipt_confirmed_at is not None else "pending"
            )
            receipt_already_confirmed = receipt_status == "confirmed"
            if receipt_status not in ("pending", "confirmed"):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Nota supplier untuk PO {po.nomor_po} masih berstatus sebagian. "
                        "Selesaikan atau koreksi nota pada transaksi belanja sebelum mencocokkan mutasi."
                    ),
                )
            if receipt_status == "pending" and transaction.receipt_confirmed_at is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Status nota supplier untuk PO {po.nomor_po} belum konsisten. "
                        "Periksa transaksi belanja sebelum mencocokkan mutasi."
                    ),
                )
            debt = db.query(models.HutangSupplier).filter(
                models.HutangSupplier.id == transaction.hutang_id
            ).with_for_update().first()
            if not debt:
                raise HTTPException(
                    status_code=409,
                    detail=f"Hutang estimasi supplier untuk PO {po.nomor_po} tidak ditemukan.",
                )
            if not receipt_already_confirmed:
                receipt_details = []
                for detail in transaction.details:
                    for allocation in detail.alokasi:
                        if allocation.po_id != po_id or not allocation.po_detail_id:
                            continue
                        receipt_details.append(schemas.POSupplierReceiptDetail(
                            po_detail_id=allocation.po_detail_id,
                            item_id=detail.item_id,
                            nama_item=detail.nama_item,
                            satuan=detail.satuan,
                            qty_diterima=Decimal(str(allocation.qty_alokasi or 0)),
                            harga_satuan=Decimal(str(allocation.harga_satuan or detail.harga_satuan or 0)),
                        ))
                if not receipt_details:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Rincian estimasi untuk PO {po.nomor_po} tidak ditemukan.",
                    )
                receipt_payload = schemas.POSupplierReceiptSubmit(
                    supplier_id=supplier_id,
                    tanggal_nota=po.tanggal_po or transaction.tanggal_belanja or mutasi.tanggal,
                    nomor_nota=f"REKON-MUTASI-{mutasi.id}",
                    details=receipt_details,
                )
                transaction = record_po_supplier_receipt(
                    db,
                    po,
                    receipt_payload,
                    current_user.id,
                    final=True,
                )
            transactions.append(transaction)

        debts = [
            db.query(models.HutangSupplier).filter(
                models.HutangSupplier.id == transaction.hutang_id
            ).with_for_update().first()
            for transaction in transactions
        ]
        balances = _transaction_balance_map(db, transactions)
        remaining_by_transaction = {}
        for transaction, debt in zip(transactions, debts):
            balance = balances[transaction.id]
            remaining = balance["sisa_belum_dibayar"]
            if remaining is None:
                raise HTTPException(
                    status_code=409,
                    detail=f"Sisa {transaction.nomor_transaksi} belum diketahui; periksa tautan alokasi lama.",
                )
            remaining_by_transaction[transaction.id] = min(
                Decimal(str(remaining)),
                max(Decimal(str(debt.sisa or 0)), Decimal(0)) if debt else Decimal(0),
            )
        outstanding = sum(
            remaining_by_transaction.values(),
            Decimal(0),
        )
        transfer_amount = Decimal(str(mutasi.jumlah))
        if transfer_amount <= 0 or transfer_amount > outstanding:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Nominal transfer harus positif dan tidak boleh melebihi total sisa hutang "
                    f"PO terpilih ({outstanding}). Periksa PO atau gunakan pencocokan transaksi manual."
                ),
            )

        remaining_payment = transfer_amount
        transaction_allocations = {}
        for transaction, debt in zip(transactions, debts):
            if not debt:
                continue
            payment_amount = min(
                remaining_payment,
                max(Decimal(str(debt.sisa or 0)), Decimal(0)),
                remaining_by_transaction[transaction.id],
            )
            if payment_amount <= 0:
                continue
            transaction_allocations[transaction.id] = payment_amount
            db.add(models.PembayaranHutang(
                hutang_id=debt.id,
                tanggal_bayar=mutasi.tanggal,
                jumlah_bayar=payment_amount,
                metode="transfer",
                referensi=f"Mutasi kas #{mutasi.id}",
                catatan="Pembayaran dicatat melalui persetujuan rekonsiliasi PO.",
                created_by=current_user.id,
            ))
            debt.jumlah_terbayar = Decimal(str(debt.jumlah_terbayar or 0)) + payment_amount
            debt.sisa = Decimal(str(debt.jumlah or 0)) - debt.jumlah_terbayar
            debt.status = (
                models.HutangStatus.lunas if debt.sisa == 0
                else models.HutangStatus.sebagian
            )
            transaction.status = (
                models.BelanjaStatus.lunas if debt.sisa == 0
                else models.BelanjaStatus.sebagian
            )
            remaining_by_transaction[transaction.id] -= payment_amount
            remaining_payment -= payment_amount

        db.add_all([
            models.MutasiKasPO(
                mutasi_kas_id=mutasi.id,
                po_id=po_id,
                supplier_id=supplier_id,
            )
            for po_id, supplier_id in selections
        ])
        db.add_all([
            models.MutasiKasTransaksi(
                mutasi_kas_id=mutasi.id,
                transaksi_belanja_id=transaction.id,
                jumlah_dialokasikan=transaction_allocations.get(transaction.id),
            )
            for transaction in transactions
            if transaction_allocations.get(transaction.id, Decimal(0)) > 0
        ])
        _write_audit(
            db,
            mutasi,
            "match_po",
            "manual",
            current_user.id,
            {
                "po_supplier": [
                    {"po_id": po_id, "supplier_id": supplier_id}
                    for po_id, supplier_id in selections
                ],
                "transaksi_ids": [transaction.id for transaction in transactions],
                "jumlah_dibayar": str(transfer_amount),
            },
        )
        if payload.get("simpan_alias_penerima") is True:
            _learn_supplier_alias(
                db,
                mutasi.deskripsi,
                next(iter({supplier_id for _, supplier_id in selections})),
                current_user.id,
            )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except ValueError as error:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(error)) from error
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Transaksi PO tidak dapat dikonfirmasi untuk mutasi ini.") from error
    return {
        "message": "Transaksi PO dikonfirmasi dan pembayaran mutasi dicatat.",
        "transaksi_dikonfirmasi": [
            {
                "id": transaction.id,
                "nomor_transaksi": transaction.nomor_transaksi,
                "total": float(transaction.total or 0),
            }
            for transaction in transactions
        ],
        "jumlah_dibayar": float(transfer_amount),
    }


@router.get("/{mutasi_id}/candidates")
def cari_kandidat_transaksi(
    mutasi_id: int,
    q: str,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak memiliki kandidat transaksi.")
    query = q.strip()
    if not query:
        return []

    pattern = f"%{query}%"
    transactions = db.query(models.TransaksiBelanja).outerjoin(
        models.Supplier,
        models.TransaksiBelanja.supplier_id == models.Supplier.id,
    ).outerjoin(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
    ).filter(or_(
        models.TransaksiBelanja.nomor_transaksi.ilike(pattern),
        models.TransaksiBelanja.supplier_nama.ilike(pattern),
        models.Supplier.nama.ilike(pattern),
        models.TransaksiBelanjDetail.nama_item.ilike(pattern),
    ), or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    ),
    ).distinct().options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details)
        .joinedload(models.TransaksiBelanjDetail.item),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po)
        .joinedload(models.PurchaseOrder.dapur),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po_detail)
        .joinedload(models.PODetail.item),
    )
    if tanggal_mulai:
        transactions = transactions.filter(
            models.TransaksiBelanja.tanggal_belanja >= tanggal_mulai
        )
    if tanggal_selesai:
        transactions = transactions.filter(
            models.TransaksiBelanja.tanggal_belanja <= tanggal_selesai
        )
    transactions = transactions.order_by(
        models.TransaksiBelanja.tanggal_belanja.desc(),
        models.TransaksiBelanja.id.desc(),
    ).limit(100).all()
    balance_by_transaction = _transaction_balance_map(db, transactions)
    return _rank_candidates(
        mutasi,
        transactions,
        limit=50,
        supplier_aliases=_supplier_aliases_by_name(db),
        balance_by_transaction=balance_by_transaction,
        allow_any_date=True,
    )


@router.get("/{mutasi_id}/po-candidates")
def cari_kandidat_po(
    mutasi_id: int,
    q: str,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak memiliki kandidat PO.")

    query = q.strip().casefold()
    if not query:
        return []

    period_start, period_end = _week_range(mutasi.tanggal)
    purchase_orders = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.tanggal_po >= period_start,
        models.PurchaseOrder.tanggal_po <= period_end,
        models.PurchaseOrder.status.in_((
            models.POStatus.approved,
            models.POStatus.delivered,
            models.POStatus.invoiced,
        )),
    ).options(
        joinedload(models.PurchaseOrder.dapur),
        selectinload(models.PurchaseOrder.details).joinedload(models.PODetail.supplier),
        selectinload(models.PurchaseOrder.details).joinedload(models.PODetail.item),
    ).all()

    candidates = _rank_po_candidates(
        mutasi,
        purchase_orders,
        db,
        supplier_aliases=_supplier_aliases_by_name(db),
        require_supplier_match=False,
        limit=None,
    )
    query_tokens = set(_match_tokens(query))
    filtered = []
    for candidate in candidates:
        searchable = " ".join([
            candidate["supplier_nama"],
            candidate["nomor_po"],
            candidate["dapur"],
            " ".join(item["nama_item"] for item in candidate["items"]),
        ]).casefold()
        searchable_tokens = set(_match_tokens(searchable))
        if (
            query in searchable
            or bool(query_tokens)
            and query_tokens.issubset(searchable_tokens)
        ):
            filtered.append(candidate)
    return filtered[:50]


@router.get("/{mutasi_id}/invoice-candidates")
def cari_kandidat_invoice(
    mutasi_id: int,
    q: str,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak memiliki kandidat invoice.")

    query = q.strip().casefold()
    if not query:
        return []

    period_start, period_end = _week_range(mutasi.tanggal)
    invoices = db.query(models.Invoice).options(
        joinedload(models.Invoice.dapur),
        joinedload(models.Invoice.po),
        selectinload(models.Invoice.details).joinedload(models.InvoiceDetail.supplier),
        selectinload(models.Invoice.details).joinedload(models.InvoiceDetail.po_detail),
    ).filter(
        models.Invoice.tanggal_invoice >= period_start,
        models.Invoice.tanggal_invoice <= period_end,
        models.Invoice.status != models.InvoiceStatus.cancelled,
        models.Invoice.is_draft == False,
    ).all()

    query_tokens = set(_match_tokens(query))
    results = []
    for invoice in invoices:
        supplier_totals = {}
        po_ids = set()
        items = []
        for detail in invoice.details:
            supplier = detail.supplier
            if supplier is None and detail.po_detail is not None:
                supplier = detail.po_detail.supplier
            if supplier is None:
                continue
            subtotal = Decimal(str(detail.subtotal or 0))
            supplier_totals.setdefault(supplier.id, {
                "supplier": supplier,
                "total": Decimal(0),
                "items": [],
            })
            supplier_totals[supplier.id]["total"] += subtotal
            supplier_totals[supplier.id]["items"].append({
                "nama_item": detail.nama_item,
                "qty": float(detail.qty or 0),
                "satuan": detail.satuan,
                "subtotal": float(subtotal),
            })
            if detail.po_detail is not None:
                po_ids.add(detail.po_detail.po_id)
            items.append(detail.nama_item)
        if invoice.po_id:
            po_ids.add(invoice.po_id)

        for supplier_id, data in supplier_totals.items():
            supplier = data["supplier"]
            searchable = " ".join([
                invoice.nomor_invoice,
                supplier.nama,
                invoice.dapur.nama if invoice.dapur else "",
                " ".join(items),
            ]).casefold()
            searchable_tokens = set(_match_tokens(searchable))
            if (
                query not in searchable
                and not (
                    query_tokens
                    and query_tokens.issubset(searchable_tokens)
                )
            ):
                continue
            matching_aliases = [
                alias for alias in _supplier_aliases_by_name(db).get(
                    _extract_recipient_alias(mutasi.deskripsi),
                    [],
                )
                if alias.supplier_id == supplier_id
            ]
            supplier_similarity = max(
                100 if matching_aliases else 0,
                _text_similarity(supplier.nama, mutasi.deskripsi),
            )
            results.append({
                "invoice_id": invoice.id,
                "nomor_invoice": invoice.nomor_invoice,
                "tanggal_invoice": invoice.tanggal_invoice.isoformat(),
                "supplier_id": supplier_id,
                "supplier_nama": supplier.nama,
                "dapur": invoice.dapur.nama if invoice.dapur else "",
                "po_ids": sorted(po_ids),
                "total": float(data["total"]),
                "selisih_nominal": round(float(data["total"]) - float(mutasi.jumlah), 2),
                "penerima_cocok": bool(matching_aliases),
                "kemiripan_supplier": supplier_similarity,
                "items": data["items"],
            })

    results.sort(key=lambda item: (
        -item["penerima_cocok"],
        -item["kemiripan_supplier"],
        abs(item["selisih_nominal"]),
        item["tanggal_invoice"],
        item["nomor_invoice"],
    ))
    return results[:50]


@router.get("/{mutasi_id}/suggestion")
def get_reconciliation_suggestion(
    mutasi_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    suggestion = suggest_reconciliation(db, mutasi)
    invoice_detail_ids = {
        item["invoice_detail_id"]
        for candidate in suggestion.get("kandidat", [])
        for item in candidate.get("items", [])
        if item.get("invoice_detail_id") is not None
    }
    used_invoice_items = {}
    if invoice_detail_ids:
        rows = db.query(
            models.MutasiKasInvoiceItem.invoice_detail_id,
            models.MutasiKas.id,
            models.MutasiKas.tanggal,
            models.MutasiKas.deskripsi,
        ).join(
            models.MutasiKas,
            models.MutasiKas.id == models.MutasiKasInvoiceItem.mutasi_kas_id,
        ).filter(
            models.MutasiKasInvoiceItem.invoice_detail_id.in_(invoice_detail_ids),
            models.MutasiKas.id != mutasi.id,
            models.MutasiKas.duplicate_of_id.is_(None),
        ).all()
        used_invoice_items = {
            detail_id: {
                "mutasi_id": linked_mutasi_id,
                "tanggal": linked_date.isoformat(),
                "deskripsi": description,
            }
            for detail_id, linked_mutasi_id, linked_date, description in rows
        }
        for candidate in suggestion.get("kandidat", []):
            candidate["dapat_dipilih"] = True
            for item in candidate.get("items", []):
                item["terpakai_oleh"] = used_invoice_items.get(
                    item.get("invoice_detail_id")
                )
                if item["terpakai_oleh"]:
                    candidate["dapat_dipilih"] = False
    return {
        "mutasi_id": mutasi.id,
        "tanggal": mutasi.tanggal.isoformat(),
        "waktu": mutasi.waktu.isoformat() if mutasi.waktu else None,
        "deskripsi": mutasi.deskripsi,
        "jumlah": float(mutasi.jumlah),
        "parse": get_mutation_clues(db, mutasi),
        **suggestion,
    }


@router.post("/{mutasi_id}/match-invoice-items")
def match_mutation_invoice_items(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_ids = payload.get("invoice_detail_ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="Pilih satu kombinasi item invoice.")
    try:
        invoice_detail_ids = list(dict.fromkeys(int(item_id) for item_id in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilihan item invoice tidak valid.") from None

    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).with_for_update().first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak dicocokkan dengan invoice.")
    if mutasi.non_pembelian_kategori:
        raise HTTPException(status_code=409, detail="Hapus klasifikasi non-pembelian sebelum mencocokkan.")
    has_existing_links = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi.id
    ).first()
    has_existing_po_links = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi.id
    ).first()
    has_existing_invoice_items = db.query(models.MutasiKasInvoiceItem.mutasi_kas_id).filter(
        models.MutasiKasInvoiceItem.mutasi_kas_id == mutasi.id
    ).first()
    if mutasi.transaksi_belanja_id or has_existing_links or has_existing_po_links or has_existing_invoice_items:
        raise HTTPException(status_code=409, detail="Mutasi ini sudah dicocokkan.")

    suggestion = suggest_reconciliation(db, mutasi)
    chosen_ids = set(invoice_detail_ids)
    selected_candidate = next((
        candidate
        for candidate in suggestion.get("kandidat", [])
        if {
            item.get("invoice_detail_id")
            for item in candidate.get("items", [])
        } == chosen_ids
    ), None)
    if selected_candidate is None:
        raise HTTPException(
            status_code=400,
            detail="Pilihan harus sama persis dengan salah satu kombinasi hasil analisis terbaru.",
        )
    if selected_candidate.get("selisih") != 0:
        raise HTTPException(status_code=400, detail="Kombinasi item tidak sama persis dengan nominal mutasi.")

    conflicts = db.query(
        models.MutasiKasInvoiceItem.invoice_detail_id,
        models.MutasiKas.id,
        models.MutasiKas.tanggal,
        models.MutasiKas.deskripsi,
        models.Invoice.nomor_invoice,
        models.InvoiceDetail.nama_item,
    ).join(
        models.MutasiKas,
        models.MutasiKas.id == models.MutasiKasInvoiceItem.mutasi_kas_id,
    ).join(
        models.InvoiceDetail,
        models.InvoiceDetail.id == models.MutasiKasInvoiceItem.invoice_detail_id,
    ).join(
        models.Invoice,
        models.Invoice.id == models.InvoiceDetail.invoice_id,
    ).filter(
        models.MutasiKasInvoiceItem.invoice_detail_id.in_(invoice_detail_ids),
        models.MutasiKas.duplicate_of_id.is_(None),
    ).all()
    if conflicts:
        raise HTTPException(status_code=409, detail={
            "message": "Sebagian item sudah dipakai mutasi lain. Periksa kedua mutasi sebelum memilih kandidat berbeda.",
            "conflicts": [
                {
                    "invoice_detail_id": detail_id,
                    "mutasi_id": other_mutasi_id,
                    "tanggal": other_date.isoformat(),
                    "deskripsi": other_description,
                    "invoice": invoice_number,
                    "item": item_name,
                }
                for detail_id, other_mutasi_id, other_date, other_description, invoice_number, item_name in conflicts
            ],
        })

    selected_items = {
        item["invoice_detail_id"]: item
        for item in selected_candidate["items"]
    }
    try:
        db.add_all([
            models.MutasiKasInvoiceItem(
                mutasi_kas_id=mutasi.id,
                invoice_detail_id=detail_id,
                nilai_beli=selected_items[detail_id]["nilai_beli"],
                created_by=current_user.id,
            )
            for detail_id in invoice_detail_ids
        ])
        _write_audit(
            db,
            mutasi,
            "match_invoice_items",
            "manual",
            current_user.id,
            {
                "invoice_detail_ids": invoice_detail_ids,
                "items": selected_candidate["items"],
                "total_nilai_beli": selected_candidate["total_nilai_beli"],
            },
        )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Item invoice baru saja dipakai mutasi lain. Muat ulang analisis sebelum memilih.",
        ) from error
    return {
        "message": "Kombinasi item invoice dicocokkan; BLJ belum dibuat.",
        "jumlah_dicocokkan": len(invoice_detail_ids),
        "total_nilai_beli": selected_candidate["total_nilai_beli"],
    }


@router.get("/evidence-search")
def search_reconciliation_evidence(
    q: str,
    tanggal_mulai: date | None = None,
    tanggal_selesai: date | None = None,
    dapur_id: int | None = None,
    limit: int = 50,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    query = q.strip()
    if len(query) < 2:
        raise HTTPException(status_code=422, detail="Masukkan minimal 2 karakter untuk mencari bukti.")
    if limit < 1 or limit > 100:
        raise HTTPException(status_code=422, detail="Batas hasil harus 1 sampai 100.")
    if tanggal_mulai and tanggal_selesai and tanggal_selesai < tanggal_mulai:
        raise HTTPException(status_code=422, detail="Rentang tanggal tidak valid.")

    pattern = f"%{query}%"
    blj_query = db.query(models.TransaksiBelanja).outerjoin(
        models.Supplier,
        models.Supplier.id == models.TransaksiBelanja.supplier_id,
    ).outerjoin(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
    ).filter(or_(
        models.TransaksiBelanja.nomor_transaksi.ilike(pattern),
        models.TransaksiBelanja.supplier_nama.ilike(pattern),
        models.Supplier.nama.ilike(pattern),
        models.TransaksiBelanjDetail.nama_item.ilike(pattern),
    ))
    if tanggal_mulai:
        blj_query = blj_query.filter(models.TransaksiBelanja.tanggal_belanja >= tanggal_mulai)
    if tanggal_selesai:
        blj_query = blj_query.filter(models.TransaksiBelanja.tanggal_belanja <= tanggal_selesai)
    blj_rows = blj_query.distinct().options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details),
    ).order_by(
        models.TransaksiBelanja.tanggal_belanja.desc(),
        models.TransaksiBelanja.id.desc(),
    ).limit(limit).all()

    blj_ids = [transaction.id for transaction in blj_rows]
    blj_usage: dict[int, list[dict]] = {}
    if blj_ids:
        usages = db.query(
            models.MutasiKasTransaksi.transaksi_belanja_id,
            models.MutasiKas.id,
            models.MutasiKas.tanggal,
            models.MutasiKas.jumlah,
            models.MutasiKas.deskripsi,
        ).join(
            models.MutasiKas,
            models.MutasiKas.id == models.MutasiKasTransaksi.mutasi_kas_id,
        ).filter(
            models.MutasiKasTransaksi.transaksi_belanja_id.in_(blj_ids),
            models.MutasiKas.duplicate_of_id.is_(None),
        ).all()
        for transaction_id, linked_id, linked_date, linked_amount, linked_desc in usages:
            blj_usage.setdefault(transaction_id, []).append({
                "mutasi_id": linked_id,
                "tanggal": linked_date.isoformat(),
                "jumlah": float(linked_amount),
                "deskripsi": linked_desc,
            })

    invoice_query = db.query(models.InvoiceDetail).join(
        models.Invoice,
        models.Invoice.id == models.InvoiceDetail.invoice_id,
    ).outerjoin(
        models.Dapur,
        models.Dapur.id == models.Invoice.dapur_id,
    ).filter(
        models.Invoice.status != models.InvoiceStatus.cancelled,
        models.Invoice.is_draft.is_(False),
        or_(
            models.Invoice.nomor_invoice.ilike(pattern),
            models.InvoiceDetail.nama_item.ilike(pattern),
            models.Dapur.nama.ilike(pattern),
            models.Dapur.kode.ilike(pattern),
        ),
    )
    if tanggal_mulai:
        invoice_query = invoice_query.filter(models.Invoice.tanggal_invoice >= tanggal_mulai)
    if tanggal_selesai:
        invoice_query = invoice_query.filter(models.Invoice.tanggal_invoice <= tanggal_selesai)
    if dapur_id is not None:
        invoice_query = invoice_query.filter(models.Invoice.dapur_id == dapur_id)
    invoice_rows = invoice_query.options(
        joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.dapur),
        joinedload(models.InvoiceDetail.supplier),
        joinedload(models.InvoiceDetail.po_detail).joinedload(models.PODetail.supplier),
    ).order_by(
        models.Invoice.tanggal_invoice.desc(),
        models.Invoice.nomor_invoice,
        models.InvoiceDetail.id,
    ).limit(limit).all()

    return {
        "blj": [
            {
                "id": transaction.id,
                "nomor_transaksi": transaction.nomor_transaksi,
                "tanggal_belanja": transaction.tanggal_belanja.isoformat(),
                "supplier": transaction.supplier.nama if transaction.supplier else transaction.supplier_nama,
                "total": float(transaction.total or 0),
                "items": [
                    {
                        "nama_item": detail.nama_item,
                        "qty": str(detail.qty_beli or 0),
                        "harga_satuan": float(detail.harga_satuan or 0),
                        "subtotal": float(detail.subtotal or 0),
                    }
                    for detail in transaction.details
                ],
                "dipakai_oleh": blj_usage.get(transaction.id, []),
            }
            for transaction in blj_rows
        ],
        "invoice_items": [
            {
                "invoice_detail_id": detail.id,
                "invoice_id": detail.invoice_id,
                "nomor_invoice": detail.invoice.nomor_invoice,
                "tanggal_invoice": detail.invoice.tanggal_invoice.isoformat(),
                "po_id": detail.invoice.po_id,
                "dapur_id": detail.invoice.dapur_id,
                "dapur": detail.invoice.dapur.nama if detail.invoice.dapur else None,
                "nama_item": detail.nama_item,
                "qty_po": str(detail.qty_po) if detail.qty_po is not None else None,
                "qty_realisasi": str(detail.qty_realisasi) if detail.qty_realisasi is not None else None,
                "qty_digunakan": str(
                    detail.qty_realisasi if detail.qty_realisasi is not None else detail.qty or 0
                ),
                "harga_beli": float(detail.harga_beli or 0),
                "nilai_beli": float(
                    Decimal(str(
                        detail.qty_realisasi
                        if detail.qty_realisasi is not None
                        else detail.qty or 0
                    )) * Decimal(str(detail.harga_beli or 0))
                ),
                "supplier_sumber": (
                    detail.supplier.nama
                    if detail.supplier
                    else detail.po_detail.supplier.nama
                    if detail.po_detail and detail.po_detail.supplier
                    else "—"
                ),
                "po_detail_id": detail.po_detail_id,
            }
            for detail in invoice_rows
        ],
    }


@router.post("/{mutasi_id}/mark-duplicate")
def mark_mutation_duplicate(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    try:
        keep_id = int(payload["duplicate_of_id"])
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilih mutasi utama yang valid.") from None
    if keep_id == mutasi_id:
        raise HTTPException(status_code=422, detail="Mutasi tidak dapat menjadi duplikat dirinya sendiri.")
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).with_for_update().first()
    keep = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == keep_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).with_for_update().first()
    if not mutasi or not keep:
        raise HTTPException(status_code=404, detail="Mutasi utama atau duplikat tidak ditemukan.")
    same_identity = (
        mutasi.tanggal == keep.tanggal
        and mutasi.jenis == keep.jenis
        and Decimal(str(mutasi.jumlah)).quantize(Decimal("0.01"))
        == Decimal(str(keep.jumlah)).quantize(Decimal("0.01"))
        and (
            Decimal(str(mutasi.saldo)).quantize(Decimal("0.01"))
            if mutasi.saldo is not None else None
        ) == (
            Decimal(str(keep.saldo)).quantize(Decimal("0.01"))
            if keep.saldo is not None else None
        )
        and mutasi.waktu == keep.waktu
    )
    if not same_identity:
        raise HTTPException(status_code=409, detail="Mutasi tidak memiliki identitas tanggal, waktu, nominal, dan saldo yang sama.")

    def has_links(row_id):
        return (
            db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
                models.MutasiKasTransaksi.mutasi_kas_id == row_id
            ).first()
            or db.query(models.MutasiKasPO.mutasi_kas_id).filter(
                models.MutasiKasPO.mutasi_kas_id == row_id
            ).first()
        )

    mutasi_linked = mutasi.transaksi_belanja_id is not None or bool(has_links(mutasi.id))
    keep_linked = keep.transaksi_belanja_id is not None or bool(has_links(keep.id))
    if mutasi_linked and keep_linked:
        raise HTTPException(status_code=409, detail="Kedua baris memiliki tautan; tinjauan manual diperlukan.")
    if mutasi_linked and not keep_linked:
        raise HTTPException(status_code=409, detail="Pertahankan baris yang sudah tertaut sebagai mutasi utama.")

    previous_description = keep.deskripsi
    if len(mutasi.deskripsi or "") > len(keep.deskripsi or ""):
        keep.deskripsi = mutasi.deskripsi
    mutasi.duplicate_of_id = keep.id
    _write_audit(
        db,
        mutasi,
        "mark_duplicate",
        "manual",
        current_user.id,
        {
            "duplicate_of_id": keep.id,
            "description_before": previous_description,
            "description_after": keep.deskripsi,
        },
    )
    db.commit()
    return {"message": "Mutasi ditandai sebagai duplikat.", "duplicate_of_id": keep.id}


@router.post("/{mutasi_id}/match-invoice")
def cocokkan_mutasi_invoice(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_invoices = payload.get("invoices")
    if not isinstance(raw_invoices, list) or not raw_invoices:
        raise HTTPException(status_code=422, detail="Pilih setidaknya satu invoice.")

    selections = []
    try:
        for item in raw_invoices:
            selection = (int(item["invoice_id"]), int(item["supplier_id"]))
            if selection not in selections:
                selections.append(selection)
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilihan invoice atau supplier tidak valid.") from None
    if len({supplier_id for _, supplier_id in selections}) != 1:
        raise HTTPException(
            status_code=400,
            detail="Satu transfer hanya dapat dicocokkan untuk satu supplier.",
        )

    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak dicocokkan dengan invoice.")

    week_start, week_end = _week_range(mutasi.tanggal)
    debts = []
    linked_pos = []
    linked_transactions = []
    for invoice_id, supplier_id in selections:
        invoice = db.query(models.Invoice).options(
            selectinload(models.Invoice.details).joinedload(models.InvoiceDetail.po_detail),
        ).filter(
            models.Invoice.id == invoice_id,
            models.Invoice.tanggal_invoice >= week_start,
            models.Invoice.tanggal_invoice <= week_end,
            models.Invoice.status != models.InvoiceStatus.cancelled,
            models.Invoice.is_draft == False,
        ).with_for_update().first()
        if not invoice:
            raise HTTPException(
                status_code=400,
                detail="Invoice harus berada dalam periode Minggu–Sabtu yang sama.",
            )

        po_ids = {invoice.po_id} if invoice.po_id else set()
        po_ids.update(
            detail.po_detail.po_id
            for detail in invoice.details
            if detail.po_detail is not None
        )
        matched_supplier = any(
            detail.supplier_id == supplier_id
            or (
                detail.po_detail is not None
                and detail.po_detail.supplier_id == supplier_id
            )
            for detail in invoice.details
        )
        if not matched_supplier:
            raise HTTPException(
                status_code=400,
                detail="Supplier tidak terdaftar pada invoice yang dipilih.",
            )

        for po_id in sorted(po_id for po_id in po_ids if po_id is not None):
            debt = db.query(models.HutangSupplier).filter(
                models.HutangSupplier.supplier_id == supplier_id,
                models.HutangSupplier.po_id == po_id,
            ).with_for_update().first()
            if debt is None:
                continue
            debts.append(debt)
            linked_pos.append((po_id, supplier_id))
            transaction = db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.hutang_id == debt.id
            ).with_for_update().first()
            if transaction:
                linked_transactions.append(transaction)

    debts = list({debt.id: debt for debt in debts}.values())
    linked_transactions = list({transaction.id: transaction for transaction in linked_transactions}.values())
    if not debts:
        raise HTTPException(
            status_code=409,
            detail="Hutang supplier untuk invoice yang dipilih tidak ditemukan.",
        )

    balances = _transaction_balance_map(db, linked_transactions)
    transactions_by_debt = {}
    remaining_by_transaction = {}
    for transaction in linked_transactions:
        balance = balances[transaction.id]
        remaining = balance["sisa_belum_dibayar"]
        if remaining is None:
            raise HTTPException(
                status_code=409,
                detail=f"Sisa {transaction.nomor_transaksi} belum diketahui; periksa tautan alokasi lama.",
            )
        remaining_by_transaction[transaction.id] = Decimal(str(remaining))
        transactions_by_debt.setdefault(transaction.hutang_id, []).append(transaction)

    available_by_debt = {
        debt.id: sum(
            (
                remaining_by_transaction[transaction.id]
                for transaction in transactions_by_debt.get(debt.id, [])
            ),
            Decimal(0),
        )
        for debt in debts
    }
    outstanding = sum(
        (
            min(
                max(Decimal(str(debt.sisa or 0)), Decimal(0)),
                available_by_debt[debt.id],
            )
            if transactions_by_debt.get(debt.id)
            else max(Decimal(str(debt.sisa or 0)), Decimal(0))
            for debt in debts
        ),
        Decimal(0),
    )
    transfer_amount = Decimal(str(mutasi.jumlah))
    if transfer_amount <= 0 or transfer_amount > outstanding:
        raise HTTPException(
            status_code=400,
            detail=(
                "Nominal transfer harus positif dan tidak boleh melebihi sisa hutang "
                f"invoice terpilih ({outstanding})."
            ),
        )

    remaining = transfer_amount
    allocations = {}
    for debt in debts:
        payment_amount = min(
            remaining,
            max(Decimal(str(debt.sisa or 0)), Decimal(0)),
            available_by_debt[debt.id]
            if transactions_by_debt.get(debt.id)
            else max(Decimal(str(debt.sisa or 0)), Decimal(0)),
        )
        if payment_amount <= 0:
            continue
        db.add(models.PembayaranHutang(
            hutang_id=debt.id,
            tanggal_bayar=mutasi.tanggal,
            jumlah_bayar=payment_amount,
            metode="transfer",
            referensi=f"Mutasi kas #{mutasi.id}",
            catatan="Pembayaran dicatat melalui pencocokan invoice.",
            created_by=current_user.id,
        ))
        debt.jumlah_terbayar = Decimal(str(debt.jumlah_terbayar or 0)) + payment_amount
        debt.sisa = Decimal(str(debt.jumlah or 0)) - debt.jumlah_terbayar
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0
            else models.HutangStatus.sebagian
        )
        remaining -= payment_amount
        remaining_for_transaction = payment_amount
        for transaction in transactions_by_debt.get(debt.id, []):
            transaction_payment = min(
                remaining_for_transaction,
                remaining_by_transaction[transaction.id],
            )
            if transaction_payment > 0:
                allocations[transaction.id] = transaction_payment
                transaction.status = (
                    models.BelanjaStatus.lunas if debt.sisa == 0
                    else models.BelanjaStatus.sebagian
                )
                remaining_by_transaction[transaction.id] -= transaction_payment
                remaining_for_transaction -= transaction_payment

    unique_pos = list(dict.fromkeys(linked_pos))
    db.add_all([
        models.MutasiKasPO(
            mutasi_kas_id=mutasi.id,
            po_id=po_id,
            supplier_id=supplier_id,
        )
        for po_id, supplier_id in unique_pos
    ])
    db.add_all([
        models.MutasiKasTransaksi(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction_id,
            jumlah_dialokasikan=amount,
        )
        for transaction_id, amount in allocations.items()
    ])
    _write_audit(
        db,
        mutasi,
        "match_invoice",
        "manual",
        current_user.id,
        {
            "invoice_supplier": [
                {"invoice_id": invoice_id, "supplier_id": supplier_id}
                for invoice_id, supplier_id in selections
            ],
            "po_supplier": [
                {"po_id": po_id, "supplier_id": supplier_id}
                for po_id, supplier_id in unique_pos
            ],
            "jumlah_dibayar": str(transfer_amount),
        },
    )
    if payload.get("simpan_alias_penerima") is True:
        _learn_supplier_alias(
            db,
            mutasi.deskripsi,
            selections[0][1],
            current_user.id,
        )
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Invoice sudah dicocokkan untuk mutasi ini.") from error
    return {
        "message": "Invoice dicocokkan dan pembayaran mutasi dicatat.",
        "jumlah_dibayar": float(transfer_amount),
    }


@router.post("/{mutasi_id}/match")
def cocokkan_mutasi(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    raw_allocations = payload.get("alokasi_transaksi")
    raw_ids = payload.get("transaksi_belanja_ids")
    allocations = {}
    if raw_allocations is not None:
        if not isinstance(raw_allocations, list) or not raw_allocations:
            raise HTTPException(status_code=422, detail="Isi alokasi nominal untuk setiap BLJ.") from None
        try:
            for item in raw_allocations:
                transaction_id = int(item["transaksi_belanja_id"])
                amount = Decimal(str(item["jumlah_dialokasikan"]))
                if transaction_id in allocations:
                    raise ValueError
                allocations[transaction_id] = amount.quantize(Decimal("0.01"))
            raw_ids = list(allocations)
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise HTTPException(status_code=422, detail="Alokasi transaksi tidak valid.") from None
    elif raw_ids is None and payload.get("transaksi_belanja_id") is not None:
        raw_ids = [payload["transaksi_belanja_id"]]
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="Pilih transaksi belanja yang akan dicocokkan.") from None
    try:
        transaksi_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilihan transaksi belanja tidak valid.") from None

    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    has_existing_links = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).first()
    has_existing_po_links = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).first()
    if mutasi.transaksi_belanja_id is not None or has_existing_links or has_existing_po_links:
        raise HTTPException(status_code=409, detail="Mutasi ini sudah dicocokkan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak dicocokkan dengan belanja.")
    if mutasi.non_pembelian_kategori:
        raise HTTPException(
            status_code=409,
            detail="Mutasi sudah diklasifikasikan non-pembelian. Hapus klasifikasi sebelum mencocokkan.",
        )

    transactions = (
        db.query(models.TransaksiBelanja)
        .filter(models.TransaksiBelanja.id.in_(transaksi_ids))
        .options(joinedload(models.TransaksiBelanja.supplier))
        .with_for_update()
        .all()
    )
    if len(transactions) != len(transaksi_ids):
        raise HTTPException(status_code=404, detail="Satu atau beberapa transaksi belanja tidak ditemukan.")
    if any(
        transaction.auto_po_id is not None
        and transaction.receipt_confirmed_at is None
        for transaction in transactions
    ):
        raise HTTPException(
            status_code=409,
            detail="Transaksi estimasi PO belum dikonfirmasi. Gunakan jalur persetujuan PO.",
        )
    if not allocations:
        if len(transactions) == 1:
            allocations[transactions[0].id] = Decimal(str(mutasi.jumlah)).quantize(Decimal("0.01"))
        else:
            totals = {
                transaction.id: Decimal(str(transaction.total or 0)).quantize(Decimal("0.01"))
                for transaction in transactions
            }
            if sum(totals.values(), Decimal(0)) != Decimal(str(mutasi.jumlah)):
                raise HTTPException(
                    status_code=422,
                    detail="Isi nominal alokasi untuk setiap BLJ pada transfer gabungan.",
                )
            allocations = totals

    if set(allocations) != set(transaksi_ids) or any(
        amount <= 0 for amount in allocations.values()
    ):
        raise HTTPException(
            status_code=422,
            detail="Setiap BLJ harus memiliki alokasi positif dan unik.",
        )
    allocated_total = sum(allocations.values(), Decimal(0))
    transfer_amount = Decimal(str(mutasi.jumlah)).quantize(Decimal("0.01"))
    if allocated_total > transfer_amount:
        raise HTTPException(
            status_code=400,
            detail="Total alokasi BLJ tidak boleh melebihi nominal mutasi.",
        )

    balance_by_transaction = _transaction_balance_map(db, transactions)
    for transaction in transactions:
        balance = balance_by_transaction[transaction.id]
        remaining = balance["sisa_belum_dibayar"]
        if remaining is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Sisa pembayaran {transaction.nomor_transaksi} belum dapat dihitung "
                    "karena tautan mutasi lama belum memiliki alokasi. Periksa riwayat pembayaran."
                ),
            )
        if allocations[transaction.id] > Decimal(str(remaining)):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Alokasi untuk {transaction.nomor_transaksi} melebihi sisa belum dibayar "
                    f"{remaining:.2f}."
                ),
            )

    amount_difference = abs(transfer_amount - allocated_total)
    note = str(payload.get("catatan_selisih") or "").strip()
    if amount_difference > 0 and not note:
        raise HTTPException(
            status_code=400,
            detail="Catatan selisih wajib diisi untuk setiap selisih nominal.",
        )

    if payload.get("simpan_alias_penerima") is True:
        _learn_supplier_alias_for_transactions(
            db,
            mutasi.deskripsi,
            transactions,
            current_user.id,
        )
    db.add_all([
        models.MutasiKasTransaksi(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaksi.id,
            jumlah_dialokasikan=allocations[transaksi.id],
            catatan_selisih=note or None,
        )
        for transaksi in transactions
    ])
    _write_audit(
        db,
        mutasi,
        "match_blj",
        "manual",
        current_user.id,
        {
            "transaksi_ids": transaksi_ids,
            "alokasi": {
                str(transaction_id): str(amount)
                for transaction_id, amount in allocations.items()
            },
            "catatan_selisih": note or None,
        },
    )
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(status_code=409, detail="Transaksi belanja tidak dapat dicocokkan.") from error
    return {
        "message": "Mutasi kas berhasil dicocokkan.",
        "transaksi_belanja": [_serialize_transaksi(transaksi) for transaksi in transactions],
    }


@router.post("/{mutasi_id}/unmatch")
def lepas_cocokkan_mutasi(
    mutasi_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id,
        models.MutasiKas.duplicate_of_id.is_(None),
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    has_links = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).first()
    has_po_links = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).first()
    has_invoice_item_links = db.query(
        models.MutasiKasInvoiceItem.mutasi_kas_id
    ).filter(
        models.MutasiKasInvoiceItem.mutasi_kas_id == mutasi_id
    ).first()
    if (
        mutasi.transaksi_belanja_id is None
        and not has_links
        and not has_po_links
        and not has_invoice_item_links
    ):
        raise HTTPException(status_code=400, detail="Mutasi ini belum dicocokkan.")

    linked_transaction_ids = [
        transaction_id
        for (transaction_id,) in db.query(
            models.MutasiKasTransaksi.transaksi_belanja_id
        ).filter(
            models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
        ).all()
    ]
    if mutasi.transaksi_belanja_id is not None:
        linked_transaction_ids.append(mutasi.transaksi_belanja_id)
    linked_po_audit = [
        {"po_id": po_id, "supplier_id": supplier_id}
        for po_id, supplier_id in db.query(
            models.MutasiKasPO.po_id,
            models.MutasiKasPO.supplier_id,
        ).filter(models.MutasiKasPO.mutasi_kas_id == mutasi_id).all()
    ]
    linked_invoice_items = [
        {"invoice_detail_id": detail_id, "nilai_beli": float(amount)}
        for detail_id, amount in db.query(
            models.MutasiKasInvoiceItem.invoice_detail_id,
            models.MutasiKasInvoiceItem.nilai_beli,
        ).filter(models.MutasiKasInvoiceItem.mutasi_kas_id == mutasi_id).all()
    ]
    if linked_transaction_ids and db.query(models.TransaksiBelanja.id).filter(
        models.TransaksiBelanja.id.in_(linked_transaction_ids),
        models.TransaksiBelanja.auto_po_id.isnot(None),
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    ).first():
        raise HTTPException(
            status_code=409,
            detail=(
                "Transaksi PO dan pembayaran sudah dikonfirmasi. Membatalkan tautan "
                "rekonsiliasi di sini tidak akan membatalkan receipt atau pembayaran."
            ),
        )

    _write_audit(
        db,
        mutasi,
        "unmatch",
        "manual",
        current_user.id,
        {
            "transaksi_ids": sorted(set(linked_transaction_ids)),
            "po_supplier": linked_po_audit,
            "invoice_items": linked_invoice_items,
        },
    )
    db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).delete(synchronize_session=False)
    db.query(models.MutasiKasPO).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).delete(synchronize_session=False)
    db.query(models.MutasiKasInvoiceItem).filter(
        models.MutasiKasInvoiceItem.mutasi_kas_id == mutasi_id
    ).delete(synchronize_session=False)

    mutasi.transaksi_belanja_id = None
    db.commit()
    return {"message": "Pencocokan mutasi berhasil dibatalkan."}
