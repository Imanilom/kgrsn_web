from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy.orm import Session

import models


def merge_supplier_debts(
    db: Session,
    debt_ids: set[int],
    target_supplier: models.Supplier,
    preferred_debt_id: int | None = None,
) -> models.HutangSupplier:
    debts = db.query(models.HutangSupplier).filter(
        models.HutangSupplier.id.in_(debt_ids)
    ).order_by(models.HutangSupplier.id).all()
    if len(debts) != len(debt_ids):
        raise HTTPException(
            status_code=409,
            detail="Ada transaksi dengan data hutang yang tidak ditemukan; penggabungan dibatalkan.",
        )

    keeper = next(
        (debt for debt in debts if debt.id == preferred_debt_id),
        debts[0],
    )
    if len(debts) > 1:
        keeper.jumlah = sum(
            (Decimal(str(debt.jumlah or 0)) for debt in debts),
            Decimal(0),
        )
        keeper.jumlah_terbayar = sum(
            (Decimal(str(debt.jumlah_terbayar or 0)) for debt in debts),
            Decimal(0),
        )
        keeper.sisa = sum(
            (Decimal(str(debt.sisa or 0)) for debt in debts),
            Decimal(0),
        )
        for debt in debts:
            if debt.id == keeper.id:
                continue
            db.query(models.PembayaranHutang).filter(
                models.PembayaranHutang.hutang_id == debt.id
            ).update(
                {models.PembayaranHutang.hutang_id: keeper.id},
                synchronize_session=False,
            )
            db.query(models.TransaksiBelanja).filter(
                models.TransaksiBelanja.hutang_id == debt.id
            ).update(
                {models.TransaksiBelanja.hutang_id: keeper.id},
                synchronize_session=False,
            )
            db.delete(debt)
        db.flush()

    keeper.supplier_id = target_supplier.id
    if keeper.sisa <= 0 and keeper.jumlah > 0:
        keeper.status = models.HutangStatus.lunas
    elif keeper.jumlah_terbayar > 0:
        keeper.status = models.HutangStatus.sebagian
    else:
        keeper.status = models.HutangStatus.belum_lunas
    return keeper


def merge_automatic_purchase(
    db: Session,
    source_transaction: models.TransaksiBelanja,
    target_transaction: models.TransaksiBelanja,
    target_supplier: models.Supplier,
) -> None:
    source_total = Decimal(str(source_transaction.total or 0))
    target_total = Decimal(str(target_transaction.total or 0))
    target_transaction.total = target_total + source_total
    target_transaction.supplier_nama = target_supplier.nama
    if not target_transaction.nomor_nota_supplier:
        target_transaction.nomor_nota_supplier = source_transaction.nomor_nota_supplier
    elif source_transaction.nomor_nota_supplier:
        note = f"Nota tambahan yang digabung: {source_transaction.nomor_nota_supplier}"
        target_transaction.catatan = "\n".join(
            value for value in (target_transaction.catatan, note) if value
        )
    transaction_note = (
        f"Transaksi {source_transaction.nomor_transaksi} digabung "
        f"ke {target_transaction.nomor_transaksi}."
    )
    if source_transaction.catatan:
        transaction_note = f"{transaction_note} {source_transaction.catatan}"
    target_transaction.catatan = "\n".join(
        value for value in (target_transaction.catatan, transaction_note) if value
    )

    transaction_statuses = {target_transaction.status, source_transaction.status}
    receipt_statuses = {
        target_transaction.receipt_status or "pending",
        source_transaction.receipt_status or "pending",
    }
    target_transaction.receipt_status = (
        "confirmed" if receipt_statuses == {"confirmed"}
        else "partial" if receipt_statuses != {"pending"}
        else "pending"
    )
    timestamps = [
        value for value in (
            target_transaction.receipt_confirmed_at,
            source_transaction.receipt_confirmed_at,
        ) if value
    ]
    if timestamps:
        target_transaction.receipt_confirmed_at = min(timestamps)
    finalized_timestamps = [
        value for value in (
            target_transaction.receipt_finalized_at,
            source_transaction.receipt_finalized_at,
        ) if value
    ]
    target_transaction.receipt_finalized_at = (
        max(finalized_timestamps)
        if target_transaction.receipt_status == "confirmed" and finalized_timestamps
        else None
    )

    db.query(models.TransaksiBelanjDetail).filter(
        models.TransaksiBelanjDetail.transaksi_id == source_transaction.id
    ).update(
        {models.TransaksiBelanjDetail.transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.transaksi_id == source_transaction.id
    ).update(
        {models.POSupplierReceipt.transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.POSupplierReceipt).filter(
        models.POSupplierReceipt.transaksi_id == target_transaction.id
    ).update(
        {models.POSupplierReceipt.supplier_id: target_supplier.id},
        synchronize_session=False,
    )
    db.query(models.PerubahanHargaLog).filter(
        models.PerubahanHargaLog.sumber_transaksi_id == source_transaction.id
    ).update(
        {models.PerubahanHargaLog.sumber_transaksi_id: target_transaction.id},
        synchronize_session=False,
    )
    db.query(models.MutasiKas).filter(
        models.MutasiKas.transaksi_belanja_id == source_transaction.id
    ).update(
        {models.MutasiKas.transaksi_belanja_id: target_transaction.id},
        synchronize_session=False,
    )
    source_cash_links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.transaksi_belanja_id == source_transaction.id
    ).all()
    for cash_link in source_cash_links:
        target_cash_link = db.query(models.MutasiKasTransaksi).filter(
            models.MutasiKasTransaksi.mutasi_kas_id == cash_link.mutasi_kas_id,
            models.MutasiKasTransaksi.transaksi_belanja_id == target_transaction.id,
        ).first()
        if target_cash_link:
            db.delete(cash_link)
        else:
            cash_link.transaksi_belanja_id = target_transaction.id

    debt_ids = {
        debt_id for debt_id in (
            target_transaction.hutang_id,
            source_transaction.hutang_id,
        ) if debt_id is not None
    }
    if debt_ids:
        keeper = merge_supplier_debts(
            db,
            debt_ids,
            target_supplier,
            preferred_debt_id=target_transaction.hutang_id,
        )
        target_transaction.hutang_id = keeper.id
        target_transaction.status = (
            models.BelanjaStatus.lunas if keeper.status == models.HutangStatus.lunas
            else models.BelanjaStatus.sebagian
            if keeper.status == models.HutangStatus.sebagian
            else models.BelanjaStatus.draft
        )
    elif transaction_statuses == {models.BelanjaStatus.lunas}:
        target_transaction.status = models.BelanjaStatus.lunas
    elif models.BelanjaStatus.sebagian in transaction_statuses:
        target_transaction.status = models.BelanjaStatus.sebagian
    else:
        target_transaction.status = models.BelanjaStatus.draft

    db.delete(source_transaction)
