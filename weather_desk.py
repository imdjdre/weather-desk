#!/usr/bin/env python3
"""
High Caller: practice forecasts for Kalshi's daily high-temperature markets, 20 cities.

  python weather_desk.py          scan tomorrow's markets, log them, open the report
  python weather_desk.py --site   same, but writes site/index.html (used by GitHub every night)
  python weather_desk.py --demo   same report with made-up numbers (nothing is logged)

PRACTICE ONLY. It has no login and cannot place a trade.
Needs Python 3.9+ and nothing else. Run it once every evening.
"""
import csv, html, json, math, random, subprocess, sys, time, urllib.error, urllib.request, webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---------- settings you can change ----------
NAME = "High Caller"            # your brand name
DISCORD = ""                     # paste your Discord invite link here to show a Join button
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
SPREAD = 3.0                     # only used for the made-up demo
EXTRA_MISS = 1.0                 # added to the official spread, which is rounded and can be too sure of itself
MIN_EDGE = 0.10                  # only call it if the edge after fees is at least 10 cents
MAX_GAP = 0.35                   # if we are further than this from the market, assume we are wrong: no call
MIN_CHANCE = 0.60                # never call something we think probably won't happen
FEE_RATE = 0.07                  # check Kalshi's current fee schedule
SCORE_FROM = "2026-12-16"        # first scored day
SAFE_CHANCE = 0.85               # safe picks: our odds must be at least this
SAFE_PRICE = (0.80, 0.90, 0.97)  # safe from 80 to 90 cents, mini safe from 90 to 97 cents
LEARN_DAYS = 14                  # full days of real temperatures before a city corrects itself
ENOUGH_DAYS = 30                 # fewer graded days than this is marked "too early"
# ---------------------------------------------

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
NWS = "https://api.weather.gov"
IEM = "https://mesonet.agron.iastate.edu/api/1"   # serves the National Blend of Models by station
HERE = Path(__file__).resolve().parent
LOG, REPORT = HERE / "weather_log.csv", HERE / "report.html"
NEWS = HERE / "news.json"         # the 5:30 PM score and 8:30 PM picks announcements
HOURS = HERE / "hourly_log.csv"   # what each source said, hour by hour, and what really happened
FIELDS = ["date", "city", "ticker", "range", "forecast", "spread", "model", "market", "pick", "cost", "result", "profit", "safe", "safe_cost"]


def get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "weather-desk/1.0 github.com/imdjdre/weather-desk", "Accept": "application/json"})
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


def below(x, mean, spread):
    return 0.5 * (1 + math.erf((x - mean) / (spread * math.sqrt(2))))


def probability(m, mean, spread=SPREAD):
    """Chance the whole-degree high lands in this market's range."""
    kind, lo, hi = m.get("strike_type"), m.get("floor_strike"), m.get("cap_strike")
    if kind == "between":
        return below(float(hi) + 0.5, mean, spread) - below(float(lo) - 0.5, mean, spread)
    if kind == "greater":
        return 1 - below(float(lo) + 0.5, mean, spread)
    if kind == "greater_or_equal":
        return 1 - below(float(lo) - 0.5, mean, spread)
    if kind == "less":
        return below(float(hi) - 0.5, mean, spread)
    if kind == "less_or_equal":
        return below(float(hi) + 0.5, mean, spread)
    raise ValueError(f"Unknown range type {kind!r} on {m.get('ticker')}")


def label(m):
    if m.get("yes_sub_title"):
        return m["yes_sub_title"]
    lo, hi = m.get("floor_strike"), m.get("cap_strike")
    return {"between": f"{lo} to {hi}", "greater": f"above {lo}", "less": f"below {hi}"}.get(m["strike_type"], m["ticker"])


def fee(p):
    return math.ceil(round(FEE_RATE * p * (1 - p) * 100, 6)) / 100


def analyse(markets, mean, day, city, spread=SPREAD):
    rows, best, sure = [], None, None
    likeliest = max(markets, key=lambda m: probability(m, mean, spread))["ticker"]
    for m in markets:
        bid, ask = price(m, "yes_bid"), price(m, "yes_ask")
        if bid is None or ask is None:
            raise ValueError("Kalshi's price fields look different from what this script expects.")
        p = probability(m, mean, spread)
        row = dict(date=day, city=city, ticker=m["ticker"], range=label(m), forecast=mean, spread=spread, model=p,
                   market=(bid + ask) / 2, pick="", cost="", result="", profit="", safe="", safe_cost="")
        row["_sort"] = float(m["floor_strike"] if m.get("floor_strike") is not None else -999)
        rows.append(row)
        for side, cost, chance in (("YES", ask, p), ("NO", 1 - bid, 1 - p)):
            # both we and the market think it's very likely, and the price still leaves something
            if SAFE_PRICE[0] <= cost <= SAFE_PRICE[2] and chance >= SAFE_CHANCE and not (side == "NO" and m["ticker"] == likeliest):
                worth = chance - cost - fee(cost)
                if worth > 0 and (sure is None or min(chance, cost) > sure[0]):
                    sure = (min(chance, cost), row, side, cost)
        for side, cost, chance in (("YES", ask, p), ("NO", 1 - bid, 1 - p)):
            if side == "NO" and m["ticker"] == likeliest:
                continue                           # never bet against our own best guess
            if 0.01 < cost < 0.99 and chance >= MIN_CHANCE and chance - cost <= MAX_GAP:
                edge = chance - cost - fee(cost)
                if edge >= MIN_EDGE and (best is None or edge > best[0]):
                    best = (edge, row, side, cost)
    total = sum(r["market"] for r in rows) or 1
    for r in rows:
        r["market"] /= total                       # make the market's odds add to 100%
    if best:
        best[1]["pick"], best[1]["cost"] = best[2], best[3]
    if sure and not (best and best[1] is sure[1]):
        sure[1]["safe"], sure[1]["safe_cost"] = sure[2], sure[3]
    rows.sort(key=lambda r: r.pop("_sort"))
    return rows


def local_date(city, days=0):
    offset = CITIES[city][2] if city in CITIES else -5
    return (datetime.now(timezone.utc) + timedelta(hours=offset, days=days)).date()


def target_day():
    """The day to forecast: tomorrow from 8 PM Eastern, or today in the first hours after midnight.

    Any other time returns None, so every day is logged at about the same point.
    """
    now = datetime.now(timezone.utc) - timedelta(hours=5)
    return now.date() + timedelta(days=1) if now.hour >= 20 else now.date() if now.hour < 3 else None


def forecast(city, day):
    """Tomorrow's high and how far off it could be, from two official forecasts.

    1. National Blend of Models: many forecasts combined, with a spread for each station.
    2. The local National Weather Service office's forecast for the same spot.
    Where the two disagree, the spread grows and the model gets less sure.
    """
    station, zone = CITIES[city][1], timezone(timedelta(hours=CITIES[city][2]))
    # the blend files each day's high under midnight UTC at the end of that day
    stamp = (day + timedelta(days=1)).isoformat() + " 00"
    blend = next((r for r in get(f"{IEM}/mos.json?station={station}&model=NBS")["data"]
                  if str(r["ftime"]).replace("T", " ")[:13] == stamp and r.get("txn") is not None), None)
    if blend is None or blend.get("xnd") is None:
        raise ValueError("the blended forecast doesn't cover that day yet")

    lon, lat = get(f"{NWS}/stations/{station}")["geometry"]["coordinates"]
    point = get(f"{NWS}/points/{lat:.4f},{lon:.4f}")["properties"]
    local = next((float(p["temperature"]) for p in get(point["forecast"])["properties"]["periods"]
                  if p["isDaytime"] and p["startTime"][:10] == day.isoformat()), None)
    if local is None:
        raise ValueError("the local forecast doesn't cover that day yet")
    mix = float(blend["txn"])
    mean = (mix + local) / 2
    spread = math.sqrt(max(float(blend["xnd"]), 1.0) ** 2 + EXTRA_MISS ** 2 + ((mix - local) / 2) ** 2)

    # The market counts midnight to midnight. When a front comes through, the day's high can
    # happen overnight, which both daytime forecasts miss, so check those hours too.
    night = []
    for p in get(point["forecastHourly"])["properties"]["periods"]:
        t = datetime.fromisoformat(p["startTime"]).astimezone(zone)
        if t.date() == day and (t.hour < 7 or t.hour >= 19):
            night.append(float(p["temperature"]))
    overnight = bool(night) and max(night) >= mean - 2
    if night and max(night) > mean:
        mean, spread = max(night), max(spread, 2.0)
    return round(mean, 1), round(spread, 2), overnight


def scan(city):
    """Tomorrow's forecast against tomorrow's prices, for one city."""
    tomorrow = target_day()
    mean, spread, overnight = forecast(city, tomorrow)
    mean = round(mean - lean(city, load_hours()), 1)      # what it has learned about this city
    event = f"{CITIES[city][0]}-{tomorrow.strftime('%y%b%d').upper()}"
    data = get(f"{KALSHI}/markets?event_ticker={event}&limit=100")
    markets = [m for m in data.get("markets", []) if m.get("status") == "active"]
    if not markets:
        raise ValueError("that day's market isn't open")
    rows = analyse(markets, mean, tomorrow.isoformat(), city, spread)
    if overnight:                        # a high around midnight is too hard to call, so no bet
        for row in rows:
            row["pick"] = row["cost"] = row["safe"] = row["safe_cost"] = ""
    return rows


def observed(station, zone, day):
    """Every temperature the station reported that day."""
    start = datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc)
    span = f"start={start:%Y-%m-%dT%H:%M:%SZ}&end={start + timedelta(days=1):%Y-%m-%dT%H:%M:%SZ}"
    out = []
    for o in get(f"{NWS}/stations/{station}/observations?{span}")["features"]:
        c = o["properties"]["temperature"]["value"]
        out.append((o["properties"]["timestamp"], None if c is None else c * 9 / 5 + 32))
    return out


def hourly(city, day, only_actual=False):
    """Temperature for each hour of one day from several sources, plus what really happened so far.

    Each source is on its own: if one is down, the rest still show.
    """
    station, zone = CITIES[city][1], timezone(timedelta(hours=CITIES[city][2]))

    def fill(pairs):
        hours = [None] * 24
        for when, temp in pairs:
            t = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(zone)
            if t.date() == day and temp is not None:
                hours[t.hour] = temp if hours[t.hour] is None else max(hours[t.hour], temp)
        return [None if h is None else round(h, 1) for h in hours]

    highs = {}

    def mos(model):
        rows = get(f"{IEM}/mos.json?station={station}&model={model}")["data"]
        if model == "NBS":
            stamp = (day + timedelta(days=1)).isoformat() + " 00"
            highs["nbm"] = next((float(r["txn"]) for r in rows if str(r["ftime"]).replace("T", " ")[:13] == stamp
                                 and r.get("txn") is not None), None)
        return [(str(r["ftime"]).replace(" ", "T")[:16] + ":00+00:00", r.get("tmp")) for r in rows]

    f = lambda c: None if c is None else c * 9 / 5 + 32
    if only_actual:
        return {"actual": fill(observed(station, zone, day))}
    lon, lat = get(f"{NWS}/stations/{station}")["geometry"]["coordinates"]
    sources = {
        "nws": lambda: [(p["startTime"], float(p["temperature"])) for p in
                        get(get(f"{NWS}/points/{lat:.4f},{lon:.4f}")["properties"]["forecastHourly"])["properties"]["periods"]],
        "nbm": lambda: mos("NBS"),
        "lamp": lambda: mos("LAV"),
        "yr": lambda: [(p["time"], f(p["data"]["instant"]["details"]["air_temperature"])) for p in
                       get(f"https://api.met.no/weatherapi/locationforecast/2.0/compact?lat={lat:.4f}&lon={lon:.4f}")["properties"]["timeseries"]],
        "actual": lambda: observed(station, zone, day),
    }
    out = {}
    for name, load in sources.items():
        try:
            out[name] = fill(load())
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {city}: no {name} hourly data ({err})")
    out = {k: v for k, v in out.items() if any(x is not None for x in v)}
    if highs.get("nbm") is not None and "nbm" in out:
        out["nbm_high"] = highs["nbm"]
    return out


def hourly_all(today):
    def one(item):
        try:
            return item[0], hourly(item[0], datetime.fromisoformat(item[1]).date())
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {item[0]}: no hourly data ({err})")
            return item[0], {}
    with ThreadPoolExecutor(4) as pool:
        return dict(pool.map(one, sorted({(r["city"], r["date"]) for r in today})))


def load_hours():
    if not HOURS.exists():
        return {}
    with HOURS.open(newline="", encoding="utf-8") as fh:
        return {(r["date"], r["city"], r["source"]): dict(high=float(r["high"]) if r["high"] else None,
                hours=[float(r[f"h{i}"]) if r[f"h{i}"] else None for i in range(24)]) for r in csv.DictReader(fh)}


def save_hours(book):
    tmp = HOURS.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "city", "source", "high"] + [f"h{i}" for i in range(24)])
        for (d, c, src), v in sorted(book.items()):
            w.writerow([d, c, src, "" if v["high"] is None else v["high"]] + ["" if x is None else x for x in v["hours"]])
    tmp.replace(HOURS)


