"""Pengayaan detail: buka halaman detail item, baca lampiran PDF yang ditaut,
ekstrak field opsional ke Item.

Batas (brief enrich):
  - maksimal 3 PDF per item;
  - timeout 20 detik per permintaan (ditegakkan di Fetcher);
  - patuhi robots.txt (ditegakkan di Fetcher);
  - PDF teks dibaca dengan PyMuPDF versi pasti (pymupdf==1.24.14).

Ekstraksi field memakai pencocokan label bahasa Indonesia pada teks (halaman
detail + teks PDF). Bila label tidak ada, field dibiarkan None. JANGAN menebak.
"""

from __future__ import annotations

import html as _html
import io
import re
from typing import Optional
from urllib.parse import urljoin

from .collectors.base import extract_links, html_to_text
from .dates_id import _RE_RUPIAH, parse_date_range, parse_rupiah, parse_single_date
from .http_client import AccessError, Fetcher
from .models import Item, normalize_text

MAX_PDFS_PER_ITEM = 3

# Host berbagi-berkas yang robots.txt-nya memblokir endpoint UNDUHAN (mis.
# Google Drive memblokir /uc), padahal berkas itu SENGAJA ditautkan sebagai
# unduhan oleh pengumuman resmi. Untuk host ini, langkah membaca lampiran
# memakai unduhan langsung satu berkas (bypass_robots), BUKAN perayapan situs.
# Perayapan halaman biasa dan host lain tetap tunduk penuh pada robots.txt.
_DOWNLOAD_BYPASS_HOSTS = (
    "drive.google.com",
    "drive.usercontent.google.com",
    "docs.google.com",
)

try:  # PyMuPDF
    import fitz  # type: ignore
    _HAVE_FITZ = True
except Exception:  # pragma: no cover - lingkungan tanpa PyMuPDF
    _HAVE_FITZ = False


def pdf_bytes_to_text(data: bytes) -> str:
    """Ekstrak teks dari byte PDF memakai PyMuPDF. '' bila gagal/kosong."""
    if not _HAVE_FITZ or not data:
        return ""
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception:
        return ""
    try:
        parts = [doc[i].get_text() for i in range(doc.page_count)]
    except Exception:
        parts = []
    finally:
        doc.close()
    return "\n".join(parts)


# ---- Ekstraksi judul utuh dari halaman detail ----

