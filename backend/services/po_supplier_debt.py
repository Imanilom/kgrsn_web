import re
import unicodedata
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

import models


def _supplier_key(value):
    normalized = unicodedata.normalize("NFKD", value or "")
    return re.sub(r"[^a-z0-9]", "", normalized.encode("ascii", "ignore").decode("ascii").lower())


def _resolve_item_id(db: Session, detail: models.PODetail):
    if detail.item_id:
        return detail.item_id
    item_key = _supplier_key(detail.nama_item_raw)
    if not item_key:
        return None
    matching_items = [
        item for item in db.query(models.MasterItem).filter(
            models.MasterItem.is_active.is_(True)
        ).all()
        if _supplier_key(item.nama_item) == item_key
    ]
    return matching_items[0].id if len(matching_items) == 1 else None


def recommend_suppliers_for_items(
    db: Session,
    dapur_id: int,
    item_ids,
    tanggal_po: Optional[date] = None,
):
    item_ids = set(item_ids)
    if not item_ids:
        return {}

    actual_purchase_filter = (
        (models.TransaksiBelanja.auto_po_id.is_(None))
        | (models.TransaksiBelanja.receipt_confirmed_at.isnot(None))
    )
    active_po_statuses = (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    )
    history_rows = []
    planned_query = db.query(
        models.TransaksiBelanjDetail.item_id,
        models.TransaksiBelanja.tanggal_belanja,
        models.TransaksiBelanja.id,
        models.Supplier.id,
        models.Supplier.nama,
    ).select_from(models.TransaksiBelanjDetail).join(
        models.BelanjaPOAlokasi,
        models.BelanjaPOAlokasi.detail_id == models.TransaksiBelanjDetail.id,
    ).join(
        models.PODetail,
        models.PODetail.id == models.BelanjaPOAlokasi.po_detail_id,
    ).join(
        models.PurchaseOrder,
        models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).join(
        models.Supplier,
        models.Supplier.id == models.TransaksiBelanja.supplier_id,
    ).filter(
        models.PurchaseOrder.dapur_id == dapur_id,
        models.PurchaseOrder.status.in_(active_po_statuses),
        models.PODetail.po_id == models.BelanjaPOAlokasi.po_id,
        models.TransaksiBelanjDetail.item_id.in_(item_ids),
        models.BelanjaPOAlokasi.qty_alokasi > 0,
        models.Supplier.is_active.is_(True),
        actual_purchase_filter,
    )
    extra_query = db.query(
        models.TransaksiBelanjDetail.item_id,
        models.TransaksiBelanja.tanggal_belanja,
        models.TransaksiBelanja.id,
        models.Supplier.id,
        models.Supplier.nama,
    ).select_from(models.TransaksiBelanjDetail).join(
        models.BelanjaPOTambahan,
        models.BelanjaPOTambahan.detail_id == models.TransaksiBelanjDetail.id,
    ).join(
        models.PurchaseOrder,
        models.PurchaseOrder.id == models.BelanjaPOTambahan.po_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).join(
        models.Supplier,
        models.Supplier.id == models.TransaksiBelanja.supplier_id,
    ).filter(
        models.PurchaseOrder.dapur_id == dapur_id,
        models.PurchaseOrder.status.in_(active_po_statuses),
        models.TransaksiBelanjDetail.item_id.in_(item_ids),
        models.BelanjaPOTambahan.qty_alokasi > 0,
        models.Supplier.is_active.is_(True),
        actual_purchase_filter,
    )
    if tanggal_po:
        planned_query = planned_query.filter(
            models.TransaksiBelanja.tanggal_belanja <= tanggal_po
        )
        extra_query = extra_query.filter(
            models.TransaksiBelanja.tanggal_belanja <= tanggal_po
        )
    history_rows.extend(planned_query.all())
    history_rows.extend(extra_query.all())

    latest_by_item = {}
    for item_id, transaction_date, transaction_id, supplier_id, supplier_name in history_rows:
        current = latest_by_item.get(item_id)
        if current is None or (transaction_date, transaction_id) > (
            current["tanggal_belanja"],
            current["transaction_id"],
        ):
            latest_by_item[item_id] = {
                "supplier_id": supplier_id,
                "supplier_nama": supplier_name,
                "tanggal_belanja": transaction_date,
                "source": "histori_transaksi_terakhir",
                "transaction_id": transaction_id,
            }

    missing_item_ids = item_ids - latest_by_item.keys()
    if missing_item_ids:
        mappings = db.query(
            models.DapurItemSupplier.item_id,
            models.Supplier.id,
            models.Supplier.nama,
        ).join(
            models.Supplier,
            models.Supplier.id == models.DapurItemSupplier.supplier_id,
        ).filter(
            models.DapurItemSupplier.dapur_id == dapur_id,
            models.DapurItemSupplier.item_id.in_(missing_item_ids),
            models.Supplier.is_active.is_(True),
        ).all()
        for item_id, supplier_id, supplier_name in mappings:
            latest_by_item[item_id] = {
                "supplier_id": supplier_id,
                "supplier_nama": supplier_name,
                "tanggal_belanja": None,
                "source": "pemetaan_dapur",
            }

    return {
        item_id: {key: value for key, value in recommendation.items() if key != "transaction_id"}
        for item_id, recommendation in latest_by_item.items()
    }


