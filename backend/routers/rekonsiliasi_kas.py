"""Impor dan pencocokan mutasi kas dengan transaksi belanja."""
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
import json
import re
from zipfile import BadZipFile

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from openpyxl.utils.exceptions import InvalidFileException
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from rapidfuzz import fuzz

import auth
import models
import schemas
from database import get_db
from services.mutasi_kas import parse_mutasi_pdf, parse_mutasi_xlsx
from services.po_supplier_debt import (
    _po_supplier_group_data,
    _supplier_key as _po_supplier_key,
    record_po_supplier_receipt,
    reconcile_po_supplier_transactions,
)

router = APIRouter()
MAX_UPLOAD_BYTES = 20 * 1024 * 1024


def _fingerprint(mutasi: dict) -> str:
    stable_values = {
        "tanggal": mutasi["tanggal"].isoformat(),
        "jumlah": str(mutasi["jumlah"]),
        "saldo": str(mutasi["saldo"]) if mutasi["saldo"] is not None else None,
        "deskripsi": " ".join(mutasi["deskripsi"].split()).casefold(),
    }
    if mutasi.get("jenis", "debit") == "kredit":
        stable_values["jenis"] = "kredit"
    encoded = json.dumps(stable_values, sort_keys=True, ensure_ascii=True).encode("utf-8")
    return sha256(encoded).hexdigest()


def _update_existing_mutasi_description(
    db: Session,
    mutasi: dict,
    fingerprint: str,
) -> bool:
    if not str(mutasi.get("sumber_sheet", "")).startswith("PDF halaman "):
        return False

    query = db.query(models.MutasiKas).filter(
        models.MutasiKas.tanggal == mutasi["tanggal"],
        models.MutasiKas.jumlah == mutasi["jumlah"],
        models.MutasiKas.jenis == mutasi.get("jenis", "debit"),
    )
    if mutasi["saldo"] is None:
        query = query.filter(models.MutasiKas.saldo.is_(None))
    else:
        query = query.filter(models.MutasiKas.saldo == mutasi["saldo"])

    incoming_description = " ".join(mutasi["deskripsi"].split()).casefold()
    for existing in query.order_by(models.MutasiKas.id).all():
        if not str(existing.sumber_sheet or "").startswith("PDF halaman "):
            continue
        old_description = " ".join((existing.deskripsi or "").split()).casefold()
        if old_description and old_description not in incoming_description:
            continue
        existing.deskripsi = mutasi["deskripsi"]
        existing.sumber_sheet = mutasi.get("sumber_sheet")
        existing.fingerprint = fingerprint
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
) -> list[dict]:
    candidates = []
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
            candidate["kemiripan_supplier"] = _text_similarity(
                candidate["supplier_nama"], mutasi.deskripsi
            )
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
    return candidates[:30]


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
    return mutasi.tanggal - timedelta(days=9) <= transaksi.tanggal_belanja < mutasi.tanggal


def _reference_found(reference: list[str], description_tokens: list[str]) -> bool:
    return bool(reference) and any(
        description_tokens[index:index + len(reference)] == reference
        for index in range(len(description_tokens) - len(reference) + 1)
    )


def _candidate_signals(mutasi: models.MutasiKas, transaksi: models.TransaksiBelanja) -> dict:
    description = " ".join(_match_tokens(mutasi.deskripsi))
    supplier_name = transaksi.supplier.nama if transaksi.supplier else transaksi.supplier_nama or ""
    name_similarity = _text_similarity(supplier_name, description)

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
        "selisih_nominal": float(
            Decimal(str(transaksi.total or 0)) - Decimal(str(mutasi.jumlah))
        ),
        "kemiripan_nama": name_similarity,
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
) -> list[dict]:
    ranked = [
        (_candidate_signals(mutasi, item), item)
        for item in transactions
        if _transaction_in_payment_window(mutasi, item)
        and not (
            getattr(item, "auto_po_id", None) is not None
            and getattr(item, "receipt_confirmed_at", None) is None
        )
    ]
    ranked.sort(key=lambda pair: (
        not (pair[0]["nomor_referensi_cocok"] or pair[0]["nomor_po_cocok"]),
        not pair[0]["nomor_referensi_cocok"],
        -pair[0]["kemiripan_nama"],
        -pair[0]["kemiripan_item"],
        -pair[0]["kemiripan_lokasi_po"],
        abs(Decimal(str(pair[1].total or 0)) - Decimal(str(mutasi.jumlah))),
        abs((pair[1].tanggal_belanja - mutasi.tanggal).days),
        pair[1].id,
    ))
    return [candidate for candidate, _ in ranked[:limit]]


