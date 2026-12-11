"""Purchase Order router - CRUD + approve.
# Forced reload to swap reportlab with fpdf2
"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import and_, func, or_
from sqlalchemy.exc import OperationalError
from typing import Optional
from datetime import date, datetime, timedelta
from decimal import Decimal
import logging
import os
import uuid
import math
import models, schemas, auth
from database import get_db
from services.price_service import hitung_harga_jual
from services.po_recommender import cap_recommendations, convert_quantity, predict_item_quantity
from services.po_supplier_debt import (
    _po_detail_received_qty,
    _po_detail_stock_qty,
    _resolve_item_id,
    apply_po_price_impacts,
    build_po_price_impacts,
    confirm_po_supplier_receipt,
    create_provisional_supplier_purchases,
    get_po_supplier_receipt_status,
    record_po_supplier_receipt,
    recommend_suppliers_for_items,
    reassign_po_supplier_details,
    reassign_remaining_po_detail_supplier,
    reduce_po_detail_received_quantity,
    refresh_po_supplier_receipt_statuses,
    resolve_supplier_for_po_detail,
    set_dapur_item_supplier,
    set_future_dapur_item_supplier,
    validate_po_detail_quantity,
)
from services.po_invoice_sync import (
    recalculate_invoice_total,
    sync_invoice_detail_from_po,
)
from routers.jadwal_pm import _limit_mingguan, _terpakai_mingguan, _terpakai_harian, _hitung_pagu_total_harian
from routers.config import get_margin_persen
from services.rekap_pembelanjaan_generator import generate_rekap_pembelanjaan_pdf
from services.marketlist_generator import generate_marketlist_pdf
from services.marketlist_generator import generate_supplier_order_recap_pdf
from services.supplier_order_recap import build_supplier_order_recap_data

logger = logging.getLogger(__name__)


def _get_or_create_manual_item(
    db: Session,
    nama_item: str,
    satuan: str,
    harga_satuan,
    tanggal_po: date,
    user_id: int,
    harga_jual_manual: float = None,
) -> int:
    """Cari atau buat MasterItem + MasterHarga untuk item manual.
    Mengembalikan item_id.
    """
    nama_clean = nama_item.strip()
    # 1. Cek apakah sudah ada master item dengan nama yang sama (case-insensitive)
    existing = db.query(models.MasterItem).filter(
        func.lower(models.MasterItem.nama_item) == nama_clean.lower()
    ).first()
    if existing:
        return existing.id

    # 2. Buat baru dengan kode unik
    short_id = uuid.uuid4().hex[:8].upper()
    kode_baru = f"MANUAL-{short_id}"
    new_item = models.MasterItem(
        kode_item=kode_baru,
        nama_item=nama_clean,
        satuan=satuan or "pcs",
        kategori="lainnya",
        is_active=True
    )
    db.add(new_item)
    db.flush()
    item_id = new_item.id

    # 3. Buat harga dengan margin dari konfigurasi, atau gunakan manual
    if harga_jual_manual and float(harga_jual_manual) > 0:
        harga_jual = Decimal(str(harga_jual_manual))
        # Hitung balik margin_persen dari manual
        margin_pct = Decimal(0)
        if harga_satuan and float(harga_satuan) > 0:
            margin_pct = ((harga_jual - Decimal(str(harga_satuan))) / Decimal(str(harga_satuan)) * 100).quantize(Decimal("0.01"))
    else:
        margin = get_margin_persen(db)
        harga_jual = hitung_harga_jual(harga_satuan, margin=margin)
        margin_pct = (margin * 100).quantize(Decimal("0.01"))
        
    new_harga = models.MasterHarga(
        item_id=item_id,
        harga_beli=harga_satuan,
        harga_jual=harga_jual,
        margin_persen=margin_pct,
        berlaku_dari=tanggal_po,
        updated_by=user_id
    )
    db.add(new_harga)
    db.flush()
    return item_id


def _sync_po_details_from_master_harga(db: Session, po: models.PurchaseOrder):
    """
    Update PODetail.harga_jual sesuai data MasterHarga aktif untuk item_id terkait.
    Dibuat dengan batch/bulk query untuk menghindari N+1 problem.
    """
    if not po or not po.details:
        return
        
    nama_cleans = []
    for d in po.details:
        if not d.item_id and d.nama_item_raw:
            nama_cleans.append(d.nama_item_raw.strip().lower())
            
    existing_items_map = {}
    if nama_cleans:
        found_items = db.query(models.MasterItem).filter(
            func.lower(models.MasterItem.nama_item).in_(nama_cleans)
        ).all()
        for fi in found_items:
            existing_items_map[fi.nama_item.lower()] = fi.id
            
    item_ids_to_fetch = []
    for d in po.details:
        if not d.item_id and d.nama_item_raw:
            n_clean = d.nama_item_raw.strip().lower()
            if n_clean in existing_items_map:
                d.item_id = existing_items_map[n_clean]
        if d.item_id:
            item_ids_to_fetch.append(d.item_id)
            
    hargas_map = {}
    if item_ids_to_fetch:
        active_hargas = db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id.in_(item_ids_to_fetch),
            models.MasterHarga.berlaku_sampai.is_(None)
        ).all()
        for h in active_hargas:
            hargas_map[h.item_id] = h
            
    bought_po_detail_ids = set()
    po_detail_ids = [d.id for d in po.details if d.id]
    if po_detail_ids:
        bought_po_detail_ids = set(
            r[0] for r in db.query(models.BelanjaPOAlokasi.po_detail_id).filter(
                models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids)
            ).all()
        )

    for d in po.details:
        if d.id in bought_po_detail_ids:
            # Item sudah dibeli lewat transaksi belanja — harganya sesuai nota aktual, jangan ditimpa master
            continue
        if d.item_id:
            h_rec = hargas_map.get(d.item_id)
            if h_rec and h_rec.harga_jual and h_rec.harga_jual > 0:
                if d.harga_jual != h_rec.harga_jual:
                    d.harga_jual = h_rec.harga_jual
            elif not d.harga_jual or d.harga_jual <= 0:
                d.harga_jual = d.harga_satuan


def _sync_master_harga_from_po_details(db: Session, po: models.PurchaseOrder, user_id: int):
    """
    Jika item di PO belum memiliki MasterHarga sama sekali, buatkan record MasterHarga awal.
    Dibuat dengan batch query untuk menghindari N+1.
    """
    if not po or not po.details:
        return
        
    nama_cleans = []
    for d in po.details:
        if not d.item_id and d.nama_item_raw:
            nama_cleans.append(d.nama_item_raw.strip().lower())
            
    existing_items_map = {}
    if nama_cleans:
        found_items = db.query(models.MasterItem).filter(
            func.lower(models.MasterItem.nama_item).in_(nama_cleans)
        ).all()
        for fi in found_items:
            existing_items_map[fi.nama_item.lower()] = fi.id
            
    item_ids_to_check = []
    for d in po.details:
        if not d.item_id and d.nama_item_raw:
            n_clean = d.nama_item_raw.strip().lower()
            if n_clean in existing_items_map:
                d.item_id = existing_items_map[n_clean]
        if d.item_id:
            item_ids_to_check.append(d.item_id)
            
    hargas_map = {}
    if item_ids_to_check:
        active_hargas = db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id.in_(item_ids_to_check),
            models.MasterHarga.berlaku_sampai.is_(None)
        ).all()
        for h in active_hargas:
            hargas_map[h.item_id] = h

    for d in po.details:
        item_id = d.item_id
        if item_id:
            hbeli = Decimal(str(d.harga_satuan or 0))
            hjual = Decimal(str(d.harga_jual or 0)) if (d.harga_jual is not None and float(d.harga_jual) > 0) else hbeli

            current_harga = hargas_map.get(item_id)

            if not current_harga and (hbeli > 0 or hjual > 0):
                new_harga = models.MasterHarga(
                    item_id=item_id,
                    harga_beli=hbeli,
                    harga_jual=hjual if hjual > 0 else hbeli,
                    margin_persen=Decimal("0.0"),
                    berlaku_dari=po.tanggal_po or date.today(),
                    updated_by=user_id
                )
                db.add(new_harga)
                # add to map so we don't duplicate if same item appears again
                hargas_map[item_id] = new_harga
                
    db.commit()


router = APIRouter()


def generate_nomor_po(db: Session) -> str:
    today = date.today()
    count = db.query(func.count(models.PurchaseOrder.id)).scalar() + 1
    return f"PO/{today.year}/{today.month:02d}/{count:04d}"


@router.get("/marketlist/pdf")
def get_marketlist_pdf(
    tanggal: date,
    dapur_id: Optional[int] = None,
    mode: str = "marketlist",
    supplier_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.operator, models.UserRole.akuntan,
        models.UserRole.dapur
    )),
):
    if mode not in ("marketlist", "supplier_week", "supplier_day"):
        raise HTTPException(status_code=400, detail="Mode rekap PO tidak valid.")

    start_date = tanggal
    end_date = tanggal
    selected_supplier = None
    if mode == "supplier_week":
        if supplier_id is None:
            raise HTTPException(status_code=422, detail="Pilih supplier untuk rekap mingguan.")
        if current_user.role not in (
            models.UserRole.admin,
            models.UserRole.super_admin,
            models.UserRole.admin_koperasi,
            models.UserRole.finance,
            models.UserRole.akuntan,
        ):
            raise HTTPException(status_code=403, detail="Akses rekap mingguan supplier ditolak.")
        selected_supplier = db.query(models.Supplier).filter(
            models.Supplier.id == supplier_id,
            models.Supplier.is_active.is_(True),
        ).first()
        if not selected_supplier:
            raise HTTPException(status_code=404, detail="Supplier tidak ditemukan atau tidak aktif.")
        start_date = tanggal - timedelta(days=(tanggal.weekday() + 1) % 7)
        end_date = start_date + timedelta(days=6)

    query = (
        db.query(models.PurchaseOrder)
        .options(
            joinedload(models.PurchaseOrder.dapur),
            selectinload(models.PurchaseOrder.details).joinedload(models.PODetail.item),
            selectinload(models.PurchaseOrder.details).joinedload(models.PODetail.supplier),
        )
        .filter(
            models.PurchaseOrder.tanggal_po >= start_date,
            models.PurchaseOrder.tanggal_po <= end_date,
            models.PurchaseOrder.status != models.POStatus.cancelled
        )
    )
    if dapur_id is not None:
        query = query.filter(models.PurchaseOrder.dapur_id == dapur_id)
        
    po_list = query.all()
    
    if not po_list:
        raise HTTPException(status_code=400, detail="Tidak ada PO pada tanggal atau minggu tersebut.")

    if mode != "marketlist":
        recap_data = build_supplier_order_recap_data(
            db,
            po_list,
            mode,
            selected_supplier.id if selected_supplier else None,
        )
        if (
            mode == "supplier_week" and not recap_data["days"]
        ) or (
            mode == "supplier_day" and not recap_data["suppliers"]
        ):
            raise HTTPException(
                status_code=400,
                detail="Tidak ada item PO dengan supplier yang dapat direkap pada periode tersebut.",
            )
        recap_data["tanggal_mulai"] = start_date.isoformat()
        recap_data["tanggal_selesai"] = end_date.isoformat()
        pdf_path = generate_supplier_order_recap_pdf(recap_data)
        if not os.path.exists(pdf_path):
            raise HTTPException(status_code=500, detail="Gagal generate PDF rekap PO supplier")
        return FileResponse(
            pdf_path,
            media_type="application/pdf",
            filename=os.path.basename(pdf_path),
            headers={"Content-Disposition": f"attachment; filename={os.path.basename(pdf_path)}"},
        )

    grouped_items = {}
    
    for po in po_list:
        dapur_nama = po.dapur.nama if po.dapur else "Dapur Unknown"
        for d in po.details:
            nama = d.item.nama_item if d.item else (d.nama_item_raw or "Unknown")
            satuan = d.satuan or ""
            catatan = d.catatan or ""
            key = (d.item_id, nama.lower().strip() if not d.item_id else "", satuan.lower().strip(), catatan.lower().strip())

            if key not in grouped_items:
                grouped_items[key] = {
                    "nama_item": nama,
                    "satuan": satuan,
                    "catatan": catatan,
                    "qty_total": Decimal("0"),
                    "breakdown": {}
                }
            
            qty_dec = Decimal(str(d.qty or 0))
            grouped_items[key]["qty_total"] += qty_dec

            if dapur_nama not in grouped_items[key]["breakdown"]:
                grouped_items[key]["breakdown"][dapur_nama] = Decimal("0")
            grouped_items[key]["breakdown"][dapur_nama] += qty_dec

    items_for_pdf = []
    for val in grouped_items.values():
        breakdown_dict = {d_name: float(q) for d_name, q in val["breakdown"].items()}
        items_for_pdf.append({
            "nama_item": val["nama_item"],
            "satuan": val["satuan"],
            "catatan": val["catatan"],
            "qty_total": float(val["qty_total"]),
            "breakdown": breakdown_dict
        })

    # Urutkan berdasarkan nama item
    items_for_pdf.sort(key=lambda x: x["nama_item"].lower())

    dapur_name = "Semua Dapur"
    if dapur_id:
        d_obj = db.query(models.Dapur).filter(models.Dapur.id == dapur_id).first()
        if d_obj:
            dapur_name = d_obj.nama

    marketlist_data = {
        "tanggal": tanggal,
        "dapur_name": dapur_name,
        "items": items_for_pdf,
    }

    pdf_path = generate_marketlist_pdf(marketlist_data)
    if not os.path.exists(pdf_path):
        raise HTTPException(status_code=500, detail="Gagal generate PDF Marketlist")

    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=os.path.basename(pdf_path),
        headers={"Content-Disposition": f"attachment; filename={os.path.basename(pdf_path)}"}
    )



@router.get("/rekap/pdf")
def download_rekap_po_pdf(
    dapur_id: Optional[int] = None,
    status: Optional[models.POStatus] = None,
    jenis_po: Optional[models.JenisPO] = None,
    tanggal_dari: Optional[date] = None,
    tanggal_sampai: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Generate PDF rekap daftar PO untuk dikirim ke tim."""
    from fpdf import FPDF
    import tempfile
    
    q = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur))
        .filter(models.PurchaseOrder.status != models.POStatus.cancelled)
    )
    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        q = q.filter(models.PurchaseOrder.dapur_id == current_user.dapur_id)
    elif dapur_id:
        q = q.filter(models.PurchaseOrder.dapur_id == dapur_id)
    if status:
        q = q.filter(models.PurchaseOrder.status == status)
    if jenis_po:
        q = q.filter(models.PurchaseOrder.jenis_po == jenis_po)
    if tanggal_dari:
        q = q.filter(models.PurchaseOrder.tanggal_po >= tanggal_dari)
    if tanggal_sampai:
        q = q.filter(models.PurchaseOrder.tanggal_po <= tanggal_sampai)

    po_list = q.order_by(models.PurchaseOrder.tanggal_po.asc()).limit(500).all()

    class RekapPDF(FPDF):
        def header(self):
            self.set_font("helvetica", "B", 14)
            self.cell(0, 8, "REKAP DAFTAR PURCHASE ORDER", new_x="LMARGIN", new_y="NEXT", align="L")
            self.set_font("helvetica", "", 9)
            self.set_text_color(100, 100, 100)
            self.cell(0, 6, f"Dicetak: {date.today().strftime('%d %B %Y')}  |  Total: {len(po_list)} PO", new_x="LMARGIN", new_y="NEXT", align="L")
            self.ln(4)

    pdf = RekapPDF(orientation="L", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    # Table Header
    pdf.set_font("helvetica", "B", 9)
    pdf.set_fill_color(30, 58, 95)
    pdf.set_text_color(255, 255, 255)
    
    # 1cm = ~10 in fpdf
    col_w = [10, 45, 60, 25, 28, 25, 45]
    headers = ["No", "Nomor PO", "Dapur", "Jenis", "Tanggal PO", "Status", "Total Nilai"]
    for i, header in enumerate(headers):
        pdf.cell(col_w[i], 8, header, border=1, fill=True, align="C" if i == 0 or i > 2 else "L")
    pdf.ln(8)

    # Table Rows
    pdf.set_font("helvetica", "", 8)
    pdf.set_text_color(0, 0, 0)
    for i, po in enumerate(po_list, 1):
        jenis_label = "OPS" if po.jenis_po == models.JenisPO.ops else "Bahan Baku"
        total_str = f"Rp {int(po.total_nilai or 0):,}".replace(",", ".")
        fill = (i % 2 == 0)
        if fill:
            pdf.set_fill_color(248, 250, 252)
        else:
            pdf.set_fill_color(255, 255, 255)
            
        pdf.cell(col_w[0], 8, str(i), border=1, fill=fill, align="C")
        pdf.cell(col_w[1], 8, str(po.nomor_po or "-")[:22], border=1, fill=fill, align="L")
        pdf.cell(col_w[2], 8, str(po.dapur.nama if po.dapur else "-")[:30], border=1, fill=fill, align="L")
        pdf.cell(col_w[3], 8, jenis_label, border=1, fill=fill, align="C")
        pdf.cell(col_w[4], 8, po.tanggal_po.strftime("%d/%m/%Y") if po.tanggal_po else "-", border=1, fill=fill, align="C")
        pdf.cell(col_w[5], 8, (po.status.value if po.status else "").upper()[:12], border=1, fill=fill, align="C")
        pdf.cell(col_w[6], 8, total_str, border=1, fill=fill, align="R")
        pdf.ln(8)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
    tmp.close()
    pdf.output(tmp.name)

    filename = f"Rekap_PO_{date.today().strftime('%Y%m%d')}.pdf"
    return FileResponse(
        tmp.name, media_type="application/pdf", filename=filename,
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )

from pydantic import BaseModel
from typing import List

class BulkPDFRequest(BaseModel):
    po_ids: List[int]

@router.post("/bulk-pdf")
def download_bulk_po_pdf(
    payload: BulkPDFRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Generate 1 PDF file containing multiple POs (1 PO per page)."""
    from fpdf import FPDF
    import tempfile
    
    if not payload.po_ids:
        raise HTTPException(status_code=400, detail="Tidak ada PO yang dipilih")
        
    po_list = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur), joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item))
        .filter(models.PurchaseOrder.id.in_(payload.po_ids))
        .all()
    )
    
    if not po_list:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")

    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        for po in po_list:
            if po.dapur_id != current_user.dapur_id:
                raise HTTPException(status_code=403, detail="Akses ditolak untuk PO milik dapur lain")

    class BulkPOPDF(FPDF):
        pass

    pdf = BulkPOPDF(orientation="P", format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    
    for idx, po in enumerate(po_list):
        pdf.add_page()
        
        pdf.set_font("helvetica", "B", 16)
        pdf.cell(0, 10, "PURCHASE ORDER (PO)", new_x="LMARGIN", new_y="NEXT", align="C")
        pdf.ln(5)
        
        pdf.set_font("helvetica", "", 10)
        pdf.cell(30, 6, "Nomor PO:", 0, 0)
        pdf.cell(0, 6, po.nomor_po or "-", 0, 1)
        
        pdf.cell(30, 6, "Tanggal:", 0, 0)
        pdf.cell(0, 6, po.tanggal_po.strftime('%d %B %Y') if po.tanggal_po else "-", 0, 1)
        
        pdf.cell(30, 6, "Dapur:", 0, 0)
        pdf.cell(0, 6, po.dapur.nama if po.dapur else "-", 0, 1)
        
        jenis_label = "Operasional" if po.jenis_po == models.JenisPO.ops else "Bahan Baku"
        pdf.cell(30, 6, "Kategori:", 0, 0)
        pdf.cell(0, 6, jenis_label, 0, 1)
        
        pdf.ln(5)
        
        pdf.set_font("helvetica", "B", 10)
        pdf.set_fill_color(30, 58, 95)
        pdf.set_text_color(255, 255, 255)
        
        col_w = [10, 70, 55, 25, 25]
        headers = ["No", "Nama Barang", "Keterangan", "Qty", "Satuan"]
        for i, header in enumerate(headers):
            pdf.cell(col_w[i], 8, header, border=1, fill=True, align="C")
        pdf.ln(8)
        
        pdf.set_font("helvetica", "", 9)
        pdf.set_text_color(0, 0, 0)
        
        for i, detail in enumerate(po.details, 1):
            fill = (i % 2 == 0)
            if fill:
                pdf.set_fill_color(248, 250, 252)
            else:
                pdf.set_fill_color(255, 255, 255)
                
            nama = detail.nama_item_raw or (detail.item.nama_item if detail.item else "-")
            ket = detail.catatan or "-"
            qty = f"{float(detail.qty):.3f}".rstrip("0").rstrip(".")
            satuan = detail.satuan or "-"
            
            nama = str(nama)[:35]
            ket = str(ket)[:30]
            satuan = str(satuan)[:12]
            
            pdf.cell(col_w[0], 8, str(i), border=1, fill=fill, align="C")
            pdf.cell(col_w[1], 8, nama, border=1, fill=fill, align="L")
            pdf.cell(col_w[2], 8, ket, border=1, fill=fill, align="L")
            pdf.cell(col_w[3], 8, qty, border=1, fill=fill, align="R")
            pdf.cell(col_w[4], 8, satuan, border=1, fill=fill, align="C")
            pdf.ln(8)
            
        if po.catatan:
            pdf.ln(5)
            pdf.set_font("helvetica", "B", 10)
            pdf.cell(20, 6, "Catatan:", 0, 0)
            pdf.set_font("helvetica", "", 10)
            pdf.cell(0, 6, str(po.catatan)[:100], 0, 1)

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".pdf")
    tmp.close()
    pdf.output(tmp.name)

    filename = f"PO_Terpilih_{date.today().strftime('%Y%m%d')}.pdf"
    return FileResponse(
        tmp.name, media_type="application/pdf", filename=filename,
        headers={"Content-Disposition": f"attachment; filename={filename}"}
    )


@router.get("/budget-breakdown/{dapur_id}", response_model=schemas.BudgetBreakdownOut)
def get_budget_breakdown(
    dapur_id: int,
    tanggal: date,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Dapatkan breakdown budget (kecil/besar) untuk dapur pada tanggal tertentu dari JadwalPM."""
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if current_user.dapur_id != dapur_id:
            raise HTTPException(status_code=403, detail="Akses ditolak")

    # Ambil jadwal PM untuk tanggal ini
    jadwals = db.query(models.JadwalPM).filter(
        models.JadwalPM.dapur_id == dapur_id,
        models.JadwalPM.tanggal == tanggal,
    ).all()

    jumlah_pm_kecil = 0
    jumlah_pm_besar = 0
    budget_kecil = Decimal(0)
    budget_besar = Decimal(0)

    for jadwal in jadwals:
        if jadwal.jenis_porsi == models.JenisPorsi.kecil:
            jumlah_pm_kecil = jadwal.jumlah_pm
            budget_kecil = jadwal.pagu_harian
        elif jadwal.jenis_porsi == models.JenisPorsi.besar:
            jumlah_pm_besar = jadwal.jumlah_pm
            budget_besar = jadwal.pagu_harian

    total_budget_pm = budget_kecil + budget_besar

    return schemas.BudgetBreakdownOut(
        dapur_id=dapur_id,
        tanggal=tanggal,
        jumlah_pm_kecil=jumlah_pm_kecil,
        jumlah_pm_besar=jumlah_pm_besar,
        budget_kecil=budget_kecil,
        budget_besar=budget_besar,
        total_budget_pm=total_budget_pm,
    )


@router.get("/verify-jadwal/{dapur_id}/{tanggal_po}")
def verify_jadwal(
    dapur_id: int,
    tanggal_po: str,  # Format: YYYY-MM-DD
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Verify jadwal PM ada untuk dapur & tanggal sebelum membuat PO."""
    from datetime import datetime
    
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if current_user.dapur_id != dapur_id:
            raise HTTPException(status_code=403, detail="Akses ditolak")
    
    # Parse tanggal
    try:
        tanggal = datetime.strptime(tanggal_po, "%Y-%m-%d").date()
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Format tanggal tidak valid: {tanggal_po}")
    
    # Check jadwal
    jadwals = db.query(models.JadwalPM).filter(
        models.JadwalPM.dapur_id == dapur_id,
        models.JadwalPM.tanggal == tanggal,
    ).all()
    
    if not jadwals:
        all_dates = db.query(models.JadwalPM.tanggal).filter(
            models.JadwalPM.dapur_id == dapur_id
        ).distinct().order_by(models.JadwalPM.tanggal).limit(10).all()
        available_dates = ", ".join([str(d[0]) for d in all_dates]) if all_dates else "Tidak ada"
        
        return {
            "exists": False,
            "dapur_id": dapur_id,
            "tanggal": tanggal,
            "available_dates": available_dates,
            "message": f"Jadwal PM belum diisi untuk tanggal {tanggal}"
        }
    
    # Calculate pagu
    total_pagu = _hitung_pagu_total_harian(db, dapur_id, tanggal)
    terpakai = _terpakai_harian(db, dapur_id, tanggal)
    sisa = total_pagu - terpakai
    
    return {
        "exists": True,
        "dapur_id": dapur_id,
        "tanggal": tanggal,
        "jadwals": [
            {
                "jenis_porsi": j.jenis_porsi.value,
                "jumlah_pm": j.jumlah_pm,
                "pagu_harian": str(j.pagu_harian),
            }
            for j in jadwals
        ],
        "total_pagu": str(total_pagu),
        "terpakai": str(terpakai),
        "sisa": str(sisa),
        "message": f"Jadwal PM tersedia untuk {tanggal}"
    }


@router.get("/", response_model=schemas.PaginatedResponse[schemas.POListOut])
def list_po(
    dapur_id: Optional[int] = None,
    status: Optional[models.POStatus] = None,
    tanggal_po: Optional[date] = None,
    jenis_po: Optional[str] = None,
    search: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if not current_user.dapur_id:
            return {"data": [], "total": 0, "page": page, "size": limit, "total_pages": 0}
        dapur_id = current_user.dapur_id
    q = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur))
    )
    if dapur_id:
        q = q.filter(models.PurchaseOrder.dapur_id == dapur_id)
    if status:
        q = q.filter(models.PurchaseOrder.status == status)
    if tanggal_po:
        q = q.filter(models.PurchaseOrder.tanggal_po == tanggal_po)
    if jenis_po:
        q = q.filter(models.PurchaseOrder.jenis_po == models.JenisPO(jenis_po))
    if search:
        q = q.filter(models.PurchaseOrder.nomor_po.ilike(f"%{search}%"))

    total = q.count()
    skip = (page - 1) * limit
    items = q.order_by(models.PurchaseOrder.created_at.desc()).offset(skip).limit(limit).all()
    return {
        "data": items,
        "total": total,
        "page": page,
        "size": limit,
        "total_pages": math.ceil(total / limit) if limit else 1,
    }


@router.post("/recommendations")
def recommend_po_quantities(
    payload: schemas.PORecommendationRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if current_user.dapur_id != payload.dapur_id:
            raise HTTPException(status_code=403, detail="Akses dapur ditolak")

    jadwals = db.query(models.JadwalPM).filter(
        models.JadwalPM.dapur_id == payload.dapur_id,
        models.JadwalPM.tanggal == payload.tanggal_po,
    ).all()
    if not jadwals:
        raise HTTPException(status_code=400, detail="Jadwal PM belum tersedia untuk tanggal PO")

    target_pm = {"kecil": 0, "besar": 0}
    for jadwal in jadwals:
        target_pm[jadwal.jenis_porsi.value] = jadwal.jumlah_pm or 0
    target_pm_total = target_pm["kecil"] + target_pm["besar"]
    if target_pm_total <= 0:
        raise HTTPException(status_code=400, detail="Jumlah PM pada jadwal harus lebih dari nol")

    selected_ids = {item.item_id for item in payload.items if item.item_id is not None}
    master_items = {}
    if selected_ids:
        master_items = {
            item.id: item
            for item in db.query(models.MasterItem).filter(models.MasterItem.id.in_(selected_ids)).all()
        }
        if selected_ids - master_items.keys():
            raise HTTPException(status_code=404, detail="Master item tidak ditemukan")

    history_start = payload.tanggal_po - timedelta(days=365)
    pm_by_date = {}
    history_schedules = db.query(models.JadwalPM).filter(
        models.JadwalPM.dapur_id == payload.dapur_id,
        models.JadwalPM.tanggal >= history_start,
        models.JadwalPM.tanggal < payload.tanggal_po,
    ).all()
    for jadwal in history_schedules:
        day_pm = pm_by_date.setdefault(jadwal.tanggal, {"kecil": 0, "besar": 0})
        day_pm[jadwal.jenis_porsi.value] = jadwal.jumlah_pm or 0

    history_by_item = {}
    if selected_ids:
        actual_transaction = or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            and_(
                models.TransaksiBelanja.auto_po_id == models.BelanjaPOAlokasi.po_id,
                models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
            ),
        )
        allocated_rows = db.query(
            models.PurchaseOrder.tanggal_po,
            models.PurchaseOrder.jumlah_pm_kecil,
            models.PurchaseOrder.jumlah_pm_besar,
            models.PODetail.item_id,
            models.TransaksiBelanjDetail.satuan,
            models.PODetail.satuan,
            models.BelanjaPOAlokasi.qty_alokasi,
        ).join(
            models.PODetail, models.PODetail.po_id == models.PurchaseOrder.id
        ).join(
            models.BelanjaPOAlokasi,
            models.BelanjaPOAlokasi.po_detail_id == models.PODetail.id,
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            models.BelanjaPOAlokasi.po_id == models.PurchaseOrder.id,
            models.PurchaseOrder.dapur_id == payload.dapur_id,
            models.PurchaseOrder.tanggal_po >= history_start,
            models.PurchaseOrder.tanggal_po < payload.tanggal_po,
            models.PurchaseOrder.status.in_((
                models.POStatus.approved,
                models.POStatus.delivered,
                models.POStatus.invoiced,
            )),
            models.PurchaseOrder.jenis_po == models.JenisPO.bahan_baku,
            models.PODetail.item_id.in_(selected_ids),
            models.BelanjaPOAlokasi.status != "superseded",
            actual_transaction,
        ).all()
        extra_rows = db.query(
            models.PurchaseOrder.tanggal_po,
            models.PurchaseOrder.jumlah_pm_kecil,
            models.PurchaseOrder.jumlah_pm_besar,
            models.TransaksiBelanjDetail.item_id,
            models.TransaksiBelanjDetail.satuan,
            models.TransaksiBelanjDetail.satuan,
            models.BelanjaPOTambahan.qty_alokasi,
        ).join(
            models.BelanjaPOTambahan,
            models.BelanjaPOTambahan.po_id == models.PurchaseOrder.id,
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            models.PurchaseOrder.dapur_id == payload.dapur_id,
            models.PurchaseOrder.tanggal_po >= history_start,
            models.PurchaseOrder.tanggal_po < payload.tanggal_po,
            models.PurchaseOrder.status.in_((
                models.POStatus.approved,
                models.POStatus.delivered,
                models.POStatus.invoiced,
            )),
            models.PurchaseOrder.jenis_po == models.JenisPO.bahan_baku,
            models.TransaksiBelanjDetail.item_id.in_(selected_ids),
            actual_transaction,
        ).all()

        for po_date, po_pm_kecil, po_pm_besar, item_id, actual_unit, planned_unit, raw_qty in (
            allocated_rows + extra_rows
        ):
            master_item = master_items.get(item_id)
            target_unit = master_item.satuan if master_item else actual_unit or planned_unit
            qty = convert_quantity(
                raw_qty,
                actual_unit or planned_unit or target_unit,
                target_unit or actual_unit or planned_unit,
            )
            if qty is None or qty <= 0:
                continue

            day_pm = pm_by_date.get(po_date)
            if day_pm and day_pm["kecil"] + day_pm["besar"] > 0:
                pm_kecil = day_pm["kecil"]
                pm_besar = day_pm["besar"]
            else:
                pm_kecil = po_pm_kecil or 0
                pm_besar = po_pm_besar or 0
            if pm_kecil + pm_besar <= 0:
                continue

            item_history = history_by_item.setdefault(item_id, {})
            observation = item_history.setdefault(po_date, {
                "tanggal": po_date,
                "pm_kecil": pm_kecil,
                "pm_besar": pm_besar,
                "qty": 0.0,
            })
            observation["qty"] += float(qty)

    candidate_lines = []
    for item in payload.items:
        catalog_item = master_items.get(item.item_id) if item.item_id is not None else None
        name = catalog_item.nama_item if catalog_item else item.nama_item
        unit = catalog_item.satuan if catalog_item and catalog_item.satuan else item.satuan
        prediction = predict_item_quantity(
            history=sorted(history_by_item.get(item.item_id, {}).values(), key=lambda row: row["tanggal"]),
            pm_kecil=target_pm["kecil"],
            pm_besar=target_pm["besar"],
            tanggal=payload.tanggal_po,
            current_qty=item.qty,
        ) if item.item_id is not None else {
            "qty": item.qty,
            "source": "qty_saat_ini",
            "observations": 0,
        }
        candidate_lines.append({
            "key": item.key,
            "item_id": item.item_id,
            "nama_item": name,
            "satuan": unit,
            "qty": prediction["qty"],
            "forecast_qty": prediction["qty"],
            "unit_price": Decimal(str(item.harga_jual)),
            "source": prediction["source"],
            "observations": prediction["observations"],
        })

    limit_mingguan = _limit_mingguan(db, payload.dapur_id, payload.tanggal_po)
    terpakai_mingguan = _terpakai_mingguan(db, payload.dapur_id, payload.tanggal_po)
    sisa_mingguan = max(limit_mingguan - terpakai_mingguan, Decimal(0))
    optimized = cap_recommendations(candidate_lines, sisa_mingguan)

    recommendations = [{
        "key": line["key"],
        "item_id": line["item_id"],
        "nama_item": line["nama_item"],
        "satuan": line["satuan"],
        "recommended_qty": float(line["qty"]),
        "forecast_qty": float(line["forecast_qty"]),
        "harga_jual": float(line["unit_price"]),
        "subtotal_rekomendasi": float(line["subtotal"]),
        "source": line["source"],
        "observations": line["observations"],
    } for line in optimized["recommendations"]]

    return {
        "recommendations": recommendations,
        "jumlah_pm_kecil": target_pm["kecil"],
        "jumlah_pm_besar": target_pm["besar"],
        "sisa_pagu_mingguan": float(sisa_mingguan),
        "forecast_total": float(optimized["raw_total"]),
        "recommended_total": float(optimized["recommended_total"]),
        "budget_limited": optimized["budget_limited"],
        "model_items": sum(line["source"] == "random_forest" for line in recommendations),
        "history_points": sum(line["observations"] for line in recommendations),
        "history_source": "transaksi_belanja_aktual",
    }


@router.get("/supplier-recommendations")
def recommend_po_suppliers(
    dapur_id: int,
    tanggal_po: date,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if current_user.dapur_id != dapur_id:
            raise HTTPException(status_code=403, detail="Akses dapur ditolak")

    item_ids = {
        item_id
        for (item_id,) in db.query(models.MasterItem.id).filter(
            models.MasterItem.is_active.is_(True)
        ).all()
    }
    recommendations = recommend_suppliers_for_items(
        db, dapur_id, item_ids, tanggal_po
    )
    return {
        "recommendations": [
            {"item_id": item_id, **recommendation}
            for item_id, recommendation in recommendations.items()
        ]
    }



def _po_purchase_health(db: Session, po: models.PurchaseOrder) -> dict:
    po_details = db.query(models.PODetail).filter(
        models.PODetail.po_id == po.id
    ).order_by(models.PODetail.urutan, models.PODetail.id).all()

    planned_allocations = db.query(models.BelanjaPOAlokasi).options(
        joinedload(models.BelanjaPOAlokasi.detail)
        .joinedload(models.TransaksiBelanjDetail.transaksi)
        .joinedload(models.TransaksiBelanja.supplier),
        joinedload(models.BelanjaPOAlokasi.po_detail),
    ).filter(
        models.BelanjaPOAlokasi.po_id == po.id,
        models.BelanjaPOAlokasi.status != "superseded",
    ).all()
    extra_allocations = db.query(models.BelanjaPOTambahan).options(
        joinedload(models.BelanjaPOTambahan.detail)
        .joinedload(models.TransaksiBelanjDetail.transaksi)
        .joinedload(models.TransaksiBelanja.supplier),
    ).filter(models.BelanjaPOTambahan.po_id == po.id).all()

    actual_by_line = {}
    transaction_map = {}

    def add_purchase_allocation(allocation, purchase_detail, transaction, po_detail, is_extra):
        if (
            transaction.auto_po_id is not None
            and transaction.auto_po_id != po.id
        ):
            return
        allocated_qty = Decimal(str(allocation.qty_alokasi or 0))
        allocated_total = Decimal(str(allocation.subtotal or 0))
        is_estimate = transaction.auto_po_id is not None and transaction.receipt_confirmed_at is None
        if is_estimate and allocated_qty <= 0 and allocated_total <= 0:
            return
        row = transaction_map.setdefault(transaction.id, {
            "id": transaction.id,
            "nomor_transaksi": transaction.nomor_transaksi,
            "tanggal_belanja": transaction.tanggal_belanja.isoformat(),
            "supplier_id": transaction.supplier_id,
            "supplier_nama": (
                transaction.supplier.nama
                if transaction.supplier else transaction.supplier_nama
            ),
            "status": transaction.status.value if transaction.status else "draft",
            "receipt_status": transaction.receipt_status or "pending",
            "estimasi": is_estimate,
            "total_transaksi": float(transaction.total or 0),
            "total_dialokasikan_ke_po": Decimal(0),
            "details": [],
        })
        row["total_dialokasikan_ke_po"] += allocated_total
        row["details"].append({
            "nama_item": purchase_detail.nama_item,
            "qty_beli": float(purchase_detail.qty_beli or 0),
            "satuan_nota": purchase_detail.satuan,
            "qty_ke_po": float(allocated_qty),
            "satuan_po": po_detail.satuan if po_detail else purchase_detail.satuan,
            "harga_satuan": float(allocation.harga_satuan or 0),
            "subtotal_ke_po": float(allocated_total),
            "po_detail_id": po_detail.id if po_detail else None,
            "nama_item_po": (
                po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else "")
                if po_detail else None
            ),
            "tambahan_di_luar_rencana": is_extra,
        })
        if po_detail and not is_estimate:
            line = actual_by_line.setdefault(po_detail.id, {
                "qty_terbeli": Decimal(0),
                "nilai_beli_aktual": Decimal(0),
            })
            line["qty_terbeli"] += allocated_qty
            line["nilai_beli_aktual"] += allocated_total

    for allocation in planned_allocations:
        add_purchase_allocation(
            allocation,
            allocation.detail,
            allocation.detail.transaksi,
            allocation.po_detail,
            False,
        )
    for allocation in extra_allocations:
        add_purchase_allocation(
            allocation,
            allocation.detail,
            allocation.detail.transaksi,
            None,
            True,
        )

    po_detail_by_id = {detail.id: detail for detail in po_details}
    for transaction_id, transaction in list(transaction_map.items()):
        if not transaction["estimasi"]:
            continue
        remaining_details = []
        estimated_total = Decimal(0)
        for detail in transaction["details"]:
            po_detail = po_detail_by_id.get(detail["po_detail_id"])
            if not po_detail:
                continue
            actual_qty = actual_by_line.get(po_detail.id, {}).get(
                "qty_terbeli", Decimal(0)
            )
            remaining_qty = max(
                Decimal(str(po_detail.qty or 0)) - actual_qty,
                Decimal(0),
            )
            if remaining_qty <= 0:
                continue
            price = Decimal(str(po_detail.harga_satuan or detail["harga_satuan"] or 0))
            subtotal = remaining_qty * price
            detail["qty_beli"] = float(remaining_qty)
            detail["satuan_nota"] = po_detail.satuan
            detail["qty_ke_po"] = float(remaining_qty)
            detail["satuan_po"] = po_detail.satuan
            detail["harga_satuan"] = float(price)
            detail["subtotal_ke_po"] = float(subtotal)
            remaining_details.append(detail)
            estimated_total += subtotal
        if not remaining_details:
            del transaction_map[transaction_id]
            continue
        transaction["details"] = remaining_details
        transaction["total_dialokasikan_ke_po"] = estimated_total
        transaction["total_transaksi"] = float(estimated_total)

    stock_shortages = db.query(
        models.POSupplierReceiptDetail.po_detail_id,
        models.POSupplierReceipt.supplier_id,
        func.sum(models.POSupplierReceiptDetail.qty_kurang),
    ).join(
        models.POSupplierReceipt,
        models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
    ).filter(
        models.POSupplierReceipt.po_id == po.id,
        models.POSupplierReceipt.is_final.is_(True),
        models.POSupplierReceiptDetail.shortage_action == "stock",
    ).group_by(
        models.POSupplierReceiptDetail.po_detail_id,
        models.POSupplierReceipt.supplier_id,
    ).all()
    stock_shortage_by_line = {}
    for detail_id, receipt_supplier_id, quantity in stock_shortages:
        po_detail = po_detail_by_id.get(detail_id)
        detail_supplier = (
            resolve_supplier_for_po_detail(db, po_detail, po.dapur_id)
            if po_detail else None
        )
        if detail_supplier and detail_supplier.id == receipt_supplier_id:
            stock_shortage_by_line[detail_id] = (
                stock_shortage_by_line.get(detail_id, Decimal(0))
                + Decimal(str(quantity or 0))
            )

    item_status = []
    for po_detail in po_details:
        actual = actual_by_line.get(po_detail.id, {})
        qty_planned = Decimal(str(po_detail.qty or 0))
        qty_purchased = actual.get("qty_terbeli", Decimal(0))
        qty_remaining = qty_planned - qty_purchased
        qty_stock = min(
            max(qty_remaining, Decimal(0)),
            stock_shortage_by_line.get(po_detail.id, Decimal(0)),
        )
        item_status.append({
            "po_detail_id": po_detail.id,
            "nama_item": po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else ""),
            "qty_rencana": float(qty_planned),
            "qty_terbeli": float(qty_purchased),
            "qty_sisa": float(qty_remaining),
            "qty_tidak_dibeli_stok_gudang": float(qty_stock),
            "satuan": po_detail.satuan,
            "nilai_beli_aktual": float(actual.get("nilai_beli_aktual", Decimal(0))),
            "status": (
                "alokasi_berlebih" if qty_remaining < 0
                else "selesai_stok_gudang" if qty_stock >= qty_remaining and qty_stock > 0
                else "belum_dibelanjakan" if qty_remaining > 0
                else "lengkap"
            ),
        })

    realisasi_ids = [
        realisasi_id
        for (realisasi_id,) in db.query(models.PORealisasi.id)
        .filter(models.PORealisasi.po_id == po.id)
        .all()
    ]
    invoice_conditions = [models.Invoice.po_id == po.id]
    if realisasi_ids:
        invoice_conditions.append(models.Invoice.realisasi_id.in_(realisasi_ids))
    invoices = db.query(models.Invoice).options(
        selectinload(models.Invoice.details)
    ).filter(
        or_(*invoice_conditions),
        models.Invoice.status != models.InvoiceStatus.cancelled,
    ).order_by(models.Invoice.tanggal_invoice, models.Invoice.id).all()
    invoice_ids = [invoice.id for invoice in invoices]
    receivables = {
        receivable.invoice_id: receivable
        for receivable in db.query(models.PiutangDapur).filter(
            models.PiutangDapur.invoice_id.in_(invoice_ids)
        ).all()
    } if invoice_ids else {}

    checks = []
    if po.status == models.POStatus.invoiced and not invoices:
        checks.append({
            "kode": "invoice_tidak_ditemukan",
            "pesan": "Status PO invoiced tetapi tidak ada invoice aktif yang terhubung.",
            "jenis": "error",
        })

    invoice_status = []
    for invoice in invoices:
        detail_total = sum(
            (Decimal(str(detail.subtotal or 0)) for detail in invoice.details),
            Decimal(0),
        )
        total = Decimal(str(invoice.total or 0))
        receivable = receivables.get(invoice.id)
        status = invoice.status.value if invoice.status else "unpaid"
        mismatch = detail_total != total
        if mismatch:
            checks.append({
                "kode": "total_invoice_tidak_cocok",
                "pesan": f"Total detail invoice {invoice.nomor_invoice} berbeda dari total invoice.",
                "jenis": "error",
            })
        received = Decimal(str(receivable.jumlah_terbayar or 0)) if receivable else Decimal(0)
        if not invoice.is_draft and receivable is None:
            checks.append({
                "kode": "piutang_invoice_tidak_ditemukan",
                "pesan": f"Invoice {invoice.nomor_invoice} belum memiliki catatan piutang.",
                "jenis": "warning",
            })
        if status == models.InvoiceStatus.paid.value and (
            receivable is None or received < total
        ):
            checks.append({
                "kode": "status_pembayaran_invoice_tidak_cocok",
                "pesan": f"Invoice {invoice.nomor_invoice} ditandai lunas tetapi penerimaan Piutang belum tercatat penuh.",
                "jenis": "warning",
            })
        invoice_status.append({
            "id": invoice.id,
            "nomor_invoice": invoice.nomor_invoice,
            "tanggal_invoice": invoice.tanggal_invoice.isoformat(),
            "status": status,
            "total": float(total),
            "total_detail": float(detail_total),
            "total_detail_cocok": not mismatch,
            "jumlah_diterima": float(received),
            "sisa_piutang": float(receivable.sisa) if receivable else None,
            "status_piutang": (
                receivable.status.value if receivable and receivable.status else None
            ),
        })

    for item in item_status:
        if item["status"] == "alokasi_berlebih":
            checks.append({
                "kode": "pembelian_melebihi_rencana",
                "pesan": f"Pembelian {item['nama_item']} melebihi qty PO.",
                "jenis": "error",
            })
    for transaction in transaction_map.values():
        transaction["total_dialokasikan_ke_po"] = float(
            transaction["total_dialokasikan_ke_po"]
        )

    extra_purchase_total = sum(
        Decimal(str(allocation.subtotal or 0))
        for allocation in extra_allocations
        if allocation.detail.transaksi.auto_po_id is None
        or (
            allocation.detail.transaksi.auto_po_id == po.id
            and allocation.detail.transaksi.receipt_confirmed_at is not None
        )
    )
    return {
        "po": {
            "id": po.id,
            "nomor_po": po.nomor_po,
            "status": po.status.value if po.status else "draft",
            "tanggal_po": po.tanggal_po.isoformat(),
            "dapur": po.dapur.nama if po.dapur else None,
            "total_nilai": float(po.total_nilai or 0),
        },
        "items": item_status,
        "invoices": invoice_status,
        "transactions": sorted(
            transaction_map.values(),
            key=lambda row: (row["tanggal_belanja"], row["nomor_transaksi"]),
        ),
        "nilai_belanja_tambahan": float(extra_purchase_total),
        "checks": checks,
    }


@router.get("/health")
def get_po_health_overview(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
    page: int = 1,
    size: int = 50,
    search: Optional[str] = None,
):
    page = max(1, page)
    size = min(200, max(1, size))
    active_pos = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.dapur)
    ).filter(
        models.PurchaseOrder.status != models.POStatus.cancelled
    ).all()
    invoice_rows = db.query(
        models.Invoice.po_id,
        models.Invoice.realisasi_id,
    ).filter(
        models.Invoice.status != models.InvoiceStatus.cancelled
    ).all()
    realisasi_po_ids = {
        realisasi_id: po_id
        for realisasi_id, po_id in db.query(
            models.PORealisasi.id,
            models.PORealisasi.po_id,
        ).all()
    }
    invoices_by_po = {}
    for invoice in invoice_rows:
        po_id, realisasi_id = invoice
        related_po_id = po_id or realisasi_po_ids.get(realisasi_id)
        if related_po_id:
            invoices_by_po.setdefault(related_po_id, True)

    invoice_detail_totals = db.query(
        models.InvoiceDetail.invoice_id.label("invoice_id"),
        func.coalesce(func.sum(models.InvoiceDetail.subtotal), 0).label("total_detail"),
    ).group_by(models.InvoiceDetail.invoice_id).subquery()
    total_detail_expr = func.coalesce(invoice_detail_totals.c.total_detail, 0)
    invoice_mismatches = [
        {
            "invoice_id": invoice_id,
            "nomor_invoice": nomor_invoice,
            "total": float(total or 0),
            "total_detail": float(detail_total or 0),
        }
        for invoice_id, nomor_invoice, total, detail_total in db.query(
            models.Invoice.id,
            models.Invoice.nomor_invoice,
            models.Invoice.total,
            total_detail_expr,
        ).outerjoin(
            invoice_detail_totals,
            invoice_detail_totals.c.invoice_id == models.Invoice.id,
        ).filter(
            models.Invoice.status != models.InvoiceStatus.cancelled,
            total_detail_expr != func.coalesce(models.Invoice.total, 0),
        ).all()
    ]

    po_without_invoice = [
        {
            "id": po.id,
            "nomor_po": po.nomor_po,
            "status": po.status.value if po.status else "draft",
            "dapur": po.dapur.nama if po.dapur else None,
        }
        for po in active_pos
        if po.status in (models.POStatus.approved, models.POStatus.delivered, models.POStatus.invoiced)
        and not invoices_by_po.get(po.id)
    ]

    planned_actual_filter = or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        and_(
            models.TransaksiBelanja.auto_po_id == models.BelanjaPOAlokasi.po_id,
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
    )
    planned_allocations = db.query(
        models.BelanjaPOAlokasi.detail_id.label("detail_id"),
        func.sum(models.BelanjaPOAlokasi.qty_alokasi).label("qty"),
    ).join(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).filter(
        planned_actual_filter,
        models.BelanjaPOAlokasi.status != "superseded",
    ).group_by(models.BelanjaPOAlokasi.detail_id).subquery()
    extra_allocations = db.query(
        models.BelanjaPOTambahan.detail_id.label("detail_id"),
        func.sum(models.BelanjaPOTambahan.qty_alokasi).label("qty"),
    ).join(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).filter(
        or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            and_(
                models.TransaksiBelanja.auto_po_id == models.BelanjaPOTambahan.po_id,
                models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
            ),
        )
    ).group_by(models.BelanjaPOTambahan.detail_id).subquery()
    allocated_qty_expr = (
        func.coalesce(planned_allocations.c.qty, 0)
        + func.coalesce(extra_allocations.c.qty, 0)
    )
    actual_transaction_filter = or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    )
    purchase_details = db.query(models.TransaksiBelanjDetail).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).outerjoin(
        planned_allocations,
        planned_allocations.c.detail_id == models.TransaksiBelanjDetail.id,
    ).outerjoin(
        extra_allocations,
        extra_allocations.c.detail_id == models.TransaksiBelanjDetail.id,
    ).filter(
        actual_transaction_filter,
        func.coalesce(models.TransaksiBelanjDetail.qty_beli, 0) != allocated_qty_expr
    ).options(
        joinedload(models.TransaksiBelanjDetail.transaksi)
        .joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanjDetail.alokasi)
        .joinedload(models.BelanjaPOAlokasi.po),
        selectinload(models.TransaksiBelanjDetail.alokasi_tambahan)
        .joinedload(models.BelanjaPOTambahan.po),
    ).all()
    purchase_gaps = []
    for detail in purchase_details:
        qty = Decimal(str(detail.qty_beli or 0))
        allocated = sum(
            (Decimal(str(allocation.qty_alokasi or 0)) for allocation in detail.alokasi),
            Decimal(0),
        ) + sum(
            (Decimal(str(allocation.qty_alokasi or 0)) for allocation in detail.alokasi_tambahan),
            Decimal(0),
        )
        difference = qty - allocated
        if difference == 0:
            continue
        transaction = detail.transaksi
        purchase_gaps.append({
            "transaksi_id": transaction.id,
            "nomor_transaksi": transaction.nomor_transaksi,
            "tanggal_belanja": transaction.tanggal_belanja.isoformat(),
            "supplier_nama": transaction.supplier.nama if transaction.supplier else transaction.supplier_nama,
            "detail_id": detail.id,
            "nama_item": detail.nama_item,
            "qty_beli": float(qty),
            "qty_teralokasi": float(allocated),
            "qty_belum_terpetakan": float(difference),
            "selisih_nilai": float(difference * Decimal(str(detail.harga_satuan or 0))),
            "status": "belum_terpetakan" if difference > 0 else "alokasi_berlebih",
            "po_terkait": [
                {"id": allocation.po_id, "nomor_po": allocation.po.nomor_po if allocation.po else None}
                for allocation in detail.alokasi
            ] + [
                {"id": allocation.po_id, "nomor_po": allocation.po.nomor_po if allocation.po else None}
                for allocation in detail.alokasi_tambahan
            ],
        })
    purchase_gaps.sort(
        key=lambda gap: (
            gap["tanggal_belanja"],
            gap["transaksi_id"],
            gap["detail_id"],
        )
    )
    total_purchase_gaps = len(purchase_gaps)
    filtered_purchase_gaps = purchase_gaps
    search_term = (search or "").strip().casefold()
    if search_term:
        filtered_purchase_gaps = [
            gap for gap in purchase_gaps
            if any(
                search_term in str(gap.get(field) or "").casefold()
                for field in ("nomor_transaksi", "nama_item", "supplier_nama")
            )
        ]

    po_details = db.query(models.PODetail).join(models.PurchaseOrder).filter(
        models.PurchaseOrder.status != models.POStatus.cancelled
    ).all()
    planned_quantities = {}
    po_detail_ids = [detail.id for detail in po_details]
    if po_detail_ids:
        for detail_id, qty in db.query(
            models.BelanjaPOAlokasi.po_detail_id,
            func.sum(models.BelanjaPOAlokasi.qty_alokasi),
        ).filter(
            models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids),
            models.BelanjaPOAlokasi.status != "superseded",
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            planned_actual_filter
        ).group_by(models.BelanjaPOAlokasi.po_detail_id).all():
            planned_quantities[detail_id] = Decimal(str(qty or 0))
    outstanding_po_lines = sum(
        1
        for detail in po_details
        if Decimal(str(detail.qty or 0)) > planned_quantities.get(detail.id, Decimal(0))
    )

    return {
        "summary": {
            "jumlah_po_aktif": len(active_pos),
            "po_perlu_invoice": len(po_without_invoice),
            "baris_po_belum_dibelanjakan": outstanding_po_lines,
            "baris_transaksi_perlu_pemetaan": sum(
                gap["status"] == "belum_terpetakan" for gap in purchase_gaps
            ),
            "baris_transaksi_alokasi_berlebih": sum(
                gap["status"] == "alokasi_berlebih" for gap in purchase_gaps
            ),
            "invoice_total_tidak_cocok": len(invoice_mismatches),
        },
        "po_perlu_invoice": po_without_invoice,
        "transaksi_perlu_pemetaan": filtered_purchase_gaps[(page - 1) * size:page * size],
        "invoice_total_tidak_cocok": invoice_mismatches,
        "jumlah_transaksi_perlu_pemetaan": total_purchase_gaps,
        "pagination": {
            "page": page,
            "size": size,
            "total": len(filtered_purchase_gaps),
            "total_pages": max(1, (len(filtered_purchase_gaps) + size - 1) // size),
            "search": search_term,
        },
    }


@router.get("/{po_id}/health")
def get_po_purchase_health(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.dapur)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan.")
    return _po_purchase_health(db, po)


@router.get("/pending-receipts")
def list_pending_supplier_receipts(
    dapur_id: Optional[int] = None,
    tanggal_dari: Optional[date] = None,
    tanggal_sampai: Optional[date] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan, models.UserRole.operator,
        models.UserRole.auditor,
    )),
):
    if tanggal_dari and tanggal_sampai and tanggal_dari > tanggal_sampai:
        raise HTTPException(status_code=400, detail="Tanggal mulai tidak boleh setelah tanggal akhir")
    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        if not current_user.dapur_id:
            return {"data": [], "total": 0}
        dapur_id = current_user.dapur_id

    def load_pending_receipts():
        pending_transaction_pos = db.query(
            models.TransaksiBelanja.auto_po_id
        ).filter(
            models.TransaksiBelanja.auto_po_id.isnot(None),
            func.coalesce(models.TransaksiBelanja.receipt_status, "pending") != "confirmed",
        )
        query = db.query(models.PurchaseOrder).options(
            joinedload(models.PurchaseOrder.dapur),
            selectinload(models.PurchaseOrder.details).joinedload(models.PODetail.item),
        ).filter(
            models.PurchaseOrder.status.in_(
                (models.POStatus.approved, models.POStatus.delivered, models.POStatus.invoiced)
            ),
            models.PurchaseOrder.id.in_(pending_transaction_pos),
        )
        if dapur_id:
            query = query.filter(models.PurchaseOrder.dapur_id == dapur_id)
        if tanggal_dari:
            query = query.filter(models.PurchaseOrder.tanggal_po >= tanggal_dari)
        if tanggal_sampai:
            query = query.filter(models.PurchaseOrder.tanggal_po <= tanggal_sampai)

        pending = []
        today = date.today()
        for po in query.order_by(models.PurchaseOrder.tanggal_po, models.PurchaseOrder.id).all():
            status = get_po_supplier_receipt_status(db, po)
            pending_suppliers = [
                supplier for supplier in status["suppliers"]
                if supplier["receipt_status"] != "confirmed"
            ]
            if not pending_suppliers:
                continue
            pending.append({
                "po_id": po.id,
                "nomor_po": po.nomor_po,
                "dapur_id": po.dapur_id,
                "dapur": po.dapur.nama if po.dapur else None,
                "tanggal_po": po.tanggal_po.isoformat(),
                "status": po.status.value,
                "umur_hari": max((today - po.tanggal_po).days, 0),
                "supplier_belum_konfirmasi": len(pending_suppliers),
                "nilai_estimasi": sum(item["estimasi_sisa"] for item in pending_suppliers),
                "suppliers": pending_suppliers,
            })
        return {"data": pending, "total": len(pending)}

    try:
        return load_pending_receipts()
    except OperationalError as error:
        if not error.connection_invalidated:
            raise
        logger.warning("Lost DB connection while listing pending PO receipts; retrying read.")
        db.rollback()
        db.get_bind().dispose()
        return load_pending_receipts()


@router.get("/{po_id}", response_model=schemas.POOut)
def get_po(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    po = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur))
        .options(joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item))
        .filter(models.PurchaseOrder.id == po_id)
        .first()
    )
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan) and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses ditolak")

    # Otomatis update PO Detail dari MasterHarga
    _sync_po_details_from_master_harga(db, po)
    db.commit()
    db.refresh(po)

    return po


@router.post("/{po_id}/sync-harga", response_model=schemas.POOut)
def sync_po_harga(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Secara manual memicu sinkronisasi harga jual PO dari Master Harga."""
    po = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur))
        .options(joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item))
        .filter(models.PurchaseOrder.id == po_id)
        .first()
    )
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan) and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses ditolak")

    _sync_po_details_from_master_harga(db, po)
    db.commit()
    db.refresh(po)
    return po


