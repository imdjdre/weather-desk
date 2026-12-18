#!/usr/bin/env python3
"""Kalshi prices for the site, every minute.

Writes live.json to the "live" branch so the page can show prices as they move,
instead of waiting for the half-hourly update. Runs for a few hours, then stops.
"""
import json, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from weather_desk import CITIES  # noqa: E402

API = "https://api.elections.kalshi.com/trade-api/v2"
EVERY = 60                       # seconds between price checks
RUN_FOR = 5.6 * 3600             # stop before GitHub's 6 hour limit


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "weather-desk/1.0 github.com/imdjdre/weather-desk", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except Exception:
            if attempt == 2:
                raise
            time.sleep(2 + attempt * 3)


def events():
    """Today's and tomorrow's market for every city, by the city's own date."""
    now = datetime.now(timezone.utc)
    out = []
    for series, _, hours in CITIES.values():
        local = (now + timedelta(hours=hours)).date()
        out += [f"{series}-{d:%y%b%d}".upper() for d in (local, local + timedelta(days=1))]
    return out


def dollars(x):
    return None if x in (None, "") else round(float(x), 4)


def one(event):
    try:
        markets = get(f"{API}/markets?event_ticker={event}&limit=100").get("markets", [])
    except Exception:
        return event, None
    return event, {m["yes_sub_title"]: [dollars(m.get("yes_bid_dollars")), dollars(m.get("yes_ask_dollars")), m.get("status")]
                   for m in markets if m.get("yes_sub_title")}


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "live-out")
    out.mkdir(exist_ok=True)
    stop, last = time.time() + RUN_FOR, None
    while time.time() < stop:
        began = time.time()
        with ThreadPoolExecutor(4) as pool:
            got = {e: m for e, m in pool.map(one, events()) if m}
        if got and got != last:          # only save when a price moved, so browsers can reuse what they have
            last = got
            (out / "live.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "m": got}, separators=(",", ":")))
            subprocess.run(["git", "-C", str(out), "add", "live.json"], check=True)
            subprocess.run(["git", "-C", str(out), "commit", "-q", "--amend", "--allow-empty", "-m", "Live prices"], check=True)
            subprocess.run(["git", "-C", str(out), "push", "-q", "-f", "origin", "HEAD:live"], check=False)
        time.sleep(max(5, EVERY - (time.time() - began)))


if __name__ == "__main__":
    main()
