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
SITE = "https://imdjdre.github.io/weather-desk/"
ALERTS = "https://ntfy.sh/highcaller-best-x8k2v"   # phones subscribed to this topic get a push for each new best price
FEE = 0.07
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


def site_picks():
    """Today's picks as the site shows them: city, side, range, chance, event."""
    try:
        req = urllib.request.Request(f"{SITE}?t={int(time.time())}", headers={"User-Agent": "weather-desk/1.0"})
        page = urllib.request.urlopen(req, timeout=20).read().decode("utf-8")
        i = page.index("D={") + 2
        data, _ = json.JSONDecoder().raw_decode(page[i:])
        return [t for t in data["today"] if t.get("pick") and t.get("event")]
    except Exception:
        return None


def best_now(picks, got):
    """The site's purple pick, worked out with the newest prices: the likely winner that pays the most."""
    best, top = None, 0.0
    for t in picks:
        m = got.get(t["event"].upper()) or {}
        q = [m.get(r["range"]) for r in t["rows"]]
        if not all(q) or any(x[2] != "active" for x in q):
            continue
        mids = [(x[0] + x[1]) / 2 for x in q if x[0] is not None and x[1] is not None]
        if mids and max(mids) >= 0.97:                 # all but decided
            continue
        p, x = t["pick"], m.get(t["pick"]["range"])
        cost = x[1] if p["side"] == "YES" else (None if x[0] is None else 1 - x[0])
        row = next((r for r in t["rows"] if r["range"] == p["range"]), None)
        now = None if row is None or row.get("now") is None else row["now"] if p["side"] == "YES" else 1 - row["now"]
        if cost is None or now is None or not 0.7 <= now < 0.97 or not 0.01 < cost < 0.99:
            continue
        worth = now * (10 + 10 / (cost + FEE * cost * (1 - cost)) - 10) - 10
        if worth > top:
            best, top = dict(city=t["city"], side=p["side"], range=p["range"], cost=round(cost, 2)), worth
    return best


def alert(best):
    word = "Yes" if best["side"] == "YES" else "No"
    msg = f"{best['city']}: {word} on {best['range']} at {round(best['cost'] * 100)}c. Prices move, so it won't last long."
    req = urllib.request.Request(ALERTS, data=msg.encode("utf-8"), method="POST",
                                 headers={"Title": "New best price on High Caller", "Tags": "star", "Click": SITE})
    try:
        urllib.request.urlopen(req, timeout=15)
    except Exception:
        pass


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "live-out")
    out.mkdir(exist_ok=True)
    stop, last = time.time() + RUN_FOR, None
    picks, picked_at, spot, last_spot = None, 0, None, None
    try:                                   # carry on from the last run so "spotted" times and alerts don't restart
        spot = json.loads((out / "live.json").read_text()).get("best")
    except Exception:
        pass
    while time.time() < stop:
        began = time.time()
        with ThreadPoolExecutor(4) as pool:
            got = {e: m for e, m in pool.map(one, events()) if m}
        if time.time() - picked_at > 300:
            picks, picked_at = site_picks() or picks, time.time()
        if got and picks is not None:
            best = best_now(picks, got)
            if not best:
                spot = None
            elif not spot or spot["city"] != best["city"]:
                spot = dict(best, since=datetime.now(timezone.utc).isoformat(timespec="seconds"))
                alert(best)
            else:
                spot.update(cost=best["cost"])
        if got and (got != last or (spot or {}).get("city") != (last_spot or {}).get("city")):
            last_spot = dict(spot) if spot else None          # only save when a price moved, so browsers can reuse what they have
            last = got
            (out / "live.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "best": spot, "m": got}, separators=(",", ":")))
            subprocess.run(["git", "-C", str(out), "add", "live.json"], check=True)
            subprocess.run(["git", "-C", str(out), "commit", "-q", "--amend", "--allow-empty", "-m", "Live prices"], check=True)
            subprocess.run(["git", "-C", str(out), "push", "-q", "-f", "origin", "HEAD:live"], check=False)
        time.sleep(max(5, EVERY - (time.time() - began)))


if __name__ == "__main__":
    main()
