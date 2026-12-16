#!/usr/bin/env python3
"""
Weather Desk: practice forecasts for Kalshi's daily high-temperature markets, 20 cities.

  python weather_desk.py          scan tomorrow's markets, log them, open the report
  python weather_desk.py --site   same, but writes site/index.html (used by GitHub every night)
  python weather_desk.py --demo   same report with made-up numbers (nothing is logged)

PRACTICE ONLY. It has no login and cannot place a trade.
Needs Python 3.9+ and nothing else. Run it once every evening.
"""
import csv, html, json, math, random, sys, time, urllib.error, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------- settings you can change ----------
NAME = "Weather Desk"            # your brand name
# city: (Kalshi series, weather station the market settles on, hours from UTC in standard time)
# Delete a line to drop a city.
CITIES = {
    "Atlanta": ("KXHIGHTATL", "KATL", -5),       "Austin": ("KXHIGHAUS", "KAUS", -6),
    "Boston": ("KXHIGHTBOS", "KBOS", -5),        "Chicago": ("KXHIGHCHI", "KMDW", -6),
    "Dallas": ("KXHIGHTDAL", "KDFW", -6),        "Denver": ("KXHIGHDEN", "KDEN", -7),
    "Houston": ("KXHIGHTHOU", "KHOU", -6),       "Las Vegas": ("KXHIGHTLV", "KLAS", -8),
    "Los Angeles": ("KXHIGHLAX", "KLAX", -8),    "Miami": ("KXHIGHMIA", "KMIA", -5),
    "Minneapolis": ("KXHIGHTMIN", "KMSP", -6),   "New Orleans": ("KXHIGHTNOLA", "KMSY", -6),
    "New York": ("KXHIGHNY", "KNYC", -5),        "Oklahoma City": ("KXHIGHTOKC", "KOKC", -6),
    "Philadelphia": ("KXHIGHPHIL", "KPHL", -5),  "Phoenix": ("KXHIGHTPHX", "KPHX", -7),
    "San Antonio": ("KXHIGHTSATX", "KSAT", -6),  "San Francisco": ("KXHIGHTSFO", "KSFO", -8),
    "Seattle": ("KXHIGHTSEA", "KSEA", -8),       "Washington DC": ("KXHIGHTDC", "KDCA", -5),
}
SPREAD = 3.0                     # typical forecast miss in F. A starting guess: tune it
MIN_EDGE = 0.05                  # only pick if the edge after fees is at least 5 cents
FEE_RATE = 0.07                  # check Kalshi's current fee schedule
ENOUGH_DAYS = 30                 # fewer graded days than this is marked "too early"
# ---------------------------------------------

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
NWS = "https://api.weather.gov"
HERE = Path(__file__).resolve().parent
LOG, REPORT = HERE / "weather_log.csv", HERE / "report.html"
FIELDS = ["date", "city", "ticker", "range", "forecast", "model", "market", "pick", "cost", "result", "profit"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "weather-desk-practice", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as err:
            if attempt == 2 or not (err.code == 429 or err.code >= 500):
                raise
            time.sleep(2 * (attempt + 1))


def price(m, key):
    """Price in dollars, from either of Kalshi's field styles. None if missing."""
    if m.get(key + "_dollars") not in (None, ""):
        return float(m[key + "_dollars"])
    return m[key] / 100 if m.get(key) is not None else None


def below(x, mean):
    return 0.5 * (1 + math.erf((x - mean) / (SPREAD * math.sqrt(2))))


def probability(m, mean):
    """Chance the whole-degree high lands in this market's range."""
    kind, lo, hi = m.get("strike_type"), m.get("floor_strike"), m.get("cap_strike")
    if kind == "between":
        return below(float(hi) + 0.5, mean) - below(float(lo) - 0.5, mean)
    if kind == "greater":
        return 1 - below(float(lo) + 0.5, mean)
    if kind == "greater_or_equal":
        return 1 - below(float(lo) - 0.5, mean)
    if kind == "less":
        return below(float(hi) - 0.5, mean)
    if kind == "less_or_equal":
        return below(float(hi) + 0.5, mean)
    raise ValueError(f"Unknown range type {kind!r} on {m.get('ticker')}")


def label(m):
    if m.get("yes_sub_title"):
        return m["yes_sub_title"]
    lo, hi = m.get("floor_strike"), m.get("cap_strike")
    return {"between": f"{lo} to {hi}", "greater": f"above {lo}", "less": f"below {hi}"}.get(m["strike_type"], m["ticker"])


def fee(p):
    return math.ceil(round(FEE_RATE * p * (1 - p) * 100, 6)) / 100


def analyse(markets, mean, day, city):
    rows, best = [], None
    for m in markets:
        bid, ask = price(m, "yes_bid"), price(m, "yes_ask")
        if bid is None or ask is None:
            raise ValueError("Kalshi's price fields look different from what this script expects.")
        p = probability(m, mean)
        row = dict(date=day, city=city, ticker=m["ticker"], range=label(m), forecast=mean, model=p,
                   market=(bid + ask) / 2, pick="", cost="", result="", profit="")
        row["_sort"] = float(m["floor_strike"] if m.get("floor_strike") is not None else -999)
        rows.append(row)
        for side, cost, chance in (("YES", ask, p), ("NO", 1 - bid, 1 - p)):
            if 0.01 < cost < 0.99:
                edge = chance - cost - fee(cost)
                if edge >= MIN_EDGE and (best is None or edge > best[0]):
                    best = (edge, row, side, cost)
    total = sum(r["market"] for r in rows) or 1
    for r in rows:
        r["market"] /= total                       # make the market's odds add to 100%
    if best:
        best[1]["pick"], best[1]["cost"] = best[2], best[3]
    rows.sort(key=lambda r: r.pop("_sort"))
    return rows


def local_date(city, days=0):
    offset = CITIES[city][2] if city in CITIES else -5
    return (datetime.now(timezone.utc) + timedelta(hours=offset, days=days)).date()


def scan(city):
    """Tomorrow's forecast against tomorrow's prices, for one city."""
    series, station, _ = CITIES[city]
    tomorrow = local_date(city, 1)
    lon, lat = get(f"{NWS}/stations/{station}")["geometry"]["coordinates"]
    url = get(f"{NWS}/points/{lat:.4f},{lon:.4f}")["properties"]["forecast"]
    mean = next((float(p["temperature"]) for p in get(url)["properties"]["periods"]
                 if p["isDaytime"] and p["startTime"][:10] == tomorrow.isoformat()), None)
    if mean is None:
        raise ValueError("no forecast for tomorrow yet")
    event = f"{series}-{tomorrow.strftime('%y%b%d').upper()}"
    data = get(f"{KALSHI}/markets?event_ticker={event}&limit=100")
    markets = [m for m in data.get("markets", []) if m.get("status") == "active"]
    if not markets:
        raise ValueError("tomorrow's market isn't open yet")
    return analyse(markets, mean, tomorrow.isoformat(), city)


def scan_all(cities):
    def one(city):
        try:
            return city, scan(city), None
        except (OSError, ValueError, KeyError, TypeError) as err:
            return city, [], str(err) or type(err).__name__
    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(one, cities))


