"""Uji dedup akhiran nomor referensi dan url bersama berjudul sama."""

from datetime import date

from tenderbot.dedup import _strip_method_suffix, has_distinct_titles, is_near_duplicate
from tenderbot.models import Item
from tenderbot.pipeline import RunReport, process_candidates
from tenderbot.state import State
from tenderbot.config import load_keywords

KW = load_keywords()
URL_SUMUT = ("https://www.banksumut.co.id/id/pengadaan/pengadaan-sistem-dan-perangkat-"
             "perekam-data-transaksi-usaha-wajib-pajak-dengan-s")
JUDUL = ("Pengadaan Sistem Dan Perangkat Perekam Data Transaksi Usaha Wajib Pajak "
         "Dengan Sistem Sewa (Managed Service) Pada Pemerintah Daerah")
NOMOR = " (No. 021/LPd-PP/TPBX/L/2026)"


def _seen_count(state):
    return len(state.seen)


def _run(items, tmp_path, day=date(2026, 12, 16)):
    state = State.load(tmp_path)
    process_candidates(items, KW, state, day, day.isoformat(),
                       RunReport(run_date=day.isoformat(), mode="full"), enrich=False)
    return state


def test_akhiran_nomor_referensi_dibuang():
    for suffix in (NOMOR, " (Nomor: 12/A/2026)", " (No: 12/A/2026)"):
        assert _strip_method_suffix("Pengadaan X" + suffix) == "Pengadaan X"
    # nomor paket di badan judul tetap
    assert _strip_method_suffix("Pengadaan X Paket 2") == "Pengadaan X Paket 2"


def test_judul_dengan_nomor_referensi_duplikat_judul_lama():
    item = Item(bank="Bank Sumut", title=JUDUL + NOMOR, url=URL_SUMUT, published="")
    seen = [("Bank Sumut", JUDUL, "2026-12-15")]
    assert is_near_duplicate(item, seen, date(2026, 12, 16))


def test_nomor_paket_di_badan_judul_bukan_duplikat():
    a = Item(bank="Bank Sumut", title="Pengadaan Perangkat Jaringan Paket 1 Tahun 2026",
             url="https://x/a", published="")
    seen = [("Bank Sumut", "Pengadaan Perangkat Jaringan Paket 2 Tahun 2026", "2026-12-15")]
    assert not is_near_duplicate(a, seen, date(2026, 12, 16))


def test_has_distinct_titles():
    assert not has_distinct_titles([JUDUL, JUDUL + NOMOR])
    assert not has_distinct_titles([JUDUL, JUDUL + " Tahun 2027"])  # satu memuat yang lain
    assert has_distinct_titles(["Pengadaan Aplikasi Mobile Banking", "Pengadaan Server Data Center"])
    assert not has_distinct_titles([JUDUL])


def test_pipeline_url_sama_judul_sama_satu_run_hanya_satu(tmp_path):
    items = [
        Item(bank="Bank Sumut", title=JUDUL, url=URL_SUMUT, source_type="portal"),
        Item(bank="Bank Sumut", title=JUDUL + NOMOR, url=URL_SUMUT, source_type="research"),
    ]
    state = _run(items, tmp_path)
    assert _seen_count(state) == 1


def test_pipeline_maluku_malut_dua_tender_berbeda_satu_url(tmp_path):
    url = "https://www.bpdmalut.co.id/informasitender"
    items = [
        Item(bank="Bank Maluku Malut", title="Pengadaan Aplikasi Mobile Banking Tahun 2026",
             url=url, source_type="portal"),
        Item(bank="Bank Maluku Malut", title="Pengadaan Perangkat Server Data Center Tahun 2026",
             url=url, source_type="portal"),
    ]
    state = _run(items, tmp_path)
    assert _seen_count(state) == 2
