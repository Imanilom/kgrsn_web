import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import Base
from routers.belanja import sync_po_and_invoice_from_belanja, update_belanja_estimate


class BelanjaEstimateEditTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

        dapur = models.Dapur(kode="D-EST", nama="Dapur Estimasi")
        supplier = models.Supplier(kode="SUP-EST", nama="Supplier Estimasi")
        self.db.add_all([dapur, supplier])
        self.db.flush()

        self.po = models.PurchaseOrder(
            nomor_po="PO-EST",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.approved,
            total_nilai=Decimal("100000000"),
        )
        self.db.add(self.po)
        self.db.flush()

        self.po_detail = models.PODetail(
            po_id=self.po.id,
            nama_item_raw="Kulit Dimsum",
            qty=Decimal("5000"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("100000000"),
        )
        self.db.add(self.po_detail)
        self.db.flush()

        self.transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-EST",
            tanggal_belanja=date(2026, 12, 1),
            supplier_id=supplier.id,
            supplier_nama=supplier.nama,
            total=Decimal("100000000"),
            status=models.BelanjaStatus.draft,
            auto_po_id=self.po.id,
            receipt_status="pending",
        )
        self.db.add(self.transaction)
        self.db.flush()

        self.detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            nama_item="Kulit Dimsum",
            satuan="Pcs",
            qty_beli=Decimal("5000"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("100000000"),
        )
        self.db.add(self.detail)
        self.db.flush()
        self.allocation = models.BelanjaPOAlokasi(
            detail_id=self.detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("5000"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("100000000"),
        )
        self.db.add(self.allocation)
        self.debt = models.HutangSupplier(
            nomor_hutang="HT-EST",
            supplier_id=supplier.id,
            po_id=self.po.id,
            tanggal=date(2026, 12, 1),
            jumlah=Decimal("100000000"),
            jumlah_terbayar=Decimal(0),
            sisa=Decimal("100000000"),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(self.debt)
        self.db.flush()
        self.transaction.hutang_id = self.debt.id
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _update(self, qty="100", price="20000"):
        payload = schemas.BelanjaEstimateUpdate(details=[
            schemas.BelanjaEstimateDetailUpdate(
                detail_id=self.detail.id,
                qty=Decimal(qty),
                harga_satuan=Decimal(price),
            )
        ])
        return update_belanja_estimate(
            self.transaction.id,
            payload,
            self.db,
            SimpleNamespace(id=None),
        )

    def test_updates_estimate_po_total_and_unpaid_debt(self):
        result = self._update()

        self.assertEqual(result["total"], 2000000)
        self.assertEqual(self.transaction.total, Decimal("2000000.00"))
        self.assertEqual(self.po.total_nilai, Decimal("2000000.00"))
        self.assertEqual(self.detail.qty_beli, Decimal("100.000"))
        self.assertEqual(self.allocation.qty_alokasi, Decimal("100.000"))
        self.assertEqual(self.po_detail.qty, Decimal("100.000"))
        self.assertEqual(self.debt.jumlah, Decimal("2000000.00"))
        self.assertEqual(self.debt.sisa, Decimal("2000000.00"))
        self.assertIsNone(self.transaction.receipt_confirmed_at)

    def test_po_price_sync_ignores_unconfirmed_estimate_allocations(self):
        self.po_detail.harga_satuan = Decimal("25000")
        self.po_detail.harga_jual = Decimal("40000")
        self.allocation.harga_satuan = Decimal("10000")
        self.allocation.subtotal = Decimal("50000000")
        self.db.commit()

        sync_po_and_invoice_from_belanja(
            self.db,
            [self.po.id],
            current_user_id=None,
        )

        self.assertEqual(self.po_detail.harga_satuan, Decimal("25000"))
        self.assertEqual(self.po_detail.harga_jual, Decimal("40000"))

    def test_rejects_estimate_below_amount_already_paid(self):
        self.debt.jumlah_terbayar = Decimal("3000000")
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            self._update(qty="100", price="20000")

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.po_detail.qty, Decimal("5000"))
        self.assertEqual(self.transaction.total, Decimal("100000000"))

    def test_rejects_estimate_after_receipt_is_confirmed(self):
        self.transaction.receipt_confirmed_at = datetime(2026, 12, 2)
        self.transaction.receipt_status = "partial"
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            self._update()

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.po_detail.qty, Decimal("5000"))

    def test_rejects_planned_quantity_below_actual_purchase(self):
        actual = models.TransaksiBelanja(
            nomor_transaksi="BLJ-ACTUAL",
            tanggal_belanja=date(2026, 12, 2),
            total=Decimal("3000000"),
            status=models.BelanjaStatus.draft,
        )
        self.db.add(actual)
        self.db.flush()
        actual_detail = models.TransaksiBelanjDetail(
            transaksi_id=actual.id,
            nama_item="Kulit Dimsum",
            qty_beli=Decimal("150"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("3000000"),
        )
        self.db.add(actual_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=actual_detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("150"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("3000000"),
        ))
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            self._update(qty="100", price="20000")

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(self.po_detail.qty, Decimal("5000"))
        self.assertEqual(self.transaction.total, Decimal("100000000"))


if __name__ == "__main__":
    unittest.main()