def load_log():
    if not LOG.exists():
        return []
    with LOG.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for r in rows:
        r["city"] = r.get("city") or "New York"      # logs from the one-city version
        for k in ("forecast", "model", "market", "cost", "profit"):
            r[k] = float(r[k]) if r[k] != "" else ""
    return rows


def save_log(rows):
    tmp = LOG.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(LOG)


def settle(rows):
    """Fill in Kalshi's official results for finished days."""
    due = [r for r in rows if r["result"] == "" and r["date"] < local_date(r["city"]).isoformat()]
    results = {}
    for event in sorted({r["ticker"].rsplit("-", 1)[0] for r in due}):
        try:
            for m in get(f"{KALSHI}/markets?event_ticker={event}&limit=100").get("markets", []):
                results[m["ticker"]] = m.get("result")
        except (OSError, ValueError) as err:
            print(f"  Couldn't grade {event} yet: {err}")
    for r in due:
        if results.get(r["ticker"]) in ("yes", "no"):
            apply_result(r, results[r["ticker"]])


def apply_result(r, res):
    r["result"] = res
    if r["pick"]:
        won = r["pick"].lower() == res
        r["profit"] = round((1 if won else 0) - r["cost"] - fee(r["cost"]), 4)


def group(rows):
    days = {}
    for r in rows:
        days.setdefault((r["city"], r["date"]), []).append(r)
    return days


def score(rows):
    """Grade finished city-days. 'Right' = the likeliest range was the winner."""
    done = [d for d in group(rows).values() if all(r["result"] for r in d)]
    out = dict(days=len(done))
    for who in ("model", "market"):
        out[who + "_right"] = sum(max(d, key=lambda r: r[who])["result"] == "yes" for d in done)
        # Brier score: squared miss across all ranges. Lower is better.
        out[who] = sum((r[who] - (r["result"] == "yes")) ** 2 for d in done for r in d) / len(done) if done else None
    picks = [r for r in rows if r["pick"] and r["result"]]
    out.update(picks=len(picks), wins=sum(r["profit"] > 0 for r in picks),
               cost=sum(r["cost"] + fee(r["cost"]) for r in picks), profit=sum(r["profit"] for r in picks))
    return out


def pct(a, b):
    return f"{a / b:.0%}" if b else "–"


