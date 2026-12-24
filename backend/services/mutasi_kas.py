"""Pembacaan mutasi debit dari laporan rekening Excel dan PDF."""
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from io import BytesIO
import re
from typing import Optional

import openpyxl
import pdfplumber
from pdfminer.pdfdocument import PDFPasswordIncorrect
from pdfminer.pdfparser import PDFSyntaxError


DATE_PATTERN = re.compile(
    r"\b(?:\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}"
    r"|\d{1,2}[/-]\d{1,2}[/-]\d{4})\b",
    re.IGNORECASE,
)
TIME_PATTERN = re.compile(r"\b\d{1,2}:\d{2}:\d{2}\b")
MONEY_PATTERN = re.compile(
    r"(?<![\w])(?:-\s?\d+(?:[.,]\d{3})*(?:[.,]\d{2})?"
    r"|\+?\d{1,3}(?:,\d{3})+(?:\.\d{2})?"
    r"|\+?\d{1,3}(?:\.\d{3})+(?:,\d{2})?"
    r"|\+?\d{4,}[.,]\d{2})(?![\w])"
)


def _parse_date(value) -> Optional[date]:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        match = DATE_PATTERN.search(value)
        if match:
            text = match.group().replace("/", "-")
            formats = (
                "%d %b %Y",
                "%d %B %Y",
                "%d-%m-%Y",
            )
            month_map = {
                "jan": "jan", "feb": "feb", "mar": "mar", "apr": "apr",
                "mei": "may", "jun": "jun", "jul": "jul", "agu": "aug",
                "ags": "aug", "sep": "sep", "sept": "sep", "okt": "oct",
                "nov": "nov", "des": "dec", "januari": "jan",
                "februari": "feb", "maret": "mar", "april": "apr",
                "juni": "jun", "juli": "jul", "agustus": "aug",
                "september": "sep", "oktober": "oct", "november": "nov",
                "desember": "dec",
            }
            for old, new in month_map.items():
                text = re.sub(rf"\b{old}\b", new, text, flags=re.IGNORECASE)
            for format_string in formats:
                try:
                    return datetime.strptime(text, format_string).date()
                except ValueError:
                    continue
    return None


def _parse_time(value) -> Optional[time]:
    if isinstance(value, datetime):
        parsed = value.time()
        return parsed if parsed != time.min else None
    if isinstance(value, time):
        return value
    if isinstance(value, str):
        match = TIME_PATTERN.search(value)
        if match:
            return datetime.strptime(match.group(), "%H:%M:%S").time()
    return None


def _parse_money(value: str) -> Decimal:
    normalized = value.strip().replace(" ", "")
    if "," in normalized and "." in normalized:
        if normalized.rfind(",") > normalized.rfind("."):
            normalized = normalized.replace(".", "").replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    elif "," in normalized:
        if len(normalized.rsplit(",", 1)[-1]) == 2:
            normalized = normalized.replace(".", "").replace(",", ".")
        else:
            normalized = normalized.replace(",", "")
    elif "." in normalized:
        if len(normalized.rsplit(".", 1)[-1]) != 2:
            normalized = normalized.replace(".", "")
    try:
        return Decimal(normalized)
    except InvalidOperation:
        raise ValueError(f"Nominal mutasi tidak valid: {value}") from None


def _money_values(value) -> list[Decimal]:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        if isinstance(value, int) and value >= 0:
            return []
        return [Decimal(str(value))]
    if not isinstance(value, str):
        return []
    return [_parse_money(match.group()) for match in MONEY_PATTERN.finditer(value)]


def _cell_money_values(value) -> list[Decimal]:
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return [Decimal(str(value))]
    return _money_values(value)


def _clean_description(value) -> str:
    if not isinstance(value, str):
        return ""
    cleaned = DATE_PATTERN.sub(" ", value)
    cleaned = TIME_PATTERN.sub(" ", cleaned)
    cleaned = MONEY_PATTERN.sub(" ", cleaned)
    lines = [" ".join(line.split()) for line in cleaned.splitlines()]
    return " ".join(line for line in lines if line)


