#!/usr/bin/env python3
"""Pulls the Energy Ministry diesel price series from data.gov.il (theoretical refinery-gate price, calculated price,
excise tax), compares them with the Sonol list prices in data/prices.json, and reports how well
list = (refinery price/1000 + excise + margin) x VAT explains them. Writes data/gov_fuel.json and data/gov_debug.txt."""
import datetime as dt, io, json, os, pathlib, re, statistics, sys, urllib.parse, urllib.request

BASE = os.environ.get("GOV_BASE", "https://data.gov.il/api/3/action")
DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
THEORY_RID = "157689c0-69fb-4923-8b27-c780ed64199d"
VAT = 1.18
log = []

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"}), timeout=90) as r:
        return r.read()

def api(path, **q):
    return json.loads(get(f"{BASE}/{path}?" + urllib.parse.urlencode(q)).decode("utf-8"))["result"]

def records(rid, url=None):
    try:
        rows, off = [], 0
        while True:
            recs = api("datastore_search", resource_id=rid, limit=1000, offset=off)["records"]
            rows += recs
            if len(recs) < 1000:
                return rows
            off += 1000
    except Exception as e:
        log.append(f"datastore_search failed for {rid}: {e}")
        if not url:
            raise
        import openpyxl
        it = openpyxl.load_workbook(io.BytesIO(get(url)), read_only=True, data_only=True).active.iter_rows(values_only=True)
        hdr = [str(h or "").strip() for h in next(it)]
        return [dict(zip(hdr, r)) for r in it if any(c is not None for c in r)]

def find(query, must):
    for pkg in api("package_search", q=query, rows=10)["results"]:
        if all(w in (pkg.get("title") or "") for w in must):
            for r in pkg["resources"]:
                if r.get("datastore_active") or str(r.get("format", "")).lower() in ("xlsx", "csv"):
                    return r["id"], r.get("url"), pkg["title"]
    raise RuntimeError(f"dataset not found: {query}")

HEB = ["ינואר", "פברואר", "מרץ", "אפריל", "מאי", "יוני", "יולי", "אוגוסט", "ספטמבר", "אוקטובר", "נובמבר", "דצמבר"]
def mkey(r):
    y = m = None
    for k, v in r.items():
        s = str(v).strip()
        a = re.match(r"^(\d{4})-(\d{2})(?:-\d{2})?", s)
        if a and 2000 <= int(a.group(1)) <= 2100 and 1 <= int(a.group(2)) <= 12:
            return f"{a.group(1)}-{a.group(2)}"
        a = re.match(r"^(\d{1,2})[/.](\d{4})$", s)
        if a and 1 <= int(a.group(1)) <= 12:
            return f"{a.group(2)}-{int(a.group(1)):02d}"
        a = re.match(r"^\d{1,2}[/.](\d{1,2})[/.](\d{4})", s)
        if a and 1 <= int(a.group(1)) <= 12:
            return f"{a.group(2)}-{int(a.group(1)):02d}"
        kl = str(k).lower()
        if ("שנה" in kl or "year" in kl) and re.fullmatch(r"\d{4}", s):
            y = int(s)
        if "חודש" in kl or "month" in kl:
            m = int(s) if s.isdigit() else (HEB.index(s) + 1 if s in HEB else m)
    return f"{y}-{m:02d}" if y and m else None

def num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except ValueError:
        return None

def series(rows, word="סולר"):
    """{variant name: {YYYY-MM: value}} for every product whose name contains `word` (long or wide layouts)"""
    out = {}
    for r in rows:
        m = mkey(r)
        if not m:
            continue
        names = [str(v).strip() for v in r.values() if isinstance(v, str) and word in v and not re.match(r"^\d{4}-", v)]
        skip = ("שנה", "חודש", "year", "month", "_id", "יחיד", "unit")
        nums = {k: num(v) for k, v in r.items() if num(v) is not None and not any(s in str(k).lower() for s in skip)}
        if names and nums:  # long layout
            pref = [k for k in nums if re.search("מחיר|price|בלו|שיעור", str(k), re.I)]
            val = nums[pref[0]] if pref else list(nums.values())[-1]
            unit = " ".join(str(v) for k, v in r.items() if any(s in str(k) for s in ("יחיד", "unit")))
            out.setdefault((names[0] + (" | " + unit if unit else "")).strip(), {})[m] = val
        else:  # wide layout: one column per product
            for k, v in nums.items():
                if word in str(k):
                    out.setdefault(str(k), {})[m] = v
    return out

