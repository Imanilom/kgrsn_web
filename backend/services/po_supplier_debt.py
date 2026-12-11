import json
import re
import unicodedata
from collections import defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session, joinedload

import models
from services.supplier_purchase_merge import merge_automatic_purchase


def _po_allocation_source_filter(po_id):
    return or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        models.TransaksiBelanja.auto_po_id == po_id,
    )


def _confirmed_po_allocation_filter(po_id):
    return or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        and_(
            models.TransaksiBelanja.auto_po_id == po_id,
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
    )


def _po_detail_received_qty(db: Session, po_detail: models.PODetail) -> Decimal:
    received = db.query(
        func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
    ).join(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).filter(
        models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
        models.BelanjaPOAlokasi.po_id == po_detail.po_id,
        models.BelanjaPOAlokasi.status != "superseded",
        _confirmed_po_allocation_filter(po_detail.po_id),
    ).scalar()
    return Decimal(str(received or 0))


def _po_detail_stock_qty(db: Session, po_detail: models.PODetail) -> Decimal:
    supplier = resolve_supplier_for_po_detail(
        db, po_detail, po_detail.po.dapur_id if po_detail.po else None
    )
    if not supplier:
        return Decimal(0)
    quantity = db.query(
        func.coalesce(func.sum(models.POSupplierReceiptDetail.qty_kurang), 0)
    ).join(
        models.POSupplierReceipt,
        models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
    ).filter(
        models.POSupplierReceipt.po_id == po_detail.po_id,
        models.POSupplierReceipt.supplier_id == supplier.id,
        models.POSupplierReceipt.is_final.is_(True),
        models.POSupplierReceiptDetail.po_detail_id == po_detail.id,
        models.POSupplierReceiptDetail.shortage_action == "stock",
    ).scalar()
    return Decimal(str(quantity or 0))


def validate_po_detail_quantity(
    db: Session,
    po_detail: models.PODetail,
    quantity: Decimal,
) -> None:
    received = _po_detail_received_qty(db, po_detail)
    if quantity < received:
        raise ValueError(
            f"Qty PO tidak boleh kurang dari qty yang sudah diterima supplier "
            f"({received} {po_detail.satuan or 'unit'})."
        )


def reduce_po_detail_received_quantity(
    db: Session,
    po_detail: models.PODetail,
    target_quantity: Decimal,
) -> Decimal:
    """Proportionally trim un-paid PO purchase allocations down to target_quantity."""
    received = _po_detail_received_qty(db, po_detail)
    excess = received - Decimal(str(target_quantity))
    if excess <= 0:
        return Decimal(0)

    allocation_rows = (
        db.query(
            models.BelanjaPOAlokasi,
            models.TransaksiBelanjDetail,
            models.TransaksiBelanja,
        )
        .join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        )
        .join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        )
        .filter(
            models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
            models.BelanjaPOAlokasi.po_id == po_detail.po_id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.BelanjaPOAlokasi.qty_alokasi > 0,
            _confirmed_po_allocation_filter(po_detail.po_id),
        )
        .order_by(models.TransaksiBelanja.id.desc(), models.BelanjaPOAlokasi.id.desc())
        .with_for_update()
        .all()
    )

    remaining_excess = excess
    reductions_by_transaction = defaultdict(list)
    for allocation, tx_detail, transaction in allocation_rows:
        if remaining_excess <= 0:
            break
        alloc_qty = Decimal(str(allocation.qty_alokasi or 0))
        if alloc_qty <= 0:
            continue
        take = min(remaining_excess, alloc_qty)
        reductions_by_transaction[transaction.id].append(
            (allocation, tx_detail, transaction, take)
        )
        remaining_excess -= take

    if remaining_excess > 0:
        raise ValueError("Alokasi pembelian tidak mencukupi untuk dikurangi.")

    for transaction_id, rows in reductions_by_transaction.items():
        transaction = rows[0][2]
        has_cash_link = (
            db.query(models.MutasiKasTransaksi.mutasi_kas_id)
            .filter(models.MutasiKasTransaksi.transaksi_belanja_id == transaction_id)
            .first()
            is not None
            or db.query(models.MutasiKas.id)
            .filter(models.MutasiKas.transaksi_belanja_id == transaction_id)
            .first()
            is not None
        )
        if has_cash_link:
            raise ValueError(
                f"Transaksi {transaction.nomor_transaksi} sudah direkonsiliasi ke kas; "
                "ubah melalui menu Rekonsiliasi/Belanja terlebih dahulu."
            )

        delta_amount = Decimal(0)
        for allocation, tx_detail, _, take in rows:
            alloc_qty = Decimal(str(allocation.qty_alokasi or 0))
            new_alloc_qty = (alloc_qty - take).quantize(Decimal("0.001"))
            price = Decimal(str(allocation.harga_satuan or tx_detail.harga_satuan or 0))
            old_alloc_sub = Decimal(str(allocation.subtotal or (alloc_qty * price)))
            new_alloc_sub = (new_alloc_qty * price).quantize(Decimal("0.01"))
            delta_amount += old_alloc_sub - new_alloc_sub

        old_total = Decimal(str(transaction.total or 0))
        proposed_total = max(old_total - delta_amount, Decimal(0))
        debt = (
            db.query(models.HutangSupplier)
            .filter(models.HutangSupplier.id == transaction.hutang_id)
            .with_for_update()
            .first()
            if transaction.hutang_id
            else None
        )
        baseline_paid = Decimal(0)
        debt_paid = Decimal(0)
        if debt:
            baseline_paid = max(old_total - Decimal(str(debt.jumlah or 0)), Decimal(0))
            debt_paid = Decimal(str(debt.jumlah_terbayar or 0))
        elif transaction.status == models.BelanjaStatus.lunas:
            baseline_paid = old_total

        total_paid = baseline_paid + debt_paid
        if proposed_total < total_paid:
            raise ValueError(
                f"Total transaksi {transaction.nomor_transaksi} setelah dikurangi ({proposed_total}) "
                f"lebih kecil dari pembayaran yang sudah tercatat ({total_paid})."
            )

        for allocation, tx_detail, _, take in rows:
            alloc_qty = Decimal(str(allocation.qty_alokasi or 0))
            new_alloc_qty = (alloc_qty - take).quantize(Decimal("0.001"))
            price = Decimal(str(allocation.harga_satuan or tx_detail.harga_satuan or 0))
            allocation.qty_alokasi = new_alloc_qty
            allocation.subtotal = (new_alloc_qty * price).quantize(Decimal("0.01"))

            old_detail_qty = Decimal(str(tx_detail.qty_beli or 0))
            new_detail_qty = max(old_detail_qty - take, Decimal(0)).quantize(Decimal("0.001"))
            detail_price = Decimal(str(tx_detail.harga_satuan or price))
            tx_detail.qty_beli = new_detail_qty
            tx_detail.subtotal = (new_detail_qty * detail_price).quantize(Decimal("0.01"))

        transaction.total = sum(
            (Decimal(str(item.subtotal or 0)) for item in transaction.details),
            Decimal(0),
        ).quantize(Decimal("0.01"))

        if debt:
            debt_amount = max(transaction.total - baseline_paid, Decimal(0))
            debt.jumlah = debt_amount
            debt.sisa = max(debt_amount - debt_paid, Decimal(0))
            debt.status = (
                models.HutangStatus.lunas
                if debt.sisa == 0
                else models.HutangStatus.sebagian
                if debt_paid > 0
                else models.HutangStatus.belum_lunas
            )
            transaction.status = (
                models.BelanjaStatus.lunas
                if total_paid == transaction.total
                else models.BelanjaStatus.sebagian
                if total_paid > 0
                else models.BelanjaStatus.draft
            )

        receipt_rows = (
            db.query(models.POSupplierReceiptDetail)
            .join(
                models.POSupplierReceipt,
                models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
            )
            .filter(
                models.POSupplierReceipt.transaksi_id == transaction_id,
                models.POSupplierReceiptDetail.po_detail_id == po_detail.id,
            )
            .with_for_update()
            .all()
        )
        if len(receipt_rows) == 1:
            receipt_row = receipt_rows[0]
            factor = Decimal(str(receipt_row.faktor_konversi or 1))
            if factor <= 0:
                factor = Decimal(1)
            new_tx_alloc_qty = sum(
                (Decimal(str(a.qty_alokasi or 0)) for a, _, _, _ in rows),
                Decimal(0),
            )
            receipt_row.qty_diterima = (new_tx_alloc_qty / factor).quantize(Decimal("0.001"))
            receipt_row.subtotal = (
                receipt_row.qty_diterima * Decimal(str(receipt_row.harga_satuan or 0))
            ).quantize(Decimal("0.01"))
            receipt_row.qty_kurang = Decimal(0)

    db.flush()
    return excess


