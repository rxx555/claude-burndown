import datetime
import json

from claude_runway import calibrate


def _seed(data_dir, pool=1600.0, hours=45):
    """Synthetic week where pct = (100/pool) * dollars exactly, so the fit must
    recover `pool`. Each hour burns a fixed $40 of opus input."""
    base = datetime.datetime(2026, 6, 1, 0, 0, 0)
    dollars_per_hour = 40.0
    inp = int(dollars_per_hour * 1e6 / 5)  # opus input rate is $5/Mtok
    k = 100.0 / pool

    tok = ["hour_utc,model,msgs,input,cache_create,cache_read,output"]
    probe = ["utc,session_pct,session_reset,week_pct,week_reset,"
             "scoped_pct,scoped_reset,scoped_label,plan"]
    for n in range(hours):
        t = base + datetime.timedelta(hours=n)
        tok.append(f"{t.strftime('%Y-%m-%dT%H')},claude-opus-4-1,1,{inp},0,0,0")
        burn = dollars_per_hour * n           # dollars spent before hour n
        pct = round(k * burn)
        probe.append(f"{t.strftime('%Y-%m-%dT%H:%M:%SZ')},,,{pct},,,,,max")
    (data_dir / "tokens_m.csv").write_text("\n".join(tok) + "\n")
    (data_dir / "usage_pct_log.csv").write_text("\n".join(probe) + "\n")


def test_recovers_known_pool(data_dir):
    _seed(data_dir, pool=1600.0)
    note = calibrate.calibrate(data_dir)
    out = json.loads((data_dir / "pool_calib.json").read_text())
    assert out["ok"] is True
    assert abs(out["week"]["pool_usd"] - 1600.0) < 80.0  # within 5%
    assert out["week"]["n_windows"] == 1
    assert out["week"]["n_points"] >= 10
    assert out["week"]["ci_lo"] <= out["week"]["pool_usd"] <= out["week"]["ci_hi"]
    assert out["scoped"] is None  # no scoped_label seen
    assert "week pool" in note


def test_too_few_observations(data_dir):
    _seed(data_dir, hours=10)
    calibrate.calibrate(data_dir)
    out = json.loads((data_dir / "pool_calib.json").read_text())
    assert out["ok"] is False
    assert "too few" in out["reason"]


def test_history_appended(data_dir):
    import csv
    _seed(data_dir, pool=1600.0)
    calibrate.calibrate(data_dir)
    calibrate.calibrate(data_dir)
    with (data_dir / "calib_history.csv").open() as f:
        rows = list(csv.reader(f))
    assert rows[0] == ["utc", "week_pool", "scoped_pool", "n_points", "mix_json"]
    assert len(rows) == 3  # header + two runs
    assert json.loads(rows[-1][4])["opus"] == 1.0  # mix is entirely opus here


def test_prices_json_default(data_dir):
    pj = calibrate.prices_json(data_dir)
    assert pj[0] == ["fable|mythos", 10, 50]
    assert ["opus", 5, 25] in pj


def test_prices_override_prepended_and_precedence(data_dir):
    (data_dir / "prices.json").write_text(
        json.dumps([["opus", 99, 99], ["glm", 2, 8]]))
    merged = calibrate.load_prices(data_dir)
    assert merged[0] == ["opus", 99.0, 99.0]  # override prepended -> first match wins
    compiled = calibrate.compile_prices(merged)
    assert calibrate.price(compiled, "claude-opus-4-1") == (99.0, 99.0)
    assert calibrate.price(compiled, "glm-4.6") == (2.0, 8.0)


def test_prices_invalid_override_ignored(data_dir, capsys):
    (data_dir / "prices.json").write_text("{ not valid json")
    merged = calibrate.load_prices(data_dir)
    assert merged[0] == ["fable|mythos", 10, 50]  # fell back to built-in table
    assert "invalid" in capsys.readouterr().err


def test_classify_plan_table():
    assert calibrate.classify_plan("default_claude_max_20x") == ("Max 20x", 200)
    assert calibrate.classify_plan("something_max_5x") == ("Max 5x", 100)
    assert calibrate.classify_plan("claude_pro") == ("Pro", 20)
    assert calibrate.classify_plan("team_seat") == ("Team", None)
    assert calibrate.classify_plan("enterprise_x") == ("Enterprise", None)
    assert calibrate.classify_plan("free") == ("Free", None)


def test_classify_plan_unknown_prettified():
    label, monthly = calibrate.classify_plan("weird_custom_tier")
    assert monthly is None
    assert label == "Weird custom tier"  # underscores to spaces, not shouted


def test_classify_plan_config_override(data_dir):
    (data_dir / "config.json").write_text('{"plan_monthly_usd": 350}')
    # override supplies a price for a normally-unknown tier
    assert calibrate.classify_plan("team_seat", data_dir) == ("Team", 350)
    # and wins even over a known list price
    assert calibrate.classify_plan("default_claude_max_20x", data_dir) == ("Max 20x", 350)


def test_classify_plan_bad_override_ignored(data_dir):
    (data_dir / "config.json").write_text('{"plan_monthly_usd": "not a number"}')
    assert calibrate.classify_plan("default_claude_max_20x", data_dir) == ("Max 20x", 200)


def test_unmatched_models(data_dir):
    compiled = calibrate.compile_prices(calibrate.load_prices(data_dir))
    assert calibrate.unmatched_models(
        compiled, ["claude-opus-4-1", "glm-4.6", "kimi-k2"]) == ["glm-4.6", "kimi-k2"]
