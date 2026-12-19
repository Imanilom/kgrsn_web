"""Invoice router - generate, manage, dan download invoice."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session, joinedload
from sqlalchemy import and_, func, or_
from typing import Optional
from datetime import date, timedelta
from decimal import Decimal
import os
import models, schemas, auth
from database import get_db
from services.invoice_generator import generate_invoice_pdf, generate_invoice_pdf_with_margin
from services.price_service import hitung_harga_jual
from services.po_invoice_sync import recalculate_invoice_total
from services.po_supplier_debt import (
    refresh_po_supplier_receipt_statuses,
    validate_po_detail_quantity,
)

router = APIRouter()


def generate_nomor_invoice(db: Session) -> str:
    today = date.today()
    prefix = f"INV/{today.year}/{today.month:02d}/"
    existing_numbers = db.query(models.Invoice.nomor_invoice).filter(
        models.Invoice.nomor_invoice.like(f"{prefix}%")
    ).all()

    highest_number = 0
    for (nomor_invoice,) in existing_numbers:
        try:
            sequence = int(nomor_invoice.rsplit("/", 1)[1])
        except (AttributeError, IndexError, ValueError):
            continue
        highest_number = max(highest_number, sequence)

    return f"{prefix}{highest_number + 1:04d}"


@router.get("/", response_model=schemas.InvoiceListResponse)
def list_invoice(
    dapur_id: Optional[int] = None,
    dapur_ids: Optional[str] = None,
    status: Optional[models.InvoiceStatus] = None,
    tanggal_dari: Optional[date] = None,
    tanggal_sampai: Optional[date] = None,
    jenis_po: Optional[models.JenisPO] = None,
    search: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    q = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.dapur))
    )

    selected_dapur_ids = []
    if dapur_ids:
        try:
            selected_dapur_ids = list(dict.fromkeys(
                int(value) for value in dapur_ids.split(",") if value.strip()
            ))
        except ValueError:
            raise HTTPException(
                status_code=422,
                detail="dapur_ids harus berupa daftar ID dipisahkan koma.",
            ) from None
    elif dapur_id:
        selected_dapur_ids = [dapur_id]

    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        if not current_user.dapur_id:
            raise HTTPException(status_code=403, detail="Akun belum ditautkan ke dapur")
        if selected_dapur_ids and current_user.dapur_id not in selected_dapur_ids:
            raise HTTPException(status_code=403, detail="Akses dapur ditolak")
        selected_dapur_ids = [current_user.dapur_id]

    if selected_dapur_ids:
        kitchen_po_ids = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.dapur_id.in_(selected_dapur_ids)
        )
        q = q.filter(or_(
            models.Invoice.dapur_id.in_(selected_dapur_ids),
            and_(
                models.Invoice.dapur_id.is_(None),
                models.Invoice.po_id.in_(kitchen_po_ids),
            ),
        ))

    if status:
        q = q.filter(models.Invoice.status == status)
        if status != models.InvoiceStatus.cancelled:
            q = q.filter(models.Invoice.is_draft == False)
    if tanggal_dari:
        q = q.filter(models.Invoice.tanggal_invoice >= tanggal_dari)
    if tanggal_sampai:
        q = q.filter(models.Invoice.tanggal_invoice <= tanggal_sampai)
    if jenis_po:
        q = q.join(models.Invoice.po).filter(models.PurchaseOrder.jenis_po == jenis_po)
    if search:
        q = q.filter(models.Invoice.nomor_invoice.ilike(f"%{search}%"))

    total = q.count()
    # Base query for summary excludes cancelled and draft unless explicitly filtered
    summary_q = q
    if not status:
        summary_q = summary_q.filter(
            models.Invoice.status != models.InvoiceStatus.cancelled,
            models.Invoice.is_draft == False
        )

    filtered_invoice_ids = summary_q.enable_eagerloads(False).with_entities(
        models.Invoice.id
    ).subquery()
    purchase_summary = db.query(
        func.coalesce(func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_beli), 0),
    ).join(
        models.Invoice,
        models.Invoice.id == models.InvoiceDetail.invoice_id,
    ).outerjoin(
        models.PurchaseOrder,
        models.PurchaseOrder.id == models.Invoice.po_id,
    ).filter(
        models.InvoiceDetail.invoice_id.in_(filtered_invoice_ids.select()),
        or_(
            models.PurchaseOrder.jenis_po == models.JenisPO.bahan_baku,
            models.Invoice.po_id.is_(None),
        ),
    ).first()
    revenue_summary = db.query(
        func.coalesce(func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_jual), 0),
    ).filter(
        models.InvoiceDetail.invoice_id.in_(filtered_invoice_ids.select())
    ).first()
    total_harga_beli = Decimal(str(purchase_summary[0] or 0))
    total_harga_jual = Decimal(str(revenue_summary[0] or 0))
    total_value = total_harga_jual
    unpaid_invoice_ids = summary_q.filter(
        models.Invoice.status == models.InvoiceStatus.unpaid
    ).enable_eagerloads(False).with_entities(
        models.Invoice.id
    ).subquery()
    unpaid_value = Decimal(str(
        db.query(
            func.coalesce(
                func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_jual),
                0,
            )
        ).filter(
            models.InvoiceDetail.invoice_id.in_(unpaid_invoice_ids.select())
        ).scalar() or 0
    ))
    total_margin_nominal = total_harga_jual - total_harga_beli
    skip = (page - 1) * limit
    items = q.order_by(models.Invoice.created_at.desc()).offset(skip).limit(limit).all()
    item_ids = [item.id for item in items]
    margin_map = {}
    if item_ids:
        margin_rows = db.query(
            models.InvoiceDetail.invoice_id,
            func.coalesce(func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_beli), 0).label("total_harga_beli"),
            func.coalesce(func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_jual), 0).label("total_harga_jual"),
        ).filter(
            models.InvoiceDetail.invoice_id.in_(item_ids)
        ).group_by(models.InvoiceDetail.invoice_id).all()
        purchase_rows = db.query(
            models.InvoiceDetail.invoice_id,
            func.coalesce(func.sum(models.InvoiceDetail.qty * models.InvoiceDetail.harga_beli), 0).label("total_harga_beli_bahan"),
        ).join(
            models.Invoice,
            models.Invoice.id == models.InvoiceDetail.invoice_id,
        ).outerjoin(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.Invoice.po_id,
        ).filter(
            models.InvoiceDetail.invoice_id.in_(item_ids),
            or_(
                models.PurchaseOrder.jenis_po == models.JenisPO.bahan_baku,
                models.Invoice.po_id.is_(None),
            ),
        ).group_by(models.InvoiceDetail.invoice_id).all()
        purchase_by_invoice = {
            row.invoice_id: row.total_harga_beli_bahan
            for row in purchase_rows
        }
        margin_map = {
            row.invoice_id: {
                "total_harga_beli": purchase_by_invoice.get(row.invoice_id, 0),
                "total_harga_jual": row.total_harga_jual or 0,
            }
            for row in margin_rows
        }

    data = []
    for item in items:
        margin = margin_map.get(item.id, {})
        total_beli = Decimal(str(margin.get("total_harga_beli", 0)))
        total_jual = Decimal(str(margin.get("total_harga_jual", item.total or 0)))

        pagu_harian = 0
        if item.dapur_id and item.tanggal_invoice:
            from config import settings
            TARIF_KECIL = float(settings.TARIF_PORSI_KECIL or 8000)
            TARIF_BESAR = float(settings.TARIF_PORSI_BESAR or 10000)
            jadwals = db.query(models.JadwalPM).filter(
                models.JadwalPM.dapur_id == item.dapur_id,
                models.JadwalPM.tanggal == item.tanggal_invoice
            ).all()
            if jadwals:
                pagu_harian = sum(float(j.pagu_harian or 0) for j in jadwals)
            elif item.po:
                pm_k = item.po.jumlah_pm_kecil or 0
                pm_b = item.po.jumlah_pm_besar or 0
                pagu_harian = float((pm_k * TARIF_KECIL) + (pm_b * TARIF_BESAR))
            
            if pagu_harian == 0 and item.dapur:
                target_pm = getattr(item.dapur, "target_pm", 0) or 0
                pagu_harian = float(target_pm * TARIF_BESAR)

        data.append({
            "id": item.id,
            "pagu": pagu_harian,
            "nomor_invoice": item.nomor_invoice,
            "po_id": item.po_id,
            "realisasi_id": item.realisasi_id,
            "dapur_id": item.dapur_id,
            "dapur": item.dapur,
            "tanggal_invoice": item.tanggal_invoice,
            "jatuh_tempo": item.jatuh_tempo,
            "subtotal": item.subtotal,
            "total": item.total,
            "status": item.status,
            "is_draft": item.is_draft,
            "pdf_path": item.pdf_path,
            "catatan": item.catatan,
            "created_at": item.created_at,
            "total_harga_beli": total_beli,
            "total_harga_jual": total_jual,
            "total_margin_nominal": total_jual - total_beli,
            "margin_persen_total": (total_jual - total_beli) / total_beli * 100 if total_beli > 0 else 0,
        })
    import math
    return {
        "data": data,
        "total": total,
        "page": page,
        "size": limit,
        "total_pages": math.ceil(total / limit) if limit else 1,
        "total_value": total_value,
        "unpaid_value": unpaid_value,
        "total_harga_beli": total_harga_beli,
        "total_harga_jual": total_harga_jual,
        "total_margin_nominal": total_margin_nominal,
        "margin_persen_total": total_margin_nominal / total_harga_beli * 100 if total_harga_beli > 0 else 0,
    }


@router.get("/recap")
def invoice_recap(
    tanggal_dari: date,
    tanggal_sampai: date,
    dapur_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Rekap item yang dipesan per dapur dalam rentang tanggal invoice."""
    if tanggal_dari > tanggal_sampai:
        raise HTTPException(status_code=400, detail="Tanggal mulai tidak boleh setelah tanggal akhir")

    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        dapur_id = current_user.dapur_id

    query = (
        db.query(
            models.Invoice.id,
            models.Invoice.nomor_invoice,
            models.Invoice.tanggal_invoice,
            models.Invoice.dapur_id,
            models.Dapur.nama.label("dapur_nama"),
            models.InvoiceDetail.nama_item,
            models.InvoiceDetail.satuan,
            models.InvoiceDetail.qty,
            models.InvoiceDetail.subtotal,
        )
        .join(models.InvoiceDetail, models.InvoiceDetail.invoice_id == models.Invoice.id)
        .outerjoin(models.Dapur, models.Dapur.id == models.Invoice.dapur_id)
        .filter(
            models.Invoice.tanggal_invoice >= tanggal_dari,
            models.Invoice.tanggal_invoice <= tanggal_sampai,
            models.Invoice.is_draft == False,
            models.Invoice.status != models.InvoiceStatus.cancelled,
        )
    )
    if dapur_id:
        query = query.filter(models.Invoice.dapur_id == dapur_id)

    rows = query.order_by(models.Invoice.tanggal_invoice, models.Invoice.nomor_invoice, models.InvoiceDetail.id).all()
    item_map = {}

    for row in rows:
        nama_item = (row.nama_item or "").strip()
        satuan = (row.satuan or "").strip()
        key = (nama_item.casefold(), satuan.casefold())
        if key not in item_map:
            item_map[key] = {
                "nama_item": nama_item,
                "satuan": satuan or None,
                "qty_total": Decimal(0),
                "total_nilai": Decimal(0),
                "invoices": [],
            }

        qty = Decimal(str(row.qty or 0))
        subtotal = Decimal(str(row.subtotal or 0))
        item_map[key]["qty_total"] += qty
        item_map[key]["total_nilai"] += subtotal
        item_map[key]["invoices"].append({
            "invoice_id": row.id,
            "nomor_invoice": row.nomor_invoice,
            "tanggal_invoice": row.tanggal_invoice,
            "dapur_nama": row.dapur_nama or "Tanpa Dapur",
            "qty": qty,
            "subtotal": subtotal,
        })

    items = []
    for item in item_map.values():
        item["qty_total"] = float(item["qty_total"])
        item["total_nilai"] = float(item["total_nilai"])
        for invoice_item in item["invoices"]:
            invoice_item["qty"] = float(invoice_item["qty"])
            invoice_item["subtotal"] = float(invoice_item["subtotal"])
        items.append(item)

    items.sort(key=lambda item: item["nama_item"].casefold())
    return {
        "tanggal_dari": tanggal_dari,
        "tanggal_sampai": tanggal_sampai,
        "dapur_id": dapur_id,
        "summary": {
            "total_invoice": len({row.id for row in rows}),
            "total_item": len(items),
            "total_qty": sum(item["qty_total"] for item in items),
            "total_nilai": sum(item["total_nilai"] for item in items),
        },
        "items": items,
    }


