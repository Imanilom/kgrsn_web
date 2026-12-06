"""Dry-run or apply conservative duplicate marking for imported cash mutations."""
import argparse
import json
from collections import defaultdict
from decimal import Decimal

import models
from database import SessionLocal


def _identity_group(mutasi):
    return (
        mutasi.tanggal,
        mutasi.jenis,
        Decimal(str(mutasi.jumlah)).quantize(Decimal("0.01")),
        (
            Decimal(str(mutasi.saldo)).quantize(Decimal("0.01"))
            if mutasi.saldo is not None else None
        ),
    )


def find_duplicate_groups(db):
    mutations = db.query(models.MutasiKas).filter(
        models.MutasiKas.duplicate_of_id.is_(None)
    ).order_by(models.MutasiKas.id).all()
    transaction_matches = {
        row[0] for row in db.query(models.MutasiKasTransaksi.mutasi_kas_id).distinct()
    }
    po_matches = {
        row[0] for row in db.query(models.MutasiKasPO.mutasi_kas_id).distinct()
    }
    groups = defaultdict(list)
    for mutasi in mutations:
        groups[_identity_group(mutasi)].append(mutasi)

    duplicates = []
    for identity, rows in groups.items():
        known_time_groups = defaultdict(list)
        without_time = []
        for mutasi in rows:
            if mutasi.waktu is None:
                without_time.append(mutasi)
            else:
                known_time_groups[mutasi.waktu].append(mutasi)
        clusters = list(known_time_groups.values())
        if without_time and len(known_time_groups) == 1:
            clusters[0].extend(without_time)
        elif without_time and not known_time_groups:
            clusters.append(without_time)
        elif without_time:
            clusters.append(without_time)
        for cluster in clusters:
            if len(cluster) < 2:
                continue
            matched = [
                row for row in cluster
                if row.transaksi_belanja_id is not None
                or row.id in transaction_matches
                or row.id in po_matches
            ]
            if len(matched) > 1:
                duplicates.append({
                    "identity": identity,
                    "rows": cluster,
                    "keep": None,
                    "reason": "multiple rows already have reconciliation links; manual review required",
                })
                continue
            keep = matched[0] if matched else min(cluster, key=lambda row: row.id)
            duplicates.append({
                "identity": identity,
                "rows": cluster,
                "keep": keep,
                "reason": "preserve existing matched row" if matched else "preserve earliest row",
            })
    return duplicates


def _report_item(group):
    identity = group["identity"]
    return {
        "date": identity[0].isoformat(),
        "direction": identity[1],
        "amount": str(identity[2]),
        "balance": str(identity[3]) if identity[3] is not None else None,
        "time": next(
            (row.waktu.isoformat() for row in group["rows"] if row.waktu),
            None,
        ),
        "keep_id": group["keep"].id if group["keep"] else None,
        "duplicate_ids": [
            row.id for row in group["rows"]
            if group["keep"] is None or row.id != group["keep"].id
        ],
        "reason": group["reason"],
        "sources": {str(row.id): row.sumber_sheet for row in group["rows"]},
        "descriptions": {str(row.id): row.deskripsi for row in group["rows"]},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="mark detected duplicate rows; without this flag the script only reports",
    )
    args = parser.parse_args()

    db = SessionLocal()
    try:
        groups = find_duplicate_groups(db)
        report = [_report_item(group) for group in groups]
        print(json.dumps({
            "mode": "apply" if args.apply else "dry-run",
            "groups": report,
            "groups_requiring_review": sum(group["keep"] is None for group in groups),
        }, ensure_ascii=False, indent=2))

        if args.apply:
            for group in groups:
                keep = group["keep"]
                if keep is None:
                    continue
                for mutasi in group["rows"]:
                    if mutasi.id != keep.id:
                        mutasi.duplicate_of_id = keep.id
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
