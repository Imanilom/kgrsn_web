from datetime import date, datetime, time
from decimal import Decimal
from io import BytesIO
import unittest

from fpdf import FPDF
import openpyxl

from services.mutasi_kas import (
    _build_parse_report,
    _parse_date,
    parse_mutasi_pdf,
    parse_mutasi_xlsx,
)


def _workbook_bytes() -> bytes:
    workbook = openpyxl.Workbook()
    first = workbook.active
    first.append(["Tanggal", None, "Deskripsi", None, "Debit", None, None, "Kredit", "Saldo"])
    first.append(["14 Jul 2026", "TR TO REMITT", None, None, -2030000, None, None, None, 7990000.14])
    first.append([time(8, 53, 14), "001283401137 CENAIDJA", None, None, None, None, None, None, None])
    first.append([None, "Pembayaran Daging Tegalsari 12 July", None, None, None, None, None, None, None])
    first.append(["14 Jul 2026", "REMITTANCE CR", None, None, None, None, None, 10000000, 17000000.14])
    first.append(["15 Jul 2026", "Saldo tanpa transaksi", None, None, None, None, None, None, 123.45])

    continuation = workbook.create_sheet("Continuation")
    continuation.append([
        "15 Jul 2026        TR TO REMITT                                                     "
        "-4,950,000.00                                             25,837,600.14\n"
        "12:52:58          OCTOmobile TO WINDA WIDIYANTI\n"
        "pembayaran jeruk medan bangodua 12 july",
    ])
    continuation.append([
        "16 Jul 2026\nTR TO REMITT\nTransfer supplier -175.000,00 saldo 25.662.600,14",
    ])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


def _pdf_bytes() -> bytes:
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Arial", size=10)
    pdf.multi_cell(
        0,
        6,
        "Laporan Rekening/Statement of Account\n"
        "Periode: 01 Sep 2026 - 30 Sep 2026\n"
        "Tanggal Deskripsi Debit Kredit Saldo\n"
        "01 Sep 2026 TR TO REMITT -565,500.00 20,488,671.14\n"
        "OCTOmobile TO SURADI\n"
        "06:10:24\n"
        "001364805098 BMRIIDJA\n"
        "bb-jagungpipil-tgs-30\n"
        "02 Sep 2026 REMITTANCE CR - BIFAST 50,000,000.00 70,488,671.14\n"
        "03 Sep 2026 OVERBOOKING - 175,000.00 70,313,671.14\n"
        "10:15:30\n"
        "Pembayaran supplier\n"
        "Saldo Awal IDR 21,054,171.14\n"
        "Total Debit IDR 740,500.00",
    )
    return bytes(pdf.output())


def _pdf_multipage_continuation_bytes() -> bytes:
    pdf = FPDF()
    pdf.set_font("Arial", size=10)
    pdf.add_page()
    pdf.multi_cell(
        0,
        6,
        "Laporan Rekening/Statement of Account\n"
        "Tanggal Deskripsi Debit Kredit Saldo\n"
        "01 Sep 2026 TR TO REMITT -565,500.00 20,488,671.14\n"
        "Pembayaran supplier bagian pertama",
    )
    pdf.add_page()
    pdf.multi_cell(
        0,
        6,
        "Tanggal Deskripsi Debit Kredit Saldo\n"
        "bagian kedua dari keterangan\n"
        "05 Sep 2026 TR TO REMITT",
    )
    pdf.add_page()
    pdf.multi_cell(0, 6, "-175,000.00 20,313,671.14")
    return bytes(pdf.output())


def _pdf_transaction_detail_split_across_pages_bytes() -> bytes:
    pdf = FPDF()
    pdf.set_font("Arial", size=10)
    pdf.add_page()
    pdf.multi_cell(
        0,
        6,
        "Laporan Rekening/Statement of Account\n"
        "Tanggal Deskripsi Debit Kredit Saldo\n"
        "04 Nov 2026 TR TO REMITT OCTOmobile TO RIZKI FADLILAH RACHMAT "
        "-3,540,000.00 36,504,230.14\n"
        "Page 5 of 34",
    )
    pdf.add_page()
    pdf.multi_cell(
        0,
        6,
        "Tanggal Deskripsi Debit Kredit Saldo\n"
        "Page 6 of 34\n"
        "23:30:40 001455020646 BSMDIDJA\n"
        "ops-gas-bangodua-3",
    )
    return bytes(pdf.output())