def _has_relevant_transaction_candidate(candidates: list[dict]) -> bool:
    signal_keys = (
        "nomor_referensi_cocok",
        "nomor_po_cocok",
        "kemiripan_nama",
        "kemiripan_item",
        "kemiripan_lokasi_po",
    )
    for candidate in candidates:
        if not any(key in candidate for key in signal_keys):
            return True
        if (
            candidate.get("nomor_referensi_cocok")
            or candidate.get("nomor_po_cocok")
            or candidate.get("kemiripan_nama", 0) >= 65
            or candidate.get("kemiripan_item", 0) >= 70
            or candidate.get("kemiripan_lokasi_po", 0) >= 85
        ):
            return True
    return False


def _serialize_mutasi(
    mutasi: models.MutasiKas,
    transaksi_map: dict,
    candidates: list,
    linked_transactions: list | None = None,
    linked_pos: list | None = None,
    po_candidates: list | None = None,
) -> dict:
    if linked_transactions is None:
        legacy_transaction = transaksi_map.get(mutasi.transaksi_belanja_id)
        linked_transactions = [legacy_transaction] if legacy_transaction else []
    linked_pos = linked_pos or []
    po_candidates = po_candidates or []
    if mutasi.jenis == "kredit":
        status_pencocokan = "arus_masuk"
    elif linked_transactions or linked_pos or mutasi.transaksi_belanja_id is not None:
        status_pencocokan = "cocok"
    else:
        status_pencocokan = (
            "belum_cocok"
            if _has_relevant_transaction_candidate(candidates) or po_candidates
            else "tidak_cocok"
        )
    serialized_transactions = [
        _serialize_transaksi(transaksi)
        for transaksi in linked_transactions
        if transaksi is not None
    ]
    return {
        "id": mutasi.id,
        "tanggal": mutasi.tanggal.isoformat(),
        "waktu": mutasi.waktu.isoformat() if mutasi.waktu else None,
        "deskripsi": mutasi.deskripsi,
        "jenis": mutasi.jenis,
        "jumlah": float(mutasi.jumlah),
        "saldo": float(mutasi.saldo) if mutasi.saldo is not None else None,
        "sumber_sheet": mutasi.sumber_sheet,
        "status_pencocokan": status_pencocokan,
        "transaksi_belanja": serialized_transactions[0] if serialized_transactions else None,
        "transaksi_belanja_list": serialized_transactions,
        "po_list": linked_pos,
        "po_kandidat": po_candidates,
        "kandidat": candidates,
    }


def _supplier_key(transaksi: models.TransaksiBelanja) -> str:
    supplier_name = (
        transaksi.supplier.nama
        if transaksi.supplier else transaksi.supplier_nama
    )
    return " ".join(_match_tokens(supplier_name or ""))


def _auto_match_pairs(unmatched: list, transactions: list) -> list[tuple]:
    transactions_by_key = {}
    for transaksi in transactions:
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

    pairs = _auto_match_pairs(unmatched, transaction_query.all())
    for mutasi, transaksi in pairs:
        db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaksi.id,
        ))
    return len(pairs)


