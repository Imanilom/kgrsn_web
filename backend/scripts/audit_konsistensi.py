"""Dry-run SELECT-only audit for invoices, purchases, supplier debt, and PO allocations."""

import argparse
import csv
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL


BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CSV_PATH = Path(__file__).resolve().with_name("audit_konsistensi.csv")
ZERO = Decimal("0")
CENT = Decimal("0.01")
CSV_FIELDS = (
    "row_type",
    "periode",
    "dapur_id",
    "dapur_nama",
    "po_id",
    "nomor_po",
    "transaksi_id",
    "nomor_transaksi",
    "invoice_id",
    "nomor_invoice",
    "status",
    "is_draft",
    "metric",
    "value",
    "qty",
    "penyebab",
    "keterangan",
)
DEBT_STATUS_FOR_BELANJA = {
    "draft": "belum_lunas",
    "sebagian": "sebagian",
    "lunas": "lunas",
}


class AuditSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    DB_HOST: str = "localhost"
    DB_PORT: int = 3306
    DB_USER: str = "root"
    DB_PASSWORD: str = ""
    DB_NAME: str = "kgrsn_db"


def as_decimal(value):
    return Decimal(str(value)) if value is not None else ZERO


def money_or_calculated(subtotal, quantity, unit_price):
    return as_decimal(subtotal) or (as_decimal(quantity) * as_decimal(unit_price))


def month_of(value):
    return value.strftime("%Y-%m") if value else "tanpa_tanggal"


def add_row(rows, **values):
    row = {field: "" for field in CSV_FIELDS}
    row.update(values)
    if isinstance(row["value"], Decimal):
        row["value"] = format(row["value"], "f")
    if isinstance(row["qty"], Decimal):
        row["qty"] = format(row["qty"], "f")
    if row["is_draft"] is not None and row["is_draft"] != "":
        row["is_draft"] = str(bool(row["is_draft"])).lower()
    rows.append(row)


def fetch_rows(connection, sql):
    return [dict(row) for row in connection.execute(text(sql)).mappings()]


def database_snapshot(connection):
    return {
        "kitchens": fetch_rows(
            connection,
            "SELECT id, kode, nama FROM dapur",
        ),
        "pos": fetch_rows(
            connection,
            "SELECT id, nomor_po, dapur_id, tanggal_po, status "
            "FROM purchase_order",
        ),
        "po_details": fetch_rows(
            connection,
            "SELECT id, po_id, qty, harga_satuan FROM po_detail",
        ),
        "invoices": fetch_rows(
            connection,
            "SELECT id, nomor_invoice, po_id, dapur_id, tanggal_invoice, "
            "status, is_draft, total FROM invoice",
        ),
        "invoice_details": fetch_rows(
            connection,
            "SELECT d.invoice_id, i.po_id, i.dapur_id, i.tanggal_invoice, "
            "i.status, i.is_draft, i.nomor_invoice, d.qty, d.harga_beli, "
            "d.harga_jual, d.subtotal "
            "FROM invoice_detail d JOIN invoice i ON i.id = d.invoice_id",
        ),
        "transactions": fetch_rows(
            connection,
            "SELECT id, nomor_transaksi, tanggal_belanja, supplier_id, total, "
            "status, hutang_id, auto_po_id, receipt_confirmed_at "
            "FROM transaksi_belanja",
        ),
        "transaction_details": fetch_rows(
            connection,
            "SELECT id, transaksi_id, qty_beli, harga_satuan, subtotal "
            "FROM transaksi_belanj_detail",
        ),
        "allocations": fetch_rows(
            connection,
            "SELECT id, detail_id, po_id, po_detail_id, qty_alokasi, "
            "harga_satuan, subtotal, status FROM belanja_po_alokasi",
        ),
        "extras": fetch_rows(
            connection,
            "SELECT id, detail_id, po_id, qty_alokasi, harga_satuan, subtotal "
            "FROM belanja_po_tambahan",
        ),
        "debts": fetch_rows(
            connection,
            "SELECT id, po_id, supplier_id, tanggal, jumlah, "
            "jumlah_terbayar, sisa, status FROM hutang_supplier",
        ),
        "receipts": fetch_rows(
            connection,
            "SELECT r.po_id, d.po_detail_id, d.qty_kurang, d.shortage_action "
            "FROM po_supplier_receipt_detail d "
            "JOIN po_supplier_receipt r ON r.id = d.receipt_id",
        ),
    }


