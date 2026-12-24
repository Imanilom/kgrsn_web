from datetime import timedelta

from sqlalchemy import create_engine, inspect, select, text, update, event
from sqlalchemy.schema import CreateIndex
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.exc import OperationalError, DisconnectionError
from config import settings
import time
import logging

logger = logging.getLogger(__name__)

engine = create_engine(
    settings.DATABASE_URL,
    pool_pre_ping=True,      # Cek koneksi sebelum dipakai (reconnect otomatis jika terputus)
    pool_recycle=1800,       # Recycle koneksi tiap 30 menit
    pool_size=10,
    max_overflow=20,
    pool_timeout=30,         # Timeout 30s saat menunggu koneksi dari pool
    echo=False,              # Set True untuk debug SQL queries
)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

Base = declarative_base()


def migrate_invoice_kendaraan_legacy_column(connection):
    """Make obsolete single-vehicle fields nullable on upgraded databases."""
    if connection.dialect.name != "mysql":
        return

    columns = inspect(connection).get_columns("invoice_kendaraan")
    legacy_column_names = {"kendaraan", "harga_satuan", "satuan_waktu", "kuantitas"}
    for legacy_column in columns:
        if legacy_column["name"] not in legacy_column_names or legacy_column["nullable"]:
            continue

        column_type = legacy_column["type"].compile(dialect=connection.dialect)
        connection.execute(text(
            "ALTER TABLE invoice_kendaraan "
            f"MODIFY COLUMN `{legacy_column['name']}` "
            f"{column_type} NULL"
        ))
        print(
            f"✅ Legacy invoice_kendaraan.{legacy_column['name']} "
            "column is now nullable"
        )


def migrate_mutasi_kas_kind(connection):
    """Add transaction direction to existing bank statement imports."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas" not in tables:
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    if "jenis" not in columns:
        connection.execute(text(
            "ALTER TABLE mutasi_kas "
            "ADD COLUMN jenis VARCHAR(10) NOT NULL DEFAULT 'debit'"
        ))


def migrate_mutasi_kas_links(connection):
    """Preserve existing one-to-one matches in the many-to-many link table."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas" not in tables or "mutasi_kas_transaksi" not in tables:
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    if "transaksi_belanja_id" not in columns:
        return

    connection.execute(text(
        "INSERT INTO mutasi_kas_transaksi (mutasi_kas_id, transaksi_belanja_id) "
        "SELECT legacy.id, legacy.transaksi_belanja_id "
        "FROM mutasi_kas AS legacy "
        "WHERE legacy.transaksi_belanja_id IS NOT NULL "
        "AND NOT EXISTS ("
        "SELECT 1 FROM mutasi_kas_transaksi AS link "
        "WHERE link.mutasi_kas_id = legacy.id "
        "AND link.transaksi_belanja_id = legacy.transaksi_belanja_id"
        ")"
    ))


