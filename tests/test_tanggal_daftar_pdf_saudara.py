"""Daftar tanggal pendaftaran ("3, 4, dan 7 Desember") dan PDF tender saudara
di halaman daftar bersama (Menara BRI BSD vs Semarang)."""
from datetime import date

from tenderbot.dates_id import parse_date_range
from tenderbot.enrich import extract_fields, pdf_matches_title

HEAD = (
    "Model 54\n PT Bank Rakyat Indonesia (Persero) Tbk\nMENARA BRILLIAN\n"
    "Perihal\n:\nPengumuman Tender Umum Pengadaan Pekerjaan Jasa\n"
    "Pengelolaan Menara BRI {kota} Periode Tahun 2027 - 2028\n"
    "Kepada Yth.\nCalon Peserta Tender Umum\nDi Tempat\n"
    "Sehubungan dengan Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI {kota} Periode Tahun 2027 - 2028, "
    "PT.Bank Rakyat Indonesia (Persero) Tbk mengundang Penyedia Barang dan/atau Jasa.\n"
    "1. Pendaftaran Peserta Tender Umum\nTanggal  :  3, 4, dan 7 Desember 2026\n"
    "Pukul\n: 10.00 s/d 15.00 WIB\nTempat\n: Procurement Group BRI\n"
)
PDF_BSD = HEAD.format(kota="BSD")
PDF_SMG = HEAD.format(kota="Semarang")
T_BSD = "Pengumuman Tender Umum Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI BSD Periode Tahun 2027 - 2028"
T_SMG = "Pengumuman Tender Umum Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI Semarang Periode Tahun 2027 - 2028"
T_VSAT = "Pengumuman Tender Umum (Lelang) Pengadaan Kontrak Payung VSAT Tahun 2027"


def test_daftar_tanggal_pdf_bri_asli():
    f = extract_fields(PDF_BSD)
    assert f["reg_open"] == "2026-12-03"
    assert f["reg_close"] == "2026-12-07"


def test_bentuk_daftar_lain():
    assert parse_date_range("3, 4 dan 7 Desember 2026") == (date(2026, 12, 3), date(2026, 12, 7))
    assert parse_date_range("3 dan 4 Desember 2026") == (date(2026, 12, 3), date(2026, 12, 4))
    assert parse_date_range("29, 30 November dan 1 Desember 2026") == (
        date(2026, 11, 29), date(2026, 12, 1))


def test_rentang_lama_tak_berubah():
    assert parse_date_range("13 Oktober 2026 s.d 23 Oktober 2026") == (
        date(2026, 10, 13), date(2026, 10, 23))
    assert parse_date_range("Rabu/20, 23 s.d. 25 November 2026") == (
        date(2026, 11, 20), date(2026, 11, 25))
    assert parse_date_range("13 Oktober 2026") == (date(2026, 10, 13), None)


def test_pdf_bsd_ditolak_untuk_semarang_bila_ada_saudara():
    siblings = (T_BSD, T_SMG, T_VSAT)
    # Tanpa saudara, 91% kata cocok sehingga PDF salah diterima (bug lama).
    assert pdf_matches_title(T_SMG, PDF_BSD)
    assert not pdf_matches_title(T_SMG, PDF_BSD, siblings)
    assert pdf_matches_title(T_SMG, PDF_SMG, siblings)
    assert pdf_matches_title(T_BSD, PDF_BSD, siblings)
    assert not pdf_matches_title(T_BSD, PDF_SMG, siblings)
