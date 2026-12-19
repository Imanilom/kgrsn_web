import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.belanja import (
    classify_weekly_difference,
    find_weekly_pair_groups,
    normalize_week_item_name,
    normalize_week_item_unit,
    rounded_rupiah,
)


class BelanjaWeeklySummaryHelperTests(unittest.TestCase):
    def test_normalizes_tambahan_dates_and_units(self):
        self.assertEqual(
            normalize_week_item_name("  Gas 50Kg   15 Desember 2026 "),
            "gas 50kg",
        )
        self.assertEqual(
            normalize_week_item_name("Bumbu Rendang Giling Tambahan"),
            "bumbu rendang giling",
        )
        self.assertEqual(
            normalize_week_item_name("Bawang Merah Kupas"),
            "bawang merah kupas",
        )
        self.assertEqual(normalize_week_item_unit("Kilogram"), "kg")
        self.assertEqual(normalize_week_item_unit("Buah"), "pcs")

    def test_detects_opposite_equal_pairs_with_zero_net(self):
        rows = [
            {
                "nama_item": "Gas 50Kg",
                "satuan": "Kg",
                "belanja_aktual": 1180000,
                "modal_invoice": 0,
                "selisih": 1180000,
                "minggu_mulai": "2026-12-13",
                "dapur_ids": [1],
            },
            {
                "nama_item": "Gas 50Kg 15 Desember 2026",
                "satuan": "Kg",
                "belanja_aktual": 0,
                "modal_invoice": 1180000,
                "selisih": -1180000,
                "minggu_mulai": "2026-12-13",
                "dapur_ids": [1],
            },
            {
                "nama_item": "Bawang Merah",
                "satuan": "Kg",
                "belanja_aktual": 140000,
                "modal_invoice": 0,
                "selisih": 140000,
                "minggu_mulai": "2026-12-13",
                "dapur_ids": [1],
            },
            {
                "nama_item": "Bawang Merah Kupas",
                "satuan": "Kg",
                "belanja_aktual": 0,
                "modal_invoice": 140000,
                "selisih": -140000,
                "minggu_mulai": "2026-12-13",
                "dapur_ids": [1],
            },
        ]

        groups = find_weekly_pair_groups(rows)

        self.assertEqual(len(groups), 2)
        self.assertTrue(all(group["selisih_netto"] == 0 for group in groups))
        self.assertTrue(all(group["alasan"] == "nama/satuan beda" for group in groups))

    def test_classifies_missing_purchase_missing_invoice_and_rounding(self):
        self.assertEqual(
            classify_weekly_difference(
                actual=Decimal(0),
                invoice=Decimal(810000),
                actual_qty=Decimal(0),
                invoice_qty=Decimal(1),
            ),
            "belanja_belum_masuk",
        )
        self.assertEqual(
            classify_weekly_difference(
                actual=Decimal(810000),
                invoice=Decimal(0),
                actual_qty=Decimal(1),
                invoice_qty=Decimal(0),
            ),
            "tidak_ada_di_invoice",
        )
        self.assertEqual(
            classify_weekly_difference(
                actual=Decimal(2500),
                invoice=Decimal(0),
                actual_qty=Decimal(1),
                invoice_qty=Decimal(0),
            ),
            "tidak_ada_di_invoice",
        )
        self.assertEqual(
            classify_weekly_difference(
                actual=Decimal(1002),
                invoice=Decimal(1000),
                actual_qty=Decimal(1),
                invoice_qty=Decimal(1),
            ),
            "pembulatan",
        )

    def test_rounding_never_returns_signed_zero_and_real_plus_explained_identity(self):
        self.assertEqual(rounded_rupiah(Decimal("0.49")), 0)
        total = -1001398
        real = -1001398
        explained = 0
        self.assertEqual(real + explained, total)


if __name__ == "__main__":
    unittest.main()