@router.get("/tracking-belanja")
def tracking_belanja_invoice(
    tanggal_dari: date,
    tanggal_sampai: date,
    dapur_id: Optional[int] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    """Bandingkan detail invoice dengan alokasi transaksi belanja pada periode yang sama."""
    if tanggal_dari > tanggal_sampai:
        raise HTTPException(status_code=400, detail="Tanggal mulai tidak boleh setelah tanggal akhir")

    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        dapur_id = current_user.dapur_id

    invoice_query = (
        db.query(models.InvoiceDetail)
        .join(models.Invoice)
        .options(
            joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.dapur),
        )
        .filter(
            models.Invoice.tanggal_invoice >= tanggal_dari,
            models.Invoice.tanggal_invoice <= tanggal_sampai,
            models.Invoice.is_draft == False,
            models.Invoice.status != models.InvoiceStatus.cancelled,
        )
    )
    if dapur_id:
        invoice_query = invoice_query.filter(models.Invoice.dapur_id == dapur_id)
    invoice_details = invoice_query.all()

    po_detail_ids = {
        detail.po_detail_id
        for detail in invoice_details
        if detail.po_detail_id
    }

    allocation_query = (
        db.query(models.BelanjaPOAlokasi)
        .join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        )
        .join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        )
        .join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
        )
        .options(
            joinedload(models.BelanjaPOAlokasi.detail),
            joinedload(models.BelanjaPOAlokasi.po),
        )
        .filter(
            models.TransaksiBelanja.tanggal_belanja >= tanggal_dari,
            models.TransaksiBelanja.tanggal_belanja <= tanggal_sampai,
            models.BelanjaPOAlokasi.status != "superseded",
        )
    )
    if dapur_id:
        allocation_query = allocation_query.filter(models.PurchaseOrder.dapur_id == dapur_id)
    allocations = allocation_query.all()

    direct_qty = {}
    direct_subtotal = {}
    for allocation in allocations:
        if allocation.po_detail_id not in po_detail_ids:
            continue
        qty = Decimal(str(allocation.qty_alokasi or 0))
        subtotal = Decimal(str(allocation.subtotal or 0))
        direct_qty[allocation.po_detail_id] = direct_qty.get(allocation.po_detail_id, Decimal(0)) + qty
        direct_subtotal[allocation.po_detail_id] = direct_subtotal.get(allocation.po_detail_id, Decimal(0)) + subtotal

    belanja_query = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.tanggal_belanja >= tanggal_dari,
        models.TransaksiBelanja.tanggal_belanja <= tanggal_sampai,
    )
    if dapur_id:
        belanja_query = (
            belanja_query
            .join(models.TransaksiBelanjDetail)
            .join(
                models.BelanjaPOAlokasi,
                models.BelanjaPOAlokasi.detail_id == models.TransaksiBelanjDetail.id,
            )
            .join(
                models.PurchaseOrder,
                models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
            )
            .filter(models.PurchaseOrder.dapur_id == dapur_id)
            .distinct()
        )
    total_belanja_periode = sum(
        (Decimal(str(transaction.total or 0)) for transaction in belanja_query.all()),
        Decimal(0),
    )

    import re

    def clean_rekap_name(name: str) -> str:
        value = (name or "").strip()
        value = re.sub(r"^\[[^\]]+\]\s*", "", value)
        return value.strip()

    def names_match(left: str, right: str) -> bool:
        left = clean_rekap_name(left).casefold()
        right = clean_rekap_name(right).casefold()
        return bool(left and right and (left == right or left in right or right in left))

    tracked_items = {}
    total_invoice_modal = Decimal(0)
    total_matched_modal = Decimal(0)
    total_missing_modal = Decimal(0)
    total_missing_qty = Decimal(0)

    for detail in invoice_details:
        invoice_qty = Decimal(str(detail.qty or 0))
        invoice_modal_unit = Decimal(str(detail.harga_beli or 0))
        invoice_modal = invoice_qty * invoice_modal_unit
        total_invoice_modal += invoice_modal

        matched_qty = Decimal(0)
        matched_subtotal = Decimal(0)
        if detail.po_detail_id:
            raw_qty = direct_qty.get(detail.po_detail_id, Decimal(0))
            raw_subtotal = direct_subtotal.get(detail.po_detail_id, Decimal(0))
            matched_qty = min(raw_qty, invoice_qty)
            matched_subtotal = (
                raw_subtotal * matched_qty / raw_qty
                if raw_qty
                else Decimal(0)
            )
        else:
            for allocation in allocations:
                allocation_detail = allocation.detail
                allocation_name = (
                    getattr(allocation_detail, "nama_item", "")
                    if allocation_detail else ""
                )
                if not names_match(detail.nama_item, allocation_name):
                    continue
                allocation_qty = Decimal(str(allocation.qty_alokasi or 0))
                remaining = max(invoice_qty - matched_qty, Decimal(0))
                used_qty = min(allocation_qty, remaining)
                if used_qty <= 0:
                    continue
                original_subtotal = Decimal(str(allocation.subtotal or 0))
                used_subtotal = (
                    original_subtotal * used_qty / allocation_qty
                    if allocation_qty
                    else Decimal(0)
                )
                matched_qty += used_qty
                matched_subtotal += used_subtotal

        matched_qty = min(matched_qty, invoice_qty)
        missing_qty = max(invoice_qty - matched_qty, Decimal(0))

        if matched_qty and matched_subtotal:
            matched_unit = matched_subtotal / matched_qty
        elif invoice_modal_unit:
            matched_unit = invoice_modal_unit
        else:
            matched_unit = Decimal(0)

        matched_modal = matched_qty * matched_unit
        missing_modal = missing_qty * matched_unit
        total_matched_modal += matched_modal
        total_missing_modal += missing_modal
        total_missing_qty += missing_qty

        if missing_qty <= Decimal("0.001"):
            continue

        nama_item = clean_rekap_name(detail.nama_item)
        satuan = (detail.satuan or "").strip()
        key = (nama_item.casefold(), satuan.casefold())
        if key not in tracked_items:
            tracked_items[key] = {
                "nama_item": nama_item or detail.nama_item,
                "satuan": satuan or None,
                "qty_invoice": Decimal(0),
                "qty_belanja": Decimal(0),
                "qty_belum": Decimal(0),
                "nilai_invoice": Decimal(0),
                "nilai_belanja": Decimal(0),
                "nilai_belum": Decimal(0),
                "invoice": [],
            }

        item = tracked_items[key]
        item["qty_invoice"] += invoice_qty
        item["qty_belanja"] += matched_qty
        item["qty_belum"] += missing_qty
        item["nilai_invoice"] += invoice_modal
        item["nilai_belanja"] += matched_modal
        item["nilai_belum"] += missing_modal
        item["invoice"].append({
            "invoice_id": detail.invoice.id,
            "nomor_invoice": detail.invoice.nomor_invoice,
            "tanggal_invoice": detail.invoice.tanggal_invoice,
            "dapur_nama": detail.invoice.dapur.nama if detail.invoice.dapur else "Tanpa Dapur",
            "qty_invoice": float(invoice_qty),
            "qty_belanja": float(matched_qty),
            "qty_belum": float(missing_qty),
            "harga_beli": float(matched_unit),
            "nilai_belum": float(missing_modal),
        })

    items = []
    for item in tracked_items.values():
        item["qty_invoice"] = float(item["qty_invoice"])
        item["qty_belanja"] = float(item["qty_belanja"])
        item["qty_belum"] = float(item["qty_belum"])
        item["nilai_invoice"] = float(item["nilai_invoice"])
        item["nilai_belanja"] = float(item["nilai_belanja"])
        item["nilai_belum"] = float(item["nilai_belum"])
        items.append(item)
    items.sort(key=lambda item: item["nama_item"].casefold())

    return {
        "tanggal_dari": tanggal_dari,
        "tanggal_sampai": tanggal_sampai,
        "dapur_id": dapur_id,
        "summary": {
            "total_belanja_periode": float(total_belanja_periode),
            "total_invoice_modal": float(total_invoice_modal),
            "total_modal_sudah_belanja": float(total_matched_modal),
            "total_modal_belum_belanja": float(total_missing_modal),
            "total_qty_belum_belanja": float(total_missing_qty),
            "total_item_belum_belanja": len(items),
            "total_invoice": len({detail.invoice_id for detail in invoice_details}),
        },
        "items": items,
    }