def refresh_po_supplier_receipt_statuses(
    db: Session,
    po: models.PurchaseOrder,
) -> None:
    transactions = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == po.id,
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    ).all()
    for transaction in transactions:
        supplier_key = _supplier_key(
            transaction.supplier.nama
            if transaction.supplier else transaction.supplier_nama
        )
        supplier_details = [
            detail for detail in po.details
            if (
                supplier := resolve_supplier_for_po_detail(db, detail, po.dapur_id)
            )
            and _supplier_key(supplier.nama) == supplier_key
        ]
        has_open_quantity = any(
            Decimal(str(detail.qty or 0))
            - _po_detail_received_qty(db, detail)
            - _po_detail_stock_qty(db, detail)
            > 0
            for detail in supplier_details
        )
        if has_open_quantity:
            transaction.receipt_status = "partial"
            transaction.receipt_finalized_at = None
        else:
            transaction.receipt_status = "confirmed"
            if transaction.receipt_finalized_at is None:
                transaction.receipt_finalized_at = datetime.now()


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

    planned_actual_filter = _confirmed_po_allocation_filter(
        models.BelanjaPOAlokasi.po_id
    )
    extra_actual_filter = _confirmed_po_allocation_filter(
        models.BelanjaPOTambahan.po_id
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
        models.BelanjaPOAlokasi.status != "superseded",
        models.Supplier.is_active.is_(True),
        planned_actual_filter,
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
        extra_actual_filter,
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

    mappings = db.query(
        models.DapurItemSupplier.item_id,
        models.Supplier.id,
        models.Supplier.nama,
    ).join(
        models.Supplier,
        models.Supplier.id == models.DapurItemSupplier.supplier_id,
    ).filter(
        models.DapurItemSupplier.dapur_id == dapur_id,
        models.DapurItemSupplier.item_id.in_(item_ids),
        models.Supplier.is_active.is_(True),
    ).all()
    for item_id, supplier_id, supplier_name in mappings:
        latest_by_item[item_id] = {
            "supplier_id": supplier_id,
            "supplier_nama": supplier_name,
            "tanggal_belanja": None,
            "source": "pemetaan_dapur",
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


def _po_supplier_group_data(db: Session, po: models.PurchaseOrder):
    supplier_by_detail, unresolved = _po_detail_supplier_map(db, po)
    suppliers_by_key = defaultdict(dict)
    for supplier in supplier_by_detail.values():
        key = _supplier_key(supplier.nama)
        if key:
            suppliers_by_key[key][supplier.id] = supplier
    canonical_by_key = {
        key: suppliers[min(suppliers)]
        for key, suppliers in suppliers_by_key.items()
    }
    return supplier_by_detail, canonical_by_key, unresolved


def reconcile_po_supplier_transactions(db: Session, po: models.PurchaseOrder):
    supplier_by_detail, canonical_by_key, unresolved = _po_supplier_group_data(db, po)
    for key, target_supplier in canonical_by_key.items():
        supplier_ids = {
            supplier.id
            for supplier in supplier_by_detail.values()
            if _supplier_key(supplier.nama) == key
        }
        if len(supplier_ids) < 2:
            continue
        transactions = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == po.id,
            models.TransaksiBelanja.supplier_id.in_(supplier_ids),
        ).order_by(models.TransaksiBelanja.id).with_for_update().all()
        if not transactions:
            continue
        keeper = next(
            (
                transaction for transaction in transactions
                if transaction.supplier_id == target_supplier.id
            ),
            transactions[0],
        )
        for transaction in transactions:
            if transaction.id == keeper.id:
                continue
            merge_automatic_purchase(db, transaction, keeper, target_supplier)
        keeper.supplier_id = target_supplier.id
        keeper.supplier_nama = target_supplier.nama
        if keeper.hutang_id:
            db.query(models.HutangSupplier).filter(
                models.HutangSupplier.id == keeper.hutang_id
            ).update(
                {models.HutangSupplier.supplier_id: target_supplier.id},
                synchronize_session=False,
            )
        db.query(models.POSupplierReceipt).filter(
            models.POSupplierReceipt.transaksi_id == keeper.id
        ).update(
            {models.POSupplierReceipt.supplier_id: target_supplier.id},
            synchronize_session=False,
        )
    return supplier_by_detail, canonical_by_key, unresolved


def set_dapur_item_supplier(db: Session, po: models.PurchaseOrder, po_detail_id: int, supplier_id: int, user_id: int):
    detail = db.query(models.PODetail).filter(
        models.PODetail.id == po_detail_id,
        models.PODetail.po_id == po.id,
    ).first()
    if not detail:
        raise ValueError("Detail item tidak ditemukan pada PO ini.")
    item_id = _resolve_item_id(db, detail)
    supplier = db.query(models.Supplier).filter(
        models.Supplier.id == supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not supplier:
        raise ValueError("Supplier tidak ditemukan atau tidak aktif.")

    detail.item_id = item_id
    detail.supplier_id = supplier.id
    if not item_id:
        db.flush()
        return None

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


def _transfer_recorded_po_item_supplier(
    db: Session,
    po: models.PurchaseOrder,
    detail: models.PODetail,
    source_supplier: models.Supplier,
    target_supplier: models.Supplier,
    user_id: int,
):
    receipt_rows = db.query(
        models.POSupplierReceiptDetail,
        models.POSupplierReceipt,
        models.TransaksiBelanja,
    ).join(
        models.POSupplierReceipt,
        models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.POSupplierReceipt.transaksi_id,
    ).filter(
        models.POSupplierReceipt.po_id == po.id,
        models.POSupplierReceiptDetail.po_detail_id == detail.id,
        models.POSupplierReceiptDetail.qty_diterima > 0,
    ).order_by(
        models.POSupplierReceipt.id,
        models.POSupplierReceiptDetail.id,
    ).with_for_update().all()
    if not receipt_rows:
        return False

    source_key = _supplier_key(source_supplier.nama)
    receipt_supplier_ids = {receipt.supplier_id for _, receipt, _ in receipt_rows}
    receipt_suppliers = {
        supplier.id: supplier
        for supplier in db.query(models.Supplier).filter(
            models.Supplier.id.in_(receipt_supplier_ids)
        ).all()
    }
    if any(
        receipt.supplier_id not in receipt_suppliers
        or _supplier_key(receipt_suppliers[receipt.supplier_id].nama) != source_key
        or _supplier_key(transaction.supplier.nama if transaction.supplier else transaction.supplier_nama) != source_key
        for _, receipt, transaction in receipt_rows
    ):
        raise ValueError(
            f"Catatan nota {detail.nama_item_raw or 'item PO'} memiliki supplier yang tidak konsisten; "
            "pemetaan tidak diubah."
        )

    transfer_rows_by_transaction = defaultdict(list)
    for receipt_detail, receipt, transaction in receipt_rows:
        if receipt.po_id != po.id or receipt_detail.subtotal is None:
            raise ValueError("Data nota item tidak lengkap; pemindahan supplier dibatalkan.")
        transfer_rows_by_transaction[transaction.id].append(
            (receipt_detail, receipt, transaction)
        )

    transaction_amounts = defaultdict(Decimal)
    allocations_by_transaction = {}
    source_detail_totals = defaultdict(lambda: [Decimal(0), Decimal(0)])
    orphaned_receipt_rows = []
    for transaction_id, rows in transfer_rows_by_transaction.items():
        transaction = rows[0][2]
        cash_link = db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
            models.MutasiKasTransaksi.transaksi_belanja_id == transaction_id
        ).first()
        direct_cash_link = db.query(models.MutasiKas.id).filter(
            models.MutasiKas.transaksi_belanja_id == transaction_id
        ).first()
        if cash_link or direct_cash_link:
            raise ValueError(
                f"Transaksi {transaction.nomor_transaksi} sudah direkonsiliasi ke kas; "
                "pemindahan perlu pemeriksaan admin."
            )

        allocations = db.query(
            models.BelanjaPOAlokasi,
            models.TransaksiBelanjDetail,
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).filter(
            models.BelanjaPOAlokasi.po_id == po.id,
            models.BelanjaPOAlokasi.po_detail_id == detail.id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.TransaksiBelanjDetail.transaksi_id == transaction_id,
        ).order_by(
            models.BelanjaPOAlokasi.id,
        ).with_for_update().all()

        unmatched = list(allocations)
        matched_rows = []
        for receipt_detail, receipt, _ in rows:
            expected_qty = (
                Decimal(str(receipt_detail.qty_diterima or 0))
                * Decimal(str(receipt_detail.faktor_konversi or 1))
            )
            expected_subtotal = Decimal(str(receipt_detail.subtotal or 0))
            match_index = next((
                index for index, (allocation, _) in enumerate(unmatched)
                if Decimal(str(allocation.qty_alokasi or 0)) == expected_qty
                and Decimal(str(allocation.subtotal or 0)) == expected_subtotal
            ), None)
            if match_index is None:
                item_id = receipt_detail.item_id or _resolve_item_id(db, detail)
                transaction_details = db.query(
                    models.TransaksiBelanjDetail
                ).filter(
                    models.TransaksiBelanjDetail.transaksi_id == transaction_id
                ).order_by(
                    models.TransaksiBelanjDetail.id,
                ).all()
                candidate_details = db.query(
                    models.TransaksiBelanjDetail
                ).filter(
                    models.TransaksiBelanjDetail.transaksi_id == transaction_id,
                    models.TransaksiBelanjDetail.qty_beli == receipt_detail.qty_diterima,
                    models.TransaksiBelanjDetail.subtotal == receipt_detail.subtotal,
                ).order_by(
                    models.TransaksiBelanjDetail.id,
                ).all()
                same_item_details = [
                    transaction_detail
                    for transaction_detail in transaction_details
                    if (
                        transaction_detail.item_id == item_id
                        if item_id
                        else _supplier_key(transaction_detail.nama_item)
                        == _supplier_key(receipt_detail.nama_item)
                    )
                ]
                candidates = []
                for candidate in candidate_details:
                    same_item = (
                        candidate.item_id == item_id
                        if item_id
                        else _supplier_key(candidate.nama_item)
                        == _supplier_key(receipt_detail.nama_item)
                    )
                    has_allocations = db.query(models.BelanjaPOAlokasi.id).filter(
                        models.BelanjaPOAlokasi.detail_id == candidate.id
                    ).first()
                    has_extra_allocation = db.query(models.BelanjaPOTambahan.id).filter(
                        models.BelanjaPOTambahan.detail_id == candidate.id
                    ).first()
                    if same_item and not has_allocations and not has_extra_allocation:
                        candidates.append(candidate)
                if not candidates and len(rows) == 1:
                    detail_total = sum(
                        (
                            Decimal(str(transaction_detail.subtotal or 0))
                            for transaction_detail in transaction_details
                        ),
                        Decimal(0),
                    )
                    # Reconstruct only when the transaction total exactly accounts for the missing note line.
                    if (
                        Decimal(str(transaction.total or 0)) - detail_total
                        == expected_subtotal
                    ):
                        transaction_detail = models.TransaksiBelanjDetail(
                            transaksi_id=transaction_id,
                            item_id=item_id,
                            nama_item=receipt_detail.nama_item,
                            satuan=receipt_detail.satuan,
                            qty_beli=receipt_detail.qty_diterima,
                            harga_satuan=receipt_detail.harga_satuan,
                            subtotal=expected_subtotal,
                        )
                        db.add(transaction_detail)
                        db.flush()
                        candidates.append(transaction_detail)
                if len(candidates) != 1:
                    detail_total = sum(
                        (
                            Decimal(str(transaction_detail.subtotal or 0))
                            for transaction_detail in transaction_details
                        ),
                        Decimal(0),
                    )
                    if (
                        not candidates
                        and not same_item_details
                        and Decimal(str(transaction.total or 0)) == detail_total
                    ):
                        orphaned_receipt_rows.append(
                            (receipt_detail, receipt, transaction)
                        )
                        continue
                    raise ValueError(
                        f"Nota {receipt.nomor_nota} pada transaksi {transaction.nomor_transaksi} "
                        f"tidak cocok dengan alokasi pembelian {detail.nama_item_raw or 'item PO'}; "
                        "data perlu direkonsiliasi sebelum supplier dipindahkan."
                    )
                transaction_detail = candidates[0]
                allocation = models.BelanjaPOAlokasi(
                    detail_id=transaction_detail.id,
                    po_id=po.id,
                    po_detail_id=detail.id,
                    qty_alokasi=expected_qty,
                    harga_satuan=(
                        (expected_subtotal / expected_qty).quantize(Decimal("0.01"))
                        if expected_qty > 0 else Decimal(0)
                    ),
                    subtotal=expected_subtotal,
                )
                db.add(allocation)
                db.flush()
                unmatched.append((allocation, transaction_detail))
                match_index = len(unmatched) - 1
            allocation, transaction_detail = unmatched.pop(match_index)
            row_qty = Decimal(str(receipt_detail.qty_diterima or 0))
            row_amount = Decimal(str(receipt_detail.subtotal or 0))
            if (
                row_qty > Decimal(str(transaction_detail.qty_beli or 0))
                or row_amount > Decimal(str(transaction_detail.subtotal or 0))
            ):
                raise ValueError(
                    f"Detail transaksi {transaction.nomor_transaksi} tidak konsisten dengan "
                    f"nota {receipt.nomor_nota}; pemindahan dibatalkan."
                )
            source_detail_totals[transaction_detail.id][0] += row_qty
            source_detail_totals[transaction_detail.id][1] += row_amount
            matched_rows.append((
                receipt_detail,
                receipt,
                allocation,
                transaction_detail,
                row_qty,
                row_amount,
            ))
            transaction_amounts[transaction_id] += row_amount
        if unmatched:
            raise ValueError(
                f"Alokasi {detail.nama_item_raw or 'item PO'} pada transaksi "
                f"{transaction.nomor_transaksi} tidak cocok dengan riwayat nota; "
                "data perlu direkonsiliasi sebelum supplier dipindahkan."
            )
        if matched_rows:
            allocations_by_transaction[transaction_id] = matched_rows

    for transaction_detail_id, (qty, amount) in source_detail_totals.items():
        transaction_detail = db.get(models.TransaksiBelanjDetail, transaction_detail_id)
        if (
            qty > Decimal(str(transaction_detail.qty_beli or 0))
            or amount > Decimal(str(transaction_detail.subtotal or 0))
        ):
            raise ValueError(
                f"Detail transaksi tidak mencukupi untuk memindahkan "
                f"{detail.nama_item_raw or 'item PO'}."
            )

    orphaned_total = sum(
        (Decimal(str(receipt_detail.subtotal or 0))
         for receipt_detail, _, _ in orphaned_receipt_rows),
        Decimal(0),
    )
    moved_total = sum(transaction_amounts.values(), Decimal(0)) + orphaned_total
    if moved_total <= 0:
        raise ValueError("Nilai nota item harus lebih dari nol untuk memindahkan supplier.")

    source_debts = {}
    payments_by_debt = {}
    for transaction_id, amount in transaction_amounts.items():
        transaction = transfer_rows_by_transaction[transaction_id][0][2]
        if amount > Decimal(str(transaction.total or 0)):
            raise ValueError(
                f"Nilai nota {detail.nama_item_raw or 'item PO'} melebihi total "
                f"transaksi {transaction.nomor_transaksi}."
            )
        if not transaction.hutang_id:
            raise ValueError(
                f"Hutang transaksi {transaction.nomor_transaksi} tidak ditemukan; "
                "porsi pembayaran tidak dapat dipindahkan."
            )
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first()
        if not debt or amount > Decimal(str(debt.jumlah or 0)):
            raise ValueError(
                f"Nilai hutang transaksi {transaction.nomor_transaksi} tidak konsisten."
            )
        debt_id = debt.id
        if debt_id not in source_debts:
            payments = db.query(models.PembayaranHutang).filter(
                models.PembayaranHutang.hutang_id == debt_id
            ).order_by(
                models.PembayaranHutang.tanggal_bayar,
                models.PembayaranHutang.id,
            ).with_for_update().all()
            paid = Decimal(str(debt.jumlah_terbayar or 0))
            payment_total = sum(
                (Decimal(str(payment.jumlah_bayar or 0)) for payment in payments),
                Decimal(0),
            )
            if payment_total != paid:
                raise ValueError(
                    f"Riwayat pembayaran hutang {debt.nomor_hutang} tidak cocok dengan "
                    "saldo tercatat; pemindahan dibatalkan."
                )
            source_debts[debt_id] = debt
            payments_by_debt[debt_id] = payments
    amounts_by_debt = defaultdict(Decimal)
    for transaction_id, amount in transaction_amounts.items():
        debt_id = transfer_rows_by_transaction[transaction_id][0][2].hutang_id
        amounts_by_debt[debt_id] += amount
    for debt_id, amount in amounts_by_debt.items():
        debt = source_debts[debt_id]
        if (
            amount > Decimal(str(debt.jumlah or 0))
            or amount > Decimal(str(debt.jumlah_terbayar or 0))
        ):
            raise ValueError(
                f"Nilai atau pembayaran hutang {debt.nomor_hutang} tidak mencukupi "
                "untuk memindahkan item."
            )

    from routers.belanja import _nomor_hutang, _nomor_transaksi

    source_transaction_numbers = sorted({
        transaction.nomor_transaksi for _, _, transaction in receipt_rows
    })
    source_receipt_numbers = sorted({
        receipt.nomor_nota for _, receipt, _ in receipt_rows
    })
    target_transaction = models.TransaksiBelanja(
        nomor_transaksi=_nomor_transaksi(db),
        tanggal_belanja=min(
            receipt.tanggal_nota for _, receipt, _ in receipt_rows
        ),
        nomor_nota_supplier=receipt_rows[0][1].nomor_nota,
        supplier_id=target_supplier.id,
        supplier_nama=target_supplier.nama,
        total=moved_total,
        status=models.BelanjaStatus.lunas,
        catatan=(
            f"Koreksi supplier item PO {po.nomor_po}; dipindahkan dari "
            f"{source_supplier.nama} ke {target_supplier.nama}. "
            f"Transaksi sumber: {', '.join(source_transaction_numbers)}; "
            f"nota: {', '.join(source_receipt_numbers)}."
        ),
        receipt_status=(
            "confirmed"
            if any(receipt.is_final for _, receipt, _ in receipt_rows)
            else "partial"
        ),
        receipt_confirmed_at=min(
            (transaction.receipt_confirmed_at for _, _, transaction in receipt_rows
             if transaction.receipt_confirmed_at),
            default=datetime.now(),
        ),
        receipt_finalized_at=max(
            (
                receipt.created_at or datetime.now()
                for _, receipt, _ in receipt_rows
                if receipt.is_final
            ),
            default=None,
        ),
        created_by=user_id,
    )
    db.add(target_transaction)
    db.flush()
    target_debt = models.HutangSupplier(
        nomor_hutang=_nomor_hutang(db),
        supplier_id=target_supplier.id,
        po_id=po.id,
        tanggal=target_transaction.tanggal_belanja,
        jatuh_tempo=target_transaction.tanggal_belanja + timedelta(
            days=max(int(target_supplier.terms_pembayaran or 0), 0)
        ),
        jumlah=moved_total,
        jumlah_terbayar=moved_total,
        sisa=Decimal(0),
        status=models.HutangStatus.lunas,
        deskripsi=f"Koreksi pembayaran item PO {po.nomor_po}",
        created_by=user_id,
    )
    db.add(target_debt)
    db.flush()
    target_transaction.hutang_id = target_debt.id

    moved_receipt_ids_by_source = defaultdict(set)
    moved_receipt_rows_by_id = defaultdict(list)
    for transaction_id, matched_rows in allocations_by_transaction.items():
        source_transaction = transfer_rows_by_transaction[transaction_id][0][2]
        amount = transaction_amounts[transaction_id]
        source_transaction.total = Decimal(str(source_transaction.total or 0)) - amount
        source_transaction.catatan = "\n".join(
            value for value in (
                source_transaction.catatan,
                f"Nilai item {detail.nama_item_raw or 'item PO'} dipindahkan ke "
                f"{target_supplier.nama} melalui {target_transaction.nomor_transaksi}.",
            ) if value
        )
        debt = source_debts[source_transaction.hutang_id]
        debt_amount = amount
        debt.jumlah = Decimal(str(debt.jumlah or 0)) - debt_amount
        debt.jumlah_terbayar = Decimal(str(debt.jumlah_terbayar or 0)) - debt_amount
        debt.sisa = debt.jumlah - debt.jumlah_terbayar
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0
            else models.HutangStatus.sebagian if debt.jumlah_terbayar > 0
            else models.HutangStatus.belum_lunas
        )
        source_transaction.status = (
            models.BelanjaStatus.lunas if debt.status == models.HutangStatus.lunas
            else models.BelanjaStatus.sebagian
            if debt.status == models.HutangStatus.sebagian
            else models.BelanjaStatus.draft
        )

        for (
            receipt_detail,
            receipt,
            allocation,
            source_detail,
            row_qty,
            row_amount,
        ) in matched_rows:
            target_detail = models.TransaksiBelanjDetail(
                transaksi_id=target_transaction.id,
                item_id=receipt_detail.item_id or _resolve_item_id(db, detail),
                nama_item=receipt_detail.nama_item,
                satuan=receipt_detail.satuan,
                qty_beli=row_qty,
                harga_satuan=receipt_detail.harga_satuan,
                subtotal=row_amount,
            )
            db.add(target_detail)
            db.flush()
            source_detail.qty_beli = Decimal(str(source_detail.qty_beli or 0)) - row_qty
            source_detail.subtotal = Decimal(str(source_detail.subtotal or 0)) - row_amount
            allocation.detail_id = target_detail.id
            moved_receipt_ids_by_source[receipt.id].add(receipt_detail.id)
            moved_receipt_rows_by_id[receipt.id].append(receipt_detail)

    orphaned_source_transactions = {}
    for receipt_detail, receipt, source_transaction in orphaned_receipt_rows:
        row_qty = Decimal(str(receipt_detail.qty_diterima or 0))
        row_amount = Decimal(str(receipt_detail.subtotal or 0))
        po_qty = row_qty * Decimal(str(receipt_detail.faktor_konversi or 1))
        orphaned_source_transactions[source_transaction.id] = source_transaction
        target_detail = models.TransaksiBelanjDetail(
            transaksi_id=target_transaction.id,
            item_id=receipt_detail.item_id or _resolve_item_id(db, detail),
            nama_item=receipt_detail.nama_item,
            satuan=receipt_detail.satuan,
            qty_beli=row_qty,
            harga_satuan=receipt_detail.harga_satuan,
            subtotal=row_amount,
        )
        db.add(target_detail)
        db.flush()
        db.add(models.BelanjaPOAlokasi(
            detail_id=target_detail.id,
            po_id=po.id,
            po_detail_id=detail.id,
            qty_alokasi=po_qty,
            harga_satuan=(
                (row_amount / po_qty).quantize(Decimal("0.01"))
                if po_qty > 0 else Decimal(0)
            ),
            subtotal=row_amount,
        ))
        moved_receipt_ids_by_source[receipt.id].add(receipt_detail.id)
        moved_receipt_rows_by_id[receipt.id].append(receipt_detail)

    for source_transaction in orphaned_source_transactions.values():
        source_notes = sorted({
            receipt.nomor_nota
            for _, receipt, transaction in orphaned_receipt_rows
            if transaction.id == source_transaction.id
        })
        source_transaction.catatan = "\n".join(
            value for value in (
                source_transaction.catatan,
                f"Nota {', '.join(source_notes)} untuk "
                f"{detail.nama_item_raw or 'item PO'} dipindahkan ke "
                f"{target_transaction.nomor_transaksi} berdasarkan koreksi supplier.",
            ) if value
        )

    for transaction_detail_id in source_detail_totals:
        source_detail = db.get(models.TransaksiBelanjDetail, transaction_detail_id)
        if (
            source_detail
            and Decimal(str(source_detail.qty_beli or 0)) == 0
            and Decimal(str(source_detail.subtotal or 0)) == 0
            and not db.query(models.BelanjaPOAlokasi.id).filter(
                models.BelanjaPOAlokasi.detail_id == source_detail.id
            ).first()
            and not db.query(models.BelanjaPOTambahan.id).filter(
                models.BelanjaPOTambahan.detail_id == source_detail.id
            ).first()
        ):
            db.delete(source_detail)

    db.flush()
    for receipt_id, moved_rows in moved_receipt_rows_by_id.items():
        source_receipt = db.get(models.POSupplierReceipt, receipt_id)
        remaining_detail = db.query(models.POSupplierReceiptDetail.id).filter(
            models.POSupplierReceiptDetail.receipt_id == receipt_id,
            ~models.POSupplierReceiptDetail.id.in_(moved_receipt_ids_by_source[receipt_id]),
        ).first()
        if remaining_detail:
            target_receipt = models.POSupplierReceipt(
                transaksi_id=target_transaction.id,
                po_id=source_receipt.po_id,
                supplier_id=target_supplier.id,
                nomor_nota=source_receipt.nomor_nota,
                tanggal_nota=source_receipt.tanggal_nota,
                is_final=source_receipt.is_final,
                created_by=source_receipt.created_by,
            )
            db.add(target_receipt)
            db.flush()
            for receipt_detail in moved_rows:
                receipt_detail.receipt_id = target_receipt.id
        else:
            source_receipt.transaksi_id = target_transaction.id
            source_receipt.supplier_id = target_supplier.id

    for source_transaction in orphaned_source_transactions.values():
        has_receipts = db.query(models.POSupplierReceipt.id).filter(
            models.POSupplierReceipt.transaksi_id == source_transaction.id
        ).first()
        has_details = db.query(models.TransaksiBelanjDetail.id).filter(
            models.TransaksiBelanjDetail.transaksi_id == source_transaction.id
        ).first()
        if not has_receipts and not has_details:
            source_transaction.receipt_status = "pending"
            source_transaction.receipt_confirmed_at = None
            source_transaction.receipt_finalized_at = None

    for debt_id, debt in source_debts.items():
        amount = sum(
            (value for transaction_id, value in transaction_amounts.items()
             if transfer_rows_by_transaction[transaction_id][0][2].hutang_id == debt_id),
            Decimal(0),
        )
        remaining_to_transfer = amount
        for payment in payments_by_debt[debt_id]:
            if remaining_to_transfer <= 0:
                break
            payment_amount = Decimal(str(payment.jumlah_bayar or 0))
            if payment_amount <= 0:
                continue
            moved_payment = min(payment_amount, remaining_to_transfer)
            remaining_to_transfer -= moved_payment
            if moved_payment == payment_amount:
                payment.hutang_id = target_debt.id
                payment.catatan = "\n".join(
                    value for value in (
                        payment.catatan,
                        f"Dialihkan untuk item {detail.nama_item_raw or 'item PO'} ke "
                        f"{target_supplier.nama} (koreksi PO {po.nomor_po}).",
                    ) if value
                )
            elif moved_payment > 0:
                payment.jumlah_bayar = payment_amount - moved_payment
                db.add(models.PembayaranHutang(
                    hutang_id=target_debt.id,
                    tanggal_bayar=payment.tanggal_bayar,
                    jumlah_bayar=moved_payment,
                    metode=payment.metode,
                    referensi=payment.referensi,
                    catatan="\n".join(
                        value for value in (
                            payment.catatan,
                            f"Sebagian pembayaran dialihkan untuk item "
                            f"{detail.nama_item_raw or 'item PO'} ke {target_supplier.nama} "
                            f"(koreksi PO {po.nomor_po}).",
                        ) if value
                    ),
                    bukti_bayar_path=payment.bukti_bayar_path,
                    created_by=payment.created_by,
                ))
        if remaining_to_transfer:
            raise ValueError(
                f"Riwayat pembayaran hutang {debt.nomor_hutang} tidak cukup untuk "
                "memindahkan nilai item."
            )

    for receipt_detail, receipt, _ in orphaned_receipt_rows:
        db.add(models.PembayaranHutang(
            hutang_id=target_debt.id,
            tanggal_bayar=receipt.tanggal_nota,
            jumlah_bayar=receipt_detail.subtotal,
            metode="Koreksi supplier",
            referensi=receipt.nomor_nota,
            catatan=(
                f"Pembayaran item {detail.nama_item_raw or 'item PO'} sudah dilakukan "
                f"kepada {target_supplier.nama}; dicatat melalui koreksi PO "
                f"{po.nomor_po}."
            ),
            created_by=user_id,
        ))

    for source_transaction in {
        row[2].id: row[2] for row in receipt_rows
    }.values():
        db.query(models.PerubahanHargaLog).filter(
            models.PerubahanHargaLog.sumber_transaksi_id == source_transaction.id,
            models.PerubahanHargaLog.item_id == _resolve_item_id(db, detail),
            models.PerubahanHargaLog.sumber_nota.in_(
                [receipt.nomor_nota for _, receipt, transaction in receipt_rows
                 if transaction.id == source_transaction.id]
            ),
        ).update(
            {models.PerubahanHargaLog.sumber_transaksi_id: target_transaction.id},
            synchronize_session=False,
        )
    return True


