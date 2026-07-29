"""Command-line entry point: argparse dispatch over the subcommands."""
import argparse
import os
import re
import socket
import sys
import traceback
import webbrowser
from pathlib import Path

from . import __version__, build, calibrate, onboard, probe, scan, serve, timer

DEFAULT_PROJECTS = "~/.claude/projects"
DEFAULT_RETENTION = 90.0
SINCE_HOURS = 48.0


def _tilde(path):
    """Render a path with the home directory shown as ~, for friendly messages."""
    path = Path(path)
    try:
        return "~/" + str(path.relative_to(Path.home()))
    except ValueError:
        return str(path)


def data_dir_from(value):
    if value:
        return Path(value).expanduser()
    env = os.environ.get("CLAUDE_BURNDOWN_DIR")
    if env:
        return Path(env).expanduser()
    return Path.home() / ".claude-burndown"


def machine_from(value):
    name = value or socket.gethostname().split(".")[0]
    name = re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")
    return (name or "local")[:16]


def _common(sub):
    sub.add_argument("--data-dir", help="state directory (env CLAUDE_BURNDOWN_DIR)")
    sub.add_argument("--machine", help="machine label for this host's CSVs")


def build_parser():
    p = argparse.ArgumentParser(
        prog="claude-burndown",
        description="Local Claude Code usage dashboard built from your transcripts.")
    p.add_argument("--version", action="version",
                   version=f"claude-burndown {__version__}")
    sp = p.add_subparsers(dest="cmd")

    up = sp.add_parser("update", help="scan, probe, refit, rebuild the dashboard")
    _common(up)
    up.add_argument("--no-open", action="store_true", help="do not open a browser")
    up.add_argument("--no-probe", action="store_true", help="skip the official %% probe")
    up.add_argument("--full", action="store_true", help="rescan the whole retention window")
    up.add_argument("--quiet", action="store_true")
    up.add_argument("--projects-dir", default=DEFAULT_PROJECTS)
    up.add_argument("--retention-days", type=float, default=DEFAULT_RETENTION)

    pr = sp.add_parser("probe", help="one-shot official %% fetch")
    _common(pr)

    op = sp.add_parser("open", help="open the existing dashboard")
    _common(op)

    sv = sp.add_parser("serve", help="serve the dashboard with a working refresh button")
    _common(sv)
    sv.add_argument("--port", type=int, default=8177)
    sv.add_argument("--host", default="127.0.0.1")

    st = sp.add_parser("statusline", help="Claude Code statusline provider (reads stdin)")
    _common(st)

    tm = sp.add_parser("timer", help="install/remove/status the 30-minute scheduler")
    _common(tm)
    tm.add_argument("action", choices=["install", "remove", "status"])

    se = sp.add_parser("setup", help="one-command onboarding")
    _common(se)
    se.add_argument("--yes", action="store_true", help="accept every prompt")
    se.add_argument("--uninstall", action="store_true", help="reverse onboarding")

    _common(sp.add_parser("path", help="print the state directory"))
    return p


def run_update(a, open_after=False):
    dd = data_dir_from(a.data_dir)
    dd.mkdir(parents=True, exist_ok=True)
    machine = machine_from(a.machine)
    tokens_out = dd / f"tokens_{machine}.csv"
    projects = Path(a.projects_dir).expanduser()
    have_csv = any(dd.glob("tokens_*.csv"))
    has_transcripts = projects.is_dir() and any(projects.rglob("*.jsonl"))

    if not has_transcripts and not have_csv:
        print(f"No Claude Code transcripts found at {_tilde(projects)}. Is Claude "
              "Code installed and used on this machine? If your transcripts live "
              "elsewhere, run: claude-burndown update --projects-dir <path>",
              file=sys.stderr)
        return 1

    if has_transcripts:
        msg = scan.scan(str(projects), str(tokens_out), machine,
                        since_hours=SINCE_HOURS, retention_days=a.retention_days,
                        full=a.full)
        if not a.quiet:
            print(msg)
    elif not a.quiet:
        print(f"No transcripts at {_tilde(projects)}; rebuilding from existing data")

    note = ""
    if not a.no_probe:
        proceed, consent_note = probe.ensure_consent(dd)
        if proceed:
            ok, probe_note = probe.probe_once(dd)
            if not a.quiet:
                print("probe:", probe_note)
            if not ok:
                note = probe_note
        elif consent_note and not a.quiet:
            print(consent_note)

    cnote = calibrate.calibrate(dd)
    if not a.quiet and cnote:
        print(cnote)

    built = build.build(dd, note=note, quiet=a.quiet)
    if not a.quiet and not built:
        print("dashboard not built (template.html missing); data is up to date")

    if open_after and built:
        webbrowser.open((dd / "dashboard.html").as_uri())
    return 0


