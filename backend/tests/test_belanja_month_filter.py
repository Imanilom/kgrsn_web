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
            [row["nomor_transaksi"] for row in current_month],
            ["BLJ-MONTH-CURRENT"],
        )
        self.assertEqual(
            [row["nomor_transaksi"] for row in selected_past_month],
            ["BLJ-MONTH-OLD"],
        )
        self.assertEqual(len(current_month_summary), 1)


if __name__ == "__main__":
    unittest.main()