def resolve_supplier_for_po_detail(db: Session, detail: models.PODetail, dapur_id: int):
    if detail.supplier_id:
        selected_supplier = db.query(models.Supplier).filter(
            models.Supplier.id == detail.supplier_id,
            models.Supplier.is_active.is_(True),
        ).first()
        if selected_supplier:
            return selected_supplier

    item_id = _resolve_item_id(db, detail)
    if not item_id:
        return None

    mapping = (
        db.query(models.DapurItemSupplier)
        .join(models.Supplier, models.Supplier.id == models.DapurItemSupplier.supplier_id)
        .filter(
            models.DapurItemSupplier.dapur_id == dapur_id,
            models.DapurItemSupplier.item_id == item_id,
        )
        .first()
    )
    if mapping and mapping.supplier.is_active:
        return mapping.supplier

    recommendation = recommend_suppliers_for_items(db, dapur_id, {item_id}).get(item_id)
    if not recommendation:
        return None
    return db.query(models.Supplier).filter(
        models.Supplier.id == recommendation["supplier_id"],
        models.Supplier.is_active.is_(True),
    ).first()

def _po_detail_supplier_map(db: Session, po: models.PurchaseOrder, required_detail_ids=None):
    supplier_by_detail = {}
    unresolved = []
    for detail in po.details:
        if required_detail_ids is not None and detail.id not in required_detail_ids:
            continue
        supplier = resolve_supplier_for_po_detail(db, detail, po.dapur_id)
        if supplier:
            supplier_by_detail[detail.id] = supplier
        else:
            unresolved.append({
                "po_detail_id": detail.id,
                "item_id": _resolve_item_id(db, detail),
                "nama_item": detail.nama_item_raw or (detail.item.nama_item if detail.item else "Item PO"),
            })
    return supplier_by_detail, unresolved


