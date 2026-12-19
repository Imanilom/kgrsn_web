"""Canonical financial definitions and invoice-to-purchase reconciliation."""

import calendar
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import func, or_
from sqlalchemy.orm import joinedload, selectinload

import models


INVOICE_INCLUDED_STATUSES = frozenset(
    (models.InvoiceStatus.paid, models.InvoiceStatus.unpaid)
)
INVOICE_DRAFT_INCLUDED_BY_DEFAULT = False
INVOICE_REVENUE_BASIS = "InvoiceDetail.qty * InvoiceDetail.harga_jual"
INVOICE_PURCHASE_BASIS = "InvoiceDetail.qty * InvoiceDetail.harga_beli"
ACTUAL_PURCHASE_DATE_BASIS = "TransaksiBelanja.tanggal_belanja"
SUPPLIER_DEBT_DATE_BASIS = "HutangSupplier.tanggal"
OPERATING_COST_DATE_BASIS = "OperasionalCost.tanggal"
HPP_PO_TYPE = models.JenisPO.bahan_baku
OPERATING_PO_TYPE = models.JenisPO.ops
ESTIMATE_DEFINITION = (
    "TransaksiBelanja.auto_po_id is set and receipt_confirmed_at is empty"
)
LATE_NOTE_WARNING_DAYS = 7
PENDING_TRANSFER_DEFINITION = (
    "MutasiKas.jenis=debit, non_pembelian_kategori empty, no linked actual BLJ"
)

CAUSE_LABELS = {
    "estimate_pending": "Estimasi PO belum dikonfirmasi",
    "actual_qty_below_po": "Qty aktual lebih kecil daripada qty PO",
    "warehouse_stock_confirmed": "Kekurangan tercatat sebagai stok gudang",
    "extra_items": "Item tambahan di luar baris PO",
    "purchase_without_allocation": "Transaksi belanja tanpa alokasi/PO",
    "draft_invoice": "Invoice draft dikecualikan",
    "cancelled_invoice": "Invoice cancelled dikecualikan",
    "date_reference_difference": "Perbedaan acuan tanggal PO/invoice/nota",
    "debt_purchase_mismatch": "Hutang tidak sinkron dengan transaksi belanja",
    "duplicate_candidate": "Kandidat data duplikat (perlu verifikasi)",
    "allocation_exceeds_detail": "Alokasi melebihi nilai detail transaksi",
    "unexplained_residual": "Sisa selisih belum terjelaskan",
}

DEBT_TO_PURCHASE_STATUS = {
    models.HutangStatus.belum_lunas: models.BelanjaStatus.draft,
    models.HutangStatus.sebagian: models.BelanjaStatus.sebagian,
    models.HutangStatus.lunas: models.BelanjaStatus.lunas,
}
CENT = Decimal("0.01")
ZERO = Decimal("0")
OLD_AUTOPAY_NOTE = (
    "pelunasan otomatis (sinkronisasi transaksi belanja"
)


def decimal_value(value):
    return Decimal(str(value)) if value is not None else ZERO


def status_value(value):
    return value.value if hasattr(value, "value") else value


def money_value(value):
    return float(decimal_value(value).quantize(CENT))


def month_bounds(month):
    """Return inclusive date bounds for the required YYYY-MM reporting month."""
    try:
        year_text, month_text = month.split("-", maxsplit=1)
        year, month_number = int(year_text), int(month_text)
        if len(year_text) != 4 or len(month_text) != 2 or not 1 <= month_number <= 12:
            raise ValueError
    except (AttributeError, TypeError, ValueError):
        raise ValueError("bulan harus berformat YYYY-MM") from None
    return (
        date(year, month_number, 1),
        date(year, month_number, calendar.monthrange(year, month_number)[1]),
    )


def is_period_marked_reported(db, month):
    month_bounds(month)
    return db.query(models.LaporanKeuanganAuditLog.id).filter(
        models.LaporanKeuanganAuditLog.action == "period_marked_reported",
        models.LaporanKeuanganAuditLog.entity_type == "period",
        models.LaporanKeuanganAuditLog.entity_id == int(month.replace("-", "")),
    ).first() is not None


def mark_period_reported(db, month, actor_id):
    month_bounds(month)
    if is_period_marked_reported(db, month):
        return False
    month_id = int(month.replace("-", ""))
    db.add(models.LaporanKeuanganAuditLog(
        action="period_marked_reported",
        entity_type="period",
        entity_id=month_id,
        actor_id=actor_id,
        before_values={"dilaporkan": False},
        after_values={"dilaporkan": True},
        details={"bulan": month},
    ))
    return True


def invoice_is_included(invoice, include_draft=INVOICE_DRAFT_INCLUDED_BY_DEFAULT):
    """Default reports include paid/unpaid official invoices, never cancelled."""
    return invoice.status in INVOICE_INCLUDED_STATUSES and (
        include_draft or not bool(invoice.is_draft)
    )


def invoice_line_values(detail):
    """Return revenue and purchase cost using the invoice's stored billed qty."""
    quantity = decimal_value(detail.qty)
    return (
        quantity * decimal_value(detail.harga_jual),
        quantity * decimal_value(detail.harga_beli),
    )


def is_actual_purchase(transaction):
    """Pending auto-PO estimates are not actual purchases."""
    return not (
        transaction.auto_po_id is not None
        and transaction.receipt_confirmed_at is None
    )


def actual_purchase_query(db, start_date, end_date):
    """Canonical BLJ query by note date, excluding unconfirmed PO estimates."""
    return db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.tanggal_belanja >= start_date,
        models.TransaksiBelanja.tanggal_belanja <= end_date,
        actual_purchase_filter(),
    )


def actual_purchase_filter():
    """SQL predicate matching the canonical actual-versus-estimate definition."""
    return or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    )


def pending_transfers_without_actual_note(db, start_date, end_date, dapur_ids=None):
    """Return debits not classified as non-purchase and without an actual BLJ link."""
    linked_actual_transaction = db.query(
        models.MutasiKasTransaksi.mutasi_kas_id
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id
        == models.MutasiKasTransaksi.transaksi_belanja_id,
    ).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == models.MutasiKas.id,
        actual_purchase_filter(),
    ).exists()
    legacy_actual_transaction = db.query(
        models.TransaksiBelanja.id
    ).filter(
        models.TransaksiBelanja.id == models.MutasiKas.transaksi_belanja_id,
        actual_purchase_filter(),
    ).exists()
    query = db.query(models.MutasiKas).filter(
        models.MutasiKas.tanggal >= start_date,
        models.MutasiKas.tanggal <= end_date,
        models.MutasiKas.jenis == "debit",
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.non_pembelian_kategori.is_(None),
        ~or_(linked_actual_transaction, legacy_actual_transaction),
    )
    if dapur_ids:
        selected_po_ids = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.dapur_id.in_(dapur_ids)
        )
        query = query.filter(
            db.query(models.MutasiKasPO.mutasi_kas_id).filter(
                models.MutasiKasPO.mutasi_kas_id == models.MutasiKas.id,
                models.MutasiKasPO.po_id.in_(selected_po_ids),
            ).exists()
        )
    return query.order_by(models.MutasiKas.tanggal, models.MutasiKas.id).all()


def _purchase_options():
    return (
        joinedload(models.TransaksiBelanja.auto_po),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po)
        .joinedload(models.PurchaseOrder.dapur),
        selectinload(models.TransaksiBelanja.details)
        .selectinload(models.TransaksiBelanjDetail.alokasi_tambahan)
        .joinedload(models.BelanjaPOTambahan.po)
        .joinedload(models.PurchaseOrder.dapur),
    )


def _line_total(detail):
    return decimal_value(detail.subtotal) or (
        decimal_value(detail.qty_beli) * decimal_value(detail.harga_satuan)
    )


def _allocation_total(allocation):
    return decimal_value(allocation.subtotal) or (
        decimal_value(allocation.qty_alokasi) * decimal_value(allocation.harga_satuan)
    )


def _active_allocations(detail):
    return [
        allocation for allocation in detail.alokasi
        if allocation.status != "superseded"
    ]


def transaction_po_ids(transaction):
    po_ids = {
        allocation.po_id
        for detail in transaction.details
        for allocation in _active_allocations(detail)
    }
    po_ids.update(
        allocation.po_id
        for detail in transaction.details
        for allocation in detail.alokasi_tambahan
    )
    if transaction.auto_po_id is not None:
        po_ids.add(transaction.auto_po_id)
    return po_ids


def transaction_kitchen_ids(transaction):
    kitchen_ids = {
        allocation.po.dapur_id
        for detail in transaction.details
        for allocation in _active_allocations(detail)
        if allocation.po is not None
    }
    kitchen_ids.update(
        allocation.po.dapur_id
        for detail in transaction.details
        for allocation in detail.alokasi_tambahan
        if allocation.po is not None
    )
    if transaction.auto_po is not None:
        kitchen_ids.add(transaction.auto_po.dapur_id)
    return kitchen_ids


def transaction_actual_for_kitchen(transaction, dapur_id):
    """Attribute actual detail value to a selected kitchen where possible."""
    return transaction_actual_for_kitchens(transaction, {dapur_id})


def transaction_actual_for_kitchens(transaction, dapur_ids):
    """Attribute actual detail value to selected kitchens without duplicating splits."""
    dapur_ids = set(dapur_ids)
    amount = ZERO
    for detail in transaction.details:
        detail_total = _line_total(detail)
        selected_allocated = ZERO
        all_allocated = ZERO
        linked_kitchens = set()
        for allocation in _active_allocations(detail):
            value = _allocation_total(allocation)
            all_allocated += value
            if allocation.po is not None:
                linked_kitchens.add(allocation.po.dapur_id)
                if allocation.po.dapur_id in dapur_ids:
                    selected_allocated += value
        for extra in detail.alokasi_tambahan:
            value = _allocation_total(extra)
            all_allocated += value
            if extra.po is not None:
                linked_kitchens.add(extra.po.dapur_id)
                if extra.po.dapur_id in dapur_ids:
                    selected_allocated += value
        if transaction.auto_po is not None:
            linked_kitchens.add(transaction.auto_po.dapur_id)
        unallocated = max(detail_total - all_allocated, ZERO)
        if linked_kitchens and linked_kitchens.issubset(dapur_ids):
            selected_allocated += unallocated
        amount += selected_allocated
    if not transaction.details and transaction.auto_po_id is not None:
        if transaction.auto_po and transaction.auto_po.dapur_id in dapur_ids:
            return decimal_value(transaction.total)
    return amount


def _expected_debt_status(total, paid):
    if total > ZERO and paid >= total:
        return models.HutangStatus.lunas
    if paid > ZERO:
        return models.HutangStatus.sebagian
    return models.HutangStatus.belum_lunas


