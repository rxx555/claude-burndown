import csv
import io
import json
import types
import urllib.error

from claude_burndown import probe


LIMITS_RESPONSE = {
    "limits": [
        {"kind": "session", "percent": 12.3, "resets_at": "2026-07-29T15:00:00Z"},
        {"kind": "weekly_all", "percent": 43.6, "resets_at": "2026-08-01T00:00:00Z"},
        {"kind": "weekly_scoped", "percent": 30.1,
         "resets_at": "2026-08-01T00:00:00Z",
         "scope": {"model": {"display_name": "Opus"}}},
    ]
}

FALLBACK_RESPONSE = {
    "five_hour": {"utilization": 8.9, "resets_at": "2026-07-29T15:00:00Z"},
    "seven_day": {"utilization": 55.2, "resets_at": "2026-08-01T00:00:00Z"},
}


def test_parse_limits_shape():
    p = probe.parse_usage(LIMITS_RESPONSE)
    assert p["session_pct"] == 12
    assert p["week_pct"] == 44
    assert p["scoped_pct"] == 30
    assert p["scoped_label"] == "Opus"
    assert p["week_reset"] == "2026-08-01T00:00:00Z"


def test_parse_fallback_shape():
    p = probe.parse_usage(FALLBACK_RESPONSE)
    assert p["session_pct"] == 9
    assert p["week_pct"] == 55
    assert p["scoped_pct"] is None
    assert p["scoped_label"] == ""


def test_scoped_prefers_named_entry():
    resp = {"limits": [
        {"kind": "session", "percent": 5, "resets_at": ""},
        {"kind": "weekly_all", "percent": 5, "resets_at": ""},
        {"kind": "weekly_scoped", "percent": 20, "resets_at": ""},
        {"kind": "weekly_scoped", "percent": 30, "resets_at": "",
         "scope": {"model": {"display_name": "Opus"}}},
    ]}
    p = probe.parse_usage(resp)
    assert p["scoped_pct"] == 30 and p["scoped_label"] == "Opus"


def test_empty_fields_stay_empty(tmp_path):
    p = probe.parse_usage(FALLBACK_RESPONSE)
    values = probe._row_values(p, "max", now="2026-07-29T10:00:00Z")
    row = dict(zip(probe._COLS, values))
    assert row["scoped_pct"] == ""
    assert row["scoped_label"] == ""
    assert row["session_pct"] == "9"
    assert row["plan"] == "max"


def test_find_token_none_when_absent(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: tmp_path))
    assert probe.find_token() is None


def test_find_token_from_credentials_file(tmp_path, monkeypatch):
    monkeypatch.setattr(probe.subprocess, "run",
                        lambda *a, **k: types.SimpleNamespace(returncode=1, stdout=""))
    monkeypatch.setattr(probe.Path, "home", classmethod(lambda cls: tmp_path))
    cred = tmp_path / ".claude" / ".credentials.json"
    cred.parent.mkdir(parents=True)
    cred.write_text(json.dumps({"claudeAiOauth": {"accessToken": "secret-abc"}}))
    assert probe.find_token() == "secret-abc"


def test_probe_once_no_credentials(data_dir, monkeypatch):
    monkeypatch.setattr(probe, "find_token", lambda: None)
    ok, note = probe.probe_once(data_dir)
    assert ok is False
    assert "credentials" in note


def test_probe_once_http_error_degrades(data_dir, monkeypatch):
    monkeypatch.setattr(probe, "find_token", lambda: "tok")

    def boom(token, timeout=10):
        raise urllib.error.HTTPError("u", 429, "Too Many Requests", {}, None)
    monkeypatch.setattr(probe, "fetch_usage", boom)
    ok, note = probe.probe_once(data_dir)
    assert ok is False and "429" in note
    assert not (data_dir / "usage_pct_log.csv").exists()  # no fabricated row


def test_probe_once_appends_row(data_dir, monkeypatch):
    monkeypatch.setattr(probe, "find_token", lambda: "tok")
    monkeypatch.setattr(probe, "fetch_usage", lambda t, timeout=10: LIMITS_RESPONSE)
    monkeypatch.setattr(probe, "plan_tier", lambda: "max_20x")
    ok, note = probe.probe_once(data_dir)
    assert ok is True
    rows = list(csv.DictReader((data_dir / "usage_pct_log.csv").open()))
    assert rows[-1]["week_pct"] == "44" and rows[-1]["plan"] == "max_20x"