@router.post("/import")
async def import_mutasi(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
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

    try:
        mutasis = parse_mutasi_pdf(content) if extension == "pdf" else parse_mutasi_xlsx(content)
    except (ValueError, OSError, BadZipFile, InvalidFileException) as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    fingerprints = {_fingerprint(mutasi) for mutasi in mutasis}
    existing = {
        fingerprint
        for (fingerprint,) in db.query(models.MutasiKas.fingerprint)
        .filter(models.MutasiKas.fingerprint.in_(fingerprints))
        .all()
    }
    imported_fingerprints = set()
    imported = 0

    for mutasi in mutasis:
        fingerprint = _fingerprint(mutasi)
        if fingerprint in existing or fingerprint in imported_fingerprints:
            continue
        if _update_existing_mutasi_description(db, mutasi, fingerprint):
            existing.add(fingerprint)
            imported_fingerprints.add(fingerprint)
            continue
        db.add(models.MutasiKas(**mutasi, fingerprint=fingerprint))
        imported_fingerprints.add(fingerprint)
        imported += 1

    try:
        db.flush()
        cocok_otomatis = _auto_match_unambiguous(db)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Sebagian mutasi sudah diimpor oleh pengguna lain. Muat ulang halaman lalu coba lagi.",
        ) from error

    return {
        "total_mutasi": len(mutasis),
        "diimpor": imported,
        "duplikat": len(mutasis) - imported,
        "cocok_otomatis": cocok_otomatis,
    }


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
            "saldo_akhir": None,
        })
        if mutasi.jenis == "kredit":
            row["kredit"] += Decimal(str(mutasi.jumlah))
            row["jumlah_kredit"] += 1
        else:
            row["debit"] += Decimal(str(mutasi.jumlah))
            row["jumlah_debit"] += 1
            if (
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
    if status not in (None, "cocok", "belum_cocok", "tidak_cocok", "arus_masuk"):
        raise HTTPException(status_code=400, detail="Filter status tidak valid.")

    query = db.query(models.MutasiKas)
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
    is_matched = or_(
        models.MutasiKas.transaksi_belanja_id.isnot(None),
        has_transaction_link,
        has_po_link,
    )
    if status == "cocok":
        query = query.filter(is_matched)
    elif status == "arus_masuk":
        query = query.filter(models.MutasiKas.jenis == "kredit")
    elif status in ("belum_cocok", "tidak_cocok"):
        query = query.filter(models.MutasiKas.jenis == "debit")
        query = query.filter(~is_matched)
    mutasis = query.order_by(models.MutasiKas.tanggal.desc(), models.MutasiKas.id.desc()).all()

    if not mutasis:
        return []

    mutasi_ids = [mutasi.id for mutasi in mutasis]
    linked_transactions = {}
    transaction_ids = set()
    for mutasi_id, transaksi_id in db.query(
        models.MutasiKasTransaksi.mutasi_kas_id,
        models.MutasiKasTransaksi.transaksi_belanja_id,
    ).filter(
        models.MutasiKasTransaksi.mutasi_kas_id.in_(mutasi_ids)
    ).all():
        linked_transactions.setdefault(mutasi_id, []).append(transaksi_id)
        transaction_ids.add(transaksi_id)
    for mutasi in mutasis:
        if mutasi.transaksi_belanja_id is not None:
            transaction_ids.add(mutasi.transaksi_belanja_id)
            if not linked_transactions.get(mutasi.id):
                linked_transactions[mutasi.id] = [mutasi.transaksi_belanja_id]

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
        if mutasi.jenis == "debit" and not linked_transactions.get(mutasi.id)
    ]
    candidate_transaction_ids = set()
    if candidate_mutasis:
        candidate_start = min(mutasi.tanggal for mutasi in candidate_mutasis) - timedelta(days=9)
        candidate_end = max(mutasi.tanggal for mutasi in candidate_mutasis)
        candidate_transaction_ids = {
            transaction_id
            for (transaction_id,) in db.query(models.TransaksiBelanja.id).filter(
                models.TransaksiBelanja.tanggal_belanja >= candidate_start,
                models.TransaksiBelanja.tanggal_belanja < candidate_end,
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

    result = []
    for mutasi in mutasis:
        candidates = []
        if mutasi.jenis == "debit" and not linked_transactions.get(mutasi.id):
            candidates = _rank_candidates(mutasi, all_transactions)
        po_candidates = []
        if (
            mutasi.jenis == "debit"
            and not linked_transactions.get(mutasi.id)
            and not linked_pos.get(mutasi.id)
            and not _has_relevant_transaction_candidate(candidates)
        ):
            start, end = _week_range(mutasi.tanggal)
            po_candidates = _rank_po_candidates(
                mutasi,
                [po for po in purchase_orders if start <= po.tanggal_po <= end],
                db,
                supplier_data_by_po=supplier_data_by_po,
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
        )
        result.append(serialized)
    return result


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
        models.MutasiKas.id == mutasi_id
    ).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    if mutasi.jenis != "debit":
        raise HTTPException(status_code=400, detail="Arus kas masuk tidak dicocokkan dengan PO.")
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
            if (
                not transaction
                or transaction.receipt_confirmed_at is not None
                or transaction.receipt_status != "pending"
            ):
                raise HTTPException(
                    status_code=409,
                    detail=f"Transaksi estimasi supplier untuk PO {po.nomor_po} tidak tersedia atau sudah dikonfirmasi.",
                )
            debt = db.query(models.HutangSupplier).filter(
                models.HutangSupplier.id == transaction.hutang_id
            ).with_for_update().first()
            if not debt:
                raise HTTPException(
                    status_code=409,
                    detail=f"Hutang estimasi supplier untuk PO {po.nomor_po} tidak ditemukan.",
                )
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
                tanggal_nota=mutasi.tanggal,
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
        outstanding = sum(
            (max(Decimal(str(debt.sisa or 0)), Decimal(0)) for debt in debts if debt),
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
        for transaction, debt in zip(transactions, debts):
            if not debt:
                continue
            payment_amount = min(
                remaining_payment,
                max(Decimal(str(debt.sisa or 0)), Decimal(0)),
            )
            if payment_amount <= 0:
                continue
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
            )
            for transaction in transactions
        ])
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
):
    mutasi = db.query(models.MutasiKas).filter(
        models.MutasiKas.id == mutasi_id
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
    )).distinct().options(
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
    return _rank_candidates(mutasi, transactions, limit=50)


@router.post("/{mutasi_id}/match")
def cocokkan_mutasi(
    mutasi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_finance),
):
    raw_ids = payload.get("transaksi_belanja_ids")
    if raw_ids is None and payload.get("transaksi_belanja_id") is not None:
        raw_ids = [payload["transaksi_belanja_id"]]
    if not isinstance(raw_ids, list) or not raw_ids:
        raise HTTPException(status_code=422, detail="Pilih transaksi belanja yang akan dicocokkan.") from None
    try:
        transaksi_ids = list(dict.fromkeys(int(value) for value in raw_ids))
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Pilihan transaksi belanja tidak valid.") from None

    mutasi = db.query(models.MutasiKas).filter(models.MutasiKas.id == mutasi_id).first()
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

    transactions = (
        db.query(models.TransaksiBelanja)
        .filter(models.TransaksiBelanja.id.in_(transaksi_ids))
        .options(joinedload(models.TransaksiBelanja.supplier))
        .all()
    )
    if len(transactions) != len(transaksi_ids):
        raise HTTPException(status_code=404, detail="Satu atau beberapa transaksi belanja tidak ditemukan.")
    for transaksi in transactions:
        if not _transaction_in_payment_window(mutasi, transaksi):
            raise HTTPException(
                status_code=400,
                detail="Tanggal belanja harus berada dalam 9 hari sebelum tanggal pembayaran.",
            )

    db.add_all([
        models.MutasiKasTransaksi(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaksi.id,
        )
        for transaksi in transactions
    ])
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
    _: models.User = Depends(auth.require_finance),
):
    mutasi = db.query(models.MutasiKas).filter(models.MutasiKas.id == mutasi_id).first()
    if not mutasi:
        raise HTTPException(status_code=404, detail="Mutasi kas tidak ditemukan.")
    has_links = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).first()
    has_po_links = db.query(models.MutasiKasPO.mutasi_kas_id).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).first()
    if mutasi.transaksi_belanja_id is None and not has_links and not has_po_links:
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

    db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi_id
    ).delete(synchronize_session=False)
    db.query(models.MutasiKasPO).filter(
        models.MutasiKasPO.mutasi_kas_id == mutasi_id
    ).delete(synchronize_session=False)

    mutasi.transaksi_belanja_id = None
    db.commit()
    return {"message": "Pencocokan mutasi berhasil dibatalkan."}
