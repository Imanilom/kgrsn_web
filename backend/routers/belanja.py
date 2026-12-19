"""
Transaksi Belanja router.
Mencatat pembelian aktual bahan baku, mencocokkan ke PO yang ada,
dan mengalokasikan qty ke masing-masing PO detail.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session, joinedload, selectinload
from sqlalchemy import case, func, and_, or_
from sqlalchemy.exc import ProgrammingError, OperationalError
from typing import Optional, List
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json
import re
from difflib import SequenceMatcher
import models, schemas, auth
from database import get_db
from services.excel_importer import normalize_nama
from services.laporan_keuangan import (
    LATE_NOTE_WARNING_DAYS,
    actual_purchase_filter,
    _purchase_options,
    actual_purchase_total_for_transactions,
)
from services.supplier_service import get_or_create_supplier

router = APIRouter()


# ─── Helpers ──────────────────────────────────────────────────────────────────

def _supplier_id(value) -> Optional[int]:
    if not value:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="ID supplier tidak valid.") from None


def _nomor_transaksi(db: Session) -> str:
    today = date.today()
    max_id = db.query(func.max(models.TransaksiBelanja.id)).scalar() or 0
    return f"BLJ/{today.year}/{today.month:02d}/{(max_id + 1):04d}"


def _nomor_hutang(db: Session) -> str:
    today = date.today()
    max_id = db.query(func.max(models.HutangSupplier.id)).scalar() or 0
    return f"HT/{today.year}/{today.month:02d}/{(max_id + 1):04d}"


def _current_month_date_range(today: Optional[date] = None) -> tuple[date, date]:
    today = today or date.today()
    start = today.replace(day=1)
    next_month = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    return start, next_month - timedelta(days=1)


def _qty_terbeli(db: Session, po_detail_id: int) -> Decimal:
    """Hitung total qty yang sudah dialokasikan ke po_detail ini dari semua belanja."""
    result = db.query(func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)).filter(
        models.BelanjaPOAlokasi.po_detail_id == po_detail_id,
        models.BelanjaPOAlokasi.status != "superseded",
    ).scalar()
    return Decimal(str(result))


def _validate_belanja_allocations(
    db: Session,
    details: list[dict],
    transaksi_id: Optional[int] = None,
) -> dict[int, models.PODetail]:
    allocation_totals: dict[int, Decimal] = {}
    allocation_po_ids: dict[int, int] = {}
    allocation_item_ids: dict[int, int] = {}
    po_detail_ids = set()
    extra_po_ids = set()

    for detail in details:
        try:
            qty_beli = Decimal(str(detail["qty_beli"]))
            harga_satuan = Decimal(str(detail.get("harga_satuan", 0)))
        except (KeyError, TypeError, ValueError, InvalidOperation):
            raise HTTPException(status_code=422, detail="Qty dan harga item belanja harus berupa angka yang valid.") from None
        if qty_beli <= 0:
            raise HTTPException(status_code=400, detail="Qty beli harus lebih besar dari 0.")
        if harga_satuan < 0:
            raise HTTPException(status_code=400, detail="Harga satuan tidak boleh negatif.")

        row_allocated = Decimal(0)
        for allocation in detail.get("alokasi", []):
            try:
                qty = Decimal(str(allocation["qty_alokasi"]))
                po_id = int(allocation["po_id"])
                item_id = int(detail["item_id"]) if detail.get("item_id") else None
            except (KeyError, TypeError, ValueError, InvalidOperation):
                raise HTTPException(status_code=422, detail="Alokasi harus berisi ID PO dan qty yang valid.") from None
            if qty <= 0:
                raise HTTPException(status_code=400, detail="Qty alokasi PO harus lebih besar dari 0.")

            raw_po_detail_id = allocation.get("po_detail_id")
            if raw_po_detail_id in (None, "") or allocation.get("tambahan"):
                extra_po_ids.add(po_id)
                row_allocated += qty
                continue
            try:
                po_detail_id = int(raw_po_detail_id)
            except (TypeError, ValueError):
                raise HTTPException(status_code=422, detail="ID detail PO tidak valid.") from None

            if po_detail_id in allocation_po_ids and allocation_po_ids[po_detail_id] != po_id:
                raise HTTPException(status_code=400, detail="Detail PO yang sama tidak boleh merujuk ke PO berbeda.")
            allocation_po_ids[po_detail_id] = po_id
            if item_id:
                previous_item_id = allocation_item_ids.get(po_detail_id)
                if previous_item_id and previous_item_id != item_id:
                    raise HTTPException(status_code=400, detail="Item belanja tidak sesuai dengan item pada detail PO.")
                allocation_item_ids[po_detail_id] = item_id
            allocation_totals[po_detail_id] = allocation_totals.get(po_detail_id, Decimal(0)) + qty
            row_allocated += qty
            po_detail_ids.add(po_detail_id)

        if row_allocated > qty_beli:
            raise HTTPException(
                status_code=400,
                detail=f"Total alokasi ({row_allocated}) melebihi qty beli ({qty_beli}) untuk {detail.get('nama_item', 'item')}.",
            )
        if row_allocated > 0 and row_allocated != qty_beli:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Seluruh qty belanja ({qty_beli}) untuk {detail.get('nama_item', 'item')} "
                    "harus dialokasikan ke baris PO."
                ),
            )

    referenced_po_ids = set(allocation_po_ids.values()) | extra_po_ids
    if referenced_po_ids:
        referenced_pos = db.query(models.PurchaseOrder).filter(
            models.PurchaseOrder.id.in_(referenced_po_ids)
        ).all()
        if len(referenced_pos) != len(referenced_po_ids):
            raise HTTPException(status_code=404, detail="Satu atau lebih PO tidak ditemukan.")
        if any(po.status == models.POStatus.cancelled for po in referenced_pos):
            raise HTTPException(status_code=400, detail="Belanja tidak dapat dialokasikan ke PO yang dibatalkan.")

    if not po_detail_ids:
        return {}

    po_details = (
        db.query(models.PODetail)
        .filter(models.PODetail.id.in_(po_detail_ids))
        .with_for_update()
        .all()
    )
    po_details_by_id = {po_detail.id: po_detail for po_detail in po_details}
    if len(po_details_by_id) != len(po_detail_ids):
        raise HTTPException(status_code=404, detail="Satu atau lebih detail PO tidak ditemukan.")

    allocated_query = db.query(
        models.BelanjaPOAlokasi.po_detail_id,
        func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0),
    ).join(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).filter(
        models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids),
        models.BelanjaPOAlokasi.status != "superseded",
        or_(
            models.TransaksiBelanja.auto_po_id.is_(None),
            models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
        ),
    )
    all_allocations = {
        po_detail_id: Decimal(str(qty or 0))
        for po_detail_id, qty in allocated_query.group_by(models.BelanjaPOAlokasi.po_detail_id).all()
    }
    own_allocations = {}
    if transaksi_id is not None:
        own_allocations = {
            po_detail_id: Decimal(str(qty or 0))
            for po_detail_id, qty in db.query(
                models.BelanjaPOAlokasi.po_detail_id,
                func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0),
            )
            .join(models.TransaksiBelanjDetail)
            .join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            )
            .filter(
                models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids),
                models.BelanjaPOAlokasi.status != "superseded",
                models.TransaksiBelanjDetail.transaksi_id == transaksi_id,
                or_(
                    models.TransaksiBelanja.auto_po_id.is_(None),
                    models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
                ),
            )
            .group_by(models.BelanjaPOAlokasi.po_detail_id)
            .all()
        }

    for po_detail_id, qty in allocation_totals.items():
        po_detail = po_details_by_id[po_detail_id]
        if po_detail.po_id != allocation_po_ids[po_detail_id]:
            raise HTTPException(status_code=400, detail="PO tidak sesuai dengan detail PO yang dipilih.")
        expected_item_id = allocation_item_ids.get(po_detail_id)
        if expected_item_id and po_detail.item_id and expected_item_id != po_detail.item_id:
            raise HTTPException(status_code=400, detail="Item belanja tidak sesuai dengan item pada detail PO.")

        existing_qty = all_allocations.get(po_detail_id, Decimal(0)) - own_allocations.get(po_detail_id, Decimal(0))
        sisa = Decimal(str(po_detail.qty or 0)) - existing_qty
        if qty > sisa:
            raise HTTPException(
                status_code=400,
                detail=f"Alokasi melebihi sisa PO untuk {po_detail.nama_item_raw or 'item'}: sisa {max(sisa, Decimal(0))}, diminta {qty}.",
            )

    return po_details_by_id


def _create_po_allocation(db: Session, detail, allocation: dict, harga: Decimal) -> None:
    qty = Decimal(str(allocation["qty_alokasi"]))
    if allocation.get("tambahan") or allocation.get("po_detail_id") in (None, ""):
        db.add(models.BelanjaPOTambahan(
            detail_id=detail.id,
            po_id=int(allocation["po_id"]),
            qty_alokasi=qty,
            harga_satuan=harga,
            subtotal=qty * harga,
        ))
        return

    db.add(models.BelanjaPOAlokasi(
        detail_id=detail.id,
        po_id=int(allocation["po_id"]),
        po_detail_id=int(allocation["po_detail_id"]),
        qty_alokasi=qty,
        harga_satuan=harga,
        subtotal=qty * harga,
    ))


def sync_po_and_invoice_from_belanja(
    db: Session,
    po_ids: Optional[List[int]] = None,
    current_user_id: Optional[int] = None,
    include_estimates: bool = False,
):
    """
    Sinkronisasi harga beli aktual dan harga jual dari BelanjaPOAlokasi ke:
    1. PODetail (harga_satuan, harga_jual, subtotal)
    2. PurchaseOrder (total_nilai)
    3. MasterHarga (update/insert harga aktif sesuai nota)
    4. Invoice & InvoiceDetail (harga_beli, harga_jual, subtotal, invoice.total)
    5. PORealisasi & PORealisasiDetail (jika ada)
    """
    from routers.config import get_margin_persen
    from services.price_service import hitung_harga_jual
    from services.po_invoice_sync import (
        recalculate_invoice_total,
        sync_invoice_detail_from_po,
    )

    if po_ids is None:
        po_ids = [r[0] for r in db.query(models.BelanjaPOAlokasi.po_id).distinct().all()]

    if not po_ids:
        return 0

    default_margin = get_margin_persen(db)
    synced_po_count = 0

    po_ids = list(set(po_ids))

    # PRELOAD ALL DATA TO AVOID N+1 QUERIES
    pos = db.query(models.PurchaseOrder).options(
        selectinload(models.PurchaseOrder.details)
    ).filter(models.PurchaseOrder.id.in_(po_ids)).all()

    if not pos:
        return 0

    allocation_query = db.query(models.BelanjaPOAlokasi).join(
        models.TransaksiBelanjDetail,
        models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
    ).filter(
        models.BelanjaPOAlokasi.po_id.in_(po_ids),
        models.BelanjaPOAlokasi.status != "superseded",
    )
    if include_estimates:
        allocation_query = allocation_query.filter(
            or_(
                actual_purchase_filter(),
                and_(
                    models.TransaksiBelanja.auto_po_id.in_(po_ids),
                    models.TransaksiBelanja.receipt_confirmed_at.is_(None),
                ),
            )
        )
    else:
        allocation_query = allocation_query.filter(actual_purchase_filter())
    all_aloks = allocation_query.all()
    aloks_by_po_detail = {}
    for a in all_aloks:
        aloks_by_po_detail.setdefault(a.po_detail_id, []).append(a)

    item_ids = {d.item_id for po in pos for d in po.details if d.item_id}
    current_hargas = {}
    if item_ids:
        hargas = db.query(models.MasterHarga).filter(
            models.MasterHarga.item_id.in_(item_ids),
            models.MasterHarga.berlaku_sampai.is_(None)
        ).all()
        for h in hargas:
            current_hargas[h.item_id] = h

    invoices = db.query(models.Invoice).options(
        selectinload(models.Invoice.details)
    ).filter(
        models.Invoice.po_id.in_(po_ids),
        models.Invoice.status != models.InvoiceStatus.cancelled
    ).all()
    invoices_by_po = {}
    for inv in invoices:
        invoices_by_po.setdefault(inv.po_id, []).append(inv)

    realisasis = db.query(models.PORealisasi).options(
        selectinload(models.PORealisasi.details),
        selectinload(models.PORealisasi.invoices).selectinload(models.Invoice.details)
    ).filter(
        models.PORealisasi.po_id.in_(po_ids)
    ).all()
    realisasis_by_po = {}
    for rel in realisasis:
        realisasis_by_po.setdefault(rel.po_id, []).append(rel)

    for po in pos:
        for d in po.details:
            aloks = aloks_by_po_detail.get(d.id, [])
            if aloks:
                tot_qty = sum(Decimal(str(a.qty_alokasi or 0)) for a in aloks)
                tot_sub = sum(Decimal(str(a.subtotal or 0)) for a in aloks)
                harga_beli = (tot_sub / tot_qty).quantize(Decimal("0.01")) if tot_qty > 0 else Decimal(str(aloks[-1].harga_satuan or 0))

                # Harga beli diperbarui sesuai nota aktual dari belanja
                d.harga_satuan = harga_beli

                # Harga jual ditentukan secara manual per produk, TIDAK dikalkulasi otomatis
                if not d.harga_jual or d.harga_jual <= 0:
                    if d.item_id:
                        h_rec = current_hargas.get(d.item_id)
                        if h_rec and h_rec.harga_jual and h_rec.harga_jual > 0:
                            d.harga_jual = h_rec.harga_jual
                        else:
                            d.harga_jual = harga_beli
                    else:
                        d.harga_jual = harga_beli

                d.subtotal = Decimal(str(d.qty or 0)) * harga_beli

                # Update harga beli di MasterHarga aktif tanpa mengubah harga jual manual
                if d.item_id and harga_beli > 0:
                    current_harga = current_hargas.get(d.item_id)
                    if current_harga:
                        if current_harga.harga_beli != harga_beli:
                            current_harga.harga_beli = harga_beli
                    else:
                        new_h = models.MasterHarga(
                            item_id=d.item_id,
                            harga_beli=harga_beli,
                            harga_jual=d.harga_jual,
                            margin_persen=Decimal("0.0"),
                            berlaku_dari=date.today(),
                            updated_by=current_user_id
                        )
                        db.add(new_h)
                        current_hargas[d.item_id] = new_h

        # total_nilai PO = total harga JUAL (yang ditagihkan ke dapur), bukan harga beli
        po.total_nilai = sum(Decimal(str(x.qty or 0)) * Decimal(str(x.harga_jual or x.harga_satuan or 0)) for x in po.details)
        synced_po_count += 1

        # Sinkronkan Invoices yang terhubung ke PO
        invs_for_po = invoices_by_po.get(po.id, [])
        for inv in invs_for_po:
            if inv.status in (models.InvoiceStatus.paid, models.InvoiceStatus.cancelled):
                continue

            inv_changed = False
            for inv_d in inv.details:
                matching_d = next((x for x in po.details if x.id == inv_d.po_detail_id), None)
                if matching_d:
                    old_values = (
                        inv_d.nama_item,
                        inv_d.qty,
                        inv_d.qty_po,
                        inv_d.satuan,
                        inv_d.harga_beli,
                        inv_d.harga_jual,
                        inv_d.subtotal,
                    )
                    sync_invoice_detail_from_po(inv_d, matching_d)
                    new_values = (
                        inv_d.nama_item,
                        inv_d.qty,
                        inv_d.qty_po,
                        inv_d.satuan,
                        inv_d.harga_beli,
                        inv_d.harga_jual,
                        inv_d.subtotal,
                    )
                    inv_changed = inv_changed or old_values != new_values

            if inv_changed:
                recalculate_invoice_total(db, inv)
                from routers.invoice import _generate_and_save_pdf
                _generate_and_save_pdf(inv, db)

        # Sinkronkan PORealisasi
        rels_for_po = realisasis_by_po.get(po.id, [])
        for rel in rels_for_po:
            rel_changed = False
            for rel_d in rel.details:
                matching_d = next((x for x in po.details if x.id == rel_d.po_detail_id), None)
                if matching_d:
                    if rel_d.harga_satuan != matching_d.harga_satuan or rel_d.harga_jual != matching_d.harga_jual:
                        rel_d.harga_satuan = matching_d.harga_satuan
                        rel_d.harga_jual = matching_d.harga_jual
                        rel_d.subtotal = Decimal(str(rel_d.qty_realisasi or 0)) * matching_d.harga_satuan
                        rel_d.subtotal_jual = Decimal(str(rel_d.qty_realisasi or 0)) * matching_d.harga_jual
                        rel_changed = True
            if rel_changed:
                rel.total_nilai = sum(Decimal(str(x.subtotal or 0)) for x in rel.details)
                rel.total_nilai_jual = sum(Decimal(str(x.subtotal_jual or 0)) for x in rel.details)
                for rel_inv in rel.invoices:
                    # Invoice realisasi yang sudah lunas atau sudah resmi terbit TIDAK boleh diubah
                    if rel_inv.status == models.InvoiceStatus.paid or not rel_inv.is_draft:
                        continue
                    if rel_inv.status != models.InvoiceStatus.cancelled:
                        for inv_d in rel_inv.details:
                            matching_d = next((x for x in po.details if x.id == inv_d.po_detail_id), None)
                            if matching_d:
                                inv_d.harga_beli = matching_d.harga_satuan
                                inv_d.harga_jual = matching_d.harga_jual
                                inv_d.subtotal = Decimal(str(inv_d.qty or 0)) * matching_d.harga_jual
                        rel_inv.subtotal = sum(Decimal(str(x.subtotal or 0)) for x in rel_inv.details)
                        rel_inv.total = rel_inv.subtotal
                        from routers.invoice import _generate_and_save_pdf_realisasi
                        try:
                            _generate_and_save_pdf_realisasi(rel_inv, rel, db)
                        except Exception as e:
                            print(f"Error regenerasi PDF realisasi invoice {rel_inv.id}: {e}")

    db.flush()
    return synced_po_count


def _cari_po_untuk_item(
    db: Session,
    item_id: int = None,
    tanggal: date = None,
    dapur_id: int = None,
    nama_raw: str = None,
    jenis_po: models.JenisPO = None,
) -> list:
    """
    Cari semua PO approved/delivered/draft yang memiliki item ini,
    beserta sisa qty yang belum terbeli.

    Pencarian dilakukan dengan dua jalur:
    1. Lewat item_id (jika sudah di-mapping ke MasterItem)
    2. Lewat nama_item_raw di PODetail (untuk item yang belum di-mapping)

    Urutkan mengutamakan PO dengan tanggal_po yang belum terlewat (>= tanggal belanja/hari ini).
    """
    from sqlalchemy import or_
    ref_date = tanggal or date.today()

    base_filter = models.PurchaseOrder.status.in_([
        models.POStatus.approved,
        models.POStatus.delivered,
        models.POStatus.invoiced,  # Sudah ada invoice di-generate
        models.POStatus.draft,
    ])

    # Bangun filter item: cocokkan lewat item_id DAN/ATAU nama_item_raw
    item_conditions = []
    if item_id:
        item_conditions.append(models.PODetail.item_id == item_id)
    if nama_raw:
        item_conditions.append(
            func.lower(models.PODetail.nama_item_raw).contains(nama_raw.strip().lower())
        )

    if not item_conditions:
        return []

    query = (
        db.query(models.PODetail)
        .join(models.PurchaseOrder)
        .options(
            joinedload(models.PODetail.po).joinedload(models.PurchaseOrder.dapur),
            joinedload(models.PODetail.item),
        )
        .filter(base_filter)
        .filter(or_(*item_conditions))
    )

    if dapur_id:
        query = query.filter(models.PurchaseOrder.dapur_id == dapur_id)
    if jenis_po:
        query = query.filter(models.PurchaseOrder.jenis_po == jenis_po)

    po_details = query.all()

    # Deduplikasi: jika item_id dan nama_raw keduanya cocok, bisa muncul dua kali
    seen_pd_ids = set()
    unique_po_details = []
    for pd in po_details:
        if pd.id not in seen_pd_ids:
            seen_pd_ids.add(pd.id)
            unique_po_details.append(pd)
    po_details = unique_po_details

    po_detail_ids = [pd.id for pd in po_details]
    terbeli_map = {}
    if po_detail_ids:
        terbeli_agg = db.query(
            models.BelanjaPOAlokasi.po_detail_id,
            func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
        ).filter(
            models.BelanjaPOAlokasi.po_detail_id.in_(po_detail_ids),
            models.BelanjaPOAlokasi.status != "superseded",
        ).group_by(
            models.BelanjaPOAlokasi.po_detail_id
        ).all()
        for pid, total_alok in terbeli_agg:
            terbeli_map[pid] = Decimal(str(total_alok))

    results = []
    for pd in po_details:
        qty_terbeli = terbeli_map.get(pd.id, Decimal(0))
        qty_sisa = Decimal(str(pd.qty)) - qty_terbeli
        # Tetap tampilkan meski qty_sisa = 0 agar user tahu, tapi beri tanda
        # Sembunyikan hanya jika qty_sisa sangat negatif (kelebihan alokasi ekstrem)
        if qty_sisa < Decimal("-0.001"):
            continue

        po_date = pd.po.tanggal_po
        is_belum_terlewat = (po_date >= ref_date) if po_date else False

        results.append({
            "po_detail_id": pd.id,
            "po_id": pd.po_id,
            "nomor_po": pd.po.nomor_po,
            "jenis_po": pd.po.jenis_po.value if pd.po.jenis_po else models.JenisPO.bahan_baku.value,
            "tanggal_po": str(pd.po.tanggal_po),
            "is_belum_terlewat": is_belum_terlewat,
            "dapur": pd.po.dapur.nama if pd.po.dapur else "-",
            "dapur_id": pd.po.dapur_id,
            "item_id": pd.item_id,
            "nama_item": pd.nama_item_raw or (pd.item.nama_item if pd.item else "-"),
            "satuan": pd.satuan,
            "qty_po": float(pd.qty),
            "harga_satuan_po": float(pd.harga_satuan),
            "qty_terbeli": float(qty_terbeli),
            "qty_sisa": float(max(qty_sisa, Decimal(0))),
        })

    # Utamakan yang belum terlewat (is_belum_terlewat = True), lalu tanggal_po asc
    results.sort(key=lambda x: (not x["is_belum_terlewat"], x["tanggal_po"]))
    return results


# ─── Endpoints ────────────────────────────────────────────────────────────────

@router.get("/summary-harian")
def belanja_summary_harian(
    dari: Optional[str] = None,
    sampai: Optional[str] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    """
    Aggregasi total belanja per hari — untuk tampilan SPPG harian.
    Meskipun status belum_lunas, tetap dihitung karena barang sudah dikirim.
    """
    from datetime import datetime
    dari_date = datetime.strptime(dari, "%Y-%m-%d").date() if dari else None
    sampai_date = datetime.strptime(sampai, "%Y-%m-%d").date() if sampai else None
    if not dari_date and not sampai_date:
        dari_date, sampai_date = _current_month_date_range()

    q = db.query(models.TransaksiBelanja).options(joinedload(models.TransaksiBelanja.supplier))
    if dari_date:
        q = q.filter(models.TransaksiBelanja.tanggal_belanja >= dari_date)
    if sampai_date:
        q = q.filter(models.TransaksiBelanja.tanggal_belanja <= sampai_date)
    q = q.filter(or_(
        models.TransaksiBelanja.auto_po_id.is_(None),
        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
    ))
    transaksi_list = q.order_by(models.TransaksiBelanja.tanggal_belanja.desc()).all()

    # Group by tanggal
    per_hari = {}
    for t in transaksi_list:
        tgl = str(t.tanggal_belanja)
        if tgl not in per_hari:
            per_hari[tgl] = {"tanggal": t.tanggal_belanja, "total": Decimal(0), "jumlah_transaksi": 0, "supplier_list": []}
        per_hari[tgl]["total"] += Decimal(str(t.total or 0))
        per_hari[tgl]["jumlah_transaksi"] += 1
        supplier_name = t.supplier.nama if t.supplier else (t.supplier_nama or "—")
        if supplier_name and supplier_name not in per_hari[tgl]["supplier_list"]:
            per_hari[tgl]["supplier_list"].append(supplier_name)

    result = sorted(per_hari.values(), key=lambda x: x["tanggal"], reverse=True)
    return [
        {
            "tanggal": str(r["tanggal"]),
            "total": float(r["total"]),
            "jumlah_transaksi": r["jumlah_transaksi"],
            "supplier_list": r["supplier_list"],
        }
        for r in result
    ]




DATE_IN_NAME_RE = re.compile(
    r"\b(?:\d{1,2}\s+(?:januari|februari|maret|april|mei|juni|juli|agustus|september|oktober|november|desember)"
    r"(?:\s+\d{4})?|\d{4}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)
UNIT_ALIASES = {
    "l": "liter",
    "ltr": "liter",
    "litre": "liter",
    "liter": "liter",
    "kg": "kg",
    "kilo": "kg",
    "kilogram": "kg",
    "kilograms": "kg",
    "pcs": "pcs",
    "pc": "pcs",
    "buah": "pcs",
    "dus": "dus",
    "box": "box",
    "pack": "pack",
}


def normalize_week_item_name(value: str) -> str:
    """Normalize item names for weekly purchase-versus-invoice grouping."""
    if not value:
        return ""
    normalized = str(value).strip().casefold()
    normalized = DATE_IN_NAME_RE.sub(" ", normalized)
    normalized = re.sub(r"\btambahan\b", " ", normalized)
    normalized = re.sub(r"[^\w\s]", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalize_nama(normalized)


def normalize_week_item_unit(value: str) -> str:
    unit = str(value or "").strip().casefold()
    unit = re.sub(r"[^\w]+", "", unit)
    return UNIT_ALIASES.get(unit, unit)


def rounded_rupiah(value: Decimal) -> int:
    if value is None:
        return 0
    return int(value.quantize(Decimal("1")))


def week_start_sunday(value: date) -> date:
    return value - timedelta(days=(value.weekday() + 1) % 7)


def item_similarity(left: str, right: str) -> float:
    left = normalize_week_item_name(left)
    right = normalize_week_item_name(right)
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    return SequenceMatcher(None, left, right).ratio()


def classify_weekly_difference(
    *,
    actual: Decimal,
    invoice: Decimal,
    actual_qty: Decimal,
    invoice_qty: Decimal,
    rounding_limit: int = 1000,
    pair_net_zero: bool = False,
) -> str:
    difference = Decimal(rounded_rupiah(actual - invoice))
    if pair_net_zero:
        return "nama_satuan_beda"
    if actual == 0 and invoice > 0:
        return "belanja_belum_masuk"
    if invoice == 0 and actual > 0:
        return "tidak_ada_di_invoice"
    if abs(difference) <= rounding_limit:
        return "pembulatan"
    if actual_qty != 0 and invoice_qty != 0:
        if abs(actual_qty - invoice_qty) > Decimal("0.001"):
            return "qty_beda"
    actual_unit = actual / actual_qty if actual_qty != 0 else Decimal(0)
    invoice_unit = invoice / invoice_qty if invoice_qty != 0 else Decimal(0)
    if abs(actual_unit - invoice_unit) > Decimal("1"):
        return "harga_beda"
    return "qty_beda"


def find_weekly_pair_groups(rows: list, tolerance: int = 1) -> list:
    """Return opposite-signed, similarly named or equally valued rows grouped together."""
    available = list(rows)
    used = set()
    groups = []
    group_number = 0
    for left_index, left in enumerate(available):
        if left_index in used:
            continue
        left_difference = rounded_rupiah(Decimal(str(left["belanja_aktual"])) - Decimal(str(left["modal_invoice"])))
        if left_difference == 0:
            continue
        candidates = []
        for right_index, right in enumerate(available):
            if right_index <= left_index or right_index in used:
                continue
            if (
                left.get("minggu_mulai") != right.get("minggu_mulai")
                or (
                    set(left.get("dapur_ids", []))
                    and set(right.get("dapur_ids", []))
                    and set(left.get("dapur_ids", [])) != set(right.get("dapur_ids", []))
                )
            ):
                continue
            right_difference = rounded_rupiah(Decimal(str(right["belanja_aktual"])) - Decimal(str(right["modal_invoice"])))
            if left_difference * right_difference >= 0:
                continue
            if abs(abs(left_difference) - abs(right_difference)) > tolerance:
                continue
            left_name = normalize_week_item_name(left["nama_item"])
            right_name = normalize_week_item_name(right["nama_item"])
            left_unit = normalize_week_item_unit(left["satuan"])
            right_unit = normalize_week_item_unit(right["satuan"])
            similarity = item_similarity(left_name, right_name)
            same_token = bool(set(left_name.split()) & set(right_name.split()))
            if (
                left_name == right_name
                or left_unit != right_unit
                or similarity >= 0.55
                or (same_token and similarity >= 0.35)
            ):
                confidence = 0.98 if abs(abs(left_difference) - abs(right_difference)) <= tolerance and similarity >= 0.55 else 0.72
                confidence = max(confidence, min(0.99, similarity))
                candidates.append((confidence, right_index, right))
        if not candidates:
            continue
        _, right_index, right = max(candidates, key=lambda candidate: candidate[0])
        used.add(left_index)
        used.add(right_index)
        group_number += 1
        pair_rows = [left, right]
        netto = sum(
            rounded_rupiah(Decimal(str(row["belanja_aktual"])) - Decimal(str(row["modal_invoice"])))
            for row in pair_rows
        )
        groups.append({
            "group_id": f"pair-{group_number}",
            "baris": pair_rows,
            "selisih_netto": netto,
            "alasan": "nama/satuan beda",
            "confidence": round(max(
                item_similarity(left["nama_item"], right["nama_item"]),
                0.98 if netto == 0 else 0.72,
            ), 2),
        })
    return groups


def _week_add_source(
    item: dict,
    source_type: str,
    source_id: int,
    label: str,
    metadata: Optional[dict] = None,
) -> None:
    if not source_id:
        return
    source = item[source_type].get(source_id, {"id": source_id, "label": label})
    source["label"] = label
    for key, value in (metadata or {}).items():
        if value:
            source[key] = value
    item[source_type][source_id] = source


@router.get("/ringkasan-mingguan")
def belanja_ringkasan_mingguan(
    tanggal_dari: date,
    tanggal_sampai: date,
    dapur_id: Optional[int] = None,
    dapur_ids: Optional[str] = None,
    hanya_selisih: bool = True,
    penyebab: Optional[str] = None,
    q: Optional[str] = None,
    min_abs: int = 0,
    sort: str = "selisih_desc",
    group_pairs: bool = True,
    status_review: Optional[str] = None,
    pembulatan_limit: int = 1000,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.get_current_user),
):
    if tanggal_dari > tanggal_sampai:
        raise HTTPException(status_code=400, detail="Tanggal mulai tidak boleh setelah tanggal akhir")

    selected_dapur_ids = []
    if dapur_ids:
        try:
            selected_dapur_ids = list(dict.fromkeys(
                int(value) for value in dapur_ids.split(",") if value.strip()
            ))
        except ValueError:
            raise HTTPException(status_code=422, detail="dapur_ids harus berupa daftar ID dipisahkan koma.") from None
    elif dapur_id:
        selected_dapur_ids = [dapur_id]

    current_role = getattr(_, "role", None)
    current_dapur_id = getattr(_, "dapur_id", None)
    if current_role in (models.UserRole.akuntan, models.UserRole.operator):
        if not current_dapur_id:
            raise HTTPException(status_code=403, detail="Akun belum ditautkan ke dapur")
        if selected_dapur_ids and current_dapur_id not in selected_dapur_ids:
            raise HTTPException(status_code=403, detail="Akses dapur ditolak")
        selected_dapur_ids = [current_dapur_id]

    transactions = (
        db.query(models.TransaksiBelanja)
        .options(
            joinedload(models.TransaksiBelanja.supplier),
            joinedload(models.TransaksiBelanja.auto_po).joinedload(models.PurchaseOrder.dapur),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.item),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi)
            .joinedload(models.BelanjaPOAlokasi.po)
            .joinedload(models.PurchaseOrder.dapur),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi_tambahan)
            .joinedload(models.BelanjaPOTambahan.po)
            .joinedload(models.PurchaseOrder.dapur),
        )
        .filter(
            models.TransaksiBelanja.tanggal_belanja >= tanggal_dari,
            models.TransaksiBelanja.tanggal_belanja <= tanggal_sampai,
            actual_purchase_filter(),
        )
        .order_by(models.TransaksiBelanja.tanggal_belanja)
        .all()
    )

    invoice_details = (
        db.query(models.InvoiceDetail)
        .join(models.Invoice)
        .options(
            joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.dapur),
            joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.po),
            joinedload(models.InvoiceDetail.po_detail).joinedload(models.PODetail.item),
            joinedload(models.InvoiceDetail.supplier),
        )
        .filter(
            models.Invoice.tanggal_invoice >= tanggal_dari,
            models.Invoice.tanggal_invoice <= tanggal_sampai,
            models.Invoice.is_draft == False,
            models.Invoice.status != models.InvoiceStatus.cancelled,
        )
    )
    if selected_dapur_ids:
        invoice_details = invoice_details.filter(
            or_(
                models.Invoice.dapur_id.in_(selected_dapur_ids),
                models.Invoice.po_id.in_(
                    db.query(models.PurchaseOrder.id).filter(
                        models.PurchaseOrder.dapur_id.in_(selected_dapur_ids)
                    )
                ),
            )
        )
    invoice_details = invoice_details.all()

    weeks = {}
    items = {}
    total_actual = Decimal(0)
    total_invoice = Decimal(0)

    def ensure_week(value: date) -> dict:
        start = week_start_sunday(value)
        if start not in weeks:
            weeks[start] = {
                "tanggal_mulai": start,
                "tanggal_selesai": start + timedelta(days=6),
                "belanja_aktual": Decimal(0),
                "modal_invoice": Decimal(0),
                "selisih_nyata": Decimal(0),
                "netto_nol": Decimal(0),
            }
        return weeks[start]

    def ensure_item(
        *,
        name: str,
        unit: str,
        item_id: Optional[int],
        dapur_ids_for_item: Optional[List[int]] = None,
        week_start: Optional[date] = None,
    ) -> dict:
        clean_name = normalize_week_item_name(name)
        clean_unit = normalize_week_item_unit(unit)
        display_name = str(name or "").strip() or "Item tidak diketahui"
        display_unit = str(unit or "").strip() or None
        week_key = str(week_start) if week_start else "all"
        dapur_key = ",".join(str(value) for value in sorted(set(dapur_ids_for_item or [])))
        key = (
            f"item:{item_id}:{clean_unit}:{week_key}:d{dapur_key}"
            if item_id
            else f"name:{clean_name}:{clean_unit}:{week_key}:d{dapur_key}"
        )
        if key not in items:
            items[key] = {
                "kunci_item": key,
                "item_id": item_id,
                "nama_item": display_name,
                "nama_normalized": clean_name,
                "satuan": display_unit,
                "satuan_normalized": clean_unit,
                "belanja_aktual": Decimal(0),
                "modal_invoice": Decimal(0),
                "qty_belanja": Decimal(0),
                "qty_invoice": Decimal(0),
                "belanja_count": 0,
                "invoice_count": 0,
                "po_count": set(),
                "dapur_ids": set(),
                "dapur_names": set(),
                "minggu_mulai": week_key,
                "invoice_sources": {},
                "po_sources": {},
                "belanja_sources": {},
            }
        item = items[key]
        for dapur_id_value in dapur_ids_for_item or []:
            if dapur_id_value:
                item["dapur_ids"].add(dapur_id_value)
        return item

    for transaction in transactions:
        transaction_dapurs = set()
        if transaction.auto_po and transaction.auto_po.dapur_id:
            transaction_dapurs.add(transaction.auto_po.dapur_id)
        source_dapurs = set()
        source_pos = set()
        if transaction.auto_po:
            source_pos.add(transaction.auto_po.nomor_po)
            if transaction.auto_po.dapur:
                source_dapurs.add(transaction.auto_po.dapur.nama)
        for detail in transaction.details:
            detail_subtotal = Decimal(str(detail.subtotal or 0))
            active_allocations = [
                allocation for allocation in detail.alokasi
                if allocation.status != "superseded"
            ]
            allocation_subtotal = sum(
                (Decimal(str(allocation.subtotal or 0)) for allocation in active_allocations),
                Decimal(0),
            )
            remainder = max(detail_subtotal - allocation_subtotal, Decimal(0))
            detail_dapur_ids = set()
            selected_subtotal = Decimal(0)
            for allocation in active_allocations:
                if allocation.po and allocation.po.dapur_id:
                    if not selected_dapur_ids or allocation.po.dapur_id in selected_dapur_ids:
                        detail_dapur_ids.add(allocation.po.dapur_id)
                        selected_subtotal += Decimal(str(allocation.subtotal or 0))
                        source_pos.add(allocation.po.nomor_po)
                        if allocation.po.dapur:
                            source_dapurs.add(allocation.po.dapur.nama)
            if transaction.auto_po and transaction.auto_po.dapur_id:
                if not selected_dapur_ids or transaction.auto_po.dapur_id in selected_dapur_ids:
                    detail_dapur_ids.add(transaction.auto_po.dapur_id)
                    if remainder:
                        selected_subtotal += remainder
            if not detail_dapur_ids and not selected_dapur_ids:
                detail_dapur_ids = transaction_dapurs
                selected_subtotal = detail_subtotal
            if not detail_dapur_ids and not selected_subtotal:
                detail_dapur_ids = set()
                selected_subtotal = detail_subtotal if not selected_dapur_ids else Decimal(0)
            if selected_subtotal <= 0:
                continue

            item = ensure_item(
                name=detail.nama_item,
                unit=detail.satuan,
                item_id=detail.item_id,
                dapur_ids_for_item=detail_dapur_ids,
                week_start=week_start_sunday(transaction.tanggal_belanja),
            )
            item["belanja_aktual"] += selected_subtotal
            item["qty_belanja"] += Decimal(str(detail.qty_beli or 0))
            item["belanja_count"] += 1
            item["dapur_names"].update(source_dapurs)
            for allocation in active_allocations:
                if allocation.po_id:
                    item["po_count"].add(allocation.po_id)
            if transaction.auto_po_id:
                item["po_count"].add(transaction.auto_po_id)
            ensure_week(transaction.tanggal_belanja)["belanja_aktual"] += selected_subtotal
            _week_add_source(
                item,
                "belanja_sources",
                transaction.id,
                transaction.nomor_transaksi,
                {
                    "tanggal": str(transaction.tanggal_belanja),
                    "supplier": transaction.supplier.nama if transaction.supplier else transaction.supplier_nama,
                    "dapur": ", ".join(sorted(source_dapurs)),
                    "po": ", ".join(sorted(source_pos)),
                    "qty": float(detail.qty_beli or 0),
                    "harga_satuan": float(detail.harga_satuan or 0),
                    "subtotal": float(selected_subtotal),
                },
            )
            total_actual += selected_subtotal

    for detail in invoice_details:
        invoice = detail.invoice
        dapur_id_value = invoice.dapur_id
        if not dapur_id_value and invoice.po:
            dapur_id_value = invoice.po.dapur_id
        invoice_modal = Decimal(str(detail.qty or 0)) * Decimal(str(detail.harga_beli or 0))
        if invoice_modal <= 0:
            continue
        item_id = (
            detail.po_detail.item_id
            if detail.po_detail and detail.po_detail.item_id
            else None
        )
        item = ensure_item(
            name=detail.nama_item,
            unit=detail.satuan,
            item_id=item_id,
            dapur_ids_for_item=[dapur_id_value] if dapur_id_value else [],
            week_start=week_start_sunday(invoice.tanggal_invoice),
        )
        item["modal_invoice"] += invoice_modal
        item["qty_invoice"] += Decimal(str(detail.qty or 0))
        item["invoice_count"] += 1
        if dapur_id_value:
            item["dapur_ids"].add(dapur_id_value)
        if invoice.dapur:
            item["dapur_names"].add(invoice.dapur.nama)
        if invoice.po_id:
            item["po_count"].add(invoice.po_id)
        ensure_week(invoice.tanggal_invoice)["modal_invoice"] += invoice_modal
        _week_add_source(
            item,
            "invoice_sources",
            invoice.id,
            invoice.nomor_invoice,
            {
                "tanggal": str(invoice.tanggal_invoice),
                "supplier": detail.supplier.nama if detail.supplier else detail.supplier_nama,
                "dapur": invoice.dapur.nama if invoice.dapur else None,
                "po": invoice.po.nomor_po if invoice.po else None,
                "qty": float(detail.qty or 0),
                "harga_beli": float(detail.harga_beli or 0),
                "subtotal": float(invoice_modal),
            },
        )
        if invoice.po_id:
            _week_add_source(
                item,
                "po_sources",
                invoice.po_id,
                invoice.po.nomor_po if invoice.po else f"PO #{invoice.po_id}",
            )
        total_invoice += invoice_modal

    item_rows = []
    for item in items.values():
        actual = item["belanja_aktual"]
        invoice = item["modal_invoice"]
        difference = rounded_rupiah(actual - invoice)
        if difference == 0 and hanya_selisih:
            continue
        actual_qty = item["qty_belanja"]
        invoice_qty = item["qty_invoice"]
        cause = classify_weekly_difference(
            actual=actual,
            invoice=invoice,
            actual_qty=actual_qty,
            invoice_qty=invoice_qty,
            rounding_limit=pembulatan_limit,
        )
        item_rows.append({
            "kunci_item": item["kunci_item"],
            "item_id": item["item_id"],
            "nama_item": item["nama_item"],
            "nama_normalized": item["nama_normalized"],
            "satuan": item["satuan"],
            "satuan_normalized": item["satuan_normalized"],
            "dapur_ids": sorted(item["dapur_ids"]),
            "dapur_names": sorted(item["dapur_names"]),
            "minggu_mulai": item["minggu_mulai"],
            "belanja_aktual": float(actual),
            "modal_invoice": float(invoice),
            "selisih": difference,
            "qty_belanja": float(actual_qty),
            "qty_invoice": float(invoice_qty),
            "harga_rata_belanja": float(actual / actual_qty) if actual_qty else 0,
            "harga_rata_invoice": float(invoice / invoice_qty) if invoice_qty else 0,
            "jumlah_blj": item["belanja_count"],
            "jumlah_inv": item["invoice_count"],
            "jumlah_po": len(item["po_count"]),
            "penyebab": cause,
            "invoice_sources": list(item["invoice_sources"].values()),
            "po_sources": list(item["po_sources"].values()),
            "belanja_sources": list(item["belanja_sources"].values()),
            "status_review": "belum_dicek",
            "catatan_review": None,
        })

    reviews = []
    try:
        reviews = db.query(models.SelisihBelanjaReview).filter(
            models.SelisihBelanjaReview.tanggal_mulai >= week_start_sunday(tanggal_dari),
            models.SelisihBelanjaReview.tanggal_selesai <= tanggal_sampai,
        ).all()
    except (ProgrammingError, OperationalError):
        db.rollback()
    review_by_key = {}
    for review in reviews:
        review_by_key.setdefault(review.kunci_item, review)
    for row in item_rows:
        review = review_by_key.get(row["kunci_item"])
        if review:
            row["status_review"] = review.status
            row["catatan_review"] = review.catatan

    if group_pairs:
        paired_rows = [
            row for row in item_rows
            if row["selisih"] != 0
        ]
        groups = find_weekly_pair_groups(paired_rows)
        paired_keys = {
            row["kunci_item"]
            for group in groups
            for row in group["baris"]
        }
        display_rows = []
        for group in groups:
            net_difference = sum(row["selisih"] for row in group["baris"])
            if abs(net_difference) <= 1:
                for pair_row in group["baris"]:
                    pair_row["penyebab"] = "nama_satuan_beda"
                group_statuses = {
                    pair_row.get("status_review", "belum_dicek")
                    for pair_row in group["baris"]
                }
                group_status = (
                    next(iter(group_statuses))
                    if len(group_statuses) == 1
                    else "belum_dicek"
                )
                group_notes = [
                    pair_row.get("catatan_review")
                    for pair_row in group["baris"]
                    if pair_row.get("catatan_review")
                ]
                display_rows.append({
                    "jenis": "grup",
                    "group_id": group["group_id"],
                    "kunci_item": group["group_id"],
                    "nama_item": " / ".join(row["nama_item"] for row in group["baris"]),
                    "satuan": " / ".join(row["satuan"] or "-" for row in group["baris"]),
                    "dapur_ids": sorted({
                        dapur_id_value
                        for row in group["baris"]
                        for dapur_id_value in row["dapur_ids"]
                    }),
                    "dapur_names": sorted({
                        dapur_name
                        for row in group["baris"]
                        for dapur_name in row["dapur_names"]
                    }),
                    "belanja_aktual": sum(row["belanja_aktual"] for row in group["baris"]),
                    "modal_invoice": sum(row["modal_invoice"] for row in group["baris"]),
                    "selisih": net_difference,
                    "penyebab": "nama_satuan_beda",
                    "penjelasan": "Nama/satuan beda - netto nol",
                    "confidence": group["confidence"],
                    "baris": group["baris"],
                    "status_review": group_status,
                    "catatan_review": "; ".join(group_notes) if group_notes else None,
                })
        display_rows.extend(
            row for row in item_rows
            if row["kunci_item"] not in paired_keys
        )
    else:
        display_rows = [
            dict(row, jenis="item")
            for row in item_rows
        ]

    if status_review:
        display_rows = [
            row for row in display_rows
            if row.get("status_review") == status_review
        ]

    penyebab_filter = [
        value for value in (penyebab or "").split(",")
        if value.strip()
    ]
    if penyebab_filter:
        display_rows = [
            row for row in display_rows
            if row["penyebab"] in penyebab_filter
        ]
    if q:
        needle = normalize_week_item_name(q)
        display_rows = [
            row for row in display_rows
            if needle in normalize_week_item_name(row["nama_item"])
        ]
    if min_abs:
        display_rows = [
            row for row in display_rows
            if abs(row["selisih"]) >= min_abs
        ]

    if sort == "selisih_asc":
        display_rows.sort(key=lambda row: row["selisih"])
    elif sort == "nama":
        display_rows.sort(key=lambda row: row["nama_item"].casefold())
    else:
        display_rows.sort(key=lambda row: abs(row["selisih"]), reverse=True)

    selisih_total = rounded_rupiah(total_actual - total_invoice)
    rounded_item_total = sum(
        rounded_rupiah(Decimal(str(row["belanja_aktual"])) - Decimal(str(row["modal_invoice"])))
        for row in item_rows
    )
    selisih_total = rounded_rupiah(Decimal(selisih_total))
    pair_net = sum(
        row["selisih"]
        for row in item_rows
        if row["penyebab"] == "nama_satuan_beda"
    )
    selisih_real = sum(
        row["selisih"]
        for row in item_rows
        if row["penyebab"] not in {"nama_satuan_beda", "pembulatan"}
    )
    selisih_explained = selisih_total - selisih_real
    netto_nol = pair_net

    cause_counts = {}
    cause_values = {}
    for row in item_rows:
        cause = row["penyebab"]
        cause_counts[cause] = cause_counts.get(cause, 0) + 1
        cause_values[cause] = cause_values.get(cause, 0) + row["selisih"]

    week_rows = []
    for start in sorted(weeks):
        row = weeks[start]
        actual = row["belanja_aktual"]
        invoice = row["modal_invoice"]
        week_real = sum(
            item["selisih"]
            for item in item_rows
            if item.get("minggu_mulai") == str(start)
            and item["penyebab"] not in {"nama_satuan_beda", "pembulatan"}
        )
        week_pair = sum(
            item["selisih"]
            for item in item_rows
            if item.get("minggu_mulai") == str(start)
            and item["penyebab"] == "nama_satuan_beda"
        )
        week_rows.append({
            "tanggal_mulai": str(row["tanggal_mulai"]),
            "tanggal_selesai": str(row["tanggal_selesai"]),
            "belanja_aktual": float(actual),
            "modal_invoice": float(invoice),
            "selisih": rounded_rupiah(actual - invoice),
            "selisih_nyata": week_real,
            "netto_nol": week_pair,
        })

    return {
        "tanggal_dari": str(tanggal_dari),
        "tanggal_sampai": str(tanggal_sampai),
        "dapur_id": selected_dapur_ids[0] if len(selected_dapur_ids) == 1 else None,
        "dapur_ids": selected_dapur_ids,
        "summary": {
            "belanja_aktual": float(total_actual),
            "modal_invoice": float(total_invoice),
            "selisih": selisih_total,
            "selisih_terjelaskan": selisih_explained,
            "selisih_nyata": selisih_real,
            "netto_nol": netto_nol,
        },
        "ringkasan_penyebab": {
            "jumlah": cause_counts,
            "nominal": cause_values,
        },
        "weeks": week_rows,
        "items": display_rows,
        "total_rows": len(display_rows),
        "rounded_item_total": rounded_item_total,
        "definisi": {
            "selisih": "actual - invoice, dibulatkan ke integer rupiah",
            "positif": "belanja aktual lebih besar dari modal invoice",
            "negatif": "modal invoice lebih besar dari belanja aktual",
            "pembulatan_limit": pembulatan_limit,
        },
    }


@router.post("/ringkasan-mingguan/review")
def simpan_review_selisih_belanja(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    try:
        tanggal_mulai = date.fromisoformat(str(payload["tanggal_mulai"]))
        tanggal_selesai = date.fromisoformat(str(payload["tanggal_selesai"]))
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=422, detail="Rentang minggu review tidak valid.") from None
    kunci_item = str(payload.get("kunci_item") or "").strip()
    status = str(payload.get("status") or "").strip()
    if not kunci_item:
        raise HTTPException(status_code=422, detail="kunci_item wajib diisi.")
    if status not in {"belum_dicek", "sudah_dikoreksi", "diabaikan"}:
        raise HTTPException(status_code=422, detail="Status review tidak valid.")
    dapur_id_value = payload.get("dapur_id")
    try:
        dapur_id_value = int(dapur_id_value) if dapur_id_value not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="dapur_id tidak valid.") from None

    review = db.query(models.SelisihBelanjaReview).filter(
        models.SelisihBelanjaReview.tanggal_mulai == tanggal_mulai,
        models.SelisihBelanjaReview.tanggal_selesai == tanggal_selesai,
        models.SelisihBelanjaReview.kunci_item == kunci_item,
        (
            models.SelisihBelanjaReview.dapur_id == dapur_id_value
            if dapur_id_value is not None
            else models.SelisihBelanjaReview.dapur_id.is_(None)
        ),
    ).first()
    if not review:
        review = models.SelisihBelanjaReview(
            tanggal_mulai=tanggal_mulai,
            tanggal_selesai=tanggal_selesai,
            dapur_id=dapur_id_value,
            kunci_item=kunci_item,
            nama_item=str(payload.get("nama_item") or "") or None,
            satuan=str(payload.get("satuan") or "") or None,
            status=status,
            catatan=str(payload.get("catatan") or "").strip() or None,
            actor_id=current_user.id,
        )
        db.add(review)
    else:
        review.status = status
        review.catatan = str(payload.get("catatan") or "").strip() or None
        review.actor_id = current_user.id
    db.commit()
    db.refresh(review)
    return {
        "id": review.id,
        "kunci_item": review.kunci_item,
        "status": review.status,
        "catatan": review.catatan,
    }


@router.post("/ringkasan-mingguan/anggap-sama")
def anggap_sama_alias_selisih(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    nama_normalized = normalize_week_item_name(str(payload.get("nama_normalized") or payload.get("nama_item") or ""))
    satuan_normalized = normalize_week_item_unit(str(payload.get("satuan_normalized") or payload.get("satuan") or ""))
    target_item_id = payload.get("target_item_id")
    try:
        target_item_id = int(target_item_id) if target_item_id not in (None, "") else None
    except (TypeError, ValueError):
        raise HTTPException(status_code=422, detail="target_item_id tidak valid.") from None
    if not nama_normalized:
        raise HTTPException(status_code=422, detail="Nama item alias wajib diisi.")
    alias = db.query(models.AliasesSelisihBelanja).filter(
        models.AliasesSelisihBelanja.nama_normalized == nama_normalized,
        models.AliasesSelisihBelanja.satuan_normalized == satuan_normalized,
        (
            models.AliasesSelisihBelanja.target_item_id == target_item_id
            if target_item_id is not None
            else models.AliasesSelisihBelanja.target_item_id.is_(None)
        ),
    ).first()
    if not alias:
        alias = models.AliasesSelisihBelanja(
            nama_normalized=nama_normalized,
            satuan_normalized=satuan_normalized,
            target_item_id=target_item_id,
            nama_tampil=str(payload.get("nama_tampil") or "").strip() or None,
            satuan_tampil=str(payload.get("satuan_tampil") or "").strip() or None,
            created_by=current_user.id,
        )
        db.add(alias)
    db.commit()
    db.refresh(alias)
    return {
        "id": alias.id,
        "nama_normalized": alias.nama_normalized,
        "satuan_normalized": alias.satuan_normalized,
    }


@router.get("/match-po/{item_id}")
def match_po_untuk_item(
    item_id: int,
    tanggal: Optional[date] = None,
    dapur_id: Optional[int] = None,
    jenis_po: Optional[models.JenisPO] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    """
    Cari PO yang memiliki item ini beserta qty sisa yang belum terbeli.
    Dipakai frontend untuk menampilkan alokasi PO saat input belanja.
    """
    return _cari_po_untuk_item(db, item_id, tanggal, dapur_id, jenis_po=jenis_po)


@router.get("/available-pos")
def available_pos_for_purchase(
    dapur_id: Optional[int] = None,
    jenis_po: Optional[models.JenisPO] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    query = db.query(models.PurchaseOrder).options(
        joinedload(models.PurchaseOrder.dapur)
    ).filter(
        models.PurchaseOrder.status != models.POStatus.cancelled
    )
    if dapur_id:
        query = query.filter(models.PurchaseOrder.dapur_id == dapur_id)
    if jenis_po:
        query = query.filter(models.PurchaseOrder.jenis_po == jenis_po)
    return [
        {
            "id": po.id,
            "nomor_po": po.nomor_po,
            "tanggal_po": str(po.tanggal_po),
            "status": po.status.value if po.status else None,
            "dapur": po.dapur.nama if po.dapur else "-",
            "dapur_id": po.dapur_id,
        }
        for po in query.order_by(models.PurchaseOrder.tanggal_po.desc(), models.PurchaseOrder.id.desc()).all()
    ]


@router.get("/invoice-items")
def get_invoice_items_for_belanja(
    supplier_id: Optional[int] = None,
    dapur_id: Optional[int] = None,
    jenis_po: Optional[models.JenisPO] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    """
    Ambil daftar item dari Invoice yang PO-nya sudah approved/invoiced.
    Digunakan untuk fitur "Import dari Invoice" di form input belanja.
    Mengembalikan daftar invoice beserta detail item-nya.
    """
    # Query invoices yang PO-nya sudah approved/delivered/invoiced
    q = (
        db.query(models.Invoice)
        .join(models.PurchaseOrder, models.Invoice.po_id == models.PurchaseOrder.id)
        .options(
            joinedload(models.Invoice.details).joinedload(models.InvoiceDetail.po_detail),
            joinedload(models.Invoice.po).joinedload(models.PurchaseOrder.dapur),
        )
        .filter(
            models.Invoice.po_id.isnot(None),
            models.Invoice.is_draft == False,
            models.Invoice.status != models.InvoiceStatus.cancelled,
            models.PurchaseOrder.status.in_([
                models.POStatus.approved,
                models.POStatus.delivered,
                models.POStatus.invoiced,
            ])
        )
    )
    if supplier_id:
        # Filter by supplier lewat PO supplier — cek apakah ada field supplier di PO
        # Jika tidak, skip filter ini (PO mungkin belum ada relasi supplier langsung)
        pass
    if dapur_id:
        q = q.filter(models.Invoice.dapur_id == dapur_id)
    if jenis_po:
        q = q.filter(models.PurchaseOrder.jenis_po == jenis_po)

    invoices = q.order_by(models.Invoice.tanggal_invoice.desc()).limit(100).all()

    results = []
    for inv in invoices:
        po = inv.po
        dapur_nama = inv.dapur.nama if inv.dapur else (po.dapur.nama if po and po.dapur else "-")

        # Kumpulkan items dari invoice detail
        items = []
        for d in inv.details:
            # Ambil info qty_sisa dari po_detail jika ada
            qty_sisa = None
            if d.po_detail:
                # Hitung sisa = qty_po - total alokasi belanja
                total_alok = db.query(
                    func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
                ).filter(
                    models.BelanjaPOAlokasi.po_detail_id == d.po_detail_id,
                    models.BelanjaPOAlokasi.status != "superseded",
                ).scalar()
                qty_sisa = float(Decimal(str(d.po_detail.qty or 0)) - Decimal(str(total_alok)))
                qty_sisa = max(qty_sisa, 0)

            items.append({
                "invoice_detail_id": d.id,
                "po_detail_id": d.po_detail_id,
                "po_id": inv.po_id,
                "nomor_po": po.nomor_po if po else None,
                "nama_item": d.nama_item,
                "qty": float(d.qty or 0),
                "qty_sisa": qty_sisa,
                "satuan": d.satuan,
                "harga_beli": float(d.harga_beli or 0),
                "dapur": dapur_nama,
                "dapur_id": inv.dapur_id or (po.dapur_id if po else None),
            })

        if items:
            results.append({
                "invoice_id": inv.id,
                "nomor_invoice": inv.nomor_invoice,
                "tanggal_invoice": str(inv.tanggal_invoice),
                "nomor_po": po.nomor_po if po else None,
                "po_status": po.status.value if po else None,
                "dapur": dapur_nama,
                "total": float(inv.total or 0),
                "items": items,
            })

    return results


@router.get("/match-po-by-name")
def match_po_by_name(
    nama: str,
    tanggal: Optional[date] = None,
    dapur_id: Optional[int] = None,
    jenis_po: Optional[models.JenisPO] = None,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    """
    Cari PO berdasarkan nama item (case-insensitive partial match).

    Dua jalur pencarian:
    1. Lewat MasterItem.nama_item → item sudah di-mapping
    2. Lewat PODetail.nama_item_raw secara langsung → item belum di-mapping ke MasterItem
    """
    seen_ids = set()
    results = []

    # Jalur 1: Cari lewat MasterItem yang sudah ter-mapping
    items = db.query(models.MasterItem).filter(
        func.lower(models.MasterItem.nama_item).contains(nama.lower())
    ).limit(10).all()
    for item in items:
        matches = _cari_po_untuk_item(
            db, item_id=item.id, tanggal=tanggal, dapur_id=dapur_id, jenis_po=jenis_po
        )
        for m in matches:
            if m["po_detail_id"] not in seen_ids:
                seen_ids.add(m["po_detail_id"])
                results.append(m)

    # Jalur 2: Cari langsung di PODetail.nama_item_raw (item belum di-mapping)
    raw_matches = _cari_po_untuk_item(
        db, item_id=None, tanggal=tanggal, dapur_id=dapur_id, nama_raw=nama, jenis_po=jenis_po
    )
    for m in raw_matches:
        if m["po_detail_id"] not in seen_ids:
            seen_ids.add(m["po_detail_id"])
            results.append(m)

    return results


def _sync_affected_po_estimates(db: Session, affected_po_ids: set[int], user_id: int) -> None:
    if not affected_po_ids:
        return
    from services.po_supplier_debt import (
        create_provisional_supplier_purchases,
        refresh_po_supplier_receipt_statuses,
    )
    pos = (
        db.query(models.PurchaseOrder)
        .options(selectinload(models.PurchaseOrder.details))
        .filter(models.PurchaseOrder.id.in_(affected_po_ids))
        .all()
    )
    for po in pos:
        if po.status in (
            models.POStatus.approved,
            models.POStatus.delivered,
            models.POStatus.invoiced,
        ):
            has_auto_tx = db.query(models.TransaksiBelanja.id).filter(
                models.TransaksiBelanja.auto_po_id == po.id
            ).first()
            if has_auto_tx:
                create_provisional_supplier_purchases(db, po, user_id)
        refresh_po_supplier_receipt_statuses(db, po)


@router.get("/")
def list_belanja(
    tanggal_mulai: Optional[date] = None,
    tanggal_selesai: Optional[date] = None,
    supplier_id: Optional[int] = None,
    dapur_id: Optional[int] = None,
    po_id: Optional[int] = None,
    po_search: Optional[str] = None,
    status: Optional[models.BelanjaStatus] = None,
    jenis: Optional[str] = None,
    search: Optional[str] = None,
    sort_by: str = "tanggal_belanja",
    sort_order: str = "desc",
    page: int = 1,
    page_size: int = 20,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    if not tanggal_mulai and not tanggal_selesai:
        tanggal_mulai, tanggal_selesai = _current_month_date_range()
    if tanggal_mulai and tanggal_selesai and tanggal_mulai > tanggal_selesai:
        raise HTTPException(status_code=422, detail="Tanggal mulai tidak boleh melewati tanggal sampai.")
    if jenis not in (None, "aktual", "estimasi"):
        raise HTTPException(status_code=422, detail="Jenis transaksi harus aktual atau estimasi.")
    if sort_by not in ("tanggal_belanja", "nomor_transaksi", "total", "status", "created_at"):
        raise HTTPException(status_code=422, detail="Kolom pengurutan tidak valid.")
    if sort_order not in ("asc", "desc"):
        raise HTTPException(status_code=422, detail="Urutan harus asc atau desc.")
    if page < 1:
        raise HTTPException(status_code=422, detail="Halaman harus minimal 1.")
    if not 1 <= page_size <= 100:
        raise HTTPException(status_code=422, detail="Ukuran halaman harus antara 1 dan 100.")

    q = db.query(models.TransaksiBelanja)
    if tanggal_mulai:
        q = q.filter(models.TransaksiBelanja.tanggal_belanja >= tanggal_mulai)
    if tanggal_selesai:
        q = q.filter(models.TransaksiBelanja.tanggal_belanja <= tanggal_selesai)
    if supplier_id is not None:
        q = q.filter(models.TransaksiBelanja.supplier_id == supplier_id)
    if status is not None:
        q = q.filter(models.TransaksiBelanja.status == status)

    estimate_filter = and_(
        models.TransaksiBelanja.auto_po_id.isnot(None),
        models.TransaksiBelanja.receipt_confirmed_at.is_(None),
    )
    if jenis == "aktual":
        q = q.filter(actual_purchase_filter())
    elif jenis == "estimasi":
        q = q.filter(estimate_filter)

    if dapur_id is not None:
        auto_po_in_kitchen = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.id == models.TransaksiBelanja.auto_po_id,
            models.PurchaseOrder.dapur_id == dapur_id,
        ).exists()
        allocation_in_kitchen = db.query(models.BelanjaPOAlokasi.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.PurchaseOrder.dapur_id == dapur_id,
        ).exists()
        extra_in_kitchen = db.query(models.BelanjaPOTambahan.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOTambahan.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.PurchaseOrder.dapur_id == dapur_id,
        ).exists()
        q = q.filter(or_(auto_po_in_kitchen, allocation_in_kitchen, extra_in_kitchen))

    if po_id is not None:
        allocation_for_po = db.query(models.BelanjaPOAlokasi.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.BelanjaPOAlokasi.po_id == po_id,
            models.BelanjaPOAlokasi.status != "superseded",
        ).exists()
        extra_for_po = db.query(models.BelanjaPOTambahan.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.BelanjaPOTambahan.po_id == po_id,
        ).exists()
        q = q.filter(or_(
            models.TransaksiBelanja.auto_po_id == po_id,
            allocation_for_po,
            extra_for_po,
        ))

    if po_search and po_search.strip():
        po_term = f"%{po_search.strip()}%"
        auto_po_number_match = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.id == models.TransaksiBelanja.auto_po_id,
            models.PurchaseOrder.nomor_po.ilike(po_term),
        ).exists()
        allocated_po_number_match = db.query(models.BelanjaPOAlokasi.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.PurchaseOrder.nomor_po.ilike(po_term),
        ).exists()
        extra_po_number_match = db.query(models.BelanjaPOTambahan.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOTambahan.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.PurchaseOrder.nomor_po.ilike(po_term),
        ).exists()
        q = q.filter(or_(
            auto_po_number_match,
            allocated_po_number_match,
            extra_po_number_match,
        ))

    if search and search.strip():
        term = f"%{search.strip()}%"
        item_match = db.query(models.TransaksiBelanjDetail.id).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.TransaksiBelanjDetail.nama_item.ilike(term),
        ).exists()
        auto_po_match = db.query(models.PurchaseOrder.id).filter(
            models.PurchaseOrder.id == models.TransaksiBelanja.auto_po_id,
            models.PurchaseOrder.nomor_po.ilike(term),
        ).exists()
        allocated_po_match = db.query(models.BelanjaPOAlokasi.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.PurchaseOrder.nomor_po.ilike(term),
        ).exists()
        extra_po_match = db.query(models.BelanjaPOTambahan.id).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOTambahan.detail_id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOTambahan.po_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id == models.TransaksiBelanja.id,
            models.PurchaseOrder.nomor_po.ilike(term),
        ).exists()
        supplier_match = db.query(models.Supplier.id).filter(
            models.Supplier.id == models.TransaksiBelanja.supplier_id,
            models.Supplier.nama.ilike(term),
        ).exists()
        q = q.filter(or_(
            models.TransaksiBelanja.nomor_transaksi.ilike(term),
            models.TransaksiBelanja.nomor_nota_supplier.ilike(term),
            models.TransaksiBelanja.supplier_nama.ilike(term),
            supplier_match,
            item_match,
            auto_po_match,
            allocated_po_match,
            extra_po_match,
        ))

    total = q.count()
    summary_values = q.with_entities(
        func.coalesce(func.sum(models.TransaksiBelanja.total), 0),
        func.coalesce(func.sum(case(
            (actual_purchase_filter(), models.TransaksiBelanja.total),
            else_=0,
        )), 0),
        func.coalesce(func.sum(case(
            (estimate_filter, models.TransaksiBelanja.total),
            else_=0,
        )), 0),
        func.coalesce(func.sum(case((actual_purchase_filter(), 1), else_=0)), 0),
        func.coalesce(func.sum(case((estimate_filter, 1), else_=0)), 0),
        func.coalesce(func.sum(case((
            and_(
                actual_purchase_filter(),
                models.TransaksiBelanja.status == models.BelanjaStatus.draft,
            ),
            1,
        ), else_=0)), 0),
    ).one()
    summary_actual_transactions = (
        q.filter(actual_purchase_filter())
        .options(*_purchase_options())
        .all()
    )
    canonical_actual_total = actual_purchase_total_for_transactions(
        summary_actual_transactions,
        dapur_ids=[dapur_id] if dapur_id is not None else None,
    )
    debt_ids = q.with_entities(models.TransaksiBelanja.hutang_id).filter(
        models.TransaksiBelanja.hutang_id.isnot(None)
    ).distinct().subquery()
    total_sisa_hutang = db.query(
        func.coalesce(func.sum(models.HutangSupplier.sisa), 0)
    ).filter(
        models.HutangSupplier.id.in_(db.query(debt_ids.c.hutang_id))
    ).scalar()

    sort_column = getattr(models.TransaksiBelanja, sort_by)
    sort_expression = sort_column.asc() if sort_order == "asc" else sort_column.desc()
    transaksis = (
        q.options(
            joinedload(models.TransaksiBelanja.supplier),
            joinedload(models.TransaksiBelanja.hutang),
            joinedload(models.TransaksiBelanja.auto_po).joinedload(models.PurchaseOrder.dapur),
        )
        .order_by(sort_expression, models.TransaksiBelanja.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    tx_ids = [transaction.id for transaction in transaksis]
    item_counts = {}
    po_refs_by_tx = {}
    dapur_refs_by_tx = {}
    if tx_ids:
        for transaction_id, item_count in db.query(
            models.TransaksiBelanjDetail.transaksi_id,
            func.count(models.TransaksiBelanjDetail.id),
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id.in_(tx_ids)
        ).group_by(models.TransaksiBelanjDetail.transaksi_id).all():
            item_counts[transaction_id] = item_count

        allocation_rows = db.query(
            models.TransaksiBelanjDetail.transaksi_id,
            models.PurchaseOrder.id,
            models.PurchaseOrder.nomor_po,
            models.PurchaseOrder.tanggal_po,
            models.Dapur.id,
            models.Dapur.nama,
        ).join(
            models.BelanjaPOAlokasi,
            models.BelanjaPOAlokasi.detail_id == models.TransaksiBelanjDetail.id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOAlokasi.po_id,
        ).outerjoin(
            models.Dapur,
            models.Dapur.id == models.PurchaseOrder.dapur_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id.in_(tx_ids),
            models.BelanjaPOAlokasi.status != "superseded",
        ).all()
        extra_rows = db.query(
            models.TransaksiBelanjDetail.transaksi_id,
            models.PurchaseOrder.id,
            models.PurchaseOrder.nomor_po,
            models.PurchaseOrder.tanggal_po,
            models.Dapur.id,
            models.Dapur.nama,
        ).join(
            models.BelanjaPOTambahan,
            models.BelanjaPOTambahan.detail_id == models.TransaksiBelanjDetail.id,
        ).join(
            models.PurchaseOrder,
            models.PurchaseOrder.id == models.BelanjaPOTambahan.po_id,
        ).outerjoin(
            models.Dapur,
            models.Dapur.id == models.PurchaseOrder.dapur_id,
        ).filter(
            models.TransaksiBelanjDetail.transaksi_id.in_(tx_ids)
        ).all()
        for row in allocation_rows + extra_rows:
            transaction_id, po_ref_id, po_number, po_date, kitchen_id, kitchen_name = row
            po_refs_by_tx.setdefault(transaction_id, {})[po_ref_id] = {
                "po_id": po_ref_id,
                "nomor_po": po_number,
                "tanggal_po": str(po_date) if po_date else None,
            }
            if kitchen_id is not None:
                dapur_refs_by_tx.setdefault(transaction_id, {})[kitchen_id] = {
                    "id": kitchen_id,
                    "nama": kitchen_name,
                }

    receipts_by_tx = {}
    if tx_ids:
        for receipt in (
            db.query(models.POSupplierReceipt)
            .filter(models.POSupplierReceipt.transaksi_id.in_(tx_ids))
            .order_by(models.POSupplierReceipt.tanggal_nota, models.POSupplierReceipt.id)
            .all()
        ):
            receipts_by_tx.setdefault(receipt.transaksi_id, []).append(receipt)
    items = []
    for transaction in transaksis:
        po_refs = po_refs_by_tx.setdefault(transaction.id, {})
        dapur_refs = dapur_refs_by_tx.setdefault(transaction.id, {})
        if transaction.auto_po is not None:
            po_refs[transaction.auto_po.id] = {
                "po_id": transaction.auto_po.id,
                "nomor_po": transaction.auto_po.nomor_po,
                "tanggal_po": str(transaction.auto_po.tanggal_po) if transaction.auto_po.tanggal_po else None,
            }
            dapur_refs[transaction.auto_po.dapur_id] = {
                "id": transaction.auto_po.dapur_id,
                "nama": transaction.auto_po.dapur.nama if transaction.auto_po.dapur else "Dapur tidak diketahui",
            }
        item = _serialize_transaksi(
            transaction,
            receipts=receipts_by_tx.get(transaction.id, []),
        )
        item["jumlah_item"] = item_counts.get(transaction.id, 0)
        item["po_refs"] = list(po_refs.values())
        item["dapur_refs"] = list(dapur_refs.values())
        items.append(item)

    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": (total + page_size - 1) // page_size,
        "summary": {
            "jumlah_transaksi": total,
            "total_nilai": float(summary_values[0] or 0),
            "total_nilai_aktual": float(canonical_actual_total),
            "total_estimasi": float(summary_values[2] or 0),
            "total_sisa_hutang": float(total_sisa_hutang or 0),
            "jumlah_transaksi_aktual": int(summary_values[3] or 0),
            "jumlah_estimasi": int(summary_values[4] or 0),
            "jumlah_transaksi_draft": int(summary_values[5] or 0),
        },
    }


@router.get("/{transaksi_id}")
def get_belanja(
    transaksi_id: int,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    t = (
        db.query(models.TransaksiBelanja)
        .options(
            joinedload(models.TransaksiBelanja.supplier),
            joinedload(models.TransaksiBelanja.hutang),
            joinedload(models.TransaksiBelanja.auto_po).joinedload(models.PurchaseOrder.dapur),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi)
            .joinedload(models.BelanjaPOAlokasi.po)
            .joinedload(models.PurchaseOrder.dapur),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi)
            .joinedload(models.BelanjaPOAlokasi.po_detail),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi_tambahan)
            .joinedload(models.BelanjaPOTambahan.po)
            .joinedload(models.PurchaseOrder.dapur),
            selectinload(models.TransaksiBelanja.details)
            .joinedload(models.TransaksiBelanjDetail.item),
        )
        .filter(models.TransaksiBelanja.id == transaksi_id)
        .first()
    )
    if not t:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")
    receipts = (
        db.query(models.POSupplierReceipt)
        .filter(models.POSupplierReceipt.transaksi_id == t.id)
        .order_by(models.POSupplierReceipt.tanggal_nota, models.POSupplierReceipt.id)
        .all()
    )
    return _serialize_transaksi(t, detail=True, receipts=receipts)


@router.put("/{transaksi_id}/estimate")
def update_belanja_estimate(
    transaksi_id: int,
    payload: schemas.BelanjaEstimateUpdate,
    db: Session = Depends(get_db),
    _: models.User = Depends(auth.require_admin),
):
    transaction = (
        db.query(models.TransaksiBelanja)
        .options(
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi),
            selectinload(models.TransaksiBelanja.details)
            .selectinload(models.TransaksiBelanjDetail.alokasi_tambahan),
            joinedload(models.TransaksiBelanja.auto_po),
        )
        .filter(models.TransaksiBelanja.id == transaksi_id)
        .with_for_update()
        .first()
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")
    if (
        not transaction.auto_po_id
        or transaction.receipt_confirmed_at
        or transaction.receipt_status != "pending"
        or transaction.nomor_nota_supplier
    ):
        raise HTTPException(status_code=400, detail="Hanya estimasi PO yang belum memiliki nota aktual dapat diubah")

    po = transaction.auto_po
    if not po or po.status == models.POStatus.cancelled:
        raise HTTPException(status_code=400, detail="PO tidak ditemukan atau sudah dibatalkan")

    details_by_id = {detail.id: detail for detail in transaction.details}
    requested_ids = [item.detail_id for item in payload.details]
    if len(requested_ids) != len(set(requested_ids)):
        raise HTTPException(status_code=400, detail="Item estimasi tidak boleh dikirim lebih dari sekali")
    if any(detail_id not in details_by_id for detail_id in requested_ids):
        raise HTTPException(status_code=400, detail="Ada item yang bukan bagian dari estimasi ini")

    updates = []
    for item in payload.details:
        detail = details_by_id[item.detail_id]
        allocations = [
            allocation for allocation in detail.alokasi
            if allocation.po_id == po.id and allocation.status != "superseded"
        ]
        if len(allocations) != 1 or detail.alokasi_tambahan:
            raise HTTPException(status_code=400, detail="Item estimasi tidak memiliki alokasi PO yang dapat disesuaikan")
        allocation = allocations[0]
        po_detail = db.query(models.PODetail).filter(
            models.PODetail.id == allocation.po_detail_id,
            models.PODetail.po_id == po.id,
        ).with_for_update().first()
        if not po_detail:
            raise HTTPException(status_code=400, detail="Detail PO untuk item estimasi tidak ditemukan")

        actual_qty = db.query(
            func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
        ).join(
            models.TransaksiBelanjDetail,
            models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
        ).join(
            models.TransaksiBelanja,
            models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
        ).filter(
            models.BelanjaPOAlokasi.po_detail_id == po_detail.id,
            models.BelanjaPOAlokasi.status != "superseded",
            models.TransaksiBelanja.id != transaction.id,
            or_(
                models.TransaksiBelanja.auto_po_id.is_(None),
                and_(
                    models.TransaksiBelanja.auto_po_id == po.id,
                    models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
                ),
            ),
        ).scalar()
        qty = item.qty.quantize(Decimal("0.001"))
        price = item.harga_satuan.quantize(Decimal("0.01"))
        if qty < Decimal(str(actual_qty or 0)):
            raise HTTPException(
                status_code=400,
                detail=f"Qty rencana {detail.nama_item} tidak boleh lebih kecil dari qty aktual yang sudah tercatat.",
            )
        updates.append((detail, allocation, po_detail, qty, price))

    updated_by_id = {
        detail.id: (qty * price).quantize(Decimal("0.01"))
        for detail, _, _, qty, price in updates
    }
    proposed_total = sum(
        (
            updated_by_id.get(
                detail.id,
                Decimal(str(detail.subtotal or 0)).quantize(Decimal("0.01")),
            )
            for detail in transaction.details
        ),
        Decimal(0),
    )
    debt = None
    paid = Decimal(0)
    if transaction.hutang_id:
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first()
        if not debt:
            raise HTTPException(status_code=400, detail="Hutang estimasi tidak ditemukan; perubahan dibatalkan")
        paid = Decimal(str(debt.jumlah_terbayar or 0))
        if proposed_total < paid:
            raise HTTPException(
                status_code=400,
                detail="Total estimasi tidak boleh lebih kecil dari pembayaran hutang yang sudah tercatat.",
            )

    for detail, allocation, po_detail, qty, price in updates:
        subtotal = (qty * price).quantize(Decimal("0.01"))
        detail.qty_beli = qty
        detail.harga_satuan = price
        detail.subtotal = subtotal
        allocation.qty_alokasi = qty
        allocation.harga_satuan = price
        allocation.subtotal = subtotal
        po_detail.qty = qty
        po_detail.harga_satuan = price
        po_detail.subtotal = subtotal

    po.total_nilai = sum(
        (Decimal(str(detail.subtotal or 0)) for detail in po.details),
        Decimal(0),
    )
    transaction.total = proposed_total

    if debt:
        debt.jumlah = transaction.total
        debt.sisa = transaction.total - paid
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0
            else models.HutangStatus.sebagian if paid > 0
            else models.HutangStatus.belum_lunas
        )
        transaction.status = (
            models.BelanjaStatus.lunas if debt.sisa == 0 and transaction.total > 0
            else models.BelanjaStatus.sebagian if paid > 0
            else models.BelanjaStatus.draft
        )

    db.commit()
    return {
        "id": transaction.id,
        "total": float(transaction.total or 0),
        "po_total": float(po.total_nilai or 0),
    }


@router.put("/{transaksi_id}/po/{po_id}/adjustment")
def adjust_po_transaction(
    transaksi_id: int,
    po_id: int,
    payload: schemas.BelanjaPOTransactionUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    transaction = (
        db.query(models.TransaksiBelanja)
        .options(selectinload(models.TransaksiBelanja.details)
                 .selectinload(models.TransaksiBelanjDetail.alokasi),
                 selectinload(models.TransaksiBelanja.details)
                 .selectinload(models.TransaksiBelanjDetail.alokasi_tambahan))
        .filter(models.TransaksiBelanja.id == transaksi_id)
        .first()
    )
    if not transaction:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")

    linked_po_ids = {
        allocation.po_id
        for detail in transaction.details
        for allocation in detail.alokasi
    } | {
        allocation.po_id
        for detail in transaction.details
        for allocation in detail.alokasi_tambahan
    }
    if transaction.auto_po_id:
        linked_po_ids.add(transaction.auto_po_id)
    if po_id not in linked_po_ids:
        raise HTTPException(status_code=400, detail="Transaksi tidak terhubung dengan PO ini")

    supplier = db.query(models.Supplier).filter(
        models.Supplier.id == payload.supplier_id,
        models.Supplier.is_active.is_(True),
    ).first()
    if not supplier:
        raise HTTPException(status_code=404, detail="Supplier tidak ditemukan atau tidak aktif")

    if transaction.auto_po_id:
        duplicate_supplier_transaction = db.query(models.TransaksiBelanja.id).filter(
            models.TransaksiBelanja.auto_po_id == transaction.auto_po_id,
            models.TransaksiBelanja.supplier_id == supplier.id,
            models.TransaksiBelanja.id != transaction.id,
        ).first()
        if duplicate_supplier_transaction:
            raise HTTPException(
                status_code=409,
                detail="Sudah ada transaksi PO untuk supplier tersebut; gabungkan transaksi melalui alur nota supplier.",
            )

    details_by_id = {detail.id: detail for detail in transaction.details}
    requested_ids = [item.detail_id for item in payload.details]
    if len(requested_ids) != len(set(requested_ids)):
        raise HTTPException(status_code=400, detail="Item transaksi tidak boleh dikirim lebih dari sekali")
    if any(detail_id not in details_by_id for detail_id in requested_ids):
        raise HTTPException(status_code=400, detail="Ada item yang bukan bagian dari transaksi ini")
    if not requested_ids and transaction.supplier_id == supplier.id:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan harga atau supplier")

    price_updates = {item.detail_id: item.harga_satuan for item in payload.details}
    quantity_updates = {
        item.detail_id: item.qty_beli.quantize(Decimal("0.001"))
        for item in payload.details
        if item.qty_beli is not None
    }
    if quantity_updates and transaction.auto_po_id and transaction.receipt_confirmed_at is None:
        raise HTTPException(
            status_code=400,
            detail="Qty hanya dapat diubah pada transaksi nota aktual yang sudah dikonfirmasi.",
        )

    receipt_audit_by_detail = {}
    if transaction.receipt_confirmed_at:
        for detail_id, new_qty in quantity_updates.items():
            detail = details_by_id[detail_id]
            if new_qty == Decimal(str(detail.qty_beli or 0)):
                continue
            po_detail_ids = {
                allocation.po_detail_id
                for allocation in detail.alokasi
                if allocation.status != "superseded"
            }
            if not po_detail_ids:
                continue
            receipt_rows = db.query(models.POSupplierReceiptDetail).join(
                models.POSupplierReceipt,
                models.POSupplierReceipt.id == models.POSupplierReceiptDetail.receipt_id,
            ).filter(
                models.POSupplierReceipt.transaksi_id == transaction.id,
                models.POSupplierReceiptDetail.po_detail_id.in_(po_detail_ids),
            ).with_for_update().all()
            if len(receipt_rows) > 1:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Qty {detail.nama_item} tercatat pada beberapa nota. "
                        "Koreksi harus dilakukan pada nota yang sesuai."
                    ),
                )
            if receipt_rows:
                receipt_audit_by_detail[detail_id] = receipt_rows[0]

    updated_allocation_qty = {}
    touched_po_detail_ids = set()
    remaining_qty_by_po_detail = {}
    for detail in transaction.details:
        old_qty = Decimal(str(detail.qty_beli or 0))
        new_qty = quantity_updates.get(detail.id)
        ratio = new_qty / old_qty if new_qty is not None and old_qty > 0 else None
        for allocation in detail.alokasi:
            if allocation.status == "superseded":
                continue
            allocated_qty = Decimal(str(allocation.qty_alokasi or 0))
            if new_qty is not None and ratio is not None:
                allocated_qty = (allocated_qty * ratio).quantize(Decimal("0.001"))
            updated_allocation_qty[allocation.id] = allocated_qty
            if new_qty is not None:
                touched_po_detail_ids.add(allocation.po_detail_id)

    if touched_po_detail_ids:
        allocated_by_po_detail = {}
        for detail in transaction.details:
            for allocation in detail.alokasi:
                if allocation.status == "superseded":
                    continue
                allocated_by_po_detail[allocation.po_detail_id] = (
                    allocated_by_po_detail.get(allocation.po_detail_id, Decimal(0))
                    + updated_allocation_qty[allocation.id]
                )
        for po_detail_id in touched_po_detail_ids:
            po_detail = db.query(models.PODetail).filter(
                models.PODetail.id == po_detail_id
            ).with_for_update().first()
            if not po_detail:
                raise HTTPException(status_code=400, detail="Detail PO untuk alokasi transaksi tidak ditemukan")
            other_allocated = db.query(
                func.coalesce(func.sum(models.BelanjaPOAlokasi.qty_alokasi), 0)
            ).join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            ).join(
                models.TransaksiBelanja,
                models.TransaksiBelanja.id == models.TransaksiBelanjDetail.transaksi_id,
            ).filter(
                models.BelanjaPOAlokasi.po_detail_id == po_detail_id,
                models.BelanjaPOAlokasi.status != "superseded",
                models.TransaksiBelanja.id != transaction.id,
                or_(
                    models.TransaksiBelanja.auto_po_id.is_(None),
                    and_(
                        models.TransaksiBelanja.auto_po_id == po_detail.po_id,
                        models.TransaksiBelanja.receipt_confirmed_at.isnot(None),
                    ),
                ),
            ).scalar()
            remaining_qty = max(
                Decimal(str(po_detail.qty or 0))
                - Decimal(str(other_allocated or 0)),
                Decimal(0),
            )
            allocated_qty = allocated_by_po_detail.get(po_detail_id, Decimal(0))
            if allocated_qty > remaining_qty:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Qty transaksi melebihi sisa PO untuk "
                        f"{po_detail.nama_item_raw or 'item PO'} ({remaining_qty} {po_detail.satuan or 'unit'})."
                    ),
                )
            remaining_qty_by_po_detail[po_detail_id] = max(
                remaining_qty - allocated_qty,
                Decimal(0),
            )

    proposed_total = sum(
        [
            (
                quantity_updates.get(
                    detail.id,
                    Decimal(str(detail.qty_beli or 0)),
                )
                * Decimal(str(price_updates.get(detail.id, detail.harga_satuan or 0)))
            ).quantize(Decimal("0.01"))
            for detail in transaction.details
        ],
        Decimal(0),
    )

    old_total = Decimal(str(transaction.total or 0))
    debt = None
    baseline_paid = Decimal(0)
    debt_paid = Decimal(0)
    if transaction.hutang_id:
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first()
        if not debt:
            raise HTTPException(status_code=400, detail="Data hutang transaksi tidak ditemukan; koreksi dibatalkan")
        baseline_paid = max(old_total - Decimal(str(debt.jumlah or 0)), Decimal(0))
        debt_paid = Decimal(str(debt.jumlah_terbayar or 0))
    elif transaction.status == models.BelanjaStatus.lunas:
        baseline_paid = old_total

    total_paid = baseline_paid + debt_paid
    if proposed_total < total_paid:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Total baru ({proposed_total}) lebih kecil dari pembayaran yang sudah tercatat "
                f"({total_paid}); koreksi akan membuat kelebihan bayar."
            ),
        )

    debt_amount = proposed_total - baseline_paid
    if debt_paid > debt_amount:
        raise HTTPException(
            status_code=400,
            detail="Total baru lebih kecil dari pembayaran hutang yang sudah tercatat.",
        )

    if debt_amount > 0 and not debt:
        terms = max(int(supplier.terms_pembayaran or 0), 0)
        debt = models.HutangSupplier(
            nomor_hutang=_nomor_hutang(db),
            supplier_id=supplier.id,
            po_id=transaction.auto_po_id,
            tanggal=transaction.tanggal_belanja or date.today(),
            jatuh_tempo=(transaction.tanggal_belanja or date.today()) + timedelta(days=terms),
            jumlah=debt_amount,
            jumlah_terbayar=Decimal(0),
            sisa=debt_amount,
            status=models.HutangStatus.belum_lunas,
            deskripsi=f"Penyesuaian transaksi belanja #{transaction.nomor_transaksi}",
            created_by=current_user.id,
        )
        db.add(debt)
        db.flush()
        transaction.hutang_id = debt.id
        debt_paid = Decimal(0)

    for detail in transaction.details:
        detail_id = detail.id
        if detail_id not in price_updates and detail_id not in quantity_updates:
            continue
        old_qty = Decimal(str(detail.qty_beli or 0))
        new_qty = quantity_updates.get(detail_id, old_qty)
        price = price_updates.get(detail_id, Decimal(str(detail.harga_satuan or 0)))
        detail.qty_beli = new_qty
        detail.harga_satuan = price
        detail.subtotal = (new_qty * Decimal(str(price))).quantize(Decimal("0.01"))
        for allocation in detail.alokasi:
            if allocation.status == "superseded":
                continue
            allocation.qty_alokasi = updated_allocation_qty.get(
                allocation.id,
                Decimal(str(allocation.qty_alokasi or 0)),
            )
            if detail_id in price_updates:
                allocation.harga_satuan = price
            allocation.subtotal = (
                Decimal(str(allocation.qty_alokasi or 0))
                * Decimal(str(allocation.harga_satuan or 0))
            ).quantize(Decimal("0.01"))
        for allocation in detail.alokasi_tambahan:
            old_detail_qty = old_qty
            if detail_id in quantity_updates and old_detail_qty > 0:
                allocation.qty_alokasi = (
                    Decimal(str(allocation.qty_alokasi or 0))
                    * new_qty / old_detail_qty
                ).quantize(Decimal("0.001"))
            if detail_id in price_updates:
                allocation.harga_satuan = price
            allocation.subtotal = (
                Decimal(str(allocation.qty_alokasi or 0))
                * Decimal(str(allocation.harga_satuan or 0))
            ).quantize(Decimal("0.01"))

    for detail_id, receipt_detail in receipt_audit_by_detail.items():
        detail = details_by_id[detail_id]
        receipt_detail.qty_diterima = detail.qty_beli
        receipt_detail.harga_satuan = detail.harga_satuan
        receipt_detail.subtotal = detail.subtotal
        po_detail = db.get(models.PODetail, receipt_detail.po_detail_id)
        if po_detail:
            receipt_detail.qty_kurang = remaining_qty_by_po_detail.get(
                po_detail.id,
                Decimal(str(receipt_detail.qty_kurang or 0)),
            )

    supplier_changed = transaction.supplier_id != supplier.id
    transaction.total = proposed_total
    transaction.supplier_id = supplier.id
    transaction.supplier_nama = supplier.nama
    if transaction.auto_po_id and supplier_changed:
        for detail in transaction.details:
            for allocation in detail.alokasi:
                if allocation.po_id == transaction.auto_po_id and allocation.po_detail:
                    allocation.po_detail.supplier_id = supplier.id

    if debt:
        debt.supplier_id = supplier.id
        if supplier_changed:
            terms = max(int(supplier.terms_pembayaran or 0), 0)
            debt.tanggal = transaction.tanggal_belanja or debt.tanggal
            debt.jatuh_tempo = debt.tanggal + timedelta(days=terms)
        debt.jumlah = debt_amount
        debt.jumlah_terbayar = debt_paid
        debt.sisa = debt_amount - debt_paid
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0
            else models.HutangStatus.sebagian if debt_paid > 0
            else models.HutangStatus.belum_lunas
        )
        transaction.status = (
            models.BelanjaStatus.lunas if total_paid == proposed_total
            else models.BelanjaStatus.sebagian if total_paid > 0
            else models.BelanjaStatus.draft
        )
    elif transaction.status == models.BelanjaStatus.lunas:
        transaction.status = models.BelanjaStatus.lunas

    db.flush()
    if payload.sync_po_qty and quantity_updates:
        from services.po_supplier_debt import _po_detail_received_qty
        from services.po_invoice_sync import recalculate_invoice_total, sync_invoice_detail_from_po

        po_obj = (
            db.query(models.PurchaseOrder)
            .options(selectinload(models.PurchaseOrder.details))
            .filter(models.PurchaseOrder.id == po_id)
            .first()
        )
        paid_invoice = (
            db.query(models.Invoice.id)
            .filter(
                models.Invoice.po_id == po_id,
                models.Invoice.status == models.InvoiceStatus.paid,
            )
            .first()
        )
        if po_obj and not paid_invoice:
            changed_po_details = set()
            for detail in transaction.details:
                if detail.id not in quantity_updates:
                    continue
                for allocation in detail.alokasi:
                    if allocation.status == "superseded" or allocation.po_id != po_id:
                        continue
                    po_detail = allocation.po_detail
                    if not po_detail or po_detail.id in changed_po_details:
                        continue
                    total_received = _po_detail_received_qty(db, po_detail)
                    if total_received > 0:
                        po_detail.qty = total_received
                        po_detail.subtotal = (
                            total_received * Decimal(str(po_detail.harga_satuan or 0))
                        ).quantize(Decimal("0.01"))
                        changed_po_details.add(po_detail.id)
            if changed_po_details:
                po_obj.total_nilai = sum(
                    Decimal(str(item.qty or 0))
                    * Decimal(str(item.harga_jual or item.harga_satuan or 0))
                    for item in po_obj.details
                )
                unpaid_invoices = (
                    db.query(models.Invoice)
                    .options(selectinload(models.Invoice.details))
                    .filter(
                        models.Invoice.po_id == po_id,
                        models.Invoice.status != models.InvoiceStatus.cancelled,
                        models.Invoice.status != models.InvoiceStatus.paid,
                    )
                    .all()
                )
                detail_map = {item.id: item for item in po_obj.details}
                for inv in unpaid_invoices:
                    for inv_d in inv.details:
                        if inv_d.po_detail_id in changed_po_details:
                            sync_invoice_detail_from_po(inv_d, detail_map[inv_d.po_detail_id])
                    recalculate_invoice_total(db, inv)
                    from routers.invoice import _generate_and_save_pdf
                    _generate_and_save_pdf(inv, db)

    sync_po_and_invoice_from_belanja(
        db,
        list(linked_po_ids),
        current_user.id,
        include_estimates=(
            transaction.auto_po_id is not None
            and transaction.receipt_confirmed_at is None
        ),
    )
    from services.po_supplier_debt import refresh_po_supplier_receipt_statuses
    for target_po in (
        db.query(models.PurchaseOrder)
        .options(selectinload(models.PurchaseOrder.details))
        .filter(models.PurchaseOrder.id.in_(linked_po_ids))
        .all()
    ):
        refresh_po_supplier_receipt_statuses(db, target_po)
    db.commit()
    return {
        "id": transaction.id,
        "total": float(transaction.total or 0),
        "supplier_id": transaction.supplier_id,
        "supplier_nama": supplier.nama,
        "status": transaction.status.value if transaction.status else "draft",
    }


@router.post("/")
def create_belanja(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    """
    Buat transaksi belanja baru.
    payload: {
      tanggal_belanja: str,
      supplier_id: int (optional),
      supplier_nama: str (optional),
      catatan: str (optional),
      details: [
        {
          item_id: int (optional),
          nama_item: str,
          satuan: str,
          qty_beli: float,
          harga_satuan: float,
          alokasi: [
            { po_id: int, qty_alokasi: float, po_detail_id?: int, tambahan?: bool }
          ]
        }
      ]
    }
    """
    tanggal = date.fromisoformat(payload["tanggal_belanja"])
    is_lunas = payload.get("is_lunas", True)
    mutasi_id = payload.get("mutasi_id")
    transfer_mutasi = None
    if mutasi_id is not None:
        try:
            mutasi_id = int(mutasi_id)
        except (TypeError, ValueError):
            raise HTTPException(status_code=422, detail="ID transfer tidak valid.") from None
        transfer_mutasi = db.query(models.MutasiKas).filter(
            models.MutasiKas.id == mutasi_id,
            models.MutasiKas.duplicate_of_id.is_(None),
        ).with_for_update().first()
        if not transfer_mutasi:
            raise HTTPException(status_code=404, detail="Transfer tidak ditemukan.")
        if transfer_mutasi.jenis != "debit" or transfer_mutasi.non_pembelian_kategori:
            raise HTTPException(
                status_code=409,
                detail="Hanya transfer pembelian yang belum diklasifikasikan yang dapat dipakai.",
            )
        has_existing_transaction_link = db.query(
            models.MutasiKasTransaksi.mutasi_kas_id
        ).filter(
            models.MutasiKasTransaksi.mutasi_kas_id == transfer_mutasi.id
        ).first()
        if transfer_mutasi.transaksi_belanja_id or has_existing_transaction_link:
            raise HTTPException(
                status_code=409,
                detail="Transfer sudah ditautkan ke transaksi belanja.",
            )
        if not payload.get("supplier_id") and not payload.get("supplier_nama"):
            raise HTTPException(
                status_code=422,
                detail="Pilih supplier sebelum membuat nota dari transfer.",
            )
        is_lunas = False
    supplier_id = _supplier_id(payload.get("supplier_id"))
    supplier_nama = payload.get("supplier_nama")

    if not supplier_id and supplier_nama:
        supplier = get_or_create_supplier(
            db,
            supplier_nama,
            nama_bank=payload.get("nama_bank_manual"),
            rekening=payload.get("rekening_manual"),
        )
        supplier_id = supplier.id
        supplier_nama = supplier.nama
    elif supplier_id and not db.query(models.Supplier.id).filter(models.Supplier.id == supplier_id).first():
        raise HTTPException(status_code=404, detail="Supplier belanja tidak ditemukan.")

    details = payload.get("details", [])
    if not details:
        raise HTTPException(status_code=400, detail="Tambahkan minimal satu item belanja.")
    _validate_belanja_allocations(db, details)

    supplier_ids = {supplier_id}
    for detail in details:
        detail_supplier_id = _supplier_id(detail.get("supplier_id")) or supplier_id
        if detail_supplier_id:
            supplier_ids.add(int(detail_supplier_id))
    supplier_ids.discard(None)
    suppliers = {
        supplier.id: supplier
        for supplier in db.query(models.Supplier).filter(models.Supplier.id.in_(supplier_ids)).all()
    } if supplier_ids else {}
    if len(suppliers) != len(supplier_ids):
        raise HTTPException(status_code=404, detail="Supplier belanja tidak ditemukan.")

    details_by_supplier = {}
    for detail in details:
        effective_supplier_id = _supplier_id(detail.get("supplier_id")) or supplier_id
        details_by_supplier.setdefault(effective_supplier_id, []).append(detail)

    transfer_po_pairs = set()
    if transfer_mutasi is not None:
        if len(details_by_supplier) != 1 or None in details_by_supplier:
            raise HTTPException(
                status_code=422,
                detail="Nota dari satu transfer harus memakai satu supplier terdaftar.",
            )
        if len(details_by_supplier) != 1 or next(iter(details_by_supplier)) != supplier_id:
            raise HTTPException(
                status_code=422,
                detail="Supplier setiap item harus sama dengan supplier pada nota transfer.",
            )
        for detail in details:
            qty = Decimal(str(detail["qty_beli"]))
            allocated_qty = sum(
                (Decimal(str(allocation.get("qty_alokasi") or 0))
                 for allocation in detail.get("alokasi", [])),
                Decimal(0),
            )
            if qty <= 0 or allocated_qty != qty:
                raise HTTPException(
                    status_code=422,
                    detail="Setiap item nota dari transfer wajib dialokasikan penuh ke PO.",
                )
            for allocation in detail.get("alokasi", []):
                transfer_po_pairs.add((int(allocation["po_id"]), supplier_id))

        linked_po_pairs = set(db.query(
            models.MutasiKasPO.po_id,
            models.MutasiKasPO.supplier_id,
        ).filter(
            models.MutasiKasPO.mutasi_kas_id == transfer_mutasi.id
        ).all())
        if linked_po_pairs and not transfer_po_pairs.issubset(linked_po_pairs):
            raise HTTPException(
                status_code=409,
                detail="Alokasi nota harus mengikuti PO yang sudah ditautkan pada transfer.",
            )

    transactions = []
    affected_po_ids = set()
    for detail_supplier_id, supplier_details in details_by_supplier.items():
        nomor = _nomor_transaksi(db)
        transaction_supplier = suppliers.get(detail_supplier_id)
        transaksi = models.TransaksiBelanja(
            nomor_transaksi=nomor,
            tanggal_belanja=tanggal,
            supplier_id=detail_supplier_id,
            supplier_nama=(transaction_supplier.nama if transaction_supplier else supplier_nama),
            catatan=payload.get("catatan"),
            created_by=current_user.id,
            status=models.BelanjaStatus.lunas if is_lunas else models.BelanjaStatus.draft,
        )
        db.add(transaksi)
        db.flush()

        total = Decimal(0)
        for detail_payload in supplier_details:
            qty_beli = Decimal(str(detail_payload["qty_beli"]))
            harga = Decimal(str(detail_payload["harga_satuan"]))
            subtotal = qty_beli * harga
            total += subtotal
            detail = models.TransaksiBelanjDetail(
                transaksi_id=transaksi.id,
                item_id=detail_payload.get("item_id"),
                nama_item=detail_payload["nama_item"],
                satuan=detail_payload.get("satuan"),
                qty_beli=qty_beli,
                harga_satuan=harga,
                subtotal=subtotal,
            )
            db.add(detail)
            db.flush()

            for allocation in detail_payload.get("alokasi", []):
                _create_po_allocation(db, detail, allocation, harga)
                affected_po_ids.add(int(allocation["po_id"]))

        transaksi.total = total
        transactions.append(transaksi)

        if not is_lunas and detail_supplier_id:
            from datetime import timedelta
            tx_po_ids = {
                int(allocation["po_id"])
                for detail_payload in supplier_details
                for allocation in detail_payload.get("alokasi", [])
                if allocation.get("po_id")
            }
            hutang = models.HutangSupplier(
                nomor_hutang=_nomor_hutang(db),
                supplier_id=detail_supplier_id,
                po_id=next(iter(tx_po_ids)) if len(tx_po_ids) == 1 else None,
                tanggal=tanggal,
                jatuh_tempo=tanggal + timedelta(days=3),
                jumlah=total,
                sisa=total,
                deskripsi=f"Hutang otomatis dari belanja #{nomor}",
                created_by=current_user.id,
            )
            db.add(hutang)
            db.flush()
            transaksi.hutang_id = hutang.id

    db.flush()
    if affected_po_ids:
        sync_po_and_invoice_from_belanja(db, list(affected_po_ids), current_user.id)
        _sync_affected_po_estimates(db, affected_po_ids, current_user.id)

    if transfer_mutasi is not None:
        if len(transactions) != 1:
            raise HTTPException(
                status_code=422,
                detail="Satu transfer harus menghasilkan tepat satu transaksi belanja.",
            )
        transaction = transactions[0]
        debt = db.query(models.HutangSupplier).filter(
            models.HutangSupplier.id == transaction.hutang_id
        ).with_for_update().first()
        if not debt:
            raise HTTPException(
                status_code=409,
                detail="Tidak dapat mencatat pembayaran transfer tanpa hutang supplier.",
            )
        transfer_amount = Decimal(str(transfer_mutasi.jumlah)).quantize(Decimal("0.01"))
        outstanding = max(Decimal(str(debt.sisa or 0)), Decimal(0))
        payment_amount = min(transfer_amount, outstanding)
        if payment_amount <= 0:
            raise HTTPException(
                status_code=422,
                detail="Nominal transfer tidak memiliki nilai yang dapat dialokasikan ke nota.",
            )
        debt.jumlah_terbayar = Decimal(str(debt.jumlah_terbayar or 0)) + payment_amount
        debt.sisa = max(Decimal(str(debt.jumlah or 0)) - debt.jumlah_terbayar, Decimal(0))
        debt.status = (
            models.HutangStatus.lunas if debt.sisa == 0
            else models.HutangStatus.sebagian
        )
        transaction.status = (
            models.BelanjaStatus.lunas if debt.sisa == 0
            else models.BelanjaStatus.sebagian
        )
        db.add(models.PembayaranHutang(
            hutang_id=debt.id,
            tanggal_bayar=transfer_mutasi.tanggal,
            jumlah_bayar=payment_amount,
            metode="transfer",
            referensi=f"Mutasi kas #{transfer_mutasi.id}",
            catatan="Pembayaran dicatat bersama nota yang dibuat dari transfer.",
            created_by=current_user.id,
        ))
        difference = transfer_amount - payment_amount
        db.add(models.MutasiKasTransaksi(
            mutasi_kas_id=transfer_mutasi.id,
            transaksi_belanja_id=transaction.id,
            jumlah_dialokasikan=payment_amount,
            catatan_selisih=(
                f"Selisih Rp {abs(difference):.2f}; transfer dan nilai nota berbeda."
                if difference else None
            ),
        ))
        db.add_all([
            models.MutasiKasPO(
                mutasi_kas_id=transfer_mutasi.id,
                po_id=po_id,
                supplier_id=linked_supplier_id,
            )
            for po_id, linked_supplier_id in transfer_po_pairs
            if (po_id, linked_supplier_id) not in linked_po_pairs
        ])
        db.add(models.MutasiKasAuditLog(
            mutasi_kas_id=transfer_mutasi.id,
            mutasi_fingerprint=transfer_mutasi.fingerprint,
            action="create_note_from_transfer",
            source="manual",
            actor_id=current_user.id,
            jumlah=transfer_mutasi.jumlah,
            details=json.dumps({
                "transaksi_id": transaction.id,
                "tanggal_nota": tanggal.isoformat(),
                "jumlah_dibayar": str(payment_amount),
                "jumlah_nota": str(transaction.total),
                "po_ids": sorted(po_id for po_id, _ in transfer_po_pairs),
            }),
        ))

    db.commit()
    for transaksi in transactions:
        db.refresh(transaksi)
    return {
        "id": transactions[0].id,
        "nomor_transaksi": transactions[0].nomor_transaksi,
        "total": float(sum((Decimal(str(t.total or 0)) for t in transactions), Decimal(0))),
        "transactions": [
            {"id": t.id, "nomor_transaksi": t.nomor_transaksi, "supplier_id": t.supplier_id, "total": float(t.total or 0)}
            for t in transactions
        ],
    }


def _reconcile_transaction_receipts(db: Session, transaction: models.TransaksiBelanja, affected_po_ids: set[int]) -> None:
    """Keep PO supplier receipt rows and statuses aligned after editing a purchase transaction."""
    from services.po_supplier_debt import refresh_po_supplier_receipt_statuses

    receipts = (
        db.query(models.POSupplierReceipt)
        .filter(models.POSupplierReceipt.transaksi_id == transaction.id)
        .all()
    )
    if receipts:
        receipt_ids = [receipt.id for receipt in receipts]
        receipt_details = (
            db.query(models.POSupplierReceiptDetail)
            .filter(models.POSupplierReceiptDetail.receipt_id.in_(receipt_ids))
            .all()
        )
        alloc_rows = (
            db.query(models.BelanjaPOAlokasi)
            .join(
                models.TransaksiBelanjDetail,
                models.TransaksiBelanjDetail.id == models.BelanjaPOAlokasi.detail_id,
            )
            .filter(
                models.TransaksiBelanjDetail.transaksi_id == transaction.id,
                models.BelanjaPOAlokasi.status != "superseded",
            )
            .all()
        )
        alloc_by_po_detail = {}
        for alloc in alloc_rows:
            entry = alloc_by_po_detail.setdefault(
                alloc.po_detail_id,
                {"qty": Decimal(0), "subtotal": Decimal(0), "price": Decimal(0)},
            )
            entry["qty"] += Decimal(str(alloc.qty_alokasi or 0))
            entry["subtotal"] += Decimal(str(alloc.subtotal or 0))
            entry["price"] = Decimal(str(alloc.harga_satuan or 0))

        extra_names = {
            (row[0] or "").strip().casefold()
            for row in db.query(models.TransaksiBelanjDetail.nama_item)
            .join(
                models.BelanjaPOTambahan,
                models.BelanjaPOTambahan.detail_id == models.TransaksiBelanjDetail.id,
            )
            .filter(models.TransaksiBelanjDetail.transaksi_id == transaction.id)
            .all()
        }

        receipt_rows_by_po_detail = {}
        for receipt_detail in receipt_details:
            if receipt_detail.po_detail_id is None:
                name_key = (receipt_detail.nama_item or "").strip().casefold()
                if name_key not in extra_names:
                    db.delete(receipt_detail)
                continue
            alloc_info = alloc_by_po_detail.get(receipt_detail.po_detail_id)
            if not alloc_info or alloc_info["qty"] <= 0:
                db.delete(receipt_detail)
                continue
            receipt_rows_by_po_detail.setdefault(
                receipt_detail.po_detail_id, []
            ).append(receipt_detail)

        for po_detail_id, rows in receipt_rows_by_po_detail.items():
            if len(rows) != 1:
                continue
            alloc_info = alloc_by_po_detail[po_detail_id]
            row = rows[0]
            factor = Decimal(str(row.faktor_konversi or 1))
            if factor <= 0:
                factor = Decimal(1)
            row.qty_diterima = (alloc_info["qty"] / factor).quantize(Decimal("0.001"))
            row.subtotal = alloc_info["subtotal"].quantize(Decimal("0.01"))
            if row.qty_diterima > 0:
                row.harga_satuan = (row.subtotal / row.qty_diterima).quantize(Decimal("0.01"))

        db.flush()
        for receipt in receipts:
            remaining = db.query(models.POSupplierReceiptDetail.id).filter(
                models.POSupplierReceiptDetail.receipt_id == receipt.id
            ).first()
            if not remaining:
                db.delete(receipt)

    po_ids = set(affected_po_ids)
    if transaction.auto_po_id:
        po_ids.add(transaction.auto_po_id)
    if po_ids:
        pos = (
            db.query(models.PurchaseOrder)
            .options(selectinload(models.PurchaseOrder.details))
            .filter(models.PurchaseOrder.id.in_(po_ids))
            .all()
        )
        for po in pos:
            refresh_po_supplier_receipt_statuses(db, po)


@router.put("/{transaksi_id}")
def update_belanja(
    transaksi_id: int,
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    t = db.query(models.TransaksiBelanja).filter(models.TransaksiBelanja.id == transaksi_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")

    details_payload = payload.get("details", [])
    if not details_payload:
        raise HTTPException(status_code=400, detail="Tambahkan minimal satu item belanja.")
    _validate_belanja_allocations(db, details_payload, transaksi_id=transaksi_id)
    
    is_lunas = payload.get("is_lunas", t.status == models.BelanjaStatus.lunas)
    
    tanggal = date.fromisoformat(payload["tanggal_belanja"])
    supplier_id = _supplier_id(payload.get("supplier_id"))
    supplier_nama = payload.get("supplier_nama")
    
    if not supplier_id and supplier_nama:
        supplier = get_or_create_supplier(db, supplier_nama)
        supplier_id = supplier.id
        supplier_nama = supplier.nama
    elif supplier_id and not db.query(models.Supplier.id).filter(models.Supplier.id == supplier_id).first():
        raise HTTPException(status_code=404, detail="Supplier belanja tidak ditemukan.")

    t.tanggal_belanja = tanggal
    t.supplier_id = supplier_id
    t.supplier_nama = supplier_nama
    t.catatan = payload.get("catatan", t.catatan)
    t.status = models.BelanjaStatus.lunas if is_lunas else models.BelanjaStatus.draft
    
    # Kumpulkan po_id lama sebelum alokasi dihapus
    affected_po_ids = set()
    if t.auto_po_id:
        affected_po_ids.add(t.auto_po_id)
    existing_detail_ids = [detail.id for detail in t.details]
    for detail in t.details:
        for alok in detail.alokasi:
            affected_po_ids.add(alok.po_id)
        for alok in detail.alokasi_tambahan:
            affected_po_ids.add(alok.po_id)
        db.query(models.BelanjaPOAlokasi).filter(models.BelanjaPOAlokasi.detail_id == detail.id).delete()
    if existing_detail_ids:
        db.query(models.BelanjaPOTambahan).filter(
            models.BelanjaPOTambahan.detail_id.in_(existing_detail_ids)
        ).delete(synchronize_session=False)
    db.query(models.TransaksiBelanjDetail).filter(models.TransaksiBelanjDetail.transaksi_id == t.id).delete()
    
    db.flush()

    total = Decimal(0)
    for d in details_payload:
        qty_beli = Decimal(str(d["qty_beli"]))
        harga = Decimal(str(d["harga_satuan"]))
        subtotal = qty_beli * harga
        total += subtotal

        detail = models.TransaksiBelanjDetail(
            transaksi_id=t.id,
            item_id=d.get("item_id"),
            nama_item=d["nama_item"],
            satuan=d.get("satuan"),
            qty_beli=qty_beli,
            harga_satuan=harga,
            subtotal=subtotal,
        )
        db.add(detail)
        db.flush()

        # Simpan alokasi ke PO
        for alok in d.get("alokasi", []):
            _create_po_allocation(db, detail, alok, harga)
            affected_po_ids.add(int(alok["po_id"]))

    t.total = total

    # Sinkronisasi harga aktual beli ke PO, Invoice, dan MasterHarga
    db.flush()
    _reconcile_transaction_receipts(db, t, affected_po_ids)
    if affected_po_ids:
        sync_po_and_invoice_from_belanja(db, list(affected_po_ids), current_user.id)
        _sync_affected_po_estimates(db, affected_po_ids, current_user.id)

    # Logika Hutang
    if t.hutang_id:
        hutang = db.query(models.HutangSupplier).filter(models.HutangSupplier.id == t.hutang_id).first()
        if hutang:
            if is_lunas:
                # Transaksi diubah menjadi LUNAS
                if hutang.status != models.HutangStatus.lunas:
                    sisa_bayar = Decimal(str(hutang.sisa))
                    if sisa_bayar > 0:
                        pembayaran = models.PembayaranHutang(
                            hutang_id=hutang.id,
                            tanggal_bayar=date.today(),
                            jumlah_bayar=sisa_bayar,
                            metode="transfer",
                            catatan=f"Pelunasan otomatis dari edit transaksi belanja #{t.nomor_transaksi}",
                            created_by=current_user.id,
                        )
                        db.add(pembayaran)
                    hutang.jumlah_terbayar = Decimal(str(hutang.jumlah))
                    hutang.sisa = Decimal(0)
                    hutang.status = models.HutangStatus.lunas
            else:
                sudah_dibayar = Decimal(str(hutang.jumlah_terbayar or 0))
                if total < sudah_dibayar:
                    raise HTTPException(
                        status_code=400, 
                        detail=f"Gagal mengedit. Total belanja baru ({total}) lebih kecil dari cicilan hutang yang sudah dibayarkan ({sudah_dibayar})."
                    )
                
                hutang.jumlah = total
                hutang.sisa = total - sudah_dibayar
                hutang.supplier_id = supplier_id
                if hutang.sisa <= 0:
                    hutang.status = models.HutangStatus.lunas
                elif sudah_dibayar > 0:
                    hutang.status = models.HutangStatus.sebagian
                else:
                    hutang.status = models.HutangStatus.belum_lunas
                db.add(hutang)
    else:
        # Jika sebelumnya lunas, tapi edit jadi hutang
        if not is_lunas and supplier_id:
            from datetime import timedelta
            nomor_ht = _nomor_hutang(db)
            tempo = tanggal + timedelta(days=3)
            tx_po_ids = {
                int(alok["po_id"])
                for d in details_payload
                for alok in d.get("alokasi", [])
                if alok.get("po_id")
            }
            if t.auto_po_id:
                tx_po_ids.add(t.auto_po_id)
            hutang = models.HutangSupplier(
                nomor_hutang=nomor_ht,
                supplier_id=supplier_id,
                po_id=next(iter(tx_po_ids)) if len(tx_po_ids) == 1 else None,
                tanggal=tanggal,
                jatuh_tempo=tempo,
                jumlah=total,
                sisa=total,
                deskripsi=f"Hutang otomatis dari belanja #{t.nomor_transaksi} (hasil edit)",
                created_by=current_user.id,
            )
            db.add(hutang)
            db.flush()
            t.hutang_id = hutang.id

    db.commit()
    db.refresh(t)
    return {"id": t.id, "nomor_transaksi": t.nomor_transaksi, "total": float(total)}


@router.delete("/{transaksi_id}")
def delete_belanja(
    transaksi_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    t = db.query(models.TransaksiBelanja).filter(models.TransaksiBelanja.id == transaksi_id).first()
    if not t:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")
    
    if t.hutang_id:
        hutang = db.query(models.HutangSupplier).filter(models.HutangSupplier.id == t.hutang_id).first()
        if hutang:
            # Hapus riwayat pembayaran sebelum hutang agar koreksi transaksi
            # belanja juga membersihkan seluruh data hutang turunannya.
            db.query(models.PembayaranHutang).filter(
                models.PembayaranHutang.hutang_id == hutang.id
            ).delete(synchronize_session=False)
            db.delete(hutang)

    affected_po_ids = set()
    if t.auto_po_id:
        affected_po_ids.add(t.auto_po_id)
    for detail in t.details:
        for alok in detail.alokasi:
            affected_po_ids.add(alok.po_id)
        for alok in detail.alokasi_tambahan:
            affected_po_ids.add(alok.po_id)

    receipt_ids = [
        row[0]
        for row in db.query(models.POSupplierReceipt.id).filter(
            models.POSupplierReceipt.transaksi_id == t.id
        ).all()
    ]
    if receipt_ids:
        db.query(models.POSupplierReceiptDetail).filter(
            models.POSupplierReceiptDetail.receipt_id.in_(receipt_ids)
        ).delete(synchronize_session=False)
        db.query(models.POSupplierReceipt).filter(
            models.POSupplierReceipt.id.in_(receipt_ids)
        ).delete(synchronize_session=False)

    db.delete(t)
    db.flush()

    if affected_po_ids:
        from services.po_supplier_debt import refresh_po_supplier_receipt_statuses
        pos = (
            db.query(models.PurchaseOrder)
            .options(selectinload(models.PurchaseOrder.details))
            .filter(models.PurchaseOrder.id.in_(affected_po_ids))
            .all()
        )
        for po in pos:
            refresh_po_supplier_receipt_statuses(db, po)
        sync_po_and_invoice_from_belanja(db, list(affected_po_ids), current_user.id)

    db.commit()
    return {"message": "Transaksi dihapus"}


@router.post("/{transaksi_id}/bayar")
def bayar_belanja(
    transaksi_id: int,
    payload: Optional[dict] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    """
    Tandai transaksi sebagai lunas dan otomatis catat pelunasan hutang ke supplier jika ada.
    payload: { catatan_bayar: str (optional), metode: str (optional) }
    """
    t = (
        db.query(models.TransaksiBelanja)
        .options(joinedload(models.TransaksiBelanja.supplier))
        .filter(models.TransaksiBelanja.id == transaksi_id)
        .first()
    )
    if not t:
        raise HTTPException(status_code=404, detail="Transaksi tidak ditemukan")
    if t.status == models.BelanjaStatus.lunas:
        raise HTTPException(status_code=400, detail="Sudah lunas")

    t.status = models.BelanjaStatus.lunas

    if t.hutang_id:
        hutang = db.query(models.HutangSupplier).filter(models.HutangSupplier.id == t.hutang_id).first()
        if hutang and hutang.status != models.HutangStatus.lunas:
            sisa_bayar = Decimal(str(hutang.sisa))
            if sisa_bayar > 0:
                catatan = (payload or {}).get("catatan_bayar") or f"Pelunasan dari transaksi belanja #{t.nomor_transaksi}"
                metode = (payload or {}).get("metode") or "transfer"
                pembayaran = models.PembayaranHutang(
                    hutang_id=hutang.id,
                    tanggal_bayar=date.today(),
                    jumlah_bayar=sisa_bayar,
                    metode=metode,
                    catatan=catatan,
                    created_by=current_user.id,
                )
                db.add(pembayaran)

            hutang.jumlah_terbayar = Decimal(str(hutang.jumlah))
            hutang.sisa = Decimal(0)
            hutang.status = models.HutangStatus.lunas

    db.commit()
    return {"message": "Transaksi ditandai lunas", "total": float(t.total)}


def sync_hutang_belanja_lunas(db: Session, actor_id=None):
    """Apply only debt/status repairs proven by matching linked totals and payments."""
    from services.laporan_keuangan import apply_safe_debt_status_repairs

    synced = apply_safe_debt_status_repairs(db, actor_id=actor_id)
    if synced:
        print(f"✅ Auto-synced {len(synced)} safe hutang/transaksi groups")
    return len(synced)


@router.post("/sync-po-hutang")
def sync_po_belanja_hutang(
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_admin),
):
    """Sinkronkan tanggal nota rekonsiliasi, estimasi PO, dan status hutang-belanja."""
    from services.po_supplier_debt import (
        create_provisional_supplier_purchases,
        refresh_po_supplier_receipt_statuses,
    )

    po_ids = [
        row[0]
        for row in db.query(models.TransaksiBelanja.auto_po_id)
        .filter(models.TransaksiBelanja.auto_po_id.isnot(None))
        .distinct()
        .all()
    ]
    synced_pos = 0
    if po_ids:
        pos = (
            db.query(models.PurchaseOrder)
            .options(selectinload(models.PurchaseOrder.details))
            .filter(
                models.PurchaseOrder.id.in_(po_ids),
                models.PurchaseOrder.status.in_((
                    models.POStatus.approved,
                    models.POStatus.delivered,
                    models.POStatus.invoiced,
                )),
            )
            .all()
        )
        for po in pos:
            create_provisional_supplier_purchases(db, po, current_user.id)
            refresh_po_supplier_receipt_statuses(db, po)
            synced_pos += 1
    db.flush()
    synced_debts = sync_hutang_belanja_lunas(db, current_user.id)
    db.commit()
    return {
        "message": f"Sinkronisasi selesai ({synced_pos} PO diperiksa, {synced_debts} status hutang/belanja diselaraskan).",
        "synced_pos": synced_pos,
        "synced_debts": synced_debts,
    }


@router.post("/konsolidasi-hutang")
def konsolidasi_hutang_supplier(
    payload: dict,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(auth.require_roles(
        models.UserRole.admin, models.UserRole.super_admin, models.UserRole.finance
    )),
):
    """
    Konsolidasi beberapa transaksi belanja ke satu supplier menjadi satu hutang.
    payload: { supplier_id: int, transaksi_ids: [int, ...], jatuh_tempo: str (optional) }
    """
    supplier_id = payload.get("supplier_id")
    transaksi_ids = payload.get("transaksi_ids", [])
    if not transaksi_ids:
        raise HTTPException(status_code=400, detail="Pilih minimal satu transaksi")

    requested_ids = set(transaksi_ids)
    transaksis = db.query(models.TransaksiBelanja).filter(
        models.TransaksiBelanja.id.in_(transaksi_ids),
        models.TransaksiBelanja.supplier_id == supplier_id,
        models.TransaksiBelanja.hutang_id == None,
    ).all()

    if len(transaksis) != len(requested_ids):
        raise HTTPException(
            status_code=400,
            detail="Semua transaksi harus milik supplier tersebut dan belum tertaut hutang",
        )
    if not transaksis:
        raise HTTPException(status_code=400, detail="Tidak ada transaksi yang bisa dikonsolidasi")
    if any(t.status == models.BelanjaStatus.lunas for t in transaksis):
        raise HTTPException(
            status_code=400,
            detail="Transaksi lunas tidak dapat dikonsolidasi menjadi hutang baru",
        )

    total_hutang = sum(t.total for t in transaksis)
    nomor = _nomor_hutang(db)
    jatuh_tempo_str = payload.get("jatuh_tempo")
    jatuh_tempo = date.fromisoformat(jatuh_tempo_str) if jatuh_tempo_str else None

    hutang = models.HutangSupplier(
        nomor_hutang=nomor,
        supplier_id=supplier_id,
        tanggal=date.today(),
        jatuh_tempo=jatuh_tempo,
        jumlah=total_hutang,
        sisa=total_hutang,
        deskripsi=f"Konsolidasi {len(transaksis)} transaksi belanja",
        created_by=current_user.id,
    )
    db.add(hutang)
    db.flush()

    # Link transaksi ke hutang
    for t in transaksis:
        t.hutang_id = hutang.id
        t.status = models.BelanjaStatus.draft

    db.commit()
    db.refresh(hutang)
    return {
        "message": f"{len(transaksis)} transaksi dikonsolidasi menjadi 1 hutang",
        "nomor_hutang": hutang.nomor_hutang,
        "total": float(total_hutang),
        "hutang_id": hutang.id,
    }


def _serialize_transaksi(
    t: models.TransaksiBelanja,
    detail: bool = False,
    receipts: Optional[list] = None,
) -> dict:
    receipt_numbers = []
    if t.nomor_nota_supplier:
        receipt_numbers.append(t.nomor_nota_supplier)
    for receipt in (receipts or []):
        if getattr(receipt, "nomor_nota", None) and receipt.nomor_nota not in receipt_numbers:
            receipt_numbers.append(receipt.nomor_nota)
    auto_po = getattr(t, "auto_po", None)
    hutang = getattr(t, "hutang", None)
    hari_terlambat = (
        max((t.created_at.date() - t.tanggal_belanja).days, 0)
        if t.created_at and t.tanggal_belanja else 0
    )
    result = {
        "id": t.id,
        "nomor_transaksi": t.nomor_transaksi,
        "tanggal_belanja": str(t.tanggal_belanja),
        "supplier_id": t.supplier_id,
        "supplier_nama": t.supplier.nama if t.supplier else t.supplier_nama,
        "total": float(t.total or 0),
        "status": t.status.value if t.status else "draft",
        "auto_po_id": t.auto_po_id,
        "auto_po_nomor": auto_po.nomor_po if auto_po else None,
        "auto_po_tanggal": str(auto_po.tanggal_po) if (auto_po and auto_po.tanggal_po) else None,
        "auto_po_dapur_id": auto_po.dapur_id if auto_po else None,
        "auto_po_dapur": auto_po.dapur.nama if (auto_po and auto_po.dapur) else None,
        "nomor_nota_supplier": t.nomor_nota_supplier,
        "receipt_numbers": receipt_numbers,
        "receipt_confirmed_at": t.receipt_confirmed_at.isoformat() if t.receipt_confirmed_at else None,
        "receipt_status": t.receipt_status or "pending",
        "is_estimasi": t.auto_po_id is not None and t.receipt_confirmed_at is None,
        "catatan": t.catatan,
        "hutang_id": t.hutang_id,
        "hutang_nomor": hutang.nomor_hutang if hutang else None,
        "hutang_status": hutang.status.value if (hutang and hutang.status) else None,
        "hutang_jumlah": float(hutang.jumlah or 0) if hutang else None,
        "hutang_sisa": float(hutang.sisa or 0) if hutang else None,
        "created_at": str(t.created_at) if t.created_at else None,
        "hari_terlambat_input": hari_terlambat,
        "diinput_terlambat": hari_terlambat > LATE_NOTE_WARNING_DAYS,
        "ambang_input_terlambat_hari": LATE_NOTE_WARNING_DAYS,
        "details": [],
    }
    for d in (t.details if detail else ()):
        detail_data = {
            "id": d.id,
            "item_id": d.item_id,
            "nama_item": d.nama_item,
            "satuan": d.satuan,
            "qty_beli": float(d.qty_beli or 0),
            "harga_satuan": float(d.harga_satuan or 0),
            "subtotal": float(d.subtotal or 0),
            "alokasi": [],
        }
        for a in (d.alokasi or []):
            detail_data["alokasi"].append({
                "id": a.id,
                "po_id": a.po_id,
                "nomor_po": a.po.nomor_po if a.po else None,
                "tanggal_po": str(a.po.tanggal_po) if a.po else None,
                "dapur": a.po.dapur.nama if (a.po and a.po.dapur) else None,
                "dapur_id": a.po.dapur_id if a.po else None,
                "po_detail_id": a.po_detail_id,
                "satuan_po": a.po_detail.satuan if a.po_detail else None,
                "qty_alokasi": float(a.qty_alokasi or 0),
                "harga_satuan": float(a.harga_satuan or 0),
                "subtotal": float(a.subtotal or 0),
                "status": a.status,
            })
        for a in (d.alokasi_tambahan or []):
            detail_data["alokasi"].append({
                "id": a.id,
                "po_id": a.po_id,
                "nomor_po": a.po.nomor_po if a.po else None,
                "tanggal_po": str(a.po.tanggal_po) if a.po else None,
                "dapur": a.po.dapur.nama if (a.po and a.po.dapur) else None,
                "dapur_id": a.po.dapur_id if a.po else None,
                "po_detail_id": None,
                "satuan_po": d.satuan,
                "qty_alokasi": float(a.qty_alokasi or 0),
                "harga_satuan": float(a.harga_satuan or 0),
                "subtotal": float(a.subtotal or 0),
                "tambahan": True,
            })
        result["details"].append(detail_data)
    return result