@router.post("/{po_id}/sync-sales-prices")
def sync_po_sales_prices_from_master(
    po_id: int,
    payload: schemas.POSalesPriceSync,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details)
    ).filter(models.PurchaseOrder.id == po_id).with_for_update().first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if len(payload.item_ids) != len(set(payload.item_ids)):
        raise HTTPException(status_code=400, detail="Daftar item tidak boleh berisi duplikat.")
    details = [
        detail for detail in po.details
        if detail.item_id in set(payload.item_ids)
    ]
    if not details or {detail.item_id for detail in details} != set(payload.item_ids):
        raise HTTPException(status_code=400, detail="Item tidak ditemukan pada PO ini.")
    master_prices = {
        price.item_id: price
        for price in db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id.in_(payload.item_ids),
            models.MasterHarga.berlaku_sampai.is_(None),
        ).all()
    }
    if any(
        item_id not in master_prices or not master_prices[item_id].harga_jual
        for item_id in payload.item_ids
    ):
        raise HTTPException(status_code=400, detail="Harga jual Master Harga belum tersedia untuk item terpilih.")

    updated_item_ids = set()
    draft_invoices = {}
    for detail in details:
        detail.harga_jual = master_prices[detail.item_id].harga_jual
        updated_item_ids.add(detail.item_id)
        invoice_details = db.query(models.InvoiceDetail).join(
            models.Invoice,
            models.Invoice.id == models.InvoiceDetail.invoice_id,
        ).filter(
            models.Invoice.po_id == po.id,
            models.Invoice.is_draft.is_(True),
            models.Invoice.status != models.InvoiceStatus.paid,
            models.InvoiceDetail.po_detail_id == detail.id,
        ).all()
        for invoice_detail in invoice_details:
            invoice_detail.harga_jual = detail.harga_jual
            invoice_detail.subtotal = Decimal(str(invoice_detail.qty or 0)) * Decimal(str(detail.harga_jual or 0))
            draft_invoices[invoice_detail.invoice_id] = True
    po.total_nilai = sum(
        Decimal(str(detail.qty or 0)) * Decimal(str(detail.harga_jual or 0))
        for detail in po.details
    )
    for invoice_id in draft_invoices:
        invoice = db.get(models.Invoice, invoice_id)
        invoice.subtotal = sum(
            Decimal(str(detail.subtotal or 0)) for detail in invoice.details
        )
        invoice.total = invoice.subtotal
        from routers.invoice import _generate_and_save_pdf
        _generate_and_save_pdf(invoice, db)
    db.commit()
    return {
        "message": "Harga jual PO diperbarui manual dari Master Harga.",
        "item_ids": sorted(updated_item_ids),
        "total_nilai": float(po.total_nilai or 0),
    }


