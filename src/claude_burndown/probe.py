"""Official plan-% probe against the OAuth usage endpoint, plus the statusline
harvest and one-line status output.

The usage endpoint is the same source the /usage screen renders from. It is
undocumented, so every consumer degrades gracefully: any failure returns a note
string rather than raising, and the access token is never logged or stored.
"""
import csv
import datetime
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import calibrate

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
PROBE_HEADER = ("utc,session_pct,session_reset,week_pct,week_reset,"
                "scoped_pct,scoped_reset,scoped_label,plan")
_COLS = PROBE_HEADER.split(",")


# ---------------------------------------------------------------- credentials
def find_token():
    """Access token from the macOS Keychain, else ~/.claude/.credentials.json."""
    try:
        out = subprocess.run(
            ["security", "find-generic-password", "-s",
             "Claude Code-credentials", "-w"],
            capture_output=True, text=True, timeout=5)
        if out.returncode == 0 and out.stdout.strip():
            tok = json.loads(out.stdout).get("claudeAiOauth", {}).get("accessToken")
            if tok:
                return tok
    except (OSError, ValueError):
        pass
    try:
        cred = Path.home() / ".claude" / ".credentials.json"
        tok = (json.loads(cred.read_text(encoding="utf-8"))
               .get("claudeAiOauth", {}).get("accessToken"))
        if tok:
            return tok
    except (OSError, ValueError):
        pass
    return None


def plan_tier():
    try:
        d = json.loads((Path.home() / ".claude.json").read_text(encoding="utf-8"))
        return d.get("oauthAccount", {}).get("organizationRateLimitTier") or "unknown"
    except (OSError, ValueError):
        return "unknown"


