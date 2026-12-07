import os
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from database import Base
from routers.po import get_marketlist_pdf
from services.marketlist_generator import generate_supplier_order_recap_pdf
from services.supplier_order_recap import build_supplier_order_recap_data


class SupplierOrderRecapTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = sessionmaker(bind=self.engine)()
        self.kitchens = {
            name: models.Dapur(kode=f"D-{index}", nama=name)
            for index, name in enumerate(("Bakung 1", "Bakung 2", "Bangodua", "Tegalsari"))
        }
        self.zaenal = models.Supplier(kode="S-Z", nama="Zaenal", is_active=True)
        self.zaenal_alias = models.Supplier(kode="S-ZA", nama="ZAENAL", is_active=True)
        self.other_supplier = models.Supplier(kode="S-O", nama="Supplier Lain", is_active=True)
        self.items = {
            name: models.MasterItem(kode_item=f"I-{index}", nama_item=name, satuan=unit)
            for index, (name, unit) in enumerate((
                ("Tahu Kulit", "Pcs"),
                ("Tahu Putih", "Pcs"),
                ("Jemur Enoki", "Kg"),
                ("Maizena", "Kg"),
                ("Saus Teriyaki", "Kg"),
                ("Beras", "Kg"),
            ))
        }
        self.db.add_all([
            *self.kitchens.values(),
            self.zaenal,
            self.zaenal_alias,
            self.other_supplier,
            *self.items.values(),
        ])
        self.db.flush()
        self.po_counter = 0

    def tearDown(self):
        self.db.close()
        self.engine.dispose()

    def add_po(self, po_date, kitchen, supplier, item_name, quantity):
        self.po_counter += 1
        po = models.PurchaseOrder(
            nomor_po=f"PO-RECAP-{self.po_counter}",
            dapur_id=self.kitchens[kitchen].id,
            tanggal_po=po_date,
            status=models.POStatus.approved,
        )
        self.db.add(po)
        self.db.flush()
        self.db.add(models.PODetail(
            po_id=po.id,
            supplier_id=supplier.id,
            item_id=self.items[item_name].id,
            nama_item_raw=item_name,
            qty=Decimal(str(quantity)),
            satuan=self.items[item_name].satuan,
            harga_satuan=Decimal("1000"),
        ))
        self.db.flush()
        return po

    def test_weekly_supplier_recap_groups_by_day_and_kitchen(self):
        self.add_po(date(2026, 12, 6), "Bakung 1", self.zaenal, "Tahu Kulit", 1400)
        self.add_po(date(2026, 12, 6), "Bakung 1", self.zaenal_alias, "Tahu Kulit", 5)
        self.add_po(date(2026, 12, 7), "Bakung 2", self.zaenal, "Tahu Putih", 1180)
        self.add_po(date(2026, 12, 7), "Bangodua", self.zaenal, "Tahu Putih", 2900)
        self.add_po(date(2026, 12, 8), "Bangodua", self.zaenal, "Jemur Enoki", 80)
        self.add_po(date(2026, 12, 7), "Tegalsari", self.other_supplier, "Beras", 50)

        recap = build_supplier_order_recap_data(
            self.db,
            self.db.query(models.PurchaseOrder).all(),
            "supplier_week",
            self.zaenal.id,
        )

        self.assertEqual(
            [(day["nama_hari"], day["tanggal"]) for day in recap["days"]],
            [
                ("Minggu", "2026-12-06"),
                ("Senin", "2026-12-07"),
                ("Selasa", "2026-12-08"),
            ],
        )
        sunday_item = recap["days"][0]["dapurs"][0]["items"][0]
        self.assertEqual(sunday_item["qty_total"], 1405.0)
        monday = recap["days"][1]["dapurs"]
        self.assertEqual(
            {kitchen["nama"]: kitchen["items"][0]["qty_total"] for kitchen in monday},
            {"Bakung 2": 1180.0, "Bangodua": 2900.0},
        )
        self.assertEqual(recap["supplier_nama"], "Zaenal")

    def test_daily_supplier_recap_groups_multiple_suppliers_and_kitchens(self):
        same_day = date(2026, 12, 7)
        self.add_po(same_day, "Bakung 2", self.zaenal, "Maizena", 1)
        self.add_po(same_day, "Bakung 2", self.zaenal, "Saus Teriyaki", 3)
        self.add_po(same_day, "Tegalsari", self.zaenal, "Saus Teriyaki", 7)
        self.add_po(same_day, "Bangodua", self.other_supplier, "Beras", 50)

        recap = build_supplier_order_recap_data(
            self.db,
            self.db.query(models.PurchaseOrder).all(),
            "supplier_day",
        )

        suppliers = {item["supplier_nama"]: item for item in recap["suppliers"]}
        self.assertEqual(set(suppliers), {"Zaenal", "Supplier Lain"})
        zaenal_kitchens = {
            kitchen["nama"]: kitchen["items"]
            for kitchen in suppliers["Zaenal"]["dapurs"]
        }
        self.assertEqual(
            {item["nama_item"]: item["qty_total"] for item in zaenal_kitchens["Bakung 2"]},
            {"Maizena": 1.0, "Saus Teriyaki": 3.0},
        )
        self.assertEqual(
            zaenal_kitchens["Tegalsari"][0]["qty_total"],
            7.0,
        )

    def test_supplier_recap_pdf_is_generated(self):
        po = self.add_po(date(2026, 12, 7), "Bakung 2", self.zaenal, "Maizena", 1)
        recap = build_supplier_order_recap_data(
            self.db,
            [po],
            "supplier_day",
        )
        with tempfile.TemporaryDirectory() as output_dir:
            path = generate_supplier_order_recap_pdf(recap, output_dir)
            self.assertTrue(os.path.isfile(path))
            self.assertGreater(os.path.getsize(path), 0)

    def test_weekly_marketlist_endpoint_uses_po_date_week(self):
        self.add_po(date(2026, 12, 6), "Bakung 1", self.zaenal, "Tahu Kulit", 1400)
        self.add_po(date(2026, 12, 12), "Tegalsari", self.zaenal, "Maizena", 1)
        self.add_po(date(2026, 12, 13), "Bangodua", self.zaenal, "Beras", 50)
        with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as output_file:
            output_path = output_file.name
        try:
            with patch(
                "routers.po.generate_supplier_order_recap_pdf",
                return_value=output_path,
            ) as generate_pdf:
                response = get_marketlist_pdf(
                    tanggal=date(2026, 12, 7),
                    mode="supplier_week",
                    supplier_id=self.zaenal.id,
                    db=self.db,
                    current_user=SimpleNamespace(role=models.UserRole.admin),
                )
            recap = generate_pdf.call_args.args[0]
            self.assertEqual(
                [day["tanggal"] for day in recap["days"]],
                ["2026-12-06", "2026-12-12"],
            )
            self.assertEqual(response.media_type, "application/pdf")
        finally:
            os.unlink(output_path)
