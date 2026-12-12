#!/usr/bin/env python3
"""Calibrates a monthly model of the Energy Ministry's theoretical diesel price (tanker, NIS/kilo-liter) from international
diesel prices (EIA/FRED NY Harbor ULSD) and USD/ILS (Frankfurter), backtests it out-of-sample over ~5 years, and nowcasts the next
month. Sonol's list price is almost exactly (theory/1000 + excise + margin) x 1.18 (see gov_debug.txt).
Writes data/calibration.json and data/calibration.txt. On failure exits with an error, leaving data untouched."""
import calendar, csv, datetime as dt, io, json, math, os, pathlib, sys, time, traceback, urllib.request

DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
FRED = os.environ.get("FRED_URL", "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DDFUELNYH&cosd={start}&coed={end}")
KEY = os.environ.get("FRED_API_KEY", "").strip()  # official FRED API key (kept as a GitHub secret, never written to files)
FRED_API = os.environ.get("FRED_API_URL", "https://api.stlouisfed.org/fred/series/observations?series_id=DDFUELNYH&api_key={key}&file_type=json&observation_start={a}&observation_end={e}")
STOOQ = os.environ.get("STOOQ_URL", "https://stooq.com/q/d/l/?s=ho.f&i=d&d1={a}&d2={e}")
YAHOO = os.environ.get("YAHOO_URL", "https://query1.finance.yahoo.com/v8/finance/chart/HO=F?period1={a}&period2={e}&interval=1d")
FX = os.environ.get("FX_URL", "https://api.frankfurter.dev/v1/{start}..{end}?base=USD&symbols=ILS")
UA = "Mozilla/5.0 (compatible; diesel-app-calibrate/1.0)"
VAT, GAL = 1.18, 264.172
FLAT_T = 0.05 / VAT * 1000  # a list change under 5 agorot is "flat" (= ~42 NIS per kilo-liter)
D = dt.date.fromisoformat
out = []

def get(u, tries=2, timeout=40):
    err = None
    for i in range(tries):  # retry transient network errors
        try:
            with urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": UA}), timeout=timeout) as r:
                return r.read().decode("utf-8")
        except Exception as e:
            err = e; time.sleep(5 * (i + 1))
    raise err

def theory():
    j = json.loads((DATA / "gov_fuel.json").read_text("utf-8")); s = {}
    for name, ser in j["theory"].items():
        if "סולר לתחבורה" in name and ("מכלית" in name or "מיכליות" in name):
            for m, v in ser.items():
                if m not in s or "במכלית" in name:
                    s[m] = v
    ex = next(iter(j["excise"].values()), {})
    return dict(sorted(s.items())), {m: (v / 1000 if v > 100 else v) for m, v in ex.items()}

CACHE = DATA / "market_cache.json"
SOURCES = ("fred_api", "fred", "stooq", "yahoo")  # diesel price sources, tried in this order ($/gallon): FRED NY Harbor ULSD, then NYMEX ULSD futures

MANUAL = DATA / "DDFUELNYH.csv"  # optional: the series downloaded by hand from fred.stlouisfed.org/series/DDFUELNYH

def load_cache():
    try:
        j = json.loads(CACHE.read_text("utf-8"))
        csrc, cpx, cfx = j.get("source", "fred"), [(D(d), v) for d, v in j["px"]], [(D(d), v) for d, v in j["fx"]]
    except Exception:
        csrc, cpx, cfx = None, [], []
    if MANUAL.exists():
        try:
            rows = list(csv.reader(MANUAL.open(encoding="utf-8-sig")))[1:]
            mp = [(D(r[0]), float(r[1])) for r in rows if len(r) > 1 and r[1] not in ("", ".")]
            if mp:
                if csrc != "fred":
                    csrc, cpx = "fred", []
                cpx = sorted(dict(cpx + mp).items())
        except Exception:
            pass
    return csrc, cpx, cfx

def px_chunk(src, a, e):
    if src == "fred_api":
        obs = json.loads(get(FRED_API.format(key=KEY, a=a, e=e)))["observations"]
        return [(D(o["date"]), float(o["value"])) for o in obs if o["value"] not in ("", ".")]
    if src == "fred":
        rows = list(csv.reader(io.StringIO(get(FRED.format(start=a, end=e)))))[1:]
        return [(D(r[0]), float(r[1])) for r in rows if len(r) > 1 and r[1] not in ("", ".")]
    if src == "stooq":
        rows = list(csv.reader(io.StringIO(get(STOOQ.format(a=a.strftime("%Y%m%d"), e=e.strftime("%Y%m%d"))))))[1:]
        return [(D(r[0]), float(r[4])) for r in rows if len(r) > 4 and r[4] not in ("", "N/D")]
    u = lambda d: int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.timezone.utc).timestamp())
    res = json.loads(get(YAHOO.format(a=u(a), e=u(e) + 86400)))["chart"]["result"][0]
    return [(dt.datetime.fromtimestamp(t, dt.timezone.utc).date(), c) for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]