def migrate_mutasi_kas_duplicate_tracking(connection):
    """Track imported duplicate rows without deleting their reconciliation history."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas" not in tables:
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    if "duplicate_of_id" not in columns:
        connection.execute(text(
            "ALTER TABLE mutasi_kas ADD COLUMN duplicate_of_id INTEGER NULL"
        ))
    indexes = {index["name"] for index in inspect(connection).get_indexes("mutasi_kas")}
    if "ix_mutasi_kas_duplicate_of_id" not in indexes:
        connection.execute(text(
            "CREATE INDEX ix_mutasi_kas_duplicate_of_id "
            "ON mutasi_kas (duplicate_of_id)"
        ))
    if connection.dialect.name == "mysql":
        foreign_keys = inspect(connection).get_foreign_keys("mutasi_kas")
        has_duplicate_foreign_key = any(
            foreign_key.get("constrained_columns") == ["duplicate_of_id"]
            and foreign_key.get("referred_table") == "mutasi_kas"
            for foreign_key in foreign_keys
        )
        if not has_duplicate_foreign_key:
            connection.execute(text(
                "ALTER TABLE mutasi_kas ADD CONSTRAINT fk_mutasi_kas_duplicate_of "
                "FOREIGN KEY (duplicate_of_id) REFERENCES mutasi_kas (id) "
                "ON DELETE SET NULL"
            ))


def migrate_mutasi_kas_rekening_key(connection):
    """Store a non-sensitive account key for account-scoped import identities."""
    if "mutasi_kas" not in inspect(connection).get_table_names():
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    if "rekening_key" not in columns:
        connection.execute(text(
            "ALTER TABLE mutasi_kas ADD COLUMN rekening_key VARCHAR(100) NULL"
        ))
    indexes = {index["name"] for index in inspect(connection).get_indexes("mutasi_kas")}
    if "ix_mutasi_kas_rekening_key" not in indexes:
        connection.execute(text(
            "CREATE INDEX ix_mutasi_kas_rekening_key ON mutasi_kas (rekening_key)"
        ))


def rollback_mutasi_kas_duplicate_tracking(connection):
    """Remove duplicate tracking columns and constraints added by the migration."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas" not in tables:
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    if "duplicate_of_id" not in columns:
        return
    if connection.dialect.name == "mysql":
        constraints = {
            constraint.get("name")
            for constraint in inspect(connection).get_foreign_keys("mutasi_kas")
        }
        if "fk_mutasi_kas_duplicate_of" in constraints:
            connection.execute(text(
                "ALTER TABLE mutasi_kas "
                "DROP FOREIGN KEY fk_mutasi_kas_duplicate_of"
            ))
        indexes = {index["name"] for index in inspect(connection).get_indexes("mutasi_kas")}
        if "ix_mutasi_kas_duplicate_of_id" in indexes:
            connection.execute(text(
                "DROP INDEX ix_mutasi_kas_duplicate_of_id ON mutasi_kas"
            ))
        connection.execute(text(
            "ALTER TABLE mutasi_kas DROP COLUMN duplicate_of_id"
        ))
    else:
        connection.execute(text(
            "DROP INDEX IF EXISTS ix_mutasi_kas_duplicate_of_id"
        ))
        connection.execute(text(
            "ALTER TABLE mutasi_kas DROP COLUMN duplicate_of_id"
        ))


