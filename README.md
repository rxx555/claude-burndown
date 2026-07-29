# claude-burndown

A local dashboard for Claude Code subscription usage. It reads the transcripts
Claude Code already keeps on your machine, samples the official usage limits, and
renders a single HTML file: how much you've burned, what your weekly pool is
actually worth in API dollars, and whether you'll hit the cap before it resets.

![dashboard](docs/dashboard.png)

I built this because the weekly limits turned "can I keep working?" into a
guessing game. `/usage` tells you 75%, but not whether 75% on a Wednesday means
you're fine or rationing by Friday. Token counters like ccusage tell you what you
spent, but not what the pool holds. This tool closes that loop:

- **Pool calibration.** Anthropic reports percentages, never pool sizes. But if
  you know you burned $412 of API-equivalent tokens while the meter moved 26%,
  the pool's dollar value falls out of a regression. claude-burndown fits that
  from your own history, with a confidence interval, and refuses to print dollar
  figures until the fit is real.
- **Projection to reset.** Burn isn't linear, you sleep. The forecast weights
  each remaining hour by your own hour-of-day burn pattern, then calls it:
  survives to reset, or runs out Thursday 14:00.
- **The rest of the dashboard**: week-over-week pacing aligned to your reset,
  hour-by-weekday burn rhythm, cache-hit savings, cost per message and per
  session, exact per-model token accounting from the transcripts.

![pool burn and projection](docs/charts.png)
![pacing and rhythm](docs/rhythm.png)

Everything runs locally. The only network call is to Anthropic's own usage
endpoint, using the OAuth token Claude Code already stores on your machine, and
only after you've said yes: it's an explicit consent question during setup, off
until answered, and `probe.py` is short enough to read before deciding. The
token is never stored or logged. No telemetry, nothing uploaded, and the
scanner reads message *metadata* (token counts, timestamps, model), not your
prompts. The status line integration needs no credentials at all; it reads the
limits Claude Code itself reports.

## Install

Two commands (Python 3.9+, no dependencies):

```
pipx install git+https://github.com/rxx555/claude-burndown
claude-burndown setup
```

`uv tool install git+https://github.com/rxx555/claude-burndown` and plain pip
work too (not on PyPI yet, hence the git URL). If you don't have pipx:
`brew install pipx` on macOS, `python3 -m pip install --user pipx` elsewhere.

Answering Enter to every setup question gives you a sensible default install;
everything it changes is backed up and reversible with
`claude-burndown setup --uninstall`.

Prefer not to touch a terminal beyond Claude Code? Paste this into Claude Code
and let it do the whole thing:

```
Install the claude-burndown CLI from https://github.com/rxx555/claude-burndown
(pipx or uv tool install, whatever this machine has), then run
"claude-burndown setup" and walk me through its questions.
```

`setup` runs the first scan, builds the dashboard, and offers three optional
integrations, each reversible with `setup --uninstall`:

1. **Statusline**: Claude Code feeds official session/weekly percentages to
   statusline commands while you work. Wiring this in gives you dense limit
   history with zero background processes, plus a usage line in your editor.
2. **SessionEnd hook**: refreshes the data whenever a Claude Code session ends.
3. **A 30-minute timer** (launchd/systemd/Task Scheduler), if you want refreshes
   even while Claude Code is closed. Most people don't need it: usage only
   accrues while you're working, and the hook and statusline cover that. Timers
   catch up after sleep rather than skipping, so laptops are fine.

After that, `claude-burndown` opens the current dashboard any time. It settles
into shape over the first days as limit samples accumulate; the pool fit
typically needs a week or two of normal use before it converges.

## Commands

```
claude-burndown            refresh and open (first ever run: walks you through setup)
claude-burndown update     refresh only (--no-probe, --full, --quiet)
claude-burndown probe      one limit sample, printed
claude-burndown serve      serve on localhost with a working refresh button
claude-burndown timer      install / remove / status
claude-burndown path       print the data directory
```

Data lives in `~/.claude-burndown/` as plain CSVs. Point `--data-dir` (or
`CLAUDE_BURNDOWN_DIR`) at a synced folder and several machines merge into one
dashboard; each machine scans itself, the files don't collide.

## Notes and limitations

- Claude Code deletes transcripts after 30 days by default (`cleanupPeriodDays`
  in settings.json). claude-burndown keeps its own rolling history (90 days) so
  it survives that, but only for periods where it ran at least once. Run `setup`
  early; history before your first scan of an expired transcript is gone.
- Pool dollar values are mix-dependent: the meter charges different models at
  different rates, so "the week is worth $1,600" is only exact for a token mix
  like the one that calibrated it. The dashboard says so on the tile.
- Usage from claude.ai chat and mobile draws the same pools but leaves no
  transcripts here, so burn figures are a floor, and the calibration treats
  heavy chat weeks as noise.
- The usage endpoint is undocumented and could change shape any day. Everything
  degrades to token-only mode if it does; TODO(rxx555): swap to an official API
  the moment one exists.
- Prices for the calibration come from the public API price list, pinned in
  `calibrate.py`. When Anthropic ships or reprices models, drop a `prices.json`
  in the data directory (same `[pattern, in, out]` shape) and it overrides the
  built-ins; the dashboard warns you when it meets a model it can't price.
  PRs updating the defaults welcome too.

If you want raw token reports in the terminal, use
[ccusage](https://github.com/ryoppippi/ccusage); it's excellent and this tool
deliberately doesn't compete with it. Live terminal monitoring is
[Claude-Code-Usage-Monitor](https://github.com/Maciek-roboblog/Claude-Code-Usage-Monitor)'s
lane. claude-burndown exists for the questions neither answers: what the pool is
worth, and when it runs out.

MIT license.
