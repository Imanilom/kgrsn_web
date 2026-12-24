import asyncio
import unittest
from datetime import date, datetime
from decimal import Decimal
from io import BytesIO
from types import SimpleNamespace

from fastapi import HTTPException, UploadFile
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import sessionmaker

import models
from database import (
    Base,
    migrate_mutasi_kas_duplicate_tracking,
    migrate_mutasi_kas_links,
    migrate_mutasi_kas_link_allocations,
    migrate_mutasi_kas_classification,
    migrate_mutasi_kas_rekening_key,
    migrate_mutasi_kas_supplier_memory,
    rollback_mutasi_kas_duplicate_tracking,
    rollback_mutasi_kas_link_allocations,
    rollback_mutasi_kas_classification,
    rollback_mutasi_kas_audit,
)
from routers.rekonsiliasi_kas import (
    _auto_match_pairs,
    _classify_import_rows,
    _exact_amount_combinations,
    _extract_bank_key,
    _extract_recipient_alias,
    _fingerprint,
    _find_certain_matches,
    _import_preview_token,
    _normalize_supplier_alias,
    activate_supplier_alias_history,
    activate_supplier_context_history,
    apply_recipient_reparse,
    preview_recipient_reparse,
    preview_supplier_alias_history,
    preview_supplier_context_history,
    _transaction_balance_map,
    _update_existing_mutasi_description,
    apply_legacy_allocation_suggestions,
    cari_kandidat_invoice,
    cari_kandidat_po,
    cari_kandidat_transaksi,
    classify_non_purchase,
    confirm_certain_matches,
    cocokkan_mutasi,
    cocokkan_mutasi_po,
    create_classification_rule,
    import_mutasi,
    preview_import_mutasi,
    preview_legacy_allocations,
    get_reconciliation_suggestion,
    match_mutation_invoice_items,
    lepas_cocokkan_mutasi,
    list_transfers_without_note,
    list_reconciliation_audit,
    list_mutasi,
    list_unmatched_transactions,
    undo_legacy_allocation_backfill,
    undo_certain_matches,
    undo_recipient_reparse,
)
from services.rekonsiliasi_engine import suggest_reconciliation
from reconcile_mutasi_duplicates import find_duplicate_groups
from tests.test_mutasi_kas import _workbook_bytes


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

    def test_candidate_ranking_includes_nine_days_before_payment_and_payment_day(self):
        earliest = self._transaction(
            "TRX-EARLIEST", "Supplier A", 1000, date(2026, 11, 8)
        )
        nine_days_before = self._transaction(
            "TRX-NINE_DAYS", "Supplier A", 1000, date(2026, 10, 31)
        )
        self._transaction("TRX-TOO_OLD", "Supplier A", 1000, date(2026, 10, 30))
        latest = self._transaction(
            "TRX-LATEST", "Supplier A", 1000, date(2026, 11, 8)
        )
        same_day = self._transaction(
            "TRX-SAME_DAY", "Supplier A", 1000, date(2026, 11, 9)
        )
        self._transaction("TRX-FUTURE", "Supplier A", 1000, date(2026, 11, 10))
        mutasi = self._mutasi(1000)

        result = list_mutasi(
            date(2026, 11, 9),
            date(2026, 11, 9),
            None,
            self.db,
            object(),
        )

        candidate_ids = {item["id"] for item in result[0]["kandidat"]}
        self.assertEqual(
            candidate_ids,
            {earliest.id, nine_days_before.id, latest.id, same_day.id},
        )

    def test_duplicate_tracking_migration_can_be_rolled_back(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE mutasi_kas (id INTEGER PRIMARY KEY, fingerprint VARCHAR(64))"
            ))
            migrate_mutasi_kas_duplicate_tracking(connection)
            self.assertIn(
                "duplicate_of_id",
                {column["name"] for column in inspect(connection).get_columns("mutasi_kas")},
            )
            rollback_mutasi_kas_duplicate_tracking(connection)
            self.assertNotIn(
                "duplicate_of_id",
                {column["name"] for column in inspect(connection).get_columns("mutasi_kas")},
            )
        engine.dispose()

    def test_link_allocation_migration_can_be_rolled_back(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE mutasi_kas_transaksi "
                "(mutasi_kas_id INTEGER, transaksi_belanja_id INTEGER, "
                "PRIMARY KEY(mutasi_kas_id, transaksi_belanja_id))"
            ))
            migrate_mutasi_kas_link_allocations(connection)
            columns = {
                column["name"]
                for column in inspect(connection).get_columns("mutasi_kas_transaksi")
            }
            self.assertIn("jumlah_dialokasikan", columns)
            self.assertIn("catatan_selisih", columns)
            rollback_mutasi_kas_link_allocations(connection)
            columns = {
                column["name"]
                for column in inspect(connection).get_columns("mutasi_kas_transaksi")
            }
            self.assertNotIn("jumlah_dialokasikan", columns)
            self.assertNotIn("catatan_selisih", columns)
        engine.dispose()

    def test_classification_migration_can_be_rolled_back(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE mutasi_kas (id INTEGER PRIMARY KEY)"
            ))
            migrate_mutasi_kas_classification(connection)
            columns = {
                column["name"]
                for column in inspect(connection).get_columns("mutasi_kas")
            }
            self.assertIn("non_pembelian_kategori", columns)
            self.assertIn("non_pembelian_catatan", columns)
            self.assertIn("ix_mutasi_kas_non_pembelian_kategori", {
                index["name"] for index in inspect(connection).get_indexes("mutasi_kas")
            })
            rollback_mutasi_kas_classification(connection)
            columns = {
                column["name"]
                for column in inspect(connection).get_columns("mutasi_kas")
            }
            self.assertNotIn("non_pembelian_kategori", columns)
            self.assertNotIn("ix_mutasi_kas_non_pembelian_kategori", {
                index["name"] for index in inspect(connection).get_indexes("mutasi_kas")
            })
        engine.dispose()

    def test_supplier_memory_migration_is_idempotent_for_existing_tables(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE mutasi_kas (id INTEGER PRIMARY KEY)"
            ))
            connection.execute(text(
                "CREATE TABLE mutasi_kas_supplier_alias ("
                "id INTEGER PRIMARY KEY, alias VARCHAR(200) NOT NULL, "
                "alias_normalized VARCHAR(200) NOT NULL, supplier_id INTEGER NOT NULL, "
                "source VARCHAR(20) NOT NULL, confirmation_count INTEGER NOT NULL, "
                "is_locked BOOLEAN NOT NULL, created_by INTEGER NULL, "
                "created_at DATETIME NULL, updated_at DATETIME NULL, "
                "CONSTRAINT uq_mutasi_kas_supplier_alias "
                "UNIQUE(alias_normalized, supplier_id))"
            ))
            migrate_mutasi_kas_supplier_memory(connection)
            migrate_mutasi_kas_supplier_memory(connection)
            mutation_columns = {
                column["name"] for column in inspect(connection).get_columns("mutasi_kas")
            }
            alias_columns = {
                column["name"]
                for column in inspect(connection).get_columns("mutasi_kas_supplier_alias")
            }
            self.assertTrue({"penerima_bank", "bank_tujuan_key"}.issubset(mutation_columns))
            self.assertTrue({
                "bank_key", "memory_kind", "meaning", "is_active", "updated_by",
            }.issubset(alias_columns))
            self.assertIn("ix_mutasi_kas_bank_tujuan_key", {
                index["name"] for index in inspect(connection).get_indexes("mutasi_kas")
            })
        engine.dispose()

    def test_audit_and_classification_rule_tables_can_be_rolled_back(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        with engine.begin() as connection:
            rollback_mutasi_kas_audit(connection)
            tables = set(inspect(connection).get_table_names())
            self.assertNotIn("mutasi_kas_audit_log", tables)
            self.assertNotIn("mutasi_kas_classification_rule", tables)
        engine.dispose()

    def test_duplicate_cleanup_preserves_the_single_matched_mutation(self):
        transaction = self._transaction("TRX-KEEP", "Supplier A", 1000)
        matched = self._mutasi(1000)
        matched.transaksi_belanja_id = transaction.id
        duplicate = models.MutasiKas(
            tanggal=matched.tanggal,
            deskripsi="TR TO REMITT SUPPLIER A",
            jenis=matched.jenis,
            jumlah=matched.jumlah,
            saldo=matched.saldo,
            waktu=matched.waktu,
            fingerprint="duplicate-fingerprint",
        )
        self.db.add(duplicate)
        self.db.commit()

        groups = find_duplicate_groups(self.db)

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["keep"].id, matched.id)
        self.assertEqual([row.id for row in groups[0]["rows"]], [matched.id, duplicate.id])

    def test_confirmed_recipient_alias_is_only_a_suggestion_not_an_auto_match(self):
        supplier = models.Supplier(kode="S-ALIAS", nama="Sri Hastuti (Alsaki)")
        self.db.add(supplier)
        self.db.flush()
        transaction = self._transaction("BLJ-1248", supplier.nama, 3430000)
        transaction.supplier_id = supplier.id
        mutasi = self._mutasi(3430000)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO SRI HASTUTI 123456789 CENAIDJA"
        self.db.commit()
        alias_suggestion = SimpleNamespace(
            supplier_id=supplier.id,
            confirmation_count=1,
            is_locked=False,
        )
        alias_confirmed = SimpleNamespace(
            supplier_id=supplier.id,
            confirmation_count=2,
            is_locked=False,
        )

        self.assertEqual(_extract_recipient_alias(mutasi.deskripsi), "SRI HASTUTI")
        self.assertEqual(
            _auto_match_pairs(
                [mutasi],
                [transaction],
                {"SRI HASTUTI": [alias_suggestion]},
            ),
            [],
        )
        self.assertEqual(
            _auto_match_pairs(
                [mutasi],
                [transaction],
                {"SRI HASTUTI": [alias_confirmed]},
            ),
            [],
        )

    def test_fingerprint_uses_statement_identity_not_description(self):
        first = {
            "tanggal": date(2026, 11, 1),
            "waktu": datetime(2026, 11, 1, 10, 0, 0),
            "jenis": "debit",
            "jumlah": Decimal("269500"),
            "saldo": Decimal("92290323"),
            "deskripsi": "TR TO REMITT",
        }
        expanded = {**first, "deskripsi": "TR TO REMITT OCTOmobile TO RISKA LIYA"}
        different_time = {**first, "waktu": datetime(2026, 11, 1, 10, 0, 1)}
        different_account = {**first, "rekening_key": "BANK-OTHER"}

        self.assertEqual(_fingerprint(first), _fingerprint(expanded))
        self.assertEqual(_fingerprint(first), _fingerprint(different_time))
        self.assertNotEqual(_fingerprint(first), _fingerprint(different_account))

    def test_import_report_and_reimport_deduplicate_by_identity(self):
        content = _workbook_bytes()

        async def preview_statement():
            return await preview_import_mutasi(
                UploadFile(filename="statement.xlsx", file=BytesIO(content)),
                "BANK-TEST",
                self.db,
                SimpleNamespace(id=1),
            )

        preview = asyncio.run(preview_statement())
        self.assertEqual(preview["baru"], 4)
        self.assertEqual(preview["duplikat"], 0)
        self.assertEqual(preview["gagal_dibaca"], 0)
        self.assertTrue(preview["dapat_diimpor"])
        self.assertEqual(self.db.query(models.MutasiKas).count(), 0)

        async def import_statement():
            return await import_mutasi(
                UploadFile(filename="statement.xlsx", file=BytesIO(content)),
                "BANK-TEST",
                preview["token"],
                self.db,
                SimpleNamespace(id=1),
            )

        first = asyncio.run(import_statement())
        second = asyncio.run(import_statement())

        self.assertEqual(first["diimpor"], 4)
        self.assertEqual(first["baris_digabung"], 0)
        self.assertEqual(first["total_debit"], 7155000.0)
        self.assertEqual(first["total_kredit"], 10000000.0)
        self.assertEqual(second["diimpor"], 0)
        self.assertEqual(second["duplikat_dilewati"], 4)
        self.assertEqual(self.db.query(models.MutasiKas).count(), 4)
        self.assertEqual(self.db.query(models.MutasiKasAuditLog).count(), 4)
        self.assertEqual(_import_preview_token(content, "BANK-TEST"), preview["token"])

    def test_import_preview_token_rejects_changed_file_or_account(self):
        content = _workbook_bytes()
        token = _import_preview_token(content, "BANK-TEST")

        with self.assertRaises(HTTPException):
            from routers.rekonsiliasi_kas import _verify_import_preview_token
            _verify_import_preview_token(token, content + b"changed", "BANK-TEST")
        with self.assertRaises(HTTPException):
            _verify_import_preview_token(token, content, "BANK-OTHER")

    def test_import_preview_withholds_rows_without_ending_balance_identity(self):
        classified = _classify_import_rows(
            self.db,
            [{
                "tanggal": date(2026, 11, 1),
                "jenis": "debit",
                "jumlah": Decimal("100"),
                "saldo": None,
                "deskripsi": "Transfer tanpa saldo akhir",
            }],
            "BANK-TEST",
        )

        self.assertEqual(classified["baru"], 0)
        self.assertEqual(classified["identitas_tidak_lengkap"], 1)
        self.assertEqual(classified["baris"][0]["status"], "identitas_tidak_lengkap")

    def test_rekening_key_migration_adds_indexed_nullable_column(self):
        engine = create_engine("sqlite:///:memory:")
        try:
            with engine.begin() as connection:
                connection.execute(text(
                    "CREATE TABLE mutasi_kas (id INTEGER PRIMARY KEY, fingerprint VARCHAR(64) NOT NULL)"
                ))
                migrate_mutasi_kas_rekening_key(connection)
                columns = {
                    column["name"]: column
                    for column in inspect(connection).get_columns("mutasi_kas")
                }
                indexes = {
                    index["name"] for index in inspect(connection).get_indexes("mutasi_kas")
                }
                self.assertIn("rekening_key", columns)
                self.assertTrue(columns["rekening_key"]["nullable"])
                self.assertIn("ix_mutasi_kas_rekening_key", indexes)
        finally:
            engine.dispose()

    def test_legacy_allocation_backfill_requires_preview_and_can_be_undone(self):
        first = self._transaction("BLJ/2026/12/5001", "Supplier A", 400)
        second = self._transaction("BLJ/2026/12/5002", "Supplier A", 600)
        first.status = models.BelanjaStatus.lunas
        second.status = models.BelanjaStatus.lunas
        mutasi = self._mutasi(1000)
        self.db.add_all([
            models.MutasiKasTransaksi(
                mutasi_kas_id=mutasi.id,
                transaksi_belanja_id=first.id,
                jumlah_dialokasikan=None,
            ),
            models.MutasiKasTransaksi(
                mutasi_kas_id=mutasi.id,
                transaksi_belanja_id=second.id,
                jumlah_dialokasikan=None,
            ),
        ])
        self.db.commit()

        preview = preview_legacy_allocations(self.db, SimpleNamespace(id=1))
        self.assertEqual(preview["suggested_count"], 2)
        self.assertEqual(
            {item["jumlah_dialokasikan"] for item in preview["items"]},
            {400.0, 600.0},
        )
        self.assertIsNone(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id)
            .first().jumlah_dialokasikan
        )

        result = apply_legacy_allocation_suggestions(
            {
                "items": [
                    {
                        "mutasi_kas_id": item["mutasi_kas_id"],
                        "transaksi_belanja_id": item["transaksi_belanja_id"],
                        "jumlah_dialokasikan": item["jumlah_dialokasikan"],
                    }
                    for item in preview["items"]
                ]
            },
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertEqual(result["updated"], 2)
        audit_id = result["audit_ids"][0]
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id)
            .count(),
            2,
        )
        undo_legacy_allocation_backfill(audit_id, self.db, SimpleNamespace(id=1))
        self.assertIsNone(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id, transaksi_belanja_id=first.id)
            .one().jumlah_dialokasikan
        )
        self.assertEqual(
            self.db.query(models.MutasiKasAuditLog)
            .filter_by(action="undo_allocation_backfill")
            .count(),
            1,
        )

    def test_legacy_allocation_preview_does_not_guess_repeated_transaction_links(self):
        transaction = self._transaction("BLJ/2026/12/5003", "Supplier A", 100)
        transaction.status = models.BelanjaStatus.lunas
        first_mutasi = self._mutasi(100)
        second_mutasi = self._mutasi(100)
        self.db.add_all([
            models.MutasiKasTransaksi(
                mutasi_kas_id=first_mutasi.id,
                transaksi_belanja_id=transaction.id,
                jumlah_dialokasikan=None,
            ),
            models.MutasiKasTransaksi(
                mutasi_kas_id=second_mutasi.id,
                transaksi_belanja_id=transaction.id,
                jumlah_dialokasikan=None,
            ),
        ])
        self.db.commit()

        preview = preview_legacy_allocations(self.db, SimpleNamespace(id=1))
        self.assertEqual(preview["suggested_count"], 0)
        self.assertEqual(
            {item["status"] for item in preview["items"]},
            {"perlu_tinjauan"},
        )

    def test_pending_note_transfers_accept_the_reconciliation_date_range(self):
        response = list_transfers_without_note(
            None,
            date(2026, 11, 1),
            date(2026, 11, 7),
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual(response["periode"], "2026-11-01..2026-11-07")
        self.assertEqual(response["items"], [])
        with self.assertRaises(HTTPException):
            list_transfers_without_note(
                None,
                date(2026, 11, 7),
                date(2026, 11, 1),
                self.db,
                SimpleNamespace(id=1),
            )

    def test_manual_match_rejects_allocation_above_blj_total(self):
        transaction = self._transaction("BLJ/2026/12/5004", "Supplier A", 100)
        mutasi = self._mutasi(120)

        with self.assertRaises(HTTPException) as error:
            self._match(mutasi, [transaction.id], {transaction.id: 101})

        self.assertIn("melebihi sisa belum dibayar", error.exception.detail)
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(transaksi_belanja_id=transaction.id)
            .count(),
            0,
        )

    def _match(self, mutasi, transaction_ids, allocations=None, note=""):
        payload = {"transaksi_belanja_ids": transaction_ids}
        if allocations is not None:
            payload = {
                "alokasi_transaksi": [
                    {
                        "transaksi_belanja_id": transaction_id,
                        "jumlah_dialokasikan": amount,
                    }
                    for transaction_id, amount in allocations.items()
                ],
                "catatan_selisih": note,
            }
        return cocokkan_mutasi(
            mutasi.id,
            payload,
            self.db,
            SimpleNamespace(id=1),
        )

    def test_one_transfer_can_match_multiple_same_supplier_transactions_with_difference(self):
        first = self._transaction("TRX-1", "Supplier A", 600)
        second = self._transaction("TRX-2", "Supplier A", 500)
        mutasi = self._mutasi(1000)

        result = self._match(
            mutasi,
            [first.id, second.id],
            {first.id: 600, second.id: 400},
        )

        self.assertEqual(len(result["transaksi_belanja"]), 2)
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id).count(),
            2,
        )
        links = self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id
        ).all()
        self.assertEqual(
            sum(link.jumlah_dialokasikan for link in links),
            Decimal("1000.00"),
        )

    def test_one_transaction_can_match_multiple_transfers(self):
        transaction = self._transaction("TRX-1", "Supplier A", 1000)
        first_mutasi = self._mutasi(600)
        second_mutasi = self._mutasi(400)

        self._match(first_mutasi, [transaction.id])
        pending_list = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            object(),
        )
        pending_transfer = next(item for item in pending_list if item["id"] == second_mutasi.id)
        self.assertEqual(pending_transfer["kandidat"][0]["sisa_belum_dibayar"], 400)
        self._match(second_mutasi, [transaction.id])

        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(transaksi_belanja_id=transaction.id).count(),
            2,
        )
        balance = _transaction_balance_map(self.db, [transaction])[transaction.id]
        self.assertEqual(balance["sisa_belum_dibayar"], 0)

    def test_partial_transfer_matching_uses_remaining_balance_for_difference(self):
        transaction = self._transaction("TRX-PARTIAL-PAYMENT", "Supplier A", 100000)
        first_mutasi = self._mutasi(50000)
        second_mutasi = self._mutasi(50000)

        self._match(
            first_mutasi,
            [transaction.id],
            {transaction.id: 50000},
            note="Pembayaran sebagian sesuai kesepakatan",
        )
        result = self._match(second_mutasi, [transaction.id])

        self.assertEqual(len(result["transaksi_belanja"]), 1)
        links = self.db.query(models.MutasiKasTransaksi).filter_by(
            transaksi_belanja_id=transaction.id
        ).all()
        self.assertEqual(
            sum(link.jumlah_dialokasikan for link in links),
            Decimal("100000.00"),
        )

    def test_any_manual_amount_difference_requires_a_note(self):
        transaction = self._transaction("TRX-PARTIAL", "Supplier A", 70001)
        mutasi = self._mutasi(50000)

        with self.assertRaises(HTTPException) as error:
            self._match(mutasi, [transaction.id], {transaction.id: 49999})
        self.assertEqual(error.exception.status_code, 400)
        self.assertIn("catatan", error.exception.detail.casefold())

        self._match(
            mutasi,
            [transaction.id],
            {transaction.id: 49999},
            note="Pembayaran kurang Rp1 sesuai kesepakatan",
        )
        link = self.db.query(models.MutasiKasTransaksi).one()
        self.assertEqual(link.jumlah_dialokasikan, Decimal("49999.00"))
        self.assertEqual(link.catatan_selisih, "Pembayaran kurang Rp1 sesuai kesepakatan")

    def test_suggestion_matches_invoice_buy_value_and_returns_item_level_bljs(self):
        po, supplier = self._po("Supplier Invoice")
        invoice = models.Invoice(
            nomor_invoice="INV-ITEM-SUGGESTION",
            po_id=po.id,
            dapur_id=po.dapur_id,
            tanggal_invoice=date(2026, 11, 5),
            subtotal=Decimal("1200"),
            total=Decimal("1200"),
            status=models.InvoiceStatus.unpaid,
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            nama_item="Garam (Tambahan)",
            qty=Decimal("1"),
            qty_realisasi=Decimal("1"),
            qty_po=Decimal("1"),
            harga_beli=Decimal("1000"),
            harga_jual=Decimal("1200"),
            subtotal=Decimal("1200"),
        ))
        mutasi = self._mutasi(1000)
        mutasi.tanggal = date(2026, 11, 7)
        mutasi.deskripsi = "TR TO RISKA LIYA OCTOmobile ops-reimburse"
        self.db.commit()

        result = get_reconciliation_suggestion(mutasi.id, self.db, object())

        self.assertEqual(result["status"], "COCOK_INVOICE_BLJ_BELUM_ADA")
        candidate = result["kandidat"][0]
        self.assertEqual(candidate["total_nilai_beli"], 1000)
        self.assertEqual(candidate["items"][0]["nilai_beli"], 1000)
        self.assertEqual(candidate["items"][0]["supplier_sumber"], "—")
        self.assertEqual(candidate["items"][0]["blj"], [])
        item_ids = [item["invoice_detail_id"] for item in candidate["items"]]
        actor = SimpleNamespace(id=1)

        match_mutation_invoice_items(
            mutasi.id,
            {"invoice_detail_ids": item_ids},
            self.db,
            actor,
        )
        matched = next(
            item for item in list_mutasi(
                date(2026, 11, 1),
                date(2026, 11, 10),
                None,
                self.db,
                object(),
            )
            if item["id"] == mutasi.id
        )
        self.assertEqual(matched["status_final"], "cocok_invoice")
        self.assertEqual(matched["invoice_item_matches"][0]["nilai_beli"], 1000)

        second_mutasi = self._mutasi(1000)
        second_mutasi.tanggal = date(2026, 11, 7)
        second_mutasi.deskripsi = mutasi.deskripsi
        self.db.commit()
        with self.assertRaises(HTTPException) as conflict:
            match_mutation_invoice_items(
                second_mutasi.id,
                {"invoice_detail_ids": item_ids},
                self.db,
                actor,
            )
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(conflict.exception.detail["conflicts"][0]["mutasi_id"], mutasi.id)

        lepas_cocokkan_mutasi(mutasi.id, self.db, actor)
        self.assertEqual(
            self.db.query(models.MutasiKasInvoiceItem)
            .filter_by(invoice_detail_id=item_ids[0]).count(),
            0,
        )

    def test_one_transfer_can_match_transactions_from_multiple_suppliers(self):
        first = self._transaction("TRX-1", "Supplier A", 600)
        second = self._transaction("TRX-2", "Supplier B", 500)
        mutasi = self._mutasi(1000)

        result = self._match(
            mutasi,
            [first.id, second.id],
            {first.id: 600, second.id: 400},
        )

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

    def test_listing_shows_same_day_exact_amount_transaction_as_match_candidate(self):
        transaction = self._transaction(
            "TRX-EXACT-SAME-DAY",
            "Supplier Tanpa Referensi",
            10000,
            date(2026, 11, 9),
        )
        self._mutasi(10000)

        results = list_mutasi(
            date(2026, 11, 9),
            date(2026, 11, 9),
            "belum_cocok",
            self.db,
            object(),
        )

        self.assertEqual(len(results), 1)
        self.assertEqual([candidate["id"] for candidate in results[0]["kandidat"]], [transaction.id])
        self.assertTrue(results[0]["kandidat"][0]["nominal_sama"])

    def test_candidate_search_honors_optional_date_bounds(self):
        in_window = self._transaction(
            "TRX-IN", "Supplier Dicari", 1250, date(2026, 11, 6)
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
            date(2026, 11, 6),
            date(2026, 11, 7),
        )

        self.assertEqual(
            {candidate["id"] for candidate in candidates},
            {
                in_window.id,
                self.db.query(models.TransaksiBelanja)
                .filter_by(nomor_transaksi="TRX-SAME-DAY").one().id,
            },
        )

    def test_po_search_finds_entered_supplier_beyond_default_candidate_limit(self):
        dapur = models.Dapur(kode="D-PO-SEARCH", nama="Dapur Pencarian")
        self.db.add(dapur)
        self.db.flush()
        for index in range(31):
            supplier = models.Supplier(
                kode=f"S-PO-SEARCH-{index}",
                nama="Sri Yatun" if index == 0 else f"Supplier {index:02d}",
            )
            self.db.add(supplier)
            self.db.flush()
            po = models.PurchaseOrder(
                nomor_po=f"PO-SEARCH-{index}",
                dapur_id=dapur.id,
                tanggal_po=date(2026, 11, 4),
                status=models.POStatus.approved,
            )
            self.db.add(po)
            self.db.flush()
            self.db.add(models.PODetail(
                po_id=po.id,
                supplier_id=supplier.id,
                nama_item_raw="Bumbu",
                qty=Decimal("1"),
                satuan="kg",
                harga_satuan=Decimal("1000"),
            ))
        target_supplier = models.Supplier(
            kode="S-PO-SEARCH-TARGET",
            nama="H Zaenal",
        )
        self.db.add(target_supplier)
        self.db.flush()
        target_po = models.PurchaseOrder(
            nomor_po="PO-SEARCH-TARGET",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 11, 4),
            status=models.POStatus.approved,
        )
        self.db.add(target_po)
        self.db.flush()
        self.db.add(models.PODetail(
            po_id=target_po.id,
            supplier_id=target_supplier.id,
            nama_item_raw="Bumbu",
            qty=Decimal("1"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
        ))
        mutasi = self._mutasi(1000)
        mutasi.tanggal = date(2026, 11, 6)
        mutasi.deskripsi = "Transfer Sri Yatun"
        self.db.commit()

        candidates = cari_kandidat_po(
            mutasi.id,
            "H Zaenal",
            self.db,
            object(),
        )

        self.assertEqual(
            [(candidate["po_id"], candidate["supplier_nama"]) for candidate in candidates],
            [(target_po.id, "H Zaenal")],
        )

    def test_invoice_search_returns_selected_supplier_in_same_week(self):
        po, supplier = self._po(
            "H Zaenal",
            purchase_date=date(2026, 11, 4),
        )
        invoice = models.Invoice(
            nomor_invoice="INV-TEST-SUPPLIER",
            po_id=po.id,
            tanggal_invoice=date(2026, 11, 5),
            subtotal=Decimal("2500"),
            total=Decimal("2500"),
            status=models.InvoiceStatus.unpaid,
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            po_detail_id=po.details[0].id,
            supplier_id=supplier.id,
            nama_item="Galon Aqua",
            qty=Decimal("1"),
            harga_beli=Decimal("2500"),
            subtotal=Decimal("2500"),
        ))
        mutasi = self._mutasi(2500)
        mutasi.tanggal = date(2026, 11, 6)
        self.db.commit()

        candidates = cari_kandidat_invoice(
            mutasi.id,
            "H Zaenal",
            self.db,
            object(),
        )

        self.assertEqual(
            [(candidate["invoice_id"], candidate["supplier_nama"]) for candidate in candidates],
            [(invoice.id, "H Zaenal")],
        )

    def test_manual_match_allows_explicit_purchase_outside_payment_week(self):
        too_old = self._transaction(
            "TRX-OLD", "Supplier A", 1000, date(2026, 10, 1)
        )
        mutasi = self._mutasi(1000)
        mutasi.tanggal = date(2026, 11, 7)
        self.db.commit()

        self._match(mutasi, [too_old.id])
        self.assertEqual(
            self.db.query(models.MutasiKasTransaksi)
            .filter_by(mutasi_kas_id=mutasi.id).count(),
            1,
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

    def test_po_match_reuses_existing_confirmed_purchase_transaction(self):
        po, supplier = self._po("Supplier Aqua")
        transaction, debt = self._po_estimate(po, supplier)
        transaction.receipt_status = "confirmed"
        transaction.receipt_confirmed_at = datetime(2026, 11, 8, 10, 0)
        transaction.receipt_finalized_at = datetime(2026, 11, 8, 10, 0)
        mutasi = self._mutasi(25000)
        self.db.commit()

        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual(result["transaksi_dikonfirmasi"][0]["id"], transaction.id)
        self.db.refresh(debt)
        self.assertEqual(debt.jumlah_terbayar, Decimal("25000.00"))
        self.assertEqual(debt.sisa, Decimal("35000.00"))
        self.assertEqual(self.db.query(models.POSupplierReceipt).count(), 0)
        self.assertEqual(self.db.query(models.MutasiKasPO).count(), 1)
        self.assertEqual(self.db.query(models.MutasiKasTransaksi).count(), 1)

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

    def test_po_reconciliation_accepts_receipt_for_past_po(self):
        po, supplier = self._po(
            "Supplier Aqua",
            date(2026, 11, 10),
        )
        transaction, _ = self._po_estimate(po, supplier)
        mutasi = self._mutasi(60000)

        result = cocokkan_mutasi_po(
            mutasi.id,
            {"pos": [{"po_id": po.id, "supplier_id": supplier.id}]},
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual(result["transaksi_dikonfirmasi"][0]["id"], transaction.id)
        self.assertEqual(self.db.query(models.MutasiKasPO).count(), 1)

    def test_nonpurchase_classification_resolves_followup_and_is_audited(self):
        mutasi = self._mutasi(1200)
        user = SimpleNamespace(id=1)

        result = classify_non_purchase(
            mutasi.id,
            {"kategori": "biaya_bank", "catatan": "Biaya administrasi bank."},
            self.db,
            user,
        )

        self.assertIn("diklasifikasikan", result["message"])
        listed = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            user,
        )
        self.assertEqual(listed[0]["status_final"], "non_pembelian")
        self.assertEqual(listed[0]["non_pembelian_label"], "Biaya bank")
        self.assertIsNone(listed[0]["alasan_tindak_lanjut"])
        self.assertEqual(len(list_reconciliation_audit(None, 100, self.db, user)), 1)

    def test_classification_rule_only_suggests_and_does_not_classify(self):
        mutasi = self._mutasi(1200)
        mutasi.deskripsi = "BIAYA ADMIN TRANSFER TO TOKO"
        self.db.commit()

        create_classification_rule(
            {"keyword": "biaya admin", "kategori": "biaya_bank"},
            self.db,
            SimpleNamespace(id=1),
        )

        listed = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertEqual(listed[0]["status_final"], "perlu_tindak_lanjut")
        self.assertEqual(
            listed[0]["saran_klasifikasi"],
            {"kategori": "biaya_bank", "keyword": "biaya admin"},
        )

    def test_supplier_alias_ranks_po_candidates(self):
        po, supplier = self._po("Supplier Air")
        mutasi = self._mutasi(60000)
        mutasi.deskripsi = "TRANSFER TO TOKO AIR UTAMA"
        self.db.add(models.MutasiKasSupplierAlias(
            alias="TOKO AIR UTAMA",
            alias_normalized=_normalize_supplier_alias("TOKO AIR UTAMA"),
            supplier_id=supplier.id,
            source="manual",
            confirmation_count=0,
            is_locked=True,
        ))
        self.db.commit()

        listed = list_mutasi(
            date(2026, 11, 8),
            date(2026, 11, 14),
            None,
            self.db,
            SimpleNamespace(id=1),
        )

        candidate = next(item for item in listed[0]["po_kandidat"] if item["po_id"] == po.id)
        self.assertTrue(candidate["penerima_cocok"])
        self.assertTrue(candidate["alias_terkonfirmasi"])
        self.assertEqual(candidate["alias_penerima"], "TOKO AIR UTAMA")

    def test_recipient_parser_removes_transfer_and_account_references(self):
        self.assertEqual(
            _extract_recipient_alias(
                "TR TO REMITT OCTOmobile TO SRI YATUN TRF000068410 BNINIDJA"
            ),
            "SRI YATUN",
        )
        self.assertEqual(
            _extract_recipient_alias(
                "TR TO REMITT OCTOmobile TO SRI YATUN 001454821237"
            ),
            "SRI YATUN",
        )
        self.assertEqual(
            _extract_recipient_alias("SRI YATUN TRF000068410"),
            "SRI YATUN",
        )
        self.assertEqual(
            _extract_bank_key(
                "TR TO REMITT OCTOmobile TO SRI YATUN BNINIDJA"
            ),
            "BNINIDJA",
        )

    def test_memory_suggests_h_zaenal_for_sri_yatun_transfer_without_matching(self):
        supplier = models.Supplier(kode="SUP-SRI-YATUN", nama="H.Zaenal")
        self.db.add(supplier)
        self.db.flush()
        transaction = self._transaction(
            "BLJ/2026/11/1229", supplier.nama, 1229000, date(2026, 11, 8)
        )
        transaction.supplier_id = supplier.id
        mutation = self._mutasi(1229000)
        mutation.deskripsi = (
            "TR TO REMITT OCTOmobile TO SRI YATUN "
            "TRF000068410 BNINIDJA BANGODUA"
        )
        self.db.add(models.MutasiKasSupplierAlias(
            alias="SRI YATUN",
            alias_normalized=_normalize_supplier_alias("SRI YATUN"),
            supplier_id=supplier.id,
            bank_key="BNINIDJA",
            memory_kind="recipient",
            source="history",
            confirmation_count=12,
            is_locked=False,
            is_active=True,
        ))
        self.db.commit()

        listed = list_mutasi(
            date(2026, 11, 1),
            date(2026, 11, 14),
            None,
            self.db,
            SimpleNamespace(id=1),
        )
        listed_mutation = next(item for item in listed if item["id"] == mutation.id)
        self.assertEqual(listed_mutation["penerima_bank"], "SRI YATUN")
        self.assertEqual(
            listed_mutation["supplier_saran_memori"][0]["supplier_nama"],
            "H.Zaenal",
        )
        self.assertEqual(
            listed_mutation["supplier_saran_memori"][0]["confirmation_count"],
            12,
        )
        self.assertTrue(
            any(candidate["id"] == transaction.id for candidate in listed_mutation["kandidat"])
        )
        self.assertIsNone(listed_mutation["transaksi_belanja"])

    def test_supplier_memory_alone_never_triggers_automatic_matching(self):
        transaction = self._transaction(
            "BLJ-MEMORY-ONLY", "H.Zaenal", 1229000, date(2026, 11, 8)
        )
        mutation = self._mutasi(1229000)
        mutation.deskripsi = "TR TO REMITT TO SRI YATUN TRF000068410"
        alias = models.MutasiKasSupplierAlias(
            alias="SRI YATUN",
            alias_normalized=_normalize_supplier_alias("SRI YATUN"),
            supplier_id=1,
            memory_kind="recipient",
            confirmation_count=12,
            is_locked=True,
        )

        self.assertEqual(
            _auto_match_pairs(
                [mutation],
                [transaction],
                supplier_aliases={"SRI YATUN": [alias]},
            ),
            [],
        )

    def test_history_memory_preview_requires_explicit_activation(self):
        supplier = models.Supplier(kode="SUP-HISTORY-MEM", nama="H.Zaenal")
        self.db.add(supplier)
        self.db.flush()
        transaction = self._transaction(
            "BLJ-HISTORY-MEM", supplier.nama, 1229000, date(2026, 11, 8)
        )
        transaction.supplier_id = supplier.id
        mutation = self._mutasi(1229000)
        mutation.deskripsi = (
            "TR TO REMITT TO SRI YATUN TRF000068410 BNINIDJA"
        )
        self.db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=mutation.id,
            transaksi_belanja_id=transaction.id,
            jumlah_dialokasikan=Decimal("1229000"),
        ))
        self.db.commit()

        preview = preview_supplier_alias_history(
            self.db, SimpleNamespace(id=1)
        )
        proposal = next(item for item in preview["items"] if item["alias"] == "SRI YATUN")
        self.assertEqual(proposal["confirmation_count"], 1)
        self.assertEqual(self.db.query(models.MutasiKasSupplierAlias).count(), 0)

        activated = activate_supplier_alias_history(
            {"keys": [proposal["key"]]},
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertEqual(activated["activated"], 1)
        memory = self.db.query(models.MutasiKasSupplierAlias).one()
        self.assertTrue(memory.is_active)
        self.assertEqual(memory.bank_key, "BNINIDJA")
        self.assertEqual(memory.created_by, 1)

    def test_context_memory_terms_are_reviewed_then_used_as_supplier_suggestions(self):
        supplier = models.Supplier(kode="SUP-CONTEXT-MEM", nama="H.Zaenal")
        dapur = models.Dapur(kode="DAP-BANGODUA-MEM", nama="Dapur Bangodua")
        item = models.MasterItem(
            kode_item="ITEM-BUMBU-MEM", nama_item="Bumbu", satuan="kg"
        )
        self.db.add_all([supplier, dapur, item])
        self.db.flush()
        transaction = self._transaction(
            "BLJ-CONTEXT-MEM", supplier.nama, 1229000, date(2026, 11, 8)
        )
        transaction.supplier_id = supplier.id
        mutation = self._mutasi(1229000)
        mutation.deskripsi = (
            "TR TO REMITT TO SRI YATUN TRF000068410 "
            "OPSGASTORCHBANGODUA29 BUMBU BNINIDJA"
        )
        self.db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=mutation.id,
            transaksi_belanja_id=transaction.id,
            jumlah_dialokasikan=Decimal("1229000"),
        ))
        self.db.commit()

        preview = preview_supplier_context_history(
            self.db, SimpleNamespace(id=1)
        )
        location = next(item for item in preview["items"] if item["alias"] == "BANGODUA")
        self.assertEqual(location["suggested_kind"], "location")
        item_memory = next(item for item in preview["items"] if item["alias"] == "BUMBU")
        self.assertEqual(item_memory["suggested_kind"], "item")
        po_day = next(item for item in preview["items"] if item["alias"] == "29")
        self.assertEqual(po_day["suggested_kind"], "po_day")
        activated = activate_supplier_context_history(
            {
                "memories": [{
                    "key": location["key"],
                    "memory_kind": "location",
                    "meaning": "Lokasi Bangodua",
                }],
            },
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertEqual(activated["activated"], 1)
        listed = list_mutasi(
            date(2026, 11, 1),
            date(2026, 11, 14),
            None,
            self.db,
            SimpleNamespace(id=1),
        )
        result = next(item for item in listed if item["id"] == mutation.id)
        suggestion = next(
            item for item in result["supplier_saran_memori"]
            if item["supplier_id"] == supplier.id
        )
        self.assertEqual(suggestion["supplier_nama"], "H.Zaenal")
        self.assertEqual(suggestion["konteks"][0]["arti"], "Lokasi Bangodua")

    def test_old_recipient_reparse_preview_apply_and_undo_are_audited(self):
        mutation = self._mutasi(1229000)
        mutation.deskripsi = (
            "TR TO REMITT OCTOmobile TO SRI YATUN "
            "TRF000068410 BNINIDJA"
        )
        self.db.commit()
        user = SimpleNamespace(id=1)

        preview = preview_recipient_reparse(
            date(2026, 11, 1), date(2026, 11, 14), self.db, user
        )
        preview_row = next(item for item in preview["items"] if item["mutasi_id"] == mutation.id)
        self.assertEqual(preview_row["penerima_baru"], "SRI YATUN")
        self.assertTrue(preview_row["berubah"])

        result = apply_recipient_reparse(
            {"mutasi_ids": [mutation.id]}, self.db, user
        )
        self.assertEqual(mutation.penerima_bank, "SRI YATUN")
        self.assertEqual(mutation.bank_tujuan_key, "BNINIDJA")
        self.assertEqual(
            self.db.query(models.MutasiKasAuditLog).filter_by(
                action="refresh_recipient_parse"
            ).count(),
            1,
        )
        undo_recipient_reparse(
            {"audit_ids": result["audit_ids"]}, self.db, user
        )
        self.assertIsNone(mutation.penerima_bank)
        self.assertIsNone(mutation.bank_tujuan_key)
        self.assertEqual(
            self.db.query(models.MutasiKasAuditLog).filter_by(
                action="undo_recipient_parse"
            ).count(),
            1,
        )

    def test_certain_match_respects_tolerance_and_can_be_undone(self):
        transaction = self._transaction(
            "BLJ-CERTAIN", "SRI YATUN", 2284000, date(2026, 11, 8)
        )
        mutasi = self._mutasi(2284009)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO SRI YATUN TRF123456"
        self.db.commit()

        self.assertEqual(
            _find_certain_matches(
                self.db, date(2026, 11, 1), date(2026, 11, 14), Decimal(8)
            ),
            [],
        )
        preview = _find_certain_matches(
            self.db, date(2026, 11, 1), date(2026, 11, 14), Decimal(10)
        )
        self.assertEqual(len(preview), 1)
        self.assertEqual(preview[0]["transaksi_id"], transaction.id)
        self.assertEqual(preview[0]["selisih"], 9)

        result = confirm_certain_matches(
            {
                "tanggal_mulai": "2026-11-01",
                "tanggal_selesai": "2026-11-14",
                "toleransi_rupiah": 10,
                "mutasi_ids": [mutasi.id],
            },
            self.db,
            SimpleNamespace(id=1),
        )
        link = self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction.id,
        ).one()
        self.assertEqual(Decimal(str(link.jumlah_dialokasikan)), Decimal("2284000.00"))

        undo_certain_matches(
            {"audit_ids": result["audit_ids"]},
            self.db,
            SimpleNamespace(id=1),
        )
        self.assertIsNone(self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction.id,
        ).first())
        self.assertEqual(
            self.db.query(models.MutasiKasAuditLog).filter_by(
                action="undo_confirm_certain"
            ).count(),
            1,
        )

    def test_certain_match_skips_multiple_candidates_for_same_recipient(self):
        self._transaction("BLJ-CERTAIN-A", "SRI YATUN", 1000)
        self._transaction("BLJ-CERTAIN-B", "SRI YATUN", 1000)
        mutasi = self._mutasi(1000)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO SRI YATUN TRF123456"
        self.db.commit()

        self.assertEqual(
            _find_certain_matches(
                self.db, date(2026, 11, 1), date(2026, 11, 14), Decimal(0)
            ),
            [],
        )

    def test_certain_match_undo_rejects_changed_allocation(self):
        transaction = self._transaction(
            "BLJ-CERTAIN-UNDO", "SRI YATUN", 1000, date(2026, 11, 8)
        )
        mutasi = self._mutasi(1000)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO SRI YATUN TRF123456"
        self.db.commit()
        confirmed = confirm_certain_matches(
            {
                "tanggal_mulai": "2026-11-01",
                "tanggal_selesai": "2026-11-14",
                "toleransi_rupiah": 0,
                "mutasi_ids": [mutasi.id],
            },
            self.db,
            SimpleNamespace(id=1),
        )
        link = self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction.id,
        ).one()
        link.jumlah_dialokasikan = Decimal("999.00")
        self.db.commit()

        with self.assertRaises(HTTPException) as error:
            undo_certain_matches(
                {"audit_ids": confirmed["audit_ids"]},
                self.db,
                SimpleNamespace(id=1),
            )
        self.assertEqual(error.exception.status_code, 409)
        self.assertIsNotNone(self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction.id,
        ).first())

    def test_unmatched_transactions_reports_only_open_balances(self):
        open_transaction = self._transaction(
            "TRX-OPEN",
            "Supplier A",
            30000,
            date(2026, 11, 9),
        )
        paid_transaction = self._transaction(
            "TRX-PAID",
            "Supplier B",
            20000,
            date(2026, 11, 8),
        )
        payment = self._mutasi(20000)
        self.db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=payment.id,
            transaksi_belanja_id=paid_transaction.id,
            jumlah_dialokasikan=Decimal("20000"),
        ))
        self.db.commit()

        results = list_unmatched_transactions(
            date(2026, 11, 8),
            date(2026, 11, 14),
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual([item["id"] for item in results], [open_transaction.id])
        self.assertEqual(results[0]["sisa_belum_dibayar"], 30000)

    def test_exact_amount_combinations_use_open_balances_and_relevant_candidates(self):
        candidates = [
            {
                "id": 11,
                "sisa_belum_dibayar": 60,
                "penerima_cocok": True,
            },
            {
                "id": 12,
                "sisa_belum_dibayar": 40,
                "nomor_referensi_cocok": True,
            },
            {
                "id": 13,
                "sisa_belum_dibayar": 100,
                "kemiripan_nama": 20,
            },
        ]

        self.assertEqual(
            _exact_amount_combinations(candidates, Decimal("100.00")),
            [[11, 12]],
        )

    def test_fully_paid_transactions_are_not_suggested_or_matched(self):
        supplier = models.Supplier(kode="FANDI", nama="Fandi Sumantri")
        self.db.add(supplier)
        self.db.flush()
        first = self._transaction(
            "BLJ/2026/12/2313",
            "Fandi Sumantri",
            8220000,
            date(2026, 12, 10),
        )
        second = self._transaction(
            "BLJ/2026/12/2300",
            "Fandi Sumantri",
            1452000,
            date(2026, 12, 10),
        )
        first.status = models.BelanjaStatus.lunas
        second.status = models.BelanjaStatus.lunas
        first.supplier_id = supplier.id
        second.supplier_id = supplier.id
        self.db.flush()
        first_debt = models.HutangSupplier(
            nomor_hutang="HT-PAID-1",
            supplier_id=supplier.id,
            tanggal=date(2026, 12, 10),
            jumlah=Decimal("8220000"),
            jumlah_terbayar=Decimal("8220000"),
            sisa=Decimal("0"),
            status=models.HutangStatus.lunas,
        )
        second_debt = models.HutangSupplier(
            nomor_hutang="HT-PAID-2",
            supplier_id=supplier.id,
            tanggal=date(2026, 12, 10),
            jumlah=Decimal("1452000"),
            jumlah_terbayar=Decimal("1452000"),
            sisa=Decimal("0"),
            status=models.HutangStatus.lunas,
        )
        self.db.add_all([first_debt, second_debt])
        self.db.flush()
        first.hutang_id = first_debt.id
        second.hutang_id = second_debt.id
        mutasi = self._mutasi(9672000)
        mutasi.tanggal = date(2026, 12, 12)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO FANDY SUMANTRI"
        self.db.commit()

        listed = list_mutasi(
            date(2026, 12, 6),
            date(2026, 12, 13),
            None,
            self.db,
            SimpleNamespace(id=1),
        )
        suggestion = next(item for item in listed if item["id"] == mutasi.id)

        candidates = {item["id"]: item for item in suggestion["kandidat"]}
        self.assertNotIn(first.id, candidates)
        self.assertNotIn(second.id, candidates)
        self.assertEqual(suggestion["kombinasi_nominal_pas"], [])
        with self.assertRaises(HTTPException) as error:
            self._match(
                mutasi,
                [first.id, second.id],
                {first.id: 8220000, second.id: 1452000},
            )
        self.assertIn("melebihi sisa belum dibayar", error.exception.detail)
        self.assertEqual(self.db.query(models.MutasiKasTransaksi).count(), 0)

    def test_audit_suggestion_excludes_paid_supplier_transaction_combination(self):
        supplier = models.Supplier(kode="FANDI", nama="Fandi Sumantri")
        self.db.add(supplier)
        self.db.flush()
        first = self._transaction(
            "BLJ/2026/12/2313",
            "Fandi Sumantri",
            8220000,
            date(2026, 12, 10),
        )
        second = self._transaction(
            "BLJ/2026/12/2300",
            "Fandi Sumantri",
            1452000,
            date(2026, 12, 10),
        )
        first.supplier_id = supplier.id
        second.supplier_id = supplier.id
        first.status = models.BelanjaStatus.lunas
        second.status = models.BelanjaStatus.lunas
        mutasi = self._mutasi(9672000)
        mutasi.tanggal = date(2026, 12, 12)
        mutasi.deskripsi = (
            "TR TO REMITT OCTOmobile TO FANDY SUMANTRI "
            "TRF000173613 BRINIDJA bbrotikejubangoduab210"
        )
        self.db.commit()

        suggestion = suggest_reconciliation(self.db, mutasi)

        self.assertNotEqual(suggestion["status"], "COCOK_BLJ_GABUNGAN")
        self.assertEqual(suggestion["kandidat"], [])

    def test_supplier_search_hides_paid_transactions_from_manual_selection(self):
        supplier = models.Supplier(kode="FANDI", nama="Fandi Sumantri")
        self.db.add(supplier)
        self.db.flush()
        first = self._transaction(
            "BLJ/2026/12/2313",
            "Fandi Sumantri",
            8220000,
            date(2026, 12, 10),
        )
        second = self._transaction(
            "BLJ/2026/12/2300",
            "Fandi Sumantri",
            1452000,
            date(2026, 12, 10),
        )
        first.supplier_id = supplier.id
        second.supplier_id = supplier.id
        first.status = models.BelanjaStatus.lunas
        second.status = models.BelanjaStatus.lunas
        mutasi = self._mutasi(9672000)
        mutasi.tanggal = date(2026, 12, 12)
        mutasi.deskripsi = "TR TO REMITT OCTOmobile TO FANDY SUMANTRI"
        self.db.commit()

        candidates = cari_kandidat_transaksi(
            mutasi.id,
            "Fandi Sumantri",
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual(candidates, [])

    def test_exact_amount_combinations_prune_states_without_losing_them(self):
        candidates = [
            {"id": 1, "sisa_belum_dibayar": 1, "penerima_cocok": True},
            {"id": 2, "sisa_belum_dibayar": 2, "penerima_cocok": True},
            {"id": 3, "sisa_belum_dibayar": 3, "penerima_cocok": True},
        ]

        self.assertEqual(
            _exact_amount_combinations(
                candidates,
                Decimal("6.00"),
                max_states=2,
            ),
            [[1, 2, 3]],
        )


if __name__ == "__main__":
    unittest.main()
