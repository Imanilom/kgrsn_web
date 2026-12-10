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
from database import Base
from routers.belanja import adjust_po_transaction
from routers.invoice import update_invoice_detail
from routers.po import update_po_detail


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


if __name__ == "__main__":
    unittest.main()