def build_audit(snapshot):
    rows = []
    kitchens = {
        item["id"]: {"kode": item["kode"], "nama": item["nama"]}
        for item in snapshot["kitchens"]
    }
    pos = {item["id"]: item for item in snapshot["pos"]}
    po_details = {item["id"]: item for item in snapshot["po_details"]}
    invoices = {item["id"]: item for item in snapshot["invoices"]}
    transactions = {item["id"]: item for item in snapshot["transactions"]}
    details = {item["id"]: item for item in snapshot["transaction_details"]}

    invoice_month = defaultdict(
        lambda: {
            "invoice_ids": set(),
            "nilai_jual": ZERO,
            "nilai_beli": ZERO,
            "total_header": ZERO,
        }
    )
    invoice_by_po = defaultdict(
        lambda: {
            "nilai_beli_aktif": ZERO,
            "draft_beli": ZERO,
            "cancelled_beli": ZERO,
            "invoice_ids_aktif": set(),
            "invoice_dates": set(),
        }
    )
    invoice_beli_by_id = defaultdict(lambda: ZERO)
    invoice_jual_detail_by_id = defaultdict(lambda: ZERO)

    for invoice in snapshot["invoices"]:
        po = pos.get(invoice["po_id"])
        dapur_id = invoice["dapur_id"] or (po["dapur_id"] if po else None)
        bucket = (
            month_of(invoice["tanggal_invoice"]),
            dapur_id,
            str(invoice["status"]),
            bool(invoice["is_draft"]),
        )
        invoice_month[bucket]["invoice_ids"].add(invoice["id"])
        invoice_month[bucket]["total_header"] += as_decimal(invoice["total"])

    for item in snapshot["invoice_details"]:
        po = pos.get(item["po_id"])
        dapur_id = item["dapur_id"] or (po["dapur_id"] if po else None)
        key = (
            month_of(item["tanggal_invoice"]),
            dapur_id,
            str(item["status"]),
            bool(item["is_draft"]),
        )
        invoice_month[key]["nilai_jual"] += (
            as_decimal(item["qty"]) * as_decimal(item["harga_jual"])
        )
        invoice_month[key]["nilai_beli"] += (
            as_decimal(item["qty"]) * as_decimal(item["harga_beli"])
        )
        line_buy = as_decimal(item["qty"]) * as_decimal(item["harga_beli"])
        invoice_jual_detail_by_id[item["invoice_id"]] += money_or_calculated(
            item["subtotal"],
            item["qty"],
            item["harga_jual"],
        )
        if item["po_id"] is not None:
            po_bucket = invoice_by_po[item["po_id"]]
            if item["is_draft"]:
                po_bucket["draft_beli"] += line_buy
            if item["status"] == "cancelled":
                po_bucket["cancelled_beli"] += line_buy
            if not item["is_draft"] and item["status"] != "cancelled":
                po_bucket["nilai_beli_aktif"] += line_buy
                po_bucket["invoice_ids_aktif"].add(item["invoice_id"])
                po_bucket["invoice_dates"].add(item["tanggal_invoice"])
                invoice_beli_by_id[item["invoice_id"]] += line_buy

    invoice_header_line_issues = []
    invoice_header_line_diff_abs = ZERO
    for invoice in snapshot["invoices"]:
        difference = (
            as_decimal(invoice["total"])
            - invoice_jual_detail_by_id[invoice["id"]]
        )
        if abs(difference) <= CENT:
            continue
        invoice_header_line_diff_abs += abs(difference)
        invoice_header_line_issues.append((invoice, difference))
        invoice_dapur_id = invoice["dapur_id"] or (
            pos.get(invoice["po_id"], {}).get("dapur_id")
            if invoice["po_id"] is not None
            else None
        )
        add_row(
            rows,
            row_type="invoice_header_vs_detail",
            periode=month_of(invoice["tanggal_invoice"]),
            dapur_id=invoice_dapur_id or "",
            dapur_nama=kitchens.get(invoice_dapur_id, {}).get("nama", ""),
            po_id=invoice["po_id"] or "",
            nomor_po=pos.get(invoice["po_id"], {}).get("nomor_po", ""),
            invoice_id=invoice["id"],
            nomor_invoice=invoice["nomor_invoice"],
            status=invoice["status"],
            is_draft=invoice["is_draft"],
            metric="selisih_total_header_minus_detail",
            value=difference,
            penyebab="total_header_invoice_berbeda_dari_jumlah_detail",
            keterangan=(
                f"total_header={invoice['total']}; "
                f"total_detail={invoice_jual_detail_by_id[invoice['id']]}"
            ),
        )

    transactions_by_id = {key: value for key, value in transactions.items()}
    actual_transaction_ids = {
        item["id"]
        for item in snapshot["transactions"]
        if item["auto_po_id"] is None or item["receipt_confirmed_at"] is not None
    }
    estimate_transaction_ids = set(transactions) - actual_transaction_ids
    transaction_details_by_id = defaultdict(list)
    detail_total_by_transaction = defaultdict(Decimal)
    for detail in snapshot["transaction_details"]:
        transaction_details_by_id[detail["transaksi_id"]].append(detail)
        detail_total_by_transaction[detail["transaksi_id"]] += money_or_calculated(
            detail["subtotal"],
            detail["qty_beli"],
            detail["harga_satuan"],
        )

    allocation_amount_by_detail = defaultdict(Decimal)
    allocation_qty_by_po_detail = defaultdict(Decimal)
    allocation_amount_by_po = defaultdict(Decimal)
    allocation_qty_by_po = defaultdict(Decimal)
    transaction_allocation_by_id = defaultdict(Decimal)
    allocation_dates_by_po = defaultdict(set)
    allocation_amount_by_po_month = defaultdict(Decimal)
    allocation_by_month_kitchen = defaultdict(Decimal)
    active_allocation_rows_by_po = defaultdict(int)
    active_po_ids_by_transaction = defaultdict(set)

    for allocation in snapshot["allocations"]:
        if allocation["status"] == "superseded":
            continue
        detail = details.get(allocation["detail_id"])
        transaction = transactions.get(detail["transaksi_id"]) if detail else None
        if not detail or not transaction or transaction["id"] not in actual_transaction_ids:
            continue
        amount = money_or_calculated(
            allocation["subtotal"],
            allocation["qty_alokasi"],
            allocation["harga_satuan"],
        )
        po_id = allocation["po_id"]
        po = pos.get(po_id)
        allocation_amount_by_detail[allocation["detail_id"]] += amount
        allocation_qty_by_po_detail[allocation["po_detail_id"]] += as_decimal(
            allocation["qty_alokasi"]
        )
        allocation_amount_by_po[po_id] += amount
        allocation_qty_by_po[po_id] += as_decimal(allocation["qty_alokasi"])
        transaction_allocation_by_id[transaction["id"]] += amount
        active_allocation_rows_by_po[po_id] += 1
        active_po_ids_by_transaction[transaction["id"]].add(po_id)
        allocation_dates_by_po[po_id].add(transaction["tanggal_belanja"])
        allocation_amount_by_po_month[
            (po_id, month_of(transaction["tanggal_belanja"]))
        ] += amount
        if po:
            allocation_by_month_kitchen[
                (month_of(transaction["tanggal_belanja"]), po["dapur_id"])
            ] += amount

    extra_amount_by_detail = defaultdict(Decimal)
    extra_amount_by_po = defaultdict(Decimal)
    extra_qty_by_po = defaultdict(Decimal)
    transaction_extra_by_id = defaultdict(Decimal)
    extra_dates_by_po = defaultdict(set)
    extra_amount_by_po_month = defaultdict(Decimal)
    extra_by_month_kitchen = defaultdict(Decimal)
    for extra in snapshot["extras"]:
        detail = details.get(extra["detail_id"])
        transaction = transactions.get(detail["transaksi_id"]) if detail else None
        if not detail or not transaction or transaction["id"] not in actual_transaction_ids:
            continue
        amount = money_or_calculated(
            extra["subtotal"],
            extra["qty_alokasi"],
            extra["harga_satuan"],
        )
        po_id = extra["po_id"]
        po = pos.get(po_id)
        extra_amount_by_detail[extra["detail_id"]] += amount
        extra_amount_by_po[po_id] += amount
        extra_qty_by_po[po_id] += as_decimal(extra["qty_alokasi"])
        transaction_extra_by_id[transaction["id"]] += amount
        active_po_ids_by_transaction[transaction["id"]].add(po_id)
        extra_dates_by_po[po_id].add(transaction["tanggal_belanja"])
        extra_amount_by_po_month[
            (po_id, month_of(transaction["tanggal_belanja"]))
        ] += amount
        if po:
            extra_by_month_kitchen[
                (month_of(transaction["tanggal_belanja"]), po["dapur_id"])
            ] += amount

    estimate_by_po = defaultdict(Decimal)
    estimate_by_month = defaultdict(lambda: {"count": 0, "total": ZERO})
    actual_by_month = defaultdict(lambda: {"count": 0, "total": ZERO})
    unallocated_by_month = defaultdict(Decimal)
    overallocated_by_month = defaultdict(Decimal)
    unallocated_by_kitchen = defaultdict(Decimal)
    unallocated_total = ZERO
    overallocated_total = ZERO
    header_detail_mismatch_total = ZERO

    for transaction in snapshot["transactions"]:
        transaction_id = transaction["id"]
        month = month_of(transaction["tanggal_belanja"])
        if transaction_id in estimate_transaction_ids:
            amount = as_decimal(transaction["total"])
            estimate_by_po[transaction["auto_po_id"]] += amount
            estimate_by_month[month]["count"] += 1
            estimate_by_month[month]["total"] += amount
            continue

        actual_by_month[month]["count"] += 1
        actual_by_month[month]["total"] += as_decimal(transaction["total"])
        detail_total = detail_total_by_transaction[transaction_id]
        linked_total = (
            transaction_allocation_by_id[transaction_id]
            + transaction_extra_by_id[transaction_id]
        )
        missing = max(detail_total - linked_total, ZERO)
        excess = max(linked_total - detail_total, ZERO)
        unallocated_by_month[month] += missing
        overallocated_by_month[month] += excess
        unallocated_total += missing
        overallocated_total += excess

        if detail_total != as_decimal(transaction["total"]):
            header_detail_mismatch_total += abs(
                detail_total - as_decimal(transaction["total"])
            )

        if missing > ZERO:
            linked_po_ids = active_po_ids_by_transaction[transaction_id]
            kitchen_id = None
            if transaction["auto_po_id"] is not None:
                linked_po = pos.get(transaction["auto_po_id"])
                kitchen_id = linked_po["dapur_id"] if linked_po else None
            elif len(linked_po_ids) == 1:
                linked_po = pos.get(next(iter(linked_po_ids)))
                kitchen_id = linked_po["dapur_id"] if linked_po else None
            unallocated_by_kitchen[(month, kitchen_id)] += missing
            cause = (
                "transaksi_dengan_po_tanpa_alokasi"
                if transaction["auto_po_id"] is not None
                else "transaksi_tanpa_alokasi_atau_po"
            )
            add_row(
                rows,
                row_type="transaksi_tidak_teralokasi",
                periode=month,
                dapur_id=kitchen_id or "",
                dapur_nama=kitchens.get(kitchen_id, {}).get("nama", ""),
                po_id=transaction["auto_po_id"] or "",
                nomor_po=(
                    pos.get(transaction["auto_po_id"], {}).get("nomor_po", "")
                    if transaction["auto_po_id"] is not None
                    else ""
                ),
                transaksi_id=transaction_id,
                nomor_transaksi=transaction["nomor_transaksi"],
                metric="nilai_detail_tanpa_alokasi_aktif",
                value=missing,
                penyebab=cause,
                keterangan=(
                    "Nilai detail aktual dikurangi alokasi aktif dan tambahan; "
                    "angka ini bukan dasar auto-match."
                ),
            )
        if excess > ZERO:
            add_row(
                rows,
                row_type="alokasi_melebihi_detail",
                periode=month,
                transaksi_id=transaction_id,
                nomor_transaksi=transaction["nomor_transaksi"],
                metric="alokasi_dan_tambahan_di_atas_nilai_detail",
                value=excess,
                penyebab="data_alokasi_tidak_seimbang",
                keterangan="Perlu rekonsiliasi manual sebelum perubahan data.",
            )

    stock_qty_by_po_detail = defaultdict(Decimal)
    shortage_actions_by_po_detail = defaultdict(set)
    for receipt in snapshot["receipts"]:
        po_detail_id = receipt["po_detail_id"]
        if po_detail_id is None:
            continue
        action = receipt["shortage_action"]
        if action:
            shortage_actions_by_po_detail[po_detail_id].add(action)
        if action == "stock":
            stock_qty_by_po_detail[po_detail_id] += as_decimal(receipt["qty_kurang"])

    debt_transaction_by_id = {
        transaction["hutang_id"]: transaction
        for transaction in snapshot["transactions"]
        if transaction["hutang_id"] is not None
    }
    debt_by_po = defaultdict(
        lambda: {
            "jumlah": ZERO,
            "terbayar": ZERO,
            "sisa": ZERO,
            "jumlah_estimasi": ZERO,
            "terbayar_estimasi": ZERO,
            "sisa_estimasi": ZERO,
        }
    )
    debt_month = defaultdict(
        lambda: {
            "jumlah": ZERO,
            "terbayar": ZERO,
            "sisa": ZERO,
            "count": 0,
            "tipe": "",
        }
    )
    debt_issues = []
    for debt in snapshot["debts"]:
        transaction = debt_transaction_by_id.get(debt["id"])
        is_estimate = bool(
            transaction
            and transaction["auto_po_id"] is not None
            and transaction["receipt_confirmed_at"] is None
        )
        po_id = debt["po_id"]
        if po_id is None and transaction:
            po_id = transaction["auto_po_id"]
            if po_id is None:
                transaction_po_ids = active_po_ids_by_transaction[transaction["id"]]
                if len(transaction_po_ids) == 1:
                    po_id = next(iter(transaction_po_ids))
        kitchen_id = pos.get(po_id, {}).get("dapur_id") if po_id else None
        amount = as_decimal(debt["jumlah"])
        paid = as_decimal(debt["jumlah_terbayar"])
        remaining = as_decimal(debt["sisa"])
        month_key = (month_of(debt["tanggal"]), kitchen_id, str(debt["status"]), is_estimate)
        debt_bucket = debt_month[month_key]
        debt_bucket["jumlah"] += amount
        debt_bucket["terbayar"] += paid
        debt_bucket["sisa"] += remaining
        debt_bucket["count"] += 1
        if po_id is not None:
            po_debt = debt_by_po[po_id]
            suffix = "_estimasi" if is_estimate else ""
            po_debt[f"jumlah{suffix}"] += amount
            po_debt[f"terbayar{suffix}"] += paid
            po_debt[f"sisa{suffix}"] += remaining

        if transaction:
            amount_diff = amount - as_decimal(transaction["total"])
            arithmetic_diff = remaining - (amount - paid)
            expected_debt_status = DEBT_STATUS_FOR_BELANJA.get(
                str(transaction["status"])
            )
            status_diff = (
                expected_debt_status is not None
                and expected_debt_status != str(debt["status"])
            )
            if (
                abs(amount_diff) > CENT
                or abs(arithmetic_diff) > CENT
                or status_diff
            ):
                debt_issues.append(
                    {
                        "debt": debt,
                        "transaction": transaction,
                        "po_id": po_id,
                        "amount_diff": amount_diff,
                        "arithmetic_diff": arithmetic_diff,
                        "status_diff": status_diff,
                    }
                )

    po_detail_metrics = defaultdict(
        lambda: {
            "planned_qty": ZERO,
            "actual_qty": ZERO,
            "stock_qty": ZERO,
            "shortfall_value": ZERO,
            "stock_value": ZERO,
            "qty_lines": 0,
        }
    )
    for detail in snapshot["po_details"]:
        qty = as_decimal(detail["qty"])
        actual_qty = allocation_qty_by_po_detail[detail["id"]]
        stock_qty = stock_qty_by_po_detail[detail["id"]]
        shortfall = max(qty - actual_qty, ZERO)
        price = as_decimal(detail["harga_satuan"])
        metric = po_detail_metrics[detail["po_id"]]
        metric["planned_qty"] += qty
        metric["actual_qty"] += actual_qty
        metric["stock_qty"] += stock_qty
        metric["qty_lines"] += 1
        metric["shortfall_value"] += shortfall * price
        metric["stock_value"] += min(shortfall, stock_qty) * price
        if shortfall > ZERO:
            actions = sorted(shortage_actions_by_po_detail[detail["id"]])
            add_row(
                rows,
                row_type="selisih_qty_detail_po",
                periode=month_of(pos.get(detail["po_id"], {}).get("tanggal_po")),
                dapur_id=pos.get(detail["po_id"], {}).get("dapur_id", ""),
                dapur_nama=kitchens.get(
                    pos.get(detail["po_id"], {}).get("dapur_id"), {}
                ).get("nama", ""),
                po_id=detail["po_id"],
                nomor_po=pos.get(detail["po_id"], {}).get("nomor_po", ""),
                metric="qty_aktual_di_bawah_qty_po",
                value=shortfall * price,
                qty=shortfall,
                penyebab=(
                    "stok_gudang_tercatat"
                    if stock_qty > ZERO
                    else "qty_aktual_kurang_penyebab_belum_pasti"
                ),
                keterangan=(
                    f"qty PO={qty}; qty alokasi aktual={actual_qty}; "
                    f"qty kurang berlabel stock={stock_qty}; "
                    f"shortage_action={','.join(actions) or 'tidak tercatat'}; "
                    "nilai indikatif memakai harga PO."
                ),
            )

    duplicate_transaction_groups = defaultdict(list)
    for transaction in snapshot["transactions"]:
        if (
            transaction["id"] not in actual_transaction_ids
            or transaction["supplier_id"] is None
        ):
            continue
        identity = (
            transaction["supplier_id"],
            transaction["tanggal_belanja"],
            as_decimal(transaction["total"]).quantize(CENT),
        )
        duplicate_transaction_groups[identity].append(transaction)

    duplicate_transaction_rows = []
    for identity, group in duplicate_transaction_groups.items():
        if len(group) < 2:
            continue
        duplicate_transaction_rows.append((identity, group))
        for transaction in group:
            add_row(
                rows,
                row_type="kandidat_duplikat_blj",
                periode=month_of(transaction["tanggal_belanja"]),
                transaksi_id=transaction["id"],
                nomor_transaksi=transaction["nomor_transaksi"],
                metric="nominal_transaksi_kandidat",
                value=as_decimal(transaction["total"]),
                penyebab="kandidat_duplikat_perlu_verifikasi",
                keterangan=(
                    f"supplier_id={identity[0]}; "
                    "Supplier/tanggal/nominal sama; kecocokan ini tidak "
                    "membuktikan duplikasi."
                ),
            )

    duplicate_allocations = defaultdict(list)
    for allocation in snapshot["allocations"]:
        if allocation["status"] == "superseded":
            continue
        duplicate_allocations[
            (allocation["detail_id"], allocation["po_detail_id"])
        ].append(allocation)

    duplicate_allocation_groups = [
        group for group in duplicate_allocations.values() if len(group) > 1
    ]
    for group in duplicate_allocation_groups:
        first = group[0]
        detail = details.get(first["detail_id"])
        transaction = transactions.get(detail["transaksi_id"]) if detail else None
        add_row(
            rows,
            row_type="kandidat_duplikat_alokasi",
            periode=month_of(transaction["tanggal_belanja"]) if transaction else "",
            po_id=first["po_id"],
            nomor_po=pos.get(first["po_id"], {}).get("nomor_po", ""),
            transaksi_id=transaction["id"] if transaction else "",
            nomor_transaksi=transaction["nomor_transaksi"] if transaction else "",
            metric="jumlah_alokasi_aktif_untuk_detail_po",
            value=Decimal(len(group)),
            penyebab="kandidat_duplikat_alokasi_perlu_verifikasi",
            keterangan=(
                f"detail_id={first['detail_id']}; "
                f"po_detail_id={first['po_detail_id']}; "
                "baris berulang dapat berasal dari penerimaan bertahap."
            ),
        )
    invoice_groups = defaultdict(list)
    for invoice in snapshot["invoices"]:
        if invoice["po_id"] is None or invoice["is_draft"] or invoice["status"] == "cancelled":
            continue
        invoice_groups[invoice["po_id"]].append(invoice)
    multiple_invoice_pos = {
        po_id: group for po_id, group in invoice_groups.items() if len(group) > 1
    }
    for po_id, group in multiple_invoice_pos.items():
        po = pos.get(po_id)
        for invoice in group:
            add_row(
                rows,
                row_type="kandidat_beberapa_invoice_per_po",
                periode=month_of(invoice["tanggal_invoice"]),
                dapur_id=po["dapur_id"] if po else "",
                dapur_nama=(
                    kitchens.get(po["dapur_id"], {}).get("nama", "") if po else ""
                ),
                po_id=po_id,
                nomor_po=po["nomor_po"] if po else "",
                invoice_id=invoice["id"],
                nomor_invoice=invoice["nomor_invoice"],
                metric="invoice_aktif_po",
                value=as_decimal(invoice["total"]),
                penyebab="lebih_dari_satu_invoice_aktif_per_po",
            )

    po_diff_rows = []
    cause_totals = defaultdict(Decimal)
    for po_id, po in pos.items():
        invoice_data = invoice_by_po[po_id]
        debt_data = debt_by_po[po_id]
        qty_data = po_detail_metrics[po_id]
        allocated = allocation_amount_by_po[po_id]
        extras = extra_amount_by_po[po_id]
        estimate = estimate_by_po[po_id]
        invoice_beli = invoice_data["nilai_beli_aktif"]
        raw_difference = invoice_beli - allocated - extras
        difference_after_estimate = raw_difference - estimate
        cause_names = []

        if estimate > ZERO:
            cause_names.append("estimasi_belum_dikonfirmasi")
            cause_totals["estimasi_belum_dikonfirmasi"] += estimate
        if extras > ZERO:
            cause_names.append("item_tambahan_di_luar_po")
            cause_totals["item_tambahan_di_luar_po"] += extras
        if qty_data["shortfall_value"] > ZERO:
            cause_names.append("qty_aktual_di_bawah_qty_po")
            cause_totals["qty_aktual_di_bawah_qty_po_indikatif"] += (
                qty_data["shortfall_value"]
            )
        if qty_data["stock_value"] > ZERO:
            cause_names.append("stok_gudang_tercatat")
            cause_totals["stok_gudang_tercatat_indikatif"] += qty_data["stock_value"]
        if invoice_data["draft_beli"] > ZERO:
            cause_names.append("invoice_draft_dikecualikan")
            cause_totals["invoice_draft_dikecualikan"] += invoice_data["draft_beli"]
        if invoice_data["cancelled_beli"] > ZERO:
            cause_names.append("invoice_cancelled_dikecualikan")
            cause_totals["invoice_cancelled_dikecualikan"] += (
                invoice_data["cancelled_beli"]
            )
        if (
            invoice_beli > ZERO
            and active_allocation_rows_by_po[po_id] == 0
            and extras == ZERO
            and estimate == ZERO
        ):
            cause_names.append("invoice_po_tanpa_alokasi_aktual_atau_estimasi")
            cause_totals["invoice_po_tanpa_alokasi_aktual_atau_estimasi"] += invoice_beli

        date_mismatch_invoice_value = ZERO
        date_mismatch_note_value = ZERO
        for invoice in invoice_groups.get(po_id, []):
            if month_of(invoice["tanggal_invoice"]) != month_of(po["tanggal_po"]):
                date_mismatch_invoice_value += invoice_beli_by_id[invoice["id"]]
        note_dates = (
            allocation_dates_by_po[po_id] | extra_dates_by_po[po_id]
        )
        po_month = month_of(po["tanggal_po"])
        if any(month_of(note_date) != po_month for note_date in note_dates):
            date_mismatch_note_value = sum(
                (
                    amount
                    for (candidate_po_id, note_month), amount
                    in allocation_amount_by_po_month.items()
                    if candidate_po_id == po_id and note_month != po_month
                ),
                ZERO,
            ) + sum(
                (
                    amount
                    for (candidate_po_id, note_month), amount
                    in extra_amount_by_po_month.items()
                    if candidate_po_id == po_id and note_month != po_month
                ),
                ZERO,
            )
        if date_mismatch_invoice_value > ZERO or date_mismatch_note_value > ZERO:
            cause_names.append("perbedaan_acuan_bulan_po_invoice_nota")
            cause_totals["invoice_beda_bulan_dengan_po"] += date_mismatch_invoice_value
            cause_totals["nota_beda_bulan_dengan_po"] += date_mismatch_note_value

        linked_debt_issues = [
            item for item in debt_issues if item["po_id"] == po_id
        ]
        if linked_debt_issues:
            cause_names.append("hutang_tidak_sinkron_dengan_transaksi_belanja")
            cause_totals["hutang_tidak_sinkron_nominal_absolut"] += sum(
                (abs(item["amount_diff"]) for item in linked_debt_issues), ZERO
            )
        if po_id in multiple_invoice_pos:
            cause_names.append("lebih_dari_satu_invoice_aktif_per_po")
        if difference_after_estimate > CENT:
            cause_names.append("selisih_invoice_vs_alokasi_belum_terjelaskan")
            cause_totals["selisih_invoice_vs_alokasi_setelah_estimasi"] += (
                difference_after_estimate
            )

        add_row(
            rows,
            row_type="selisih_per_po",
            periode=month_of(po["tanggal_po"]),
            dapur_id=po["dapur_id"],
            dapur_nama=kitchens.get(po["dapur_id"], {}).get("nama", ""),
            po_id=po_id,
            nomor_po=po["nomor_po"],
            status=po["status"],
            metric="invoice_beli_minus_alokasi_tambahan",
            value=raw_difference,
            penyebab=";".join(cause_names) or "tidak_ada_selisih_terdeteksi",
            keterangan=(
                f"invoice_beli={invoice_beli}; alokasi_aktual={allocated}; "
                f"tambahan={extras}; estimasi_pending={estimate}; "
                f"selisih_setelah_estimasi={difference_after_estimate}; "
                f"hutang={debt_data['jumlah']}; sisa_hutang={debt_data['sisa']}; "
                f"qty_po={qty_data['planned_qty']}; "
                f"qty_alokasi={qty_data['actual_qty']}; "
                f"qty_stock_tercatat={qty_data['stock_qty']}; "
                f"invoice_beli_draft={invoice_data['draft_beli']}; "
                f"invoice_beli_cancelled={invoice_data['cancelled_beli']}; "
                f"bulan_invoice_berbeda={date_mismatch_invoice_value}; "
                f"nilai_nota_beda_bulan_po={date_mismatch_note_value}; "
                f"hutang_terbayar={debt_data['terbayar']}"
            ),
        )
        po_diff_rows.append(
            {
                "po": po,
                "invoice_beli": invoice_beli,
                "allocated": allocated,
                "extras": extras,
                "estimate": estimate,
                "debt": debt_data,
                "difference": raw_difference,
                "difference_after_estimate": difference_after_estimate,
                "cause_names": cause_names,
            }
        )

    for key, metrics in sorted(
        invoice_month.items(),
        key=lambda item: (
            item[0][0],
            item[0][1] if item[0][1] is not None else -1,
            item[0][2],
            item[0][3],
        ),
    ):
        month, kitchen_id, status, is_draft = key
        kitchen = kitchens.get(kitchen_id, {})
        for metric in ("nilai_jual", "nilai_beli", "total_header"):
            add_row(
                rows,
                row_type="invoice_bulanan_per_dapur",
                periode=month,
                dapur_id=kitchen_id or "",
                dapur_nama=kitchen.get("nama", ""),
                status=status,
                is_draft=is_draft,
                metric=metric,
                value=metrics[metric],
                keterangan=f"jumlah_invoice={len(metrics['invoice_ids'])}",
            )

    for month in sorted(set(actual_by_month) | set(estimate_by_month)):
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="jumlah_transaksi_aktual",
            value=Decimal(actual_by_month[month]["count"]),
        )
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="nilai_transaksi_aktual_header",
            value=actual_by_month[month]["total"],
        )
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="jumlah_estimasi_belum_dikonfirmasi",
            value=Decimal(estimate_by_month[month]["count"]),
            penyebab="estimasi_belum_dikonfirmasi",
        )
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="nilai_estimasi_belum_dikonfirmasi",
            value=estimate_by_month[month]["total"],
            penyebab="estimasi_belum_dikonfirmasi",
        )
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="nilai_detail_tanpa_alokasi",
            value=unallocated_by_month[month],
            penyebab="transaksi_tanpa_alokasi_atau_po",
        )
        add_row(
            rows,
            row_type="belanja_bulanan",
            periode=month,
            metric="nilai_alokasi_di_atas_detail",
            value=overallocated_by_month[month],
            penyebab="data_alokasi_tidak_seimbang",
        )

    for month, kitchen_id in sorted(
        set(allocation_by_month_kitchen) | set(extra_by_month_kitchen),
        key=lambda item: (item[0], item[1] if item[1] is not None else -1),
    ):
        kitchen = kitchens.get(kitchen_id, {})
        add_row(
            rows,
            row_type="belanja_aktual_per_dapur",
            periode=month,
            dapur_id=kitchen_id or "",
            dapur_nama=kitchen.get("nama", ""),
            metric="nilai_alokasi_aktual",
            value=allocation_by_month_kitchen[(month, kitchen_id)],
        )
        add_row(
            rows,
            row_type="belanja_aktual_per_dapur",
            periode=month,
            dapur_id=kitchen_id or "",
            dapur_nama=kitchen.get("nama", ""),
            metric="nilai_tambahan_aktual",
            value=extra_by_month_kitchen[(month, kitchen_id)],
            penyebab="item_tambahan_di_luar_po",
        )

    for (month, kitchen_id), amount in sorted(
        unallocated_by_kitchen.items(),
        key=lambda item: (item[0][0], item[0][1] if item[0][1] is not None else -1),
    ):
        kitchen = kitchens.get(kitchen_id, {})
        add_row(
            rows,
            row_type="belanja_tanpa_dapur_terpetakan",
            periode=month,
            dapur_id=kitchen_id or "",
            dapur_nama=kitchen.get("nama", "Belum terpetakan"),
            metric="nilai_detail_tanpa_alokasi",
            value=amount,
            penyebab="transaksi_tanpa_alokasi_atau_po",
        )

    for (month, kitchen_id, status, is_estimate), metrics in sorted(
        debt_month.items(),
        key=lambda item: (
            item[0][0],
            item[0][1] if item[0][1] is not None else -1,
            item[0][2],
            item[0][3],
        ),
    ):
        kitchen = kitchens.get(kitchen_id, {})
        cause = "hutang_estimasi" if is_estimate else ""
        for metric in ("jumlah", "terbayar", "sisa"):
            add_row(
                rows,
                row_type="hutang_bulanan_per_dapur",
                periode=month,
                dapur_id=kitchen_id or "",
                dapur_nama=kitchen.get("nama", ""),
                status=status,
                metric=f"hutang_{metric}",
                value=metrics[metric],
                penyebab=cause,
                keterangan=f"jumlah_record={metrics['count']}",
            )

    for po_result in po_diff_rows:
        po_id = po_result["po"]["id"]
        po = po_result["po"]
        kitchen = kitchens.get(po["dapur_id"], {})
        debt_data = po_result["debt"]
        metrics = {
            "invoice_beli_aktif": po_result["invoice_beli"],
            "invoice_beli_draft": invoice_by_po[po_id]["draft_beli"],
            "invoice_beli_cancelled": invoice_by_po[po_id]["cancelled_beli"],
            "belanja_alokasi_aktual": po_result["allocated"],
            "belanja_tambahan_aktual": po_result["extras"],
            "estimasi_belum_dikonfirmasi": po_result["estimate"],
            "hutang_jumlah": debt_data["jumlah"],
            "hutang_terbayar": debt_data["terbayar"],
            "hutang_sisa": debt_data["sisa"],
            "selisih_invoice_minus_alokasi_tambahan": po_result["difference"],
            "selisih_invoice_minus_alokasi_setelah_estimasi": (
                po_result["difference_after_estimate"]
            ),
            "qty_po": po_detail_metrics[po_id]["planned_qty"],
            "qty_aktual_dialokasikan": po_detail_metrics[po_id]["actual_qty"],
            "qty_kurang_dengan_label_stock": po_detail_metrics[po_id]["stock_qty"],
            "qty_kurang_nilai_indikatif": po_detail_metrics[po_id]["shortfall_value"],
        }
        for metric, value in metrics.items():
            add_row(
                rows,
                row_type="rekonsiliasi_po",
                periode=month_of(po["tanggal_po"]),
                dapur_id=po["dapur_id"],
                dapur_nama=kitchen.get("nama", ""),
                po_id=po_id,
                nomor_po=po["nomor_po"],
                status=po["status"],
                metric=metric,
                value=value,
                penyebab=";".join(po_result["cause_names"]),
            )

    for issue in debt_issues:
        debt = issue["debt"]
        transaction = issue["transaction"]
        po = pos.get(issue["po_id"])
        add_row(
            rows,
            row_type="selisih_hutang_transaksi",
            periode=month_of(debt["tanggal"]),
            dapur_id=po["dapur_id"] if po else "",
            dapur_nama=kitchens.get(po["dapur_id"], {}).get("nama", "") if po else "",
            po_id=issue["po_id"] or "",
            nomor_po=po["nomor_po"] if po else "",
            transaksi_id=transaction["id"],
            nomor_transaksi=transaction["nomor_transaksi"],
            status=f"belanja={transaction['status']};hutang={debt['status']}",
            metric="selisih_nominal_hutang_minus_belanja",
            value=issue["amount_diff"],
            penyebab="hutang_tidak_sinkron_dengan_status_atau_nominal_belanja",
            keterangan=(
                f"hutang_id={debt['id']}; jumlah={debt['jumlah']}; "
                f"terbayar={debt['jumlah_terbayar']}; sisa={debt['sisa']}; "
                f"selisih_aritmetika_sisa={issue['arithmetic_diff']}; "
                f"status_berbeda={issue['status_diff']}"
            ),
        )

    cause_totals["belanja_detail_tanpa_alokasi_aktif"] = unallocated_total
    cause_totals["alokasi_melebihi_nilai_detail"] = overallocated_total
    cause_totals["header_detail_belanja_selisih_absolut"] = header_detail_mismatch_total
    cause_totals["invoice_header_vs_detail_selisih_absolut"] = (
        invoice_header_line_diff_abs
    )
    cause_totals["hutang_transaksi_selisih_nominal_absolut"] = sum(
        (abs(item["amount_diff"]) for item in debt_issues), ZERO
    )

    active_invoice_without_allocation = [
        item
        for item in po_diff_rows
        if item["invoice_beli"] > ZERO
        and item["allocated"] == ZERO
        and item["extras"] == ZERO
        and item["estimate"] == ZERO
    ]

    for name, amount in sorted(cause_totals.items()):
        add_row(
            rows,
            row_type="ringkasan_penyebab",
            metric=name,
            value=amount,
            penyebab=name,
            keterangan="Penyebab dapat tumpang tindih; nominal tidak untuk dijumlahkan.",
        )

    duplicate_signals = {
        "kandidat_grup_blj_supplier_tanggal_nominal": len(duplicate_transaction_rows),
        "kandidat_alokasi_berulang_detail_po_detail": len(duplicate_allocation_groups),
        "po_dengan_beberapa_invoice_aktif": len(multiple_invoice_pos),
    }
    for name, count in duplicate_signals.items():
        add_row(
            rows,
            row_type="sinyal_duplikasi",
            metric=name,
            value=Decimal(count),
            penyebab="kandidat_bukan_bukti_duplikasi",
        )

    return {
        "rows": rows,
        "kitchens": kitchens,
        "invoice_month": invoice_month,
        "invoice_by_po": invoice_by_po,
        "actual_by_month": actual_by_month,
        "estimate_by_month": estimate_by_month,
        "unallocated_by_month": unallocated_by_month,
        "overallocated_by_month": overallocated_by_month,
        "allocation_by_month_kitchen": allocation_by_month_kitchen,
        "extra_by_month_kitchen": extra_by_month_kitchen,
        "debt_month": debt_month,
        "po_diff_rows": po_diff_rows,
        "cause_totals": cause_totals,
        "debt_issues": debt_issues,
        "invoice_header_line_issues": invoice_header_line_issues,
        "duplicate_signals": duplicate_signals,
        "active_invoice_without_allocation": active_invoice_without_allocation,
        "actual_transaction_total": sum(
            (as_decimal(item["total"]) for item in snapshot["transactions"]
             if item["id"] in actual_transaction_ids),
            ZERO,
        ),
        "estimate_transaction_total": sum(
            (as_decimal(item["total"]) for item in snapshot["transactions"]
             if item["id"] in estimate_transaction_ids),
            ZERO,
        ),
        "invoice_status_counts": {
            "total": len(snapshot["invoices"]),
            "draft": sum(bool(item["is_draft"]) for item in snapshot["invoices"]),
            "cancelled": sum(
                item["status"] == "cancelled" for item in snapshot["invoices"]
            ),
        },
    }


