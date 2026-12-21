"""Uji: EDC tidak lolos dari evidence yang memuat tender tetangga."""

from datetime import date

from tenderbot.config import load_keywords
from tenderbot.filters import evaluate
from tenderbot.models import Item

KW = load_keywords()
TODAY = date(2026, 12, 21)
URL = "https://tenderannouncement.bni.co.id/"
EO = "Non-IT & Non Premises Pengadaan Jasa Event Organizer BNI Customer Gathering Imlek 2027"
EDC = "IT Penggabungan Pengadaan Sewa EDC FMS 20.000 Unit Android"
LB = "IT Pengadaan Load Balancer"
EVIDENCE = (
    f"{EO} 18 Desember 2026 23 Desember 2026 OPEN {EDC} "
    f"18 Desember 2026 22 Desember 2026 OPEN {LB} 18 Desember 2026"
)
TITLES = [EO, EDC, LB]


def _item(title, evidence, source_type="portal"):
    return Item(bank="BNI", title=title, url=URL, published="2026-12-18",
                evidence=evidence, source_type=source_type)


def test_event_organizer_tidak_jadi_edc():
    it = _item(EO, EVIDENCE)
    assert not evaluate(it, KW, TODAY, TITLES).passed
    assert it.category is None


def test_edc_sah_tetap_edc():
    it = _item(EDC, f"{EDC} 18 Desember 2026 OPEN {LB} 18 Desember 2026")
    assert evaluate(it, KW, TODAY, TITLES).passed
    assert it.category == "edc"


def test_evidence_sendiri_tanpa_tetangga_tetap_dipakai():
    it = _item("Pengadaan Perangkat Pembayaran", "Pengadaan Perangkat Pembayaran mesin EDC 500 unit")
    assert evaluate(it, KW, TODAY, ["Pengadaan Perangkat Pembayaran"]).passed
    assert it.category == "edc"


def test_berita_tidak_berubah():
    it = _item(EO, EVIDENCE, source_type="berita")
    assert evaluate(it, KW, TODAY, TITLES).passed
    assert it.category == "edc"
