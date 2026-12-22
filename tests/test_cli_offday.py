"""Uji --check-offday: cek satu kali di akhir pekan/libur.

Tanpa flag: akhir pekan/libur dilewati (perilaku lama). Dengan flag: run jalan;
bila 0 tender baru pada hari libur, Space TIDAK dikirimi pesan, laporan tetap
ditulis; bila ada tender baru, kartu dikirim seperti biasa. Hari kerja tidak
berubah.
"""

import json

import pytest

import tenderbot.cli as cli
from tenderbot.gchat import SendOutcome
from tenderbot.models import Item
from tenderbot.state import State

SABTU = "2026-12-26"
MINGGU = "2026-12-27"
LIBUR = "2026-12-25"   # Jumat, tanggal libur (via holidays dipalsukan)
KERJA = "2026-12-23"   # Rabu


def _item():
    return Item(bank="BNI", title="Sewa EDC Android", url="https://example.test/x",
                source_type="portal")


def _run(monkeypatch, tmp_path, today, flag, new_items, extra=()):
    monkeypatch.setattr(cli, "_now_hour_wib", lambda: 8)
    monkeypatch.setattr(cli.config, "load_holidays", lambda: {LIBUR})
    sent = {"n": 0}

    def _send(payload, dry_run):
        sent["n"] += 1
        return SendOutcome(sent=True, dry_run=dry_run, status=200, message="terkirim")

    monkeypatch.setattr(cli.gchat, "send", _send)
    calls = {"n": 0}

    def _light(*a, **k):
        calls["n"] += 1
        r = cli.RunReport(run_date=today, mode="light")
        r.new_items = list(new_items)
        return r

    monkeypatch.setattr(cli, "run_light", _light)
    state_dir = tmp_path / "state"
    report_dir = tmp_path / "report"
    argv = ["run", "--mode", "light", "--today", today, "--state-dir", str(state_dir),
            "--report-out", str(report_dir), *extra]
    if flag:
        argv.append("--check-offday")
    args = cli.build_parser().parse_args(argv)
    rc = args.func(args)
    rj = json.loads((report_dir / "report.json").read_text(encoding="utf-8"))
    md = (report_dir / "report.md").read_text(encoding="utf-8")
    return rc, sent["n"], calls["n"], rj, md, state_dir


@pytest.mark.parametrize("hari", [SABTU, MINGGU, LIBUR])
def test_tanpa_flag_libur_dilewati(monkeypatch, tmp_path, hari):
    rc, sent, ran, rj, _md, _sd = _run(monkeypatch, tmp_path, hari, False, [_item()])
    assert rc == 0 and sent == 0 and ran == 0
    assert rj["skipped"]


@pytest.mark.parametrize("hari", [SABTU, MINGGU, LIBUR])
def test_flag_libur_nol_tender_tidak_kirim(monkeypatch, tmp_path, hari):
    rc, sent, ran, rj, md, sd = _run(monkeypatch, tmp_path, hari, True, [])
    assert rc == 0 and ran == 1 and sent == 0
    assert rj["skipped"] is None and rj["offday_quiet"] is True and rj["offday"]
    assert "Hari libur: tidak ada tender baru, Space tidak dikirimi pesan." in md
    # Slot pagi tetap ditandai (run nyata, bukan dry-run).
    assert [r.get("slot") for r in State.load(sd).runs] == ["pagi"]


@pytest.mark.parametrize("hari", [SABTU, MINGGU, LIBUR])
def test_flag_libur_ada_tender_kirim_kartu(monkeypatch, tmp_path, hari):
    rc, sent, ran, rj, md, _sd = _run(monkeypatch, tmp_path, hari, True, [_item()])
    assert rc == 0 and ran == 1 and sent == 1
    assert rj["offday_quiet"] is False and rj["sent"] is True
    assert "Pesan Google Chat: TERKIRIM." in md


@pytest.mark.parametrize("flag", [False, True])
def test_hari_kerja_tidak_berubah(monkeypatch, tmp_path, flag):
    # 0 tender di hari kerja tetap mengirim pesan "tidak ada info" seperti biasa.
    rc, sent, ran, rj, _md, _sd = _run(monkeypatch, tmp_path, KERJA, flag, [])
    assert rc == 0 and ran == 1 and sent == 1
    assert rj["offday"] is None and rj["offday_quiet"] is False


def test_once_per_slot_berlaku_di_hari_libur(monkeypatch, tmp_path):
    state_dir = tmp_path / "state"
    st = State.load(state_dir)
    st.record_run(SABTU, "light", 43, 0, 0, hour_wib=7)
    st.save()
    rc, sent, ran, rj, _md, _sd = _run(monkeypatch, tmp_path, SABTU, True, [_item()],
                                       extra=["--once-per-slot"])
    assert rc == 0 and sent == 0 and ran == 0
    assert rj["skipped"] == "slot sudah terisi"


def test_dry_run_libur_nol_tender_tidak_simpan_state(monkeypatch, tmp_path):
    rc, sent, ran, rj, _md, sd = _run(monkeypatch, tmp_path, SABTU, True, [],
                                      extra=["--dry-run"])
    assert rc == 0 and sent == 0 and State.load(sd).runs == []
