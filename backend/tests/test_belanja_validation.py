import unittest
from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.belanja import (
    _validate_belanja_allocations,
    belanja_ringkasan_mingguan,
    create_belanja,
)
from routers.po import _po_purchase_health, get_po_belanja_status, get_po_health_overview


class BelanjaAllocationValidationTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        dapur = models.Dapur(kode="D-TEST", nama="Dapur Test")
        self.db.add(dapur)
        self.db.flush()
        po = models.PurchaseOrder(
            nomor_po="PO-TEST",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 11, 9),
        )
        self.db.add(po)
        self.db.flush()
        self.po_detail = models.PODetail(
            po_id=po.id,
            nama_item_raw="Beras",
            qty=Decimal("5.000"),
            harga_satuan=Decimal("1000"),
        )
        self.db.add(self.po_detail)
        self.db.commit()
        self.po_id = po.id

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _detail(self, qty_beli, qty_alokasi):
        return {
            "nama_item": "Beras",
            "qty_beli": qty_beli,
            "harga_satuan": "1000",
            "alokasi": [{
                "po_id": self.po_id,
                "po_detail_id": self.po_detail.id,
                "qty_alokasi": qty_alokasi,
            }],
        }

    def _existing_transaction(self, qty, nomor_transaksi="BLJ-TEST"):
        transaction = models.TransaksiBelanja(
            nomor_transaksi=nomor_transaksi,
            tanggal_belanja=date(2026, 11, 9),
            total=Decimal(str(qty)) * Decimal("1000"),
        )
        self.db.add(transaction)
        self.db.flush()
        detail = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Beras",
            qty_beli=Decimal(str(qty)),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal(str(qty)) * Decimal("1000"),
        )
        self.db.add(detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=detail.id,
            po_id=self.po_id,
            po_detail_id=self.po_detail.id,
            qty_alokasi=Decimal(str(qty)),
            harga_satuan=Decimal("1000"),
            subtotal=Decimal(str(qty)) * Decimal("1000"),
        ))
        self.db.commit()
        return transaction.id

    def test_rejects_allocation_above_purchased_quantity(self):
        with self.assertRaises(HTTPException) as error:
            _validate_belanja_allocations(self.db, [self._detail("2", "3")])

        self.assertIn("melebihi qty beli", error.exception.detail)

    def test_accepts_manual_purchase_without_po_allocation(self):
        detail = self._detail("2", "0")
        detail["alokasi"] = []

        _validate_belanja_allocations(self.db, [detail])

        result = create_belanja({
            "tanggal_belanja": "2026-11-09",
            "is_lunas": True,
            "details": [detail],
        }, self.db, SimpleNamespace(id=None))
        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            id=result["id"]
        ).one()

        self.assertEqual(len(transaction.details), 1)
        self.assertEqual(transaction.details[0].qty_beli, Decimal("2.000"))
        self.assertEqual(transaction.details[0].alokasi, [])

    def test_accepts_purchase_allocated_as_po_extra(self):
        detail = {
            "nama_item": "Item tambahan",
            "qty_beli": "2",
            "harga_satuan": "1500",
            "alokasi": [{
                "po_id": self.po_id,
                "tambahan": True,
                "qty_alokasi": "2",
            }],
        }

        _validate_belanja_allocations(self.db, [detail])

        result = create_belanja({
            "tanggal_belanja": "2026-11-09",
            "is_lunas": True,
            "details": [detail],
        }, self.db, SimpleNamespace(id=None))
        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            id=result["id"]
        ).one()

        self.assertEqual(len(transaction.details[0].alokasi_tambahan), 1)
        self.assertEqual(transaction.details[0].alokasi_tambahan[0].po_id, self.po_id)
        self.assertEqual(transaction.details[0].alokasi_tambahan[0].qty_alokasi, Decimal("2.000"))
        health = _po_purchase_health(
            self.db,
            self.db.query(models.PurchaseOrder).filter_by(id=self.po_id).one(),
        )
        self.assertEqual(len(health["transactions"]), 1)
        self.assertTrue(health["transactions"][0]["details"][0]["tambahan_di_luar_rencana"])
        self.assertEqual(health["nilai_belanja_tambahan"], 3000)

    def test_creates_note_payment_and_links_transfer_atomically(self):
        supplier = models.Supplier(kode="SUP-TRANSFER", nama="Supplier Transfer")
        self.db.add(supplier)
        self.db.flush()
        mutasi = models.MutasiKas(
            tanggal=date(2026, 11, 10),
            deskripsi="Transfer supplier",
            jumlah=Decimal("1500"),
            fingerprint="transfer-note-atomic",
        )
        self.db.add(mutasi)
        self.db.commit()

        result = create_belanja({
            "tanggal_belanja": "2026-11-10",
            "supplier_id": supplier.id,
            "mutasi_id": mutasi.id,
            "details": [self._detail("2", "2")],
        }, self.db, SimpleNamespace(id=None))
        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            id=result["id"]
        ).one()
        debt = self.db.query(models.HutangSupplier).filter_by(
            id=transaction.hutang_id
        ).one()
        payment = self.db.query(models.PembayaranHutang).filter_by(
            hutang_id=debt.id
        ).one()
        transfer_link = self.db.query(models.MutasiKasTransaksi).filter_by(
            mutasi_kas_id=mutasi.id,
            transaksi_belanja_id=transaction.id,
        ).one()

        self.assertEqual(transaction.total, Decimal("2000.00"))
        self.assertEqual(debt.jumlah_terbayar, Decimal("1500.00"))
        self.assertEqual(debt.sisa, Decimal("500.00"))
        self.assertEqual(debt.status, models.HutangStatus.sebagian)
        self.assertEqual(transaction.status, models.BelanjaStatus.sebagian)
        self.assertEqual(payment.jumlah_bayar, Decimal("1500.00"))
        self.assertEqual(payment.tanggal_bayar, mutasi.tanggal)
        self.assertEqual(transfer_link.jumlah_dialokasikan, Decimal("1500.00"))
        self.assertEqual(
            self.db.query(models.MutasiKasPO).filter_by(
                mutasi_kas_id=mutasi.id,
                po_id=self.po_id,
                supplier_id=supplier.id,
            ).count(),
            1,
        )

    def test_transfer_note_rejects_partial_po_allocation_before_creating_records(self):
        supplier = models.Supplier(kode="SUP-TRANSFER-INVALID", nama="Supplier Invalid")
        self.db.add(supplier)
        mutasi = models.MutasiKas(
            tanggal=date(2026, 11, 10),
            deskripsi="Transfer supplier",
            jumlah=Decimal("1500"),
            fingerprint="transfer-note-invalid",
        )
        self.db.add(mutasi)
        self.db.commit()

        detail = self._detail("2", "1")
        with self.assertRaises(HTTPException) as error:
            create_belanja({
                "tanggal_belanja": "2026-11-10",
                "supplier_id": supplier.id,
                "mutasi_id": mutasi.id,
                "details": [detail],
            }, self.db, SimpleNamespace(id=None))

        self.assertIn("Seluruh qty belanja", error.exception.detail)
        self.assertEqual(self.db.query(models.TransaksiBelanja).count(), 0)
        self.assertEqual(self.db.query(models.HutangSupplier).count(), 0)

    def test_weekly_summary_compares_actual_belanja_and_invoice_modal(self):
        detail = self._detail("2", "2")
        detail["satuan"] = "Kg"
        supplier = models.Supplier(kode="SUP-TEST", nama="Supplier Test")
        self.db.add(supplier)
        self.db.flush()
        transaction_result = create_belanja({
            "tanggal_belanja": "2026-11-09",
            "supplier_id": supplier.id,
            "is_lunas": True,
            "details": [detail],
        }, self.db, SimpleNamespace(id=None))

        invoice = models.Invoice(
            nomor_invoice="INV-TEST",
            po_id=self.po_id,
            dapur_id=self.db.query(models.PurchaseOrder).filter_by(id=self.po_id).one().dapur_id,
            tanggal_invoice=date(2026, 11, 9),
            total=Decimal("1000"),
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            po_detail_id=self.po_detail.id,
            supplier_id=supplier.id,
            nama_item="Beras",
            qty=Decimal("1"),
            satuan="Kg",
            harga_beli=Decimal("1000"),
            subtotal=Decimal("1000"),
        ))
        self.db.commit()

        result = belanja_ringkasan_mingguan(
            tanggal_dari=date(2026, 11, 9),
            tanggal_sampai=date(2026, 11, 9),
            dapur_id=None,
            hanya_selisih=False,
            db=self.db,
            _=SimpleNamespace(),
        )

        self.assertEqual(result["summary"]["belanja_aktual"], 2000)
        self.assertEqual(result["summary"]["modal_invoice"], 1000)
        self.assertEqual(result["summary"]["selisih"], 1000)
        self.assertEqual(result["weeks"][0]["selisih"], 1000)
        self.assertEqual(result["weeks"][0]["tanggal_mulai"], "2026-11-08")
        self.assertEqual(result["weeks"][0]["tanggal_selesai"], "2026-11-14")
        self.assertEqual(result["items"][0]["selisih"], 1000)
        self.assertEqual(result["items"][0]["invoice_sources"][0]["id"], invoice.id)
        self.assertEqual(result["items"][0]["invoice_sources"][0]["tanggal"], "2026-11-09")
        self.assertEqual(result["items"][0]["invoice_sources"][0]["supplier"], "Supplier Test")
        self.assertEqual(result["items"][0]["invoice_sources"][0]["dapur"], "Dapur Test")
        self.assertEqual(result["items"][0]["invoice_sources"][0]["po"], "PO-TEST")
        self.assertEqual(result["items"][0]["po_sources"][0]["id"], self.po_id)
        self.assertEqual(result["items"][0]["po_sources"][0]["label"], "PO-TEST")
        self.assertEqual(result["items"][0]["belanja_sources"][0]["id"], transaction_result["id"])
        self.assertEqual(result["items"][0]["belanja_sources"][0]["tanggal"], "2026-11-09")
        self.assertEqual(result["items"][0]["belanja_sources"][0]["supplier"], "Supplier Test")
        self.assertEqual(result["items"][0]["belanja_sources"][0]["dapur"], "Dapur Test")
        self.assertEqual(result["items"][0]["belanja_sources"][0]["po"], "PO-TEST")

    def test_weekly_summary_merges_equivalent_item_names_and_units(self):
        details = [
            {"nama_item": "Minyak", "satuan": "Liter", "qty_beli": "1", "harga_satuan": "1000", "alokasi": []},
            {"nama_item": "Minyak Goreng", "satuan": "Ltr", "qty_beli": "1", "harga_satuan": "1000", "alokasi": []},
            {"nama_item": "Minyak Goreng", "satuan": "Liter", "qty_beli": "1", "harga_satuan": "1000", "alokasi": []},
            {"nama_item": "Minyak", "satuan": "Kg", "qty_beli": "1", "harga_satuan": "1000", "alokasi": []},
        ]
        create_belanja({
            "tanggal_belanja": "2026-11-09",
            "is_lunas": True,
            "details": details,
        }, self.db, SimpleNamespace(id=None))

        invoice = models.Invoice(
            nomor_invoice="INV-NORMALIZED",
            tanggal_invoice=date(2026, 11, 9),
            total=Decimal("4000"),
        )
        self.db.add(invoice)
        self.db.flush()
        for detail in details:
            self.db.add(models.InvoiceDetail(
                invoice_id=invoice.id,
                nama_item=detail["nama_item"],
                qty=Decimal("1"),
                satuan=detail["satuan"],
                harga_beli=Decimal("1000"),
                subtotal=Decimal("1000"),
            ))
        self.db.commit()

        result = belanja_ringkasan_mingguan(
            tanggal_dari=date(2026, 11, 9),
            tanggal_sampai=date(2026, 11, 9),
            dapur_id=None,
            hanya_selisih=False,
            db=self.db,
            _=SimpleNamespace(),
        )

        self.assertEqual(len(result["items"]), 2)
        liter_item = next(item for item in result["items"] if item["satuan"] == "Liter")
        kg_item = next(item for item in result["items"] if item["satuan"] == "Kg")
        self.assertEqual(liter_item["nama_item"], "Minyak")
        self.assertEqual(liter_item["belanja_aktual"], 3000)
        self.assertEqual(liter_item["modal_invoice"], 3000)
        self.assertEqual(kg_item["belanja_aktual"], 1000)
        self.assertEqual(kg_item["modal_invoice"], 1000)

    def test_actual_purchase_below_po_quantity_keeps_po_plan_unchanged(self):
        detail = self._detail("2", "2")
        result = create_belanja({
            "tanggal_belanja": "2026-11-09",
            "is_lunas": True,
            "details": [detail],
        }, self.db, SimpleNamespace(id=None))

        transaction = self.db.query(models.TransaksiBelanja).filter_by(
            id=result["id"]
        ).one()
        allocation = self.db.query(models.BelanjaPOAlokasi).one()

        self.assertEqual(transaction.details[0].qty_beli, Decimal("2"))
        self.assertEqual(allocation.qty_alokasi, Decimal("2"))
        self.assertEqual(self.po_detail.qty, Decimal("5.000"))

    def test_manual_supplier_name_reuses_existing_supplier_on_new_purchase(self):
        payload = {
            "tanggal_belanja": "2026-11-09",
            "supplier_nama": "Toko. Beras",
            "is_lunas": True,
            "details": [self._detail("1", "1")],
        }
        first = create_belanja(payload, self.db, SimpleNamespace(id=None))
        payload["supplier_nama"] = " toko beras "
        second = create_belanja(payload, self.db, SimpleNamespace(id=None))

        first_transaction = self.db.get(models.TransaksiBelanja, first["id"])
        second_transaction = self.db.get(models.TransaksiBelanja, second["id"])
        self.assertEqual(first_transaction.supplier_id, second_transaction.supplier_id)
        self.assertEqual(
            self.db.query(models.Supplier).filter_by(nama="Toko. Beras").count(),
            1,
        )

    def test_old_auto_po_allocation_does_not_count_against_new_po(self):
        old_po = self.db.query(models.PurchaseOrder).filter_by(id=self.po_id).one()
        old_po.status = models.POStatus.approved
        old_po.tanggal_po = date(2026, 12, 6)
        self.po_detail.qty = Decimal("10")

        dapur = self.db.query(models.Dapur).filter_by(id=old_po.dapur_id).one()
        new_po = models.PurchaseOrder(
            nomor_po="PO-NEW",
            dapur_id=dapur.id,
            tanggal_po=date(2026, 12, 9),
            status=models.POStatus.approved,
        )
        self.db.add(new_po)
        self.db.flush()
        new_detail = models.PODetail(
            po_id=new_po.id,
            nama_item_raw="Susu UHT",
            qty=Decimal("10"),
            satuan="Pcs",
            harga_satuan=Decimal("18830"),
        )
        self.db.add(new_detail)
        self.db.flush()

        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ/2026/12/2045",
            tanggal_belanja=date(2026, 12, 7),
            total=Decimal("188300"),
            auto_po_id=old_po.id,
            receipt_confirmed_at=datetime(2026, 12, 6, 11, 40, 4),
            receipt_status="confirmed",
        )
        self.db.add(transaction)
        self.db.flush()
        purchase_detail = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Susu UHT",
            satuan="Pcs",
            qty_beli=Decimal("10"),
            harga_satuan=Decimal("18830"),
            subtotal=Decimal("188300"),
        )
        self.db.add(purchase_detail)
        self.db.flush()
        self.db.add(models.BelanjaPOAlokasi(
            detail_id=purchase_detail.id,
            po_id=new_po.id,
            po_detail_id=new_detail.id,
            qty_alokasi=Decimal("10"),
            harga_satuan=Decimal("18830"),
            subtotal=Decimal("188300"),
        ))
        self.db.commit()

        new_health = _po_purchase_health(self.db, new_po)
        self.assertEqual(new_health["items"][0]["qty_terbeli"], 10)
        self.assertEqual(new_health["items"][0]["qty_sisa"], 0)
        self.assertEqual(new_health["transactions"][0]["nomor_transaksi"], transaction.nomor_transaksi)
        self.assertEqual(get_po_belanja_status(new_po.id, self.db, None)[0]["qty_terbeli"], 10)

    def test_rejects_allocation_to_cancelled_po(self):
        cancelled_po = models.PurchaseOrder(
            nomor_po="PO-CANCELLED",
            dapur_id=self.db.query(models.Dapur.id).scalar(),
            tanggal_po=date(2026, 11, 9),
            status=models.POStatus.cancelled,
        )
        self.db.add(cancelled_po)
        self.db.commit()
        detail = {
            "nama_item": "Item tambahan",
            "qty_beli": "1",
            "harga_satuan": "1000",
            "alokasi": [{
                "po_id": cancelled_po.id,
                "tambahan": True,
                "qty_alokasi": "1",
            }],
        }

        with self.assertRaises(HTTPException) as error:
            _validate_belanja_allocations(self.db, [detail])

        self.assertIn("dibatalkan", error.exception.detail)

    def test_health_overview_finds_legacy_unallocated_purchase(self):
        transaction_id = self._existing_transaction(Decimal("2"))
        self.db.query(models.BelanjaPOAlokasi).delete(synchronize_session=False)
        self.db.commit()

        overview = get_po_health_overview(self.db, SimpleNamespace(id=None))

        self.assertEqual(overview["jumlah_transaksi_perlu_pemetaan"], 1)
        self.assertEqual(overview["transaksi_perlu_pemetaan"][0]["transaksi_id"], transaction_id)
        self.assertEqual(overview["summary"]["baris_transaksi_perlu_pemetaan"], 1)

    def test_health_overview_paginates_unmapped_purchases(self):
        transaction_ids = []
        for index in range(3):
            transaction_ids.append(
                self._existing_transaction(Decimal("2"), f"BLJ-TEST-{index}")
            )
        self.db.query(models.BelanjaPOAlokasi).delete(synchronize_session=False)
        self.db.commit()

        overview = get_po_health_overview(
            self.db,
            SimpleNamespace(id=None),
            page=2,
            size=1,
        )

        self.assertEqual(overview["pagination"], {
            "page": 2,
            "size": 1,
            "total": 3,
            "total_pages": 3,
            "search": "",
        })
        self.assertEqual(len(overview["transaksi_perlu_pemetaan"]), 1)
        self.assertEqual(
            overview["transaksi_perlu_pemetaan"][0]["transaksi_id"],
            transaction_ids[1],
        )
        filtered = get_po_health_overview(
            self.db,
            SimpleNamespace(id=None),
            search="blj-test-1",
        )
        self.assertEqual(filtered["pagination"]["total"], 1)
        self.assertEqual(filtered["pagination"]["search"], "blj-test-1")
        self.assertEqual(filtered["summary"]["baris_transaksi_perlu_pemetaan"], 3)

    def test_health_reports_invoice_header_detail_mismatch(self):
        invoice = models.Invoice(
            nomor_invoice="INV-TEST",
            po_id=self.po_id,
            tanggal_invoice=date(2026, 11, 10),
            total=Decimal("1000"),
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            nama_item="Beras",
            qty=Decimal("1"),
            subtotal=Decimal("900"),
        ))
        self.db.commit()

        po_health = _po_purchase_health(
            self.db,
            self.db.query(models.PurchaseOrder).filter_by(id=self.po_id).one(),
        )
        overview = get_po_health_overview(self.db, SimpleNamespace(id=None))

        self.assertIn("total_invoice_tidak_cocok", {check["kode"] for check in po_health["checks"]})
        self.assertEqual(overview["summary"]["invoice_total_tidak_cocok"], 1)
        self.assertEqual(overview["invoice_total_tidak_cocok"][0]["nomor_invoice"], "INV-TEST")

    def test_rejects_partially_allocated_purchase(self):
        detail = self._detail("2", "1")

        with self.assertRaises(HTTPException) as error:
            _validate_belanja_allocations(self.db, [detail])

        self.assertIn("seluruh qty belanja", error.exception.detail.lower())

    def test_rejects_allocation_above_remaining_po_quantity(self):
        self._existing_transaction(Decimal("3"))

        with self.assertRaises(HTTPException) as error:
            _validate_belanja_allocations(self.db, [self._detail("3", "3")])

        self.assertIn("sisa 2", error.exception.detail)

    def test_update_does_not_count_its_old_allocation_twice(self):
        transaction_id = self._existing_transaction(Decimal("3"))

        _validate_belanja_allocations(
            self.db,
            [self._detail("5", "5")],
            transaksi_id=transaction_id,
        )

    def test_create_splits_items_into_transactions_by_supplier(self):
        first_supplier = models.Supplier(kode="SUP-1", nama="Supplier Satu")
        second_supplier = models.Supplier(kode="SUP-2", nama="Supplier Dua")
        self.db.add_all([first_supplier, second_supplier])
        first_detail = self.po_detail
        first_detail.qty = Decimal("1.000")
        second_detail = models.PODetail(
            po_id=self.po_id,
            nama_item_raw="Telur",
            qty=Decimal("2.000"),
            harga_satuan=Decimal("500"),
        )
        self.db.add(second_detail)
        self.db.commit()

        result = create_belanja({
            "tanggal_belanja": "2026-11-09",
            "is_lunas": True,
            "details": [
                {
                    "nama_item": "Beras",
                    "qty_beli": 1,
                    "harga_satuan": 1000,
                    "supplier_id": first_supplier.id,
                    "alokasi": [{"po_id": self.po_id, "po_detail_id": first_detail.id, "qty_alokasi": 1}],
                },
                {
                    "nama_item": "Telur",
                    "qty_beli": 2,
                    "harga_satuan": 500,
                    "supplier_id": second_supplier.id,
                    "alokasi": [{"po_id": self.po_id, "po_detail_id": second_detail.id, "qty_alokasi": 2}],
                },
            ],
        }, self.db, SimpleNamespace(id=None))

        self.assertEqual(len(result["transactions"]), 2)
        self.assertEqual({transaction["supplier_id"] for transaction in result["transactions"]}, {
            first_supplier.id,
            second_supplier.id,
        })
        self.assertEqual(result["total"], 2000)


if __name__ == "__main__":
    unittest.main()
