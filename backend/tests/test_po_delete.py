import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.po import delete_po


class PODeleteTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        dapur = models.Dapur(kode="D-DEL", nama="Dapur Delete")
        self.supplier = models.Supplier(kode="SUP-DEL", nama="Supplier Delete")
        self.db.add_all([dapur, self.supplier])
        self.db.flush()
        self.po = models.PurchaseOrder(
            nomor_po="PO-DELETE-1",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.cancelled,
        )
        self.db.add(self.po)
        self.db.flush()
        self.user = SimpleNamespace(role=models.UserRole.admin_koperasi, dapur_id=None)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_po_with_supplier_debt_cannot_be_permanently_deleted(self):
        self.db.add(models.HutangSupplier(
            nomor_hutang="HT-DELETE-1",
            supplier_id=self.supplier.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 1),
            jumlah=Decimal("1000"),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal("1000"),
        ))
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            delete_po(self.po.id, permanent=True, db=self.db, current_user=self.user)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIsNotNone(self.db.query(models.PurchaseOrder).filter_by(id=self.po.id).first())

    def test_approved_po_deletes_unconfirmed_estimate_and_debt(self):
        self.po.status = models.POStatus.approved
        debt = models.HutangSupplier(
            nomor_hutang="HT-DELETE-2",
            supplier_id=self.supplier.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 1),
            jumlah=Decimal("1000"),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal("1000"),
        )
        self.db.add(debt)
        self.db.flush()
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-DELETE-1",
            tanggal_belanja=date(2026, 12, 1),
            supplier_id=self.supplier.id,
            supplier_nama=self.supplier.nama,
            total=Decimal("1000"),
            status=models.BelanjaStatus.draft,
            hutang_id=debt.id,
            auto_po_id=self.po.id,
        )
        self.db.add(transaction)
        self.db.commit()

        result = delete_po(self.po.id, permanent=True, db=self.db, current_user=self.user)

        self.assertEqual(result["message"], "PO berhasil dihapus permanen")
        self.assertIsNone(self.db.query(models.PurchaseOrder).filter_by(id=self.po.id).first())
        self.assertIsNone(self.db.query(models.HutangSupplier).filter_by(id=debt.id).first())
        self.assertIsNone(self.db.query(models.TransaksiBelanja).filter_by(id=transaction.id).first())

    def test_approved_po_with_confirmed_receipt_cannot_be_deleted(self):
        self.po.status = models.POStatus.approved
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-DELETE-2",
            tanggal_belanja=date(2026, 12, 1),
            supplier_id=self.supplier.id,
            supplier_nama=self.supplier.nama,
            total=Decimal("1000"),
            status=models.BelanjaStatus.draft,
            auto_po_id=self.po.id,
            nomor_nota_supplier="NOTA-TERKONFIRMASI",
            receipt_confirmed_at=datetime(2026, 12, 1, 10, 0),
        )
        self.db.add(transaction)
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            delete_po(self.po.id, permanent=True, db=self.db, current_user=self.user)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIsNotNone(self.db.query(models.PurchaseOrder).filter_by(id=self.po.id).first())
        self.assertIsNotNone(self.db.query(models.TransaksiBelanja).filter_by(id=transaction.id).first())

    def test_approved_po_with_supplier_payment_cannot_be_deleted(self):
        self.po.status = models.POStatus.approved
        debt = models.HutangSupplier(
            nomor_hutang="HT-DELETE-3",
            supplier_id=self.supplier.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 1),
            jumlah=Decimal("1000"),
            jumlah_terbayar=Decimal("100"),
            sisa=Decimal("900"),
        )
        self.db.add(debt)
        self.db.flush()
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-DELETE-3",
            tanggal_belanja=date(2026, 12, 1),
            supplier_id=self.supplier.id,
            supplier_nama=self.supplier.nama,
            total=Decimal("1000"),
            status=models.BelanjaStatus.draft,
            hutang_id=debt.id,
            auto_po_id=self.po.id,
        )
        self.db.add(transaction)
        self.db.add(models.PembayaranHutang(
            hutang_id=debt.id,
            tanggal_bayar=date(2026, 12, 1),
            jumlah_bayar=Decimal("100"),
        ))
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            delete_po(self.po.id, permanent=True, db=self.db, current_user=self.user)

        self.assertEqual(raised.exception.status_code, 400)
        self.assertIsNotNone(self.db.query(models.PurchaseOrder).filter_by(id=self.po.id).first())
        self.assertIsNotNone(self.db.query(models.HutangSupplier).filter_by(id=debt.id).first())


if __name__ == "__main__":
    unittest.main()