# ---------------------------------------------------------------- fetch, parse
def fetch_usage(token, timeout=10):
    req = urllib.request.Request(USAGE_URL, headers={
        "Authorization": "Bearer " + token,
        "anthropic-beta": "oauth-2025-04-20"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _display_name(limit):
    return (((limit.get("scope") or {}).get("model") or {}).get("display_name") or "")


def parse_usage(d):
    """Map the endpoint response to probe fields. Absent values stay None/empty."""
    session = week = None
    session_reset = week_reset = ""
    scoped = []
    for L in d.get("limits") or []:
        p = L.get("percent")
        if p is None:
            continue
        kind, reset = L.get("kind"), L.get("resets_at") or ""
        if kind == "session" and session is None:
            session, session_reset = round(p), reset
        elif kind == "weekly_all" and week is None:
            week, week_reset = round(p), reset
        elif kind == "weekly_scoped":
            scoped.append(L)

    # Prefer a scoped entry that names its model; otherwise the first scoped one.
    scoped_pct = None
    scoped_reset = scoped_label = ""
    named = [L for L in scoped if _display_name(L)]
    chosen = named[0] if named else (scoped[0] if scoped else None)
    if chosen is not None:
        scoped_pct = round(chosen["percent"])
        scoped_reset = chosen.get("resets_at") or ""
        scoped_label = _display_name(chosen)

    # Fallback: top-level five_hour / seven_day utilization.
    fh, sd = d.get("five_hour"), d.get("seven_day")
    if session is None and isinstance(fh, dict) and fh.get("utilization") is not None:
        session, session_reset = round(fh["utilization"]), fh.get("resets_at") or ""
    if week is None and isinstance(sd, dict) and sd.get("utilization") is not None:
        week, week_reset = round(sd["utilization"]), sd.get("resets_at") or ""

    return {"session_pct": session, "session_reset": session_reset,
            "week_pct": week, "week_reset": week_reset,
            "scoped_pct": scoped_pct, "scoped_reset": scoped_reset,
            "scoped_label": scoped_label}


# -------------------------------------------------------------------- consent
# Reading the OAuth token that Claude Code stores locally is gated on explicit
# consent, persisted in the state directory so it is asked at most once.
CONSENT_PROMPT = (
    "Fetch official usage limits from Anthropic's usage endpoint? This reads the "
    "OAuth token Claude Code stores on this machine, sends one request to "
    "api.anthropic.com, and never stores or logs the token. [y/N] ")


def read_consent(data_dir):
    """True/False once decided, None if never asked."""
    try:
        v = json.loads((Path(data_dir) / "config.json").read_text(
            encoding="utf-8")).get("probe_consent")
    except (OSError, ValueError):
        return None
    return v if isinstance(v, bool) else None


def write_consent(data_dir, value):
    """Persist consent (True/False), or None to clear it. Other keys preserved."""
    path = Path(data_dir) / "config.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(cfg, dict):
            cfg = {}
    except (OSError, ValueError):
        cfg = {}
    if value is None:
        cfg.pop("probe_consent", None)
    else:
        cfg["probe_consent"] = bool(value)
    tmp = str(path) + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=1)
    os.replace(tmp, path)


def ensure_consent(data_dir):
    """Resolve consent before any credential read. Returns (proceed, note).
    Prompts once on a TTY; when undecided and non-interactive, skips with a note."""
    c = read_consent(data_dir)
    if c is not None:
        return c, ""
    if sys.stdin.isatty():
        try:
            answer = input(CONSENT_PROMPT).strip().lower() in ("y", "yes")
        except EOFError:
            answer = False
        write_consent(data_dir, answer)
        return answer, ""
    return False, "run claude-burndown probe to enable official limit tracking"


# ------------------------------------------------------------------- one-shot
def probe_once(data_dir, timeout=10):
    """Fetch and append one probe row. Returns (ok, note). Never raises upward."""
    token = find_token()
    if not token:
        return False, "no Claude Code credentials found; token-burn-only mode"
    try:
        data = fetch_usage(token, timeout)
    except urllib.error.HTTPError as e:
        return False, f"usage endpoint returned HTTP {e.code}"
    except urllib.error.URLError as e:
        return False, f"usage endpoint unreachable ({e.reason})"
    except (TimeoutError, OSError):
        return False, "usage endpoint timed out"
    except ValueError:
        return False, "usage endpoint returned unreadable JSON"

    p = parse_usage(data)
    if p["session_pct"] is None and p["week_pct"] is None:
        return False, "usage response carried no recognizable limits"
    _append_probe(data_dir, p, plan_tier())
    return True, _human(p)


def _row_values(p, plan, now=None):
    def s(v):
        return "" if v is None else str(v)
    utc = now or datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    return [utc, s(p["session_pct"]), p["session_reset"], s(p["week_pct"]),
            p["week_reset"], s(p["scoped_pct"]), p["scoped_reset"],
            p["scoped_label"], plan]


def _append_probe(data_dir, p, plan, now=None):
    path = Path(data_dir) / "usage_pct_log.csv"
    exists = path.exists()
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(_COLS)
        w.writerow(_row_values(p, plan, now))


def _human(p):
    parts = []
    if p["session_pct"] is not None:
        parts.append(f"session {p['session_pct']}%")
    if p["week_pct"] is not None:
        parts.append(f"week {p['week_pct']}%")
    if p["scoped_pct"] is not None:
        label = p["scoped_label"] or "scoped"
        parts.append(f"{label} {p['scoped_pct']}%")
    return "  ".join(parts) if parts else "no percentages returned"


# ----------------------------------------------------------------- statusline
def run_statusline(data_dir):
    """Fast path: optional harvest from the statusline payload, then one line
    built from cached state only. Must never crash (output is user-visible)."""
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    try:
        _maybe_harvest(data_dir, payload)
    except Exception:
        pass  # harvest is best-effort; a bad payload must not stop the line
    try:
        line = _status_line(data_dir, payload)
    except Exception:
        line = _model_name(payload)
    print(line or _model_name(payload))


def _maybe_harvest(data_dir, payload):
    # Statusline feed: rate_limits.{five_hour,seven_day}, each with a
    # used_percentage and a Unix-epoch-seconds resets_at. Windows are
    # independently optional (the feed is present only for Pro/Max, and only
    # after the first API response), so absence is normal, not an error.
    rl = payload.get("rate_limits")
    if not isinstance(rl, dict):
        return
    session_pct, session_reset = _window(rl.get("five_hour"))
    week_pct, week_reset = _window(rl.get("seven_day"))
    if session_pct is None and week_pct is None:
        return  # nothing to harvest
    if _last_probe_age(data_dir) is not None and _last_probe_age(data_dir) < 300:
        return  # throttle: a fresh row already exists
    p = {"session_pct": session_pct, "session_reset": session_reset,
         "week_pct": week_pct, "week_reset": week_reset,
         "scoped_pct": None, "scoped_reset": "", "scoped_label": ""}
    _append_probe(data_dir, p, plan_tier())


def _window(obj):
    """(int pct, ISO reset) for a statusline rate-limit window, or (None, '')."""
    if not isinstance(obj, dict):
        return None, ""
    pct = obj.get("used_percentage")
    if pct is None:
        pct = obj.get("utilization")  # older field name, accepted defensively
    if pct is None:
        return None, ""
    return round(pct), _epoch_to_iso(obj.get("resets_at"))


def _epoch_to_iso(value):
    """Unix epoch seconds to ISO8601 Z; empty string if absent or unparseable."""
    if value is None or value == "":
        return ""
    try:
        return datetime.datetime.fromtimestamp(
            float(value), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (ValueError, OSError, OverflowError):
        return ""


def _status_line(data_dir, payload):
    last = _last_probe_row(data_dir)
    parts = []
    if last:
        if last.get("week_pct"):
            parts.append(f"wk {last['week_pct']}%")
        if last.get("session_pct"):
            parts.append(f"5h {last['session_pct']}%")
    today = _today_cost(data_dir)
    if today is not None:
        parts.append(f"${today:,.2f} today")
    if not parts:
        return _model_name(payload)
    return "  ·  ".join(parts)


def _model_name(payload):
    m = payload.get("model")
    if isinstance(m, dict):
        return m.get("display_name") or m.get("id") or "claude-burndown"
    return "claude-burndown"


def _last_probe_row(data_dir):
    path = Path(data_dir) / "usage_pct_log.csv"
    try:
        rows = list(csv.DictReader(path.open(encoding="utf-8")))
    except OSError:
        return None
    for r in reversed(rows):
        if r.get("week_pct") and r["week_pct"] != "ERROR":
            return r
    return None


def _last_probe_age(data_dir):
    r = _last_probe_row(data_dir)
    if not r:
        return None
    try:
        t = datetime.datetime.strptime(r["utc"], "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.timezone.utc)
        return (datetime.datetime.now(datetime.timezone.utc) - t).total_seconds()
    except (ValueError, KeyError):
        return None


def _today_cost(data_dir):
    """API-equiv dollars burned today (UTC) across every machine CSV. None if no
    token data is present."""
    today = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    total, seen = 0.0, False
    dd = Path(data_dir)
    try:
        names = [n for n in os.listdir(dd)
                 if n.startswith("tokens_") and n.endswith(".csv")]
    except OSError:
        return None
    compiled = calibrate.compile_prices(calibrate.load_prices(dd))
    for name in names:
        try:
            for r in csv.DictReader((dd / name).open(encoding="utf-8")):
                if not r.get("hour_utc", "").startswith(today):
                    continue
                seen = True
                try:
                    total += calibrate.row_cost(
                        compiled, r["model"], int(r["input"]),
                        int(r["cache_create"]), int(r["cache_read"]),
                        int(r["output"]))
                except (KeyError, ValueError):
                    continue
        except OSError:
            continue
    return total if seen else None
