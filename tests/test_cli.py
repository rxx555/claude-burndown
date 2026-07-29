import datetime
import io
from pathlib import Path

from claude_burndown import cli
from conftest import iso, now, usage_rec, write_jsonl


def test_path_command(data_dir, capsys):
    rc = cli.main(["path", "--data-dir", str(data_dir)])
    assert rc == 0
    assert str(data_dir) in capsys.readouterr().out


def test_machine_sanitized():
    assert cli.machine_from("Host.Name_01") == "host-name-01"
    assert cli.machine_from("--weird--") == "weird"  # separators trimmed
    assert cli.machine_from(None)  # falls back to hostname, non-empty
    assert len(cli.machine_from("x" * 40)) == 16


def test_update_no_probe_no_open(data_dir, projects_dir, capsys):
    write_jsonl(projects_dir / "s.jsonl", [
        usage_rec(iso(now() - datetime.timedelta(minutes=20)), "a", inp=1000)])
    rc = cli.main(["update", "--no-probe", "--no-open",
                   "--data-dir", str(data_dir),
                   "--projects-dir", str(projects_dir)])
    assert rc == 0
    assert list(data_dir.glob("tokens_*.csv"))  # a token CSV was written


def test_update_hard_fails_without_projects_or_csv(tmp_path, capsys):
    dd = tmp_path / "empty_state"
    rc = cli.main(["update", "--no-probe", "--no-open",
                   "--data-dir", str(dd),
                   "--projects-dir", str(tmp_path / "does-not-exist")])
    assert rc == 1
    err = capsys.readouterr().err
    assert "No Claude Code transcripts found" in err
    assert "--projects-dir" in err  # actionable next step, no traceback
    assert "Traceback" not in err


def test_probe_command_sets_consent(data_dir, monkeypatch):
    monkeypatch.setattr(cli.probe, "probe_once",
                        lambda dd, timeout=10: (False, "noted"))
    rc = cli.main(["probe", "--data-dir", str(data_dir)])
    assert rc == 0
    assert cli.probe.read_consent(data_dir) is True  # running the command consents


def test_bare_first_run_triggers_setup(tmp_path, monkeypatch):
    called = {}
    monkeypatch.setattr(cli, "data_dir_from", lambda v: tmp_path / "fresh")
    monkeypatch.setattr(cli.onboard, "run_setup",
                        lambda dd, ru, **k: called.update(dd=dd) or 0)
    rc = cli.main([])  # bare, no data yet
    assert rc == 0 and called["dd"] == tmp_path / "fresh"


def test_bare_with_existing_data_updates_and_opens(tmp_path, monkeypatch):
    dd = tmp_path / "state"
    dd.mkdir()
    (dd / "tokens_m.csv").write_text(
        "hour_utc,model,msgs,input,cache_create,cache_read,output\n")
    monkeypatch.setattr(cli, "data_dir_from", lambda v: dd)
    ran = {}
    monkeypatch.setattr(cli, "run_update",
                        lambda a, open_after=False: ran.update(open=open_after) or 0)
    rc = cli.main([])
    assert rc == 0 and ran["open"] is True  # not first run: update then open


def test_top_level_exception_is_friendly(monkeypatch, capsys):
    def boom(a, open_after=False):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(cli, "run_update", boom)
    rc = cli.main(["update", "--no-open", "--data-dir", "/tmp/whatever"])
    assert rc == 1
    err = capsys.readouterr().err
    assert "unexpected error" in err and "kaboom" in err
    assert "github.com/rxx555/claude-burndown/issues" in err


def test_statusline_fresh_install_single_line(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "data_dir_from", lambda v: tmp_path / "empty")
    monkeypatch.setattr(cli.probe.sys, "stdin",
                        io.StringIO('{"model":{"display_name":"Opus"}}'))
    rc = cli.main(["statusline"])
    out = capsys.readouterr().out.strip()
    assert rc == 0 and out and out.count("\n") == 0  # one line even with no state
