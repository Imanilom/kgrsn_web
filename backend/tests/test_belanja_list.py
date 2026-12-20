import unittest
from datetime import date
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import create_engine, text, inspect
from sqlalchemy.orm import sessionmaker

import models
from database import Base, migrate_transaksi_belanja_indexes
from routers.belanja import list_belanja
from routers.supplier import list_supplier


class BelanjaListTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.supplier_a = models.Supplier(kode="SUP-A-LIST", nama="Supplier A")
        self.supplier_b = models.Supplier(kode="SUP-B-LIST", nama="Supplier B")
        self.kitchen_a = models.Dapur(kode="DAP-A-LIST", nama="Dapur A")
        self.kitchen_b = models.Dapur(kode="DAP-B-LIST", nama="Dapur B")
        self.db.add_all([self.supplier_a, self.supplier_b, self.kitchen_a, self.kitchen_b])
        self.db.flush()
        self.po_a = self._po("PO-A-LIST", self.kitchen_a)
        self.po_b = self._po("PO-B-LIST", self.kitchen_b)
        self.debt_a = self._debt("HT-A-LIST", self.supplier_a, 100)
        self.debt_b = self._debt("HT-B-LIST", self.supplier_b, 40)
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _po(self, number, kitchen):
        po = models.PurchaseOrder(
            nomor_po=number,
            dapur_id=kitchen.id,
            tanggal_po=date(2026, 11, 5),
            status=models.POStatus.approved,
            total_nilai=Decimal("1000"),
        )
        self.db.add(po)
        self.db.flush()
        return po

    def _debt(self, number, supplier, remaining):
        debt = models.HutangSupplier(
            nomor_hutang=number,
            supplier_id=supplier.id,
            tanggal=date(2026, 11, 1),
            jumlah=Decimal(str(remaining)),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal(str(remaining)),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(debt)
        self.db.flush()
        return debt

    def _transaction(self, number, amount, supplier, po, item_name, *, status, estimate=False, debt=None):
        transaction = models.TransaksiBelanja(
            nomor_transaksi=number,
            tanggal_belanja=date(2026, 11, 10),
            supplier_id=supplier.id,
            total=Decimal(str(amount)),
            status=status,
            hutang_id=debt.id if debt else None,
            auto_po_id=po.id if estimate else None,
        )
        self.db.add(transaction)
        self.db.flush()
        if not estimate:
            detail = models.TransaksiBelanjDetail(
                transaksi_id=transaction.id,
                nama_item=item_name,
                qty_beli=1,
                harga_satuan=amount,
                subtotal=amount,
            )
            self.db.add(detail)
            self.db.flush()
            po_detail = models.PODetail(
                po_id=po.id,
                nama_item_raw=item_name,
                qty=1,
                harga_satuan=amount,
                subtotal=amount,
            )
            self.db.add(po_detail)
            self.db.flush()
            self.db.add(models.BelanjaPOAlokasi(
                detail_id=detail.id,
                po_id=po.id,
                po_detail_id=po_detail.id,
                qty_alokasi=1,
                harga_satuan=amount,
                subtotal=amount,
            ))
        return transaction

    def _list(self, **params):
        defaults = {
            "tanggal_mulai": date(2026, 11, 1),
            "tanggal_selesai": date(2026, 11, 30),
            "supplier_id": None,
            "dapur_id": None,
            "po_id": None,
            "po_search": None,
            "status": None,
            "jenis": None,
            "search": None,
            "sort_by": "tanggal_belanja",
            "sort_order": "desc",
            "page": 1,
            "page_size": 20,
            "db": self.db,
            "_": None,
        }
        defaults.update(params)
        return list_belanja(**defaults)

    def test_server_filters_paginates_and_summarizes_the_same_query(self):
        self._transaction(
            "BLJ-A-1", 300, self.supplier_a, self.po_a, "Beras",
            status=models.BelanjaStatus.draft, debt=self.debt_a,
        )
        self._transaction(
            "BLJ-A-2", 200, self.supplier_a, self.po_a, "Minyak",
            status=models.BelanjaStatus.sebagian, debt=self.debt_a,
        )
        self._transaction(
            "BLJ-A-EST", 500, self.supplier_a, self.po_a, "Estimasi",
            status=models.BelanjaStatus.draft, estimate=True,
        )
        self._transaction(
            "BLJ-B-1", 100, self.supplier_b, self.po_b, "Gula",
            status=models.BelanjaStatus.lunas, debt=self.debt_b,
        )
        self.db.commit()

        first_page = self._list(page=1, page_size=2)
        second_page = self._list(page=2, page_size=2)
        dapur_filtered = self._list(dapur_id=self.kitchen_a.id)
        supplier_filtered = self._list(supplier_id=self.supplier_b.id)
        po_filtered = self._list(po_search="PO-B-LIST")
        item_search = self._list(search="beras")
        estimates_only = self._list(jenis="estimasi")
        actuals_only = self._list(jenis="aktual")
        partial_only = self._list(status=models.BelanjaStatus.sebagian)
        sorted_by_value = self._list(sort_by="total", sort_order="asc")

        self.assertEqual(len(first_page["items"]), 2)
        self.assertEqual(len(second_page["items"]), 2)
        self.assertFalse(
            {item["id"] for item in first_page["items"]}
            & {item["id"] for item in second_page["items"]}
        )
        self.assertEqual(first_page["total"], 4)
        self.assertEqual(first_page["summary"]["jumlah_transaksi"], 4)
        self.assertEqual(first_page["summary"]["total_nilai"], 1100)
        self.assertEqual(first_page["summary"]["total_nilai_aktual"], 600)
        self.assertEqual(first_page["summary"]["total_estimasi"], 500)
        self.assertEqual(first_page["summary"]["total_sisa_hutang"], 140)
        self.assertEqual(dapur_filtered["total"], 3)
        self.assertEqual(dapur_filtered["summary"]["total_nilai"], 1000)
        self.assertEqual(supplier_filtered["total"], 1)
        self.assertEqual(supplier_filtered["items"][0]["nomor_transaksi"], "BLJ-B-1")
        self.assertEqual(po_filtered["total"], 1)
        self.assertEqual(item_search["items"][0]["nomor_transaksi"], "BLJ-A-1")
        self.assertEqual(estimates_only["summary"]["jumlah_estimasi"], 1)
        self.assertEqual(actuals_only["total"], 3)
        self.assertEqual(partial_only["items"][0]["nomor_transaksi"], "BLJ-A-2")
        self.assertEqual(sorted_by_value["items"][0]["nomor_transaksi"], "BLJ-B-1")
        self.assertTrue(all(item["details"] == [] for item in first_page["items"]))

    def test_filter_validation_and_additive_list_indexes(self):
        with self.assertRaises(HTTPException):
            self._list(sort_by="nonexistent")
        with self.assertRaises(HTTPException):
            self._list(tanggal_mulai=date(2026, 11, 30), tanggal_selesai=date(2026, 11, 1))

        migration_engine = create_engine("sqlite:///:memory:")
        try:
            with migration_engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE transaksi_belanja ("
                    "id INTEGER PRIMARY KEY, tanggal_belanja DATE, supplier_id INTEGER, "
                    "status VARCHAR(16), auto_po_id INTEGER)"
                ))
                migrate_transaksi_belanja_indexes(connection)
                migrate_transaksi_belanja_indexes(connection)
                indexes = {
                    index["name"]
                    for index in inspect(connection).get_indexes("transaksi_belanja")
                }
        finally:
            migration_engine.dispose()

        self.assertTrue({
            "ix_transaksi_belanja_tanggal_belanja",
            "ix_transaksi_belanja_supplier_id",
            "ix_transaksi_belanja_status",
            "ix_transaksi_belanja_auto_po_id",
        }.issubset(indexes))

    def test_supplier_filter_options_can_exclude_merged_inactive_suppliers(self):
        merged_supplier = models.Supplier(
            kode="SUP-MERGED-LIST",
            nama="Supplier Lama",
            is_active=False,
        )
        self.db.add(merged_supplier)
        self.db.commit()

        suppliers = list_supplier(is_active=True, db=self.db, _=None)

        self.assertEqual(
            {supplier.id for supplier in suppliers},
            {self.supplier_a.id, self.supplier_b.id},
        )


if __name__ == "__main__":
    unittest.main()
