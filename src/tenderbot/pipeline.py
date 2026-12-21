"""Orkestrasi satu run: kumpulkan, saring, dedup, state, bangun pesan."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Optional

from . import filters
from .collectors import bi_tender, html_list, pdf_list, rss, zendesk_section
from .collectors.base import CollectResult
from .config import Bank, Keywords, NewsFeed
from .dedup import (
    ensure_fingerprint, has_distinct_titles, is_near_duplicate, is_same_url_duplicate,
)
from .enrich import (
    _apply_fields, enrich_item, extract_fields, is_bank_name_only, is_truncated_duplicate,
)
from .http_client import Fetcher
from .inbox import InboxLoadResult
from .models import Item
from .state import State
from .status import (
    STATUS_CLOSED,
    STATUS_ONGOING,
    STATUS_UNKNOWN,
    STATUS_UPCOMING,
    compute_status,
    has_matching_result_announcement,
    is_result_announcement,
    report_decision,
    title_core_tokens,
)


@dataclass
class RunReport:
    run_date: str
    mode: str
    checked: int = 0
    monitored_banks: int = 0  # tidak termasuk group pemerintah
    failed: list[tuple[str, str]] = field(default_factory=list)  # (nama, alasan)
    candidates: int = 0
    passed_filter: int = 0
    new_items: list[Item] = field(default_factory=list)
    inbox_rejected: list[str] = field(default_factory=list)
    unhealthy_sources: list[tuple[str, int, Optional[str]]] = field(default_factory=list)
    deferred_js: list[str] = field(default_factory=list)  # sumber/bank butuh browser
    source_candidates: list[tuple[str, int]] = field(default_factory=list)  # kandidat per sumber portal
    news_checked_banks: list[str] = field(default_factory=list)  # bank tercakup berita
    news_failed_banks: list[tuple[str, str]] = field(default_factory=list)  # (bank, alasan)
    news_feed_failures: list[tuple[str, str]] = field(default_factory=list)  # (nama feed, alasan)
    news_gdelt_failure: Optional[str] = None  # alasan GDELT gagal (None bila ok)
    dropped: list[tuple[str, str, str]] = field(default_factory=list)  # (bank, judul, alasan)
    ongoing_count: int = 0   # jumlah tender berjalan di laporan
    upcoming_count: int = 0  # jumlah tender akan dibuka di laporan
    unknown_count: int = 0   # jumlah tender dengan tanggal tutup belum diketahui
    notes: list[str] = field(default_factory=list)  # catatan run untuk report


_COLLECTOR_BY_TYPE = {
    "rss": rss.collect_rss,
    "html": html_list.collect_html_list,
    "pdf_list": pdf_list.collect_pdf_list,
    "bi_tender": bi_tender.collect_bi_tender,
    "zendesk_section": zendesk_section.collect_zendesk_section,
}


# Anggaran waktu total pengayaan detail per run (detik). Lewat ini, item sisa
# tidak diperkaya (tetap dilaporkan dengan field yang ada). Job CI dibatasi
# 45 menit; tanpa anggaran ~134 item x ~15 detik > 30 menit.
ENRICH_BUDGET_SECONDS = 360.0
# Urutan prioritas pengayaan; kategori lain/None paling akhir.
ENRICH_CATEGORY_PRIORITY = ("edc", "alih_data", "alih_daya", "aplikasi_it")


def enrich_priority_order(items: list[Item]) -> list[Item]:
    """Urutkan item: kategori sesuai prioritas, dalam kategori terbaru dulu."""
    rank = {c: i for i, c in enumerate(ENRICH_CATEGORY_PRIORITY)}
    by_date = sorted(items, key=lambda it: it.published or "", reverse=True)
    return sorted(by_date, key=lambda it: rank.get(it.category or "", len(rank)))


# Jeda sebelum mencoba ulang halaman yang tiba-tiba kosong (tes menolkannya).
EMPTY_RETRY_DELAY_SECONDS = 5.0
# Coba ulang hanya bila sumber ini biasanya berisi sedikitnya sekian item.
EMPTY_RETRY_MIN_PREVIOUS = 10
# Jumlah coba ulang. Bank Jatim 1 dan 4 Des 2026: kosong setelah 1x coba
# ulang; dari laptop 1 Des, percobaan 1-2 kosong, ke-3 normal (476 tautan).
EMPTY_RETRY_ATTEMPTS = 3


def _collect_public(
    fetcher: Fetcher, bank: Bank, state: State, run_date: str, report: RunReport
) -> list[Item]:
    """Kumpulkan dari sumber public bank + catat kesehatan sumber."""
    out: list[Item] = []
    for src in bank.sources:
        if src.needs_js:
            report.deferred_js.append(
                f"{bank.name} ({src.url}): butuh browser, dicek di mode full"
            )
            continue
        collector = _COLLECTOR_BY_TYPE.get(src.type)
        if collector is None:
            report.failed.append((f"{bank.name} ({src.url})", f"tipe tak dikenal: {src.type}"))
            continue
        res: CollectResult = collector(fetcher, bank, src.url)
        previous_count = state.last_source_item_count(src.url)
        retried = 0
        # Situs kadang mengirim halaman kosong sesaat: coba ulang beberapa kali.
        while (
            res.ok
            and len(res.items) == 0
            and previous_count is not None
            and previous_count >= EMPTY_RETRY_MIN_PREVIOUS
            and retried < EMPTY_RETRY_ATTEMPTS
        ):
            retried += 1
            time.sleep(EMPTY_RETRY_DELAY_SECONDS)
            res = collector(fetcher, bank, src.url)
        if res.ok:
            item_count = len(res.items)
            report.source_candidates.append((f"{bank.name} ({src.type})", item_count))
            if item_count == 0 and previous_count is not None and previous_count >= 10:
                reason = (
                    f"halaman terbuka tetapi 0 tautan (sebelumnya {previous_count})"
                    + (f", dicoba ulang {retried}x" if retried else "")
                )
                state.record_source_failure(src.url, reason, run_date)
                report.failed.append((f"{bank.name} ({src.type})", reason))
            else:
                for item in res.items:
                    item.group = bank.group
                    item.enrich = src.enrich
                state.record_source_ok(src.url, run_date, item_count=item_count)
                out.extend(res.items)
        else:
            err = (res.error or "gagal") + (f", dicoba ulang {retried}x" if retried else "")
            state.record_source_failure(src.url, err, run_date)
            report.failed.append((f"{bank.name} ({src.type})", err))
    return out


def _collect_news(
    fetcher: Fetcher,
    banks: list[Bank],
    feeds: list[NewsFeed],
    keywords: Keywords,
    state: State,
    run_date: str,
    report: RunReport,
    gdelt_sleep=None,
) -> list[Item]:
    """Kumpulkan berita dari feed media + GDELT, SEKALI per sumber per run.

    Menautkan tiap bank ke status "dicek lewat berita":
      - bila >=1 feed berhasil DAN item berita bank itu muncul, atau GDELT
        kueri yang mencakupnya berhasil -> bank tercakup berita;
      - bila semua sumber berita gagal -> catat per bank dengan alasannya.
    """
    items: list[Item] = []
    eligible_banks = [bank for bank in banks if bank.news]
    if not eligible_banks:
        return items

    # 1. Feed RSS media (sekali per feed).
    feed_items, feed_ok, feed_failures = rss.collect_media_feeds(
        fetcher, feeds, eligible_banks, keywords.edc, keywords.credible_news_domains
    )
    items.extend(feed_items)
    any_feed_ok = any(feed_ok.values())
    for feed in feeds:
        url = feed.url
        if feed_ok.get(url):
            state.record_source_ok(f"feed:{url}", run_date)
        else:
            state.record_source_failure(f"feed:{url}", "gagal", run_date)
    for name, reason in feed_failures:
        report.failed.append((f"feed {name}", reason))
    # Catat kegagalan feed untuk ringkasan jujur (nama feed + alasan).
    report.news_feed_failures.extend(feed_failures)

    # 2. GDELT DOC 2.0 (kueri per kelompok bank, dijeda >=5 detik, backoff 429).
    kwargs = {}
    if gdelt_sleep is not None:
        kwargs["sleep"] = gdelt_sleep
    gdelt_raw, gdelt_covered_query, gdelt_err = rss.collect_gdelt(
        fetcher, eligible_banks, keywords.edc, keywords.credible_news_domains, **kwargs
    )
    gdelt_items, _gdelt_article_covered = rss.map_gdelt_to_banks(gdelt_raw, eligible_banks)
    items.extend(gdelt_items)
    if not gdelt_err:
        state.record_source_ok("gdelt", run_date)
    else:
        state.record_source_failure("gdelt", gdelt_err, run_date)
        report.failed.append(("GDELT", gdelt_err))
        report.news_gdelt_failure = gdelt_err

    # 3. Peta cakupan berita per bank (JUJUR).
    # Sebuah bank "tercakup berita" hanya bila ADA sumber berita yang BERHASIL
    # mencakupnya:
    #   - GDELT kelompoknya berhasil diambil (bank ada di gdelt_covered_query), ATAU
    #   - setidaknya satu feed RSS berhasil (feed menyentuh semua bank lewat saring).
    # Bila keduanya gagal untuk bank itu -> masuk failed dengan alasan gabungan.
    for bank in eligible_banks:
        covered = (bank.name in gdelt_covered_query) or any_feed_ok
        if covered:
            report.news_checked_banks.append(bank.name)
        else:
            reason = _news_failure_reason(gdelt_err, feed_failures, any_feed_ok)
            report.news_failed_banks.append((bank.name, reason))
            report.failed.append((f"{bank.name} (berita)", reason))

    return items


def _news_failure_reason(
    gdelt_err: Optional[str],
    feed_failures: list[tuple[str, str]],
    any_feed_ok: bool,
) -> str:
    """Alasan ringkas kenapa sebuah bank tidak tercakup berita."""
    gdelt_part = f"GDELT {gdelt_err}" if gdelt_err else "GDELT tidak mencakup bank ini"
    if any_feed_ok:
        feed_part = "feed media ok tapi tidak mencakup bank ini"
    elif feed_failures:
        feed_part = "feed gagal"
    else:
        feed_part = "tidak ada feed media"
    return f"berita: {gdelt_part}, {feed_part}"


def collect_light(
    fetcher: Fetcher,
    banks: list[Bank],
    feeds: list[NewsFeed],
    keywords: Keywords,
    state: State,
    run_date: str,
    report: RunReport,
    gdelt_sleep=None,
    skip_news: bool = False,
) -> list[Item]:
    """Kolektor deterministik: tiap bank disentuh (public bila ada + berita)."""
    raw: list[Item] = []
    for bank in banks:
        report.checked += 1
        if bank.needs_js:
            report.deferred_js.append(
                f"{bank.name}: portal butuh browser, dicek di mode full"
            )
        if bank.access == "public":
            raw.extend(_collect_public(fetcher, bank, state, run_date, report))
    # Berita dikumpulkan SEKALI untuk semua bank (satu ambil per feed per run,
    # kueri GDELT per kelompok bank), bukan sekali per bank.
    if not skip_news:
        raw.extend(
            _collect_news(
                fetcher, banks, feeds, keywords, state, run_date, report,
                gdelt_sleep=gdelt_sleep,
            )
    )
    return raw


def _norm_url(url: str) -> str:
    """Normalisasi ringan untuk membandingkan url: tanpa #fragmen, tanpa slash
    akhir, host huruf kecil."""
    from urllib.parse import urlsplit, urlunsplit
    p = urlsplit((url or "").strip())
    return urlunsplit((p.scheme.lower(), p.netloc.lower(), p.path.rstrip("/"), p.query, ""))


def process_candidates(
    candidates: list[Item],
    keywords: Keywords,
    state: State,
    today: date,
    run_date: str,
    report: RunReport,
    fetcher: Optional[Fetcher] = None,
    enrich: bool = True,
    banks: Optional[list[Bank]] = None,
) -> None:
    """Saring, dedup, pengayaan detail, hitung status, tandai seen.

    Alur per item baru-unik:
      1. pengayaan detail (buka halaman detail + lampiran PDF) bila fetcher ada;
      2. hitung status dengan tanggal hari ini;
      3. keputusan laporan: tutup dibuang (tetap seen); tidak_diketahui dibuang
         bila lama; akan_dibuka/berjalan dikirim.
    Item yang dibuang TETAP ditandai seen supaya tidak dicek lagi.
    """
    report.candidates = len(candidates)
    # Peta nama bank -> info daftar vendor (dari banks.yaml), untuk kartu.
    vendor_by_bank: dict[str, tuple[Optional[str], Optional[str], str]] = {}
    for b in banks or []:
        vendor_by_bank[b.name] = (
            b.vendor_registration_url or None,
            b.vendor_registration_note or None,
            b.group,
        )
    # Judul yang sudah dilihat (untuk near-dup), ditambah yang lolos di run ini.
    seen_titles = state.seen_titles()
    seen_urls = state.seen_urls()

    # Judul inti pengumuman hasil per bank. Ini dihitung untuk SELURUH inbox
    # run, agar tender yang muncul sebelum pengumumannya tetap ditutup.
    from .models import normalize_text
    result_cores_by_bank: dict[str, set[frozenset[str]]] = {}
    for candidate in candidates:
        if is_result_announcement(candidate.title):
            core = title_core_tokens(candidate.title)
            if core:
                result_cores_by_bank.setdefault(normalize_text(candidate.bank), set()).add(core)

    # url yang dipakai lebih dari satu item dalam run ini = halaman daftar bersama.
    url_counts: dict[str, int] = {}
    for candidate in candidates:
        url_counts[candidate.url] = url_counts.get(candidate.url, 0) + 1
    # url sumber di banks.yaml = halaman daftar, juga untuk item dari inbox agen.
    source_urls: set[str] = set()
    no_enrich_urls: set[str] = set()
    for b in banks or []:
        for src in b.sources:
            source_urls.add(_norm_url(src.url))
            if not src.enrich:
                no_enrich_urls.add(_norm_url(src.url))

    names_by_bank = {
        normalize_text(b.name): [b.name, *b.aliases] for b in banks or []
    }

    titles_by_bank: dict[str, list[str]] = {}
    titles_by_url: dict[str, list[str]] = {}
    for candidate in candidates:
        titles_by_bank.setdefault(normalize_text(candidate.bank), []).append(candidate.title)
        titles_by_url.setdefault(candidate.url, []).append(candidate.title)

    # Item baru-unik dikumpulkan dulu; pengayaan berjalan sesudah saringan
    # (urutan prioritas + anggaran waktu), lalu keputusan status per item.
    pending: list[Item] = []
    to_enrich: list[Item] = []

    for item in candidates:
        # Cuplikan terpotong ("...") yang duplikat judul utuh item lain bank yang sama.
        if is_truncated_duplicate(item.title, titles_by_bank[normalize_text(item.bank)]):
            report.dropped.append((item.bank, item.title, "judul terpotong, duplikat item lain"))
            continue
        # Judul yang hanya nama bank (cuplikan situs, bukan tender) dibuang sebelum saringan.
        if is_bank_name_only(item.title,
                             names_by_bank.get(normalize_text(item.bank), [item.bank])):
            continue
        verdict = filters.evaluate(
            item, keywords, today,
            titles_by_url[item.url] + titles_by_bank[normalize_text(item.bank)],
        )
        if not verdict.passed:
            continue
        report.passed_filter += 1
        ensure_fingerprint(item)

        if state.is_seen(item.fingerprint):
            continue
        # Aturan "url sama = duplikat" tidak berlaku untuk halaman daftar
        # bersama (url dipakai >1 item di run ini atau url sumber banks.yaml),
        # mis. Bank Maluku Malut /informasitender: dua tender IT berbeda.
        # Url yang dipakai item berjudul sama/mirip (portal + agen riset) bukan
        # halaman daftar: itu tender yang sama.
        list_page = (
            (url_counts.get(item.url, 0) > 1 and has_distinct_titles(titles_by_url[item.url]))
            or _norm_url(item.url) in source_urls
        )
        if (not list_page and is_same_url_duplicate(item, seen_urls)) or is_near_duplicate(
            item, seen_titles, today
        ):
            continue

        # Item baru dan unik: tandai seen lebih dulu (apa pun keputusannya).
        state.mark_seen(item, run_date)
        seen_titles.append((item.bank, normalize_text(item.title), item.published or run_date))
        seen_urls.append((item.bank, item.url))

        # Teks detail dari kolektor browser hanya untuk pengayaan. Saringan
        # sudah selesai sehingga kata di PDF/detail tidak bisa meloloskan item.
        if item.detail_text:
            _apply_fields(item, extract_fields(item.detail_text, value_fallback=False))

        # Pengayaan detail jaringan (opsional; butuh jaringan).
        nurl = _norm_url(item.url)
        pending.append(item)
        if enrich and fetcher is not None and item.enrich and nurl not in no_enrich_urls:
            to_enrich.append(item)

    started = time.monotonic()
    skipped = 0
    for item in enrich_priority_order(to_enrich):
        if time.monotonic() - started >= ENRICH_BUDGET_SECONDS:
            skipped += 1
            continue
        nurl = _norm_url(item.url)
        try:
            enrich_item(item, fetcher,
                        shared_list_page=url_counts.get(item.url, 0) > 1
                        or nurl in source_urls,
                        sibling_titles=tuple(titles_by_url.get(item.url, ())),
                        bank_names=names_by_bank.get(normalize_text(item.bank)))
        except Exception:
            pass  # kegagalan pengayaan tidak boleh menggagalkan run
    if skipped:
        report.notes.append(
            f"Catatan: pengayaan detail dihentikan setelah {ENRICH_BUDGET_SECONDS:.0f} detik; "
            f"{skipped} item tidak diperkaya."
        )

    for item in pending:
        # Status + keputusan laporan. Pengumuman hasil bank yang sama dengan
        # inti judul identik menutup tender asal, bukan hanya item hasilnya.
        result_cores = result_cores_by_bank.get(normalize_text(item.bank), set())
        if not is_result_announcement(item.title) and has_matching_result_announcement(item, result_cores):
            item.status = STATUS_CLOSED
            report.dropped.append((item.bank, item.title, "sudah ada pengumuman hasil"))
            continue

        item.status = compute_status(item, today)
        send_ok, reason = report_decision(item, today)
        if not send_ok:
            report.dropped.append((item.bank, item.title, reason))
            continue

        if item.status == STATUS_ONGOING:
            report.ongoing_count += 1
        elif item.status == STATUS_UPCOMING:
            report.upcoming_count += 1
        elif item.status == STATUS_UNKNOWN:
            report.unknown_count += 1

        # Info daftar vendor bank (untuk tombol "Daftar vendor" di kartu).
        vinfo = vendor_by_bank.get(item.bank)
        if vinfo:
            if item.vendor_registration_url is None:
                item.vendor_registration_url = vinfo[0]
            if item.vendor_registration_note is None:
                item.vendor_registration_note = vinfo[1]
            if not item.group:
                item.group = vinfo[2]

        report.new_items.append(item)


def run_light(
    fetcher: Fetcher,
    banks: list[Bank],
    keywords: Keywords,
    state: State,
    today: date,
    feeds: Optional[list[NewsFeed]] = None,
    gdelt_sleep=None,
    skip_news: bool = False,
    inbox: Optional[InboxLoadResult] = None,
) -> RunReport:
    """Mode light, dengan inbox browser opsional yang diproses sebagai portal."""
    run_date = today.isoformat()
    report = RunReport(
        run_date=run_date,
        mode="light",
        monitored_banks=sum(1 for bank in banks if bank.group != "pemerintah"),
    )
    candidates = collect_light(
        fetcher, banks, feeds or [], keywords, state, run_date, report,
        gdelt_sleep=gdelt_sleep, skip_news=skip_news,
    )

    if inbox is not None:
        # Hasil browser belum disaring kolektor. Karena itu item inbox masuk ke
        # jalur kandidat portal yang sama: filter, enrich, status, dan dedup.
        report.inbox_rejected = list(inbox.rejected)
        candidates.extend(inbox.items)

        alias_map = _build_alias_map(banks)
        checked_canon = {
            _canon_bank(bank.name, alias_map)
            for bank in banks
        }
        checked_canon.update(
            _canon_bank(str(name), alias_map)
            for name in inbox.coverage_checked
            if str(name).strip()
        )
        report.checked = len(checked_canon)

        # Browser sudah membuka bank di coverage.checked, jadi bank itu tidak
        # lagi dilaporkan sebagai portal yang "butuh browser".
        inbox_checked = {
            _canon_bank(str(name), alias_map)
            for name in inbox.coverage_checked
            if str(name).strip()
        }
        report.deferred_js = [
            deferred for deferred in report.deferred_js
            if _canon_bank(re.split(r"\s*(?:\(|:)", deferred, maxsplit=1)[0], alias_map)
            not in inbox_checked
        ]

        # Kegagalan kolektor browser adalah bagian dari laporan run light.
        for failed in inbox.coverage_failed:
            if isinstance(failed, dict):
                report.failed.append((
                    str(failed.get("bank", "?")),
                    str(failed.get("reason", "?")),
                ))

    process_candidates(candidates, keywords, state, today, run_date, report,
                       fetcher=fetcher, banks=banks)
    report.unhealthy_sources = state.unhealthy_sources()
    return report


def _build_alias_map(banks: list[Bank]) -> dict[str, str]:
    """Peta nama/alias bank (dinormalisasi) -> nama kanonik tunggal per bank.

    Dua entri bank yang BERBAGI minimal satu nama/alias dianggap satu
    institusi dan digabung (union-find), sehingga "Bank Aceh" &
    "Bank Aceh Syariah" dan "Bank DKI" & "Bank Jakarta" (yang di banks.yaml
    sengaja dibuat dua entri untuk kueri berita nama lama) tetap dihitung
    SATU saat menghitung cakupan.

    Nama yang tidak dikenal tidak ada di peta: pemanggil memakai nama
    dinormalisasinya sendiri sebagai kunci (tetap dihitung, sekali).
    """
    from .models import normalize_text  # lokal untuk hindari siklus

    # Union-find sederhana atas indeks bank.
    parent = list(range(len(banks)))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    # Kumpulkan semua kunci (name + alias) tiap bank; gabung bank yang berbagi kunci.
    first_owner: dict[str, int] = {}
    bank_keys: list[set[str]] = []
    for i, b in enumerate(banks):
        keys = {normalize_text(b.name)}
        for alias in b.aliases:
            k = normalize_text(alias)
            if k:
                keys.add(k)
        keys.discard("")
        bank_keys.append(keys)
        for k in keys:
            if k in first_owner:
                _union(first_owner[k], i)
            else:
                first_owner[k] = i

    # Nama kanonik per kelompok = Bank.name dari indeks root (indeks terkecil).
    out: dict[str, str] = {}
    for i, keys in enumerate(bank_keys):
        canon = banks[_find(i)].name
        for k in keys:
            out[k] = canon
    return out


def _canon_bank(name: str, alias_map: dict[str, str]) -> str:
    """Nama kanonik untuk sebuah nama bank; nama tak dikenal dikembalikan
    apa adanya (di-strip) sebagai identitasnya sendiri."""
    from .models import normalize_text  # lokal untuk hindari siklus

    key = normalize_text(name)
    if key in alias_map:
        return alias_map[key]
    return name.strip() or name


def run_full(
    fetcher: Fetcher,
    banks: list[Bank],
    keywords: Keywords,
    state: State,
    today: date,
    inbox: InboxLoadResult,
    feeds: Optional[list[NewsFeed]] = None,
    gdelt_sleep=None,
) -> RunReport:
    """Mode full: gabung item inbox (hasil agen AI) dengan kolektor light."""
    run_date = today.isoformat()
    report = RunReport(
        run_date=run_date,
        mode="full",
        monitored_banks=sum(1 for bank in banks if bank.group != "pemerintah"),
    )
    report.inbox_rejected = list(inbox.rejected)

    # Kolektor light menaikkan report.checked per bank (= jumlah bank di yaml).
    # Kita abaikan angka itu dan hitung ulang sebagai GABUNGAN UNIK di bawah,
    # supaya bank yang muncul di yaml DAN di coverage inbox tidak dihitung dua
    # kali. report.failed dari kolektor tetap dipakai, lalu digabung dedup.
    candidates = collect_light(
        fetcher, banks, feeds or [], keywords, state, run_date, report,
        gdelt_sleep=gdelt_sleep,
    )
    # Item inbox sudah dinilai agen; tetap lewat saringan + dedup sebagai jaring.
    candidates.extend(inbox.items)

    alias_map = _build_alias_map(banks)

    # ---- Hitung bank DICEK sebagai gabungan unik (kanonik) ----
    # Mulai dari semua bank yang dipantau (yaml) + semua yang disebut inbox.
    checked_canon: set[str] = {_canon_bank(b.name, alias_map) for b in banks}
    for name in inbox.coverage_checked:
        if name and str(name).strip():
            checked_canon.add(_canon_bank(str(name), alias_map))
    report.checked = len(checked_canon)

    # Sejak 13 Nov 2026 skrip submit 07.15 menggabung kolektor browser ke inbox
    # full, jadi bank di coverage.checked sudah dibaca dan tidak dilaporkan
    # lagi sebagai "butuh browser" (sama seperti mode light dengan inbox).
    inbox_checked = {
        _canon_bank(str(name), alias_map)
        for name in inbox.coverage_checked
        if str(name).strip()
    }
    report.deferred_js = [
        deferred for deferred in report.deferred_js
        if _canon_bank(re.split(r"\s*(?:\(|:)", deferred, maxsplit=1)[0], alias_map)
        not in inbox_checked
    ]

    # ---- Gabung daftar GAGAL tanpa duplikat (kanonik), alasan digabung ----
    # report.failed sudah berisi kegagalan kolektor (berita/sumber). Entri itu
    # memakai nama berhias ("Bank X (berita)", "BRI (html)", "feed ...",
    # "GDELT"). Kita kupas akhiran " (...)" lalu cek apakah sisanya sebuah bank
    # kanonik; bila ya, dedup terhadap entri inbox bank yang sama. Entri non-bank
    # ("feed ...", "GDELT") tidak punya kanonik -> selalu dipertahankan.
    from .models import normalize_text as _norm  # lokal untuk hindari siklus

    def _bank_canon_from_failed_name(name: str) -> Optional[str]:
        """Kanonik bank dari nama gagal kolektor, atau None bila bukan bank.

        'BRI (berita)' -> 'BRI'; 'feed detik' / 'GDELT' -> None. Nama bank tak
        dikenal yang berhias (mis. 'Bank X (berita)') tetap dikembalikan sebagai
        identitasnya sendiri supaya bisa didedup dengan entri inbox bank itu.
        """
        base = re.sub(r"\s*\([^()]*\)\s*$", "", name).strip()
        if not base:
            return None
        low = base.lower()
        if low == "gdelt" or low.startswith("feed "):
            return None
        key = _norm(base)
        if key in alias_map:
            return alias_map[key]
        return base  # bank tak dikenal: identitas = namanya sendiri

    merged_failed: list[tuple[str, str]] = []
    failed_index: dict[str, int] = {}  # canon -> posisi di merged_failed

    def _add_failed(display: str, reason: str, canon: Optional[str]) -> None:
        reason = str(reason)
        if len(reason) > 120:
            reason = reason[:117].rstrip() + "..."
        if canon is not None and canon in failed_index:
            # Bank sudah tercatat gagal: gabungkan alasan (tanpa menduplikasi).
            idx = failed_index[canon]
            prev_name, prev_reason = merged_failed[idx]
            if reason and reason not in prev_reason:
                combined = f"{prev_reason}; {reason}"
                if len(combined) > 120:
                    combined = combined[:117].rstrip() + "..."
                merged_failed[idx] = (prev_name, combined)
            return
        if canon is not None:
            failed_index[canon] = len(merged_failed)
        merged_failed.append((display, reason))

    # 1. Kegagalan dari kolektor (berita/sumber).
    for name, reason in report.failed:
        canon = _bank_canon_from_failed_name(name)
        _add_failed(name, reason, canon)

    # 2. Kegagalan dari coverage inbox (dedup terhadap kolektor di atas).
    for failed in inbox.coverage_failed:
        if isinstance(failed, dict):
            bank = str(failed.get("bank", "?"))
            reason = str(failed.get("reason", "?"))
            canon = _canon_bank(bank, alias_map)
            _add_failed(bank, reason, canon)

    report.failed = merged_failed

    process_candidates(candidates, keywords, state, today, run_date, report,
                       fetcher=fetcher, banks=banks)
    report.unhealthy_sources = state.unhealthy_sources()
    return report