def find_safe_debt_status_repairs(db, month=None, dapur_id=None):
    """Find status/remainder repairs proven by matching purchase and payment totals."""
    start_date, end_date = month_bounds(month) if month else (None, None)
    debts = (
        db.query(models.HutangSupplier)
        .options(selectinload(models.HutangSupplier.pembayaran_list))
        .order_by(models.HutangSupplier.id)
        .all()
    )
    if not debts:
        return []
    linked_transactions = (
        db.query(models.TransaksiBelanja)
        .options(*_purchase_options())
        .filter(
            models.TransaksiBelanja.hutang_id.in_([debt.id for debt in debts])
        )
        .order_by(models.TransaksiBelanja.id)
        .all()
    )
    transactions_by_debt = defaultdict(list)
    for transaction in linked_transactions:
        transactions_by_debt[transaction.hutang_id].append(transaction)

    repairs = []
    for debt in debts:
        linked = transactions_by_debt.get(debt.id, [])
        if not linked:
            continue
        if start_date and not (
            start_date <= debt.tanggal <= end_date
            or any(
                start_date <= transaction.tanggal_belanja <= end_date
                for transaction in linked
            )
        ):
            continue
        if any(not is_actual_purchase(item) for item in linked):
            continue
        if any(item.supplier_id != debt.supplier_id for item in linked):
            continue
        kitchen_ids = set()
        for transaction in linked:
            kitchen_ids.update(transaction_kitchen_ids(transaction))
        if dapur_id is not None and (
            dapur_id not in kitchen_ids or len(kitchen_ids) > 1
        ):
            continue

        purchase_total = sum(
            (decimal_value(item.total) for item in linked), ZERO
        )
        debt_total = decimal_value(debt.jumlah)
        paid = decimal_value(debt.jumlah_terbayar)
        payment_total = sum(
            (
                decimal_value(payment.jumlah_bayar)
                for payment in debt.pembayaran_list
            ),
            ZERO,
        )
        if (
            purchase_total <= ZERO
            or abs(debt_total - purchase_total) > CENT
            or abs(paid - payment_total) > CENT
            or paid < ZERO
            or paid > debt_total
            or any(
                OLD_AUTOPAY_NOTE in (payment.catatan or "").lower()
                for payment in debt.pembayaran_list
            )
        ):
            continue

        remaining = max(debt_total - paid, ZERO)
        debt_status = _expected_debt_status(debt_total, paid)
        purchase_status = DEBT_TO_PURCHASE_STATUS[debt_status]
        changed_transactions = [
            item for item in linked if item.status != purchase_status
        ]
        if (
            abs(decimal_value(debt.sisa) - remaining) <= CENT
            and debt.status == debt_status
            and not changed_transactions
        ):
            continue
        repairs.append(
            {
                "debt": debt,
                "transactions": linked,
                "remaining": remaining,
                "debt_status": debt_status,
                "purchase_status": purchase_status,
                "kitchen_ids": sorted(kitchen_ids),
            }
        )
    return repairs


def apply_safe_debt_status_repairs(db, actor_id, month=None, dapur_id=None):
    """Repair safe status/remainder fields; never synthesize payment history."""
    repairs = find_safe_debt_status_repairs(db, month=month, dapur_id=dapur_id)
    changed = []
    for repair in repairs:
        debt = repair["debt"]
        linked = repair["transactions"]
        before = {
            "hutang": {
                "jumlah": str(debt.jumlah),
                "jumlah_terbayar": str(debt.jumlah_terbayar),
                "sisa": str(debt.sisa),
                "status": status_value(debt.status),
            },
            "transaksi": [
                {"id": item.id, "status": status_value(item.status)}
                for item in linked
            ],
        }
        debt.sisa = repair["remaining"]
        debt.status = repair["debt_status"]
        for transaction in linked:
            transaction.status = repair["purchase_status"]
        after = {
            "hutang": {
                "jumlah": str(debt.jumlah),
                "jumlah_terbayar": str(debt.jumlah_terbayar),
                "sisa": str(debt.sisa),
                "status": status_value(debt.status),
            },
            "transaksi": [
                {"id": item.id, "status": status_value(item.status)}
                for item in linked
            ],
        }
        db.add(
            models.LaporanKeuanganAuditLog(
                action="safe_debt_status_sync",
                entity_type="hutang_supplier",
                entity_id=debt.id,
                actor_id=actor_id,
                before_values=before,
                after_values=after,
                details={
                    "transaksi_ids": [item.id for item in linked],
                    "periode": month,
                    "dapur_id": dapur_id,
                },
            )
        )
        changed.append(
            {
                "hutang_id": debt.id,
                "transaksi_ids": [item.id for item in linked],
                "jumlah": money_value(debt.jumlah),
                "terbayar": money_value(debt.jumlah_terbayar),
                "sisa": money_value(debt.sisa),
                "status": status_value(debt.status),
            }
        )
    return changed


def _period_key(value, monthly):
    if monthly:
        return value.strftime("%Y-%m")
    week_start = value - timedelta(days=value.weekday())
    return week_start.strftime("%Y-W%W")


def _period_ranges(start_date, end_date, monthly):
    ranges = []
    cursor = start_date
    while cursor <= end_date:
        if monthly:
            period_start = cursor.replace(day=1)
            if cursor.month == 12:
                next_start = date(cursor.year + 1, 1, 1)
            else:
                next_start = date(cursor.year, cursor.month + 1, 1)
            period_end = next_start - timedelta(days=1)
        else:
            period_start = cursor - timedelta(days=cursor.weekday())
            period_end = period_start + timedelta(days=6)
        visible_start = max(period_start, start_date)
        visible_end = min(period_end, end_date)
        ranges.append(
            {
                "key": _period_key(visible_start, monthly),
                "start": visible_start,
                "end": visible_end,
            }
        )
        cursor = visible_end + timedelta(days=1)
    return ranges


def _purchase_value_for_filters(transaction, dapur_ids=None, jenis_invoice=None):
    if not dapur_ids and jenis_invoice is None:
        return decimal_value(transaction.total)
    dapur_ids = set(dapur_ids or [])
    value = ZERO
    all_po_ids = transaction_po_ids(transaction)
    all_linked_po_ids = set(all_po_ids)
    if transaction.auto_po_id is not None:
        all_linked_po_ids.add(transaction.auto_po_id)
    included_po_ids = set()
    for po_id in all_linked_po_ids:
        po = transaction.auto_po if po_id == transaction.auto_po_id else None
        if po is None:
            for detail in transaction.details:
                for allocation in _active_allocations(detail):
                    if allocation.po_id == po_id:
                        po = allocation.po
                        break
                if po is not None:
                    break
                for allocation in detail.alokasi_tambahan:
                    if allocation.po_id == po_id:
                        po = allocation.po
                        break
                if po is not None:
                    break
        if po is None:
            continue
        if dapur_ids and po.dapur_id not in dapur_ids:
            continue
        if jenis_invoice is not None and po.jenis_po != jenis_invoice:
            continue
        included_po_ids.add(po_id)

    for detail in transaction.details:
        allocated_total = ZERO
        included_total = ZERO
        for allocation in _active_allocations(detail):
            amount = _allocation_total(allocation)
            allocated_total += amount
            if allocation.po_id in included_po_ids:
                included_total += amount
        for extra in detail.alokasi_tambahan:
            amount = _allocation_total(extra)
            allocated_total += amount
            if extra.po_id in included_po_ids:
                included_total += amount
        unallocated = max(_line_total(detail) - allocated_total, ZERO)
        if included_po_ids and all_linked_po_ids.issubset(included_po_ids):
            included_total += unallocated
        value += included_total
    if not transaction.details and transaction.auto_po_id in included_po_ids:
        return decimal_value(transaction.total)
    return value


def actual_purchase_total_for_transactions(transactions, dapur_ids=None, jenis_invoice=None):
    """Sum canonical actual purchase values for a transaction list and optional kitchen filter."""
    if not dapur_ids:
        return sum(
            (
                decimal_value(transaction.total)
                for transaction in transactions
                if is_actual_purchase(transaction)
            ),
            ZERO,
        )
    return sum(
        (
            _purchase_value_for_filters(
                transaction,
                dapur_ids=dapur_ids,
                jenis_invoice=jenis_invoice,
            )
            for transaction in transactions
            if is_actual_purchase(transaction)
        ),
        ZERO,
    )