def main(argv=None):
    if sys.version_info < (3, 9):
        sys.stderr.write("claude-burndown needs Python 3.9 or newer; this is "
                         f"Python {sys.version.split()[0]}. Please upgrade.\n")
        return 1
    raw = sys.argv[1:] if argv is None else list(argv)
    bare = not raw  # invoked as `claude-burndown` with no arguments
    parser = build_parser()
    a = parser.parse_args(raw or ["update"])
    try:
        return _dispatch(a, bare)
    except KeyboardInterrupt:
        return 130
    except SystemExit:
        raise
    except Exception as e:
        sys.stderr.write(
            f"claude-burndown hit an unexpected error: {type(e).__name__}: {e}. "
            "Please report it at https://github.com/rxx555/claude-burndown/issues\n")
        traceback.print_exc()
        return 1


def _first_run(dd):
    return not any(dd.glob("tokens_*.csv")) and not (dd / "dashboard.html").exists()


def _dispatch(a, bare):
    if a.cmd == "update":
        dd = data_dir_from(a.data_dir)
        if bare and _first_run(dd):
            dd.mkdir(parents=True, exist_ok=True)
            print("Welcome to claude-burndown. Setting things up for the first "
                  "time.\n")
            return onboard.run_setup(dd, _refresh_closure(dd, a.machine))
        return run_update(a, open_after=not a.no_open)

    if a.cmd == "probe":
        dd = data_dir_from(a.data_dir)
        dd.mkdir(parents=True, exist_ok=True)
        probe.write_consent(dd, True)  # running the command is the consent
        ok, note = probe.probe_once(dd)
        print(note)
        return 0

    if a.cmd == "open":
        dash = data_dir_from(a.data_dir) / "dashboard.html"
        if not dash.exists():
            print(f"no dashboard at {dash}; run an update first", file=sys.stderr)
            return 1
        webbrowser.open(dash.as_uri())
        return 0

    if a.cmd == "serve":
        dd = data_dir_from(a.data_dir)
        dd.mkdir(parents=True, exist_ok=True)
        refresh = _refresh_closure(dd, a.machine)
        return serve.serve(dd, a.host, a.port, refresh)

    if a.cmd == "statusline":
        dd = data_dir_from(a.data_dir)
        dd.mkdir(parents=True, exist_ok=True)
        probe.run_statusline(dd)
        return 0

    if a.cmd == "timer":
        dd = data_dir_from(a.data_dir)
        dd.mkdir(parents=True, exist_ok=True)
        return timer.run(a.action, dd)

    if a.cmd == "setup":
        dd = data_dir_from(a.data_dir)
        dd.mkdir(parents=True, exist_ok=True)
        return onboard.run_setup(dd, _refresh_closure(dd, a.machine),
                                 assume_yes=a.yes, uninstall=a.uninstall)

    if a.cmd == "path":
        print(data_dir_from(a.data_dir))
        return 0

    build_parser().print_help()
    return 0


def _refresh_closure(dd, machine):
    """A zero-arg update used by serve's /refresh and by setup's first run."""
    ns = argparse.Namespace(
        data_dir=str(dd), machine=machine, no_open=True, no_probe=False,
        full=False, quiet=True, projects_dir=DEFAULT_PROJECTS,
        retention_days=DEFAULT_RETENTION)
    return lambda: run_update(ns, open_after=False)