def years(a, today):
    while a <= today:
        e = min(dt.date(a.year, 12, 31), today); yield a, e; a = e + dt.timedelta(days=1)

def market(start):
    """Downloads only what is missing (history is cached in the repo). Tries several diesel sources; if every download fails but a cache exists, uses the cache."""
    csrc, cpx, cfx = load_cache(); today = dt.date.today(); px = fx = None; src = None; errs = []
    try:
        a = cfx[-1][0] - dt.timedelta(days=30) if cfx else D(start); new = []
        for x, e in years(a, today):
            new += [(D(d), v["ILS"]) for d, v in json.loads(get(FX.format(start=x, end=e)))["rates"].items()]
        fx = sorted(dict(cfx + new).items())
    except Exception as ex:
        errs.append(f"USD/ILS: {type(ex).__name__}")
    for s_ in SOURCES if fx else ():
        if s_ == "fred_api" and not KEY:
            continue
        try:
            base = cpx if csrc == ("fred" if s_ == "fred_api" else s_) else []; a = base[-1][0] - dt.timedelta(days=30) if base else D(start); new = []
            for x, e in years(a, today):
                new += px_chunk(s_, x, e)
            px, src = sorted(dict(base + new).items()), s_
            break
        except Exception as ex:
            errs.append(f"{s_}: {type(ex).__name__}")
    if px and fx:
        CACHE.write_text(json.dumps({"source": "fred" if src == "fred_api" else src, "px": [[str(d), v] for d, v in px], "fx": [[str(d), v] for d, v in fx]}, separators=(",", ":")) + "\n", "utf-8")
        out.append(f"diesel price source: {src}" + (f" (failed before it: {'; '.join(errs)})" if errs else ""))
        return px, fx
    fx = fx or cfx
    if cpx and fx:
        out.append(f"WARNING: live diesel data unavailable ({'; '.join(errs)}); using saved data through {cpx[-1][0]}")
        CACHE.write_text(json.dumps({"source": csrc or "fred", "px": [[str(d), v] for d, v in cpx], "fx": [[str(d), v] for d, v in fx]}, separators=(",", ":")) + "\n", "utf-8")
        return cpx, fx
    raise RuntimeError("no market data: " + "; ".join(errs))

def last_le(s, d):
    v = None
    for k, x in s:
        if k <= d: v = x
        else: break
    return v