def calculate_profit_loss(
    db,
    start_date,
    end_date,
    dapur_ids=None,
    jenis_invoice=None,
    include_draft=INVOICE_DRAFT_INCLUDED_BY_DEFAULT,
    overhead_mode="aktual",
    overhead_persen=ZERO,
    include_unallocated_operational_cost=True,
):
    """Canonical P&L values and invoice-versus-actual purchase variance."""
    if start_date > end_date:
        raise ValueError("Tanggal mulai tidak boleh melewati tanggal akhir")
    selected_kitchens = list(dict.fromkeys(dapur_ids or []))
    all_active_kitchen_ids = [
        row[0]
        for row in db.query(models.Dapur.id)
        .filter(models.Dapur.is_active.is_(True))
        .order_by(models.Dapur.id)
        .all()
    ]
    aggregate_all_kitchens = (
        bool(selected_kitchens)
        and set(selected_kitchens) == set(all_active_kitchen_ids)
    )
    is_full_calendar_month = (
        start_date.year == end_date.year
        and start_date.month == end_date.month
        and start_date.day == 1
        and end_date.day == calendar.monthrange(end_date.year, end_date.month)[1]
    )
    monthly_buckets = (end_date - start_date).days > 31 or is_full_calendar_month
    periods = _period_ranges(start_date, end_date, monthly_buckets)
    period_by_key = {
        item["key"]: {
            **item,
            "invoice_purchase": ZERO,
            "invoice_purchase_by_po": defaultdict(Decimal),
            "revenue": ZERO,
            "material_cost": ZERO,
            "operating_invoice_cost": ZERO,
            "operating_cost": ZERO,
            "actual_purchase": ZERO,
            "actual_allocated_by_po": defaultdict(Decimal),
            "extra_by_po": defaultdict(Decimal),
            "estimate_by_po": defaultdict(Decimal),
            "unallocated": ZERO,
            "unallocated_transactions": [],
            "invoice_ids": set(),
            "transaction_ids": set(),
            "po_ids": set(),
            "pending_transfer": ZERO,
            "pending_transfer_count": 0,
            "pending_transfer_ids": [],
        }
        for item in periods
    }

    invoice_query = (
        db.query(models.Invoice)
        .options(
            selectinload(models.Invoice.details),
            joinedload(models.Invoice.po).joinedload(models.PurchaseOrder.dapur),
        )
        .filter(
            models.Invoice.tanggal_invoice >= start_date,
            models.Invoice.tanggal_invoice <= end_date,
            models.Invoice.status.in_(INVOICE_INCLUDED_STATUSES),
        )
    )
    if selected_kitchens:
        kitchen_po_ids = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.dapur_id.in_(selected_kitchens)
        )
        invoice_query = invoice_query.filter(
            or_(
                models.Invoice.dapur_id.in_(selected_kitchens),
                models.Invoice.dapur_id.is_(None)
                & models.Invoice.po_id.in_(kitchen_po_ids),
            )
        )
    if jenis_invoice is not None:
        selected_po_ids = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.jenis_po == jenis_invoice
        )
        invoice_query = invoice_query.filter(
            models.Invoice.po_id.in_(selected_po_ids)
        )
    invoices = invoice_query.order_by(
        models.Invoice.tanggal_invoice, models.Invoice.id
    ).all()

    invoice_revenue = ZERO
    paid_revenue = ZERO
    unpaid_revenue = ZERO
    draft_revenue_excluded = ZERO
    draft_purchase_excluded = ZERO
    material_cost = ZERO
    operating_invoice_cost = ZERO
    invoice_purchase_total = ZERO
    invoice_count = 0
    draft_count_excluded = 0
    excluded_draft_invoice_ids = []
    for invoice in invoices:
        revenue = ZERO
        purchase = ZERO
        material_purchase = ZERO
        operating_purchase = ZERO
        po_type = invoice.po.jenis_po if invoice.po else HPP_PO_TYPE
        for detail in invoice.details:
            line_revenue, line_purchase = invoice_line_values(detail)
            revenue += line_revenue
            purchase += line_purchase
            if po_type == OPERATING_PO_TYPE:
                operating_purchase += line_purchase
            else:
                material_purchase += line_purchase
        if not invoice_is_included(invoice, include_draft):
            draft_revenue_excluded += revenue
            draft_purchase_excluded += purchase
            draft_count_excluded += 1
            excluded_draft_invoice_ids.append(invoice.id)
            continue
        invoice_count += 1
        invoice_revenue += revenue
        invoice_purchase_total += purchase
        material_cost += material_purchase
        operating_invoice_cost += operating_purchase
        if invoice.status == models.InvoiceStatus.paid:
            paid_revenue += revenue
        else:
            unpaid_revenue += revenue
        key = _period_key(invoice.tanggal_invoice, monthly_buckets)
        period = period_by_key[key]
        period["revenue"] += revenue
        period["invoice_purchase"] += purchase
        period["material_cost"] += material_purchase
        period["operating_invoice_cost"] += operating_purchase
        period["invoice_ids"].add(invoice.id)
        if invoice.po_id is not None:
            period["po_ids"].add(invoice.po_id)
            period["invoice_purchase_by_po"][invoice.po_id] += purchase

    actual_query = actual_purchase_query(db, start_date, end_date).options(
        *_purchase_options()
    )
    actual_transactions = actual_query.order_by(
        models.TransaksiBelanja.tanggal_belanja,
        models.TransaksiBelanja.id,
    ).all()
    actual_transactions = [
        transaction for transaction in actual_transactions
        if aggregate_all_kitchens
        or not selected_kitchens
        or transaction_kitchen_ids(transaction).intersection(selected_kitchens)
    ]
    estimate_query = (
        db.query(models.TransaksiBelanja)
        .options(*_purchase_options())
        .filter(
            models.TransaksiBelanja.tanggal_belanja >= start_date,
            models.TransaksiBelanja.tanggal_belanja <= end_date,
            models.TransaksiBelanja.auto_po_id.isnot(None),
            models.TransaksiBelanja.receipt_confirmed_at.is_(None),
        )
    )
    estimates = estimate_query.order_by(
        models.TransaksiBelanja.tanggal_belanja,
        models.TransaksiBelanja.id,
    ).all()
    estimates = [
        transaction for transaction in estimates
        if (not selected_kitchens or transaction_kitchen_ids(transaction).intersection(selected_kitchens))
        and (jenis_invoice is None or (
            transaction.auto_po is not None
            and transaction.auto_po.jenis_po == jenis_invoice
        ))
    ]

    pending_transfers = pending_transfers_without_actual_note(
        db, start_date, end_date, selected_kitchens
    )
    for mutasi in pending_transfers:
        period = period_by_key[_period_key(mutasi.tanggal, monthly_buckets)]
        period["pending_transfer"] += decimal_value(mutasi.jumlah)
        period["pending_transfer_count"] += 1
        period["pending_transfer_ids"].append(mutasi.id)

    transaction_po_map = {}
    transaction_by_id = {}
    actual_purchase_total = ZERO
    for transaction in actual_transactions:
        amount = (
            decimal_value(transaction.total)
            if aggregate_all_kitchens or not selected_kitchens
            else _purchase_value_for_filters(
                transaction, selected_kitchens, jenis_invoice
            )
        )
        actual_purchase_total += amount
        key = _period_key(transaction.tanggal_belanja, monthly_buckets)
        period = period_by_key[key]
        period["actual_purchase"] += amount
        period["transaction_ids"].add(transaction.id)
        transaction_by_id[transaction.id] = transaction
        po_ids = transaction_po_ids(transaction)
        transaction_po_map[transaction.id] = po_ids
        period["po_ids"].update(po_ids)
        for detail in transaction.details:
            line_total = _line_total(detail)
            line_allocated = ZERO
            for allocation in _active_allocations(detail):
                amount_allocated = _allocation_total(allocation)
                line_allocated += amount_allocated
                if allocation.po_id in period["po_ids"] and (
                    jenis_invoice is None
                    or (allocation.po and allocation.po.jenis_po == jenis_invoice)
                ):
                    period["actual_allocated_by_po"][allocation.po_id] += amount_allocated
            for extra in detail.alokasi_tambahan:
                amount_extra = _allocation_total(extra)
                line_allocated += amount_extra
                if extra.po_id in period["po_ids"] and (
                    jenis_invoice is None
                    or (extra.po and extra.po.jenis_po == jenis_invoice)
                ):
                    period["extra_by_po"][extra.po_id] += amount_extra
            unallocated = max(line_total - line_allocated, ZERO)
            if unallocated > ZERO:
                period["unallocated"] += unallocated
                period["unallocated_transactions"].append(
                    {
                        "id": transaction.id,
                        "nomor": transaction.nomor_transaksi,
                        "nilai": unallocated,
                    }
                )

    estimate_total = ZERO
    for transaction in estimates:
        amount = decimal_value(transaction.total)
        estimate_total += amount
        key = _period_key(transaction.tanggal_belanja, monthly_buckets)
        period = period_by_key[key]
        period["po_ids"].add(transaction.auto_po_id)
        period["estimate_by_po"][transaction.auto_po_id] += amount

    costs = []
    if overhead_mode == "aktual":
        costs = (
            db.query(models.OperasionalCost)
            .filter(
                models.OperasionalCost.tanggal >= start_date,
                models.OperasionalCost.tanggal <= end_date,
            )
            .order_by(models.OperasionalCost.tanggal, models.OperasionalCost.id)
            .all()
        )
    operating_cost_by_category = defaultdict(Decimal)
    unallocated_operational_cost = sum(
        (decimal_value(cost.jumlah) for cost in costs),
        ZERO,
    )
    for cost in costs:
        category = status_value(cost.kategori)
        if include_unallocated_operational_cost:
            operating_cost_by_category[category] += decimal_value(cost.jumlah)
            period_by_key[_period_key(cost.tanggal, monthly_buckets)]["operating_cost"] += decimal_value(cost.jumlah)
    actual_operating_cost = (
        sum(operating_cost_by_category.values(), ZERO)
        if include_unallocated_operational_cost
        else ZERO
    )

    po_ids = {
        po_id
        for period in period_by_key.values()
        for po_id in period["po_ids"]
        if po_id is not None
    }
    pos = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur), selectinload(models.PurchaseOrder.details))
        .filter(models.PurchaseOrder.id.in_(po_ids))
        .all()
        if po_ids
        else []
    )
    po_by_id = {po.id: po for po in pos}
    detail_ids = [detail.id for po in pos for detail in po.details]
    actual_qty_by_po_detail = defaultdict(Decimal)
    if detail_ids:
        actual_allocations = (
            db.query(models.BelanjaPOAlokasi)
            .join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            )
            .join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            )
            .filter(
                models.BelanjaPOAlokasi.po_detail_id.in_(detail_ids),
                models.BelanjaPOAlokasi.status != "superseded",
                actual_purchase_filter(),
            )
            .all()
        )
        for allocation in actual_allocations:
            actual_qty_by_po_detail[allocation.po_detail_id] += decimal_value(
                allocation.qty_alokasi
            )

    period_purchase_rows = []
    for key, period in period_by_key.items():
        po_rows = []
        cause_values = defaultdict(Decimal)
        cause_po_ids = defaultdict(set)
        cause_transaction_ids = defaultdict(set)
        all_period_po_ids = set(period["po_ids"])
        for po_id in sorted(all_period_po_ids):
            po = po_by_id.get(po_id)
            invoice_value = period["invoice_purchase_by_po"][po_id]
            actual_value = period["actual_allocated_by_po"][po_id]
            extra_value = period["extra_by_po"][po_id]
            estimate_value = period["estimate_by_po"][po_id]
            actual_qty_shortfall = ZERO
            if po is not None:
                for detail in po.details:
                    missing_qty = max(
                        decimal_value(detail.qty) - actual_qty_by_po_detail[detail.id],
                        ZERO,
                    )
                    actual_qty_shortfall += missing_qty * decimal_value(
                        detail.harga_satuan
                    )
            outstanding_invoice_cost = max(
                invoice_value - actual_value - extra_value - estimate_value,
                ZERO,
            )
            if outstanding_invoice_cost:
                cause_values["belanja_belum_masuk"] += outstanding_invoice_cost
                cause_po_ids["belanja_belum_masuk"].add(po_id)
            if estimate_value:
                cause_values["estimasi"] += estimate_value
                cause_po_ids["estimasi"].add(po_id)
            if actual_qty_shortfall:
                cause_values["qty_kurang"] += actual_qty_shortfall
                cause_po_ids["qty_kurang"].add(po_id)
            if extra_value:
                cause_values["item_tambahan"] += extra_value
                cause_po_ids["item_tambahan"].add(po_id)
            difference = invoice_value - actual_value - extra_value
            if abs(difference) > CENT or estimate_value or actual_qty_shortfall:
                po_rows.append(
                    {
                        "po_id": po_id,
                        "nomor_po": po.nomor_po if po else None,
                        "dapur_id": po.dapur_id if po else None,
                        "dapur_nama": po.dapur.nama if po and po.dapur else None,
                        "invoice_modal": money_value(invoice_value),
                        "belanja_aktual_teralokasi": money_value(actual_value),
                        "item_tambahan": money_value(extra_value),
                        "estimasi_belum_dikonfirmasi": money_value(estimate_value),
                        "selisih": money_value(difference),
                    }
                )

        if period["unallocated"]:
            cause_values["item_tanpa_alokasi"] += period["unallocated"]
            for item in period["unallocated_transactions"]:
                cause_transaction_ids["item_tanpa_alokasi"].add(item["id"])
        for transaction in actual_transactions:
            if transaction.id not in period["transaction_ids"]:
                continue
            for detail in transaction.details:
                for extra in detail.alokasi_tambahan:
                    if jenis_invoice is None or (
                        extra.po and extra.po.jenis_po == jenis_invoice
                    ):
                        cause_transaction_ids["item_tambahan"].add(transaction.id)
        for transaction in estimates:
            if _period_key(transaction.tanggal_belanja, monthly_buckets) == key:
                cause_transaction_ids["estimasi"].add(transaction.id)
        for po_id in all_period_po_ids:
            for transaction_id, linked_po_ids in transaction_po_map.items():
                if po_id in linked_po_ids and transaction_id in period["transaction_ids"]:
                    cause_transaction_ids["belanja_belum_masuk"].add(transaction_id)

        cause_rows = [
            {
                "kode": code,
                "label": {
                    "belanja_belum_masuk": "Belanja belum masuk / belum teralokasi",
                    "estimasi": "Estimasi PO belum dikonfirmasi",
                    "qty_kurang": "Qty aktual di bawah qty PO",
                    "item_tambahan": "Item tambahan di luar PO",
                    "item_tanpa_alokasi": "Belanja tanpa alokasi PO",
                }[code],
                "nominal": money_value(value),
                "po_ids": sorted(cause_po_ids[code]),
                "transaksi_ids": sorted(cause_transaction_ids[code]),
            }
            for code, value in sorted(cause_values.items())
        ]
        period_gross_profit = period["revenue"] - period["material_cost"]
        period_overhead = (
            max(period_gross_profit, ZERO) * decimal_value(overhead_persen) / Decimal(100)
            if overhead_mode == "persen"
            else ZERO
        )
        period_operating = (
            period["operating_cost"] + period["operating_invoice_cost"] + period_overhead
        )
        period_purchase_rows.append(
            {
                "periode": key,
                "tanggal_mulai": period["start"].isoformat(),
                "tanggal_selesai": period["end"].isoformat(),
                "invoice_modal": money_value(period["invoice_purchase"]),
                "pendapatan": money_value(period["revenue"]),
                "modal_bahan_baku": money_value(period["material_cost"]),
                "belanja_aktual": money_value(period["actual_purchase"]),
                "biaya_operasional": money_value(
                    period_operating
                ),
                "laba_kotor": money_value(period_gross_profit),
                "laba_bersih": money_value(period_gross_profit - period_operating),
                "selisih": money_value(
                    period["invoice_purchase"] - period["actual_purchase"]
                ),
                "estimasi_belum_dikonfirmasi": money_value(
                    sum(period["estimate_by_po"].values(), ZERO)
                ),
                "transfer_belum_jadi_nota": money_value(period["pending_transfer"]),
                "jumlah_transfer_belum_jadi_nota": period["pending_transfer_count"],
                "mutasi_transfer_ids": sorted(period["pending_transfer_ids"]),
                "penyebab": cause_rows,
                "pos": po_rows,
                "transaksi": [
                    {
                        "id": transaction_id,
                        "nomor": transaction_by_id[transaction_id].nomor_transaksi,
                        "tanggal": transaction_by_id[transaction_id].tanggal_belanja.isoformat(),
                        "total": money_value(transaction_by_id[transaction_id].total),
                    }
                    for transaction_id in sorted(period["transaction_ids"])
                ],
            }
        )

    gross_profit = invoice_revenue - material_cost
    overhead_amount = ZERO
    if overhead_mode == "persen":
        overhead_amount = max(gross_profit, ZERO) * decimal_value(overhead_persen) / Decimal(100)
    operating_total = (
        actual_operating_cost + operating_invoice_cost + overhead_amount
    )
    net_profit = gross_profit - operating_total
    revenue_for_margin = invoice_revenue
    gross_margin = (
        (gross_profit / revenue_for_margin * Decimal(100))
        if revenue_for_margin > ZERO
        else ZERO
    )
    net_margin = (
        (net_profit / revenue_for_margin * Decimal(100))
        if revenue_for_margin > ZERO
        else ZERO
    )
    unpaid_invoice_balance = sum(
        (
            sum((invoice_line_values(detail)[0] for detail in invoice.details), ZERO)
            for invoice in invoices
            if invoice.status == models.InvoiceStatus.unpaid
            and (include_draft or not invoice.is_draft)
        ),
        ZERO,
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "definisi": {
            "pendapatan": "Invoice non-cancelled paid/unpaid; qty x harga_jual; tanggal_invoice.",
            "draft": "Draft dikecualikan secara default; include_draft=true memasukkannya kecuali cancelled.",
            "modal_bahan_baku": "Invoice PO bahan_baku (dan invoice tanpa PO); qty x harga_beli; tanggal_invoice. Qty realisasi tidak menggantikan qty invoice.",
            "belanja_aktual": "TransaksiBelanja.total; hanya aktual, estimasi auto-PO tanpa receipt_confirmed_at dikecualikan; tanggal_belanja.",
            "perbandingan_belanja": "Invoice purchase cost seluruh jenis PO dibandingkan dengan BLJ aktual. Penyebab dapat bertumpang-tindih dan nominalnya bukan komponen aditif.",
            "biaya_operasional": "OperasionalCost.tanggal ditambah harga_beli invoice PO ops; PO ops tidak masuk HPP.",
            "overhead": "Dapur.overhead_persen x laba kotor positif; untuk mode aktual, OperasionalCost global digunakan karena modelnya tidak memiliki dapur_id.",
            "transfer_belum_jadi_nota": PENDING_TRANSFER_DEFINITION,
            "tanggal": {
                "invoice": "tanggal_invoice",
                "belanja": ACTUAL_PURCHASE_DATE_BASIS,
                "operasional": OPERATING_COST_DATE_BASIS,
            },
        },
        "periode": f"{start_date.strftime('%d %b %Y')} - {end_date.strftime('%d %b %Y')}",
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "jenis_invoice": status_value(jenis_invoice) if jenis_invoice else None,
        "include_draft": include_draft,
        "jumlah_invoice": invoice_count,
        "jumlah_draft_dikecualikan": draft_count_excluded,
        "draft_invoice_ids_dikecualikan": excluded_draft_invoice_ids,
        "overhead_mode": overhead_mode,
        "overhead_persen": money_value(overhead_persen) if overhead_mode == "persen" else None,
        "pendapatan": {
            "invoice_terbayar": money_value(paid_revenue),
            "invoice_belum_terbayar": money_value(unpaid_revenue),
            "invoice_semua": money_value(invoice_revenue),
            "draft_dikecualikan": money_value(draft_revenue_excluded),
            "draft_modal_dikecualikan": money_value(draft_purchase_excluded),
            "catatan": "Pendapatan = qty invoice x harga jual; mencakup invoice paid dan unpaid non-cancelled.",
        },
        "harga_pokok_pembelian": {
            "total": money_value(material_cost),
            "total_bahan_baku_invoice": money_value(material_cost),
            "total_invoice_semua_jenis": money_value(invoice_purchase_total),
            "total_po_ops_dipindah_ke_operasional": money_value(operating_invoice_cost),
            "total_belanja_aktual": money_value(actual_purchase_total),
            "selisih_invoice_vs_belanja": money_value(
                invoice_purchase_total - actual_purchase_total
            ),
            "sumber": "InvoiceDetail",
            "catatan": "Bahan baku = qty invoice x harga_beli; PO ops dipisahkan ke biaya operasional.",
        },
        "pembelian_per_periode": {
            "granularitas": "bulanan" if monthly_buckets else "mingguan",
            "periode": period_purchase_rows,
            "catatan": "Nominal penyebab dapat bertumpang-tindih; buka PO/transaksi untuk penelusuran.",
        },
        "nota_tertunda": {
            "jumlah": len(estimates),
            "total": money_value(estimate_total),
            "definisi": ESTIMATE_DEFINITION,
        },
        "transfer_belum_jadi_nota": {
            "total": money_value(sum(
                (decimal_value(mutasi.jumlah) for mutasi in pending_transfers),
                ZERO,
            )),
            "jumlah": len(pending_transfers),
            "mutasi_ids": [mutasi.id for mutasi in pending_transfers],
            "catatan": (
                "Debit non-pembelian yang belum tertaut ke nota BLJ aktual. "
                "Bukan biaya laba rugi; ditampilkan sebagai pembanding arus kas."
            ),
            "definisi": PENDING_TRANSFER_DEFINITION,
        },
        "biaya_operasional": {
            "total": money_value(operating_total),
            "operasional_cost_global_tidak_dialokasikan": money_value(unallocated_operational_cost),
            "per_kategori": {
                **{
                    category: money_value(amount)
                    for category, amount in operating_cost_by_category.items()
                },
                **({"po_ops": money_value(operating_invoice_cost)} if operating_invoice_cost else {}),
                **({"overhead_persen": money_value(overhead_amount)} if overhead_amount else {}),
            },
            "operasional_cost_aktual": money_value(actual_operating_cost),
            "po_ops_invoice": money_value(operating_invoice_cost),
            "overhead_persen": money_value(overhead_amount),
            "catatan": (
                "OperasionalCost + biaya invoice PO ops + overhead terkonfigurasi."
                if overhead_mode == "persen"
                else "OperasionalCost + biaya invoice PO ops; OperasionalCost tidak memiliki dapur_id."
            ),
        },
        "saldo_tertahan": {
            "total": money_value(unpaid_invoice_balance),
            "catatan": "Pendapatan invoice unpaid non-cancelled, berdasarkan qty x harga_jual.",
        },
        "hutang_yang_harus_dibayar": {
            "total": money_value(unpaid_invoice_balance),
            "catatan": "Representasi dari saldo invoice unpaid.",
        },
        "sisa_margin_pusat": money_value(overhead_amount),
        "laba_kotor": money_value(gross_profit),
        "laba_bersih": money_value(net_profit),
        "margin_kotor_persen": money_value(gross_margin),
        "margin_bersih_persen": money_value(net_margin),
    }