def set_dapur_item_supplier(db: Session, po: models.PurchaseOrder, po_detail_id: int, supplier_id: int, user_id: int):
    detail = db.query(models.PODetail).filter(
        models.PODetail.id == po_detail_id,
        models.PODetail.po_id == po.id,
    ).first()
    if not detail:
        raise ValueError("Detail item tidak ditemukan pada PO ini.")
    item_id = _resolve_item_id(db, detail)
    if not item_id:
        raise ValueError("Item PO belum cocok dengan satu item Master Item; petakan item terlebih dahulu.")
    supplier = db.query(models.Supplier).filter(
        models.Supplier.id == supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not supplier:
        raise ValueError("Supplier tidak ditemukan atau tidak aktif.")

    detail.item_id = item_id
    detail.supplier_id = supplier.id
    mapping = db.query(models.DapurItemSupplier).filter(
        models.DapurItemSupplier.dapur_id == po.dapur_id,
        models.DapurItemSupplier.item_id == item_id,
    ).first()
    if mapping:
        mapping.supplier_id = supplier.id
        mapping.updated_by = user_id
    else:
        mapping = models.DapurItemSupplier(
            dapur_id=po.dapur_id,
            item_id=item_id,
            supplier_id=supplier.id,
            updated_by=user_id,
        )
        db.add(mapping)
    db.flush()
    return mapping


def create_provisional_supplier_purchases(
    db: Session,
    po: models.PurchaseOrder,
    user_id: int,
):
    remaining_by_detail = {}
    for detail in po.details:
        allocated = db.query(
            func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
        ).filter(models.BelanjaPOAlokasi.po_detail_id == detail.id).scalar()
        remaining_by_detail[detail.id] = (
            Decimal(str(detail.qty or 0)) - Decimal(str(allocated or 0))
        )
    required_detail_ids = {
        detail_id for detail_id, remaining in remaining_by_detail.items()
        if remaining > 0
    }
    supplier_by_detail, unresolved = _po_detail_supplier_map(db, po, required_detail_ids)
    if unresolved:
        return unresolved

    grouped_details = defaultdict(list)
    for detail in po.details:
        remaining_qty = remaining_by_detail[detail.id]
        if remaining_qty <= 0:
            continue
        supplier = supplier_by_detail[detail.id]
        item_id = _resolve_item_id(db, detail)
        price = Decimal(str(detail.harga_satuan or 0))
        if price <= 0 and item_id:
            master_price = (
                db.query(models.MasterHarga)
                .filter(
                    models.MasterHarga.item_id == item_id,
                    models.MasterHarga.berlaku_sampai.is_(None),
                )
                .order_by(models.MasterHarga.berlaku_dari.desc(), models.MasterHarga.id.desc())
                .first()
            )
            price = Decimal(str(master_price.harga_beli or 0)) if master_price else Decimal(0)
        if price <= 0:
            return [{
                "po_detail_id": detail.id,
                "nama_item": detail.nama_item_raw or (detail.item.nama_item if detail.item else "Item PO"),
                "alasan": "Harga beli belum tersedia",
            }]
        grouped_details[supplier.id].append((detail, remaining_qty, price))

    from routers.belanja import _nomor_hutang, _nomor_transaksi

    for supplier_id, rows in grouped_details.items():
        existing = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == po.id,
            models.TransaksiBelanja.supplier_id == supplier_id,
        ).first()
        if existing:
            continue

        supplier = db.query(models.Supplier).filter(models.Supplier.id == supplier_id).first()
        total = sum((qty * price for _, qty, price in rows), Decimal(0))
        transaction = models.TransaksiBelanja(
            nomor_transaksi=_nomor_transaksi(db),
            tanggal_belanja=po.tanggal_po,
            supplier_id=supplier_id,
            supplier_nama=supplier.nama,
            total=total,
            status=models.BelanjaStatus.draft,
            catatan=f"Estimasi otomatis dari PO {po.nomor_po}; perlu konfirmasi nota supplier.",
            auto_po_id=po.id,
            created_by=user_id,
        )
        db.add(transaction)
        db.flush()

        for detail, qty, price in rows:
            subtotal = qty * price
            transaction_detail = models.TransaksiBelanjDetail(
                transaksi_id=transaction.id,
                item_id=item_id,
                nama_item=detail.nama_item_raw or (detail.item.nama_item if detail.item else "Item PO"),
                satuan=detail.satuan,
                qty_beli=qty,
                harga_satuan=price,
                subtotal=subtotal,
            )
            db.add(transaction_detail)
            db.flush()
            db.add(models.BelanjaPOAlokasi(
                detail_id=transaction_detail.id,
                po_id=po.id,
                po_detail_id=detail.id,
                qty_alokasi=qty,
                harga_satuan=price,
                subtotal=subtotal,
            ))

        terms = max(int(supplier.terms_pembayaran or 0), 0)
        debt = models.HutangSupplier(
            nomor_hutang=_nomor_hutang(db),
            supplier_id=supplier_id,
            po_id=po.id,
            tanggal=po.tanggal_po,
            jatuh_tempo=po.tanggal_po + timedelta(days=terms),
            jumlah=total,
            jumlah_terbayar=Decimal(0),
            sisa=total,
            deskripsi=f"Estimasi hutang otomatis dari PO {po.nomor_po}",
            created_by=user_id,
        )
        db.add(debt)
        db.flush()
        transaction.hutang_id = debt.id

    return []