@router.post("/sync-all-harga")
def sync_all_po_harga(
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(models.UserRole.admin, models.UserRole.super_admin)),
):
    """Sinkronisasi seluruh harga_jual item di semua PO dari Master Harga."""
    pos = db.query(models.PurchaseOrder).options(joinedload(models.PurchaseOrder.details)).all()
    count = 0
    for po in pos:
        _sync_po_details_from_master_harga(db, po)
        count += 1
    db.commit()
    return {"message": f"Berhasil menyinkronkan {count} PO dengan Master Harga"}


@router.get("/{po_id}/belanja-status")
def get_po_belanja_status(
    po_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.get_current_user),
):
    """
    Untuk setiap PODetail di PO ini, hitung qty yang sudah dibeli (dari belanja aktual).
    Berguna untuk menampilkan progress pembelian di halaman PO.
    """
    from sqlalchemy import func as sqlfunc
    details = db.query(models.PODetail).filter(models.PODetail.po_id == po_id).all()
    result = []
    for d in details:
        qty_terbeli = db.query(
            sqlfunc.coalesce(sqlfunc.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            models.BelanjaPOAlokasi.po_detail_id == d.id,
            models.BelanjaPOAlokasi.status != "superseded",
            or_(
                models.TransaksiBelanja.auto_po_id.is_(None),
                and_(
                    models.TransaksiBelanja.auto_po_id == po_id,
                    models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
                ),
            ),
        ).scalar()
        qty_sisa = float(d.qty) - float(qty_terbeli)
        result.append({
            "po_detail_id": d.id,
            "nama_item": d.nama_item_raw,
            "satuan": d.satuan,
            "qty_po": float(d.qty),
            "qty_terbeli": float(qty_terbeli),
            "qty_sisa": qty_sisa,
            "persen_terbeli": round(float(qty_terbeli) / float(d.qty) * 100, 1) if float(d.qty) > 0 else 0,
        })
    return result


from fastapi import BackgroundTasks
import requests
from database import SessionLocal

def push_po_notification(po_id: int):
    db = SessionLocal()
    try:
        po = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id == po_id).first()
        if not po: return
        admins = db.query(models.User).filter(
            models.User.role.in_([models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance])
        ).all()
        for ad in admins:
            db.add(models.Notification(
                user_id=ad.id,
                title="PO Baru Dibuat",
                message=f"PO {po.nomor_po} telah dibuat oleh {po.created_by_user.username if po.created_by_user else 'System'}.",
                notif_type=models.NotifType.po_created,
                link="/po"
            ))
        db.commit()

        # Send WA via local bot (ganti '08123456789' dengan nomor WA admin / purchasing)
        wa_message = f"*KGRSN - PO BARU*\n\nNomor: {po.nomor_po}\nTotal: Rp {po.total_nilai:,.0f}\n\nSilakan cek sistem."
        try:
            # Menggunakan environment variable atau default hostname docker 'wabot'
            wa_bot_url = os.getenv("WA_BOT_URL", "http://wabot:3001")
            requests.post(f"{wa_bot_url}/api/send", json={"number": "08978563021", "message": wa_message}, timeout=3)
        except Exception as e:
            print("Gagal kirim WA:", e)
    except Exception as e:
        print("Notif failed:", e)
    finally:
        db.close()

