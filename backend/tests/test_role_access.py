import unittest
from datetime import datetime
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
import schemas
from auth import has_role_access
from database import Base
from routers.notifikasi import NotificationOut
from routers.supplier import create_supplier


class RoleAccessTests(unittest.TestCase):
    def test_auditor_is_read_only_within_audit_scope(self):
        self.assertTrue(has_role_access(models.UserRole.auditor, "GET", "/api/po/"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "POST", "/api/po/"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "GET", "/api/auth/users"))

    def test_auditor_can_reconcile_but_cannot_write_other_data(self):
        self.assertTrue(has_role_access(models.UserRole.auditor, "POST", "/api/rekonsiliasi-kas/import"))
        self.assertTrue(has_role_access(models.UserRole.auditor, "POST", "/api/rekonsiliasi-kas/12/match"))
        self.assertTrue(has_role_access(models.UserRole.auditor, "POST", "/api/rekonsiliasi-kas/12/unmatch"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "POST", "/api/belanja/"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "POST", "/api/po/12/supplier-mappings"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "POST", "/api/rekonsiliasi-kas/12/delete"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "DELETE", "/api/po/12"))

    def test_auditor_can_download_audit_documents(self):
        self.assertTrue(
            has_role_access(
                models.UserRole.auditor,
                "GET",
                "/api/surat-jalan/12/download",
            )
        )
        self.assertFalse(has_role_access(models.UserRole.auditor, "GET", "/api/hutang/"))

    def test_admin_koperasi_can_input_only_allowed_business_data(self):
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/12/supplier-receipts"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/12/supplier-mappings"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/po/12/supplier-receipts"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/belanja/"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/jadwal-pm/bulk"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/realisasi/"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/surat-jalan/generate/12"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/master/harga"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/invoice/generate/12"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/hutang/"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/hutang/summary"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "DELETE", "/api/po/12"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "DELETE", "/api/invoice/12"))

    def test_admin_koperasi_cannot_approve_or_manage_unrelated_records(self):
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/12/approve"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/belanja/12/bayar"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/hutang/"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "DELETE", "/api/hutang/12"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/master/items"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "PUT", "/api/auth/users/12"))

    def test_admin_koperasi_can_access_po_creation_helpers_and_notifications(self):
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/analitik-dapur/bahan-baku"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/tren-harga/batch"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/tren-harga/item/Beras"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/recommendations"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/po/bulk-pdf"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "DELETE", "/api/po/details/12"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/notifikasi/"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "PUT", "/api/notifikasi/12/read"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "PUT", "/api/notifikasi/read-all"))
        self.assertTrue(has_role_access(models.UserRole.admin_koperasi, "POST", "/api/supplier/"))
        self.assertFalse(has_role_access(models.UserRole.auditor, "POST", "/api/supplier/"))
        self.assertFalse(has_role_access(models.UserRole.admin_koperasi, "GET", "/api/analitik-dapur/summary"))

    def test_create_supplier_autogenerates_unique_kode_when_omitted(self):
        engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(engine)
        db = sessionmaker(bind=engine)()
        try:
            db.add(models.Supplier(kode="SUP0001", nama="Supplier Lama"))
            db.commit()
            created = create_supplier(
                schemas.SupplierCreate(nama="Supplier Baru Pasar"),
                db=db,
                _=SimpleNamespace(id=1, role=models.UserRole.admin_koperasi),
            )
            self.assertEqual(created.nama, "Supplier Baru Pasar")
            self.assertEqual(created.kode, "SUP0002")
        finally:
            db.close()
            engine.dispose()

    def test_notification_out_handles_nullable_fields(self):
        notif = models.Notification(
            id=1,
            user_id=1,
            title="PO Baru",
            message="Ada PO baru",
            is_read=None,
            notif_type=None,
            link=None,
            created_at=datetime(2026, 12, 1, 10, 0, 0),
        )
        serialized = NotificationOut.model_validate(notif)
        self.assertFalse(serialized.is_read)
        self.assertEqual(serialized.notif_type, "system")

    def test_admin_roles_can_access_po_approval_endpoint(self):
        self.assertTrue(has_role_access(models.UserRole.admin, "POST", "/api/po/12/approve"))
        self.assertTrue(has_role_access(models.UserRole.super_admin, "POST", "/api/po/12/approve"))


if __name__ == "__main__":
    unittest.main()
