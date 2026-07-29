import csv
import datetime
import json
from pathlib import Path

from claude_burndown import scan
from conftest import (UTC, human_rec, iso, now, tool_result_rec, usage_rec,
                      write_jsonl)


def read_csv(path):
    with open(path, encoding="utf-8") as f:
        return list(csv.DictReader(f))


def bucket_ago(hours):
    return (now() - datetime.timedelta(hours=hours)).strftime("%Y-%m-%dT%H")


def test_basic_aggregation(projects_dir, data_dir):
    base = now().replace(minute=0, second=0, microsecond=0)
    t0 = base - datetime.timedelta(hours=2) + datetime.timedelta(minutes=10)
    t1 = base - datetime.timedelta(hours=1) + datetime.timedelta(minutes=5)
    write_jsonl(projects_dir / "session.jsonl", [
        usage_rec(iso(t0), "a1", inp=100, out=50),
        usage_rec(iso(t1), "a2", inp=200, out=70),
        human_rec(iso(t1)),
        tool_result_rec(iso(t1)),
    ])
    write_jsonl(projects_dir / "agent-worker.jsonl", [
        usage_rec(iso(t1), "b1", model="claude-sonnet-4", inp=300, out=10),
    ])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")

    rows = read_csv(out)
    assert len(rows) == 3  # two opus hour buckets + one sonnet bucket
    by_model = {(r["hour_utc"], r["model"]): r for r in rows}
    assert by_model[(t0.strftime("%Y-%m-%dT%H"), "claude-opus-4-1")]["input"] == "100"
    assert any(r["model"] == "claude-sonnet-4" and r["input"] == "300" for r in rows)

    days = read_csv(data_dir / "days_test.csv")
    day = t1.strftime("%Y-%m-%d")
    drow = {r["day_utc"]: r for r in days}[day]
    # one session file, one agent file, one human prompt (tool_result excluded)
    assert drow["sessions"] == "1"
    assert drow["agents"] == "1"
    assert drow["human"] == "1"


def test_watermark_written(projects_dir, data_dir):
    write_jsonl(projects_dir / "s.jsonl", [usage_rec(iso(now()), "x")])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")
    state = json.loads((Path(str(out) + ".state")).read_text())
    assert "last_scan_epoch" in state and state["last_scan_epoch"] > 0


def test_idempotent_merge(projects_dir, data_dir):
    write_jsonl(projects_dir / "s.jsonl", [
        usage_rec(iso(now() - datetime.timedelta(minutes=30)), "x", inp=123)])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")
    first = Path(out).read_text()
    scan.scan(str(projects_dir), str(out), "test")
    assert Path(out).read_text() == first


def test_duplicate_message_id_counted_once(projects_dir, data_dir):
    ts = iso(now() - datetime.timedelta(minutes=10))
    write_jsonl(projects_dir / "s.jsonl", [
        usage_rec(ts, "dup", inp=100),
        usage_rec(ts, "dup", inp=100),
    ])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")
    rows = read_csv(out)
    assert len(rows) == 1
    assert rows[0]["msgs"] == "1"
    assert rows[0]["input"] == "100"


def test_malformed_line_skipped(projects_dir, data_dir):
    ts = iso(now() - datetime.timedelta(minutes=10))
    write_jsonl(projects_dir / "s.jsonl",
                records=[usage_rec(ts, "good", inp=42)],
                raw_lines=['{"usage": this is not valid json'])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")
    rows = read_csv(out)
    assert len(rows) == 1 and rows[0]["input"] == "42"


def test_tool_result_not_counted_as_human(projects_dir, data_dir):
    ts = iso(now() - datetime.timedelta(minutes=10))
    write_jsonl(projects_dir / "s.jsonl", [
        tool_result_rec(ts), tool_result_rec(ts),
        usage_rec(ts, "a1"),
    ])
    out = data_dir / "tokens_test.csv"
    scan.scan(str(projects_dir), str(out), "test")
    days = read_csv(data_dir / "days_test.csv")
    assert days[0]["human"] == "0"


def test_offline_gap_self_healing(projects_dir, data_dir):
    out = data_dir / "tokens_test.csv"
    # Simulate a watermark from 70 h ago; the default 48 h floor would miss a
    # message written 60 h ago, but the widened window must reach it.
    import time
    (Path(str(out) + ".state")).write_text(
        json.dumps({"last_scan_epoch": time.time() - 70 * 3600}))
    old_ts = iso(now() - datetime.timedelta(hours=60))
    write_jsonl(projects_dir / "s.jsonl", [usage_rec(old_ts, "old", inp=555)])
    scan.scan(str(projects_dir), str(out), "test")
    rows = read_csv(out)
    assert any(r["input"] == "555" for r in rows)


def test_retention_trims_old_rows(projects_dir, data_dir):
    out = data_dir / "tokens_test.csv"
    import time
    (Path(str(out) + ".state")).write_text(
        json.dumps({"last_scan_epoch": time.time() - 2 * 3600}))
    # Pre-seed rows: one inside retention but outside the rescan window (kept),
    # one older than the 3-day retention (trimmed).
    keep_row = f"{bucket_ago(60)},claude-opus-4-1,1,10,0,0,0"
    drop_row = f"{bucket_ago(80)},claude-opus-4-1,1,20,0,0,0"
    Path(out).write_text(scan.HEADER + "\n" + keep_row + "\n" + drop_row + "\n")
    scan.scan(str(projects_dir), str(out), "test", retention_days=3.0)
    text = Path(out).read_text()
    assert keep_row in text
    assert drop_row not in text