def reassign_po_supplier_details(
    db: Session,
    po: models.PurchaseOrder,
    assignments: list[tuple[int, int]],
    user_id: int,
    confirmed_recorded_transfer: bool = False,
):
    detail_ids = [po_detail_id for po_detail_id, _ in assignments]
    if len(detail_ids) != len(set(detail_ids)):
        raise ValueError("Item PO tidak boleh dipilih lebih dari sekali.")

    details = {
        detail.id: detail
        for detail in db.query(models.PODetail).filter(
            models.PODetail.po_id == po.id,
            models.PODetail.id.in_(detail_ids),
        ).with_for_update().all()
    }
    if len(details) != len(detail_ids):
        raise ValueError("Satu atau lebih item tidak ditemukan pada PO ini.")

    supplier_ids = {supplier_id for _, supplier_id in assignments}
    suppliers = {
        supplier.id: supplier
        for supplier in db.query(models.Supplier).filter(
            models.Supplier.id.in_(supplier_ids),
            models.Supplier.is_active.is_(True),
        ).all()
    }
    if len(suppliers) != len(supplier_ids):
        raise ValueError("Supplier tidak ditemukan atau tidak aktif.")

    future_supplier_by_item = {}
    for po_detail_id, supplier_id in assignments:
        detail = details[po_detail_id]
        item_id = _resolve_item_id(db, detail)
        if not item_id:
            raise ValueError(
                f"{detail.nama_item_raw or 'Item PO'} belum terhubung ke Master Item; "
                "hubungkan item terlebih dahulu agar supplier dapat disimpan untuk PO berikutnya."
            )
        previous_supplier_id = future_supplier_by_item.get(item_id)
        if previous_supplier_id and previous_supplier_id != supplier_id:
            raise ValueError(
                "Item yang sama pada dapur ini harus menggunakan satu supplier default."
            )
        future_supplier_by_item[item_id] = supplier_id

    transactions = db.query(models.TransaksiBelanja).options(
        joinedload(models.TransaksiBelanja.supplier)
    ).filter(
        models.TransaksiBelanja.auto_po_id == po.id
    ).with_for_update().all()
    touched_transaction_ids = set()
    touched_transaction_detail_ids = set()
    changed_detail_ids = set()

    for po_detail_id, supplier_id in assignments:
        detail = details[po_detail_id]
        target_supplier = suppliers[supplier_id]
        current_supplier = resolve_supplier_for_po_detail(db, detail, po.dapur_id)
        if not current_supplier:
            raise ValueError(
                f"Supplier saat ini untuk {detail.nama_item_raw or 'item PO'} belum ditentukan."
            )

        if current_supplier.id != target_supplier.id:
            received_qty = _po_detail_received_qty(db, detail)
            if received_qty <= 0:
                stale_receipt_rows = db.query(
                    models.POSupplierReceiptDetail,
                    models.POSupplierReceipt,
                    models.TransaksiBelanja,
                ).join(
                    models.POSupplierReceipt,
                    models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
                ).join(
                    models.TransaksiBelanja,
                    models.TransaksiBelanja.id == models.POSupplierReceipt.transaksi_id,
                ).filter(
                    models.POSupplierReceipt.po_id == po.id,
                    models.POSupplierReceiptDetail.po_detail_id == po_detail_id,
                ).all()
                if stale_receipt_rows:
                    has_open_estimate = db.query(models.BelanjaPOAlokasi.id).join(
                        models.TransaksiBelanjDetail,
                        models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
                    ).join(
                        models.TransaksiBelanja,
                        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
                    ).filter(
                        models.BelanjaPOAlokasi.po_id == po.id,
                        models.BelanjaPOAlokasi.po_detail_id == po_detail_id,
                        models.BelanjaPOAlokasi.status != "superseded",
                        models.TransaksiBelanja.auto_po_id == po.id,
                        models.TransaksiBelanja.receipt_confirmed_at.is_(None),
                    ).first() is not None
                    can_clean_stale = has_open_estimate
                    if not can_clean_stale and not confirmed_recorded_transfer:
                        tx_ids = {tx.id for _, _, tx in stale_receipt_rows}
                        all_clean = True
                        for tx_id in tx_ids:
                            tx_obj = next(tx for _, _, tx in stale_receipt_rows if tx.id == tx_id)
                            tx_detail_sum = Decimal(str(
                                db.query(func.coalesce(func.sum(models.TransaksiBelanjDetail.subtotal), 0))
                                .filter(models.TransaksiBelanjDetail.transaksi_id == tx_id)
                                .scalar() or 0
                            ))
                            tx_total = Decimal(str(tx_obj.total or 0))
                            if tx_total <= 0 or tx_detail_sum != tx_total:
                                all_clean = False
                                break
                        can_clean_stale = all_clean
                    if can_clean_stale:
                        affected_receipt_ids = {receipt.id for _, receipt, _ in stale_receipt_rows}
                        for stale_row, _, _ in stale_receipt_rows:
                            db.delete(stale_row)
                        db.flush()
                        for receipt_id in affected_receipt_ids:
                            has_remaining = db.query(models.POSupplierReceiptDetail.id).filter(
                                models.POSupplierReceiptDetail.receipt_id == receipt_id
                            ).first()
                            if not has_remaining:
                                stale_receipt = db.get(models.POSupplierReceipt, receipt_id)
                                if stale_receipt:
                                    db.delete(stale_receipt)
                        db.flush()

            has_actual_receipt = db.query(
                models.POSupplierReceiptDetail.id
            ).join(
                models.POSupplierReceipt,
                models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
            ).filter(
                models.POSupplierReceipt.po_id == po.id,
                models.POSupplierReceiptDetail.po_detail_id == po_detail_id,
                models.POSupplierReceiptDetail.qty_diterima > 0,
            ).first()
            transferred_recorded_item = False
            if has_actual_receipt:
                if not confirmed_recorded_transfer:
                    raise ValueError(
                        f"{detail.nama_item_raw or 'Item PO'} sudah tercatat pada nota. "
                        "Konfirmasikan pemindahan nota dan porsi pembayarannya terlebih dahulu."
                    )
                transferred_recorded_item = _transfer_recorded_po_item_supplier(
                    db,
                    po,
                    detail,
                    current_supplier,
                    target_supplier,
                    user_id,
                )

            if Decimal(str(received_qty or 0)) > 0 and not transferred_recorded_item:
                raise ValueError(
                    f"{detail.nama_item_raw or 'Item PO'} sudah memiliki qty nota aktual; "
                    "supplier untuk transaksi yang sudah dicatat tidak dapat dipindahkan."
                )

            source_key = _supplier_key(current_supplier.nama)
            for transaction in ([] if transferred_recorded_item else transactions):
                transaction_supplier_name = (
                    transaction.supplier.nama
                    if transaction.supplier else transaction.supplier_nama
                )
                if _supplier_key(transaction_supplier_name) != source_key:
                    continue
                allocation_rows = db.query(
                    models.BelanjaPOAlokasi,
                    models.TransaksiBelanjDetail,
                ).join(
                    models.TransaksiBelanjDetail,
                    models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
                ).filter(
                    models.BelanjaPOAlokasi.po_id == po.id,
                    models.BelanjaPOAlokasi.po_detail_id == po_detail_id,
                    models.BelanjaPOAlokasi.status != "superseded",
                    models.TransaksiBelanjDetail.transaksi_id == transaction.id,
                ).with_for_update().all()
                if not allocation_rows:
                    continue
                debt = db.get(models.HutangSupplier, transaction.hutang_id) if transaction.hutang_id else None
                if debt and (
                    Decimal(str(debt.jumlah_terbayar or 0)) > 0
                    or db.query(models.PembayaranHutang.id).filter(
                        models.PembayaranHutang.hutang_id == debt.id
                    ).first()
                ):
                    raise ValueError(
                        f"Hutang untuk {detail.nama_item_raw or 'item PO'} sudah memiliki pembayaran; "
                        "pemetaan saat ini tidak dapat dipindahkan."
                    )

                moved_total = Decimal(0)
                for allocation, transaction_detail in allocation_rows:
                    qty = Decimal(str(allocation.qty_alokasi or 0))
                    amount = Decimal(str(
                        allocation.subtotal
                        if allocation.subtotal is not None
                        else qty * Decimal(str(allocation.harga_satuan or 0))
                    ))
                    current_qty = Decimal(str(transaction_detail.qty_beli or 0))
                    current_subtotal = Decimal(str(transaction_detail.subtotal or 0))
                    if qty > current_qty or amount > current_subtotal:
                        raise ValueError(
                            f"Alokasi estimasi untuk {detail.nama_item_raw or 'item PO'} "
                            "tidak konsisten; pemetaan tidak diubah."
                        )
                    moved_total += amount
                    transaction_detail.qty_beli = current_qty - qty
                    transaction_detail.subtotal = current_subtotal - amount
                    touched_transaction_detail_ids.add(transaction_detail.id)
                    db.delete(allocation)
                if moved_total > Decimal(str(transaction.total or 0)):
                    raise ValueError(
                        f"Nilai estimasi untuk {detail.nama_item_raw or 'item PO'} "
                        "tidak konsisten; pemetaan tidak diubah."
                    )
                if debt and (
                    moved_total > Decimal(str(debt.jumlah or 0))
                    or moved_total > Decimal(str(debt.sisa or 0))
                ):
                    raise ValueError(
                        f"Nilai hutang untuk {detail.nama_item_raw or 'item PO'} "
                        "tidak konsisten; pemetaan tidak diubah."
                    )
                transaction.total = Decimal(str(transaction.total or 0)) - moved_total
                if debt:
                    debt.jumlah = Decimal(str(debt.jumlah or 0)) - moved_total
                    debt.sisa = Decimal(str(debt.sisa or 0)) - moved_total
                    debt.status = (
                        models.HutangStatus.belum_lunas
                        if debt.sisa > 0 else models.HutangStatus.lunas
                    )
                touched_transaction_ids.add(transaction.id)

        set_dapur_item_supplier(
            db, po, po_detail_id, target_supplier.id, user_id
        )
        invoice_detail_ids = [
            row[0] for row in db.query(models.InvoiceDetail.id).join(
                models.Invoice,
                models.Invoice.id == models.InvoiceDetail.invoice_id,
            ).filter(
                models.Invoice.po_id == po.id,
                models.Invoice.status.notin_([
                    models.InvoiceStatus.paid,
                    models.InvoiceStatus.cancelled,
                ]),
                models.InvoiceDetail.po_detail_id == po_detail_id,
            ).all()
        ]
        if invoice_detail_ids:
            db.query(models.InvoiceDetail).filter(
                models.InvoiceDetail.id.in_(invoice_detail_ids)
            ).update(
                {models.InvoiceDetail.supplier_id: target_supplier.id},
                synchronize_session=False,
            )
        changed_detail_ids.add(po_detail_id)

    db.flush()
    for transaction_detail in db.query(models.TransaksiBelanjDetail).filter(
        models.TransaksiBelanjDetail.id.in_(touched_transaction_detail_ids)
    ).all():
        if Decimal(str(transaction_detail.qty_beli or 0)) > 0:
            continue
        has_allocations = db.query(models.BelanjaPOAlokasi.id).filter(
            models.BelanjaPOAlokasi.detail_id == transaction_detail.id,
            models.BelanjaPOAlokasi.status != "superseded",
        ).first()
        if not has_allocations:
            db.delete(transaction_detail)
    db.flush()

    for transaction in transactions:
        if transaction.id not in touched_transaction_ids:
            continue
        has_details = db.query(models.TransaksiBelanjDetail.id).filter(
            models.TransaksiBelanjDetail.transaksi_id == transaction.id
        ).first()
        if has_details:
            continue
        debt = db.get(models.HutangSupplier, transaction.hutang_id) if transaction.hutang_id else None
        if debt:
            transaction.hutang_id = None
            db.flush()
            other_transactions = db.query(models.TransaksiBelanja.id).filter(
                models.TransaksiBelanja.hutang_id == debt.id
            ).first()
            if not other_transactions:
                db.delete(debt)
        db.delete(transaction)
    db.flush()

    unresolved = create_provisional_supplier_purchases(db, po, user_id)
    blocking = [
        item for item in unresolved
        if item.get("po_detail_id") in changed_detail_ids
    ]
    if blocking:
        raise ValueError("; ".join(
            f"{item.get('nama_item', 'Item PO')}: {item['alasan']}"
            for item in blocking
        ))
    refresh_po_supplier_receipt_statuses(db, po)