@router.post("/", response_model=schemas.POOut)
def create_po(
    payload: schemas.POCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    if db.query(models.PurchaseOrder).filter(models.PurchaseOrder.nomor_po == payload.nomor_po).first():
        raise HTTPException(status_code=400, detail="Nomor PO sudah ada")

    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan):
        if not current_user.dapur_id:
            raise HTTPException(status_code=403, detail="Akun operator belum terikat ke dapur")
        payload.dapur_id = current_user.dapur_id

    # ──── VALIDASI: Verify dapur exists ────
    dapur = db.query(models.Dapur).filter(models.Dapur.id == payload.dapur_id).first()
    if not dapur:
        raise HTTPException(status_code=404, detail="Dapur tidak ditemukan")

    is_ops = (payload.jenis_po == "ops")

    if not is_ops:
        # ──── VALIDASI: Check JadwalPM ada untuk tanggal ini ────
        jadwals = db.query(models.JadwalPM).filter(
            models.JadwalPM.dapur_id == payload.dapur_id,
            models.JadwalPM.tanggal == payload.tanggal_po,
        ).all()

        if not jadwals:
            # Provide debug info
            all_dates = db.query(models.JadwalPM.tanggal).filter(
                models.JadwalPM.dapur_id == payload.dapur_id
            ).distinct().limit(5).all()
            available_dates = ", ".join([str(d[0]) for d in all_dates]) if all_dates else "Tidak ada"
            
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Jadwal PM belum diisi untuk tanggal {payload.tanggal_po}. "
                    f"Jadwal tersedia: {available_dates}. "
                    f"Hubungi admin untuk mengisi jumlah penerima manfaat."
                )
            )

    # Hitung total nilai harga jual PO yang akan dibuat
    total_po_value = Decimal(0)
    for d in payload.details:
        hjual = d.harga_jual if (d.harga_jual is not None and d.harga_jual > 0) else d.harga_satuan
        subtotal = Decimal(str(d.qty)) * Decimal(str(hjual))
        total_po_value += subtotal

    if not is_ops:
        # ──── VALIDASI: Bahan baku terikat limit mingguan ────
        limit_mingguan = _limit_mingguan(db, payload.dapur_id, payload.tanggal_po)
        terpakai_mingguan = _terpakai_mingguan(db, payload.dapur_id, payload.tanggal_po)
        total_terpakai_after = terpakai_mingguan + total_po_value
        if total_terpakai_after > limit_mingguan and limit_mingguan > 0:
            remaining = max(limit_mingguan - terpakai_mingguan, Decimal(0))
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Limit pagu mingguan tidak cukup. "
                    f"Limit mingguan: Rp {limit_mingguan:,.0f}, "
                    f"Sudah terpakai: Rp {terpakai_mingguan:,.0f}, "
                    f"Sisa: Rp {remaining:,.0f}, "
                    f"PO ini memerlukan: Rp {total_po_value:,.0f}"
                )
            )

    po = models.PurchaseOrder(
        nomor_po=payload.nomor_po,
        dapur_id=payload.dapur_id,
        tanggal_po=payload.tanggal_po,
        tanggal_kirim=payload.tanggal_kirim,
        catatan=payload.catatan,
        jumlah_pm_kecil=payload.jumlah_pm_kecil,
        jumlah_pm_besar=payload.jumlah_pm_besar,
        budget_kecil=payload.budget_kecil,
        budget_besar=payload.budget_besar,
        jenis_po=models.JenisPO(payload.jenis_po) if payload.jenis_po else models.JenisPO.bahan_baku,
        created_by=current_user.id,
    )
    db.add(po)
    db.flush()

    total = Decimal(0)
    for order, d in enumerate(payload.details):
        subtotal = Decimal(str(d.qty)) * Decimal(str(d.harga_satuan))
        if d.supplier_id and not db.query(models.Supplier.id).filter(
            models.Supplier.id == d.supplier_id,
            models.Supplier.is_active.is_(True),
        ).first():
            raise HTTPException(status_code=400, detail="Supplier tidak ditemukan atau tidak aktif")
        
        # Handle manual item
        item_id = d.item_id
        if not item_id:
            item_id = _get_or_create_manual_item(
                db,
                nama_item=d.nama_item_raw or "",
                satuan=d.satuan or "pcs",
                harga_satuan=d.harga_satuan,
                tanggal_po=payload.tanggal_po,
                user_id=current_user.id,
                harga_jual_manual=d.harga_jual,
            )

        harga_jual = d.harga_jual
        if not harga_jual or harga_jual <= 0:
            if item_id:
                h_rec = db.query(models.MasterHarga).filter(
                    models.MasterHarga.item_id == item_id,
                    models.MasterHarga.berlaku_sampai.is_(None)
                ).first()
                harga_jual = h_rec.harga_jual if h_rec else d.harga_satuan
            else:
                harga_jual = d.harga_satuan

        detail = models.PODetail(
            po_id=po.id,
            supplier_id=d.supplier_id,
            urutan=order,
            item_id=item_id,
            nama_item_raw=d.nama_item_raw,
            qty=d.qty,
            satuan=d.satuan,
            harga_satuan=d.harga_satuan,
            harga_jual=harga_jual,
            subtotal=subtotal,
            catatan=d.catatan,
        )
        db.add(detail)
        total += subtotal

    po.total_nilai = total

    db.commit()

    db.refresh(po)
    
    # Trigger notification
    background_tasks.add_task(push_po_notification, po.id)
    
    return po


