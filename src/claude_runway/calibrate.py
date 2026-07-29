"""Fit the plan's pool size in dollars from measured data.

To turn "73% of the weekly pool" into a dollar figure the dashboard needs to know
what 100% of the pool is worth. The meter is, to a good approximation, linear in
cache-adjusted API list value, so

        pct_consumed = k * dollars_burned

We fit k by least squares through the origin on cumulative (burn, pct) pairs
within each weekly window; pool = 100 / k. Refit on every run; each weekly reset
adds a window. A bootstrap 95% interval is emitted, not a bare point estimate.

Caveat: a dollar-denominated pool is only well defined if the model mix holds
still, because the meter charges per token by model and the scoped family costs
more per token than the cheaper families. The mix-invariant weight model is not
identifiable from typical local history (cache reads move in lockstep with input
and output, so the design matrix is rank-deficient), so we fit the single scalar
k and log the current mix per run for a future weight fit.

Note the estimate is a lower bound: surfaces other than Claude Code (web, mobile,
desktop) draw on the same pool and leave no local trace, biasing the pool low.

Stdlib only. Outputs pool_calib.json (build.py injects it) and calib_history.csv.
"""
import csv
import datetime
import json
import os
import random
import re
import sys

# Pricing must stay in lockstep with rowCost() in the dashboard template. Because
# build.py injects the same merged table it uses here, Python and JS stay aligned.
# Pattern (regex), $/Mtok input, $/Mtok output.
PRICES = [["fable|mythos", 10, 50], ["opus", 5, 25],
          ["sonnet", 3, 15], ["haiku", 1, 5]]


def load_prices(data_dir):
    """Merged price table. Valid entries from <data_dir>/prices.json are prepended
    to the built-in table, so an override wins on first match. Same shape: a JSON
    array of [pattern, in_per_mtok, out_per_mtok]. Invalid JSON is warned and
    ignored. Returns a list of [pattern, in, out]."""
    builtin = [list(p) for p in PRICES]
    path = os.path.join(str(data_dir), "prices.json")
    try:
        raw = open(path, encoding="utf-8").read()
    except OSError:
        return builtin
    try:
        rows = []
        for entry in json.loads(raw):
            pat, inp, out = entry[0], float(entry[1]), float(entry[2])
            re.compile(pat)  # reject an unusable pattern
            rows.append([pat, inp, out])
    except (ValueError, TypeError, IndexError, re.error):
        print(f"calibrate: ignoring invalid {path}", file=sys.stderr)
        return builtin
    return rows + builtin


def compile_prices(prices):
    return [(re.compile(pat, re.I), inp, out) for pat, inp, out in prices]


def price(compiled, model):
    for rx, inp, out in compiled:
        if rx.search(model):
            return inp, out
    return 5, 25  # unmatched model: assume the second-most-expensive rates


def row_cost(compiled, model, inp, cc, cr, out):
    i, o = price(compiled, model)
    return (inp * i + cc * i * 1.25 + cr * i * 0.1 + out * o) / 1e6


def family(compiled, model):
    for rx, _, _ in compiled:
        if rx.search(model):
            return rx.pattern.split("|")[0]
    return "other"


def unmatched_models(compiled, models):
    """Model ids in `models` that match no pattern (priced at fallback rates)."""
    return sorted({m for m in models
                   if not any(rx.search(m) for rx, _, _ in compiled)})


# Rate-limit tier -> (display label, list-price $/month). None price means the
# monthly value is unknown or custom, so no dollar leverage should be shown.
_PLAN_TABLE = [
    ("max_20x", "Max 20x", 200),
    ("max_5x", "Max 5x", 100),
    ("pro", "Pro", 20),
    ("team", "Team", None),
    ("enterprise", "Enterprise", None),
    ("free", "Free", None),
]


def classify_plan(tier, data_dir=None):
    """(label, monthly_usd) for a rate-limit tier string. monthly_usd is None when
    the price is unknown or custom. A {"plan_monthly_usd": n} in config.json wins
    over the table (covers Team seats, price changes, currency conversions)."""
    t = (tier or "").lower()
    label, monthly = None, None
    for key, disp, price in _PLAN_TABLE:
        if key in t:
            label, monthly = disp, price
            break
    if label is None:
        label = _prettify_tier(tier)
    override = _plan_override(data_dir)
    if override is not None:
        monthly = override
    return label, monthly


def _prettify_tier(tier):
    if not tier or tier.lower() == "unknown":
        return "Unknown"
    s = re.sub(r"^(default_)?(claude_)?", "", tier).replace("_", " ").strip()
    return (s[:1].upper() + s[1:]) if s else "Unknown"


