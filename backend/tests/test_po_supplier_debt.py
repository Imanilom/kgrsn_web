import unittest
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker

import models
import schemas
from database import (
    Base,
    migrate_po_detail_supplier_id,
    migrate_po_supplier_debt_dates,
)
from routers.po import _po_purchase_health, recommend_po_suppliers
from services.po_supplier_debt import (
    confirm_po_supplier_receipt,
    create_provisional_supplier_purchases,
    recommend_suppliers_for_items,
    resolve_supplier_for_po_detail,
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

    def test_unmatched_supplier_prevents_automatic_debt_creation(self):
        self.db.query(models.DapurItemSupplier).delete()
        self.db.commit()

        unresolved = create_provisional_supplier_purchases(
            self.db, self.po, user_id=1
        )

        self.assertEqual(unresolved[0]["nama_item"], "Beras")
        self.assertEqual(self.db.query(models.TransaksiBelanja).count(), 0)
        self.assertEqual(self.db.query(models.HutangSupplier).count(), 0)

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


if __name__ == "__main__":
    unittest.main()
