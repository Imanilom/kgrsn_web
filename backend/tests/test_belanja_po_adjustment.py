import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import Base
from routers.belanja import adjust_po_transaction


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

    def _adjust(self, price, supplier_id=None):
        payload = schemas.BelanjaPOTransactionUpdate(
            supplier_id=supplier_id or self.supplier_baru.id,
            details=[schemas.BelanjaTransactionPriceUpdate(
                detail_id=self.detail.id,
                harga_satuan=Decimal(str(price)),
            )],
        )
        return adjust_po_transaction(
            self.transaction.id,
            self.po.id,
            payload,
            self.db,
            SimpleNamespace(id=None),
        )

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
