import unittest
from datetime import date, timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.belanja import belanja_summary_harian, list_belanja


class BelanjaMonthFilterTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        today = date.today()
        previous_month = today.replace(day=1) - timedelta(days=1)
        self.db.add_all([
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MONTH-CURRENT",
                tanggal_belanja=today,
                total=100,
            ),
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MONTH-OLD",
                tanggal_belanja=previous_month,
            ),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_list_defaults_to_current_month_and_allows_explicit_past_month(self):
        current_month = list_belanja(db=self.db, _=None)
        current_month_summary = belanja_summary_harian(db=self.db, _=None)
        previous_month = date.today().replace(day=1) - timedelta(days=1)
        selected_past_month = list_belanja(
            tanggal_mulai=previous_month,
            tanggal_selesai=previous_month,
            db=self.db,
            _=None,
        )

        self.assertEqual(
            [row["nomor_transaksi"] for row in current_month["items"]],
            ["BLJ-MONTH-CURRENT"],
        )
        self.assertEqual(
            [row["nomor_transaksi"] for row in selected_past_month["items"]],
            ["BLJ-MONTH-OLD"],
        )
        self.assertEqual(len(current_month_summary), 1)

    def test_estimates_are_listed_but_not_counted_as_actual_daily_purchases(self):
        dapur = models.Dapur(kode="D-ESTIMATE", nama="Dapur Estimasi")
        self.db.add(dapur)
        self.db.flush()
        po = models.PurchaseOrder(
            nomor_po="PO-ESTIMATE",
            dapur_id=dapur.id,
            tanggal_po=date.today(),
        )
        self.db.add(po)
        self.db.flush()
        estimate = models.TransaksiBelanja(
            nomor_transaksi="BLJ-ESTIMATE",
            tanggal_belanja=date.today(),
            total=500,
            auto_po_id=po.id,
        )
        self.db.add(estimate)
        self.db.commit()

        rows = list_belanja(db=self.db, _=None)
        summary = belanja_summary_harian(db=self.db, _=None)
        estimate_row = next(
            row for row in rows["items"] if row["nomor_transaksi"] == "BLJ-ESTIMATE"
        )

        self.assertTrue(estimate_row["is_estimasi"])
        self.assertEqual(estimate_row["auto_po_id"], po.id)
        self.assertEqual(summary[0]["total"], 100)
        self.assertEqual(summary[0]["jumlah_transaksi"], 1)


if __name__ == "__main__":
    unittest.main()