@router.put("/{po_id}", response_model=schemas.POOut)
def update_po(
    po_id: int,
    payload: schemas.POUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    po = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan) and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses ditolak")
    if po.status not in (models.POStatus.draft,):
        raise HTTPException(status_code=400, detail="Hanya PO berstatus draft yang bisa diedit")
    for field, value in payload.model_dump(exclude_none=True).items():
        setattr(po, field, value)
    db.commit()
    db.refresh(po)
    return po


@router.post("/{po_id}/approve", response_model=schemas.POOut)
def approve_po(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == po_id
    ).with_for_update().populate_existing().first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if po.status != models.POStatus.draft:
        raise HTTPException(status_code=400, detail="Hanya PO draft yang bisa diapprove")

    # Sync harga jual dari master (tanpa commit di dalam fungsi)
    _sync_po_details_from_master_harga(db, po)
    create_provisional_supplier_purchases(db, po, current_user.id)

    po.status = models.POStatus.approved
    po.approved_by = current_user.id
    po.approved_at = func.now()
    # Satu commit saja agar status approved + harga_jual tersimpan bersamaan
    db.commit()
    db.refresh(po)
    return po


@router.get("/{po_id}/supplier-receipts")
def get_supplier_receipt_status(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan, models.UserRole.auditor,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator) and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    return get_po_supplier_receipt_status(db, po)