def money(x):
    return f"{'-' if x < 0 else '+'}${abs(x):.2f}"


def report(today, log, skipped, demo=False):
    e, s = html.escape, score(log)
    cards = []
    for (city, day), rows in group(today).items():
        pick = next((r for r in rows if r["pick"]), None)
        top = max(rows, key=lambda r: r["model"])
        chance = (pick["model"] if pick["pick"] == "YES" else 1 - pick["model"]) if pick else 0
        line = (f"<b class=pk>{pick['pick']} {e(pick['range'])}</b> at {pick['cost']*100:.0f}¢, model says {chance:.0%}"
                if pick else "No pick: prices look fair")
        bars = "".join(
            f"<div class=r><span>{e(r['range'])}</span><div><i class=m style='width:{r['model']*75:.1f}%'></i>{r['model']:.0%}</div>"
            f"<div><i class=k style='width:{r['market']*75:.1f}%'></i>{r['market']:.0%}</div></div>" for r in rows)
        cards.append((not pick, city, f"<details><summary><span class=t>{rows[0]['forecast']:.0f}°</span><span><strong>{e(city)}</strong><br>{line}"
                      f"<br><small>Likeliest: {e(top['range'])} ({top['model']:.0%})</small></span></summary><div class=b>"
                      f"<p><small><i class='m q'></i> model <i class='k q'></i> market</small></p>{bars}</div></details>"))
    cards = "".join(c[2] for c in sorted(cards))
    if not s["days"]:
        verdict, detail = "No results yet", "Grades fill in the day after each market closes. Run this every evening."
    else:
        dates = len({r["date"] for r in log if r["result"]})
        early = dates < ENOUGH_DAYS
        ahead = s["model"] < s["market"]
        verdict = f"{'Ahead' if ahead else 'Behind'} after {dates} day{'' if dates == 1 else 's'}" if early else "Beating the market" if ahead else "Not beating the market"
        detail = f"Average miss {s['model']:.3f} vs the market's {s['market']:.3f}. Lower is better." + (f" Too early to trust: wait for {ENOUGH_DAYS} days." if early else "")
    rows = ""
    for city in sorted({r["city"] for r in log}):
        c = score([r for r in log if r["city"] == city])
        if c["days"]:
            tag = "<br><small>too early</small>" if c["days"] < ENOUGH_DAYS else ""
            rows += (f"<tr><td>{e(city)}{tag}</td><td>{pct(c['model_right'], c['days'])}<br><small>{c['model_right']}/{c['days']}</small></td>"
                     f"<td>{pct(c['market_right'], c['days'])}</td><td>{c['wins']}/{c['picks']}</td><td class={'w' if c['profit'] >= 0 else 'l'}>{money(c['profit'])}</td></tr>")
    board = (f"<table><tr><th>City</th><th>Model right</th><th>Market right</th><th>Picks won</th><th>Profit</th></tr>{rows}</table>" if rows else "")
    recent = [r for r in log if r["pick"] and r["result"]]
    recent = "".join(f"<tr><td>{e(r['date'][5:])}</td><td>{e(r['city'])}</td><td>{r['pick']} {e(r['range'])}</td><td class={'w' if r['profit'] > 0 else 'l'}>{money(r['profit'])}</td></tr>"
                     for r in sorted(recent, key=lambda r: r["date"], reverse=True)[:40])
    recent = f"<h2>Latest graded picks</h2><table><tr><th>Day</th><th>City</th><th>Pick</th><th>Result</th></tr>{recent}</table>" if recent else ""
    skip = "<p><small>Skipped: " + "; ".join(f"{e(c)} ({e(p)})" for c, p in skipped) + "</small></p>" if skipped else ""
    note = "<p class=demo>Demo: every number on this page is made up.</p>" if demo else ""
    now = datetime.now(timezone.utc) - timedelta(hours=5)
    updated = f"{now:%b} {now.day}, {now:%I:%M %p} EST"
    n = sum(bool(r["pick"]) for r in today)
    day = min((r["date"] for r in today), default="")
    return f"""<!DOCTYPE html><html lang=en><meta charset=utf-8><meta name=viewport content="width=device-width">
<title>{e(NAME)}</title><style>
*{{box-sizing:border-box}}body{{margin:0;font:16px/1.45 system-ui,sans-serif;background:#fff;color:#12202e}}p{{margin:4px 0}}
header{{background:#0d5c75;color:#fff;padding:26px 20px}}main,header>div{{max-width:860px;margin:auto}}main{{padding:4px 20px 40px}}
h1{{font-size:34px;line-height:1.1;margin:6px 0 10px}}h2{{font-size:22px;margin:32px 0 8px}}small{{color:#50616e;font-size:13px}}
.demo{{background:#ffd84d;margin:0;padding:8px 20px;font-weight:600}}
.s{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin-top:18px}}.s b{{display:block;font-size:25px;line-height:1.2}}.s p{{font-size:14px}}
.g{{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));column-gap:28px;align-items:start}}
details{{border-bottom:1px solid #d8e0e5}}summary{{display:flex;gap:14px;padding:12px 0;cursor:pointer;list-style:none}}summary::-webkit-details-marker{{display:none}}
.t{{font-size:30px;font-weight:700;line-height:1.1;width:62px;flex:none;color:#0d5c75}}.pk{{color:#b93a15}}.b{{padding:0 0 16px}}
.r{{margin:9px 0;font-size:14px}}.r div{{display:flex;align-items:center;gap:8px;height:18px}}i{{height:11px;display:inline-block}}.m{{background:#e4572e}}.k{{background:#9db4c0}}.q{{width:11px}}
table{{width:100%;border-collapse:collapse;font-size:15px}}td,th{{text-align:left;vertical-align:top;padding:8px 6px 8px 0;border-bottom:1px solid #d8e0e5}}th{{font-size:13px}}.w{{color:#08703f}}.l{{color:#b3261e}}
</style>{note}<header><div><p>{e(NAME)} · updated {updated}</p><h1>{verdict}</h1><p>{detail}</p>
<div class=s><p><b>{pct(s['model_right'], s['days'])}</b>right range ({s['model_right']}/{s['days']})<br>market {pct(s['market_right'], s['days'])}</p><p><b>{s['wins']}/{s['picks']}</b>practice picks won</p><p><b>{money(s['profit'])}</b>on ${s['cost']:.2f} of practice picks, after fees</p></div></div></header>
<main><h2>{n} pick{'' if n == 1 else 's'} for {e(day) or 'tomorrow'}</h2><p><small>Tap a city to see every range.</small></p><div class=g>{cards}</div>{skip}
<h2>Scorecard by city</h2>{board or '<p>Nothing graded yet.</p>'}{recent}
<p style="margin-top:28px"><small>Practice picks at 1 contract each. Not financial advice. Forecasts: National Weather Service. Prices and results: Kalshi. Not affiliated with either.</small></p></main></html>"""