def reassign_remaining_po_detail_supplier(
    db: Session,
    po: models.PurchaseOrder,
    detail: models.PODetail,
    supplier_id: int,
    user_id: int,
) -> None:
    """Route only the unpurchased remaining quantity of a PO detail to another supplier."""
    locked_po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == po.id
    ).with_for_update().populate_existing().first()
    if not locked_po:
        raise ValueError("PO tidak ditemukan.")
    target_detail = db.query(models.PODetail).filter(
        models.PODetail.id == detail.id,
        models.PODetail.po_id == locked_po.id,
    ).with_for_update().first()
    if not target_detail:
        raise ValueError("Detail item tidak ditemukan pada PO ini.")
    target_supplier = db.query(models.Supplier).filter(
        models.Supplier.id == supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not target_supplier:
        raise ValueError("Supplier tidak ditemukan atau tidak aktif.")

    received_qty = _po_detail_received_qty(db, target_detail)
    settled_qty = received_qty + _po_detail_stock_qty(db, target_detail)
    if settled_qty >= Decimal(str(target_detail.qty or 0)):
        raise ValueError("Seluruh qty item ini sudah tercatat pada transaksi belanja.")

    target_detail.supplier_id = target_supplier.id
    if target_detail.item_id is None:
        target_detail.item_id = _resolve_item_id(db, target_detail)
    db.flush()

    unresolved = create_provisional_supplier_purchases(db, locked_po, user_id)
    blocking = [
        item for item in unresolved
        if item.get("po_detail_id") == target_detail.id and item.get("alasan")
    ]
    if blocking:
        raise ValueError("; ".join(
            f"{item.get('nama_item', 'Item PO')}: {item['alasan']}"
            for item in blocking
        ))
    refresh_po_supplier_receipt_statuses(db, locked_po)


def set_future_dapur_item_supplier(
    db: Session,
    po: models.PurchaseOrder,
    po_detail_id: int,
    supplier_id: int,
    user_id: int,
):
    detail = db.query(models.PODetail).filter(
        models.PODetail.id == po_detail_id,
        models.PODetail.po_id == po.id,
    ).first()
    if not detail:
        raise ValueError("Detail item tidak ditemukan pada PO ini.")
    item_id = _resolve_item_id(db, detail)
    if not item_id:
        raise ValueError("Item ini belum terhubung ke Master Item; supplier default ke depan tidak dapat disimpan.")

    supplier = db.query(models.Supplier).filter(
        models.Supplier.id == supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not supplier:
        raise ValueError("Supplier tidak ditemukan atau tidak aktif.")

    related_details = [
        po_detail for po_detail in po.details
        if _resolve_item_id(db, po_detail) == item_id
    ]
    current_suppliers = {
        po_detail.id: resolve_supplier_for_po_detail(db, po_detail, po.dapur_id)
        for po_detail in related_details
    }
    if any(supplier is None for supplier in current_suppliers.values()):
        raise ValueError(
            "Supplier item pada PO ini belum ditentukan; tentukan supplier PO terlebih dahulu."
        )
    for po_detail in related_details:
        current_supplier = current_suppliers[po_detail.id]
        if po_detail.supplier_id != current_supplier.id:
            po_detail.supplier_id = current_supplier.id

    mapping = db.query(models.DapurItemSupplier).filter(
        models.DapurItemSupplier.dapur_id == po.dapur_id,
        models.DapurItemSupplier.item_id == item_id,
    ).first()
    if mapping:
        mapping.supplier_id = supplier.id
        mapping.updated_by = user_id
    else:
        db.add(models.DapurItemSupplier(
            dapur_id=po.dapur_id,
            item_id=item_id,
            supplier_id=supplier.id,
            updated_by=user_id,
        ))
    db.flush()


def create_provisional_supplier_purchases(
    db: Session,
    po: models.PurchaseOrder,
    user_id: int,
):
    # Serialize estimate syncs so concurrent requests cannot insert the same PO/supplier row.
    locked_po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == po.id
    ).with_for_update().populate_existing().first()
    if not locked_po:
        raise ValueError("PO tidak ditemukan.")
    po = locked_po

    reconcile_po_supplier_transactions(db, po)
    supplier_by_detail, canonical_by_key, unresolved = _po_supplier_group_data(db, po)
    actual_allocations = dict(
        db.query(
            models.BelanjaPOAlokasi.po_detail_id,
            func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0),
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            models.BelanjaPOAlokasi.po_id == po.id,
            models.BelanjaPOAlokasi.status != "superseded",
            _confirmed_po_allocation_filter(po.id),
        ).group_by(models.BelanjaPOAlokasi.po_detail_id).all()
    )
    remaining_by_detail = {
        detail.id: max(
            Decimal(str(detail.qty or 0))
            - Decimal(str(actual_allocations.get(detail.id, 0) or 0)),
            Decimal(0),
        )
        for detail in po.details
    }
    grouped_details = defaultdict(list)
    for detail in po.details:
        remaining_qty = remaining_by_detail[detail.id]
        resolved_supplier = supplier_by_detail.get(detail.id)
        supplier = (
            canonical_by_key.get(_supplier_key(resolved_supplier.nama))
            if resolved_supplier else None
        )
        if remaining_qty <= 0 or not supplier:
            continue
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
        grouped_details[supplier.id].append((detail, remaining_qty, price))

    from routers.belanja import _nomor_hutang, _nomor_transaksi

    def sync_estimate(transaction, supplier, rows):
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first() if transaction.hutang_id else None
        if not debt:
            terms = max(int(supplier.terms_pembayaran or 0), 0)
            debt = models.HutangSupplier(
                nomor_hutang=_nomor_hutang(db),
                supplier_id=supplier.id,
                po_id=po.id,
                tanggal=po.tanggal_po,
                jatuh_tempo=po.tanggal_po + timedelta(days=terms),
                jumlah=Decimal(0),
                jumlah_terbayar=Decimal(0),
                sisa=Decimal(0),
                deskripsi=f"Estimasi hutang otomatis dari PO {po.nomor_po}",
                created_by=user_id,
            )
            db.add(debt)
            db.flush()
            transaction.hutang_id = debt.id

        paid = Decimal(str(debt.jumlah_terbayar or 0))
        has_payment_records = db.query(models.PembayaranHutang.id).filter(
            models.PembayaranHutang.hutang_id == debt.id
        ).first() is not None
        has_cash_links = (
            db.query(models.MutasiKas.id).filter(
                models.MutasiKas.transaksi_belanja_id == transaction.id
            ).first() is not None
            or db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
                models.MutasiKasTransaksi.transaksi_belanja_id == transaction.id
            ).first() is not None
        )
        has_receipts = db.query(models.POSupplierReceipt.id).filter(
            models.POSupplierReceipt.transaksi_id == transaction.id
        ).first() is not None
        total = sum((qty * price for _, qty, price in rows), Decimal(0))
        if (
            paid > 0
            or has_payment_records
            or has_cash_links
            or has_receipts
            or transaction.status == models.BelanjaStatus.lunas
        ):
            if total != Decimal(str(transaction.total or 0)):
                unresolved.extend({
                    "po_detail_id": detail.id,
                    "nama_item": detail.nama_item_raw or (detail.item.nama_item if detail.item else "Item PO"),
                    "alasan": (
                        "Estimasi memiliki pembayaran atau mutasi terkait; "
                        "perlu pemeriksaan admin sebelum disesuaikan."
                    ),
                } for detail, _, _ in rows)
                if not rows:
                    unresolved.append({
                        "po_detail_id": None,
                        "nama_item": supplier.nama,
                        "alasan": (
                            "Estimasi lama memiliki pembayaran atau mutasi terkait "
                            "meski sisa PO sudah nol; perlu pemeriksaan admin."
                        ),
                    })
            return False

        allocations = db.query(models.BelanjaPOAlokasi).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == transaction.id,
            models.BelanjaPOAlokasi.po_id == po.id,
        ).all()
        allocation_by_detail = {}
        for allocation in allocations:
            if allocation.po_detail_id not in allocation_by_detail:
                allocation_by_detail[allocation.po_detail_id] = allocation
            else:
                allocation.qty_alokasi = Decimal(0)
                allocation.subtotal = Decimal(0)

        desired_ids = set()
        for detail, qty, price in rows:
            desired_ids.add(detail.id)
            subtotal = qty * price
            allocation = allocation_by_detail.pop(detail.id, None)
            if allocation:
                transaction_detail = allocation.detail
                transaction_detail.item_id = _resolve_item_id(db, detail)
                transaction_detail.nama_item = detail.nama_item_raw or (
                    detail.item.nama_item if detail.item else "Item PO"
                )
                transaction_detail.satuan = detail.satuan
                transaction_detail.qty_beli = qty
                transaction_detail.harga_satuan = price
                transaction_detail.subtotal = subtotal
                allocation.qty_alokasi = qty
                allocation.harga_satuan = price
                allocation.subtotal = subtotal
                allocation.status = "active"
                allocation.keterangan = None
            else:
                transaction_detail = models.TransaksiBelanjDetail(
                    transaksi_id=transaction.id,
                    item_id=_resolve_item_id(db, detail),
                    nama_item=detail.nama_item_raw or (
                        detail.item.nama_item if detail.item else "Item PO"
                    ),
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

        for allocation in allocation_by_detail.values():
            allocation.qty_alokasi = Decimal(0)
            allocation.subtotal = Decimal(0)
            allocation.status = "active"
            allocation.detail.qty_beli = Decimal(0)
            allocation.detail.subtotal = Decimal(0)

        transaction.supplier_id = supplier.id
        transaction.supplier_nama = supplier.nama
        transaction.total = sum(
            (Decimal(str(detail.subtotal or 0)) for detail in transaction.details),
            Decimal(0),
        )
        transaction.status = models.BelanjaStatus.draft
        transaction.catatan = (
            f"Estimasi otomatis dari PO {po.nomor_po}; perlu konfirmasi nota supplier."
            if desired_ids
            else f"Estimasi PO {po.nomor_po} sudah disinkronkan; tidak ada sisa qty untuk dibeli."
        )
        debt.supplier_id = supplier.id
        debt.jumlah = transaction.total
        debt.sisa = transaction.total - paid
        if transaction.total == 0 and paid == 0:
            debt.status = models.HutangStatus.lunas
        elif debt.sisa == 0 and transaction.total > 0:
            debt.status = models.HutangStatus.lunas
        elif paid > 0:
            debt.status = models.HutangStatus.sebagian
        else:
            debt.status = models.HutangStatus.belum_lunas
        return True

    existing_transactions = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == po.id
    ).order_by(
        models.TransaksiBelanja.id
    ).with_for_update().all()
    for existing in existing_transactions:
        supplier = db.query(models.Supplier).filter(
            models.Supplier.id == existing.supplier_id
        ).first()
        if not supplier:
            continue
        rows = grouped_details.pop(supplier.id, [])
        if existing.receipt_confirmed_at is not None or existing.receipt_status != "pending":
            continue
        if not sync_estimate(existing, supplier, rows):
            continue

    for supplier_id, rows in grouped_details.items():
        supplier = db.query(models.Supplier).filter(
            models.Supplier.id == supplier_id
        ).first()
        if not supplier:
            continue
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
        sync_estimate(transaction, supplier, rows)

    return unresolved


