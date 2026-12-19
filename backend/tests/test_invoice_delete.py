import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.invoice import delete_invoice, list_invoice


class InvoiceDeleteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.dapur = models.Dapur(kode="D-INV", nama="Dapur Invoice")
        self.db.add(self.dapur)
        self.db.flush()
        self.po = models.PurchaseOrder(
            nomor_po="PO-INV-1",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.approved,
        )
        self.db.add(self.po)
        self.db.flush()
        self.user = SimpleNamespace(role=models.UserRole.admin_koperasi)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create_invoice(self, status, paid_at=None):
        invoice = models.Invoice(
            nomor_invoice=f"INV-{status.value}",
            po_id=self.po.id,
            dapur_id=self.dapur.id,
            tanggal_invoice=date(2026, 12, 1),
            status=status,
            paid_at=paid_at,
        )
        self.db.add(invoice)
        self.db.commit()
        return invoice

    def test_deleting_unpaid_invoice_keeps_source_po(self):
        invoice = self._create_invoice(models.InvoiceStatus.unpaid)

        result = delete_invoice(invoice.id, self.db, self.user)

        self.assertEqual(result["message"], "Invoice berhasil dihapus")
        self.assertIsNone(self.db.query(models.Invoice).filter_by(id=invoice.id).first())
        self.assertIsNotNone(self.db.query(models.PurchaseOrder).filter_by(id=self.po.id).first())

    def test_paid_invoice_cannot_be_deleted(self):
        invoice = self._create_invoice(models.InvoiceStatus.paid, datetime(2026, 12, 1))

        with self.assertRaises(HTTPException) as raised:
            delete_invoice(invoice.id, self.db, self.user)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIsNotNone(self.db.query(models.Invoice).filter_by(id=invoice.id).first())

    def test_invoice_list_filters_one_or_multiple_kitchens(self):
        first = self._create_invoice(models.InvoiceStatus.unpaid)
        second_dapur = models.Dapur(kode="D-INV-2", nama="Dapur Invoice 2")
        self.db.add(second_dapur)
        self.db.flush()
        second_po = models.PurchaseOrder(
            nomor_po="PO-INV-2",
            dapur_id=second_dapur.id,
            tanggal_po=date(2026, 12, 2),
            status=models.POStatus.approved,
        )
        self.db.add(second_po)
        self.db.flush()
        second = models.Invoice(
            nomor_invoice="INV-MULTI-2",
            po_id=second_po.id,
            dapur_id=second_dapur.id,
            tanggal_invoice=date(2026, 12, 2),
            status=models.InvoiceStatus.paid,
        )
        third_dapur = models.Dapur(kode="D-INV-3", nama="Dapur Invoice 3")
        self.db.add(third_dapur)
        self.db.flush()
        third_po = models.PurchaseOrder(
            nomor_po="PO-INV-3",
            dapur_id=third_dapur.id,
            tanggal_po=date(2026, 12, 3),
            status=models.POStatus.approved,
        )
        self.db.add(third_po)
        self.db.flush()
        third = models.Invoice(
            nomor_invoice="INV-MULTI-3",
            po_id=third_po.id,
            dapur_id=third_dapur.id,
            tanggal_invoice=date(2026, 12, 3),
            status=models.InvoiceStatus.paid,
        )
        self.db.add_all([second, third])
        self.db.commit()

        one = list_invoice(
            dapur_ids=str(self.dapur.id),
            page=1,
            limit=50,
            db=self.db,
            current_user=self.user,
        )
        several = list_invoice(
            dapur_ids=f"{self.dapur.id},{second_dapur.id}",
            page=1,
            limit=50,
            db=self.db,
            current_user=self.user,
        )

        self.assertEqual(one["total"], 1)
        self.assertEqual({item["nomor_invoice"] for item in one["data"]}, {first.nomor_invoice})
        self.assertEqual(several["total"], 2)
        self.assertEqual(
            {item["nomor_invoice"] for item in several["data"]},
            {first.nomor_invoice, second.nomor_invoice},
        )

    def test_invoice_modal_excludes_operational_po_but_revenue_includes_it(self):
        bahan_po = models.PurchaseOrder(
            nomor_po="PO-BAHAN-CONSISTENCY",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.approved,
            jenis_po=models.JenisPO.bahan_baku,
        )
        ops_po = models.PurchaseOrder(
            nomor_po="PO-OPS-CONSISTENCY",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.approved,
            jenis_po=models.JenisPO.ops,
        )
        self.db.add_all([bahan_po, ops_po])
        self.db.flush()
        bahan = models.Invoice(
            nomor_invoice="INV-BAHAN-CONSISTENCY",
            po_id=bahan_po.id,
            dapur_id=self.dapur.id,
            tanggal_invoice=date(2026, 12, 1),
            status=models.InvoiceStatus.paid,
            total=Decimal("1150"),
        )
        ops = models.Invoice(
            nomor_invoice="INV-OPS-CONSISTENCY",
            po_id=ops_po.id,
            dapur_id=self.dapur.id,
            tanggal_invoice=date(2026, 12, 1),
            status=models.InvoiceStatus.paid,
            total=Decimal("1150"),
        )
        self.db.add_all([bahan, ops])
        self.db.flush()
        self.db.add_all([
            models.InvoiceDetail(
                invoice_id=bahan.id,
                nama_item="Beras",
                qty=Decimal("1"),
                harga_jual=Decimal("1150"),
                harga_beli=Decimal("1000"),
            ),
            models.InvoiceDetail(
                invoice_id=ops.id,
                nama_item="Sewa Alat",
                qty=Decimal("1"),
                harga_jual=Decimal("1150"),
                harga_beli=Decimal("1000"),
            ),
        ])
        self.db.commit()

        result = list_invoice(
            dapur_ids=str(self.dapur.id),
            tanggal_dari=date(2026, 12, 1),
            tanggal_sampai=date(2026, 12, 1),
            page=1,
            limit=50,
            db=self.db,
            current_user=self.user,
        )

        self.assertEqual(result["total_value"], Decimal("2300"))
        self.assertEqual(result["total_harga_beli"], Decimal("1000"))

    def test_paid_invoice_filter_excludes_draft(self):
        paid = models.Invoice(
            nomor_invoice="INV-PAID-OFFICIAL",
            po_id=self.po.id,
            dapur_id=self.dapur.id,
            tanggal_invoice=date(2026, 12, 1),
            status=models.InvoiceStatus.paid,
            is_draft=False,
            total=Decimal("1000"),
        )
        draft = models.Invoice(
            nomor_invoice="INV-PAID-DRAFT",
            po_id=self.po.id,
            dapur_id=self.dapur.id,
            tanggal_invoice=date(2026, 12, 1),
            status=models.InvoiceStatus.paid,
            is_draft=True,
            total=Decimal("900"),
        )
        self.db.add_all([paid, draft])
        self.db.flush()
        self.db.add_all([
            models.InvoiceDetail(
                invoice_id=paid.id,
                nama_item="Official",
                qty=Decimal("1"),
                harga_jual=Decimal("1000"),
                harga_beli=Decimal("800"),
            ),
            models.InvoiceDetail(
                invoice_id=draft.id,
                nama_item="Draft",
                qty=Decimal("1"),
                harga_jual=Decimal("900"),
                harga_beli=Decimal("700"),
            ),
        ])
        self.db.commit()

        result = list_invoice(
            status=models.InvoiceStatus.paid,
            page=1,
            limit=50,
            db=self.db,
            current_user=self.user,
        )

        self.assertEqual(result["total"], 1)
        self.assertEqual(result["total_value"], Decimal("1000"))
        self.assertEqual(result["total_harga_beli"], Decimal("800"))

    def test_invoice_summary_uses_detail_formula_for_sales_and_purchase(self):
        invoice = self._create_invoice(models.InvoiceStatus.unpaid)
        invoice.total = Decimal("10000")
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            nama_item="Beras",
            qty=Decimal("2"),
            harga_jual=Decimal("4000"),
            harga_beli=Decimal("3000"),
            subtotal=Decimal("8000"),
        ))
        self.db.commit()

        result = list_invoice(
            dapur_ids=str(self.dapur.id),
            page=1,
            limit=50,
            db=self.db,
            current_user=self.user,
        )

        self.assertEqual(result["total_value"], Decimal("8000"))
        self.assertEqual(result["unpaid_value"], Decimal("8000"))
        self.assertEqual(result["total_harga_beli"], Decimal("6000"))
        self.assertEqual(result["total_harga_jual"], Decimal("8000"))
        self.assertEqual(result["total_margin_nominal"], Decimal("2000"))


if __name__ == "__main__":
    unittest.main()
