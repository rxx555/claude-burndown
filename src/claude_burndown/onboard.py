"""One-command onboarding: first update, optional statusline wiring, optional
SessionEnd hook, optional timer.

The settings-merge functions are pure and side-effect free so they can be tested
against a temporary file. Editing settings.json always writes a timestamped
backup first and preserves every unknown key. An existing statusLine is never
overwritten: the user gets manual wrap instructions instead.
"""
import datetime
import json
import shutil
import sys
from pathlib import Path

from . import probe, timer

STATUSLINE_CMD = "claude-burndown statusline"
HOOK_CMD = "claude-burndown update --no-open --quiet"


def settings_path():
    return Path.home() / ".claude" / "settings.json"


# ------------------------------------------------------------- pure merge logic
def apply_statusline(settings):
    """Return (new_settings, changed, message). Never clobbers an existing one."""
    if settings.get("statusLine"):
        return settings, False, _MANUAL_WRAP
    s = dict(settings)
    s["statusLine"] = {"type": "command", "command": STATUSLINE_CMD}
    return s, True, "statusLine set to claude-burndown"


def remove_statusline(settings):
    """Remove the statusLine only if it is the one we installed."""
    sl = settings.get("statusLine")
    if isinstance(sl, dict) and sl.get("command") == STATUSLINE_CMD:
        s = dict(settings)
        del s["statusLine"]
        return s, True, "statusLine removed"
    return settings, False, "statusLine not ours; left untouched"


def apply_session_end_hook(settings):
    s = dict(settings)
    hooks = dict(s.get("hooks") or {})
    groups = list(hooks.get("SessionEnd") or [])
    for g in groups:
        for h in (g.get("hooks") or []):
            if isinstance(h, dict) and h.get("command") == HOOK_CMD:
                return settings, False, "SessionEnd hook already present"
    groups = groups + [{"hooks": [{"type": "command", "command": HOOK_CMD}]}]
    hooks["SessionEnd"] = groups
    s["hooks"] = hooks
    return s, True, "SessionEnd hook added"


def remove_session_end_hook(settings):
    s = dict(settings)
    hooks = dict(s.get("hooks") or {})
    groups = hooks.get("SessionEnd")
    if not groups:
        return settings, False, "no SessionEnd hook to remove"
    kept = []
    for g in groups:
        inner = [h for h in (g.get("hooks") or [])
                 if not (isinstance(h, dict) and h.get("command") == HOOK_CMD)]
        if inner:
            kept.append({**g, "hooks": inner})
    if kept:
        hooks["SessionEnd"] = kept
    else:
        hooks.pop("SessionEnd", None)
    if hooks:
        s["hooks"] = hooks
    else:
        s.pop("hooks", None)
    return s, True, "SessionEnd hook removed"


# ------------------------------------------------------------------- file IO
def read_settings(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_settings(path, obj):
    """Write settings.json, backing up any existing file first. Returns the
    backup path, or None if there was nothing to back up."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    bak = None
    if path.exists():
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime(
            "%Y%m%dT%H%M%S%fZ")
        bak = path.with_name(path.name + ".bak-" + stamp)
        shutil.copy2(path, bak)
    tmp = path.with_name(path.name + ".new")
    tmp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return bak


# ------------------------------------------------------------------- driver
def run_setup(data_dir, run_update, assume_yes=False, uninstall=False):
    sp = settings_path()
    if uninstall:
        return _uninstall(data_dir, sp, assume_yes)

    done = []
    # Probe consent first, so the very first update can fetch official limits.
    print("claude-burndown can show your official usage limits.")
    print("  " + probe.CONSENT_PROMPT.strip().removesuffix("[y/N]").rstrip())
    if _ask("Allow that?", assume_yes, default=True):
        probe.write_consent(data_dir, True)
        done.append("official usage-limit checks are on")
    else:
        probe.write_consent(data_dir, False)

    print("\nBuilding your dashboard for the first time ...")
    run_update()
    done.append(f"your dashboard is at {Path(data_dir) / 'dashboard.html'}")

    existing_sl = bool(read_settings(sp).get("statusLine"))
    if _ask("Show usage in the Claude Code status line (a live wk / 5h / $ readout)?",
            assume_yes, default=not existing_sl):
        new, changed, msg = apply_statusline(read_settings(sp))
        if changed:
            bak = write_settings(sp, new)
            done.append("added the usage readout to your status line"
                        + (f" (backup: {bak.name})" if bak else ""))
        else:
            print("\n  You already have a status line; leaving it as is.")
            print(msg)

    if _ask("Refresh your dashboard automatically when a Claude Code session ends?",
            assume_yes, default=True):
        new, changed, msg = apply_session_end_hook(read_settings(sp))
        if changed:
            bak = write_settings(sp, new)
            done.append("your dashboard refreshes when each session ends"
                        + (f" (backup: {bak.name})" if bak else ""))
        else:
            print("  " + msg)

    if _ask("Also refresh in the background every 30 minutes (optional)?",
            assume_yes, default=False):
        if timer.run("install", data_dir) == 0:
            done.append("background refresh every 30 minutes is on")

    print("\nAll set:")
    for item in done:
        print("  - " + item)
    print("\nDone. Type claude-burndown any time to see your dashboard.")
    print("(To undo: claude-burndown setup --uninstall)")
    return 0


def _uninstall(data_dir, sp, assume_yes):
    print("Reversing claude-burndown onboarding ...")
    settings = read_settings(sp)
    changed_any = False
    for fn in (remove_statusline, remove_session_end_hook):
        settings, changed, msg = fn(settings)
        print("  " + msg)
        changed_any = changed_any or changed
    if changed_any:
        bak = write_settings(sp, settings)
        if bak:
            print(f"  settings.json updated (backup: {bak.name})")
    timer.run("remove", data_dir)
    probe.write_consent(data_dir, None)  # back to undecided
    print("Uninstall complete. Your usage history in the state directory was kept.")
    return 0


def _ask(question, assume_yes, default=False):
    hint = "[Y/n]" if default else "[y/N]"
    if assume_yes:
        print(f"{question} {hint} y")
        return True
    try:
        answer = input(f"{question} {hint} ").strip().lower()
    except EOFError:
        return default
    if answer in ("y", "yes"):
        return True
    if answer in ("n", "no"):
        return False
    return default  # Enter or anything unrecognized takes the default


_MANUAL_WRAP = (
    "  In a small wrapper script, run your current statusLine command, then run\n"
    "  `claude-burndown statusline` and print both lines. Point settings.json\n"
    "  statusLine.command at that wrapper.")