@router.get("/{invoice_id}", response_model=schemas.InvoiceOut)
def get_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.get_current_user),
):
    inv = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.dapur))
        .options(joinedload(models.Invoice.details))
        .filter(models.Invoice.id == invoice_id)
        .first()
    )
    if not inv:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
        
    if current_user.role in (models.UserRole.akuntan, models.UserRole.operator):
        if inv.dapur_id != current_user.dapur_id:
            raise HTTPException(status_code=403, detail="Akses ditolak: Invoice ini bukan untuk dapur Anda")
            
    return inv


@router.post("/generate/{po_id}", response_model=schemas.InvoiceOut)
def generate_invoice(
    po_id: int,
    payload: schemas.InvoiceCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin
    )),
):
    """
    Generate invoice dari PO yang sudah approved.
    Harga jual = harga beli × 1.15 (dari master_harga, atau dari harga PO jika tidak ada).
    """
    po = (
        db.query(models.PurchaseOrder)
        .options(joinedload(models.PurchaseOrder.dapur))
        .options(joinedload(models.PurchaseOrder.details).joinedload(models.PODetail.item))
        .filter(models.PurchaseOrder.id == po_id)
        .first()
    )
    if not po:
        raise HTTPException(status_code=404, detail="PO tidak ditemukan")
    if po.status not in (models.POStatus.approved, models.POStatus.delivered):
        raise HTTPException(status_code=400, detail="PO harus approved/delivered sebelum dibuat invoice")

    pending_supplier_count = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.auto_po_id == po_id,
        models.TransaksiBelanja.receipt_status != "confirmed",
    ).count()
    if pending_supplier_count and not payload.allow_pending_receipts:
        raise HTTPException(
            status_code=409,
            detail=(
                f"Masih ada {pending_supplier_count} supplier yang belum mengonfirmasi nota. "
                "Konfirmasi seluruh supplier atau pilih lanjutkan secara eksplisit."
            ),
        )

    # Cek sudah ada invoice untuk PO ini
    existing = db.query(models.Invoice).filter(
        models.Invoice.po_id == po_id,
        models.Invoice.status != models.InvoiceStatus.cancelled,
    ).first()
    if existing:
        raise HTTPException(status_code=400, detail=f"Invoice sudah ada: {existing.nomor_invoice}")

    # Pastikan data harga di PO tersinkronisasi dengan belanja jika ada alokasi
    from routers.belanja import sync_po_and_invoice_from_belanja
    sync_po_and_invoice_from_belanja(db, [po_id], current_user.id)
    db.refresh(po)

    nomor = generate_nomor_invoice(db)
    jatuh_tempo = payload.jatuh_tempo or (payload.tanggal_invoice + timedelta(days=1))

    invoice = models.Invoice(
        nomor_invoice=nomor,
        po_id=po_id,
        dapur_id=po.dapur_id,
        tanggal_invoice=payload.tanggal_invoice,
        jatuh_tempo=jatuh_tempo,
        catatan=payload.catatan,
        is_draft=payload.is_draft,
        created_by=current_user.id,
    )
    db.add(invoice)
    db.flush()

    total = Decimal(0)
    for order, po_detail in enumerate(po.details):
        harga_beli = po_detail.harga_satuan
        harga_jual = po_detail.harga_jual if po_detail.harga_jual else harga_beli

        qty = Decimal(str(po_detail.qty))
        subtotal = qty * harga_jual

        inv_detail = models.InvoiceDetail(
            invoice_id=invoice.id,
            urutan=order,
            po_detail_id=po_detail.id,
            supplier_id=po_detail.supplier_id,
            nama_item=po_detail.nama_item_raw or (po_detail.item.nama_item if po_detail.item else ""),
            qty=qty,
            qty_po=qty,         # Dari PO langsung, qty_po = qty
            qty_realisasi=None,  # Tidak ada realisasi — invoice dari PO langsung
            satuan=po_detail.satuan,
            harga_beli=harga_beli,
            harga_jual=harga_jual,
            subtotal=subtotal,
        )
        db.add(inv_detail)
        total += subtotal

    invoice.subtotal = total
    invoice.total = total   # Tanpa pajak

    # Update status PO
    po.status = models.POStatus.invoiced

    db.commit()
    db.refresh(invoice)

    # Generate PDF
    _generate_and_save_pdf(invoice, db)
    db.commit()

    return invoice


