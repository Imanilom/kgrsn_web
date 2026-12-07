from collections import defaultdict
from decimal import Decimal

import models
from services.po_supplier_debt import (
    _supplier_key,
    resolve_supplier_for_po_detail,
)


DAY_NAMES = (
    "Senin",
    "Selasa",
    "Rabu",
    "Kamis",
    "Jumat",
    "Sabtu",
    "Minggu",
)


def build_supplier_order_recap_data(
    db,
    purchase_orders,
    mode: str,
    supplier_id: int | None = None,
) -> dict:
    grouped = {}
    resolved_suppliers = {}
    selected_supplier = db.get(models.Supplier, supplier_id) if supplier_id else None
    selected_supplier_key = (
        _supplier_key(selected_supplier.nama) if selected_supplier else None
    )

    for po in purchase_orders:
        kitchen_name = po.dapur.nama if po.dapur else "Dapur tidak diketahui"
        for detail in po.details:
            quantity = Decimal(str(detail.qty or 0))
            if quantity <= 0:
                continue

            supplier_key = (
                po.dapur_id,
                detail.supplier_id,
                detail.item_id,
                (detail.nama_item_raw or "").strip().casefold(),
            )
            if supplier_key not in resolved_suppliers:
                resolved_suppliers[supplier_key] = resolve_supplier_for_po_detail(
                    db, detail, po.dapur_id
                )
            supplier = resolved_suppliers[supplier_key]
            resolved_supplier_id = supplier.id if supplier else None
            supplier_name_key = _supplier_key(supplier.nama) if supplier else None
            if mode == "supplier_week" and supplier_name_key != selected_supplier_key:
                continue

            item_name = (
                detail.item.nama_item
                if detail.item else detail.nama_item_raw or "Item tidak diketahui"
            )
            unit = detail.satuan or ""
            note = (detail.catatan or "").strip()
            item_key = (
                detail.item_id or item_name.casefold(),
                unit.casefold(),
                note.casefold(),
            )
            group_key = (po.tanggal_po, supplier_name_key, po.dapur_id)
            group = grouped.setdefault(group_key, {
                "tanggal": po.tanggal_po,
                "supplier_id": resolved_supplier_id,
                "supplier_key": supplier_name_key,
                "supplier_nama": supplier.nama if supplier else "Supplier belum dipetakan",
                "dapur_id": po.dapur_id,
                "dapur_nama": kitchen_name,
                "items": {},
            })
            item = group["items"].setdefault(item_key, {
                "nama_item": item_name,
                "qty_total": Decimal(0),
                "satuan": unit,
                "catatan": note,
            })
            item["qty_total"] += quantity

    def kitchens_for(groups):
        kitchens = defaultdict(list)
        for group in groups:
            items = [
                {
                    **item,
                    "qty_total": float(item["qty_total"]),
                }
                for item in group["items"].values()
            ]
            items.sort(key=lambda item: item["nama_item"].casefold())
            kitchens[group["dapur_id"]].append({
                "nama": group["dapur_nama"],
                "items": items,
            })
        return [
            {
                **entries[0],
                "items": entries[0]["items"],
            }
            for _, entries in sorted(
                kitchens.items(),
                key=lambda entry: entry[1][0]["nama"].casefold(),
            )
        ]

    if mode == "supplier_week":
        supplier_groups = [
            group for group in grouped.values()
            if group["supplier_key"] == selected_supplier_key
        ]
        days = defaultdict(list)
        for group in supplier_groups:
            days[group["tanggal"]].append(group)
        supplier_name = selected_supplier.nama if selected_supplier else ""
        if not supplier_name and supplier_groups:
            supplier_name = supplier_groups[0]["supplier_nama"]
        return {
            "mode": mode,
            "supplier_nama": supplier_name,
            "days": [
                {
                    "tanggal": day.isoformat(),
                    "nama_hari": DAY_NAMES[day.weekday()],
                    "dapurs": kitchens_for(days[day]),
                }
                for day in sorted(days)
            ],
        }

    supplier_groups = defaultdict(list)
    for group in grouped.values():
        supplier_groups[group["supplier_key"]].append(group)
    return {
        "mode": mode,
        "tanggal": (
            purchase_orders[0].tanggal_po.isoformat()
            if purchase_orders else None
        ),
        "suppliers": [
            {
                "supplier_id": groups[0]["supplier_id"],
                "supplier_nama": groups[0]["supplier_nama"],
                "dapurs": kitchens_for(groups),
            }
            for key, groups in sorted(
                supplier_groups.items(),
                key=lambda entry: entry[1][0]["supplier_nama"].casefold(),
            )
        ],
    }
