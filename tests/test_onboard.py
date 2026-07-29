import json

from claude_burndown import onboard


def test_apply_statusline_on_empty():
    new, changed, msg = onboard.apply_statusline({})
    assert changed is True
    assert new["statusLine"] == {"type": "command",
                                 "command": "claude-burndown statusline"}


def test_apply_statusline_never_clobbers():
    existing = {"statusLine": {"type": "command", "command": "my-own-thing"}}
    new, changed, msg = onboard.apply_statusline(existing)
    assert changed is False
    assert new["statusLine"]["command"] == "my-own-thing"
    assert "wrapper" in msg.lower()


def test_session_end_hook_add_and_idempotent():
    s1, changed1, _ = onboard.apply_session_end_hook({"otherKey": 1})
    assert changed1 is True
    assert s1["otherKey"] == 1  # unknown keys preserved
    cmds = [h["command"] for g in s1["hooks"]["SessionEnd"] for h in g["hooks"]]
    assert "claude-burndown update --no-open --quiet" in cmds
    s2, changed2, _ = onboard.apply_session_end_hook(s1)
    assert changed2 is False  # not added twice


def test_session_end_hook_preserves_existing_hooks():
    existing = {"hooks": {"SessionEnd": [
        {"hooks": [{"type": "command", "command": "keep-me"}]}]}}
    s, changed, _ = onboard.apply_session_end_hook(existing)
    cmds = [h["command"] for g in s["hooks"]["SessionEnd"] for h in g["hooks"]]
    assert "keep-me" in cmds and len(cmds) == 2


def test_remove_hook_and_statusline_only_ours():
    s = {"statusLine": {"type": "command", "command": "claude-burndown statusline"},
         "hooks": {"SessionEnd": [
             {"hooks": [{"type": "command", "command": "keep-me"},
                        {"type": "command",
                         "command": "claude-burndown update --no-open --quiet"}]}]}}
    s, _, _ = onboard.remove_statusline(s)
    s, _, _ = onboard.remove_session_end_hook(s)
    assert "statusLine" not in s
    cmds = [h["command"] for g in s["hooks"]["SessionEnd"] for h in g["hooks"]]
    assert cmds == ["keep-me"]  # foreign hook survived


def test_write_settings_backs_up_and_preserves(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"model": "opusish", "statusLine": None}))
    new, _, _ = onboard.apply_statusline(onboard.read_settings(path))
    bak = onboard.write_settings(path, new)
    assert bak is not None and bak.exists()
    written = json.loads(path.read_text())
    assert written["model"] == "opusish"  # unknown key preserved
    assert written["statusLine"]["command"] == "claude-burndown statusline"
    assert json.loads(bak.read_text())["statusLine"] is None  # backup is pre-edit


def test_run_setup_yes_wires_everything(tmp_path, monkeypatch):
    monkeypatch.setattr(onboard.Path, "home", classmethod(lambda cls: tmp_path))
    installs = []
    monkeypatch.setattr(onboard.timer, "run",
                        lambda action, dd: installs.append(action) or 0)
    ran = []
    onboard.run_setup(tmp_path, lambda: ran.append(True), assume_yes=True)
    assert ran  # first update ran
    assert installs == ["install"]
    assert onboard.probe.read_consent(tmp_path) is True  # consent step accepted
    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    assert settings["statusLine"]["command"] == "claude-burndown statusline"
    assert settings["hooks"]["SessionEnd"]