def _generate_and_save_pdf(invoice: models.Invoice, db: Session):
    """Helper: generate PDF dan update path di database."""
    dapur = invoice.dapur
    details_data = [
        {
            "nama_item": d.nama_item,
            "qty": float(d.qty),
            "satuan": d.satuan or "",
            "harga_beli": float(d.harga_beli),
            "harga_jual": float(d.harga_jual),
            "subtotal": float(d.subtotal),
        }
        for d in invoice.details
    ]
    invoice_data = {
        "nomor_invoice": invoice.nomor_invoice,
        "tanggal_invoice": invoice.tanggal_invoice,
        "jatuh_tempo": invoice.jatuh_tempo,
        "dapur_nama": dapur.nama if dapur else "",
        "dapur_alamat": dapur.alamat or "" if dapur else "",
        "dapur_kontak": dapur.kontak or "" if dapur else "",
        "status": invoice.status.value,
        "is_draft": invoice.is_draft,
        "details": details_data,
        "subtotal": float(invoice.subtotal or 0),
        "total": float(invoice.total or 0),
        "catatan": invoice.catatan or "",
    }
    pdf_path = generate_invoice_pdf(invoice_data)
    invoice.pdf_path = pdf_path
    return pdf_path


def _generate_and_save_pdf_realisasi(invoice: models.Invoice, realisasi: models.PORealisasi, db: Session):
    """Helper: generate PDF invoice dari PO Realisasi."""
    dapur = realisasi.dapur or invoice.dapur
    details_data = [
        {
            "nama_item": d.nama_item,
            "qty": float(d.qty),
            "satuan": d.satuan or "",
            "harga_beli": float(d.harga_beli),
            "harga_jual": float(d.harga_jual),
            "subtotal": float(d.subtotal),
        }
        for d in invoice.details
    ]
    invoice_data = {
        "nomor_invoice": invoice.nomor_invoice,
        "tanggal_invoice": invoice.tanggal_invoice,
        "jatuh_tempo": invoice.jatuh_tempo,
        "dapur_nama": dapur.nama if dapur else "",
        "dapur_alamat": dapur.alamat or "" if dapur else "",
        "dapur_kontak": dapur.kontak or "" if dapur else "",
        "status": invoice.status.value,
        "is_draft": invoice.is_draft,
        "nomor_realisasi": realisasi.nomor_realisasi,
        "details": details_data,
        "subtotal": float(invoice.subtotal or 0),
        "total": float(invoice.total or 0),
        "catatan": invoice.catatan or "",
    }
    pdf_path = generate_invoice_pdf(invoice_data)
    invoice.pdf_path = pdf_path


