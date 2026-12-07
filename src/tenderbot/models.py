"""Model data dan normalisasi teks."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Optional
from .dates_id import _MONTHS, parse_single_date
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode


@dataclass
class Item:
    """Satu kandidat tender."""

    bank: str
    title: str
    url: str
    published: Optional[str] = None  # ISO date "YYYY-MM-DD" bila diketahui
    deadline: Optional[str] = None
    value_idr: Optional[int] = None
    source_type: str = "portal"  # portal | berita | rilis
    category: Optional[str] = None  # edc | alih_daya | alih_data | aplikasi_it
    evidence: str = ""
    detail_text: Optional[str] = None  # teks detail/PDF kolektor browser, maks. 8000 karakter
    media_name: str = ""  # nama media untuk item berita (domain feed atau host)
    unverified_source: bool = False  # True bila media di luar daftar kredibel
    group: str = ""  # kelompok sumber dari banks.yaml, mis. pemerintah
    enrich: bool = True  # False bila source melarang pengayaan jaringan
    # ---- Field pengayaan detail (opsional; None bila tak tertulis di sumber) ----
    posted: Optional[str] = None       # tanggal posting/pengumuman, ISO
    reg_open: Optional[str] = None      # buka pendaftaran/pengambilan dokumen, ISO
    reg_close: Optional[str] = None     # tutup pendaftaran/pengambilan dokumen, ISO
    submit_close: Optional[str] = None  # batas pemasukan penawaran, ISO
    volume: Optional[str] = None        # mis. "500 unit"
    duration: Optional[str] = None      # mis. "36 bulan"
    method: Optional[str] = None        # mis. "Pelelangan Umum Pascakualifikasi"
    reg_place: Optional[str] = None     # tempat/cara daftar
    contact: Optional[str] = None       # kontak panitia
    attachment_url: Optional[str] = None  # URL lampiran PDF yang dibaca
    vendor_registration_url: Optional[str] = None  # URL daftar vendor bank (dari banks.yaml)
    vendor_registration_note: Optional[str] = None  # catatan singkat cara daftar
    status: Optional[str] = None        # akan_dibuka | berjalan | tutup | tidak_diketahui
    date_sources: dict = field(default_factory=dict)  # field tanggal -> asal (pdf | halaman detail | tabel portal)
    row_mark: Optional[str] = None      # penanda OPEN/CLOSED dari baris portal (open | closed)
    fingerprint: str = field(default="", compare=False)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Item":
        allowed = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in allowed})


_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s]", re.UNICODE)


def normalize_text(text: str) -> str:
    """Normalisasi untuk pencocokan kata kunci dan fingerprint judul.

    Lowercase, buang aksen, buang tanda baca, rapatkan spasi.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = _PUNCT_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


_TITLE_DATE = (
    r"\d{1,2}\s+(?:" + "|".join(re.escape(m) for m in _MONTHS) + r")\.?\s+(?:\d{4}|\d{2})"
)
_TITLE_DATE_LEAD = re.compile(rf"^\s*{_TITLE_DATE}\b[\s:|,\u2013\u2014-]*", re.IGNORECASE)
_TITLE_DATE_TAIL = re.compile(rf"[\s:|,\u2013\u2014-]*\b{_TITLE_DATE}\s*$", re.IGNORECASE)


def strip_title_date(title: str) -> str:
    """Buang tanggal di awal atau akhir judul ("03 November 2026 Lelang ...").

    Portal daftar kadang menempelkan tanggal posting ke judul. Hanya dipakai
    untuk membandingkan judul; fingerprint lama tidak diubah.
    """
    if not title:
        return ""
    text = _TITLE_DATE_LEAD.sub("", title, count=1)
    return _TITLE_DATE_TAIL.sub("", text, count=1).strip()

# Baris tabel BNI: "<judul> <tgl buka> <tgl tutup> OPEN|CLOSED" jadi satu teks.
_RE_ROW_DATES = re.compile(
    rf"^(?P<title>.+?)\s+(?P<d1>{_TITLE_DATE})\s+(?P<d2>{_TITLE_DATE})"
    r"(?:\s+(?P<mark>OPEN|CLOSED))?\s*$",
    re.IGNORECASE,
)


def split_row_dates(title: str) -> tuple[str, Optional[str], Optional[str], Optional[str]]:
    """Pisahkan judul baris portal dari dua tanggal dan penanda OPEN/CLOSED.

    Mengembalikan (judul_bersih, tanggal_buka_iso, tanggal_tutup_iso, penanda)
    dengan penanda "open"/"closed"/None. Bila judul tidak berpola dua tanggal
    di akhir, judul dikembalikan apa adanya dan sisanya None.
    """
    m = _RE_ROW_DATES.match(title or "")
    if not m:
        return (title, None, None, None)
    d1, d2 = parse_single_date(m["d1"]), parse_single_date(m["d2"])
    if d1 is None or d2 is None:
        return (title, None, None, None)
    mark = m["mark"].lower() if m["mark"] else None
    return (m["title"].strip(), d1.isoformat(), d2.isoformat(), mark)


def canonical_url(url: str) -> str:
    """URL kanonik: skema+host lowercase, buang fragment, buang query pelacak.

    Query pelacak umum (utm_*, fbclid, gclid) dibuang supaya URL yang sama
    dengan jejak kampanye berbeda tidak dianggap item berbeda.
    """
    if not url:
        return ""
    parts = urlsplit(url.strip())
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/") or "/"
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not (k.lower().startswith("utm_") or k.lower() in {"fbclid", "gclid"})
    ]
    query = urlencode(sorted(query_pairs))
    return urlunsplit((scheme, netloc, path, query, ""))


def fingerprint(bank: str, title: str, url: str) -> str:
    """sha256(bank + judul dinormalisasi + url kanonik)."""
    basis = f"{normalize_text(bank)}|{normalize_text(title)}|{canonical_url(url)}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def parse_iso_date(value: Optional[str]) -> Optional[date]:
    """Parse "YYYY-MM-DD" longgar; kembalikan None bila gagal."""
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except (ValueError, TypeError):
        return None


def host_of(url: str) -> str:
    """Host URL dalam huruf kecil tanpa port (kosong bila tak ada)."""
    netloc = urlsplit(url or "").netloc.lower()
    return netloc.split("@")[-1].split(":")[0]


def is_credible_domain(url: str, credible_domains: list[str]) -> bool:
    """True bila host URL sama dengan, atau subdomain dari, salah satu domain.

    "www.kompas.com" cocok dengan "kompas.com"; "evilkompas.com" TIDAK.
    """
    host = host_of(url)
    if not host:
        return False
    for dom in credible_domains:
        dom = dom.lower().strip()
        if host == dom or host.endswith("." + dom):
            return True
    return False
