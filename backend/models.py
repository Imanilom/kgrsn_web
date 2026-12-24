"""
Semua model SQLAlchemy untuk sistem PO Management.
"""
from sqlalchemy import (
    Column, Integer, String, Text, DateTime, Date,
    Numeric, Boolean, ForeignKey, Enum as SAEnum, JSON, UniqueConstraint, Index
)
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from database import Base
import enum


# ─── Enums ────────────────────────────────────────────────────────────────────

class UserRole(str, enum.Enum):
    super_admin = "super_admin"
    admin = "admin"
    admin_koperasi = "admin_koperasi"
    auditor = "auditor"
    finance = "finance"
    akuntan = "akuntan"    # Dapat buat PO, PO Realisasi, terima invoice
    operator = "operator"  # Legacy
    dapur = "dapur"        # Akses dapur / kitchen


class POStatus(str, enum.Enum):
    draft = "draft"
    approved = "approved"
    delivered = "delivered"
    invoiced = "invoiced"
    cancelled = "cancelled"


class InvoiceStatus(str, enum.Enum):
    unpaid = "unpaid"
    paid = "paid"
    cancelled = "cancelled"


class SJStatus(str, enum.Enum):
    pending = "pending"
    sent = "sent"
    received = "received"


class SatuanWaktuKendaraan(str, enum.Enum):
    hari = "hari"
    minggu = "minggu"
    dua_minggu = "2 minggu"
    bulan = "bulan"


class RABStatus(str, enum.Enum):
    draft = "draft"
    approved = "approved"
    closed = "closed"


class RealisasiStatus(str, enum.Enum):
    draft = "draft"
    submitted = "submitted"   # Diajukan ke admin
    approved = "approved"     # Disetujui admin
    rejected = "rejected"


class RekapStatus(str, enum.Enum):
    draft = "draft"
    final = "final"           # Sudah jadi draft invoice


class HutangStatus(str, enum.Enum):
    belum_lunas = "belum_lunas"
    sebagian = "sebagian"
    lunas = "lunas"


class PiutangStatus(str, enum.Enum):
    belum_lunas = "belum_lunas"
    sebagian = "sebagian"
    lunas = "lunas"


class RekapPembeljanStatus(str, enum.Enum):
    draft = "draft"
    final = "final"


class BelanjaStatus(str, enum.Enum):
    draft = "draft"
    lunas = "lunas"
    sebagian = "sebagian"


class KategoriOperasional(str, enum.Enum):
    gaji = "gaji"
    utilitas = "utilitas"        # Listrik, air, gas
    transport = "transport"
    sewa = "sewa"
    perawatan = "perawatan"
    marketing = "marketing"
    lainnya = "lainnya"


class JenisPorsi(str, enum.Enum):
    kecil = "kecil"  # Rp 8.000 / penerima manfaat
    besar = "besar"  # Rp 10.000 / penerima manfaat


class JenisPO(str, enum.Enum):
    bahan_baku = "bahan_baku"   # PO Bahan Baku — terikat pagu
    ops = "ops"                  # PO Operasional — tidak terikat pagu

class NotifType(str, enum.Enum):
    po_created = "po_created"
    po_approved = "po_approved"
    po_rejected = "po_rejected"
    system = "system"


