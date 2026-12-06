import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import models
from database import Base, migrate_mutasi_kas_links
from routers.rekonsiliasi_kas import (
    _fingerprint,
    _update_existing_mutasi_description,
    cari_kandidat_transaksi,
    cocokkan_mutasi,
    cocokkan_mutasi_po,
    lepas_cocokkan_mutasi,
    list_mutasi,
)


class RekonsiliasiManyToManyTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _transaction(self, number, supplier, total, purchase_date=date(2026, 11, 8)):
        transaction = models.TransaksiBelanja(
            nomor_transaksi=number,
            tanggal_belanja=purchase_date,
            supplier_nama=supplier,
            total=Decimal(str(total)),
        )
        self.db.add(transaction)
        self.db.flush()
        return transaction

    def _mutasi(self, amount):
        mutasi = models.MutasiKas(
            tanggal=date(2026, 11, 9),
            deskripsi="Transfer supplier",
            jumlah=Decimal(str(amount)),
            fingerprint=f"fingerprint-{amount}-{self.db.query(models.MutasiKas).count()}",
        )
        self.db.add(mutasi)
        self.db.commit()
        return mutasi

    def _po(self, supplier, purchase_date=date(2026, 11, 10)):
        dapur = models.Dapur(kode="D-1", nama="Dapur Satu")
        supplier_model = models.Supplier(kode="S-1", nama=supplier)
        self.db.add_all([dapur, supplier_model])
        self.db.flush()
        po = models.PurchaseOrder(
            nomor_po="PO-TEST",
            dapur_id=dapur.id,
            tanggal_po=purchase_date,
            status=models.POStatus.approved,
        )
        self.db.add(po)
        self.db.flush()
        po_detail = models.PODetail(
            po_id=po.id,
            supplier_id=supplier_model.id,
            nama_item_raw="Galon Aqua",
            qty=Decimal("3"),
            satuan="galon",
            harga_satuan=Decimal("20000"),
        )
        self.db.add(po_detail)
        self.db.commit()
        return po, supplier_model

    def _po_estimate(self, po, supplier, total=60000):
        debt = models.HutangSupplier(
            nomor_hutang=f"HT-PO-{po.id}",
            supplier_id=supplier.id,
            po_id=po.id,
            tanggal=po.tanggal_po,
            jumlah=Decimal(str(total)),
            jumlah_terbayar=Decimal(0),
            sisa=Decimal(str(total)),
            status=models.HutangStatus.belum_lunas,
        )
        self.db.add(debt)
        self.db.flush()
        transaction = models.TransaksiBelanja(
            nomor_transaksi=f"BLJ-PO-{po.id}",
            tanggal_belanja=po.tanggal_po,
            supplier_id=supplier.id,
            supplier_nama=supplier.nama,
            total=Decimal(str(total)),
            status=models.BelanjaStatus.draft,
            hutang_id=debt.id,
            auto_po_id=po.id,
            receipt_status="pending",
        )
        self.db.add(transaction)
        self.db.flush()
        po_details = self.db.query(models.PODetail).filter_by(po_id=po.id).all()
        for po_detail in po_details:
            subtotal = Decimal(str(po_detail.qty or 0)) * Decimal(str(po_detail.harga_satuan or 0))
            detail = models.TransaksiBelanjDetail(
                transaksi_id=transaction.id,
                item_id=po_detail.item_id,
                nama_item=po_detail.nama_item_raw,
                satuan=po_detail.satuan,
                qty_beli=po_detail.qty,
                harga_satuan=po_detail.harga_satuan,
                subtotal=subtotal,
            )
            self.db.add(detail)
            self.db.flush()
            self.db.add(models.BelanjaPOAlokasi(
                detail_id=detail.id,
                po_id=po.id,
                po_detail_id=po_detail.id,
                qty_alokasi=po_detail.qty,
                harga_satuan=po_detail.harga_satuan,
                subtotal=subtotal,
            ))
        self.db.commit()
        return transaction, debt

    def test_empty_period_does_not_load_purchase_transactions(self):
        transaction_queries = []

        @event.listens_for(self.engine, "before_cursor_execute")
        def capture_transaction_queries(connection, cursor, statement, parameters, context, executemany):
            if "FROM transaksi_belanja" in statement.lower():
                transaction_queries.append(statement)

        result = list_mutasi(
            date(2026, 11, 1),
            date(2026, 11, 7),
            None,
            self.db,
            object(),
        )

        self.assertEqual(result, [])
        self.assertEqual(transaction_queries, [])

    def _match(self, mutasi, transaction_ids):
        return cocokkan_mutasi(
            mutasi.id,
            {"transaksi_belanja_ids": transaction_ids},
            self.db,
            object(),
        )

    def test_one_transfer_can_match_multiple_same_supplier_transactions_with_difference(self):
        first = self._transaction("TRX-1", "Supplier A", 600)
        second = self._transaction("TRX-2", "Supplier A", 500)
        mutasi = self._mutasi(1000)

        result = self._match(mutasi, [first.id, second.id])

        self.assertEqual(len(result["transaksi_belanja"]), 2)
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id).count(),
            2,
        )

    def test_one_transaction_can_match_multiple_transfers(self):
        transaction = self._transaction("TRX-1", "Supplier A", 1000)
        first_mutasi = self._mutasi(600)
        second_mutasi = self._mutasi(400)

        self._match(first_mutasi, [transaction.id])
        self._match(second_mutasi, [transaction.id])

        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(transaksi_belanja_id=transaction.id).count(),
            2,
        )

    def test_one_transfer_can_match_transactions_from_multiple_suppliers(self):
        first = self._transaction("TRX-1", "Supplier A", 600)
        second = self._transaction("TRX-2", "Supplier B", 500)
        mutasi = self._mutasi(1000)

        result = self._match(mutasi, [first.id, second.id])

        self.assertEqual(len(result["transaksi_belanja"]), 2)
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id).count(),
            2,
        )

    def test_migration_copies_existing_legacy_match(self):
        transaction = self._transaction("TRX-OLD", "Supplier A", 1000)
        mutasi = models.MutasiKas(
            tanggal=date(2026, 11, 9),
            deskripsi="Transfer supplier",
            jumlah=Decimal("1000"),
            fingerprint="legacy-fingerprint",
            transaksi_belanja_id=transaction.id,
        )
        self.db.add(mutasi)
        self.db.commit()

        with self.engine.begin() as connection:
            migrate_mutasi_kas_links(connection)

        link = self.db.query(models.MutasiKasTransaksi).one()
        self.assertEqual(link.mutasi_kas_id, mutasi.id)
        self.assertEqual(link.transaksi_belanja_id, transaction.id)

    def test_reimport_updates_a_mutation_when_only_its_split_description_expands(self):
        existing = self._mutasi(1000)
        existing.sumber_sheet = "PDF halaman 1"
        self.db.commit()
        parsed = {
            "tanggal": existing.tanggal,
            "jumlah": existing.jumlah,
            "saldo": existing.saldo,
            "deskripsi": "Transfer supplier bagian lanjutan",
            "jenis": existing.jenis,
            "sumber_sheet": "PDF halaman 1",
        }

        updated = _update_existing_mutasi_description(
            self.db,
            parsed,
            _fingerprint(parsed),
        )
        self.db.commit()

        self.assertTrue(updated)
        self.assertEqual(self.db.query(models.MutasiKas).count(), 1)
        self.assertEqual(existing.deskripsi, parsed["deskripsi"])

    def test_candidate_search_finds_transactions_by_supplier_not_amount(self):
        matching = self._transaction("TRX-SEARCH", "Supplier Dicari", 1250)
        self._transaction("TRX-OTHER", "Supplier Lain", 1000)
        mutasi = self._mutasi(1000)

        candidates = cari_kandidat_transaksi(
            mutasi.id,
            "Dicari",
            self.db,
            object(),
        )

        self.assertEqual([candidate["id"] for candidate in candidates], [matching.id])
        self.assertEqual(candidates[0]["selisih_nominal"], 250)

    def test_candidate_search_only_includes_purchases_in_nine_days_before_payment(self):
        in_window = self._transaction(
            "TRX-IN", "Supplier Dicari", 1250, date(2026, 10, 29)
        )
        self._transaction("TRX-OLD", "Supplier Dicari", 1000, date(2026, 10, 1))
        self._transaction("TRX-SAME-DAY", "Supplier Dicari", 1000, date(2026, 11, 7))
        self._transaction("TRX-FUTURE", "Supplier Dicari", 1000, date(2026, 11, 8))
        mutasi = self._mutasi(1000)
        mutasi.tanggal = date(2026, 11, 7)
        self.db.commit()

        candidates = cari_kandidat_transaksi(
            mutasi.id,
            "Dicari",
            self.db,
            object(),
        )

        self.assertEqual([candidate["id"] for candidate in candidates], [in_window.id])

    def test_manual_match_rejects_purchase_outside_nine_day_window(self):
        too_old = self._transaction(
            "TRX-OLD", "Supplier A", 1000, date(2026, 10, 1)
        )
        mutasi = self._mutasi(1000)
        mutasi.tanggal = date(2026, 11, 7)
        self.db.commit()

        with self.assertRaises(HTTPException) as error:
            self._match(mutasi, [too_old.id])

        self.assertEqual(error.exception.status_code, 400)
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id).count(),
            0,
        )

    def test_week_po_candidate_explains_supplier_items_and_estimated_amount(self):
        po, supplier = self._po("Supplier Aqua")
        estimate, _ = self._po_estimate(po, supplier)
        self._transaction("TRX-UNRELATED", "Kopi Satu", 123)
        mutasi = self._mutasi(60000)
        mutasi.deskripsi = "TRANSFER SUPPLIER AQUA"
        self.db.commit()

        result = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            object(),
        )

        self.assertEqual(result[0]["status_pencocokan"], "belum_cocok")
        candidate = result[0]["po_kandidat"][0]
        self.assertTrue(result[0]["kandidat"])
        self.assertNotIn(estimate.id, [item["id"] for item in result[0]["kandidat"]])
        self.assertEqual(candidate["supplier_nama"], "Supplier Aqua")
        self.assertEqual(candidate["total_estimasi"], 60000)
        self.assertEqual(candidate["items"][0]["nama_item"], "Galon Aqua")

    def test_po_candidates_and_approval_use_canonical_supplier_for_duplicate_names(self):
        po, supplier = self._po("Supplier Aqua")
        duplicate = models.Supplier(kode="S-2", nama="Supplier Aqua")
        self.db.add(duplicate)
        self.db.flush()
        self.db.add(models.PODetail(
            po_id=po.id,
            supplier_id=duplicate.id,
            nama_item_raw="Galon Aqua",
            qty=Decimal("1"),
            satuan="galon",
            harga_satuan=Decimal("20000"),
        ))
        self.db.commit()
        transaction, _ = self._po_estimate(po, supplier, total=80000)
        mutasi = self._mutasi(80000)

        listed = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            object(),
        )
        candidates = listed[0]["po_kandidat"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["supplier_id"], supplier.id)
        self.assertEqual(candidates[0]["total_estimasi"], 80000)
        self.assertEqual(len(candidates[0]["items"]), 2)

        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": po.id, "supplier_id": candidates[0]["supplier_id"]}]},
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertEqual(result["transaksi_dikonfirmasi"][0]["id"], transaction.id)
        self.assertEqual(result["jumlah_dibayar"], 80000)

    def test_po_match_confirms_estimate_and_records_full_payment(self):
        po, supplier = self._po("Supplier Aqua")
        transaction, debt = self._po_estimate(po, supplier)
        mutasi = self._mutasi(60000)
        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertIn("dikonfirmasi", result["message"])
        self.assertEqual(len(result["transaksi_dikonfirmasi"]), 1)
        self.assertEqual(result["transaksi_dikonfirmasi"][0]["id"], transaction.id)
        self.assertEqual(result["jumlah_dibayar"], 60000)
        self.db.refresh(transaction)
        self.db.refresh(debt)
        self.assertEqual(transaction.receipt_status, "confirmed")
        self.assertEqual(transaction.status, models.BelanjaStatus.lunas)
        self.assertEqual(debt.status, models.HutangStatus.lunas)
        self.assertEqual(debt.jumlah_terbayar, Decimal("60000.00"))
        self.assertEqual(self.db.query(models.PembayaranHutang).count(), 1)
        listed = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            object(),
        )
        self.assertEqual(listed[0]["status_pencocokan"], "cocok")
        self.assertEqual(listed[0]["po_list"][0]["nomor_po"], "PO-TEST")
        self.assertEqual(listed[0]["transaksi_belanja_list"][0]["nomor_transaksi"], transaction.nomor_transaksi)

        with self.assertRaises(HTTPException) as error:
            lepas_cocokkan_mutasi(mutasi.id, self.db, object())
        self.assertEqual(error.exception.status_code, 409)
        self.assertEqual(self.db.query(models.MutasiKasPO).count(), 1)
        self.assertEqual(self.db.query(models.PembayaranHutang).count(), 1)

    def test_po_match_records_partial_payment_and_keeps_remaining_debt(self):
        po, supplier = self._po("Supplier Aqua")
        transaction, debt = self._po_estimate(po, supplier)
        mutasi = self._mutasi(25000)

        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
            self.db,
            SimpleNamespace(id=1),
        )

        self.db.refresh(transaction)
        self.db.refresh(debt)
        self.assertEqual(result["jumlah_dibayar"], 25000)
        self.assertEqual(debt.jumlah_terbayar, Decimal("25000.00"))
        self.assertEqual(debt.sisa, Decimal("35000.00"))
        self.assertEqual(debt.status, models.HutangStatus.sebagian)
        self.assertEqual(transaction.status, models.BelanjaStatus.sebagian)
        self.assertEqual(self.db.query(models.PembayaranHutang).one().jumlah_bayar, Decimal("25000.00"))

    def test_po_match_rolls_back_when_transfer_exceeds_selected_debt(self):
        po, supplier = self._po("Supplier Aqua")
        transaction, debt = self._po_estimate(po, supplier)
        mutasi = self._mutasi(70000)

        with self.assertRaises(HTTPException) as error:
            cocokkan_mutasi_po(
                mutasi.id,
                {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
                self.db,
                SimpleNamespace(id=1),
            )

        self.assertEqual(error.exception.status_code, 400)
        self.db.refresh(transaction)
        self.db.refresh(debt)
        self.assertEqual(transaction.receipt_status, "pending")
        self.assertEqual(transaction.receipt_confirmed_at, None)
        self.assertEqual(debt.jumlah_terbayar, Decimal("0.00"))
        self.assertEqual(self.db.query(models.PembayaranHutang).count(), 0)
        self.assertEqual(self.db.query(models.MutasiKasPO).count(), 0)

    def test_po_match_rejects_po_from_another_week(self):
        po, supplier = self._po("Supplier Aqua", date(2026, 11, 16))
        mutasi = self._mutasi(60000)

        with self.assertRaises(HTTPException) as error:
            cocokkan_mutasi_po(
                mutasi.id,
                {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
                self.db,
                object(),
            )

        self.assertEqual(error.exception.status_code, 400)
        self.assertEqual(self.db.query(models.MutasiKasPO).count(), 0)


if __name__ == "__main__":
    unittest.main()
