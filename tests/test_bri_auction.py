"""Judul nyata BRI Auction Info (2 Des 2026) dan kata buang sebagai kata utuh."""

from datetime import date

import pytest

from tenderbot.config import load_banks, load_keywords
from tenderbot.filters import evaluate
from tenderbot.models import Item

KW = load_keywords()
TODAY = date(2026, 12, 2)
URL = "https://bri.co.id/web/guest/auction-info"


def _eval(title, source_type="portal"):
    item = Item(bank="BRI", title=title, url=URL, source_type=source_type,
                published="2026-11-23")
    return evaluate(item, KW, TODAY), item


@pytest.mark.parametrize("title", [
    "Pengumuman Pelelangan (Tender Umum) Pengadaan Sewa Layanan SIM Card Untuk APN EDC Tahun 2027",
    "Pengumuman Pelelangan (Tender Umum) Pengadaan Sewa Layanan SIM Card IoT Smart Connectivity "
    "Untuk EDC Agen BRILink Tahun 2027 - 2028",
])
def test_judul_edc_bri_lolos_sebagai_edc(title):
    result, item = _eval(title)
    assert result.passed and item.category == "edc"


def test_ragunan_tidak_ditolak_kata_agunan():
    result, item = _eval(
        "Pengumuman Pelelangan (Tender Umum) Pengadaan Perangkat Monitoring System "
        "Command Center BRI Ragunan")
    assert result.passed and item.category == "aplikasi_it"


def test_agunan_sebagai_kata_utuh_tetap_ditolak():
    result, _ = _eval("Pengumuman Lelang Agunan Rumah Tinggal")
    assert not result.passed and "agunan" in result.reason


def test_bri_auction_info_dibaca_kolektor_browser():
    bri = {b.name: b for b in load_banks()}["BRI"]
    assert bri.access == "public"
    src = next(s for s in bri.sources if s.url == URL)
    assert src.needs_js is True
