import asyncio
from io import BytesIO
import unittest
from datetime import date
from decimal import Decimal
from unittest.mock import patch

from fastapi import HTTPException
from fastapi import UploadFile
from openpyxl import Workbook
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import Base
from routers.supplier import (
    _merge_supplier_records,
    _supplier_merge_integrity_detail,
    create_supplier,
    import_supplier_excel,
    merge_duplicate_suppliers,
    merge_supplier,
    merge_supplier_group,
    update_supplier,
)


class SupplierMergeTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

        self.dapur = models.Dapur(kode="D-MERGE", nama="Dapur Merge")
        self.source = models.Supplier(kode="SUP-MERGE-S", nama="CV Supplier Lama")
        self.target = models.Supplier(kode="SUP-MERGE-T", nama="Supplier Utama")
        self.item = models.MasterItem(
            kode_item="ITEM-MERGE",
            nama_item="Beras",
            satuan="kg",
        )
        self.db.add_all([self.dapur, self.source, self.target, self.item])
        self.db.flush()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def test_create_supplier_reuses_normalized_name_and_reactivates_existing_record(self):
        self.target.is_active = False
        self.db.commit()

        result = create_supplier(
            schemas.SupplierCreate(nama=" supplier-utama "),
            self.db,
            None,
        )

        self.assertEqual(result.id, self.target.id)
        self.assertTrue(result.is_active)
        self.assertEqual(self.db.query(models.Supplier).count(), 2)

    def test_update_supplier_rejects_normalized_duplicate_name(self):
        with self.assertRaises(HTTPException) as error:
            update_supplier(
                self.target.id,
                schemas.SupplierUpdate(nama="cv-supplier_lama"),
                self.db,
                None,
            )

        self.assertEqual(error.exception.status_code, 409)

    def test_supplier_import_skips_normalized_duplicates_in_same_file(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(["Nama Supplier"])
        worksheet.append(["Toko Beras"])
        worksheet.append([" toko-beras "])
        content = BytesIO()
        workbook.save(content)
        content.seek(0)
        upload = UploadFile(filename="supplier.xlsx", file=content)

        result = asyncio.run(import_supplier_excel(upload, self.db, None))

        self.assertEqual(result["ditambahkan"], 1)
        self.assertEqual(result["dilewati"], 1)
        self.assertEqual(
            self.db.query(models.Supplier).filter_by(nama="Toko Beras").count(),
            1,
        )

    def test_merge_moves_references_and_keeps_canonical_mapping(self):
        self.db.add_all([
            models.DapurItemSupplier(
                dapur_id=self.dapur.id,
                item_id=self.item.id,
                supplier_id=self.source.id,
            ),
        ])
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-1",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        po_detail = models.PODetail(
            po_id=po.id,
            supplier_id=self.source.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("1"),
            harga_satuan=Decimal("1000"),
        )
        self.db.add(po_detail)
        self.db.commit()

        result = merge_supplier(
            self.source.id,
            schemas.SupplierMergeRequest(target_supplier_id=self.target.id),
            self.db,
            None,
        )

        self.assertEqual(result["target_supplier_id"], self.target.id)
        self.assertFalse(self.db.get(models.Supplier, self.source.id).is_active)
        self.assertEqual(
            self.db.query(models.PODetail).one().supplier_id,
            self.target.id,
        )
        mappings = self.db.query(models.DapurItemSupplier).all()
        self.assertEqual(len(mappings), 1)
        self.assertEqual(mappings[0].supplier_id, self.target.id)

    def test_merge_preserves_existing_mapping_when_legacy_duplicate_exists(self):
        self.db.commit()
        self.db.execute(text("DROP TABLE dapur_item_supplier"))
        self.db.execute(text(
            "CREATE TABLE dapur_item_supplier ("
            "id INTEGER PRIMARY KEY, "
            "dapur_id INTEGER NOT NULL REFERENCES dapur(id), "
            "item_id INTEGER NOT NULL REFERENCES master_item(id), "
            "supplier_id INTEGER NOT NULL REFERENCES supplier(id), "
            "updated_by INTEGER NULL, updated_at DATETIME NULL)"
        ))
        other_supplier = models.Supplier(
            kode="SUP-MERGE-OTHER",
            nama="Supplier lain",
        )
        self.db.add(other_supplier)
        self.db.flush()
        self.db.add_all([
            models.DapurItemSupplier(
                dapur_id=self.dapur.id,
                item_id=self.item.id,
                supplier_id=self.source.id,
            ),
            models.DapurItemSupplier(
                dapur_id=self.dapur.id,
                item_id=self.item.id,
                supplier_id=other_supplier.id,
            ),
        ])
        self.db.commit()

        result = merge_supplier(
            self.source.id,
            schemas.SupplierMergeRequest(target_supplier_id=self.target.id),
            self.db,
            None,
        )

        self.assertEqual(result["target_supplier_id"], self.target.id)
        mappings = self.db.query(models.DapurItemSupplier).all()
        self.assertEqual(len(mappings), 1)
        self.assertEqual(mappings[0].supplier_id, other_supplier.id)

    def test_merge_combines_duplicate_po_transactions_and_debts(self):
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-COLLISION",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        target_debt = models.HutangSupplier(
            nomor_hutang="HUT-MERGE-T",
            supplier_id=self.target.id,
            po_id=po.id,
            tanggal=date(2026, 1, 1),
            jumlah=Decimal("100"),
            jumlah_terbayar=Decimal("0"),
            sisa=Decimal("100"),
        )
        source_debt = models.HutangSupplier(
            nomor_hutang="HUT-MERGE-S",
            supplier_id=self.source.id,
            po_id=po.id,
            tanggal=date(2026, 1, 1),
            jumlah=Decimal("200"),
            jumlah_terbayar=Decimal("50"),
            sisa=Decimal("150"),
            status=models.HutangStatus.sebagian,
        )
        self.db.add_all([target_debt, source_debt])
        self.db.flush()
        target_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MERGE-T",
            tanggal_belanja=date(2026, 1, 1),
            supplier_id=self.target.id,
            total=Decimal("100"),
            status=models.BelanjaStatus.draft,
            hutang_id=target_debt.id,
            auto_po_id=po.id,
            receipt_status="pending",
        )
        source_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MERGE-S",
            tanggal_belanja=date(2026, 1, 2),
            supplier_id=self.source.id,
            total=Decimal("200"),
            status=models.BelanjaStatus.sebagian,
            hutang_id=source_debt.id,
            auto_po_id=po.id,
            receipt_status="partial",
        )
        self.db.add_all([target_transaction, source_transaction])
        self.db.flush()
        direct_cash = models.MutasiKas(
            tanggal=date(2026, 1, 2),
            deskripsi="Pembayaran langsung",
            jumlah=Decimal("50"),
            fingerprint="cash-merge-direct",
            transaksi_belanja_id=source_transaction.id,
        )
        shared_cash = models.MutasiKas(
            tanggal=date(2026, 1, 3),
            deskripsi="Pembayaran gabungan",
            jumlah=Decimal("75"),
            fingerprint="cash-merge-shared",
        )
        self.db.add_all([direct_cash, shared_cash])
        self.db.flush()
        self.db.add_all([
            models.TransaksiBelanjDetail(
                transaksi_id=target_transaction.id,
                nama_item="Beras",
                qty_beli=Decimal("1"),
                harga_satuan=Decimal("100"),
                subtotal=Decimal("100"),
            ),
            models.TransaksiBelanjDetail(
                transaksi_id=source_transaction.id,
                nama_item="Gula",
                qty_beli=Decimal("2"),
                harga_satuan=Decimal("100"),
                subtotal=Decimal("200"),
            ),
            models.PembayaranHutang(
                hutang_id=source_debt.id,
                tanggal_bayar=date(2026, 1, 3),
                jumlah_bayar=Decimal("50"),
            ),
            models.POSupplierReceipt(
                transaksi_id=source_transaction.id,
                po_id=po.id,
                supplier_id=self.source.id,
                nomor_nota="NOTA-MERGE",
                tanggal_nota=date(2026, 1, 2),
                is_final=False,
            ),
            models.MutasiKasTransaksi(
                mutasi_kas_id=shared_cash.id,
                transaksi_belanja_id=source_transaction.id,
            ),
            models.MutasiKasTransaksi(
                mutasi_kas_id=shared_cash.id,
                transaksi_belanja_id=target_transaction.id,
            ),
        ])
        self.db.commit()

        merge_supplier_group(
            schemas.SupplierMergeGroupRequest(
                source_supplier_ids=[self.source.id],
                target_supplier_id=self.target.id,
            ),
            self.db,
            None,
        )

        transactions = self.db.query(models.TransaksiBelanja).all()
        self.assertEqual(len(transactions), 1)
        transaction = transactions[0]
        self.assertEqual(transaction.supplier_id, self.target.id)
        self.assertEqual(transaction.total, Decimal("300.00"))
        self.assertEqual(transaction.status, models.BelanjaStatus.sebagian)
        self.assertEqual(
            self.db.query(models.TransaksiBelanjDetail)
            .filter(models.TransaksiBelanjDetail.transaksi_id == transaction.id)
            .count(),
            2,
        )
        debt = self.db.query(models.HutangSupplier).one()
        self.assertEqual(debt.supplier_id, self.target.id)
        self.assertEqual(debt.jumlah, Decimal("300.00"))
        self.assertEqual(debt.jumlah_terbayar, Decimal("50.00"))
        self.assertEqual(debt.sisa, Decimal("250.00"))
        payment = self.db.query(models.PembayaranHutang).one()
        self.assertEqual(payment.hutang_id, debt.id)
        receipt = self.db.query(models.POSupplierReceipt).one()
        self.assertEqual(receipt.transaksi_id, transaction.id)
        self.assertEqual(receipt.supplier_id, self.target.id)
        self.assertEqual(direct_cash.transaksi_belanja_id, transaction.id)
        cash_links = self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=shared_cash.id
        ).all()
        self.assertEqual(len(cash_links), 1)
        self.assertEqual(cash_links[0].transaksi_belanja_id, transaction.id)

    def test_merge_moves_non_po_transactions_without_reassigning_merged_po_rows(self):
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-EXPLICIT",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        target_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MERGE-EXPLICIT-T",
            tanggal_belanja=date(2026, 1, 1),
            supplier_id=self.target.id,
            total=Decimal("100"),
            status=models.BelanjaStatus.draft,
            auto_po_id=po.id,
        )
        source_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MERGE-EXPLICIT-S",
            tanggal_belanja=date(2026, 1, 1),
            supplier_id=self.source.id,
            total=Decimal("200"),
            status=models.BelanjaStatus.draft,
            auto_po_id=po.id,
        )
        non_po_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-MERGE-NO-PO",
            tanggal_belanja=date(2026, 1, 1),
            supplier_id=self.source.id,
            total=Decimal("50"),
            status=models.BelanjaStatus.draft,
        )
        self.db.add_all([target_transaction, source_transaction, non_po_transaction])
        self.db.commit()

        merge_supplier(
            self.source.id,
            schemas.SupplierMergeRequest(target_supplier_id=self.target.id),
            self.db,
            None,
        )

        transactions = self.db.query(models.TransaksiBelanja).all()
        self.assertEqual(len(transactions), 2)
        merged_po_transaction = next(
            transaction for transaction in transactions if transaction.auto_po_id == po.id
        )
        moved_non_po_transaction = next(
            transaction for transaction in transactions if transaction.auto_po_id is None
        )
        self.assertEqual(merged_po_transaction.supplier_id, self.target.id)
        self.assertEqual(merged_po_transaction.total, Decimal("300.00"))
        self.assertEqual(moved_non_po_transaction.supplier_id, self.target.id)
        self.assertEqual(moved_non_po_transaction.supplier_nama, self.target.nama)

    def test_merge_consolidates_unpaid_debts_and_preserves_payments(self):
        self.db.execute(text(
            "CREATE UNIQUE INDEX uq_test_hutang_po_supplier "
            "ON hutang_supplier (po_id, supplier_id)"
        ))
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-DEBT",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        target_debt = models.HutangSupplier(
            nomor_hutang="HUT-MERGE-DEBT-T",
            supplier_id=self.target.id,
            po_id=po.id,
            tanggal=date(2026, 1, 1),
            jumlah=Decimal("100"),
            jumlah_terbayar=Decimal("20"),
            sisa=Decimal("80"),
            status=models.HutangStatus.sebagian,
        )
        source_debt = models.HutangSupplier(
            nomor_hutang="HUT-MERGE-DEBT-S",
            supplier_id=self.source.id,
            po_id=po.id,
            tanggal=date(2026, 1, 2),
            jumlah=Decimal("200"),
            jumlah_terbayar=Decimal("50"),
            sisa=Decimal("150"),
            status=models.HutangStatus.sebagian,
        )
        self.db.add_all([target_debt, source_debt])
        self.db.flush()
        transactions = [
            models.TransaksiBelanja(
                nomor_transaksi=number,
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=supplier.id,
                total=amount,
                status=models.BelanjaStatus.sebagian,
                hutang_id=debt.id,
            )
            for number, supplier, amount, debt in (
                ("BLJ-MERGE-DEBT-T", self.target, Decimal("100"), target_debt),
                ("BLJ-MERGE-DEBT-S", self.source, Decimal("200"), source_debt),
            )
        ]
        self.db.add_all(transactions)
        self.db.add_all([
            models.PembayaranHutang(
                hutang_id=target_debt.id,
                tanggal_bayar=date(2026, 1, 3),
                jumlah_bayar=Decimal("20"),
            ),
            models.PembayaranHutang(
                hutang_id=source_debt.id,
                tanggal_bayar=date(2026, 1, 4),
                jumlah_bayar=Decimal("50"),
            ),
        ])
        self.db.commit()

        merge_supplier_group(
            schemas.SupplierMergeGroupRequest(
                source_supplier_ids=[self.source.id],
                target_supplier_id=self.target.id,
            ),
            self.db,
            None,
        )

        debts = self.db.query(models.HutangSupplier).all()
        self.assertEqual(len(debts), 1)
        merged_debt = debts[0]
        self.assertEqual(merged_debt.supplier_id, self.target.id)
        self.assertEqual(merged_debt.jumlah, Decimal("300.00"))
        self.assertEqual(merged_debt.jumlah_terbayar, Decimal("70.00"))
        self.assertEqual(merged_debt.sisa, Decimal("230.00"))
        self.assertEqual(merged_debt.status, models.HutangStatus.sebagian)
        payments = self.db.query(models.PembayaranHutang).all()
        self.assertEqual(len(payments), 2)
        self.assertTrue(all(payment.hutang_id == merged_debt.id for payment in payments))
        merged_transactions = self.db.query(models.TransaksiBelanja).all()
        self.assertEqual(len(merged_transactions), 2)
        self.assertTrue(all(
            transaction.supplier_id == self.target.id
            and transaction.hutang_id == merged_debt.id
            for transaction in merged_transactions
        ))

    def test_merge_rejects_same_supplier(self):
        with self.assertRaises(HTTPException) as error:
            merge_supplier(
                self.source.id,
                schemas.SupplierMergeRequest(target_supplier_id=self.source.id),
                self.db,
                None,
            )
        self.assertEqual(error.exception.status_code, 400)

    def test_auto_po_conflict_error_identifies_po_and_transaction_numbers(self):
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-DIAGNOSTIC",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        self.db.add_all([
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MERGE-DIAG-S",
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=self.source.id,
                auto_po_id=po.id,
            ),
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MERGE-DIAG-T",
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=self.target.id,
                auto_po_id=po.id,
            ),
        ])
        self.db.commit()

        detail = _supplier_merge_integrity_detail(
            IntegrityError("statement", None, Exception("uq_transaksi_auto_po_supplier")),
            self.db,
            [self.source.id, self.target.id],
        )

        self.assertIn("PO-MERGE-DIAGNOSTIC", detail)
        self.assertIn("BLJ-MERGE-DIAG-S", detail)
        self.assertIn("BLJ-MERGE-DIAG-T", detail)

    def test_bulk_merge_uses_normalized_names_and_leaves_different_names_alone(self):
        first = models.Supplier(kode="SUP-AUTO-1", nama="H.Zaenal")
        duplicate = models.Supplier(kode="SUP-AUTO-2", nama=" h zaenal ")
        distinct = models.Supplier(kode="SUP-AUTO-3", nama="CV H Zaenal")
        self.db.add_all([first, duplicate, distinct])
        self.db.commit()

        result = merge_duplicate_suppliers(self.db, None)

        self.assertEqual(result["merged_count"], 1)
        self.assertEqual(len(result["groups"]), 1)
        self.assertTrue(self.db.get(models.Supplier, first.id).is_active)
        self.assertFalse(self.db.get(models.Supplier, duplicate.id).is_active)
        self.assertTrue(self.db.get(models.Supplier, distinct.id).is_active)

    def test_bulk_merge_combines_ongoing_transactions_for_the_same_po(self):
        primary = models.Supplier(kode="SUP-AUTO-PO-1", nama="Supplier Cabai")
        duplicate = models.Supplier(kode="SUP-AUTO-PO-2", nama=" supplier-cabai ")
        self.db.add_all([primary, duplicate])
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-AUTO",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        self.db.add_all([
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MERGE-AUTO-1",
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=primary.id,
                total=Decimal("100"),
                status=models.BelanjaStatus.draft,
                auto_po_id=po.id,
                receipt_status="pending",
            ),
            models.TransaksiBelanja(
                nomor_transaksi="BLJ-MERGE-AUTO-2",
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=duplicate.id,
                total=Decimal("200"),
                status=models.BelanjaStatus.draft,
                auto_po_id=po.id,
                receipt_status="pending",
            ),
        ])
        self.db.commit()

        result = merge_duplicate_suppliers(self.db, None)

        self.assertEqual(result["merged_count"], 1)
        transactions = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == po.id
        ).all()
        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].supplier_id, primary.id)
        self.assertEqual(transactions[0].total, Decimal("300.00"))

    def test_bulk_merge_skips_conflicted_supplier_and_continues_other_groups(self):
        conflict_target = models.Supplier(kode="SUP-SKIP-T", nama="Nama Konflik")
        conflict_source = models.Supplier(kode="SUP-SKIP-S", nama=" nama-konflik ")
        success_target = models.Supplier(kode="SUP-CONTINUE-T", nama="Nama Lanjut")
        success_source = models.Supplier(kode="SUP-CONTINUE-S", nama=" nama-lanjut ")
        self.db.add_all([
            conflict_target,
            conflict_source,
            success_target,
            success_source,
        ])
        self.db.commit()

        def merge_or_conflict(source_id, target_id, db, *, raise_integrity_errors=False):
            if source_id == conflict_source.id:
                raise IntegrityError(
                    "statement",
                    None,
                    Exception("synthetic merge conflict"),
                )
            return _merge_supplier_records(
                source_id,
                target_id,
                db,
                raise_integrity_errors=raise_integrity_errors,
            )

        with patch("routers.supplier._merge_supplier_records", side_effect=merge_or_conflict):
            result = merge_duplicate_suppliers(self.db, None)

        self.assertEqual(result["merged_count"], 1)
        self.assertEqual(result["skipped_count"], 1)
        self.assertEqual(result["skipped_suppliers"][0]["kode"], conflict_source.kode)
        self.assertFalse(self.db.get(models.Supplier, success_source.id).is_active)
        self.assertTrue(self.db.get(models.Supplier, conflict_source.id).is_active)

    def test_manual_group_merge_combines_multiple_same_po_transactions_atomically(self):
        primary = models.Supplier(kode="SUP-GROUP-PRIMARY", nama="Supplier Utama")
        sources = [
            models.Supplier(kode="SUP-GROUP-SOURCE-1", nama="Nama Lama Satu"),
            models.Supplier(kode="SUP-GROUP-SOURCE-2", nama="Nama Lama Dua"),
        ]
        self.db.add_all([primary, *sources])
        po = models.PurchaseOrder(
            nomor_po="PO-MERGE-GROUP",
            dapur_id=self.dapur.id,
            tanggal_po=date(2026, 1, 1),
        )
        self.db.add(po)
        self.db.flush()
        transactions = [
            models.TransaksiBelanja(
                nomor_transaksi=f"BLJ-MERGE-GROUP-{index}",
                tanggal_belanja=date(2026, 1, 1),
                supplier_id=supplier.id,
                total=Decimal(str(index * 100)),
                status=models.BelanjaStatus.draft,
                auto_po_id=po.id,
                receipt_status="pending",
            )
            for index, supplier in enumerate([primary, *sources], start=1)
        ]
        self.db.add_all(transactions)
        self.db.commit()

        result = merge_supplier_group(
            schemas.SupplierMergeGroupRequest(
                source_supplier_ids=[supplier.id for supplier in sources],
                target_supplier_id=primary.id,
            ),
            self.db,
            None,
        )

        self.assertEqual(result["merged_count"], 2)
        self.assertEqual(result["target_supplier_id"], primary.id)
        self.assertTrue(all(not self.db.get(models.Supplier, source.id).is_active for source in sources))
        merged_transactions = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == po.id
        ).all()
        self.assertEqual(len(merged_transactions), 1)
        self.assertEqual(merged_transactions[0].supplier_id, primary.id)
        self.assertEqual(merged_transactions[0].total, Decimal("600.00"))


if __name__ == "__main__":
    unittest.main()