def demo_data():
    """Made-up days where the market is slightly smarter than the model."""
    rnd, log, today = random.Random(7), [], []
    for city in CITIES:
        base = rnd.randint(38, 72)
        for d in range(13):
            mean = base + rnd.randint(-6, 6)
            view, c = mean + rnd.gauss(0, 1.2), mean - mean % 2
            markets = [dict(strike_type="less", cap_strike=c - 4)]
            markets += [dict(strike_type="between", floor_strike=c - 4 + 2 * i, cap_strike=c - 3 + 2 * i) for i in range(4)]
            markets += [dict(strike_type="greater", floor_strike=c + 3)]
            for i, m in enumerate(markets):
                p = round(probability(m, view) * 100)
                m.update(ticker=f"DEMO-{i}", yes_bid=max(p - 1, 1), yes_ask=min(p + 1, 99))
            rows = analyse(markets, mean, f"2026-01-{d + 5:02d}", city)
            if d == 12:
                today += rows
                continue
            high = round(view + rnd.gauss(0, SPREAD))
            win = 0 if high < c - 4 else 5 if high > c + 3 else 1 + (high - c + 4) // 2
            for i, r in enumerate(rows):
                apply_result(r, "yes" if i == win else "no")
            log += rows
    return today, log


def main():
    if "--demo" in sys.argv:
        out = HERE / "report_demo.html"
        out.write_text(report(*demo_data(), [], demo=True), encoding="utf-8")
    else:
        log = load_log()
        print("Grading finished days...")
        settle(log)
        save_log(log)
        seen = {(r["city"], r["date"]) for r in log}
        # the first scan of each day counts; no do-overs
        todo = [c for c in CITIES if (c, local_date(c, 1).isoformat()) not in seen]
        print(f"Scanning {len(todo)} cities (about a minute)..." if todo else "Tomorrow is already logged.")
        skipped = []
        for city, rows, problem in scan_all(todo):
            log += rows
            if problem:
                skipped.append((city, problem))
                print(f"  Skipped {city}: {problem}")
        save_log(log)
        today = [r for r in log if r["city"] in CITIES and r["date"] == local_date(r["city"], 1).isoformat()]
        if not today and not log:
            raise ValueError("no city could be scanned. The reasons are listed above.")
        out = HERE / "site" / "index.html" if "--site" in sys.argv else REPORT
        out.parent.mkdir(exist_ok=True)
        out.write_text(report(today, log, skipped), encoding="utf-8")
    print("Report saved:", out)
    if "--site" not in sys.argv:
        webbrowser.open(out.as_uri())


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"Couldn't finish the scan: {err}")