def _build_po_supplier_receipt_detail(
    db: Session,
    po_detail: models.PODetail,
    latest_receipt_detail_by_po_id: dict,
    transaction_id: Optional[int] = None,
    is_current_supplier: bool = True,
    tx_received_qty: Optional[Decimal] = None,
):
    qty_received = _po_detail_received_qty(db, po_detail)
    qty_planned = Decimal(str(po_detail.qty or 0))
    qty_remaining_po = max(qty_planned - qty_received, Decimal(0))
    qty_stock = min(qty_remaining_po, _po_detail_stock_qty(db, po_detail))
    qty_remaining_for_receipt = (
        max(qty_remaining_po - qty_stock, Decimal(0))
        if is_current_supplier
        else Decimal(0)
    )
    price = Decimal(str(po_detail.harga_satuan or 0))
    planned_price = None
    if transaction_id is not None:
        planned_price = db.query(models.POSupplierReceiptDetail.harga_rencana).join(
            models.POSupplierReceipt,
            models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
        ).filter(
            models.POSupplierReceipt.transaksi_id == transaction_id,
            models.POSupplierReceiptDetail.po_detail_id == po_detail.id,
            models.POSupplierReceiptDetail.harga_rencana > 0,
        ).order_by(
            models.POSupplierReceipt.id,
            models.POSupplierReceiptDetail.id,
        ).first()
    latest_receipt_detail = latest_receipt_detail_by_po_id.get(po_detail.id)
    displayed_received = (
        tx_received_qty
        if (not is_current_supplier and tx_received_qty is not None)
        else qty_received
    )
    has_receipt_record = latest_receipt_detail is not None and (
        displayed_received > 0 or qty_remaining_for_receipt == 0
    )
    has_positive_receipt_record = (
        displayed_received > 0
        and latest_receipt_detail is not None
        and Decimal(str(latest_receipt_detail.qty_diterima or 0)) > 0
    )
    entry = {
        "po_detail_id": po_detail.id,
        "item_id": po_detail.item_id,
        "nama_item": po_detail.nama_item_raw or (
            po_detail.item.nama_item if po_detail.item else "Item PO"
        ),
        "satuan": po_detail.satuan,
        "qty": float(qty_remaining_for_receipt),
        "qty_rencana": float(qty_planned),
        "qty_diterima": float(displayed_received),
        "qty_sisa": float(qty_remaining_for_receipt),
        "qty_sisa_po": float(qty_remaining_po),
        "qty_sisa_nota": float(qty_remaining_for_receipt),
        "qty_tidak_dibeli_stok_gudang": float(qty_stock),
        "has_receipt_record": has_receipt_record,
        "has_positive_receipt_record": has_positive_receipt_record,
        "harga_satuan": float(price),
        "harga_rencana": float(planned_price[0]) if planned_price else float(price),
        "satuan_nota_terakhir": (
            latest_receipt_detail.satuan
            if latest_receipt_detail is not None else None
        ),
        "shortage_action": (
            latest_receipt_detail.shortage_action
            if latest_receipt_detail is not None else None
        ),
        "faktor_konversi_terakhir": (
            float(latest_receipt_detail.faktor_konversi or 1)
            if latest_receipt_detail is not None else 1
        ),
        "status_baris": (
            "selesai_stok_gudang" if is_current_supplier and qty_remaining_for_receipt == 0 and qty_stock > 0
            else "selesai" if (not is_current_supplier or qty_remaining_po == 0)
            else "sebagian" if qty_received > 0
            else "belum"
        ),
    }
    return entry, qty_remaining_for_receipt * price


def get_po_supplier_receipt_status(db: Session, po: models.PurchaseOrder):
    item_ids = {
        item_id
        for detail in po.details
        if (item_id := _resolve_item_id(db, detail))
    }
    supplier_preferences = {}
    if item_ids:
        supplier_preferences = {
            mapping.item_id: mapping
            for mapping in db.query(models.DapurItemSupplier).join(
                models.Supplier,
                models.Supplier.id == models.DapurItemSupplier.supplier_id,
            ).filter(
                models.DapurItemSupplier.dapur_id == po.dapur_id,
                models.DapurItemSupplier.item_id.in_(item_ids),
                models.Supplier.is_active.is_(True),
            ).all()
        }
    item_preferences = []
    for detail in po.details:
        item_id = _resolve_item_id(db, detail)
        if not item_id:
            continue
        mapping = supplier_preferences.get(item_id)
        item_preferences.append({
            "po_detail_id": detail.id,
            "item_id": item_id,
            "nama_item": detail.nama_item_raw or (
                detail.item.nama_item if detail.item else "Item PO"
            ),
            "supplier_id": mapping.supplier_id if mapping else None,
            "supplier_nama": mapping.supplier.nama if mapping else None,
        })

    required_detail_ids = set()
    for detail in po.details:
        settled = _po_detail_received_qty(db, detail) + _po_detail_stock_qty(db, detail)
        if settled < Decimal(str(detail.qty or 0)):
            required_detail_ids.add(detail.id)
    _, unresolved = _po_detail_supplier_map(db, po, required_detail_ids)
    transactions = (
        db.query(models.TransaksiBelanja)
        .filter(models.TransaksiBelanja.auto_po_id == po.id)
        .order_by(models.TransaksiBelanja.supplier_id)
        .all()
    )
    result = []
    covered_supplier_keys = set()
    for transaction in transactions:
        details = []
        estimated_remaining = Decimal(0)
        recent_receipt_details = db.query(models.POSupplierReceiptDetail).join(
            models.POSupplierReceipt,
            models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
        ).filter(
            models.POSupplierReceipt.transaksi_id == transaction.id,
            models.POSupplierReceipt.po_id == po.id,
            models.POSupplierReceiptDetail.po_detail_id.isnot(None),
        ).order_by(
            models.POSupplierReceipt.id,
            models.POSupplierReceiptDetail.id,
        ).all()
        latest_receipt_detail_by_po_id = {}
        for receipt_detail in recent_receipt_details:
            latest_receipt_detail_by_po_id[receipt_detail.po_detail_id] = receipt_detail
        transaction_supplier_key = _supplier_key(
            transaction.supplier.nama if transaction.supplier else transaction.supplier_nama
        )
        tx_received_by_po_detail = {}
        if transaction.receipt_confirmed_at is not None:
            tx_alloc_rows = db.query(
                models.BelanjaPOAlokasi.po_detail_id,
                func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0),
            ).join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            ).filter(
                models.TransaksiBelanjDetail.transaksi_id == transaction.id,
                models.BelanjaPOAlokasi.po_id == po.id,
                models.BelanjaPOAlokasi.status != "superseded",
            ).group_by(models.BelanjaPOAlokasi.po_detail_id).all()
            tx_received_by_po_detail = {
                detail_id: Decimal(str(qty or 0))
                for detail_id, qty in tx_alloc_rows
                if Decimal(str(qty or 0)) > 0
            }
        historical_detail_ids = set(latest_receipt_detail_by_po_id.keys()) | set(tx_received_by_po_detail.keys())
        supplier_po_details = []
        supplier_match_by_id = {}
        for detail in po.details:
            supplier = resolve_supplier_for_po_detail(db, detail, po.dapur_id)
            is_current = bool(supplier and _supplier_key(supplier.nama) == transaction_supplier_key)
            if is_current or detail.id in historical_detail_ids:
                supplier_po_details.append(detail)
                supplier_match_by_id[detail.id] = is_current
        for po_detail in supplier_po_details:
            entry, detail_estimated = _build_po_supplier_receipt_detail(
                db,
                po_detail,
                latest_receipt_detail_by_po_id,
                transaction_id=transaction.id,
                is_current_supplier=supplier_match_by_id.get(po_detail.id, True),
                tx_received_qty=tx_received_by_po_detail.get(po_detail.id),
            )
            estimated_remaining += detail_estimated
            details.append(entry)
        has_remaining_qty = any(detail["qty_sisa_nota"] > 0 for detail in details)
        if (
            transaction.receipt_confirmed_at is None
            and transaction.receipt_status == "pending"
            and not has_remaining_qty
        ):
            continue
        if transaction_supplier_key:
            covered_supplier_keys.add(transaction_supplier_key)
        receipt_events = db.query(models.POSupplierReceipt).filter(
            models.POSupplierReceipt.transaksi_id == transaction.id
        ).order_by(models.POSupplierReceipt.tanggal_nota, models.POSupplierReceipt.id).all()
        extra_details = []
        for detail in transaction.details:
            extra_allocations = [
                allocation for allocation in detail.alokasi_tambahan
                if allocation.po_id == po.id
            ]
            for allocation in extra_allocations:
                extra_details.append({
                    "nama_item": detail.nama_item,
                    "satuan": detail.satuan,
                    "qty": float(allocation.qty_alokasi or 0),
                    "harga_satuan": float(allocation.harga_satuan or 0),
                    "subtotal": float(allocation.subtotal or 0),
                })
        result.append({
            "supplier_id": transaction.supplier_id,
            "supplier_nama": transaction.supplier.nama if transaction.supplier else transaction.supplier_nama,
            "transaksi_id": transaction.id,
            "hutang_id": transaction.hutang_id,
            "total": float(
                estimated_remaining
                if transaction.receipt_confirmed_at is None
                and transaction.receipt_status == "pending"
                else transaction.total or 0
            ),
            "estimasi_sisa": float(estimated_remaining),
            "nomor_nota": transaction.nomor_nota_supplier,
            "receipt_status": transaction.receipt_status or "pending",
            "has_remaining_qty": has_remaining_qty,
            "started_at": transaction.receipt_confirmed_at.isoformat() if transaction.receipt_confirmed_at else None,
            "confirmed_at": (
                transaction.receipt_finalized_at.isoformat()
                if transaction.receipt_finalized_at else None
            ),
            "receipt_events": [
                {
                    "nomor_nota": event.nomor_nota,
                    "tanggal_nota": event.tanggal_nota.isoformat(),
                    "is_final": event.is_final,
                }
                for event in receipt_events
            ],
            "details": details,
            "additional_details": extra_details,
        })

    if po.status in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        uncovered_suppliers = {}
        uncovered_details = defaultdict(list)
        for detail in po.details:
            supplier = resolve_supplier_for_po_detail(db, detail, po.dapur_id)
            if not supplier:
                continue
            supplier_key = _supplier_key(supplier.nama)
            if not supplier_key or supplier_key in covered_supplier_keys:
                continue
            existing_supplier = uncovered_suppliers.get(supplier_key)
            if existing_supplier is None or supplier.id < existing_supplier.id:
                uncovered_suppliers[supplier_key] = supplier
            uncovered_details[supplier_key].append(detail)

        for supplier_key, supplier_po_details in uncovered_details.items():
            supplier = uncovered_suppliers[supplier_key]
            details = []
            estimated_remaining = Decimal(0)
            for po_detail in supplier_po_details:
                entry, detail_estimated = _build_po_supplier_receipt_detail(
                    db,
                    po_detail,
                    {},
                )
                estimated_remaining += detail_estimated
                details.append(entry)
            if not any(detail["qty_sisa_nota"] > 0 for detail in details):
                continue
            result.append({
                "supplier_id": supplier.id,
                "supplier_nama": supplier.nama,
                "transaksi_id": None,
                "hutang_id": None,
                "total": float(estimated_remaining),
                "estimasi_sisa": float(estimated_remaining),
                "nomor_nota": None,
                "receipt_status": "pending",
                "has_remaining_qty": True,
                "started_at": None,
                "confirmed_at": None,
                "receipt_events": [],
                "details": details,
                "additional_details": [],
            })

    return {
        "suppliers": result,
        "unresolved": unresolved,
        "item_supplier_preferences": item_preferences,
    }