def print_report(result):
    months = sorted(
        set(result["actual_by_month"])
        | set(result["estimate_by_month"])
        | {key[0] for key in result["invoice_month"]}
    )
    print("AUDIT KONSISTENSI - SELECT ONLY / DRY-RUN")
    print("Invoice memakai tanggal_invoice; belanja memakai tanggal_belanja; hutang memakai tanggal.")
    print("Draft invoice dikecualikan dari pembanding aktif; cancelled dilaporkan terpisah.")
    print("Nilai per penyebab dapat tumpang tindih dan tidak boleh dijumlahkan.")
    print()
    print(
        "Bulan | invoice beli aktif | BLJ aktual | selisih invoice-BLJ | "
        "estimasi pending | detail BLJ tanpa alokasi | alokasi > detail"
    )
    for month in months:
        invoice_total = sum(
            (
                bucket["nilai_beli"]
                for (bucket_month, _dapur_id, status, is_draft), bucket
                in result["invoice_month"].items()
                if bucket_month == month and status != "cancelled" and not is_draft
            ),
            ZERO,
        )
        actual_total = result["actual_by_month"][month]["total"]
        print(
            f"{month} | Rp{invoice_total:,.2f} | Rp{actual_total:,.2f} | "
            f"Rp{invoice_total - actual_total:,.2f} | "
            f"Rp{result['estimate_by_month'][month]['total']:,.2f} | "
            f"Rp{result['unallocated_by_month'][month]:,.2f} | "
            f"Rp{result['overallocated_by_month'][month]:,.2f}"
        )

    print("\nInvoice per bulan/dapur/status/draft; alokasi belanja per bulan/dapur:")
    for key, bucket in sorted(
        result["invoice_month"].items(),
        key=lambda item: (
            item[0][0],
            item[0][1] if item[0][1] is not None else -1,
            item[0][2],
            item[0][3],
        ),
    ):
        month, kitchen_id, status, is_draft = key
        kitchen = result["kitchens"].get(kitchen_id, {})
        print(
            f"{month} | {kitchen.get('nama', 'tanpa dapur')} (id={kitchen_id}) | "
            f"{status} | draft={is_draft} | invoice={len(bucket['invoice_ids'])} | "
            f"jual=Rp{bucket['nilai_jual']:,.2f} | beli=Rp{bucket['nilai_beli']:,.2f}"
        )
    for key in sorted(
        set(result["allocation_by_month_kitchen"])
        | set(result["extra_by_month_kitchen"])
    ):
        month, kitchen_id = key
        kitchen = result["kitchens"].get(kitchen_id, {})
        print(
            f"{month} | {kitchen.get('nama', 'tanpa dapur')} (id={kitchen_id}) | "
            f"alokasi=Rp{result['allocation_by_month_kitchen'][key]:,.2f} | "
            f"tambahan=Rp{result['extra_by_month_kitchen'][key]:,.2f}"
        )

    print("\nSinyal dan ringkasan penyebab (tidak eksklusif):")
    for name, value in sorted(result["cause_totals"].items()):
        print(f"- {name}: Rp{value:,.2f}")
    print(f"- invoice_total={result['invoice_status_counts']['total']}")
    print(f"- invoice_draft={result['invoice_status_counts']['draft']}")
    print(f"- invoice_cancelled={result['invoice_status_counts']['cancelled']}")
    for name, count in sorted(result["duplicate_signals"].items()):
        print(f"- {name}: {count}")
    print(f"- pasangan hutang-belanja perlu review: {len(result['debt_issues'])}")
    print(
        "- invoice header/detail berbeda: "
        f"{len(result['invoice_header_line_issues'])}"
    )
    print("\n10 selisih PO terbesar berdasarkan nilai absolut invoice beli - alokasi/tambahan:")
    for item in sorted(
        result["po_diff_rows"],
        key=lambda row: abs(row["difference"]),
        reverse=True,
    )[:10]:
        po = item["po"]
        print(
            f"- {po['nomor_po']} | dapur_id={po['dapur_id']} | "
            f"invoice beli=Rp{item['invoice_beli']:,.2f} | "
            f"alokasi=Rp{item['allocated']:,.2f} | "
            f"tambahan=Rp{item['extras']:,.2f} | "
            f"estimasi=Rp{item['estimate']:,.2f} | "
            f"selisih=Rp{item['difference']:,.2f} | "
            f"penyebab={','.join(item['cause_names']) or 'none'}"
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--csv",
        type=Path,
        default=DEFAULT_CSV_PATH,
        help=f"path CSV output (default: {DEFAULT_CSV_PATH})",
    )
    args = parser.parse_args()
    settings = AuditSettings()
    engine = create_engine(
        URL.create(
            "mysql+pymysql",
            username=settings.DB_USER,
            password=settings.DB_PASSWORD,
            host=settings.DB_HOST,
            port=settings.DB_PORT,
            database=settings.DB_NAME,
        ),
        pool_pre_ping=True,
        connect_args={"connect_timeout": 10},
    )
    try:
        with engine.connect() as connection:
            snapshot = database_snapshot(connection)
    finally:
        engine.dispose()

    result = build_audit(snapshot)
    print_report(result)
    args.csv.parent.mkdir(parents=True, exist_ok=True)
    with args.csv.open("w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(result["rows"])
    print(f"\nCSV tersimpan: {args.csv.resolve()} ({len(result['rows'])} baris)")


if __name__ == "__main__":
    main()
