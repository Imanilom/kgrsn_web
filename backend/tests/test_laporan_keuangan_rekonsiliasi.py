import unittest
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from services.laporan_keuangan import (
    apply_safe_debt_status_repairs,
    build_reconciliation_report,
    calculate_dashboard_financials,
    calculate_margin_groups,
    calculate_profit_loss_groups,
    find_safe_debt_status_repairs,
    is_period_marked_reported,
    mark_period_reported,
    pending_transfers_without_actual_note,
)


class LaporanKeuanganRekonsiliasiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.supplier = models.Supplier(kode="SUP-REKON", nama="Supplier Rekon")
        self.kitchen = models.Dapur(kode="DAP-REKON", nama="Dapur Rekon")
        self.db.add_all([self.supplier, self.kitchen])
        self.db.flush()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _invoice(self, number, status, *, draft=False, sale=0, purchase=0, po_id=None):
        invoice = models.Invoice(
            nomor_invoice=number,
            tanggal_invoice=date(2026, 11, 10),
            total=Decimal(str(sale)),
            status=status,
            is_draft=draft,
            po_id=po_id,
            dapur_id=self.kitchen.id,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(
            models.InvoiceDetail(
                invoice_id=invoice.id,
                nama_item="Bahan",
                qty=1,
                harga_jual=sale,
                harga_beli=purchase,
                subtotal=sale,
            )
        )
        return invoice

    def test_report_includes_paid_and_unpaid_but_excludes_draft_cancelled_and_pending_estimate(self):
        po = models.PurchaseOrder(
            nomor_po="PO-REKON",
            dapur_id=self.kitchen.id,
            tanggal_po=date(2026, 11, 5),
            status=models.POStatus.approved,
            total_nilai=Decimal("100"),
        )
        self.db.add(po)
        self.db.flush()
        po_detail = models.PODetail(
            po_id=po.id,
            nama_item_raw="Bahan",
            qty=2,
            harga_satuan=50,
            subtotal=100,
        )
        self.db.add(po_detail)
        self.db.flush()
        self._invoice(
            "INV-PAID-REKON",
            models.InvoiceStatus.paid,
            sale=100,
            purchase=60,
            po_id=po.id,
        )
        self._invoice(
            "INV-UNPAID-REKON",
            models.InvoiceStatus.unpaid,
            sale=50,
            purchase=30,
            po_id=po.id,
        )
        self._invoice(
            "INV-DRAFT-REKON",
            models.InvoiceStatus.unpaid,
            draft=True,
            sale=70,
            purchase=40,
            po_id=po.id,
        )
        self._invoice(
            "INV-CANCELLED-REKON",
            models.InvoiceStatus.cancelled,
            sale=90,
            purchase=50,
            po_id=po.id,
        )
        actual = models.TransaksiBelanja(
            nomor_transaksi="BLJ-AKTUAL-REKON",
            tanggal_belanja=date(2026, 11, 12),
            supplier_id=self.supplier.id,
            total=Decimal("80"),
        )
        estimate = models.TransaksiBelanja(
            nomor_transaksi="BLJ-EST-REKON",
            tanggal_belanja=date(2026, 11, 13),
            supplier_id=self.supplier.id,
            total=Decimal("500"),
            auto_po_id=po.id,
        )
        self.db.add_all([actual, estimate])
        self.db.flush()
        detail = models.TransaksiBelanjDetail(
            transaksi_id=actual.id,
            nama_item="Bahan",
            qty_beli=1,
            harga_satuan=80,
            subtotal=80,
        )
        self.db.add(detail)
        self.db.flush()
        self.db.add(
            models.BelanjaPOAlokasi(
                detail_id=detail.id,
                po_id=po.id,
                po_detail_id=po_detail.id,
                qty_alokasi=1,
                harga_satuan=80,
                subtotal=80,
            )
        )
        self.db.commit()

        report = build_reconciliation_report(self.db, "2026-11")

        self.assertEqual(report["total"]["pendapatan_invoice"], 150)
        self.assertEqual(report["total"]["modal_invoice"], 90)
        self.assertEqual(report["total"]["belanja_aktual"], 80)
        self.assertEqual(report["total"]["estimasi_belum_dikonfirmasi"], 500)
        self.assertEqual(report["total"]["nilai_invoice_draft_dikecualikan"], 70)
        self.assertEqual(report["total"]["nilai_invoice_cancelled_dikecualikan"], 90)

    def test_safe_repair_aggregates_consolidated_transactions_without_creating_payment(self):
        debt = models.HutangSupplier(
            nomor_hutang="HT-CONSOLIDATED-REKON",
            supplier_id=self.supplier.id,
            tanggal=date(2026, 11, 10),
            jumlah=Decimal("100"),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal("100"),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(debt)
        self.db.flush()
        transactions = [
            models.TransaksiBelanja(
                nomor_transaksi=f"BLJ-CONSOLIDATED-{index}",
                tanggal_belanja=date(2026, 11, 9),
                supplier_id=self.supplier.id,
                total=Decimal(str(total)),
                status=models.BelanjaStatus.lunas,
                hutang_id=debt.id,
            )
            for index, total in enumerate((60, 40), start=1)
        ]
        self.db.add_all(transactions)
        self.db.commit()

        repairs = find_safe_debt_status_repairs(self.db, month="2026-11")
        updated = apply_safe_debt_status_repairs(
            self.db,
            actor_id=None,
            month="2026-11",
        )
        self.db.commit()

        self.assertEqual(len(repairs), 1)
        self.assertEqual(len(updated), 1)
        self.assertTrue(
            all(item.status == models.BelanjaStatus.draft for item in transactions)
        )
        self.assertEqual(debt.sisa, Decimal("100"))
        self.assertEqual(debt.status, models.HutangStatus.belum_lunas)
        self.assertEqual(self.db.query(models.PembayaranHutang).count(), 0)
        self.assertEqual(
            self.db.query(models.LaporanKeuanganAuditLog).count(),
            1,
        )

    def test_safe_repair_skips_legacy_auto_generated_payment_records(self):
        debt = models.HutangSupplier(
            nomor_hutang="HT-AUTOPAY-REKON",
            supplier_id=self.supplier.id,
            tanggal=date(2026, 11, 10),
            jumlah=Decimal("100"),
            jumlah_terbayar=Decimal("100"),
            sisa=Decimal("0"),
            status=models.HutangStatus.lunas,
        )
        self.db.add(debt)
        self.db.flush()
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-AUTOPAY-REKON",
            tanggal_belanja=date(2026, 11, 9),
            supplier_id=self.supplier.id,
            total=Decimal("100"),
            status=models.BelanjaStatus.lunas,
            hutang_id=debt.id,
        )
        self.db.add(transaction)
        self.db.flush()
        self.db.add(
            models.PembayaranHutang(
                hutang_id=debt.id,
                tanggal_bayar=date(2026, 11, 9),
                jumlah_bayar=Decimal("100"),
                catatan="Pelunasan otomatis (sinkronisasi transaksi belanja #BLJ-AUTOPAY-REKON)",
            )
        )
        self.db.commit()

        repairs = find_safe_debt_status_repairs(self.db, month="2026-11")

        self.assertEqual(repairs, [])

    def test_safe_repair_skips_consolidated_debt_when_principal_does_not_match_bljs(self):
        debt = models.HutangSupplier(
            nomor_hutang="HT-REVIEW-REKON",
            supplier_id=self.supplier.id,
            tanggal=date(2026, 11, 10),
            jumlah=Decimal("125"),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal("125"),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(debt)
        self.db.flush()
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-REVIEW-REKON",
            tanggal_belanja=date(2026, 11, 9),
            supplier_id=self.supplier.id,
            total=Decimal("100"),
            status=models.BelanjaStatus.lunas,
            hutang_id=debt.id,
        )
        self.db.add(transaction)
        self.db.commit()

        repairs = find_safe_debt_status_repairs(self.db, month="2026-11")

        self.assertEqual(repairs, [])
        self.assertEqual(transaction.status, models.BelanjaStatus.lunas)

    def test_pending_transfer_definition_excludes_classified_duplicate_and_actual_link(self):
        po = models.PurchaseOrder(
            nomor_po="PO-PENDING-TRANSFER",
            dapur_id=self.kitchen.id,
            tanggal_po=date(2026, 11, 5),
            status=models.POStatus.approved,
        )
        self.db.add(po)
        self.db.flush()
        actual = models.TransaksiBelanja(
            nomor_transaksi="BLJ-LINKED-ACTUAL",
            tanggal_belanja=date(2026, 11, 12),
            supplier_id=self.supplier.id,
            total=Decimal("100"),
        )
        estimate = models.TransaksiBelanja(
            nomor_transaksi="BLJ-LINKED-ESTIMATE",
            tanggal_belanja=date(2026, 11, 13),
            supplier_id=self.supplier.id,
            total=Decimal("200"),
            auto_po_id=po.id,
        )
        actual_mutation = models.MutasiKas(
            tanggal=date(2026, 11, 12),
            deskripsi="Transfer linked actual",
            jumlah=Decimal("100"),
            fingerprint="pending-linked-actual",
        )
        estimate_mutation = models.MutasiKas(
            tanggal=date(2026, 11, 13),
            deskripsi="Transfer linked estimate",
            jumlah=Decimal("200"),
            fingerprint="pending-linked-estimate",
        )
        pending_mutation = models.MutasiKas(
            tanggal=date(2026, 11, 14),
            deskripsi="Transfer pending note",
            jumlah=Decimal("300"),
            fingerprint="pending-unlinked",
        )
        classified_mutation = models.MutasiKas(
            tanggal=date(2026, 11, 15),
            deskripsi="Transfer classified",
            jumlah=Decimal("400"),
            fingerprint="pending-classified",
            non_pembelian_kategori="operasional",
        )
        outside_month = models.MutasiKas(
            tanggal=date(2026, 12, 1),
            deskripsi="Transfer next month",
            jumlah=Decimal("500"),
            fingerprint="pending-outside-month",
        )
        self.db.add_all([
            actual,
            estimate,
            actual_mutation,
            estimate_mutation,
            pending_mutation,
            classified_mutation,
            outside_month,
        ])
        self.db.flush()
        self.db.add_all([
            models.MutasiKasTransaksi(
                mutasi_kas_id=actual_mutation.id,
                transaksi_belanja_id=actual.id,
                jumlah_dialokasikan=Decimal("100"),
            ),
            models.MutasiKasTransaksi(
                mutasi_kas_id=estimate_mutation.id,
                transaksi_belanja_id=estimate.id,
                jumlah_dialokasikan=Decimal("200"),
            ),
        ])
        duplicate = models.MutasiKas(
            tanggal=date(2026, 11, 16),
            deskripsi="Duplicate",
            jumlah=Decimal("600"),
            fingerprint="pending-duplicate",
            duplicate_of_id=pending_mutation.id,
        )
        self.db.add(duplicate)
        self.db.commit()

        pending = pending_transfers_without_actual_note(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
        )

        self.assertEqual([item.id for item in pending], [estimate_mutation.id, pending_mutation.id])

    def test_period_reported_marker_is_idempotent(self):
        self.assertFalse(is_period_marked_reported(self.db, "2026-11"))
        self.assertTrue(mark_period_reported(self.db, "2026-11", None))
        self.db.commit()

        self.assertTrue(is_period_marked_reported(self.db, "2026-11"))
        self.assertFalse(mark_period_reported(self.db, "2026-11", None))
        self.db.commit()
        self.assertEqual(
            self.db.query(models.LaporanKeuanganAuditLog).filter_by(
                action="period_marked_reported"
            ).count(),
            1,
        )

    def test_all_kitchens_actual_purchase_includes_manual_transaction_total(self):
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MANUAL-AGGREGATE",
            tanggal_belanja=date(2026, 11, 12),
            supplier_id=self.supplier.id,
            total=Decimal("125000"),
        )
        self.db.add(transaction)
        self.db.flush()
        self.db.add(models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Manual Tanpa PO",
            satuan="pcs",
            qty_beli=5,
            harga_satuan=25000,
            subtotal=125000,
        ))
        self.db.commit()

        grouped = calculate_profit_loss_groups(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id],
            group_by="gabungan",
        )

        self.assertEqual(grouped["totals"]["belanja_aktual"], 125000)

    def test_grouped_reports_cover_selected_kitchens_once_and_keep_global_cost_separate(self):
        second_kitchen = models.Dapur(kode="D-REKON-2", nama="Dapur Rekon 2")
        self.db.add(second_kitchen)
        self.db.flush()
        self._invoice(
            "INV-GROUP-ONE",
            models.InvoiceStatus.paid,
            sale=100,
            purchase=60,
        )
        invoice_two = models.Invoice(
            nomor_invoice="INV-GROUP-TWO",
            tanggal_invoice=date(2026, 11, 11),
            total=Decimal("200"),
            status=models.InvoiceStatus.unpaid,
            dapur_id=second_kitchen.id,
        )
        self.db.add(invoice_two)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice_two.id,
            nama_item="Tepung",
            qty=2,
            harga_jual=100,
            harga_beli=70,
            subtotal=200,
        ))
        self.db.add(models.OperasionalCost(
            tanggal=date(2026, 11, 12),
            kategori=models.KategoriOperasional.utilitas,
            deskripsi="Biaya bersama",
            jumlah=Decimal("30"),
            periode_bulan=11,
            periode_tahun=2026,
        ))
        self.db.commit()

        grouped = calculate_profit_loss_groups(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id, second_kitchen.id],
            group_by="dapur",
        )
        combined = calculate_profit_loss_groups(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id, second_kitchen.id],
            group_by="gabungan",
        )
        margin = calculate_margin_groups(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id, second_kitchen.id],
            group_by="dapur",
        )
        dashboard = calculate_dashboard_financials(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id, second_kitchen.id],
        )
        custom = calculate_profit_loss_groups(
            self.db,
            date(2026, 11, 1),
            date(2026, 11, 30),
            dapur_ids=[self.kitchen.id, second_kitchen.id],
            group_by="kustom",
            custom_groups=[
                {"label": "Dapur utama", "dapur_ids": [self.kitchen.id]},
                {"label": "Dapur lain", "dapur_ids": [second_kitchen.id]},
            ],
        )

        self.assertEqual(len(grouped["groups"]), 2)
        self.assertEqual(grouped["totals"]["pendapatan"], 300)
        self.assertEqual(grouped["totals"]["modal"], 200)
        self.assertEqual(combined["totals"]["pendapatan"], grouped["totals"]["pendapatan"])
        self.assertEqual(combined["totals"]["modal"], grouped["totals"]["modal"])
        self.assertEqual(combined["totals"]["laba_bersih"], grouped["totals"]["laba_bersih"])
        self.assertEqual(grouped["unallocated_operational_cost"], 30)
        self.assertEqual(
            grouped["totals"]["pendapatan"],
            sum(group["pendapatan"]["invoice_semua"] for group in grouped["groups"]),
        )
        self.assertEqual(margin["totals"]["total_pendapatan"], 300)
        self.assertEqual(
            margin["totals"]["total_pendapatan"],
            sum(group["total_pendapatan"] for group in margin["groups"]),
        )
        self.assertEqual(margin["per_item"][0]["total_harga_jual"], 200)
        self.assertEqual(dashboard["kpi"]["pendapatan"], grouped["totals"]["pendapatan"])
        self.assertEqual(dashboard["kpi"]["modal"], grouped["totals"]["modal"])
        self.assertIn("laba_bersih", dashboard["kpi"])
        self.assertIn("biaya_operasional", dashboard["kpi"])
        self.assertIn("belanja_aktual", dashboard["kpi"])
        self.assertIn("saldo_invoice_unpaid", dashboard["kpi"])
        self.assertEqual(custom["totals"]["pendapatan"], grouped["totals"]["pendapatan"])