def normalize_mutasi_description(value: str) -> str:
    normalized = " ".join((value or "").split()).upper()
    return re.sub(r"-\s+", "-", normalized)


def _merge_split_rows(
    transactions: list[dict],
) -> tuple[list[dict], int, list[str]]:
    grouped = {}
    for index, transaction in enumerate(transactions):
        if transaction.get("saldo") is None:
            grouped[("without_balance", index)] = [transaction]
            continue
        key = (
            transaction["tanggal"],
            transaction.get("jenis", "debit"),
            Decimal(str(transaction["jumlah"])).quantize(Decimal("0.01")),
            (
                Decimal(str(transaction["saldo"])).quantize(Decimal("0.01"))
                if transaction.get("saldo") is not None else None
            ),
        )
        grouped.setdefault(key, []).append(transaction)

    merged = []
    merged_count = 0
    warnings = []
    for rows in grouped.values():
        by_time = {}
        without_time = []
        for transaction in rows:
            transaction_time = transaction.get("waktu")
            if transaction_time is None:
                without_time.append(transaction)
            else:
                by_time.setdefault(transaction_time, []).append(transaction)
        clusters = list(by_time.values())
        if without_time and len(by_time) == 1:
            clusters[0].extend(without_time)
        elif without_time:
            clusters.append(without_time)

        for cluster in clusters:
            representative = dict(cluster[0])
            if representative.get("waktu") is None:
                representative["waktu"] = next(
                    (row.get("waktu") for row in cluster if row.get("waktu") is not None),
                    None,
                )
            description_entries = []
            for row in cluster:
                description = normalize_mutasi_description(row.get("deskripsi", ""))
                if not description:
                    continue
                related_index = next(
                    (
                        index for index, (existing, _) in enumerate(description_entries)
                        if description == existing
                        or description in existing
                        or existing in description
                    ),
                    None,
                )
                if related_index is None:
                    description_entries.append((description, row.get("deskripsi", "")))
                elif len(description) > len(description_entries[related_index][0]):
                    description_entries[related_index] = (
                        description,
                        row.get("deskripsi", ""),
                    )

            if description_entries:
                longest = max(description_entries, key=lambda entry: len(entry[0]))
                unrelated = [
                    entry for entry in description_entries
                    if entry[0] not in longest[0] and longest[0] not in entry[0]
                ]
                representative["deskripsi"] = longest[1]
                if unrelated:
                    representative["deskripsi"] = " | ".join(
                        dict.fromkeys(raw for _, raw in description_entries if raw)
                    )
                    source = representative.get("sumber_sheet") or "sumber tidak diketahui"
                    warnings.append(
                        f"Identitas transaksi berulang dengan deskripsi berbeda digabung "
                        f"pada {source}; periksa keterangannya."
                    )
            source_row = max(
                cluster,
                key=lambda row: len(normalize_mutasi_description(row.get("deskripsi", ""))),
            )
            representative["sumber_sheet"] = source_row.get("sumber_sheet")
            merged.append(representative)
            merged_count += len(cluster) - 1
    return merged, merged_count, warnings


def _source_group(transaction: dict) -> str:
    source = str(transaction.get("sumber_sheet") or "")
    return "PDF" if source.startswith("PDF halaman ") else source