def resolve_report_groups(db, dapur_ids=None, group_by="gabungan", custom_groups=None):
    """Validate a kitchen grouping and return its non-overlapping kitchen groups."""
    if group_by not in {"dapur", "gabungan", "kustom"}:
        raise ValueError("group_by harus dapur, gabungan, atau kustom")
    selected_ids = list(dict.fromkeys(int(item) for item in (dapur_ids or [])))
    if not selected_ids:
        selected_ids = [
            row[0]
            for row in db.query(models.Dapur.id)
            .filter(models.Dapur.is_active.is_(True))
            .order_by(models.Dapur.id)
            .all()
        ]
    kitchens = {
        kitchen.id: kitchen
        for kitchen in db.query(models.Dapur).filter(
            models.Dapur.id.in_(selected_ids)
        ).all()
    } if selected_ids else {}
    if set(kitchens) != set(selected_ids):
        raise ValueError("Satu atau beberapa dapur tidak ditemukan.")
    if group_by == "dapur":
        return [
            {
                "label": kitchens[kitchen_id].nama,
                "dapur_ids": [kitchen_id],
            }
            for kitchen_id in selected_ids
        ]
    if group_by == "gabungan":
        return [{"label": "Gabungan", "dapur_ids": selected_ids}]
    if not isinstance(custom_groups, list) or not custom_groups:
        raise ValueError("custom_groups wajib berisi kelompok kustom.")
    groups = []
    seen = set()
    labels = set()
    for group in custom_groups:
        if not isinstance(group, dict):
            raise ValueError("Format kelompok kustom tidak valid.")
        label = str(group.get("label") or "").strip()
        group_ids = list(dict.fromkeys(int(item) for item in group.get("dapur_ids", [])))
        if not label or not group_ids or label.casefold() in labels:
            raise ValueError("Setiap kelompok kustom harus memiliki nama unik dan dapur.")
        if any(kitchen_id not in selected_ids for kitchen_id in group_ids):
            raise ValueError("Kelompok kustom hanya boleh memakai dapur yang dipilih.")
        if seen.intersection(group_ids):
            raise ValueError("Satu dapur tidak boleh muncul di lebih dari satu kelompok.")
        labels.add(label.casefold())
        seen.update(group_ids)
        groups.append({"label": label, "dapur_ids": group_ids})
    if seen != set(selected_ids):
        raise ValueError("Semua dapur terpilih harus masuk tepat satu kelompok kustom.")
    return groups