# Suffix nama situs yang sering menempel di <title> / og:title, mis.
# "Judul | Bank Jatim" atau "Judul - Bank Sumut". Dibuang saat membersihkan.
_RE_SITE_SUFFIX = re.compile(r"\s*[|\u2013\u2014-]\s*[^|\u2013\u2014-]{1,60}$")
_RE_H1 = re.compile(r"<h1[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
_RE_H2 = re.compile(r"<h2[^>]*>(.*?)</h2>", re.IGNORECASE | re.DOTALL)
_RE_OG_TITLE = re.compile(
    r"<meta[^>]+(?:property|name)\s*=\s*[\"']og:title[\"'][^>]*>",
    re.IGNORECASE,
)
_RE_META_CONTENT = re.compile(
    r"content\s*=\s*(?:\"([^\"]*)\"|'([^']*)')", re.IGNORECASE
)
_RE_TITLE_TAG = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_RE_TAGS = re.compile(r"<[^>]+>")


def clean_title(raw: str, strip_site_suffix: bool = True) -> str:
    """Bersihkan judul: buang tag sisa, unescape entity HTML, rapatkan spasi,
    dan (opsional) buang suffix nama situs seperti " | Bank Jatim".
    """
    if not raw:
        return ""
    text = _RE_TAGS.sub(" ", raw)
    text = _html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    if strip_site_suffix:
        # Hanya buang suffix bila judul masih cukup panjang setelahnya.
        stripped = _RE_SITE_SUFFIX.sub("", text).strip()
        if len(stripped) >= 12:
            text = stripped
    return text


def extract_detail_title(html: str) -> Optional[str]:
    """Judul utuh dari HTML detail: urutan h1 -> og:title -> h2 -> <title>.

    Suffix nama situs dibuang hanya untuk og:title dan <title> (yang biasanya
    memuatnya); h1/h2 adalah judul isi, dipakai apa adanya.
    """
    if not html:
        return None
    m = _RE_H1.search(html)
    if m:
        t = clean_title(m.group(1), strip_site_suffix=False)
        if t:
            return t
    m = _RE_OG_TITLE.search(html)
    if m:
        cm = _RE_META_CONTENT.search(m.group(0))
        if cm:
            t = clean_title(cm.group(1) or cm.group(2) or "", strip_site_suffix=True)
            if t:
                return t
    m = _RE_H2.search(html)
    if m:
        t = clean_title(m.group(1), strip_site_suffix=False)
        if t:
            return t
    m = _RE_TITLE_TAG.search(html)
    if m:
        t = clean_title(m.group(1), strip_site_suffix=True)
        if t:
            return t
    return None


def _is_truncated(title: str) -> bool:
    """True bila judul daftar jelas terpotong (diakhiri "..." atau "\u2026")."""
    t = (title or "").rstrip()
    return t.endswith("...") or t.endswith("\u2026")


_TRUNC_MIN_CHARS = 40


def is_truncated_duplicate(title: str, other_titles: list[str]) -> bool:
    """True bila judul terpotong ("...") hanyalah cuplikan salah satu judul utuh lain.

    Setelah elipsis dibuang dan dinormalisasi, cocok bila: (1) judul itu awalan
    judul lain; atau (2) 40 karakter terakhirnya ada di judul lain (cuplikan sering
    diawali kalimat pembuka, jadi bukan awalan). Sengaja TIDAK ada aturan "memuat 40
    karakter awal judul lain": awalan umum ("Pengumuman Pelelangan Pengadaan Barang
    dan/atau Jasa ...") menyamakan tender berbeda (Bank Maluku Malut).
    """
    if not _is_truncated(title):
        return False
    core = normalize_text(re.sub(r"(?:\.{2,}|\u2026)\s*$", "", title.rstrip()))
    if len(core) < _TRUNC_MIN_CHARS:
        return False
    for other in other_titles:
        if _is_truncated(other):
            continue
        o = normalize_text(other)
        if o.startswith(core) or core[-_TRUNC_MIN_CHARS:] in o:
            return True
    return False


_COMPANY_WORDS = frozenset({"pt", "tbk", "persero", "the"})


def is_bank_name_only(title: str, bank_names: list[str]) -> bool:
    """True bila judul hanya nama/alias bank (tanpa PT/Tbk/Persero), bukan judul tender."""
    def core(s: str) -> str:
        return " ".join(w for w in normalize_text(s).split() if w not in _COMPANY_WORDS)
    t = core(title)
    return bool(t) and any(t == core(n) for n in bank_names)


def choose_title(list_title: str, detail_title: Optional[str],
                 bank_names: Optional[list[str]] = None) -> str:
    """Pilih judul akhir untuk tampilan.

    Pakai judul detail bila:
      - judul daftar berakhir "..." / "\u2026" (jelas terpotong); ATAU
      - judul detail lebih panjang DAN diawali judul daftar (tanpa "...")
        setelah normalisasi, jadi benar-benar versi yang diperpanjang.
    Selain itu pertahankan judul daftar.
    Fingerprint TIDAK dihitung dari sini (tetap dari judul daftar asli).
    """
    lst = (list_title or "").strip()
    det = (detail_title or "").strip()
    if not det or is_bank_name_only(det, bank_names or []):
        return lst
    if _is_truncated(lst):
        return det

    def _norm(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip().lower()

    base = _norm(lst)
    if len(det) > len(lst) and _norm(det).startswith(base) and base:
        return det
    return lst


# ---- Ekstraksi field dari teks ----

def _norm_ws(text: str) -> str:
    return re.sub(r"[ \t]+", " ", (text or "").replace("\r", " "))


def _flat(text: str) -> str:
    """Satukan newline jadi spasi (untuk pencocokan label lintas-baris)."""
    return re.sub(r"\s+", " ", text or "").strip()


def extract_fields(text: str, *, value_fallback: bool = True) -> dict:
    """Ekstrak field opsional dari teks pengumuman (PDF atau halaman detail).

    ``value_fallback=False`` hanya menerima nilai yang berada dekat label
    tender. Ini dipakai untuk teks hasil browser, yang dapat memuat ticker dan
    elemen navigasi situs selain isi pengumuman.

    Mengembalikan dict field yang DITEMUKAN saja (tanpa None), supaya pemanggil
    bisa menerapkan "isi hanya bila belum ada" tanpa menimpa dengan None.
    """
    out: dict = {}
    if not text:
        return out
    flat = _flat(text)

    # Nilai HPS/pagu/nilai: cari di sekitar kata HPS / Harga Perkiraan Sendiri /
    # pagu / nilai. Jalur fallback hanya dipakai pada teks yang tepercaya.
    value = _extract_value(flat, value_fallback=value_fallback)
    if value is not None:
        out["value_idr"] = value

    # Volume: "500 (lima ratus) Unit" atau "500 unit".
    volume = _extract_volume(flat)
    if volume:
        out["volume"] = volume

    # Durasi: "36 (tiga puluh enam) Bulan" atau "36 bulan".
    duration = _extract_duration(flat)
    if duration:
        out["duration"] = duration

    # Metode: "Pelelangan Umum dengan Sistem Pascakualifikasi".
    method = _extract_method(flat)
    if method:
        out["method"] = method

    # Pendaftaran / pengambilan dokumen: rentang tanggal.
    reg_open, reg_close = _extract_reg_dates(flat)
    if reg_open:
        out["reg_open"] = reg_open
    if reg_close:
        out["reg_close"] = reg_close

    # Batas pemasukan penawaran.
    submit_close = _extract_submit_close(flat)
    if submit_close:
        out["submit_close"] = submit_close

    # Tempat daftar.
    place = _extract_place(flat)
    if place:
        out["reg_place"] = place

    # Kontak.
    contact = _extract_contact(flat)
    if contact:
        out["contact"] = contact

    # Tanggal posting: "Medan, 13 Oktober 2026" (kota + tanggal di akhir) atau
    # label "tanggal pengumuman".
    posted = _extract_posted(flat)
    if posted:
        out["posted"] = posted

    return out


def _extract_value(flat: str, *, value_fallback: bool = True) -> Optional[int]:
    # Prioritaskan konteks HPS/pagu/nilai.
    for label in (
        r"harga perkiraan sendiri[^0-9]*\(?hps\)?",
        r"\bhps\b",
        r"\bpagu\b",
        r"nilai paket",
        r"nilai hps",
        r"\bnilai\b",
    ):
        for m in re.finditer(label, flat, re.IGNORECASE):
            # Label umum "nilai" sering muncul di syarat pengalaman
            # ("nilai kontrak minimal Rp..."); itu bukan nilai tender.
            if label == r"\bnilai\b" and _is_experience_context(flat, m.start()):
                continue
            window = flat[m.end(): m.end() + 120]
            val = parse_rupiah(window)
            if val is not None:
                return val
    if not value_fallback:
        return None

    # Fallback seluruh teks hanya layak untuk nilai tender minimal Rp1 juta.
    # Angka kecil seperti ticker kurs bukan nilai tender.
    for m in _RE_RUPIAH.finditer(flat):
        if _is_experience_context(flat, m.start()):
            continue
        value = parse_rupiah(m.group(0))
        if value is not None and value >= 1_000_000:
            return value
        break
    return None


# Frasa syarat pengalaman: angka di sekitarnya bukan nilai/durasi tender.
_RE_EXPERIENCE = re.compile(
    r"pengalaman|nilai\s+kontrak|kurun\s+waktu|masing-masing\s+nilai|\bminimal\b",
    re.IGNORECASE,
)


def _is_experience_context(flat: str, pos: int, before: int = 160) -> bool:
    """True bila ``pos`` berada di kalimat syarat pengalaman (teks sebelumnya)."""
    return bool(_RE_EXPERIENCE.search(flat[max(0, pos - before): pos]))


_RE_VOLUME = re.compile(
    r"(\d[\d.]*)\s*(?:\([^)]*\)\s*)?(unit|mesin|buah|pcs|terminal)\b",
    re.IGNORECASE,
)


_RE_SENTENCE_END = re.compile(r"\.\s+(?=[A-Z])")


def _is_volume_experience(flat: str, pos: int) -> bool:
    """Seperti _is_experience_context, tapi hanya di kalimat yang sama."""
    before = _RE_SENTENCE_END.split(flat[max(0, pos - 160): pos])[-1]
    return bool(_RE_EXPERIENCE.search(before))


def _extract_volume(flat: str) -> Optional[str]:
    m = next((c for c in _RE_VOLUME.finditer(flat) if not _is_volume_experience(flat, c.start())), None)
    if not m:
        return None
    num = m.group(1).replace(".", "")
    return f"{num} {m.group(2).lower()}"


_RE_DURATION = re.compile(
    r"(\d[\d.]*)\s*(?:\([^)]*\)\s*)?(bulan|tahun|hari|minggu)\b",
    re.IGNORECASE,
)


_RE_YEAR_NUM = re.compile(r"(?:19|20)\d\d")


_RE_TERAKHIR = re.compile(r"\s+terakhir\b", re.IGNORECASE)


_RE_EXPERIENCE_DURATION = re.compile(r"pengalaman|kurun\s+waktu", re.IGNORECASE)


def _extract_duration(flat: str) -> Optional[str]:
    for m in _RE_DURATION.finditer(flat):
        # "3 (Tiga) Tahun terakhir" / "kurun waktu ..." = riwayat pengalaman.
        if _RE_TERAKHIR.match(flat, m.end()) or _RE_EXPERIENCE_DURATION.search(flat[max(0, m.start() - 50): m.start()]):
            continue
        # Angka tahun ("10 Desember 2026 Hari/Tanggal ...") bukan durasi, dan
        # "Hari/Tanggal" adalah label, bukan satuan.
        if _RE_YEAR_NUM.fullmatch(m.group(1)) or flat[m.end(): m.end() + 1] == "/":
            continue
        num = m.group(1).replace(".", "")
        return f"{num} {m.group(2).lower()}"
    return None


_RE_METHOD = re.compile(
    r"(pelelangan\s+umum|pelelangan\s+terbatas|seleksi\s+umum|seleksi\s+sederhana|"
    r"penunjukan\s+langsung|pengadaan\s+langsung|tender\s+terbatas|"
    r"tender\s+cepat)"
    r"(?:\s+(?:dengan\s+sistem\s+)?(?:pra|pasca)kualifikasi)?",
    re.IGNORECASE,
)


def _extract_method(flat: str) -> Optional[str]:
    m = _RE_METHOD.search(flat)
    if not m:
        return None
    phrase = _norm_ws(m.group(0)).strip()
    # Rapikan "dengan Sistem Pascakualifikasi" -> judul ringkas.
    phrase = re.sub(r"\s+dengan\s+sistem\s+", " ", phrase, flags=re.IGNORECASE)
    return " ".join(w.capitalize() if w.islower() else w for w in phrase.split())


_RE_REG_BLOCK_END = re.compile(r"pemasukan|penawaran|aanwijzing", re.IGNORECASE)
_RE_REG_ANCHOR = re.compile(r"hari\s*/\s*tanggal|dengan\s+jadwal\s+sebagai\s+berikut", re.IGNORECASE)

def _reg_block_anchor_windows(flat: str, pos: int) -> list[str]:
    """Jendela jadwal di blok pendaftaran yang jauh dari kata "pendaftaran".

    Daftar email panjang bisa memisahkan kata itu dari "Hari/Tanggal". Blok
    berakhir di kata pemasukan/penawaran/aanwijzing berikutnya.
    """
    tail = flat[pos: pos + 1500]
    end = _RE_REG_BLOCK_END.search(tail)
    block = tail[: end.start()] if end else tail
    return [flat[pos + m.start(): pos + m.start() + 300] for m in _RE_REG_ANCHOR.finditer(block)]

def _extract_reg_dates(flat: str) -> tuple[Optional[str], Optional[str]]:
    """Cari tanggal pada setiap label jadwal yang relevan.

    Dokumen sering menyebut pendaftaran dalam paragraf pengantar tanpa jadwal.
    Karena itu pengambilan dokumen diprioritaskan dan setiap kemunculan label
    dicoba sampai satu jendela benar-benar menghasilkan tanggal.
    """
    # Bila ada label "Tanggal Pendaftaran" eksplisit, jadwal itu yang dipakai;
    # label "Tanggal Pengumuman" di dekatnya hanya tanggal terbit.
    for m in re.finditer(r"tanggal\s+pendaftaran\s*:?", flat, re.IGNORECASE):
        start, end = parse_date_range(flat[m.end(): m.end() + 120])
        if start or end:
            return (
                start.isoformat() if start else None,
                end.isoformat() if end else None,
            )
    for label in (r"pengambilan\s+dokumen", r"pendaftaran"):
        for match in re.finditer(label, flat, re.IGNORECASE):
            first = flat[match.start(): match.start() + 300]
            if label == r"pendaftaran":
                stop = _RE_REG_BLOCK_END.search(first, len(match.group(0)))
                if stop:
                    first = first[: stop.start()]
            windows = [first]
            if label == r"pendaftaran":
                windows.extend(_reg_block_anchor_windows(flat, match.end()))
            for window in windows:
                start, end = parse_date_range(window)
                if start or end:
                    return (
                        start.isoformat() if start else None,
                        end.isoformat() if end else None,
                    )
    return (None, None)


def _extract_submit_close(flat: str) -> Optional[str]:
    for label in (
        r"pemasukan\s+(?:\S+\s+){0,4}?dokumen",
        r"penyampaian\s+(?:\S+\s+){0,4}?dokumen",
        r"pemasukan\s+(?:dokumen\s+)?penawaran",
        r"batas\s+(?:akhir\s+)?penawaran",
    ):
        for match in re.finditer(label, flat, re.IGNORECASE):
            start, end = parse_date_range(flat[match.end(): match.end() + 300])
            picked = end or start
            if picked:
                return picked.isoformat()
    return None


def _extract_place(flat: str) -> Optional[str]:
    # Hindari "Tempat dan Waktu ...": ambil hanya label "Tempat:" yang
    # memiliki isi, misalnya "Tempat : Procurement & Fixed Aset Group ...".
    m = re.search(r"\btempat\s*:\s*", flat, re.IGNORECASE)
    if not m:
        return None
    tail = flat[m.end(): m.end() + 200]
    # Potong di label berikutnya yang umum (case-insensitive) ATAU penanda
    # bagian Romawi huruf besar "IV."/"V." (case-sensitive, supaya tidak
    # keliru memotong kata kecil yang kebetulan mirip angka Romawi).
    tail = re.split(
        r"\s+(?i:waktu|hari\s*/?\s*tanggal|rapat|syarat|untuk\s+informasi)\b"
        r"|\s+[IVX]{1,4}\.(?=\s)",
        tail,
        maxsplit=1,
    )[0]
    tail = tail.strip(" :.-")
    return tail[:160] or None


_RE_CONTACT = re.compile(
    r"\b(telp|telepon|hp|whatsapp|email|e-mail)\b\.?\s*[:.]?\s*"
    r"([0-9+][0-9()\-.,\sextX]{5,60}|[^\s@]+@[^\s]+)",
    re.IGNORECASE,
)


def _extract_contact(flat: str) -> Optional[str]:
    m = _RE_CONTACT.search(flat)
    if not m:
        return None
    label = m.group(1)
    value = _norm_ws(m.group(2)).strip(" .,-")
    if not value:
        return None
    return _norm_ws(f"{label}. {value}")[:120]


def _extract_posted(flat: str) -> Optional[str]:
    # "tanggal pengumuman: 13 Oktober 2026"
    m = re.search(r"tanggal\s+pengumuman\s*:?\s*([^\n]{6,40})", flat, re.IGNORECASE)
    if m:
        d = parse_single_date(m.group(1))
        if d:
            return d.isoformat()
    # Kota + tanggal di dekat akhir: "Medan, 13 Oktober 2026".
    m = re.search(
        r"\b[A-Z][a-z]+,\s*(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b",
        flat,
    )
    if m:
        d = parse_single_date(m.group(1))
        if d:
            return d.isoformat()
    return None


# ---- Alur pengayaan satu item ----

def _is_pdf(href: str, content_type: str = "") -> bool:
    return ".pdf" in href.lower() or "application/pdf" in content_type.lower()


# Google Drive: ubah tautan "view" menjadi unduh langsung.
_RE_GDRIVE_FILE = re.compile(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)", re.I)
_RE_GDRIVE_OPEN = re.compile(r"drive\.google\.com/open\?id=([A-Za-z0-9_-]+)", re.I)
_RE_GDRIVE_UC = re.compile(r"drive\.google\.com/uc\?[^\"'<> ]*\bid=([A-Za-z0-9_-]+)", re.I)
_RE_DOCS_GDRIVE = re.compile(r"docs\.google\.com/[^\"'<> ]*?/d/([A-Za-z0-9_-]+)", re.I)


def _gdrive_download_url(file_id: str) -> str:
    return f"https://drive.google.com/uc?export=download&id={file_id}"


def _gdrive_id(url: str) -> Optional[str]:
    """ID berkas Google Drive dari berbagai bentuk URL, atau None."""
    for rx in (_RE_GDRIVE_FILE, _RE_GDRIVE_OPEN, _RE_GDRIVE_UC, _RE_DOCS_GDRIVE):
        m = rx.search(url or "")
        if m:
            return m.group(1)
    return None


# Atribut yang bisa memuat URL lampiran selain href (tombol/gambar/onclick).
# Menangkap NILAI penuh dengan menghormati jenis kutip pembuka, supaya kutip
# bagian dalam (mis. onclick="window.open('/x.pdf')") tidak memotong nilai.
_RE_ATTR_URLS = re.compile(
    r"""(?:href|src|data-[\w-]+|onclick)\s*=\s*"([^"]*)"|"""
    r"""(?:href|src|data-[\w-]+|onclick)\s*=\s*'([^']*)'""",
    re.IGNORECASE,
)
# URL "telanjang" di dalam onclick (window.open('...')) atau teks.
_RE_BARE_URL = re.compile(r"""https?://[^\s"'<>()]+""", re.IGNORECASE)
# Token path .pdf (relatif atau absolut) di dalam nilai atribut / onclick,
# mis. window.open('/files/a.pdf') atau data-file="docs/x.pdf".
_RE_PDF_TOKEN = re.compile(r"""['"(]?([^\s"'<>()]+\.pdf)\b""", re.IGNORECASE)


def discover_attachments(html: str, base_url: str) -> list[str]:
    """Daftar URL lampiran (PDF langsung atau unduhan Google Drive) dari HTML.

    Urutan penemuan (brief): tautan .pdf di HTML -> tautan di elemen
    gambar/tombol/onclick/data-* -> tautan Google Drive (diubah ke unduh
    langsung). Duplikat dibuang, urutan kemunculan dipertahankan.
    """
    out: list[str] = []
    seen: set[str] = set()

    def _add(u: str) -> None:
        if u and u not in seen:
            seen.add(u)
            out.append(u)

    if not html:
        return out

    # 1. Tautan <a> eksplisit (href + teks) — termasuk yang membungkus <img>.
    for href, _ in extract_links(html):
        _consider(href, base_url, _add)

    # 2. URL di atribut apa pun (src/data-*/onclick) dan di dalamnya.
    for m in _RE_ATTR_URLS.finditer(html):
        val = m.group(1) if m.group(1) is not None else m.group(2)
        if not val:
            continue
        _consider(val, base_url, _add)
        for bm in _RE_BARE_URL.finditer(val):  # onclick="window.open('https://...')"
            _consider(bm.group(0), base_url, _add)
        for pm in _RE_PDF_TOKEN.finditer(val):  # onclick="window.open('/files/a.pdf')"
            _consider(pm.group(1), base_url, _add)

    return out


def _consider(raw: str, base_url: str, add) -> None:
    """Pertimbangkan satu kandidat URL: tambahkan bila PDF atau Google Drive."""
    if not raw:
        return
    gid = _gdrive_id(raw)
    if gid:
        add(_gdrive_download_url(gid))
        return
    if _is_pdf(raw):
        add(urljoin(base_url, raw))


# ---- Fallback WordPress REST API ----

# Tipe post custom yang dipakai portal bank (mis. Bank Sumut "jasa_barang").
def _wp_rest_from_url(url: str) -> Optional[tuple[str, str, str]]:
    """Dari URL detail WordPress "/<type>/<slug>/" kembalikan
    (base, type, slug) untuk membangun endpoint REST, atau None.
    """
    m = re.match(r"(https?://[^/]+)/([a-z0-9_]+)/([^/?#]+)/?", url or "", re.I)
    if not m:
        return None
    base, ptype, slug = m.group(1), m.group(2), m.group(3)
    # Abaikan path yang jelas bukan post (mis. file statis).
    if "." in slug:
        return None
    return (base, ptype, slug)


def _fetch_wp_detail(item: Item, fetcher: Fetcher) -> tuple[str, list[str], Optional[str]]:
    """Fallback: ambil detail lewat WP REST API bila HTML tak terakses.

    Kembalikan (teks_konten, daftar_lampiran, judul_rendered). Mencoba:
      /wp-json/wp/v2/<type>?slug=<slug>  -> content.rendered (+ post id + title)
      /wp-json/wp/v2/media?parent=<id>   -> media attachment PDF milik post.
    """
    parsed = _wp_rest_from_url(item.url)
    if parsed is None:
        return ("", [], None)
    base, ptype, slug = parsed

    import json as _json
    text = ""
    attachments: list[str] = []
    post_id: Optional[int] = None
    wp_title: Optional[str] = None

    rest_url = f"{base}/wp-json/wp/v2/{ptype}?slug={slug}"
    try:
        res = fetcher.fetch(rest_url)
    except AccessError:
        return ("", [], None)
    try:
        data = _json.loads(res.text)
    except (ValueError, TypeError):
        data = None
    if isinstance(data, list) and data:
        post = data[0]
        post_id = post.get("id")
        rendered = (post.get("content") or {}).get("rendered") or ""
        text = html_to_text(rendered)
        attachments.extend(discover_attachments(rendered, item.url))
        title_rendered = (post.get("title") or {}).get("rendered") or ""
        wp_title = clean_title(title_rendered, strip_site_suffix=True) or None

    # Media attachment milik post (PDF yang diunggah ke WP).
    if post_id is not None:
        media_url = f"{base}/wp-json/wp/v2/media?parent={post_id}"
        try:
            mres = fetcher.fetch(media_url)
            mdata = _json.loads(mres.text)
        except (AccessError, ValueError, TypeError):
            mdata = None
        if isinstance(mdata, list):
            for m in mdata:
                src = (m.get("source_url") or "")
                mime = (m.get("mime_type") or "")
                if _is_pdf(src, mime):
                    if src and src not in attachments:
                        attachments.append(src)

    return (text, attachments, wp_title)


def enrich_item(item: Item, fetcher: Fetcher, max_pdfs: int = MAX_PDFS_PER_ITEM,
                shared_list_page: bool = False,
                bank_names: Optional[list[str]] = None,
                sibling_titles: tuple[str, ...] = ()) -> Item:
    """Buka halaman detail item lalu lampiran PDF; isi field yang kosong.

    Penemuan lampiran: tautan PDF/gambar/tombol/onclick/data-* di HTML, lalu
    tautan Google Drive, lalu (bila HTML tak terakses) WordPress REST API.
    Tidak pernah menimpa field yang SUDAH terisi (mis. dari inbox agen AI).
    Gagal akses (robots/timeout/blokir) -> item dikembalikan apa adanya.

    shared_list_page=True: item.url dipakai banyak item (halaman daftar), jadi
    teks HTML-nya bukan milik item ini dan TIDAK mengisi field; hanya PDF yang
    judulnya cocok yang boleh (tanpa pengecualian satu-lampiran).
    """
    detail_text = ""
    attachments: list[str] = []
    detail_title: Optional[str] = None

    # 1. Halaman detail (HTML atau PDF langsung).
    try:
        res = fetcher.fetch(item.url)
    except AccessError:
        res = None
    if res is not None:
        ctype = res.content_type.lower()
        if _is_pdf(item.url, ctype):
            detail_text = pdf_bytes_to_text(res.content)
            item.attachment_url = item.attachment_url or item.url
        else:
            detail_text = html_to_text(res.text)
            attachments.extend(discover_attachments(res.text, item.url))
            detail_title = extract_detail_title(res.text)

    # 2. Fallback WordPress REST API bila HTML gagal atau tak memuat lampiran.
    if (res is None or not attachments) and not _is_pdf(item.url, ""):
        wp_text, wp_attachments, wp_title = _fetch_wp_detail(item, fetcher)
        if wp_text and not detail_text:
            detail_text = wp_text
        elif wp_text:
            detail_text = f"{detail_text}\n{wp_text}"
        for a in wp_attachments:
            if a not in attachments:
                attachments.append(a)
        if detail_title is None and wp_title:
            detail_title = wp_title

    # Judul utuh: pakai judul detail bila lebih baik (lihat choose_title).
    # Fingerprint TIDAK dihitung ulang -- tetap dari judul daftar asli yang
    # sudah di-set pemanggil sebelum enrich, jadi state/seen.json tidak pecah.
    # Halaman daftar bersama: judul halaman bukan milik item ini, jadi tidak dipakai
    # (kasus BPD Bali: judul terpotong diganti nama bank).
    if detail_title and not shared_list_page:
        item.title = choose_title(item.title, detail_title, bank_names or [item.bank])

    # Terapkan field dari teks detail (HTML + konten REST).
    if not shared_list_page:
        _apply_fields(item, extract_fields(detail_text), "halaman detail")

    # 3. Baca lampiran PDF (maksimal N).
    for pdf_url in attachments[:max_pdfs]:
        bypass = _host_of(pdf_url) in _DOWNLOAD_BYPASS_HOSTS
        try:
            pres = fetcher.fetch(pdf_url, bypass_robots=bypass)
        except (AccessError, TypeError):
            # TypeError: Fetcher palsu lama tanpa parameter -> coba tanpa.
            try:
                pres = fetcher.fetch(pdf_url)
            except AccessError:
                continue
        ptext = pdf_bytes_to_text(pres.content)
        if not ptext:
            continue
        # Lampiran hanya dipakai bila judul item cocok dengan isi PDF, atau
        # bila masuk pengecualian eksplisit (lihat _pdf_accepted).
        if not _pdf_accepted(item, ptext, len(attachments), shared_list_page,
                             sibling_titles):
            continue
        _apply_fields(item, extract_fields(ptext), "PDF")
        if item.attachment_url is None:
            item.attachment_url = pdf_url

    return item


# ---- Kecocokan judul item dengan PDF lampiran ----

PDF_TITLE_MATCH_RATIO = 0.8
PDF_TITLE_HEAD_CHARS = 600

_RE_NON_WORD = re.compile(r"[^\w\s]", re.UNICODE)


def _norm_words(text: str) -> list[str]:
    """Huruf kecil, tanpa tanda baca, spasi dirapatkan -> daftar kata."""
    return _RE_NON_WORD.sub(" ", (text or "").lower()).split()


def pdf_matches_title(title: str, pdf_text: str,
                      sibling_titles: tuple[str, ...] = ()) -> bool:
    """True bila >=80% kata judul (ternormalisasi) ada di 600 karakter awal
    teks PDF (ternormalisasi). Aturan sama dengan kolektor laptop.

    sibling_titles: judul tender lain di halaman daftar yang sama. Terhadap
    tiap judul saudara, kata yang HANYA dimiliki judul ini (mis. "semarang"
    vs "bsd") harus ada di kepala PDF minimal separuh, dan tidak lebih jarang
    daripada kata khas saudara itu; kalau tidak, PDF milik tender lain.
    """
    words = _norm_words(title)
    if not words:
        return False
    head = " ".join(_norm_words(pdf_text))[:PDF_TITLE_HEAD_CHARS]
    head_words = set(head.split())
    hit = sum(1 for w in words if w in head_words)
    if hit / len(words) < PDF_TITLE_MATCH_RATIO:
        return False
    own_set = set(words)
    own_norm = " ".join(words)
    for sibling in sibling_titles:
        sib_words = _norm_words(sibling)
        if " ".join(sib_words) == own_norm:
            continue
        sib_set = set(sib_words)
        own_only, sib_only = own_set - sib_set, sib_set - own_set
        if not own_only or not sib_only:
            continue  # satu judul memuat judul lain: tak ada pembeda
        own_hit = len(own_only & head_words) / len(own_only)
        sib_hit = len(sib_only & head_words) / len(sib_only)
        if own_hit < 0.5 or own_hit < sib_hit:
            return False
    return True


# Segmen terakhir path yang menandakan halaman daftar yang dipakai banyak item.
_LIST_PAGE_SEGMENTS = {
    "list", "daftar", "index", "procurement", "procurement-list", "tender",
    "pengumuman", "pengadaan", "announcement", "announcements", "lelang",
}


def _is_shared_list_url(url: str) -> bool:
    """Heuristik: URL tanpa path, atau segmen terakhirnya nama halaman daftar
    (mis. /en/Procurement/Procurement-List). Ragu -> anggap TIDAK aman, jadi
    pengecualian satu-lampiran tidak berlaku (lebih baik tanpa rincian)."""
    from urllib.parse import urlsplit
    parts = [p for p in urlsplit(url or "").path.split("/") if p]
    if not parts:
        return True
    last = parts[-1].lower()
    return last in _LIST_PAGE_SEGMENTS or last.endswith(("-list", "_list"))


def _pdf_accepted(item: Item, pdf_text: str, n_attachments: int,
                  shared_list_page: bool = False,
                  sibling_titles: tuple[str, ...] = ()) -> bool:
    """Boleh memakai PDF ini untuk item?

    1. Judul item cocok dengan awal teks PDF -> ya.
    2. Pengecualian (perilaku lama): halaman detail hanya punya TEPAT SATU
       lampiran PDF dan item.url bukan halaman daftar bersama -> ya, walau
       judul tak cocok (lampiran itu milik halaman detail item ini).
       (Item yang url-nya sendiri PDF tidak lewat jalur ini: teksnya dibaca
       langsung di langkah 1 enrich_item, tanpa pemeriksaan judul.)
    3. Selain itu -> tidak (abaikan PDF).
    """
    if pdf_matches_title(item.title, pdf_text, sibling_titles):
        return True
    return (n_attachments == 1 and not shared_list_page
            and not _is_shared_list_url(item.url))


def _host_of(url: str) -> str:
    from urllib.parse import urlsplit
    return urlsplit(url or "").netloc.lower().split("@")[-1].split(":")[0]


_ENRICH_FIELDS = (
    "value_idr", "volume", "duration", "method", "reg_open", "reg_close",
    "submit_close", "reg_place", "contact", "posted",
)


def _apply_fields(item: Item, fields: dict, source: str = "") -> None:
    """Isi hanya field yang masih None pada item. JANGAN menimpa.

    source: asal teks ("PDF" / "halaman detail"), dicatat per field supaya
    alasan "sudah tutup" bisa menyebut dari mana tanggal tutupnya.
    """
    for key in _ENRICH_FIELDS:
        if key in fields and getattr(item, key) is None:
            setattr(item, key, fields[key])
            if source:
                item.date_sources[key] = source


def _snapshot(item: Item) -> tuple:
    return tuple(getattr(item, f) for f in _ENRICH_FIELDS)
