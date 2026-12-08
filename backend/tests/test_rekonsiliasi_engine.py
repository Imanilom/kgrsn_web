import unittest
from datetime import date
from decimal import Decimal

from services.rekonsiliasi_engine import find_invoice_combinations


class InvoiceCombinationTests(unittest.TestCase):
    def setUp(self):
        self.transaction_date = date(2026, 11, 7)
        self.invoice_date = date(2026, 11, 5)

    def _item(self, item_id, name, value, invoice_id=1):
        return {
            "id": item_id,
            "invoice_id": invoice_id,
            "nomor_invoice": f"INV-{invoice_id}",
            "tanggal_invoice": self.invoice_date,
            "dapur_kode": "BGD",
            "nama_item": name,
            "qty": Decimal("1"),
            "qty_realisasi": Decimal("1"),
            "harga_beli": Decimal(str(value)),
            "po_detail_id": 1,
        }

    def test_exact_candidates_without_anchor_are_still_found(self):
        result = find_invoice_combinations(
            self.transaction_date,
            Decimal("150"),
            {
                "item_jangkar": [],
                "dapur": ["BGD"],
                "kategori": ["ops"],
                "tanggal_petunjuk": self.invoice_date,
            },
            [
                self._item(1, "Garam Tambahan", 50),
                self._item(2, "Saos Tiram Tambahan", 100),
            ],
        )

        self.assertEqual([[item["id"] for item in combo] for combo in result["combinations"]], [[2, 1]])
        self.assertEqual(result["tier"], 0)

    def test_anchor_is_ranked_before_a_smaller_unanchored_combination(self):
        result = find_invoice_combinations(
            self.transaction_date,
            Decimal("150"),
            {
                "item_jangkar": ["Tali Rapia"],
                "dapur": ["BGD"],
                "kategori": ["bb", "ops"],
                "tanggal_petunjuk": self.invoice_date,
            },
            [
                self._item(1, "Tali Rapia", 100),
                self._item(2, "Garam (Tambahan)", 50),
                self._item(3, "Saos Tiram", 150, invoice_id=2),
            ],
        )

        self.assertEqual(
            [item["id"] for item in result["combinations"][0]],
            [1, 2],
        )
        self.assertEqual(result["candidate_count"], 2)


if __name__ == "__main__":
    unittest.main()
