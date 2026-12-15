"""Bank Sumut pindah ke /id/pengadaan (Des 2026): parser, kategori, dedup."""

from datetime import date

from conftest import FakeFetcher, read_fixture
from tenderbot.collectors.html_list import collect_html_list
from tenderbot.config import Bank, Source, load_banks, load_keywords
from tenderbot.dedup import is_near_duplicate
from tenderbot.filters import evaluate
from tenderbot.models import Item, normalize_text

URL = "https://www.banksumut.co.id/id/pengadaan"
TODAY = date(2026, 12, 15)
PEREKAM = (
    "Pengadaan Sistem Dan Perangkat Perekam Data Transaksi Usaha Wajib Pajak "
    "Dengan Sistem Sewa (Managed Service) Pada Pemerintah Daerah"
)
TPP = (
    "Pengadaan Third Party Processor (TPP) & Card Management System (CMS) "
    "Kartu Debit Berlogo Internasional Menggunakan Jaringan Visa"
)


def _collect():
    bank = Bank(name="Bank Sumut", sources=[Source(url=URL, type="html")])
    return collect_html_list(FakeFetcher({URL: (200, read_fixture("banksumut_pengadaan_2026-12-15.html"))}), bank, URL)


def test_parser_judul_tanggal_dan_url_detail():
    items = {i.title: i for i in _collect().items}
    assert set(items) == {PEREKAM, TPP}
    assert items[PEREKAM].published == "2026-12-11"
    assert items[TPP].published == "2026-12-07"
    assert items[PEREKAM].url.startswith("https://www.banksumut.co.id/id/pengadaan/pengadaan-sistem")


def test_sumber_bank_sumut_url_baru_tanpa_rss():
    bank = next(b for b in load_banks() if b.name == "Bank Sumut")
    assert [(s.url, s.type) for s in bank.sources] == [(URL, "html")]
    assert not bank.needs_js


def test_perekam_data_lolos_sebagai_aplikasi_it():
    item = next(i for i in _collect().items if i.title == PEREKAM)
    assert evaluate(item, load_keywords(), TODAY).passed
    assert item.category == "aplikasi_it"


def test_perekam_data_negatif_tanpa_frasa_tidak_lolos():
    item = Item(bank="Bank Sumut", title="Pengadaan Kendaraan Operasional Kantor Pusat", url="u",
                published="2026-12-11")
    assert not evaluate(item, load_keywords(), TODAY).passed


def test_tpp_cms_url_baru_tidak_dikirim_ulang():
    item = next(i for i in _collect().items if i.title == TPP)
    seen = [
        ("Bank Sumut", normalize_text("Pengadaan Third Party Processor (TPP) & Card Management System (CMS) Kartu D e bit Berlogo..."), ""),
        ("Bank Sumut", normalize_text(TPP), "2026-12-07"),
    ]
    assert is_near_duplicate(item, seen, TODAY)
