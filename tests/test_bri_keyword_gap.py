"""Judul BRI 3-4 Des 2026 yang dibuang karena celah kata kunci (VSAT LEO, menara)."""

from datetime import date

import pytest

from tenderbot.config import load_keywords
from tenderbot.filters import evaluate
from tenderbot.models import Item

KW = load_keywords()
TODAY = date(2026, 12, 7)
URL = "https://bri.co.id/web/guest/auction-info"


def _eval(title, published):
    item = Item(bank="BRI", title=title, url=URL, source_type="portal", published=published)
    return evaluate(item, KW, TODAY), item


@pytest.mark.parametrize("title,published,category", [
    ("Pengumuman Tender Umum (Lelang) Pengadaan Kontrak Payung Kegiatan Instalasi Jaringan "
     "Komunikasi Internet Berbasis VSAT Low Earth Orbit (LEO) Dalam Rangka Mendukung "
     "Implementasi Unified Secured Access Service Edge (SASE) Solution BRI Tahun 2027 - 2028",
     "2026-12-04", "aplikasi_it"),
    ("Pengumuman Tender Umum Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI BSD "
     "Periode Tahun 2027 - 2028", "2026-12-03", "alih_daya"),
    ("Pengumuman Tender Umum Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI Semarang "
     "Periode Tahun 2027 - 2028", "2026-12-03", "alih_daya"),
])
def test_judul_bri_baru_lolos(title, published, category):
    result, item = _eval(title, published)
    assert result.passed, result.reason
    assert item.category == category


@pytest.mark.parametrize("title,published", [
    ("Pengumuman Tender Umum Pengadaan Konsultan Perencana Renovasi Facade Gedung BRI 1 Dan 2",
     "2026-12-02"),
    ("Pengumuman Pemenang Tender Umum Pengadaan Sewa Kendaraan Shuttle Untuk Information "
     "Technology Directorate BRI Tahun 2027", "2026-11-30"),
    ("Pengumuman Tender Umum Pengadaan Renovasi Gedung Kantor Cabang BRI", "2026-12-02"),
    ("Pengumuman Tender Umum Pengadaan Pengecatan Menara Telekomunikasi", "2026-12-02"),
])
def test_judul_bukan_target_tetap_dibuang(title, published):
    result, _ = _eval(title, published)
    assert not result.passed


def test_menara_bsd_dan_semarang_bukan_duplikat():
    from tenderbot.dedup import is_near_duplicate
    from tenderbot.models import normalize_text
    base = "Pengumuman Tender Umum Pengadaan Pekerjaan Jasa Pengelolaan Menara BRI {} Periode Tahun 2027 - 2028"
    a = Item(bank="BRI", title=base.format("BSD"), url=URL, published="2026-12-03")
    seen = [("BRI", normalize_text(base.format("Semarang")), "2026-12-03")]
    assert not is_near_duplicate(a, seen, TODAY)
    same = [("BRI", normalize_text(base.format("BSD")), "2026-12-03")]
    assert is_near_duplicate(a, same, TODAY)