@router.get("/{invoice_id}/download")
def download_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.get_current_user),
):
    invoice = db.query(models.Invoice).options(
        joinedload(models.Invoice.dapur),
        joinedload(models.Invoice.details),
    ).filter(models.Invoice.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")

    # Selalu regenerate agar perubahan template langsung terlihat
    pdf_path = _generate_and_save_pdf(invoice, db)

    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"Invoice_{invoice.nomor_invoice.replace('/', '-')}.pdf",
    )


@router.get("/{invoice_id}/download-with-margin")
def download_invoice_with_margin(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin
    )),
):
    """Download PDF invoice versi ADMIN — include kolom H.Beli, H.Jual, Margin per item."""
    invoice = db.query(models.Invoice).options(
        joinedload(models.Invoice.dapur),
        joinedload(models.Invoice.details),
    ).filter(models.Invoice.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")

    total_beli = Decimal(0)
    total_jual = Decimal(0)
    items_margin = []
    for d in invoice.details:
        harga_jual = Decimal(str(d.harga_jual or 0))
        harga_beli_aktual = Decimal(str(d.harga_beli or 0))
        qty = Decimal(str(d.qty or 0))
        
        subtotal_jual = Decimal(str(d.subtotal or 0))
        subtotal_beli = qty * harga_beli_aktual
        
        margin_nominal = subtotal_jual - subtotal_beli
        margin_pct = round(float(margin_nominal) / float(subtotal_beli) * 100, 2) if subtotal_beli > 0 else 0
        total_beli += subtotal_beli
        total_jual += subtotal_jual
        items_margin.append({
            "detail_id": d.id,
            "nama_item": d.nama_item,
            "qty": float(d.qty),
            "satuan": d.satuan,
            "harga_beli": float(harga_beli_aktual),
            "harga_jual": float(harga_jual),
            "subtotal_beli": float(subtotal_beli),
            "subtotal_jual": float(subtotal_jual),
            "margin_nominal": float(margin_nominal),
            "margin_persen": margin_pct,
        })

    total_margin = total_jual - total_beli
    margin_pct_total = round(float(total_margin) / float(total_beli) * 100, 2) if total_beli > 0 else 0
    margin_info = {
        "items": items_margin,
        "total_harga_beli": float(total_beli),
        "total_harga_jual": float(total_jual),
        "total_margin_nominal": float(total_margin),
        "margin_persen_total": margin_pct_total,
    }

    # Build invoice_data
    dapur = invoice.dapur
    details_data = [
        {
            "detail_id": d.id,
            "nama_item": d.nama_item,
            "qty": float(d.qty),
            "satuan": d.satuan or "",
            "harga_beli": float(d.harga_beli),
            "harga_jual": float(d.harga_jual),
            "subtotal": float(d.subtotal),
        }
        for d in invoice.details
    ]
    invoice_data = {
        "nomor_invoice": invoice.nomor_invoice,
        "tanggal_invoice": invoice.tanggal_invoice,
        "jatuh_tempo": invoice.jatuh_tempo,
        "dapur_nama": dapur.nama if dapur else "",
        "dapur_alamat": dapur.alamat or "" if dapur else "",
        "dapur_kontak": dapur.kontak or "" if dapur else "",
        "status": invoice.status.value,
        "is_draft": invoice.is_draft,
        "details": details_data,
        "subtotal": float(invoice.subtotal or 0),
        "total": float(invoice.total or 0),
        "catatan": invoice.catatan or "",
    }

    pdf_path = generate_invoice_pdf_with_margin(invoice_data, margin_info)
    nomor_safe = invoice.nomor_invoice.replace("/", "-")
    return FileResponse(
        path=pdf_path,
        media_type="application/pdf",
        filename=f"Invoice_{nomor_safe}_MARGIN.pdf",
    )


@router.put("/{invoice_id}/paid", response_model=schemas.InvoiceOut)
def mark_paid(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin
    )),
):
    invoice = db.query(models.Invoice).filter(models.Invoice.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
    invoice.status = models.InvoiceStatus.paid
    invoice.paid_at = func.now()
    db.commit()
    db.refresh(invoice)
    return invoice


@router.put("/{invoice_id}", response_model=schemas.InvoiceOut)
def update_invoice(
    invoice_id: int,
    payload: schemas.InvoiceUpdate,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin
    )),
):
    invoice = db.query(models.Invoice).filter(models.Invoice.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
    if invoice.status == models.InvoiceStatus.paid:
        raise HTTPException(status_code=400, detail="Invoice yang sudah lunas tidak dapat diedit")
    
    needs_pdf_regen = False
    for field, value in payload.model_dump(exclude_none=True).items():
        if getattr(invoice, field) != value:
            setattr(invoice, field, value)
            if field in ("tanggal_invoice", "jatuh_tempo", "catatan"):
                needs_pdf_regen = True

    db.commit()
    db.refresh(invoice)

    if needs_pdf_regen:
        if invoice.realisasi_id:
            realisasi = db.query(models.PORealisasi).filter(models.PORealisasi.id == invoice.realisasi_id).first()
            if realisasi:
                _generate_and_save_pdf_realisasi(invoice, realisasi, db)
        else:
            _generate_and_save_pdf(invoice, db)
        db.commit()
        
    return invoice


@router.post("/{invoice_id}/details", response_model=schemas.InvoiceOut)
def add_invoice_detail(
    invoice_id: int,
    payload: schemas.InvoiceDetailCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance,
    )),
):
    invoice = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.dapur))
        .options(joinedload(models.Invoice.details))
        .filter(models.Invoice.id == invoice_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
    if invoice.status == models.InvoiceStatus.paid:
        raise HTTPException(status_code=400, detail="Tidak dapat menambah item pada invoice yang sudah lunas")
    if payload.supplier_id is not None and not db.query(models.Supplier.id).filter(
        models.Supplier.id == payload.supplier_id,
        models.Supplier.is_active.is_(True),
    ).first():
        raise HTTPException(status_code=400, detail="Supplier tidak ditemukan atau tidak aktif")

    subtotal = payload.qty * payload.harga_jual
    new_detail = models.InvoiceDetail(
        invoice_id=invoice.id,
        urutan=max((detail.urutan for detail in invoice.details), default=-1) + 1,
        po_detail_id=payload.po_detail_id,
        supplier_id=payload.supplier_id,
        nama_item=payload.nama_item,
        qty=payload.qty,
        qty_po=payload.qty_po,
        qty_realisasi=payload.qty_realisasi,
        satuan=payload.satuan,
        harga_beli=payload.harga_beli,
        harga_jual=payload.harga_jual,
        subtotal=subtotal,
    )
    db.add(new_detail)
    
    # Recalculate total invoice
    total = sum(Decimal(str(d.subtotal or 0)) for d in invoice.details) + subtotal
    invoice.subtotal = total
    invoice.total = total

    db.flush()
    # Regenerate PDF Invoice
    _generate_and_save_pdf(invoice, db)

    db.commit()
    db.refresh(invoice)
    return invoice


@router.put("/details/{detail_id}", response_model=schemas.InvoiceOut)
def update_invoice_detail(
    detail_id: int,
    payload: schemas.InvoiceDetailUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.admin_koperasi,
        models.UserRole.finance,
    )),
):
    """
    Update detail item invoice (misal ubah harga jual saat ada penawaran harga dari dapur).
    Hanya dapat dilakukan oleh Admin / Super Admin / Finance.
    """
    detail = db.query(models.InvoiceDetail).filter(models.InvoiceDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="Detail invoice tidak ditemukan")

    invoice = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.dapur))
        .options(joinedload(models.Invoice.details))
        .filter(models.Invoice.id == detail.invoice_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
    if invoice.status in (models.InvoiceStatus.paid, models.InvoiceStatus.cancelled):
        raise HTTPException(status_code=400, detail="Invoice lunas atau dibatalkan tidak dapat diedit")
    if payload.qty is not None and payload.qty <= 0:
        raise HTTPException(status_code=400, detail="Qty invoice harus lebih dari 0")
    if any(
        price is not None and price < 0
        for price in (payload.harga_jual, payload.harga_beli)
    ):
        raise HTTPException(status_code=400, detail="Harga invoice tidak boleh negatif")
    po_detail = None
    if invoice.po_id and detail.po_detail_id:
        po_detail = db.query(models.PODetail).filter(
            models.PODetail.id == detail.po_detail_id
        ).first()
        if not po_detail or po_detail.po_id != invoice.po_id:
            raise HTTPException(status_code=409, detail="Detail invoice tidak terhubung ke PO sumbernya")
        if payload.qty is not None and payload.qty != po_detail.qty:
            try:
                validate_po_detail_quantity(db, po_detail, payload.qty)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
    if "supplier_id" in payload.model_fields_set:
        if payload.supplier_id is not None and not db.query(models.Supplier.id).filter(
            models.Supplier.id == payload.supplier_id,
            models.Supplier.is_active.is_(True),
        ).first():
            raise HTTPException(status_code=400, detail="Supplier tidak ditemukan atau tidak aktif")
        detail.supplier_id = payload.supplier_id
    if payload.nama_item is not None:
        detail.nama_item = payload.nama_item.strip()
        if not detail.nama_item:
            raise HTTPException(status_code=400, detail="Nama item tidak boleh kosong")
    if payload.harga_jual is not None:
        detail.harga_jual = payload.harga_jual
    if payload.harga_beli is not None:
        detail.harga_beli = payload.harga_beli
    if payload.qty is not None:
        detail.qty = payload.qty
        if detail.qty_realisasi is not None:
            detail.qty_realisasi = payload.qty
    if payload.satuan is not None:
        detail.satuan = payload.satuan

    detail.subtotal = Decimal(str(detail.qty)) * Decimal(str(detail.harga_jual))

    if invoice.po_id and detail.po_detail_id:
        if payload.nama_item is not None:
            po_detail.nama_item_raw = detail.nama_item
        if payload.qty is not None:
            po_detail.qty = payload.qty
            detail.qty_po = payload.qty
        if payload.satuan is not None:
            po_detail.satuan = detail.satuan
        if payload.harga_beli is not None:
            po_detail.harga_satuan = payload.harga_beli
        if payload.harga_jual is not None:
            po_detail.harga_jual = payload.harga_jual
        po_detail.subtotal = Decimal(str(po_detail.qty or 0)) * Decimal(str(po_detail.harga_satuan or 0))
        po = db.get(models.PurchaseOrder, invoice.po_id)
        if po:
            po.total_nilai = sum(
                Decimal(str(item.qty or 0))
                * Decimal(str(item.harga_jual or item.harga_satuan or 0))
                for item in po.details
            )
            if payload.qty is not None:
                refresh_po_supplier_receipt_statuses(db, po)
    elif detail.po_detail_id:
        # Preserve price synchronization for invoices generated from PO realizations.
        po_detail = db.query(models.PODetail).filter(
            models.PODetail.id == detail.po_detail_id
        ).first()
        if po_detail:
            if payload.harga_jual is not None:
                po_detail.harga_jual = payload.harga_jual
            if payload.harga_beli is not None:
                po_detail.harga_satuan = payload.harga_beli
                po_detail.subtotal = Decimal(str(po_detail.qty or 0)) * Decimal(str(payload.harga_beli))

    if po_detail and po_detail.item_id:
        m_harga = db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id == po_detail.item_id,
            models.MasterHarga.berlaku_sampai.is_(None)
        ).first()
        if m_harga:
            if payload.harga_jual is not None:
                m_harga.harga_jual = payload.harga_jual
            if payload.harga_beli is not None:
                m_harga.harga_beli = payload.harga_beli

    try:
        recalculate_invoice_total(db, invoice)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # Regenerate PDF Invoice
    if invoice.realisasi_id:
        realisasi = db.query(models.PORealisasi).filter(models.PORealisasi.id == invoice.realisasi_id).first()
        if realisasi:
            _generate_and_save_pdf_realisasi(invoice, realisasi, db)
        else:
            _generate_and_save_pdf(invoice, db)
    else:
        _generate_and_save_pdf(invoice, db)

    db.commit()
    db.refresh(invoice)
    return invoice


