"""Kartu BRI HSM: tanggal pendaftaran dari label Pendaftaran (bukan Pengumuman)
dan durasi tidak boleh berupa angka tahun ("2026 hari")."""
from tenderbot.enrich import extract_fields

HSM = (
    "Pengumuman Tender Umum Pengadaan HSM Untuk BRIMO UKLN Taiwan. "
    "Pengadaan HSM sebanyak 5 unit. "
    "Pendaftaran Peserta Tender Umum Hari/Tanggal Pengumuman:Selasa, Rabu dan Kamis/ "
    "8, 9 dan 10 Desember 2026 Hari/Tanggal Pendaftaran :Rabu, Kamis dan Jumat/ "
    "9, 10 dan 11 Desember 2026 Jam Pendaftaran :09.00 – 15.00 WIB"
)
MENARA = (
    "Pengelolaan Menara BRI BSD Periode Tahun 2027 - 2028\n"
    "1. Pendaftaran Peserta Tender Umum\nTanggal  :  3, 4, dan 7 Desember 2026\n"
    "Pukul\n: 10.00 s/d 15.00 WIB\n"
)


def test_hsm_tanggal_dari_label_pendaftaran():
    f = extract_fields(HSM)
    assert f["reg_open"] == "2026-12-09"
    assert f["reg_close"] == "2026-12-11"
    assert f["volume"] == "5 unit"


def test_hsm_tanpa_durasi_angka_tahun():
    assert "duration" not in extract_fields(HSM)


def test_durasi_sah_tetap_terbaca():
    assert extract_fields("Jangka waktu pekerjaan 36 (tiga puluh enam) bulan")["duration"] == "36 bulan"
    assert extract_fields("pada 10 Desember 2026 Hari kerja. Jangka waktu 90 hari kalender")["duration"] == "90 hari"


def test_menara_tanpa_label_pengumuman_tetap():
    f = extract_fields(MENARA)
    assert (f["reg_open"], f["reg_close"]) == ("2026-12-03", "2026-12-07")
    assert "duration" not in f
