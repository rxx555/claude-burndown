"""Optional 30-minute scheduler running `update --no-open --quiet`.

Platform-native: launchd on macOS, a systemd user timer on Linux, schtasks on
Windows. Each is configured to catch up after the machine wakes rather than skip
missed runs, so a laptop that sleeps still converges to complete data:
launchd StartInterval coalesces missed fires, systemd sets Persistent=true,
schtasks sets /RI-free minute scheduling with StartWhenAvailable.
"""
import plistlib
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

LABEL = "com.claude-burndown.update"
INTERVAL_S = 1800
_TASK = "claude-burndown-update"


def _argv(data_dir):
    exe = shutil.which("claude-burndown")
    base = [exe] if exe else [sys.executable, "-m", "claude_burndown"]
    return base + ["update", "--no-open", "--quiet", "--data-dir", str(data_dir)]


def run(action, data_dir):
    plat = sys.platform
    if plat == "darwin":
        fn = {"install": _mac_install, "remove": _mac_remove, "status": _mac_status}
    elif plat.startswith("linux"):
        fn = {"install": _linux_install, "remove": _linux_remove,
              "status": _linux_status}
    elif plat.startswith("win"):
        fn = {"install": _win_install, "remove": _win_remove, "status": _win_status}
    else:
        print(f"timer: unsupported platform {plat!r}; install a scheduler manually",
              file=sys.stderr)
        return 1
    try:
        return fn[action](data_dir)
    except FileNotFoundError as e:
        # launchctl / systemctl / schtasks missing (containers, minimal distros)
        print(f"timer: scheduler tool not available here ({e.filename}); "
              "run claude-burndown update from your own scheduler instead",
              file=sys.stderr)
        return 1


# ------------------------------------------------------------------- macOS
def _mac_plist():
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _mac_install(data_dir):
    path = _mac_plist()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        plistlib.dump({"Label": LABEL, "ProgramArguments": _argv(data_dir),
                       "StartInterval": INTERVAL_S, "RunAtLoad": False}, f)
    subprocess.run(["launchctl", "unload", str(path)],
                   capture_output=True, text=True)
    r = subprocess.run(["launchctl", "load", "-w", str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print("timer: launchctl load failed:", r.stderr.strip(), file=sys.stderr)
        return 1
    print(f"timer: installed launchd agent {LABEL} (every {INTERVAL_S // 60} min)")
    return 0


def _mac_remove(data_dir):
    path = _mac_plist()
    if path.exists():
        subprocess.run(["launchctl", "unload", "-w", str(path)],
                       capture_output=True, text=True)
        path.unlink()
        print(f"timer: removed launchd agent {LABEL}")
    else:
        print("timer: no launchd agent installed")
    return 0


def _mac_status(data_dir):
    path = _mac_plist()
    loaded = LABEL in subprocess.run(["launchctl", "list"], capture_output=True,
                                     text=True).stdout
    print(f"timer: plist {'present' if path.exists() else 'absent'} at {path}; "
          f"launchd {'loaded' if loaded else 'not loaded'}")
    return 0


# ------------------------------------------------------------------- Linux
def _systemd_dir():
    return Path.home() / ".config" / "systemd" / "user"


def _linux_install(data_dir):
    d = _systemd_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "claude-burndown.service").write_text(
        "[Unit]\nDescription=claude-burndown usage update\n\n"
        "[Service]\nType=oneshot\nExecStart=" + shlex.join(_argv(data_dir)) + "\n",
        encoding="utf-8")
    (d / "claude-burndown.timer").write_text(
        "[Unit]\nDescription=claude-burndown 30-minute update\n\n"
        "[Timer]\nOnBootSec=5min\nOnUnitActiveSec=30min\nPersistent=true\n\n"
        "[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    r = subprocess.run(
        ["systemctl", "--user", "enable", "--now", "claude-burndown.timer"],
        capture_output=True, text=True)
    if r.returncode != 0:
        print("timer: systemctl enable failed:", r.stderr.strip(), file=sys.stderr)
        return 1
    print("timer: installed systemd user timer (every 30 min, Persistent)")
    return 0


def _linux_remove(data_dir):
    subprocess.run(["systemctl", "--user", "disable", "--now",
                    "claude-burndown.timer"], capture_output=True, text=True)
    removed = False
    for name in ("claude-burndown.timer", "claude-burndown.service"):
        p = _systemd_dir() / name
        if p.exists():
            p.unlink()
            removed = True
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    print("timer: removed systemd user timer" if removed
          else "timer: no systemd user timer installed")
    return 0


def _linux_status(data_dir):
    r = subprocess.run(["systemctl", "--user", "is-active",
                        "claude-burndown.timer"], capture_output=True, text=True)
    print(f"timer: systemd user timer is {r.stdout.strip() or 'unknown'}")
    return 0


# ------------------------------------------------------------------- Windows
def _win_install(data_dir):
    tr = subprocess.list2cmdline(_argv(data_dir))
    r = subprocess.run(
        ["schtasks", "/Create", "/SC", "MINUTE", "/MO", "30", "/TN", _TASK,
         "/TR", tr, "/F"], capture_output=True, text=True)
    if r.returncode != 0:
        print("timer: schtasks create failed:", r.stdout.strip(), r.stderr.strip(),
              file=sys.stderr)
        return 1
    # Ensure a missed run fires when the machine next becomes available.
    subprocess.run(["schtasks", "/Change", "/TN", _TASK, "/ENABLE"],
                   capture_output=True, text=True)
    subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable; "
         f"Set-ScheduledTask -TaskName '{_TASK}' -Settings $s"],
        capture_output=True, text=True)
    print(f"timer: installed scheduled task {_TASK} (every 30 min, "
          "StartWhenAvailable)")
    return 0


def _win_remove(data_dir):
    r = subprocess.run(["schtasks", "/Delete", "/TN", _TASK, "/F"],
                       capture_output=True, text=True)
    print(f"timer: removed scheduled task {_TASK}" if r.returncode == 0
          else "timer: no scheduled task installed")
    return 0


def _win_status(data_dir):
    r = subprocess.run(["schtasks", "/Query", "/TN", _TASK],
                       capture_output=True, text=True)
    print(r.stdout.strip() if r.returncode == 0
          else f"timer: scheduled task {_TASK} not found")
    return 0
