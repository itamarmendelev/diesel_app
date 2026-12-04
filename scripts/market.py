#!/usr/bin/env python3
"""Collects international diesel prices (FRED/EIA, no key) and USD/ILS (Frankfurter/ECB), computes a trend
indicator for the next Sonol diesel list update, and back-tests it against the monthly prices in data/prices.json.
Writes data/market.json, data/trend.json, data/market_debug.txt. On failure exits with an error, leaving data untouched."""
import csv, datetime as dt, io, json, os, pathlib, sys, urllib.request

DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
FRED = os.environ.get("FRED_URL", "https://fred.stlouisfed.org/graph/fredgraph.csv?id={id}&cosd={start}")
FX_URLS = os.environ.get("FX_URL", "https://api.frankfurter.dev/v1/{start}..?base=USD&symbols=ILS,https://api.frankfurter.app/{start}..?from=USD&to=ILS").split(",https")
FX_URLS = [FX_URLS[0]] + ["https" + u for u in FX_URLS[1:]]
DIESEL_IDS = ["DDFUELNYH", "DDFUELUSGULF", "DHOILNYH"]  # NY Harbor ULSD, US Gulf ULSD, NY Harbor heating oil ($/gal)
BRENT_ID = "DCOILBRENTEU"
UA = "Mozilla/5.0 (compatible; diesel-app-market/1.0)"
THRESH = 0.015  # +-1.5% = "no meaningful change"
FLAT_LIST = 0.05  # list price change under 5 agorot counts as flat
log = []

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60) as r:
        return r.read().decode("utf-8")

def fred(sid, start):
    rows = list(csv.reader(io.StringIO(get(FRED.format(id=sid, start=start)))))[1:]
    out = []
    for r in rows:
        try:
            out.append((r[0], float(r[1])))
        except (ValueError, IndexError):
            pass
    return out

def fx(start):
    err = []
    for u in FX_URLS:
        try:
            j = json.loads(get(u.format(start=start)))
            out = sorted((d, v["ILS"]) for d, v in j["rates"].items())
            if len(out) > 50:
                return out
        except Exception as e:
            err.append(f"{u}: {e}")
    raise RuntimeError("; ".join(err))

def mean(xs):
    return sum(xs) / len(xs)

def last_le(series, d):  # latest value on or before date d
    v = None
    for k, x in series:
        if k <= d:
            v = x
        else:
            break
    return v

def cost(diesel, usdils, end):
    """mean diesel $ over the last 5 trading days up to `end`, times the mean USD/ILS over the same days"""
    days = [(k, x) for k, x in diesel if k <= end][-5:]
    if len(days) < 3:
        return None, None
    fxs = [last_le(usdils, k) for k, _ in days]
    if None in fxs:
        return None, None
    return mean([x for _, x in days]) * mean(fxs), days[-1][0]

def main():
    global log
    today = dt.date.today()
    start = (today - dt.timedelta(days=420)).isoformat()
    diesel = None
    for sid in DIESEL_IDS:
        try:
            s = fred(sid, start); log.append(f"{sid}: {len(s)} points, last {s[-1] if s else None}")
            if len(s) > 100:
                diesel, dsid = s, sid; break
        except Exception as e:
            log.append(f"{sid}: FAILED {e}")
    try:
        brent = fred(BRENT_ID, start); log.append(f"{BRENT_ID}: {len(brent)} points, last {brent[-1] if brent else None}")
    except Exception as e:
        brent = []; log.append(f"{BRENT_ID}: FAILED {e}")
    try:
        usdils = fx(start); log.append(f"USD/ILS: {len(usdils)} points, last {usdils[-1]}")
    except Exception as e:
        usdils = None; log.append(f"USD/ILS FAILED: {e}")
    if not diesel or not usdils:
        (DATA / "market_debug.txt").write_text("\n".join(log) + "\nFAILED: missing diesel or FX series\n", "utf-8")
        print("FAILED: " + " | ".join(log), file=sys.stderr); sys.exit(1)

    prices = {p["m"]: p["p"] for p in json.loads((DATA / "prices.json").read_text("utf-8"))["prices"]}
    months = sorted(prices)
    def upd_cost(m):  # window ends 3 days before the list update on the 1st of month m
        d = dt.date.fromisoformat(m + "-01") - dt.timedelta(days=3)
        return cost(diesel, usdils, d.isoformat())[0]
    rows, hits, tot = [], 0, 0
    for a, b in zip(months, months[1:]):
        if (dt.date.fromisoformat(b + "-01") - dt.date.fromisoformat(a + "-01")).days > 31:
            continue
        ca, cb = upd_cost(a), upd_cost(b)
        if ca is None or cb is None:
            rows.append(f"{b}: no market data"); continue
        pc, ac = cb / ca - 1, prices[b] - prices[a]
        pred = "up" if pc > THRESH else "down" if pc < -THRESH else "flat"
        act = "up" if ac > FLAT_LIST else "down" if ac < -FLAT_LIST else "flat"
        tot += 1; hits += pred == act
        rows.append(f"{b}: index {pc*100:+.1f}% -> {pred:5} | list {ac:+.2f} -> {act:5} | {'HIT' if pred == act else 'miss'}")
    acts = [r.split("list ")[1].split("->")[1].split("|")[0].strip() for r in rows if "list " in r]
    base = max((acts.count(x) for x in set(acts)), default=0)
    log += ["", "BACKTEST (index direction vs actual list price change):"] + rows + [f"hits {hits}/{tot}; always-guess-the-most-common-outcome would get {base}/{tot}"]

    last = months[-1]
    nxt = (dt.date.fromisoformat(last + "-01") + dt.timedelta(days=32)).replace(day=1)
    base_c = upd_cost(last)
    end = min(today, nxt - dt.timedelta(days=3)).isoformat()
    now_c, thru = cost(diesel, usdils, end)
    if base_c and now_c:
        delta = now_c / base_c - 1
        direction = "up" if delta > THRESH else "down" if delta < -THRESH else "flat"
    else:
        delta, direction = None, "unknown"
    trend = {"as_of": today.isoformat(), "direction": direction, "delta_pct": None if delta is None else round(delta * 100, 2),
             "market_data_through": thru, "next_update": nxt.isoformat(), "diesel_series": dsid, "confidence": "low",
             "backtest": {"hits": hits, "total": tot, "baseline": base}}
    log.append(f"NOW: {direction} ({trend['delta_pct']}%), market data through {thru}, next update {nxt}")
    (DATA / "market.json").write_text(json.dumps({"updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "diesel_series": dsid,
        "diesel": diesel, "brent": brent, "usdils": usdils}, separators=(",", ":")) + "\n", "utf-8")
    (DATA / "trend.json").write_text(json.dumps(trend, ensure_ascii=False, indent=1) + "\n", "utf-8")
    (DATA / "market_debug.txt").write_text("\n".join(log) + "\n", "utf-8")
    print("\n".join(log[-(len(rows) + 4):]))

if __name__ == "__main__":
    main()
