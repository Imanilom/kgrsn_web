import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import Base
from routers.po import recommend_po_quantities


class PORecommendationHistoryTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.dapur = models.Dapur(kode="D-REC", nama="Dapur Rekomendasi")
        self.item = models.MasterItem(kode_item="I-REC", nama_item="Beras", satuan="kg")
        self.db.add_all([self.dapur, self.item])
        self.db.flush()

        self.history_po = models.PurchaseOrder(
            nomor_po="PO-REC-HISTORY",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
            status=models.POStatus.approved,
            jenis_po=models.JenisPO.bahan_baku,
            jumlah_pm_kecil=100,
            jumlah_pm_besar=0,
        )
        self.db.add(self.history_po)
        self.db.flush()
        self.po_detail = models.PODetail(
            po_id=self.history_po.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("100"),
            satuan="kg",
        )
        self.db.add(self.po_detail)
        self.db.add(models.JadwalPM(
            dapur_id=self.dapur.id,
            tanggal=date(2026, 1, 15),
            jumlah_pm=100,
            jenis_porsi=models.JenisPorsi.kecil,
            pagu_harian=Decimal("100000"),
        ))
        self.db.flush()

        self.transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-REC-ACTUAL",
            tanggal_belanja=date(2026, 1, 1),
            total=Decimal("10000"),
            status=models.BelanjaStatus.draft,
        )
        self.db.add(self.transaction)
        self.db.flush()
        planned_detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            item_id=self.item.id,
            nama_item="Beras",
            satuan="kg",
            qty_beli=Decimal("8"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("8000"),
        )
        extra_detail = models.TransaksiBelanjDetail(
            transaksi_id=self.transaction.id,
            item_id=self.item.id,
            nama_item="Beras tambahan",
            satuan="kg",
            qty_beli=Decimal("2"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("2000"),
        )
        self.db.add_all([planned_detail, extra_detail])
        self.db.flush()
        self.db.add_all([
            models.BelanjaPOAlokasi(
                detail_id=planned_detail.id,
                po_id=self.history_po.id,
                po_detail_id=self.po_detail.id,
                qty_alokasi=Decimal("8"),
                harga_satuan=Decimal("1000"),
                subtotal=Decimal("8000"),
            ),
            models.BelanjaPOTambahan(
                detail_id=extra_detail.id,
                po_id=self.history_po.id,
                qty_alokasi=Decimal("2"),
                harga_satuan=Decimal("1000"),
                subtotal=Decimal("2000"),
            ),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _recommend(self):
        return recommend_po_quantities(
            schemas.PORecommendationRequest(
                dapur_id=self.dapur.id,
                tanggal_po=date(2026, 1, 15),
                items=[
                    schemas.PORecommendationItem(
                        key=str(self.item.id),
                        item_id=self.item.id,
                        nama_item=self.item.nama_item,
                        satuan=self.item.satuan,
                        qty=0,
                        harga_jual=1000,
                    )
                ],
            ),
            self.db,
            SimpleNamespace(role=models.UserRole.admin_koperasi, dapur_id=None),
        )

    def test_recommendation_uses_actual_allocations_and_additional_purchase(self):
        result = self._recommend()

        self.assertEqual(result["history_source"], "transaksi_belanja_aktual")
        self.assertEqual(result["history_points"], 1)
        self.assertEqual(result["recommendations"][0]["forecast_qty"], 10)
        self.assertNotEqual(result["recommendations"][0]["forecast_qty"], float(self.po_detail.qty))

    def test_unconfirmed_po_estimate_is_not_used_as_purchase_history(self):
        estimated = models.TransaksiBelanja(
            nomor_transaksi="BLJ-REC-ESTIMATE",
            tanggal_belanja=date(2026, 1, 1),
            total=Decimal("50000"),
            status=models.BelanjaStatus.draft,
            auto_po_id=self.history_po.id,
        )
        self.db.add(estimated)
        self.db.flush()
        estimated_detail = models.TransaksiBelanjDetail(
            transaksi_id=estimated.id,
            item_id=self.item.id,
            nama_item="Beras estimasi",
            satuan="kg",
            qty_beli=Decimal("50"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("50000"),
        )
        self.db.add(estimated_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=estimated_detail.id,
            po_id=self.history_po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("50"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("50000"),
        ))
        self.db.commit()

        result = self._recommend()

        self.assertEqual(result["recommendations"][0]["forecast_qty"], 10)


if __name__ == "__main__":
    unittest.main()