def build_po_price_impacts(db: Session, receipt_id: int):
    receipt = db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.id == receipt_id
    ).first()
    if not receipt:
        raise ValueError("Riwayat nota supplier tidak ditemukan.")
    source_po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == receipt.po_id
    ).first()
    if not source_po:
        raise ValueError("PO sumber nota tidak ditemukan.")
    supplier = db.get(models.Supplier, receipt.supplier_id)

    receipt_details = db.query(models.POSupplierReceiptDetail).filter(
        models.POSupplierReceiptDetail.receipt_id == receipt.id,
        models.POSupplierReceiptDetail.po_detail_id.isnot(None),
        models.POSupplierReceiptDetail.qty_diterima > 0,
    ).all()
    grouped_prices = {}
    for row in receipt_details:
        source_detail = db.get(models.PODetail, row.po_detail_id)
        item_id = source_detail.item_id if source_detail else row.item_id
        if not item_id:
            continue
        key = (item_id, receipt.supplier_id)
        group = grouped_prices.setdefault(key, {
            "item_id": item_id,
            "nama_item": row.nama_item,
            "supplier_id": receipt.supplier_id,
            "supplier_nama": supplier.nama if supplier else None,
            "qty": Decimal(0),
            "old_total": Decimal(0),
            "new_total": Decimal(0),
            "source_po_detail_ids": [],
        })
        qty = (
            Decimal(str(row.qty_diterima or 0))
            * Decimal(str(row.faktor_konversi or 1))
        ).quantize(Decimal("0.001"))
        group["qty"] += qty
        group["old_total"] += qty * Decimal(str(row.harga_rencana or 0))
        group["new_total"] += Decimal(str(row.subtotal or 0))
        group["source_po_detail_ids"].append(row.po_detail_id)

    if not grouped_prices:
        return []

    from routers.config import get_margin_min_persen

    margin_min = get_margin_min_persen(db)
    target_pos = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.dapur),
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item),
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.supplier),
    ).filter(
        models.PurchaseOrder.dapur_id == source_po.dapur_id,
        models.PurchaseOrder.tanggal_po > receipt.tanggal_nota,
        models.PurchaseOrder.status.in_((models.POStatus.draft, models.POStatus.approved)),
    ).order_by(models.PurchaseOrder.tanggal_po, models.PurchaseOrder.id).all()

    impacts = []
    for (item_id, supplier_id), group in grouped_prices.items():
        old_price = group["old_total"] / group["qty"] if group["qty"] else Decimal(0)
        new_price = group["new_total"] / group["qty"] if group["qty"] else Decimal(0)
        if new_price == old_price:
            continue

        affected_pos = []
        margin_warnings = []
        for source_detail_id in set(group["source_po_detail_ids"]):
            source_detail = db.get(models.PODetail, source_detail_id)
            selling_price = Decimal(str(source_detail.harga_jual or 0)) if source_detail else Decimal(0)
            margin = (
                (selling_price - new_price) / new_price * Decimal(100)
                if new_price > 0 and selling_price > 0 else None
            )
            if margin is not None and margin < margin_min:
                margin_warnings.append({
                    "po_id": source_po.id,
                    "po_detail_id": source_detail_id,
                    "item_id": item_id,
                    "nama_item": group["nama_item"],
                    "margin_persen": float(margin.quantize(Decimal("0.01"))),
                    "margin_min_persen": float(margin_min),
                    "harga_jual": float(selling_price),
                    "harga_beli_baru": float(new_price),
                })
        for target_po in target_pos:
            affected_lines = []
            transaction = db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.auto_po_id == target_po.id,
                models.TransaksiBelanja.supplier_id == supplier_id,
            ).first()
            if transaction and transaction.receipt_status == "confirmed":
                continue
            for detail in target_po.details:
                if detail.item_id != item_id:
                    continue
                supplier = resolve_supplier_for_po_detail(db, detail, target_po.dapur_id)
                if not supplier or supplier.id != supplier_id:
                    continue
                received = db.query(
                    func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
                ).join(
                    models.TransaksiBelanjDetail,
                    models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
                ).join(
                    models.TransaksiBelanja,
                    models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
                ).filter(
                    models.BelanjaPOAlokasi.po_detail_id == detail.id,
                    models.BelanjaPOAlokasi.status != "superseded",
                    _confirmed_po_allocation_filter(target_po.id),
                ).scalar()
                qty_remaining = max(
                    Decimal(str(detail.qty or 0)) - Decimal(str(received or 0)),
                    Decimal(0),
                )
                if qty_remaining <= 0:
                    continue
                line = {
                    "po_detail_id": detail.id,
                    "item_id": item_id,
                    "nama_item": detail.nama_item_raw or (
                        detail.item.nama_item if detail.item else group["nama_item"]
                    ),
                    "qty": float(qty_remaining),
                    "harga_lama": float(detail.harga_satuan or 0),
                    "harga_baru": float(new_price),
                    "harga_jual": float(detail.harga_jual or 0),
                }
                affected_lines.append(line)
                selling_price = Decimal(str(detail.harga_jual or 0))
                margin = (
                    (selling_price - new_price) / new_price * Decimal(100)
                    if new_price > 0 and selling_price > 0 else None
                )
                if margin is not None and margin < margin_min:
                    margin_warnings.append({
                        "po_id": target_po.id,
                        "po_detail_id": detail.id,
                        "item_id": item_id,
                        "nama_item": line["nama_item"],
                        "margin_persen": float(margin.quantize(Decimal("0.01"))),
                        "margin_min_persen": float(margin_min),
                        "harga_jual": float(selling_price),
                        "harga_beli_baru": float(new_price),
                    })
            if affected_lines:
                affected_pos.append({
                    "po_id": target_po.id,
                    "nomor_po": target_po.nomor_po,
                    "tanggal_po": target_po.tanggal_po.isoformat(),
                    "dapur": target_po.dapur.nama if target_po.dapur else None,
                    "details": affected_lines,
                })
        impacts.append({
            "item_id": item_id,
            "nama_item": group["nama_item"],
            "supplier_id": supplier_id,
            "supplier_nama": group["supplier_nama"],
            "harga_lama": float(old_price),
            "harga_baru": float(new_price),
            "selisih_persen": (
                float(((new_price - old_price) / old_price * Decimal(100)).quantize(Decimal("0.01")))
                if old_price else None
            ),
            "receipt_id": receipt.id,
            "transaksi_id": receipt.transaksi_id,
            "sumber_nota": receipt.nomor_nota,
            "margin_min_persen": float(margin_min),
            "margin_warnings": margin_warnings,
            "po_terdampak": affected_pos,
        })
    return impacts


def apply_po_price_impacts(
    db: Session,
    receipt_id: int,
    po_ids: list[int],
    user_id: int,
):
    if len(po_ids) != len(set(po_ids)):
        raise ValueError("Daftar PO terdampak tidak boleh berisi duplikat.")
    impacts = build_po_price_impacts(db, receipt_id)
    impacts_by_po = defaultdict(list)
    for impact in impacts:
        for target in impact["po_terdampak"]:
            impacts_by_po[target["po_id"]].append((impact, target))
    if set(po_ids) - impacts_by_po.keys():
        raise ValueError("Satu atau lebih PO tidak lagi memenuhi syarat propagasi harga.")

    receipt = db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.id == receipt_id
    ).first()
    if not receipt:
        raise ValueError("Riwayat nota supplier tidak ditemukan.")
    updated_details = 0
    updated_transaction_ids = set()
    draft_invoice_ids_to_refresh = set()
    target_details_to_update = {}
    for po_id in po_ids:
        locked_po = db.query(models.PurchaseOrder).filter(
            models.PurchaseOrder.id == po_id
        ).with_for_update().first()
        if not locked_po or locked_po.status not in (models.POStatus.draft, models.POStatus.approved):
            raise ValueError("PO terdampak sudah tidak dapat menerima perubahan harga.")
        for impact, target in impacts_by_po[po_id]:
            for line in target["details"]:
                target_details_to_update[line["po_detail_id"]] = (impact, line, locked_po)

    locked_details = db.query(models.PODetail).filter(
        models.PODetail.id.in_(target_details_to_update)
    ).with_for_update().all()
    if len(locked_details) != len(target_details_to_update):
        raise ValueError("Satu atau lebih detail PO terdampak sudah tidak ditemukan.")
    for detail in locked_details:
        impact, line, target_po = target_details_to_update[detail.id]
        supplier = resolve_supplier_for_po_detail(db, detail, target_po.dapur_id)
        if (
            detail.po_id != target_po.id
            or detail.item_id != impact["item_id"]
            or not supplier
            or supplier.id != impact["supplier_id"]
        ):
            raise ValueError("Baris PO berubah saat propagasi harga diproses.")
        if Decimal(str(detail.harga_satuan or 0)) != Decimal(str(line["harga_lama"] or 0)):
            raise ValueError("Harga baris PO berubah sejak dampak dihitung; muat ulang daftar dampak.")
        transaction = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == target_po.id,
            models.TransaksiBelanja.supplier_id == impact["supplier_id"],
        ).with_for_update().first()
        if transaction and transaction.receipt_status == "confirmed":
            raise ValueError("Nota supplier PO terdampak sudah dikonfirmasi.")
        if detail.harga_satuan == Decimal(str(impact["harga_baru"])):
            continue
        detail.harga_satuan = Decimal(str(impact["harga_baru"]))
        detail.subtotal = Decimal(str(detail.qty or 0)) * detail.harga_satuan
        updated_details += 1
        invoice_details = db.query(models.InvoiceDetail).join(
            models.Invoice,
            models.Invoice.id == models.InvoiceDetail.invoice_id,
        ).filter(
            models.Invoice.po_id == target_po.id,
            models.Invoice.status != models.InvoiceStatus.paid,
            models.InvoiceDetail.po_detail_id == detail.id,
        ).all()
        for invoice_detail in invoice_details:
            if invoice_detail.harga_beli != detail.harga_satuan:
                invoice_detail.harga_beli = detail.harga_satuan
                if invoice_detail.invoice.is_draft:
                    draft_invoice_ids_to_refresh.add(invoice_detail.invoice_id)

        if transaction and transaction.receipt_status == "pending":
            allocations = db.query(models.BelanjaPOAlokasi).join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            ).filter(
                models.BelanjaPOAlokasi.po_detail_id == detail.id,
                models.BelanjaPOAlokasi.status != "superseded",
                models.TransaksiBelanjDetail.transaksi_id == transaction.id,
            ).with_for_update().all()
            for allocation in allocations:
                allocation.harga_satuan = detail.harga_satuan
                allocation.subtotal = Decimal(str(allocation.qty_alokasi or 0)) * detail.harga_satuan
                allocation.detail.harga_satuan = detail.harga_satuan
                allocation.detail.subtotal = allocation.subtotal
            if transaction.hutang_id:
                updated_transaction_ids.add(transaction.id)

        db.add(models.PerubahanHargaLog(
            item_id=impact["item_id"],
            supplier_id=impact["supplier_id"],
            dapur_id=target_po.dapur_id,
            harga_lama=Decimal(str(line["harga_lama"])),
            harga_baru=Decimal(str(impact["harga_baru"])),
            sumber_transaksi_id=receipt.transaksi_id,
            sumber_nota=receipt.nomor_nota,
            po_terdampak=json.dumps([target_po.id]),
            user_id=user_id,
        ))

    for transaction_id in updated_transaction_ids:
        transaction = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.id == transaction_id
        ).with_for_update().first()
        if not transaction:
            raise ValueError("Transaksi estimasi PO terdampak tidak ditemukan.")
        transaction.total = sum(
            (Decimal(str(detail.subtotal or 0)) for detail in transaction.details),
            Decimal(0),
        )
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first()
        if not debt:
            raise ValueError("Hutang estimasi PO terdampak tidak ditemukan.")
        paid = Decimal(str(debt.jumlah_terbayar or 0))
        if transaction.total < paid:
            raise ValueError("Harga baru membuat estimasi hutang lebih kecil daripada pembayaran.")
        debt.jumlah = transaction.total
        debt.sisa = transaction.total - paid
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0 and transaction.total > 0
            else models.HutangStatus.sebagian if paid > 0
            else models.HutangStatus.belum_lunas
        )

    if draft_invoice_ids_to_refresh:
        from routers.invoice import _generate_and_save_pdf

        for invoice_id in draft_invoice_ids_to_refresh:
            invoice = db.get(models.Invoice, invoice_id)
            if invoice and invoice.status != models.InvoiceStatus.paid:
                _generate_and_save_pdf(invoice, db)

    return {"updated_details": updated_details, "po_ids": po_ids}


