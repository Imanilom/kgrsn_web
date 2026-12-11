import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from fastapi import HTTPException
from pydantic import ValidationError

import models
import schemas
from database import (
    Base,
    migrate_invoice_detail_supplier_id,
    migrate_po_detail_supplier_id,
    migrate_po_supplier_debt_dates,
    migrate_po_supplier_shortage_tracking,
    get_db,
)
from routers.jadwal_pm import _terpakai_mingguan
from routers.invoice import add_invoice_detail, generate_invoice, update_invoice_detail
from routers.po import (
    _po_purchase_health,
    approve_po,
    get_po_belanja_status,
    list_pending_supplier_receipts,
    recommend_po_suppliers,
    reassign_po_supplier_mappings,
    save_po_future_supplier_preference,
    save_po_supplier_mapping,
    update_po_detail,
)
from services.po_supplier_debt import (
    apply_po_price_impacts,
    build_po_price_impacts,
    confirm_po_supplier_receipt,
    create_provisional_supplier_purchases,
    get_po_supplier_receipt_status,
    record_po_supplier_receipt,
    recommend_suppliers_for_items,
    reassign_po_supplier_details,
    resolve_supplier_for_po_detail,
    set_dapur_item_supplier,
)


class POSupplierDebtTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()

        dapur = models.Dapur(kode="D-PO", nama="Dapur PO")
        supplier = models.Supplier(kode="SUP-PO", nama="Supplier Beras", terms_pembayaran=7)
        item = models.MasterItem(kode_item="ITEM-PO", nama_item="Beras", satuan="kg")
        self.db.add_all([dapur, supplier, item])
        self.db.flush()
        self.db.add(models.DapurItemSupplier(
            dapur_id=dapur.id,
            item_id=item.id,
            supplier_id=supplier.id,
        ))
        self.supplier = supplier
        self.item = item
        self.po = models.PurchaseOrder(
            nomor_po="PO-SUPPLIER-1",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 12, 1),
            status=models.POStatus.draft,
        )
        self.db.add(self.po)
        self.db.flush()
        self.po_detail = models.PODetail(
            po_id=self.po.id,
            item_id=item.id,
            nama_item_raw="Beras",
            qty=Decimal("5"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
        )
        self.db.add_all([
            self.po_detail,
            models.MasterHarga(
                item_id=item.id,
                harga_beli=Decimal("1000"),
                harga_jual=Decimal("1200"),
                supplier="Supplier Beras",
                berlaku_dari=date(2026, 1, 1),
            ),
        ])
        self.db.commit()

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _record_historical_purchase(
        self, dapur_id, supplier, po_suffix, purchase_date=date(2026, 11, 1)
    ):
        po = models.PurchaseOrder(
            nomor_po=f"PO-HIST-{po_suffix}",
            dapur_id=dapur_id,
            tanggal_po=purchase_date,
            status=models.POStatus.approved,
        )
        self.db.add(po)
        self.db.flush()
        po_detail = models.PODetail(
            po_id=po.id,
            item_id=self.item.id,
            nama_item_raw=self.item.nama_item,
            qty=Decimal("1"),
            harga_satuan=Decimal("1000"),
        )
        transaction = models.TransaksiBelanja(
            nomor_transaksi=f"BLJ-HIST-{po_suffix}",
            tanggal_belanja=purchase_date,
            supplier_id=supplier.id,
            total=Decimal("1000"),
            status=models.BelanjaStatus.lunas,
        )
        self.db.add_all([po_detail, transaction])
        self.db.flush()
        transaction_detail = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            item_id=self.item.id,
            nama_item=self.item.nama_item,
            qty_beli=Decimal("1"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("1000"),
        )
        self.db.add(transaction_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=transaction_detail.id,
            po_id=po.id,
            po_detail_id=po_detail.id,
            qty_alokasi=Decimal("1"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("1000"),
        ))
        self.db.flush()

    def test_po_approval_creates_estimate_and_receipt_reconciles_it(self):
        self.po_detail.item_id = None
        self.po.tanggal_po = date(2026, 11, 25)
        unresolved = create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )
        self.assertEqual(unresolved, [])
        self.db.commit()

        transaction = self.db.query(models.TransaksiBelanja).one()
        debt = self.db.query(models.HutangSupplier).one()
        self.assertEqual(transaction.auto_po_id, self.po.id)
        self.assertEqual(transaction.tanggal_belanja, self.po.tanggal_po)
        self.assertEqual(transaction.total, Decimal("5000"))
        self.assertEqual(transaction.details[0].item_id, self.item.id)
        self.assertEqual(debt.po_id, self.po.id)
        self.assertEqual(debt.tanggal, self.po.tanggal_po)
        self.assertEqual(debt.jatuh_tempo, self.po.tanggal_po + timedelta(days=7))
        self.assertEqual(debt.sisa, Decimal("5000"))
        estimate_health = _po_purchase_health(self.db, self.po)
        self.assertEqual(estimate_health["items"][0]["qty_terbeli"], 0)
        self.assertTrue(estimate_health["transactions"][0]["estimasi"])
        self.assertEqual(estimate_health["transactions"][0]["supplier_id"], self.supplier.id)
        self.assertEqual(estimate_health["transactions"][0]["receipt_status"], "pending")
        estimate_progress = get_po_belanja_status(self.po.id, self.db, None)
        self.assertEqual(estimate_progress[0]["qty_terbeli"], 0)

        result = confirm_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptConfirm(
                supplier_id=self.supplier.id,
                tanggal_terima=date(2026, 12, 2),
                nomor_nota="NOTA-12",
                details=[
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("4"),
                        harga_satuan=Decimal("1250"),
                    ),
                    schemas.POSupplierReceiptDetail(
                        nama_item="Gula tambahan",
                        satuan="kg",
                        qty_diterima=Decimal("1"),
                        harga_satuan=Decimal("500"),
                    ),
                ],
            ),
            user_id=1,
        )
        self.db.commit()

        self.assertEqual(result.total, Decimal("5500"))
        self.assertEqual(result.nomor_nota_supplier, "NOTA-12")
        self.assertEqual(result.tanggal_belanja, date(2026, 12, 2))
        self.assertIsNotNone(result.receipt_confirmed_at)
        self.assertEqual(debt.tanggal, self.po.tanggal_po)
        self.assertEqual(debt.jatuh_tempo, self.po.tanggal_po + timedelta(days=7))
        self.assertEqual(debt.jumlah, Decimal("5500"))
        self.assertEqual(debt.sisa, Decimal("5500"))
        self.assertEqual(
            self.db.query(models.BelanjaPOAlokasi).filter_by(po_id=self.po.id).one().qty_alokasi,
            Decimal("4"),
        )
        self.assertEqual(
            self.db.query(models.BelanjaPOTambahan).filter_by(po_id=self.po.id).one().qty_alokasi,
            Decimal("1"),
        )
        actual_health = _po_purchase_health(self.db, self.po)
        self.assertEqual(actual_health["items"][0]["qty_terbeli"], 4)
        self.assertEqual(actual_health["nilai_belanja_tambahan"], 500)
        actual_progress = get_po_belanja_status(self.po.id, self.db, None)
        self.assertEqual(actual_progress[0]["qty_terbeli"], 4)

    def test_old_po_allocation_does_not_block_receipt_for_new_po(self):
        milk = models.MasterItem(
            kode_item="ITEM-SUSU-UHT",
            nama_item="Susu UHT",
            satuan="Pcs",
        )
        self.db.add(milk)
        self.db.flush()
        self.db.add(models.DapurItemSupplier(
            dapur_id=self.po.dapur_id,
            item_id=milk.id,
            supplier_id=self.supplier.id,
        ))
        self.po.status = models.POStatus.approved
        self.po.tanggal_po = date(2026, 12, 6)
        self.po_detail.item_id = milk.id
        self.po_detail.nama_item_raw = "Susu UHT"
        self.po_detail.qty = Decimal("10")
        self.po_detail.satuan = "Pcs"
        self.po_detail.harga_satuan = Decimal("18780")
        new_po = models.PurchaseOrder(
            nomor_po="PO-SUSU-DEC-9",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 9),
            status=models.POStatus.approved,
        )
        self.db.add(new_po)
        self.db.flush()
        new_detail = models.PODetail(
            po_id=new_po.id,
            item_id=milk.id,
            nama_item_raw="Susu UHT",
            qty=Decimal("10"),
            satuan="Pcs",
            harga_satuan=Decimal("18830"),
        )
        self.db.add(new_detail)
        self.db.flush()

        old_transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-SUSU-OLD",
            tanggal_belanja=date(2026, 12, 6),
            supplier_id=self.supplier.id,
            total=Decimal("376100"),
            auto_po_id=self.po.id,
            receipt_confirmed_at=datetime(2026, 12, 6, 12),
            receipt_status="confirmed",
        )
        self.db.add(old_transaction)
        self.db.flush()
        old_detail = models.TransaksiBelanjDetail(
            transaksi_id=old_transaction.id,
            item_id=milk.id,
            nama_item="Susu UHT",
            satuan="Pcs",
            qty_beli=Decimal("10"),
            harga_satuan=Decimal("18780"),
            subtotal=Decimal("187800"),
        )
        misplaced_detail = models.TransaksiBelanjDetail(
            transaksi_id=old_transaction.id,
            item_id=milk.id,
            nama_item="Susu UHT",
            satuan="Pcs",
            qty_beli=Decimal("10"),
            harga_satuan=Decimal("18830"),
            subtotal=Decimal("188300"),
        )
        self.db.add_all([old_detail, misplaced_detail])
        self.db.flush()
        self.db.add_all([
            models.BelanjaPOAlokasi(
                detail_id=old_detail.id,
                po_id=self.po.id,
                po_detail_id=self.po_detail.id,
                qty_alokasi=Decimal("10"),
                harga_satuan=Decimal("18780"),
                subtotal=Decimal("187800"),
            ),
            models.BelanjaPOAlokasi(
                detail_id=misplaced_detail.id,
                po_id=new_po.id,
                po_detail_id=new_detail.id,
                qty_alokasi=Decimal("10"),
                harga_satuan=Decimal("18830"),
                subtotal=Decimal("188300"),
            ),
        ])
        self.db.commit()

        create_provisional_supplier_purchases(self.db, new_po, user_id=1)
        self.db.commit()
        new_estimate = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=new_po.id,
            supplier_id=self.supplier.id,
        ).one()
        self.assertEqual(new_estimate.tanggal_belanja, new_po.tanggal_po)
        self.assertEqual(_po_purchase_health(self.db, new_po)["items"][0]["qty_terbeli"], 0)
        self.assertEqual(get_po_belanja_status(new_po.id, self.db, None)[0]["qty_terbeli"], 0)

        receipt = confirm_po_supplier_receipt(
            self.db,
            new_po,
            schemas.POSupplierReceiptConfirm(
                supplier_id=self.supplier.id,
                tanggal_terima=date(2026, 12, 9),
                nomor_nota="NOTA-SUSU-DEC-9",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=new_detail.id,
                    qty_diterima=Decimal("10"),
                    harga_satuan=Decimal("18830"),
                )],
            ),
            user_id=1,
        )
        self.db.commit()

        self.assertEqual(receipt.tanggal_belanja, date(2026, 12, 9))
        self.assertEqual(self.po_detail.qty, Decimal("10"))
        self.assertEqual(_po_purchase_health(self.db, self.po)["items"][0]["qty_terbeli"], 10)
        self.assertEqual(_po_purchase_health(self.db, new_po)["items"][0]["qty_terbeli"], 10)

    def test_approval_is_rejected_after_a_concurrent_approval_commits(self):
        approved = approve_po(
            self.po.id,
            self.db,
            SimpleNamespace(id=1),
        )

        self.assertEqual(approved.status, models.POStatus.approved)
        self.assertEqual(
            self.db.query(models.TransaksiBelanja)
            .filter_by(auto_po_id=self.po.id)
            .count(),
            1,
        )

        with self.assertRaises(HTTPException) as error:
            approve_po(self.po.id, self.db, SimpleNamespace(id=1))
        self.assertEqual(error.exception.status_code, 400)
        self.assertEqual(
            self.db.query(models.TransaksiBelanja)
            .filter_by(auto_po_id=self.po.id)
            .count(),
            1,
        )

    def test_approval_does_not_require_supplier_mapping_before_note_entry(self):
        self.db.query(models.DapurItemSupplier).delete()
        self.db.commit()

        approved = approve_po(self.po.id, self.db, SimpleNamespace(id=1))

        self.assertEqual(approved.status, models.POStatus.approved)
        self.assertEqual(
            self.db.query(models.TransaksiBelanja).filter_by(auto_po_id=self.po.id).count(),
            0,
        )
        receipt_status = get_po_supplier_receipt_status(self.db, self.po)
        self.assertEqual(receipt_status["unresolved"][0]["nama_item"], "Beras")

        result = save_po_supplier_mapping(
            self.po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=self.po_detail.id,
                supplier_id=self.supplier.id,
            ),
            self.db,
            SimpleNamespace(
                id=1,
                role=models.UserRole.admin,
                dapur_id=self.po.dapur_id,
            ),
        )

        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id,
            supplier_id=self.supplier.id,
        ).one()
        self.assertEqual(result["suppliers"][0]["supplier_id"], self.supplier.id)
        self.assertEqual(transaction.total, Decimal("5000"))
        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1250"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.assertEqual(transaction.total, Decimal("6250"))

    def test_approval_allows_missing_price_and_note_uses_actual_price(self):
        self.po_detail.harga_satuan = Decimal(0)
        self.db.query(models.MasterHarga).delete()
        self.db.commit()

        approved = approve_po(self.po.id, self.db, SimpleNamespace(id=1))
        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).one()
        debt = self.db.query(models.HutangSupplier).filter_by(
            id=transaction.hutang_id
        ).one()
        self.assertEqual(approved.status, models.POStatus.approved)
        self.assertEqual(transaction.total, Decimal(0))
        self.assertEqual(debt.status, models.HutangStatus.lunas)

        result = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1250"),
                )],
            ),
            user_id=1,
            final=True,
        )

        self.assertEqual(result.total, Decimal("6250"))
        self.assertEqual(debt.jumlah, Decimal("6250"))
        self.assertEqual(debt.sisa, Decimal("6250"))

    def test_lock_wait_timeout_does_not_invalidate_connection_pool(self):
        session = Mock()
        with patch("database.SessionLocal", return_value=session), patch(
            "database.engine.dispose"
        ) as dispose:
            dependency = get_db()
            next(dependency)
            with self.assertRaises(OperationalError):
                dependency.throw(OperationalError(
                    "INSERT INTO transaksi_belanja",
                    {},
                    Exception("Lock wait timeout exceeded"),
                    connection_invalidated=False,
                ))

        dispose.assert_not_called()
        session.close.assert_called_once_with()

    def test_same_name_suppliers_share_one_po_estimate_and_receipt(self):
        alias = models.Supplier(
            kode="SUP-PO-ALIAS",
            nama="supplier-beras",
            terms_pembayaran=7,
        )
        self.db.add(alias)
        self.db.flush()
        self.po_detail.supplier_id = self.supplier.id
        alias_detail = models.PODetail(
            po_id=self.po.id,
            supplier_id=alias.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
        )
        self.db.add(alias_detail)
        self.db.commit()

        self.assertEqual(
            create_provisional_supplier_purchases(self.db, self.po, user_id=1),
            [],
        )
        transactions = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).all()
        self.assertEqual(len(transactions), 1)
        transaction = transactions[0]
        self.assertEqual(transaction.supplier_id, self.supplier.id)
        self.assertEqual(transaction.total, Decimal("7000"))
        self.assertEqual(len(transaction.details), 2)

        record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-ALIAS",
                details=[
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("5"),
                        harga_satuan=Decimal("1000"),
                    ),
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=alias_detail.id,
                        qty_diterima=Decimal("2"),
                        harga_satuan=Decimal("1000"),
                    ),
                ],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        receipt = self.db.query(models.POSupplierReceipt).one()
        self.assertEqual(receipt.supplier_id, self.supplier.id)
        self.assertEqual(receipt.transaksi_id, transaction.id)
        self.assertEqual(transaction.receipt_status, "confirmed")

    def test_existing_duplicate_estimates_for_same_name_are_reconciled(self):
        alias = models.Supplier(
            kode="SUP-PO-ALIAS",
            nama="supplier-beras",
            terms_pembayaran=7,
        )
        self.db.add(alias)
        self.db.flush()
        self.po_detail.supplier_id = self.supplier.id
        alias_detail = models.PODetail(
            po_id=self.po.id,
            supplier_id=alias.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
        )
        self.db.add(alias_detail)
        self.db.flush()

        for index, supplier, po_detail, qty in (
            (1, self.supplier, self.po_detail, Decimal("5")),
            (2, alias, alias_detail, Decimal("2")),
        ):
            total = qty * Decimal("1000")
            debt = models.HutangSupplier(
                nomor_hutang=f"HUT-ALIAS-{index}",
                supplier_id=supplier.id,
                po_id=self.po.id,
                tanggal=self.po.tanggal_po,
                jumlah=total,
                jumlah_terbayar=Decimal(0),
                sisa=total,
                created_by=1,
            )
            transaction = models.TransaksiBelanja(
                nomor_transaksi=f"BLJ-ALIAS-{index}",
                tanggal_belanja=self.po.tanggal_po,
                supplier_id=supplier.id,
                supplier_nama=supplier.nama,
                total=total,
                status=models.BelanjaStatus.draft,
                auto_po_id=self.po.id,
                created_by=1,
            )
            self.db.add_all([debt, transaction])
            self.db.flush()
            transaction.hutang_id = debt.id
            transaction_detail = models.TransaksiBelanjDetail(
                transaksi_id=transaction.id,
                item_id=self.item.id,
                nama_item="Beras",
                satuan="kg",
                qty_beli=qty,
                harga_satuan=Decimal("1000"),
                subtotal=total,
            )
            self.db.add(transaction_detail)
            self.db.flush()
            self.db.add(models.BelanjaPOAlokasi(
                detail_id=transaction_detail.id,
                po_id=self.po.id,
                po_detail_id=po_detail.id,
                qty_alokasi=qty,
                harga_satuan=Decimal("1000"),
                subtotal=total,
            ))
        self.db.commit()

        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transactions = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).all()
        debts = self.db.query(models.HutangSupplier).filter_by(po_id=self.po.id).all()
        self.assertEqual(len(transactions), 1)
        self.assertEqual(transactions[0].supplier_id, self.supplier.id)
        self.assertEqual(transactions[0].total, Decimal("7000"))
        self.assertEqual(len(transactions[0].details), 2)
        self.assertEqual(len(debts), 1)
        self.assertEqual(debts[0].supplier_id, self.supplier.id)
        self.assertEqual(debts[0].jumlah, Decimal("7000"))

    def test_same_name_supplier_estimates_remain_separate_across_pos(self):
        alias = models.Supplier(
            kode="SUP-PO-ALIAS",
            nama="supplier-beras",
            terms_pembayaran=7,
        )
        self.db.add(alias)
        self.db.flush()
        self.po_detail.supplier_id = self.supplier.id
        other_po = models.PurchaseOrder(
            nomor_po="PO-SUPPLIER-OTHER",
            dapur_id=self.po.dapur_id,
            tanggal_po=self.po.tanggal_po,
            status=models.POStatus.approved,
        )
        self.db.add(other_po)
        self.db.flush()
        other_detail = models.PODetail(
            po_id=other_po.id,
            supplier_id=alias.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
        )
        self.db.add(other_detail)
        self.db.commit()

        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        create_provisional_supplier_purchases(self.db, other_po, user_id=1)

        transactions = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id.in_([self.po.id, other_po.id])
        ).all()
        self.assertEqual(len(transactions), 2)
        self.assertEqual(
            {transaction.auto_po_id for transaction in transactions},
            {self.po.id, other_po.id},
        )

    def test_unmatched_supplier_prevents_automatic_debt_creation(self):
        self.db.query(models.DapurItemSupplier).delete()
        self.db.commit()

        unresolved = create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )

        self.assertEqual(unresolved[0]["nama_item"], "Beras")
        self.assertEqual(self.db.query(models.TransaksiBelanja).count(), 0)
        self.assertEqual(self.db.query(models.HutangSupplier).count(), 0)

    def test_receipt_without_note_number_generates_reference(self):
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        receipt = self.db.query(models.POSupplierReceipt).one()
        self.assertTrue(receipt.nomor_nota.startswith("AUTO-NOTA/"))
        self.assertEqual(transaction.nomor_nota_supplier, receipt.nomor_nota)

    def test_legacy_receipt_confirmation_allows_missing_note_number(self):
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transaction = confirm_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptConfirm(
                supplier_id=self.supplier.id,
                tanggal_terima=date(2026, 12, 2),
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
        )
        self.db.commit()

        self.assertTrue(transaction.nomor_nota_supplier.startswith("AUTO-NOTA/"))

    def test_backdated_receipt_uses_po_unit_without_conversion(self):
        self.po.status = models.POStatus.approved
        self.po.tanggal_po = date.today() - timedelta(days=1)
        self.po_detail.qty = Decimal("43")
        self.po_detail.satuan = "kg"
        self.po_detail.harga_satuan = Decimal("20000")
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=self.po.tanggal_po,
                nomor_nota="NOTA-KULIT-DIMSUM",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("43"),
                    satuan="kg",
                    harga_satuan=Decimal("20000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        transaction_detail = self.db.query(models.TransaksiBelanjDetail).filter_by(
            transaksi_id=transaction.id
        ).one()
        allocation = self.db.query(models.BelanjaPOAlokasi).filter_by(
            po_detail_id=self.po_detail.id
        ).one()
        receipt_detail = self.db.query(models.POSupplierReceiptDetail).one()
        debt = self.db.get(models.HutangSupplier, transaction.hutang_id)
        status = get_po_supplier_receipt_status(self.db, self.po)
        supplier_status = next(
            row for row in status["suppliers"]
            if row["supplier_id"] == self.supplier.id
        )

        self.assertEqual(transaction.total, Decimal("860000.00"))
        self.assertEqual(transaction.tanggal_belanja, self.po.tanggal_po)
        self.assertEqual(transaction_detail.qty_beli, Decimal("43.000"))
        self.assertEqual(transaction_detail.satuan, "kg")
        self.assertEqual(transaction_detail.harga_satuan, Decimal("20000.00"))
        self.assertEqual(allocation.qty_alokasi, Decimal("43.000"))
        self.assertEqual(allocation.subtotal, Decimal("860000.00"))
        self.assertEqual(receipt_detail.faktor_konversi, Decimal("1.000000000"))
        self.assertEqual(receipt_detail.satuan, "kg")
        self.assertEqual(debt.jumlah, Decimal("860000.00"))
        self.assertEqual(supplier_status["details"][0]["qty_diterima"], 43)
        self.assertEqual(supplier_status["details"][0]["qty_sisa"], 0)
        self.assertEqual(supplier_status["details"][0]["satuan_nota_terakhir"], "kg")
        self.assertEqual(supplier_status["details"][0]["faktor_konversi_terakhir"], 1)

    def test_final_supplier_allows_receipt_for_new_unrecorded_po_item(self):
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-FINAL-BERAS",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        pakcoy_item = models.MasterItem(
            kode_item="ITEM-PAKCOY",
            nama_item="Pakcoy",
            satuan="kg",
        )
        self.db.add(pakcoy_item)
        self.db.flush()
        pakcoy_detail = models.PODetail(
            po_id=self.po.id,
            supplier_id=self.supplier.id,
            item_id=pakcoy_item.id,
            nama_item_raw="Pakcoy",
            qty=Decimal("10"),
            satuan="kg",
            harga_satuan=Decimal("2000"),
        )
        self.db.add(pakcoy_detail)
        self.db.commit()

        supplier_status = next(
            row for row in get_po_supplier_receipt_status(self.db, self.po)["suppliers"]
            if row["supplier_id"] == self.supplier.id
        )
        pakcoy_status = next(
            detail for detail in supplier_status["details"]
            if detail["po_detail_id"] == pakcoy_detail.id
        )
        self.assertFalse(pakcoy_status["has_receipt_record"])
        self.assertTrue(supplier_status["has_remaining_qty"])

        record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 3),
                nomor_nota="NOTA-LANJUTAN-PAKCOY",
                details=[
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("0"),
                        harga_satuan=Decimal("1000"),
                    ),
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=pakcoy_detail.id,
                        qty_diterima=Decimal("10"),
                        harga_satuan=Decimal("2000"),
                    ),
                ],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        self.assertEqual(transaction.receipt_status, "confirmed")
        self.assertEqual(
            self.db.query(models.BelanjaPOAlokasi)
            .filter_by(po_detail_id=pakcoy_detail.id)
            .one()
            .qty_alokasi,
            Decimal("10.000"),
        )

    def test_receipt_rejects_note_unit_that_differs_from_po_unit(self):
        self.po.status = models.POStatus.approved
        self.po_detail.qty = Decimal("5957")
        self.po_detail.satuan = "pcs"
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)

        with self.assertRaisesRegex(ValueError, "sama dengan satuan PO"):
            record_po_supplier_receipt(
                self.db,
                self.po,
                schemas.POSupplierReceiptSubmit(
                    supplier_id=self.supplier.id,
                    tanggal_nota=date(2026, 12, 2),
                    nomor_nota="NOTA-BEDA-SATUAN",
                    details=[schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("43"),
                        satuan="kg",
                        harga_satuan=Decimal("20000"),
                    )],
                ),
                user_id=1,
                final=False,
            )

        self.assertEqual(self.db.query(models.POSupplierReceipt).count(), 0)

    def test_receipt_input_does_not_accept_conversion_factor(self):
        with self.assertRaises(ValidationError):
            schemas.POSupplierReceiptDetail(
                po_detail_id=self.po_detail.id,
                qty_diterima=Decimal("43"),
                satuan="kg",
                faktor_konversi=Decimal("2"),
                harga_satuan=Decimal("20000"),
            )

    def test_stale_estimate_is_zeroed_when_actual_purchase_fills_reduced_po(self):
        self.po.status = models.POStatus.approved
        self.po_detail.qty = Decimal("5957")
        self.po_detail.satuan = "pcs"
        self.po_detail.harga_satuan = Decimal("20000")
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        estimate = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).one()
        debt = self.db.get(models.HutangSupplier, estimate.hutang_id)
        self.assertEqual(estimate.total, Decimal("119140000"))

        self.po_detail.qty = Decimal("43")
        actual = models.TransaksiBelanja(
            nomor_transaksi="BLJ-ACTUAL-43",
            tanggal_belanja=self.po.tanggal_po,
            supplier_id=self.supplier.id,
            supplier_nama=self.supplier.nama,
            total=Decimal("860000"),
            status=models.BelanjaStatus.draft,
            created_by=1,
        )
        self.db.add(actual)
        self.db.flush()
        actual_detail = models.TransaksiBelanjDetail(
            transaksi_id=actual.id,
            item_id=self.item.id,
            nama_item="Kulit Dimsum",
            satuan="pcs",
            qty_beli=Decimal("43"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("860000"),
        )
        self.db.add(actual_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=actual_detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("43"),
            harga_satuan=Decimal("20000"),
            subtotal=Decimal("860000"),
        ))
        self.db.flush()

        pre_sync_transactions = _po_purchase_health(self.db, self.po)["transactions"]
        self.assertEqual(len(pre_sync_transactions), 1)
        self.assertFalse(pre_sync_transactions[0]["estimasi"])
        self.assertEqual(pre_sync_transactions[0]["total_dialokasikan_ke_po"], 860000)

        unresolved = create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )
        self.db.commit()

        self.assertEqual(unresolved, [])
        self.assertEqual(estimate.total, Decimal(0))
        self.assertEqual(debt.jumlah, Decimal(0))
        self.assertEqual(debt.sisa, Decimal(0))
        health_transactions = _po_purchase_health(self.db, self.po)["transactions"]
        self.assertEqual(len(health_transactions), 1)
        self.assertFalse(health_transactions[0]["estimasi"])
        self.assertEqual(health_transactions[0]["total_dialokasikan_ke_po"], 860000)
        self.assertEqual(health_transactions[0]["details"][0]["qty_beli"], 43)
        self.assertEqual(health_transactions[0]["details"][0]["qty_ke_po"], 43)
        self.assertEqual(
            get_po_supplier_receipt_status(self.db, self.po)["suppliers"],
            [],
        )

    def test_receipt_rejects_qty_when_po_already_fully_received(self):
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        actual = models.TransaksiBelanja(
            nomor_transaksi="BLJ-ACTUAL-FULL",
            tanggal_belanja=self.po.tanggal_po,
            supplier_id=self.supplier.id,
            supplier_nama=self.supplier.nama,
            total=Decimal("5000"),
            status=models.BelanjaStatus.draft,
            created_by=1,
        )
        self.db.add(actual)
        self.db.flush()
        actual_detail = models.TransaksiBelanjDetail(
            transaksi_id=actual.id,
            item_id=self.item.id,
            nama_item=self.item.nama_item,
            satuan=self.po_detail.satuan,
            qty_beli=Decimal("5"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("5000"),
        )
        self.db.add(actual_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=actual_detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("5"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("5000"),
        ))
        self.db.flush()

        with self.assertRaisesRegex(ValueError, "sudah terpenuhi"):
            record_po_supplier_receipt(
                self.db,
                self.po,
                schemas.POSupplierReceiptSubmit(
                    supplier_id=self.supplier.id,
                    tanggal_nota=date(2026, 12, 2),
                    details=[schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("1"),
                        harga_satuan=Decimal("1000"),
                    )],
                ),
                user_id=1,
                final=False,
            )

    def test_raw_po_item_supplier_mapping_updates_existing_estimate_and_debt(self):
        self.po_detail.supplier_id = self.supplier.id
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        transaction = self.db.query(models.TransaksiBelanja).one()
        debt = self.db.query(models.HutangSupplier).one()

        raw_detail = models.PODetail(
            po_id=self.po.id,
            nama_item_raw="Item Baru",
            qty=Decimal("3"),
            satuan="pcs",
            harga_satuan=Decimal("50"),
        )
        self.db.add(raw_detail)
        self.db.flush()
        set_dapur_item_supplier(
            self.db, self.po, raw_detail.id, self.supplier.id, user_id=1
        )
        self.db.expire(self.po, ["details"])

        self.assertIsNone(raw_detail.item_id)
        self.assertEqual(raw_detail.supplier_id, self.supplier.id)
        self.assertEqual(
            create_provisional_supplier_purchases(self.db, self.po, user_id=1),
            [],
        )
        self.assertEqual(transaction.total, Decimal("5150"))
        self.assertEqual(debt.jumlah, Decimal("5150"))
        self.assertEqual(debt.sisa, Decimal("5150"))
        self.db.expire(transaction, ["details"])
        self.assertEqual(len(transaction.details), 2)

    def test_approved_po_can_map_raw_item_to_supplier(self):
        self.po.status = models.POStatus.approved
        raw_detail = models.PODetail(
            po_id=self.po.id,
            nama_item_raw="Item Baru",
            qty=Decimal("3"),
            satuan="pcs",
            harga_satuan=Decimal("50"),
        )
        self.db.add(raw_detail)
        self.db.flush()
        self.db.expire(self.po, ["details"])

        result = save_po_supplier_mapping(
            self.po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=raw_detail.id,
                supplier_id=self.supplier.id,
            ),
            self.db,
            SimpleNamespace(
                id=1,
                role=models.UserRole.admin,
                dapur_id=self.po.dapur_id,
            ),
        )

        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id,
            supplier_id=self.supplier.id,
        ).one()
        self.assertEqual(result["suppliers"][0]["supplier_id"], self.supplier.id)
        self.assertEqual(self.db.get(models.PODetail, raw_detail.id).supplier_id, self.supplier.id)
        self.assertEqual(transaction.total, Decimal("5150"))

        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.assertEqual(transaction.total, Decimal("5150"))
        self.db.expire(transaction, ["details"])
        self.assertEqual(len(transaction.details), 2)

    def test_invoice_line_can_store_and_clear_supplier(self):
        invoice = models.Invoice(
            nomor_invoice="INV-SUPPLIER-LINE",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 1),
            subtotal=Decimal(0),
            total=Decimal(0),
        )
        self.db.add(invoice)
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            add_invoice_detail(
                invoice.id,
                schemas.InvoiceDetailCreate(
                    nama_item="Item Nota",
                    qty=Decimal("2"),
                    harga_beli=Decimal("100"),
                    harga_jual=Decimal("120"),
                    supplier_id=self.supplier.id,
                ),
                self.db,
                SimpleNamespace(id=1),
            )
        detail = self.db.query(models.InvoiceDetail).filter_by(invoice_id=invoice.id).one()
        self.assertEqual(detail.supplier_id, self.supplier.id)

        with patch("routers.invoice._generate_and_save_pdf"):
            result = update_invoice_detail(
                detail.id,
                schemas.InvoiceDetailUpdate(supplier_id=None),
                self.db,
                SimpleNamespace(id=1),
            )
        self.assertIsNone(self.db.get(models.InvoiceDetail, detail.id).supplier_id)
        self.assertIsNone(result.details[0].supplier_id)

    def test_partial_receipts_accumulate_and_finalize_per_supplier(self):
        second_supplier = models.Supplier(
            kode="SUP-PO-SECOND",
            nama="Supplier Sayur",
            terms_pembayaran=3,
        )
        second_item = models.MasterItem(
            kode_item="ITEM-PO-SECOND",
            nama_item="Wortel",
            satuan="kg",
        )
        self.db.add_all([second_supplier, second_item])
        self.db.flush()
        self.db.add(models.DapurItemSupplier(
            dapur_id=self.po.dapur_id,
            item_id=second_item.id,
            supplier_id=second_supplier.id,
        ))
        second_detail = models.PODetail(
            po_id=self.po.id,
            item_id=second_item.id,
            nama_item_raw="Wortel",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("2000"),
        )
        self.db.add(second_detail)
        self.db.flush()
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        def submission(supplier_id, detail_id, qty, price, note_date, note):
            return schemas.POSupplierReceiptSubmit(
                supplier_id=supplier_id,
                tanggal_nota=note_date,
                nomor_nota=note,
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=detail_id,
                    qty_diterima=Decimal(qty),
                    harga_satuan=Decimal(price),
                )],
            )

        first_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(self.supplier.id, self.po_detail.id, "2", "1100", date(2026, 12, 2), "NOTA-B1"),
            user_id=1,
            final=False,
        )
        self.db.commit()
        first_debt = self.db.get(models.HutangSupplier, first_transaction.hutang_id)
        self.assertEqual(first_transaction.total, Decimal("2200"))
        self.assertEqual(first_transaction.receipt_status, "partial")
        self.assertEqual(first_debt.tanggal, date(2026, 12, 2))
        self.assertEqual(first_debt.jatuh_tempo, date(2026, 12, 9))
        first_status = get_po_supplier_receipt_status(self.db, self.po)
        self.assertEqual(
            next(row for row in first_status["suppliers"] if row["supplier_id"] == self.supplier.id)["details"][0]["qty_sisa"],
            3,
        )
        self.assertEqual(
            next(row for row in first_status["suppliers"] if row["supplier_id"] == second_supplier.id)["receipt_status"],
            "pending",
        )

        first_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(self.supplier.id, self.po_detail.id, "1", "1200", date(2026, 12, 3), "NOTA-B2"),
            user_id=1,
            final=False,
        )
        self.db.commit()
        self.assertEqual(first_transaction.total, Decimal("3400"))
        self.assertEqual(first_debt.jatuh_tempo, date(2026, 12, 10))
        self.assertEqual(
            self.db.query(models.POSupplierReceipt)
            .filter_by(transaksi_id=first_transaction.id)
            .count(),
            2,
        )

        second_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(second_supplier.id, second_detail.id, "2", "2100", date(2026, 12, 4), "NOTA-S1"),
            user_id=1,
            final=True,
        )
        self.db.commit()
        receipt_status = get_po_supplier_receipt_status(self.db, self.po)
        statuses = {row["supplier_id"]: row["receipt_status"] for row in receipt_status["suppliers"]}
        self.assertEqual(statuses[self.supplier.id], "partial")
        self.assertEqual(statuses[second_supplier.id], "confirmed")
        self.assertEqual(second_transaction.total, Decimal("4200"))
        self.assertIsNotNone(second_transaction.receipt_finalized_at)
        self.assertEqual(
            self.db.get(models.HutangSupplier, second_transaction.hutang_id).jatuh_tempo,
            date(2026, 12, 7),
        )

    def test_final_supplier_allows_mapping_and_receipt_for_unreceived_item(self):
        second_supplier = models.Supplier(
            kode="SUP-PO-SECOND",
            nama="Supplier Sayur",
            terms_pembayaran=3,
        )
        second_item = models.MasterItem(
            kode_item="ITEM-PO-SECOND",
            nama_item="Wortel",
            satuan="kg",
        )
        third_item = models.MasterItem(
            kode_item="ITEM-PO-THIRD",
            nama_item="Daun Bawang",
            satuan="kg",
        )
        self.db.add_all([second_supplier, second_item, third_item])
        self.db.flush()
        second_detail = models.PODetail(
            po_id=self.po.id,
            item_id=second_item.id,
            supplier_id=self.supplier.id,
            nama_item_raw="Wortel",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("2000"),
        )
        third_detail = models.PODetail(
            po_id=self.po.id,
            item_id=third_item.id,
            supplier_id=second_supplier.id,
            nama_item_raw="Daun Bawang",
            qty=Decimal("1"),
            satuan="kg",
            harga_satuan=Decimal("2500"),
        )
        self.db.add_all([
            models.DapurItemSupplier(
                dapur_id=self.po.dapur_id,
                item_id=second_item.id,
                supplier_id=self.supplier.id,
            ),
            models.DapurItemSupplier(
                dapur_id=self.po.dapur_id,
                item_id=third_item.id,
                supplier_id=second_supplier.id,
            ),
            second_detail,
            third_detail,
        ])
        self.po.status = models.POStatus.approved
        self.db.flush()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        def submission(supplier_id, details, note):
            return schemas.POSupplierReceiptSubmit(
                supplier_id=supplier_id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota=note,
                details=details,
            )

        source_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(self.supplier.id, [
                schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1000"),
                ),
                schemas.POSupplierReceiptDetail(
                    po_detail_id=second_detail.id,
                    qty_diterima=Decimal("0"),
                    harga_satuan=Decimal("2000"),
                    shortage_action="stock",
                ),
            ], "NOTA-SOURCE"),
            user_id=1,
            final=True,
        )
        target_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(second_supplier.id, [
                schemas.POSupplierReceiptDetail(
                    po_detail_id=third_detail.id,
                    qty_diterima=Decimal("1"),
                    harga_satuan=Decimal("2500"),
                ),
            ], "NOTA-TARGET"),
            user_id=1,
            final=True,
        )
        self.db.commit()
        self.assertEqual(source_transaction.receipt_status, "confirmed")
        self.assertEqual(target_transaction.receipt_status, "confirmed")

        reassign_po_supplier_details(
            self.db,
            self.po,
            [(second_detail.id, second_supplier.id)],
            user_id=1,
        )
        self.db.commit()
        with self.assertRaisesRegex(ValueError, "Konfirmasikan pemindahan"):
            reassign_po_supplier_details(
                self.db,
                self.po,
                [(self.po_detail.id, second_supplier.id)],
                user_id=1,
            )

        updated_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            submission(second_supplier.id, [
                schemas.POSupplierReceiptDetail(
                    po_detail_id=third_detail.id,
                    qty_diterima=Decimal("0"),
                    harga_satuan=Decimal("2500"),
                ),
                schemas.POSupplierReceiptDetail(
                    po_detail_id=second_detail.id,
                    qty_diterima=Decimal("2"),
                    harga_satuan=Decimal("3000"),
                ),
            ], "NOTA-TARGET-2"),
            user_id=1,
            final=True,
        )
        self.db.commit()
        self.assertEqual(updated_transaction.total, Decimal("8500"))
        self.assertEqual(updated_transaction.receipt_status, "confirmed")
        self.assertEqual(
            self.db.query(models.POSupplierReceiptDetail)
            .filter_by(
                po_detail_id=second_detail.id,
                qty_diterima=Decimal("2"),
            )
            .one()
            .qty_diterima,
            Decimal("2"),
        )

    def test_pending_receipts_report_and_invoice_require_explicit_override(self):
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        report = list_pending_supplier_receipts(
            dapur_id=None,
            tanggal_dari=None,
            tanggal_sampai=None,
            db=self.db,
            current_user=SimpleNamespace(
                role=models.UserRole.admin,
                dapur_id=None,
            ),
        )
        self.assertEqual(report["total"], 1)
        self.assertEqual(report["data"][0]["supplier_belum_konfirmasi"], 1)
        self.assertEqual(report["data"][0]["nilai_estimasi"], 5000)

        with self.assertRaises(HTTPException) as error:
            generate_invoice(
                self.po.id,
                schemas.InvoiceCreate(tanggal_invoice=date(2026, 12, 2)),
                self.db,
                SimpleNamespace(id=1),
            )
        self.assertEqual(error.exception.status_code, 409)

    def test_pending_receipts_report_retries_lost_read_connection(self):
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()
        original_status_reader = get_po_supplier_receipt_status
        attempts = 0

        def fail_once_then_read(db, po):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise OperationalError(
                    "SELECT ...",
                    {},
                    Exception("Lost connection"),
                    connection_invalidated=True,
                )
            return original_status_reader(db, po)

        with patch(
            "routers.po.get_po_supplier_receipt_status",
            side_effect=fail_once_then_read,
        ), patch.object(self.engine, "dispose") as dispose:
            report = list_pending_supplier_receipts(
                dapur_id=None,
                tanggal_dari=None,
                tanggal_sampai=None,
                db=self.db,
                current_user=SimpleNamespace(
                    role=models.UserRole.admin,
                    dapur_id=None,
                ),
            )

        self.assertEqual(attempts, 2)
        self.assertEqual(report["total"], 1)
        dispose.assert_called_once_with()

    def test_shortage_cancel_adjusts_po_budget_and_draft_invoice_without_deleting_allocations(self):
        self.po.status = models.POStatus.approved
        self.po.jenis_po = models.JenisPO.bahan_baku
        self.po_detail.harga_jual = Decimal("1200")
        self.db.add(models.JadwalPM(
            dapur_id=self.po.dapur_id,
            tanggal=self.po.tanggal_po,
            jenis_porsi=models.JenisPorsi.kecil,
            jumlah_pm=10,
            pagu_harian=Decimal("10000"),
        ))
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        invoice = models.Invoice(
            nomor_invoice="INV-DRAFT-SHORTAGE",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=self.po.tanggal_po,
            subtotal=Decimal("6000"),
            total=Decimal("6000"),
            is_draft=True,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("5"),
            qty_po=Decimal("5"),
            satuan="kg",
            harga_beli=Decimal("1000"),
            harga_jual=Decimal("1200"),
            subtotal=Decimal("6000"),
        ))
        self.db.commit()
        before_budget = _terpakai_mingguan(
            self.db, self.po.dapur_id, self.po.tanggal_po
        )

        with patch("routers.invoice._generate_and_save_pdf"):
            record_po_supplier_receipt(
                self.db,
                self.po,
                schemas.POSupplierReceiptSubmit(
                    supplier_id=self.supplier.id,
                    tanggal_nota=date(2026, 12, 2),
                    nomor_nota="NOTA-CANCEL",
                    details=[schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("3"),
                        harga_satuan=Decimal("1000"),
                        shortage_action="cancel",
                    )],
                ),
                user_id=1,
                final=True,
            )
        self.db.commit()

        self.assertEqual(self.po_detail.qty, Decimal("3"))
        self.assertEqual(self.po_detail.subtotal, Decimal("3000"))
        self.assertEqual(self.po.total_nilai, Decimal("3600"))
        self.assertEqual(self.db.query(models.BelanjaPOAlokasi).count(), 1)
        allocation = self.db.query(models.BelanjaPOAlokasi).one()
        self.assertEqual(allocation.status, "shortage_resolved")
        self.assertIn("dibatalkan", allocation.keterangan)
        self.assertEqual(
            self.db.query(models.POSupplierReceiptDetail).one().qty_kurang,
            Decimal("2"),
        )
        self.assertEqual(self.db.get(models.Invoice, invoice.id).details[0].qty, Decimal("3"))
        self.assertEqual(self.db.get(models.Invoice, invoice.id).total, Decimal("3600"))
        self.assertEqual(
            _terpakai_mingguan(self.db, self.po.dapur_id, self.po.tanggal_po),
            before_budget - Decimal("2400"),
        )

    def test_shortage_due_to_warehouse_stock_keeps_po_quantity_and_records_actual_purchase(self):
        self.po.status = models.POStatus.approved
        self.po_detail.harga_jual = Decimal("1200")
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-STOCK",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("2"),
                    harga_satuan=Decimal("1000"),
                    shortage_action="stock",
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        self.assertEqual(self.po_detail.qty, Decimal("5"))
        self.assertEqual(self.po_detail.subtotal, Decimal("5000"))
        self.assertEqual(self.po.total_nilai, Decimal("6000"))
        self.assertEqual(transaction.total, Decimal("2000"))
        allocation = self.db.query(models.BelanjaPOAlokasi).one()
        self.assertEqual(allocation.qty_alokasi, Decimal("2"))
        self.assertEqual(allocation.status, "shortage_resolved")
        self.assertIn("qty PO dipertahankan", allocation.keterangan)
        receipt_detail = self.db.query(models.POSupplierReceiptDetail).one()
        self.assertEqual(receipt_detail.qty_kurang, Decimal("3"))
        self.assertEqual(receipt_detail.shortage_action, "stock")

        health = _po_purchase_health(self.db, self.po)
        self.assertEqual(health["items"][0]["qty_terbeli"], 2)
        self.assertEqual(health["items"][0]["qty_rencana"], 5)
        self.assertEqual(health["items"][0]["qty_tidak_dibeli_stok_gudang"], 3)
        self.assertEqual(health["items"][0]["status"], "selesai_stok_gudang")
        receipt_status = get_po_supplier_receipt_status(self.db, self.po)
        supplier_receipt = receipt_status["suppliers"][0]
        self.assertFalse(supplier_receipt["has_remaining_qty"])
        self.assertEqual(supplier_receipt["details"][0]["qty_sisa_nota"], 0)
        self.assertEqual(
            supplier_receipt["details"][0]["qty_tidak_dibeli_stok_gudang"],
            3,
        )
        self.assertEqual(supplier_receipt["details"][0]["shortage_action"], "stock")

    def test_quantity_edit_reopens_final_receipt_for_remaining_supplier_qty(self):
        self.po.status = models.POStatus.approved
        self.po_detail.harga_jual = Decimal("1200")
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-STOCK-INITIAL",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("2"),
                    harga_satuan=Decimal("1000"),
                    shortage_action="stock",
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        invoice = models.Invoice(
            nomor_invoice="INV-PO-REOPEN",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 2),
            subtotal=Decimal("6000"),
            total=Decimal("6000"),
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        invoice_detail = models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("5"),
            qty_po=Decimal("5"),
            satuan="kg",
            harga_beli=Decimal("1000"),
            harga_jual=Decimal("1200"),
            subtotal=Decimal("6000"),
        )
        self.db.add(invoice_detail)
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            update_po_detail(
                self.po_detail.id,
                schemas.PODetailUpdate(qty=Decimal("6")),
                self.db,
                SimpleNamespace(id=1),
            )

        status = get_po_supplier_receipt_status(self.db, self.po)
        self.assertEqual(transaction.receipt_status, "partial")
        self.assertTrue(status["suppliers"][0]["has_remaining_qty"])
        self.assertEqual(status["suppliers"][0]["details"][0]["qty_sisa"], 1)
        self.assertEqual(invoice_detail.qty, Decimal("6"))
        self.assertEqual(invoice.total, Decimal("7200.0"))

        record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 3),
                nomor_nota="NOTA-STOCK-SUPPLEMENT",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("1"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        self.assertEqual(transaction.receipt_status, "confirmed")
        self.assertEqual(transaction.total, Decimal("3000.00"))
        self.assertFalse(
            get_po_supplier_receipt_status(self.db, self.po)["suppliers"][0]["has_remaining_qty"]
        )

    def test_invoiced_quantity_edit_can_be_below_confirmed_purchase_qty(self):
        self.po.status = models.POStatus.invoiced
        self.po_detail.qty = Decimal("5")
        self.po_detail.harga_satuan = Decimal("1000")
        self.po_detail.harga_jual = Decimal("1200")
        invoice = models.Invoice(
            nomor_invoice="INV-PO-QTY-CORRECTION",
            po_id=self.po.id,
            dapur_id=self.po.dapur_id,
            tanggal_invoice=date(2026, 12, 2),
            subtotal=Decimal("6000"),
            total=Decimal("6000"),
            status=models.InvoiceStatus.unpaid,
            is_draft=False,
        )
        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-PO-QTY-CORRECTION",
            tanggal_belanja=date(2026, 12, 2),
            supplier_id=self.supplier.id,
            total=Decimal("5000"),
            status=models.BelanjaStatus.lunas,
            auto_po_id=self.po.id,
            receipt_confirmed_at=datetime(2026, 12, 2),
            receipt_status="confirmed",
        )
        self.db.add_all([invoice, transaction])
        self.db.flush()
        invoice_detail = models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=0,
            po_detail_id=self.po_detail.id,
            nama_item="Beras",
            qty=Decimal("5"),
            qty_po=Decimal("5"),
            satuan="kg",
            harga_beli=Decimal("1000"),
            harga_jual=Decimal("1200"),
            subtotal=Decimal("6000"),
        )
        purchase_detail = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            item_id=self.item.id,
            nama_item="Beras",
            satuan="kg",
            qty_beli=Decimal("5"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("5000"),
        )
        self.db.add_all([invoice_detail, purchase_detail])
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=purchase_detail.id,
            po_id=self.po.id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal("5"),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal("5000"),
        ))
        self.db.commit()

        with patch("routers.invoice._generate_and_save_pdf"):
            update_po_detail(
                self.po_detail.id,
                schemas.PODetailUpdate(qty=Decimal("3")),
                self.db,
                SimpleNamespace(id=1),
            )

        self.assertEqual(self.po_detail.qty, Decimal("3"))
        self.assertEqual(invoice_detail.qty, Decimal("3"))
        self.assertEqual(invoice_detail.qty_po, Decimal("3"))
        self.assertEqual(invoice_detail.subtotal, Decimal("3600"))
        self.assertEqual(invoice.total, Decimal("3600"))
        self.assertEqual(purchase_detail.qty_beli, Decimal("5"))

    def test_shortage_follow_up_keeps_receipt_open_for_later_note(self):
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        first = schemas.POSupplierReceiptSubmit(
            supplier_id=self.supplier.id,
            tanggal_nota=date(2026, 12, 2),
            nomor_nota="NOTA-FOLLOW-UP-1",
            details=[schemas.POSupplierReceiptDetail(
                po_detail_id=self.po_detail.id,
                qty_diterima=Decimal("3"),
                harga_satuan=Decimal("1000"),
                shortage_action="follow_up",
            )],
        )
        transaction = record_po_supplier_receipt(
            self.db, self.po, first, user_id=1, final=True
        )
        self.db.commit()
        self.assertEqual(transaction.receipt_status, "partial")
        self.assertIsNone(transaction.receipt_finalized_at)
        self.assertEqual(self.po_detail.qty, Decimal("5"))

        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 3),
                nomor_nota="NOTA-FOLLOW-UP-2",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("2"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()
        self.assertEqual(transaction.receipt_status, "confirmed")
        self.assertEqual(
            self.db.query(models.BelanjaPOAlokasi)
            .filter_by(po_detail_id=self.po_detail.id)
            .with_entities(models.BelanjaPOAlokasi.qty_alokasi)
            .all(),
            [(Decimal("3.000"),), (Decimal("2.000"),)],
        )

    def test_shortage_can_transfer_to_later_draft_po_in_same_kitchen(self):
        self.po.status = models.POStatus.approved
        self.po_detail.harga_jual = Decimal("1200")
        target_po = models.PurchaseOrder(
            nomor_po="PO-SUPPLIER-NEXT",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 5),
            status=models.POStatus.draft,
            jenis_po=models.JenisPO.bahan_baku,
        )
        self.db.add(target_po)
        self.db.flush()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-TRANSFER",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("3"),
                    harga_satuan=Decimal("1000"),
                    shortage_action="transfer",
                    target_po_id=target_po.id,
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        self.assertEqual(self.po_detail.qty, Decimal("3"))
        moved_detail = self.db.query(models.PODetail).filter_by(po_id=target_po.id).one()
        self.assertEqual(moved_detail.qty, Decimal("2"))
        self.assertEqual(moved_detail.item_id, self.item.id)
        self.assertEqual(moved_detail.supplier_id, self.supplier.id)
        self.assertEqual(target_po.total_nilai, Decimal("2400"))
        self.assertEqual(
            self.db.query(models.POSupplierReceiptDetail).one().shortage_action,
            "transfer",
        )

    def test_price_propagation_updates_only_unconfirmed_future_po_buy_prices(self):
        self.po.status = models.POStatus.approved
        self.po_detail.harga_jual = Decimal("1200")
        target_po = models.PurchaseOrder(
            nomor_po="PO-PRICE-PENDING",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 5),
            status=models.POStatus.approved,
            jenis_po=models.JenisPO.bahan_baku,
        )
        confirmed_po = models.PurchaseOrder(
            nomor_po="PO-PRICE-CONFIRMED",
            dapur_id=self.po.dapur_id,
            tanggal_po=date(2026, 12, 7),
            status=models.POStatus.approved,
            jenis_po=models.JenisPO.bahan_baku,
        )
        self.db.add_all([target_po, confirmed_po])
        self.db.flush()
        target_detail = models.PODetail(
            po_id=target_po.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("5"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
            harga_jual=Decimal("1200"),
        )
        confirmed_detail = models.PODetail(
            po_id=confirmed_po.id,
            item_id=self.item.id,
            nama_item_raw="Beras",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("1000"),
            harga_jual=Decimal("1200"),
        )
        self.db.add_all([target_detail, confirmed_detail])
        self.db.flush()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        create_provisional_supplier_purchases(self.db, target_po, user_id=1)
        create_provisional_supplier_purchases(self.db, confirmed_po, user_id=1)
        self.db.commit()

        record_po_supplier_receipt(
            self.db,
            confirmed_po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 8),
                nomor_nota="NOTA-CONFIRMED",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=confirmed_detail.id,
                    qty_diterima=Decimal("2"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()

        paid_invoice = models.Invoice(
            nomor_invoice="INV-PAID-PRICE",
            po_id=target_po.id,
            dapur_id=target_po.dapur_id,
            tanggal_invoice=target_po.tanggal_po,
            subtotal=Decimal("6000"),
            total=Decimal("6000"),
            status=models.InvoiceStatus.paid,
        )
        self.db.add(paid_invoice)
        self.db.flush()
        paid_invoice_detail = models.InvoiceDetail(
            invoice_id=paid_invoice.id,
            urutan=0,
            po_detail_id=target_detail.id,
            nama_item="Beras",
            qty=Decimal("5"),
            qty_po=Decimal("5"),
            satuan="kg",
            harga_beli=Decimal("1000"),
            harga_jual=Decimal("1200"),
            subtotal=Decimal("6000"),
        )
        self.db.add(paid_invoice_detail)
        self.db.commit()

        source_transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id,
            supplier_id=self.supplier.id,
        ).one()
        record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-PRICE-CHANGE",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1300"),
                )],
            ),
            user_id=1,
            final=True,
        )
        self.db.commit()
        source_receipt = self.db.query(models.POSupplierReceipt).filter_by(
            transaksi_id=source_transaction.id
        ).order_by(models.POSupplierReceipt.id.desc()).first()

        impacts = build_po_price_impacts(self.db, source_receipt.id)
        self.assertEqual(len(impacts), 1)
        self.assertEqual(impacts[0]["harga_lama"], 1000)
        self.assertEqual(impacts[0]["harga_baru"], 1300)
        self.assertTrue(impacts[0]["margin_warnings"])
        self.assertEqual(
            [row["po_id"] for row in impacts[0]["po_terdampak"]],
            [target_po.id],
        )

        result = apply_po_price_impacts(
            self.db, source_receipt.id, [target_po.id], user_id=1
        )
        self.db.commit()

        self.assertEqual(result["updated_details"], 1)
        self.assertEqual(target_detail.harga_satuan, Decimal("1300"))
        self.assertEqual(target_detail.harga_jual, Decimal("1200"))
        target_transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=target_po.id,
            supplier_id=self.supplier.id,
        ).one()
        target_debt = self.db.get(models.HutangSupplier, target_transaction.hutang_id)
        self.assertEqual(target_transaction.total, Decimal("6500"))
        self.assertEqual(target_debt.jumlah, Decimal("6500"))
        self.assertEqual(paid_invoice.total, Decimal("6000"))
        self.assertEqual(paid_invoice_detail.harga_jual, Decimal("1200"))
        audit = self.db.query(models.PerubahanHargaLog).one()
        self.assertEqual(audit.harga_lama, Decimal("1000"))
        self.assertEqual(audit.harga_baru, Decimal("1300"))
        self.assertEqual(audit.sumber_nota, "NOTA-PRICE-CHANGE")
        self.assertEqual(audit.po_terdampak, f"[{target_po.id}]")

    def test_same_item_can_resolve_to_different_suppliers_per_dapur(self):
        second_dapur = models.Dapur(kode="D-PO-2", nama="Dapur Bakung")
        second_supplier = models.Supplier(kode="SUP-PO-2", nama="Supplier Bakung")
        self.db.add_all([second_dapur, second_supplier])
        self.db.flush()
        self.db.add(models.DapurItemSupplier(
            dapur_id=second_dapur.id,
            item_id=self.item.id,
            supplier_id=second_supplier.id,
        ))
        second_po = models.PurchaseOrder(
            nomor_po="PO-SUPPLIER-2",
            dapur_id=second_dapur.id,
            tanggal_po=date(2026, 12, 1),
        )
        self.db.add(second_po)
        self.db.flush()
        second_detail = models.PODetail(
            po_id=second_po.id,
            item_id=self.item.id,
            nama_item_raw="Ayam",
            qty=Decimal("2"),
            harga_satuan=Decimal("3000"),
        )
        self.db.add(second_detail)
        self.db.commit()

        self.assertEqual(
            resolve_supplier_for_po_detail(self.db, self.po_detail, self.po.dapur_id).id,
            self.supplier.id,
        )
        self.assertEqual(
            resolve_supplier_for_po_detail(self.db, second_detail, second_dapur.id).id,
            second_supplier.id,
        )

    def test_selected_supplier_on_po_detail_overrides_dapur_default(self):
        selected_supplier = models.Supplier(
            kode="SUP-PO-SELECTED",
            nama="Supplier Pilihan PO",
        )
        self.db.add(selected_supplier)
        self.db.flush()
        self.po_detail.supplier_id = selected_supplier.id
        self.db.commit()

        self.assertEqual(
            resolve_supplier_for_po_detail(self.db, self.po_detail, self.po.dapur_id).id,
            selected_supplier.id,
        )

    def test_supplier_history_is_scoped_to_the_po_dapur(self):
        self.db.query(models.DapurItemSupplier).delete()
        other_dapur = models.Dapur(kode="D-PO-3", nama="Dapur Tegalsari")
        other_supplier = models.Supplier(kode="SUP-PO-3", nama="Supplier Tegalsari")
        self.db.add_all([other_dapur, other_supplier])
        self.db.flush()
        self._record_historical_purchase(other_dapur.id, other_supplier, "OTHER")
        self.db.commit()

        self.assertIsNone(
            resolve_supplier_for_po_detail(self.db, self.po_detail, self.po.dapur_id)
        )

        self._record_historical_purchase(self.po.dapur_id, self.supplier, "SAME")
        self.db.commit()
        self.assertEqual(
            resolve_supplier_for_po_detail(self.db, self.po_detail, self.po.dapur_id).id,
            self.supplier.id,
        )

    def test_supplier_recommendation_uses_latest_actual_purchase(self):
        self.db.query(models.DapurItemSupplier).delete()
        newer_supplier = models.Supplier(kode="SUP-PO-NEW", nama="Supplier Terbaru")
        self.db.add(newer_supplier)
        self.db.flush()
        self._record_historical_purchase(
            self.po.dapur_id,
            self.supplier,
            "OLDER",
            purchase_date=date(2026, 10, 20),
        )
        self._record_historical_purchase(
            self.po.dapur_id,
            newer_supplier,
            "NEWER",
            purchase_date=date(2026, 11, 20),
        )
        self.db.commit()

        recommendation = recommend_suppliers_for_items(
            self.db,
            self.po.dapur_id,
            {self.item.id},
            self.po.tanggal_po,
        )[self.item.id]

        self.assertEqual(recommendation["supplier_id"], newer_supplier.id)
        self.assertEqual(recommendation["supplier_nama"], "Supplier Terbaru")
        self.assertEqual(recommendation["tanggal_belanja"], date(2026, 11, 20))
        self.assertEqual(recommendation["source"], "histori_transaksi_terakhir")

        response = recommend_po_suppliers(
            self.po.dapur_id,
            self.po.tanggal_po,
            self.db,
            SimpleNamespace(role=models.UserRole.admin_koperasi, dapur_id=None),
        )
        api_recommendation = next(
            item for item in response["recommendations"]
            if item["item_id"] == self.item.id
        )
        self.assertEqual(api_recommendation["supplier_id"], newer_supplier.id)

    def test_future_supplier_preference_overrides_history_without_changing_current_po(self):
        self._record_historical_purchase(
            self.po.dapur_id,
            self.supplier,
            "OLD-SUPPLIER",
            purchase_date=date(2026, 11, 20),
        )
        new_supplier = models.Supplier(
            kode="SUP-PO-FUTURE",
            nama="Supplier Minyak Baru",
        )
        self.db.add(new_supplier)
        self.db.commit()

        response = save_po_future_supplier_preference(
            self.po.id,
            schemas.POSupplierMappingCreate(
                po_detail_id=self.po_detail.id,
                supplier_id=new_supplier.id,
            ),
            self.db,
            SimpleNamespace(
                id=1,
                role=models.UserRole.admin,
                dapur_id=None,
            ),
        )

        recommendation = recommend_suppliers_for_items(
            self.db,
            self.po.dapur_id,
            {self.item.id},
            date(2026, 12, 10),
        )[self.item.id]
        self.assertEqual(self.po_detail.supplier_id, self.supplier.id)
        self.assertEqual(recommendation["supplier_id"], new_supplier.id)
        self.assertEqual(recommendation["source"], "pemetaan_dapur")
        self.assertEqual(
            response["item_supplier_preferences"][0]["supplier_id"],
            new_supplier.id,
        )

    def test_confirmed_supplier_reassignment_splits_receipt_and_paid_amount_by_item(self):
        target_supplier = models.Supplier(
            kode="SUP-PO-TRANSFER",
            nama="Supplier Baru",
        )
        other_item = models.MasterItem(
            kode_item="ITEM-PO-TRANSFER-OTHER",
            nama_item="Tepung",
            satuan="kg",
        )
        self.db.add_all([target_supplier, other_item])
        self.db.flush()
        other_detail = models.PODetail(
            po_id=self.po.id,
            item_id=other_item.id,
            supplier_id=self.supplier.id,
            nama_item_raw="Tepung",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("2000"),
        )
        self.db.add_all([
            models.DapurItemSupplier(
                dapur_id=self.po.dapur_id,
                item_id=other_item.id,
                supplier_id=self.supplier.id,
            ),
            other_detail,
        ])
        self.po.status = models.POStatus.approved
        self.db.flush()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="NOTA-TRANSFER",
                details=[
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=self.po_detail.id,
                        qty_diterima=Decimal("5"),
                        harga_satuan=Decimal("1000"),
                    ),
                    schemas.POSupplierReceiptDetail(
                        po_detail_id=other_detail.id,
                        qty_diterima=Decimal("2"),
                        harga_satuan=Decimal("2000"),
                    ),
                ],
            ),
            user_id=1,
            final=True,
        )
        debt = self.db.get(models.HutangSupplier, transaction.hutang_id)
        debt.jumlah_terbayar = Decimal("9000")
        debt.sisa = Decimal(0)
        debt.status = models.HutangStatus.lunas
        transaction.status = models.BelanjaStatus.lunas
        self.db.add(models.PembayaranHutang(
            hutang_id=debt.id,
            tanggal_bayar=date(2026, 12, 2),
            jumlah_bayar=Decimal("9000"),
            metode="transfer",
            referensi="TRF-TRANSFER",
            catatan="Pembayaran nota",
            created_by=1,
        ))
        self.db.commit()
        stale_allocation = self.db.query(models.BelanjaPOAlokasi).filter(
            models.BelanjaPOAlokasi.po_detail_id == self.po_detail.id,
            models.BelanjaPOAlokasi.po_id == self.po.id,
        ).one()
        stale_transaction_detail = stale_allocation.detail
        self.db.delete(stale_allocation)
        self.db.delete(stale_transaction_detail)
        self.db.commit()

        with self.assertRaisesRegex(ValueError, "Konfirmasikan pemindahan"):
            reassign_po_supplier_details(
                self.db,
                self.po,
                [(self.po_detail.id, target_supplier.id)],
                user_id=1,
            )

        reassign_po_supplier_details(
            self.db,
            self.po,
            [(self.po_detail.id, target_supplier.id)],
            user_id=1,
            confirmed_recorded_transfer=True,
        )
        self.db.commit()

        self.assertEqual(self.po_detail.supplier_id, target_supplier.id)
        target_transaction = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.supplier_id == target_supplier.id,
            models.TransaksiBelanja.auto_po_id.is_(None),
        ).one()
        self.assertEqual(target_transaction.total, Decimal("5000"))
        target_allocation = self.db.query(models.BelanjaPOAlokasi).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).filter(
            models.BelanjaPOAlokasi.po_detail_id == self.po_detail.id,
            models.TransaksiBelanjDetail.transaksi_id == target_transaction.id,
        ).one()
        self.assertEqual(target_allocation.qty_alokasi, Decimal("5"))

        source_transaction = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.id == transaction.id
        ).one()
        self.assertEqual(source_transaction.total, Decimal("4000"))
        self.assertEqual(
            self.db.query(models.BelanjaPOAlokasi).filter(
                models.BelanjaPOAlokasi.po_detail_id == other_detail.id,
                models.BelanjaPOAlokasi.detail_id.in_(
                    self.db.query(models.TransaksiBelanjDetail.id).filter(
                        models.TransaksiBelanjDetail.transaksi_id == source_transaction.id
                    )
                ),
            ).count(),
            1,
        )

        target_debt = self.db.get(models.HutangSupplier, target_transaction.hutang_id)
        self.assertEqual(target_debt.jumlah, Decimal("5000"))
        self.assertEqual(target_debt.jumlah_terbayar, Decimal("5000"))
        self.assertEqual(
            sum(
                (payment.jumlah_bayar for payment in target_debt.pembayaran_list),
                Decimal(0),
            ),
            Decimal("5000"),
        )
        self.assertEqual(debt.jumlah, Decimal("4000"))
        self.assertEqual(debt.jumlah_terbayar, Decimal("4000"))
        self.assertEqual(
            sum(
                (payment.jumlah_bayar for payment in debt.pembayaran_list),
                Decimal(0),
            ),
            Decimal("4000"),
        )
        moved_receipt = self.db.query(models.POSupplierReceipt).filter(
            models.POSupplierReceipt.transaksi_id == target_transaction.id
        ).one()
        self.assertEqual(moved_receipt.supplier_id, target_supplier.id)
        self.assertEqual(
            self.db.query(models.POSupplierReceiptDetail).filter(
                models.POSupplierReceiptDetail.receipt_id == moved_receipt.id,
                models.POSupplierReceiptDetail.po_detail_id == self.po_detail.id,
            ).count(),
            1,
        )

        health = _po_purchase_health(self.db, self.po)
        purchased = next(
            item for item in health["items"]
            if item["po_detail_id"] == self.po_detail.id
        )
        self.assertEqual(purchased["qty_terbeli"], 5)

    def test_confirmed_supplier_reassignment_recovers_note_missing_from_source_total(self):
        target_supplier = models.Supplier(
            kode="SUP-PO-ORPHAN",
            nama="Nurhadi",
        )
        self.db.add(target_supplier)
        self.db.flush()
        self.po.status = models.POStatus.approved
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        source_transaction = record_po_supplier_receipt(
            self.db,
            self.po,
            schemas.POSupplierReceiptSubmit(
                supplier_id=self.supplier.id,
                tanggal_nota=date(2026, 12, 2),
                nomor_nota="AUTO-NOTA-ORPHAN",
                details=[schemas.POSupplierReceiptDetail(
                    po_detail_id=self.po_detail.id,
                    qty_diterima=Decimal("5"),
                    harga_satuan=Decimal("1000"),
                )],
            ),
            user_id=1,
            final=True,
        )
        source_debt = self.db.get(
            models.HutangSupplier,
            source_transaction.hutang_id,
        )
        receipt_detail = self.db.query(models.POSupplierReceiptDetail).join(
            models.POSupplierReceipt,
            models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
        ).filter(
            models.POSupplierReceipt.po_id == self.po.id,
            models.POSupplierReceiptDetail.po_detail_id == self.po_detail.id,
        ).one()
        self.db.query(models.BelanjaPOAlokasi).filter(
            models.BelanjaPOAlokasi.po_detail_id == self.po_detail.id
        ).delete(synchronize_session=False)
        self.db.query(models.TransaksiBelanjDetail).filter(
            models.TransaksiBelanjDetail.transaksi_id == source_transaction.id
        ).delete(synchronize_session=False)
        source_transaction.total = Decimal(0)
        source_debt.jumlah = Decimal(0)
        source_debt.jumlah_terbayar = Decimal(0)
        source_debt.sisa = Decimal(0)
        source_debt.status = models.HutangStatus.lunas
        self.db.commit()

        reassign_po_supplier_details(
            self.db,
            self.po,
            [(self.po_detail.id, target_supplier.id)],
            user_id=1,
            confirmed_recorded_transfer=True,
        )
        self.db.commit()

        target_transaction = self.db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.supplier_id == target_supplier.id,
            models.TransaksiBelanja.auto_po_id.is_(None),
        ).one()
        self.assertEqual(target_transaction.total, receipt_detail.subtotal)
        target_debt = self.db.get(models.HutangSupplier, target_transaction.hutang_id)
        self.assertEqual(target_debt.jumlah_terbayar, receipt_detail.subtotal)
        correction_payment = self.db.query(models.PembayaranHutang).filter(
            models.PembayaranHutang.hutang_id == target_debt.id
        ).one()
        self.assertEqual(correction_payment.metode, "Koreksi supplier")
        self.assertIn("sudah dilakukan", correction_payment.catatan)
        self.assertEqual(source_transaction.total, Decimal(0))
        self.assertEqual(receipt_detail.receipt_id, self.db.query(
            models.POSupplierReceipt.id
        ).filter_by(transaksi_id=target_transaction.id).scalar())

    def test_receipt_form_can_reassign_one_item_and_save_default_for_future_pos(self):
        other_item = models.MasterItem(
            kode_item="ITEM-PO-TEPUNG",
            nama_item="Tepung",
            satuan="kg",
        )
        new_supplier = models.Supplier(
            kode="SUP-PO-TEPUNG",
            nama="Supplier Tepung",
            terms_pembayaran=14,
        )
        self.db.add_all([other_item, new_supplier])
        self.db.flush()
        self.db.add(models.DapurItemSupplier(
            dapur_id=self.po.dapur_id,
            item_id=other_item.id,
            supplier_id=self.supplier.id,
        ))
        other_detail = models.PODetail(
            po_id=self.po.id,
            supplier_id=self.supplier.id,
            item_id=other_item.id,
            nama_item_raw="Tepung",
            qty=Decimal("2"),
            satuan="kg",
            harga_satuan=Decimal("500"),
        )
        self.po_detail.supplier_id = self.supplier.id
        self.po.status = models.POStatus.approved
        self.db.add(other_detail)
        self.db.commit()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        result = reassign_po_supplier_mappings(
            self.po.id,
            schemas.POSupplierReassignmentRequest(mappings=[
                schemas.POSupplierMappingCreate(
                    po_detail_id=self.po_detail.id,
                    supplier_id=new_supplier.id,
                ),
            ]),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )

        transactions = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).all()
        transaction_by_supplier = {
            transaction.supplier_id: transaction for transaction in transactions
        }
        self.assertEqual(set(transaction_by_supplier), {self.supplier.id, new_supplier.id})
        self.assertEqual(transaction_by_supplier[self.supplier.id].total, Decimal("1000.00"))
        self.assertEqual(transaction_by_supplier[new_supplier.id].total, Decimal("5000.00"))
        self.assertEqual(
            {
                detail.item_id
                for detail in transaction_by_supplier[self.supplier.id].details
            },
            {other_item.id},
        )
        debts = self.db.query(models.HutangSupplier).filter_by(po_id=self.po.id).all()
        self.assertEqual(len(debts), 2)
        self.assertEqual(
            {debt.supplier_id: debt.jumlah for debt in debts},
            {self.supplier.id: Decimal("1000.00"), new_supplier.id: Decimal("5000.00")},
        )
        preferences = {
            item["item_id"]: item["supplier_id"]
            for item in result["item_supplier_preferences"]
        }
        self.assertEqual(preferences[self.item.id], new_supplier.id)
        self.assertEqual(
            preferences[other_item.id],
            self.supplier.id,
        )
        recommendation = recommend_suppliers_for_items(
            self.db,
            self.po.dapur_id,
            {self.item.id},
            date(2026, 12, 10),
        )
        self.assertEqual(recommendation[self.item.id]["supplier_id"], new_supplier.id)
        self.assertEqual(
            self.db.get(models.PODetail, self.po_detail.id).supplier_id,
            new_supplier.id,
        )

    def test_receipt_mapping_reassignment_removes_empty_source_transaction(self):
        new_supplier = models.Supplier(
            kode="SUP-PO-ONLY-ITEM",
            nama="Supplier Baru",
        )
        self.db.add(new_supplier)
        self.po_detail.supplier_id = self.supplier.id
        self.po.status = models.POStatus.approved
        self.db.commit()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        self.db.commit()

        reassign_po_supplier_mappings(
            self.po.id,
            schemas.POSupplierReassignmentRequest(mappings=[
                schemas.POSupplierMappingCreate(
                    po_detail_id=self.po_detail.id,
                    supplier_id=new_supplier.id,
                ),
            ]),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )

        transactions = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).all()
        debts = self.db.query(models.HutangSupplier).filter_by(po_id=self.po.id).all()
        self.assertEqual([transaction.supplier_id for transaction in transactions], [new_supplier.id])
        self.assertEqual([debt.supplier_id for debt in debts], [new_supplier.id])

    def test_receipt_mapping_reassignment_allows_unreceived_item_after_receipt_started(self):
        new_supplier = models.Supplier(
            kode="SUP-PO-RECEIPT-LOCK",
            nama="Supplier Pengganti",
        )
        self.db.add(new_supplier)
        self.po_detail.supplier_id = self.supplier.id
        self.po.status = models.POStatus.approved
        self.db.commit()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            auto_po_id=self.po.id
        ).one()
        transaction.receipt_status = "partial"
        self.db.commit()

        reassign_po_supplier_mappings(
            self.po.id,
            schemas.POSupplierReassignmentRequest(mappings=[
                schemas.POSupplierMappingCreate(
                    po_detail_id=self.po_detail.id,
                    supplier_id=new_supplier.id,
                ),
            ]),
            self.db,
            SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
        )
        self.assertEqual(
            self.db.get(models.PODetail, self.po_detail.id).supplier_id,
            new_supplier.id,
        )

    def test_receipt_mapping_reassignment_rejects_debt_with_payment(self):
        new_supplier = models.Supplier(
            kode="SUP-PO-PAID-LOCK",
            nama="Supplier Pengganti",
        )
        self.db.add(new_supplier)
        self.po_detail.supplier_id = self.supplier.id
        self.po.status = models.POStatus.approved
        self.db.commit()
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        debt = self.db.query(models.HutangSupplier).filter_by(po_id=self.po.id).one()
        debt.jumlah_terbayar = Decimal("100")
        debt.sisa = Decimal("4900")
        debt.status = models.HutangStatus.sebagian
        self.db.commit()

        with self.assertRaises(HTTPException) as raised:
            reassign_po_supplier_mappings(
                self.po.id,
                schemas.POSupplierReassignmentRequest(mappings=[
                    schemas.POSupplierMappingCreate(
                        po_detail_id=self.po_detail.id,
                        supplier_id=new_supplier.id,
                    ),
                ]),
                self.db,
                SimpleNamespace(id=1, role=models.UserRole.admin, dapur_id=None),
            )

        self.assertEqual(raised.exception.status_code, 400)
        self.assertEqual(
            self.db.get(models.PODetail, self.po_detail.id).supplier_id,
            self.supplier.id,
        )

    def test_repeated_approval_does_not_duplicate_estimated_debt(self):
        create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )
        self.db.commit()

        create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )
        self.db.commit()

        self.assertEqual(self.db.query(models.TransaksiBelanja).count(), 1)
        self.assertEqual(self.db.query(models.HutangSupplier).count(), 1)

    def test_receipt_cannot_reduce_debt_below_payments_already_recorded(self):
        create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )
        self.db.commit()
        debt = self.db.query(models.HutangSupplier).one()
        debt.jumlah_terbayar = Decimal("4000")
        debt.sisa = Decimal("1000")
        self.db.commit()

        with self.assertRaisesRegex(ValueError, "lebih kecil dari pembayaran"):
            confirm_po_supplier_receipt(
                self.db,
                self.po,
                schemas.POSupplierReceiptConfirm(
                    supplier_id=self.supplier.id,
                    tanggal_terima=date(2026, 12, 2),
                    nomor_nota="NOTA-12",
                    details=[
                        schemas.POSupplierReceiptDetail(
                            po_detail_id=self.po_detail.id,
                            qty_diterima=Decimal("3"),
                            harga_satuan=Decimal("1000"),
                        ),
                    ],
                ),
                user_id=1,
            )
        self.db.rollback()
        self.assertEqual(self.db.query(models.HutangSupplier).one().jumlah, Decimal("5000"))

    def test_migration_aligns_existing_po_debt_and_estimate_dates(self):
        create_provisional_supplier_purchases(self.db, self.po, user_id=1)
        transaction = self.db.query(models.TransaksiBelanja).one()
        debt = self.db.query(models.HutangSupplier).one()
        transaction.tanggal_belanja = date(2026, 12, 3)
        debt.tanggal = date(2026, 12, 3)
        debt.jatuh_tempo = date(2026, 12, 10)
        self.db.commit()

        with self.engine.begin() as connection:
            migrate_po_supplier_debt_dates(connection)

        self.db.expire_all()
        self.assertEqual(transaction.tanggal_belanja, self.po.tanggal_po)
        self.assertEqual(debt.tanggal, self.po.tanggal_po)
        self.assertEqual(debt.jatuh_tempo, self.po.tanggal_po + timedelta(days=7))

    def test_migration_adds_supplier_to_existing_po_details(self):
        legacy_engine = create_engine("sqlite:///:memory:")
        with legacy_engine.begin() as connection:
            connection.execute(text("CREATE TABLE supplier (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE po_detail (id INTEGER PRIMARY KEY)"))
            migrate_po_detail_supplier_id(connection)
            columns = {
                column["name"] for column in inspect(connection).get_columns("po_detail")
            }
        legacy_engine.dispose()

        self.assertIn("supplier_id", columns)

    def test_migration_adds_supplier_to_existing_invoice_details(self):
        legacy_engine = create_engine("sqlite:///:memory:")
        with legacy_engine.begin() as connection:
            connection.execute(text("CREATE TABLE supplier (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE invoice_detail (id INTEGER PRIMARY KEY)"))
            migrate_invoice_detail_supplier_id(connection)
            migrate_invoice_detail_supplier_id(connection)
            columns = {
                column["name"]: column
                for column in inspect(connection).get_columns("invoice_detail")
            }
        legacy_engine.dispose()

        self.assertIn("supplier_id", columns)
        self.assertTrue(columns["supplier_id"]["nullable"])

    def test_migration_adds_supplier_to_existing_invoice_details(self):
        legacy_engine = create_engine("sqlite:///:memory:")
        with legacy_engine.begin() as connection:
            connection.execute(text("CREATE TABLE supplier (id INTEGER PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE invoice_detail (id INTEGER PRIMARY KEY)"))
            migrate_invoice_detail_supplier_id(connection)
            migrate_invoice_detail_supplier_id(connection)
            columns = {
                column["name"]: column
                for column in inspect(connection).get_columns("invoice_detail")
            }
        legacy_engine.dispose()

        self.assertIn("supplier_id", columns)
        self.assertTrue(columns["supplier_id"]["nullable"])

    def test_shortage_migration_adds_compatible_history_columns(self):
        legacy_engine = create_engine("sqlite:///:memory:")
        with legacy_engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE belanja_po_alokasi (id INTEGER PRIMARY KEY)"
            ))
            connection.execute(text(
                "CREATE TABLE po_supplier_receipt_detail (id INTEGER PRIMARY KEY)"
            ))
            migrate_po_supplier_shortage_tracking(connection)
            allocation_columns = {
                column["name"]
                for column in inspect(connection).get_columns("belanja_po_alokasi")
            }
            receipt_columns = {
                column["name"]
                for column in inspect(connection).get_columns("po_supplier_receipt_detail")
            }
        legacy_engine.dispose()

        self.assertIn("status", allocation_columns)
        self.assertIn("keterangan", allocation_columns)
        self.assertIn("qty_kurang", receipt_columns)
        self.assertIn("faktor_konversi", receipt_columns)
        self.assertIn("shortage_action", receipt_columns)
        self.assertIn("target_po_id", receipt_columns)


if __name__ == "__main__":
    unittest.main()
