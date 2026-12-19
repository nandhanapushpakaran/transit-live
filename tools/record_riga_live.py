#!/usr/bin/env python3
"""Record Riga public transport live vehicle positions.

Run on your own computer (Python 3.8+, no packages needed):
    python record_riga_live.py                 # records until you press Ctrl+C
    python record_riga_live.py --hours 4       # stop after 4 hours

Every 5 seconds it downloads the feed and appends the raw answer, with the time,
to riga_live_YYYY-MM-DD.jsonl.gz in the same folder. Send that file back.
The format of the feed is not interpreted here, so nothing is lost.
"""
import argparse, base64, gzip, json, sys, time, urllib.request, datetime as dt

FEEDS = {
    "gps": "https://saraksti.rigassatiksme.lv/gps.txt",
    "vehicle_positions": "https://saraksti.rigassatiksme.lv/vehicle_positions.pb",
}

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "thesis-research-recorder/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.status, r.read()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=0, help="stop after this many hours (0 = until Ctrl+C)")
    ap.add_argument("--every", type=float, default=5, help="seconds between downloads")
    a = ap.parse_args()
    end = time.time() + a.hours * 3600 if a.hours else None
    name = f"riga_live_{dt.date.today()}.jsonl.gz"
    n = errors = 0
    print(f"Writing to {name}. Press Ctrl+C to stop.")
    try:
        with gzip.open(name, "at", encoding="utf-8") as out:
            while end is None or time.time() < end:
                t0 = time.time()
                for key, url in FEEDS.items():
                    rec = {"t": dt.datetime.now(dt.timezone.utc).isoformat(), "feed": key}
                    try:
                        status, body = fetch(url)
                        rec["status"] = status
                        rec["b64"] = base64.b64encode(body).decode()
                    except Exception as e:  # keep going on network errors
                        errors += 1
                        rec["error"] = repr(e)
                    out.write(json.dumps(rec) + "\n")
                out.flush()
                n += 1
                if n % 12 == 1:
                    print(f"{n} rounds, {errors} errors, last: {rec.get('status') or rec.get('error')}")
                time.sleep(max(0, a.every - (time.time() - t0)))
    except KeyboardInterrupt:
        pass
    print(f"Done: {n} rounds, {errors} errors -> {name}")

if __name__ == "__main__":
    sys.exit(main())
