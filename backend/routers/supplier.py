"""Supplier management router - CRUD for vendors/suppliers."""
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from typing import Optional
from decimal import Decimal
import logging
import re
import unicodedata
import models, schemas, auth
from database import get_db
import os, shutil

router = APIRouter()
logger = logging.getLogger(__name__)


def generate_kode_supplier(db: Session) -> str:
    seq = (db.query(func.count(models.Supplier.id)).scalar() or 0) + 1
    while True:
        candidate = f"SUP{seq:04d}"
        exists = db.query(models.Supplier.id).filter(models.Supplier.kode == candidate).first()
        if not exists:
            return candidate
        seq += 1


@router.get("/", response_model=list[schemas.SupplierOut])
def list_supplier(
    is_active: Optional[bool] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin,
        models.UserRole.admin_koperasi, models.UserRole.finance, models.UserRole.akuntan
    )),
):
    q = db.query(models.Supplier)
    if is_active is not None:
        q = q.filter(models.Supplier.is_active == is_active)
    return q.order_by(models.Supplier.nama).all()


@router.get("/{supplier_id}", response_model=schemas.SupplierOut)
def get_supplier(
    supplier_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    supplier = db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan")
    return supplier


@router.post("/", response_model=schemas.SupplierOut)
def create_supplier(
    payload: schemas.SupplierCreate,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin,
        models.UserRole.admin_koperasi, models.UserRole.finance
    )),
):
    nama = payload.nama.strip()
    if not nama:
        raise HTTPException(status_code=400, detail="Nama supplier wajib diisi")

    kode = (payload.kode or "").strip() or generate_kode_supplier(db)
    # Check kode unik
    if db.query(models.Supplier).filter(models.Supplier.kode == kode).first():
        raise HTTPException(status_code=400, detail=f"Kode supplier '{kode}' sudah digunakan")

    data = payload.model_dump()
    data["kode"] = kode
    data["nama"] = nama
    supplier = models.Supplier(**data)
    db.add(supplier)
    db.commit()
    db.refresh(supplier)
    return supplier