def _balance_warnings(transactions: list[dict]) -> list[str]:
    groups = {}
    for index, transaction in enumerate(transactions):
        groups.setdefault(_source_group(transaction), []).append((index, transaction))

    warnings = []
    for source, rows in groups.items():
        rows.sort(key=lambda pair: (
            pair[1]["tanggal"],
            pair[1].get("waktu") or datetime.min,
            pair[0],
        ))
        expected_balance = None
        previous_date = None
        previous_time = None
        for _, transaction in rows:
            balance = transaction.get("saldo")
            amount = Decimal(str(transaction["jumlah"])).quantize(Decimal("0.01"))
            movement = amount if transaction.get("jenis") == "kredit" else -amount
            transaction_date = transaction["tanggal"]
            transaction_time = transaction.get("waktu")
            same_day_time_ambiguous = (
                previous_date == transaction_date
                and (previous_time is None or transaction_time is None)
            )
            if expected_balance is not None and not same_day_time_ambiguous:
                expected_balance += movement
                if balance is not None:
                    actual_balance = Decimal(str(balance)).quantize(Decimal("0.01"))
                    if expected_balance != actual_balance:
                        difference = actual_balance - expected_balance
                        location = transaction.get("sumber_sheet") or source or "sumber tidak diketahui"
                        warnings.append(
                            f"Saldo tidak kontinu pada {location}: seharusnya "
                            f"{expected_balance}, terbaca {actual_balance} "
                            f"(selisih {difference:+})."
                        )
                    expected_balance = actual_balance
            elif balance is not None:
                expected_balance = Decimal(str(balance)).quantize(Decimal("0.01"))
            elif same_day_time_ambiguous:
                expected_balance = None
            previous_date = transaction_date
            previous_time = transaction_time
    return warnings


def _build_parse_report(
    transactions: list[dict],
    statement_totals: dict[str, Decimal] | None = None,
    unreadable_rows: list[str] | None = None,
) -> dict:
    merged, merged_count, merge_warnings = _merge_split_rows(transactions)
    totals = {
        "debit": sum(
            (Decimal(str(row["jumlah"])) for row in merged if row.get("jenis") == "debit"),
            Decimal(0),
        ),
        "kredit": sum(
            (Decimal(str(row["jumlah"])) for row in merged if row.get("jenis") == "kredit"),
            Decimal(0),
        ),
    }
    warnings = merge_warnings + _balance_warnings(merged)
    for kind, expected in (statement_totals or {}).items():
        if totals.get(kind, Decimal(0)) != expected:
            warnings.append(
                f"Total {kind} pada transaksi ({totals.get(kind, Decimal(0))}) "
                f"berbeda dari ringkasan rekening koran ({expected})."
            )
    return {
        "mutasi": merged,
        "baris_terbaca": len(transactions),
        "baris_digabung": merged_count,
        "total_debit": totals["debit"],
        "total_kredit": totals["kredit"],
        "peringatan_integritas": warnings,
        "baris_gagal": len(unreadable_rows or []),
        "baris_gagal_detail": unreadable_rows or [],
    }


def _header_columns(row) -> dict[str, int]:
    labels = {}
    for index, value in enumerate(row):
        if isinstance(value, str):
            label = value.strip().lower()
            if label in {"tanggal", "deskripsi", "debit", "kredit", "saldo"}:
                labels[label] = index
    return labels