def get_po_supplier_receipt_status(db: Session, po: models.PurchaseOrder):
    required_detail_ids = set()
    for detail in po.details:
        allocated = db.query(
            func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
        ).filter(models.BelanjaPOAlokasi.po_detail_id == detail.id).scalar()
        if Decimal(str(allocated or 0)) < Decimal(str(detail.qty or 0)):
            required_detail_ids.add(detail.id)
    _, unresolved = _po_detail_supplier_map(db, po, required_detail_ids)
    transactions = (
        db.query(models.TransaksiBelanja)
        .filter(models.TransaksiBelanja.auto_po_id == po.id)
        .order_by(models.TransaksiBelanja.supplier_id)
        .all()
    )
    result = []
    for transaction in transactions:
        details = []
        for detail in transaction.details:
            allocation = next((row for row in detail.alokasi if row.po_id == po.id), None)
            details.append({
                "po_detail_id": allocation.po_detail_id if allocation else None,
                "nama_item": detail.nama_item,
                "satuan": detail.satuan,
                "qty": float(detail.qty_beli or 0),
                "harga_satuan": float(detail.harga_satuan or 0),
            })
        result.append({
            "supplier_id": transaction.supplier_id,
            "supplier_nama": transaction.supplier.nama if transaction.supplier else transaction.supplier_nama,
            "transaksi_id": transaction.id,
            "hutang_id": transaction.hutang_id,
            "total": float(transaction.total or 0),
            "nomor_nota": transaction.nomor_nota_supplier,
            "confirmed_at": transaction.receipt_confirmed_at.isoformat() if transaction.receipt_confirmed_at else None,
            "details": details,
        })
    return {"suppliers": result, "unresolved": unresolved}