@router.put("/{supplier_id}", response_model=schemas.SupplierOut)
def update_supplier(
    supplier_id: int,
    payload: schemas.SupplierUpdate,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    supplier = db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan")

    for field, value in payload.model_dump(exclude_none=True).items():
        setattr(supplier, field, value)
    db.commit()
    db.refresh(supplier)
    return supplier


@router.delete("/{supplier_id}")
def delete_supplier(
    supplier_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    supplier = db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan")

    # Soft delete
    supplier.is_active = False
    db.commit()
    return {"message": "Supplier dinonaktifkan"}


def _normalize_supplier_name(name: str) -> str:
    normalized = unicodedata.normalize("NFKD", name or "")
    ascii_name = normalized.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]", "", ascii_name)


def _supplier_reference_counts(db: Session, supplier_ids: list[int]) -> dict[int, int]:
    counts = {supplier_id: 0 for supplier_id in supplier_ids}
    reference_models = (
        models.DapurItemSupplier,
        models.PODetail,
        models.InvoiceDetail,
        models.HutangSupplier,
        models.Reimbursement,
        models.RekapPembeljanDetail,
        models.TransaksiBelanja,
        models.POSupplierReceipt,
        models.PerubahanHargaLog,
    )
    for model in reference_models:
        rows = (
            db.query(model.supplier_id, func.count(model.id))
            .filter(model.supplier_id.in_(supplier_ids))
            .group_by(model.supplier_id)
            .all()
        )
        for supplier_id, count in rows:
            counts[supplier_id] += count
    return counts


def _supplier_merge_integrity_detail(
    error: IntegrityError,
    db: Session,
    supplier_ids: list[int],
) -> str:
    message = str(error.orig).lower()
    if "uq_dapur_item_supplier_item" in message or "dapur_item_supplier.dapur_id" in message:
        return "Pemetaan item pada dapur yang sama bentrok; pemetaan yang sudah ada dipertahankan."
    if "uq_transaksi_auto_po_supplier" in message or "transaksi_belanja.auto_po_id" in message:
        transactions = db.query(models.TransaksiBelanja).options(
            joinedload(models.TransaksiBelanja.auto_po),
            joinedload(models.TransaksiBelanja.supplier),
        ).filter(
            models.TransaksiBelanja.supplier_id.in_(supplier_ids),
            models.TransaksiBelanja.auto_po_id.isnot(None),
        ).order_by(
            models.TransaksiBelanja.auto_po_id,
            models.TransaksiBelanja.id,
        ).all()
        transactions_by_po = {}
        for transaction in transactions:
            transactions_by_po.setdefault(transaction.auto_po_id, []).append(transaction)
        conflicts = [
            rows for rows in transactions_by_po.values()
            if len(rows) > 1
        ]
        if conflicts:
            descriptions = []
            for rows in conflicts[:5]:
                po = rows[0].auto_po
                po_name = po.nomor_po if po else f"PO ID {rows[0].auto_po_id}"
                purchase_rows = ", ".join(
                    f"{row.nomor_transaksi} (ID {row.id}, {row.supplier.nama if row.supplier else 'supplier tidak diketahui'})"
                    for row in rows
                )
                descriptions.append(f"{po_name}: {purchase_rows}")
            remainder = f" dan {len(conflicts) - 5} PO lainnya" if len(conflicts) > 5 else ""
            return (
                "Transaksi otomatis bentrok pada " + "; ".join(descriptions)
                + remainder + ". Nomor BLJ dan PO di atas menunjukkan data yang perlu diperiksa."
            )
        return "Ada konflik transaksi otomatis PO/supplier, tetapi pasangan transaksinya tidak ditemukan setelah rollback. Periksa log server."
    return "Database menolak penggabungan karena konflik data terkait. Penyebab teknis sudah dicatat di log server."


def _merge_automatic_purchase(
    db: Session,
    source_transaction: models.TransaksiBelanja,
    target_transaction: models.TransaksiBelanja,
    target_supplier: models.Supplier,
) -> None:
    source_total = Decimal(str(source_transaction.total or 0))
    target_total = Decimal(str(target_transaction.total or 0))
    target_transaction.total = target_total + source_total
    target_transaction.supplier_nama = target_supplier.nama
    if not target_transaction.nomor_nota_supplier:
        target_transaction.nomor_nota_supplier = source_transaction.nomor_nota_supplier
    elif source_transaction.nomor_nota_supplier:
        note = f"Nota tambahan yang digabung: {source_transaction.nomor_nota_supplier}"
        target_transaction.catatan = "\n".join(
            value for value in (target_transaction.catatan, note) if value
        )
    transaction_note = (
        f"Transaksi {source_transaction.nomor_transaksi} digabung "
        f"ke {target_transaction.nomor_transaksi}."
    )
    if source_transaction.catatan:
        transaction_note = f"{transaction_note} {source_transaction.catatan}"
    target_transaction.catatan = "\n".join(
        value for value in (target_transaction.catatan, transaction_note) if value
    )

    transaction_statuses = {target_transaction.status, source_transaction.status}
    receipt_statuses = {
        target_transaction.receipt_status or "pending",
        source_transaction.receipt_status or "pending",
    }
    target_transaction.receipt_status = (
        "confirmed" if receipt_statuses == {"confirmed"}
        else "partial" if receipt_statuses != {"pending"}
        else "pending"
    )
    timestamps = [
        value for value in (
            target_transaction.receipt_confirmed_at,
            source_transaction.receipt_confirmed_at,
        ) if value
    ]
    if timestamps:
        target_transaction.receipt_confirmed_at = min(timestamps)
    finalized_timestamps = [
        value for value in (
            target_transaction.receipt_finalized_at,
            source_transaction.receipt_finalized_at,
        ) if value
    ]
    target_transaction.receipt_finalized_at = (
        max(finalized_timestamps)
        if target_transaction.receipt_status == "confirmed" and finalized_timestamps
        else None
    )

    db.query(models.TransaksiBelanjDetail).filter(
        models.TransaksiBelanjDetail.transaksi_id == source_transaction.id
    ).update(
        {models.TransaksiBelanjDetail.transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.transaksi_id == source_transaction.id
    ).update(
        {models.POSupplierReceipt.transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.PerubahanHargaLog).filter(
        models.PerubahanHargaLog.sumber_transaksi_id == source_transaction.id
    ).update(
        {models.PerubahanHargaLog.sumber_transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.MutasiKas).filter(
        models.MutasiKas.transaksi_belanja_id == source_transaction.id
    ).update(
        {models.MutasiKas.transaksi_belanja_id: target_transaction.id},
        synchronize_session=False,
    )
    source_cash_links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.transaksi_belanja_id == source_transaction.id
    ).all()
    for cash_link in source_cash_links:
        target_cash_link = db.query(models.MutasiKasTransaksi).filter(
            models.MutasiKasTransaksi.mutasi_kas_id == cash_link.mutasi_kas_id,
            models.MutasiKasTransaksi.transaksi_belanja_id == target_transaction.id,
        ).first()
        if target_cash_link:
            db.delete(cash_link)
        else:
            cash_link.transaksi_belanja_id = target_transaction.id

    debt_ids = {
        debt_id for debt_id in (
            target_transaction.hutang_id,
            source_transaction.hutang_id,
        ) if debt_id is not None
    }
    if debt_ids:
        debts = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id.in_(debt_ids)
        ).all()
        if len(debts) != len(debt_ids):
            raise HTTPException(
                status_code=409,
                detail="Ada transaksi dengan data hutang yang tidak ditemukan; penggabungan dibatalkan.",
            )
        keeper = next(
            (debt for debt in debts if debt.id == target_transaction.hutang_id),
            debts[0],
        )
        if len(debts) > 1:
            keeper.jumlah = sum(
                (Decimal(str(debt.jumlah or 0)) for debt in debts),
                Decimal(0),
            )
            keeper.jumlah_terbayar = sum(
                (Decimal(str(debt.jumlah_terbayar or 0)) for debt in debts),
                Decimal(0),
            )
            keeper.sisa = sum(
                (Decimal(str(debt.sisa or 0)) for debt in debts),
                Decimal(0),
            )
            for debt in debts:
                if debt.id == keeper.id:
                    continue
                db.query(models.PembayaranHutang).filter(
                    models.PembayaranHutang.hutang_id == debt.id
                ).update(
                    {models.PembayaranHutang.hutang_id: keeper.id},
                    synchronize_session=False,
                )
                db.query(models.TransaksiBelanja).filter(
                    models.TransaksiBelanja.hutang_id == debt.id
                ).update(
                    {models.TransaksiBelanja.hutang_id: keeper.id},
                    synchronize_session=False,
                )
                db.delete(debt)
            db.flush()
        target_transaction.hutang_id = keeper.id
        keeper.supplier_id = target_supplier.id
        if keeper.sisa <= 0 and keeper.jumlah > 0:
            keeper.status = models.HutangStatus.lunas
        elif keeper.jumlah_terbayar > 0:
            keeper.status = models.HutangStatus.sebagian
        else:
            keeper.status = models.HutangStatus.belum_lunas
        target_transaction.status = (
            models.BelanjaStatus.lunas if keeper.status == models.HutangStatus.lunas
            else models.BelanjaStatus.sebagian
            if keeper.status == models.HutangStatus.sebagian
            else models.BelanjaStatus.draft
        )
    elif transaction_statuses == {models.BelanjaStatus.lunas}:
        target_transaction.status = models.BelanjaStatus.lunas
    elif models.BelanjaStatus.sebagian in transaction_statuses:
        target_transaction.status = models.BelanjaStatus.sebagian
    else:
        target_transaction.status = models.BelanjaStatus.draft

    db.delete(source_transaction)


def _merge_supplier_records(
    source_supplier_id: int,
    target_supplier_id: int,
    db: Session,
) -> dict:
    if source_supplier_id == target_supplier_id:
        raise HTTPException(status_code=400, detail="Pilih dua supplier yang berbeda.")

    source = db.query(models.Supplier).filter(
        models.Supplier.id == source_supplier_id
    ).with_for_update().first()
    target = db.query(models.Supplier).filter(
        models.Supplier.id == target_supplier_id
    ).with_for_update().first()
    if not source or not target:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan.")
    if not target.is_active:
        raise HTTPException(status_code=400, detail="Supplier utama harus berstatus aktif.")

    for field in ("alamat", "kontak", "email", "kategori", "rekening", "nama_bank"):
        if not getattr(target, field) and getattr(source, field):
            setattr(target, field, getattr(source, field))
    if not target.terms_pembayaran and source.terms_pembayaran:
        target.terms_pembayaran = source.terms_pembayaran

    try:
        source_transactions = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.supplier_id == source.id,
            models.TransaksiBelanja.auto_po_id.isnot(None),
        ).all()
        source_transactions_by_po = {}
        for transaction in source_transactions:
            source_transactions_by_po.setdefault(transaction.auto_po_id, []).append(transaction)
        already_merged_transaction_ids = set()
        for po_id, source_rows in source_transactions_by_po.items():
            target_rows = db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.auto_po_id == po_id,
                models.TransaksiBelanja.supplier_id == target.id,
            ).order_by(models.TransaksiBelanja.id).all()
            if target_rows:
                keeper = target_rows[0]
                for duplicate in target_rows[1:]:
                    _merge_automatic_purchase(db, duplicate, keeper, target)
                    already_merged_transaction_ids.add(duplicate.id)
            elif len(source_rows) > 1:
                keeper = source_rows[0]
                keeper.supplier_id = target.id
                keeper.supplier_nama = target.nama
                for duplicate in source_rows[1:]:
                    _merge_automatic_purchase(db, duplicate, keeper, target)
                    already_merged_transaction_ids.add(duplicate.id)
                already_merged_transaction_ids.add(keeper.id)

        for source_transaction in source_transactions:
            if source_transaction.id in already_merged_transaction_ids:
                continue
            target_transaction = db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.auto_po_id == source_transaction.auto_po_id,
                models.TransaksiBelanja.supplier_id == target.id,
            ).first()
            if target_transaction:
                _merge_automatic_purchase(
                    db,
                    source_transaction,
                    target_transaction,
                    target,
                )

        source_mappings = db.query(models.DapurItemSupplier).filter(
            models.DapurItemSupplier.supplier_id == source.id
        ).all()
        for mapping in source_mappings:
            conflicting_mapping = db.query(models.DapurItemSupplier.id).filter(
                models.DapurItemSupplier.dapur_id == mapping.dapur_id,
                models.DapurItemSupplier.item_id == mapping.item_id,
                models.DapurItemSupplier.id != mapping.id,
            ).first()
            if conflicting_mapping:
                # Preserve the existing assignment when legacy data has duplicate
                # mappings for the same dapur/item pair.
                db.delete(mapping)
            else:
                mapping.supplier_id = target.id

        supplier_references = (
            models.PODetail,
            models.InvoiceDetail,
            models.HutangSupplier,
            models.Reimbursement,
            models.RekapPembeljanDetail,
            models.TransaksiBelanja,
            models.POSupplierReceipt,
            models.PerubahanHargaLog,
        )
        for model in supplier_references:
            db.query(model).filter(
                model.supplier_id == source.id
            ).update({model.supplier_id: target.id}, synchronize_session=False)
        db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.supplier_id == target.id
        ).update(
            {models.TransaksiBelanja.supplier_nama: target.nama},
            synchronize_session=False,
        )

        source.is_active = False
    except IntegrityError as exc:
        logger.exception(
            "Supplier merge hit a related-data integrity conflict "
            "(source_id=%s, target_id=%s)",
            source_supplier_id,
            target_supplier_id,
        )
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=_supplier_merge_integrity_detail(
                exc,
                db,
                [source_supplier_id, target_supplier_id],
            ),
        ) from exc

    return {
        "message": "Supplier berhasil digabung.",
        "source_supplier_id": source.id,
        "target_supplier_id": target.id,
        "target_supplier_nama": target.nama,
    }


