#!/usr/bin/env python3
"""How good is the forecast EARLY in the month-end period, when the newest market data is still several days old?
Replays the last 5 years: for each month, pretend we forecast p days before the previous month's end, with market data
that is `lag` days old, and count how often the direction (up/down) was right. Writes data/lag_test.txt."""
import datetime as dt, pathlib, sys
import calibrate as C

DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
BIG_T = 0.15 / C.VAT * 1000  # a "noticeable" list change: 15 agorot per liter

def scenario(T, px, fx, p, lag, off=5, n=3):
    ms = list(T); X = {}
    for m in ms:
        E = C.mend(m, 0)
        end = min(E - dt.timedelta(days=p) - dt.timedelta(days=lag), C.mend(m, off))
        X[m] = C.feature(px, fx, end, n)
    ms = [m for m in ms if X[m] is not None]; r = []
    for i in range(24, len(ms)):
        a, b = C.ols([X[m] for m in ms[:i]], [T[m] for m in ms[:i]])
        prev = T[ms[i - 1]]; r.append((a + b * X[ms[i]] - prev, T[ms[i]] - prev))
    allc = [x for x in r if abs(x[1]) >= C.FLAT_T]; big = [x for x in r if abs(x[1]) >= BIG_T]
    ok = lambda xs: sum(C.sign(a) == C.sign(b) for a, b in xs)
    return len(r), ok(allc), len(allc), ok(big), len(big)

def main():
    T, _ = C.theory()
    px, fx = C.market((dt.date.fromisoformat(min(T) + "-01") - dt.timedelta(days=45)).isoformat())
    lines = [f"Forecast quality by how early we forecast (p = days before the end of the previous month) and how old the newest data is (lag, days).",
             f"Tested {len(T) - 24} months. 'any' = every real change of 5+ agorot; 'big' = real changes of 15+ agorot per liter.", ""]
    lines.append("lag | forecast made | any change right | big change right")
    for lag in (0, 3, 6, 9):
        for p in (9, 6, 3, 0):
            t, a, na, b, nb = scenario(T, px, fx, p, lag)
            lines.append(f"{lag:>3} | {p:>2} days before month-end | {a}/{na} ({100*a/na:.0f}%) | {b}/{nb} ({100*b/nb:.0f}%)")
    (DATA / "lag_test.txt").write_text("\n".join(lines) + "\n", "utf-8"); print("\n".join(lines))

if __name__ == "__main__":
    main()