@router.put("/{invoice_id}/details/reorder")
def reorder_invoice_details(
    invoice_id: int,
    payload: schemas.DetailReorder,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    invoice = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.details))
        .filter(models.Invoice.id == invoice_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")
    if invoice.status == models.InvoiceStatus.paid:
        raise HTTPException(status_code=400, detail="Invoice yang sudah lunas tidak dapat diubah")

    details_by_id = {detail.id: detail for detail in invoice.details}
    if len(payload.detail_ids) != len(details_by_id) or set(payload.detail_ids) != set(details_by_id):
        raise HTTPException(status_code=400, detail="Daftar item tidak sesuai dengan isi invoice")

    for order, detail_id in enumerate(payload.detail_ids):
        details_by_id[detail_id].urutan = order
    if invoice.realisasi_id:
        realisasi = db.query(models.PORealisasi).filter(
            models.PORealisasi.id == invoice.realisasi_id
        ).first()
        if realisasi:
            _generate_and_save_pdf_realisasi(invoice, realisasi, db)
    else:
        _generate_and_save_pdf(invoice, db)
    db.commit()
    return {"message": "Urutan item invoice berhasil diperbarui"}


@router.get("/{invoice_id}/margin")
def get_invoice_margin(
    invoice_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_roles(
        models.UserRole.finance, models.UserRole.admin, models.UserRole.super_admin
    )),
):
    """
    Hitung margin per item dan total margin untuk sebuah invoice.

    Aturan:
    - Harga Jual = InvoiceDetail.harga_jual (harga yang ditagihkan ke dapur).
    - Harga Beli = SUM(BelanjaPOAlokasi.subtotal) / SUM(qty_alokasi) dari semua nota
      belanja yang terkait po_detail_id yang sama.
      Barang belum terbayar (hutang) tetap dihitung karena sudah diterima.
    """
    invoice = (
        db.query(models.Invoice)
        .options(joinedload(models.Invoice.details))
        .options(joinedload(models.Invoice.dapur))
        .filter(models.Invoice.id == invoice_id)
        .first()
    )
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")

    # Kumpulkan po_detail_id dari invoice ini
    total_beli = Decimal(0)
    total_jual = Decimal(0)
    items = []

    for d in invoice.details:
        harga_jual = Decimal(str(d.harga_jual or 0))
        harga_beli_aktual = Decimal(str(d.harga_beli or 0))
        qty = Decimal(str(d.qty or 0))
        
        subtotal_jual = qty * harga_jual
        subtotal_beli = qty * harga_beli_aktual

        margin_nominal = subtotal_jual - subtotal_beli
        margin_pct = (
            round(float(margin_nominal) / float(subtotal_beli) * 100, 2)
            if subtotal_beli > 0 else 0
        )
        total_beli += subtotal_beli
        total_jual += subtotal_jual
        items.append({
            "nama_item": d.nama_item,
            "qty": float(d.qty),
            "qty_po": float(d.qty_po) if d.qty_po is not None else None,
            "qty_realisasi": float(d.qty_realisasi) if d.qty_realisasi is not None else None,
            "satuan": d.satuan,
            "harga_beli": float(harga_beli_aktual),
            "harga_jual": float(harga_jual),
            "subtotal_beli": float(subtotal_beli),
            "subtotal_jual": float(subtotal_jual),
            "margin_nominal": float(margin_nominal),
            "margin_persen": margin_pct,
        })

    total_margin = total_jual - total_beli
    margin_pct_total = (
        round(float(total_margin) / float(total_beli) * 100, 2)
        if total_beli > 0 else 0
    )

    return {
        "invoice_id": invoice_id,
        "nomor_invoice": invoice.nomor_invoice,
        "dapur": invoice.dapur.nama if invoice.dapur else "-",
        "tanggal_invoice": str(invoice.tanggal_invoice),
        "items": items,
        "total_harga_beli": float(total_beli),
        "total_harga_jual": float(total_jual),
        "total_margin_nominal": float(total_margin),
        "margin_persen_total": margin_pct_total,
    }