def migrate_mutasi_kas_link_allocations(connection):
    """Persist each transaction's allocated share of a bank transfer."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas_transaksi" not in tables:
        return
    columns = {
        column["name"]
        for column in inspect(connection).get_columns("mutasi_kas_transaksi")
    }
    if "jumlah_dialokasikan" not in columns:
        connection.execute(text(
            "ALTER TABLE mutasi_kas_transaksi "
            "ADD COLUMN jumlah_dialokasikan DECIMAL(15, 2) NULL"
        ))
    if "catatan_selisih" not in columns:
        connection.execute(text(
            "ALTER TABLE mutasi_kas_transaksi ADD COLUMN catatan_selisih TEXT NULL"
        ))


def rollback_mutasi_kas_link_allocations(connection):
    """Remove per-link allocation fields added by the reconciliation migration."""
    tables = inspect(connection).get_table_names()
    if "mutasi_kas_transaksi" not in tables:
        return
    columns = {
        column["name"]
        for column in inspect(connection).get_columns("mutasi_kas_transaksi")
    }
    if connection.dialect.name == "mysql":
        if "catatan_selisih" in columns:
            connection.execute(text(
                "ALTER TABLE mutasi_kas_transaksi DROP COLUMN catatan_selisih"
            ))
        if "jumlah_dialokasikan" in columns:
            connection.execute(text(
                "ALTER TABLE mutasi_kas_transaksi DROP COLUMN jumlah_dialokasikan"
            ))
    else:
        for column in ("catatan_selisih", "jumlah_dialokasikan"):
            if column in columns:
                connection.execute(text(
                    f"ALTER TABLE mutasi_kas_transaksi DROP COLUMN {column}"
                ))


def rollback_mutasi_kas_supplier_alias(connection):
    """Drop the recipient-alias table for migration rollback."""
    if "mutasi_kas_supplier_alias" in inspect(connection).get_table_names():
        connection.execute(text("DROP TABLE mutasi_kas_supplier_alias"))


def migrate_mutasi_kas_supplier_memory(connection):
    """Extend recipient aliases with bank context and reviewable memory metadata."""
    if "mutasi_kas" in inspect(connection).get_table_names():
        mutation_columns = {
            column["name"]
            for column in inspect(connection).get_columns("mutasi_kas")
        }
        for column_name, definition in {
            "penerima_bank": "VARCHAR(200) NULL",
            "bank_tujuan_key": "VARCHAR(80) NULL",
        }.items():
            if column_name not in mutation_columns:
                connection.execute(text(
                    f"ALTER TABLE mutasi_kas ADD COLUMN {column_name} {definition}"
                ))
        mutation_indexes = {
            index["name"] for index in inspect(connection).get_indexes("mutasi_kas")
        }
        if "ix_mutasi_kas_bank_tujuan_key" not in mutation_indexes:
            connection.execute(text(
                "CREATE INDEX ix_mutasi_kas_bank_tujuan_key "
                "ON mutasi_kas (bank_tujuan_key)"
            ))

    table_name = "mutasi_kas_supplier_alias"
    if table_name not in inspect(connection).get_table_names():
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns(table_name)
    }
    additions = {
        "bank_key": "VARCHAR(80) NOT NULL DEFAULT ''",
        "memory_kind": "VARCHAR(20) NOT NULL DEFAULT 'recipient'",
        "meaning": "VARCHAR(120) NULL",
        "is_active": "BOOLEAN NOT NULL DEFAULT 1",
        "updated_by": "INTEGER NULL",
    }
    for column_name, definition in additions.items():
        if column_name not in columns:
            connection.execute(text(
                f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
            ))
    indexes = {index["name"] for index in inspect(connection).get_indexes(table_name)}
    for column_name in ("bank_key", "memory_kind"):
        index_name = f"ix_mutasi_kas_supplier_alias_{column_name}"
        if index_name not in indexes:
            connection.execute(text(
                f"CREATE INDEX {index_name} ON {table_name} ({column_name})"
            ))


def migrate_mutasi_kas_classification(connection):
    """Persist user-confirmed non-purchase classifications."""
    if "mutasi_kas" not in inspect(connection).get_table_names():
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    additions = {
        "non_pembelian_kategori": "VARCHAR(40) NULL",
        "non_pembelian_catatan": "TEXT NULL",
        "non_pembelian_oleh": "INTEGER NULL",
        "non_pembelian_pada": "DATETIME NULL",
    }
    for column, definition in additions.items():
        if column not in columns:
            connection.execute(text(
                f"ALTER TABLE mutasi_kas ADD COLUMN {column} {definition}"
            ))
    indexes = {index["name"] for index in inspect(connection).get_indexes("mutasi_kas")}
    if "ix_mutasi_kas_non_pembelian_kategori" not in indexes:
        connection.execute(text(
            "CREATE INDEX ix_mutasi_kas_non_pembelian_kategori "
            "ON mutasi_kas (non_pembelian_kategori)"
        ))


def rollback_mutasi_kas_classification(connection):
    """Remove non-purchase classification fields."""
    if "mutasi_kas" not in inspect(connection).get_table_names():
        return
    columns = {column["name"] for column in inspect(connection).get_columns("mutasi_kas")}
    indexes = {index["name"] for index in inspect(connection).get_indexes("mutasi_kas")}
    if "ix_mutasi_kas_non_pembelian_kategori" in indexes:
        if connection.dialect.name == "mysql":
            connection.execute(text(
                "DROP INDEX ix_mutasi_kas_non_pembelian_kategori ON mutasi_kas"
            ))
        else:
            connection.execute(text(
                "DROP INDEX ix_mutasi_kas_non_pembelian_kategori"
            ))
    for column in (
        "non_pembelian_pada",
        "non_pembelian_oleh",
        "non_pembelian_catatan",
        "non_pembelian_kategori",
    ):
        if column in columns:
            connection.execute(text(f"ALTER TABLE mutasi_kas DROP COLUMN {column}"))


def rollback_mutasi_kas_audit(connection):
    """Drop reconciliation audit and classification-rule tables."""
    tables = set(inspect(connection).get_table_names())
    for table in ("mutasi_kas_audit_log", "mutasi_kas_classification_rule"):
        if table in tables:
            connection.execute(text(f"DROP TABLE {table}"))


def migrate_invoice_po_item_order(connection):
    """Persist the display order for PO and invoice line items."""
    tables = inspect(connection).get_table_names()
    for table_name in ("po_detail", "invoice_detail"):
        if table_name not in tables:
            continue
        columns = {column["name"] for column in inspect(connection).get_columns(table_name)}
        if "urutan" in columns:
            continue
        connection.execute(text(
            f"ALTER TABLE {table_name} ADD COLUMN urutan INTEGER NOT NULL DEFAULT 0"
        ))
        connection.execute(text(
            f"UPDATE {table_name} SET urutan = id"
        ))


def migrate_user_roles(connection):
    """Add the dedicated koperasi-admin and auditor roles to the MySQL enum."""
    if connection.dialect.name != "mysql":
        return
    columns = {column["name"]: column for column in inspect(connection).get_columns("users")}
    role_column = columns.get("role")
    if not role_column:
        return

    required_roles = (
        "super_admin", "admin", "admin_koperasi", "auditor", "finance",
        "akuntan", "operator", "dapur",
    )
    existing_roles = getattr(role_column["type"], "enums", [])
    if all(role in existing_roles for role in required_roles):
        return

    enum_values = ", ".join(f"'{role}'" for role in required_roles)
    connection.execute(text(
        "ALTER TABLE users "
        f"MODIFY COLUMN role ENUM({enum_values}) NOT NULL DEFAULT 'operator'"
    ))


def migrate_po_supplier_purchase_columns(connection):
    """Track automatically generated PO purchases and their supplier receipt confirmation."""
    if "transaksi_belanja" not in inspect(connection).get_table_names():
        return
    inspector = inspect(connection)
    columns = {column["name"] for column in inspector.get_columns("transaksi_belanja")}
    if "auto_po_id" not in columns:
        connection.execute(text(
            "ALTER TABLE transaksi_belanja ADD COLUMN auto_po_id INTEGER NULL"
        ))
        if connection.dialect.name == "mysql":
            connection.execute(text(
                "ALTER TABLE transaksi_belanja ADD INDEX ix_transaksi_belanja_auto_po_id (auto_po_id)"
            ))
            connection.execute(text(
                "ALTER TABLE transaksi_belanja ADD CONSTRAINT fk_transaksi_belanja_auto_po "
                "FOREIGN KEY (auto_po_id) REFERENCES purchase_order(id)"
            ))
    if "nomor_nota_supplier" not in columns:
        connection.execute(text(
            "ALTER TABLE transaksi_belanja ADD COLUMN nomor_nota_supplier VARCHAR(100) NULL"
        ))
    if "receipt_confirmed_at" not in columns:
        connection.execute(text(
            "ALTER TABLE transaksi_belanja ADD COLUMN receipt_confirmed_at DATETIME NULL"
        ))
    inspector = inspect(connection)
    indexes = {index["name"] for index in inspector.get_indexes("transaksi_belanja")}
    constraints = {
        constraint["name"]
        for constraint in inspector.get_unique_constraints("transaksi_belanja")
    }
    if "uq_transaksi_auto_po_supplier" not in (indexes | constraints):
        connection.execute(text(
            "CREATE UNIQUE INDEX uq_transaksi_auto_po_supplier "
            "ON transaksi_belanja (auto_po_id, supplier_id)"
        ))


def migrate_po_supplier_receipt_status(connection):
    """Track partial/final supplier receipt status on PO-generated purchases."""
    tables = set(inspect(connection).get_table_names())
    if "transaksi_belanja" not in tables:
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns("transaksi_belanja")
    }
    if "receipt_status" not in columns:
        connection.execute(text(
            "ALTER TABLE transaksi_belanja "
            "ADD COLUMN receipt_status VARCHAR(20) NOT NULL DEFAULT 'pending'"
        ))
    if "receipt_finalized_at" not in columns:
        connection.execute(text(
            "ALTER TABLE transaksi_belanja ADD COLUMN receipt_finalized_at DATETIME NULL"
        ))
    connection.execute(text(
        "UPDATE transaksi_belanja "
        "SET receipt_status = 'confirmed', "
        "receipt_finalized_at = COALESCE(receipt_finalized_at, receipt_confirmed_at) "
        "WHERE receipt_confirmed_at IS NOT NULL AND receipt_status = 'pending'"
    ))


def migrate_po_supplier_shortage_tracking(connection):
    """Keep shortage decisions and allocation history without removing old rows."""
    tables = set(inspect(connection).get_table_names())
    if "belanja_po_alokasi" in tables:
        columns = {
            column["name"] for column in inspect(connection).get_columns("belanja_po_alokasi")
        }
        if "status" not in columns:
            connection.execute(text(
                "ALTER TABLE belanja_po_alokasi "
                "ADD COLUMN status VARCHAR(30) NOT NULL DEFAULT 'active'"
            ))
        if "keterangan" not in columns:
            connection.execute(text(
                "ALTER TABLE belanja_po_alokasi ADD COLUMN keterangan TEXT NULL"
            ))
        if "transaksi_belanj_detail" in tables:
            connection.execute(text(
                "UPDATE belanja_po_alokasi "
                "SET status = 'superseded', "
                "keterangan = 'Estimasi lama tanpa detail transaksi dipertahankan sebagai histori.' "
                "WHERE detail_id NOT IN (SELECT id FROM transaksi_belanj_detail)"
            ))
    if "po_supplier_receipt_detail" in tables:
        columns = {
            column["name"]
            for column in inspect(connection).get_columns("po_supplier_receipt_detail")
        }
        if "harga_rencana" not in columns:
            connection.execute(text(
                "ALTER TABLE po_supplier_receipt_detail "
                "ADD COLUMN harga_rencana DECIMAL(15, 2) NOT NULL DEFAULT 0"
            ))
            if "harga_satuan" in columns:
                connection.execute(text(
                    "UPDATE po_supplier_receipt_detail "
                    "SET harga_rencana = harga_satuan WHERE harga_rencana = 0"
                ))
        if "qty_kurang" not in columns:
            connection.execute(text(
                "ALTER TABLE po_supplier_receipt_detail "
                "ADD COLUMN qty_kurang DECIMAL(10, 3) NOT NULL DEFAULT 0"
            ))
        if "faktor_konversi" not in columns:
            connection.execute(text(
                "ALTER TABLE po_supplier_receipt_detail "
                "ADD COLUMN faktor_konversi DECIMAL(15, 9) NOT NULL DEFAULT 1"
            ))
        if "shortage_action" not in columns:
            connection.execute(text(
                "ALTER TABLE po_supplier_receipt_detail ADD COLUMN shortage_action VARCHAR(20) NULL"
            ))
        if "target_po_id" not in columns:
            connection.execute(text(
                "ALTER TABLE po_supplier_receipt_detail ADD COLUMN target_po_id INTEGER NULL"
            ))


def migrate_po_detail_supplier_id(connection):
    """Store the supplier selected for each PO line."""
    tables = set(inspect(connection).get_table_names())
    if not {"po_detail", "supplier"} <= tables:
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns("po_detail")
    }
    if "supplier_id" in columns:
        return
    connection.execute(text(
        "ALTER TABLE po_detail ADD COLUMN supplier_id INTEGER NULL"
    ))
    if connection.dialect.name == "mysql":
        connection.execute(text(
            "ALTER TABLE po_detail ADD INDEX ix_po_detail_supplier_id (supplier_id)"
        ))
        connection.execute(text(
            "ALTER TABLE po_detail ADD CONSTRAINT fk_po_detail_supplier "
            "FOREIGN KEY (supplier_id) REFERENCES supplier(id)"
        ))


def migrate_invoice_detail_supplier_id(connection):
    """Store the supplier selected for each invoice line."""
    tables = set(inspect(connection).get_table_names())
    if not {"invoice_detail", "supplier"} <= tables:
        return
    columns = {
        column["name"] for column in inspect(connection).get_columns("invoice_detail")
    }
    if "supplier_id" in columns:
        return
    connection.execute(text(
        "ALTER TABLE invoice_detail ADD COLUMN supplier_id INTEGER NULL"
    ))
    if connection.dialect.name == "mysql":
        connection.execute(text(
            "ALTER TABLE invoice_detail ADD INDEX ix_invoice_detail_supplier_id (supplier_id)"
        ))
        connection.execute(text(
            "ALTER TABLE invoice_detail ADD CONSTRAINT fk_invoice_detail_supplier "
            "FOREIGN KEY (supplier_id) REFERENCES supplier(id)"
        ))


def migrate_transaksi_belanja_indexes(connection):
    """Add missing list-filter indexes without altering existing table data."""
    if not inspect(connection).has_table("transaksi_belanja"):
        return
    table = Base.metadata.tables.get("transaksi_belanja")
    if table is None:
        return
    existing = {
        index["name"]
        for index in inspect(connection).get_indexes("transaksi_belanja")
    }
    required_index_names = {
        "ix_transaksi_belanja_tanggal_belanja",
        "ix_transaksi_belanja_supplier_id",
        "ix_transaksi_belanja_status",
        "ix_transaksi_belanja_auto_po_id",
    }
    for index in table.indexes:
        if index.name in required_index_names and index.name not in existing:
            connection.execute(CreateIndex(index))


def migrate_po_supplier_debt_dates(connection):
    """Align PO-linked debt dates and unconfirmed estimate dates with their PO."""
    tables = set(inspect(connection).get_table_names())
    if not {"hutang_supplier", "purchase_order", "supplier"} <= tables:
        return

    debt_columns = {
        column["name"] for column in inspect(connection).get_columns("hutang_supplier")
    }
    if not {"po_id", "supplier_id", "tanggal", "jatuh_tempo"} <= debt_columns:
        return

    import models

    debt_rows = connection.execute(
        select(
            models.HutangSupplier.id,
            models.HutangSupplier.tanggal,
            models.PurchaseOrder.tanggal_po,
            models.Supplier.terms_pembayaran,
        )
        .join(
            models.PurchaseOrder,
            models.HutangSupplier.po_id == models.PurchaseOrder.id,
        )
        .join(
            models.Supplier,
            models.HutangSupplier.supplier_id == models.Supplier.id,
        )
        .where(models.HutangSupplier.po_id.isnot(None))
    ).all()
    for debt_id, debt_date, po_date, terms in debt_rows:
        if debt_date == po_date:
            continue
        connection.execute(
            update(models.HutangSupplier)
            .where(models.HutangSupplier.id == debt_id)
            .values(
                tanggal=po_date,
                jatuh_tempo=po_date + timedelta(days=max(int(terms or 0), 0)),
            )
        )

    transaction_columns = {
        column["name"] for column in inspect(connection).get_columns("transaksi_belanja")
    } if "transaksi_belanja" in tables else set()
    if not {"auto_po_id", "receipt_confirmed_at"} <= transaction_columns:
        return

    estimate_rows = connection.execute(
        select(
            models.TransaksiBelanja.id,
            models.TransaksiBelanja.tanggal_belanja,
            models.PurchaseOrder.tanggal_po,
        )
        .join(
            models.PurchaseOrder,
            models.TransaksiBelanja.auto_po_id == models.PurchaseOrder.id,
        )
        .where(
            models.TransaksiBelanja.auto_po_id.isnot(None),
            models.TransaksiBelanja.receipt_confirmed_at.is_(None),
        )
    ).all()
    for transaction_id, transaction_date, po_date in estimate_rows:
        if transaction_date != po_date:
            connection.execute(
                update(models.TransaksiBelanja)
                .where(models.TransaksiBelanja.id == transaction_id)
                .values(tanggal_belanja=po_date)
            )

    if {"po_supplier_receipt"} <= tables:
        rekon_rows = connection.execute(
            select(
                models.POSupplierReceipt.id,
                models.POSupplierReceipt.tanggal_nota,
                models.TransaksiBelanja.id,
                models.TransaksiBelanja.tanggal_belanja,
                models.TransaksiBelanja.hutang_id,
                models.PurchaseOrder.id,
                models.PurchaseOrder.tanggal_po,
                models.Supplier.terms_pembayaran,
            )
            .join(
                models.TransaksiBelanja,
                models.POSupplierReceipt.transaksi_id == models.TransaksiBelanja.id,
            )
            .join(
                models.PurchaseOrder,
                models.POSupplierReceipt.po_id == models.PurchaseOrder.id,
            )
            .join(
                models.Supplier,
                models.POSupplierReceipt.supplier_id == models.Supplier.id,
            )
            .where(models.POSupplierReceipt.nomor_nota.like("REKON-MUTASI-%"))
        ).all()
        for receipt_id, receipt_date, tx_id, tx_date, hutang_id, po_id_val, po_date, terms in rekon_rows:
            if receipt_date != po_date:
                connection.execute(
                    update(models.POSupplierReceipt)
                    .where(models.POSupplierReceipt.id == receipt_id)
                    .values(tanggal_nota=po_date)
                )
            if tx_date != po_date:
                connection.execute(
                    update(models.TransaksiBelanja)
                    .where(models.TransaksiBelanja.id == tx_id)
                    .values(tanggal_belanja=po_date)
                )
            if hutang_id:
                connection.execute(
                    update(models.HutangSupplier)
                    .where(models.HutangSupplier.id == hutang_id)
                    .values(
                        po_id=po_id_val,
                        tanggal=po_date,
                        jatuh_tempo=po_date + timedelta(days=max(int(terms or 0), 0)),
                    )
                )


def get_db():
    """Dependency untuk FastAPI - inject database session dengan retry singkat."""
    db = SessionLocal()
    try:
        yield db
    except (OperationalError, DisconnectionError) as e:
        if isinstance(e, OperationalError) and not e.connection_invalidated:
            raise
        # If the driver marked this as a disconnect, discard stale pooled connections.
        logger.warning(f"DB connection error in request, invalidating pool: {e}")
        engine.dispose()
        raise
    finally:
        db.close()


def init_db():
    """Buat semua tabel jika belum ada. Retry sampai DB siap."""
    import time
    max_retries = 30
    for attempt in range(max_retries):
        try:
            Base.metadata.create_all(bind=engine)
            with engine.begin() as conn:
                migrate_invoice_kendaraan_legacy_column(conn)
                migrate_mutasi_kas_kind(conn)
                migrate_mutasi_kas_links(conn)
                migrate_mutasi_kas_duplicate_tracking(conn)
                migrate_mutasi_kas_rekening_key(conn)
                migrate_mutasi_kas_link_allocations(conn)
                migrate_mutasi_kas_classification(conn)
                migrate_mutasi_kas_supplier_memory(conn)
                migrate_invoice_po_item_order(conn)
                migrate_user_roles(conn)
                migrate_po_supplier_purchase_columns(conn)
                migrate_po_supplier_receipt_status(conn)
                migrate_po_supplier_shortage_tracking(conn)
                migrate_po_detail_supplier_id(conn)
                migrate_invoice_detail_supplier_id(conn)
                migrate_po_supplier_debt_dates(conn)
                migrate_transaksi_belanja_indexes(conn)
            try:
                with engine.connect() as conn:
                    conn.execute(text("ALTER TABLE master_harga MODIFY COLUMN margin_persen DECIMAL(10, 2) DEFAULT 0.00;"))
                    conn.commit()
            except Exception:
                pass
            print(f"✅ Database connected (attempt {attempt + 1})")
            return
        except Exception as e:
            if attempt < max_retries - 1:
                print(f"⏳ DB not ready yet (attempt {attempt + 1}/{max_retries}), retrying in 3s... ({e})")
                time.sleep(3)
            else:
                raise RuntimeError(f"❌ Cannot connect to database after {max_retries} attempts: {e}")


def check_connection():
    """Cek koneksi ke database."""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as e:
        print(f"Database connection error: {e}")
        return False
