"""Judul/tanggal tutup BNI dan alasan "sudah tutup" dengan tanggal + asal."""

import json
from datetime import date

from tenderbot.inbox import load_inbox
from tenderbot.models import Item, split_row_dates
from tenderbot.status import compute_status, report_decision

BNI_ROW = ("IT Pengadaan Enhancement Key Protection & Key Management Solution untuk Aplikasi "
           "02 Desember 2026 04 Desember 2026 OPEN")
BNI_TITLE = "IT Pengadaan Enhancement Key Protection & Key Management Solution untuk Aplikasi"


def test_split_row_dates_judul_bersih_dan_tanggal_kedua_tutup():
    assert split_row_dates(BNI_ROW) == (BNI_TITLE, "2026-12-02", "2026-12-04", "open")


def test_split_row_dates_closed_dan_tanpa_pola():
    title, op, cl, mark = split_row_dates("Pengadaan X 21 Oktober 2026 23 Oktober 2026 CLOSED")
    assert (title, op, cl, mark) == ("Pengadaan X", "2026-10-21", "2026-10-23", "closed")
    assert split_row_dates("Pengadaan Y 03 November 2026") == ("Pengadaan Y 03 November 2026",
                                                              None, None, None)


def _load(tmp_path, title):
    p = tmp_path / "i.json"
    p.write_text(json.dumps({"run_date": "2026-12-07", "items": [
        {"bank": "BNI", "title": title, "url": "https://tenderannouncement.bni.co.id/",
         "source_type": "portal"}]}), encoding="utf-8")
    return load_inbox(p).items[0]


def test_inbox_bni_judul_bersih_status_berjalan(tmp_path):
    item = _load(tmp_path, BNI_ROW)
    assert item.title == BNI_TITLE
    assert item.reg_close == "2026-12-04" and item.reg_open == "2026-12-02"
    assert compute_status(item, date(2026, 12, 3)) == "berjalan"


def test_inbox_bni_closed_dibuang_dengan_tanggal_dan_asal(tmp_path):
    item = _load(tmp_path, "Pengadaan X 21 Oktober 2026 23 Oktober 2026 CLOSED")
    item.status = compute_status(item, date(2026, 12, 7))
    assert report_decision(item, date(2026, 12, 7)) == (
        False, "sudah tutup (tutup 23 Okt 2026, dari tabel portal)")


def test_alasan_tutup_dari_pdf_halaman_detail_dan_tanpa_asal():
    today = date(2026, 12, 2)
    pdf = Item(bank="BRI", title="Sewa Layanan SIM Card", url="u", reg_close="2026-11-27",
               date_sources={"reg_close": "PDF"})
    pdf.status = compute_status(pdf, today)
    assert report_decision(pdf, today)[1] == "sudah tutup (tutup 27 Nov 2026, dari PDF)"
    det = Item(bank="B", title="T", url="u", submit_close="2026-11-20",
               date_sources={"submit_close": "halaman detail"})
    det.status = compute_status(det, today)
    assert report_decision(det, today)[1] == "sudah tutup (tutup 20 Nov 2026, dari halaman detail)"
    bare = Item(bank="B", title="T", url="u", deadline="2026-11-20")
    bare.status = compute_status(bare, today)
    assert report_decision(bare, today)[1] == "sudah tutup (tutup 20 Nov 2026)"