# ─── Models ───────────────────────────────────────────────────────────────────

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(100), unique=True, nullable=True)
    full_name = Column(String(100), nullable=True)
    hashed_password = Column(String(255), nullable=False)
    role = Column(SAEnum(UserRole), default=UserRole.operator, nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=True)
    is_active = Column(Boolean, default=True)
    rekening = Column(String(100), nullable=True)
    nama_bank = Column(String(100), nullable=True)
    nama_rekening = Column(String(100), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    dapur = relationship("Dapur")


class Dapur(Base):
    __tablename__ = "dapur"

    id = Column(Integer, primary_key=True, index=True)
    kode = Column(String(20), unique=True, nullable=False, index=True)
    nama = Column(String(100), nullable=False)
    alamat = Column(Text, nullable=True)
    kontak = Column(String(50), nullable=True)
    email = Column(String(100), nullable=True)
    is_active = Column(Boolean, default=True)
    # ── Konfigurasi Laporan Laba Rugi ──────────────────────────────────────
    # True  = dapur ini punya laporan L/R mandiri (terpisah dari grup gabungan)
    laporan_terpisah = Column(Boolean, default=False, nullable=False)
    # Jika laporan_terpisah = True, overhead dihitung sebagai persen dari laba kotor.
    # Contoh: 4.00 → 4% × laba_kotor. NULL = gunakan OperasionalCost aktual.
    overhead_persen = Column(Numeric(5, 2), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    purchase_orders = relationship("PurchaseOrder", back_populates="dapur")
    invoices = relationship("Invoice", back_populates="dapur")
    rab_list = relationship("RAB", back_populates="dapur")
    jadwal_pm = relationship("JadwalPM", back_populates="dapur")
    realisasi_list = relationship("PORealisasi", back_populates="dapur")


class Notification(Base):
    __tablename__ = "notification"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    title = Column(String(200), nullable=False)
    message = Column(Text, nullable=False)
    is_read = Column(Boolean, default=False)
    notif_type = Column(SAEnum(NotifType), default=NotifType.system)
    link = Column(String(200), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    
    user = relationship("User")


class MasterItem(Base):
    __tablename__ = "master_item"

    id = Column(Integer, primary_key=True, index=True)
    kode_item = Column(String(50), unique=True, nullable=False, index=True)
    nama_item = Column(String(200), nullable=False, index=True)
    satuan = Column(String(20), nullable=True)         # kg, pcs, liter, dll
    kategori = Column(String(50), nullable=True)       # groceries, perishable, dll
    deskripsi = Column(Text, nullable=True)
    alias = Column(Text, nullable=True)                # JSON list of alternative names
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    harga_list = relationship("MasterHarga", back_populates="item")
    po_details = relationship("PODetail", back_populates="item")


class MasterHarga(Base):
    __tablename__ = "master_harga"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=False)
    harga_beli = Column(Numeric(15, 2), nullable=False, default=0)
    harga_jual = Column(Numeric(15, 2), nullable=False, default=0)
    margin_persen = Column(Numeric(10, 2), default=0.00)
    supplier = Column(String(100), nullable=True)
    berlaku_dari = Column(Date, nullable=False)
    berlaku_sampai = Column(Date, nullable=True)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    # Relationships
    item = relationship("MasterItem", back_populates="harga_list")
    updated_by_user = relationship("User")


class DapurItemSupplier(Base):
    __tablename__ = "dapur_item_supplier"
    __table_args__ = (
        UniqueConstraint("dapur_id", "item_id", name="uq_dapur_item_supplier_item"),
    )

    id = Column(Integer, primary_key=True, index=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=False)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=False)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    dapur = relationship("Dapur")
    item = relationship("MasterItem")
    supplier = relationship("Supplier")
    updated_by_user = relationship("User")


class PurchaseOrder(Base):
    __tablename__ = "purchase_order"

    id = Column(Integer, primary_key=True, index=True)
    nomor_po = Column(String(50), unique=True, nullable=False, index=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    tanggal_po = Column(Date, nullable=False)
    tanggal_kirim = Column(Date, nullable=True)
    status = Column(SAEnum(POStatus), default=POStatus.draft)
    pdf_path = Column(String(500), nullable=True)            # Path ke file PDF asli
    total_nilai = Column(Numeric(15, 2), default=0)
    # Budget breakdown for PM (Penerima Manfaat)
    jumlah_pm_kecil = Column(Integer, default=0)             # Jumlah PM porsi kecil
    jumlah_pm_besar = Column(Integer, default=0)             # Jumlah PM porsi besar
    budget_kecil = Column(Numeric(15, 2), default=0)         # Rp 8.000 × jumlah_pm_kecil
    budget_besar = Column(Numeric(15, 2), default=0)         # Rp 10.000 × jumlah_pm_besar
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    jenis_po = Column(SAEnum(JenisPO), default=JenisPO.bahan_baku, nullable=False)

    # Relationships
    dapur = relationship("Dapur", back_populates="purchase_orders")
    details = relationship(
        "PODetail",
        back_populates="po",
        cascade="all, delete-orphan",
        order_by=lambda: (PODetail.urutan, PODetail.id),
    )
    invoices = relationship("Invoice", back_populates="po")
    surat_jalan = relationship("SuratJalan", back_populates="po")
    realisasi_list = relationship("PORealisasi", back_populates="po")
    created_by_user = relationship("User", foreign_keys=[created_by])
    approved_by_user = relationship("User", foreign_keys=[approved_by])


class PODetail(Base):
    __tablename__ = "po_detail"

    id = Column(Integer, primary_key=True, index=True)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=False)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=True)
    urutan = Column(Integer, nullable=False, default=0, server_default="0")
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)  # Nullable sebelum di-map
    nama_item_raw = Column(String(200), nullable=True)    # Nama asli dari PDF
    qty = Column(Numeric(10, 3), default=0)
    satuan = Column(String(20), nullable=True)
    harga_satuan = Column(Numeric(15, 2), default=0)
    harga_jual = Column(Numeric(15, 2), default=0)
    subtotal = Column(Numeric(15, 2), default=0)
    catatan = Column(Text, nullable=True)

    # Relationships
    po = relationship("PurchaseOrder", back_populates="details")
    supplier = relationship("Supplier")
    item = relationship("MasterItem", back_populates="po_details")
    alokasi_belanja = relationship("BelanjaPOAlokasi", back_populates="po_detail", cascade="all, delete-orphan")


class Invoice(Base):
    __tablename__ = "invoice"

    id = Column(Integer, primary_key=True, index=True)
    nomor_invoice = Column(String(50), unique=True, nullable=False, index=True)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=True)  # Nullable jika dari rekap
    realisasi_id = Column(Integer, ForeignKey("po_realisasi.id"), nullable=True)  # Invoice dari realisasi
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=True)  # Nullable jika invoice konsolidasi
    tanggal_invoice = Column(Date, nullable=False)
    jatuh_tempo = Column(Date, nullable=True)
    subtotal = Column(Numeric(15, 2), default=0)
    total = Column(Numeric(15, 2), default=0)    # Sama dengan subtotal (no pajak)
    status = Column(SAEnum(InvoiceStatus), default=InvoiceStatus.unpaid)
    pdf_path = Column(String(500), nullable=True)
    catatan = Column(Text, nullable=True)
    is_draft = Column(Boolean, default=False)    # True = draft invoice / penawaran harga
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    paid_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    po = relationship("PurchaseOrder", back_populates="invoices")
    realisasi = relationship("PORealisasi", back_populates="invoices")
    dapur = relationship("Dapur", back_populates="invoices")
    details = relationship(
        "InvoiceDetail",
        back_populates="invoice",
        cascade="all, delete-orphan",
        order_by=lambda: (InvoiceDetail.urutan, InvoiceDetail.id),
    )
    created_by_user = relationship("User")


class InvoiceDetail(Base):
    __tablename__ = "invoice_detail"

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoice.id"), nullable=False)
    urutan = Column(Integer, nullable=False, default=0, server_default="0")
    po_detail_id = Column(Integer, ForeignKey("po_detail.id"), nullable=True)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    qty = Column(Numeric(10, 3), default=0)
    qty_po = Column(Numeric(10, 3), nullable=True)         # Qty dari PO asli
    qty_realisasi = Column(Numeric(10, 3), nullable=True)  # Qty aktual realisasi
    satuan = Column(String(20), nullable=True)
    harga_jual = Column(Numeric(15, 2), default=0)    # harga beli × 1.15
    harga_beli = Column(Numeric(15, 2), default=0)
    subtotal = Column(Numeric(15, 2), default=0)

    # Relationships
    invoice = relationship("Invoice", back_populates="details")
    po_detail = relationship("PODetail")
    supplier = relationship("Supplier", lazy="joined")

    @property
    def supplier_nama(self):
        return self.supplier.nama if self.supplier else None