@router.delete('/details/{detail_id}')
def delete_invoice_detail(
    detail_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    detail = db.query(models.InvoiceDetail).filter(models.InvoiceDetail.id == detail_id).first()
    if not detail:
        raise HTTPException(status_code=404, detail="Item invoice tidak ditemukan")
    invoice = db.query(models.Invoice).filter(models.Invoice.id == detail.invoice_id).first()
    if invoice.status == models.InvoiceStatus.paid:
        raise HTTPException(status_code=400, detail="Item pada invoice yang sudah lunas tidak dapat dihapus")

    db.delete(detail)
    db.flush()

    new_total = db.query(func.coalesce(func.sum(models.InvoiceDetail.subtotal), 0)).filter(models.InvoiceDetail.invoice_id == invoice.id).scalar()
    invoice.subtotal = new_total
    invoice.total = new_total
    if invoice.realisasi_id:
        realisasi = db.query(models.PORealisasi).filter(
            models.PORealisasi.id == invoice.realisasi_id
        ).first()
        if realisasi:
            _generate_and_save_pdf_realisasi(invoice, realisasi, db)
        else:
            _generate_and_save_pdf(invoice, db)
    else:
        _generate_and_save_pdf(invoice, db)
    db.commit()
    return {"message": "Item berhasil dihapus", "new_total": float(new_total)}


@router.delete("/{invoice_id}")
def delete_invoice(
    invoice_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance,
        models.UserRole.admin_koperasi,
    )),
):
    """Hapus invoice unpaid tanpa menghapus PO sumbernya."""
    invoice = db.query(models.Invoice).filter(models.Invoice.id == invoice_id).first()
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice tidak ditemukan")

    if invoice.status == models.InvoiceStatus.paid or invoice.paid_at:
        raise HTTPException(status_code=400, detail="Invoice yang sudah lunas tidak bisa dihapus")

    if invoice.pdf_path:
        try:
            if os.path.exists(invoice.pdf_path):
                os.remove(invoice.pdf_path)
        except OSError:
            pass

    db.delete(invoice)
    db.commit()

    return {"message": "Invoice berhasil dihapus"}