def remember(today, hours):
    """Keep the first forecast each source made for a day, and fill in real temperatures as they arrive."""
    book = load_hours()

    def add_actual(day, city, new):
        old = book.get((day, city, "actual"), {"hours": [None] * 24})["hours"]
        merged = [max((x for x in pair if x is not None), default=None) for pair in zip(old, new)]
        if any(x is not None for x in merged):
            book[day, city, "actual"] = dict(high=max(x for x in merged if x is not None), hours=merged)

    dates = {r["city"]: r["date"] for r in today}
    for city, data in hours.items():
        for src in ("nws", "nbm", "lamp", "yr"):
            if src in data and (dates[city], city, src) not in book:
                known = [x for x in data[src] if x is not None]
                book[dates[city], city, src] = dict(high=data["nbm_high"] if src == "nbm" and "nbm_high" in data else max(known), hours=data[src])
        if "actual" in data:
            add_actual(dates[city], city, data["actual"])

    # finish days the page has moved on from
    def finish(key):
        try:
            return key, hourly(key[1], datetime.fromisoformat(key[0]).date(), only_actual=True)["actual"]
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {key[1]} {key[0]}: couldn't finish the real temperatures ({err})")
            return key, None
    oldest = (datetime.now(timezone.utc) - timedelta(days=3)).date().isoformat()
    open_days = {(d, c) for d, c, src in book if d >= oldest and c in CITIES and d != dates.get(c)}
    open_days = [k for k in open_days if (*k, "actual") not in book or book[*k, "actual"]["hours"][23] is None]
    with ThreadPoolExecutor(4) as pool:
        for (d, c), new in pool.map(finish, sorted(open_days)):
            if new:
                add_actual(d, c, new)
    save_hours(book)
    return book


def live(rows, book, hours):
    """Update one city's odds with the real temperatures so far. This never changes the call."""
    city, day = rows[0]["city"], rows[0]["date"]
    real = book.get((day, city, "actual"), {"hours": [None] * 24})["hours"]
    seen = [i for i, x in enumerate(real) if x is not None]
    if not seen:
        return None
    now, so_far = seen[-1], max(real[i] for i in seen)
    first = [book[k]["hours"] for k in ((day, city, x) for x in ("nws", "lamp", "yr")) if k in book]
    fresh = [hours.get(city, {})[x] for x in ("nws", "lamp", "yr") if x in hours.get(city, {})]

    def mean_at(sets, i):
        v = [h[i] for h in sets if h[i] is not None]
        return sum(v) / len(v) if v else None
    misses = [real[i] - mean_at(first, i) for i in seen[-3:] if mean_at(first, i) is not None]
    miss = sum(misses) / len(misses) if misses else 0
    ahead = {}
    for i in range(now + 1, 24):
        v = mean_at(fresh, i)
        if v is None:
            v = mean_at(first, i)
        if v is not None:
            ahead[i] = v + miss * 0.5 * 0.8 ** (i - now)      # today's miss fades as the hours go by
    if ahead:
        peak = max(ahead, key=ahead.get)
        rest, wobble = ahead[peak], min(rows[0]["spread"], 0.7 + 0.16 * (peak - now))
    else:
        rest, wobble = -999.0, 1.0

    def at_most(x):                       # chance the day's high ends up at x or lower
        return below(x + 0.5, rest, wobble) * below(x + 0.5, so_far, 0.6)
    import re
    odds = []
    for r in rows:
        n = [int(x) for x in re.findall(r"-?\d+", r["range"])]
        low = "below" in r["range"] or "under" in r["range"]
        high = "above" in r["range"] or "over" in r["range"]
        exact = "or " in r["range"]
        if low:
            odds.append(at_most(n[0] if exact else n[0] - 1))
        elif high:
            odds.append(1 - at_most(n[0] - 1 if exact else n[0]))
        else:
            odds.append(at_most(n[-1]) - at_most(n[0] - 1))
    pick = next((i for i, r in enumerate(rows) if r["pick"]), None)
    sure = next((i for i, r in enumerate(rows) if r["safe"]), None)
    return dict(safe=None if sure is None else odds[sure] if rows[sure]["safe"] == "YES" else 1 - odds[sure],
                hour=now, so_far=round(so_far, 1), high=round(max(so_far, rest), 1),
                pick=None if pick is None else odds[pick] if rows[pick]["pick"] == "YES" else 1 - odds[pick])


def lean(city, book):
    """How warm or cold our two main forecasts have run in this city, as degrees to subtract.

    Uses the last 45 full days, waits for LEARN_DAYS of them, trusts small samples less,
    and never moves a forecast by more than 2 degrees.
    """
    misses = []
    for (d, c, src), v in sorted(book.items()):
        if c == city and src == "actual" and sum(x is not None for x in v["hours"]) >= 22:
            if not 8 <= max(range(24), key=lambda i: -999 if v["hours"][i] is None else v["hours"][i]) <= 19:
                continue                 # overnight highs would teach it the wrong lesson
            both = [book.get((d, c, s)) for s in ("nws", "nbm")]
            if all(b and b["high"] is not None for b in both):
                misses.append(sum(b["high"] for b in both) / 2 - v["high"])
    misses = misses[-45:]
    if len(misses) < LEARN_DAYS:
        return 0.0
    return round(max(-2.0, min(2.0, sum(misses) / len(misses) * len(misses) / (len(misses) + 10))), 1)


def full_days(book):
    """The most full days of real temperatures saved for any one city."""
    n = {}
    for (d, c, src), v in book.items():
        if src == "actual" and sum(x is not None for x in v["hours"]) >= 22:
            n[c] = n.get(c, 0) + 1
    return max(n.values(), default=0)


def price_now(today):
    """What each bet costs right now on Kalshi. Returns {ticker: (cost of Yes, cost of No)}, or None if closed."""
    events = sorted({r["ticker"].rsplit("-", 1)[0] for r in today if r["pick"] or r["safe"]})

    def one(event):
        out = {}
        try:
            for m in get(f"{KALSHI}/markets?event_ticker={event}&limit=100").get("markets", []):
                bid, ask = price(m, "yes_bid"), price(m, "yes_ask")
                out[m["ticker"]] = (ask, 1 - bid) if m.get("status") == "active" and bid is not None and ask is not None else None
        except (OSError, ValueError, KeyError) as err:
            print(f"  No live price for {event}: {err}")
        return out
    prices = {}
    with ThreadPoolExecutor(4) as pool:
        for part in pool.map(one, events):
            prices.update(part)
    return prices


def price_check(row, side, locked, prices, chance):
    """Is the bet still worth its price? This never changes the bet or the record."""
    if not prices or row["ticker"] not in prices:
        return None
    both = prices[row["ticker"]]
    cost = both and both[0 if side == "YES" else 1]
    if not both or not 0.01 < cost < 0.99:
        return dict(now=None, say="closed")
    if chance <= 0.35:
        say = "losing"
    elif cost < locked - 0.15:
        say = "dropped"                    # bettors have turned against it, which usually means news
    elif cost > locked + 0.07 or chance - cost - fee(cost) < 0.03:
        say = "up" if cost > locked else "thin"
    else:
        say = "good"
    return dict(now=cost, say=say)


def eastern():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York"))
    except Exception:                      # no time zone list on this computer
        return datetime.now(timezone.utc) - timedelta(hours=5)


