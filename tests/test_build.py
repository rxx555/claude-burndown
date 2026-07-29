import json

from claude_runway import build


def _seed(data_dir):
    (data_dir / "tokens_m1.csv").write_text(
        "hour_utc,model,msgs,input,cache_create,cache_read,output\n"
        "2026-07-20T10,claude-opus-4-1,1,100,0,0,50\n")
    (data_dir / "days_m1.csv").write_text(
        "day_utc,sessions,agents,human\n2026-07-20,1,0,2\n")
    (data_dir / "usage_pct_log.csv").write_text(
        "utc,session_pct,session_reset,week_pct,week_reset,"
        "scoped_pct,scoped_reset,scoped_label,plan\n"
        "2026-07-20T10:00:00Z,12,,43,,30,,Opus,max_20x\n")
    (data_dir / "pool_calib.json").write_text(
        json.dumps({"ok": True, "week": {"pool_usd": 1600.0}}))


def test_all_markers_injected(data_dir, stub_template):
    _seed(data_dir)
    assert build.build(data_dir, template_path=stub_template, quiet=True) is True
    html = (data_dir / "dashboard.html").read_text()

    for marker in ('"__CSV_JSON__"', '"__TOKENS_JSON__"', '"__DAYS_JSON__"',
                   '"__CALIB_JSON__"', '"__MACHINES_JSON__"', '"__PRICES_JSON__"',
                   '"__SCOPED_LABEL_JSON__"', '"__PLAN_JSON__"', "__PLAN_TIER__",
                   "__GENERATED_UTC__", "__SYNC_NOTE__"):
        assert marker not in html, f"{marker} left unreplaced"

    assert '["m1"]' in html                      # machines array
    assert '["fable|mythos", 10, 50]' in html    # prices injected
    assert '"Opus"' in html                       # scoped label
    assert ">max_20x<" in html                    # plan tier
    assert "claude-opus-4-1,1,100,0,0,50" in html  # tokens line with machine col


def test_missing_template_returns_false(data_dir, tmp_path):
    _seed(data_dir)
    assert build.build(data_dir, template_path=tmp_path / "nope.html") is False
    assert not (data_dir / "dashboard.html").exists()


def test_missing_marker_warns_but_continues(data_dir, tmp_path, capsys):
    _seed(data_dir)
    partial = tmp_path / "partial.html"
    partial.write_text('<div>__PLAN_TIER__</div><script>x="__CSV_JSON__";</script>')
    assert build.build(data_dir, template_path=partial, quiet=True) is True
    err = capsys.readouterr().err
    assert "__MACHINES_JSON__" in err  # a missing marker was reported
    html = (data_dir / "dashboard.html").read_text()
    assert "__PLAN_TIER__" not in html  # the present markers were still filled


def test_plan_json_injected(data_dir, stub_template):
    _seed(data_dir)  # probe log carries plan max_20x
    build.build(data_dir, template_path=stub_template, quiet=True)
    html = (data_dir / "dashboard.html").read_text()
    assert '"tier": "max_20x"' in html
    assert '"label": "Max 20x"' in html
    assert '"monthly_usd": 200' in html


def test_plan_json_null_price_hides_price(data_dir, stub_template):
    _seed(data_dir)
    (data_dir / "usage_pct_log.csv").write_text(
        "utc,session_pct,session_reset,week_pct,week_reset,"
        "scoped_pct,scoped_reset,scoped_label,plan\n"
        "2026-07-20T10:00:00Z,12,,43,,,,,team_seat\n")
    build.build(data_dir, template_path=stub_template, quiet=True)
    html = (data_dir / "dashboard.html").read_text()
    assert '"label": "Team"' in html
    assert '"monthly_usd": null' in html  # no fabricated dollar figure


def test_unknown_model_note_in_html(data_dir, stub_template):
    _seed(data_dir)  # tokens_m1 has claude-opus (matched)
    (data_dir / "tokens_m2.csv").write_text(
        "hour_utc,model,msgs,input,cache_create,cache_read,output\n"
        "2026-07-20T11,glm-4.6,1,100,0,0,50\n")
    build.build(data_dir, template_path=stub_template, quiet=True)
    html = (data_dir / "dashboard.html").read_text()
    assert "unknown model(s) priced at fallback rates: glm-4.6" in html
    assert "prices.json" in html


def test_no_unknown_note_when_all_matched(data_dir, stub_template):
    _seed(data_dir)  # only claude-opus rows, all matched
    build.build(data_dir, template_path=stub_template, quiet=True)
    html = (data_dir / "dashboard.html").read_text()
    assert "unknown model" not in html


def test_scoped_label_null_when_absent(data_dir, stub_template):
    _seed(data_dir)
    # rewrite probe log with no scoped label
    (data_dir / "usage_pct_log.csv").write_text(
        "utc,session_pct,session_reset,week_pct,week_reset,"
        "scoped_pct,scoped_reset,scoped_label,plan\n"
        "2026-07-20T10:00:00Z,12,,43,,,,,max\n")
    build.build(data_dir, template_path=stub_template, quiet=True)
    html = (data_dir / "dashboard.html").read_text()
    assert "const SCOPED_LABEL = null;" in html