@router.post("/{po_id}/supplier-receipts/sync")
def sync_supplier_receipt_estimates(
    po_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    if po.status not in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(status_code=400, detail="PO harus disetujui sebelum estimasi supplier disinkronkan")
    create_provisional_supplier_purchases(db, po, current_user.id)
    db.commit()
    return get_po_supplier_receipt_status(db, po)


@router.post("/{po_id}/supplier-mappings")
def save_po_supplier_mapping(
    po_id: int,
    payload: schemas.POSupplierMappingCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    if po.status not in (
        models.POStatus.draft,
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(status_code=400, detail="Pemetaan supplier tidak dapat diubah untuk PO ini")
    if po.status != models.POStatus.draft:
        detail = db.query(models.PODetail).filter(
            models.PODetail.id == payload.po_detail_id,
            models.PODetail.po_id == po.id,
        ).first()
        if not detail:
            raise HTTPException(status_code=404, detail="Detail item tidak ditemukan pada PO ini")
        received_qty = _po_detail_received_qty(db, detail)
        settled_qty = received_qty + _po_detail_stock_qty(db, detail)
        if settled_qty >= Decimal(str(detail.qty or 0)):
            raise HTTPException(status_code=409, detail="Seluruh qty item ini sudah tercatat pada transaksi belanja")
        current_supplier = resolve_supplier_for_po_detail(db, detail, po.dapur_id)
        if current_supplier:
            try:
                if received_qty > 0:
                    reassign_remaining_po_detail_supplier(
                        db,
                        po,
                        detail,
                        payload.supplier_id,
                        current_user.id,
                    )
                elif _resolve_item_id(db, detail):
                    reassign_po_supplier_details(
                        db,
                        po,
                        [(detail.id, payload.supplier_id)],
                        current_user.id,
                    )
                else:
                    set_dapur_item_supplier(
                        db, po, payload.po_detail_id, payload.supplier_id, current_user.id
                    )
                    create_provisional_supplier_purchases(db, po, current_user.id)
                    refresh_po_supplier_receipt_statuses(db, po)
            except ValueError as exc:
                db.rollback()
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            db.commit()
            return get_po_supplier_receipt_status(db, po)
    try:
        set_dapur_item_supplier(
            db, po, payload.po_detail_id, payload.supplier_id, current_user.id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if po.status != models.POStatus.draft:
        unresolved = create_provisional_supplier_purchases(db, po, current_user.id)
        blocked = [item for item in unresolved if item.get("alasan")]
        if blocked:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail="Supplier belum dapat dipetakan: " + "; ".join(
                    f"{item['nama_item']}: {item['alasan']}" for item in blocked
                ),
            )
    db.commit()
    return get_po_supplier_receipt_status(db, po)


@router.post("/{po_id}/supplier-preferences")
def save_po_future_supplier_preference(
    po_id: int,
    payload: schemas.POSupplierMappingCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    if po.status == models.POStatus.cancelled:
        raise HTTPException(status_code=400, detail="Preferensi supplier tidak dapat diubah dari PO yang dibatalkan")
    try:
        set_future_dapur_item_supplier(
            db, po, payload.po_detail_id, payload.supplier_id, current_user.id
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return get_po_supplier_receipt_status(db, po)


@router.post("/{po_id}/supplier-reassignments")
def reassign_po_supplier_mappings(
    po_id: int,
    payload: schemas.POSupplierReassignmentRequest,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(
        models.PurchaseOrder.id == po_id
    ).with_for_update().first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    if po.status not in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(
            status_code=400,
            detail="Supplier item hanya dapat diubah pada PO yang sudah disetujui.",
        )
    try:
        reassign_po_supplier_details(
            db,
            po,
            [
                (mapping.po_detail_id, mapping.supplier_id)
                for mapping in payload.mappings
            ],
            current_user.id,
            confirmed_recorded_transfer=payload.confirmed_recorded_transfer,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return get_po_supplier_receipt_status(db, po)


@router.post("/{po_id}/supplier-receipts")
def confirm_supplier_receipt(
    po_id: int,
    payload: schemas.POSupplierReceiptConfirm,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")
    if po.status not in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(status_code=400, detail="PO harus sudah disetujui sebelum nota supplier dikonfirmasi")
    try:
        confirm_po_supplier_receipt(db, po, payload, current_user.id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return get_po_supplier_receipt_status(db, po)


def _check_receipt_permission(po: models.PurchaseOrder, current_user: models.User):
    if current_user.role == models.UserRole.akuntan and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses dapur ditolak")


@router.post("/{po_id}/supplier-receipts/partial")
def save_partial_supplier_receipt(
    po_id: int,
    payload: schemas.POSupplierReceiptSubmit,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    _check_receipt_permission(po, current_user)
    if po.status not in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(status_code=400, detail="PO harus sudah disetujui sebelum nota dicatat")
    try:
        transaction = record_po_supplier_receipt(db, po, payload, current_user.id, final=False)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    receipt = db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.transaksi_id == transaction.id
    ).order_by(models.POSupplierReceipt.id.desc()).first()
    result = get_po_supplier_receipt_status(db, po)
    result["price_impacts"] = build_po_price_impacts(db, receipt.id) if receipt else []
    return result


@router.post("/{po_id}/supplier-receipts/final")
def finalize_supplier_receipt(
    po_id: int,
    payload: schemas.POSupplierReceiptSubmit,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance, models.UserRole.akuntan,
    )),
):
    po = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item)
    ).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    _check_receipt_permission(po, current_user)
    if po.status not in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        raise HTTPException(status_code=400, detail="PO harus sudah disetujui sebelum nota dikonfirmasi")
    try:
        transaction = record_po_supplier_receipt(db, po, payload, current_user.id, final=True)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    receipt = db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.transaksi_id == transaction.id
    ).order_by(models.POSupplierReceipt.id.desc()).first()
    result = get_po_supplier_receipt_status(db, po)
    result["price_impacts"] = build_po_price_impacts(db, receipt.id) if receipt else []
    return result


@router.post("/price-impact/apply")
def apply_supplier_price_impact(
    payload: schemas.POPricePropagationApply,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    try:
        result = apply_po_price_impacts(
            db, payload.receipt_id, payload.po_ids, current_user.id
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    return {
        "message": f"Harga beli estimasi diperbarui pada {result['updated_details']} baris PO.",
        **result,
    }


@router.post("/{po_id}/details", response_model=schemas.PODetailOut)
def add_po_detail(
    po_id: int,
    payload: schemas.PODetailCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    po = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id == po_id).first()
    if not po or po.status == models.POStatus.cancelled:
        raise HTTPException(status_code=400, detail="PO tidak ditemukan atau sudah dibatalkan")
    if payload.supplier_id and not db.query(models.Supplier.id).filter(
        models.Supplier.id == payload.supplier_id,
        models.Supplier.is_active.is_(True),
    ).first():
        raise HTTPException(status_code=400, detail="Supplier tidak ditemukan atau tidak aktif")

    if po.status == models.POStatus.draft and po.jenis_po != models.JenisPO.ops:
        harga_jual = payload.harga_jual if payload.harga_jual and payload.harga_jual > 0 else payload.harga_satuan
        nilai_detail = Decimal(str(payload.qty)) * Decimal(str(harga_jual))
        limit_mingguan = _limit_mingguan(db, po.dapur_id, po.tanggal_po)
        terpakai_mingguan = _terpakai_mingguan(db, po.dapur_id, po.tanggal_po)
        if terpakai_mingguan + nilai_detail > limit_mingguan and limit_mingguan > 0:
            remaining = max(limit_mingguan - terpakai_mingguan, Decimal(0))
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Limit pagu mingguan tidak cukup. Limit mingguan: Rp {limit_mingguan:,.0f}, "
                    f"Sisa: Rp {remaining:,.0f}, PO ini memerlukan: Rp {nilai_detail:,.0f}"
                )
            )
    
    item_id = payload.item_id
    if not item_id:
        nama_raw = (payload.nama_item_raw or "").strip() or f"Item-Manual"
        item_id = _get_or_create_manual_item(
            db,
            nama_item=nama_raw,
            satuan=payload.satuan or "pcs",
            harga_satuan=payload.harga_satuan,
            tanggal_po=po.tanggal_po,
            user_id=current_user.id,
        )

    harga_jual = payload.harga_jual
    if not harga_jual:
        if item_id:
            h_rec = db.query(models.MasterHarga).filter(
                models.MasterHarga.item_id == item_id,
                models.MasterHarga.berlaku_sampai.is_(None)
            ).first()
            harga_jual = h_rec.harga_jual if h_rec else payload.harga_satuan
        else:
            harga_jual = payload.harga_satuan

    subtotal = Decimal(str(payload.qty)) * Decimal(str(payload.harga_satuan))
    detail = models.PODetail(
        po_id=po_id,
        supplier_id=payload.supplier_id,
        urutan=max((item.urutan for item in po.details), default=-1) + 1,
        item_id=item_id,
        nama_item_raw=payload.nama_item_raw,
        qty=payload.qty,
        satuan=payload.satuan,
        harga_satuan=payload.harga_satuan,
        harga_jual=harga_jual,
        subtotal=subtotal,
        catatan=payload.catatan,
    )
    db.add(detail)
    db.flush()
    db.refresh(po)
    _sync_po_details_from_master_harga(db, po)
    po.total_nilai = sum(
        Decimal(str(item.qty or 0))
        * Decimal(str(item.harga_jual or item.harga_satuan or 0))
        for item in po.details
    )
    if po.status in (
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,
    ):
        create_provisional_supplier_purchases(db, po, current_user.id)
        refresh_po_supplier_receipt_statuses(db, po)
        unpaid_invoices = db.query(models.Invoice).options(
            selectinload(models.Invoice.details)
        ).filter(
            models.Invoice.po_id == po.id,
            models.Invoice.status == models.InvoiceStatus.unpaid,
        ).all()
        for inv in unpaid_invoices:
            next_order = max((inv_d.urutan for inv_d in inv.details), default=-1) + 1
            inv_detail = models.InvoiceDetail(
                invoice_id=inv.id,
                urutan=next_order,
                po_detail_id=detail.id,
                supplier_id=detail.supplier_id,
                nama_item=detail.nama_item_raw or (
                    detail.item.nama_item if detail.item else "Item PO"
                ),
                qty=detail.qty,
                qty_po=detail.qty,
                satuan=detail.satuan,
                harga_beli=detail.harga_satuan,
                harga_jual=detail.harga_jual or detail.harga_satuan,
                subtotal=Decimal(str(detail.qty or 0))
                * Decimal(str(detail.harga_jual or detail.harga_satuan or 0)),
            )
            db.add(inv_detail)
            db.flush()
            recalculate_invoice_total(db, inv)
            from routers.invoice import _generate_and_save_pdf
            _generate_and_save_pdf(inv, db)
    db.commit()
    db.refresh(detail)
    return detail



@router.put("/details/{detail_id}", response_model=schemas.PODetailOut)
def update_po_detail(
    detail_id: int,
    payload: schemas.PODetailUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    detail = db.query(models.PODetail).filter(
        models.PODetail.id == detail_id
    ).with_for_update().first()
    if not detail:
        raise HTTPException(status_code=404, detail="Detail tidak ditemukan")

    po = db.query(models.PurchaseOrder).filter(
        models.PurchaseOrder.id == detail.po_id
    ).with_for_update().first()
    if po and po.status == models.POStatus.cancelled:
        raise HTTPException(status_code=400, detail="PO yang dibatalkan tidak dapat diedit")

    if payload.qty is not None and payload.qty <= 0:
        raise HTTPException(status_code=400, detail="Qty PO harus lebih dari 0")
    if any(
        price is not None and price < 0
        for price in (payload.harga_satuan, payload.harga_jual)
    ):
        raise HTTPException(status_code=400, detail="Harga PO tidak boleh negatif")

    qty_changed = payload.qty is not None and payload.qty != detail.qty
    invoices = db.query(models.Invoice).options(
        selectinload(models.Invoice.details)
    ).filter(
        models.Invoice.po_id == detail.po_id,
        models.Invoice.status != models.InvoiceStatus.cancelled,
    ).all()
    unpaid_invoices = [
        invoice for invoice in invoices
        if invoice.status != models.InvoiceStatus.paid
    ]

    # An unpaid invoice is regenerated from the corrected PO quantity; retain
    # actual purchase records even when their quantity now exceeds the PO.
    if payload.qty is not None and not unpaid_invoices:
        try:
            if payload.adjust_received_qty:
                reduce_po_detail_received_quantity(db, detail, payload.qty)
            validate_po_detail_quantity(db, detail, payload.qty)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    old_harga_satuan = detail.harga_satuan
    old_harga_jual = detail.harga_jual

    if "nama_item_raw" in payload.model_fields_set and not (payload.nama_item_raw or "").strip():
        raise HTTPException(status_code=400, detail="Nama item tidak boleh kosong")

    for field, value in payload.model_dump(exclude_none=True, exclude={"adjust_received_qty"}).items():
        setattr(detail, field, value)
        
    new_qty = Decimal(str(detail.qty))
    new_harga = Decimal(str(detail.harga_satuan))
    detail.subtotal = new_qty * new_harga
    
    harga_changed = (detail.harga_satuan != old_harga_satuan) or (detail.harga_jual != old_harga_jual)
        
    if harga_changed and detail.item_id:
        # Check current active MasterHarga
        current_harga = db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id == detail.item_id,
            models.MasterHarga.berlaku_sampai.is_(None)
        ).first()

        hbeli = Decimal(str(detail.harga_satuan or 0))
        hjual = Decimal(str(detail.harga_jual or 0)) if detail.harga_jual else hbeli

        if current_harga:
            if current_harga.harga_beli != hbeli or current_harga.harga_jual != hjual:
                current_harga.berlaku_sampai = date.today()
                
                margin_pct = Decimal(0)
                if hbeli > 0:
                    margin_pct = ((hjual - hbeli) / hbeli * 100).quantize(Decimal("0.01"))
                    
                new_harga = models.MasterHarga(
                    item_id=detail.item_id,
                    harga_beli=hbeli,
                    harga_jual=hjual,
                    margin_persen=margin_pct,
                    berlaku_dari=date.today(),
                    updated_by=current_user.id
                )
                db.add(new_harga)
                db.flush()
                from routers.master import _sync_po_prices_for_item
                _sync_po_prices_for_item(db, detail.item_id, hbeli, hjual)
        else:
            margin_pct = Decimal(0)
            if hbeli > 0:
                margin_pct = ((hjual - hbeli) / hbeli * 100).quantize(Decimal("0.01"))
                
            new_harga = models.MasterHarga(
                item_id=detail.item_id,
                harga_beli=hbeli,
                harga_jual=hjual,
                margin_persen=margin_pct,
                berlaku_dari=date.today(),
                updated_by=current_user.id
            )
            db.add(new_harga)
            db.flush()
            from routers.master import _sync_po_prices_for_item
            _sync_po_prices_for_item(db, detail.item_id, hbeli, hjual)

        if po:
            db.refresh(po)
    else:
        if po:
            _sync_po_details_from_master_harga(db, po)

    if po:
        po.total_nilai = sum(
            Decimal(str(item.qty or 0))
            * Decimal(str(item.harga_jual or item.harga_satuan or 0))
            for item in po.details
        )
        if qty_changed:
            refresh_po_supplier_receipt_statuses(db, po)

    # Keep every unpaid invoice linked to this PO aligned with its source detail;
    # paid invoices remain immutable.
    for inv in unpaid_invoices:
        for inv_d in inv.details:
            if inv_d.po_detail_id == detail.id:
                sync_invoice_detail_from_po(inv_d, detail)
        try:
            recalculate_invoice_total(db, inv)
        except ValueError as exc:
            db.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        from routers.invoice import _generate_and_save_pdf
        _generate_and_save_pdf(inv, db)

    db.commit()
    db.refresh(detail)
    return detail


@router.put("/{po_id}/details/reorder")
def reorder_po_details(
    po_id: int,
    payload: schemas.DetailReorder,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    po = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.details))
        .filter(models.PurchaseOrder.id == po_id)
        .first()
    )
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if current_user.role in (models.UserRole.operator, models.UserRole.akuntan) and po.dapur_id != current_user.dapur_id:
        raise HTTPException(status_code=403, detail="Akses ditolak")
    if po.status == models.POStatus.cancelled:
        raise HTTPException(status_code=400, detail="PO yang dibatalkan tidak dapat diubah")

    details_by_id = {detail.id: detail for detail in po.details}
    if len(payload.detail_ids) != len(details_by_id) or set(payload.detail_ids) != set(details_by_id):
        raise HTTPException(status_code=400, detail="Daftar item tidak sesuai dengan isi PO")

    for order, detail_id in enumerate(payload.detail_ids):
        details_by_id[detail_id].urutan = order
    db.commit()
    return {"message": "Urutan item PO berhasil diperbarui"}


@router.delete("/details/{detail_id}")
def delete_po_detail(
    detail_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.get_current_user),
):
    detail = db.query(models.PODetail).filter(models.PODetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="Detail tidak ditemukan")
    po = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id == detail.po_id).first()
    if po and po.status != models.POStatus.draft:
        raise HTTPException(status_code=400, detail="PO sudah dikunci, tidak bisa hapus item")
    # 1. Hapus alokasi belanja terkait (mencegah foreign key constraint error)
    db.query(models.BelanjaPOAlokasi).filter(models.BelanjaPOAlokasi.po_detail_id == detail.id).delete()

    # 2. Hapus detail invoice terkait dan sinkronkan total invoice jika ada
    invoices = db.query(models.Invoice).filter(models.Invoice.po_id == detail.po_id).all()
    for inv in invoices:
        inv_changed = False
        for inv_d in list(inv.details):
            if inv_d.po_detail_id == detail.id:
                db.delete(inv_d)
                inv_changed = True
        if inv_changed:
            db.flush()
            inv.subtotal = sum(Decimal(str(x.subtotal or 0)) for x in inv.details)
            inv.total = inv.subtotal
            from routers.invoice import _generate_and_save_pdf
            try:
                _generate_and_save_pdf(inv, db)
            except Exception:
                pass

    # 3. Lepaskan referensi di surat jalan & realisasi jika ada
    db.query(models.SuratJalanDetail).filter(models.SuratJalanDetail.po_detail_id == detail.id).update({"po_detail_id": None})
    db.query(models.PORealisasiDetail).filter(models.PORealisasiDetail.po_detail_id == detail.id).update({"po_detail_id": None})

    # 4. Hapus detail PO & update total_nilai PO
    db.delete(detail)
    db.flush()
    if po:
        po.total_nilai = sum(Decimal(str(x.subtotal or 0)) for x in po.details)

    db.commit()
    return {"message": "Item dihapus"}


