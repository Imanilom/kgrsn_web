import unittest
from datetime import date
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


if __name__ == "__main__":
    unittest.main()