def at(s, m, lag=0):
    y, mo = map(int, m.split("-"))
    t = y * 12 + mo - 1 + lag
    return s.get(f"{t // 12}-{t % 12 + 1:02d}")

def main():
    got = {}
    for name, rid, url, q, must in (("theory", THEORY_RID, None, "מחירים תיאורטיים של מוצרי דלק שאינם בפיקוח", ["תיאורטיים"]),
                                     ("calculated", None, None, "מחירים מחושבים לפי צו פיקוח מוצרי נפט בשער בית זיקוק", ["מחושבים"]),
                                     ("excise", None, None, "מיסי הדלק בלו", ["בלו"])):
        try:
            title = name
            if not rid:
                rid, url, title = find(q, must)
            try:
                rows = records(rid, url)
            except Exception:
                if name != "theory":
                    raise
                rid, url, title = find(q, must); rows = records(rid, url)
            log.append(f"[{name}] {title} | resource {rid} | {len(rows)} records | fields: {list(rows[0]) if rows else None}")
            log.append(f"  sample: {rows[0] if rows else None}")
            got[name] = series(rows)
            log.append(f"  diesel variants: " + "; ".join(f"{k} ({len(v)} months, {min(v)}..{max(v)}, last {v[max(v)]})" for k, v in got[name].items()))
        except Exception as e:
            log.append(f"[{name}] FAILED: {e}")
    (DATA / "gov_debug.txt").write_text("\n".join(log) + "\n", "utf-8")
    if not got.get("theory"):
        print("FAILED: no theoretical diesel series\n" + "\n".join(log), file=sys.stderr); sys.exit(1)

    prices = {p["m"]: p["p"] for p in json.loads((DATA / "prices.json").read_text("utf-8"))["prices"]}
    ex = got.get("excise", {})
    exc = min((v for k, v in ex.items() if "תחבורה" in k), default=None) or (ex[min(ex, key=len)] if ex else {})
    exc = {m: (v / 1000 if v > 100 else v) for m, v in exc.items()}
    def excise(m):
        ks = [k for k in exc if k <= m]
        return exc[max(ks)] if ks else 3.5
    log.append("\nLIST PRICE vs MINISTRY SERIES: implied marketing margin = list/1.18 - excise - refinery price/1000")
    best = None
    for src in ("theory", "calculated"):
        for name, s in got.get(src, {}).items():
            if "תחבורה" not in name and "גולד" not in name:
                continue
            for lag in (0, -1, 1):
                ms = []
                for m, L in sorted(prices.items()):
                    t = at(s, m, lag)
                    if t is not None:
                        ms.append((m, round(L / VAT - excise(m) - t / 1000, 3)))
                if len(ms) >= 3:
                    sd = statistics.pstdev([x for _, x in ms]); mean = statistics.mean([x for _, x in ms])
                    log.append(f"{src} | {name} | lag {lag:+d}: margins {ms} | mean {mean:.3f} sd {sd:.3f}")
                    if best is None or sd < best[0]:
                        best = (sd, src, name, lag, mean)
    if best:
        log.append(f"\nBEST: {best[1]} | {best[2]} | lag {best[3]:+d} | mean margin {best[4]:.3f} | sd {best[0]:.3f} (in NIS/liter before VAT)")
    out = {"updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
           "theory": {k: v for k, v in got.get("theory", {}).items() if "סולר" in k},
           "calculated": {k: v for k, v in got.get("calculated", {}).items() if "סולר" in k}, "excise": ex,
           "best": None if not best else {"source": best[1], "name": best[2], "lag": best[3], "margin": round(best[4], 3), "sd": round(best[0], 3)}}
    (DATA / "gov_fuel.json").write_text(json.dumps(out, ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
    (DATA / "gov_debug.txt").write_text("\n".join(log) + "\n", "utf-8")
    print("\n".join(log[-12:]))

if __name__ == "__main__":
    main()