@router.delete("/{po_id}")
def delete_po(
    po_id: int,
    permanent: bool = False,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin,
        models.UserRole.admin_koperasi,
        models.UserRole.super_admin,
    )),
):
    po = db.query(models.PurchaseOrder).filter(models.PurchaseOrder.id == po_id).first()
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if po.status == models.POStatus.approved:
        if not permanent:
            raise HTTPException(status_code=400, detail="PO approved hanya bisa dihapus permanen")

        invoices_exist = db.query(models.Invoice.id).filter(models.Invoice.po_id == po.id).first()
        deliveries_exist = db.query(models.SuratJalan.id).filter(models.SuratJalan.po_id == po.id).first()
        realizations_exist = db.query(models.PORealisasi.id).filter(models.PORealisasi.po_id == po.id).first()
        if invoices_exist or deliveries_exist or realizations_exist:
            raise HTTPException(
                status_code=400,
                detail="PO sudah memiliki invoice, surat jalan, atau realisasi sehingga tidak bisa dihapus",
            )

        transactions = db.query(models.TransaksiBelanja).filter(
            models.TransaksiBelanja.auto_po_id == po.id
        ).all()
        transaction_ids = {transaction.id for transaction in transactions}
        if any(
            transaction.receipt_confirmed_at is not None
            or bool((transaction.nomor_nota_supplier or "").strip())
            or transaction.status != models.BelanjaStatus.draft
            for transaction in transactions
        ):
            raise HTTPException(
                status_code=400,
                detail="PO sudah memiliki transaksi atau nota aktual sehingga tidak bisa dihapus",
            )

        actual_allocations_exist = db.query(models.BelanjaPOAlokasi.id).join(
            models.TransaksiBelanjDetail,
            models.BelanjaPOAlokasi.detail_id == models.TransaksiBelanjDetail.id,
        ).filter(
            models.BelanjaPOAlokasi.po_id == po.id,
            ~models.TransaksiBelanjDetail.transaksi_id.in_(transaction_ids),
        ).first() if transaction_ids else db.query(
            models.BelanjaPOAlokasi.id
        ).filter(models.BelanjaPOAlokasi.po_id == po.id).first()
        additional_purchases_exist = db.query(models.BelanjaPOTambahan.id).filter(
            models.BelanjaPOTambahan.po_id == po.id
        ).first()
        if actual_allocations_exist or additional_purchases_exist:
            raise HTTPException(
                status_code=400,
                detail="PO sudah memiliki alokasi transaksi aktual sehingga tidak bisa dihapus",
            )

        debt_records = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.po_id == po.id
        ).all()
        transaction_debt_ids = {
            transaction.hutang_id
            for transaction in transactions
            if transaction.hutang_id is not None
        }
        debt_ids = {debt.id for debt in debt_records}
        if transaction_debt_ids != debt_ids or any(
            debt.jumlah_terbayar
            or debt.status == models.HutangStatus.lunas
            or db.query(models.PembayaranHutang.id)
            .filter(models.PembayaranHutang.hutang_id == debt.id).first()
            for debt in debt_records
        ):
            raise HTTPException(
                status_code=400,
                detail="PO sudah memiliki hutang yang tidak bisa dihapus atau pembayaran tercatat",
            )

        if transaction_ids:
            bank_link_exists = any((
                db.query(models.MutasiKas.id).filter(
                    models.MutasiKas.transaksi_belanja_id.in_(transaction_ids)
                ).first(),
                db.query(models.MutasiKasTransaksi.mutasi_kas_id).filter(
                    models.MutasiKasTransaksi.transaksi_belanja_id.in_(transaction_ids)
                ).first(),
            ))
            if bank_link_exists:
                raise HTTPException(
                    status_code=400,
                    detail="Transaksi PO sudah direkonsiliasi dengan mutasi kas sehingga tidak bisa dihapus",
                )

        for transaction in transactions:
            transaction.hutang_id = None
        db.flush()
        for transaction in transactions:
            db.delete(transaction)
        for debt in debt_records:
            db.delete(debt)
        db.flush()
    elif po.status not in (models.POStatus.draft, models.POStatus.cancelled):
        raise HTTPException(
            status_code=400,
            detail="Hanya PO draft, approved, atau cancelled yang bisa dihapus/dibatalkan",
        )

    # PO cancelled or permanent deletion request means hard delete.
    if po.status == models.POStatus.cancelled or permanent:
        if po.status != models.POStatus.approved:
            has_linked_records = any((
                db.query(models.HutangSupplier.id).filter(models.HutangSupplier.po_id == po.id).first(),
                db.query(models.TransaksiBelanja.id).filter(models.TransaksiBelanja.auto_po_id == po.id).first(),
                db.query(models.Invoice.id).filter(models.Invoice.po_id == po.id).first(),
                db.query(models.SuratJalan.id).filter(models.SuratJalan.po_id == po.id).first(),
                db.query(models.PORealisasi.id).filter(models.PORealisasi.po_id == po.id).first(),
                db.query(models.BelanjaPOAlokasi.id).filter(models.BelanjaPOAlokasi.po_id == po.id).first(),
                db.query(models.BelanjaPOTambahan.id).filter(models.BelanjaPOTambahan.po_id == po.id).first(),
            ))
            if has_linked_records:
                raise HTTPException(
                    status_code=400,
                    detail="PO masih memiliki hutang, transaksi, invoice, atau dokumen terkait dan tidak bisa dihapus permanen",
                )

        detail_ids = [d.id for d in po.details]
        if detail_ids:
            db.query(models.BelanjaPOAlokasi).filter(models.BelanjaPOAlokasi.po_detail_id.in_(detail_ids)).delete(synchronize_session=False)
            db.query(models.SuratJalanDetail).filter(models.SuratJalanDetail.po_detail_id.in_(detail_ids)).update({"po_detail_id": None}, synchronize_session=False)
            db.query(models.PORealisasiDetail).filter(models.PORealisasiDetail.po_detail_id.in_(detail_ids)).update({"po_detail_id": None}, synchronize_session=False)
            db.query(models.InvoiceDetail).filter(models.InvoiceDetail.po_detail_id.in_(detail_ids)).delete(synchronize_session=False)

        db.query(models.Invoice).filter(models.Invoice.po_id == po.id).update({"po_id": None}, synchronize_session=False)
        db.query(models.SuratJalan).filter(models.SuratJalan.po_id == po.id).update({"po_id": None}, synchronize_session=False)
        db.query(models.PORealisasi).filter(models.PORealisasi.po_id == po.id).update({"po_id": None}, synchronize_session=False)

        db.delete(po)
        db.commit()
        return {"message": "PO berhasil dihapus permanen"}

    po.status = models.POStatus.cancelled
    db.commit()
    return {"message": "PO berhasil dibatalkan"}