def calculate_profit_loss_groups(
    db,
    start_date,
    end_date,
    dapur_ids=None,
    group_by="gabungan",
    custom_groups=None,
    jenis_invoice=None,
    include_draft=INVOICE_DRAFT_INCLUDED_BY_DEFAULT,
):
    groups = resolve_report_groups(db, dapur_ids, group_by, custom_groups)
    if group_by == "gabungan":
        report = calculate_profit_loss(
            db,
            start_date,
            end_date,
            dapur_ids=groups[0]["dapur_ids"],
            jenis_invoice=jenis_invoice,
            include_draft=include_draft,
            overhead_mode="aktual",
        )
        configured_overhead = ZERO
        for kitchen_id in groups[0]["dapur_ids"]:
            kitchen = db.get(models.Dapur, kitchen_id)
            if not kitchen:
                continue
            per_kitchen_report = calculate_profit_loss(
                db,
                start_date,
                end_date,
                dapur_ids=[kitchen_id],
                jenis_invoice=jenis_invoice,
                include_draft=include_draft,
                overhead_mode=(
                    "persen"
                    if kitchen.laporan_terpisah and kitchen.overhead_persen is not None
                    else "aktual"
                ),
                overhead_persen=kitchen.overhead_persen if (
                    kitchen.laporan_terpisah and kitchen.overhead_persen is not None
                ) else ZERO,
                include_unallocated_operational_cost=False,
            )
            configured_overhead += decimal_value(per_kitchen_report["sisa_margin_pusat"])
        base_operating = decimal_value(report["biaya_operasional"]["total"])
        synchronized_operating = base_operating + configured_overhead
        synchronized_net = decimal_value(report["laba_kotor"]) - synchronized_operating
        report["biaya_operasional"]["overhead_persen"] = money_value(configured_overhead)
        report["biaya_operasional"]["total"] = money_value(synchronized_operating)
        if configured_overhead:
            report["biaya_operasional"]["per_kategori"]["overhead_persen"] = money_value(
                configured_overhead
            )
        report["sisa_margin_pusat"] = money_value(configured_overhead)
        report["laba_bersih"] = money_value(synchronized_net)
        report["margin_bersih_persen"] = money_value(
            synchronized_net / decimal_value(report["pendapatan"]["invoice_semua"]) * Decimal(100)
            if decimal_value(report["pendapatan"]["invoice_semua"]) > ZERO
            else ZERO
        )
        report.update({
            "grup_label": groups[0]["label"],
            "grup_type": "gabungan",
            "dapur_ids": groups[0]["dapur_ids"],
            "dapur_list": [
                {"id": kitchen.id, "nama": kitchen.nama, "kode": kitchen.kode}
                for kitchen in db.query(models.Dapur).filter(
                    models.Dapur.id.in_(groups[0]["dapur_ids"])
                ).all()
            ],
        })
        return {
            "group_by": group_by,
            "groups": [report],
            "unallocated_operational_cost": 0,
            "totals": {
                "pendapatan": report["pendapatan"]["invoice_semua"],
                "modal": report["harga_pokok_pembelian"]["total"],
                "laba_kotor": report["laba_kotor"],
                "biaya_operasional": report["biaya_operasional"]["total"],
                "laba_bersih": report["laba_bersih"],
                "overhead": report["biaya_operasional"]["overhead_persen"],
                "belanja_aktual": report["harga_pokok_pembelian"]["total_belanja_aktual"],
                "saldo_invoice_unpaid": report["saldo_tertahan"]["total"],
            },
        }

    reports = []
    shared_operating_cost = ZERO
    for group in groups:
        kitchen = db.get(models.Dapur, group["dapur_ids"][0]) if len(group["dapur_ids"]) == 1 else None
        overhead_mode = (
            "persen"
            if kitchen and kitchen.laporan_terpisah and kitchen.overhead_persen is not None
            else "aktual"
        )
        report = calculate_profit_loss(
            db,
            start_date,
            end_date,
            dapur_ids=group["dapur_ids"],
            jenis_invoice=jenis_invoice,
            include_draft=include_draft,
            overhead_mode=overhead_mode,
            overhead_persen=kitchen.overhead_persen if overhead_mode == "persen" else ZERO,
            include_unallocated_operational_cost=False,
        )
        shared_operating_cost = max(
            shared_operating_cost,
            decimal_value(report["biaya_operasional"]["operasional_cost_global_tidak_dialokasikan"]),
        )
        report.update({
            "grup_label": group["label"],
            "grup_type": "terpisah" if overhead_mode == "persen" else (
                "kustom" if group_by == "kustom" else "dapur"
            ),
            "dapur_ids": group["dapur_ids"],
            "dapur_list": [
                {"id": selected.id, "nama": selected.nama, "kode": selected.kode}
                for selected in db.query(models.Dapur).filter(
                    models.Dapur.id.in_(group["dapur_ids"])
                ).all()
            ],
            "overhead_persen_config": (
                money_value(kitchen.overhead_persen)
                if kitchen and overhead_mode == "persen" else None
            ),
        })
        reports.append(report)

    revenue = sum((decimal_value(item["pendapatan"]["invoice_semua"]) for item in reports), ZERO)
    material = sum((decimal_value(item["harga_pokok_pembelian"]["total"]) for item in reports), ZERO)
    gross = sum((decimal_value(item["laba_kotor"]) for item in reports), ZERO)
    group_operating = sum((decimal_value(item["biaya_operasional"]["total"]) for item in reports), ZERO)
    operating = group_operating + shared_operating_cost
    overhead = sum(
        (decimal_value(item["sisa_margin_pusat"]) for item in reports),
        ZERO,
    )
    actual_purchase = sum(
        (decimal_value(item["harga_pokok_pembelian"]["total_belanja_aktual"]) for item in reports),
        ZERO,
    )
    unpaid_invoice = sum(
        (decimal_value(item["saldo_tertahan"]["total"]) for item in reports),
        ZERO,
    )
    return {
        "group_by": group_by,
        "groups": reports,
        "unallocated_operational_cost": money_value(shared_operating_cost),
        "totals": {
            "pendapatan": money_value(revenue),
            "modal": money_value(material),
            "laba_kotor": money_value(gross),
            "biaya_operasional": money_value(operating),
            "laba_bersih": money_value(gross - operating),
            "biaya_operasional": money_value(operating),
            "overhead": money_value(overhead),
            "belanja_aktual": money_value(actual_purchase),
            "saldo_invoice_unpaid": money_value(unpaid_invoice),
        },
        "definisi_biaya_global": (
            "OperasionalCost tidak memiliki dapur_id; tidak dibagi ke kelompok dan "
            "dikurangkan satu kali pada total gabungan."
        ),
        "definisi_data_tanpa_dapur": (
            "Invoice dan BLJ yang tidak dapat diatribusikan ke dapur terpilih tidak masuk "
            "ke kolom kelompok; perlu ditinjau melalui rekonsiliasi."
        ),
    }


def calculate_margin_report(db, start_date, end_date, dapur_ids=None, include_draft=False):
    """Aggregate invoice margin by item using the canonical invoice date and statuses."""
    selected_kitchens = list(dict.fromkeys(dapur_ids or []))
    query = db.query(models.Invoice).options(
        selectinload(models.Invoice.details),
        joinedload(models.Invoice.po),
    ).filter(
        models.Invoice.tanggal_invoice >= start_date,
        models.Invoice.tanggal_invoice <= end_date,
        models.Invoice.status.in_(INVOICE_INCLUDED_STATUSES),
    )
    if not include_draft:
        query = query.filter(models.Invoice.is_draft.is_(False))
    if selected_kitchens:
        kitchen_po_ids = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.dapur_id.in_(selected_kitchens)
        )
        query = query.filter(or_(
            models.Invoice.dapur_id.in_(selected_kitchens),
            models.Invoice.dapur_id.is_(None)
            & models.Invoice.po_id.in_(kitchen_po_ids),
        ))
    item_agg = defaultdict(lambda: {
        "nama_item": "",
        "qty_total": ZERO,
        "total_harga_beli": ZERO,
        "total_harga_jual": ZERO,
    })
    for invoice in query.order_by(models.Invoice.tanggal_invoice, models.Invoice.id).all():
        for detail in invoice.details:
            name = (detail.nama_item or "").strip() or "Tanpa Nama"
            revenue, purchase = invoice_line_values(detail)
            row = item_agg[name]
            row["nama_item"] = name
            row["qty_total"] += decimal_value(detail.qty)
            row["total_harga_beli"] += purchase
            row["total_harga_jual"] += revenue
    per_item = []
    for item in item_agg.values():
        cost = item["total_harga_beli"]
        revenue = item["total_harga_jual"]
        margin = revenue - cost
        per_item.append({
            "nama_item": item["nama_item"],
            "qty_total": float(item["qty_total"]),
            "total_harga_beli": money_value(cost),
            "total_harga_jual": money_value(revenue),
            "total_margin": money_value(margin),
            "margin_persen": money_value(margin / cost * 100 if cost > ZERO else ZERO),
        })
    per_item.sort(key=lambda item: item["total_margin"], reverse=True)
    cost_total = sum((decimal_value(item["total_harga_beli"]) for item in per_item), ZERO)
    revenue_total = sum((decimal_value(item["total_harga_jual"]) for item in per_item), ZERO)
    margin_total = revenue_total - cost_total
    return {
        "periode": f"{start_date.strftime('%d %b %Y')} - {end_date.strftime('%d %b %Y')}",
        "total_pendapatan": money_value(revenue_total),
        "total_harga_beli": money_value(cost_total),
        "total_margin": money_value(margin_total),
        "margin_persen": money_value(margin_total / cost_total * 100 if cost_total > ZERO else ZERO),
        "per_item": per_item,
        "definisi": "Invoice non-cancelled paid/unpaid; draft dikecualikan; tanggal invoice; qty x harga_jual dan qty x harga_beli.",
    }


