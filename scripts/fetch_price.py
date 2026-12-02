#!/usr/bin/env python3
"""Reads the Sonol diesel list price page and updates data/prices.json.
On any failure it exits with an error and leaves the data file untouched."""
import datetime, html, json, os, pathlib, re, sys, urllib.request

URL = os.environ.get("SONOL_URL", "https://www.sonol.co.il/gas-stations/price_list/")
OUT = pathlib.Path(__file__).resolve().parent.parent / "data" / "prices.json"
UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1")

def fetch_plain():
    req = urllib.request.Request(URL, headers={"User-Agent": UA, "Accept-Language": "he-IL,he;q=0.9"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")

def fetch_browser():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(locale="he-IL", user_agent=UA)
        pg.goto(URL, wait_until="networkidle", timeout=60000)
        t = pg.content()
        b.close()
        return t

def to_text(h):
    h = re.sub(r"(?is)<(script|style).*?</\1>", " ", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    return re.sub(r"\s+", " ", html.unescape(h))

def parse(text):
    if "Request Rejected" in text:
        raise ValueError("blocked by the site (Request Rejected)")
    m = re.search(r"מחירון מומלץ.{0,40}?כל הארץ\s*(\d{1,2}\.\d{1,2})", text)
    if not m:
        m = re.search(r"סולר.{0,80}?כל הארץ\s*(\d{1,2}\.\d{1,2})", text)
    if not m:
        raise ValueError("diesel price not found in page")
    price = float(m.group(1))
    if not 5 <= price <= 25:
        raise ValueError(f"price {price} outside sane range")
    d = re.search(r"מעודכן לתאריך:?\s*(\d{2})\.(\d{2})\.(\d{2,4})", text)
    if not d:
        raise ValueError("update date not found in page")
    day, mon, yr = int(d.group(1)), int(d.group(2)), int(d.group(3))
    yr += 2000 if yr < 100 else 0
    return price, datetime.date(yr, mon, day)

def main():
    result, errors = None, []
    for fetch in (fetch_plain, fetch_browser):
        try:
            result = parse(to_text(fetch()))
            break
        except Exception as e:
            errors.append(f"{fetch.__name__}: {e}")
    if not result:
        print("FAILED:\n  " + "\n  ".join(errors), file=sys.stderr)
        sys.exit(1)
    price, date = result
    data = json.loads(OUT.read_text("utf-8")) if OUT.exists() else {"prices": []}
    month = date.strftime("%Y-%m")
    rows = {x["m"]: x for x in data["prices"]}
    rows[month] = {"m": month, "p": price, "date": date.isoformat()}
    data["prices"] = [rows[k] for k in sorted(rows)]
    data["updated_at"] = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    data["source"] = URL
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1) + "\n", "utf-8")
    print(f"OK {month}: {price} (list date {date})")

if __name__ == "__main__":
    main()