def feature(px, fx, end, n):
    days = [(k, x) for k, x in px if k <= end][-n:]
    if len(days) < max(2, n // 2): return None
    f = [last_le(fx, k) for k, _ in days]
    return None if None in f else (sum(x for _, x in days) / len(days)) * (sum(f) / len(f)) * GAL

def mend(m, off):
    y, mo = map(int, m.split("-")); mo -= 1
    if mo == 0: y, mo = y - 1, 12
    return dt.date(y, mo, calendar.monthrange(y, mo)[1]) - dt.timedelta(days=off)

def ols(xs, ys):
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    return my - b * mx, b

def backtest(T, px, fx, off, n):
    ms = list(T); X = {m: feature(px, fx, mend(m, off), n) for m in ms}
    ms = [m for m in ms if X[m] is not None]; res = []
    for i in range(24, len(ms)):
        a, b = ols([X[m] for m in ms[:i]], [T[m] for m in ms[:i]])
        prev, pred = T[ms[i - 1]], a + b * X[ms[i]]
        res.append((ms[i], pred, T[ms[i]], pred - prev, T[ms[i]] - prev))
    return ms, X, res

def scenario(T, px, fx, p, lag, off, n):
    """replay of past months: forecast p days before month-end using data that is `lag` days old -> (direction hits, real changes)"""
    ms = list(T); X = {}
    for m in ms:
        end = min(mend(m, 0) - dt.timedelta(days=p + lag), mend(m, off))
        X[m] = feature(px, fx, end, n)
    ms = [m for m in ms if X[m] is not None]; r = []
    for i in range(24, len(ms)):
        a, b = ols([X[m] for m in ms[:i]], [T[m] for m in ms[:i]])
        prev = T[ms[i - 1]]; r.append((a + b * X[ms[i]] - prev, T[ms[i]] - prev))
    real = [x for x in r if abs(x[1]) >= FLAT_T]
    return sum(sign(a) == sign(b) for a, b in real), len(real)

def sign(d): return "up" if d > FLAT_T else "down" if d < -FLAT_T else "flat"

def _main():
    global out
    T, exc = theory()
    px, fx = market((D(min(T) + "-01") - dt.timedelta(days=45)).isoformat())
    out.append(f"theory months {min(T)}..{max(T)} ({len(T)}); NYH diesel obs {len(px)} (last {px[-1]}); USD/ILS obs {len(fx)} (last {fx[-1]})")
    grid = []
    for off in range(0, 7):
        for n in (3, 5, 10):
            ms, X, res = backtest(T, px, fx, off, n)
            if len(res) < 24: continue
            mae = sum(abs(p - a) for _, p, a, _, _ in res) / len(res)
            big = [r for r in res if abs(r[4]) >= FLAT_T]
            hit = sum(sign(r[3]) == sign(r[4]) for r in big)
            grid.append((mae, off, n, hit, len(big), len(res)))
    if not grid:
        print("FAILED: not enough overlapping data", file=sys.stderr); sys.exit(1)
    grid.sort()
    out.append("\nOUT-OF-SAMPLE BACKTEST (model refit each month on earlier months only), best settings first:")
    out += [f"  window ends {o} days before month-end, {n} trading days: MAE {m:.0f} NIS/kl; direction right in {h}/{b} real changes" for m, o, n, h, b, _ in grid[:5]]
    mae, off, n, hit, big, tot = grid[0]
    ms, X, res = backtest(T, px, fx, off, n)
    base_up = sum(1 for r in res if abs(r[4]) >= FLAT_T and r[4] > 0)
    out.append(f"\nBEST: off={off}, n={n}: months tested {tot}, real changes (>=5 agorot) {big}, direction hits {hit} ({100*hit/big:.0f}%); always-guess-majority gets {max(base_up, big-base_up)}/{big}")
    rm = math.sqrt(sum((r[3] - r[4]) ** 2 for r in res) / len(res))
    out.append(f"RMSE of predicted monthly change: {rm:.0f} NIS/kl (= {rm/1000*VAT:.2f} NIS/liter incl. VAT)")
    out.append("last 12 months: month | predicted change | real change (NIS/kl)")
    out += [f"  {m} | {pd:+.0f} | {ad:+.0f} | {'ok' if sign(pd) == sign(ad) else 'MISS'}" for m, _, _, pd, ad in res[-12:]]
    a, b = ols([X[m] for m in ms], [T[m] for m in ms])
    last = max(T); nxt = (D(last + "-01") + dt.timedelta(days=32)).strftime("%Y-%m")
    Xn = feature(px, fx, min(dt.date.today(), mend(nxt, off)), n)
    pred = a + b * Xn; d = pred - T[last]; z = abs(d) / rm
    conf = "high" if z > 2 else "medium" if z > 1 else "low"
    out.append(f"\nNOWCAST for {nxt}: predicted theory {pred:.0f} vs last {T[last]:.0f} -> change {d:+.0f} NIS/kl = {d/1000*VAT:+.2f} NIS/liter -> {sign(d)} (confidence {conf}, market data through {px[-1][0]})")
    today = dt.date.today(); lag = max(0, min(14, (today - px[-1][0]).days)); p = max(0, min(30, (mend(nxt, 0) - today).days))
    sh, st = scenario(T, px, fx, p, lag, off, n); acc = sh / st if st else 0
    out.append(f"accuracy of this exact timing in the past (forecast {p} days before month-end, data {lag} days old): {sh}/{st}")
    trend = {"as_of": today.isoformat(), "direction": sign(d), "delta_pct": round(d / T[last] * 100, 1), "market_data_through": px[-1][0].isoformat(),
             "next_update": nxt + "-01", "confidence": "high" if acc >= 0.88 else "medium" if acc >= 0.78 else "low",
             "accuracy": round(acc, 2), "backtest": {"hits": sh, "total": st}, "model": "ministry-theoretical-price"}
    (DATA / "trend.json").write_text(json.dumps(trend, ensure_ascii=False, indent=1) + "\n", "utf-8")
    (DATA / "calibration.json").write_text(json.dumps({"updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "offset_days": off, "window": n,
        "alpha": a, "beta": b, "rmse": rm, "tested": tot, "real_changes": big, "hits": hit, "next_month": nxt, "direction": sign(d), "confidence": conf,
        "pred_change_kl": round(d), "market_data_through": px[-1][0].isoformat()}, ensure_ascii=False, indent=1) + "\n", "utf-8")
    (DATA / "calibration.txt").write_text("\n".join(out) + "\n", "utf-8"); print("\n".join(out))

def main():
    try:
        _main()
        (DATA / "calibrate_error.txt").unlink(missing_ok=True)
    except SystemExit:
        raise
    except Exception:
        tb = traceback.format_exc()
        if KEY:
            tb = tb.replace(KEY, "***")
        (DATA / "calibrate_error.txt").write_text(dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds") + "\n" + tb, "utf-8")
        print(tb, file=sys.stderr); sys.exit(1)

if __name__ == "__main__":
    main()