@router.post("/{source_supplier_id}/merge")
def merge_supplier(
    source_supplier_id: int,
    payload: schemas.SupplierMergeRequest,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    try:
        result = _merge_supplier_records(
            source_supplier_id, payload.target_supplier_id, db
        )
        db.commit()
        return result
    except HTTPException:
        db.rollback()
        raise


@router.post("/merge-duplicates")
def merge_duplicate_suppliers(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    suppliers = (
        db.query(models.Supplier)
        .filter(models.Supplier.is_active.is_(True))
        .order_by(models.Supplier.id)
        .with_for_update()
        .all()
    )
    grouped = {}
    for supplier in suppliers:
        normalized_name = _normalize_supplier_name(supplier.nama)
        if normalized_name:
            grouped.setdefault(normalized_name, []).append(supplier)
    duplicate_groups = [group for group in grouped.values() if len(group) > 1]
    if not duplicate_groups:
        return {"message": "Tidak ada supplier dengan nama duplikat.", "merged_count": 0, "groups": []}

    all_supplier_ids = [supplier.id for group in duplicate_groups for supplier in group]
    reference_counts = _supplier_reference_counts(db, all_supplier_ids)
    merged_groups = []
    try:
        for group in duplicate_groups:
            target = max(
                group,
                key=lambda supplier: (
                    reference_counts[supplier.id],
                    sum(bool(getattr(supplier, field)) for field in (
                        "alamat", "kontak", "email", "kategori", "rekening", "nama_bank",
                    )),
                    -supplier.id,
                ),
            )
            sources = sorted(
                (supplier for supplier in group if supplier.id != target.id),
                key=lambda supplier: (-reference_counts[supplier.id], supplier.id),
            )
            for source in sources:
                _merge_supplier_records(source.id, target.id, db)
            merged_groups.append({
                "nama": target.nama,
                "kode_supplier_utama": target.kode,
                "supplier_digabung": [source.kode for source in sources],
            })
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        logger.exception("Bulk supplier merge failed during commit")
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail=_supplier_merge_integrity_detail(exc, db, all_supplier_ids),
        ) from exc

    return {
        "message": "Supplier duplikat berhasil digabung.",
        "merged_count": sum(len(group["supplier_digabung"]) for group in merged_groups),
        "groups": merged_groups,
    }


@router.get("/{supplier_id}/hutang-summary")
def supplier_hutang_summary(
    supplier_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin,
        models.UserRole.finance,
    )),
):
    """
    Ringkasan hutang supplier + daftar transaksi belanja yang terkait.
    Digunakan di halaman status pembayaran supplier.
    """
    supplier = db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan")

    hutang_list = (
        db.query(models.HutangSupplier)
        .options(joinedload(models.HutangSupplier.pembayaran_list))
        .filter(models.HutangSupplier.supplier_id == supplier_id)
        .order_by(models.HutangSupplier.tanggal.desc())
        .all()
    )

    total_hutang = sum(float(h.jumlah or 0) for h in hutang_list)
    total_terbayar = sum(float(h.jumlah_terbayar or 0) for h in hutang_list)
    total_sisa = sum(float(h.sisa or 0) for h in hutang_list)
    has_hutang = any(h.status != models.HutangStatus.lunas for h in hutang_list)

    return {
        "supplier": {
            "id": supplier.id,
            "nama": supplier.nama,
            "kode": supplier.kode,
            "rekening": supplier.rekening,
            "nama_bank": supplier.nama_bank,
            "kontak": supplier.kontak,
        },
        "has_hutang": has_hutang,
        "total_hutang": total_hutang,
        "total_terbayar": total_terbayar,
        "total_sisa": total_sisa,
        "hutang_list": [
            {
                "id": h.id,
                "nomor_hutang": h.nomor_hutang,
                "tanggal": str(h.tanggal),
                "jatuh_tempo": str(h.jatuh_tempo) if h.jatuh_tempo else None,
                "jumlah": float(h.jumlah or 0),
                "jumlah_terbayar": float(h.jumlah_terbayar or 0),
                "sisa": float(h.sisa or 0),
                "status": h.status.value,
                "deskripsi": h.deskripsi,
                "pembayaran_list": [
                    {
                        "id": p.id,
                        "tanggal_bayar": str(p.tanggal_bayar),
                        "jumlah_bayar": float(p.jumlah_bayar or 0),
                        "metode": p.metode,
                        "referensi": p.referensi,
                        "bukti_bayar_path": p.bukti_bayar_path,
                    }
                    for p in h.pembayaran_list
                ],
            }
            for h in hutang_list
        ],
    }