def parse_mutasi_xlsx(content: bytes, *, include_report: bool = False):
    """Mengambil transaksi debit/kredit dan detail baris lanjutannya dari semua sheet."""
    workbook = openpyxl.load_workbook(BytesIO(content), data_only=True, read_only=True)
    transactions = []
    statement_totals = {}
    unreadable_rows = []

    try:
        for worksheet in workbook.worksheets:
            current_date = None
            current_time = None
            header = {}
            last_transaction = None

            for row_number, row in enumerate(worksheet.iter_rows(values_only=True), start=1):
                if not any(value is not None for value in row):
                    continue

                row_label = " ".join(
                    str(value).strip().lower()
                    for value in row
                    if isinstance(value, str) and value.strip()
                )
                summary_kind = None
                if re.search(r"\btotal\s+(?:debit|pengeluaran)\b", row_label):
                    summary_kind = "debit"
                elif re.search(r"\btotal\s+(?:kredit|credit|pemasukan)\b", row_label):
                    summary_kind = "kredit"
                if summary_kind:
                    summary_values = [
                        amount
                        for value in row
                        for amount in _cell_money_values(value)
                    ]
                    if summary_values:
                        statement_totals[summary_kind] = (
                            statement_totals.get(summary_kind, Decimal(0))
                            + abs(summary_values[-1])
                        )
                    last_transaction = None
                    continue

                columns = _header_columns(row)
                if "debit" in columns and "tanggal" in columns:
                    header = columns
                    continue

                row_date = next(
                    (parsed for value in row if (parsed := _parse_date(value)) is not None),
                    None,
                )
                invalid_date_value = any(
                    isinstance(value, str)
                    and DATE_PATTERN.search(value)
                    and _parse_date(value) is None
                    for value in row
                )
                row_time = next(
                    (parsed for value in row if (parsed := _parse_time(value)) is not None),
                    None,
                )
                if row_date:
                    current_date = row_date
                    current_time = row_time
                elif row_time:
                    current_time = row_time
                    if last_transaction and last_transaction["waktu"] is None and current_date:
                        last_transaction["waktu"] = datetime.combine(current_date, row_time)

                amount = None
                jenis = None
                debit_index = header.get("debit")
                if debit_index is not None and debit_index < len(row):
                    debit_values = _cell_money_values(row[debit_index])
                    amount = next((value for value in debit_values if value != 0), None)
                    if amount is not None:
                        jenis = "debit"
                if amount is None:
                    credit_index = header.get("kredit")
                    if credit_index is not None and credit_index < len(row):
                        credit_values = _cell_money_values(row[credit_index])
                        amount = next((value for value in credit_values if value != 0), None)
                        if amount is not None:
                            jenis = "kredit"

                amounts = [
                    value
                    for cell in row
                    for value in _money_values(cell)
                ]
                if amount is None:
                    amount = next((value for value in amounts if value < 0), None)
                    if amount is not None:
                        jenis = "debit"
                    elif row_date and not header:
                        amount = next((value for value in amounts if value > 0), None)
                        if amount is not None:
                            jenis = "kredit"

                description_parts = [
                    text
                    for value in row
                    if (text := _clean_description(value))
                ]
                row_description = " ".join(description_parts)

                if amount is not None and jenis:
                    if invalid_date_value:
                        unreadable_rows.append(
                            f"{worksheet.title} baris {row_number}: tanggal transaksi tidak valid."
                        )
                        continue
                    if current_date is None:
                        unreadable_rows.append(
                            f"{worksheet.title} baris {row_number}: transaksi tanpa tanggal."
                        )
                        continue

                    balance = None
                    debit_cell_index = None
                    saldo_index = header.get("saldo")
                    if saldo_index is not None and saldo_index < len(row):
                        saldo_values = _cell_money_values(row[saldo_index])
                        balance = next((value for value in saldo_values if value >= 0), None)
                    if balance is None:
                        for index, value in enumerate(row):
                            values = _cell_money_values(value)
                            if amount in values:
                                debit_cell_index = index
                                following = values[values.index(amount) + 1:]
                                balance = next((value for value in following if value >= 0), None)
                                if balance is None:
                                    for next_value in row[index + 1:]:
                                        balance_values = _cell_money_values(next_value)
                                        balance = next((value for value in balance_values if value >= 0), None)
                                        if balance is not None:
                                            break
                                break
                    if balance is None and saldo_index is not None:
                        if saldo_index < len(row) and saldo_index != debit_cell_index:
                            saldo_values = _cell_money_values(row[saldo_index])
                            balance = next((amount for amount in saldo_values if amount >= 0), None)
                    transaction = {
                        "tanggal": current_date,
                        "waktu": datetime.combine(current_date, current_time) if current_time else None,
                        "deskripsi": row_description,
                        "jenis": jenis,
                        "jumlah": abs(amount).quantize(Decimal("0.01")),
                        "saldo": balance.quantize(Decimal("0.01")) if balance is not None else None,
                        "sumber_sheet": worksheet.title,
                    }
                    transactions.append(transaction)
                    last_transaction = transaction
                elif amounts:
                    last_transaction = None
                elif last_transaction and row_description:
                    last_transaction["deskripsi"] = (
                        f"{last_transaction['deskripsi']} {row_description}".strip()
                    )
    finally:
        workbook.close()

    if not transactions:
        raise ValueError("Tidak ditemukan transaksi debit pada file Excel.")
    report = _build_parse_report(transactions, statement_totals, unreadable_rows)
    return report if include_report else report["mutasi"]