def _plan_override(data_dir):
    if data_dir is None:
        return None
    try:
        v = json.loads(open(os.path.join(str(data_dir), "config.json"),
                            encoding="utf-8").read()).get("plan_monthly_usd")
    except (OSError, ValueError):
        return None
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _scoped_matcher(compiled, label):
    """Compiled matcher for the token family the scoped pool tracks, from the
    probe's scoped_label (e.g. 'Opus' -> /opus/). None if it maps to no family."""
    if not label:
        return None
    for rx, _, _ in compiled:
        if rx.search(label):
            return rx
    return None


def calibrate(data_dir):
    """Fit and write pool_calib.json + append calib_history.csv. Returns a note."""
    data_dir = str(data_dir)
    calib_path = os.path.join(data_dir, "pool_calib.json")
    compiled = compile_prices(load_prices(data_dir))

    # hour -> list of (model, inp, cc, cr, out), merged across every machine CSV
    tokens = {}
    for name in sorted(os.listdir(data_dir)):
        if not (name.startswith("tokens_") and name.endswith(".csv")):
            continue
        with open(os.path.join(data_dir, name), encoding="utf-8") as f:
            for r in csv.DictReader(f):
                try:
                    tokens.setdefault(r["hour_utc"], []).append(
                        (r["model"], int(r["input"]), int(r["cache_create"]),
                         int(r["cache_read"]), int(r["output"])))
                except (KeyError, ValueError):
                    continue

    obs = []
    scoped_label = ""
    plan_seen = ""
    probe_path = os.path.join(data_dir, "usage_pct_log.csv")
    try:
        with open(probe_path, encoding="utf-8") as f:
            for r in csv.DictReader(f):
                wk = r.get("week_pct")
                if not wk or wk == "ERROR":
                    continue
                if r.get("scoped_label", "").strip():
                    scoped_label = r["scoped_label"].strip()
                if r.get("plan", "").strip():
                    plan_seen = r["plan"].strip()
                try:
                    t = datetime.datetime.strptime(r["utc"], "%Y-%m-%dT%H:%M:%SZ")
                    sc = int(r["scoped_pct"]) if r.get("scoped_pct") else None
                    obs.append((t, int(wk), sc))
                except (ValueError, KeyError):
                    continue
    except OSError:
        pass
    obs.sort()

    def fail(reason):
        _write_calib(calib_path, {"ok": False, "reason": reason,
                                  "fitted_utc": _now()})
        return f"calibrate: not fitted ({reason})"

    if len(obs) < 30:
        return fail("too few probe observations")

    # Segment into weekly windows. A reset is the meter dropping; require a real
    # drop (> 2 points) so integer jitter on the probe does not split a week.
    weeks, cur = [], [obs[0]]
    for a, b in zip(obs, obs[1:]):
        if b[1] < a[1] - 2:
            weeks.append(cur)
            cur = []
        cur.append(b)
    weeks.append(cur)
    weeks = [w for w in weeks if len(w) >= 20]
    if not weeks:
        return fail("no complete weekly window yet")

    scoped_rx = _scoped_matcher(compiled, scoped_label)

    def cum_cost(t0, t, only_scoped=False):
        """Cache-adjusted API-equiv $ burned in [t0, t), hour granularity."""
        h0, h1 = t0.strftime("%Y-%m-%dT%H"), t.strftime("%Y-%m-%dT%H")
        total = 0.0
        for hour, rows in tokens.items():
            if not (h0 <= hour < h1):
                continue
            for (model, inp, cc, cr, out) in rows:
                if only_scoped and not scoped_rx.search(model):
                    continue
                total += row_cost(compiled, model, inp, cc, cr, out)
        return total

    def build_pairs(window, scoped=False):
        # Skip the low-percentage head: at a few percent used, whole-number
        # probe rounding is a large relative error on the implied pool and drags
        # the fit. Below 10% carries more quantisation noise than signal.
        t0 = window[0][0].replace(minute=0, second=0, microsecond=0)
        pairs = []
        for (t, wk, sc) in window:
            pct = sc if scoped else wk
            if pct is None or pct < 10:
                continue
            if t.minute > 15:  # keep the near-the-hour samples only
                continue
            burn = cum_cost(t0, t, only_scoped=scoped)
            if burn <= 0:
                continue
            pairs.append((burn, float(pct)))
        return pairs

    def pool_estimate(scoped=False):
        if scoped and scoped_rx is None:
            return None
        pairs, n_windows = [], 0
        for w in weeks:
            wp = build_pairs(w, scoped=scoped)
            if len(wp) < 5:
                continue
            pairs += wp
            n_windows += 1
        if len(pairs) < 10:
            return None
        k, _, _ = _fit_through_origin(pairs)
        if not k or k <= 0:
            return None
        # Bootstrap the sampling error. This is a floor on the true uncertainty:
        # it cannot see usage the transcripts never recorded.
        rng = random.Random(0)
        boots = []
        for _ in range(400):
            s = [pairs[rng.randrange(len(pairs))] for _ in range(len(pairs))]
            kb, _, _ = _fit_through_origin(s)
            if kb and kb > 0:
                boots.append(100 / kb)
        boots.sort()
        lo = boots[int(0.025 * len(boots))] if boots else 0.0
        hi = boots[int(0.975 * len(boots))] if boots else 0.0
        return {"pool_usd": round(100 / k, 1), "ci_lo": round(lo, 1),
                "ci_hi": round(hi, 1), "n_windows": n_windows,
                "n_points": len(pairs)}

    week_fit = pool_estimate(scoped=False)
    scoped_fit = pool_estimate(scoped=True)
    if not week_fit:
        return fail("insufficient (burn, pct) pairs to fit")

    ratio = (scoped_fit["pool_usd"] / week_fit["pool_usd"]) if scoped_fit else None
    calib = {"ok": True, "week": week_fit, "scoped": scoped_fit,
             "scoped_over_week": round(ratio, 3) if ratio else None,
             "fitted_utc": _now()}
    _write_calib(calib_path, calib)

    # Current mix over the latest window, for labelling and a future weight fit.
    cutoff = weeks[-1][0][0].strftime("%Y-%m-%dT%H")
    mix, mix_total = {}, 0.0
    for hour, rows in tokens.items():
        if hour < cutoff:
            continue
        for (model, inp, cc, cr, out) in rows:
            c = row_cost(compiled, model, inp, cc, cr, out)
            fam = family(compiled, model)
            mix[fam] = mix.get(fam, 0.0) + c
            mix_total += c
    mix_share = ({k: round(v / mix_total, 4) for k, v in sorted(mix.items())}
                 if mix_total else {})

    _append_history(os.path.join(data_dir, "calib_history.csv"), calib["fitted_utc"],
                    week_fit["pool_usd"],
                    scoped_fit["pool_usd"] if scoped_fit else "",
                    week_fit["n_points"], mix_share)

    note = (f"calibrate: week pool ${week_fit['pool_usd']:,.0f} "
            f"(95% CI ${week_fit['ci_lo']:,.0f}-${week_fit['ci_hi']:,.0f}, "
            f"n={week_fit['n_points']}, windows={week_fit['n_windows']})")
    if scoped_fit:
        note += f" | scoped pool ${scoped_fit['pool_usd']:,.0f}"
        # Soft sanity band: the scoped sub-pool is documented as about half the
        # weekly pool on Max only, so only check there. Warn, do not fail.
        plan_label, _ = classify_plan(plan_seen, data_dir)
        if ("max" in plan_label.lower() and ratio is not None
                and not (0.42 <= ratio <= 0.58)):
            note += (f" | note: scoped/week = {ratio:.2f}, outside the ~0.50 band "
                     "(mix-dependent, treat pools as approximate)")
    return note


def _fit_through_origin(pairs):
    """pct = k * dollars. Returns (k, r2, resid_sd). pairs = [(dollars, pct)]."""
    sxx = sum(d * d for d, _ in pairs)
    if sxx <= 0:
        return None, 0.0, 0.0
    k = sum(d * p for d, p in pairs) / sxx
    ybar = sum(p for _, p in pairs) / len(pairs)
    ss_res = sum((p - k * d) ** 2 for d, p in pairs)
    ss_tot = sum((p - ybar) ** 2 for _, p in pairs)
    r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
    sd = (ss_res / max(1, len(pairs) - 1)) ** 0.5
    return k, r2, sd


def _now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_calib(path, obj):
    tmp = path + ".new"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1)
    os.replace(tmp, path)


def _append_history(path, utc, week_pool, scoped_pool, n_points, mix_share):
    cols = ["utc", "week_pool", "scoped_pool", "n_points", "mix_json"]
    exists = os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(cols)
        w.writerow([utc, week_pool, scoped_pool, n_points, json.dumps(mix_share)])


def prices_json(data_dir):
    """The merged price table (overrides + built-ins) as a JSON-serializable list
    of lists. build.py injects this so the JS uses the same rates as the fit."""
    return load_prices(data_dir)