def calculate_margin_groups(
    db,
    start_date,
    end_date,
    dapur_ids=None,
    group_by="gabungan",
    custom_groups=None,
):
    groups = resolve_report_groups(db, dapur_ids, group_by, custom_groups)
    reports = []
    for group in groups:
        report = calculate_margin_report(
            db, start_date, end_date, dapur_ids=group["dapur_ids"]
        )
        report.update({"grup_label": group["label"], "dapur_ids": group["dapur_ids"]})
        reports.append(report)
    revenue = sum((decimal_value(report["total_pendapatan"]) for report in reports), ZERO)
    cost = sum((decimal_value(report["total_harga_beli"]) for report in reports), ZERO)
    margin = revenue - cost
    combined_items = defaultdict(lambda: {
        "nama_item": "",
        "qty_total": ZERO,
        "total_harga_beli": ZERO,
        "total_harga_jual": ZERO,
    })
    for report in reports:
        for item in report["per_item"]:
            row = combined_items[item["nama_item"]]
            row["nama_item"] = item["nama_item"]
            row["qty_total"] += decimal_value(item["qty_total"])
            row["total_harga_beli"] += decimal_value(item["total_harga_beli"])
            row["total_harga_jual"] += decimal_value(item["total_harga_jual"])
    per_item = []
    for row in combined_items.values():
        item_margin = row["total_harga_jual"] - row["total_harga_beli"]
        per_item.append({
            "nama_item": row["nama_item"],
            "qty_total": float(row["qty_total"]),
            "total_harga_beli": money_value(row["total_harga_beli"]),
            "total_harga_jual": money_value(row["total_harga_jual"]),
            "total_margin": money_value(item_margin),
            "margin_persen": money_value(
                item_margin / row["total_harga_beli"] * 100
                if row["total_harga_beli"] > ZERO else ZERO
            ),
        })
    per_item.sort(key=lambda item: item["total_margin"], reverse=True)
    return {
        "group_by": group_by,
        "groups": reports,
        "per_item": per_item,
        "totals": {
            "total_pendapatan": money_value(revenue),
            "total_harga_beli": money_value(cost),
            "total_margin": money_value(margin),
            "margin_persen": money_value(margin / cost * 100 if cost > ZERO else ZERO),
        },
        "definisi": reports[0]["definisi"] if reports else (
            "Invoice non-cancelled paid/unpaid; draft dikecualikan; tanggal invoice."
        ),
    }


def calculate_dashboard_financials(
    db,
    start_date,
    end_date,
    dapur_ids=None,
    group_by="gabungan",
    custom_groups=None,
):
    """Return dashboard KPIs and trend from the canonical financial calculations."""
    grouped = calculate_profit_loss_groups(
        db,
        start_date,
        end_date,
        dapur_ids=dapur_ids,
        group_by=group_by,
        custom_groups=custom_groups,
    )
    reports = grouped["groups"]
    if not reports:
        report = calculate_profit_loss(db, start_date, end_date, dapur_ids=dapur_ids)
    else:
        report = reports[0]
    trend_by_period = {}
    for group_report in reports:
        for item in group_report["pembelian_per_periode"]["periode"]:
            row = trend_by_period.setdefault(item["periode"], {
                "periode": item["periode"],
                "pendapatan": ZERO,
                "modal": ZERO,
                "laba_kotor": ZERO,
            })
            row["pendapatan"] += decimal_value(item["pendapatan"])
            row["modal"] += decimal_value(item["modal_bahan_baku"])
            row["laba_kotor"] += decimal_value(item["laba_kotor"])
    trend = [
        {
            "periode": item["periode"],
            "pendapatan": money_value(item["pendapatan"]),
            "modal": money_value(item["modal"]),
            "laba_kotor": money_value(item["laba_kotor"]),
        }
        for item in trend_by_period.values()
    ]
    selected_kitchens = set(dapur_ids or [])
    if not selected_kitchens:
        pending_mutations = pending_transfers_without_actual_note(db, start_date, end_date)
    else:
        pending_mutations = []
    debts = db.query(models.HutangSupplier).filter(
        models.HutangSupplier.sisa > 0
    ).all()
    debt_total = ZERO
    if debts:
        transactions = (
            db.query(models.TransaksiBelanja)
            .options(*_purchase_options())
            .filter(models.TransaksiBelanja.hutang_id.in_([debt.id for debt in debts]))
            .all()
        )
        transactions_by_debt = defaultdict(list)
        for transaction in transactions:
            transactions_by_debt[transaction.hutang_id].append(transaction)
        for debt in debts:
            linked = transactions_by_debt.get(debt.id, [])
            if selected_kitchens:
                attributed_kitchens = set()
                if debt.po_id is not None:
                    po_kitchen_id = db.query(models.PurchaseOrder.dapur_id).filter(
                        models.PurchaseOrder.id == debt.po_id
                    ).scalar()
                    if po_kitchen_id is not None:
                        attributed_kitchens.add(po_kitchen_id)
                for transaction in linked:
                    attributed_kitchens.update(transaction_kitchen_ids(transaction))
                if not attributed_kitchens.intersection(selected_kitchens):
                    continue
            debt_total += decimal_value(debt.sisa)
    return {
        "generated_at": report["generated_at"],
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "dapur_ids": list(dapur_ids or []),
        "definisi": report["definisi"],
        "kpi": {
            "pendapatan": grouped["totals"]["pendapatan"],
            "modal": grouped["totals"]["modal"],
            "laba_kotor": grouped["totals"]["laba_kotor"],
            "laba_bersih": grouped["totals"]["laba_bersih"],
            "biaya_operasional": grouped["totals"]["biaya_operasional"],
            "overhead": grouped["totals"].get("overhead", 0),
            "belanja_aktual": grouped["totals"].get("belanja_aktual", 0),
            "saldo_invoice_unpaid": grouped["totals"].get("saldo_invoice_unpaid", 0),
            "hutang_berjalan": money_value(debt_total),
            "nota_tertunda": {
                "jumlah": sum(item["nota_tertunda"]["jumlah"] for item in reports),
                "total": money_value(sum(
                    (decimal_value(item["nota_tertunda"]["total"]) for item in reports),
                    ZERO,
                )),
            },
            "transfer_belum_jadi_nota": {
                "jumlah": (
                    len(pending_mutations) if not selected_kitchens
                    else sum(item["transfer_belum_jadi_nota"]["jumlah"] for item in reports)
                ),
                "total": money_value(
                    sum((decimal_value(item.jumlah) for item in pending_mutations), ZERO)
                    if not selected_kitchens
                    else sum(
                        (decimal_value(item["transfer_belum_jadi_nota"]["total"]) for item in reports),
                        ZERO,
                    )
                ),
            },
            "selisih_belanja_invoice": money_value(sum(
                (
                    decimal_value(item["harga_pokok_pembelian"]["selisih_invoice_vs_belanja"])
                    for item in reports
                ),
                ZERO,
            )),
        },
        "group_by": group_by,
        "groups": [
            {
                "label": item["grup_label"],
                "dapur_ids": item["dapur_ids"],
                "pendapatan": item["pendapatan"]["invoice_semua"],
                "modal": item["harga_pokok_pembelian"]["total"],
                "laba_kotor": item["laba_kotor"],
                "laba_bersih": item["laba_bersih"],
                "biaya_operasional": item["biaya_operasional"]["total"],
                "belanja_aktual": item["harga_pokok_pembelian"]["total_belanja_aktual"],
            }
            for item in reports
        ],
        "trend": trend,
    }