def test_statusline_harvest_and_line(data_dir, monkeypatch, capsys):
    # cached token data so a "$ today" figure is available
    today = probe.datetime.datetime.now(probe.datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H")
    (data_dir / "tokens_m.csv").write_text(
        "hour_utc,model,msgs,input,cache_create,cache_read,output\n"
        f"{today},claude-opus-4-1,1,2000000,0,0,0\n")
    monkeypatch.setattr(probe, "plan_tier", lambda: "max")
    # Documented statusline shape: used_percentage + Unix-epoch-seconds resets_at.
    epoch = 1785000000  # 2026-07-25T17:20:00Z
    payload = {"model": {"display_name": "Opus"},
               "rate_limits": {
                   "five_hour": {"used_percentage": 12.4, "resets_at": epoch},
                   "seven_day": {"used_percentage": 43.1, "resets_at": epoch}}}
    monkeypatch.setattr(probe.sys, "stdin", io.StringIO(json.dumps(payload)))
    probe.run_statusline(data_dir)
    out = capsys.readouterr().out.strip()
    rows = list(csv.DictReader((data_dir / "usage_pct_log.csv").open()))
    # used_percentage rounded to int; scoped empty; epoch converted to ISO Z
    assert rows[-1]["week_pct"] == "43" and rows[-1]["session_pct"] == "12"
    assert rows[-1]["scoped_pct"] == "" and rows[-1]["scoped_label"] == ""
    assert rows[-1]["week_reset"] == "2026-07-25T17:20:00Z"
    assert "T" in rows[-1]["session_reset"] and rows[-1]["session_reset"].endswith("Z")
    # single compact line reflecting cached state and today's cost
    assert out.count("\n") == 0
    assert "wk 43%" in out and "5h 12%" in out and "$10.00 today" in out


def test_statusline_utilization_fallback(data_dir, monkeypatch):
    monkeypatch.setattr(probe, "plan_tier", lambda: "max")
    payload = {"rate_limits": {
        "five_hour": {"utilization": 7, "resets_at": ""},
        "seven_day": {"utilization": 22, "resets_at": ""}}}
    probe._maybe_harvest(data_dir, payload)
    rows = list(csv.DictReader((data_dir / "usage_pct_log.csv").open()))
    assert rows[-1]["week_pct"] == "22" and rows[-1]["session_pct"] == "7"
    assert rows[-1]["week_reset"] == ""  # empty epoch stays empty


def test_statusline_window_independently_absent(data_dir, monkeypatch):
    monkeypatch.setattr(probe, "plan_tier", lambda: "max")
    # only the weekly window is present; session fields must stay empty
    probe._maybe_harvest(data_dir, {"rate_limits": {
        "seven_day": {"used_percentage": 30, "resets_at": 1785000000}}})
    rows = list(csv.DictReader((data_dir / "usage_pct_log.csv").open()))
    assert rows[-1]["week_pct"] == "30" and rows[-1]["session_pct"] == ""


def test_statusline_no_feed_writes_nothing(data_dir):
    # feed absent (normal before the first API response) is not an error
    probe._maybe_harvest(data_dir, {"model": {"display_name": "Opus"}})
    assert not (data_dir / "usage_pct_log.csv").exists()


def test_statusline_survives_garbage(data_dir, monkeypatch, capsys):
    monkeypatch.setattr(probe.sys, "stdin", io.StringIO("not json at all"))
    probe.run_statusline(data_dir)
    out = capsys.readouterr().out.strip()
    assert out  # printed something, did not crash


def test_consent_absent_non_tty_skips(data_dir, monkeypatch):
    monkeypatch.setattr(probe.sys, "stdin", io.StringIO(""))  # isatty() -> False
    proceed, note = probe.ensure_consent(data_dir)
    assert proceed is False and "claude-burndown probe" in note
    assert probe.read_consent(data_dir) is None  # not persisted, will re-ask later


def test_consent_false_skips_silently(data_dir):
    probe.write_consent(data_dir, False)
    assert probe.ensure_consent(data_dir) == (False, "")


def test_consent_true_proceeds(data_dir):
    probe.write_consent(data_dir, True)
    assert probe.ensure_consent(data_dir) == (True, "")


def test_consent_tty_prompt_persists(data_dir, monkeypatch):
    tty = io.StringIO("")
    tty.isatty = lambda: True
    monkeypatch.setattr(probe.sys, "stdin", tty)
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    proceed, note = probe.ensure_consent(data_dir)
    assert proceed is True and probe.read_consent(data_dir) is True


def test_write_consent_preserves_other_keys(data_dir):
    (data_dir / "config.json").write_text('{"foo": 1}')
    probe.write_consent(data_dir, True)
    cfg = json.loads((data_dir / "config.json").read_text())
    assert cfg["foo"] == 1 and cfg["probe_consent"] is True