def _resolve_supplier_receipt_number(
    db: Session,
    transaction: models.TransaksiBelanja,
    po: models.PurchaseOrder,
    supplied_number: Optional[str],
) -> str:
    supplied_number = (supplied_number or "").strip()
    if supplied_number:
        return supplied_number
    receipt_count = db.query(func.count(models.POSupplierReceipt.id)).filter(
        models.POSupplierReceipt.transaksi_id == transaction.id
    ).scalar() or 0
    return f"AUTO-NOTA/{po.id}/{transaction.supplier_id}/{receipt_count + 1:03d}"


def _receipt_qty_in_po_unit(row) -> Decimal:
    return (
        Decimal(str(row.qty_diterima or 0))
        * Decimal(str(getattr(row, "faktor_konversi", 1) or 1))
    ).quantize(Decimal("0.001"))


def record_po_supplier_receipt(
    db: Session,
    po: models.PurchaseOrder,
    payload,
    user_id: int,
    *,
    final: bool,
):
    """Append one receipt note and update its supplier-level purchase aggregate."""
    locked_po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == po.id
    ).with_for_update().first()
    if not locked_po:
        raise ValueError("PO tidak ditemukan.")
    reconcile_po_supplier_transactions(db, locked_po)
    selected_supplier = db.get(models.Supplier, payload.supplier_id)
    if not selected_supplier:
        raise ValueError("Supplier tidak ditemukan.")
    selected_key = _supplier_key(selected_supplier.nama)
    _, canonical_by_key, _ = _po_supplier_group_data(db, locked_po)
    supplier = canonical_by_key.get(selected_key, selected_supplier)
    supplier_id = supplier.id
    transaction = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == locked_po.id,
        models.TransaksiBelanja.supplier_id == supplier_id,
    ).with_for_update().first()
    if not transaction:
        create_provisional_supplier_purchases(db, locked_po, user_id)
        db.flush()
        _, canonical_by_key, _ = _po_supplier_group_data(db, locked_po)
        supplier = canonical_by_key.get(selected_key, selected_supplier)
        supplier_id = supplier.id
        transaction = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == locked_po.id,
            models.TransaksiBelanja.supplier_id == supplier_id,
        ).with_for_update().first()
    if not transaction:
        raise ValueError("Transaksi estimasi untuk supplier ini tidak ditemukan.")
    if not transaction.hutang_id:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")
    nomor_nota = _resolve_supplier_receipt_number(
        db,
        transaction,
        locked_po,
        payload.nomor_nota,
    )

    details_by_id = {detail.id: detail for detail in locked_po.details}
    supplier_detail_ids = {
        detail.id
        for detail in locked_po.details
        if (
            detail_supplier := resolve_supplier_for_po_detail(
                db, detail, locked_po.dapur_id
            )
        )
        and _supplier_key(detail_supplier.nama) == selected_key
    }
    if not supplier_detail_ids:
        raise ValueError("Tidak ada detail PO yang terhubung ke supplier ini.")

    recorded_detail_ids = {
        row[0]
        for row in db.query(models.POSupplierReceiptDetail.po_detail_id).join(
            models.POSupplierReceipt,
            models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
        ).filter(
            models.POSupplierReceipt.transaksi_id == transaction.id,
            models.POSupplierReceipt.po_id == locked_po.id,
            models.POSupplierReceiptDetail.po_detail_id.in_(supplier_detail_ids),
        ).all()
    }
    late_receipt = transaction.receipt_status == "confirmed"
    if late_receipt and supplier_detail_ids.issubset(recorded_detail_ids):
        has_open_quantity = False
        for po_detail_id in supplier_detail_ids:
            po_detail = details_by_id[po_detail_id]
            remaining = (
                Decimal(str(po_detail.qty or 0))
                - _po_detail_received_qty(db, po_detail)
                - _po_detail_stock_qty(db, po_detail)
            )
            if remaining > 0:
                has_open_quantity = True
                break
        if not has_open_quantity:
            raise ValueError("Nota supplier untuk PO ini sudah dikonfirmasi final.")

    submitted_ids = [row.po_detail_id for row in payload.details if row.po_detail_id is not None]
    if len(submitted_ids) != len(set(submitted_ids)):
        raise ValueError("Baris PO pada nota tidak boleh dicatat lebih dari sekali.")
    if final and not supplier_detail_ids.issubset(set(submitted_ids)):
        raise ValueError("Konfirmasi final harus memuat semua baris PO supplier, termasuk qty nol.")

    has_received_qty = False
    received_by_detail = {}
    line_shortages = {}
    shortage_decisions = {}
    effective_final = final
    for row in payload.details:
        if row.po_detail_id is None:
            if row.qty_diterima <= 0:
                continue
            has_received_qty = True
            if not (row.nama_item or "").strip():
                raise ValueError("Nama item tambahan pada nota wajib diisi.")
            continue
        po_detail = details_by_id.get(row.po_detail_id)
        if po_detail is None or po_detail.id not in supplier_detail_ids:
            raise ValueError("Item PO tidak sesuai dengan supplier yang dipilih.")
        if (
            row.satuan
            and po_detail.satuan
            and row.satuan.strip().casefold() != po_detail.satuan.strip().casefold()
        ):
            raise ValueError(
                f"Satuan nota untuk {po_detail.nama_item_raw or 'item PO'} harus "
                f"sama dengan satuan PO ({po_detail.satuan}). Sistem tidak melakukan konversi."
            )

        current_received = _po_detail_received_qty(db, po_detail)
        received_by_detail[po_detail.id] = current_received
        qty_diterima_po = _receipt_qty_in_po_unit(row)
        if row.qty_diterima > 0 and qty_diterima_po <= 0:
            raise ValueError(
                f"Qty nota untuk {po_detail.nama_item_raw or 'item'} harus lebih dari 0."
            )
        cumulative_received = current_received + qty_diterima_po
        planned_qty = Decimal(str(po_detail.qty or 0))
        previous_stock_qty = _po_detail_stock_qty(db, po_detail)
        remaining_for_receipt = max(
            planned_qty - current_received - previous_stock_qty,
            Decimal(0),
        )
        if row.qty_diterima > 0 and current_received >= planned_qty:
            raise ValueError(
                f"{po_detail.nama_item_raw or 'Item PO'} sudah terpenuhi: "
                f"{current_received} {po_detail.satuan or 'unit'} diterima dari PO. "
                "Jangan catat ulang qty yang sudah dibeli."
            )
        if qty_diterima_po > remaining_for_receipt:
            raise ValueError(
                f"Qty nota melebihi sisa PO yang belum diterima atau dipenuhi stok untuk "
                f"{po_detail.nama_item_raw or 'item'}."
            )
        if row.qty_diterima > 0:
            has_received_qty = True

        shortage = max(
            planned_qty - cumulative_received - previous_stock_qty,
            Decimal(0),
        )
        line_shortages[po_detail.id] = shortage
        action = row.shortage_action if final and shortage > 0 else None
        if final and shortage > 0:
            if action not in {"cancel", "follow_up", "transfer", "stock"}:
                raise ValueError(
                    f"Pilih keputusan untuk sisa qty {po_detail.nama_item_raw or 'item'}."
                )
            target_po = None
            if action == "transfer":
                if not row.target_po_id:
                    raise ValueError("Pilih PO draft tujuan untuk memindahkan sisa qty.")
                target_po = db.query(models.PurchaseOrder).filter(
                    models.PurchaseOrder.id == row.target_po_id
                ).with_for_update().first()
                if (
                    not target_po
                    or target_po.id == locked_po.id
                    or target_po.status != models.POStatus.draft
                    or target_po.dapur_id != locked_po.dapur_id
                    or target_po.tanggal_po <= locked_po.tanggal_po
                ):
                    raise ValueError(
                        "PO tujuan harus PO draft dapur yang sama dengan tanggal setelah PO sumber."
                    )
            elif row.target_po_id:
                raise ValueError("PO tujuan hanya boleh diisi untuk keputusan pindah.")
            if action == "follow_up":
                effective_final = False
            shortage_decisions[po_detail.id] = {
                "qty_kurang": shortage,
                "action": action,
                "target_po": target_po,
            }
        elif row.shortage_action or row.target_po_id:
            raise ValueError("Keputusan sisa qty hanya dapat dipilih jika masih ada qty kurang.")

    if not final and not has_received_qty:
        raise ValueError("Nota sebagian harus mencatat minimal satu qty diterima.")

    debt = db.query(models.HutangSupplier).filter(
        models.HutangSupplier.id == transaction.hutang_id
    ).with_for_update().first()
    if not debt:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")

    first_receipt = transaction.receipt_confirmed_at is None
    estimated_by_po_detail = {}
    if first_receipt:
        for estimated_detail in list(transaction.details):
            for allocation in estimated_detail.alokasi:
                if allocation.po_id == locked_po.id:
                    estimated_by_po_detail[allocation.po_detail_id] = (
                        estimated_detail,
                        allocation,
                    )

    receipt = models.POSupplierReceipt(
        transaksi_id=transaction.id,
        po_id=locked_po.id,
        supplier_id=supplier_id,
        nomor_nota=nomor_nota,
        tanggal_nota=payload.tanggal_nota,
        is_final=effective_final,
        created_by=user_id,
    )
    db.add(receipt)
    db.flush()

    for row in payload.details:
        po_detail = details_by_id.get(row.po_detail_id) if row.po_detail_id else None
        if row.qty_diterima <= 0 and po_detail is None:
            continue
        item_id = row.item_id or (_resolve_item_id(db, po_detail) if po_detail else None)
        name = (
            (po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else "Item PO"))
            if po_detail else row.nama_item.strip()
        )
        unit = (po_detail.satuan or row.satuan) if po_detail else row.satuan
        subtotal = row.qty_diterima * row.harga_satuan
        qty_diterima_po = _receipt_qty_in_po_unit(row) if po_detail else row.qty_diterima
        harga_satuan_po = (
            (subtotal / qty_diterima_po).quantize(Decimal("0.01"))
            if qty_diterima_po > 0 else Decimal(0)
        )
        if row.qty_diterima > 0:
            previous = estimated_by_po_detail.pop(po_detail.id, None) if first_receipt and po_detail else None
            if previous:
                transaction_detail, allocation = previous
                transaction_detail.item_id = item_id
                transaction_detail.nama_item = name
                transaction_detail.satuan = unit
                transaction_detail.qty_beli = row.qty_diterima
                transaction_detail.harga_satuan = row.harga_satuan
                transaction_detail.subtotal = subtotal
                allocation.qty_alokasi = qty_diterima_po
                allocation.harga_satuan = harga_satuan_po
                allocation.subtotal = subtotal
                allocation.status = "active"
                allocation.keterangan = None
            else:
                transaction_detail = models.TransaksiBelanjDetail(
                    transaksi_id=transaction.id,
                    item_id=item_id,
                    nama_item=name,
                    satuan=unit,
                    qty_beli=row.qty_diterima,
                    harga_satuan=row.harga_satuan,
                    subtotal=subtotal,
                )
                db.add(transaction_detail)
                db.flush()
                if po_detail:
                    db.add(models.BelanjaPOAlokasi(
                        detail_id=transaction_detail.id,
                        po_id=locked_po.id,
                        po_detail_id=po_detail.id,
                        qty_alokasi=qty_diterima_po,
                        harga_satuan=harga_satuan_po,
                        subtotal=subtotal,
                    ))
                else:
                    db.add(models.BelanjaPOTambahan(
                        detail_id=transaction_detail.id,
                        po_id=locked_po.id,
                        qty_alokasi=row.qty_diterima,
                        harga_satuan=row.harga_satuan,
                        subtotal=subtotal,
                    ))
        elif first_receipt and po_detail:
            previous = estimated_by_po_detail.pop(po_detail.id, None)
            if previous:
                transaction_detail, allocation = previous
                transaction_detail.qty_beli = Decimal(0)
                transaction_detail.subtotal = Decimal(0)
                allocation.qty_alokasi = Decimal(0)
                allocation.subtotal = Decimal(0)
                allocation.status = "active"

        decision = shortage_decisions.get(po_detail.id, {}) if po_detail else {}
        db.add(models.POSupplierReceiptDetail(
            receipt_id=receipt.id,
            po_detail_id=po_detail.id if po_detail else None,
            item_id=item_id,
            nama_item=name,
            satuan=unit,
            qty_diterima=row.qty_diterima,
            faktor_konversi=Decimal(1),
            harga_satuan=row.harga_satuan,
            subtotal=subtotal,
            tambahan=po_detail is None,
            harga_rencana=(
                Decimal(str(po_detail.harga_satuan or 0))
                if po_detail else row.harga_satuan
            ),
            qty_kurang=line_shortages.get(po_detail.id, Decimal(0)) if po_detail else Decimal(0),
            shortage_action=decision.get("action"),
            target_po_id=decision["target_po"].id if decision.get("target_po") else None,
        ))

    for transaction_detail, allocation in estimated_by_po_detail.values():
        transaction_detail.qty_beli = Decimal(0)
        transaction_detail.subtotal = Decimal(0)
        allocation.qty_alokasi = Decimal(0)
        allocation.subtotal = Decimal(0)

    destination_pos = {}
    for po_detail_id, decision in shortage_decisions.items():
        po_detail = details_by_id[po_detail_id]
        action = decision["action"]
        shortage = decision["qty_kurang"]
        received_total = received_by_detail[po_detail_id] + sum(
            (
                _receipt_qty_in_po_unit(row)
                for row in payload.details
                if row.po_detail_id == po_detail_id
            ),
            Decimal(0),
        )
        if action in {"cancel", "transfer"}:
            po_detail.qty = received_total + _po_detail_stock_qty(db, po_detail)
            po_detail.subtotal = received_total * Decimal(str(po_detail.harga_satuan or 0))
            if action == "transfer":
                target_po = decision["target_po"]
                destination_pos[target_po.id] = target_po
                target_detail = next(
                    (
                        detail for detail in target_po.details
                        if (
                            detail_supplier := resolve_supplier_for_po_detail(
                                db, detail, target_po.dapur_id
                            )
                        )
                        and _supplier_key(detail_supplier.nama) == selected_key
                        and (
                            detail.item_id == po_detail.item_id
                            if po_detail.item_id is not None
                            else (detail.nama_item_raw or "").strip().casefold()
                            == (po_detail.nama_item_raw or "").strip().casefold()
                        )
                    ),
                    None,
                )
                if target_detail:
                    target_detail.qty = Decimal(str(target_detail.qty or 0)) + shortage
                else:
                    target_detail = models.PODetail(
                        po_id=target_po.id,
                        supplier_id=supplier_id,
                        item_id=po_detail.item_id,
                        nama_item_raw=po_detail.nama_item_raw,
                        qty=shortage,
                        satuan=po_detail.satuan,
                        harga_satuan=po_detail.harga_satuan,
                        harga_jual=po_detail.harga_jual,
                        subtotal=shortage * Decimal(str(po_detail.harga_satuan or 0)),
                        catatan=f"Sisa qty dipindahkan dari PO {locked_po.nomor_po}",
                    )
                    target_po.details.append(target_detail)
                target_detail.subtotal = (
                    Decimal(str(target_detail.qty or 0))
                    * Decimal(str(target_detail.harga_satuan or 0))
                )

        if action in {"cancel", "transfer", "stock"}:
            if action == "cancel":
                resolution_note = (
                    f"Sisa qty {shortage} dibatalkan dari nota {nomor_nota}."
                )
            elif action == "transfer":
                resolution_note = (
                    f"Sisa qty {shortage} dipindahkan ke PO {decision['target_po'].nomor_po}."
                )
            else:
                resolution_note = (
                    f"Sisa qty {shortage} tidak dibeli karena tersedia stok gudang; "
                    "qty PO dipertahankan."
                )
            for allocation in db.query(models.BelanjaPOAlokasi).filter(
                models.BelanjaPOAlokasi.po_detail_id == po_detail_id,
                models.BelanjaPOAlokasi.po_id == locked_po.id,
            ).all():
                allocation.status = "shortage_resolved"
                allocation.keterangan = resolution_note

    locked_po.total_nilai = sum(
        Decimal(str(detail.qty or 0))
        * Decimal(str(detail.harga_jual or detail.harga_satuan or 0))
        for detail in locked_po.details
    )
    for target_po in destination_pos.values():
        target_po.total_nilai = sum(
            Decimal(str(detail.qty or 0))
            * Decimal(str(detail.harga_jual or detail.harga_satuan or 0))
            for detail in target_po.details
        )

    db.flush()
    transaction.total = Decimal(str(
        db.query(func.coalesce(func.sum(models.TransaksiBelanjDetail.subtotal), 0))
        .filter(models.TransaksiBelanjDetail.transaksi_id == transaction.id)
        .scalar()
        or 0
    ))
    transaction.tanggal_belanja = payload.tanggal_nota
    transaction.nomor_nota_supplier = nomor_nota
    transaction.receipt_status = "confirmed" if effective_final else "partial"
    if transaction.receipt_confirmed_at is None:
        transaction.receipt_confirmed_at = datetime.now()
    if effective_final:
        transaction.receipt_finalized_at = datetime.now()
    else:
        transaction.receipt_finalized_at = None
    transaction.catatan = (
        f"Nota supplier {nomor_nota} "
        f"{'dikonfirmasi final' if effective_final else 'dicatat sebagian'} dari PO {locked_po.nomor_po}."
    )

    paid = Decimal(str(debt.jumlah_terbayar or 0))
    if transaction.total < paid:
        raise ValueError(
            "Nilai nota aktual lebih kecil dari pembayaran yang sudah tercatat; "
            "perlu penanganan kelebihan bayar."
        )
    transaction.status = (
        models.BelanjaStatus.lunas if transaction.total > 0 and transaction.total == paid
        else models.BelanjaStatus.sebagian if paid > 0
        else models.BelanjaStatus.draft
    )
    terms = max(int(supplier.terms_pembayaran or 0), 0) if supplier else 0
    debt.tanggal = payload.tanggal_nota
    debt.jatuh_tempo = payload.tanggal_nota + timedelta(days=terms)
    debt.jumlah = transaction.total
    debt.sisa = transaction.total - paid
    debt.status = (
        models.HutangStatus.lunas if debt.sisa == 0 and transaction.total > 0
        else models.HutangStatus.sebagian if paid > 0
        else models.HutangStatus.belum_lunas
    )

    from routers.belanja import sync_po_and_invoice_from_belanja
    sync_po_and_invoice_from_belanja(db, [locked_po.id], user_id)
    refresh_po_supplier_receipt_statuses(db, locked_po)
    return transaction


