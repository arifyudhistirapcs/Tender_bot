"""Parser tanggal bahasa Indonesia dan nilai rupiah.

Semua fungsi mengembalikan None bila sumber tidak memuat nilai yang jelas.
JANGAN menebak: lebih baik None daripada angka salah (lihat brief enrich).

Format tanggal yang didukung:
  - "13 Oktober 2026"
  - "29 Okt 26" (tahun dua digit dibaca sebagai 2026)
  - "Selasa, 13 Oktober 2026"            (hari di depan diabaikan)
  - "13 Oktober 2026 s.d 23 Oktober 2026" (rentang -> (mulai, selesai))
  - "13/10/2026" dan "13-10-2026"

Format rupiah yang didukung:
  - "Rp6.993.000.000,-"
  - "6.993.000.000"
  - "Rp 6.993.000.000,00"
Titik = pemisah ribuan (gaya Indonesia); koma = desimal (dibuang untuk int).
"""

from __future__ import annotations

import re
from datetime import date
from typing import Optional

# Nama bulan Indonesia -> nomor. Termasuk ejaan lama "Nopember" dan singkatan.
_MONTHS = {
    "januari": 1, "jan": 1,
    "februari": 2, "pebruari": 2, "feb": 2,
    "maret": 3, "mar": 3,
    "april": 4, "apr": 4,
    "mei": 5,
    "juni": 6, "jun": 6,
    "juli": 7, "jul": 7,
    "agustus": 8, "agust": 8, "agt": 8, "agu": 8,
    "september": 9, "sep": 9, "sept": 9,
    "oktober": 10, "okt": 10,
    "november": 11, "nopember": 11, "nov": 11, "nop": 11,
    "desember": 12, "des": 12,
}

