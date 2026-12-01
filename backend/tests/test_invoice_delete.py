import unittest
from datetime import date, datetime
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.invoice import delete_invoice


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


if __name__ == "__main__":
    unittest.main()
