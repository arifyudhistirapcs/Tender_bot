"""Judul BRI 8 Des 2026 (HSM untuk BRImo) dibuang karena tidak ada kata kunci IT."""

from datetime import date

import pytest

from tenderbot.config import load_keywords
from tenderbot.filters import evaluate
from tenderbot.models import Item

KW = load_keywords()
TODAY = date(2026, 12, 9)
URL = "https://bri.co.id/web/guest/auction-info"


def _eval(title, published="2026-12-08"):
    item = Item(bank="BRI", title=title, url=URL, source_type="portal", published=published)
    return evaluate(item, KW, TODAY), item


@pytest.mark.parametrize("title", [
    "Pengumuman Tender Umum Pengadaan HSM Untuk BRIMO UKLN Taiwan",
    "Pengumuman Tender Umum Pengadaan Hardware Security Module Kantor Pusat",
    "Pengumuman Tender Umum Pengadaan Pengembangan Fitur BRImo 2027",
])
def test_judul_hsm_brimo_lolos(title):
    result, item = _eval(title)
    assert result.passed, result.reason
    assert item.category == "aplikasi_it"


@pytest.mark.parametrize("title", [
    "Pengumuman Tender Umum Pengadaan Kontraktor Pelaksana Renovasi Pekerja DFR Group "
    "Menara BRIPENS Lantai 7",
    "Pengumuman Tender Umum Pengadaan Pencetakan Brosur Promosi Kantor Cabang",
])
def test_judul_non_it_tetap_dibuang(title):
    result, _ = _eval(title)
    assert not result.passed
