"""Shared fixtures and synthetic-transcript helpers. No real data is ever read."""
import datetime
import json
from pathlib import Path

import pytest

UTC = datetime.timezone.utc


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def now():
    return datetime.datetime.now(UTC)


def usage_rec(ts, mid, model="claude-opus-4-1", inp=100, cc=10, cr=5, out=50,
              type_="assistant"):
    return {"type": type_, "timestamp": ts,
            "message": {"id": mid, "model": model,
                        "usage": {"input_tokens": inp,
                                  "cache_creation_input_tokens": cc,
                                  "cache_read_input_tokens": cr,
                                  "output_tokens": out}}}


def human_rec(ts, content="hello there"):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user", "content": content}}


def tool_result_rec(ts):
    return {"type": "user", "timestamp": ts,
            "message": {"role": "user",
                        "content": [{"type": "tool_result", "content": "ok"}]}}


def write_jsonl(path, records=(), raw_lines=()):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r) + "\n")
        for line in raw_lines:
            f.write(line + "\n")


@pytest.fixture
def projects_dir(tmp_path):
    d = tmp_path / "projects" / "some-project"
    d.mkdir(parents=True)
    return d


@pytest.fixture
def data_dir(tmp_path):
    d = tmp_path / "state"
    d.mkdir()
    return d


@pytest.fixture
def stub_template():
    return Path(__file__).with_name("stub_template.html")