def confirm_po_supplier_receipt(
    db: Session,
    po: models.PurchaseOrder,
    payload,
    user_id: int,
):
    transaction = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == po.id,
        models.TransaksiBelanja.supplier_id == payload.supplier_id,
    ).first()
    if not transaction:
        raise ValueError("Transaksi estimasi untuk supplier ini tidak ditemukan.")
    if transaction.receipt_confirmed_at:
        raise ValueError("Nota supplier untuk PO ini sudah dikonfirmasi.")
    if not transaction.hutang_id:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")

    expected_detail_ids = {
        allocation.po_detail_id
        for detail in transaction.details
        for allocation in detail.alokasi
        if allocation.po_id == po.id
    }
    supplier_by_detail, unresolved = _po_detail_supplier_map(db, po, expected_detail_ids)
    if unresolved:
        raise ValueError("Supplier item belum dapat dipastikan; lengkapi supplier di Master Harga terlebih dahulu.")

    received_detail_ids = [
        row.po_detail_id for row in payload.details if row.po_detail_id is not None
    ]
    if len(received_detail_ids) != len(set(received_detail_ids)):
        raise ValueError("Baris PO pada nota supplier tidak boleh dicatat lebih dari sekali.")
    if set(received_detail_ids) != expected_detail_ids:
        raise ValueError("Konfirmasi harus memuat semua item PO untuk supplier ini; isi qty 0 jika tidak diterima.")

    po_details = {detail.id: detail for detail in po.details}
    for row in payload.details:
        if row.po_detail_id is not None:
            detail = po_details.get(row.po_detail_id)
            if not detail or supplier_by_detail[detail.id].id != payload.supplier_id:
                raise ValueError("Item PO tidak sesuai dengan supplier yang dipilih.")
        elif row.qty_diterima > 0 and not (row.nama_item or "").strip():
            raise ValueError("Nama item tambahan pada nota wajib diisi.")

    debt = db.query(models.HutangSupplier).filter(
        models.HutangSupplier.id == transaction.hutang_id
    ).first()
    if not debt:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")

    for detail in list(transaction.details):
        db.delete(detail)
    db.flush()

    new_total = sum(
        (row.qty_diterima * row.harga_satuan for row in payload.details),
        Decimal(0),
    )
    paid = Decimal(str(debt.jumlah_terbayar or 0))
    if new_total < paid:
        raise ValueError(
            "Nilai nota aktual lebih kecil dari pembayaran yang sudah tercatat; perlu penanganan kelebihan bayar."
        )

    for row in payload.details:
        qty = row.qty_diterima
        if qty <= 0:
            continue
        po_detail = po_details.get(row.po_detail_id) if row.po_detail_id is not None else None
        item_id = row.item_id or (_resolve_item_id(db, po_detail) if po_detail else None)
        nama_item = (
            row.nama_item.strip() if row.po_detail_id is None
            else (po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else row.nama_item or "Item PO"))
        )
        detail = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            item_id=item_id,
            nama_item=nama_item,
            satuan=row.satuan or (po_detail.satuan if po_detail else None),
            qty_beli=qty,
            harga_satuan=row.harga_satuan,
            subtotal=qty * row.harga_satuan,
        )
        db.add(detail)
        db.flush()

        if po_detail:
            other_allocated = db.query(
                func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
            ).join(models.TransaksiBelanjDetail).filter(
                models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
                models.TransaksiBelanjDetail.transaksi_id != transaction.id,
            ).scalar()
            remaining_planned = max(
                Decimal(str(po_detail.qty or 0)) - Decimal(str(other_allocated or 0)),
                Decimal(0),
            )
            planned_qty = min(qty, remaining_planned)
            if planned_qty > 0:
                db.add(models.BelanjaPOAlokasi(
                    detail_id=detail.id,
                    po_id=po.id,
                    po_detail_id=po_detail.id,
                    qty_alokasi=planned_qty,
                    harga_satuan=row.harga_satuan,
                    subtotal=planned_qty * row.harga_satuan,
                ))
            extra_qty = qty - planned_qty
        else:
            extra_qty = qty

        if extra_qty > 0:
            db.add(models.BelanjaPOTambahan(
                detail_id=detail.id,
                po_id=po.id,
                qty_alokasi=extra_qty,
                harga_satuan=row.harga_satuan,
                subtotal=extra_qty * row.harga_satuan,
            ))

    supplier = db.query(models.Supplier).filter(models.Supplier.id == payload.supplier_id).first()
    transaction.total = new_total
    transaction.tanggal_belanja = payload.tanggal_terima
    transaction.nomor_nota_supplier = payload.nomor_nota.strip()
    transaction.receipt_confirmed_at = func.now()
    transaction.catatan = f"Nota supplier {payload.nomor_nota.strip()} dikonfirmasi dari PO {po.nomor_po}."
    transaction.status = (
        models.BelanjaStatus.lunas if new_total == paid else models.BelanjaStatus.draft
    )
    debt.tanggal = po.tanggal_po
    debt.jatuh_tempo = po.tanggal_po + timedelta(days=max(int(supplier.terms_pembayaran or 0), 0))
    debt.jumlah = new_total
    debt.sisa = new_total - paid
    debt.status = (
        models.HutangStatus.lunas if debt.sisa == 0
        else models.HutangStatus.sebagian if paid > 0
        else models.HutangStatus.belum_lunas
    )
    db.flush()

    from routers.belanja import sync_po_and_invoice_from_belanja
    sync_po_and_invoice_from_belanja(db, [po.id], user_id)
    return transaction
