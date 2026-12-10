from datetime import datetime
from decimal import Decimal

from sqlalchemy.orm import Session

import models


def recalculate_invoice_total(db: Session, invoice: models.Invoice) -> Decimal:
    total = sum(
        (Decimal(str(detail.subtotal or 0)) for detail in invoice.details),
        Decimal(0),
    )
    receivable = db.query(models.PiutangDapur).filter(
        models.PiutangDapur.invoice_id == invoice.id
    ).first()
    if receivable:
        paid = Decimal(str(receivable.jumlah_terbayar or 0))
        if paid > total:
            raise ValueError(
                "Perubahan invoice membuat total lebih kecil dari pembayaran piutang yang sudah diterima."
            )
        receivable.jumlah = total
        receivable.sisa = total - paid
        receivable.status = (
            models.PiutangStatus.lunas if receivable.sisa == 0
            else models.PiutangStatus.sebagian if paid > 0
            else models.PiutangStatus.belum_lunas
        )
        if receivable.sisa == 0 and total > 0:
            invoice.status = models.InvoiceStatus.paid
            invoice.paid_at = invoice.paid_at or datetime.now()

    invoice.subtotal = total
    invoice.total = total
    return total


def sync_invoice_detail_from_po(
    invoice_detail: models.InvoiceDetail,
    po_detail: models.PODetail,
) -> None:
    quantity = Decimal(str(po_detail.qty or 0))
    invoice_detail.nama_item = (
        po_detail.nama_item_raw
        or (po_detail.item.nama_item if po_detail.item else invoice_detail.nama_item)
    )
    invoice_detail.qty = quantity
    invoice_detail.qty_po = quantity
    invoice_detail.satuan = po_detail.satuan
    invoice_detail.harga_beli = Decimal(str(po_detail.harga_satuan or 0))
    invoice_detail.harga_jual = Decimal(str(
        po_detail.harga_jual or po_detail.harga_satuan or 0
    ))
    invoice_detail.subtotal = quantity * invoice_detail.harga_jual
