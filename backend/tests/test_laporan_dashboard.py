import unittest
from datetime import date
from decimal import Decimal

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.laporan import (
    _hitung_laba_rugi,
    _hitung_pembelanjaan,
    laporan_hutang_piutang,
)


class LaporanDashboardTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.start_date = date(2026, 11, 1)
        self.end_date = date(2026, 11, 30)

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def _create_po(self, nomor, dapur, nilai):
        po = models.PurchaseOrder(
            nomor_po=nomor,
            dapur_id=dapur.id,
            tanggal_po=date(2026, 11, 5),
            status=models.POStatus.approved,
            total_nilai=Decimal(str(nilai)),
        )
        self.db.add(po)
        self.db.flush()
        detail = models.PODetail(
            po_id=po.id,
            nama_item_raw="Bahan",
            qty=1,
            harga_satuan=nilai,
            subtotal=nilai,
        )
        self.db.add(detail)
        self.db.flush()
        return po, detail

    def test_pembelanjaan_uses_confirmed_actual_bljs_and_keeps_unallocated_amount(self):
        dapur_a = models.Dapur(kode="D-A", nama="Dapur A")
        dapur_b = models.Dapur(kode="D-B", nama="Dapur B")
        self.db.add_all([dapur_a, dapur_b])
        self.db.flush()
        po_a, po_detail_a = self._create_po("PO-A", dapur_a, 1000)
        po_b, po_detail_b = self._create_po("PO-B", dapur_b, 2000)
        estimate_po, _ = self._create_po("PO-ESTIMATE", dapur_a, 3000)

        transaction = models.TransaksiBelanja(
            nomor_transaksi="BLJ-AKTUAL",
            tanggal_belanja=date(2026, 11, 6),
            total=Decimal("300"),
        )
        self.db.add(transaction)
        self.db.flush()
        detail_a = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Bahan A",
            qty_beli=1,
            harga_satuan=100,
            subtotal=100,
        )
        detail_b = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Bahan B",
            qty_beli=1,
            harga_satuan=50,
            subtotal=50,
        )
        detail_unallocated = models.TransaksiBelanjDetail(
            transaksi_id=transaction.id,
            nama_item="Belum dialokasikan",
            qty_beli=1,
            harga_satuan=150,
            subtotal=150,
        )
        self.db.add_all([detail_a, detail_b, detail_unallocated])
        self.db.flush()
        self.db.add_all([
            models.BelanjaPOAlokasi(
                detail_id=detail_a.id, po_id=po_a.id, po_detail_id=po_detail_a.id,
                qty_alokasi=1, harga_satuan=100, subtotal=100,
            ),
            models.BelanjaPOAlokasi(
                detail_id=detail_b.id, po_id=po_b.id, po_detail_id=po_detail_b.id,
                qty_alokasi=1, harga_satuan=50, subtotal=50,
            ),
        ])
        self.db.add(models.TransaksiBelanja(
            nomor_transaksi="BLJ-ESTIMATE",
            tanggal_belanja=date(2026, 11, 7),
            total=Decimal("900"),
            auto_po_id=estimate_po.id,
        ))
        self.db.commit()

        overall = _hitung_pembelanjaan(self.db, self.start_date, self.end_date)
        dapur_a_result = _hitung_pembelanjaan(
            self.db, self.start_date, self.end_date, [dapur_a.id]
        )

        self.assertEqual(overall["total_nilai_pembelanjaan"], 300)
        self.assertEqual(overall["total_transaksi"], 1)
        self.assertEqual(overall["belanja_tidak_teralokasi"], 150)
        self.assertEqual(overall["total_nilai_po"], 6000)
        self.assertEqual(dapur_a_result["total_nilai_pembelanjaan"], 100)
        self.assertEqual(dapur_a_result["total_transaksi"], 1)
        self.assertEqual(dapur_a_result["belanja_tidak_teralokasi"], 0)

    def test_hpp_uses_realized_quantity_with_invoice_quantity_fallback(self):
        invoice = models.Invoice(
            nomor_invoice="INV-PAID",
            tanggal_invoice=date(2026, 11, 5),
            total=Decimal("1000"),
            status=models.InvoiceStatus.paid,
            is_draft=False,
        )
        self.db.add(invoice)
        self.db.flush()
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            nama_item="Item realisasi",
            qty=10,
            qty_realisasi=4,
            harga_beli=5,
            subtotal=100,
        ))
        self.db.add(models.InvoiceDetail(
            invoice_id=invoice.id,
            nama_item="Item tanpa realisasi",
            qty=3,
            qty_realisasi=None,
            harga_beli=5,
            subtotal=30,
        ))
        self.db.commit()

        result = _hitung_laba_rugi(self.db, self.start_date, self.end_date)

        self.assertEqual(result["pendapatan"]["invoice_terbayar"], 1000)
        self.assertEqual(result["harga_pokok_pembelian"]["total"], 35)

    def test_supplier_debt_summary_orders_suppliers_by_outstanding_balance(self):
        suppliers = [
            models.Supplier(kode="SUP-A", nama="Supplier A"),
            models.Supplier(kode="SUP-B", nama="Supplier B"),
            models.Supplier(kode="SUP-C", nama="Supplier C"),
        ]
        self.db.add_all(suppliers)
        self.db.flush()
        self.db.add_all([
            models.HutangSupplier(
                nomor_hutang="HT-A1", supplier_id=suppliers[0].id,
                tanggal=self.start_date, jumlah=1000, jumlah_terbayar=0,
                sisa=1000, status=models.HutangStatus.belum_lunas,
            ),
            models.HutangSupplier(
                nomor_hutang="HT-A2", supplier_id=suppliers[0].id,
                tanggal=self.start_date, jumlah=500, jumlah_terbayar=0,
                sisa=500, status=models.HutangStatus.belum_lunas,
            ),
            models.HutangSupplier(
                nomor_hutang="HT-B", supplier_id=suppliers[1].id,
                tanggal=self.start_date, jumlah=5000, jumlah_terbayar=0,
                sisa=5000, status=models.HutangStatus.belum_lunas,
            ),
            models.HutangSupplier(
                nomor_hutang="HT-C", supplier_id=suppliers[2].id,
                tanggal=self.start_date, jumlah=2500, jumlah_terbayar=0,
                sisa=2500, status=models.HutangStatus.belum_lunas,
            ),
        ])
        self.db.commit()

        result = laporan_hutang_piutang(db=self.db, _=None)

        self.assertEqual(
            [supplier["nama"] for supplier in result["hutang"]["per_supplier"]],
            ["Supplier B", "Supplier C", "Supplier A"],
        )

    def test_supplier_debt_summary_filters_debt_by_selected_period(self):
        supplier = models.Supplier(kode="SUP-PERIOD", nama="Supplier Periode")
        dapur = models.Dapur(kode="D-PERIOD", nama="Dapur Periode")
        self.db.add_all([supplier, dapur])
        self.db.flush()
        invoice_in_period = models.Invoice(
            nomor_invoice="INV-PERIOD-IN",
            dapur_id=dapur.id,
            tanggal_invoice=date(2026, 11, 12),
            total=2000,
        )
        invoice_outside_period = models.Invoice(
            nomor_invoice="INV-PERIOD-OUT",
            dapur_id=dapur.id,
            tanggal_invoice=date(2026, 10, 31),
            total=5000,
        )
        self.db.add_all([invoice_in_period, invoice_outside_period])
        self.db.flush()
        self.db.add_all([
            models.HutangSupplier(
                nomor_hutang="HT-PERIOD-IN", supplier_id=supplier.id,
                tanggal=date(2026, 11, 12), jumlah=1000, jumlah_terbayar=200,
                sisa=800, status=models.HutangStatus.sebagian,
            ),
            models.HutangSupplier(
                nomor_hutang="HT-PERIOD-OUT", supplier_id=supplier.id,
                tanggal=date(2026, 10, 31), jumlah=5000, jumlah_terbayar=0,
                sisa=5000, status=models.HutangStatus.belum_lunas,
            ),
            models.PiutangDapur(
                invoice_id=invoice_in_period.id, dapur_id=dapur.id,
                jumlah=1500, jumlah_terbayar=300, sisa=1200,
                status=models.PiutangStatus.sebagian,
            ),
            models.PiutangDapur(
                invoice_id=invoice_outside_period.id, dapur_id=dapur.id,
                jumlah=5000, jumlah_terbayar=0, sisa=5000,
                status=models.PiutangStatus.belum_lunas,
            ),
        ])
        self.db.commit()

        result = laporan_hutang_piutang(
            start_date=date(2026, 11, 1),
            end_date=date(2026, 11, 30),
            db=self.db,
            _=None,
        )

        self.assertEqual(result["hutang"]["total"], 1000)
        self.assertEqual(result["hutang"]["terbayar"], 200)
        self.assertEqual(result["hutang"]["sisa"], 800)
        self.assertEqual(
            result["hutang"]["per_supplier"],
            [{"supplier_id": supplier.id, "nama": "Supplier Periode", "sisa": 800.0}],
        )
        self.assertEqual(result["piutang"]["total"], 1500)
        self.assertEqual(result["piutang"]["sisa"], 1200)
        self.assertEqual(result["net_position"], 400)


if __name__ == "__main__":
    unittest.main()
