import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import Base, migrate_po_supplier_debt_dates
from routers.belanja import adjust_po_transaction, create_belanja, list_belanja, update_belanja
from routers.hutang_piutang import bayar_hutang, list_hutang
from routers.invoice import update_invoice_detail
from routers.po import add_po_detail, save_po_supplier_mapping, update_po_detail
from routers.rekonsiliasi_kas import cocokkan_mutasi_po
from services.po_supplier_debt import (
    create_provisional_supplier_purchases,
    get_po_supplier_receipt_status,
    record_po_supplier_receipt,
)


class BelanjaPOAdjustmentTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

        dapur = models.Dapur(kode="D-EDIT", nama="Dapur Edit")
        self.supplier_awal = models.Supplier(kode="SUP-A", nama="Supplier Awal")
        self.supplier_baru = models.Supplier(kode="SUP-B", nama="Supplier Baru")
        self.db.add_all([dapur, self.supplier_awal, self.supplier_baru])
        self.db.flush()
        self.po = models.PurchaseOrder(
            nomor_po="PO-EDIT",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.approved,
        )
        self.db.add(self.po)
        self.db.flush()
        self.po_detail = models.PODetail(
            po_id=self.po.id,
            nama_item_raw="Beras",
            qty=Decimal("2"),
            harga_satuan=Decimal("500"),
            harga_jual=Decimal("650"),
            subtotal=Decimal("1000"),
        )
        self.db.add(self.po_detail)
        self.db.flush()
        self.transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-EDIT",
            tanggal_belanja=date(2026, 12, 1),
            supplier_id=self.supplier_awal.id,
            supplier_nama=self.supplier_awal.nama,
            total=Decimal("1000"),
            status=models.BelanjaStatus.draft,
            auto_po_id=self.po.id,
            receipt_confirmed_at=None,
        )
        self.db.add(self.transaction)
        self.db.flush()
        self.detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            nama_item="Beras",
            satuan="kg",
            qty_beli=Decimal("2"),
            harga_satuan=Decimal("500"),
            subtotal=Decimal("1000"),
        )
        self.db.add(self.detail)
        self.db.flush()
        self.allocation = models.BelanjaPOAlokasi(
            detail_id=self.detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("2"),
            harga_satuan=Decimal("500"),
            subtotal=Decimal("1000"),
        )
        self.db.add(self.allocation)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _adjust(self, price, supplier_id=None, qty=None):
        payload = schemas.BelanjaPOTransactionUpdate(
            supplier_id=supplier_id or self.supplier_baru.id,
            details=[schemas.BelanjaTransactionPriceUpdate(
                detail_id=self.detail.id,
                harga_satuan=Decimal(str(price)),
                qty_beli=Decimal(str(qty)) if qty is not None else None,
            )],
        )
        return adjust_po_transaction(
            self.transaction.id,
            self.po.id,
            payload,
            self.db,
            SimpleNamespace(id=None),
        )

    def test_po_quantity_update_syncs_draft_invoice_quantity_and_total(self):
        self.po_detail.qty = Decimal("0.4")
        self.po_detail.subtotal = Decimal("200")
        self.po.total_nilai = Decimal("200")
        self.transaction.total = Decimal("200")
        self.detail.qty_beli = Decimal("0.4")
        self.detail.subtotal = Decimal("200")
        self.allocation.qty_alokasi = Decimal("0.4")
        self.allocation.subtotal = Decimal("200")
        invoice = models.Invoice(
            nomor_invoice="INV-PO-EDIT",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 1),
            subtotal=Decimal("260"),
            total=Decimal("260"),
            is_draft=True,
        )
        self.db.add(invoice)
        self.db.flush()
        invoice_detail = models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("0.4"),
            qty_po=Decimal("0.4"),
            satuan="kg",
            harga_beli=Decimal("500"),
            harga_jual=Decimal("650"),
            subtotal=Decimal("260"),
        )
        receipt = models.POSupplierReceipt(
            transaksi_id=self.transaction.id,
            po_id=self.po.id,
            supplier_id=self.supplier_awal.id,
            nomor_nota="NOTA-DAUN-SALAM",
            tanggal_nota=date(2026, 12, 1),
            is_final=True,
        )
        self.db.add(receipt)
        self.db.flush()
        receipt_detail = models.POSupplierReceiptDetail(
            receipt_id=receipt.id,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            satuan="kg",
            qty_diterima=Decimal("0.4"),
            harga_satuan=Decimal("500"),
            subtotal=Decimal("200"),
            harga_rencana=Decimal("500"),
            qty_kurang=Decimal("0"),
        )
        self.db.add(invoice_detail)
        self.db.add(receipt_detail)
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            update_po_detail(
                self.po_detail.id,
                schemas.PODetailUpdate(qty=Decimal("0.5")),
                self.db,
                SimpleNamespace(id=1),
            )

        self.transaction.receipt_confirmed_at = datetime(2026, 12, 2)
        self.transaction.receipt_status = "confirmed"
        self.db.commit()
        self._adjust("500", qty="0.5")

        self.assertEqual(self.po_detail.qty, Decimal("0.5"))
        self.assertEqual(self.detail.qty_beli, Decimal("0.500"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("0.500"))
        self.assertEqual(receipt_detail.qty_diterima, Decimal("0.500"))
        self.assertEqual(receipt_detail.subtotal, Decimal("250.00"))
        self.assertEqual(invoice_detail.qty, Decimal("0.5"))
        self.assertEqual(invoice_detail.qty_po, Decimal("0.5"))
        self.assertEqual(invoice_detail.subtotal, Decimal("325.00"))
        self.assertEqual(invoice.total, Decimal("325.00"))

    def test_po_quantity_update_syncs_unpaid_issued_invoice(self):
        invoice = models.Invoice(
            nomor_invoice="INV-PO-ISSUED",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 1),
            subtotal=Decimal("1300"),
            total=Decimal("1300"),
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("2"),
            qty_po=Decimal("2"),
            satuan="kg",
            harga_beli=Decimal("500"),
            harga_jual=Decimal("650"),
            subtotal=Decimal("1300"),
        ))
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            update_po_detail(
                self.po_detail.id,
                schemas.PODetailUpdate(qty=Decimal("2.5")),
                self.db,
                SimpleNamespace(id=1),
            )

        invoice_detail = self.db.query(models.InvoiceDetail).filter_by(
            invoice_id=invoice.id
        ).one()
        self.assertEqual(self.po_detail.qty, Decimal("2.5"))
        self.assertEqual(invoice_detail.qty, Decimal("2.5"))
        self.assertEqual(invoice_detail.qty_po, Decimal("2.5"))
        self.assertEqual(invoice.total, Decimal("1625.0"))
        self.assertEqual(self.po.total_nilai, Decimal("1625.0"))

    def test_unpaid_invoice_detail_edits_sync_back_to_po(self):
        invoice = models.Invoice(
            nomor_invoice="INV-PO-EDIT-BACK",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 1),
            subtotal=Decimal("1300"),
            total=Decimal("1300"),
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        invoice_detail = models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("2"),
            qty_po=Decimal("2"),
            satuan="kg",
            harga_beli=Decimal("500"),
            harga_jual=Decimal("650"),
            subtotal=Decimal("1300"),
        )
        self.db.add(invoice_detail)
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            update_invoice_detail(
                invoice_detail.id,
                schemas.InvoiceDetailUpdate(
                    nama_item="Beras Premium",
                    qty=Decimal("2.5"),
                    satuan="kg",
                    harga_beli=Decimal("550"),
                    harga_jual=Decimal("700"),
                ),
                self.db,
                SimpleNamespace(id=1),
            )

        self.assertEqual(self.po_detail.nama_item_raw, "Beras Premium")
        self.assertEqual(self.po_detail.qty, Decimal("2.5"))
        self.assertEqual(self.po_detail.harga_satuan, Decimal("550"))
        self.assertEqual(self.po_detail.harga_jual, Decimal("700"))
        self.assertEqual(self.po.total_nilai, Decimal("1750.0"))
        self.assertEqual(invoice.total, Decimal("1750.0"))

    def test_price_and_supplier_update_sync_allocation_po_and_debt(self):
        debt = models.HutangSupplier(
            nomor_hutang="HT-EDIT-1",
            supplier_id=self.supplier_awal.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 1),
            jumlah=Decimal("1000"),
            jumlah_terbayar=Decimal("200"),
            sisa=Decimal("800"),
            status=models.HutangStatus.sebagian,
        )
        self.db.add(debt)
        self.db.flush()
        self.transaction.hutang_id = debt.id
        self.db.commit()

        result = self._adjust("600")

        self.assertEqual(result["supplier_id"], self.supplier_baru.id)
        self.assertEqual(self.transaction.total, Decimal("1200.00"))
        self.assertEqual(self.transaction.supplier_nama, self.supplier_baru.nama)
        self.assertEqual(self.transaction.status, models.BelanjaStatus.sebagian)
        self.assertEqual(self.allocation.harga_satuan, Decimal("600"))
        self.assertEqual(self.allocation.subtotal, Decimal("1200.00"))
        self.assertEqual(self.po_detail.harga_satuan, Decimal("600.00"))
        self.assertEqual(self.po_detail.supplier_id, self.supplier_baru.id)
        self.assertEqual(debt.supplier_id, self.supplier_baru.id)
        self.assertEqual(debt.jumlah, Decimal("1200"))
        self.assertEqual(debt.sisa, Decimal("1000"))

    def test_quantity_update_syncs_transaction_and_po_allocation(self):
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 2)
        self.transaction.receipt_status = "confirmed"
        self.db.commit()

        self._adjust("500", qty="1.25")

        self.assertEqual(self.detail.qty_beli, Decimal("1.250"))
        self.assertEqual(self.detail.subtotal, Decimal("625.00"))
        self.assertEqual(self.transaction.total, Decimal("625.00"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("1.250"))
        self.assertEqual(self.allocation.subtotal, Decimal("625.00"))
        self.assertEqual(self.po_detail.qty, Decimal("2"))

    def test_quantity_update_cannot_exceed_remaining_po_quantity(self):
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 2)
        self.transaction.receipt_status = "confirmed"
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            self._adjust("500", qty="2.01")

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIn("melebihi sisa PO", raised.exception.detail)
        self.assertEqual(self.detail.qty_beli, Decimal("2"))
        self.assertEqual(self.transaction.total, Decimal("1000"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("2"))

    def test_zero_quantity_removes_the_transaction_from_po_purchase_quantity(self):
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 2)
        self.transaction.receipt_status = "confirmed"
        self.db.commit()

        self._adjust("500", qty="0")

        self.assertEqual(self.detail.qty_beli, Decimal("0.000"))
        self.assertEqual(self.transaction.total, Decimal("0.00"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("0.000"))

    def test_price_increase_after_paid_transaction_creates_adjustment_debt(self):
        self.transaction.status = models.BelanjaStatus.lunas
        self.db.commit()

        self._adjust("600")

        debt = self.db.query(models.HutangSupplier).filter_by(
            supplier_id=self.supplier_baru.id
        ).one()
        self.assertEqual(debt.jumlah, Decimal("200.00"))
        self.assertEqual(debt.sisa, Decimal("200.00"))
        self.assertEqual(self.transaction.status, models.BelanjaStatus.sebagian)

    def test_price_below_paid_amount_is_rejected_without_changes(self):
        self.transaction.status = models.BelanjaStatus.lunas
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            self._adjust("400")

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.transaction.total, Decimal("1000"))
        self.assertEqual(self.detail.harga_satuan, Decimal("500"))
        self.assertEqual(self.allocation.subtotal, Decimal("1000"))

    def test_deleting_item_from_confirmed_po_belanja_reopens_item_for_other_supplier(self):
        curry_item = models.MasterItem(
            kode_item="ITEM-CURRY",
            nama_item="Golden Curry",
            satuan="pcs",
        )
        self.db.add(curry_item)
        self.db.flush()
        curry_detail = models.PODetail(
            po_id=self.po.id,
            item_id=curry_item.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Golden Curry",
            qty=Decimal("10"),
            satuan="pcs",
            harga_satuan=Decimal("30000"),
            harga_jual=Decimal("34500"),
            subtotal=Decimal("300000"),
        )
        self.po_detail.supplier_id = self.supplier_awal.id
        self.db.add(curry_detail)
        self.db.flush()

        # Simulate confirmed receipt on both items under supplier_awal
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 6, 10, 0, 0)
        self.transaction.receipt_finalized_at = datetime(2026, 12, 6, 10, 0, 0)
        self.transaction.receipt_status = "confirmed"
        self.transaction.total = Decimal("301000")
        curry_tx_detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            item_id=curry_item.id,
            nama_item="Golden Curry",
            satuan="pcs",
            qty_beli=Decimal("10"),
            harga_satuan=Decimal("30000"),
            subtotal=Decimal("300000"),
        )
        self.db.add(curry_tx_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=curry_tx_detail.id,
            po_id=self.po.id,
            po_detail_id=curry_detail.id,
            qty_alokasi=Decimal("10"),
            harga_satuan=Decimal("30000"),
            subtotal=Decimal("300000"),
        ))
        receipt = models.POSupplierReceipt(
            transaksi_id=self.transaction.id,
            po_id=self.po.id,
            supplier_id=self.supplier_awal.id,
            nomor_nota="NOTA-YOGYA-1",
            tanggal_nota=date(2026, 12, 6),
            is_final=True,
        )
        self.db.add(receipt)
        self.db.flush()
        self.db.add_all([
            models.POSupplierReceiptDetail(
                receipt_id=receipt.id,
                po_detail_id=self.po_detail.id,
                nama_item="Beras",
                satuan="kg",
                qty_diterima=Decimal("2"),
                harga_satuan=Decimal("500"),
                subtotal=Decimal("1000"),
            ),
            models.POSupplierReceiptDetail(
                receipt_id=receipt.id,
                po_detail_id=curry_detail.id,
                item_id=curry_item.id,
                nama_item="Golden Curry",
                satuan="pcs",
                qty_diterima=Decimal("10"),
                harga_satuan=Decimal("30000"),
                subtotal=Decimal("300000"),
            ),
        ])
        self.db.commit()

        # User edits transaction and removes Golden Curry (keeps only Beras)
        update_belanja(
            self.transaction.id,
            {
                "tanggal_belanja": "2026-12-06",
                "supplier_id": self.supplier_awal.id,
                "is_lunas": False,
                "details": [{
                    "item_id": None,
                    "nama_item": "Beras",
                    "satuan": "kg",
                    "qty_beli": 2,
                    "harga_satuan": 500,
                    "alokasi": [{
                        "po_id": self.po.id,
                        "po_detail_id": self.po_detail.id,
                        "qty_alokasi": 2,
                    }],
                }],
            },
            db=self.db,
            current_user=SimpleNamespace(id=1, role=models.UserRole.admin),
        )

        self.db.refresh(self.transaction)
        self.assertEqual(self.transaction.receipt_status, "partial")
        self.assertIsNone(self.transaction.receipt_finalized_at)
        remaining_curry_receipt = self.db.query(models.POSupplierReceiptDetail).filter_by(
            po_detail_id=curry_detail.id
        ).all()
        self.assertEqual(remaining_curry_receipt, [])

        # Now user maps Golden Curry to supplier_baru and records its nota there
        mapped = save_po_supplier_mapping(
            self.po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=curry_detail.id,
                supplier_id=self.supplier_baru.id,
            ),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )
        new_supplier_row = next(
            row for row in mapped["suppliers"]
            if row["supplier_id"] == self.supplier_baru.id
        )
        self.assertTrue(new_supplier_row["has_remaining_qty"])
        self.assertEqual(new_supplier_row["details"][0]["po_detail_id"], curry_detail.id)

        recorded = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier_baru.id,
                tanggal_nota=date(2026, 12, 6),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=curry_detail.id,
                    qty_diterima=Decimal("10"),
                    harga_satuan=Decimal("28000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.assertEqual(recorded.receipt_status, "confirmed")

    def test_orphaned_receipt_detail_does_not_block_supplier_reassignment_when_received_qty_zero(self):
        curry_item = models.MasterItem(
            kode_item="ITEM-CURRY-STALE",
            nama_item="Golden Curry",
            satuan="pcs",
        )
        self.db.add(curry_item)
        self.db.flush()
        curry_detail = models.PODetail(
            po_id=self.po.id,
            item_id=curry_item.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Golden Curry",
            qty=Decimal("10"),
            satuan="pcs",
            harga_satuan=Decimal("37850"),
            harga_jual=Decimal("43500"),
            subtotal=Decimal("378500"),
        )
        self.db.add(curry_detail)
        self.db.flush()

        # Simulate stale receipt detail left behind on an earlier confirmed purchase
        # (matching its active details total = 1000) while Golden Curry has qty_received=0.
        confirmed_tx = models.TransaksiBelanja(
            nomor_transaksi="BLJ-YOGYA-CONFIRMED",
            tanggal_belanja=date(2026, 12, 6),
            supplier_id=self.supplier_awal.id,
            supplier_nama=self.supplier_awal.nama,
            total=Decimal("1000"),
            status=models.BelanjaStatus.draft,
            auto_po_id=None,
            receipt_confirmed_at=datetime(2026, 12, 6, 10, 0, 0),
            receipt_status="confirmed",
        )
        self.db.add(confirmed_tx)
        self.db.flush()
        self.db.add(models.TransaksiBelanjDetail(
            transaksi_id=confirmed_tx.id,
            nama_item="Susu UHT",
            satuan="pcs",
            qty_beli=Decimal("10"),
            harga_satuan=Decimal("100"),
            subtotal=Decimal("1000"),
        ))
        receipt = models.POSupplierReceipt(
            transaksi_id=confirmed_tx.id,
            po_id=self.po.id,
            supplier_id=self.supplier_awal.id,
            nomor_nota="NOTA-STALE",
            tanggal_nota=date(2026, 12, 6),
            is_final=True,
        )
        self.db.add(receipt)
        self.db.flush()
        self.db.add(models.POSupplierReceiptDetail(
            receipt_id=receipt.id,
            po_detail_id=curry_detail.id,
            item_id=curry_item.id,
            nama_item="Golden Curry",
            satuan="pcs",
            qty_diterima=Decimal("10"),
            harga_satuan=Decimal("37850"),
            subtotal=Decimal("378500"),
        ))
        self.db.commit()

        mapped = save_po_supplier_mapping(
            self.po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=curry_detail.id,
                supplier_id=self.supplier_baru.id,
            ),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )
        asia_row = next(
            row for row in mapped["suppliers"]
            if row["supplier_id"] == self.supplier_baru.id
        )
        self.assertTrue(asia_row["has_remaining_qty"])
        self.assertEqual(
            self.db.query(models.POSupplierReceiptDetail).filter_by(
                po_detail_id=curry_detail.id
            ).count(),
            0,
        )

    def test_reduce_po_detail_qty_with_adjust_received_qty_updates_belanja_and_debt(self):
        self.po_detail.qty = Decimal("7")
        self.po_detail.harga_satuan = Decimal("70000")
        self.po_detail.harga_jual = Decimal("70000")
        self.po_detail.subtotal = Decimal("490000")
        self.detail.qty_beli = Decimal("7")
        self.detail.harga_satuan = Decimal("70000")
        self.detail.subtotal = Decimal("490000")
        self.allocation.qty_alokasi = Decimal("7")
        self.allocation.harga_satuan = Decimal("70000")
        self.allocation.subtotal = Decimal("490000")
        self.transaction.total = Decimal("490000")
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 10, 10, 0, 0)
        self.transaction.receipt_finalized_at = datetime(2026, 12, 10, 10, 0, 0)
        self.transaction.receipt_status = "confirmed"

        debt = models.HutangSupplier(
            nomor_hutang="HTG-GLOVES",
            supplier_id=self.supplier_awal.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 10),
            jatuh_tempo=date(2026, 12, 13),
            jumlah=Decimal("490000"),
            jumlah_terbayar=Decimal(0),
            sisa=Decimal("490000"),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(debt)
        self.db.flush()
        self.transaction.hutang_id = debt.id

        receipt = models.POSupplierReceipt(
            transaksi_id=self.transaction.id,
            po_id=self.po.id,
            supplier_id=self.supplier_awal.id,
            nomor_nota="NOTA-GLOVES",
            tanggal_nota=date(2026, 12, 10),
            is_final=True,
        )
        self.db.add(receipt)
        self.db.flush()
        receipt_detail = models.POSupplierReceiptDetail(
            receipt_id=receipt.id,
            po_detail_id=self.po_detail.id,
            nama_item="Sarung Tangan",
            satuan="dus",
            qty_diterima=Decimal("7"),
            harga_satuan=Decimal("70000"),
            subtotal=Decimal("490000"),
        )
        self.db.add(receipt_detail)
        self.db.commit()

        update_po_detail(
            self.po_detail.id,
            schemas.PODetailUpdate(qty=Decimal("5"), adjust_received_qty=True),
            self.db,
            SimpleNamespace(id=1),
        )

        self.db.refresh(self.po_detail)
        self.db.refresh(self.allocation)
        self.db.refresh(self.detail)
        self.db.refresh(self.transaction)
        self.db.refresh(debt)
        self.db.refresh(receipt_detail)
        self.assertEqual(self.po_detail.qty, Decimal("5"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("5.000"))
        self.assertEqual(self.detail.qty_beli, Decimal("5.000"))
        self.assertEqual(self.transaction.total, Decimal("350000.00"))
        self.assertEqual(debt.jumlah, Decimal("350000.00"))
        self.assertEqual(debt.sisa, Decimal("350000.00"))
        self.assertEqual(receipt_detail.qty_diterima, Decimal("5.000"))
        self.assertEqual(self.transaction.receipt_status, "confirmed")

    def test_adjust_po_transaction_with_sync_po_qty_updates_po_detail_and_status(self):
        self.po_detail.qty = Decimal("7")
        self.po_detail.harga_satuan = Decimal("70000")
        self.po_detail.harga_jual = Decimal("70000")
        self.po_detail.subtotal = Decimal("490000")
        self.detail.qty_beli = Decimal("7")
        self.detail.harga_satuan = Decimal("70000")
        self.detail.subtotal = Decimal("490000")
        self.allocation.qty_alokasi = Decimal("7")
        self.allocation.harga_satuan = Decimal("70000")
        self.allocation.subtotal = Decimal("490000")
        self.transaction.total = Decimal("490000")
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 10, 10, 0, 0)
        self.transaction.receipt_status = "confirmed"
        self.db.commit()

        adjust_po_transaction(
            self.transaction.id,
            self.po.id,
            schemas.BelanjaPOTransactionUpdate(
                supplier_id=self.supplier_awal.id,
                sync_po_qty=True,
                details=[
                    schemas.BelanjaTransactionPriceUpdate(
                        detail_id=self.detail.id,
                        qty_beli=Decimal("5"),
                        harga_satuan=Decimal("70000"),
                    ),
                ],
            ),
            self.db,
            SimpleNamespace(id=1),
        )

        self.db.refresh(self.po_detail)
        self.db.refresh(self.transaction)
        self.assertEqual(self.po_detail.qty, Decimal("5.000"))
        self.assertEqual(self.transaction.total, Decimal("350000.00"))
        self.assertEqual(self.transaction.receipt_status, "confirmed")

    def test_receipt_status_surfaces_unresolved_estimate_and_uncreated_resolved_supplier(self):
        unmapped_item = models.MasterItem(
            kode_item="ITEM-KALDU",
            nama_item="Kaldu Jamur",
            satuan="pcs",
        )
        mapped_item = models.MasterItem(
            kode_item="ITEM-CURRY-2",
            nama_item="Curry Lain",
            satuan="pcs",
        )
        self.db.add_all([unmapped_item, mapped_item])
        self.db.flush()

        # Kaldu Jamur has an unconfirmed estimate allocation in self.transaction, but no resolved supplier
        kaldu_detail = models.PODetail(
            po_id=self.po.id,
            item_id=unmapped_item.id,
            supplier_id=None,
            nama_item_raw="Kaldu Jamur",
            qty=Decimal("2"),
            satuan="pcs",
            harga_satuan=Decimal("50000"),
            harga_jual=Decimal("60000"),
            subtotal=Decimal("100000"),
        )
        # Curry Lain resolves to supplier_baru, but supplier_baru has no auto_po_id transaction yet
        curry_detail = models.PODetail(
            po_id=self.po.id,
            item_id=mapped_item.id,
            supplier_id=self.supplier_baru.id,
            nama_item_raw="Curry Lain",
            qty=Decimal("5"),
            satuan="pcs",
            harga_satuan=Decimal("20000"),
            harga_jual=Decimal("23000"),
            subtotal=Decimal("100000"),
        )
        self.db.add_all([kaldu_detail, curry_detail])
        self.db.flush()
        kaldu_tx_detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            item_id=unmapped_item.id,
            nama_item="Kaldu Jamur",
            satuan="pcs",
            qty_beli=Decimal("2"),
            harga_satuan=Decimal("50000"),
            subtotal=Decimal("100000"),
        )
        self.db.add(kaldu_tx_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=kaldu_tx_detail.id,
            po_id=self.po.id,
            po_detail_id=kaldu_detail.id,
            qty_alokasi=Decimal("2"),
            harga_satuan=Decimal("50000"),
            subtotal=Decimal("100000"),
        ))
        self.db.commit()

        status = get_po_supplier_receipt_status(self.db, self.po)
        unresolved_ids = {item["po_detail_id"] for item in status["unresolved"]}
        self.assertIn(kaldu_detail.id, unresolved_ids)
        supplier_baru_entry = next(
            (row for row in status["suppliers"] if row["supplier_id"] == self.supplier_baru.id),
            None,
        )
        self.assertIsNotNone(supplier_baru_entry)
        self.assertTrue(supplier_baru_entry["has_remaining_qty"])
        self.assertEqual(supplier_baru_entry["details"][0]["po_detail_id"], curry_detail.id)

        # Recording receipt directly on supplier_baru auto-creates its provisional transaction and succeeds
        recorded = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier_baru.id,
                tanggal_nota=date(2026, 12, 6),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=curry_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("20000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.assertEqual(recorded.receipt_status, "confirmed")

    def test_add_and_update_po_detail_allowed_on_invoiced_po_without_altering_paid_invoice(self):
        invoiced_po = models.PurchaseOrder(
            nomor_po="PO-INVOICED-EDIT",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 6),
            status=models.POStatus.invoiced,
            total_nilai=Decimal("400000"),
        )
        self.db.add(invoiced_po)
        self.db.flush()
        curry_item = models.MasterItem(
            kode_item="ITEM-CURRY-INV",
            nama_item="Golden Curry",
            satuan="pcs",
        )
        telur_item = models.MasterItem(
            kode_item="ITEM-TELUR-INV",
            nama_item="Telur Ayam",
            satuan="kg",
        )
        self.db.add_all([curry_item, telur_item])
        self.db.flush()
        curry_detail = models.PODetail(
            po_id=invoiced_po.id,
            item_id=curry_item.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Golden Curry",
            qty=Decimal("10"),
            satuan="pcs",
            harga_satuan=Decimal("37850"),
            harga_jual=Decimal("40000"),
            subtotal=Decimal("378500"),
        )
        self.db.add(curry_detail)
        self.db.flush()
        paid_invoice = models.Invoice(
            nomor_invoice="INV-PAID-IMMUTABLE",
            po_id=invoiced_po.id,
            dapur_id=invoiced_po.dapur_id,
            tanggal_invoice=date(2026, 12, 6),
            subtotal=Decimal("400000"),
            total=Decimal("400000"),
            status=models.InvoiceStatus.paid,
            is_draft=False,
        )
        self.db.add(paid_invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=paid_invoice.id,
            urutan=0,
            po_detail_id=curry_detail.id,
            supplier_id=self.supplier_awal.id,
            nama_item="Golden Curry",
            qty=Decimal("10"),
            qty_po=Decimal("10"),
            satuan="pcs",
            harga_beli=Decimal("37850"),
            harga_jual=Decimal("40000"),
            subtotal=Decimal("400000"),
        ))
        self.db.commit()

        update_po_detail(
            curry_detail.id,
            schemas.PODetailUpdate(qty=Decimal("20")),
            self.db,
            SimpleNamespace(id=1),
        )
        added = add_po_detail(
            invoiced_po.id,
            schemas.PODetailCreate(
                item_id=telur_item.id,
                supplier_id=self.supplier_baru.id,
                nama_item_raw="Telur Ayam",
                qty=Decimal("15"),
                satuan="kg",
                harga_satuan=Decimal("27500"),
                harga_jual=Decimal("28500"),
            ),
            self.db,
            SimpleNamespace(id=1),
        )

        self.db.refresh(curry_detail)
        self.db.refresh(paid_invoice)
        self.db.refresh(invoiced_po)
        self.assertEqual(curry_detail.qty, Decimal("20"))
        self.assertEqual(added.qty, Decimal("15"))
        self.assertEqual(paid_invoice.total, Decimal("400000"))
        self.assertEqual(len(paid_invoice.details), 1)
        self.assertEqual(invoiced_po.total_nilai, Decimal("1227500.00"))

    def test_split_remaining_po_detail_qty_across_two_suppliers_and_record_both_receipts(self):
        split_po = models.PurchaseOrder(
            nomor_po="PO-SPLIT-SUPPLIER",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 6),
            status=models.POStatus.invoiced,
            total_nilai=Decimal("400000"),
        )
        self.db.add(split_po)
        self.db.flush()
        curry_item = models.MasterItem(
            kode_item="ITEM-CURRY-SPLIT",
            nama_item="Golden Curry",
            satuan="pcs",
        )
        self.db.add(curry_item)
        self.db.flush()
        curry_detail = models.PODetail(
            po_id=split_po.id,
            item_id=curry_item.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Golden Curry",
            qty=Decimal("10"),
            satuan="pcs",
            harga_satuan=Decimal("15600"),
            harga_jual=Decimal("20000"),
            subtotal=Decimal("156000"),
        )
        self.db.add(curry_detail)
        self.db.commit()

        # 1. Supplier awal (Asia Toserba) buys first 10 pcs and confirms final
        create_provisional_supplier_purchases(self.db, split_po, user_id=1)
        tx_first = record_po_supplier_receipt(
            self.db,
            split_po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier_awal.id,
                tanggal_nota=date(2026, 12, 6),
                nomor_nota="NOTA-ASIA",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=curry_detail.id,
                    qty_diterima=Decimal("10"),
                    harga_satuan=Decimal("15600"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()
        self.assertEqual(tx_first.receipt_status, "confirmed")

        # 2. User corrects PO qty from 10 -> 20 pcs
        update_po_detail(
            curry_detail.id,
            schemas.PODetailUpdate(qty=Decimal("20")),
            self.db,
            SimpleNamespace(id=1),
        )

        # 3. Assign remaining 10 pcs to supplier_baru (Yogya Cherbon Junction) without moving Asia Toserba's note
        mapped_status = save_po_supplier_mapping(
            split_po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=curry_detail.id,
                supplier_id=self.supplier_baru.id,
                remaining_only=True,
            ),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )
        first_row = next(r for r in mapped_status["suppliers"] if r["supplier_id"] == self.supplier_awal.id)
        second_row = next(r for r in mapped_status["suppliers"] if r["supplier_id"] == self.supplier_baru.id)
        self.assertEqual(first_row["receipt_status"], "confirmed")
        self.assertFalse(first_row["has_remaining_qty"])
        self.assertEqual(first_row["details"][0]["qty_diterima"], 10)
        self.assertEqual(first_row["details"][0]["qty_sisa_nota"], 0)
        self.assertTrue(second_row["has_remaining_qty"])
        self.assertEqual(second_row["details"][0]["qty_rencana"], 20)
        self.assertEqual(second_row["details"][0]["qty_diterima"], 10)
        self.assertEqual(second_row["details"][0]["qty_sisa_nota"], 10)

        # 4. Supplier baru records remaining 10 pcs at 37850
        tx_second = record_po_supplier_receipt(
            self.db,
            split_po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier_baru.id,
                tanggal_nota=date(2026, 12, 6),
                nomor_nota="NOTA-YOGYA",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=curry_detail.id,
                    qty_diterima=Decimal("10"),
                    harga_satuan=Decimal("37850"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        self.db.refresh(tx_first)
        self.db.refresh(tx_second)
        final_status = get_po_supplier_receipt_status(self.db, split_po)
        self.assertEqual(tx_first.receipt_status, "confirmed")
        self.assertEqual(tx_first.total, Decimal("156000.00"))
        self.assertEqual(tx_second.receipt_status, "confirmed")
        self.assertEqual(tx_second.total, Decimal("378500.00"))
        self.assertTrue(all(not s["has_remaining_qty"] for s in final_status["suppliers"]))

    def test_rekon_mutasi_receipt_keeps_po_date_and_migration_fixes_shifted_rekon_dates(self):
        nov_po = models.PurchaseOrder(
            nomor_po="PO-NOV-30",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 11, 30),
            status=models.POStatus.approved,
            total_nilai=Decimal("6375000"),
        )
        self.db.add(nov_po)
        self.db.flush()
        jeruk = models.MasterItem(
            kode_item="ITEM-JERUK-REKON",
            nama_item="Jeruk",
            satuan="kg",
        )
        self.db.add(jeruk)
        self.db.flush()
        self.db.add(models.PODetail(
            po_id=nov_po.id,
            item_id=jeruk.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Jeruk",
            qty=Decimal("250"),
            satuan="kg",
            harga_satuan=Decimal("25500"),
            harga_jual=Decimal("28000"),
            subtotal=Decimal("6375000"),
        ))
        self.db.flush()
        create_provisional_supplier_purchases(self.db, nov_po, user_id=1)
        mutasi = models.MutasiKas(
            tanggal=date(2026, 12, 4),
            deskripsi="TRF WIDIA JERUK",
            jumlah=Decimal("6375000"),
            fingerprint="fp-rekon-nov-30",
        )
        self.db.add(mutasi)
        self.db.commit()

        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": nov_po.id, "supplier_id": self.supplier_awal.id}]},
            self.db,
            SimpleNamespace(id=1),
        )
        confirmed_tx = self.db.get(models.TransaksiBelanja, result["transaksi_dikonfirmasi"][0]["id"])
        receipt = self.db.query(models.POSupplierReceipt).filter_by(transaksi_id=confirmed_tx.id).one()
        debt = self.db.get(models.HutangSupplier, confirmed_tx.hutang_id)
        payment = self.db.query(models.PembayaranHutang).filter_by(hutang_id=debt.id).one()

        self.assertEqual(confirmed_tx.tanggal_belanja, date(2026, 11, 30))
        self.assertEqual(receipt.tanggal_nota, date(2026, 11, 30))
        self.assertEqual(debt.tanggal, date(2026, 11, 30))
        self.assertEqual(payment.tanggal_bayar, date(2026, 12, 4))

        # Verify startup migration fixes legacy REKON-MUTASI-% records whose dates drifted
        confirmed_tx.tanggal_belanja = date(2026, 12, 4)
        receipt.tanggal_nota = date(2026, 12, 4)
        debt.tanggal = date(2026, 12, 4)
        self.db.commit()
        with self.engine.begin() as connection:
            migrate_po_supplier_debt_dates(connection)
        self.db.expire_all()
        self.assertEqual(confirmed_tx.tanggal_belanja, date(2026, 11, 30))
        self.assertEqual(receipt.tanggal_nota, date(2026, 11, 30))
        self.assertEqual(debt.tanggal, date(2026, 11, 30))

    def test_manual_belanja_and_partial_hutang_payment_stay_synced_across_po_belanja_and_hutang(self):
        sync_po = models.PurchaseOrder(
            nomor_po="PO-SYNC-06",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 6),
            status=models.POStatus.approved,
            total_nilai=Decimal("50000"),
        )
        self.db.add(sync_po)
        self.db.flush()
        buah = models.MasterItem(
            kode_item="ITEM-BUAH-SYNC",
            nama_item="Buah Naga",
            satuan="kg",
        )
        self.db.add(buah)
        self.db.flush()
        buah_detail = models.PODetail(
            po_id=sync_po.id,
            item_id=buah.id,
            supplier_id=self.supplier_awal.id,
            nama_item_raw="Buah Naga",
            qty=Decimal("10"),
            satuan="kg",
            harga_satuan=Decimal("5000"),
            harga_jual=Decimal("6000"),
            subtotal=Decimal("50000"),
        )
        self.db.add(buah_detail)
        self.db.commit()

        create_provisional_supplier_purchases(self.db, sync_po, user_id=1)
        est_tx = self.db.query(models.TransaksiBelanja).filter_by(auto_po_id=sync_po.id).one()
        est_debt = self.db.get(models.HutangSupplier, est_tx.hutang_id)
        self.assertEqual(est_tx.total, Decimal("50000"))

        created = create_belanja(
            {
                "tanggal_belanja": "2026-12-06",
                "supplier_id": self.supplier_awal.id,
                "is_lunas": False,
                "details": [{
                    "item_id": buah.id,
                    "nama_item": "Buah Naga",
                    "satuan": "kg",
                    "qty_beli": 10,
                    "harga_satuan": 5000,
                    "alokasi": [{
                        "po_id": sync_po.id,
                        "po_detail_id": buah_detail.id,
                        "qty_alokasi": 10,
                    }],
                }],
            },
            self.db,
            SimpleNamespace(id=1),
        )
        self.db.refresh(est_tx)
        self.db.refresh(est_debt)
        self.assertEqual(est_tx.total, Decimal(0))
        self.assertEqual(est_debt.jumlah, Decimal(0))

        actual_tx = self.db.get(models.TransaksiBelanja, created["id"])
        actual_debt = self.db.get(models.HutangSupplier, actual_tx.hutang_id)
        self.assertEqual(actual_debt.po_id, sync_po.id)

        bayar_hutang(
            actual_debt.id,
            schemas.PembayaranHutangCreate(
                tanggal_bayar=date(2026, 12, 7),
                jumlah_bayar=Decimal("20000"),
                metode="transfer",
            ),
            self.db,
            SimpleNamespace(id=1),
        )
        self.db.refresh(actual_tx)
        self.db.refresh(actual_debt)
        self.assertEqual(actual_debt.status, models.HutangStatus.sebagian)
        self.assertEqual(actual_tx.status, models.BelanjaStatus.sebagian)

        listed_hutang = list_hutang(db=self.db, _=None)
        matched_hutang = next(row for row in listed_hutang if row.id == actual_debt.id)
        self.assertEqual(matched_hutang.po_nomor, "PO-SYNC-06")
        self.assertEqual(matched_hutang.dapur_nama, "Dapur Edit")
        self.assertEqual(matched_hutang.transaksi_nomor, actual_tx.nomor_transaksi)

        listed_belanja = list_belanja(
            tanggal_mulai=date(2026, 12, 1),
            tanggal_selesai=date(2026, 12, 31),
            db=self.db,
            _=None,
        )
        matched_tx = next(
            row for row in listed_belanja["items"] if row["id"] == actual_tx.id
        )
        self.assertEqual(matched_tx["hutang_nomor"], actual_debt.nomor_hutang)
        self.assertEqual(matched_tx["hutang_sisa"], 30000.0)


if __name__ == "__main__":
    unittest.main()
