"""Transcript scanner with a self-healing watermark merge.

Reads Claude Code transcript JSONLs, aggregates exact per-message token usage
per (hour, model), and merges the result into a rolling per-machine CSV. The
merge rescans a trailing window and replaces every CSV row whose hour bucket
falls inside it, so repeated runs are idempotent.

The window is self-healing. A fixed look-back silently loses data: if a machine
is offline for longer than the window, the hours in the gap get scanned by no
run at all, and the merge keeps whatever the CSV already held for them (which is
nothing). So a watermark is persisted and every run scans back to the last
successful run, capped at the retention window.
"""
import json
import os
import time

HEADER = "hour_utc,model,msgs,input,cache_create,cache_read,output"
DAYS_HEADER = "day_utc,sessions,agents,human"


def scan(projects_dir, out_csv, machine, since_hours=48.0, retention_days=90.0,
         full=False):
    """Scan transcripts under projects_dir and merge into out_csv.

    Also writes a day-level activity CSV alongside (tokens_X.csv -> days_X.csv)
    and a watermark file (out_csv + '.state'). Returns a one-line summary.
    """
    state_path = out_csv + ".state"

    # Scan window: at least --since-hours, but always far enough back to cover
    # every hour since the last successful scan, so an offline stretch cannot
    # leave a hole that no run ever visits. Capped at the retention window.
    window_h = retention_days * 24 if full else since_hours
    if not full:
        try:
            with open(state_path, encoding="utf-8") as f:
                last_scan = json.load(f).get("last_scan_epoch")
            if last_scan:
                window_h = max(window_h, (time.time() - float(last_scan)) / 3600 + 1)
        except (OSError, ValueError, TypeError):
            window_h = retention_days * 24  # no watermark: assume the worst, rescan all

    scan_started = time.time()
    window_h = min(window_h, retention_days * 24)
    cutoff_epoch = time.time() - window_h * 3600
    cutoff_bucket = time.strftime("%Y-%m-%dT%H", time.gmtime(cutoff_epoch))
    keep_bucket = time.strftime("%Y-%m-%dT%H",
                                time.gmtime(time.time() - retention_days * 86400))

    agg = {}
    seen = set()
    day_sessions = {}   # day -> set of session transcript paths
    day_agents = {}     # day -> set of agent-*.jsonl (subagent) paths
    day_human = {}      # day -> count of human prompts (user text, not tool results)
    for dirpath, _, files in os.walk(projects_dir):
        for fn in files:
            if not fn.endswith(".jsonl"):
                continue
            is_agent = fn.startswith("agent-")
            path = os.path.join(dirpath, fn)
            try:
                if os.path.getmtime(path) < cutoff_epoch:
                    continue
                with open(path, encoding="utf-8", errors="replace") as f:
                    for line in f:
                        has_usage = '"usage"' in line
                        is_user = '"type":"user"' in line or '"type": "user"' in line
                        if not has_usage and not is_user:
                            continue
                        try:
                            rec = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        ts = rec.get("timestamp", "")
                        if not ts:
                            continue
                        try:
                            epoch = time.mktime(
                                time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")) - time.timezone
                        except ValueError:
                            continue
                        if epoch < cutoff_epoch:
                            continue
                        msg = rec.get("message") or {}
                        # Human prompt = main-session user message whose content is
                        # text or image, not a tool_result (those are role "user"
                        # too but machine-generated).
                        if is_user and not is_agent and rec.get("type") == "user":
                            content = msg.get("content")
                            if isinstance(content, str) or (
                                    isinstance(content, list) and not any(
                                        isinstance(b, dict) and b.get("type") == "tool_result"
                                        for b in content)):
                                day_human[ts[:10]] = day_human.get(ts[:10], 0) + 1
                        usage = msg.get("usage")
                        if not usage:
                            continue
                        mid = msg.get("id")
                        if mid:
                            if mid in seen:
                                continue
                            seen.add(mid)
                        key = (ts[:13], msg.get("model", "unknown"))
                        a = agg.setdefault(key, [0, 0, 0, 0, 0])
                        a[0] += 1
                        a[1] += usage.get("input_tokens", 0) or 0
                        a[2] += usage.get("cache_creation_input_tokens", 0) or 0
                        a[3] += usage.get("cache_read_input_tokens", 0) or 0
                        a[4] += usage.get("output_tokens", 0) or 0
                        day = ts[:10]
                        (day_agents if is_agent else day_sessions).setdefault(
                            day, set()).add(path)
            except OSError:
                continue

    # Merge into rolling CSV: keep rows outside the rescanned window and inside
    # retention, then add the freshly aggregated buckets.
    kept = []
    if os.path.exists(out_csv):
        with open(out_csv, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("hour_utc"):
                    continue
                hour = line.split(",", 1)[0]
                if cutoff_bucket > hour >= keep_bucket:
                    kept.append(line)
    for (hour, model), (m, i, cc, cr, o) in agg.items():
        if hour >= cutoff_bucket:
            kept.append(f"{hour},{model},{m},{i},{cc},{cr},{o}")
    kept.sort()
    _atomic_write(out_csv, HEADER, kept)

    # Day-level activity CSV. Only replace days FULLY covered by the scan window
    # (the first partial day keeps its old row).
    base = os.path.basename(out_csv)
    days_out = os.path.join(
        os.path.dirname(out_csv) or ".",
        base.replace("tokens_", "days_") if "tokens_" in base else base + ".days.csv")
    full_day_cutoff = time.strftime("%Y-%m-%d", time.gmtime(cutoff_epoch + 86399))
    keep_day = time.strftime("%Y-%m-%d",
                             time.gmtime(time.time() - retention_days * 86400))
    dkept = []
    if os.path.exists(days_out):
        with open(days_out, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("day_utc"):
                    continue
                day = line.split(",", 1)[0]
                if full_day_cutoff > day >= keep_day:
                    dkept.append(line)
    for day in sorted(set(day_sessions) | set(day_agents) | set(day_human)):
        if day >= full_day_cutoff:
            dkept.append(f"{day},{len(day_sessions.get(day, ()))},"
                         f"{len(day_agents.get(day, ()))},{day_human.get(day, 0)}")
    dkept.sort()
    _atomic_write(days_out, DAYS_HEADER, dkept)

    # Watermark last, and only now: if anything above threw, the next run must
    # not believe this window was covered. Stamped with the scan START, so
    # messages written while the scan was in flight fall in the next window.
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump({"last_scan_epoch": scan_started,
                   "last_scan_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                   time.gmtime(scan_started)),
                   "window_hours": round(window_h, 1)}, f)

    return (f"{machine}: {len(agg)} fresh buckets, {len(kept)} rows -> {out_csv}; "
            f"{len(dkept)} day rows (window {window_h:.0f} h)")


def _atomic_write(path, header, lines):
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(header + "\n")
        f.write("\n".join(lines) + ("\n" if lines else ""))
    os.replace(tmp, path)
