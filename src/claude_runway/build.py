"""Render dashboard.html from template.html plus the state-directory CSV/JSON.

The template carries placeholder markers; this fills them with the collected data
and writes the result atomically. It tolerates a missing or not-yet-genericized
template: if the file is absent it reports and stops; if a marker is missing it
warns for that marker and continues, so a partial template still produces output.
"""
import csv
import datetime
import io
import json
import os
import sys
from pathlib import Path

from . import calibrate

TOKENS_HEADER = "hour_utc"
DAYS_HEADER = "day_utc"


def build(data_dir, template_path=None, note="", quiet=False):
    """Fill the template and write <data_dir>/dashboard.html. Returns True on
    success, False if the template file is absent."""
    data_dir = Path(data_dir)
    if template_path is None:
        template_path = Path(__file__).with_name("template.html")
    template_path = Path(template_path)

    html = _read(template_path)
    if html is None:
        print(f"build: template not found at {template_path}; dashboard not rendered",
              file=sys.stderr)
        return False

    machines = sorted(p.name[len("tokens_"):-len(".csv")]
                      for p in data_dir.glob("tokens_*.csv"))

    tok_lines, day_lines = [], []
    for machine in machines:
        for line in _body(data_dir / f"tokens_{machine}.csv", TOKENS_HEADER):
            tok_lines.append(machine + "," + line)
        for line in _body(data_dir / f"days_{machine}.csv", DAYS_HEADER):
            day_lines.append(machine + "," + line)
    tok_lines.sort(key=lambda l: l.split(",")[1])
    day_lines.sort(key=lambda l: l.split(",")[1])

    probe_csv = _read(data_dir / "usage_pct_log.csv") or ""
    plan, scoped_label = _probe_meta(probe_csv)

    calib = _read(data_dir / "pool_calib.json")
    if calib is None:
        calib = '{"ok": false, "reason": "not fitted yet"}'
    else:
        try:
            json.loads(calib)
        except ValueError:
            calib = '{"ok": false, "reason": "pool_calib.json unreadable"}'

    prices = calibrate.load_prices(data_dir)
    note = _unknown_note(prices, tok_lines, data_dir, note)

    plan_label, plan_monthly = calibrate.classify_plan(plan, data_dir)
    plan_json = json.dumps({"tier": plan, "label": plan_label,
                            "monthly_usd": plan_monthly})

    subs = [
        ('"__CSV_JSON__"', json.dumps(probe_csv)),
        ('"__TOKENS_JSON__"', json.dumps("\n".join(tok_lines))),
        ('"__DAYS_JSON__"', json.dumps("\n".join(day_lines))),
        ('"__CALIB_JSON__"', calib),
        ('"__MACHINES_JSON__"', json.dumps(machines)),
        ('"__PRICES_JSON__"', json.dumps(prices)),
        ('"__SCOPED_LABEL_JSON__"', json.dumps(scoped_label) if scoped_label else "null"),
        ('"__PLAN_JSON__"', plan_json),
        ("__PLAN_TIER__", plan),
        ("__GENERATED_UTC__", datetime.datetime.now(datetime.timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")),
        ("__SYNC_NOTE__", note.replace('"', "'")),
    ]
    for marker, value in subs:
        if marker not in html:
            print(f"build: marker {marker} not present in template; skipping",
                  file=sys.stderr)
            continue
        html = html.replace(marker, value)

    out = data_dir / "dashboard.html"
    tmp = str(out) + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(html)
    os.replace(tmp, out)
    if not quiet:
        print(f"build: wrote {out} ({len(tok_lines)} token rows, "
              f"{len(machines)} machine(s), plan={plan})")
    return True


def _unknown_note(prices, tok_lines, data_dir, note):
    """Append a one-line banner listing model ids that match no price pattern (so
    they fall back to default rates), pointing at the override file."""
    models = {l.split(",")[2] for l in tok_lines if len(l.split(",")) > 2}
    unknown = calibrate.unmatched_models(calibrate.compile_prices(prices), models)
    if not unknown:
        return note
    shown = ", ".join(unknown[:3])
    extra = f" (+{len(unknown) - 3} more)" if len(unknown) > 3 else ""
    frag = (f"unknown model(s) priced at fallback rates: {shown}{extra}; "
            f"add entries to {data_dir / 'prices.json'}")
    return (note + " | " + frag) if note else frag


def _read(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _body(path, header_prefix):
    text = _read(path)
    if not text:
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(header_prefix):
            continue
        yield line


def _probe_meta(text):
    """Most recent non-empty plan tier and scoped_label from the probe CSV."""
    plan, label = "unknown", ""
    if not text:
        return plan, label
    rdr = csv.reader(io.StringIO(text))
    header = None
    for row in rdr:
        if not row:
            continue
        if row[0] == "utc":
            header = row
            continue
        if header is None:
            continue
        d = dict(zip(header, row))
        if d.get("plan", "").strip():
            plan = d["plan"].strip()
        if d.get("scoped_label", "").strip():
            label = d["scoped_label"].strip()
    return plan, label