def build_reconciliation_report(db, month, dapur_id=None):
    """Build the shared monthly reconciliation response for invoice, BLJ, debt, and PO."""
    start_date, end_date = month_bounds(month)
    kitchen = (
        db.query(models.Dapur).filter(models.Dapur.id == dapur_id).first()
        if dapur_id is not None
        else None
    )
    if dapur_id is not None and kitchen is None:
        raise ValueError("Dapur tidak ditemukan")

    invoices = (
        db.query(models.Invoice)
        .options(
            selectinload(models.Invoice.details),
            joinedload(models.Invoice.po).joinedload(models.PurchaseOrder.dapur),
        )
        .filter(
            models.Invoice.tanggal_invoice >= start_date,
            models.Invoice.tanggal_invoice <= end_date,
        )
        .all()
    )
    invoices = [
        item for item in invoices
        if dapur_id is None
        or (item.dapur_id or (item.po.dapur_id if item.po else None)) == dapur_id
    ]
    actual_transactions = (
        actual_purchase_query(db, start_date, end_date)
        .options(*_purchase_options())
        .order_by(models.TransaksiBelanja.id)
        .all()
    )
    estimates = (
        db.query(models.TransaksiBelanja)
        .options(*_purchase_options())
        .filter(
            models.TransaksiBelanja.tanggal_belanja >= start_date,
            models.TransaksiBelanja.tanggal_belanja <= end_date,
            models.TransaksiBelanja.auto_po_id.isnot(None),
            models.TransaksiBelanja.receipt_confirmed_at.is_(None),
        )
        .order_by(models.TransaksiBelanja.id)
        .all()
    )
    if dapur_id is not None:
        actual_transactions = [
            item for item in actual_transactions
            if dapur_id in transaction_kitchen_ids(item)
        ]
        estimates = [
            item for item in estimates
            if item.auto_po is not None and item.auto_po.dapur_id == dapur_id
        ]

    debts = (
        db.query(models.HutangSupplier)
        .options(selectinload(models.HutangSupplier.pembayaran_list))
        .filter(
            models.HutangSupplier.tanggal >= start_date,
            models.HutangSupplier.tanggal <= end_date,
        )
        .order_by(models.HutangSupplier.id)
        .all()
    )
    debt_ids = [item.id for item in debts]
    linked_transactions = (
        db.query(models.TransaksiBelanja)
        .options(*_purchase_options())
        .filter(models.TransaksiBelanja.hutang_id.in_(debt_ids))
        .order_by(models.TransaksiBelanja.id)
        .all()
        if debt_ids
        else []
    )
    linked_by_debt = defaultdict(list)
    for transaction in linked_transactions:
        linked_by_debt[transaction.hutang_id].append(transaction)
    debt_po_ids_by_id = {}
    for debt in debts:
        if debt.po_id is not None:
            debt_po_ids_by_id[debt.id] = {debt.po_id}
        else:
            debt_po_ids_by_id[debt.id] = {
                po_id
                for transaction in linked_by_debt.get(debt.id, [])
                for po_id in transaction_po_ids(transaction)
            }
    estimated_debt_ids = {
        debt.id
        for debt in debts
        if any(
            not is_actual_purchase(transaction)
            for transaction in linked_by_debt.get(debt.id, [])
        )
    }
    if dapur_id is not None:
        debts = [
            debt for debt in debts
            if (
                debt.po_id is not None
                and db.query(models.PurchaseOrder.dapur_id)
                .filter(models.PurchaseOrder.id == debt.po_id)
                .scalar() == dapur_id
            )
            or any(
                dapur_id in transaction_kitchen_ids(item)
                for item in linked_by_debt.get(debt.id, [])
            )
        ]

    invoice_revenue = ZERO
    invoice_purchase = ZERO
    draft_value = ZERO
    cancelled_value = ZERO
    invoice_status_counts = defaultdict(int)
    invoice_header_total = ZERO
    invoice_detail_sales_total = ZERO
    invoice_by_po = defaultdict(lambda: {"purchase": ZERO, "draft": ZERO, "cancelled": ZERO})
    for invoice in invoices:
        invoice_status_counts[status_value(invoice.status)] += 1
        invoice_header_total += decimal_value(invoice.total)
        for detail in invoice.details:
            revenue, purchase = invoice_line_values(detail)
            invoice_detail_sales_total += revenue
            if invoice.is_draft:
                draft_value += revenue
                if invoice.po_id is not None:
                    invoice_by_po[invoice.po_id]["draft"] += purchase
            elif invoice.status == models.InvoiceStatus.cancelled:
                cancelled_value += revenue
                if invoice.po_id is not None:
                    invoice_by_po[invoice.po_id]["cancelled"] += purchase
            elif invoice.status in INVOICE_INCLUDED_STATUSES:
                invoice_revenue += revenue
                invoice_purchase += purchase
                if invoice.po_id is not None:
                    invoice_by_po[invoice.po_id]["purchase"] += purchase

    po_ids = {
        item.id
        for item in db.query(models.PurchaseOrder).filter(
            models.PurchaseOrder.tanggal_po >= start_date,
            models.PurchaseOrder.tanggal_po <= end_date,
        ).all()
        if dapur_id is None or item.dapur_id == dapur_id
    }
    po_ids.update(item.po_id for item in invoices if item.po_id is not None)
    for transaction in actual_transactions + estimates:
        po_ids.update(transaction_po_ids(transaction))
    po_ids.update(item.po_id for item in debts if item.po_id is not None)

    allocations_by_po = defaultdict(lambda: {"allocated": ZERO, "extra": ZERO, "estimate": ZERO})
    actual_purchase_total = ZERO
    unallocated_total = ZERO
    overallocated_total = ZERO
    unpaid_actual_total = ZERO
    unallocated_transactions = []
    duplicate_groups = defaultdict(list)
    for transaction in actual_transactions:
        transaction_value = (
            decimal_value(transaction.total)
            if dapur_id is None
            else transaction_actual_for_kitchen(transaction, dapur_id)
        )
        actual_purchase_total += transaction_value
        if transaction.status != models.BelanjaStatus.lunas:
            unpaid_actual_total += transaction_value
        if transaction.supplier_id is not None:
            duplicate_groups[
                (
                    transaction.supplier_id,
                    transaction.tanggal_belanja,
                    decimal_value(transaction.total).quantize(CENT),
                )
            ].append(transaction)
        for detail in transaction.details:
            detail_total = _line_total(detail)
            linked_total = ZERO
            for allocation in _active_allocations(detail):
                amount = _allocation_total(allocation)
                allocations_by_po[allocation.po_id]["allocated"] += amount
                linked_total += amount
            for extra in detail.alokasi_tambahan:
                amount = _allocation_total(extra)
                allocations_by_po[extra.po_id]["extra"] += amount
                linked_total += amount
            if linked_total < detail_total:
                missing = detail_total - linked_total
                unallocated_total += missing
                unallocated_transactions.append(
                    {
                        "transaksi_id": transaction.id,
                        "nomor_transaksi": transaction.nomor_transaksi,
                        "tanggal": transaction.tanggal_belanja.isoformat(),
                        "po_ids": sorted(transaction_po_ids(transaction)),
                        "nilai": money_value(missing),
                    }
                )
            elif linked_total > detail_total:
                overallocated_total += linked_total - detail_total

    estimate_total = ZERO
    for transaction in estimates:
        amount = decimal_value(transaction.total)
        estimate_total += amount
        if transaction.auto_po_id is not None:
            allocations_by_po[transaction.auto_po_id]["estimate"] += amount

    debt_total = ZERO
    debt_paid_total = ZERO
    debt_remaining_total = ZERO
    estimated_debt_total = ZERO
    estimated_debt_paid_total = ZERO
    estimated_debt_remaining_total = ZERO
    debt_issue_count = 0
    debt_mismatch_value = ZERO
    for debt in debts:
        amount = decimal_value(debt.jumlah)
        paid = decimal_value(debt.jumlah_terbayar)
        remaining = decimal_value(debt.sisa)
        if debt.id in estimated_debt_ids:
            estimated_debt_total += amount
            estimated_debt_paid_total += paid
            estimated_debt_remaining_total += remaining
            continue
        debt_total += amount
        debt_paid_total += paid
        debt_remaining_total += remaining
        linked = linked_by_debt.get(debt.id, [])
        linked_total = sum((decimal_value(item.total) for item in linked), ZERO)
        payment_total = sum(
            (decimal_value(item.jumlah_bayar) for item in debt.pembayaran_list),
            ZERO,
        )
        expected_status = _expected_debt_status(amount, paid)
        purchase_status = DEBT_TO_PURCHASE_STATUS[expected_status]
        mismatch = (
            (bool(linked) and abs(amount - linked_total) > CENT)
            or abs(remaining - (amount - paid)) > CENT
            or abs(paid - payment_total) > CENT
            or debt.status != expected_status
            or any(item.status != purchase_status for item in linked)
        )
        if mismatch:
            debt_issue_count += 1
            debt_mismatch_value += max(
                abs(amount - linked_total),
                abs(remaining - (amount - paid)),
                abs(paid - payment_total),
            )
        if debt.po_id is not None:
            po_ids.add(debt.po_id)
        elif len({po_id for item in linked for po_id in transaction_po_ids(item)}) == 1:
            po_ids.update(po_id for item in linked for po_id in transaction_po_ids(item))

    pos = (
        db.query(models.PurchaseOrder)
        .options(
            joinedload(models.PurchaseOrder.dapur),
            selectinload(models.PurchaseOrder.details),
        )
        .filter(models.PurchaseOrder.id.in_(po_ids))
        .order_by(models.PurchaseOrder.tanggal_po, models.PurchaseOrder.id)
        .all()
        if po_ids
        else []
    )
    if dapur_id is not None:
        pos = [item for item in pos if item.dapur_id == dapur_id]

    po_detail_ids = [detail.id for po in pos for detail in po.details]
    actual_qty_by_po_detail = defaultdict(Decimal)
    if po_detail_ids:
        allocations = (
            db.query(models.BelanjaPOAlokasi)
            .join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            )
            .join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            )
            .filter(
                models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids),
                models.BelanjaPOAlokasi.status != "superseded",
                actual_purchase_filter(),
            )
            .all()
        )
        for allocation in allocations:
            actual_qty_by_po_detail[allocation.po_detail_id] += decimal_value(
                allocation.qty_alokasi
            )
    stock_qty_by_po_detail = defaultdict(Decimal)
    stock_rows = (
        db.query(
            models.POSupplierReceiptDetail.po_detail_id,
            func.sum(models.POSupplierReceiptDetail.qty_kurang),
        )
        .filter(
            models.POSupplierReceiptDetail.po_detail_id.in_(po_detail_ids),
            models.POSupplierReceiptDetail.shortage_action == "stock",
        )
        .group_by(models.POSupplierReceiptDetail.po_detail_id)
        .all()
        if po_detail_ids
        else []
    )
    for detail_id, quantity in stock_rows:
        stock_qty_by_po_detail[detail_id] = decimal_value(quantity)

    cause_totals = defaultdict(lambda: {"nominal": ZERO, "count": 0})

    def add_cause(causes, code, amount=ZERO):
        amount = abs(decimal_value(amount))
        causes.append(
            {"code": code, "label": CAUSE_LABELS[code], "nominal": money_value(amount)}
        )
        cause_totals[code]["nominal"] += amount
        cause_totals[code]["count"] += 1

    po_differences = []
    unexplained_total = ZERO
    po_invoice_total = ZERO
    po_actual_allocation_total = ZERO
    po_estimate_total = ZERO
    for po in pos:
        invoice_values = invoice_by_po[po.id]
        purchase_values = allocations_by_po[po.id]
        invoice_cost = invoice_values["purchase"]
        allocated = purchase_values["allocated"]
        extras = purchase_values["extra"]
        estimate = purchase_values["estimate"]
        difference = invoice_cost - allocated - extras
        residual = difference - estimate
        causes = []
        if estimate:
            add_cause(causes, "estimate_pending", estimate)
        if extras:
            add_cause(causes, "extra_items", extras)
        if invoice_values["draft"]:
            add_cause(causes, "draft_invoice", invoice_values["draft"])
        if invoice_values["cancelled"]:
            add_cause(causes, "cancelled_invoice", invoice_values["cancelled"])

        shortfall_value = ZERO
        stock_value = ZERO
        planned_qty = ZERO
        actual_qty = ZERO
        for detail in po.details:
            planned = decimal_value(detail.qty)
            actual = actual_qty_by_po_detail[detail.id]
            planned_qty += planned
            actual_qty += actual
            shortfall_qty = max(planned - actual, ZERO)
            shortfall_value += shortfall_qty * decimal_value(detail.harga_satuan)
            stock_value += min(
                shortfall_qty, stock_qty_by_po_detail[detail.id]
            ) * decimal_value(detail.harga_satuan)
        if shortfall_value:
            add_cause(causes, "actual_qty_below_po", shortfall_value)
        if stock_value:
            add_cause(causes, "warehouse_stock_confirmed", stock_value)

        po_month = po.tanggal_po.strftime("%Y-%m")
        date_mismatch_value = sum(
            (
                sum(
                    (invoice_line_values(line)[1] for line in invoice.details),
                    ZERO,
                )
                for invoice in invoices
                if invoice.po_id == po.id
                and invoice.tanggal_invoice.strftime("%Y-%m") != po_month
                and invoice_is_included(invoice)
            ),
            ZERO,
        )
        date_mismatch_value += sum(
            (
                _allocation_total(allocation)
                for transaction in actual_transactions
                for detail in transaction.details
                for allocation in _active_allocations(detail)
                if allocation.po_id == po.id
                and transaction.tanggal_belanja.strftime("%Y-%m") != po_month
            ),
            ZERO,
        )
        date_mismatch_value += sum(
            (
                _allocation_total(extra)
                for transaction in actual_transactions
                for detail in transaction.details
                for extra in detail.alokasi_tambahan
                if extra.po_id == po.id
                and transaction.tanggal_belanja.strftime("%Y-%m") != po_month
            ),
            ZERO,
        )
        if date_mismatch_value:
            add_cause(causes, "date_reference_difference", date_mismatch_value)

        po_debt = [
            debt for debt in debts
            if debt.id not in estimated_debt_ids
            and debt_po_ids_by_id.get(debt.id) == {po.id}
        ]
        for debt in po_debt:
            linked = linked_by_debt.get(debt.id, [])
            linked_total = sum((decimal_value(item.total) for item in linked), ZERO)
            debt_amount = decimal_value(debt.jumlah)
            debt_paid = decimal_value(debt.jumlah_terbayar)
            debt_remaining = decimal_value(debt.sisa)
            payment_total = sum(
                (
                    decimal_value(payment.jumlah_bayar)
                    for payment in debt.pembayaran_list
                ),
                ZERO,
            )
            expected_status = _expected_debt_status(debt_amount, debt_paid)
            purchase_status = DEBT_TO_PURCHASE_STATUS[expected_status]
            po_debt_mismatch = (
                abs(debt_amount - linked_total) > CENT
                or abs(debt_remaining - (debt_amount - debt_paid)) > CENT
                or abs(debt_paid - payment_total) > CENT
                or debt.status != expected_status
                or any(item.status != purchase_status for item in linked)
            )
            if po_debt_mismatch:
                add_cause(
                    causes,
                    "debt_purchase_mismatch",
                    max(
                        abs(debt_amount - linked_total),
                        abs(debt_remaining - (debt_amount - debt_paid)),
                        abs(debt_paid - payment_total),
                    ),
                )
        if abs(difference) > CENT:
            add_cause(causes, "unexplained_residual", residual)

        po_invoice_total += invoice_cost
        po_actual_allocation_total += allocated + extras
        po_estimate_total += estimate
        unexplained_total += abs(residual)
        if abs(difference) > CENT or causes:
            po_differences.append(
                {
                    "po_id": po.id,
                    "nomor_po": po.nomor_po,
                    "status": status_value(po.status),
                    "dapur_id": po.dapur_id,
                    "dapur_nama": po.dapur.nama if po.dapur else None,
                    "tanggal_po": po.tanggal_po.isoformat(),
                    "nilai_beli_invoice": money_value(invoice_cost),
                    "nilai_alokasi_aktual": money_value(allocated),
                    "nilai_tambahan_aktual": money_value(extras),
                    "estimasi_belum_dikonfirmasi": money_value(estimate),
                    "hutang": {
                        "jumlah": money_value(sum((decimal_value(item.jumlah) for item in po_debt), ZERO)),
                        "terbayar": money_value(sum((decimal_value(item.jumlah_terbayar) for item in po_debt), ZERO)),
                        "sisa": money_value(sum((decimal_value(item.sisa) for item in po_debt), ZERO)),
                    },
                    "selisih_invoice_vs_belanja": money_value(difference),
                    "sisa_tidak_terjelaskan": money_value(residual),
                    "qty_po": money_value(planned_qty),
                    "qty_aktual": money_value(actual_qty),
                    "qty_kurang_indikatif": money_value(max(planned_qty - actual_qty, ZERO)),
                    "penyebab": causes,
                }
            )

    duplicate_candidates = []
    for (supplier_id, purchase_date, amount), group in duplicate_groups.items():
        if len(group) < 2:
            continue
        excess = max(
            sum((decimal_value(item.total) for item in group), ZERO)
            - max((decimal_value(item.total) for item in group), default=ZERO),
            ZERO,
        )
        duplicate_candidates.append(
            {
                "supplier_id": supplier_id,
                "tanggal": purchase_date.isoformat(),
                "jumlah": money_value(amount),
                "transaksi_ids": [item.id for item in group],
                "nomor_transaksi": [item.nomor_transaksi for item in group],
                "nominal_kandidat_berlebih": money_value(excess),
            }
        )
        cause_totals["duplicate_candidate"]["nominal"] += excess
        cause_totals["duplicate_candidate"]["count"] += 1
    if unallocated_total:
        cause_totals["purchase_without_allocation"]["nominal"] += unallocated_total
        cause_totals["purchase_without_allocation"]["count"] += len(unallocated_transactions)
    if overallocated_total:
        cause_totals["allocation_exceeds_detail"]["nominal"] += overallocated_total
        cause_totals["allocation_exceeds_detail"]["count"] += 1
    if debt_issue_count:
        cause_totals["debt_purchase_mismatch"]["nominal"] += debt_mismatch_value
        cause_totals["debt_purchase_mismatch"]["count"] += debt_issue_count

    safe_repairs = find_safe_debt_status_repairs(
        db, month=month, dapur_id=dapur_id
    )
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "periode": {
            "bulan": month,
            "tanggal_mulai": start_date.isoformat(),
            "tanggal_selesai": end_date.isoformat(),
            "dapur_id": dapur_id,
            "dapur_nama": kitchen.nama if kitchen else None,
        },
        "definisi": {
            "pendapatan": "Invoice non-draft status paid/unpaid; qty x harga_jual; tanggal_invoice.",
            "modal_invoice": "Invoice non-draft status paid/unpaid; qty x harga_beli; tanggal_invoice.",
            "belanja_aktual": "TransaksiBelanja.total tanpa estimasi auto-PO yang receipt_confirmed_at kosong; tanggal_belanja.",
            "hutang": "HutangSupplier jumlah, terbayar, dan sisa menurut tanggal hutang; estimasi belum dikonfirmasi dikecualikan.",
            "draft_cancelled": "Draft dan cancelled tidak masuk nilai invoice aktif; nilainya ditampilkan terpisah.",
            "nilai_penyebab": "Penyebab dapat tumpang tindih; nominal penyebab tidak dijumlahkan sebagai total selisih.",
            "referensi_tanggal": {
                "invoice": "tanggal_invoice",
                "belanja": ACTUAL_PURCHASE_DATE_BASIS,
                "hutang": SUPPLIER_DEBT_DATE_BASIS,
                "po": "PurchaseOrder.tanggal_po",
            },
        },
        "total": {
            "pendapatan_invoice": money_value(invoice_revenue),
            "modal_invoice": money_value(invoice_purchase),
            "belanja_aktual": money_value(actual_purchase_total),
            "selisih_invoice_beli_vs_belanja": money_value(invoice_purchase - actual_purchase_total),
            "hutang_jumlah": money_value(debt_total),
            "hutang_terbayar": money_value(debt_paid_total),
            "hutang_sisa": money_value(debt_remaining_total),
            "hutang_estimasi_jumlah": money_value(estimated_debt_total),
            "hutang_estimasi_terbayar": money_value(estimated_debt_paid_total),
            "hutang_estimasi_sisa": money_value(estimated_debt_remaining_total),
            "belanja_transaksi_non_lunas": money_value(unpaid_actual_total),
            "selisih_hutang_sisa_vs_belanja_non_lunas": money_value(
                debt_remaining_total - unpaid_actual_total
            ),
            "belanja_tidak_teralokasi": money_value(unallocated_total),
            "alokasi_melebihi_detail": money_value(overallocated_total),
            "estimasi_belum_dikonfirmasi": money_value(estimate_total),
            "nilai_invoice_draft_dikecualikan": money_value(draft_value),
            "nilai_invoice_cancelled_dikecualikan": money_value(cancelled_value),
            "jumlah_hutang_belanja_tidak_sinkron": debt_issue_count,
            "nominal_selisih_hutang_belanja": money_value(debt_mismatch_value),
            "jumlah_status_hutang_aman_diperbaiki": len(safe_repairs),
            "invoice_jumlah_per_status": dict(invoice_status_counts),
            "invoice_total_header": money_value(invoice_header_total),
            "invoice_total_detail_jual": money_value(invoice_detail_sales_total),
            "po_invoice_beli_dalam_periode": money_value(po_invoice_total),
            "po_alokasi_tambahan_dalam_periode": money_value(po_actual_allocation_total),
            "po_estimasi_dalam_periode": money_value(po_estimate_total),
            "sisa_selisih_po_tidak_terjelaskan": money_value(unexplained_total),
        },
        "penyebab": [
            {
                "kode": code,
                "label": CAUSE_LABELS[code],
                "nominal": money_value(metrics["nominal"]),
                "jumlah": metrics["count"],
            }
            for code, metrics in sorted(cause_totals.items())
        ],
        "pos_selisih": sorted(
            po_differences,
            key=lambda item: (
                abs(item["sisa_tidak_terjelaskan"]),
                abs(item["selisih_invoice_vs_belanja"]),
            ),
            reverse=True,
        ),
        "transaksi_tanpa_alokasi": unallocated_transactions,
        "kandidat_duplikat": duplicate_candidates,
        "hutang_perlu_review": {
            "jumlah": debt_issue_count,
            "nominal_selisih_absolut": money_value(debt_mismatch_value),
        },
        "status_hutang_aman_diperbaiki": [
            {
                "hutang_id": repair["debt"].id,
                "transaksi_ids": [item.id for item in repair["transactions"]],
                "status_hutang_baru": status_value(repair["debt_status"]),
                "status_belanja_baru": status_value(repair["purchase_status"]),
                "sisa_baru": money_value(repair["remaining"]),
            }
            for repair in safe_repairs
        ],
    }