class SuratJalan(Base):
    __tablename__ = "surat_jalan"

    id = Column(Integer, primary_key=True, index=True)
    nomor_sj = Column(String(50), unique=True, nullable=False, index=True)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    tanggal_kirim = Column(Date, nullable=False)
    pengirim = Column(String(100), nullable=True)
    penerima = Column(String(100), nullable=True)
    status = Column(SAEnum(SJStatus), default=SJStatus.pending)
    pdf_path = Column(String(500), nullable=True)
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    po = relationship("PurchaseOrder", back_populates="surat_jalan")
    dapur = relationship("Dapur")
    details = relationship("SuratJalanDetail", back_populates="surat_jalan", cascade="all, delete-orphan")
    created_by_user = relationship("User")


class SuratJalanDetail(Base):
    __tablename__ = "surat_jalan_detail"

    id = Column(Integer, primary_key=True, index=True)
    sj_id = Column(Integer, ForeignKey("surat_jalan.id"), nullable=False)
    po_detail_id = Column(Integer, ForeignKey("po_detail.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    qty = Column(Numeric(10, 3), default=0)
    satuan = Column(String(20), nullable=True)
    keterangan = Column(Text, nullable=True)

    # Relationships
    surat_jalan = relationship("SuratJalan", back_populates="details")


class RAB(Base):
    __tablename__ = "rab"

    id = Column(Integer, primary_key=True, index=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    periode_bulan = Column(Integer, nullable=False)   # 1-12
    periode_tahun = Column(Integer, nullable=False)
    total_anggaran = Column(Numeric(15, 2), default=0)
    total_realisasi = Column(Numeric(15, 2), default=0)
    status = Column(SAEnum(RABStatus), default=RABStatus.draft)
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    dapur = relationship("Dapur", back_populates="rab_list")
    details = relationship("RABDetail", back_populates="rab", cascade="all, delete-orphan")
    created_by_user = relationship("User")


class RABDetail(Base):
    __tablename__ = "rab_detail"

    id = Column(Integer, primary_key=True, index=True)
    rab_id = Column(Integer, ForeignKey("rab.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    qty_anggaran = Column(Numeric(10, 3), default=0)
    harga_anggaran = Column(Numeric(15, 2), default=0)
    subtotal_anggaran = Column(Numeric(15, 2), default=0)
    qty_realisasi = Column(Numeric(10, 3), default=0)
    harga_realisasi = Column(Numeric(15, 2), default=0)
    subtotal_realisasi = Column(Numeric(15, 2), default=0)

    # Relationships
    rab = relationship("RAB", back_populates="details")
    item = relationship("MasterItem")


class JadwalPM(Base):
    """Jadwal Penerima Manfaat per hari per dapur — dasar perhitungan pagu.
    
    Satu dapur dapat memiliki dua jenis porsi (kecil & besar) per hari.
    Pagu total harian = pagu_kecil + pagu_besar.
    """
    __tablename__ = "jadwal_pm"
    __table_args__ = (
        UniqueConstraint("dapur_id", "tanggal", "jenis_porsi", name="uq_jadwal_pm_dapur_tanggal_porsi"),
    )

    id = Column(Integer, primary_key=True, index=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    tanggal = Column(Date, nullable=False)
    jumlah_pm = Column(Integer, nullable=False, default=0)
    jenis_porsi = Column(SAEnum(JenisPorsi), nullable=False, default=JenisPorsi.kecil)
    pagu_harian = Column(Numeric(15, 2), nullable=False, default=0)  # jumlah_pm × tarif
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    # Relationships
    dapur = relationship("Dapur", back_populates="jadwal_pm")
    created_by_user = relationship("User")


class PORealisasi(Base):
    """
    Realisasi PO: qty aktual yang benar-benar dikirim/diterima.
    Dibuat oleh akuntan berdasarkan PO asli (qty bisa berubah).
    Invoice di-generate dari PO Realisasi (bukan PO asli).
    """
    __tablename__ = "po_realisasi"

    id = Column(Integer, primary_key=True, index=True)
    nomor_realisasi = Column(String(50), unique=True, nullable=False, index=True)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    tanggal_realisasi = Column(Date, nullable=False)
    status = Column(SAEnum(RealisasiStatus), default=RealisasiStatus.draft)
    total_nilai = Column(Numeric(15, 2), default=0)   # Harga beli (dari PO)
    total_nilai_jual = Column(Numeric(15, 2), default=0)  # Harga jual (×1.15)
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    po = relationship("PurchaseOrder", back_populates="realisasi_list")
    dapur = relationship("Dapur", back_populates="realisasi_list")
    details = relationship("PORealisasiDetail", back_populates="realisasi", cascade="all, delete-orphan")
    invoices = relationship("Invoice", back_populates="realisasi")
    created_by_user = relationship("User", foreign_keys=[created_by])
    approved_by_user = relationship("User", foreign_keys=[approved_by])


class PORealisasiDetail(Base):
    __tablename__ = "po_realisasi_detail"

    id = Column(Integer, primary_key=True, index=True)
    realisasi_id = Column(Integer, ForeignKey("po_realisasi.id"), nullable=False)
    po_detail_id = Column(Integer, ForeignKey("po_detail.id"), nullable=True)  # Referensi ke PO asli
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item_raw = Column(String(200), nullable=True)
    qty_po = Column(Numeric(10, 3), default=0)         # Qty dari PO asli
    qty_realisasi = Column(Numeric(10, 3), default=0)  # Qty aktual
    satuan = Column(String(20), nullable=True)
    harga_satuan = Column(Numeric(15, 2), default=0)   # Harga beli
    harga_jual = Column(Numeric(15, 2), default=0)     # Harga jual (×1.15)
    subtotal = Column(Numeric(15, 2), default=0)       # qty_realisasi × harga_satuan
    subtotal_jual = Column(Numeric(15, 2), default=0)  # qty_realisasi × harga_jual
    catatan = Column(Text, nullable=True)

    # Relationships
    realisasi = relationship("PORealisasi", back_populates="details")
    po_detail = relationship("PODetail")
    item = relationship("MasterItem")


class RekapMinggu(Base):
    """
    Rekap konsolidasi semua PO Realisasi dalam satu minggu dari semua dapur.
    Admin membuat rekap ini lalu generate draft invoice/penawaran harga.
    """
    __tablename__ = "rekap_minggu"

    id = Column(Integer, primary_key=True, index=True)
    nomor_rekap = Column(String(50), unique=True, nullable=False, index=True)
    tanggal_mulai = Column(Date, nullable=False)   # Senin
    tanggal_selesai = Column(Date, nullable=False)  # Minggu
    status = Column(SAEnum(RekapStatus), default=RekapStatus.draft)
    total_nilai_beli = Column(Numeric(15, 2), default=0)
    total_nilai_jual = Column(Numeric(15, 2), default=0)
    catatan = Column(Text, nullable=True)
    invoice_path = Column(String(500), nullable=True)   # PDF draft invoice
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    details = relationship("RekapMingguDetail", back_populates="rekap", cascade="all, delete-orphan")
    created_by_user = relationship("User")


class RekapMingguDetail(Base):
    """Satu baris rekap = satu item × satu tanggal × satu dapur."""
    __tablename__ = "rekap_minggu_detail"

    id = Column(Integer, primary_key=True, index=True)
    rekap_id = Column(Integer, ForeignKey("rekap_minggu.id"), nullable=False)
    tanggal = Column(Date, nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    satuan = Column(String(20), nullable=True)
    qty_total = Column(Numeric(10, 3), default=0)      # Total qty semua dapur
    harga_beli = Column(Numeric(15, 2), default=0)     # Dari master_harga saat ini
    harga_jual = Column(Numeric(15, 2), default=0)     # harga_beli × 1.15
    subtotal_beli = Column(Numeric(15, 2), default=0)
    subtotal_jual = Column(Numeric(15, 2), default=0)

    # Relationships
    rekap = relationship("RekapMinggu", back_populates="details")
    dapur = relationship("Dapur")
    item = relationship("MasterItem")


# ─── Supplier ─────────────────────────────────────────────────────────────────

class Supplier(Base):
    """Master data supplier/vendor bahan baku."""
    __tablename__ = "supplier"

    id = Column(Integer, primary_key=True, index=True)
    kode = Column(String(20), unique=True, nullable=False, index=True)
    nama = Column(String(150), nullable=False)
    alamat = Column(Text, nullable=True)
    kontak = Column(String(50), nullable=True)
    email = Column(String(100), nullable=True)
    kategori = Column(String(50), nullable=True)   # Bahan pokok, sembako, dll
    terms_pembayaran = Column(Integer, default=0)   # Jatuh tempo dalam hari
    rekening = Column(String(100), nullable=True)   # No rekening bank
    nama_bank = Column(String(50), nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    hutang_list = relationship("HutangSupplier", back_populates="supplier")


class HutangSupplier(Base):
    """Hutang perusahaan ke supplier setelah menerima barang."""
    __tablename__ = "hutang_supplier"

    id = Column(Integer, primary_key=True, index=True)
    nomor_hutang = Column(String(50), unique=True, nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=False)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=True)  # Referensi PO
    tanggal = Column(Date, nullable=False)
    jatuh_tempo = Column(Date, nullable=True)
    jumlah = Column(Numeric(15, 2), nullable=False, default=0)          # Total hutang
    jumlah_terbayar = Column(Numeric(15, 2), default=0)
    sisa = Column(Numeric(15, 2), default=0)                             # jumlah - terbayar
    status = Column(SAEnum(HutangStatus), default=HutangStatus.belum_lunas)
    deskripsi = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    supplier = relationship("Supplier", back_populates="hutang_list")
    po = relationship("PurchaseOrder")
    pembayaran_list = relationship("PembayaranHutang", back_populates="hutang", cascade="all, delete-orphan")
    created_by_user = relationship("User")


class PembayaranHutang(Base):
    """Riwayat pembayaran hutang ke supplier."""
    __tablename__ = "pembayaran_hutang"

    id = Column(Integer, primary_key=True, index=True)
    hutang_id = Column(Integer, ForeignKey("hutang_supplier.id"), nullable=False)
    tanggal_bayar = Column(Date, nullable=False)
    jumlah_bayar = Column(Numeric(15, 2), nullable=False)
    metode = Column(String(50), nullable=True)   # Transfer, tunai, cek
    referensi = Column(String(100), nullable=True)  # No. transfer / cek
    catatan = Column(Text, nullable=True)
    bukti_bayar_path = Column(String(500), nullable=True)   # Upload bukti transfer/pembayaran
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    # Relationships
    hutang = relationship("HutangSupplier", back_populates="pembayaran_list")
    created_by_user = relationship("User")


class ReimbursementStatus(str, enum.Enum):
    pending = "pending"
    approved = "approved"
    rejected = "rejected"
    paid = "paid"


class Reimbursement(Base):
    """
    Item ekstra yang ada di PORealisasi tapi TIDAK ada di PO asli.
    Item ini perlu dibayar (reimburse) langsung ke supplier.
    Dibuat otomatis saat realisasi di-approve.
    """
    __tablename__ = "reimbursement"

    id = Column(Integer, primary_key=True, index=True)
    realisasi_id = Column(Integer, ForeignKey("po_realisasi.id"), nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=True)   # Supplier yang dibayar
    nama_item = Column(String(200), nullable=False)
    satuan = Column(String(20), nullable=True)
    qty = Column(Numeric(10, 3), default=0)
    harga_satuan = Column(Numeric(15, 2), default=0)
    total = Column(Numeric(15, 2), default=0)
    status = Column(SAEnum(ReimbursementStatus), default=ReimbursementStatus.pending)
    catatan = Column(Text, nullable=True)
    bukti_path = Column(String(500), nullable=True)    # Bukti pembayaran
    rekening_relawan = Column(String(100), nullable=True)
    nama_bank_relawan = Column(String(100), nullable=True)
    nama_relawan = Column(String(100), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    realisasi = relationship("PORealisasi")
    dapur = relationship("Dapur")
    supplier = relationship("Supplier")
    created_by_user = relationship("User")


class PiutangDapur(Base):
    """Piutang dari dapur — tagihan yang belum dibayar dapur."""
    __tablename__ = "piutang_dapur"

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoice.id"), nullable=False, unique=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    jumlah = Column(Numeric(15, 2), nullable=False, default=0)
    jumlah_terbayar = Column(Numeric(15, 2), default=0)
    sisa = Column(Numeric(15, 2), default=0)
    status = Column(SAEnum(PiutangStatus), default=PiutangStatus.belum_lunas)
    jatuh_tempo = Column(Date, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    invoice = relationship("Invoice")
    dapur = relationship("Dapur")


class OperasionalCost(Base):
    """Pengeluaran operasional bulanan (gaji, utilitas, transport, dll)."""
    __tablename__ = "operasional_cost"

    id = Column(Integer, primary_key=True, index=True)
    tanggal = Column(Date, nullable=False)
    kategori = Column(SAEnum(KategoriOperasional), nullable=False)
    deskripsi = Column(String(200), nullable=False)
    jumlah = Column(Numeric(15, 2), nullable=False)
    periode_bulan = Column(Integer, nullable=False)    # 1-12
    periode_tahun = Column(Integer, nullable=False)
    catatan = Column(Text, nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    created_by_user = relationship("User")


# ─── Rekap Pembelanjaan Purchasing ────────────────────────────────────────────

class RekapPembelanjaan(Base):
    """
    Rekap konsolidasi pembelanjaan / pengeluaran bahan baku oleh purchasing.
    Bisa otomatis (dari PO approved/delivered) atau manual input.
    """
    __tablename__ = "rekap_pembelanjaan"

    id = Column(Integer, primary_key=True, index=True)
    nomor_rekap = Column(String(50), unique=True, nullable=False, index=True)
    periode_bulan = Column(Integer, nullable=False)    # 1-12
    periode_tahun = Column(Integer, nullable=False)
    tanggal_mulai = Column(Date, nullable=False)
    tanggal_selesai = Column(Date, nullable=False)
    jenis = Column(String(20), nullable=False, default="otomatis")  # otomatis | manual
    total_pembelian = Column(Numeric(15, 2), default=0)   # Total nilai beli
    total_item = Column(Integer, default=0)
    status = Column(SAEnum(RekapPembeljanStatus), default=RekapPembeljanStatus.draft)
    catatan = Column(Text, nullable=True)
    pdf_path = Column(String(500), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    details = relationship("RekapPembeljanDetail", back_populates="rekap", cascade="all, delete-orphan")
    created_by_user = relationship("User")


class RekapPembeljanDetail(Base):
    """Satu baris rekap pembelanjaan = satu item pada satu tanggal/PO."""
    __tablename__ = "rekap_pembeljan_detail"

    id = Column(Integer, primary_key=True, index=True)
    rekap_id = Column(Integer, ForeignKey("rekap_pembelanjaan.id"), nullable=False)
    tanggal = Column(Date, nullable=False)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=True)   # Null jika manual
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=True)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    satuan = Column(String(20), nullable=True)
    qty = Column(Numeric(10, 3), default=0)
    harga_satuan = Column(Numeric(15, 2), default=0)
    subtotal = Column(Numeric(15, 2), default=0)
    sumber = Column(String(20), default="po")   # po | manual
    catatan = Column(Text, nullable=True)

    # Relationships
    rekap = relationship("RekapPembelanjaan", back_populates="details")
    po = relationship("PurchaseOrder")
    supplier = relationship("Supplier")
    item = relationship("MasterItem")


# ─── Price History (untuk analisis tren harga) ───────────────────────────────

class PriceSumber(str, enum.Enum):
    excel_import  = "excel_import"
    po_realisasi  = "po_realisasi"
    manual        = "manual"


class PriceHistory(Base):
    """
    Histori harga pembelian per item per tanggal.
    Diisi dari:
    1. Import Excel (Rekap Mei-Juni 2026)
    2. Otomatis dari PO Realisasi yang diapprove
    3. Input manual
    """
    __tablename__ = "price_history"

    id          = Column(Integer, primary_key=True, index=True)
    item_id     = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item   = Column(String(200), nullable=False, index=True)   # ternormalisasi
    tanggal     = Column(Date, nullable=False, index=True)
    harga_beli  = Column(Numeric(15, 2), nullable=True)
    harga_jual  = Column(Numeric(15, 2), nullable=True)
    qty         = Column(Numeric(10, 3), nullable=True)
    satuan      = Column(String(30), nullable=True)
    dapur       = Column(String(100), nullable=True)
    sumber      = Column(SAEnum(PriceSumber), default=PriceSumber.manual)
    created_at  = Column(DateTime, server_default=func.now())

    # Relationship
    item = relationship("MasterItem", foreign_keys=[item_id])


class HetCache(Base):
    """Cache hasil scraping HET dari Kepokmas agar tidak scrape setiap request."""
    __tablename__ = "het_cache"

    id              = Column(Integer, primary_key=True)
    nama_item       = Column(String(200), nullable=False, unique=True, index=True)
    nama_kepokmas   = Column(String(200), nullable=True)
    komoditas_id    = Column(Integer, nullable=True)
    het_harga       = Column(Numeric(15, 2), nullable=True)
    match_score     = Column(Numeric(5, 2), nullable=True)
    updated_at      = Column(DateTime, server_default=func.now(), onupdate=func.now())


class KonfigurasiSystem(Base):
    """Tabel konfigurasi fleksibel untuk menyimpan parameter bisnis yang bisa diubah lewat UI."""
    __tablename__ = "konfigurasi_system"

    id          = Column(Integer, primary_key=True, autoincrement=True)
    kunci       = Column(String(100), nullable=False, unique=True, index=True)
    nilai       = Column(String(500), nullable=False)
    deskripsi   = Column(String(300), nullable=True)
    updated_at  = Column(DateTime, server_default=func.now(), onupdate=func.now())


# ─── Transaksi Belanja ────────────────────────────────────────────────────────

class TransaksiBelanja(Base):
    """
    Mencatat satu sesi pembelanjaan aktual (barang sudah dibeli/bayar ke supplier).
    Bisa mencakup barang untuk beberapa PO sekaligus.
    """
    __tablename__ = "transaksi_belanja"
    __table_args__ = (
        UniqueConstraint("auto_po_id", "supplier_id", name="uq_transaksi_auto_po_supplier"),
    )

    id                  = Column(Integer, primary_key=True, index=True)
    nomor_transaksi     = Column(String(50), unique=True, nullable=False, index=True)
    tanggal_belanja     = Column(Date, nullable=False, index=True)
    supplier_id         = Column(Integer, ForeignKey("supplier.id"), nullable=True, index=True)
    supplier_nama       = Column(String(150), nullable=True)  # jika tidak ada di master
    total               = Column(Numeric(15, 2), default=0)
    status              = Column(SAEnum(BelanjaStatus), default=BelanjaStatus.draft, index=True)
    catatan             = Column(Text, nullable=True)
    hutang_id           = Column(Integer, ForeignKey("hutang_supplier.id"), nullable=True)
    auto_po_id          = Column(Integer, ForeignKey("purchase_order.id"), nullable=True, index=True)
    nomor_nota_supplier = Column(String(100), nullable=True)
    receipt_confirmed_at = Column(DateTime, nullable=True)
    receipt_status      = Column(String(20), nullable=False, default="pending", server_default="pending")
    receipt_finalized_at = Column(DateTime, nullable=True)
    created_by          = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at          = Column(DateTime, server_default=func.now())
    updated_at          = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    supplier            = relationship("Supplier")
    hutang              = relationship("HutangSupplier")
    auto_po             = relationship("PurchaseOrder")
    details             = relationship("TransaksiBelanjDetail", back_populates="transaksi", cascade="all, delete-orphan")
    created_by_user     = relationship("User")


class MutasiKas(Base):
    __tablename__ = "mutasi_kas"
    __table_args__ = (
        UniqueConstraint("fingerprint", name="uq_mutasi_kas_fingerprint"),
    )

    id                      = Column(Integer, primary_key=True, index=True)
    tanggal                 = Column(Date, nullable=False, index=True)
    waktu                   = Column(DateTime, nullable=True)
    deskripsi               = Column(Text, nullable=False)
    jenis                   = Column(String(10), nullable=False, default="debit", server_default="debit")
    penerima_bank           = Column(String(200), nullable=True)
    bank_tujuan_key         = Column(String(80), nullable=True)
    jumlah                  = Column(Numeric(15, 2), nullable=False)
    saldo                   = Column(Numeric(15, 2), nullable=True)
    rekening_key            = Column(String(100), nullable=True, index=True)
    sumber_sheet            = Column(String(100), nullable=True)
    fingerprint             = Column(String(64), nullable=False)
    duplicate_of_id         = Column(
        Integer, ForeignKey("mutasi_kas.id", ondelete="SET NULL"), nullable=True, index=True
    )
    non_pembelian_kategori = Column(String(40), nullable=True, index=True)
    non_pembelian_catatan = Column(Text, nullable=True)
    non_pembelian_oleh = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    non_pembelian_pada = Column(DateTime, nullable=True)
    transaksi_belanja_id    = Column(
        Integer, ForeignKey("transaksi_belanja.id", ondelete="SET NULL"), nullable=True
    )
    imported_at             = Column(DateTime, server_default=func.now())


class MutasiKasTransaksi(Base):
    __tablename__ = "mutasi_kas_transaksi"

    mutasi_kas_id = Column(
        Integer, ForeignKey("mutasi_kas.id", ondelete="CASCADE"), primary_key=True
    )
    transaksi_belanja_id = Column(
        Integer, ForeignKey("transaksi_belanja.id", ondelete="CASCADE"), primary_key=True
    )
    jumlah_dialokasikan = Column(Numeric(15, 2), nullable=True)
    catatan_selisih = Column(Text, nullable=True)


class MutasiKasPO(Base):
    __tablename__ = "mutasi_kas_po"

    mutasi_kas_id = Column(
        Integer, ForeignKey("mutasi_kas.id", ondelete="CASCADE"), primary_key=True
    )
    po_id = Column(
        Integer, ForeignKey("purchase_order.id", ondelete="CASCADE"), primary_key=True
    )
    supplier_id = Column(
        Integer, ForeignKey("supplier.id", ondelete="CASCADE"), primary_key=True
    )


class MutasiKasInvoiceItem(Base):
    __tablename__ = "mutasi_kas_invoice_item"
    __table_args__ = (
        UniqueConstraint("invoice_detail_id", name="uq_mutasi_kas_invoice_item_detail"),
    )

    mutasi_kas_id = Column(
        Integer, ForeignKey("mutasi_kas.id", ondelete="CASCADE"), primary_key=True
    )
    invoice_detail_id = Column(
        Integer, ForeignKey("invoice_detail.id", ondelete="CASCADE"), primary_key=True
    )
    nilai_beli = Column(Numeric(15, 2), nullable=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class MutasiKasSupplierAlias(Base):
    __tablename__ = "mutasi_kas_supplier_alias"
    __table_args__ = (
        UniqueConstraint(
            "alias_normalized",
            "supplier_id",
            name="uq_mutasi_kas_supplier_alias",
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    alias = Column(String(200), nullable=False)
    alias_normalized = Column(String(200), nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("supplier.id", ondelete="CASCADE"), nullable=False)
    bank_key = Column(String(80), nullable=False, default="", server_default="", index=True)
    memory_kind = Column(String(20), nullable=False, default="recipient", server_default="recipient", index=True)
    meaning = Column(String(120), nullable=True)
    source = Column(String(20), nullable=False, default="learned", server_default="learned")
    confirmation_count = Column(Integer, nullable=False, default=0, server_default="0")
    is_locked = Column(Boolean, nullable=False, default=False, server_default="0")
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    updated_by = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    supplier = relationship("Supplier")
    created_by_user = relationship("User", foreign_keys=[created_by])
    updated_by_user = relationship("User", foreign_keys=[updated_by])


class MutasiKasClassificationRule(Base):
    __tablename__ = "mutasi_kas_classification_rule"
    __table_args__ = (
        UniqueConstraint("keyword_normalized", name="uq_mutasi_kas_classification_keyword"),
    )

    id = Column(Integer, primary_key=True, index=True)
    keyword = Column(String(120), nullable=False)
    keyword_normalized = Column(String(120), nullable=False, index=True)
    kategori = Column(String(40), nullable=False)
    is_active = Column(Boolean, nullable=False, default=True, server_default="1")
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())
    created_by_user = relationship("User")


class MutasiKasAuditLog(Base):
    __tablename__ = "mutasi_kas_audit_log"

    id = Column(Integer, primary_key=True, index=True)
    mutasi_kas_id = Column(Integer, ForeignKey("mutasi_kas.id", ondelete="SET NULL"), nullable=True, index=True)
    mutasi_fingerprint = Column(String(64), nullable=False)
    action = Column(String(40), nullable=False)
    source = Column(String(20), nullable=False)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    jumlah = Column(Numeric(15, 2), nullable=True)
    details = Column(Text, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    actor = relationship("User")


class LaporanKeuanganAuditLog(Base):
    __tablename__ = "laporan_keuangan_audit_log"

    id = Column(Integer, primary_key=True, index=True)
    action = Column(String(40), nullable=False)
    entity_type = Column(String(40), nullable=False)
    entity_id = Column(Integer, nullable=False, index=True)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    before_values = Column(JSON, nullable=False)
    after_values = Column(JSON, nullable=False)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), index=True)
    actor = relationship("User")


class SelisihBelanjaReview(Base):
    __tablename__ = "selisih_belanja_review"
    __table_args__ = (
        Index("ix_selisih_belanja_review_period", "tanggal_mulai", "tanggal_selesai"),
        Index("ix_selisih_belanja_review_status", "status"),
    )

    id = Column(Integer, primary_key=True)
    tanggal_mulai = Column(Date, nullable=False)
    tanggal_selesai = Column(Date, nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id", ondelete="SET NULL"), nullable=True)
    kunci_item = Column(String(300), nullable=False)
    nama_item = Column(String(200), nullable=True)
    satuan = Column(String(30), nullable=True)
    status = Column(String(20), nullable=False, default="belum_dicek")
    catatan = Column(Text, nullable=True)
    actor_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    dapur = relationship("Dapur")
    actor = relationship("User")


class AliasesSelisihBelanja(Base):
    __tablename__ = "aliases_selisih_belanja"
    __table_args__ = (
        UniqueConstraint(
            "nama_normalized",
            "satuan_normalized",
            "target_item_id",
            name="uq_alias_selisih_belanja",
        ),
        Index("ix_alias_selisih_belanja_name", "nama_normalized"),
    )

    id = Column(Integer, primary_key=True)
    nama_normalized = Column(String(200), nullable=False)
    satuan_normalized = Column(String(30), nullable=True)
    target_item_id = Column(Integer, ForeignKey("master_item.id", ondelete="SET NULL"), nullable=True)
    nama_tampil = Column(String(200), nullable=True)
    satuan_tampil = Column(String(30), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())

    target_item = relationship("MasterItem")
    creator = relationship("User")


class TransaksiBelanjDetail(Base):
    """Satu baris item dalam transaksi belanja. Satu item bisa dialokasikan ke banyak PO."""
    __tablename__ = "transaksi_belanj_detail"

    id              = Column(Integer, primary_key=True, index=True)
    transaksi_id    = Column(Integer, ForeignKey("transaksi_belanja.id"), nullable=False)
    item_id         = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item       = Column(String(200), nullable=False)
    satuan          = Column(String(20), nullable=True)
    qty_beli        = Column(Numeric(10, 3), default=0)    # qty aktual dibeli
    harga_satuan    = Column(Numeric(15, 2), default=0)    # harga aktual beli
    subtotal        = Column(Numeric(15, 2), default=0)

    # Relationships
    transaksi       = relationship("TransaksiBelanja", back_populates="details")
    item            = relationship("MasterItem")
    alokasi         = relationship("BelanjaPOAlokasi", back_populates="detail", cascade="all, delete-orphan")
    alokasi_tambahan = relationship("BelanjaPOTambahan", back_populates="detail", cascade="all, delete-orphan")


class BelanjaPOAlokasi(Base):
    """
    Alokasi qty pembelian ke PO Detail tertentu.
    Jika satu item ada di 2 PO, akan ada 2 baris alokasi.
    """
    __tablename__ = "belanja_po_alokasi"

    id              = Column(Integer, primary_key=True, index=True)
    detail_id       = Column(Integer, ForeignKey("transaksi_belanj_detail.id"), nullable=False)
    po_id           = Column(Integer, ForeignKey("purchase_order.id"), nullable=False)
    po_detail_id    = Column(Integer, ForeignKey("po_detail.id", ondelete="CASCADE"), nullable=False)
    qty_alokasi     = Column(Numeric(10, 3), default=0)   # berapa qty yang dialokasi ke PO ini
    harga_satuan    = Column(Numeric(15, 2), default=0)
    subtotal        = Column(Numeric(15, 2), default=0)
    status          = Column(String(30), nullable=False, default="active", server_default="active")
    keterangan      = Column(Text, nullable=True)

    # Relationships
    detail          = relationship("TransaksiBelanjDetail", back_populates="alokasi")
    po              = relationship("PurchaseOrder")
    po_detail       = relationship("PODetail", back_populates="alokasi_belanja")


class BelanjaPOTambahan(Base):
    """Pembelian aktual di luar baris rencana, tetap ditautkan ke PO sumber."""
    __tablename__ = "belanja_po_tambahan"

    id              = Column(Integer, primary_key=True, index=True)
    detail_id       = Column(Integer, ForeignKey("transaksi_belanj_detail.id"), nullable=False)
    po_id           = Column(Integer, ForeignKey("purchase_order.id"), nullable=False)
    qty_alokasi     = Column(Numeric(10, 3), nullable=False)
    harga_satuan    = Column(Numeric(15, 2), nullable=False)
    subtotal        = Column(Numeric(15, 2), nullable=False)

    detail          = relationship("TransaksiBelanjDetail", back_populates="alokasi_tambahan")
    po              = relationship("PurchaseOrder")


class POSupplierReceipt(Base):
    """Audit record for each partial or final supplier receipt note."""
    __tablename__ = "po_supplier_receipt"

    id = Column(Integer, primary_key=True, index=True)
    transaksi_id = Column(Integer, ForeignKey("transaksi_belanja.id"), nullable=False, index=True)
    po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=False)
    nomor_nota = Column(String(100), nullable=False)
    tanggal_nota = Column(Date, nullable=False)
    is_final = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class POSupplierReceiptDetail(Base):
    """Received quantities and prices recorded on a single supplier note."""
    __tablename__ = "po_supplier_receipt_detail"

    id = Column(Integer, primary_key=True, index=True)
    receipt_id = Column(Integer, ForeignKey("po_supplier_receipt.id"), nullable=False, index=True)
    po_detail_id = Column(Integer, ForeignKey("po_detail.id"), nullable=True)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=True)
    nama_item = Column(String(200), nullable=False)
    satuan = Column(String(20), nullable=True)
    qty_diterima = Column(Numeric(10, 3), nullable=False, default=0)
    faktor_konversi = Column(Numeric(15, 9), nullable=False, default=1, server_default="1")
    harga_satuan = Column(Numeric(15, 2), nullable=False, default=0)
    subtotal = Column(Numeric(15, 2), nullable=False, default=0)
    tambahan = Column(Boolean, nullable=False, default=False)
    harga_rencana = Column(Numeric(15, 2), nullable=False, default=0, server_default="0")
    qty_kurang = Column(Numeric(10, 3), nullable=False, default=0, server_default="0")
    shortage_action = Column(String(20), nullable=True)
    target_po_id = Column(Integer, ForeignKey("purchase_order.id"), nullable=True)


class PerubahanHargaLog(Base):
    __tablename__ = "perubahan_harga_log"

    id = Column(Integer, primary_key=True, index=True)
    item_id = Column(Integer, ForeignKey("master_item.id"), nullable=False, index=True)
    supplier_id = Column(Integer, ForeignKey("supplier.id"), nullable=False)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    harga_lama = Column(Numeric(15, 2), nullable=False)
    harga_baru = Column(Numeric(15, 2), nullable=False)
    sumber_transaksi_id = Column(Integer, ForeignKey("transaksi_belanja.id"), nullable=False)
    sumber_nota = Column(String(100), nullable=False)
    po_terdampak = Column(Text, nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, server_default=func.now())


class InvoiceKendaraan(Base):
    """
    Invoice khusus untuk penyewaan kendaraan per dapur.
    """
    __tablename__ = "invoice_kendaraan"

    id = Column(Integer, primary_key=True, index=True)
    nomor_invoice = Column(String(50), unique=True, nullable=False, index=True)
    dapur_id = Column(Integer, ForeignKey("dapur.id"), nullable=False)
    tanggal_invoice = Column(Date, nullable=False)
    kendaraan = Column(String(200), nullable=False, default="")
    harga_satuan = Column(Numeric(15, 2), nullable=False, default=0)
    satuan_waktu = Column(SAEnum(SatuanWaktuKendaraan), nullable=False, default=SatuanWaktuKendaraan.hari)
    kuantitas = Column(Numeric(10, 2), nullable=False, default=1)
    total_harga = Column(Numeric(15, 2), nullable=False, default=0)
    status = Column(SAEnum(InvoiceStatus), default=InvoiceStatus.unpaid)
    catatan = Column(Text, nullable=True)
    pdf_path = Column(String(500), nullable=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    paid_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now())
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationships
    dapur = relationship("Dapur")
    created_by_user = relationship("User")
    details = relationship("InvoiceKendaraanDetail", back_populates="invoice", cascade="all, delete-orphan")


class InvoiceKendaraanDetail(Base):
    __tablename__ = "invoice_kendaraan_detail"

    id = Column(Integer, primary_key=True, index=True)
    invoice_id = Column(Integer, ForeignKey("invoice_kendaraan.id"), nullable=False)
    kendaraan = Column(String(200), nullable=False)
    harga_satuan = Column(Numeric(15, 2), nullable=False, default=0)
    satuan_waktu = Column(SAEnum(SatuanWaktuKendaraan), nullable=False, default=SatuanWaktuKendaraan.hari)
    kuantitas = Column(Numeric(10, 2), nullable=False, default=1)
    subtotal = Column(Numeric(15, 2), nullable=False, default=0)

    invoice = relationship("InvoiceKendaraan", back_populates="details")