PDF_PAGE_PATTERN = re.compile(r"^Page\s+\d+\s+of\s+\d+$", re.IGNORECASE)
PDF_SUMMARY_PATTERN = re.compile(
    r"^(?:Saldo Awal|Total Kredit|Total Debit|Saldo Akhir|IMPORTANT!|"
    r"User ID, Password|Your User ID)",
    re.IGNORECASE,
)
PDF_METADATA_PATTERN = re.compile(
    r"^(?:Laporan Rekening/|Periode:|No\. Rekening\s*:|Jenis Produk\s*:|"
    r"Nama\s*:|Mata Uang\s*:|Tanggal\s+Deskripsi\s+Debit)",
    re.IGNORECASE,
)


def parse_mutasi_pdf(content: bytes, *, include_report: bool = False):
    """Mengambil mutasi debit/kredit dari rekening koran PDF berbasis teks."""
    transactions = []
    statement_totals = {}
    has_text = False
    current_date = None
    last_transaction = None
    pending_transaction = None
    unreadable_rows = []

    try:
        with pdfplumber.open(BytesIO(content)) as document:
            for page_number, page in enumerate(document.pages, start=1):
                text = page.extract_text()
                if not text:
                    continue
                has_text = True

                for line in text.splitlines():
                    line = line.strip()
                    if not line or PDF_PAGE_PATTERN.match(line) or PDF_METADATA_PATTERN.match(line):
                        continue
                    summary_match = re.match(
                        r"^Total\s+(Debit|Kredit|Credit)\b",
                        line,
                        re.IGNORECASE,
                    )
                    if summary_match:
                        summary_kind = (
                            "debit"
                            if summary_match.group(1).casefold() == "debit"
                            else "kredit"
                        )
                        summary_values = _money_values(line[summary_match.end():])
                        if summary_values:
                            statement_totals[summary_kind] = (
                                statement_totals.get(summary_kind, Decimal(0))
                                + abs(summary_values[-1])
                            )
                    if PDF_SUMMARY_PATTERN.match(line):
                        last_transaction = None
                        pending_transaction = None
                        continue

                    date_match = re.match(
                        r"^(\d{1,2}(?:\s+[A-Za-z]{3,9}\s+|[/-]\d{1,2}[/-])\d{4})\b",
                        line,
                        re.IGNORECASE,
                    )
                    if date_match:
                        current_date = _parse_date(date_match.group(1))
                        if current_date is None:
                            unreadable_rows.append(
                                f"PDF halaman {page_number}: tanggal transaksi tidak valid."
                            )
                            pending_transaction = None
                            last_transaction = None
                            continue
                        money_matches = list(MONEY_PATTERN.finditer(line))
                        if not money_matches:
                            pending_transaction = {
                                "tanggal": current_date,
                                "waktu": _parse_time(line),
                                "deskripsi": _clean_description(
                                    line[date_match.end():]
                                ),
                                "page_number": page_number,
                            }
                            last_transaction = None
                            continue

                        pending_transaction = None
                        debit_match = money_matches[0]
                        amount = _parse_money(debit_match.group())
                        if amount == 0:
                            last_transaction = None
                            continue
                        jenis = "debit" if amount < 0 else "kredit"
                        description = _clean_description(
                            line[date_match.end():debit_match.start()]
                        )
                        following_values = _money_values(line[debit_match.end():])
                        balance = next(
                            (amount for amount in following_values if amount >= 0),
                            None,
                        )
                        parsed_time = _parse_time(line)
                        transaction = {
                            "tanggal": current_date,
                            "waktu": (
                                datetime.combine(current_date, parsed_time)
                                if current_date and parsed_time else None
                            ),
                            "deskripsi": description,
                            "jenis": jenis,
                            "jumlah": abs(amount).quantize(Decimal("0.01")),
                            "saldo": (
                                balance.quantize(Decimal("0.01"))
                                if balance is not None else None
                            ),
                            "sumber_sheet": f"PDF halaman {page_number}",
                        }
                        transactions.append(transaction)
                        last_transaction = transaction
                        continue

                    if pending_transaction:
                        parsed_time = _parse_time(line)
                        money_matches = list(MONEY_PATTERN.finditer(line))
                        if money_matches:
                            amount = _parse_money(money_matches[0].group())
                            if amount == 0:
                                continue
                            following_values = _money_values(
                                line[money_matches[0].end():]
                            )
                            balance = next(
                                (value for value in following_values if value >= 0),
                                None,
                            )
                            description = " ".join(
                                part for part in (
                                    pending_transaction["deskripsi"],
                                    _clean_description(line),
                                )
                                if part
                            )
                            transaction_date = pending_transaction["tanggal"]
                            transaction_time = (
                                pending_transaction["waktu"] or parsed_time
                            )
                            transaction = {
                                "tanggal": transaction_date,
                                "waktu": (
                                    datetime.combine(transaction_date, transaction_time)
                                    if transaction_date and transaction_time else None
                                ),
                                "deskripsi": description,
                                "jenis": "debit" if amount < 0 else "kredit",
                                "jumlah": abs(amount).quantize(Decimal("0.01")),
                                "saldo": (
                                    balance.quantize(Decimal("0.01"))
                                    if balance is not None else None
                                ),
                                "sumber_sheet": (
                                    f"PDF halaman {pending_transaction['page_number']}"
                                ),
                            }
                            transactions.append(transaction)
                            last_transaction = transaction
                            current_date = transaction_date
                            pending_transaction = None
                            continue

                        if parsed_time and pending_transaction["waktu"] is None:
                            pending_transaction["waktu"] = parsed_time
                        continuation = _clean_description(line)
                        if continuation:
                            pending_transaction["deskripsi"] = (
                                f"{pending_transaction['deskripsi']} {continuation}".strip()
                            )
                        continue

                    if not last_transaction:
                        continue
                    parsed_time = _parse_time(line)
                    if parsed_time:
                        if last_transaction["waktu"] is None:
                            last_transaction["waktu"] = datetime.combine(
                                last_transaction["tanggal"], parsed_time
                            )
                        continuation = _clean_description(line)
                        if continuation:
                            last_transaction["deskripsi"] = (
                                f"{last_transaction['deskripsi']} {continuation}".strip()
                            )
                        continue
                    continuation = _clean_description(line)
                    if continuation:
                        last_transaction["deskripsi"] = (
                            f"{last_transaction['deskripsi']} {continuation}".strip()
                        )
    except PDFPasswordIncorrect as error:
        raise ValueError(
            "PDF dilindungi kata sandi. Simpan salinan PDF tanpa kata sandi lalu unggah kembali."
        ) from error
    except PDFSyntaxError as error:
        raise ValueError("File bukan dokumen PDF rekening koran yang valid.") from error

    if not has_text:
        raise ValueError(
            "PDF tidak memiliki teks yang bisa dibaca. PDF hasil scan/gambar belum didukung; "
            "gunakan PDF hasil unduh bank atau unggah file XLSX."
        )
    if pending_transaction:
        unreadable_rows.append(
            f"PDF halaman {pending_transaction['page_number']}: baris transaksi tidak lengkap."
        )
    if not transactions:
        raise ValueError("Tidak ditemukan transaksi debit pada file PDF.")
    report = _build_parse_report(transactions, statement_totals, unreadable_rows)
    return report if include_report else report["mutasi"]
