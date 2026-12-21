"""Saringan aturan kategori: procurement, kategori, bukan reject, usia <=90 hari."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Optional

from .config import Keywords
from .models import Item, normalize_text, parse_iso_date

MAX_AGE_DAYS = 90
VALID_CATEGORIES = {"edc", "alih_daya", "alih_data", "aplikasi_it"}


@dataclass
class FilterResult:
    passed: bool
    reason: str  # alasan ditolak (kosong bila lolos)


def _contains_any(haystack: str, needles: list[str]) -> Optional[str]:
    """Kembalikan kata pertama yang cocok, atau None."""
    for needle in needles:
        if normalize_text(needle) in haystack:
            return needle
    return None


def _contains_word(haystack: str, needles: list[str]) -> Optional[str]:
    """Seperti _contains_any, tetapi hanya cocok pada batas kata."""
    for needle in needles:
        word = normalize_text(needle)
        if word and re.search(r"(?<![0-9a-z])" + re.escape(word) + r"(?![0-9a-z])", haystack):
            return needle
    return None


def _evidence_has_other_title(item: Item, other_titles: Iterable[str]) -> bool:
    """True bila evidence memuat judul kandidat lain (kartu tetangga di halaman daftar)."""
    evidence = normalize_text(item.evidence)
    own = normalize_text(item.title)
    for other in other_titles:
        norm = normalize_text(other)
        # shortcut: judul terpotong ("...") tidak cocok persis; naikkan bila ada kasusnya.
        if norm and norm != own and own not in norm and norm not in own and norm in evidence:
            return True
    return False


def evaluate(
    item: Item, keywords: Keywords, today: date, other_titles: Iterable[str] = ()
) -> FilterResult:
    """Terapkan aturan saringan ke satu item.

    other_titles: judul kandidat lain dari bank/url yang sama. Untuk item portal,
    kata EDC dicocokkan pada judul saja bila evidence memuat judul kandidat lain.

    Procurement dan reject diperiksa pada judul + evidence. Kategori EDC juga
    memakai keduanya, sedangkan kategori alih daya/data hanya memakai judul
    portal agar bukti kartu tetangga dan berita umum tidak ikut lolos.
    """
    text = normalize_text(f"{item.title} {item.evidence}")
    title = normalize_text(item.title)
    supplied_category = (
        item.category if item.category in VALID_CATEGORIES else None
    )
    item.category = None

    # Kata buang dicocokkan sebagai kata utuh: "agunan" tidak boleh menolak
    # "Ragunan" (BRI Command Center Ragunan, 2 Des 2026).
    hit_reject = _contains_word(text, keywords.reject)
    if hit_reject:
        return FilterResult(False, f'kata buang "{hit_reject}"')

    published = parse_iso_date(item.published)
    if published is not None:
        age = today - published
        if age > timedelta(days=MAX_AGE_DAYS):
            return FilterResult(False, f"lebih tua dari {MAX_AGE_DAYS} hari ({item.published})")
        if age < timedelta(days=0):
            return FilterResult(False, f"tanggal terbit di masa depan ({item.published})")

    hit_proc = _contains_any(text, keywords.procurement)
    if not hit_proc:
        return FilterResult(False, "tidak ada kata pengadaan")

    # Prioritas kategori: EDC, alih data, alih daya, lalu aplikasi IT. EDC tetap
    # melihat evidence seperti perilaku lama; dua kategori baru hanya portal
    # dan hanya judul agar berita umum outsourcing tidak ikut dilaporkan.
    # Kategori alih daya/data dari riset penuh hanya dipercaya bila item portal.
    # Di luar portal, nilai ulang dari judul/evidence dengan aturan biasa.
    if supplied_category == "edc" or (
        supplied_category in VALID_CATEGORIES - {"edc"} and item.source_type == "portal"
    ):
        item.category = supplied_category
    elif _contains_any(
        title if item.source_type == "portal" and _evidence_has_other_title(item, other_titles)
        else text,
        keywords.edc,
    ):
        item.category = "edc"
    elif item.source_type == "portal" and _contains_any(title, keywords.alih_data):
        item.category = "alih_data"
    elif item.source_type == "portal" and _contains_any(title, keywords.alih_daya):
        item.category = "alih_daya"
    elif item.source_type == "portal" and _contains_any(title, keywords.aplikasi_it):
        item.category = "aplikasi_it"
    else:
        return FilterResult(False, "tidak ada kata EDC/alih daya/alih data/aplikasi IT")

    return FilterResult(True, "")