@router.post("/import-excel")
async def import_supplier_excel(
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    """
    Import data supplier dari file Excel (.xlsx/.xls).
    Kolom yang dikenali: Nama, Kode, Alamat, Kontak/Telepon/HP, Email,
    Kategori, Terms/JatuhTempo, Rekening/No Rekening, Bank/Nama Bank.
    Baris yang sudah ada (berdasarkan nama) akan di-skip.
    """
    if not file.filename.endswith((".xlsx", ".xls")):
        raise HTTPException(400, detail="Hanya file Excel (.xlsx/.xls) yang diterima")

    import tempfile, os
    content = await file.read()
    with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
        tmp.write(content)
        tmp_path = tmp.name

    try:
        import openpyxl
        wb = openpyxl.load_workbook(tmp_path, data_only=True)

        added = 0
        skipped = 0
        errors = []

        for sheet_name in wb.sheetnames:
            ws = wb[sheet_name]
            rows = list(ws.iter_rows(values_only=True))
            if not rows:
                continue

            # Cari baris header
            header_row_idx = None
            headers = []
            for i, row in enumerate(rows[:10]):
                row_lower = [str(c).lower().strip() if c else "" for c in row]
                if any("nama" in c or "supplier" in c or "vendor" in c for c in row_lower):
                    header_row_idx = i
                    headers = row_lower
                    break

            if header_row_idx is None:
                continue

            # Map kolom
            col_map = {}
            for j, h in enumerate(headers):
                if "nama" in h and "bank" not in h:
                    col_map.setdefault("nama", j)
                elif "kode" in h:
                    col_map["kode"] = j
                elif "alamat" in h:
                    col_map["alamat"] = j
                elif any(k in h for k in ["kontak", "telp", "telepon", "hp", "phone"]):
                    col_map["kontak"] = j
                elif "email" in h:
                    col_map["email"] = j
                elif "kategori" in h or "jenis" in h:
                    col_map["kategori"] = j
                elif any(k in h for k in ["terms", "jatuh", "tempo"]):
                    col_map["terms_pembayaran"] = j
                elif "rekening" in h or "no rek" in h or "account" in h:
                    col_map["rekening"] = j
                elif "bank" in h:
                    col_map["nama_bank"] = j

            if "nama" not in col_map:
                continue

            # Pre-fetch existing suppliers to avoid N+1 queries
            existing_suppliers = db.query(models.Supplier.nama).all()
            existing_names = {s.nama.lower() for s in existing_suppliers}
            
            # Prepare code generator
            current_count = db.query(func.count(models.Supplier.id)).scalar()
            
            for row in rows[header_row_idx + 1:]:
                if not row or not row[col_map["nama"]]:
                    continue

                nama = str(row[col_map["nama"]]).strip()
                if not nama or nama.lower() in ("nama", "supplier", "vendor", "none", ""):
                    continue

                # Cek sudah ada berdasarkan nama di set memory
                if nama.lower() in existing_names:
                    skipped += 1
                    continue

                try:
                    if "kode" in col_map and row[col_map["kode"]]:
                        kode = str(row[col_map["kode"]]).strip()
                    else:
                        current_count += 1
                        kode = f"SUP{current_count:04d}"

                    terms = 0
                    if "terms_pembayaran" in col_map and row[col_map["terms_pembayaran"]]:
                        try:
                            terms = int(float(str(row[col_map["terms_pembayaran"]]).strip()))
                        except Exception:
                            terms = 0

                    supplier = models.Supplier(
                        kode=kode,
                        nama=nama,
                        alamat=str(row[col_map["alamat"]]).strip() if "alamat" in col_map and row[col_map["alamat"]] else None,
                        kontak=str(row[col_map["kontak"]]).strip() if "kontak" in col_map and row[col_map["kontak"]] else None,
                        email=str(row[col_map["email"]]).strip() if "email" in col_map and row[col_map["email"]] else None,
                        kategori=str(row[col_map["kategori"]]).strip() if "kategori" in col_map and row[col_map["kategori"]] else None,
                        terms_pembayaran=terms,
                        rekening=str(row[col_map["rekening"]]).strip() if "rekening" in col_map and row[col_map["rekening"]] else None,
                        nama_bank=str(row[col_map["nama_bank"]]).strip() if "nama_bank" in col_map and row[col_map["nama_bank"]] else None,
                        is_active=True,
                    )
                    db.add(supplier)
                    db.flush()
                    added += 1
                except Exception as e:
                    errors.append(f"Baris '{nama}': {str(e)}")

        db.commit()
        return {
            "status": "berhasil",
            "ditambahkan": added,
            "dilewati": skipped,
            "errors": errors[:10],
        }
    except Exception as e:
        raise HTTPException(500, detail=f"Gagal membaca Excel: {str(e)}")
    finally:
        os.unlink(tmp_path)
