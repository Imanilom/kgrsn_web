"""Read-only, evidence-ranked suggestions for bank mutation reconciliation."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from itertools import combinations
import re
import time

from rapidfuzz import fuzz
from sqlalchemy.orm import joinedload, selectinload

import models


BANK_CODES = (
    "CENAIDJA", "BMRIIDJA", "BNINIDJA", "BRINIDJA", "BCAIDJA",
    "BTANIDJA", "BSMDIDJA", "JAGBIDJA", "MANDIRIIDJA", "PERMATAIDJA",
)
KITCHEN_ALIASES = {
    "bangodua": "BGD",
    "bagodua": "BGD",
    "bangdua": "BGD",
    "b1": "BK1",
    "bk1": "BK1",
    "bakungkidul": "BK1",
    "b2": "BK2",
    "bk2": "BK2",
    "tgs": "TGS",
    "tegalsari": "TGS",
    "binawan": "BNW",
    "bnw": "BNW",
    "werkudara": "WKD",
    "wkd": "WKD",
    "kalikoa": "KK",
    "kk": "KK",
}
NON_PURCHASE_HINTS = (
    "pattycash", "pettycash", "gaji", "sisa saldo", "payment hutang",
)
MEMO_PREFIXES = ("reimburse", "tambahan", "kurangtf", "reimb", "kurang")
ADDITIONAL_PATTERN = re.compile(r"\s*\(tambahan\)\s*", re.IGNORECASE)


def _compact(value: str) -> str:
    return "".join(character.casefold() for character in (value or "") if character.isalnum())


def _base_item_name(value: str) -> str:
    return _compact(ADDITIONAL_PATTERN.sub(" ", value or ""))


def _recipient(description: str) -> str | None:
    matches = list(re.finditer(r"\bTO\s+", description or "", re.IGNORECASE))
    if not matches:
        return None
    value = description[matches[-1].end():]
    value = re.split(r"\s+\d{8,}\b", value, maxsplit=1)[0]
    for bank_code in BANK_CODES:
        value = re.split(rf"\s+{bank_code}\b", value, maxsplit=1, flags=re.IGNORECASE)[0]
    value = re.sub(r"\bOCTOmobile\b", " ", value, flags=re.IGNORECASE)
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold())) or None


def _memo(description: str) -> str:
    value = description or ""
    for bank_code in BANK_CODES:
        match = re.search(rf"\b{bank_code}\b", value, re.IGNORECASE)
        if match:
            return value[match.end():].strip(" ,;:")
    match = re.search(r"\b(?:bb|ops)[\s,;:_-].*$", value, re.IGNORECASE)
    return match.group(0) if match else ""


def _hint_date(transaction_date: date, day: int | None) -> date | None:
    if day is None or day < 1:
        return None
    year, month = transaction_date.year, transaction_date.month
    if day > transaction_date.day:
        month -= 1
        if month == 0:
            month = 12
            year -= 1
    if day > monthrange(year, month)[1]:
        return None
    return date(year, month, day)


def parse_mutation_clues(
    description: str,
    transaction_date: date,
    item_names: list[str] | None = None,
) -> dict:
    memo = _memo(description)
    compact_memo = _compact(memo)
    categories = []
    if re.search(r"(?:^|[^a-z])bb(?:$|[^a-z])", memo.casefold()) or compact_memo.startswith("bb"):
        categories.append("bb")
    if re.search(r"(?:^|[^a-z])ops(?:$|[^a-z])", memo.casefold()) or compact_memo.startswith("ops"):
        categories.append("ops")

    kitchen_matches = []
    lower_memo = memo.casefold()
    compact_aliases = sorted(KITCHEN_ALIASES, key=len, reverse=True)
    for alias in compact_aliases:
        if re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", lower_memo):
            code = KITCHEN_ALIASES[alias]
            if code not in kitchen_matches:
                kitchen_matches.append(code)
        elif alias in compact_memo:
            code = KITCHEN_ALIASES[alias]
            if code not in kitchen_matches:
                kitchen_matches.append(code)
    if re.search(r"(?:^|[^a-z0-9])all(?:$|[^a-z0-9])", lower_memo):
        kitchen_matches = []

    day_match = re.search(r"-(\d{1,2})\s*$", memo)
    if not day_match:
        day_match = re.search(
            r"(?:bangodua|bagodua|bangdua|b1|b2|bk1|bk2|tgs|tegalsari|all)(\d{1,2})$",
            compact_memo,
        )
    day_hint = int(day_match.group(1)) if day_match else None
    hint_date = _hint_date(transaction_date, day_hint)

    segments = re.split(r"[,;:_/\s-]+", memo.casefold())
    cleaned_segments = []
    for segment in segments:
        segment = segment.strip()
        if not segment or segment in {"bb", "ops", "all"}:
            continue
        changed = True
        while changed and segment:
            changed = False
            for prefix in MEMO_PREFIXES:
                if segment.startswith(prefix):
                    segment = segment[len(prefix):]
                    changed = True
                    break
                if segment.endswith(prefix):
                    segment = segment[:-len(prefix)]
                    changed = True
                    break
        for alias in sorted(KITCHEN_ALIASES, key=len, reverse=True):
            segment = re.sub(re.escape(alias), "", segment)
        segment = re.sub(r"\d+$", "", segment)
        if segment:
            cleaned_segments.append(segment)

    anchors = []
    names = item_names or []
    segments_to_match = list(cleaned_segments)
    for start in range(len(cleaned_segments)):
        for end in range(start + 2, min(len(cleaned_segments), start + 5) + 1):
            segments_to_match.append("".join(cleaned_segments[start:end]))
    for segment in segments_to_match:
        compact_segment = _compact(segment)
        if len(compact_segment) < 3:
            continue
        best_name = None
        best_score = 0
        for name in names:
            base = _base_item_name(name)
            score = 100 if compact_segment == base else fuzz.ratio(compact_segment, base)
            if score > best_score:
                best_name, best_score = name, score
        if best_name and best_score >= 84 and best_name not in anchors:
            anchors.append(best_name)

    return {
        "penerima": _recipient(description),
        "memo": memo,
        "kategori": categories,
        "dapur": kitchen_matches,
        "hari_petunjuk": day_hint,
        "tanggal_petunjuk": hint_date,
        "item_jangkar": anchors,
        "usulan_non_pembelian": any(
            hint in (description or "").casefold()
            for hint in NON_PURCHASE_HINTS
        ),
    }


def _rupiah(value) -> int:
    return int(Decimal(str(value or 0)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _invoice_item_value(item: dict) -> int:
    quantity = item.get("qty_realisasi")
    if quantity is None:
        quantity = item.get("qty")
    return _rupiah(Decimal(str(quantity or 0)) * Decimal(str(item.get("harga_beli") or 0)))


def _day_tier(item_date: date, transaction_date: date, hint_date: date | None) -> int | None:
    if hint_date:
        distance = abs((item_date - hint_date).days)
        if distance == 0:
            return 0
        if distance <= 2:
            return 1
    if abs((item_date - transaction_date).days) <= 10:
        return 2
    return None


def _anchor_indices(item_names: list[str], anchors: list[str]) -> set[int]:
    indices = set()
    compact_anchors = [_base_item_name(name) for name in anchors]
    for index, item_name in enumerate(item_names):
        candidate = _base_item_name(item_name)
        if any(
            candidate == anchor
            or fuzz.ratio(candidate, anchor) >= 88
            for anchor in compact_anchors
        ):
            indices.add(index)
    return indices


def find_invoice_combinations(
    transaction_date: date,
    amount: Decimal,
    clues: dict,
    invoice_items: list[dict],
    reserved_item_ids: set[int] | None = None,
    max_candidates: int = 70,
    max_items: int = 6,
    max_results: int = 3,
    time_limit_seconds: float = 0.15,
) -> dict:
    anchors = clues.get("item_jangkar") or []
    amount_rupiah = _rupiah(amount)
    reserved_item_ids = reserved_item_ids or set()
    if amount_rupiah <= 0:
        return {"combinations": [], "tier": None, "limited": False}

    candidates_by_tier = {0: [], 1: [], 2: []}
    for item in invoice_items:
        if item.get("id") in reserved_item_ids:
            continue
        item_date = item.get("tanggal_invoice")
        if isinstance(item_date, str):
            item_date = date.fromisoformat(item_date[:10])
        if not isinstance(item_date, date):
            continue
        dapur_code = str(item.get("dapur_kode") or "").upper()
        if clues.get("dapur") and dapur_code not in clues["dapur"]:
            continue
        tier = _day_tier(item_date, transaction_date, clues.get("tanggal_petunjuk"))
        if tier is None:
            continue
        candidates_by_tier[tier].append(item)

    search_limited = False
    for tier in (0, 1, 2):
        pool = candidates_by_tier[tier]
        if not pool:
            continue
        names = [str(item.get("nama_item") or "") for item in pool]
        anchor_indices = _anchor_indices(names, anchors)
        if len(pool) > max_candidates:
            anchor_item_ids = {pool[index]["id"] for index in anchor_indices}
            pool = sorted(
                pool,
                key=lambda item: (
                    0 if item["id"] in anchor_item_ids else 1,
                    0 if item.get("po_detail_id") is None else 1,
                    -_invoice_item_value(item),
                    str(item.get("nama_item") or ""),
                ),
            )[:max_candidates]
            search_limited = True
            names = [str(item.get("nama_item") or "") for item in pool]
            anchor_indices = _anchor_indices(names, anchors)
            if anchors and not anchor_indices:
                return {"combinations": [], "tier": tier, "limited": True}

        values = [_invoice_item_value(item) for item in pool]
        valid = [
            index for index, value in enumerate(values)
            if 0 < value <= amount_rupiah
        ]
        pool = [pool[index] for index in valid]
        values = [values[index] for index in valid]
        order = sorted(range(len(pool)), key=lambda index: values[index], reverse=True)
        ordered_pool = [pool[index] for index in order]
        ordered_values = [values[index] for index in order]
        deadline = time.monotonic() + time_limit_seconds
        results = []
        seen = set()
        limited = False

        def walk(start: int, remaining: int, chosen: list[int]):
            nonlocal limited
            if time.monotonic() > deadline:
                limited = True
                return
            if remaining == 0:
                key = tuple(sorted(ordered_pool[index]["id"] for index in chosen))
                if key not in seen:
                    seen.add(key)
                    results.append([ordered_pool[index] for index in chosen])
                return
            if remaining <= 0 or len(chosen) >= max_items or len(results) >= 100:
                return
            for index in range(start, len(ordered_pool)):
                value = ordered_values[index]
                if value > remaining:
                    continue
                walk(index + 1, remaining - value, chosen + [index])
                if limited or len(results) >= 100:
                    return

        walk(0, amount_rupiah, [])
        if results:
            def sort_key(combo):
                matched_anchors = set()
                for item in combo:
                    name = _base_item_name(str(item.get("nama_item") or ""))
                    matched_anchors.update(
                        anchor for anchor in anchors
                        if name == _base_item_name(anchor)
                        or fuzz.ratio(name, _base_item_name(anchor)) >= 88
                    )
                additional_count = sum(
                    "(tambahan)" in str(item.get("nama_item") or "").casefold()
                    for item in combo
                )
                return (
                    -int(bool(anchors) and len(matched_anchors) == len(anchors)),
                    -len(matched_anchors),
                    len(combo),
                    len({item.get("invoice_id") for item in combo}),
                    -additional_count,
                    tuple(str(item.get("nomor_invoice") or "") for item in combo),
                )
            results.sort(key=sort_key)
            return {
                "combinations": results[:max_results],
                "tier": tier,
                "limited": search_limited or limited or len(results) > max_results,
                "candidate_count": len(results),
            }
    return {"combinations": [], "tier": None, "limited": search_limited}


def item_blj_matches(item: dict, belanja_details: list[dict]) -> list[dict]:
    item_name = _base_item_name(str(item.get("nama_item") or ""))
    item_qty = Decimal(str(item.get("qty_realisasi") if item.get("qty_realisasi") is not None else item.get("qty") or 0))
    item_price = Decimal(str(item.get("harga_beli") or 0))
    invoice_date = item.get("tanggal_invoice")
    if isinstance(invoice_date, str):
        invoice_date = date.fromisoformat(invoice_date[:10])
    matches = []
    for detail in belanja_details:
        purchase_date = detail.get("tanggal_belanja")
        if isinstance(purchase_date, str):
            purchase_date = date.fromisoformat(purchase_date[:10])
        if invoice_date and purchase_date and abs((purchase_date - invoice_date).days) > 7:
            continue
        name_score = fuzz.ratio(item_name, _base_item_name(str(detail.get("nama_item") or "")))
        if name_score < 95:
            continue
        if Decimal(str(detail.get("qty_beli") or 0)) != item_qty:
            continue
        blj_price = Decimal(str(detail.get("harga_satuan") or 0))
        if item_price and abs(blj_price - item_price) / item_price > Decimal("0.01"):
            continue
        matches.append(detail)
    return matches


def _supplier_name(transaction: models.TransaksiBelanja) -> str:
    if transaction.supplier:
        return transaction.supplier.nama
    return transaction.supplier_nama or ""


def _supplier_key(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (value or "").casefold()))


def _linked_transaction_ids(db, exclude_mutasi_id: int | None = None) -> set[int]:
    query = db.query(models.MutasiKasTransaksi.transaksi_belanja_id).join(
        models.MutasiKas,
        models.MutasiKas.id == models.MutasiKasTransaksi.mutasi_kas_id,
    ).filter(models.MutasiKas.duplicate_of_id.is_(None))
    if exclude_mutasi_id is not None:
        query = query.filter(models.MutasiKas.id != exclude_mutasi_id)
    used = {row[0] for row in query.all()}
    legacy = db.query(models.MutasiKas.transaksi_belanja_id).filter(
        models.MutasiKas.transaksi_belanja_id.isnot(None),
        models.MutasiKas.duplicate_of_id.is_(None),
    )
    if exclude_mutasi_id is not None:
        legacy = legacy.filter(models.MutasiKas.id != exclude_mutasi_id)
    used.update(row[0] for row in legacy.all())
    return used


def _historical_recipient_suppliers(db) -> dict[str, set[str]]:
    history: dict[str, set[str]] = {}
    rows = db.query(
        models.MutasiKas.deskripsi,
        models.TransaksiBelanja.supplier_id,
        models.TransaksiBelanja.supplier_nama,
        models.Supplier.nama,
    ).join(
        models.MutasiKasTransaksi,
        models.MutasiKasTransaksi.mutasi_kas_id == models.MutasiKas.id,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.MutasiKasTransaksi.transaksi_belanja_id,
    ).outerjoin(
        models.Supplier,
        models.Supplier.id == models.TransaksiBelanja.supplier_id,
    ).filter(models.MutasiKas.duplicate_of_id.is_(None)).all()
    legacy_rows = db.query(
        models.MutasiKas.deskripsi,
        models.TransaksiBelanja.supplier_id,
        models.TransaksiBelanja.supplier_nama,
        models.Supplier.nama,
    ).join(
        models.TransaksiBelanja,
        models.TransaksiBelanja.id == models.MutasiKas.transaksi_belanja_id,
    ).outerjoin(
        models.Supplier,
        models.Supplier.id == models.TransaksiBelanja.supplier_id,
    ).filter(
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.transaksi_belanja_id.isnot(None),
    ).all()
    for description, _, supplier_nama, supplier_master_name in [*rows, *legacy_rows]:
        receiver = _recipient(description or "")
        supplier = _supplier_key(supplier_master_name or supplier_nama or "")
        if receiver and supplier:
            history.setdefault(receiver, set()).add(supplier)
    return history


def _aliases_by_recipient(db) -> dict[str, list[models.MutasiKasSupplierAlias]]:
    aliases = db.query(models.MutasiKasSupplierAlias).options(
        joinedload(models.MutasiKasSupplierAlias.supplier)
    ).all()
    result: dict[str, list[models.MutasiKasSupplierAlias]] = {}
    for alias in aliases:
        result.setdefault(_supplier_key(alias.alias_normalized), []).append(alias)
    return result


def _blj_summary(transaction: models.TransaksiBelanja) -> dict:
    return {
        "id": transaction.id,
        "nomor_transaksi": transaction.nomor_transaksi,
        "tanggal_belanja": transaction.tanggal_belanja.isoformat(),
        "supplier": _supplier_name(transaction) or None,
        "total": _rupiah(transaction.total),
        "items": [
            {
                "nama_item": detail.nama_item,
                "qty": str(detail.qty_beli or 0),
                "harga_satuan": _rupiah(detail.harga_satuan),
                "subtotal": _rupiah(detail.subtotal),
            }
            for detail in transaction.details
        ],
    }


def _tier1_score(
    clues: dict,
    transaction: models.TransaksiBelanja,
    historical: dict[str, set[str]],
    aliases: dict[str, list[models.MutasiKasSupplierAlias]],
) -> tuple[int, list[str], int]:
    supplier_name = _supplier_name(transaction)
    supplier_key = _supplier_key(supplier_name)
    recipient = clues.get("penerima") or ""
    similarity = fuzz.ratio(recipient, supplier_key) / 100 if recipient and supplier_key else 0
    rationale = []
    score = 0
    if similarity >= 0.70:
        score += 2
        rationale.append(f"nama penerima mirip supplier ({similarity:.0%})")
    elif similarity >= 0.55:
        score += 1
        rationale.append(f"nama penerima agak mirip supplier ({similarity:.0%})")
    alias_matches = [
        alias for alias in aliases.get(recipient, [])
        if transaction.supplier_id == alias.supplier_id
        or (
            transaction.supplier_id is None
            and _supplier_key(alias.supplier.nama if alias.supplier else "") == supplier_key
        )
    ]
    if alias_matches:
        score += 2
        rationale.append("riwayat alias penerima–supplier")
    if supplier_key and supplier_key in historical.get(recipient, set()):
        if not alias_matches:
            score += 2
        rationale.append("riwayat tautan penerima–supplier")
    anchors = clues.get("item_jangkar") or []
    details = getattr(transaction, "details", []) or []
    item_score = max(
        (
            fuzz.ratio(_base_item_name(anchor), _base_item_name(detail.nama_item or ""))
            for anchor in anchors
            for detail in details
        ),
        default=0,
    )
    if item_score >= 84:
        score += 1
        rationale.append("item BLJ cocok dengan item jangkar")
    hint_date = clues.get("tanggal_petunjuk")
    if hint_date:
        if transaction.tanggal_belanja == hint_date:
            score += 1
            rationale.append("tanggal BLJ sama dengan hari petunjuk")
        else:
            score -= 2
            rationale.append("tanggal BLJ tidak cocok dengan hari petunjuk")
    return score, rationale, round(similarity * 100)


def _exact_blj_combinations(
    transactions: list[models.TransaksiBelanja],
    target: int,
    max_items: int,
    max_results: int = 4,
    max_states: int = 5000,
    time_limit_seconds: float = 0.1,
) -> tuple[list[list[models.TransaksiBelanja]], bool]:
    deadline = time.monotonic() + time_limit_seconds
    states: dict[int, list[tuple[int, ...]]] = {0: [()]}
    results: list[tuple[int, ...]] = []
    limited = False
    for index, transaction in enumerate(transactions):
        amount = _rupiah(transaction.total)
        if amount <= 0 or amount > target:
            continue
        for subtotal, paths in list(states.items()):
            if time.monotonic() > deadline:
                limited = True
                break
            new_total = subtotal + amount
            if new_total > target:
                continue
            for path in paths:
                if len(path) >= max_items:
                    continue
                candidate = path + (index,)
                if new_total == target:
                    if candidate not in results:
                        results.append(candidate)
                    if len(results) >= max_results:
                        break
                else:
                    dest = states.setdefault(new_total, [])
                    if len(dest) < max_results and candidate not in dest:
                        dest.append(candidate)
            if len(results) >= max_results:
                break
        if limited or len(results) >= max_results:
            break
        if len(states) > max_states:
            retained = sorted(
                (value for value in states if value),
                key=lambda value: target - value,
            )[:max_states - 1]
            states = {0: states[0], **{value: states[value] for value in retained}}
            limited = True
    return (
        [[transactions[index] for index in path] for path in results],
        limited or len(results) >= max_results,
    )


def _invoice_item_pool(db, mutasi: models.MutasiKas) -> list[dict]:
    start = mutasi.tanggal - timedelta(days=10)
    end = mutasi.tanggal + timedelta(days=10)
    details = db.query(models.InvoiceDetail).join(
        models.Invoice,
        models.Invoice.id == models.InvoiceDetail.invoice_id,
    ).options(
        joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.dapur),
        joinedload(models.InvoiceDetail.invoice).joinedload(models.Invoice.po),
        joinedload(models.InvoiceDetail.supplier),
        joinedload(models.InvoiceDetail.po_detail).joinedload(models.PODetail.supplier),
    ).filter(
        models.Invoice.tanggal_invoice >= start,
        models.Invoice.tanggal_invoice <= end,
        models.Invoice.status != models.InvoiceStatus.cancelled,
        models.Invoice.is_draft.is_(False),
    ).all()
    results = []
    for detail in details:
        invoice = detail.invoice
        dapur = invoice.dapur
        supplier = detail.supplier or (
            detail.po_detail.supplier if detail.po_detail is not None else None
        )
        qty = detail.qty_realisasi if detail.qty_realisasi is not None else detail.qty
        quantity = Decimal(str(qty or 0))
        buy_price = Decimal(str(detail.harga_beli or 0))
        buy_value = _rupiah(quantity * buy_price)
        warnings = []
        qty_po = Decimal(str(detail.qty_po or 0))
        if qty_po > 0 and quantity > 0 and abs(quantity - qty_po) / qty_po > Decimal("0.20"):
            warnings.append(
                f"Qty realisasi {quantity} berbeda lebih dari 20% dari Qty PO {qty_po}."
            )
        if Decimal(str(detail.harga_jual or 0)) < buy_price:
            warnings.append("Harga jual lebih rendah dari harga beli.")
        if detail.qty_realisasi is None:
            warnings.append("Qty Realisasi kosong; memakai kolom Qty invoice.")
        results.append({
            "id": detail.id,
            "invoice_id": invoice.id,
            "nomor_invoice": invoice.nomor_invoice,
            "tanggal_invoice": invoice.tanggal_invoice,
            "po_id": invoice.po_id,
            "nomor_po": invoice.po.nomor_po if invoice.po else None,
            "dapur_id": invoice.dapur_id,
            "dapur_kode": dapur.kode if dapur else None,
            "dapur": dapur.nama if dapur else None,
            "nama_item": detail.nama_item,
            "qty": quantity,
            "qty_po": detail.qty_po,
            "qty_realisasi": detail.qty_realisasi,
            "harga_beli": buy_price,
            "harga_jual": Decimal(str(detail.harga_jual or 0)),
            "nilai_beli": buy_value,
            "supplier_id": detail.supplier_id or (
                detail.po_detail.supplier_id if detail.po_detail else None
            ),
            "supplier_sumber": supplier.nama if supplier else "—",
            "po_detail_id": detail.po_detail_id,
            "warnings": warnings,
        })
    return results


def get_mutation_clues(db, mutasi: models.MutasiKas) -> dict:
    invoice_items = _invoice_item_pool(db, mutasi)
    return parse_mutation_clues(
        mutasi.deskripsi or "",
        mutasi.tanggal,
        [item["nama_item"] for item in invoice_items],
    )


def _belanja_details_near(db, invoice_items: list[dict]) -> list[dict]:
    if not invoice_items:
        return []
    dates = [item["tanggal_invoice"] for item in invoice_items]
    start = min(dates) - timedelta(days=7)
    end = max(dates) + timedelta(days=7)
    transactions = db.query(models.TransaksiBelanja).options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details),
    ).filter(
        models.TransaksiBelanja.tanggal_belanja >= start,
        models.TransaksiBelanja.tanggal_belanja <= end,
    ).all()
    result = []
    for transaction in transactions:
        for detail in transaction.details:
            result.append({
                "id": detail.id,
                "nomor_transaksi": transaction.nomor_transaksi,
                "transaksi_id": transaction.id,
                "tanggal_belanja": transaction.tanggal_belanja,
                "supplier": _supplier_name(transaction) or None,
                "total_transaksi": _rupiah(transaction.total),
                "nama_item": detail.nama_item,
                "qty_beli": detail.qty_beli,
                "harga_satuan": detail.harga_satuan,
                "subtotal": detail.subtotal,
            })
    return result


def suggest_reconciliation(
    db,
    mutasi: models.MutasiKas,
    reserved_transaction_ids: set[int] | None = None,
    reserved_invoice_item_ids: set[int] | None = None,
) -> dict:
    if mutasi.duplicate_of_id is not None:
        return {"status": "DUPLIKAT", "keyakinan": "NONE", "dasar": [], "kandidat": []}
    if mutasi.jenis == "kredit":
        return {"status": "ARUS_MASUK", "keyakinan": "NONE", "dasar": [], "kandidat": []}

    links = db.query(models.MutasiKasTransaksi).filter(
        models.MutasiKasTransaksi.mutasi_kas_id == mutasi.id
    ).all()
    linked_ids = {link.transaksi_belanja_id for link in links}
    if mutasi.transaksi_belanja_id is not None:
        linked_ids.add(mutasi.transaksi_belanja_id)
    if linked_ids:
        transactions = db.query(models.TransaksiBelanja).options(
            joinedload(models.TransaksiBelanja.supplier),
            selectinload(models.TransaksiBelanja.details),
        ).filter(models.TransaksiBelanja.id.in_(linked_ids)).all()
        amounts = {}
        for link in links:
            if link.jumlah_dialokasikan is not None:
                amounts[link.transaksi_belanja_id] = Decimal(str(link.jumlah_dialokasikan))
        if mutasi.transaksi_belanja_id is not None and not links:
            amounts[mutasi.transaksi_belanja_id] = Decimal(str(mutasi.jumlah))
        total = sum(
            (
                amounts.get(transaction.id, Decimal(str(transaction.total or 0)))
                for transaction in transactions
            ),
            Decimal(0),
        )
        return {
            "status": "SUDAH_TERTAUT",
            "keyakinan": "TERKONFIRMASI",
            "dasar": [
                f"Mutasi sudah tertaut ke {len(transactions)} BLJ.",
                (
                    "Tautan tidak sinkron: alokasi BLJ berbeda dari nominal mutasi."
                    if _rupiah(total) != _rupiah(mutasi.jumlah)
                    else "Total alokasi BLJ sama dengan nominal mutasi."
                ),
            ],
            "selisih": _rupiah(total) - _rupiah(mutasi.jumlah),
            "kandidat": [_blj_summary(transaction) for transaction in transactions],
        }

    clues = parse_mutation_clues(mutasi.deskripsi or "", mutasi.tanggal)
    reserved_transaction_ids = reserved_transaction_ids or set()
    reserved_invoice_item_ids = reserved_invoice_item_ids or set()
    used_ids = _linked_transaction_ids(db, exclude_mutasi_id=mutasi.id) | reserved_transaction_ids
    aliases = _aliases_by_recipient(db)
    history = _historical_recipient_suppliers(db)
    recipient = clues.get("penerima") or ""
    amount = _rupiah(mutasi.jumlah)
    window_start = mutasi.tanggal - timedelta(days=3)
    window_end = mutasi.tanggal + timedelta(days=21)
    blj_rows = db.query(models.TransaksiBelanja).options(
        joinedload(models.TransaksiBelanja.supplier),
        selectinload(models.TransaksiBelanja.details).joinedload(models.TransaksiBelanjDetail.item),
    ).filter(
        models.TransaksiBelanja.tanggal_belanja >= window_start,
        models.TransaksiBelanja.tanggal_belanja <= window_end,
    ).order_by(models.TransaksiBelanja.tanggal_belanja, models.TransaksiBelanja.id).all()
    debt_ids = {
        transaction.hutang_id for transaction in blj_rows
        if transaction.hutang_id is not None
    }
    debt_remaining = {}
    if debt_ids:
        debt_remaining = dict(db.query(
            models.HutangSupplier.id,
            models.HutangSupplier.sisa,
        ).filter(models.HutangSupplier.id.in_(debt_ids)).all())
    candidate_blj_rows = [
        transaction for transaction in blj_rows
        if transaction.status != models.BelanjaStatus.lunas
        and not (
            transaction.hutang_id in debt_remaining
            and Decimal(str(debt_remaining[transaction.hutang_id] or 0)) <= 0
        )
    ]
    invoice_items = _invoice_item_pool(db, mutasi)
    clues = parse_mutation_clues(
        mutasi.deskripsi or "",
        mutasi.tanggal,
        [item["nama_item"] for item in invoice_items]
        + [
            detail.nama_item
            for transaction in blj_rows
            for detail in transaction.details
        ],
    )
    recipient = clues.get("penerima") or ""

    tier1 = []
    for transaction in candidate_blj_rows:
        if transaction.id in used_ids:
            continue
        supplier_name = _supplier_name(transaction)
        supplier_similarity = fuzz.ratio(recipient, _supplier_key(supplier_name)) / 100 if recipient else 0
        difference = abs(_rupiah(transaction.total) - amount)
        qris_merchant_match = (
            "qris" in (mutasi.deskripsi or "").casefold()
            or "qr purchase" in (mutasi.deskripsi or "").casefold()
        ) and supplier_similarity >= 0.70
        if difference != 0 and not (qris_merchant_match and difference <= 1000):
            continue
        score, rationale, similarity = _tier1_score(clues, transaction, history, aliases)
        if qris_merchant_match and difference:
            rationale.append(f"selisih QRIS Rp{difference} dalam toleransi merchant")
        tier1.append({
            "transaction": transaction,
            "score": score,
            "rationale": rationale,
            "similarity": similarity,
            "difference": _rupiah(transaction.total) - amount,
        })
    if tier1:
        tier1.sort(key=lambda item: (-item["score"], abs(item["difference"]), item["transaction"].id))
        top_score = tier1[0]["score"]
        top = [item for item in tier1 if item["score"] == top_score]
        if len(top) > 1:
            return {
                "status": "AMBIGU",
                "keyakinan": "NONE",
                "dasar": ["Beberapa BLJ memiliki nominal yang cocok dan skor bukti tertinggi yang sama."],
                "kandidat": [
                    {
                        **_blj_summary(item["transaction"]),
                        "skor": item["score"],
                        "keyakinan": "TINGGI" if item["score"] >= 2 else "SEDANG" if item["score"] == 1 else "KANDIDAT_LEMAH",
                        "dasar": item["rationale"],
                        "selisih": item["difference"],
                    }
                    for item in top[:3]
                ],
            }
        best = top[0]
        confidence = "TINGGI" if best["score"] >= 2 else "SEDANG" if best["score"] == 1 else "KANDIDAT_LEMAH"
        return {
            "status": "KANDIDAT_LEMAH" if confidence == "KANDIDAT_LEMAH" else "COCOK_BLJ_BELUM_TERTAUT",
            "keyakinan": confidence,
            "dasar": best["rationale"] or ["Nominal BLJ cocok, tetapi belum ada bukti penerima/item/tanggal yang cukup."],
            "selisih": best["difference"],
            "kandidat": [{
                **_blj_summary(best["transaction"]),
                "skor": best["score"],
                "keyakinan": confidence,
                "dasar": best["rationale"],
                "selisih": best["difference"],
            }],
        }

    recognized_supplier_keys = set()
    recipient_aliases = aliases.get(recipient, [])
    for alias in recipient_aliases:
        recognized_supplier_keys.add(_supplier_key(alias.supplier.nama if alias.supplier else ""))
    recognized_supplier_keys.update(history.get(recipient, set()))
    if not recognized_supplier_keys:
        recognized_supplier_keys = {
            _supplier_key(_supplier_name(transaction))
            for transaction in candidate_blj_rows
            if recipient and fuzz.ratio(recipient, _supplier_key(_supplier_name(transaction))) >= 55
        }
    tier2_candidates = [
        transaction for transaction in candidate_blj_rows
        if transaction.id not in used_ids
        and _supplier_key(_supplier_name(transaction)) in recognized_supplier_keys
    ][:70]
    max_blj_count = 24 if amount > 5_000_000 else 10
    grouped = {}
    for transaction in tier2_candidates:
        grouped.setdefault(_supplier_key(_supplier_name(transaction)), []).append(transaction)
    for supplier_key, supplier_transactions in grouped.items():
        combos, limited = _exact_blj_combinations(
            supplier_transactions,
            amount,
            max_items=max_blj_count,
        )
        if combos:
            candidates = [
                {
                    "items": [_blj_summary(transaction) for transaction in combination],
                    "supplier": _supplier_name(combination[0]),
                    "total": sum(_rupiah(transaction.total) for transaction in combination),
                    "transaksi_ids": [transaction.id for transaction in combination],
                    "skor": 2 if supplier_key in history.get(recipient, set()) or recipient_aliases else 1,
                    "keyakinan": "TINGGI" if supplier_key in history.get(recipient, set()) or recipient_aliases else "SEDANG",
                    "batas_tercapai": limited,
                }
                for combination in combos
            ]
            if len(candidates) == 1:
                return {
                    "status": "COCOK_BLJ_GABUNGAN",
                    "keyakinan": candidates[0]["keyakinan"],
                    "dasar": [
                        f"{len(candidates[0]['items'])} BLJ supplier yang sama menjumlah tepat ke nominal mutasi.",
                        "Supplier dikenali dari riwayat/kemiripan penerima.",
                    ],
                    "kandidat": candidates,
                }
            return {
                "status": "AMBIGU",
                "keyakinan": "NONE",
                "dasar": ["Lebih dari satu kombinasi BLJ supplier yang sama memiliki total persis."],
                "kandidat": candidates[:3],
            }

    clues = parse_mutation_clues(
        mutasi.deskripsi or "",
        mutasi.tanggal,
        [item["nama_item"] for item in invoice_items],
    )
    combination_result = find_invoice_combinations(
        mutasi.tanggal,
        Decimal(str(mutasi.jumlah)),
        clues,
        invoice_items,
        reserved_item_ids=reserved_invoice_item_ids,
    )
    combinations_found = combination_result["combinations"]
    if combinations_found:
        all_blj_details = _belanja_details_near(db, [
            item for combo in combinations_found for item in combo
        ])
        candidates = []
        for combination in combinations_found:
            linked_items = []
            anomalies = []
            item_statuses = []
            for item in combination:
                item_matches = item_blj_matches(item, all_blj_details)
                item_statuses.append(bool(item_matches))
                linked_items.append({
                    "invoice_detail_id": item["id"],
                    "invoice": item["nomor_invoice"],
                    "invoice_id": item["invoice_id"],
                    "po": item.get("nomor_po"),
                    "nama_item": item["nama_item"],
                    "qty_po": str(item["qty_po"]) if item["qty_po"] is not None else None,
                    "qty_realisasi": str(item["qty_realisasi"]) if item["qty_realisasi"] is not None else None,
                    "qty_digunakan": str(item["qty"]),
                    "harga_beli": _rupiah(item["harga_beli"]),
                    "nilai_beli": item["nilai_beli"],
                    "supplier_sumber": item["supplier_sumber"],
                    "blj": [
                        {
                            "nomor_transaksi": match["nomor_transaksi"],
                            "tanggal_belanja": match["tanggal_belanja"].isoformat(),
                            "nama_item": match["nama_item"],
                            "qty_beli": str(match["qty_beli"]),
                            "harga_satuan": _rupiah(match["harga_satuan"]),
                            "subtotal": _rupiah(match["subtotal"]),
                        }
                        for match in item_matches
                    ],
                })
                anomalies.extend(item["warnings"])
            status = (
                "COCOK_INVOICE_BLJ_ADA" if all(item_statuses)
                else "COCOK_INVOICE_BLJ_SEBAGIAN" if any(item_statuses)
                else "COCOK_INVOICE_BLJ_BELUM_ADA"
            )
            candidates.append({
                "status": status,
                "total_nilai_beli": sum(item["nilai_beli"] for item in combination),
                "selisih": sum(item["nilai_beli"] for item in combination) - amount,
                "jumlah_item": len(combination),
                "jumlah_invoice": len({item["invoice_id"] for item in combination}),
                "items": linked_items,
                "peringatan": sorted(set(anomalies)),
            })
        if len(candidates) > 1:
            status = "AMBIGU"
            confidence = "NONE"
            rationale = [
                f"Ditemukan {combination_result.get('candidate_count', len(candidates))} kombinasi invoice exact pada tingkat tanggal {combination_result['tier']}."
            ]
        else:
            status = candidates[0]["status"]
            confidence = "TINGGI"
            rationale = [
                "Nilai item dihitung dari Qty Realisasi (atau Qty bila Qty Realisasi kosong) × H. Beli.",
                "Kombinasi cocok persis setelah pembulatan Rupiah.",
            ]
        if combination_result.get("limited"):
            rationale.append("Pencarian mencapai batas waktu/jumlah kandidat; hasil mungkin belum lengkap.")
            if status != "AMBIGU":
                status = "AMBIGU"
                confidence = "NONE"
        if reserved_invoice_item_ids:
            rationale.append("Item yang sudah dipakai kandidat mutasi lain dikeluarkan dari pencarian.")
        return {
            "status": status,
            "keyakinan": confidence,
            "dasar": rationale,
            "tingkat_tanggal": combination_result["tier"],
            "kandidat": candidates[:3],
            "kandidat_lain_dipotong": max(0, combination_result.get("candidate_count", len(candidates)) - 3),
        }

    credit_candidates = db.query(models.MutasiKas).filter(
        models.MutasiKas.jenis == "kredit",
        models.MutasiKas.duplicate_of_id.is_(None),
        models.MutasiKas.tanggal >= mutasi.tanggal - timedelta(days=3),
        models.MutasiKas.tanggal <= mutasi.tanggal + timedelta(days=3),
        models.MutasiKas.jumlah == mutasi.jumlah,
        models.MutasiKas.deskripsi.ilike("%reimburse%"),
    ).order_by(models.MutasiKas.tanggal, models.MutasiKas.id).all()
    if credit_candidates:
        return {
            "status": "DIREIMBURSE_PIHAK_LAIN",
            "keyakinan": "SEDANG",
            "dasar": ["Ada kredit bertuliskan Reimburse dengan nominal sama dalam rentang 3 hari; perlu konfirmasi."],
            "kandidat": [
                {
                    "id": credit.id,
                    "tanggal": credit.tanggal.isoformat(),
                    "jumlah": _rupiah(credit.jumlah),
                    "deskripsi": credit.deskripsi,
                }
                for credit in credit_candidates[:3]
            ],
        }
    if clues.get("usulan_non_pembelian"):
        return {
            "status": "BUKAN_PEMBELIAN",
            "keyakinan": "SEDANG",
            "dasar": ["Keterangan mengandung petunjuk non-pembelian; klasifikasi tetap memerlukan konfirmasi user."],
            "kandidat": [],
        }
    if combination_result.get("limited"):
        return {
            "status": "KANDIDAT_LEMAH",
            "keyakinan": "NONE",
            "dasar": ["Terlalu banyak kandidat atau batas waktu pencarian tercapai; lakukan pencarian manual."],
            "kandidat": [],
        }
    return {
        "status": "TIDAK_DITEMUKAN",
        "keyakinan": "NONE",
        "dasar": ["Tidak ditemukan BLJ atau kombinasi item invoice yang memenuhi batasan bukti."],
        "kandidat": [],
    }