class MutasiKasParserTests(unittest.TestCase):
    def test_parse_pdf_date_formats(self):
        self.assertEqual(_parse_date("22/11/2026").isoformat(), "2026-11-22")
        self.assertEqual(_parse_date("22 Nov 2026").isoformat(), "2026-11-22")
        self.assertEqual(_parse_date("22 November 2026").isoformat(), "2026-11-22")

    def test_parse_debits_credits_and_continuation_descriptions(self):
        mutasis = parse_mutasi_xlsx(_workbook_bytes())

        self.assertEqual(len(mutasis), 4)
        first, credit, second, third = mutasis
        self.assertEqual(first["tanggal"].isoformat(), "2026-07-14")
        self.assertEqual(first["jenis"], "debit")
        self.assertEqual(first["waktu"].strftime("%H:%M:%S"), "08:53:14")
        self.assertEqual(first["jumlah"], 2030000)
        self.assertEqual(first["saldo"], Decimal("7990000.14"))
        self.assertIn("Pembayaran Daging Tegalsari 12 July", first["deskripsi"])
        self.assertEqual(credit["jenis"], "kredit")
        self.assertEqual(credit["jumlah"], Decimal("10000000.00"))
        self.assertEqual(credit["saldo"], Decimal("17000000.14"))
        self.assertEqual(second["tanggal"].isoformat(), "2026-07-15")
        self.assertEqual(second["waktu"].strftime("%H:%M:%S"), "12:52:58")
        self.assertEqual(second["jumlah"], 4950000)
        self.assertEqual(second["saldo"], Decimal("25837600.14"))
        self.assertIn("pembayaran jeruk medan bangodua 12 july", second["deskripsi"])
        self.assertEqual(third["jumlah"], 175000)
        self.assertEqual(third["saldo"], Decimal("25662600.14"))

    def test_parse_pdf_debits_credits_and_skip_summary(self):
        mutasis = parse_mutasi_pdf(_pdf_bytes())

        self.assertEqual(len(mutasis), 3)
        first, credit, second = mutasis
        self.assertEqual(first["tanggal"].isoformat(), "2026-09-01")
        self.assertEqual(first["jenis"], "debit")
        self.assertEqual(first["waktu"].strftime("%H:%M:%S"), "06:10:24")
        self.assertEqual(first["jumlah"], Decimal("565500.00"))
        self.assertEqual(first["saldo"], Decimal("20488671.14"))
        self.assertIn("bb-jagungpipil-tgs-30", first["deskripsi"])
        self.assertEqual(credit["jenis"], "kredit")
        self.assertEqual(credit["jumlah"], Decimal("50000000.00"))
        self.assertEqual(credit["saldo"], Decimal("70488671.14"))
        self.assertEqual(second["tanggal"].isoformat(), "2026-09-03")
        self.assertEqual(second["waktu"].strftime("%H:%M:%S"), "10:15:30")
        self.assertEqual(second["jumlah"], Decimal("175000.00"))
        self.assertEqual(second["saldo"], Decimal("70313671.14"))
        self.assertIn("Pembayaran supplier", second["deskripsi"])

        report = parse_mutasi_pdf(_pdf_bytes(), include_report=True)
        self.assertEqual(report["total_debit"], Decimal("740500.00"))
        self.assertEqual(report["total_kredit"], Decimal("50000000.00"))
        self.assertEqual(report["peringatan_integritas"], [])

    def test_merge_split_rows_and_report_balance_discontinuity(self):
        transactions = [
            {
                "tanggal": date(2026, 11, 1),
                "waktu": None,
                "deskripsi": "TR TO REMITT",
                "jenis": "debit",
                "jumlah": Decimal("269500.00"),
                "saldo": Decimal("92290323.00"),
                "sumber_sheet": "PDF halaman 8",
            },
            {
                "tanggal": date(2026, 11, 1),
                "waktu": datetime(2026, 11, 1, 10, 0, 0),
                "deskripsi": "TR TO REMITT OCTOmobile TO RISKA LIYA",
                "jenis": "debit",
                "jumlah": Decimal("269500.00"),
                "saldo": Decimal("92290323.00"),
                "sumber_sheet": "PDF halaman 9",
            },
            {
                "tanggal": date(2026, 11, 2),
                "waktu": datetime(2026, 11, 2, 10, 0, 0),
                "deskripsi": "Transfer supplier",
                "jenis": "debit",
                "jumlah": Decimal("100.00"),
                "saldo": Decimal("92290000.00"),
                "sumber_sheet": "PDF halaman 9",
            },
        ]

        report = _build_parse_report(transactions)

        self.assertEqual(report["baris_terbaca"], 3)
        self.assertEqual(report["baris_digabung"], 1)
        self.assertEqual(len(report["mutasi"]), 2)
        self.assertIn("RISKA LIYA", report["mutasi"][0]["deskripsi"])
        self.assertEqual(
            report["mutasi"][0]["waktu"],
            datetime(2026, 11, 1, 10, 0, 0),
        )
        self.assertEqual(len(report["peringatan_integritas"]), 1)
        self.assertIn("PDF halaman 9", report["peringatan_integritas"][0])

    def test_parse_pdf_transactions_split_across_page_boundaries(self):
        mutasis = parse_mutasi_pdf(_pdf_multipage_continuation_bytes())

        self.assertEqual(len(mutasis), 2)
        first, second = mutasis
        self.assertIn("bagian kedua dari keterangan", first["deskripsi"])
        self.assertEqual(second["tanggal"].isoformat(), "2026-09-05")
        self.assertEqual(second["jenis"], "debit")
        self.assertEqual(second["jumlah"], Decimal("175000.00"))
        self.assertEqual(second["saldo"], Decimal("20313671.14"))
        self.assertEqual(second["sumber_sheet"], "PDF halaman 2")

    def test_parse_pdf_keeps_references_after_time_on_next_page(self):
        mutasis = parse_mutasi_pdf(_pdf_transaction_detail_split_across_pages_bytes())

        self.assertEqual(len(mutasis), 1)
        transaction = mutasis[0]
        self.assertEqual(transaction["tanggal"], date(2026, 11, 4))
        self.assertEqual(transaction["waktu"], datetime(2026, 11, 4, 23, 30, 40))
        self.assertEqual(transaction["jumlah"], Decimal("3540000.00"))
        self.assertEqual(transaction["saldo"], Decimal("36504230.14"))
        self.assertIn("001455020646 BSMDIDJA", transaction["deskripsi"])
        self.assertIn("ops-gas-bangodua-3", transaction["deskripsi"])