def announce(today, book):
    """Write each announcement once: the score after 5:30 PM, tomorrow's picks after 8:30 PM."""
    try:
        news = json.loads(NEWS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        news = []
    picks = [r for r in today if r["pick"]]
    if not picks:
        return news
    now, day = eastern(), datetime.fromisoformat(picks[0]["date"])
    clock, name = now.hour * 60 + now.minute, f"{day:%A}, {day:%b} {day.day}"
    say = lambda r, side: f"{side.title()} on {r['range']}"
    new = None
    if day.date() > now.date() and clock >= 20 * 60 + 30 or day.date() == now.date() and clock < 180:
        lines = [f"{r['city']}: {say(r, r['pick'])}" for r in sorted(picks, key=lambda r: r["city"])]
        safe = [f"{r['city']}: {say(r, r['safe'])}" for r in today if r["safe"]]
        new = dict(id=f"{picks[0]['date']}-picks", at="8:30 PM", title=f"{name} picks are up",
                   short=f"{len(picks)} bet{'s' * (len(picks) != 1)}" + (f" and {len(safe)} safer pick{'s' * (len(safe) != 1)}" if safe else ""),
                   post="\n".join([f"{NAME} picks for {name}", "", *lines, *(["", "Safer picks:", *safe] if safe else []), "", "Practice picks. We post every miss."]))
    elif day.date() == now.date() and clock >= 17 * 60 + 30:
        groups, rows = {0: [], 1: [], 2: []}, group(today)
        for r in picks:
            now_live = live(rows[r["city"], r["date"]], book, {})
            c = now_live["pick"] if now_live else 0.5
            groups[0 if c >= 0.65 else 1 if c >= 0.35 else 2].append(r["city"])
        words = ["looking good", "too close to call", "in trouble"]
        short = ", ".join(f"{len(v)} {words[k]}" for k, v in groups.items() if v)
        new = dict(id=f"{picks[0]['date']}-score", at="5:30 PM", title=f"{name} score so far", short=short,
                   post="\n".join([f"{NAME} score for {name}", "", *(f"{words[k].capitalize()}: {', '.join(v)}" for k, v in groups.items() if v),
                                   "", "Not final until Kalshi posts the official highs. Practice picks."]))
    if new and all(n["id"] != new["id"] for n in news):
        news = ([new] + news)[:6]
        NEWS.write_text(json.dumps(news, indent=1), encoding="utf-8")
    return news


def safe_record(log):
    """Safe picks are graded on their own, so easy wins never pad the main record."""
    done = [r for r in log if r["safe"] and r["result"]]
    won = [r["safe"].lower() == r["result"] for r in done]
    return dict(n=len(done), wins=sum(won), profit=sum((1 if w else 0) - r["safe_cost"] - fee(r["safe_cost"]) for w, r in zip(won, done)))


def previous(log, current, book):
    """The bets from the day before the one on the page: live status until graded, then the result."""
    days = sorted({r["date"] for r in log if r["date"] < current})
    if not days:
        return None
    out = []
    for (city, _), rows in group([r for r in log if r["date"] == days[-1]]).items():
        p = next((r for r in rows if r["pick"]), None)
        if p:
            now = live(rows, book, {}) if book and not p["result"] else None
            out.append(dict(city=city, side=p["pick"], range=p["range"], cost=p["cost"], f=rows[0]["forecast"],
                            won=None if not p["result"] else p["profit"] > 0, live=now and now["pick"]))
    return dict(date=days[-1], bets=out) if out else None


def leaderboard(book, log):
    """How far off each source's high was, on days with a full set of real temperatures."""
    full = {(d, c): v["high"] for (d, c, src), v in book.items() if src == "actual" and sum(x is not None for x in v["hours"]) >= 22}
    misses = {}
    for (d, c, src), v in book.items():
        if src != "actual" and (d, c) in full and v["high"] is not None and (src == "nbm" or sum(x is not None for x in v["hours"]) >= 20):
            misses.setdefault(src, []).append(v["high"] - full[d, c])
    for (c, d), rows in group(log).items():
        if (d, c) in full:
            misses.setdefault("ours", []).append(rows[0]["forecast"] - full[d, c])
    return [dict(source=k, n=len(v), off=sum(map(abs, v)) / len(v), lean=sum(v) / len(v)) for k, v in misses.items()]


def check(city):
    """Outside scanning hours: make sure the forecasts still load. Nothing is logged."""
    try:
        return city, *forecast(city, local_date(city, 1))
    except (OSError, ValueError, KeyError, TypeError) as err:
        return city, None, str(err) or type(err).__name__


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
        r["safe"] = r.get("safe") or ""
        for k in ("forecast", "spread", "model", "market", "cost", "profit", "safe_cost"):
            r[k] = float(r[k]) if r.get(k) not in (None, "") else ""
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


def report(today, log, skipped, demo=False, hours=None, book=None, prices=None, news=None):
    if not demo:
        log = [r for r in log if r["date"] >= SCORE_FROM]
    days = {}
    for r in log:
        days.setdefault(r["date"], []).append(r)
    daily = [dict(date=d, **score(days[d])) for d in sorted(days)]
    cities = []
    for (city, day), rows in group(today).items():
        live_day = demo or day >= SCORE_FROM          # no calls or links for the test run
        p = next((r for r in rows if r["pick"] and live_day), None)
        f = next((r for r in rows if r["safe"] and live_day), None)
        now = live(rows, book, hours or {}) if book and live_day else None
        odds = lambda r, side: r["model"] if side == "YES" else 1 - r["model"]
        check_p = p and price_check(p, p["pick"], p["cost"], prices, now["pick"] if now else odds(p, p["pick"]))
        check_f = f and price_check(f, f["safe"], f["safe_cost"], prices, now["safe"] if now else odds(f, f["safe"]))
        cities.append(dict(safe=f and dict(check=check_f, side=f["safe"], range=f["range"], cost=f["safe_cost"], model=f["model"], mini=f["safe_cost"] >= SAFE_PRICE[1]),
                           city=city, date=day, f=rows[0]["forecast"],
                           event="" if demo or not live_day else rows[0]["ticker"].rsplit("-", 1)[0].lower(),
                           live=now,
                           rows=[dict(range=r["range"], model=r["model"], market=r["market"]) for r in rows],
                           pick=p and dict(check=check_p, side=p["pick"], range=p["range"], cost=p["cost"], model=p["model"])))
    board = [dict(city=c, **score([r for r in log if r["city"] == c])) for c in sorted({r["city"] for r in log})]
    graded = sorted((r for r in log if r["pick"] and r["result"]), key=lambda r: r["date"], reverse=True)
    clock = datetime.now(timezone.utc) - timedelta(hours=5)
    data = dict(today=sorted(cities, key=lambda c: c["city"]), score=score(log), daily=[d for d in daily if d["days"]],
                board=[b for b in board if b["days"]], skipped=skipped, start=SCORE_FROM, enough=ENOUGH_DAYS, demo=demo,
                recent=[{k: r[k] for k in ("date", "city", "pick", "range", "profit")} for r in graded[:30]],
                discord=DISCORD, fee=FEE_RATE, hours=hours or {}, safe=safe_record(log), news=(news or [])[:2], prev=previous(log, max((r["date"] for r in today), default=""), book), learned=full_days(book) if book else 0, need=LEARN_DAYS, board2=leaderboard(book, log) if book else [], updated=f"{clock:%B} {clock.day}, {clock:%I:%M %p} EST")
    page = PAGE.replace("__NAME__", html.escape(NAME))
    page = page.replace("__BANNER__", '<p class="demo">Demo: every number on this page is made up.</p>' if demo else "")
    return page.replace("__GEO__", GEO).replace("__DATA__", json.dumps(data).replace("<", "\\u003c"))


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
        # the first version of the model had a bug, so its rows (no spread) are dropped and never scored
        log = [r for r in load_log() if r["spread"] != ""]
        print("Grading finished days...")
        settle(log)
        save_log(log)
        seen = {(r["city"], r["date"]) for r in log}
        # the first scan of each day counts; no do-overs
        day = target_day()
        todo = [c for c in CITIES if (c, day.isoformat()) not in seen] if day else []
        print(f"Scanning {len(todo)} cities (about a minute)..." if todo else "Nothing new to scan right now. Refreshing the page.")
        skipped = []
        for city, rows, problem in scan_all(todo):
            log += rows
            if problem:
                skipped.append((city, problem))
                print(f"  Skipped {city}: {problem}")
        save_log(log)
        latest = max((r["date"] for r in log), default="")
        today = [r for r in log if r["city"] in CITIES and r["date"] == latest]
        if not today and not log:
            raise ValueError("no city could be scanned. The reasons are listed above.")
        out = HERE / "site" / "index.html" if "--site" in sys.argv else REPORT
        out.parent.mkdir(exist_ok=True)
        print("Loading hourly forecasts...")
        hours = hourly_all(today)
        book = remember(today, hours)
        out.write_text(report(today, log, skipped, hours=hours, book=book, prices=price_now(today),
                              news=announce(today, book)), encoding="utf-8")
        if "--site" in sys.argv:          # GitHub's save step commits whatever is staged
            subprocess.run(["git", "add", *(x.name for x in (HOURS, NEWS) if x.exists())], cwd=HERE, check=False)
        if "--site" in sys.argv:
            if day:
                lines = [f"{c} | {rows[0]['forecast']} | {rows[0]['spread']} | " + (next((r["pick"] + " " + r["range"] for r in rows if r["pick"]), "no call"))
                         for (c, _), rows in group(today).items()] + [f"{c} | SKIPPED | {p}" for c, p in skipped]
            else:
                with ThreadPoolExecutor(4) as pool:
                    lines = [" | ".join(map(str, x)) for x in pool.map(check, CITIES)]
            print("\n".join(lines))
            (out.parent / "check.html").write_text("<pre>" + html.escape("\n".join(lines)) + "</pre>", encoding="utf-8")
    print("Report saved:", out)
    if "--site" not in sys.argv:
        webbrowser.open(out.as_uri())


# ---------- the web page ----------
GEO = r'''{"st":{"TX":"M372,351L396,352L426,354L424,398L429,403L438,404L452,411L454,409L462,413L463,416L467,413L472,417L475,414L476,419L481,414L485,415L492,420L499,415L512,413L520,418L526,421L529,423L535,423L535,435L535,458L540,463L540,467L545,476L546,484L542,490L543,502L539,507L541,510L535,511L522,517L527,513L522,514L524,509L518,511L520,519L523,519L510,530L492,539L480,548L475,555L470,566L470,574L473,587L470,576L470,569L472,560L480,546L489,541L484,542L477,547L474,553L469,552L473,556L469,564L468,576L471,592L474,595L467,597L464,593L452,592L440,585L434,584L431,574L428,570L428,559L420,552L419,548L412,541L410,534L406,526L405,522L398,513L394,511L390,506L378,505L366,505L361,517L357,522L353,521L348,517L337,511L330,504L328,498L328,492L323,480L316,475L306,463L302,460L299,454L296,452L295,447L339,451L363,453L367,408L371,351Z","CA":"M33,160L84,175L100,179L83,246L157,356L156,359L160,370L163,374L154,380L152,389L148,392L147,400L150,401L149,407L145,407L99,402L98,398L99,388L97,382L86,370L82,369L82,362L76,362L70,357L65,349L55,345L49,344L46,340L50,328L46,325L47,321L42,313L37,300L35,296L36,289L40,286L38,281L35,281L31,274L32,267L33,261L35,266L38,270L39,265L36,257L33,260L29,255L26,253L28,250L27,243L24,240L20,229L21,219L24,216L24,209L18,197L19,193L27,184L31,173Z","GA":"M689,380L713,377L735,374L732,382L741,385L748,396L755,400L762,406L766,412L771,414L774,423L781,430L781,433L786,435L783,442L781,454L778,460L780,466L770,465L769,466L770,476L766,471L714,475L711,469L708,465L709,457L706,450L707,443L710,440L702,427Z","MA":"M871,168L884,165L903,161L909,155L914,158L909,166L917,171L922,178L929,175L931,177L920,183L918,179L915,185L913,186L911,183L910,182L905,176L899,178L871,184Z","IL":"M576,265L577,259L581,258L584,248L581,245L582,241L588,239L593,236L596,231L596,224L592,222L587,215L618,214L634,212L634,217L640,230L645,284L643,288L646,293L647,298L638,317L639,320L637,323L639,327L632,330L634,335L632,337L624,334L621,340L619,340L614,333L614,326L607,320L606,321L598,313L598,309L601,298L595,296L591,297L590,290L578,280L576,273Z","CO":"M277,237L333,244L361,247L395,249L394,272L390,341L372,339L349,338L315,334L265,328L268,299Z","NV":"M100,179L122,185L149,191L198,201L176,313L173,331L170,335L167,331L160,331L158,345L159,353L157,356L83,246Z","FL":"M711,469L714,475L766,471L770,476L769,466L770,465L780,466L783,476L787,486L795,500L806,514L807,522L812,529L820,544L823,554L824,575L822,574L822,583L820,586L807,590L801,578L793,574L792,575L785,563L780,559L781,555L778,557L766,543L771,533L765,530L767,534L765,537L762,533L764,517L762,510L759,505L755,505L746,498L745,495L740,491L732,487L727,487L726,492L723,492L716,497L712,498L714,501L707,500L706,494L696,488L689,486L681,486L664,490L666,486L665,481L660,477L661,474L694,471Z","MN":"M479,71L511,71L511,62L516,64L520,77L531,79L532,81L540,78L551,82L553,87L555,84L563,87L566,91L577,86L578,89L588,88L596,91L582,98L573,106L570,109L559,119L560,121L556,122L556,136L551,139L548,147L551,150L550,154L549,166L554,170L557,170L564,175L565,178L572,182L576,187L576,193L549,194L516,195L491,195L491,154L484,147L489,140L489,131L486,123L485,102L481,89L481,78Z","LA":"M535,435L589,433L591,436L591,445L595,448L590,451L593,453L584,467L585,473L582,473L583,479L619,477L618,485L625,495L619,499L624,502L626,498L628,501L627,507L623,508L626,513L632,514L635,518L634,522L624,516L620,515L613,521L608,515L601,523L598,520L590,517L584,508L579,509L579,506L574,508L575,511L571,513L554,508L541,510L539,507L543,502L542,490L546,484L545,476L540,467L540,463L535,458Z","NY":"M768,200L776,192L780,186L777,182L775,176L784,172L796,170L800,172L809,169L817,162L819,161L817,154L819,152L815,150L815,146L820,141L829,128L832,124L858,118L859,127L862,134L861,140L864,145L864,149L867,150L871,168L871,184L874,201L872,206L874,208L877,208L891,204L895,200L900,202L886,213L872,219L869,216L870,209L855,204L850,202L847,197L841,192L800,201L769,206Z","OK":"M372,339L390,341L433,343L459,344L489,344L523,344L523,355L527,381L526,421L520,418L512,413L499,415L492,420L485,415L481,414L476,419L475,414L472,417L467,413L463,416L462,413L454,409L452,411L438,404L429,403L424,398L426,354L396,352L372,351Z","PA":"M756,209L768,200L769,206L800,201L841,192L847,197L850,202L855,204L850,214L852,216L850,221L854,226L861,231L851,241L845,245L816,251L782,257L765,260L761,239Z","AZ":"M145,407L149,407L150,401L147,400L148,392L152,389L154,380L163,374L160,370L156,359L157,356L159,353L158,345L160,331L167,331L170,335L173,331L176,313L203,318L239,324L265,328L247,456L208,450L172,429L142,412Z","WA":"M184,36L171,92L171,102L139,95L136,96L123,95L118,96L112,94L103,95L98,91L94,90L86,91L79,87L80,80L77,74L71,70L66,69L64,65L66,57L71,54L67,51L68,34L66,30L66,23L70,20L77,27L90,33L95,33L97,39L92,52L96,52L98,42L102,38L101,27L102,21L99,19L100,14L140,25Z"},"land":"M780,466L783,476L787,486L795,500L806,514L807,522L812,529L820,544L823,554L824,575L822,574L822,583L820,586L807,590L801,578L793,574L792,575L785,563L780,559L781,555L778,557L766,543L771,533L765,530L767,534L765,537L762,533L764,517L762,510L759,505L755,505L746,498L745,495L740,491L732,487L727,487L726,492L723,492L716,497L712,498L714,501L707,500L706,494L696,488L689,486L681,486L664,490L656,488L653,482L652,490L646,489L644,491L636,490L625,495L619,499L624,502L626,498L628,501L627,507L623,508L626,513L632,514L635,518L634,522L624,516L620,515L613,521L608,515L601,523L598,520L590,517L584,508L579,509L579,506L574,508L575,511L571,513L554,508L541,510L535,511L522,517L527,513L522,514L524,509L518,511L520,519L523,519L510,530L492,539L480,548L475,555L470,566L470,574L473,587L470,576L470,569L472,560L480,546L489,541L484,542L477,547L474,553L469,552L473,556L469,564L468,576L471,592L474,595L467,597L464,593L452,592L440,585L434,584L431,574L428,570L428,559L420,552L419,548L412,541L410,534L406,526L405,522L398,513L394,511L390,506L378,505L366,505L361,517L357,522L353,521L348,517L337,511L330,504L328,498L328,492L323,480L316,475L306,463L302,460L299,454L296,452L264,448L263,458L247,456L208,450L172,429L142,412L145,407L99,402L98,398L99,388L97,382L86,370L82,369L82,362L76,362L70,357L65,349L55,345L49,344L46,340L50,328L46,325L47,321L42,313L37,300L35,296L36,289L40,286L38,281L35,281L31,274L32,267L33,261L35,266L38,270L39,265L36,257L33,260L29,255L26,253L28,250L27,243L24,240L20,229L21,219L24,216L24,209L18,197L19,193L27,184L31,173L33,160L31,157L34,146L33,140L43,126L45,121L57,92L61,81L62,75L65,71L71,70L66,69L64,65L66,57L71,54L67,51L68,34L66,30L66,23L70,20L77,27L90,33L95,33L97,39L92,52L96,52L98,42L102,38L101,27L102,21L99,19L100,14L140,25L184,36L198,39L233,46L265,52L303,57L340,62L377,66L404,68L445,70L479,71L511,71L511,62L516,64L520,77L531,79L532,81L540,78L551,82L553,87L555,84L563,87L566,91L577,86L578,89L588,88L596,91L582,98L573,106L570,109L559,119L560,121L568,120L576,115L580,116L577,123L580,120L585,123L594,117L601,116L619,101L624,100L615,112L616,117L619,112L628,114L633,121L644,121L652,115L662,114L670,111L670,118L676,118L683,115L684,121L690,126L693,124L694,128L685,127L681,129L676,127L674,131L671,128L663,127L661,130L653,131L650,135L645,139L648,134L644,135L643,138L638,140L632,153L629,157L626,166L628,166L633,159L636,157L638,151L642,148L635,165L635,174L632,181L633,185L631,195L634,206L634,212L634,217L640,230L647,231L652,228L655,224L659,216L660,205L659,198L652,184L654,180L652,175L655,168L655,160L657,155L661,154L664,148L664,156L666,158L668,153L667,146L674,142L670,138L675,133L685,135L687,138L697,140L701,147L699,149L702,154L702,162L699,166L699,169L695,171L694,177L699,180L705,171L710,168L715,172L719,186L722,191L721,200L716,199L715,207L708,222L718,225L719,224L726,227L733,223L738,223L748,213L756,209L768,200L776,192L780,186L777,182L775,176L784,172L796,170L800,172L809,169L817,162L819,161L817,154L819,152L815,150L815,146L820,141L829,128L832,124L858,118L886,111L887,105L891,102L895,103L894,99L900,86L898,83L900,74L899,67L906,48L909,48L912,52L923,46L930,50L939,80L945,80L946,87L949,90L952,88L957,95L953,99L950,106L947,104L944,110L939,114L937,110L936,118L932,114L931,110L929,120L930,123L918,131L913,138L910,150L909,155L914,158L909,166L917,171L922,178L929,175L931,177L920,183L918,179L915,185L913,186L911,183L910,182L907,181L908,191L902,193L893,197L885,198L882,203L874,208L877,208L891,204L895,200L900,202L886,213L872,219L869,216L869,217L867,221L871,222L873,237L870,247L865,257L863,259L863,254L859,254L852,250L849,246L849,246L850,244L849,249L853,252L855,258L861,263L864,270L863,280L858,288L857,301L853,301L853,292L855,284L852,285L848,276L846,279L841,274L842,271L846,271L839,266L839,259L842,252L837,254L838,263L836,269L840,279L844,284L835,282L830,278L827,280L827,274L825,279L830,279L832,283L838,283L846,287L848,300L845,299L849,305L847,309L840,305L846,310L855,308L859,316L856,317L859,323L847,333L856,330L863,329L866,335L860,344L852,345L843,343L854,347L850,356L855,353L859,354L863,350L856,361L851,361L844,365L838,370L834,377L833,384L829,383L823,386L816,392L813,399L814,404L801,419L792,424L793,427L786,435L783,442L781,454L778,460ZM826,267L828,270L826,267ZM616,351L615,352L616,351Z","lines":"M646,489L642,455L644,386L642,384L689,380L702,427L710,440L707,443L706,450L709,457L708,465L711,469L694,471L661,474L660,477L665,481L666,486L664,490M145,407L149,407L150,401L147,400L148,392L152,389L154,380L163,374L160,370L156,359L157,356L159,353L158,345L160,331L167,331L170,335L173,331L176,313L203,318L239,324L265,328L247,456M711,469L714,475L766,471L770,476L769,466L770,465L780,466M689,380L713,377L735,374L732,382L741,385L748,396L755,400L762,406L766,412L771,414L774,423L781,430L781,433L786,435M652,228L686,224L686,225L693,284L694,292L683,295L684,298L677,305L674,313L669,309L666,314L661,313L655,319L647,315L639,320L638,317L647,298L646,293L643,288L645,284L640,230M394,272L422,273L465,275L510,275L516,278L514,286L519,293L522,295L523,344L489,344L459,344L433,343L390,341M910,150L905,145L891,102M910,182L905,176L899,178L871,184L871,168L884,165L903,161L909,155M560,121L556,122L556,136L551,139L548,147L551,150L550,154L549,166L554,170L557,170L564,175L565,178L572,182L576,187L576,193L549,194L516,195L491,195L491,154L484,147L489,140L489,131L486,123L485,102L481,89L481,78L479,71M850,244L851,241L861,231L854,226L850,221L852,216L850,214L855,204L870,209L869,216M713,377L713,371L717,369L721,363L726,362L738,350L741,351L747,345L751,346L755,338L756,334L780,331L812,326L859,316M823,386L798,368L778,371L777,369L772,365L749,367L735,374M489,140L460,139L412,137L371,134L377,66M523,344L523,355L527,381L526,421L520,418L512,413L499,415L492,420L485,415L481,414L476,419L475,414L472,417L467,413L463,416L462,413L454,409L452,411L438,404L429,403L424,398L426,354L396,352L372,351L372,339M768,200L769,206L800,201L841,192L847,197L850,202L855,204M851,241L845,245L816,251L782,257L765,260L761,239L756,209M491,195L488,195L491,204L488,212L491,218L487,215L476,210L467,210L466,212L457,206L404,204L365,201L369,156L371,134M526,421L529,423L535,423L535,435L535,458L540,463L540,467L545,476L546,484L542,490L543,502L539,507L541,510M296,452L295,447L339,451L363,453L367,408L371,351L372,351M365,201L361,247M277,237L333,244L361,247L395,249L394,272L390,341L372,339L349,338L315,334L265,328L268,299L277,237L244,232L247,210L256,154L258,142L298,148L339,153L369,156M899,178L902,191L902,193M874,208L872,206L874,201L871,184M510,275L505,268L502,262L521,262L545,261L571,260L576,265L576,273L578,280L590,290L591,297L595,296L601,298L598,309L598,313L606,321L607,320L614,326L614,333L619,340L621,340L620,349L617,351L616,351M615,352L612,358L614,360L612,363L600,364L605,357L604,352L550,355L523,355M782,257L784,269L794,257L800,258L805,253L811,256L814,260L813,265L803,259L803,266L797,277L794,275L790,286L784,283L784,287L780,297L776,305L777,309L773,310L761,318L758,316L755,320L750,319L747,313L741,311L734,302L733,295L738,293L740,290L739,285L741,280L744,283L746,273L750,269L754,269L758,263L761,247L759,241L761,239M576,265L577,259L581,258L584,248L581,245L582,241L588,239L593,236L596,231L596,224L592,222L587,215L618,214L634,212M639,320L637,323L639,327L632,330L634,335L632,337L624,334L621,340M612,363L613,367L608,369L610,372L605,378L607,383L603,387L604,389L598,393L599,400L595,402L593,409L590,411L592,415L588,420L591,430L589,433L535,435M33,160L84,175L100,179L83,246L157,356M864,270L853,273L845,245M576,193L579,199L577,202L580,211L586,212L587,215M502,262L499,245L496,240L497,234L494,230L491,218M693,284L699,283L704,290L710,290L714,293L716,291L721,292L727,288L728,292L733,295M747,313L741,320L735,325L733,330L729,334L720,339L704,341L672,343L645,346L641,345L641,350L617,351M863,280L855,284M827,274L828,270M826,267L818,264L819,262L814,260M708,222L686,225M632,153L631,148L627,147L628,140L622,137L623,135L612,134L607,131L590,128L585,123M603,387L642,384M625,495L618,485L619,477L583,479L582,473L585,473L584,467L593,453L590,451L595,448L591,445L591,436L589,433M256,154L253,148L250,151L237,148L235,151L225,149L224,142L219,139L219,132L215,118L208,123L205,120L206,115L209,114L208,109L213,96L209,96L201,80L195,74L197,69L193,62L198,39M884,165L882,163L881,146L883,133L882,128L888,122L886,117L886,111M858,118L859,127L862,134L861,140L864,145L864,149L867,150L871,168M71,70L77,74L80,80L79,87L86,91L94,90L98,91L103,95L112,94L118,96L123,95L136,96L139,95L171,102L176,112L162,130L157,137L162,143L158,150L149,191L122,185L100,179M720,339L756,334M176,313L198,201L247,210M184,36L171,92L171,102M198,201L149,191","xy":{"Atlanta":[714,408],"Austin":[465,499],"Boston":[909,167],"Chicago":[636,228],"Dallas":[478,438],"Denver":[349,272],"Houston":[512,512],"Las Vegas":[152,330],"Los Angeles":[83,365],"Miami":[820,572],"Minneapolis":[543,163],"New Orleans":[611,501],"New York":[870,214],"Oklahoma City":[469,381],"Philadelphia":[853,239],"Phoenix":[198,400],"San Antonio":[449,514],"San Francisco":[35,265],"Seattle":[97,50],"Washington DC":[828,269]}}'''

PAGE = r'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>__NAME__</title><meta name="description" content="A weather model takes on the betting market in 20 US cities. Every call graded in public.">
<meta name="theme-color" content="#0b0706"><meta name="apple-mobile-web-app-title" content="__NAME__">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='7' fill='%230b0706'/%3E%3Ccircle cx='16' cy='16' r='9' fill='%23ff6a2b'/%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@75..125,300..800&display=swap" rel="stylesheet">
<style>
@property --t{syntax:"<color>";inherits:true;initial-value:#ff6a2b}@property --t2{syntax:"<color>";inherits:true;initial-value:#7a2410}
:root{color-scheme:dark;--bg:#0b0706;--ink:#f3f6f7;--dim:#bfaea6;--line:#ffffff14;--card:linear-gradient(180deg,#1a1311,#130d0b);--mk:#9b8d86;--win:#84e3ab;--lose:#ff9a8c;transition:--t .9s,--t2 .9s}
*{box-sizing:border-box;min-width:0}body{margin:0;background:var(--bg);color:var(--ink);font:400 16px/1.45 Archivo,system-ui,sans-serif;overflow-x:clip;font-variant-numeric:tabular-nums}
.sky{position:absolute;inset:0 0 auto;height:1250px;z-index:-1;overflow:hidden;-webkit-mask:linear-gradient(#000 50%,#0000);mask:linear-gradient(#000 50%,#0000)}
.sky::before,.sky::after{content:"";position:absolute;width:110vmax;height:110vmax;border-radius:50%;background:radial-gradient(closest-side,color-mix(in srgb,var(--t) 34%,#0000),#0000);left:-52vmax;top:-48vmax;animation:a 24s ease-in-out infinite alternate}
.sky::after{background:radial-gradient(closest-side,#d2410f66,#0000);left:auto;right:-50vmax;top:-18vmax;animation-duration:32s;animation-direction:alternate-reverse}
@keyframes a{to{transform:translate(9vmax,6vmax) scale(1.12)}}
h1,h2,p{margin:0}h1{font-size:clamp(25px,3vw,36px);font-weight:650;letter-spacing:-.02em;line-height:1.1}h2{font-size:18px;font-weight:650;line-height:1.2}
.w{max-width:1320px;margin:auto;padding:0 20px}.dim{color:var(--dim)}small{font-size:13.5px}button{font:inherit;color:inherit;background:none;border:0;cursor:pointer}:focus-visible{outline:2px solid #fff;outline-offset:2px}
.demo{background:#ffd84d;color:#1c1600;padding:9px 20px;font-weight:700;text-align:center}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
nav{display:flex;justify-content:space-between;align-items:center;gap:16px;padding-block:20px 26px}nav>b{font-weight:750;font-size:18px;display:flex;align-items:center;gap:10px}nav>b::before{content:"";width:16px;height:16px;border-radius:50%;background:var(--t);box-shadow:0 0 18px var(--t)}
.cta{background:#fff;color:#0b0706;font-weight:700;text-decoration:none;padding:11px 18px;border-radius:99px}
.intro{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:end;gap:8px 30px;margin-bottom:20px}.intro .dim,.now .dim{color:#e9dcd5}
.g{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px}.c{background:var(--card);border:1px solid var(--line);border-radius:26px;padding:22px}
.s3{grid-column:span 3}.s4{grid-column:span 4}.s5{grid-column:span 5}.s7{grid-column:span 7}.s8{grid-column:span 8}.s12{grid-column:span 12}
@media(max-width:1000px){.s4,.s5,.s7,.s8{grid-column:span 12}.s3{grid-column:span 6}.g{gap:12px}.c{border-radius:22px;padding:18px}}
.h{display:flex;justify-content:space-between;align-items:center;gap:12px}
/* city */
.now{display:flex;flex-direction:column;background:linear-gradient(180deg,#150f0d 45%,color-mix(in srgb,var(--t) 58%,#150f0d));transition:--t .7s}.now>.h{align-items:flex-start}.now h2{font-size:24px}.now{position:relative}#card{display:flex;flex-direction:column;flex:1}#card>.h{padding-right:112px;min-height:58px;align-items:flex-start}.now .arrows{position:absolute;right:22px;top:22px;z-index:2;display:flex;gap:8px}.arrows button{width:44px;height:44px;border-radius:50%;background:#ffffff14;font-size:18px}.arrows button:hover{background:#ffffff2b}
.temp{font-size:clamp(118px,13vw,184px);font-weight:300;line-height:.9;letter-spacing:-.06em;margin:auto 0;padding:20px 0 12px}
.pick{background:#0d0807cc;border-radius:18px;padding:15px 16px}.pick strong{display:block;font-size:20px;font-weight:650;margin:1px 0 12px}.meter{height:8px;border-radius:9px;background:#ffffff1f;position:relative}.meter i{position:absolute;inset:0 auto 0 0;border-radius:9px;background:var(--t)}.meter u{position:absolute;top:-4px;width:3px;height:16px;border-radius:3px;background:#fff}
.ends{display:flex;justify-content:space-between;margin-top:9px;font-size:13.5px}
/* map */
.mapc{display:flex;flex-direction:column;justify-content:space-between;gap:10px}.map{position:relative;aspect-ratio:975/610;cursor:pointer;width:100%;max-width:820px;margin:auto}.map svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}.gl{transition:opacity .4s}.pin{position:absolute;transform:translate(-50%,-50%);pointer-events:none;text-align:center;font-weight:700;font-size:clamp(12px,1.2vw,15.5px);line-height:1}.pin span{display:block;background:#0b0706d9;border-radius:99px;padding:4px 5px 4px 8px}.pin i{display:block;width:9px;height:9px;border-radius:50%;background:#0b0706;margin:0 auto 3px;border:2px solid #fff}
.pin.nolabel span{display:none}.pin.nolabel i{margin:0}.pin:not(.nolabel){z-index:1}.pin.on{z-index:2}.pin.on i{background:#fff;box-shadow:0 0 0 4px #0b0706,0 0 0 7px #fff}.pin.on span{position:relative;top:6px;background:#fff;color:#0b0706}
.keyn{font-size:13.5px;color:var(--dim)}.key{display:flex;flex-wrap:wrap;align-items:center;gap:10px;font-size:13.5px;color:var(--dim)}.key{gap:8px 18px}.key i{display:inline-block;width:11px;height:11px;border-radius:50%;background:var(--c);box-shadow:0 0 10px var(--c);margin-right:7px}
/* strip */
.strip{display:flex;gap:8px;overflow-x:auto;padding:12px;scrollbar-width:none}.strip::-webkit-scrollbar{display:none}.strip button{flex:1 0 auto;min-width:max-content;padding:11px 12px;border-radius:17px;text-align:center;font-size:13.5px;white-space:nowrap}.strip b{display:block;font-size:22px;font-weight:600;margin-bottom:7px;line-height:1.1}.strip i{display:block;width:26px;height:5px;border-radius:9px;margin:0 auto 8px;background:var(--c)}.strip [aria-pressed=true]{background:#fff;color:#0b0706}
/* tiles and charts */
.tile .v{font-size:clamp(30px,3.5vw,46px);font-weight:500;letter-spacing:-.03em;line-height:1.1;margin:12px 0 3px}
.odds{display:flex;align-items:flex-end;gap:clamp(6px,1.4vw,18px);height:232px;margin-top:20px}.odds>div{flex:1;height:100%;display:flex;flex-direction:column;justify-content:flex-end;text-align:center;font-size:12.5px;line-height:1.2}.pair{display:flex;align-items:flex-end;justify-content:center;gap:4px;height:176px}.pair i{width:42%;max-width:26px;border-radius:8px 8px 3px 3px;background:var(--c);min-height:3px;position:relative;transition:height .5s cubic-bezier(.2,.8,.2,1)}.pair em{position:absolute;bottom:100%;left:50%;transform:translateX(-50%);font-style:normal;font-size:12px;padding-bottom:3px}
.lb{min-height:46px;padding-top:9px;color:var(--dim)}.pk .lb{color:#fff;font-weight:700}.leg{display:flex;gap:14px;white-space:nowrap;font-size:13.5px;color:var(--dim)}.leg i{display:inline-block;width:10px;height:10px;border-radius:4px;background:var(--c);margin-right:6px}
#line{display:block;width:100%;height:170px;margin-top:14px;overflow:visible}.days{display:grid;grid-template-columns:repeat(30,1fr);gap:4px;margin:16px 0 8px}.days i{height:18px;border-radius:5px;background:#ffffff14}.days .y{background:var(--t)}.days .n{background:var(--mk)}@media(max-width:600px){.days{gap:3px}.days i{border-radius:3px}}
/* tables */
.tabs{flex:none;display:flex;gap:4px;background:#ffffff12;border-radius:99px;padding:4px}.tabs button{flex:none;white-space:nowrap;padding:8px 14px;border-radius:99px;font-size:14px;min-height:38px}.tabs [aria-pressed=true]{background:#fff;color:#0b0706;font-weight:650}
table{width:100%;border-collapse:collapse;margin-top:12px}th{font-size:13.5px;font-weight:500;color:var(--dim)}td,th{text-align:left;padding:12px 10px 12px 0;border-bottom:1px solid var(--line)}tr:last-child td{border:0}#picks tbody tr{cursor:pointer}#picks tbody tr:hover td{color:#fff;background:#ffffff0a}td button{padding:0;font-weight:650;text-align:left}
.chip{display:inline-block;min-width:46px;text-align:center;border-radius:10px;padding:5px 6px;font-weight:700;color:#0b0706;background:var(--c)}.y{color:var(--win)}.n{color:var(--lose)}.r{text-align:right;padding-right:4px}
@media(max-width:640px){.wide{display:none}table{font-size:14.5px}td,th{padding-right:9px}td.r,th.r{padding-left:6px;white-space:nowrap}.chip{min-width:40px}.tabs button{padding:8px 10px}}
.say{font-size:clamp(20px,2vw,24px);font-weight:650;line-height:1.2;margin:2px 0 14px}.go{display:flex;align-items:center;justify-content:center;min-height:48px;margin-top:12px;border-radius:16px;background:#fff;color:#0b0706;font-weight:650;text-decoration:none;text-align:center}.go:hover{background:#ffffffd9}.risk{--c:#84e3ab;margin-top:14px;padding-top:13px;border-top:1px solid var(--line)}.r1{--c:#f6cd56}.r2{--c:#ffa15c}.r3{--c:#ff8072}.risk>div:first-child{display:flex;justify-content:space-between}.risk b{color:var(--c);font-weight:650}.seg{display:grid;grid-template-columns:repeat(4,1fr);gap:5px;margin:8px 0}.seg i{height:8px;border-radius:9px;background:#ffffff1c}.r0 i:nth-child(-n+1),.r1 i:nth-child(-n+2),.r2 i:nth-child(-n+3),.r3 i{background:var(--c)}.src{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0 6px}.src div{border-left:4px solid var(--c);padding:2px 0 2px 11px;font-size:14px;line-height:1.3}.src b{display:block;font-size:24px;font-weight:600;line-height:1.2}#hc{display:block;width:100%;height:270px;touch-action:pan-y;cursor:crosshair}@media(max-width:600px){.src{grid-template-columns:1fr 1fr}}.facts{margin-left:auto;font-size:14px;color:#e9dcd5;white-space:nowrap}nav .facts b{display:inline;font-size:14px;font-weight:650}nav .facts b::before{display:none}nav #cta:empty{display:none}nav{position:relative;z-index:10}.pitch summary{font-size:clamp(24px,2.8vw,34px);letter-spacing:-.02em}.pitch>div{display:grid;grid-template-columns:repeat(4,1fr);gap:18px 34px;margin-top:20px}.pitch strong{display:block;margin-bottom:2px}@media(max-width:1000px){.pitch>div{grid-template-columns:1fr 1fr}}@media(max-width:560px){.pitch>div{grid-template-columns:1fr}.facts{font-size:13px}.facts .xl{display:none}}.tx{display:grid;grid-template-columns:50px 1fr auto;gap:13px;align-items:center;width:100%;text-align:left;padding:11px 16px 11px 11px;border-radius:18px;margin-top:8px;background:linear-gradient(90deg,color-mix(in srgb,var(--c) 34%,#17100e),#17100e 85%)}.tx:hover{background:linear-gradient(90deg,color-mix(in srgb,var(--c) 50%,#17100e),#1e1512 85%)}.tx u{text-decoration:none;display:grid;place-items:center;width:50px;height:50px;border-radius:50%;background:#0b0706;font-weight:650;font-size:17px}.tx strong{display:block;font-weight:650}.tx span{font-size:14.5px}.tx em{font-style:normal;text-align:right;font-weight:650;color:var(--c)}.tx em small{display:block;color:var(--dim);font-weight:400}.txs{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:0 14px}.lv{margin-top:14px;padding:11px 13px;border-radius:14px;background:#ffffff12}.lv>div{display:flex;justify-content:space-between;gap:10px}.lv b,.lv div>span{white-space:nowrap}.lv b{font-weight:650}.lv span::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:#4fe08d;margin-right:7px;animation:bl 1.6s infinite}@keyframes bl{50%{opacity:.25}}.lb2{display:grid;grid-template-columns:150px 1fr 120px;gap:12px;align-items:center;padding:9px 0;font-size:15px}.lb2 i{display:block;height:10px;border-radius:9px;background:var(--t)}.lb2 span:last-child{text-align:right}@media(max-width:560px){.lb2{grid-template-columns:118px 1fr 92px;font-size:14px}}.c[hidden]{display:none}.bet{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;font-size:clamp(27px,2.5vw,33px);font-weight:700;letter-spacing:-.02em;line-height:1.1;margin:8px 0 10px}.bet b{background:var(--t);color:#140b08;border-radius:13px;padding:5px 14px 6px;font-weight:800}.tip{font-size:14px;text-align:center;margin-top:10px;color:#f4e6de}.yn{display:inline-block;background:var(--c);color:#140b08;border-radius:7px;padding:1px 8px;font-weight:750;font-size:14px;margin-right:7px}.sbar{display:flex;gap:4px;margin:12px 0 10px}.sbar i{height:12px;flex:var(--n);border-radius:9px;background:var(--c);box-shadow:0 0 14px color-mix(in srgb,var(--c) 50%,#0000)}.sleg{display:flex;flex-wrap:wrap;gap:4px 20px;font-size:15px;margin-bottom:6px}.sleg b{color:var(--c);font-size:19px;font-weight:700;margin-right:5px}.tx[disabled],div.tx{cursor:default}.lvl{margin:18px 0 0;font-weight:650;font-size:16.5px}.lvl small{display:block;font-weight:400;color:var(--dim);font-size:14px}.was{font-size:14.5px;color:#e9dcd5;margin:0 0 14px}.strip button[aria-pressed=true],.strip button[aria-pressed=true]:hover{background:#fff!important;color:#0b0706}.pl{font-size:17px;line-height:1.35;margin-bottom:24px}.rul{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:3px;text-align:center;font-size:13px}.rul{position:relative}.rul button{padding:0;min-height:46px;display:block;font-size:13px}.rul .past{opacity:.3}.rul button[aria-pressed=true] i{box-shadow:0 0 0 3px #fff,0 0 16px 2px currentColor}.rul button:hover i{filter:brightness(1.15)}.tell{font-size:15px;min-height:44px;line-height:1.4;margin-top:9px;color:#f1e4dd}.rul i{display:block;height:20px;border-radius:6px;margin-bottom:5px}.rul .ok i{background:#4fe08d}.rul .no i{background:#ff5a48}.rul .at i{outline:3px solid #fff;outline-offset:-1px}.rul .at span{font-weight:750;color:#fff}.rul em{position:absolute;top:-19px;width:20px;margin-left:-10px;transition:left .45s cubic-bezier(.3,.8,.3,1);font-style:normal;font-size:13px;line-height:1}.rk{display:flex;flex-wrap:wrap;gap:3px 15px;font-size:13.5px;color:var(--dim);margin-top:9px}.rk i{display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--c);margin-right:6px}#up{position:relative}#up summary{display:flex;gap:7px;min-height:38px;padding:0 14px;border-radius:99px;background:#ffffff14;font-size:14px;font-weight:600}#up summary::after{content:"";width:7px;height:7px;border:solid #fff;border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);font-size:0;transition:transform .2s}#up[open] summary::after{transform:translateY(2px) rotate(225deg)}#up #news{position:absolute;right:0;top:46px;z-index:20;width:min(400px,calc(100vw - 28px));max-height:75vh;overflow:auto;background:#17100e;border:1px solid #ffffff24;border-radius:20px;padding:10px;box-shadow:0 20px 60px #000c}#news .nw:last-child{margin:0}#up:not([open]) #news{display:none}.nw{display:flex;align-items:center;flex-wrap:wrap;gap:3px 14px;background:linear-gradient(90deg,#3a1a0e,#1a110e 80%);border:1px solid var(--line);border-radius:18px;padding:12px 16px;margin-bottom:12px;font-size:15.5px}.nw b{font-weight:650}.nw time{color:#ffb38a;font-size:13.5px;font-weight:650}.nw pre{flex-basis:100%;margin:8px 0 2px;white-space:pre-wrap;font:inherit;font-size:14.5px;background:#0b0706;border-radius:12px;padding:12px}.nw button{background:#fff;color:#0b0706;border-radius:99px;padding:10px 18px;font-weight:650;min-height:44px}
.pc{display:flex;align-items:center;gap:9px;margin-top:12px;padding:10px 13px;border-radius:13px;background:color-mix(in srgb,var(--c) 17%,#0000);font-size:15px;line-height:1.3}.pc::before{content:"";flex:none;width:10px;height:10px;border-radius:50%;background:var(--c)}.pc b{font-weight:650}#card{will-change:transform,opacity}#panel{overflow:hidden}.arrows button:disabled{opacity:.25;cursor:default}#ring{position:absolute;width:34px;height:34px;margin:-17px 0 0 -17px;border:3px solid #fff;border-radius:50%;pointer-events:none;z-index:1;transition:left .5s cubic-bezier(.3,.8,.3,1),top .5s cubic-bezier(.3,.8,.3,1)}.pin.on i{box-shadow:none!important}.ten{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px;padding-top:13px;border-top:1px solid var(--line);font-size:14px}.ten b{display:block;font-size:19px;font-weight:650;line-height:1.25}.cmp{display:grid;gap:9px}.cmp div{display:grid;grid-template-columns:88px 1fr 42px;gap:10px;align-items:center}.cmp u{height:9px;border-radius:9px;background:#ffffff1c;text-decoration:none}.cmp i{display:block;height:100%;border-radius:9px;background:var(--c);transition:width .5s cubic-bezier(.2,.8,.2,1)}.cmp b{text-align:right;font-weight:650}
.rec{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.5fr);gap:14px 40px;align-items:center}.rec .v{font-size:clamp(32px,4vw,50px);font-weight:500;letter-spacing:-.03em;line-height:1.1;margin:4px 0}.rec .days{margin-top:0}@media(max-width:760px){.rec{grid-template-columns:1fr}}
.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:14px 40px;margin-top:14px}.steps strong{display:block}@media(max-width:760px){.steps{grid-template-columns:1fr}}
details>summary{cursor:pointer;list-style:none;display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:18px;font-weight:650;min-height:30px}summary::-webkit-details-marker{display:none}summary::after{content:"+";font-size:26px;font-weight:400;line-height:1}details[open]>summary::after{content:"–"}details .in{margin-top:16px}.two{display:grid;grid-template-columns:1.3fr 1fr;gap:30px 44px}.two>div{overflow-x:auto}@media(max-width:1000px){.two{grid-template-columns:1fr}}.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:20px}.tiles .v{font-size:clamp(24px,3vw,38px);font-weight:500;line-height:1.2}
@media(min-width:1001px){.strip{display:none}}@media(min-width:701px){.fold summary{pointer-events:none}.fold summary::after{display:none}}
.strip .r0k{display:none}
@media(max-width:700px){
.now .arrows{right:18px;top:18px}nav .facts span{display:none}
.w{padding:0 14px}nav{padding-block:14px 12px}h1{font-size:23px}.intro{margin-bottom:12px}#sub{display:none}#st{margin-top:5px!important;font-size:13px!important;color:var(--dim)}
.g{gap:10px}.strip{order:-2;position:sticky;top:0;z-index:5;margin:0 -14px;padding:8px 14px;border:0;border-radius:0;background:#0b0706f2;gap:6px}.strip button{padding:8px 12px 9px;border-radius:15px;background:#1c1411}.strip [aria-pressed=true]{background:#fff}.strip i{margin-bottom:6px}.strip b{font-size:19px;margin-bottom:3px}
.now{order:-1;touch-action:pan-y;scroll-margin-top:96px}.now .temp{font-size:104px;padding:8px 0 12px;margin:0}.pick{padding:13px 14px}.say{font-size:21px}.go{min-height:52px;font-size:16.5px}
.mapc{padding:14px 10px}.map{width:calc(100% + 0px)}.key{justify-content:center;gap:6px 14px;font-size:13px}.keyn{text-align:center;padding:0 6px}
.pitch summary,.fold summary{font-size:18px;letter-spacing:0}.tx{padding:9px 14px 9px 9px;gap:11px}.tx em small{font-size:12.5px}.tx u{width:46px;height:46px;font-size:16px}.txs{grid-template-columns:1fr}.src{gap:8px}.src b{font-size:21px}#hc{height:220px}.rec .v{font-size:30px}
}
footer{padding-block:34px 50px;font-size:14.5px}footer p+p{margin-top:7px}
</style></head><body>
__BANNER__
<div class="sky" aria-hidden="true"></div>
<div class="w"><nav><b>__NAME__</b><span class="facts"><b id="fd"></b><span>20 cities a night</span></span><details id="up"><summary>Updates</summary><div id="news"></div></details><span id="cta"></span></nav>
<div class="intro"><div><h1 id="h1"></h1><p class="dim" id="sub" style="margin-top:8px;max-width:62ch"></p><p id="st" style="margin-top:10px;font-size:14px;display:flex;align-items:center;gap:8px"></p></div></div>
<div class="g">
<div class="c s4 now" id="panel"><div class="arrows"><button id="pv" aria-label="Previous city">←</button><button id="nx" aria-label="Next city">→</button></div><div id="card" aria-live="polite"></div></div>
<div class="c s8 mapc"><div class="map" id="map"><svg viewBox="0 0 975 610" id="usa" role="img" aria-label="Map of the United States. States glow by how risky our call is."></svg></div><div><div class="key" id="key"></div><p class="keyn" id="keyn" style="margin-top:8px"></p></div></div>
<div class="c s12 strip" id="strip"></div>
<div class="c s12" id="picks"><h2 id="ph"></h2><p class="dim" style="margin:3px 0 6px;font-size:14.5px">Safest ones first. Amounts are for a $10 bet. These are practice picks, not real money.</p><div id="sb"></div><div class="txs" id="tb"></div><p class="dim" id="sk" style="margin-top:14px;font-size:14.5px"></p><small class="dim" id="skip"></small></div>
<div class="c s12" id="safe"><h2>Safer picks</h2><p class="dim" id="sfr" style="margin:3px 0 4px;font-size:14.5px"></p><div id="sfl"></div></div>
<div class="c s12" id="prev"><h2 id="pvh"></h2><div id="pvs"></div><div class="txs" id="pvb"></div></div>
<div class="c s12" id="hr"><div class="h"><h2 id="hh"></h2><span class="dim" id="hd" style="font-size:14.5px"></span></div><div class="src" id="src"></div><svg id="hc" role="img" aria-label="Hourly temperature from each source"></svg><p class="dim" id="hn" style="font-size:14px;margin-top:8px"></p></div>
<div class="c s12 rec"><div><h2>Our record</h2><p class="v" id="rv"></p><p class="dim" id="rp"></p></div><div><div class="days" id="days" aria-hidden="true"></div><small class="dim" id="dl"></small></div></div>
<details class="c s12 pitch fold" open><summary>Can one guy beat the weather market?</summary><div><p><strong>Locked in early</strong><span class="dim">Each call is made before the day gets going. We don't change it later.</span></p><p><strong>Every call gets graded</strong><span class="dim">Right or wrong, it stays on the page, next to how the market did.</span></p><p><strong>Sometimes the answer is no bet</strong><span class="dim">If the price looks fair, we say so and move on.</span></p><p><strong>Nothing secret</strong><span class="dim">It runs on public forecasts anyone can look up. The work is in comparing them and keeping score.</span></p></div></details>
<details class="c s12 fold" open><summary>How it works</summary><div class="steps"><p><strong>1. We forecast the high</strong><span class="dim">We combine two official forecasts for the exact spot each market measures. One of them blends many weather models and says how sure it is.</span></p><p><strong>2. We check the market</strong><span class="dim">People trade on the weather at Kalshi. Their prices show what they expect.</span></p><p><strong>3. We make a call</strong><span class="dim">If the price looks off, we say so. Most days, most cities get no call. The next night we post whether we were right.</span></p></div></details>
<details class="c s12"><summary id="ot"></summary><div class="in"><span class="leg"><span><i style="--c:var(--t)"></i>Us</span><span><i style="--c:var(--mk)"></i>Market</span></span><div class="odds" id="odds"></div><small class="dim">Percent chance of each high temperature.</small></div></details>
<details class="c s12" id="lb"><summary>What it's learning</summary><div class="in"><p id="lrn" style="margin-bottom:14px"></p><div id="lbr"></div><small class="dim">Average miss on the day's high, using the station's own readings. Shorter is better.</small></div></details>
<details class="c s12" id="full"><summary>Full results</summary><div class="in"><div class="tiles"><div><span class="dim">Our top range hit</span><p class="v" id="v0"></p></div><div><span class="dim">Market's top range hit</span><p class="v" id="v1"></p></div><div><span class="dim">Practice profit</span><p class="v" id="v3"></p></div></div><svg id="line" role="img" aria-label="Running practice profit by day"></svg><small class="dim">Running practice profit, one contract per pick, after fees. No real money.</small><div class="two" style="margin-top:28px"><div id="board"></div><div id="recent"></div></div></div></details>
</div></div>
<footer><div class="w dim"><p>Practice calls only. We don't trade real money on these, and this is not financial advice. The $10 examples are estimates: they use the price when this page was updated and include Kalshi's fee, and prices move. Trading on Kalshi can lose you money and is for adults 18 and over. <span id="ft"></span></p><p>Forecasts: National Weather Service, with its National Blend of Models and aviation model (LAMP) via Iowa State University, and MET Norway, which runs Yr (CC BY 4.0). Prices and results: Kalshi. Not affiliated with either.</p></div></footer>
<script>{
const me=location.hash==='#me',D=__DATA__,G=__GEO__,$=i=>document.getElementById(i),esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const pct=x=>Math.round(x*100)+'%',c=x=>Math.round(x*100)+'¢',usd=x=>(x<0?'-':'+')+'$'+Math.abs(x).toFixed(2);
const day=(s,o)=>new Date(s+'T12:00').toLocaleDateString('en-US',o||{weekday:'long',month:'long',day:'numeric'});
const R=[[0,12,70,110],[20,30,122,160],[35,86,182,186],[48,178,214,150],[60,246,205,86],[72,245,143,62],[86,222,66,46],[104,150,22,40]];
const col=t=>{t=Math.max(0,Math.min(104,t));let i=1;while(R[i][0]<t)i++;const a=R[i-1],b=R[i],k=(t-a[0])/(b[0]-a[0]);return[1,2,3].map(j=>a[j]+(b[j]-a[j])*k|0)};
const rgb=t=>`rgb(${col(t)})`,T=D.today;let cur=Math.max(0,T.findIndex(x=>x.city==='Washington DC'));
const side=x=>x.pick&&(x.pick.side==='YES'?x.pick.model:1-x.pick.model);
const vis=t=>Math.max(26,Math.min(88,t)),gap=x=>x.pick?side(x)-x.pick.cost:-1;
if(D.discord)$('cta').innerHTML=`<a class="cta" href="${esc(D.discord)}">Join the Discord</a>`;
const SPOT={'Atlanta':'Hartsfield-Jackson Airport','Austin':'Austin-Bergstrom Airport','Boston':'Logan Airport','Chicago':'Midway Airport','Dallas':'DFW Airport','Denver':'Denver International Airport','Houston':'Hobby Airport','Las Vegas':'Harry Reid Airport','Los Angeles':'LAX Airport','Miami':'Miami International Airport','Minneapolis':'Minneapolis-St. Paul Airport','New Orleans':'Louis Armstrong Airport','New York':'Central Park','Oklahoma City':'Will Rogers Airport','Philadelphia':'Philadelphia International Airport','Phoenix':'Sky Harbor Airport','San Antonio':'San Antonio International Airport','San Francisco':'SFO Airport','Seattle':'Sea-Tac Airport','Washington DC':'Reagan National Airport'},odds=p=>p.side==='YES'?p.model:1-p.model,call=p=>esc(odds(p)<.5?`Long shot: ${p.side==='YES'?'':'not '}${p.range}`:p.side==='YES'?(odds(p)<.65?`Leaning ${p.range}`:`It will be ${p.range}`):`It won't be ${p.range}`),short=p=>esc(`${p.side==='YES'?'':'Not '}${p.range}${odds(p)<.5?' (long shot)':''}`),risk=p=>{const l=1-(odds(p)+p.cost)/2,k=l<.2?0:l<.35?1:l<.5?2:3;return{l,k,name:['Lower','Medium','High','Very high'][k]}},why=t=>{const top=s=>t.rows.reduce((a,b)=>b[s]>a[s]?b:a).range,u=top('model'),m=top('market');return u===m?`We and the market both think ${esc(u)} is most likely, so there's no good bet here.`:`We lean toward ${esc(u)} and the market leans toward ${esc(m)}, but we're not sure enough to bet on it.`},clock=h=>h===0?'12 AM':h<12?h+' AM':h===12?'12 PM':h-12+' PM',hi=t=>t.live?t.live.high:t.f,nums=r=>(r.match(/-?\d+/g)||[]).map(Number),kind=r=>/below/.test(r)?'lo':/above/.test(r)?'hi':'in',
inside=(r,v)=>{const n=nums(r),k=kind(r),or=/or /.test(r);return k==='lo'?v<=n[0]-(or?0:1):k==='hi'?v>=n[0]+(or?0:1):v>=n[0]&&v<=n[n.length-1]},
wins=(p,v)=>inside(p.range,v)===(p.side==='YES'),
plain=p=>{const n=nums(p.range),k=kind(p.range),w=k==='lo'?`${n[0]}° or colder`:k==='hi'?`${n[0]}° or hotter`:n[1]-n[0]===1?`${n[0]}° or ${n[1]}°`:`${n[0]}° to ${n[1]}°`;return`We think the hottest it gets ${p.side==='YES'?'<b>will</b>':'<b>won\'t</b>'} be ${w}.`},
payoff=(p,x,so)=>{const k=p.check&&p.check.now||p.cost,w=wins(p,x);return so!=null&&x<=so-1?`It already got hotter than ${x}°, so it can't end there.`:w?`If it ends at <b>${x}°</b>, this bet <b class="y">wins</b>. A $10 bet makes ${cash(win(k))}.`:`If it ends at <b>${x}°</b>, this bet <b class="n">loses</b>.`},
ruler=(p,v,so)=>{const n=nums(p.range),a=n[0]-3,b=n[n.length-1]+3,m=Math.max(a,Math.min(b,Math.round(v)));let h='';for(let x=a;x<=b;x++)h+=`<button class="${wins(p,x)?'ok':'no'}${x===m?' at':''}${so!=null&&x<=so-1?' past':''}" data-x="${x}" aria-label="${x} degrees, ${wins(p,x)?'wins':'loses'}"><i></i><span>${x}°</span></button>`;return`<div class="rul" style="--n:${b-a+1}"><em id="mk" style="left:${(m-a+.5)/(b-a+1)*100}%">▼</em>${h}</div><p class="tell" id="tell" aria-live="polite">Tap a square to see what happens.</p>`},
PS={good:['#4fe08d','Still a good price.'],up:['#ffd04d','Price went up. Skip it now.'],thin:['#ffd04d','Not much left to win. Skip it now.'],dropped:['#ff5a48','Price dropped a lot. Bettors think it will lose, so skip it.'],losing:['#ff5a48','This one is losing. Don\'t bet it now.'],closed:['#8d7b73','Betting is closed.']},
pcheck=p=>{const k=p.check;if(!k)return'';const[a,b]=PS[k.say];return`<div class="pc" style="--c:${a}"><span><b>${b}</b>${k.now?` Now ${c(k.now)}, was ${c(p.cost)}.`:''}</span></div>`},mood=x=>x>=.97?'Winning':x>=.65?'On track':x>=.35?'Toss-up':x>.03?'In trouble':'Losing',win=c=>10/(c+D.fee*c*(1-c))-10,cash=x=>'$'+(x<100?x.toFixed(2):Math.round(x)),link=t=>'https://kalshi.com/markets/'+t.event.split('-')[0]+'/high/'+t.event,test=T.length&&!D.demo&&T[0].date<D.start;
$('h1').textContent=T.length?`How warm will it get ${day(T[0].date,{weekday:'long'})}?`:'The next forecast lands this evening';
$('sub').textContent=`We guess the hottest it will get in 20 cities, then pick bets on it. Tap a city to see.${test?' This is a test run.':''}`;
// map: each state glows by the risk of the call made there
const RC=['#4fe08d','#ffd04d','#ff8a35','#ff4b3a'],hue=t=>t.pick?RC[risk(t.pick).k]:'#8d7b73',ST={Atlanta:'GA',Austin:'TX',Boston:'MA',Chicago:'IL',Dallas:'TX',Denver:'CO',Houston:'TX','Las Vegas':'NV','Los Angeles':'CA',Miami:'FL',Minneapolis:'MN','New Orleans':'LA','New York':'NY','Oklahoma City':'OK',Philadelphia:'PA',Phoenix:'AZ','San Antonio':'TX','San Francisco':'CA',Seattle:'WA'};
if(T.length){
 const best={};for(const t of T)if(t.pick&&ST[t.city]){const s=ST[t.city];if(!best[s]||risk(t.pick).l<risk(best[s].pick).l)best[s]=t}
 const dc=T.find(t=>t.city==='Washington DC'&&t.pick),lit=Object.entries(best);
 const spot=(a,k)=>lit.map(([s,t])=>`<path d="${G.st[s]}" ${a} ${k}="${hue(t)}"/>`).join('');
 $('usa').innerHTML=`<defs><filter id="gw" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="17"/></filter><linearGradient id="ld" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#2a1e1a"/><stop offset="1" stop-color="#1b1311"/></linearGradient></defs>
 <path d="${G.land}" fill="url(#ld)"/><g class="gl" filter="url(#gw)" opacity=".95">${spot('','fill')}${dc?`<circle cx="828" cy="269" r="24" fill="${hue(dc)}"/>`:''}</g>
 <g opacity=".62">${spot('','fill')}</g><path d="${G.lines}" fill="none" stroke="#fff" stroke-opacity=".13"/><path d="${G.land}" fill="none" stroke="#fff" stroke-opacity=".3" stroke-width="1.2"/><g>${spot('fill="none" stroke-width="2.4"','stroke')}</g>${dc?`<circle cx="828" cy="269" r="13" fill="${hue(dc)}"/>`:''}`;
 $('map').insertAdjacentHTML('beforeend','<div id="ring"></div>'+T.map((t,i)=>`<div class="pin" data-i="${i}" style="left:${G.xy[t.city][0]/9.75}%;top:${G.xy[t.city][1]/6.1}%"><i></i><span>${Math.round(hi(t))}°</span></div>`).join(''));
 $('map').onclick=e=>{const b=$('map').getBoundingClientRect(),a=(e.clientX-b.left)/b.width*975,d=(e.clientY-b.top)/b.height*610;let m=1e9,k=cur;T.forEach((t,i)=>{const[u,v]=G.xy[t.city],z=(u-a)**2+(v-d)**2;if(z<m){m=z;k=i}});show(k)};
 $('key').innerHTML=['Lower risk','Medium','High','Very high'].map((n,i)=>`<span><i style="--c:${RC[i]}"></i>${n}</span>`).join('')+'<span><i style="--c:#3a2b26;box-shadow:none"></i>No bet</span>';
 $('keyn').textContent='Green states have our least risky bets. Red are the riskiest. Dark means we skipped it. Green can still lose.';
 new ResizeObserver(fit).observe($('map'));
}
function fit(){const keep=[],ps=[...document.querySelectorAll('.pin')];ps.sort((a,b)=>b.classList.contains('on')-a.classList.contains('on'));for(const p of ps){p.classList.remove('nolabel');const r=p.getBoundingClientRect();if(keep.some(k=>r.left<k.right+3&&r.right>k.left-3&&r.top<k.bottom+1&&r.bottom>k.top-1))p.classList.add('nolabel');keep.push(p.getBoundingClientRect())}}
const TRIP=['Seattle','San Francisco','Los Angeles','Las Vegas','Phoenix','Denver','Minneapolis','Chicago','Oklahoma City','Dallas','Austin','San Antonio','Houston','New Orleans','Miami','Atlanta','Washington DC','Philadelphia','New York','Boston'],stop=c=>{const k=TRIP.indexOf(c);return k<0?99:k},ORD=T.map((_,i)=>i).sort((a,b)=>stop(T[a].city)-stop(T[b].city)),calm=matchMedia('(prefers-reduced-motion:reduce)').matches;let shown=-1;
function card(i){const t=T[i],p=t.pick;return `<div class="h"><div><h2>${esc(t.city)}</h2><span class="dim">${t.live?'Hottest it should get today':`Hottest it should get ${day(t.date,{weekday:'long'})}`}</span></div></div><div class="temp">${Math.round(hi(t))}°</div>${t.live?`<p class="was">Hottest so far: <b>${Math.round(t.live.so_far)}°</b>. Last night we guessed ${Math.round(t.f)}°.</p>`:''}<div class="pick">${p?`<span class="dim">The bet</span><p class="bet"><b>${p.side==='YES'?'Yes':'No'}</b>${esc(p.range)}</p><p class="pl">${plain(p)}</p>${ruler(p,hi(t),t.live?t.live.so_far:null)}<p class="rk"><span><i style="--c:#4fe08d"></i>Wins</span><span><i style="--c:#ff5a48"></i>Loses</span><span>▼ ${t.live?'Where it\'s heading':'Our forecast'}</span></p><p class="dim" style="font-size:14px;margin:14px 0 10px">How likely this bet is to win:</p><div class="cmp"><div><span>We say</span><u><i style="--c:var(--t);width:${side(t)*100}%"></i></u><b>${pct(side(t))}</b></div><div><span>Bettors say</span><u><i style="--c:var(--mk);width:${p.cost*100}%"></i></u><b>${pct(p.cost)}</b></div></div>${odds(p)<.5?`<small class="dim" style="display:block;margin-top:9px">Probably won't happen, but we think it's likelier than the market does.</small>`:''}${t.live&&t.live.pick!=null?`<div class="lv"><div><span>Live at ${clock(t.live.hour)}</span><b>${mood(t.live.pick)}</b></div><small class="dim">Chance of winning is now ${Math.max(1,Math.min(99,Math.round(t.live.pick*100)))}%. It started at ${pct(side(t))}. We can't change our bet.</small></div>`:''}<div class="risk r${risk(p).k}"><div><span>Risk</span><b>${risk(p).name}</b></div><div class="seg"><i></i><i></i><i></i><i></i></div><small class="dim">About ${Math.max(1,Math.round(risk(p).l*10))} out of 10 bets like this lose.</small></div>${pcheck(p)}<div class="ten"><div><span class="dim">Costs</span><b>${c(p.check&&p.check.now||p.cost)}</b></div><div><span class="dim">Bet $10, could win</span><b class="y">${cash(win(p.check&&p.check.now||p.cost))}</b></div></div>`:`<span class="dim">Our call for ${day(t.date,{month:'short',day:'numeric'})}</span><p class="say" style="margin-bottom:6px">${test?`Calls start ${day(D.start,{month:'long',day:'numeric'})}.`:'Skip this city'}</p>${test?'':`<p class="dim" style="font-size:14.5px">${why(t)}</p>`}`}</div>${t.event?`<a class="go" href="${esc(link(t))}" target="_blank" rel="noopener">${p&&(!p.check||p.check.say==='good')?'Open this bet on Kalshi':`See ${esc(t.city)} on Kalshi`} ↗</a>${p&&(!p.check||p.check.say==='good')?`<p class="tip">On Kalshi, find the <b>${esc(p.range)}</b> row and tap <b>${p.side==='YES'?'Yes':'No'}</b>. It may open on a different row.</p>`:''}`:''}`}
function show(i){cur=(i+T.length)%T.length;const t=T[cur],p=t.pick,mx=Math.max(...t.rows.flatMap(r=>[r.model,r.market])),P=$('panel'),C=$('card'),at=ORD.indexOf(cur),was=ORD.indexOf(shown),dir=Math.sign(at-was);
 document.documentElement.style.setProperty('--t',hue(t));
 if(shown!==cur){const h0=P.offsetHeight,mk=$('mk'),x0=mk&&mk.style.left;C.innerHTML=card(cur);
  if(shown>=0&&!calm){C.animate([{transform:`translateX(${dir*46}px)`,opacity:0},{transform:'none',opacity:1}],{duration:300,easing:'cubic-bezier(.2,.8,.2,1)'});const h1=P.offsetHeight;if(h0!==h1)P.animate([{height:h0+'px'},{height:h1+'px'}],{duration:300,easing:'cubic-bezier(.2,.8,.2,1)'});const m=$('mk');if(m&&x0){const x1=m.style.left;m.style.left=x0;m.offsetWidth;m.style.left=x1}}
  shown=cur}
 const R=$('ring');if(R){R.style.left=G.xy[t.city][0]/9.75+'%';R.style.top=G.xy[t.city][1]/6.1+'%'}$('pv').disabled=at===0;$('nx').disabled=at===ORD.length-1;
 $('ot').textContent=`All the odds for ${t.city}`;
 $('odds').innerHTML=t.rows.map(r=>`<div class="${p&&p.range===r.range?'pk':''}"><div class="pair"><i style="--c:var(--t);height:${r.model/mx*88}%"><em>${Math.round(r.model*100)}</em></i><i style="--c:var(--mk);height:${r.market/mx*88}%"><em>${Math.round(r.market*100)}</em></i></div><div class="lb">${esc(r.range)}</div></div>`).join('');
 hours();$('pv').onclick=()=>step(-1);$('nx').onclick=()=>step(1);
 document.querySelectorAll('.pin').forEach(e=>e.classList.toggle('on',+e.dataset.i===cur));
 document.querySelectorAll('#strip button').forEach(e=>{const on=+e.dataset.i===cur;e.setAttribute('aria-pressed',on);if(on){const s=$('strip');s.scrollTo({left:e.offsetLeft-s.offsetLeft-s.clientWidth/2+e.clientWidth/2,behavior:'smooth'})}});fit()}
const SRC=[['nws','Weather Service','#f6cd56'],['nbm','Blend of Models','#6fc3ff'],['lamp','Aviation model','#c9a2ff'],['yr','Yr (Norway)','#84e3ab'],['actual','Real so far','#ffffff']];
function hours(at){const t=T[cur],H=D.hours[t.city]||{},L=SRC.filter(s=>H[s[0]]);$('hr').hidden=!L.length;if(!L.length)return;
 const all=L.flatMap(s=>H[s[0]]).filter(v=>v!=null),lo=Math.floor(Math.min(...all)/5)*5,hi=Math.ceil((Math.max(...all)+.5)/5)*5,s=$('hc'),w=s.clientWidth,h=270,X=i=>34+i/23*(w-46),Y=v=>12+(hi-v)/(hi-lo)*(h-44);if(w<80)return;
 $('hh').textContent=`Hour by hour in ${t.city}`;$('hd').textContent=at==null?'Highest of the day':clock(at);
 $('src').innerHTML=L.map(([k,n,c])=>{const v=at==null?Math.max(...H[k].filter(x=>x!=null)):H[k][at];return`<div style="--c:${c}">${n}<b>${v==null?'–':Math.round(v)+'°'}</b></div>`}).join('');
 let g='';for(let v=lo;v<=hi;v+=5)g+=`<line x1="34" x2="${w-12}" y1="${Y(v)}" y2="${Y(v)}" stroke="#fff" stroke-opacity=".1"/><text x="0" y="${Y(v)+4}" fill="#bfaea6" font-size="12.5">${v}°</text>`;
 for(const i of w<560?[0,6,12,18]:[0,3,6,9,12,15,18,21])g+=`<text x="${X(i)}" y="${h-6}" fill="#bfaea6" font-size="12.5" text-anchor="${i?'middle':'start'}">${clock(i)}</text>`;
 if(at!=null)g+=`<line x1="${X(at)}" x2="${X(at)}" y1="8" y2="${h-28}" stroke="#fff" stroke-opacity=".5"/>`;
 for(const[k,,c]of L){const p=H[k].map((v,i)=>v==null?null:[X(i).toFixed(1),Y(v).toFixed(1)]).filter(Boolean);g+=`<polyline points="${p.join(' ')}" fill="none" stroke="${c}" stroke-width="${k==='actual'?4:2.4}" stroke-linejoin="round" stroke-linecap="round"/>`;if(p.length===1||k==='actual'){const e=p[p.length-1];g+=`<circle cx="${e[0]}" cy="${e[1]}" r="5" fill="${c}"/>`}}
 s.innerHTML=g;const hs=L.filter(x=>x[0]!=='actual').map(x=>Math.max(...H[x[0]].filter(v=>v!=null))),gap=Math.round(Math.max(...hs)-Math.min(...hs));
 $('hn').textContent=`${hs.length<2?'':gap<=1?'The forecasts agree. ':gap<=3?`The forecasts are up to ${gap}° apart. `:`The forecasts are ${gap}° apart, so this city is hard to call. `}Forecasts only cover hours that hadn't happened at the last update. "Real so far" isn't the official reading.`}
$('hc').onpointermove=$('hc').onpointerdown=e=>{const b=$('hc').getBoundingClientRect();hours(Math.max(0,Math.min(23,Math.round((e.clientX-b.left-34)/(b.width-46)*23))))};$('hc').onpointerleave=()=>hours();
new ResizeObserver(()=>T.length&&hours()).observe($('hc'));
$('strip').innerHTML=ORD.map(i=>[T[i],i]).map(([t,i])=>`<button data-i="${i}"><i style="--c:${hue(t)}"></i><b>${Math.round(hi(t))}°</b>${esc(t.city)}</button>`).join('');
$('strip').onclick=e=>{const b=e.target.closest('button');if(b)show(+b.dataset.i)};
if(innerWidth<=700)document.querySelectorAll('.fold').forEach(e=>e.removeAttribute('open'));
{const P=$('panel');let x0,y0;const go=d=>{const k=ORD.indexOf(cur)+d;if(k>=0&&k<ORD.length)show(ORD[k])};P.addEventListener('touchstart',e=>{x0=e.touches[0].clientX;y0=e.touches[0].clientY},{passive:true});P.addEventListener('touchend',e=>{const dx=e.changedTouches[0].clientX-x0,dy=e.changedTouches[0].clientY-y0;if(Math.abs(dx)>55&&Math.abs(dx)>2*Math.abs(dy))go(dx<0?1:-1)},{passive:true});window.step=go}
{let c0='';try{c0=sessionStorage.getItem('city')||''}catch(e){}const k=T.findIndex(x=>x.city===c0);if(k>=0)cur=k;const look=async()=>{if(document.hidden)return;try{const h=await(await fetch(location.pathname,{cache:'no-store'})).text(),m=h.match(/"updated": "([^"]+)"/);if(m&&m[1]!==D.updated){try{sessionStorage.setItem('city',T[cur].city)}catch(e){}location.reload()}}catch(e){}};if(location.protocol==='https:'){setInterval(look,3e5);document.addEventListener('visibilitychange',look)}}
$('card').addEventListener('click',e=>{const b=e.target.closest('.rul button');if(!b)return;const t=T[cur];document.querySelectorAll('.rul button').forEach(x=>x.setAttribute('aria-pressed',x===b));$('tell').innerHTML=payoff(t.pick,+b.dataset.x,t.live?t.live.so_far:null)});
document.addEventListener('click',e=>{if(!e.target.closest('#up'))$('up').removeAttribute('open')});
const steady=()=>{const C=$('card'),P=$('panel');P.style.minHeight='';if(innerWidth<=1000||!T.length)return;const keep=C.innerHTML;let h=0;for(let i=0;i<T.length;i++){C.innerHTML=card(i);h=Math.max(h,P.scrollHeight)}C.innerHTML=keep;P.style.minHeight=h+2+'px'};let ww=0;addEventListener('resize',()=>{if(innerWidth!==ww){ww=innerWidth;steady()}});
if(T.length)show(cur);steady();document.fonts&&document.fonts.ready.then(steady);if(!T.length)['panel','strip','picks'].forEach(i=>$(i).hidden=true);
// score
const S=D.score,N=D.daily.length,won=D.daily.filter(d=>d.model<d.market).length;
$('v0').textContent=S.days?pct(S.model_right/S.days):'–';$('v1').textContent=S.days?pct(S.market_right/S.days):'–';$('v3').textContent=S.picks?usd(S.profit):'–';
$('rv').textContent=S.picks?`${S.wins} of ${S.picks} right`:`Starts ${day(D.start,{month:'long',day:'numeric'})}`;
$('rp').textContent=!N?`Check back after ${D.enough} days to see if we're any good.`:(S.model<S.market?'So far, we\'re ahead of the market.':'So far, the market is beating us.')+(N<D.enough?" It's still early, so don't trust it yet.":'');
if(!S.picks)$('full').hidden=true;
{const B=D.board2.sort((a,b)=>a.off-b.off),N2={ours:'High Caller',nws:'Weather Service',nbm:'Blend of Models',lamp:'Aviation model',yr:'Yr (Norway)'};$('lb').hidden=!Object.keys(D.hours).length;$('lrn').textContent=D.learned>=D.need?`It has ${D.learned} full days of real temperatures and is now correcting each city's forecast for how warm or cold it usually runs.`:`It checks real temperatures against every forecast, every hour. ${D.learned} of ${D.need} full days saved. After that, it starts correcting each city by itself.`;const m=Math.max(...B.map(b=>b.off),.1);$('lbr').nextElementSibling.hidden=!B.length;$('lbr').innerHTML=B.map(b=>`<div class="lb2"><span>${N2[b.source]}</span><div><i style="width:${b.off/m*100}%"></i></div><span>${b.off.toFixed(1)}° off<br><small class="dim">${Math.abs(b.lean)<.3?'no lean':`runs ${Math.abs(b.lean).toFixed(1)}° ${b.lean<0?'cold':'warm'}`}</small></span></div>`).join('')}
$('days').innerHTML=Array.from({length:Math.max(30,Math.ceil(N/30)*30)},(_,i)=>{const d=D.daily[i];return`<i class="${d?d.model<d.market?'y':'n':''}"></i>`}).join('');
$('dl').textContent=N?D.daily.slice(-7).reverse().filter(d=>d.picks).map(d=>`${day(d.date,{weekday:'short'})} ${d.wins}/${d.picks}`).join(' · ')+'. '+'One block per day. Colored: we were closer. Gray: the market was closer.':'One block per day. They fill in as results come in.';
function line(){const s=$('line'),w=s.clientWidth,h=170;if(w<80)return;let a=0;const v=[0,...D.daily.map(d=>a+=d.profit)],n=Math.max(30,v.length-1),lo=Math.min(-1,...v),hi=Math.max(1,...v),X=i=>i/n*(w-58),Y=k=>10+(hi-k)/(hi-lo)*(h-20),pt=v.map((k,i)=>`${X(i).toFixed(1)},${Y(k).toFixed(1)}`),e=v.length-1;
 s.innerHTML=`<defs><linearGradient id="f" x1="0" y1="0" x2="0" y2="1"><stop stop-color="var(--t)" stop-opacity=".4"/><stop offset="1" stop-color="var(--t)" stop-opacity="0"/></linearGradient></defs><line x1="0" x2="${w}" y1="${Y(0)}" y2="${Y(0)}" stroke="#fff" stroke-opacity=".28" stroke-dasharray="3 6"/>`+(e?`<path d="M0,${h}L${pt.join('L')}L${X(e)},${h}Z" fill="url(#f)"/><polyline points="${pt.join(' ')}" fill="none" stroke="var(--t)" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/><circle cx="${X(e)}" cy="${Y(v[e])}" r="6" fill="#fff"/><text x="${X(e)+13}" y="${Y(v[e])+5}" fill="#fff" font-size="15" font-weight="650">${usd(v[e])}</text>`:`<circle cx="6" cy="${Y(0)}" r="6" fill="#fff"/><text x="20" y="${Y(0)-12}" fill="#fff" font-size="15" font-weight="650">$0.00</text>`)}
new ResizeObserver(line).observe($('line'));
// picks
const n=T.filter(t=>t.pick).length;{const n=T.filter(x=>x.pick).length;$('ph').textContent=n?`${n} bet${n===1?'':'s'} for ${day(T[0].date,{weekday:'long'})}`:'No bets today'}
$('tb').innerHTML=T.map((t,i)=>[t,i]).filter(x=>x[0].pick).sort((a,b)=>risk(a[0].pick).l-risk(b[0].pick).l).map(([t,i])=>`<button class="tx" data-i="${i}" style="--c:${hue(t)}"><u>${Math.round(hi(t))}°</u><div><strong>${esc(t.city)}</strong><span><b class="yn">${t.pick.side==='YES'?'Yes':'No'}</b><span style="white-space:nowrap">${esc(t.pick.range)}</span></span></div><em>${risk(t.pick).name}<small>${c(t.pick.cost)}, wins ${cash(win(t.pick.cost))}</small></em></button>`).join('');
const SC=x=>x>=.65?0:x>=.35?1:2,SN=['looking good','toss-up','in trouble'],SH=['#4fe08d','#ffd04d','#ff5a48'],score3=(v,names=SN)=>{const n=[0,1,2].map(k=>v.filter(x=>x===k).length);return`<div class="sbar">${n.map((m,k)=>m?`<i style="--c:${SH[k]};--n:${m}"></i>`:'').join('')}</div><div class="sleg">${n.map((m,k)=>m?`<span style="--c:${SH[k]}"><b>${m}</b>${names[k]}${k===1&&m>1?'s':''}</span>`:'').join('')}</div>`};
{const L=T.filter(x=>x.pick&&x.live&&x.live.pick!=null);if(L.length){$('sb').innerHTML=score3(L.map(x=>SC(x.live.pick)));$('ph').textContent+=': live score';$('ph').nextElementSibling.textContent=`Green is winning, yellow could go either way, red is losing. It changes all day. These are practice picks, not real money.`;
 L.forEach(x=>{const e=$('tb').querySelector(`[data-i="${T.indexOf(x)}"]`),k=SC(x.live.pick);e.style.setProperty('--c',SH[k]);e.querySelector('em').innerHTML=`${mood(x.live.pick)}<small>${Math.round(x.live.so_far)}° so far, ${Math.max(1,Math.min(99,Math.round(x.live.pick*100)))}%</small>`});[...$('tb').children].sort((a,b)=>{const g=e=>{const l=T[+e.dataset.i].live;return l&&l.pick!=null?l.pick:-1};return g(b)-g(a)}).forEach(e=>$('tb').append(e))}}
{const A=T.filter(x=>x.safe),R=D.safe,lst=(h,n,v)=>v.length?`<p class="lvl">${h}<small>${n}</small></p><div class="txs">${v.sort((a,b)=>a.safe.cost<b.safe.cost?1:-1).map(x=>{const f=x.safe,l=x.live&&x.live.safe,k=l==null?0:SC(l);return`<button class="tx" data-i="${T.indexOf(x)}" style="--c:${SH[k]}"><u>${Math.round(hi(x))}°</u><div><strong>${esc(x.city)}</strong><span><b class="yn">${f.side==='YES'?'Yes':'No'}</b><span style="white-space:nowrap">${esc(f.range)}</span></span></div><em>${l==null?`We say ${pct(f.side==='YES'?f.model:1-f.model)}`:mood(l)}<small>${c(f.cost)}, wins ${cash(win(f.cost))}</small></em></button>`}).join('')}</div>`:'';
$('safe').hidden=!T.length;$('up').hidden=!D.news.length;$('news').innerHTML=D.news.slice(0,me?2:1).map((n,i)=>`<div class="nw"><time>${esc(n.at)} update</time><span><b>${esc(n.title)}.</b> ${esc(n.short)}.</span>${me?`<pre>${esc(n.post)}</pre><button data-n="${i}">Copy this post</button>`:''}</div>`).join('');$('news').onclick=e=>{const b=e.target.closest('button');if(b)navigator.clipboard.writeText(D.news[+b.dataset.n].post).then(()=>b.textContent='Copied',()=>b.textContent='Press and hold the text to copy')};$('sfr').textContent=A.length?`These win more often, but you win less money. They can still lose. Amounts are for a $10 bet.${R.n?` So far: ${R.wins} of ${R.n} right.`:''}`:T[0].date==='2026-12-16'?'The first ones come out tonight, a little after 8 PM Eastern.':'None today. We only show one when both we and the bettors are very sure.';
$('sfl').innerHTML=lst('Safe picks','Usually win. You only make a little.',A.filter(x=>!x.safe.mini))+lst('Mini safe picks','Almost always win. Not much of a return, and one loss can erase 10 or more wins.',A.filter(x=>x.safe.mini));
$('sfl').onclick=e=>{const r=e.target.closest('.tx');if(r){show(+r.dataset.i);$('panel').scrollIntoView({behavior:'smooth',block:'center'})}}}
{const P=D.prev;$('prev').hidden=!P;if(P){const G=P.bets.filter(b=>b.won!=null),W=G.filter(b=>b.won).length,all=G.length===P.bets.length,dn=day(P.date,{weekday:'long'});$('pvh').textContent=all?`${dn}: ${W} of ${G.length} right`:`${dn}'s bets, waiting on official results`;const K=b=>b.won==null?(b.live==null?1:SC(b.live)):b.won?0:2;$('pvs').innerHTML=score3(P.bets.map(K),all?['won','','lost']:SN);
 $('pvb').innerHTML=P.bets.slice().sort((a,b)=>K(a)-K(b)).map(b=>`<div class="tx" style="--c:${SH[K(b)]}"><u>${Math.round(b.f)}°</u><div><strong>${esc(b.city)}</strong><span><b class="yn">${b.side==='YES'?'Yes':'No'}</b><span style="white-space:nowrap">${esc(b.range)}</span></span></div><em>${b.won==null?(b.live==null?'Waiting':mood(b.live)):b.won?'Won':'Lost'}<small>${c(b.cost)}</small></em></div>`).join('')}}
{const s=T.filter(x=>!x.pick).map(x=>x.city);$('sk').textContent=s.length?`Skipping ${s.join(', ')}.`:''}
$('tb').onclick=e=>{const r=e.target.closest('.tx');if(r){show(+r.dataset.i);$('panel').scrollIntoView({behavior:matchMedia('(prefers-reduced-motion:reduce)').matches?'auto':'smooth',block:'center'})}};
$('skip').textContent=D.skipped.length?'Missing tonight: '+D.skipped.map(s=>s[0]).join(', ')+'.':'';
if(D.board.length)$('board').innerHTML=`<h2>By city</h2><table><tr><th>City</th><th>Us</th><th>Market</th><th>Calls right</th><th class="r">Profit</th></tr>${D.board.map(b=>`<tr><td><strong>${esc(b.city)}</strong></td><td>${pct(b.model_right/b.days)} <small class="dim wide">${b.model_right}/${b.days}</small></td><td>${pct(b.market_right/b.days)}</td><td>${b.wins}/${b.picks}</td><td class="r ${b.profit<0?'n':'y'}">${usd(b.profit)}</td></tr>`).join('')}</table>`;else $('board').remove();
if(D.recent.length)$('recent').innerHTML=`<h2>Latest results</h2><table><tr><th>Day</th><th>City</th><th>Call</th><th class="r">Result</th></tr>${D.recent.slice(0,20).map(r=>`<tr><td class="dim">${day(r.date,{month:'short',day:'numeric'})}</td><td>${esc(r.city)}</td><td>${r.pick==='YES'?'':'Not '}${esc(r.range)}</td><td class="r ${r.profit>0?'y':'n'}">${usd(r.profit)}</td></tr>`).join('')}</table>`;else $('recent').remove();
$('st').innerHTML=`<i style="flex:none;width:9px;height:9px;border-radius:50%;background:${T.length>=15?'#84e3ab':'#ffa15c'}"></i>`+esc(`${T.length} of ${T.length+D.skipped.length} cities loaded. Updated ${D.updated}.`);addEventListener('hashchange',()=>location.reload());if(me)$('fd').textContent='Day '+Math.max(1,Math.floor((new Date()-new Date(D.start+'T00:00'))/864e5)+1)+' · ';if(!me){$('lb').hidden=true;if(!S.picks)document.querySelector('.rec').hidden=true}$('ft').textContent=`Updated ${D.updated}.`;
}</script></body></html>
'''


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"Couldn't finish the scan: {err}")