# "13 Oktober 2026" atau "29 Okt 26" (kata bulan). Hari-nama di depan
# ditangani oleh pemanggil karena regex ini hanya menangkap angka-bulan-tahun.
_MONTH_ALT = "|".join(re.escape(m) for m in _MONTHS)
_RE_NAMED = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{2}}|\d{{4}})\b",
    re.IGNORECASE,
)
# "13/10/2026" atau "13-10-2026".
_RE_NUMERIC = re.compile(r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b")

# Pemisah rentang: "s.d", "s/d", "sampai dengan", "sampai", "hingga", "-", "–".
_RANGE_SPLIT = re.compile(
    r"\s*(?:s\.?/?d\.?|sampai\s+dengan|sampai|hingga|s\.d|–|—|\bs\b|/s|(?<=\s)-(?=\s))\s*",
    re.IGNORECASE,
)
_RE_MONTH_BEFORE = re.compile(rf"(?:{_MONTH_ALT})\.?\s*$", re.IGNORECASE)
# "19 s.d. 23 November 2026": bulan/tahun hanya ada di tanggal kedua.
_RE_DAY_RANGE = re.compile(
    rf"(?<!\d)(?<!\d/)(?<!\d-)(\d{{1,2}})\s*(?:s\.?\s*/?\s*d\.?|sampai\s+dengan|sampai|hingga|[-–—])\s*"
    rf"(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{2}}|\d{{4}})\b",
    re.IGNORECASE,
)

# "29 Oktober - 2 November 2026": tanggal pertama tanpa tahun, kedua lengkap.
_RE_MONTH_RANGE = re.compile(
    rf"(?<![\d/-])(\d{{1,2}})\s+({_MONTH_ALT})\.?\s*(?:s\.?\s*/?\s*d\.?|sampai\s+dengan|sampai|hingga|[-\u2013\u2014])\s*"
    rf"(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{2}}|\d{{4}})\b",
    re.IGNORECASE,
)

# Daftar hari berkoma tepat sebelum rentang: "/20, " pada "Rabu/20, 23 s.d. 25 ...".
_RE_DAY_LIST_BEFORE = re.compile(r"(?<!\d)(?<!\d/)(?<!\d-)((?:\d{1,2}\s*,\s*)+)$")


def _expand_year(value: str) -> int:
    """Ubah tahun dua digit pada daftar tender menjadi 2000–2099.

    Daftar pengumuman bank memakai bentuk seperti "29 Okt 26"; konteksnya
    adalah pengumuman kontemporer, jadi 00–99 dibaca 2000–2099.
    """
    year = int(value)
    return 2000 + year if len(value) == 2 else year


def _mk_date(day: int, month: int, year: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_single_date(text: str) -> Optional[date]:
    """Tanggal PERTAMA yang ditemukan di teks, atau None.

    Menangani "13 Oktober 2026", "Selasa, 13 Oktober 2026" (nama hari
    diabaikan), "13/10/2026", "13-10-2026".
    """
    if not text:
        return None
    m = _RE_NAMED.search(text)
    if m:
        day = int(m.group(1))
        month = _MONTHS.get(m.group(2).lower().rstrip("."))
        year = _expand_year(m.group(3))
        if month:
            return _mk_date(day, month, year)
    m = _RE_NUMERIC.search(text)
    if m:
        return _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def parse_date_range(text: str) -> tuple[Optional[date], Optional[date]]:
    """Kembalikan (mulai, selesai).

    Bila teks memuat rentang "A s.d B" -> (A, B). Bila hanya satu tanggal
    -> (tanggal, None). Bila tidak ada -> (None, None).

    Untuk rentang bergaya "13 Oktober 2026 s.d 23 Oktober 2026" kedua sisi
    diparse terpisah. Bila sisi pertama tidak memuat tahun sendiri (jarang),
    keduanya tetap diparse apa adanya; tidak ada tebakan tahun.
    """
    if not text:
        return (None, None)
    # Cari semua tanggal dulu; bila ada >=2 dan ada penanda rentang, ambil
    # dua tanggal pertama sebagai (mulai, selesai).
    listed = _parse_date_list(text)
    if listed:
        return listed
    mr = _RE_MONTH_RANGE.search(text)
    if mr:
        m1 = _MONTHS.get(mr.group(2).lower().rstrip("."))
        m2 = _MONTHS.get(mr.group(4).lower().rstrip("."))
        y2 = _expand_year(mr.group(5))
        if m1 and m2:
            first = _mk_date(int(mr.group(1)), m1, y2 - 1 if m1 > m2 else y2)
            second = _mk_date(int(mr.group(3)), m2, y2)
            if first and second and first <= second:
                return (first, second)
    dr = _RE_DAY_RANGE.search(text)
    if dr and not _RE_MONTH_BEFORE.search(text[: dr.start(1)]):
        month = _MONTHS.get(dr.group(3).lower().rstrip("."))
        year = _expand_year(dr.group(4))
        first_day = int(dr.group(1))
        # "Rabu/20, 23 s.d. 25 November": daftar hari berkoma di depan rentang;
        # tanggal buka = hari paling awal dari daftar itu.
        lead = _RE_DAY_LIST_BEFORE.search(text[: dr.start(1)])
        if lead:
            first_day = min([first_day] + [int(d) for d in re.findall(r"\d+", lead.group(1))])
        first = _mk_date(first_day, month, year) if month else None
        second = _mk_date(int(dr.group(2)), month, year) if month else None
        if first and second and first <= second:
            return (first, second)
    all_dates = _all_dates(text)
    has_range_marker = bool(_RANGE_SPLIT.search(text))
    if len(all_dates) >= 2 and has_range_marker:
        return (all_dates[0], all_dates[1])
    if all_dates:
        return (all_dates[0], None)
    return (None, None)


# "3, 4, dan 7 Desember 2026" / "3 dan 4 Desember 2026": daftar hari satu bulan.
_RE_DAY_LIST = re.compile(
    rf"(?<![\d/-])((?:\d{{1,2}}\s*,\s*)*\d{{1,2}})\s*,?\s*(?:dan|&)\s*(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{2}}|\d{{4}})\b",
    re.IGNORECASE,
)
# "29, 30 November dan 1 Desember 2026": daftar yang melewati pergantian bulan.
_RE_DAY_LIST_MONTHS = re.compile(
    rf"(?<![\d/-])((?:\d{{1,2}}\s*,\s*)*\d{{1,2}})\s+({_MONTH_ALT})\.?\s*,?\s*(?:dan|&)\s*(\d{{1,2}})\s+({_MONTH_ALT})\.?\s+(\d{{2}}|\d{{4}})\b",
    re.IGNORECASE,
)


def _parse_date_list(text: str) -> Optional[tuple[date, date]]:
    """Daftar tanggal dipisah koma/"dan" -> (tanggal pertama, tanggal terakhir)."""
    m = _RE_DAY_LIST_MONTHS.search(text)
    if m:
        m1 = _MONTHS.get(m.group(2).lower().rstrip("."))
        m2 = _MONTHS.get(m.group(4).lower().rstrip("."))
        y2 = _expand_year(m.group(5))
        if m1 and m2:
            first_day = int(re.findall(r"\d+", m.group(1))[0])
            first = _mk_date(first_day, m1, y2 - 1 if m1 > m2 else y2)
            last = _mk_date(int(m.group(3)), m2, y2)
            if first and last and first <= last:
                return (first, last)
    m = _RE_DAY_LIST.search(text)
    if m:
        month = _MONTHS.get(m.group(3).lower().rstrip("."))
        year = _expand_year(m.group(4))
        if month:
            first = _mk_date(int(re.findall(r"\d+", m.group(1))[0]), month, year)
            last = _mk_date(int(m.group(2)), month, year)
            if first and last and first <= last:
                return (first, last)
    return None


def _all_dates(text: str) -> list[date]:
    """Semua tanggal dalam urutan kemunculan (named lalu numeric per posisi)."""
    found: list[tuple[int, date]] = []
    for m in _RE_NAMED.finditer(text):
        month = _MONTHS.get(m.group(2).lower().rstrip("."))
        if month:
            d = _mk_date(int(m.group(1)), month, _expand_year(m.group(3)))
            if d:
                found.append((m.start(), d))
    for m in _RE_NUMERIC.finditer(text):
        d = _mk_date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if d:
            found.append((m.start(), d))
    found.sort(key=lambda t: t[0])
    return [d for _, d in found]


# ---- Rupiah ----

_RE_RUPIAH = re.compile(
    r"""
    (?:rp\.?\s*)?            # prefiks "Rp" opsional
    (\d{1,3}(?:\.\d{3})+)    # angka dengan pemisah ribuan titik (>=1 kelompok)
    (?:,\d+)?                # desimal opsional (dibuang)
    (?:\s*,?-)?              # akhiran ",-" opsional
    """,
    re.IGNORECASE | re.VERBOSE,
)


def parse_rupiah(text: str) -> Optional[int]:
    """Nilai rupiah PERTAMA sebagai int, atau None.

    Menangani "Rp6.993.000.000,-", "6.993.000.000", "Rp 6.993.000.000,00".
    Hanya menerima angka dengan pemisah ribuan titik (minimal satu kelompok
    ".000") supaya tidak salah menangkap nomor dokumen atau tahun.
    """
    if not text:
        return None
    m = _RE_RUPIAH.search(text)
    if not m:
        return None
    digits = m.group(1).replace(".", "")
    try:
        return int(digits)
    except ValueError:
        return None


def format_rupiah(value: Optional[int]) -> Optional[str]:
    """Format "Rp6.993.000.000" (tanpa desimal). None -> None."""
    if value is None:
        return None
    return "Rp" + f"{value:,}".replace(",", ".")