def confirm_po_supplier_receipt(
    db: Session,
    po: models.PurchaseOrder,
    payload,
    user_id: int,
):
    reconcile_po_supplier_transactions(db, po)
    selected_supplier = db.get(models.Supplier, payload.supplier_id)
    if not selected_supplier:
        raise ValueError("Supplier tidak ditemukan.")
    selected_key = _supplier_key(selected_supplier.nama)
    _, canonical_by_key, _ = _po_supplier_group_data(db, po)
    supplier = canonical_by_key.get(selected_key, selected_supplier)
    supplier_id = supplier.id
    transaction = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == po.id,
        models.TransaksiBelanja.supplier_id == supplier_id,
    ).with_for_update().first()
    if not transaction:
        raise ValueError("Transaksi estimasi untuk supplier ini tidak ditemukan.")
    if transaction.receipt_confirmed_at:
        raise ValueError("Nota supplier untuk PO ini sudah dikonfirmasi.")
    if not transaction.hutang_id:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")
    nomor_nota = _resolve_supplier_receipt_number(
        db,
        transaction,
        po,
        payload.nomor_nota,
    )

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
            if (
                not detail
                or _supplier_key(supplier_by_detail[detail.id].nama) != selected_key
            ):
                raise ValueError("Item PO tidak sesuai dengan supplier yang dipilih.")
        elif row.qty_diterima > 0 and not (row.nama_item or "").strip():
            raise ValueError("Nama item tambahan pada nota wajib diisi.")
        if row.qty_diterima > 0 and row.po_detail_id is not None:
            po_detail = po_details[row.po_detail_id]
            if (
                row.satuan
                and po_detail.satuan
                and row.satuan.strip().casefold() != po_detail.satuan.strip().casefold()
            ):
                raise ValueError(
                    f"Satuan nota untuk {po_detail.nama_item_raw or 'item PO'} harus "
                    f"sama dengan satuan PO ({po_detail.satuan}). Sistem tidak melakukan konversi."
                )
            qty_in_po_unit = _receipt_qty_in_po_unit(row)
            if qty_in_po_unit <= 0:
                raise ValueError("Qty nota harus lebih dari 0.")
            actual_allocated = db.query(
                func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
            ).join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            ).join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            ).filter(
                models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
                models.BelanjaPOAlokasi.status != "superseded",
                models.TransaksiBelanjDetail.transaksi_id != transaction.id,
                _confirmed_po_allocation_filter(po.id),
            ).scalar()
            remaining = max(
                Decimal(str(po_detail.qty or 0))
                - Decimal(str(actual_allocated or 0)),
                Decimal(0),
            )
            if qty_in_po_unit > remaining:
                raise ValueError(
                    f"{po_detail.nama_item_raw or 'Item PO'} hanya tersisa "
                    f"{remaining} {po_detail.satuan or 'unit'}; qty nota yang sudah "
                    "tercatat tidak boleh dimasukkan ulang."
                )

    debt = db.query(models.HutangSupplier).filter(
        models.HutangSupplier.id == transaction.hutang_id
    ).first()
    if not debt:
        raise ValueError("Hutang supplier otomatis tidak ditemukan.")

    estimated_by_po_detail = {
        allocation.po_detail_id: (detail, allocation)
        for detail in transaction.details
        for allocation in detail.alokasi
        if allocation.po_id == po.id
    }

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
            if row.po_detail_id is not None:
                previous = estimated_by_po_detail.pop(row.po_detail_id, None)
                if previous:
                    detail, allocation = previous
                    detail.qty_beli = Decimal(0)
                    detail.subtotal = Decimal(0)
                    allocation.qty_alokasi = Decimal(0)
                    allocation.subtotal = Decimal(0)
            continue
        po_detail = po_details.get(row.po_detail_id) if row.po_detail_id is not None else None
        item_id = row.item_id or (_resolve_item_id(db, po_detail) if po_detail else None)
        nama_item = (
            row.nama_item.strip() if row.po_detail_id is None
            else (po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else row.nama_item or "Item PO"))
        )
        previous = estimated_by_po_detail.pop(po_detail.id, None) if po_detail else None
        if previous:
            detail, previous_allocation = previous
            detail.item_id = item_id
            detail.nama_item = nama_item
            detail.satuan = row.satuan or (po_detail.satuan if po_detail else None)
            detail.qty_beli = qty
            detail.harga_satuan = row.harga_satuan
            detail.subtotal = qty * row.harga_satuan
        else:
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
            ).join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            ).join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            ).filter(
                models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
                models.BelanjaPOAlokasi.status != "superseded",
                models.TransaksiBelanjDetail.transaksi_id != transaction.id,
                _confirmed_po_allocation_filter(po.id),
            ).scalar()
            remaining_planned = max(
                Decimal(str(po_detail.qty or 0)) - Decimal(str(other_allocated or 0)),
                Decimal(0),
            )
            qty_in_po_unit = _receipt_qty_in_po_unit(row)
            planned_qty = min(qty_in_po_unit, remaining_planned)
            unit_price_in_po = (
                (qty * row.harga_satuan / qty_in_po_unit).quantize(Decimal("0.01"))
                if qty_in_po_unit > 0 else Decimal(0)
            )
            planned_subtotal = (
                qty * row.harga_satuan * planned_qty / qty_in_po_unit
                if qty_in_po_unit > 0 else Decimal(0)
            ).quantize(Decimal("0.01"))
            if planned_qty > 0:
                if previous:
                    previous_allocation.qty_alokasi = planned_qty
                    previous_allocation.harga_satuan = unit_price_in_po
                    previous_allocation.subtotal = planned_subtotal
                    previous_allocation.status = "active"
                    previous_allocation.keterangan = None
                else:
                    db.add(models.BelanjaPOAlokasi(
                        detail_id=detail.id,
                        po_id=po.id,
                        po_detail_id=po_detail.id,
                        qty_alokasi=planned_qty,
                        harga_satuan=unit_price_in_po,
                        subtotal=planned_subtotal,
                    ))
            elif previous:
                previous_allocation.qty_alokasi = Decimal(0)
                previous_allocation.subtotal = Decimal(0)
            extra_qty = max(
                qty - planned_qty,
                Decimal(0),
            )
            extra_subtotal = qty * row.harga_satuan - planned_subtotal
        else:
            extra_qty = qty
            extra_subtotal = qty * row.harga_satuan

        if extra_qty > 0:
            db.add(models.BelanjaPOTambahan(
                detail_id=detail.id,
                po_id=po.id,
                qty_alokasi=extra_qty,
                harga_satuan=row.harga_satuan,
                subtotal=extra_subtotal,
            ))

    for detail, allocation in estimated_by_po_detail.values():
        detail.qty_beli = Decimal(0)
        detail.subtotal = Decimal(0)
        allocation.qty_alokasi = Decimal(0)
        allocation.subtotal = Decimal(0)

    transaction.total = new_total
    transaction.tanggal_belanja = payload.tanggal_terima
    transaction.nomor_nota_supplier = nomor_nota
    transaction.receipt_confirmed_at = func.now()
    transaction.receipt_status = "confirmed"
    transaction.receipt_finalized_at = func.now()
    transaction.catatan = f"Nota supplier {nomor_nota} dikonfirmasi dari PO {po.nomor_po}."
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
