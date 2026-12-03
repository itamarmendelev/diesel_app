#!/usr/bin/env python3
"""Builds data/stations.json (Sonol, Dor Alon, Ten, Tapuz) from the Energy Ministry public fuel
stations list on data.gov.il (API). If the API is unreachable, falls back to data/gas-station.xlsx
(the same list downloaded manually). On failure it exits with an error and leaves stations.json untouched."""
import collections, datetime, json, os, pathlib, re, sys, urllib.request

API = os.environ.get("GOV_API", "https://data.gov.il/api/3/action/datastore_search")
RID = "5537a0ef-3eeb-449c-90c8-51e27564f0cb"
DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
BRANDS = [("ten", r"(?<!\w)(10\s?טן|טן|10\s?ten|ten)(?!\w)"), ("tapuz", r"תפוז|tapuz"),
          ("sonol", r"סונול|sonol|ספרינט|sprint"), ("doralon", r"דור[\s\-]?אלון|dor[\s\-]?alon")]

def fetch_api():
    rows, off = [], 0
    while True:
        req = urllib.request.Request(f"{API}?resource_id={RID}&limit=1000&offset={off}",
                                     headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            recs = json.loads(r.read().decode("utf-8"))["result"]["records"]
        rows += recs
        if len(recs) < 1000:
            return rows
        off += 1000

def read_xlsx():
    import openpyxl
    p = DATA / "gas-station.xlsx"
    if not p.exists():
        raise FileNotFoundError(f"{p.name} not found")
    it = openpyxl.load_workbook(p, read_only=True, data_only=True).active.iter_rows(values_only=True)
    hdr = [str(h or "").strip() for h in next(it)]
    return [dict(zip(hdr, r)) for r in it if any(c is not None for c in r)]

def num(v):
    try:
        return float(str(v).replace(",", ".").strip())
    except (TypeError, ValueError):
        return None

def find_col(rows, name_rx, lo, hi):
    best = None
    for c in rows[0]:
        vals = [v for v in (num(r.get(c)) for r in rows) if v is not None]
        if len(vals) >= 0.9 * len(rows) and all(lo <= v <= hi for v in vals):
            if re.search(name_rx, str(c), re.I):
                return c
            best = best or c
    return best

def text_col(rows, *rx):
    for pat in rx:
        for c in rows[0]:
            if re.search(pat, str(c)):
                return c

def main():
    notes = []
    try:
        rows = fetch_api(); notes.append(f"source: data.gov.il API, {len(rows)} records")
    except Exception as e:
        notes.append(f"API failed: {e}")
        try:
            rows = read_xlsx(); notes.append(f"source: data/gas-station.xlsx, {len(rows)} records")
        except Exception as e2:
            print(f"FAILED: API: {e}; xlsx: {e2}", file=sys.stderr); sys.exit(1)
    rows = [{k: v for k, v in r.items() if k != "_id"} for r in rows]
    if len(rows) < 300:
        print(f"FAILED: only {len(rows)} records", file=sys.stderr); sys.exit(1)
    lat = find_col(rows, r"lat|רוחב", 29, 34); lon = find_col(rows, r"lon|lng|אורך", 34, 36)
    tf = None
    if not (lat and lon):  # fall back to Israeli Transverse Mercator X/Y
        x = find_col(rows, r"^x$|x_|itm", 50000, 300000); y = find_col(rows, r"^y$|y_|itm", 350000, 900000)
        if not (x and y):
            print("FAILED: no coordinate columns; columns: " + ", ".join(map(str, rows[0])), file=sys.stderr); sys.exit(1)
        from pyproj import Transformer
        tf = Transformer.from_crs(2039, 4326, always_xy=True)
    comp = text_col(rows, r"חברה|חברת|company"); name = text_col(rows, r"שם\s*תחנ|station_name|שם\s*ה?תחנה", r"^שם$")
    addr = text_col(rows, r"כתובת|address"); auth = text_col(rows, r"רשות|city|ישוב|יישוב"); sid = text_col(rows, r"מספר|מס'|number|id$")
    out, other, counts, dropped = [], collections.Counter(), collections.Counter(), 0
    for i, r in enumerate(rows):
        if tf:
            X, Y = num(r.get(x)), num(r.get(y))
            la, lo = (tf.transform(X, Y)[1], tf.transform(X, Y)[0]) if X is not None and Y is not None else (None, None)
        else:
            la, lo = num(r.get(lat)), num(r.get(lon))
        if la is None or lo is None or not (29.3 <= la <= 33.5 and 34.2 <= lo <= 35.95):
            dropped += 1; continue
        ctext, ntext = str(r.get(comp) or ""), str(r.get(name) or "")
        b = next((k for k, p in BRANDS if re.search(p, ctext, re.I)), None) or next((k for k, p in BRANDS if re.search(p, ntext, re.I)), None)
        if not b:
            other[ctext or "(blank)"] += 1; continue
        counts[b] += 1
        a = ", ".join(s for s in (str(r.get(addr) or "").strip(), str(r.get(auth) or "").strip()) if s)
        out.append({"id": str(r.get(sid) or i), "b": b, "n": ntext, "a": a, "lat": round(la, 5), "lon": round(lo, 5)})
    notes += [f"columns: {list(rows[0])}", f"sample: {rows[0]}", f"coords: {'ITM' if tf else (lat, lon)}; company col: {comp}; name col: {name}; address col: {addr}",
              f"matched {len(out)} {dict(counts)}; dropped (no valid coords) {dropped}", "unmatched companies:"] + [f"{c}\t{n}" for n, c in other.most_common(25)]
    (DATA / "stations_debug.txt").write_text("\n".join(notes) + "\n", "utf-8")
    if len(out) < 50:
        print("FAILED: too few matching stations; see data/stations_debug.txt", file=sys.stderr); sys.exit(1)
    (DATA / "stations.json").write_text(json.dumps({"updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "source": "Israel Ministry of Energy, public fuel stations list (data.gov.il)", "counts": dict(counts), "stations": out},
        ensure_ascii=False, separators=(",", ":")) + "\n", "utf-8")
    print("OK", dict(counts), f"dropped={dropped}")

if __name__ == "__main__":
    main()
