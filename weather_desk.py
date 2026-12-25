#!/usr/bin/env python3
"""
High Caller: practice forecasts for Kalshi's daily high-temperature markets, 20 cities.

  python weather_desk.py          scan tomorrow's markets, log them, open the report
  python weather_desk.py --site   same, but writes site/index.html (used by GitHub every night)
  python weather_desk.py --demo   same report with made-up numbers (nothing is logged)

PRACTICE ONLY. It has no login and cannot place a trade.
Needs Python 3.9+ and nothing else. Run it once every evening.
"""
import csv, html, json, math, os, random, re, subprocess, sys, time, urllib.error, urllib.request, webbrowser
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
MIN_EDGE = 0.05                  # only post it if the edge after fees is at least 5 cents, using the mixed odds below
MAX_GAP = 0.35                   # if we are further than this from the market, assume we are wrong: no call
MIN_CHANCE = 0.70                # only post bets with at least this chance, using the mixed odds below
TRUST = 0.50                     # how much our odds count next to the market's, until it has learned better
FEE_RATE = 0.07                  # check Kalshi's current fee schedule
SCORE_FROM = "2026-12-16"        # first scored day, for learning and the private report
RECORD_FROM = "2026-12-18"       # the public record starts here: the first day with picks of the day
SAFE_CHANCE = 0.85               # safe picks: our odds must be at least this
SAFE_PRICE = (0.80, 0.90, 0.97)  # safe from 80 to 90 cents, mini safe from 90 to 97 cents
# Kalshi bets on the temperature at the top of the next hour, in these cities. Each has one open hour at a time.
HOURLY_BETS = {"New York": "KXTEMPNYCHS", "Chicago": "KXTEMPCHIHS", "Miami": "KXTEMPMIAH", "Los Angeles": "KXTEMPLAXHS"}
BETS_NEED = (7, 100)             # days and hours of hourly bets to compare before they may change anything
LEARN_DAYS = 14                  # full days of real temperatures before a city corrects itself
PAST_DAYS = 55                   # how many finished nights to learn from (Kalshi keeps about two months)
ENOUGH_DAYS = 30                 # fewer graded days than this is marked "too early"
# ---------------------------------------------

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
NWS = "https://api.weather.gov"
IEM_PAST = "https://mesonet.agron.iastate.edu/cgi-bin/request/mos.py"     # the same forecasts, from earlier days
IEM = "https://mesonet.agron.iastate.edu/api/1"   # serves the National Blend of Models by station
HERE = Path(__file__).resolve().parent
LOG, REPORT = HERE / "weather_log.csv", HERE / "report.html"
PAST = HERE / "past_nights.csv"    # finished nights: the forecast, Kalshi's 9 PM prices and the official high
RELEASE = HERE / "release_test.csv"  # past nights priced at several times of day, to find the best time to release
TRACK = HERE / "track_log.csv"    # behind the scenes: our odds and the price of every range, every hour
NEWS = HERE / "news.json"         # the 5:30 PM score and 8:30 PM picks announcements
DAY_HOURS = HERE / "day_hours.json"   # each record pick's full day, hour by hour, kept for good
GUESS = HERE / "guess_log.csv"   # behind the scenes: our guess of the day's high, every hour, graded the next day
PICK_TEST = HERE / "pick_test.csv"  # behind the scenes, one week: was each pick at risk of a midnight high, and did the forecast before sunrise turn on it?
HOURS = HERE / "hourly_log.csv"   # what each source said, hour by hour, and what really happened
FIELDS = ["date", "city", "ticker", "range", "forecast", "spread", "model", "market", "pick", "cost", "result", "profit", "safe", "safe_cost", "raw", "practice", "practice_cost", "daily", "daily_cost", "guess"]


def get(url, text=False):
    req = urllib.request.Request(url, headers={"User-Agent": "weather-desk/1.0 github.com/imdjdre/weather-desk", "Accept": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8") if text else json.load(r)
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


def analyse(markets, mean, day, city, spread=SPREAD, trust=TRUST, min_edge=MIN_EDGE):
    """Odds for every range in one city, the bet worth posting (if any), and one hidden practice bet.

    raw = our forecast alone. model = our forecast mixed with the market's odds, which is what we bet on.
    The less a city has earned our trust, the closer its odds sit to the market's, and the fewer bets it gets.
    """
    quotes = [(price(m, "yes_bid"), price(m, "yes_ask")) for m in markets]
    if any(bid is None or ask is None for bid, ask in quotes):
        raise ValueError("Kalshi's price fields look different from what this script expects.")
    raws, total = [probability(m, mean, spread) for m in markets], sum((b + a) / 2 for b, a in quotes) or 1
    fair = [(b + a) / 2 / total for b, a in quotes]            # make the market's odds add to 100%
    mixed = [trust * p + (1 - trust) * q for p, q in zip(raws, fair)]
    top = {max(range(len(markets)), key=x.__getitem__) for x in (raws, mixed)}
    rows, best, sure, trial = [], None, None, None
    for i, (m, (bid, ask), raw, p) in enumerate(zip(markets, quotes, raws, mixed)):
        row = dict(date=day, city=city, ticker=m["ticker"], range=label(m), forecast=mean, spread=spread, model=p, market=fair[i],
                   pick="", cost="", result="", profit="", safe="", safe_cost="", raw=raw, practice="", practice_cost="", daily="", daily_cost="", guess="")
        row["_sort"] = float(m["floor_strike"] if m.get("floor_strike") is not None else -999)
        rows.append(row)
        for side, cost, chance, alone in (("YES", ask, p, raw), ("NO", 1 - bid, 1 - p, 1 - raw)):
            if side == "NO" and i in top:
                continue                           # never bet against the likeliest range
            edge = chance - cost - fee(cost)
            # both we and the market think it's very likely, and the price still leaves something
            if SAFE_PRICE[0] <= cost <= SAFE_PRICE[2] and chance >= SAFE_CHANCE and edge > 0 and (sure is None or min(chance, cost) > sure[0]):
                sure = (min(chance, cost), row, side, cost)
            if not 0.01 < cost < 0.99:
                continue
            if chance >= MIN_CHANCE and edge >= min_edge and alone - cost <= MAX_GAP and (best is None or edge > best[0]):
                best = (edge, row, side, cost)
            solo = alone - cost - fee(cost)        # practice: the best-looking bet in every city, good or not
            if alone >= 0.5 and (trial is None or solo > trial[0]):
                trial = (solo, row, side, cost)
    if best:
        best[1]["pick"], best[1]["cost"] = best[2], best[3]
    if sure and not (best and best[1] is sure[1]):
        sure[1]["safe"], sure[1]["safe_cost"] = sure[2], sure[3]
    if trial:
        trial[1]["practice"], trial[1]["practice_cost"] = trial[2], trial[3]
    rows.sort(key=lambda r: r.pop("_sort"))
    return rows


def learn_trust(seen, start=TRUST):
    """How much our own odds have earned next to the market's. Returns (overall, {city: trust}).

    seen = {city: [(our odds, market's odds) for the range that won, ...]}, whether or not we bet there.
    It asks what mix of the two would have given the winners the best odds, starting at TRUST.
    """
    grid = [i / 40 for i in range(1, 40)]

    def settle_on(pairs, start, strength, weight):
        logs = [strength * (start * math.log(w) + (1 - start) * math.log(1 - w))
                + weight * sum(math.log(max(w * p + (1 - w) * q, 0.005)) for p, q in pairs) for w in grid]
        scale = [math.exp(x - max(logs)) for x in logs]
        return sum(w * x for w, x in zip(grid, scale)) / sum(scale)
    # cities share the same weather on the same night, so together they count for less than 20 separate tests
    overall = settle_on([x for v in seen.values() for x in v], start, 12, 0.3)
    return overall, {c: settle_on(v, overall, 12, 1.0) for c, v in seen.items() if v}


def graded_pairs(log):
    seen = {}
    for (city, _), rows in group([r for r in log if r["date"] >= SCORE_FROM]).items():
        hit = next((r for r in rows if r["result"] == "yes"), None)
        if hit:
            seen.setdefault(city, []).append((hit["raw"], hit["market"]))
    return seen


PAST_FIELDS = ["date", "city", "ticker", "kind", "lo", "hi", "bid", "ask", "result", "high", "nbm", "xnd"]


def load_past():
    if not PAST.exists():
        return []
    with PAST.open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        for k in ("lo", "hi", "bid", "ask", "high", "nbm", "xnd"):
            r[k] = float(r[k]) if r[k] != "" else None
    return rows


def number(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def gather_past():
    """Collect finished nights: the official high Kalshi paid on, its 9 PM prices, and the blend's forecast.

    The first run fetches about two months. After that it only adds yesterday. A night that can't be
    completed is marked with a "-" ticker so it isn't asked for again.
    """
    rows, began = load_past(), time.time()
    have, last = {(r["date"], r["city"]) for r in rows}, datetime.now(timezone.utc).date() - timedelta(days=1)
    days = [last - timedelta(days=i) for i in range(PAST_DAYS)]
    need = {c: [d for d in days if (d.isoformat(), c) not in have] for c in CITIES}
    need = {c: v for c, v in need.items() if v}
    if not need:
        return rows

    def one(city):
        """Every finished market and the forecast made the afternoon before."""
        want, markets, cursor = {d.isoformat(): {} for d in need[city]}, [], ""
        if time.time() - began > 200:
            return city, None
        try:
            since = int(datetime(*min(need[city]).timetuple()[:3], tzinfo=timezone.utc).timestamp())
            for _ in range(5):
                page = get(f"{KALSHI}/markets?series_ticker={CITIES[city][0]}&min_close_ts={since}&limit=1000" + (f"&cursor={cursor}" if cursor else ""))
                markets += page.get("markets", [])
                cursor = page.get("cursor") or ""
                if not cursor:
                    break
            for m in markets:
                try:
                    day = datetime.strptime(m["ticker"].split("-")[1].title(), "%y%b%d").date().isoformat()
                except ValueError:
                    continue
                if day in want and m.get("result") in ("yes", "no") and number(m.get("expiration_value")) is not None:
                    want[day][m["ticker"]] = m           # some nights list a range here, not a number: leave those out
            if not any(want.values()):
                return city, want
            blend = {}
            for r in csv.DictReader(get(f"{IEM_PAST}?station={CITIES[city][1]}&model=NBS&sts={min(need[city]) - timedelta(days=1)}T00:00Z"
                                        f"&ets={max(need[city])}T00:00Z&format=csv", text=True).splitlines()):
                if r.get("txn") not in (None, "", "M") and r.get("xnd") not in (None, "", "M"):
                    blend[r["runtime"][:13], r["ftime"][:13]] = (float(r["txn"]), float(r["xnd"]))
            for day, found in want.items():
                d = datetime.fromisoformat(day).date()
                said = blend.get((f"{d - timedelta(days=1)} 18", f"{d + timedelta(days=1)} 00"))
                want[day] = {t: (m, *said) for t, m in found.items()} if said else {}
            return city, want
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {city}: couldn't load past nights ({err})")
            return city, None
    with ThreadPoolExecutor(3) as pool:
        loaded = {c: w for c, w in pool.map(one, need) if w is not None}

    def prices(day):
        """The last price before 9 PM Eastern the night before."""
        tickers, out = [t for w in loaded.values() for t in w.get(day, {})], {}
        end = int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp()) + 2 * 3600
        if time.time() - began > 420:
            return day, None
        try:
            for i in range(0, len(tickers), 60):
                for m in get(f"{KALSHI}/markets/candlesticks?market_tickers={','.join(tickers[i:i + 60])}&start_ts={end - 10 * 3600}&end_ts={end}&period_interval=60").get("markets", []):
                    c = max((c for c in m.get("candlesticks", []) if (c.get("yes_bid") or {}).get("close_dollars") and (c.get("yes_ask") or {}).get("close_dollars")),
                            key=lambda c: c["end_period_ts"], default=None)
                    if c:
                        out[m["market_ticker"]] = (float(c["yes_bid"]["close_dollars"]), float(c["yes_ask"]["close_dollars"]))
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {day}: couldn't load past prices ({err})")
            return day, None
        return day, out
    with ThreadPoolExecutor(3) as pool:
        quotes = dict(pool.map(prices, sorted({d for w in loaded.values() for d in w})))
    settled_by = (last - timedelta(days=2)).isoformat()
    for city, want in loaded.items():
        for day, found in want.items():
            q = quotes.get(day)
            if q is None:
                continue
            if found and all(t in q for t in found):
                for t, (m, txn, xnd) in found.items():
                    rows.append(dict(date=day, city=city, ticker=t, kind=m["strike_type"], lo=m.get("floor_strike"), hi=m.get("cap_strike"), bid=q[t][0],
                                     ask=q[t][1], result=m["result"], high=float(m["expiration_value"]), nbm=txn, xnd=xnd))
            elif day < settled_by:
                rows.append(dict.fromkeys(PAST_FIELDS) | dict(date=day, city=city, ticker="-"))
    rows = sorted((r for r in rows if r["date"] >= (last - timedelta(days=200)).isoformat()), key=lambda r: (r["date"], r["city"], r["ticker"]))
    tmp = PAST.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, PAST_FIELDS)
        w.writeheader()
        w.writerows(rows)
    tmp.replace(PAST)
    return load_past()


def learn_city(misses):
    """From (forecast miss, spread it claimed) pairs: how warm it runs here, and how much wider its misses really are.

    Both start at "no change" and small samples barely move them. One wild day can't count for more than 6 degrees.
    """
    misses = [(max(-6.0, min(6.0, e)), s) for e, s in misses[-60:]]
    warm = max(-2.5, min(2.5, sum(e for e, _ in misses) / (len(misses) + 12)))
    wide = math.sqrt((sum(((e - warm) / s) ** 2 for e, s in misses) + 15) / (len(misses) + 15))
    return warm, max(0.85, min(1.6, wide))


def learn(log):
    """Replay every finished night in order, using only what was known by then, and keep what helped.

    1. Correct each city's forecast, but only if that gave the real results better odds in the replay.
    2. Learn how far to trust our odds next to the market's.
    3. Run tonight's betting rule over the replay. If it would have lost money, ask for double the edge.
    """
    problem = ""
    try:
        past = [r for r in gather_past() if r["ticker"] != "-"]
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"  Couldn't learn from past nights: {err}")
        past, problem = [], f"{type(err).__name__}: {err}"
    nights = {}
    for r in past:
        nights.setdefault(r["date"], {}).setdefault(r["city"], []).append(r)
    asks = lambda rows: [dict(ticker=r["ticker"], strike_type=r["kind"], floor_strike=r["lo"], cap_strike=r["hi"], yes_bid_dollars=r["bid"], yes_ask_dollars=r["ask"],
                              yes_sub_title=r["ticker"]) for r in rows]
    misses, plain, tuned, count, off = {}, 0.0, 0.0, 0, [0.0, 0.0]
    pairs = {False: [], True: []}                 # (day, city, our odds and the market's odds for the winner), without and with corrections
    tunes = {}
    for day in sorted(nights):
        tunes[day] = {c: learn_city(misses.get(c, [])) for c in nights[day]}
        for city, rows in nights[day].items():
            hit, one, total = next((r for r in rows if r["result"] == "yes"), None), rows[0], sum(r["bid"] + r["ask"] for r in rows)
            if hit and total:
                as_market = dict(strike_type=hit["kind"], floor_strike=hit["lo"], cap_strike=hit["hi"])
                warm, wide = tunes[day][city]
                a = probability(as_market, one["nbm"], base_spread(one["xnd"]))
                b = probability(as_market, one["nbm"] - warm, wide * base_spread(one["xnd"]))
                for k, p in ((False, a), (True, b)):
                    pairs[k].append((day, city, p, (hit["bid"] + hit["ask"]) / total))
                if len(misses.get(city, [])) >= 10:
                    plain, tuned, count = plain + math.log(max(a, 0.005)), tuned + math.log(max(b, 0.005)), count + 1
                    off = [off[0] + abs(one["nbm"] - one["high"]), off[1] + abs(one["nbm"] - warm - one["high"])]
            misses.setdefault(city, []).append((one["nbm"] - one["high"], base_spread(one["xnd"])))
    use = count >= 40 and tuned > plain
    tune = {c: learn_city(v) for c, v in misses.items()} if use else {}

    def trust_before(day):
        seen = {}
        for d, c, p, q in pairs[use]:
            if day is None or d < day:
                seen.setdefault(c, []).append((p, q))
        return seen
    final = trust_before(None)
    for c, v in graded_pairs([r for r in log if r["date"] not in nights]).items():
        final.setdefault(c, []).extend(v)
    trust, cities = learn_trust(final)

    bets = wins = 0
    profit = paid = 0.0
    for day in sorted(nights)[10:]:                # the first 10 nights are only for learning
        whole, each = learn_trust(trust_before(day))
        for city, rows in nights[day].items():
            warm, wide = tunes[day][city] if use else (0.0, 1.0)
            pick = next((r for r in analyse(asks(rows), rows[0]["nbm"] - warm, day, city, wide * base_spread(rows[0]["xnd"]), each.get(city, whole)) if r["pick"]), None)
            if pick:
                won = pick["pick"].lower() == next(r["result"] for r in rows if r["ticker"] == pick["ticker"])
                bets, wins, paid = bets + 1, wins + won, paid + pick["cost"] + fee(pick["cost"])
                profit += won - pick["cost"] - fee(pick["cost"])
    edge = MIN_EDGE * 2 if bets >= 20 and profit < 0 else MIN_EDGE
    print(f"Learned from {len(nights)} past nights: trust {trust:.0%}, corrections {'on' if use else 'off'}, replay {wins}/{bets} bets won, {profit:+.2f}, edge needed {edge:.2f}")
    return dict(live=trust, trust=trust, cities=cities, tune=tune, edge=edge, report=dict(problem=problem, nights=len(nights), tests=count, use=use, off=[x / count for x in off] if count else None,
                bets=bets, wins=wins, profit=profit, paid=paid, strict=edge > MIN_EDGE))


def local_date(city, days=0):
    offset = CITIES[city][2] if city in CITIES else -5
    return (datetime.now(timezone.utc) + timedelta(hours=offset, days=days)).date()


def target_day():
    """The day to forecast: tomorrow from 8 PM Eastern, or today in the first hours after midnight.

    Any other time returns None, so every day is logged at about the same point.
    The update that puts the picks out at 8 PM starts a few minutes before it and sets PICKS_EARLY.
    """
    now = eastern()
    return now.date() + timedelta(days=1) if now.hour >= (19 if os.environ.get("PICKS_EARLY") else 20) else now.date() if now.hour < 3 else None


def forecast(city, day, tune=(0.0, 1.0, 0.0)):
    """Tomorrow's high and how far off it could be, from two official forecasts.

    1. National Blend of Models: many forecasts combined, with a spread for each station.
    2. The local National Weather Service office's forecast for the same spot.
    Where the two disagree, the spread grows and the model gets less sure.
    tune = (how warm the blend runs here, how much to widen the spread, how warm the local forecast runs here).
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
    mix, local = float(blend["txn"]) - tune[0], local - tune[2]
    mean = (mix + local) / 2
    spread = math.sqrt((tune[1] * base_spread(blend["xnd"])) ** 2 + ((mix - local) / 2) ** 2)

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


def base_spread(xnd):
    return math.sqrt(max(float(xnd), 1.0) ** 2 + EXTRA_MISS ** 2)


def scan(city, brain):
    """Tomorrow's forecast against tomorrow's prices, for one city."""
    tomorrow = target_day()
    mean, spread, overnight = forecast(city, tomorrow, (*brain["tune"].get(city, (0.0, 1.0)), lean(city, load_hours())))
    event = f"{CITIES[city][0]}-{tomorrow.strftime('%y%b%d').upper()}"
    data = get(f"{KALSHI}/markets?event_ticker={event}&limit=100")
    markets = [m for m in data.get("markets", []) if m.get("status") == "active"]
    if not markets:
        raise ValueError("that day's market isn't open")
    rows = analyse(markets, mean, tomorrow.isoformat(), city, spread, brain["cities"].get(city, brain["trust"]), brain["edge"])
    MIDNIGHT[tomorrow.isoformat(), city] = overnight      # only noted for the hidden test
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
        out.append((o["properties"]["timestamp"], to_f(o["properties"]["temperature"]["value"])))
    return out


def to_f(c):
    """The station's own whole-degree reading, from the Celsius the weather service sends.

    The hourly reports give Celsius to 0.1, which lands within 0.1 of a whole Fahrenheit degree:
    round it back to that. The 5-minute reports only give whole Celsius, which can be off by up to
    a degree, so they are skipped.
    """
    if c is None:
        return None
    f = c * 9 / 5 + 32
    return round(f) if abs(f - round(f)) < 0.15 else None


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


GUESS_FIX = {}      # (city, local hour): (degrees our hourly guess runs low, how far off it usually is, graded days), filled by learn_guesses
BETS = {}           # city: (degrees the hourly bettors run warm for our station, how much to listen, days, hours), filled by learn_bets


def bettors_temp(markets):
    """The temperature hourly bettors expect, read off the whole ladder of "above X" prices. None if it is too thin."""
    steps = []
    for m in markets:
        bid, ask = price(m, "yes_bid"), price(m, "yes_ask")
        if m.get("strike_type") != "greater" or m.get("floor_strike") is None or bid is None or ask is None:
            continue
        if ask - bid > 0.25:              # nobody is really trading this step
            continue
        p = (bid + ask) / 2
        steps.append((float(m["floor_strike"]), 0.0 if p <= 0.03 else 1.0 if p >= 0.97 else p))
    steps.sort()
    if len(steps) < 4 or steps[0][1] < 0.9 or steps[-1][1] > 0.1 or any(b[0] - a[0] > 3 for a, b in zip(steps, steps[1:])):
        return None
    return round(steps[0][0] + sum((b[0] - a[0]) * (a[1] + b[1]) / 2 for a, b in zip(steps, steps[1:])), 1)


def hourly_bets(today, book, hours):
    """Save what hourly bettors expect for the next hour, next to what we expected for it at that moment."""
    days = {r["city"]: r["date"] for r in today}
    for city, series in HOURLY_BETS.items():
        if city not in days:
            continue
        try:
            zone, groups = timezone(timedelta(hours=CITIES[city][2])), {}
            for m in get(f"{KALSHI}/markets?series_ticker={series}&status=open&limit=200").get("markets", []):
                groups.setdefault(m["close_time"], []).append(m)
            for when, markets in groups.items():
                t = datetime.fromisoformat(when.replace("Z", "+00:00")).astimezone(zone)
                temp, sky = bettors_temp(markets), outlook(city, days[city], book, hours)
                if t.date().isoformat() != days[city] or temp is None or not sky or t.hour not in sky["ahead"]:
                    continue
                for src, x in (("bets", temp), ("guess", round(sky["ahead"][t.hour], 1))):
                    book.setdefault((days[city], city, src), dict(high=None, hours=[None] * 24))["hours"][t.hour] = x
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  {city}: no hourly bets ({err})")
    save_hours(book)
    return book


def learn_bets(book):
    """Do the hourly bets beat our own next-hour guess? Replays every saved hour in order, using only earlier days.

    The bets settle on an average of several airports, not the one station the daily high uses, so each city's
    usual gap is taken out first. A city stays at zero until it has enough hours and the bets really helped.
    """
    out = {}
    for city in HOURLY_BETS:
        days = {}
        for (d, c, src), v in book.items():
            if c == city and src == "bets":
                real, ours = book.get((d, c, "actual")), book.get((d, c, "guess"))
                if real and ours:
                    days[d] = [(b, g, a) for b, g, a in zip(v["hours"], ours["hours"], real["hours"]) if None not in (b, g, a)]
        gap = lambda seen: sum(seen[-500:]) / (len(seen[-500:]) + 10)
        gaps, tests = [], []
        for d in sorted(days):
            if len(gaps) >= 24:
                tests.append([(b - gap(gaps), g, a) for b, g, a in days[d]])
            gaps += [b - a for b, g, a in days[d]]
        weight = 0.0
        tests = [t for t in tests if t]
        if len(days) >= BETS_NEED[0] and len(gaps) >= BETS_NEED[1] and len(tests) >= 5:
            off = lambda w, rows: sum(abs(w * b + (1 - w) * g - a) for b, g, a in rows) / len(rows)
            every = [x for t in tests for x in t]
            best = min((0.25, 0.5, 0.75), key=lambda w: off(w, every))
            # closer overall is not enough: it has to keep winning day after day, so one lucky day can't switch it on
            won = [off(0, t) - off(best, t) for t in tests]
            mean = sum(won) / len(won)
            wobble = math.sqrt(sum((x - mean) ** 2 for x in won) / (len(won) - 1) / len(won))
            if off(best, every) < off(0, every) * 0.95 and mean > 3 * wobble:
                weight = best
        out[city] = (round(gap(gaps), 2), weight, len(days), len(gaps))
    return out


def outlook(city, day, book, hours):
    """Real temperatures so far, and what our forecasts say for the hours still to come."""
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
    return dict(now=now, so_far=so_far, ahead=ahead)


def live(rows, book, hours):
    """Update one city's odds with the real temperatures so far. This never changes the call."""
    city, day = rows[0]["city"], rows[0]["date"]
    sky = outlook(city, day, book, hours)
    if not sky:
        return None
    now, so_far, ahead = sky["now"], sky["so_far"], sky["ahead"]
    # if the hourly bets have proven themselves here, let them pull the next hours toward what they expect
    warm, weight = BETS.get(city, (0, 0))[:2]
    expect = book.get((day, city, "bets"), {"hours": [None] * 24})["hours"]
    h = next((i for i in sorted(ahead) if expect[i] is not None), None)
    if weight and h is not None:
        pull = max(-3.0, min(3.0, weight * (expect[h] - warm - ahead[h])))
        ahead = {i: v + pull * 0.8 ** max(0, i - h) for i, v in ahead.items()}
    if ahead:
        peak = max(ahead, key=ahead.get)
        rest, wobble = ahead[peak], min(rows[0]["spread"], 0.7 + 0.16 * (peak - now))
    else:
        rest, wobble = -999.0, 1.0
    raw = max(so_far, rest)
    # what the hidden hourly guesses have taught us: at this hour, in this city, how far off the guess tends to be
    fix = GUESS_FIX.get((city, now))
    if fix and ahead:
        bias, miss, n = fix
        rest += bias
        wobble = max(0.6, (wobble * 5 + miss * n) / (5 + n))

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
    return dict(odds=[round(max(0.0, min(1.0, x)), 3) for x in odds], safe=None if sure is None else odds[sure] if rows[sure]["safe"] == "YES" else 1 - odds[sure],
                hour=now, so_far=round(so_far, 1), high=round(max(so_far, rest), 1), raw=round(raw, 1),
                pick=None if pick is None else odds[pick] if rows[pick]["pick"] == "YES" else 1 - odds[pick])


def learn_hours(log, saved, start=TRUST):
    """The same lesson for the running odds: at 9 AM, noon and 3 PM, who was closer to the final result, us or the bettors?"""
    seen = {}
    for r in log:
        cells = saved.get((r["date"], r["city"], r["ticker"]))
        if r["result"] == "yes" and r["date"] >= SCORE_FROM and cells:
            for slot in ("h9", "h12", "h15"):
                x = cells[SLOTS.index(slot)]
                if x:
                    seen.setdefault(r["city"], []).append((x[0] / 100, (x[1] + x[2]) / 200))
    return learn_trust(seen, start)[0]


def my_report(log, today, saved, brain, stats):
    """Your own page of results. GitHub shows it nicely; the website never links to it or includes it."""
    w, cash = (lambda x: f"{x:.0%}"), (lambda x: f"{'-' if x < 0 else '+'}${abs(x):.2f}")
    scored = [r for r in log if r["date"] >= SCORE_FROM]
    main, past, shown = score(scored), stats["past"], score(public(scored))
    out = [f"# {NAME}: my private report", "", f"Updated {eastern():%A, %b %d at %I:%M %p} Eastern", "", "## Wins and losses", "",
           "| Bets | Won | Lost | Per $1 contract |", "|---|---|---|---|",
           f"| Main bets (public) | {main['wins']} | {main['picks'] - main['wins']} | {cash(main['profit'])} |",
           f"| Picks of the day (on the site) | {shown['wins']} | {shown['picks'] - shown['wins']} | {cash(shown['profit'])} |",
           f"| Hidden practice bets | {stats['wins']} | {stats['n'] - stats['wins']} | {cash(stats['profit'])} |",
           f"| Test replay of {past['nights']} old nights (not your record) | {past['wins']} | {past['bets'] - past['wins']} | {cash(past['profit'])} |", ""]
    if past["problem"]:
        out += [f"**Past nights didn't load:** {past['problem']}", ""]
    if past["off"]:
        out += [f"Average miss: {past['off'][0]:.2f}° before learning, {past['off'][1]:.2f}° after. Corrections are {'on' if past['use'] else 'off, because they did not help'}.", ""]
    if brain.get("release"):
        out += ["## When to release", "", "Past nights replayed at five times of day, betting our way at Kalshi's real prices.", "",
                "| Release at | Our favorite right | Bettors' favorite right | Bets won | Return on money bet |", "|---|---|---|---|---|"]
        out += [f"| {t['name']} | {t['us']} of {t['n']} | {t['them']} of {t['n']} | {t['wins']} of {t['bets']} | {t['profit'] / t['paid'] if t['paid'] else 0:+.1%} |" for t in brain["release"]]
        out += [""]
    out += [f"It trusts its own odds {w(brain['trust'])} at night and {w(brain['live'])} during the day. The rest goes to the bettors. It started at {w(TRUST)}.", ""]

    if BETS:
        out += ["## Hourly bets", "", "| City | Days | Hours | They run warm by | How much we listen |", "|---|---|---|---|---|"]
        out += [f"| {c} | {d} | {n} | {g:+.1f}° | {w(x)} |" for c, (g, x, d, n) in BETS.items()] + [""]

    if GUESS_FIX:
        out += ["## Hidden hourly guesses", "", "Every hour we guess each city's high without showing it, then grade it once the day is over. "
                "The fix is how much we now add at that hour.", "", "| City | Hours learned | Days graded | Usual miss | Average fix |", "|---|---|---|---|---|"]
        by = {}
        for (c, h), (bias, miss, n) in GUESS_FIX.items():
            by.setdefault(c, []).append((bias, miss, n))
        out += [f"| {c} | {len(v)} | {max(x[2] for x in v)} | {sum(x[1] for x in v) / len(v):.1f}° | {sum(x[0] for x in v) / len(v):+.1f}° |" for c, v in sorted(by.items())] + [""]

    if brain.get("pick_test"):
        out += ["## Hidden pick test", "", f"Picks of the day from {TEST_DAYS[0]} to {TEST_DAYS[1]}, after fees. Only a first look: a week is too few picks to prove anything.", "",
                "| Picks | Won | Lost | Per $1 contract |", "|---|---|---|---|"]
        for name, kind, value in (("Midnight high possible", "midnight", "yes"), ("No midnight risk", "midnight", "no"),
                                  ("Forecast before sunrise turned on it", "turned", "yes"), ("Forecast before sunrise held", "turned", "no")):
            done = [(t["side"].lower() == t["result"], float(t["cost"])) for t in brain["pick_test"] if t[kind] == value and t["result"]]
            out.append(f"| {name} | {sum(won for won, _ in done)} | {sum(not won for won, _ in done)} | {cash(sum(won - c - fee(c) for won, c in done))} |")
        out += [""]

    def ahead(rows, i, kind):
        """How many of these bets were more likely than not to win at that hour."""
        n = k = 0
        for r in rows:
            cells = saved.get((r["date"], r["city"], r["ticker"]))
            if r[kind] and cells and cells[i]:
                t = brain["live"] if i >= 4 else trust_in(brain, r["city"])
                p = t * cells[i][0] / 100 + (1 - t) * (cells[i][1] + cells[i][2]) / 200
                n, k = n + 1, k + ((p if r[kind] == "YES" else 1 - p) > 0.5)
        return n, k
    clock = lambda i: (lambda h: f"{(h % 12) or 12} {'AM' if h < 12 else 'PM'}")((i + 20) % 24) + (" (night before)" if i < 4 else "")
    out += ["## Hour by hour", "", "How many bets were ahead at each hour, in each city's own time. Nothing is final until the official high comes out.", "",
            "| Hour | Main bets ahead | Practice bets ahead |", "|---|---|---|"]
    for i in range(len(SLOTS)):
        (a, b), (c, d) = ahead(today, i, "pick"), ahead(today, i, "practice")
        if a or c:
            out.append(f"| {clock(i)} | {f'{b} of {a}' if a else '-'} | {f'{d} of {c}' if c else '-'} |")
    out += ["", "## Best time to bet", "", "What the same rule would have done at other times.", "", "| If we had bet at | Won | Lost | Per $1 contract |", "|---|---|---|---|"]
    out += [f"| {h['name']} | {h['wins']} | {h['n'] - h['wins']} | {cash(h['profit'])} |" for h in stats["hours"]]
    out += ["", "## Practice bets", "", "| Day | City | Bet | Paid | Result |", "|---|---|---|---|---|"]
    for r in sorted((r for r in scored if r["practice"]), key=lambda r: (r["date"], r["city"]), reverse=True)[:60]:
        out.append(f"| {r['date'][5:]} | {r['city']} | {r['practice'].title()} on {r['range']} | {r['practice_cost'] * 100:.0f}¢ | "
                   + ("waiting" if not r["result"] else "**won**" if r["practice"].lower() == r["result"] else "lost") + " |")
    (HERE / "my_report.md").write_text("\n".join(out) + "\n", encoding="utf-8")


def trust_in(brain, city):
    return brain["cities"].get(city, brain["trust"]) if brain else TRUST


def moving(rows, book, hours, prices, trust, day_trust=None):
    """Odds right now: real temperatures so far, mixed with Kalshi's price right now. Never changes the bet.

    Returns (live status or None, our odds per range, the market's odds per range).
    """
    now = live(rows, book, hours) if book else None
    ours, quotes = now["odds"] if now else [r["raw"] for r in rows], [(prices or {}).get(r["ticker"]) for r in rows]
    if not all(quotes):                            # closed or unavailable
        return now, now["odds"] if now else [r["model"] for r in rows], [r["market"] for r in rows]
    trust = day_trust if now and day_trust is not None else trust
    mids = [(yes + 1 - no) / 2 for yes, no in quotes]
    market = [x / (sum(mids) or 1) for x in mids]
    odds = [trust * a + (1 - trust) * b for a, b in zip(ours, market)]
    if now:
        for kind in ("pick", "safe"):
            i = next((i for i, r in enumerate(rows) if r[kind]), None)
            now[kind] = None if i is None else odds[i] if rows[i][kind] == "YES" else 1 - odds[i]
        now["odds"] = [round(x, 3) for x in odds]
    return now, odds, market


def safe_now(rows, odds, prices):
    """The surest bet in this city at this moment, if its price still leaves something. Live only, never on the record."""
    best = None
    for r, p in zip(rows, odds):
        quote = (prices or {}).get(r["ticker"])
        if not quote or r["pick"] or r["safe"]:
            continue
        for side, cost, chance in (("YES", quote[0], p), ("NO", quote[1], 1 - p)):
            if SAFE_PRICE[0] <= cost <= SAFE_PRICE[2] and chance >= SAFE_CHANCE and chance - cost - fee(cost) > 0 and (best is None or chance > best["now"]):
                best = dict(city=r["city"], side=side, range=r["range"], cost=cost, now=chance)
    return best


def history(rows, saved, trust, day_trust=None):
    """Our mixed odds for each range, hour by hour so far, in percent."""
    out = []
    for r in rows:
        cells = saved.get((r["date"], r["city"], r["ticker"]), [])
        out.append([None if x is None else round(t * x[0] + (1 - t) * (x[1] + x[2]) / 2)
                    for i, x in enumerate(cells) for t in [trust if i < 4 or day_trust is None else day_trust]])
    return out


def log_guesses(today, book, hours):
    """Save our hidden guess of each city's high for this hour. It never shows on the site; it's graded tomorrow."""
    have = {}
    if GUESS.exists():
        with GUESS.open(newline="", encoding="utf-8") as fh:
            have = {(r["date"], r["city"], r["hour"]): r for r in csv.DictReader(fh)}
    for (city, day), rows in group(today).items():
        now = live(rows, book, hours) if book else None
        if now and now.get("raw") is not None and now["raw"] > -900:
            have[(day, city, str(now["hour"]))] = dict(date=day, city=city, hour=now["hour"], guess=now["raw"], so_far=now["so_far"])
    keep = sorted(have.values(), key=lambda r: (r["date"], r["city"], int(r["hour"])))
    with GUESS.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["date", "city", "hour", "guess", "so_far"])
        w.writeheader()
        w.writerows(keep)


TEST_DAYS = ("2026-12-23", "2026-12-30")   # the hidden pick test covers these days, then stops adding picks
TURNED = 0.05                    # the forecast before sunrise "turned on" a pick if it cut our own odds by this much
TEST_FIELDS = ["date", "city", "ticker", "range", "side", "cost", "midnight", "evening_high", "evening_odds", "dawn_high", "dawn_odds", "turned", "result"]
MIDNIGHT = {}       # (day, city): could the high come overnight? Filled by scan


def midnight_risk(day, city, forecast_high, book):
    """The same overnight check forecast() makes. If that ran in an earlier update, rebuild it from the saved hourly forecast."""
    if (day, city) in MIDNIGHT:
        return MIDNIGHT[day, city]
    said = (book or {}).get((day, city, "nws"))
    night = [x for h, x in enumerate(said["hours"]) if x is not None and (h < 7 or h >= 19)] if said else []
    return max(night) >= forecast_high - 2 if night else None


def test_picks(log, book, brain):
    """Hidden one-week test. Notes for each pick of the day whether the high could come overnight, and whether the blend's
    run from before sunrise (06Z) turned on it compared with the evening one (18Z). Never changes a pick or the site."""
    have = {}
    if PICK_TEST.exists():
        with PICK_TEST.open(newline="", encoding="utf-8") as fh:
            have = {(r["date"], r["city"], r["ticker"]): r for r in csv.DictReader(fh)}
    now, yes_no = datetime.now(timezone.utc), {True: "yes", False: "no", None: ""}
    for r in log:
        key = r["date"], r["city"], r["ticker"]
        if not r["daily"] or r["city"] not in CITIES or not TEST_DAYS[0] <= r["date"] <= TEST_DAYS[1]:
            continue
        t = have.setdefault(key, dict.fromkeys(TEST_FIELDS, "") | dict(date=r["date"], city=r["city"], ticker=r["ticker"], range=r["range"], side=r["daily"],
                                                                       cost=round(r["daily_cost"], 4)))
        if not t["midnight"]:
            t["midnight"] = yes_no[midnight_risk(r["date"], r["city"], r["forecast"], book)]
        t["result"] = r["result"]
        day = datetime.fromisoformat(r["date"]).replace(tzinfo=timezone.utc)
        if t["dawn_high"] or not day + timedelta(hours=9) <= now <= day + timedelta(days=4):      # the 06Z run is out by about 4 AM Eastern
            continue
        try:
            runs = {}
            for x in csv.DictReader(get(f"{IEM_PAST}?station={CITIES[r['city']][1]}&model=NBS&sts={(day - timedelta(days=1)).date()}T00:00Z"
                                        f"&ets={(day + timedelta(days=1)).date()}T00:00Z&format=csv", text=True).splitlines()):
                if x["ftime"][:13] == f"{(day + timedelta(days=1)).date()} 00" and x.get("txn") not in (None, "", "M") and x.get("xnd") not in (None, "", "M"):
                    runs[x["runtime"][:13]] = float(x["txn"]), float(x["xnd"])
            both = [runs.get(f"{(day - timedelta(days=1)).date()} 18"), runs.get(f"{day.date()} 06")]
            if None in both:
                continue                                   # not out yet: try again next update
            warm, wide = brain["tune"].get(r["city"], (0.0, 1.0))
            n = [int(x) for x in re.findall(r"-?\d+", r["range"])]
            m = dict(strike_type="less_or_equal", cap_strike=n[0]) if "below" in r["range"] else dict(strike_type="greater_or_equal", floor_strike=n[0]) \
                if "above" in r["range"] else dict(strike_type="between", floor_strike=n[0], cap_strike=n[-1])
            odds = [probability(m, high - warm, wide * base_spread(xnd)) for high, xnd in both]
            odds = [p if r["daily"] == "YES" else 1 - p for p in odds]
            t.update(evening_high=both[0][0], evening_odds=round(odds[0], 3), dawn_high=both[1][0], dawn_odds=round(odds[1], 3),
                     turned=yes_no[odds[0] - odds[1] >= TURNED])
        except (OSError, ValueError, KeyError, TypeError) as err:
            print(f"  Pick test, {r['city']}: {err}")
    tmp = PICK_TEST.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, TEST_FIELDS)
        w.writeheader()
        w.writerows(sorted(have.values(), key=lambda t: (t["date"], t["city"])))
    tmp.replace(PICK_TEST)
    return list(have.values())


def learn_guesses():
    """Grade every finished day's hourly guesses against the real high, and learn a fix for each city and hour.

    The fix is pulled toward zero until there are enough days behind it, so one odd day can't swing it.
    """
    if not GUESS.exists() or not HOURS.exists():
        return {}, {}
    with HOURS.open(newline="", encoding="utf-8") as fh:
        highs = {(r["date"], r["city"]): float(r["high"]) for r in csv.DictReader(fh) if r["source"] == "actual" and r.get("high")}
    errs = {}
    with GUESS.open(newline="", encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            city = r["city"]
            if city not in CITIES:
                continue
            local = (datetime.now(timezone.utc) + timedelta(hours=CITIES[city][2])).date().isoformat()
            real = highs.get((r["date"], city))
            if r["date"] >= local or real is None:      # only finished days
                continue
            errs.setdefault((city, int(r["hour"])), []).append((r["date"], real - float(r["guess"])))
    fix, days = {}, {}
    for (city, hour), e in errs.items():
        n = len(e)
        bias = sum(x for _, x in e) / (n + 5)
        miss = math.sqrt(sum(x * x for _, x in e) / n)
        fix[(city, hour)] = (round(max(-4.0, min(4.0, bias)), 2), round(miss, 2), n)
        for d, x in e:
            days.setdefault(city, {}).setdefault(d, []).append(abs(x))
    return fix, days


def lean(city, book):
    """How warm or cold the local forecast has run in this city, as degrees to subtract.

    (The blend gets its own correction from past nights: see learn_city.)

    Uses the last 45 full days, waits for LEARN_DAYS of them, trusts small samples less,
    and never moves a forecast by more than 2 degrees.
    """
    misses = []
    for (d, c, src), v in sorted(book.items()):
        if c == city and src == "actual" and sum(x is not None for x in v["hours"]) >= 22:
            if not 8 <= max(range(24), key=lambda i: -999 if v["hours"][i] is None else v["hours"][i]) <= 19:
                continue                 # overnight highs would teach it the wrong lesson
            said = book.get((d, c, "nws"))
            if said and said["high"] is not None:
                misses.append(said["high"] - v["high"])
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


TOP_PICK = (0.70, 0.90)          # a pick of the day needs at least this chance, and can't cost more than this
PICKS_A_DAY = 5
EVERY = 30                       # minutes between updates (the timer's 25-minute wait plus the run), shown at the bottom of the site


def worth(chance, cost):
    """Expected profit for each dollar bet, if our chance is right."""
    paid = cost + fee(cost)
    return (chance - paid) / paid


def best_bet(rows, odds, prices):
    """The likely winner in this city with the best expected profit: (worth, row, side, cost), or nothing."""
    top, best = max(range(len(rows)), key=lambda i: odds[i]), None
    for i, (r, p) in enumerate(zip(rows, odds)):
        quote = (prices or {}).get(r["ticker"])
        if not quote:
            continue
        for side, cost, chance in (("YES", quote[0], p), ("NO", quote[1], 1 - p)):
            if side == "NO" and i == top:
                continue                           # never bet against the likeliest range
            if 0.05 < cost <= TOP_PICK[1] and chance >= TOP_PICK[0] and (best is None or worth(chance, cost) > best[0]):
                best = (worth(chance, cost), r, side, cost)
    return best


def our_degrees(rows, now, market, trust):
    """Our prediction: the forecast mixed with what bettors expect, never below what it has already reached."""
    high, theirs = now["high"] if now else rows[0]["forecast"], market_degrees(rows, market)
    mixed = high if theirs is None else trust * high + (1 - trust) * theirs
    return round(max(mixed, now["so_far"]) if now else mixed, 1)


def release(today, prices, brain):
    """Lock in the picks of the day, once, with the prices at that moment. They're all graded, win or lose.

    It won't pick after 10 AM Eastern on the day itself, when the weather has already given some answers away.
    """
    if not today or any(r["daily"] for r in today):
        return
    day, clock, cities = today[0]["date"], eastern(), group(today)
    if day < SCORE_FROM or clock.strftime("%Y-%m-%dT%H") >= f"{day}T10" or len(cities) < 15:
        return
    found = []
    for (city, _), rows in cities.items():
        trust = trust_in(brain, city)
        _, odds, market = moving(rows, None, {}, prices, trust)
        for r in rows:
            r["guess"] = our_degrees(rows, None, market, trust)
        main = next((r for r in rows if r["pick"]), None)
        best = (9.0, main, main["pick"], main["cost"]) if main else best_bet(rows, odds, prices)
        if best:
            found.append(best)
    found.sort(key=lambda x: -x[0])
    for _, r, side, cost in found[:max(PICKS_A_DAY, sum(x[0] == 9.0 for x in found))]:
        r["daily"], r["daily_cost"] = side, cost


def public(rows):
    """What the website shows and counts: the picks of the day. Days before those existed keep their main bets."""
    days, out = {r["date"] for r in rows if r["daily"]}, []
    for r in rows:
        r = dict(r)
        if r["date"] in days:
            r["pick"], r["cost"], r["profit"] = r["daily"], r["daily_cost"], ""
            if r["pick"] and r["result"]:
                r["profit"] = round((r["pick"].lower() == r["result"]) - r["cost"] - fee(r["cost"]), 4)
        out.append(r)
    return out


def temp_now(city, book):
    """The latest reading from the city's station, if it's from the last three hours."""
    local = datetime.now(timezone.utc) + timedelta(hours=CITIES[city][2])
    for back in range(4):                      # this hour and the three before it, even across midnight
        at = local - timedelta(hours=back)
        real = (book or {}).get((at.date().isoformat(), city, "actual"))
        if real and real["hours"][at.hour] is not None:
            return round(real["hours"][at.hour], 1)
    return None


def all_days(log, current, book):
    """Every day so far with its picks: won, lost, or still going (with its odds from real temperatures)."""
    days = {}
    try:
        keep = json.loads(DAY_HOURS.read_text()) if DAY_HOURS.exists() else {}
    except ValueError:
        keep = {}
    for (city, date), rows in sorted(group(log).items(), key=lambda x: (x[0][1], x[0][0])):
        bets, p = days.setdefault(date, []), next((r for r in rows if r["pick"]), None)
        if p:
            now = live(rows, book, {}) if book and not p["result"] and date != current else None
            if now and date < current:        # the day is over: Kalshi's last price knows the official reading better than we do
                try:
                    m = get(f"{KALSHI}/markets/{p['ticker']}").get("market", {})
                    bid, ask, last = price(m, "yes_bid"), price(m, "yes_ask"), price(m, "last_price")
                    yes = (bid + ask) / 2 if bid is not None and ask is not None and 0 < ask - bid < 0.5 else last
                    if yes is not None:
                        now = dict(now, pick=min(0.995, max(0.005, yes if p["pick"] == "YES" else 1 - yes)))
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            bets.append(dict(city=city, side=p["pick"], range=p["range"], cost=p["cost"], won=p["profit"] > 0 if p["result"] else None,
                             profit=p["profit"] if p["result"] else None, live=now and now["pick"]))
            got = {src: [None if x is None else round(x, 1) for x in book[date, city, src]["hours"]]
                   for src in ("nws", "nbm", "lamp", "yr", "actual") if book and (date, city, src) in book}
            if got:
                keep.setdefault(date, {}).setdefault(city, {}).update(got)
            bets[-1]["hrs"] = keep.get(date, {}).get(city)
    if book:
        DAY_HOURS.write_text(json.dumps(keep, separators=(",", ":")))
    return [dict(date=d, bets=b) for d, b in days.items()]


def decided(rows, prices):
    """Is this city finished? Either Kalshi has closed it, or its prices say one range has all but won."""
    quotes = [(prices or {}).get(r["ticker"], 0) for r in rows]
    if 0 in quotes:                                # we couldn't load the prices, so we don't know
        return False
    return not any(quotes) or max((q[0] + 1 - q[1]) / 2 for q in quotes if q) >= 0.97


def market_degrees(rows, market):
    """The temperature bettors expect, read from the prices: the middle of their odds. Kalshi's own number needs an account."""
    total, seen = sum(market), 0.0
    if not total:
        return None
    for r, p in zip(rows, market):
        n = [int(x) for x in re.findall(r"-?\d+", r["range"])]
        low, high = (n[0] - 1.5, n[0] + 0.5) if "below" in r["range"] else (n[0] - 0.5, n[0] + 1.5) if "above" in r["range"] else (n[0] - 0.5, n[-1] + 0.5)
        if p and seen + p >= total / 2:
            return round(low + (total / 2 - seen) / p * (high - low), 1)
        seen += p
    return None


def price_now(today):
    """What each bet costs right now on Kalshi. Returns {ticker: (cost of Yes, cost of No)}, or None if closed."""
    events = sorted({r["ticker"].rsplit("-", 1)[0] for r in today})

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
    if not both or cost is None:
        return dict(now=None, say="closed")
    if cost >= 0.99:
        return dict(now=cost, say="maxed")      # all but won: almost nothing left to win
    if cost <= 0.01:
        return dict(now=cost, say="gone")       # bettors think it has lost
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


def announce(today, book, prices=None, brain=None):
    """Write each announcement once: the score after 5:30 PM, tomorrow's picks after 8:30 PM."""
    try:
        news = json.loads(NEWS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        news = []
    picks = [r for r in today if r["pick"]]
    if not today:
        return news
    now, day = eastern(), datetime.fromisoformat(today[0]["date"])
    clock, name = now.hour * 60 + now.minute, f"{day:%A}, {day:%b} {day.day}"
    say = lambda r, side: f"{side.title()} on {r['range']}"
    new = None
    if day.date() > now.date() and clock >= 20 * 60 + 30 or day.date() == now.date() and clock < 180:
        lines = [f"{r['city']}: {say(r, r['pick'])}" for r in sorted(picks, key=lambda r: r["city"])]
        safe = [f"{r['city']}: {say(r, r['safe'])}" for r in today if r["safe"]]
        new = dict(id=f"{today[0]['date']}-picks", at="8:30 PM", title=f"{name} picks are up",
                   short=f"{len(picks)} bet{'s' * (len(picks) != 1)}" + (f" and {len(safe)} safer pick{'s' * (len(safe) != 1)}" if safe else ""),
                   post="\n".join([f"{NAME} picks for {name}", "", *lines, *(["", "Safer picks:", *safe] if safe else []), "", "Not financial advice. We post every miss."]))
        if not picks:
            new.update(title=f"No picks for {name}", short="Nothing was good enough to pick.")
    elif picks and day.date() == now.date() and clock >= 17 * 60 + 30:
        groups, rows = {0: [], 1: [], 2: []}, group(today)
        for r in picks:
            now_live = moving(rows[r["city"], r["date"]], book, {}, prices, trust_in(brain, r["city"]), brain and brain["live"])[0]
            c = now_live["pick"] if now_live else 0.5
            groups[0 if c >= 0.65 else 1 if c >= 0.35 else 2].append(r["city"])
        words = ["looking good", "too close to call", "in trouble"]
        short = ", ".join(f"{len(v)} {words[k]}" for k, v in groups.items() if v)
        new = dict(id=f"{today[0]['date']}-score", at="5:30 PM", title=f"{name} score so far", short=short,
                   post="\n".join([f"{NAME} score for {name}", "", *(f"{words[k].capitalize()}: {', '.join(v)}" for k, v in groups.items() if v),
                                   "", "Not final until Kalshi posts the official highs. Not financial advice."]))
    if new and all(n["id"] != new["id"] for n in news):
        news = ([new] + news)[:6]
        NEWS.write_text(json.dumps(news, indent=1), encoding="utf-8")
    return news


def by_verdict(log):
    """Every graded bet, split by how it looked when we picked it: good, some risk, risky, too risky. [won, total]"""
    out = [[0, 0] for _ in range(4)]
    for r in log:
        if r["pick"] and r["result"]:
            odds = r["model"] if r["pick"] == "YES" else 1 - r["model"]
            risk = 1 - (odds + r["cost"]) / 2
            tier = out[0 if risk < .2 else 1 if risk < .35 else 2 if risk < .5 else 3]
            tier[0] += r["profit"] > 0
            tier[1] += 1
    return out


def safe_record(log):
    """Safe picks are graded on their own, so easy wins never pad the main record."""
    done = [r for r in log if r["safe"] and r["result"]]
    won = [r["safe"].lower() == r["result"] for r in done]
    return dict(n=len(done), wins=sum(won), profit=sum((1 if w else 0) - r["safe_cost"] - fee(r["safe_cost"]) for w, r in zip(won, done)))


SLOTS = [f"e{h}" for h in range(20, 24)] + [f"h{h}" for h in range(24)]      # the evening before, then the day


def load_track():
    if not TRACK.exists():
        return {}
    with TRACK.open(newline="", encoding="utf-8") as fh:
        return {(r["date"], r["city"], r["ticker"]): [tuple(map(int, r[s].split("/"))) if r.get(s) else None for s in SLOTS] for r in csv.DictReader(fh)}


def track(log, book):
    """Behind the scenes: for every range in every city, our odds and Kalshi's price at each hour.

    Saved as our odds / Yes bid / Yes ask, in percent. Prices come from Kalshi's hourly history,
    so hours when this script didn't run still get filled in. Nothing here changes a posted bet.
    """
    saved, now = load_track(), datetime.now(timezone.utc)
    oldest = (now - timedelta(days=3)).date().isoformat()
    need = {k: rows for k, rows in group([r for r in log if r["date"] >= max(oldest, SCORE_FROM) and r["city"] in CITIES]).items()
            if any((r["date"], r["city"], r["ticker"]) not in saved or None in saved[r["date"], r["city"], r["ticker"]] for r in rows)}
    first = {k: datetime.fromisoformat(k[1]).replace(tzinfo=timezone(timedelta(hours=CITIES[k[0]][2]))) - timedelta(hours=4) for k in need}
    for day in sorted({d for _, d in need}):
        keys = [k for k in need if k[1] == day]
        tickers, candles = [r["ticker"] for k in keys for r in need[k]], {}
        start, end = min(int(first[k].timestamp()) for k in keys), min(int(now.timestamp()), max(int(first[k].timestamp()) for k in keys) + 28 * 3600)
        for i in range(0, len(tickers), 60):
            try:
                data = get(f"{KALSHI}/markets/candlesticks?market_tickers={','.join(tickers[i:i + 60])}&start_ts={start}&end_ts={end}&period_interval=60")
                for m in data.get("markets", []):
                    candles[m["market_ticker"]] = sorted((int(c["end_period_ts"]), round(float(c["yes_bid"]["close_dollars"]) * 100),
                                                          round(float(c["yes_ask"]["close_dollars"]) * 100)) for c in m.get("candlesticks", []))
            except (OSError, ValueError, KeyError, TypeError) as err:
                print(f"  Couldn't load the hourly prices for {day}: {err}")
        for k in keys:
            rows, city = need[k], k[0]
            real = book.get((day, city, "actual"), {"hours": [None] * 24})["hours"]
            for n, slot in enumerate(SLOTS):
                stamp = int(first[k].timestamp()) + (n + 1) * 3600            # the end of that hour
                if stamp > now.timestamp():
                    break
                h, chance = n - 4, [r["raw"] for r in rows]
                if h >= 0 and real[h] is None and stamp > now.timestamp() - 3 * 3600:
                    break                                                    # that hour's temperature isn't in yet
                if h >= 0:
                    seen = dict(book)
                    seen[day, city, "actual"] = dict(high=None, hours=[x if i <= h else None for i, x in enumerate(real)])
                    then = live(rows, seen, {})
                    chance = then["odds"] if then else chance
                for r, p in zip(rows, chance):
                    cells = saved.setdefault((day, city, r["ticker"]), [None] * len(SLOTS))
                    quote = next(((b, a) for t, b, a in reversed(candles.get(r["ticker"], [])) if t <= stamp), None)
                    if cells[n] is None and quote:
                        cells[n] = (round(p * 100), *quote)
    tmp = TRACK.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "city", "ticker"] + SLOTS)
        for (d, c, t), cells in sorted(saved.items()):
            w.writerow([d, c, t] + ["" if x is None else "/".join(map(str, x)) for x in cells])
    tmp.replace(TRACK)
    return saved


# (name, hours from midnight UTC of the day itself, which forecast run was out by then: day before or same day, hour)
MOMENTS = (("11 AM the day before", -8, -1, "12"), ("3 PM the day before", -4, -1, "12"), ("9 PM the day before", 2, -1, "18"),
           ("8 AM that day", 13, 0, "06"), ("11 AM that day", 16, 0, "12"))


def release_test():
    """Replay past nights at five release times: were we closer than the bettors, and would our bets have made money?

    Uses the forecast that was already out at each time and Kalshi's real prices. It doesn't peek at the day's
    temperatures, so the same-day rows are a little harder on us than real life.
    """
    cols = ["date", "city", "ticker"] + [f"{k}{i}" for i in range(len(MOMENTS)) for k in ("bid", "ask", "txn", "xnd")]
    rows, began = [], time.time()
    try:
        if RELEASE.exists():
            with RELEASE.open(newline="", encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
        past = [r for r in load_past() if r["ticker"] != "-"]
        info, have = {r["ticker"]: r for r in past}, {(r["date"], r["city"]) for r in rows}
        need = {}
        for r in past:
            if (r["date"], r["city"]) not in have:
                need.setdefault(r["city"], {}).setdefault(r["date"], []).append(r)

        def runs(city):
            try:
                days, out = sorted(need[city]), {}
                for x in csv.DictReader(get(f"{IEM_PAST}?station={CITIES[city][1]}&model=NBS&sts={datetime.fromisoformat(days[0]).date() - timedelta(days=1)}T00:00Z"
                                            f"&ets={datetime.fromisoformat(days[-1]).date() + timedelta(days=1)}T00:00Z&format=csv", text=True).splitlines()):
                    if x.get("txn") not in (None, "", "M") and x.get("xnd") not in (None, "", "M"):
                        out[x["runtime"][:13], x["ftime"][:13]] = (x["txn"], x["xnd"])
                return city, out
            except (OSError, ValueError, KeyError, TypeError):
                return city, None

        def quotes(day):
            out, zero = {}, int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())
            tickers = [r["ticker"] for c in need for r in need[c].get(day, [])]
            if time.time() - began > 240:
                return day, None
            try:
                for i in range(0, len(tickers), 60):
                    for m in get(f"{KALSHI}/markets/candlesticks?market_tickers={','.join(tickers[i:i + 60])}&start_ts={zero - 10 * 3600}&end_ts={zero + 17 * 3600}&period_interval=60").get("markets", []):
                        out[m["market_ticker"]] = sorted((int(c["end_period_ts"]) - zero, c["yes_bid"]["close_dollars"], c["yes_ask"]["close_dollars"]) for c in m.get("candlesticks", [])
                                                         if (c.get("yes_bid") or {}).get("close_dollars") and (c.get("yes_ask") or {}).get("close_dollars"))
                return day, out
            except (OSError, ValueError, KeyError, TypeError):
                return day, None
        if need:
            with ThreadPoolExecutor(3) as pool:
                blends = dict(pool.map(runs, need))
                prices = dict(pool.map(quotes, sorted({d for x in need.values() for d in x}, reverse=True)))
            for city, days in need.items():
                for day, found in days.items():
                    if blends.get(city) is None or prices.get(day) is None:
                        continue                   # try again next time
                    d = datetime.fromisoformat(day).date()
                    for r in found:
                        x = dict(date=day, city=city, ticker=r["ticker"])
                        for i, (_, at, back, run) in enumerate(MOMENTS):
                            q = [c for c in prices[day].get(r["ticker"], []) if c[0] <= at * 3600]
                            said = blends[city].get((f"{d + timedelta(days=back)} {run}", f"{d + timedelta(days=1)} 00"))
                            if q and said:
                                x.update({f"bid{i}": q[-1][1], f"ask{i}": q[-1][2], f"txn{i}": said[0], f"xnd{i}": said[1]})
                        rows.append(x)
            tmp = RELEASE.with_suffix(".tmp")
            with tmp.open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, cols)
                w.writeheader()
                w.writerows(sorted(rows, key=lambda r: (r["date"], r["city"], r["ticker"])))
            tmp.replace(RELEASE)
        out, nights = [], {}
        for x in rows:
            if x["ticker"] in info:
                nights.setdefault((x["city"], x["date"]), []).append((x, info[x["ticker"]]))
        for i, (name, *_) in enumerate(MOMENTS):
            t = dict(name=name, n=0, us=0, them=0, bets=0, wins=0, profit=0.0, paid=0.0)
            for (city, day), pairs in nights.items():
                if not all(x.get(f"bid{i}") and x.get(f"txn{i}") for x, _ in pairs) or sum(r["result"] == "yes" for _, r in pairs) != 1:
                    continue
                markets = [dict(ticker=r["ticker"], strike_type=r["kind"], floor_strike=r["lo"], cap_strike=r["hi"], yes_bid_dollars=x[f"bid{i}"], yes_ask_dollars=x[f"ask{i}"],
                                yes_sub_title=r["ticker"]) for x, r in pairs]
                found = analyse(markets, float(pairs[0][0][f"txn{i}"]), day, city, base_spread(pairs[0][0][f"xnd{i}"]), 0.5)
                right = {r["ticker"]: r["result"] for _, r in pairs}
                t["n"] += 1
                t["us"] += right[max(found, key=lambda r: r["raw"])["ticker"]] == "yes"
                t["them"] += right[max(found, key=lambda r: r["market"])["ticker"]] == "yes"
                pick = next((r for r in found if r["pick"]), None)
                if pick:
                    won = pick["pick"].lower() == right[pick["ticker"]]
                    t["bets"], t["wins"], t["paid"] = t["bets"] + 1, t["wins"] + won, t["paid"] + pick["cost"] + fee(pick["cost"])
                    t["profit"] += won - pick["cost"] - fee(pick["cost"])
            out.append(t)
        return out
    except (OSError, ValueError, KeyError, TypeError) as err:
        print(f"  Couldn't test release times: {err}")
        return []


def study(log, saved, brain):
    """What the tracking shows so far: the hidden practice bets, and which hour would have been best to bet."""
    done = [r for r in log if r["date"] >= SCORE_FROM and r["practice"] and r["result"]]
    won = [r["practice"].lower() == r["result"] for r in done]
    out = dict(n=len(done), wins=sum(won), trust=brain["trust"], cities={c: round(v, 2) for c, v in brain["cities"].items()}, past=brain["report"], hours=[],
               tracked=sum(x is not None for v in saved.values() for x in v),
               profit=sum((1 if w else 0) - r["practice_cost"] - fee(r["practice_cost"]) for w, r in zip(won, done)))
    nights = [rows for rows in group([r for r in log if r["date"] >= SCORE_FROM]).values() if all(r["result"] for r in rows)]
    for name, slot in (("9 PM the night before", "e21"), ("8 AM", "h8"), ("11 AM", "h11"), ("2 PM", "h14")):
        i, n, wins, profit = SLOTS.index(slot), 0, 0, 0.0
        for rows in nights:
            best = None
            for r in rows:
                cells = saved.get((r["date"], r["city"], r["ticker"]))
                if not cells or not cells[i] or not cells[i + 1]:
                    continue
                w, (p, bid, ask), (_, bid2, ask2) = brain["cities"].get(r["city"], brain["trust"]), cells[i], cells[i + 1]
                p = w * p / 100 + (1 - w) * (bid + ask) / 200
                for side, cost, chance in (("yes", ask2 / 100, p), ("no", 1 - bid2 / 100, 1 - p)):     # pay the next hour's price
                    edge = chance - cost - fee(cost)
                    if 0.01 < cost < 0.99 and chance >= MIN_CHANCE and edge >= MIN_EDGE and (best is None or edge > best[0]):
                        best = (edge, r["result"] == side, cost)
            if best:
                n, wins, profit = n + 1, wins + best[1], profit + best[1] - best[2] - fee(best[2])
        out["hours"].append(dict(name=name, n=n, wins=wins, profit=profit))
    return out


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


def scan_all(cities, brain):
    def one(city):
        try:
            return city, scan(city, brain), None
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
        for k in ("practice", "daily"):
            r[k] = r.get(k) or ""
        for k in ("forecast", "spread", "model", "market", "cost", "profit", "safe_cost", "raw", "practice_cost", "daily_cost", "guess"):
            r[k] = float(r[k]) if r.get(k) not in (None, "") else ""
        if r["raw"] == "":                           # nights before the odds were mixed
            r["raw"] = r["model"]
            r["practice"], r["practice_cost"] = r["pick"], r["cost"]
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


def ten(r):
    """What a pick made or lost if you put $10 on it: $10 buys 10 / (price + fee) contracts."""
    return r["profit"] * 10 / (r["cost"] + fee(r["cost"]))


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
               cost=sum(r["cost"] + fee(r["cost"]) for r in picks), profit=sum(r["profit"] for r in picks),
               profit10=round(sum(ten(r) for r in picks), 2))
    return out


def bets_view(today, book):
    """For the page: what hourly bettors expect next in each city, and whether we listen to them yet."""
    out = {}
    for r in today:
        real = (book or {}).get((r["date"], r["city"], "actual"), {"hours": [None] * 24})["hours"]
        last = max((i for i, x in enumerate(real) if x is not None), default=-1)
        said = (book or {}).get((r["date"], r["city"], "bets"), {"hours": [None] * 24})["hours"]
        h = next((i for i in range(last + 1, 24) if said[i] is not None), None)
        if h is not None:
            _, weight, days, _ = BETS.get(r["city"], (0, 0, 0, 0))
            out[r["city"]] = dict(hour=h, temp=said[h], used=bool(weight), days=days, need=BETS_NEED[0])
    return out


def report(today, log, skipped, demo=False, hours=None, book=None, prices=None, news=None, saved=None, brain=None):
    today, log = public(today), public(log)
    if not demo:
        log = [r for r in log if r["date"] >= RECORD_FROM]
    days = {}
    for r in log:
        days.setdefault(r["date"], []).append(r)
    daily = [dict(date=d, **score(days[d])) for d in sorted(days)]
    cities, sure = [], []
    for (city, day), rows in group(today).items():
        live_day = demo or day >= SCORE_FROM          # no calls or links for the test run
        p = next((r for r in rows if r["pick"] and live_day), None)
        f = next((r for r in rows if r["safe"] and live_day), None)
        w = trust_in(brain, city)
        now, odds_now, market_now = moving(rows, book if live_day else None, hours or {}, prices, w, brain and brain["live"])
        past = history(rows, saved or {}, w, brain and brain["live"])
        over = bool(live_day and now and decided(rows, prices))
        sure += [x for x in [live_day and safe_now(rows, odds_now, prices)] if x]
        chance = lambda r, side: (lambda x: x if side == "YES" else 1 - x)(odds_now[rows.index(r)])
        check_p = p and price_check(p, p["pick"], p["cost"], prices, now["pick"] if now else chance(p, p["pick"]))
        check_f = f and price_check(f, f["safe"], f["safe_cost"], prices, now["safe"] if now else chance(f, f["safe"]))
        cities.append(dict(safe=f and dict(check=check_f, side=f["safe"], range=f["range"], cost=f["safe_cost"], model=f["model"], mini=f["safe_cost"] >= SAFE_PRICE[1]),
                           city=city, date=day, f=rows[0]["forecast"],
                           over=over, bettors=market_degrees(rows, market_now), stn=CITIES[city][1] if city in CITIES else None, temp=temp_now(city, book) if city in CITIES else None,
                           guess=our_degrees(rows, now, market_now, brain["live"] if brain and now else w), first=rows[0]["guess"] or rows[0]["forecast"], close=(datetime.fromisoformat(day) + timedelta(hours=23, minutes=59) - timedelta(hours=CITIES[city][2])).strftime("%Y-%m-%dT%H:%M:00Z") if city in CITIES else "",
                           event="" if demo or not live_day else rows[0]["ticker"].rsplit("-", 1)[0].lower(),
                           live=now,
                           rows=[dict(range=r["range"], model=r["model"], market=r["market"], now=round(a, 3), bettors=round(b, 3), past=h) for r, a, b, h in zip(rows, odds_now, market_now, past)],
                           pick=p and dict(check=check_p, side=p["pick"], range=p["range"], cost=p["cost"], model=p["model"])))
    board = [dict(city=c, **score([r for r in log if r["city"] == c])) for c in sorted({r["city"] for r in log})]
    graded = sorted((r for r in log if r["pick"] and r["result"]), key=lambda r: r["date"], reverse=True)
    clock = datetime.now(timezone.utc) - timedelta(hours=5)
    data = dict(today=sorted(cities, key=lambda c: c["city"]), score=score(log), daily=[d for d in daily if d["days"]],
                board=[b for b in board if b["days"]], skipped=skipped, start=RECORD_FROM, enough=ENOUGH_DAYS, demo=demo,
                recent=[dict({k: r[k] for k in ("date", "city", "pick", "range", "profit")}, profit10=round(ten(r), 2)) for r in graded[:30]],
                discord=DISCORD, fee=FEE_RATE, hours=hours or {}, safe=safe_record(log), tiers=by_verdict(log), days=[] if demo else all_days(log, max((r["date"] for r in today), default=""), book), bets={} if demo else bets_view(today, book), sure=sorted(sure, key=lambda x: -x["now"])[:8], news=(news or [])[:2], prev=previous(log, max((r["date"] for r in today), default=""), book), learned=full_days(book) if book else 0, need=LEARN_DAYS, board2=leaderboard(book, log) if book else [], made=datetime.now(timezone.utc).isoformat(timespec="seconds"), every=EVERY, updated=f"{clock:%B} {clock.day}, {clock:%I:%M %p} EST")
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
        brain = learn(log)
        brain["release"] = release_test()
        seen = {(r["city"], r["date"]) for r in log}
        # the first scan of each day counts; no do-overs
        day = target_day()
        todo = [c for c in CITIES if (c, day.isoformat()) not in seen] if day else []
        print(f"Scanning {len(todo)} cities (about a minute)..." if todo else "Nothing new to scan right now. Refreshing the page.")
        skipped = []
        for city, rows, problem in scan_all(todo, brain):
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
        book = hourly_bets(today, remember(today, hours), hours)
        BETS.update(learn_bets(book))
        fix, graded = learn_guesses()
        GUESS_FIX.clear()
        GUESS_FIX.update(fix)
        if "--site" in sys.argv:
            log_guesses(today, book, hours)
        prices, saved = price_now(today), track(log, book)
        release(today, prices, brain)
        save_log(log)
        brain["live"] = learn_hours(log, saved, brain["trust"])
        try:
            brain["pick_test"] = test_picks(log, book, brain)
        except Exception as err:             # a hidden test must never stop the site
            print(f"  The hidden pick test had a problem: {type(err).__name__}: {err}")
        my_report(log, today, saved, brain, study(log, saved, brain))
        out.write_text(report(today, log, skipped, hours=hours, book=book, prices=prices, saved=saved, brain=brain,
                              news=announce(public(today), book, prices, brain)), encoding="utf-8")
        if "--site" in sys.argv:          # GitHub's save step commits whatever is staged
            subprocess.run(["git", "add", *(x.name for x in (LOG, HOURS, GUESS, PICK_TEST, DAY_HOURS, NEWS, TRACK, PAST, RELEASE, HERE / "my_report.md") if x.exists())], cwd=HERE, check=False)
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

PAGE = r'''<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><script>try{var hc=localStorage.getItem('hcsky');if(hc)document.documentElement.style.setProperty('--sky',hc)}catch(e){}</script><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>__NAME__ | How Warm Will It Get?</title><meta property="og:title" content="__NAME__ | How Warm Will It Get?"><meta property="og:description" content="Daily high temperature picks for 20 US cities. Every pick graded in public."><meta name="description" content="Daily high temperature picks for 20 US cities. Every pick graded in public.">
<meta name="theme-color" content="#07080a"><meta name="apple-mobile-web-app-title" content="__NAME__">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 160 160'%3E%3Cdefs%3E%3ClinearGradient id='hcg' gradientUnits='userSpaceOnUse' x1='0' y1='10' x2='124' y2='90'%3E%3Cstop stop-color='%23ffe27a'/%3E%3Cstop offset='.45' stop-color='%23ffb21f'/%3E%3Cstop offset='1' stop-color='%23ff4a12'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='160' height='160' rx='36' fill='%230b0706'/%3E%3Cg transform='translate(10 30)'%3E%3Cdefs%3E%3Cmask id='j60341242382248258' maskUnits='userSpaceOnUse' x='0' y='0' width='170' height='100'%3E%3Crect width='170' height='100' fill='%23fff'/%3E%3Cpath transform='translate(97.5 0) scale(.849 1) translate(-99 0)' d='M99 27Q101.89 46.09 116 50Q101.89 53.91 99 73Q96.11 53.91 82 50Q96.11 46.09 99 27z' fill='%23000'/%3E%3Cpath d='M105 50L170 -32.11V132.11z' fill='%23000'/%3E%3C/mask%3E%3C/defs%3E%3Cg fill='url(%23hcg)'%3E%3Cpath d='M6 10H29V38H47V10H70V90H47V61H29V90H6z'/%3E%3Cg transform='translate(60 0) scale(1.178 1) translate(-60 0)'%3E%3Cg mask='url(%23j60341242382248258)' fill='url(%23hcg)'%3E%3Cpath d='M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z'/%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/svg%3E">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Archivo:wdth,wght@75..125,300..800&display=swap" rel="stylesheet">
<style>
@property --sky{syntax:"<color>";inherits:true;initial-value:#5b6470}@property --t{syntax:"<color>";inherits:true;initial-value:#ff6a2b}@property --t2{syntax:"<color>";inherits:true;initial-value:#7a2410}
:root{color-scheme:dark;--bg:#07080a;--ink:#f3f6f7;--dim:#aab1ba;--line:#ffffff14;--card:linear-gradient(180deg,#14161a,#0f1114);--mk:#8b939d;--win:#84e3ab;--lose:#ff9a8c;transition:--t .9s,--t2 .9s,--sky .6s}
*{box-sizing:border-box;min-width:0}body{margin:0;background:var(--bg);color:var(--ink);font:400 16px/1.45 Archivo,system-ui,sans-serif;overflow-x:clip;font-variant-numeric:tabular-nums}
.sky{position:absolute;inset:0 0 auto;height:1250px;z-index:-1;overflow:hidden;-webkit-mask:linear-gradient(#000 50%,#0000);mask:linear-gradient(#000 50%,#0000)}
.sky::before,.sky::after{content:"";position:absolute;width:110vmax;height:110vmax;border-radius:50%;background:radial-gradient(closest-side,color-mix(in srgb,var(--sky) 42%,#0000),#0000);left:-52vmax;top:-48vmax;animation:a 24s ease-in-out infinite alternate}
.sky::after{background:radial-gradient(closest-side,color-mix(in srgb,var(--sky) 28%,#0000),#0000);left:auto;right:-50vmax;top:-18vmax;animation-duration:32s;animation-direction:alternate-reverse}
@keyframes a{to{transform:translate(9vmax,6vmax) scale(1.12)}}
h1,h2,p{margin:0}h1{font-size:clamp(25px,3vw,36px);font-weight:650;letter-spacing:-.02em;line-height:1.1}h2{font-size:18px;font-weight:650;line-height:1.2}
.w{max-width:1320px;margin:auto;padding:0 20px}.dim{color:var(--dim)}small{font-size:13.5px}button{font:inherit;color:inherit;background:none;border:0;cursor:pointer}:focus-visible{outline:2px solid #fff;outline-offset:2px}
.demo{background:#ffd84d;color:#1c1600;padding:9px 20px;font-weight:700;text-align:center}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
nav{display:flex;justify-content:space-between;align-items:center;gap:16px;padding-block:20px 26px}nav>b{font-weight:800;font-stretch:116%;letter-spacing:-.02em;font-size:20px;display:flex;align-items:center;gap:10px}nav>b svg{flex:none}
.cta{background:#fff;color:#07080a;font-weight:700;text-decoration:none;padding:11px 18px;border-radius:99px}
.intro{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:end;gap:8px 30px;margin-bottom:20px}.intro .dim,.now .dim{color:#dfe3e8}
.g{display:grid;grid-template-columns:repeat(12,minmax(0,1fr));gap:16px}.c{background:var(--card);border:1px solid var(--line);border-radius:26px;padding:22px}
.s3{grid-column:span 3}.s4{grid-column:span 4}.s5{grid-column:span 5}.s7{grid-column:span 7}.s8{grid-column:span 8}.s12{grid-column:span 12}
@media(max-width:1000px){.s4,.s5,.s7,.s8{grid-column:span 12}.s3{grid-column:span 6}.g{gap:12px}.c{border-radius:22px;padding:18px}}
.h{display:flex;justify-content:space-between;align-items:center;gap:12px}
/* city */
.now{display:flex;flex-direction:column;background:linear-gradient(180deg,#101215 45%,color-mix(in srgb,var(--t) 26%,#101215));transition:--t .7s}.now>.h{align-items:flex-start}.now h2{font-size:24px}.now{position:relative}#card{display:flex;flex-direction:column;flex:1}#card>.h{padding-right:112px;min-height:58px;align-items:flex-start}.now .arrows{position:absolute;right:22px;top:22px;z-index:2;display:flex;gap:8px}.arrows button{width:44px;height:44px;border-radius:50%;background:#ffffff14;font-size:18px}.arrows button:hover{background:#ffffff2b}
.temp{font-size:clamp(118px,13vw,184px);font-weight:300;line-height:.9;letter-spacing:-.06em;margin:0;padding:20px 0 12px}
.pick{background:#0a0b0dcc;border-radius:18px;padding:15px 16px}.pick strong{display:block;font-size:20px;font-weight:650;margin:1px 0 12px}.meter{height:8px;border-radius:9px;background:#ffffff1f;position:relative}.meter i{position:absolute;inset:0 auto 0 0;border-radius:9px;background:var(--t)}.meter u{position:absolute;top:-4px;width:3px;height:16px;border-radius:3px;background:#fff}
.ends{display:flex;justify-content:space-between;margin-top:9px;font-size:13.5px}
/* map */
.mapc{display:flex;flex-direction:column;justify-content:space-between;gap:10px}.map{position:relative;aspect-ratio:975/610;cursor:pointer;width:100%;max-width:820px;margin:auto}.map svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}.gl{transition:opacity .4s}.pin{position:absolute;transform:translate(-50%,-50%);pointer-events:none;text-align:center;font-weight:700;font-size:clamp(12px,1.2vw,15.5px);line-height:1}.pin span{display:block;background:#07080ad9;border-radius:99px;padding:4px 5px 4px 8px}.pin i{display:block;width:9px;height:9px;border-radius:50%;background:#07080a;margin:0 auto 3px;border:2px solid #fff}
.pin.nolabel span{display:none}.pin.nolabel i{margin:0}.pin:not(.nolabel){z-index:1}.pin.on{z-index:2}.pin.on i{background:#fff;box-shadow:0 0 0 4px #07080a,0 0 0 7px #fff}.pin.on span{position:relative;top:6px;background:#fff;color:#07080a}
.keyn{font-size:13.5px;color:var(--dim)}.key{display:flex;flex-wrap:wrap;align-items:center;gap:10px;font-size:13.5px;color:var(--dim)}.key{gap:8px 18px}.key i{display:inline-block;width:11px;height:11px;border-radius:50%;background:var(--c);box-shadow:0 0 10px var(--c);margin-right:7px}
/* strip */
.strip{display:flex;gap:8px;overflow-x:auto;padding:12px;scrollbar-width:none}.strip::-webkit-scrollbar{display:none}.strip button{flex:1 0 auto;min-width:max-content;padding:11px 12px;border-radius:17px;text-align:center;font-size:13.5px;white-space:nowrap}.strip b{display:block;font-size:22px;font-weight:600;margin-bottom:7px;line-height:1.1}.strip i{display:block;width:26px;height:5px;border-radius:9px;margin:0 auto 8px;background:var(--c)}.strip [aria-pressed=true]{background:#fff;color:#07080a}
/* tiles and charts */
.tile .v{font-size:clamp(30px,3.5vw,46px);font-weight:500;letter-spacing:-.03em;line-height:1.1;margin:12px 0 3px}
.odds{display:flex;align-items:flex-end;gap:clamp(6px,1.4vw,18px);height:232px;margin-top:20px}.odds>div{flex:1;height:100%;display:flex;flex-direction:column;justify-content:flex-end;text-align:center;font-size:12.5px;line-height:1.2}.pair{display:flex;align-items:flex-end;justify-content:center;gap:4px;height:176px}.pair i{width:42%;max-width:26px;border-radius:8px 8px 3px 3px;background:var(--c);min-height:3px;position:relative;transition:height .5s cubic-bezier(.2,.8,.2,1)}.pair em{position:absolute;bottom:100%;left:50%;transform:translateX(-50%);font-style:normal;font-size:12px;padding-bottom:3px}
.lb{min-height:46px;padding-top:9px;color:var(--dim)}.pk .lb{color:#fff;font-weight:700}.leg{display:flex;gap:14px;white-space:nowrap;font-size:13.5px;color:var(--dim)}.leg i{display:inline-block;width:10px;height:10px;border-radius:4px;background:var(--c);margin-right:6px}
#line{display:block;width:100%;height:170px;margin-top:14px;overflow:visible}.days{display:grid;grid-template-columns:repeat(30,1fr);gap:4px;margin:16px 0 8px}.days i{height:18px;border-radius:5px;background:#ffffff14}.days .y{background:var(--t)}.days .n{background:var(--mk)}@media(max-width:600px){.days{gap:3px}.days i{border-radius:3px}}
/* tables */
.tabs{flex:none;display:flex;gap:4px;background:#ffffff12;border-radius:99px;padding:4px}.tabs button{flex:none;white-space:nowrap;padding:8px 14px;border-radius:99px;font-size:14px;min-height:38px}.tabs [aria-pressed=true]{background:#fff;color:#07080a;font-weight:650}
table{width:100%;border-collapse:collapse;margin-top:12px}th{font-size:13.5px;font-weight:500;color:var(--dim)}td,th{text-align:left;padding:12px 10px 12px 0;border-bottom:1px solid var(--line)}tr:last-child td{border:0}#picks tbody tr{cursor:pointer}#picks tbody tr:hover td{color:#fff;background:#ffffff0a}td button{padding:0;font-weight:650;text-align:left}
.chip{display:inline-block;min-width:46px;text-align:center;border-radius:10px;padding:5px 6px;font-weight:700;color:#07080a;background:var(--c)}.y{color:var(--win)}.n{color:var(--lose)}.r{text-align:right;padding-right:4px}
@media(max-width:640px){.wide{display:none}table{font-size:14.5px}td,th{padding-right:9px}td.r,th.r{padding-left:6px;white-space:nowrap}.chip{min-width:40px}.tabs button{padding:8px 10px}}
.say{font-size:clamp(20px,2vw,24px);font-weight:650;line-height:1.2;margin:2px 0 14px}.go{display:flex;align-items:center;justify-content:center;min-height:48px;margin-top:12px;border-radius:16px;background:#fff;color:#07080a;font-weight:650;text-decoration:none;text-align:center}.go:hover{background:#ffffffd9}.risk{--c:#84e3ab;margin-top:14px;padding-top:13px;border-top:1px solid var(--line)}.r1{--c:#f6cd56}.r2{--c:#ffa15c}.r3{--c:#ff8072}.risk>div:first-child{display:flex;justify-content:space-between}.risk b{color:var(--c);font-weight:650}.seg{display:grid;grid-template-columns:repeat(4,1fr);gap:5px;margin:8px 0}.seg i{height:8px;border-radius:9px;background:#ffffff1c}.r0 i:nth-child(-n+1),.r1 i:nth-child(-n+2),.r2 i:nth-child(-n+3),.r3 i{background:var(--c)}.src{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:16px 0 6px}.src div{border-left:4px solid var(--c);padding:2px 0 2px 11px;font-size:14px;line-height:1.3}.src b{display:block;font-size:24px;font-weight:600;line-height:1.2}#hc{display:block;width:100%;height:270px;touch-action:pan-y;cursor:crosshair}@media(max-width:600px){.src{grid-template-columns:1fr 1fr}}.facts{margin-left:auto;font-size:14px;color:#dfe3e8;white-space:nowrap}nav .facts b{display:inline;font-size:14px;font-weight:650}nav .facts b::before{display:none}nav #cta:empty{display:none}nav{position:relative;z-index:10}.pitch summary{font-size:clamp(24px,2.8vw,34px);letter-spacing:-.02em}.pitch>div{display:grid;grid-template-columns:repeat(4,1fr);gap:18px 34px;margin-top:20px}.pitch strong{display:block;margin-bottom:2px}@media(max-width:1000px){.pitch>div{grid-template-columns:1fr 1fr}}@media(max-width:560px){.pitch>div{grid-template-columns:1fr}.facts{font-size:13px}.facts .xl{display:none}}.tx{display:grid;grid-template-columns:50px 1fr auto;gap:13px;align-items:center;width:100%;text-align:left;padding:11px 16px 11px 11px;border-radius:18px;margin-top:8px;background:linear-gradient(90deg,color-mix(in srgb,var(--c) 34%,#15171b),#15171b 85%)}.tx:hover{background:linear-gradient(90deg,color-mix(in srgb,var(--c) 50%,#15171b),#1b1e23 85%)}.tx u{text-decoration:none;display:grid;place-items:center;width:50px;height:50px;border-radius:50%;background:#07080a;font-weight:650;font-size:17px}.tx strong{display:block;font-weight:650}.tx span{font-size:14.5px}.tx em{font-style:normal;text-align:right;font-weight:650;color:var(--c)}.tx em small{display:block;color:var(--dim);font-weight:400}.txs{display:grid;grid-template-columns:repeat(auto-fit,minmax(310px,1fr));gap:0 14px}.lv{margin-top:14px;padding:11px 13px;border-radius:14px;background:#ffffff12}.lv>div{display:flex;justify-content:space-between;gap:10px}.lv b,.lv div>span{white-space:nowrap}.lv b{font-weight:650}.lv span::before{content:"";display:inline-block;width:8px;height:8px;border-radius:50%;background:#4fe08d;margin-right:7px;animation:bl 1.6s infinite}@keyframes bl{50%{opacity:.25}}.lb2{display:grid;grid-template-columns:150px 1fr 120px;gap:12px;align-items:center;padding:9px 0;font-size:15px}.lb2 i{display:block;height:10px;border-radius:9px;background:var(--t)}.lb2 span:last-child{text-align:right}@media(max-width:560px){.lb2{grid-template-columns:118px 1fr 92px;font-size:14px}}.c[hidden]{display:none}.bet{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;font-size:clamp(27px,2.5vw,33px);font-weight:700;letter-spacing:-.02em;line-height:1.1;margin:8px 0 10px}.bet b{background:var(--t);color:#140b08;border-radius:13px;padding:5px 14px 6px;font-weight:800}.tip{font-size:14px;text-align:center;margin-top:10px;color:#f4e6de}.yn{display:inline-block;background:var(--c);color:#140b08;border-radius:7px;padding:1px 8px;font-weight:750;font-size:14px;margin-right:7px}.sbar{display:flex;gap:4px;margin:12px 0 10px}.sbar i{height:12px;flex:var(--n);border-radius:9px;background:var(--c);box-shadow:0 0 14px color-mix(in srgb,var(--c) 50%,#0000)}.sleg{display:flex;flex-wrap:wrap;gap:4px 20px;font-size:15px;margin-bottom:6px}.sleg b{color:var(--c);font-size:19px;font-weight:700;margin-right:5px}.tx[disabled],div.tx{cursor:default}.lvl{margin:18px 0 0;font-weight:650;font-size:16.5px}.lvl small{display:block;font-weight:400;color:var(--dim);font-size:14px}.was{font-size:14.5px;color:#dfe3e8;margin:0 0 14px}.strip button[aria-pressed=true],.strip button[aria-pressed=true]:hover{background:#fff!important;color:#07080a}.pl{font-size:17px;line-height:1.35;margin-bottom:24px}.rul{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:3px;text-align:center;font-size:13px}.rul{position:relative}.rul button{padding:0;min-height:46px;display:block;font-size:13px}.rul .past{opacity:.3}.rul button[aria-pressed=true] i{box-shadow:0 0 0 3px #fff,0 0 16px 2px currentColor}.rul button:hover i{filter:brightness(1.15)}.tell{font-size:15px;min-height:44px;line-height:1.4;margin-top:9px;color:#eceff3}.rul i{display:block;height:20px;border-radius:6px;margin-bottom:5px}.rul .ok i{background:#4fe08d}.rul .no i{background:#ff5a48}.rul .at i{outline:3px solid #fff;outline-offset:-1px}.rul .at span{font-weight:750;color:#fff}.rul em{position:absolute;top:-19px;width:20px;margin-left:-10px;transition:left .45s cubic-bezier(.3,.8,.3,1);font-style:normal;font-size:13px;line-height:1}.rk{display:flex;flex-wrap:wrap;gap:3px 15px;font-size:13.5px;color:var(--dim);margin-top:9px}.rk i{display:inline-block;width:10px;height:10px;border-radius:3px;background:var(--c);margin-right:6px}.dd{position:relative}.dd>summary{white-space:nowrap;display:flex;gap:7px;min-height:38px;padding:0 14px;border-radius:99px;background:#ffffff14;font-size:14px;font-weight:600}.dd>summary::after{content:"";width:7px;height:7px;border:solid #fff;border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);font-size:0;transition:transform .2s}.dd[open]>summary::after{transform:translateY(2px) rotate(225deg)}.dd>div{position:absolute;right:0;top:46px;z-index:20;width:min(400px,calc(100vw - 28px));max-height:75vh;overflow:auto;background:#15171b;border:1px solid #ffffff24;border-radius:20px;padding:10px;box-shadow:0 20px 60px #000c}#news .nw:last-child{margin:0}.dd .ddb{padding:16px}.dd .ddb .txs{grid-template-columns:1fr}.dd .ddb .dim{font-size:14.5px}#sfn:empty{display:none}#sfn{min-width:20px;height:20px;border-radius:99px;background:#4fe08d;color:#07080a;font-size:12.5px;line-height:20px;text-align:center;font-weight:750;padding:0 5px}.dd:not([open])>div{display:none}.nw{display:flex;align-items:center;flex-wrap:wrap;gap:3px 14px;background:linear-gradient(90deg,#3a1a0e,#1a110e 80%);border:1px solid var(--line);border-radius:18px;padding:12px 16px;margin-bottom:12px;font-size:15.5px}.nw b{font-weight:650}.nw time{color:#ffb38a;font-size:13.5px;font-weight:650}.nw pre{flex-basis:100%;margin:8px 0 2px;white-space:pre-wrap;font:inherit;font-size:14.5px;background:#07080a;border-radius:12px;padding:12px}.nw button{background:#fff;color:#07080a;border-radius:99px;padding:10px 18px;font-weight:650;min-height:44px}
.pc{display:flex;align-items:center;gap:9px;margin-top:12px;padding:10px 13px;border-radius:13px;background:color-mix(in srgb,var(--c) 17%,#0000);font-size:15px;line-height:1.3}.pc::before{content:"";flex:none;width:10px;height:10px;border-radius:50%;background:var(--c)}.pc b{font-weight:650}#card{will-change:transform,opacity}#panel{touch-action:pan-y}#panel.drag{cursor:grabbing;user-select:none;-webkit-user-select:none}#panel{overflow:hidden}.arrows button:disabled{opacity:.25;cursor:default}.pin.on i{box-shadow:none!important}.mv{font-style:normal;font-size:12.5px;font-weight:650;margin-left:6px;white-space:nowrap}.sp{display:block;width:100%;height:auto;margin-top:10px;overflow:visible}.lv .spl span::before{display:none}.spl{display:flex;justify-content:space-between;font-size:12.5px;margin-top:3px}.nb{flex:1;display:flex;flex-direction:column;justify-content:space-between;gap:20px}.now .bet b.off{background:#ffffff1f;color:#fff}.nw1{font-size:15px;margin-top:8px}.nh{font-size:14px;margin-bottom:10px}.lk{display:grid;grid-template-columns:minmax(96px,auto) 1fr 78px;gap:10px;align-items:center;padding:8px 0;font-size:15px}@media(min-width:1001px){.lk{padding:13px 0;font-size:16px}}.lk span{white-space:nowrap}.lk u{height:12px;border-radius:9px;background:#ffffff14}.lk i{display:block;height:100%;border-radius:9px;background:#7f95a8;transition:width .4s}.lk b{text-align:right;font-weight:600}.lk.top i{background:#cfe3f5}.lk.top span,.lk.top b{font-weight:750}.jump{display:flex;flex-wrap:wrap;gap:8px}.jump button{display:flex;align-items:center;gap:8px;min-height:44px;padding:0 15px;border-radius:99px;background:#ffffff14;font-weight:600;font-size:15px}.jump button:hover{background:#ffffff26}.jump i{width:10px;height:10px;border-radius:50%;background:var(--c)}.go.soft{background:#ffffff14;color:#fff}.go.soft:hover{background:#ffffff26}.ten{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:14px;padding-top:13px;border-top:1px solid var(--line);font-size:14px}.ten b{display:block;font-size:19px;font-weight:650;line-height:1.25}.cmp{display:grid;gap:9px}.cmp div{display:grid;grid-template-columns:88px 1fr 42px;gap:10px;align-items:center}.cmp u{height:9px;border-radius:9px;background:#ffffff1c;text-decoration:none}.cmp i{display:block;height:100%;border-radius:9px;background:var(--c);transition:width .5s cubic-bezier(.2,.8,.2,1)}.cmp b{text-align:right;font-weight:650}
.rec{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.5fr);gap:14px 40px;align-items:center}.rec .v{font-size:clamp(32px,4vw,50px);font-weight:500;letter-spacing:-.03em;line-height:1.1;margin:4px 0}.rec .days{margin-top:0}@media(max-width:760px){.rec{grid-template-columns:1fr}}
.steps{display:grid;grid-template-columns:repeat(3,1fr);gap:14px 40px;margin-top:14px}.steps strong{display:block}@media(max-width:760px){.steps{grid-template-columns:1fr}}
details>summary{cursor:pointer;list-style:none;display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:18px;font-weight:650;min-height:30px}summary::-webkit-details-marker{display:none}summary::after{content:"+";font-size:26px;font-weight:400;line-height:1}details[open]>summary::after{content:"–"}details .in{margin-top:16px}.two{display:grid;grid-template-columns:1.3fr 1fr;gap:30px 44px}.two>div{overflow-x:auto}@media(max-width:1000px){.two{grid-template-columns:1fr}}.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:16px;margin-bottom:20px}.tiles .v{font-size:clamp(24px,3vw,38px);font-weight:500;line-height:1.2}
@media(min-width:1001px){.strip{display:none}}@media(min-width:701px){.fold summary{pointer-events:none}.fold summary::after{display:none}}
.strip .r0k{display:none}
@media(max-width:700px){
nav{gap:8px}nav>b{white-space:nowrap;margin-right:auto;gap:8px}.facts{margin-left:0}.dd{position:static}.dd>summary{white-space:nowrap;padding:0 12px}.dd>summary::after{display:none}.dd>div{left:14px;right:14px;width:auto;top:60px}
.now .arrows{right:18px;top:18px}nav .facts span{display:none}
.w{padding:0 14px}nav{padding-block:14px 12px}h1{font-size:23px}.intro{margin-bottom:12px}#sub{display:none}#st{margin-top:5px!important;font-size:13px!important;color:var(--dim)}
.g{gap:10px}.strip{order:-2;position:sticky;top:0;z-index:5;margin:0 -14px;padding:8px 14px;border:0;border-radius:0;background:#07080af2;gap:6px}.strip button{padding:8px 12px 9px;border-radius:15px;background:#1a1d21}.strip [aria-pressed=true]{background:#fff}.strip i{margin-bottom:6px}.strip b{font-size:19px;margin-bottom:3px}
.now{order:-1;touch-action:pan-y;scroll-margin-top:96px}.now .temp{font-size:104px;padding:8px 0 12px;margin:0}.pick{padding:13px 14px}.say{font-size:21px}.go{min-height:52px;font-size:16.5px}
.mapc{padding:14px 10px}.map{width:calc(100% + 0px)}.key{justify-content:center;gap:6px 14px;font-size:13px}.keyn{text-align:center;padding:0 6px}
.pitch summary,.fold summary{font-size:18px;letter-spacing:0}.tx{padding:9px 14px 9px 9px;gap:11px}.tx em small{font-size:12.5px}.tx u{width:46px;height:46px;font-size:16px}.txs{grid-template-columns:1fr}.src{gap:8px}.src b{font-size:21px}#hc{height:220px}.rec .v{font-size:30px}
}
footer{padding-block:34px 50px;font-size:14.5px}footer p+p{margin-top:7px}

/* verdict: green is good, red is a no. The header logo follows the bet and goes back to gold when there is none */
.g1{stop-color:color-mix(in srgb,var(--sky) 45%,#fff)}.g2{stop-color:var(--sky)}.g3{stop-color:color-mix(in srgb,var(--sky) 74%,#000)}
.temp,.big{color:color-mix(in srgb,var(--t) 82%,#fff);font-weight:700;font-stretch:108%}.ver{display:flex;align-items:center;gap:12px;margin:0 0 16px}.ver b{flex:none;background:var(--t);color:#07080a;font-size:19px;font-weight:750;line-height:1.1;padding:9px 14px;border-radius:12px}.ver span{font-size:15px;line-height:1.3;color:#dfe3e8}
.cmp>div:first-child b,.ten .k{color:color-mix(in srgb,var(--t) 82%,#fff)}
.rbar{position:relative;height:12px;border-radius:99px;margin:14px 6px 9px;background:linear-gradient(90deg,#ff4b3a 21%,#ff8a35 40%,#ffd04d 61%,#4fe08d 76%)}.rbar i{position:absolute;top:50%;width:24px;height:24px;border-radius:50%;background:#fff;border:5px solid #07080a;transform:translate(-50%,-50%);transition:left .5s cubic-bezier(.2,.8,.2,1)}.rends{display:flex;justify-content:space-between;font-size:13.5px;color:var(--dim)}
.pp{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:3px 14px;width:100%;text-align:left;padding:13px 0;border-top:1px solid var(--line)}.pp:first-child{border:0}.pp strong{font-size:17px;font-weight:650}.pp .m{font-size:19px;font-weight:700;text-align:right}.pp i{grid-column:1/-1;height:9px;border-radius:9px;background:#ffffff14;margin:5px 0 4px;overflow:hidden}.pp i u{display:block;height:100%;border-radius:9px;background:linear-gradient(90deg,#ffe27a,#ffb21f 45%,#ff4a12)}.pp span{font-size:14.5px;color:var(--dim)}.pp .us{text-align:right;font-weight:650;color:#fff}
.hb{margin:14px 0 4px;padding:13px 15px;border-radius:15px;background:#ffffff0d;font-size:15.5px}.hb b{font-size:17px}.hb small{display:block;color:var(--dim);margin-top:3px}
.allt{display:inline-flex;align-items:center;min-height:44px;margin-top:10px;padding:0 16px;border-radius:99px;background:#ffffff17;color:#fff;font-size:15px;font-weight:600;text-decoration:none}.allt b{font-size:18px;margin-right:8px}.good{color:#6ff0a4}.bad{color:#ff7d70}html{scroll-padding-top:110px}#tiers:not(:empty){margin-bottom:18px}.rec .days{margin-top:0}.rec #rv{font-weight:750;font-stretch:108%;font-size:clamp(46px,7vw,76px)}#rc{font-size:18px;font-weight:650;margin:2px 0 6px}.tier{display:grid;grid-template-columns:92px 1fr 66px;gap:12px;align-items:center;font-size:15px;margin:9px 0}.tier i{display:block;height:12px;border-radius:9px;background:#ffffff1a;overflow:hidden}.tier i u{display:block;height:100%;border-radius:9px;background:var(--c)}.tier span:last-child{text-align:right}
.go:not(.soft){background:var(--t)}.go:not(.soft):hover{background:color-mix(in srgb,var(--t) 85%,#fff)}

/* home and pages */
[hidden]{display:none!important}.sky{position:fixed;height:100vh}.lock,.lock body{overflow:hidden}nav{padding-block:18px 18px}
.hd{margin-bottom:16px}#sub{margin-top:6px;max-width:62ch}#st{margin-top:8px;font-size:14px;display:flex;align-items:center;gap:8px;color:#dfe3e8}
.all{min-height:44px;margin:-10px -8px -8px 0;padding:0 8px;font-size:15px;font-weight:600;color:#ffcf6b}
.pop3 .h{margin-bottom:4px}#p3{display:flex;gap:12px;overflow-x:auto;scroll-snap-type:x mandatory;scrollbar-width:none;border-radius:24px}#p3::-webkit-scrollbar{display:none}
.pc3{flex:none;width:min(100%,400px);scroll-snap-align:start;cursor:pointer;padding:16px 16px 13px;border-radius:24px;border:1px solid color-mix(in srgb,var(--c) 60%,#ffffff14);background:radial-gradient(130% 100% at 0 0,color-mix(in srgb,var(--c) 34%,#0f1114),#0f1114 68%)}
.pt3{display:flex;align-items:center;gap:12px}.pt3 u{flex:none;display:grid;place-items:center;width:48px;height:48px;border-radius:15px;background:linear-gradient(140deg,color-mix(in srgb,var(--c) 55%,#fff),var(--c));color:#140c08;font-size:18px;font-weight:800;text-decoration:none}.pn{flex:1;padding:0;text-align:left}.pn strong{display:block;font-size:18px;font-weight:650;line-height:1.2}.pn span,.sf{font-size:14px;color:#c3c9d1}.sf{text-align:right;white-space:nowrap}.sf b{display:block;font-size:17px;color:#fff;font-weight:650}
.pm{display:flex;align-items:baseline;gap:12px;margin-top:12px;font-size:14.5px;color:#c3c9d1}.pm b{font-size:20px;color:#fff;margin-left:3px}.pm em{font-style:normal;font-weight:650;font-size:14px}.ch{display:block;width:100%;height:auto;aspect-ratio:300/78;overflow:visible}
.yn3{display:grid;grid-template-columns:1fr 1fr;gap:10px;margin-top:8px}.yn3 a{display:grid;place-items:center;min-height:46px;border-radius:99px;font-size:17px;font-weight:700;text-decoration:none;border:1.5px solid}.ye{color:#6ff0a4;border-color:#4fe08d70!important}.na{color:#ff8d82;border-color:#ff5a4870!important}.ye:hover{background:#4fe08d22}.na:hover{background:#ff5a4822}
.pf{display:flex;justify-content:space-between;margin-top:10px;font-size:14px;color:#c3c9d1}.pf b{color:#fff}
#dots{display:flex;justify-content:center}#swp{display:none}
.pc3.hot{overflow:hidden}
@media (max-width:440px){.bet1:not(.no){flex-wrap:wrap;justify-content:center;text-align:center;row-gap:1px;padding:9px 18px;white-space:nowrap}.bet1:not(.no) small{width:100%;opacity:.85}}.stt{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 16px}.stt span{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:99px;background:#ffffff12;font-size:13.5px;color:#c3c9d1}.stt span[hidden]{display:none}.stt b{color:#fff;font-weight:700}.stt i{width:7px;height:7px;border-radius:50%;background:#ff5a48;box-shadow:0 0 6px #ff5a48}.stk{display:inline-flex;align-items:center;gap:5px;margin:8px auto 0;padding:3px 11px;border:1px solid #a974ff8c;border-radius:99px;background:#a974ff14;color:#dccbff;font-size:12.5px;font-weight:700}details.dd2.k-p{border-color:#a974ff70!important;box-shadow:0 0 16px #a974ff24}#flaw{max-width:430px!important;padding:8px 14px!important;gap:2px 8px!important;border-radius:14px!important;font-size:13px!important;box-shadow:0 0 16px #a974ff40!important}#flaw b{font-size:14px!important}.bpx::before{left:12px!important;top:14px!important}.bpx{margin-left:-12px;padding:10px 12px 10px 36px!important;border-radius:14px;background:#a974ff12;border:1px solid #a974ff3d}.bpx b{color:#dccbff}.dg svg{touch-action:pan-y;cursor:crosshair}.dgt{margin:0 0 4px!important;font-size:13px!important;font-weight:700;color:#dfe4ea!important;text-align:center}.dgk b{color:#fff;font-weight:700}.dgs{color:#ffd34d}.wt{display:block;margin-top:2px;font-size:13px;font-weight:600;color:#aab1ba;text-align:right}.lc{text-transform:lowercase!important}.fmk{display:block;margin-top:6px;font-size:13px;font-weight:600;color:#c3c9d1;text-transform:capitalize}@media(hover:none){.frl{transition:stroke 3.2s ease-in-out!important}.frs{transition:fill 3.2s ease-in-out!important}}#mk0{font-size:13px!important;gap:3px 7px!important}#mk0 i{width:7px!important;height:7px!important}.lvn{flex-basis:100%;display:inline-flex;align-items:center;justify-content:center;gap:6px}.lvn i{width:7px;height:7px;border-radius:50%;background:#4fe08d;box-shadow:0 0 6px #4fe08d}@media(max-width:700px){#swp:not([hidden]){display:flex;align-items:center;justify-content:center;gap:6px;margin:-4px 0 0;font-size:13px;font-weight:600;color:#ffffff8c;transition:opacity .4s}#swp.gone{opacity:0}#swp svg{animation:swp 1.4s ease-in-out infinite}#p3.nudge>*{animation:nudge 1.1s ease-in-out 2}#p3{gap:30px!important}#p3>.pc3{width:100%!important}}@keyframes swp{50%{transform:translateX(4px)}}@keyframes nudge{40%{transform:translateX(-34px)}}#dots button{padding:11px 4px;line-height:0}#dots button::before{content:"";display:block;width:7px;height:7px;border-radius:9px;background:#ffffff4d;transition:width .25s,background .25s}#dots [aria-current=true]::before{width:24px;background:#ffb21f}
.bx{display:grid;grid-template-columns:1fr 1fr;gap:12px;flex:1}.b{position:relative;overflow:hidden;display:flex;flex-direction:column;justify-content:center;gap:4px;min-height:96px;padding:14px 16px;text-align:left;border-radius:20px;background:#15181c;border:1px solid var(--line);transition:background .15s,transform .15s}.b:hover{background:#1f2328}.b:active{transform:scale(.975)}.b strong{font-size:18px;font-weight:650;line-height:1.2;display:flex;align-items:center;gap:8px}.b>span{font-size:14px;line-height:1.3;color:#c3c9d1}.b .sbar{margin:3px 0 7px}
.bx{grid-template-columns:2fr 1fr 1fr;margin-top:14px}.b.bets{padding:18px 20px;border-color:#ffffff24;background:linear-gradient(120deg,#1d2025,#121417)}.b.bets strong{justify-content:space-between;font-size:25px;font-weight:750}.b.bets .sbar{height:14px;margin:8px 0 10px}.b.bets .sleg{font-size:15px}.b.bets>span{font-size:15px}
.how{display:flex;align-items:center;justify-content:center;gap:8px;width:100%;min-height:50px;margin-top:12px;border-radius:18px;border:1px solid var(--line);font-weight:600;font-size:15.5px;color:#eceff3}.how:hover{background:#ffffff0f}
.mm{flex:none;width:74px;height:46px;padding:3px 5px;border-radius:14px;background:#ffffff12;border:1px solid #ffffff1f}.mm:hover{background:#ffffff24}.mm svg{display:block;width:100%;height:100%}.dd[open]>summary{background:#ffffff2b}.dd>summary{min-height:46px;align-items:center}nav{z-index:20}
.rib{position:absolute;left:-1px;top:12px;display:flex;align-items:center;gap:6px;height:27px;padding:0 20px 0 12px;font-size:13px!important;font-weight:750;color:#1a0d04!important;background:linear-gradient(90deg,#ffe27a,#ffb21f 60%,#ff7a1c);clip-path:polygon(0 0,100% 0,calc(100% - 10px) 50%,100% 100%,0 100%)}
.pc3{position:relative;display:flex;flex-direction:column;box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--c) 35%,#0000)}.rk3{display:flex;align-items:center;gap:10px;margin-top:12px;font-size:14.5px;color:#dfe3e8}.rk3 b{flex:none;padding:4px 11px;border-radius:99px;background:var(--c);color:#07080a;font-size:14px;font-weight:750;box-shadow:0 0 18px color-mix(in srgb,var(--c) 55%,#0000)}.pc3 .ch{flex:1 0 auto}.pc3.hot{padding-top:50px}.tx{position:relative;overflow:hidden}.tx:has(.rib){padding-top:46px}.pp{position:relative}.pp:has(.rib){padding-top:48px}.pp .rib{left:0}
.hero{padding:26px 22px;border-radius:26px;background:radial-gradient(90% 130% at 0 0,#4fe08d3d,#0000 70%),radial-gradient(90% 130% at 100% 100%,#a974ff2e,#0000 70%),#131518;border:1px solid #4fe08d26}.hero h2{font-size:clamp(27px,4.4vw,40px);font-weight:750;line-height:1.1;letter-spacing:-.02em}.hero p{margin-top:12px;font-size:17px;color:#eceff3;max-width:46ch}
.st5{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(330px,100%),1fr));gap:12px}.st4{overflow:hidden;border-radius:22px;background:#14161a;border:1px solid var(--line)}.st4>div:last-child{padding:15px 18px 18px}.st4 em{font-style:normal;font-weight:650;font-size:14px;color:#4fe08d}.st4 h3{margin:2px 0 5px;font-size:20px;font-weight:700}.st4 p{color:#cdd3da}
.art{display:flex;align-items:center;justify-content:center;gap:12px;height:112px;padding:0 22px;background:linear-gradient(130deg,#4fe08d17,#ffffff05)}.ci{display:grid;place-items:center;width:56px;height:56px;border-radius:17px;background:#0a0b0d;font-size:19px;font-weight:700}.ci.on{width:68px;height:68px;font-size:24px;background:linear-gradient(140deg,#a8f5c6,#4fe08d 50%,#25b866);color:#04170c}.ar{font-size:24px;color:#8ef0b4}.ba{display:grid;grid-template-columns:64px 1fr;gap:12px;align-items:center;width:100%;font-weight:600}.ba i{height:15px;border-radius:9px;background:linear-gradient(90deg,#25b866,#4fe08d 60%,#a8f5c6)}.ba .k{background:#8b939d}.yn4{padding:10px 20px;border-radius:14px;background:var(--c);color:#07080a;font-size:19px;font-weight:750}.rs{display:grid;place-items:center;width:46px;height:46px;border-radius:50%;background:var(--c);color:#07080a;font-size:21px;font-weight:800}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(210px,100%),1fr));gap:14px 18px;margin-top:14px}.cols p{position:relative;padding-left:24px;font-size:15px;color:#cdd3da}.cols p::before{content:"";position:absolute;left:0;top:4px;width:14px;height:14px;border-radius:50%;background:var(--c);box-shadow:0 0 12px var(--c)}.cols b{display:block;color:#fff;font-size:16px}
#p-city .sh{background:radial-gradient(130% 460px at 50% 0,color-mix(in srgb,var(--sky) 36%,#0c0d10),#0c0d10)}
.fine{font-size:13px;color:var(--dim);margin:16px 0 26px}
.pg{position:fixed;inset:0;z-index:30;display:grid;place-items:center;background:#000000b8}.sh:focus{outline:0}.sh{display:flex;flex-direction:column;width:min(600px,94vw);height:min(860px,92dvh);background:#0c0d10;border:1px solid #ffffff1f;border-radius:28px;overflow:hidden;box-shadow:0 30px 90px #000}.sh.w2{width:min(980px,94vw)}.pg.under{visibility:hidden}
.sh>header{flex:none;display:grid;grid-template-columns:1fr auto 1fr;align-items:center;min-height:58px;padding:0 10px;border-bottom:1px solid var(--line)}.sh>header>b{font-size:17px;font-weight:650}.bk{justify-self:start;display:flex;align-items:center;gap:9px;min-height:44px;padding:0 14px 0 10px;border-radius:99px;font-size:16px;font-weight:600}.bk:hover{background:#ffffff14}.bk:focus:not(:focus-visible){outline:0}
.bd{flex:1;touch-action:pan-y;overflow-x:hidden;overflow-y:auto;overscroll-behavior:contain;padding:18px;display:flex;flex-direction:column;gap:14px}.bd>*{flex:none}.bd>.c{padding:18px}.pt{font-size:22px}.bd #ph{font-size:22px}.small{font-size:13.5px}.small p+p{margin-top:8px}
#p-hours .c,#p-pop .c,#p-city .now{background:none;border:0;padding:0;border-radius:0}#p-city .bd{gap:12px;padding-top:0}
#p-city .strip{display:flex;order:0;position:static;margin:0 -18px;padding:10px 18px;background:none;gap:6px}#p-city .strip button{flex:none;padding:8px 12px 9px;border-radius:15px;background:#1a1d21;font-size:13.5px}#p-city .strip [aria-pressed=true]{background:#fff}#p-city .strip b{font-size:19px;margin-bottom:2px}#p-city .strip i{margin-bottom:6px}
#p-city .now{order:0}#p-city .now .arrows{right:0;top:0}#p-city .temp{font-size:92px;padding:6px 0 12px}#p-city .ver{margin-bottom:10px}#p-city .ver b{font-size:17px;padding:8px 12px}#p-city .nb>div:last-child:nth-child(3){display:none}#p-city .tell{min-height:22px;margin-top:8px}#p-city .ten{margin-top:12px}#p-city .lk{padding:7px 0;font-size:15px}
.b3{display:grid;grid-auto-flow:column;grid-auto-columns:1fr;gap:8px}.b3 .b{min-height:70px;padding:10px 12px;border-radius:16px}.b3 strong{font-size:15.5px}.b3 .b>span{font-size:13px}
#whyb{font-size:16px}#whyb>p:first-child{margin-top:0!important}#sfl .txs,#tb{grid-template-columns:repeat(auto-fit,minmax(min(310px,100%),1fr))}
.tabbar{display:none}
@media(max-width:900px){.bt{display:none}.bx{grid-template-columns:1fr}.tabbar{position:fixed;inset:auto 0 0;z-index:90;display:grid;grid-template-columns:repeat(5,1fr);padding:6px 6px calc(6px + env(safe-area-inset-bottom));background:#0a0b0d;border-top:1px solid #ffffff1c}.tabbar button{display:grid;justify-items:center;gap:2px;min-height:50px;padding:5px 0 3px;font-size:12px;font-weight:600;color:#98a0aa;border-radius:14px}.tabbar [aria-current=page]{color:#ffb21f}.pg{bottom:calc(63px + env(safe-area-inset-bottom))}.w{padding-bottom:calc(66px + env(safe-area-inset-bottom))}.pg{background:none;display:block}.sh,.sh.w2{width:100%;height:100%;border:0;border-radius:0;box-shadow:-20px 0 60px #000a;touch-action:pan-y}.pg.under{visibility:visible}.sh>header{padding-top:env(safe-area-inset-top)}.bd{padding:16px 16px 24px}#p-city .strip{margin:0 -16px;padding:10px 16px}}
@media(max-width:700px){nav{padding-block:12px 8px}.hd{margin-bottom:10px}.hd #st{font-size:12.5px!important;white-space:nowrap}.mm{width:62px;height:42px}.dd>summary{min-height:42px;padding:0 11px}.dd>div{top:58px!important;max-height:calc(100dvh - 150px)!important}nav>b{font-size:18px}nav>b svg{width:38px;height:27px}.facts:has(#fd:empty){display:none}#p3{margin:0 -14px;padding:0 14px;scroll-padding:0 14px;border-radius:0;gap:10px}.pc3{width:calc(100% - 26px);padding:14px 14px 11px}.yn3 a{min-height:44px}.pm{margin-top:8px}.pf{margin-top:8px}.bx{gap:10px}.b{min-height:76px;padding:10px 14px;border-radius:18px}.b strong{font-size:16.5px}.b.bets strong{font-size:24px}.b.bets{padding:15px 16px}.hd h1{font-size:min(5.7vw,24px);white-space:nowrap}.ch{max-height:62px}.rk3{margin-top:9px}.pc3.hot{padding-top:46px}.how{min-height:46px;margin-top:10px}.b>span{font-size:13.5px}.fine{font-size:12px;margin:8px 0 4px}#hc{height:270px}.bd .tx{padding-right:12px}}

/* calmer */
html{background:#07080a}body{background:none}
.sky{height:auto;inset:0;-webkit-mask:none;mask:none;background:radial-gradient(115% 44% at 50% 40%,color-mix(in srgb,var(--sky) 44%,#0000),#0000)}.sky::before,.sky::after{display:none}
nav{padding-top:calc(14px + env(safe-area-inset-top))}nav>b{text-transform:uppercase;letter-spacing:.01em}
.hd{text-align:center;margin:4px 0 20px}.hd h1{font-size:clamp(27px,3.4vw,40px);font-weight:750;white-space:normal}.hd h1 span{display:block;margin-top:5px;font-size:.66em;font-weight:600;color:color-mix(in srgb,var(--sky) 55%,#fff)}
.pc3{padding:18px;gap:16px;justify-content:space-between;background:#101215;border-color:color-mix(in srgb,var(--c) 45%,#ffffff14);box-shadow:none}.pc3.hot{padding-top:50px}
.q3{display:flex;align-items:flex-start;justify-content:space-between;gap:12px}.pn strong{font-size:21px;font-weight:700}.pn span{display:block;margin-top:2px;font-size:15px}.rkp{flex:none;padding:5px 12px;border-radius:99px;background:var(--c);color:#07080a;font-size:14px;font-weight:750}
.an{display:grid;grid-template-columns:1fr 1fr;gap:10px}.an>div{padding:13px 10px;border-radius:18px;background:color-mix(in srgb,var(--c) 13%,#15171b);text-align:center}.an small{display:block;font-size:14px;color:#c3c9d1}.an b{display:block;font-size:40px;font-weight:750;line-height:1.15;letter-spacing:-.02em;color:color-mix(in srgb,var(--c) 75%,#fff)}.an>div:first-child{display:flex;flex-direction:column;justify-content:center}.an>div:first-child b{font-size:54px;line-height:1.05}
.yn3{margin:0}.ob{text-align:center;font-size:14.5px;color:#c3c9d1}.ob b{color:#fff}
.ftr{text-align:center;margin-top:18px}.ftr #st{justify-content:center;margin:0;font-size:13px!important;color:var(--dim)}.ftr .fine{margin:8px auto 14px;max-width:60ch}
.wp{font-size:17px;font-weight:600;color:#eceff3;margin-top:6px}.cl{margin-top:14px;text-align:center;font-size:14.5px;color:#c3c9d1}.cl+.go{margin-top:8px}#p-city .temp{font-size:104px;padding:0 0 10px}#p-city #card>.h{min-height:44px;align-items:center}
.sh{background:#07080a!important}#p-city .sh{background:radial-gradient(120% 300px at 50% 250px,color-mix(in srgb,var(--sky) 34%,#0000),#0000),#07080a!important}.sh>header{border:0}
a.tx{color:inherit;text-decoration:none}#sfl .tx{grid-template-columns:46px minmax(0,1fr) auto;gap:12px;padding:10px 14px 10px 10px}#sfl .tx u{width:46px;height:46px;font-size:16px}#sfl .tx div>span{display:flex;align-items:center;gap:7px;margin-top:2px;white-space:nowrap}#sfl .yn{flex:none}.lvl small{display:block}
.mm,.dd>summary{box-sizing:border-box;height:44px;min-height:44px}.tabbar svg{display:block;margin:0 auto}.tabbar button{justify-content:center;align-content:center;text-align:center;line-height:1.2}
@media(min-width:901px){.pc3{width:392px}}@media(max-width:700px){.dd>div{left:0!important;right:0!important}.dd .ddb{padding:14px 12px}}
@media(max-width:700px){nav{padding-top:calc(10px + env(safe-area-inset-top))}nav>b{font-size:15.5px;font-stretch:108%;gap:7px}nav>b svg{width:38px;height:25px}.mm{width:58px}.hd{margin:6px 0 14px}.hd h1{font-size:min(7.2vw,29px);white-space:normal}.pc3{padding:16px;gap:14px}.ftr .fine{font-size:12px}}

#mk0{display:flex;align-items:center;justify-content:center;gap:8px;margin-top:10px;font-size:14.5px;font-weight:600;color:#c3c9d1}#mk0 i{width:9px;height:9px;border-radius:50%;background:#4fe08d;box-shadow:0 0 10px #4fe08d}
.off #mk0 i{background:#98a0aa;box-shadow:none}.w,.sky,.tabbar{transition:filter 1s}.off .w,.off .sky,.off .tabbar{filter:grayscale(1)}
.pc3 .pn{flex:none}.pc3 .pn strong{font-size:23px}.an b{font-size:42px!important;line-height:1.15!important}.an>div{display:flex;flex-direction:column;justify-content:center;padding:14px 6px}.an small{font-size:14px}
.pc3.hot{border:2px solid #ffc233;background:linear-gradient(160deg,#3b2c08,#14120c 58%)}.pc3.hot .an>div{background:#ffc2331f}
.bet1{display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:52px;padding:0 18px;border-radius:99px;background:var(--c);color:#0b0c0e;font-size:17px;font-weight:750;text-decoration:none}.bet1 small{font-size:14px;font-weight:600}.bet1:hover{filter:brightness(1.08)}
.do{font-size:25px!important;line-height:1.2!important}.do i{font-style:normal;padding:1px 11px 2px;border-radius:10px;background:var(--c);color:#0b0c0e}.pc3 .pn span{font-size:17px;font-weight:600;color:#eceff3;margin:0 0 7px}.ti{text-align:center;margin-top:10px;font-size:14.5px;color:#c3c9d1}.ti b{color:#fff}.none{width:100%;padding:34px 20px;border-radius:24px;border:1px solid #ffffff1c;background:#101215;text-align:center}.none strong{display:block;font-size:20px}.none span{display:block;margin-top:6px;color:#c3c9d1}
.bs{font-size:15.5px;color:#c3c9d1;margin:-2px 0 12px}.bs b{color:#fff}#p-pop .tx{margin-top:0}#popl{display:grid;gap:8px}
@media(max-width:360px){.an b{font-size:34px!important}}
.rec #rv:not(.good):not(.bad){font-size:clamp(27px,5vw,40px);line-height:1.15}

.ftr #st{display:flex;flex-wrap:wrap;justify-content:center;gap:4px 22px;text-align:center}.ftr #st b{color:#eceff3;font-weight:650}
.pc3 .pn{width:100%;min-width:0;text-align:left;white-space:normal}.pc3 .pn>span{margin-bottom:17px!important;padding-right:70px}.pc3 .pn .do{display:block;font-size:23px!important;white-space:normal}.nowt{position:absolute;top:14px;right:14px}.hot .nowt{top:12px}.do{text-wrap:balance}#mk0{flex-wrap:wrap;justify-content:center;gap:3px 8px}.cd{font-weight:400;color:#c3c9d1}.cd::before{content:"·";margin-right:8px}.cd b{font-variant-numeric:tabular-nums;font-weight:700;color:#fff}
.rec #rc .dim{display:block;font-size:15px;margin-top:3px}#days.d-week,#days.d-month,#days.d-all{max-width:560px;margin-inline:auto}.dd2 summary strong{white-space:nowrap}
.pop3 .h{position:relative;justify-content:center;margin-bottom:8px}.pop3 #p3h{font-size:26px;font-weight:750;text-align:center}.pop3 .all{position:absolute;right:0;top:50%;transform:translateY(-50%);margin:0}
.nowt{flex:none;padding:6px 12px;border-radius:14px;background:#ffffff12;font-size:13px;line-height:1.15;text-align:center;color:#c3c9d1}.nowt b{display:block;font-size:19px;color:#fff}
.scl{font-size:13.5px;color:#c3c9d1}.scl p{display:flex;justify-content:space-between;align-items:baseline}.scl p b{font-size:18px;color:#fff}.scl .rbar{margin:8px 0 6px}.nb .scl{margin-bottom:18px}.tx .rbar{grid-column:1/-1;margin:9px 4px 3px}.off .rbar{filter:grayscale(1)}
.off #p-bets .bd,.off #p-city .bd,.off #sfl{filter:grayscale(1)}.bet1.no{background:none;border:1.5px solid #ffffff3d;color:#eceff3}
.tab3{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;padding:4px;border-radius:99px;background:#ffffff0f;margin-bottom:18px}.tab3 button{min-height:44px;border-radius:99px;font-weight:650;color:#c3c9d1}.tab3 [aria-pressed=true]{background:#eceff3;color:#0b0c0e}
.rec{display:block!important;text-align:center}.rec #rv{font-size:72px;line-height:1.05}.rec #rv:not(.good):not(.bad){font-size:clamp(34px,9vw,72px)}.rec #rc{font-size:17px;font-weight:600;margin-bottom:20px}.rec #rc .dim{font-weight:400}
#days{display:grid!important;gap:8px;margin:0}#days.d-week{grid-template-columns:repeat(7,1fr)}#days.d-month{grid-template-columns:repeat(7,1fr);gap:6px}#days.d-all{grid-template-columns:repeat(15,1fr);gap:5px}#days button{padding:0;cursor:pointer}#days button:disabled{cursor:default}
#days i{display:grid;place-items:center;width:100%;height:auto;aspect-ratio:1;border-radius:12px;background:#ffffff0d;font-style:normal;font-size:14px;font-weight:650;color:#98a0aa}.d-all i{border-radius:6px!important}.d-week b,.d-week small{display:block;line-height:1.35}.d-week b{margin-top:7px}.d-week small{min-height:19px;color:#c3c9d1}
.k-g>i,.k-g>summary>i{background:#4fe08d!important;color:#07080a!important}.k-r>i,.k-r>summary>i{background:#ff5a48!important;color:#07080a!important}.k-w>i,.k-w>summary>i{background:#f3f6f7!important;color:#07080a!important}.k-wait>i,.k-wait>summary>i{background:none!important;border:2px dashed #ffb21f;color:#ffb21f!important}
.dkey{display:flex;justify-content:center;flex-wrap:wrap;gap:6px 18px;margin-top:16px;font-size:14px;color:#c3c9d1}.dkey span::before{content:"";display:inline-block;width:11px;height:11px;margin-right:7px;border-radius:4px;background:var(--c)}
#dlist{display:grid;gap:8px}.dd2{padding:0!important;border-radius:18px!important}.dd2>summary{display:flex;align-items:center;gap:12px;min-height:60px;padding:8px 16px;list-style:none;cursor:pointer}.dd2>summary::-webkit-details-marker{display:none}.dd2>summary>i{flex:none;width:16px;height:16px;border-radius:5px;background:#ffffff1f}.dd2 summary strong{flex:1;font-size:17px;font-weight:650}.dd2 summary small{margin-left:8px;font-weight:400;color:#98a0aa}.dd2 summary span{font-weight:650}.dd2>summary::after{content:""!important;flex:none;width:8px;height:8px;border:solid #c3c9d1;border-width:0 2px 2px 0;transform:translateY(-2px) rotate(45deg);transition:transform .2s}.dd2[open]>summary::after{transform:translateY(2px) rotate(225deg)}.dd2[data-e]{opacity:.6;pointer-events:none}.dd2[data-e]>summary::after{visibility:hidden}
.r5.tap{cursor:pointer;grid-template-columns:1fr auto 14px}.r5.tap::after{content:"";grid-row:1/3;grid-column:3;align-self:center;width:8px;height:8px;border-right:2px solid #aab1ba;border-bottom:2px solid #aab1ba;transform:rotate(45deg) translateY(-3px);transition:transform .2s}.r5.tap[aria-expanded=true]::after{transform:rotate(-135deg)}.dg{padding:6px 16px 14px;text-transform:none;min-width:0;overflow:hidden}.dg svg{display:block;width:100%;height:auto}.dgk{display:flex;flex-wrap:wrap;gap:4px 12px;margin-top:6px;font-size:12.5px;color:#c3c9d1}.dgk span::before{content:"";display:inline-block;width:12px;height:3px;border-radius:2px;margin-right:5px;vertical-align:middle;background:var(--c)}.dgk .bnd::before{height:10px;opacity:.35}.dg p{margin-top:6px;font-size:14px;color:#c3c9d1}.dg p b{color:#fff}.r5{display:grid;grid-template-columns:1fr auto;gap:0 12px;padding:10px 16px;border-top:1px solid var(--line)}.r5 span{grid-row:2;font-size:14.5px;color:#c3c9d1}.r5 b{grid-row:1/3;grid-column:2;align-self:center;color:var(--c);font-weight:700}
@media(max-width:700px){.pop3 #p3h{font-size:23px}.pc3{gap:12px}.pc3 .pn .do{font-size:21px!important}}

.otl{display:flex;align-items:center;justify-content:center;gap:8px;margin:0 0 10px;font-size:15px;font-weight:600;color:#dfe4ea}.otl .otk{margin:0}.otk{display:inline-block;margin-right:7px;padding:2px 9px;border-radius:99px;background:#4fe08d26;color:#4fe08d;font-size:12.5px;font-weight:700;vertical-align:1px}.rk1{text-decoration:none;font-weight:800;color:var(--c);margin-right:8px}.bp{display:inline-block;margin-left:8px;padding:3px 9px;border-radius:99px;background:#ffffff1f;color:#fff!important;font-size:12.5px!important;font-weight:700;line-height:1.3}
.pc3{background:linear-gradient(160deg,color-mix(in srgb,var(--c) 22%,#0e1013),#0e1013 62%);border:1.5px solid color-mix(in srgb,var(--c) 65%,#0000)}.pc3 .an>div{background:color-mix(in srgb,var(--c) 15%,#0000)}
.pc3.hot{border:2.5px solid #a974ff;background:linear-gradient(160deg,#42228a,#130d22 65%)}.pc3.hot .an>div{background:#a974ff33}.pc3.hot .an b,.hot .rk1,.tx:has(.rib) em,.tx:has(.rib) .rk1{color:#cdb2ff}.hot .bet1{background:#a974ff;color:#0f0720}.tx:has(.rib){background:linear-gradient(100deg,#4a279c,#17131f 85%)}
.rib{color:#fff!important;background:linear-gradient(90deg,#7b3df0,#a974ff)}#dots [aria-current=true]::before,#dots [aria-current=true]::after{background:var(--sky)!important}
.pin i{background:var(--c)!important}.pin.on i{background:#fff!important}.pin:not(.on) span{box-shadow:inset 0 0 0 1.5px var(--c)}
.mm{display:grid;place-items:center;border:1.5px solid color-mix(in srgb,var(--sky) 65%,#0000);background:linear-gradient(160deg,color-mix(in srgb,var(--sky) 24%,#0e1013),#0e1013 80%)}
.cols p{break-inside:avoid}.sf2{display:none}.lv0+.cd::before,.cd::before{content:"·"}
@media(max-width:700px){#safe,#home .an small:last-child,#p3 .ti,#home button:has(#b1),#mk0 .lv0,#mk0 .lv0+.cd::before{display:none}.off #p3 .ti{display:block}.hd{padding-top:8px}#mk0{font-size:15px}.mm{width:72px;height:50px;padding:6px 8px;border-radius:16px}
.pc3{gap:18px;padding:20px 18px}.pc3.hot{padding-top:54px}.nowt{display:flex;gap:6px;align-items:baseline;top:20px;right:18px;padding:0;background:none;font-size:15px}.nowt[hidden]{display:none}.hot .nowt{top:16px}.nowt b{display:inline;font-size:15px}.pc3 .pn>span{margin-bottom:12px!important;padding-right:90px}.pc3 .an>div{padding:16px 8px}.pc3 .an b{font-size:41px}.pop3{margin-top:20px}.pop3 .h{margin-bottom:12px}
.sf2{display:block;margin-bottom:12px;border-radius:18px;background:#ffffff0d}.sf2>summary{min-height:50px;display:flex;align-items:center;justify-content:space-between;padding:0 18px;font-weight:650;cursor:pointer;list-style:none}.sf2>summary::-webkit-details-marker{display:none}.sf2>summary::after{content:"+";font-size:22px;font-weight:400}.sf2[open]>summary::after{content:"–"}.sf2>p{padding:0 18px 10px;font-size:14.5px}.sf2>div{padding:0 10px 10px}}
:root{--ac:color-mix(in srgb,var(--sky) 78%,#fff)}.pop3 .all,.tabbar [aria-current=page]{color:var(--ac)!important}html:not(.off) #mk0 i{background:var(--sky)!important;box-shadow:0 0 10px var(--sky)!important}.sky::after{display:block!important;content:"";position:absolute;inset:0;width:auto;height:auto;border-radius:0;animation:none;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='176' height='148' viewBox='0 0 176 148'%3E%3Cdefs%3E%3Cmask id='j60341242382248258' maskUnits='userSpaceOnUse' x='0' y='0' width='170' height='100'%3E%3Crect width='170' height='100' fill='%23fff'/%3E%3Cpath transform='translate(97.5 0) scale(.849 1) translate(-99 0)' d='M99 27Q101.89 46.09 116 50Q101.89 53.91 99 73Q96.11 53.91 82 50Q96.11 46.09 99 27z' fill='%23000'/%3E%3Cpath d='M105 50L170 -32.11V132.11z' fill='%23000'/%3E%3C/mask%3E%3C/defs%3E%3Cg transform='translate(44 37) scale(0.62)'%3E%3Cpath d='M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z' fill='%23fff'/%3E%3C/g%3E%3Cg transform='translate(109 21) scale(0.34)'%3E%3Cg fill='%23fff'%3E%3Cpath d='M6 10H29V38H47V10H70V90H47V61H29V90H6z'/%3E%3Cg transform='translate(60 0) scale(1.178 1) translate(-60 0)'%3E%3Cg mask='url(%23j60341242382248258)' fill='%23fff'%3E%3Cpath d='M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z'/%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/g%3E%3Cg transform='translate(21 95) scale(0.34)'%3E%3Cg fill='%23fff'%3E%3Cpath d='M6 10H29V38H47V10H70V90H47V61H29V90H6z'/%3E%3Cg transform='translate(60 0) scale(1.178 1) translate(-60 0)'%3E%3Cg mask='url(%23j60341242382248258)' fill='%23fff'%3E%3Cpath d='M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z'/%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/g%3E%3Cg transform='translate(132 111) scale(0.62)'%3E%3Cpath d='M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z' fill='%23fff'/%3E%3C/g%3E%3C/svg%3E") center top/176px 148px;opacity:.028}@media(max-width:700px){.sky::after{background-size:132px 111px}}.pc3 .pn>span{margin-bottom:22px!important}@media(max-width:700px){.pc3 .pn>span{margin-bottom:12px!important}}@media(min-width:701px){#p3{gap:12px}.pc3{width:calc((100% - 12px)/2)}}@media(min-width:1000px){.pc3{width:calc((100% - 24px)/3)}}@keyframes fg{0%,100%{stop-color:#ffe27a}25%,75%{stop-color:#ffb21f}50%{stop-color:#ff7a3c}}@keyframes ff{0%,100%{fill:#ffe27a}25%,75%{fill:#ffb21f}50%{fill:#ff7a3c}}
#p-map .mapc{position:relative;border-color:#0000!important;padding:38px 24px 26px}.fr{position:absolute;left:-1px;top:-1px;overflow:visible;pointer-events:none}.frk{opacity:.72;fill:#ffb21f;animation:ff 24s ease-in-out -3.4s infinite}.off .fr{filter:grayscale(1)}@media(prefers-reduced-motion:reduce){#frg stop,.frk{animation:none}}
@media(max-width:700px){#keyn{display:none}#p-map .bd{display:flex;flex-direction:column;padding-bottom:18px}#ms2{flex:1;display:flex}#p-map .mapc{flex:1;width:100%;display:flex;flex-direction:column;justify-content:center;gap:0;padding:34px 8px 30px}#p-map .mapc::before{content:"";position:absolute;inset:0;border-radius:inherit;background:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='176' height='148' viewBox='0 0 176 148'%3E%3Cdefs%3E%3Cmask id='j60341242382248258' maskUnits='userSpaceOnUse' x='0' y='0' width='170' height='100'%3E%3Crect width='170' height='100' fill='%23fff'/%3E%3Cpath transform='translate(97.5 0) scale(.849 1) translate(-99 0)' d='M99 27Q101.89 46.09 116 50Q101.89 53.91 99 73Q96.11 53.91 82 50Q96.11 46.09 99 27z' fill='%23000'/%3E%3Cpath d='M105 50L170 -32.11V132.11z' fill='%23000'/%3E%3C/mask%3E%3C/defs%3E%3Cg transform='translate(44 37) scale(0.62)'%3E%3Cpath d='M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z' fill='%23fff'/%3E%3C/g%3E%3Cg transform='translate(109 21) scale(0.34)'%3E%3Cg fill='%23fff'%3E%3Cpath d='M6 10H29V38H47V10H70V90H47V61H29V90H6z'/%3E%3Cg transform='translate(60 0) scale(1.178 1) translate(-60 0)'%3E%3Cg mask='url(%23j60341242382248258)' fill='%23fff'%3E%3Cpath d='M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z'/%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/g%3E%3Cg transform='translate(21 95) scale(0.34)'%3E%3Cg fill='%23fff'%3E%3Cpath d='M6 10H29V38H47V10H70V90H47V61H29V90H6z'/%3E%3Cg transform='translate(60 0) scale(1.178 1) translate(-60 0)'%3E%3Cg mask='url(%23j60341242382248258)' fill='%23fff'%3E%3Cpath d='M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z'/%3E%3C/g%3E%3C/g%3E%3C/g%3E%3C/g%3E%3Cg transform='translate(132 111) scale(0.62)'%3E%3Cpath d='M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z' fill='%23fff'/%3E%3C/g%3E%3C/svg%3E") center/132px 111px;opacity:.022;-webkit-mask:radial-gradient(60% 34% at 50% 46%,#0000 60%,#000);mask:radial-gradient(60% 34% at 50% 46%,#0000 60%,#000)}#p-map .map{margin:auto 0;width:100%}#p-map .key{gap:12px 18px;font-size:14.5px;padding:0 14px 6px}.pko .np span{display:none}.pko .np i{margin:0}.pko .np.on i{background:var(--c)!important;box-shadow:none}}
.hit{pointer-events:all}.frb,.frh{transition:opacity .45s ease}.frh{opacity:0}.frl{stroke:var(--fh,#ffb21f);transition:stroke .35s}.frs{fill:var(--fh,#ffb21f);transition:fill .35s}.hov .frb{opacity:0}.hov .frh{opacity:1}
/* labels get capitals, full sentences read normally */
body{text-transform:capitalize}button{text-transform:inherit}.ti,.fine,.ddb>p,#sfr2,#sub,#ph+p,#keyn,.in>small,#lrn,#std p,#since,#rc .dim,.hero p,.st4 p,.cols p,.small,#news,.nw1,.pl,.was,.ver>span,.say,#hb,.bd>small,pre{text-transform:none}.cols b{text-transform:capitalize}
.nowt{min-width:68px;box-sizing:border-box}@media(max-width:700px){.nowt{min-width:0}}.bx{grid-template-columns:1fr 1fr!important}.bx>button:has(#b1){display:none!important}.bx>button{display:block!important;min-height:0!important;padding:18px 20px!important;text-align:left;transition:transform .2s,border-color .2s}.bx>button:hover{transform:translateY(-2px);border-color:color-mix(in srgb,var(--sky) 55%,#0000)!important}
.tl{display:grid;gap:16px}.tl h4{margin:0;display:flex;justify-content:space-between;align-items:center;gap:12px;font-size:17px;font-weight:700;color:#fff}.tl em{font-style:normal;font-weight:500;font-size:14px;color:#c3c9d1}.hc{display:grid;gap:9px}.hc p{display:flex;justify-content:space-between;font-size:14px;color:#c3c9d1}.hc b{display:block;font-size:19px;color:#fff}.hc p span:last-child{text-align:right}.rg{position:relative;height:8px;border-radius:9px;background:linear-gradient(90deg,#5aa9ff,#7fd6c2 35%,#ffd15c 68%,#ff6a3c)}.rg i{position:absolute;top:-3px;width:4px;height:14px;margin-left:-2px;border-radius:4px;background:#fff;opacity:.55}
.w7{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;text-align:center;font-size:12.5px;color:#c3c9d1}.w7 i{display:block;box-sizing:border-box;height:38px;margin-bottom:5px;border-radius:10px;background:#ffffff12}.w7 .k-wait>i{border-color:var(--sky)!important}@media(max-width:700px){.bx{display:none!important}}
/* glass on 20 cities, our record and new here only */
.bx>button.b,.how{background:linear-gradient(160deg,color-mix(in srgb,var(--sky) 16%,#ffffff0d),#ffffff06 65%)!important;border:1px solid #ffffff21!important;-webkit-backdrop-filter:blur(16px) saturate(150%);backdrop-filter:blur(16px) saturate(150%);box-shadow:inset 0 1px 0 #ffffff24,0 12px 32px #00000059}
.bx>button.b:hover,.how:hover{background:linear-gradient(160deg,color-mix(in srgb,var(--sky) 24%,#ffffff12),#ffffff0a 65%)!important;border-color:color-mix(in srgb,var(--sky) 55%,#ffffff21)!important}
/* live temp chip with Kalshi's number under it */
.nowt{flex-direction:column;align-items:flex-end!important;gap:2px!important}.lv1{display:flex;align-items:center;gap:6px}.lv1 i{width:7px;height:7px;border-radius:50%;background:#ff4b3a;box-shadow:0 0 8px #ff4b3a;animation:bl 1.6s infinite}.nowt small{font-size:12px;color:#aab1ba;white-space:nowrap}
/* likely final / final badge with a tiny info button */
.fin{display:inline-flex;align-items:center;gap:7px;padding:5px 7px 5px 12px;border-radius:99px;background:#ffffff1a;color:#dfe3e8;font-size:14px;font-weight:650}.fin.done{padding:5px 12px;background:#fff;color:#07080a}#home *:not(.inf):not(pre):not(.lc){text-transform:capitalize!important}.inf{display:grid;place-items:center;width:20px;height:20px;padding:0;border-radius:50%;background:#ffffff2e;color:#fff;font:italic 700 12px Georgia,serif;text-transform:none;cursor:pointer}.inf[aria-expanded=true]{background:#fff;color:#07080a}.inft,.fnote{display:block;margin-top:8px;font-size:13.5px;line-height:1.4;color:#c3c9d1;text-transform:none}.inft[hidden]{display:none}.finr{margin-top:12px;text-align:center}.finr .ti{margin-top:8px}.vfin{display:block!important}
.ten small{display:block;font-size:13px;margin-top:2px;text-transform:none}
.ribx{margin:-2px 0 10px;padding:7px 11px;border-radius:12px;background:#a974ff26;color:#e2d4ff;font-size:13px;line-height:1.35;text-transform:none}.ribx b{color:#fff;font-weight:700}.ribx a{color:#cdb2ff;font-weight:700;text-decoration:underline}
#safe.zero>summary,.sf2.zero>summary{background:transparent!important;box-shadow:inset 0 0 0 1.5px #ffffff38;color:#aab1ba}#safe.zero #sfn{background:#ffffff26;color:#dfe3e8}
/* safer picks button on phones too */
@media(max-width:700px){#safe{display:block!important}#safe>summary{min-height:34px;padding:0 11px;font-size:13px;gap:5px}#safe>summary::after{display:none}nav>b{margin-right:auto}nav{gap:8px}}@media(max-width:379px){#safe .sfw{display:none}}
.k-p>i,.k-p>summary>i{background:linear-gradient(140deg,#d4b8ff,#a974ff 45%,#6a2ee0)!important;color:#fff!important;box-shadow:0 0 16px #a974ffaa,inset 0 1px 0 #ffffff66}.w7 .k-p>i{position:relative}.w7 .k-p>i::after{content:"★";position:absolute;inset:0;display:grid;place-items:center;color:#fff;font-size:16px;text-shadow:0 0 8px #fff8}.w7 .k-p{color:#cdb2ff;font-weight:700}
#flaw{position:relative;display:flex;flex-wrap:wrap;align-items:center;justify-content:center;gap:4px 12px;max-width:620px;margin:6px auto 16px;padding:12px 18px;border-radius:18px;background:linear-gradient(110deg,#4a279c,#7b3df0 45%,#4a279c);background-size:220% 100%;border:1px solid #c9a6ff66;box-shadow:0 0 28px #a974ff55;color:#efe6ff;font-size:14.5px;cursor:pointer;text-transform:capitalize;animation:fsh 6s linear infinite}#flaw b{color:#fff;font-size:16px;font-weight:800;letter-spacing:.01em}@keyframes fsh{to{background-position:-220% 0}}#flaw.go{animation:fpop .7s cubic-bezier(.2,1.4,.4,1) both,fsh 6s linear .7s infinite}@keyframes fpop{from{transform:scale(.6);opacity:0}}#flaw .fx{position:absolute;left:50%;top:50%;pointer-events:none}#flaw .fx i{position:absolute;width:7px;height:7px;margin:-3.5px;border-radius:2px;background:#e2d0ff;opacity:0;transform:rotate(var(--a))}#flaw.go .fx i{animation:fburst 1.4s ease-out calc(.35s + var(--d)) both}#flaw .fx i:nth-child(3n){background:#ffd36b}#flaw .fx i:nth-child(3n+1){background:#fff}@keyframes fburst{0%{opacity:1;transform:rotate(var(--a)) translateX(0)}100%{opacity:0;transform:rotate(var(--a)) translateX(190px) rotate(200deg)}}@media(prefers-reduced-motion:reduce){#flaw,#flaw.go{animation:none}#flaw .fx{display:none}}.flc{display:block;margin-top:6px;color:#cdb2ff;font-weight:700}.flc2{margin-left:8px;margin-right:auto;padding:2px 8px;border-radius:99px;background:#a974ff33;color:#d9c4ff;font-size:12.5px;font-weight:800}
.k-p>i,.k-p>summary>i{clip-path:polygon(50% 0,61.8% 35.4%,100% 38.2%,69.1% 61.8%,80.9% 100%,50% 76.4%,19.1% 100%,30.9% 61.8%,0 38.2%,38.2% 35.4%);border-radius:0!important;aspect-ratio:1;box-shadow:none!important;margin-left:auto!important;margin-right:auto!important}.w7 .k-p,#days .k-p{filter:drop-shadow(0 0 8px #a974ffcc)}.w7 .k-p>i{width:44px;height:44px!important;margin-top:-3px;margin-bottom:2px!important}.w7 .k-p>i::after{content:none!important}
</style></head><body>
__BANNER__
<div class="sky" aria-hidden="true"></div>
<div class="w"><nav><b><svg width="47" height="32" viewBox="5 6 130 88" aria-hidden="true"><defs><linearGradient id="hcg" gradientUnits="userSpaceOnUse" x1="0" y1="10" x2="124" y2="90"><stop class="g1"/><stop offset=".45" class="g2"/><stop offset="1" class="g3"/></linearGradient></defs><defs><mask id="hcm" maskUnits="userSpaceOnUse" x="0" y="0" width="170" height="100"><rect width="170" height="100" fill="#fff"/><path transform="translate(97.5 0) scale(.849 1) translate(-99 0)" d="M99 27Q101.89 46.09 116 50Q101.89 53.91 99 73Q96.11 53.91 82 50Q96.11 46.09 99 27z" fill="#000"/><path d="M105 50L170 -32.11V132.11z" fill="#000"/></mask></defs><g fill="url(#hcg)"><path d="M6 10H29V38H47V10H70V90H47V61H29V90H6z"/><g transform="translate(60 0) scale(1.178 1) translate(-60 0)"><g mask="url(#hcm)" fill="url(#hcg)"><path d="M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z"/></g></g></g></svg>__NAME__</b><span class="facts"><b id="fd"></b></span><details class="dd" id="safe"><summary>Safer<span class="sfw">picks</span><b id="sfn"></b></summary><div class="ddb"><p class="dim" id="sfr"></p><div id="sfl"></div></div></details><button class="mm" data-pg="map" aria-label="Open the map"><svg viewBox="0 0 975 610" id="mini" aria-hidden="true"></svg></button><span id="cta"></span></nav>
<main id="home"><div class="hd"><h1 id="h1"></h1><p id="mk0" hidden></p></div><div id="flaw" hidden></div>
<section class="pop3" aria-labelledby="p3h"><div class="h"><h2 id="p3h">Picks Of The Day</h2><button class="all" id="p3a" data-pg="pop">See all</button></div><div id="p3" tabindex="0" aria-label="Swipe sideways for more"></div><div id="dots"></div><p id="swp" hidden>Swipe for more<svg width="16" height="12" viewBox="0 0 16 12" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1 6h13M9.5 1.5 14 6l-4.5 4.5"/></svg></p></section>
<div class="bx"><button class="b bets" data-pg="bets"><strong><span id="b1"></span><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M1.5 1.5l7 7-7 7"/></svg></strong><span id="b1s"></span></button><button class="b bt" data-pg="city"><strong>All 20 cities</strong><span>Swipe through each one</span></button><button class="b bt" data-pg="record"><strong>Our record</strong><span id="allt"></span></button></div>
<button class="how" data-pg="more">New here? See how it works</button>
<div class="ftr"><p id="st"></p><p id="sub" hidden></p><p class="fine">18+ only. Not financial advice. You can lose money. High Caller is independent and not affiliated with any exchange or platform.</p></div></main></div>
<div class="pg" id="p-bets" hidden><section class="sh w2" tabindex="-1" role="dialog" aria-modal="true" aria-label="Today's picks"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Today's picks</b></header><div class="bd"><h2 id="ph"></h2><p class="dim" style="margin:3px 0 6px;font-size:14.5px">Most likely to win first.</p><div id="sb"></div><div class="txs" id="tb"></div><p class="dim" id="sk" style="margin-top:14px;font-size:14.5px"></p><small class="dim" id="skip"></small></div></section></div>
<div class="pg" id="p-pop" hidden><section class="sh " tabindex="-1" role="dialog" aria-modal="true" aria-label="Picks Of The Day"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Picks Of The Day</b></header><div class="bd"><div class="c s12" id="pop"><details class="sf2" id="sf2"><summary>Safer picks</summary><p class="dim" id="sfr2"></p><div id="sfl2"></div></details><div id="popl"></div></div></div></section></div>
<div class="pg" id="p-map" hidden><section class="sh w2" tabindex="-1" role="dialog" aria-modal="true" aria-label="Map"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Map</b></header><div class="bd"><div id="ms2"><div class="c s8 mapc"><div class="map" id="map"><svg viewBox="0 0 975 610" id="usa" role="img" aria-label="Map of the United States. States glow by how risky our call is."></svg></div><div><div class="key" id="key"></div><p class="keyn" id="keyn" style="margin-top:8px"></p></div></div></div></div></section></div>
<div class="pg" id="p-record" hidden><section class="sh w2" tabindex="-1" role="dialog" aria-modal="true" aria-label="Our record"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Our record</b></header><div class="bd"><div class="c rec" id="alltime"><div class="tab3" id="span" role="group" aria-label="Time span"><button data-k="week">Week</button><button data-k="month">Month</button><button data-k="all">All time</button></div><p class="v" id="rv"></p><p id="rc"></p><div id="days"></div><p class="dkey"><span style="--c:#a974ff">Flawless</span><span style="--c:#4fe08d">Good day</span><span style="--c:#f3f6f7">Half right</span><span style="--c:#ff5a48">Bad day</span></p></div><div id="dlist"></div><p class="dim" id="since" style="text-align:center;font-size:14px"></p><details class="c s12" id="full"><summary>Full results</summary><div class="in"><div class="tiles"><div><span class="dim">Our top range hit</span><p class="v" id="v0"></p></div><div><span class="dim">Market's top range hit</span><p class="v" id="v1"></p></div><div><span class="dim">Profit, $10 on each</span><p class="v" id="v3"></p></div></div><svg id="line" role="img" aria-label="Running profit by day"></svg><small class="dim">Running profit if you put $10 on each pick, after fees. No real money.</small><div id="tiers" style="margin-top:22px"></div><div class="two" style="margin-top:28px"><div id="board"></div><div id="recent"></div></div></div></details><details class="c s12" id="lb"><summary>What it's learning</summary><div class="in"><p id="lrn" style="margin-bottom:14px"></p><div id="lbr"></div><small class="dim">Average miss on the day's high, using the station's own readings. Shorter is better.</small><div id="std"></div></div></details></div></section></div>
<div class="pg" id="p-more" hidden><section class="sh w2" tabindex="-1" role="dialog" aria-modal="true" aria-label="How it works"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>How it works</b></header><div class="bd"><div class="hero"><h2>We guess how hot it gets.<br>Then we keep score.</h2><p>Every night we look at 20 cities and lock in our picks of the day.</p></div><div class="st5"><div class="st4"><div class="art" aria-hidden="true"><span class="ci">46°</span><span class="ci">48°</span><b class="ar">→</b><span class="ci on">47°</span></div><div><em>Step 1</em><h3>We guess the high</h3><p>Two official forecasts go in for each city. One number comes out.</p></div></div><div class="st4"><div class="art" aria-hidden="true"><div class="ba"><span>Us</span><i style="width:72%"></i><span>Bettors</span><i class="k" style="width:54%"></i></div></div><div><em>Step 2</em><h3>We check the bettors</h3><p>People bet on the weather at Kalshi. Their prices show what they expect, and they are often right, so we mix that in.</p></div></div><div class="st4"><div class="art" aria-hidden="true"><span class="yn4" style="--c:#4fe08d">Yes</span><span class="yn4" style="--c:#ff5a48">No</span><span class="yn4" style="--c:#7b848e">Skip</span></div><div><em>Step 3</em><h3>We lock in our picks</h3><p>After 8 PM Eastern we choose up to 5 likely winners with the best prices. The prediction keeps updating all day, but the picks never change.</p></div></div><div class="st4"><div class="art" aria-hidden="true"><span class="rs" style="--c:#4fe08d">✓</span><span class="rs" style="--c:#4fe08d">✓</span><span class="rs" style="--c:#ff5a48">✕</span><span class="rs" style="--c:#4fe08d">✓</span></div><div><em>Step 4</em><h3>We show every result</h3><p>We never change a bet after it is picked. Wins and losses both go on our record.</p></div></div></div><div class="c" id="plans"><h2>Free, Starter and Pro</h2><div class="cols"><p style="--c:#aab1ba"><b>Free</b>This website: forecasts for all 20 cities, our picks with live prices and temps, and Our Record with every win and miss.</p><p style="--c:#4fe08d"><b>Starter</b>Our picks posted in Discord every night at 8 PM Eastern, each with the price to buy at or the price to wait for. Safer picks when they show up, the members chat, and every result posted.</p><p class="bpx" style="--c:#a974ff"><b>Pro</b>Everything in Starter, plus a Best Price alert in Discord the moment any pick turns purple, and its card turns gray when the deal is gone. Pro-alerts also tells you when a pick starts slipping or losing. Plus the private Pro chat and new trackers first.</p></div></div><div class="c"><h2>What the colors mean</h2><div class="cols"><p class="bpx" style="--c:#a974ff"><b>Best price</b>Likely to win (70% or better), and the price is still low enough to pay after fees. More than one pick can be purple at once; the best of them is first and carries the Best Price label. Prices move fast, so it usually doesn't last long. "Spotted" shows when it showed up.</p><p style="--c:#4fe08d"><b>Likely to win</b>70% or better, but the price is too high to buy right now.</p><p style="--c:#ff8a35"><b>Slipping</b>Could go either way.</p><p style="--c:#ff4b3a"><b>Losing</b>Under 50%.</p><p style="--c:#4f7fb5"><b>Not a pick</b>We have a prediction, but no pick.</p></div></div><div class="c"><h2>Reading a pick card</h2><div class="cols"><p style="--c:#ff4b3a"><b>Live</b>The temperature at the city's official weather station right now. Checked every 2 minutes. It can run about 20 minutes behind and be off by up to 1°.</p><p style="--c:#aab1ba"><b>Kalshi</b>The high that bettors on Kalshi expect, read from their prices. Updates about every minute.</p><p style="--c:#a974ff"><b>Try at this price</b>A real pick to buy: 70% or better, and the price still pays. The button shows the price, like "Try No at 76¢".</p><p style="--c:#f6cd56"><b>On track · Skip for now / Too close</b>On track means likely to win, but it costs too much right now. We show the price to wait for, like "Wait for 80¢ or less". Too close means the price is fine, but it could go either way.</p><p style="--c:#7b848e"><b>Likely final</b>One range is at 97% or more, but it can still change until Kalshi closes the market around midnight in that city. Tap the i to read more.</p><p style="--c:#ffffff"><b>Final</b>Kalshi has closed the market. The result is locked in.</p><p style="--c:#a974ff"><b>★ Flawless day</b>Every pick of the day won. It shows as a purple star on Our Record, gets a banner on the home screen, and adds to our flawless count.</p><p style="--c:#aab1ba"><b>We don't tell you when to sell</b>Our record counts every pick held until Kalshi posts the result. Selling early on Kalshi is always your call, and we don't give alerts for it.</p></div></div><div class="c" id="up"><h2>Latest update</h2><div id="news"></div></div><div class="dim small"><p>Not financial advice. Profit and loss show what putting $10 on each pick would have done. We don't bet on them ourselves. The $10 examples show what you'd get back in total if the pick wins, your $10 included. They are estimates: they use Kalshi's latest price, checked about every minute, and include Kalshi's fee. Prices move. We don't tell you when to sell: results assume each pick is held to the end. 18+ only. You can lose money. High Caller is independent and not affiliated with any exchange or platform. <span id="ft"></span></p><p>Forecasts: National Weather Service, with its National Blend of Models and aviation model (LAMP) via Iowa State University, and MET Norway, which runs Yr (CC BY 4.0). Prices and results: Kalshi. Not affiliated with either.</p></div></div></section></div>
<div class="pg" id="p-city" hidden><section class="sh " tabindex="-1" role="dialog" aria-modal="true" aria-label="City"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>City</b></header><div class="bd"><div class="strip" id="strip"></div><div class="c s4 now" id="panel"><div class="arrows"><button id="pv" aria-label="Previous city">←</button><button id="nx" aria-label="Next city">→</button></div><div id="card" aria-live="polite"></div></div><div class="b3"><button class="b" data-pg="why" id="bwhy"><strong>Our odds</strong><span>Why we picked it</span></button><button class="b" data-pg="hours" id="bhr"><strong>Hourly</strong><span>Every forecast</span></button><button class="b" data-pg="odds"><strong>All ranges</strong><span>Us and bettors</span></button></div></div></section></div>
<div class="pg" id="p-why" hidden><section class="sh " tabindex="-1" role="dialog" aria-modal="true" aria-label="Our odds"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Our odds</b></header><div class="bd"><h2 class="pt" data-city></h2><div id="whyb"></div></div></section></div>
<div class="pg" id="p-hours" hidden><section class="sh w2" tabindex="-1" role="dialog" aria-modal="true" aria-label="Hour by hour"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>Hour by hour</b></header><div class="bd"><div class="c s12" id="hr"><div class="h"><h2 id="hh"></h2><span class="dim" id="hd" style="font-size:14.5px"></span></div><div class="src" id="src"></div><svg id="hc" role="img" aria-label="Hourly temperature from each source"></svg><p id="hb" class="hb" hidden></p><p class="dim" id="hn" style="font-size:14px;margin-top:8px"></p></div></div></section></div>
<div class="pg" id="p-odds" hidden><section class="sh " tabindex="-1" role="dialog" aria-modal="true" aria-label="All ranges"><header><button class="bk" aria-label="Go back"><svg width="10" height="17" viewBox="0 0 10 17" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8.5 1.5l-7 7 7 7"/></svg>Back</button><b>All ranges</b></header><div class="bd"><h2 class="pt" id="ot"></h2><span class="leg"><span><i style="--c:var(--t)"></i>Us</span><span><i style="--c:var(--mk)"></i>Market</span></span><div class="odds" id="odds"></div><small class="dim">Percent chance of each high temperature.</small></div></section></div>
<div class="tabbar" role="navigation" aria-label="Main"><button data-tab="home"><svg viewBox="0 0 24 24" width="25" height="25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 11l8-7 8 7v8a1.5 1.5 0 0 1-1.5 1.5H14v-6h-4v6H5.5A1.5 1.5 0 0 1 4 19z"/></svg>Home</button><button data-tab="bets"><svg viewBox="0 0 24 24" width="25" height="25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>Bets</button><button data-tab="city"><svg viewBox="0 0 24 24" width="25" height="25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13.5V5.5a2 2 0 1 1 4 0v8a4 4 0 1 1-4 0z"/><path d="M12 9v7.5"/></svg>Cities</button><button data-tab="map"><svg viewBox="0 0 24 24" width="25" height="25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5L4 7v12.5l5-2 6 2 5-2V5l-5 2z"/><path d="M9 5v12.5M15 7v12.5"/></svg>Map</button><button data-tab="record"><svg viewBox="0 0 24 24" width="25" height="25" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 20v-7M12 20V5M19 20v-11"/></svg>Record</button></div>
<script>{
const me=location.hash==='#me',D=__DATA__,G=__GEO__,$=i=>document.getElementById(i),esc=s=>String(s).replace(/[&<>"']/g,c=>'&#'+c.charCodeAt(0)+';');
const pct=x=>Math.round(x*100)+'%',c=x=>Math.round(x*100)+'¢',usd=x=>(x<0?'-':'+')+'$'+Math.abs(x).toFixed(2);
const day=(s,o)=>new Date(s+'T12:00').toLocaleDateString('en-US',o||{weekday:'long',month:'long',day:'numeric'});
const R=[[0,12,70,110],[20,30,122,160],[35,86,182,186],[48,178,214,150],[60,246,205,86],[72,245,143,62],[86,222,66,46],[104,150,22,40]];
const col=t=>{t=Math.max(0,Math.min(104,t));let i=1;while(R[i][0]<t)i++;const a=R[i-1],b=R[i],k=(t-a[0])/(b[0]-a[0]);return[1,2,3].map(j=>a[j]+(b[j]-a[j])*k|0)};
const rgb=t=>`rgb(${col(t)})`,T=D.today;let cur=Math.max(0,T.findIndex(x=>x.city==='Washington DC'));
const flip=(p,x)=>x==null?null:p.side==='YES'?x:1-x,rowOf=(t,p)=>t.rows.find(r=>r.range===p.range);
for(const t of T)for(const p of[t.pick,t.safe])if(p){const r=rowOf(t,p);p.now=flip(p,r.now);p.past=r.past.map(x=>x==null?null:flip(p,x/100))}
const prior=(a,n)=>{const v=a.filter(x=>x!=null);return v.length>1?v[v.length-2]:null},move=(n,a)=>{const o=prior(a);if(o==null)return'';const d=Math.round(n*100)-Math.round(o*100);return d?`<em class="mv ${d>0?'y':'n'}">${d>0?'▲':'▼'}${Math.abs(d)}</em>`:''};
const spark=p=>{const v=p.past.map((y,i)=>[i,y]).filter(a=>a[1]!=null);if(v.length<2)return'';v[0]=[v[0][0],p.side==='YES'?p.model:1-p.model];const W=300,H=62,last=v[v.length-1][0]+1;v.push([last,p.now]);const X=i=>(i-v[0][0])/(last-v[0][0])*(W-12)+4,Y=y=>6+(1-y)*(H-12),pts=v.map(a=>X(a[0]).toFixed(1)+','+Y(a[1]).toFixed(1));return`<svg class="sp" viewBox="0 0 ${W} ${H}" role="img" aria-label="Chance of winning, hour by hour"><line x1="0" x2="${W}" y1="${Y(.5)}" y2="${Y(.5)}" stroke="#fff" stroke-opacity=".2" stroke-dasharray="3 5"/><polyline points="${pts.join(' ')}" fill="none" stroke="var(--t)" stroke-width="2.6" stroke-linejoin="round"/><circle cx="${X(last)}" cy="${Y(p.now)}" r="4.5" fill="#fff"/></svg><div class="spl dim"><span>Last night</span><span>Dashed line is 50%</span><span>Now</span></div>`};
const side=x=>x.pick&&(x.pick.side==='YES'?x.pick.model:1-x.pick.model);
const vis=t=>Math.max(26,Math.min(88,t)),gap=x=>x.pick?side(x)-x.pick.cost:-1;
if(D.discord)$('cta').innerHTML=`<a class="cta" href="${esc(D.discord)}">Join the Discord</a>`;
const SPOT={'Atlanta':'Hartsfield-Jackson Airport','Austin':'Austin-Bergstrom Airport','Boston':'Logan Airport','Chicago':'Midway Airport','Dallas':'DFW Airport','Denver':'Denver International Airport','Houston':'Hobby Airport','Las Vegas':'Harry Reid Airport','Los Angeles':'LAX Airport','Miami':'Miami International Airport','Minneapolis':'Minneapolis-St. Paul Airport','New Orleans':'Louis Armstrong Airport','New York':'Central Park','Oklahoma City':'Will Rogers Airport','Philadelphia':'Philadelphia International Airport','Phoenix':'Sky Harbor Airport','San Antonio':'San Antonio International Airport','San Francisco':'SFO Airport','Seattle':'Sea-Tac Airport','Washington DC':'Reagan National Airport'},odds=p=>p.now,paid=p=>p.check&&p.check.now||p.cost,call=p=>esc(odds(p)<.5?`Long shot: ${p.side==='YES'?'':'not '}${p.range}`:p.side==='YES'?(odds(p)<.65?`Leaning ${p.range}`:`It will be ${p.range}`):`It won't be ${p.range}`),short=p=>esc(`${p.side==='YES'?'':'Not '}${p.range}${odds(p)<.5?' (long shot)':''}`),risk=p=>{const l=1-(odds(p)+paid(p))/2,k=l<.2?0:l<.35?1:l<.5?2:3;return{l,k,name:['Lower','Medium','High','Very high'][k]}},why=t=>`The bettors' prices are too close to our own odds here. We only bet when we're fairly sure and it pays enough.`,clock=h=>h===0?'12 AM':h<12?h+' AM':h===12?'12 PM':h-12+' PM',hi=t=>t.guess,nums=r=>(r.match(/-?\d+/g)||[]).map(Number),kind=r=>/below/.test(r)?'lo':/above/.test(r)?'hi':'in',
inside=(r,v)=>{const n=nums(r),k=kind(r),or=/or /.test(r);return k==='lo'?v<=n[0]-(or?0:1):k==='hi'?v>=n[0]+(or?0:1):v>=n[0]&&v<=n[n.length-1]},
wins=(p,v)=>inside(p.range,v)===(p.side==='YES'),
plain=(p,t)=>{const n=nums(p.range),k=kind(p.range),w=k==='lo'?`${n[0]}° or colder`:k==='hi'?`${n[0]}° or hotter`:n[1]-n[0]===1?`${n[0]}° or ${n[1]}°`:`${n[0]}° to ${n[1]}°`,h=t?hi(t):null;if(h!=null&&k==='in'){const a=h>n[n.length-1]+.5?'above':h<n[0]-.5?'below':'in';if(p.side==='NO'&&a!=='in')return`We expect about <b>${deg(h)}</b>, ${a} this row, so it should miss.`;if(p.side==='YES'&&a==='in')return`We expect about <b>${deg(h)}</b>, right in this row.`}return`We think the high ${p.side==='YES'?'<b>will</b>':'<b>won\'t</b>'} be ${w}.`},
payoff=(p,x,so)=>{const k=p.check&&p.check.now||p.cost,w=wins(p,x);return so!=null&&x<=so-1?`It already got hotter than ${x}°, so it can't end there.`:w?`If it ends at <b>${x}°</b>, this bet <b class="y">wins</b>. A $10 bet makes ${cash(win(k))}.`:`If it ends at <b>${x}°</b>, this bet <b class="n">loses</b>.`},
ruler=(p,v,so)=>{const n=nums(p.range),a=n[0]-3,b=n[n.length-1]+3,m=Math.max(a,Math.min(b,Math.round(v)));let h='';for(let x=a;x<=b;x++)h+=`<button class="${wins(p,x)?'ok':'no'}${x===m?' at':''}${so!=null&&x<=so-1?' past':''}" data-x="${x}" aria-label="${x} degrees, ${wins(p,x)?'wins':'loses'}"><i></i><span>${x}°</span></button>`;return`<div class="rul" style="--n:${b-a+1}"><em id="mk" style="left:${(m-a+.5)/(b-a+1)*100}%">▼</em>${h}</div><p class="tell" id="tell" aria-live="polite">Tap a square to see what happens.</p>`},
PS={good:['#4fe08d','Still a good price.'],up:['#ffd04d','Price went up. Skip it now.'],thin:['#ffd04d','Not much left to win. Skip it now.'],dropped:['#ff5a48','Price dropped a lot. Bettors think it will lose, so skip it.'],losing:['#ff5a48','This one is losing. Don\'t bet it now.'],closed:['#7b848e','Betting is closed.'],maxed:['#7b848e','99¢ or more. Almost nothing left to win.'],gone:['#ff5a48','Under 1¢. Bettors think this one has lost.']},
pcheck=p=>{const k=p.check;if(!k)return'';const[a,b]=PS[k.say];return`<div class="pc" style="--c:${a}"><span><b>${b}</b>${k.now?` Now ${c(k.now)}, was ${c(p.cost)}.`:''}</span></div>`},mood=x=>x>=.97?'Winning':x>=.7?'On track':x>=.5?'Toss-up':x>.03?'In trouble':'Losing',win=c=>10/(c+D.fee*c*(1-c))-10,cash=x=>'$'+(x<100?x.toFixed(2):Math.round(x)),link=t=>'https://kalshi.com/markets/'+t.event.split('-')[0]+'/high/'+t.event,test=T.length&&!D.demo&&T[0].date<D.start;
$('h1').innerHTML=T.length?`How Warm Will It Get?<span>${day(T[0].date,{weekday:'long',month:'long',day:'numeric'})}</span>`:'The next forecast lands this evening';
$('sub').textContent=`We guess the hottest it will get in 20 cities, then pick bets on it. Tap a city to see.${test?' This is a test run.':''}`;
// map: each state glows by the risk of the call made there
const RC=['#4fe08d','#ffd04d','#ff8a35','#ff4b3a'],mix=(a,b,k)=>'#'+[1,3,5].map(i=>Math.round(parseInt(a.slice(i,i+2),16)*(1-k)+parseInt(b.slice(i,i+2),16)*k).toString(16).padStart(2,'0')).join(''),
heat=l=>{const S=[[.17,RC[0]],[.275,RC[1]],[.42,RC[2]],[.55,RC[3]]];if(l<=.17)return RC[0];for(let i=1;i<4;i++)if(l<=S[i][0])return mix(S[i-1][1],S[i][1],(l-S[i-1][0])/(S[i][0]-S[i-1][0]));return RC[3]},
// the verdict on a bet right now: its risk, made worse if the price no longer pays or the bet is going badly
ver=p=>{const q=p.check&&p.check.say;if(q==='closed')return{l:.5,k:4,name:'Closed',txt:'Betting on this one is over.'};if(q==='maxed')return{l:.5,k:4,name:'Likely final',txt:'All but won.'};if(q==='gone')return{l:.05,k:3,name:'Likely lost',txt:'Bettors price this one under 1¢.'};let l=risk(p).l,txt='',bad=odds(p)<=paid(p);if(bad){l=Math.max(l,.46);txt=odds(p)<.35?'This one will probably lose.':'It costs more than the odds are worth.'}if(q==='up'||q==='thin'){l=Math.max(l,bad?.36:0);if(bad)txt='The price moved. Not much left to win.';else l=Math.min(l,.34)}if(q==='dropped'||q==='losing'){l=Math.max(l,.6);txt='This one is going the wrong way.'}const k=l<.2?0:l<.35?1:l<.5?2:3;return{l,k,name:bad&&k<3?'Skip for now':['Good bet','Some risk','Risky','Too risky'][k],txt:txt||['Our odds are strong and the price still pays.','Decent odds, but it could miss.','This could easily miss.','Don\'t bet this one.'][k]}},
hue=t=>dayOver()?'#76818e':pickTone(t),spotOn=l=>Math.max(3,Math.min(97,100-l/.7*100)),ST={Atlanta:'GA',Austin:'TX',Boston:'MA',Chicago:'IL',Dallas:'TX',Denver:'CO',Houston:'TX','Las Vegas':'NV','Los Angeles':'CA',Miami:'FL',Minneapolis:'MN','New Orleans':'LA','New York':'NY','Oklahoma City':'OK',Philadelphia:'PA',Phoenix:'AZ','San Antonio':'TX','San Francisco':'CA',Seattle:'WA'};
function worthOf(t){const p=t.pick;return p?p.now*(10+win(paid(p)))-10:-99}
function qual(x){return!!(x.pick&&!x.over&&!(x.close&&Date.now()>=Date.parse(x.close))&&x.pick.now>=.7&&x.pick.now<.97&&worthOf(x)>0)}
function bestOf(){return T.filter(qual).sort((a,b)=>worthOf(b)-worthOf(a))[0]||null}
function qsig(){return(BEST?BEST.city:'')+'|'+T.filter(qual).map(x=>x.city).join()}
let QS='';
function pickTone(t){const p=t.pick;return!p?'#4f7fb5':qual(t)?'#a974ff':oddsTone(p.now)}
function oddsTone(x){const m=(a,b,c,d)=>Math.round(c+(d-c)*Math.max(0,Math.min(1,(x-a)/(b-a))));return x>=.7?`hsl(${m(.7,.9,88,148)},${m(.7,.9,58,74)}%,${m(.7,.9,60,57)}%)`:x>=.5?`hsl(${m(.5,.7,17,36)},100%,60%)`:`hsl(${m(.2,.5,0,9)},100%,62%)`}
function sureOf(t){return Math.max(...t.rows.map(r=>r.now))}function sureK(x){return x>=.7?0:x>=.45?1:x>=.3?2:3}
// the day is over at 7 PM Eastern (or sooner if every city is decided), and the app stays gray until the next picks land
function et(){const p=Object.fromEntries(new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',hourCycle:'h23'}).formatToParts(new Date()).map(x=>[x.type,x.value]));return{d:`${p.year}-${p.month}-${p.day}`,h:+p.hour}}
function dayOver(){if(!T.length||D.demo)return false;const n=et(),d=T[0].date;return n.d>d||n.d===d&&(n.h>=19||T.every(t=>t.close&&Date.now()>=Date.parse(t.close)))}
if(T.length){
 const best={};for(const t of T)if(ST[t.city]){const s=ST[t.city];const v=x=>x.pick?(pickTone(x)==='#a974ff'?9:1+x.pick.now):0;if(!best[s]||v(t)>v(best[s]))best[s]=t}
 const dc=T.find(t=>t.city==='Washington DC'),lit=Object.entries(best);
 const spot=(a,k)=>lit.map(([s,t])=>`<path d="${G.st[s]}" ${a} ${k}="${hue(t)}"/>`).join('');
 $('usa').innerHTML=`<defs><filter id="gw" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="17"/></filter><linearGradient id="ld" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#23272d"/><stop offset="1" stop-color="#16191d"/></linearGradient></defs>
 <path d="${G.land}" fill="url(#ld)"/><g class="gl" filter="url(#gw)" opacity=".95">${spot('','fill')}${dc?`<circle cx="828" cy="269" r="24" fill="${hue(dc)}"/>`:''}</g>
 <g opacity=".62">${spot('','fill')}</g><path d="${G.lines}" fill="none" stroke="#fff" stroke-opacity=".13"/><path d="${G.land}" fill="none" stroke="#fff" stroke-opacity=".3" stroke-width="1.2"/><g>${spot('fill="none" stroke-width="2.4"','stroke')}</g>${dc?`<circle cx="828" cy="269" r="13" fill="${hue(dc)}"/>`:''}<g class="hit" fill="#0000">${lit.map(([s,t])=>`<path d="${G.st[s]}" data-c="${hue(t)}"/>`).join('')}${dc?`<circle cx="828" cy="269" r="18" data-c="${hue(dc)}"/>`:''}</g>`;
 $('mini').innerHTML=`<path d="${G.land}" fill="#343a42" stroke="#ffffff70" stroke-width="9" stroke-linejoin="round"/>${spot('','fill')}`;
 $('map').insertAdjacentHTML('beforeend',T.map((t,i)=>`<div class="pin${t.pick?'':' np'}" data-i="${i}" style="--c:${hue(t)};left:${G.xy[t.city][0]/9.75}%;top:${G.xy[t.city][1]/6.1}%"><i></i><span>${Math.round(hi(t))}°</span></div>`).join(''));
 $('map').onclick=e=>{const b=$('map').getBoundingClientRect(),a=(e.clientX-b.left)/b.width*975,d=(e.clientY-b.top)/b.height*610;let m=1e9,k=cur;T.forEach((t,i)=>{const[u,v]=G.xy[t.city],z=(u-a)**2+(v-d)**2;if(z<m){m=z;k=i}});show(k);openPg('city')};
 $('key').innerHTML=[['Best price','#a974ff'],['Likely to win','#4fe08d'],['Slipping','#ff8a35'],['Losing','#ff4b3a'],['Not a pick','#4f7fb5']].map(([n,c])=>`<span><i style="--c:${c}"></i>${n}</span>`).join('');
 $('keyn').textContent='Colors match the picks. Blue cities have a prediction but no pick.';
 new ResizeObserver(fit).observe($('map'));
}
function fit(){const keep=[],ps=[...document.querySelectorAll('.pin')];const ph=innerWidth<=700,rk=e=>ph?(e.classList.contains('np')?0:2):(e.classList.contains('np')?0:2)+(e.classList.contains('on')?1:0),box=p=>(ph&&!p.classList.contains('np')?p.querySelector('span'):p).getBoundingClientRect();document.getElementById('map').classList.toggle('pko',ph&&T.some(x=>x.pick));ps.sort((a,b)=>rk(b)-rk(a));for(const p of ps){p.classList.remove('nolabel');const r=box(p),m=ph?-3:1;if(keep.some(k=>r.left<k.right+3&&r.right>k.left-3&&r.top<k.bottom+m&&r.bottom>k.top-m))p.classList.add('nolabel');if(!(ph&&p.classList.contains('nolabel')))keep.push(box(p))}}
const TRIP=['Seattle','San Francisco','Los Angeles','Las Vegas','Phoenix','Denver','Minneapolis','Chicago','Oklahoma City','Dallas','Austin','San Antonio','Houston','New Orleans','Miami','Atlanta','Washington DC','Philadelphia','New York','Boston'],stop=c=>{const k=TRIP.indexOf(c);return k<0?99:k},ORD=T.map((_,i)=>i).sort((a,b)=>stop(T[a].city)-stop(T[b].city)),calm=matchMedia('(prefers-reduced-motion:reduce)').matches;let shown=-1,flung=false,first=true,stack=[];
// a city is done when Kalshi closes it, when its prices say it's decided, or when its clock runs out
const shut=t=>!!t.close&&Date.now()>=Date.parse(t.close),off=()=>dayOver(),deg=x=>(+x).toFixed(1)+'°';let BEST=null;
function cdown(){const e=$('mk0').querySelector('.cd');if(!e||!T.length)return;const p=Object.fromEntries(new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit',second:'2-digit',hourCycle:'h23'}).formatToParts(new Date()).map(x=>[x.type,+x.value])),s=(20*3600-(p.hour*3600+p.minute*60+p.second)+86400)%86400||86400,n=et(),late=off()&&(n.d>T[0].date||n.h>=20),z=x=>String(x).padStart(2,'0');if(late)e.textContent='New predictions any minute now';else{const b=e.querySelector('b');if(b)b.textContent=`${Math.floor(s/3600)}:${z(Math.floor(s/60)%60)}:${z(s%60)}`}}
function fin(t){const at=t.close?new Date(t.close).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}):'midnight';return shut(t)?`<span class="fin done">Final</span><span class="fnote">Kalshi has closed this one. The result is locked in.</span>`:`<span class="fin">Likely final<button class="inf" type="button" aria-label="What does likely final mean?" aria-expanded="false">i</button></span><span class="inft" hidden>All but decided. Can still change until Kalshi closes at ${at}. One range is at 97% or more, but a late temperature swing can still move it.</span>`}
async function temps(){if(document.hidden||D.demo)return;await Promise.all(T.map(async t=>{try{const r=await fetch(`https://api.weather.gov/stations/${t.stn}/observations?limit=15`,{cache:'no-store'}),L=(await r.json()).features.map(x=>x.properties).filter(o=>o.temperature.value!=null).sort((a,b)=>Date.parse(b.timestamp)-Date.parse(a.timestamp)),o=L[0];if(o&&Date.now()-Date.parse(o.timestamp)<108e5){t.temp=Math.round(o.temperature.value*1.8+32);document.querySelectorAll(`[data-now="${t.stn}"]`).forEach(e=>{e.hidden=false;e.querySelector('b').textContent=Math.round(t.temp)+'°'})}}catch(e){}}))}
document.addEventListener('click',e=>{const b=e.target.closest('.inf');if(!b)return;e.preventDefault();e.stopPropagation();const x=b.closest('.fin').nextElementSibling,o=b.getAttribute('aria-expanded')!=='true';b.setAttribute('aria-expanded',o);if(x)x.hidden=!o},true);// Kalshi prices, checked every minute (a GitHub job saves them to the live branch)
window.hcSince=function(x){const m=Math.max(0,Math.round((Date.now()-Date.parse(String(x).replace(/\.\d+/,'')))/6e4));if(isNaN(m))return'recently';return m<1?'just now':m<60?`${m} min ago`:`${Math.floor(m/60)} hr ${m%60} min ago`}
function kdeg(mid,rows){const tot=mid.reduce((a,b)=>a+(b||0),0);let seen=0;if(!tot)return null;for(let k=0;k<rows.length;k++){const r=rows[k].range,p=mid[k]||0,n=(r.match(/-?\d+/g)||[]).map(Number);if(!n.length)return null;const[lo,hi2]=/below/.test(r)?[n[0]-1.5,n[0]+.5]:/above/.test(r)?[n[0]-.5,n[0]+1.5]:[n[0]-.5,n[n.length-1]+.5];if(p&&seen+p>=tot/2)return Math.round((lo+(tot/2-seen)/p*(hi2-lo))*10)/10;seen+=p}return null}
async function kal(){if(document.hidden||D.demo)return;try{let r=await fetch('https://api.github.com/repos/imdjdre/weather-desk/contents/live.json?ref=live',{cache:'no-cache',headers:{Accept:'application/vnd.github.raw'}}).catch(()=>null);if(!r||!r.ok)r=await fetch('https://raw.githubusercontent.com/imdjdre/weather-desk/live/live.json');const J=await r.json();if(Date.now()-Date.parse(J.at)>36e5)return;window.SPOT=J.best||null;window.SPOTS=Object.fromEntries(Object.values(J.spots||{}).map(x=>[x.city,x]));let ch=0;for(const t of T){const M=t.event&&J.m[t.event.toUpperCase()];if(!M||!t.rows)continue;const q=t.rows.map(r=>M[r.range]);if(q.some(x=>!x))continue;const mid=q.map(x=>x[0]==null||x[1]==null?null:(x[0]+x[1])/2),ok=mid.filter(x=>x!=null);t.over=q.every(x=>x[2]!=='active')||ok.length>0&&Math.max(...ok)>=.97;const b=kdeg(mid,t.rows);if(b!=null)t.bettors=b;if(t.pick){const x=q[t.rows.findIndex(r=>r.range===t.pick.range)];if(x){const c=t.pick.side==='YES'?x[1]:x[0]==null?null:1-x[0];if(c!=null){const o2=(t.pick.check||{}).say,sy=c>=.99?'maxed':c<=.01?'gone':['maxed','gone','closed',undefined].includes(o2)?'up':o2;t.pick.check={now:Math.round(c*100)/100,say:sy}}}}ch++}if((ch||window.SPOT)&&window.reCard)reCard();if(ch&&window.reBet)reBet()}catch(e){}}
setTimeout(kal,1500);setInterval(kal,6e4);document.addEventListener('visibilitychange',()=>{if(!document.hidden)kal()});
setInterval(cdown,1e3);setTimeout(temps,800);setInterval(temps,12e4);document.addEventListener('visibilitychange',()=>{if(!document.hidden)temps()});
function market(){const o=off();document.documentElement.classList.toggle('off',o);const e=$('mk0');e.hidden=!T.length||test;const B=T.filter(x=>x.pick&&x.live&&x.live.pick!=null),W=B.filter(x=>x.pick.now>=.5).length;e.innerHTML=`<i></i>${o?'Betting closed<span class="cd">Predictions release in <b></b></span>':`<span class="${B.length?'':'lv0'}">${B.length?`${W} <span class="lc">of</span> ${B.length} winning`:'Predictions are now live'}</span><span class="cd">Next picks in <b></b></span>`}`;cdown()}
const chance=t=>t.rows.map(r=>r.now),
bar=x=>`<div class="rbar"><i style="left:${Math.max(3,Math.min(97,x*100))}%"></i></div>`,
nobet=t=>{if(test)return`<p class="say">Calls start ${day(D.start,{month:'long',day:'numeric'})}.</p>`;const o=chance(t),mx=Math.max(...o),near=ORD.filter(i=>T[i].pick&&ver(T[i].pick).k<3).sort((a,b)=>risk(T[a].pick).l-risk(T[b].pick).l).slice(0,3);return`<div><div class="scl"><p><span>How sure we are</span><b>${pct(sureOf(t))}</b></p>${bar(sureOf(t))}<p class="rends"><span>Just a guess</span><span>Very sure</span></p></div><p class="bet"><b class="off">Not a pick</b>today</p><p class="dim nw1">${why(t)}</p></div><div><p class="dim nh">Where it could end up</p>${t.rows.map((r,k)=>`<div class="lk${o[k]===mx?' top':''}"><span>${esc(r.range)}</span><u><i style="width:${o[k]/mx*100}%"></i></u><b>${o[k]<.005?'0%':o[k]<.01?'<1%':pct(o[k])}${move(o[k],r.past.map(x=>x==null?null:x/100))}</b></div>`).join('')}</div>${near.length?`<div><p class="dim nh">Today's best bets</p><div class="jump">${near.map(i=>`<button data-go="${i}"><i style="--c:${hue(T[i])}"></i>${esc(T[i].city)}</button>`).join('')}</div></div>`:''}`};
function card(i){const t=T[i],p=t.pick;return `<div class="h"><div><h2>${esc(t.city)}</h2></div></div><p class="wp">We predict a high of</p><div class="temp">${deg(hi(t))}</div>${t.bettors==null?'':`<p class="bs">Bettors on Kalshi say <b>${deg(t.bettors)}</b></p>`}${shut(t)||t.over?`<div class="ver vfin">${fin(t)}</div>`:p?`<div class="ver" style="--t:${off()?"#8b939d":pickTone(t)}"><b>${ver(p).name}</b><span>${ver(p).txt}</span></div>`:''}${t.live?`<div class="stt"><span data-now="${t.stn}"${t.temp==null?' hidden':''}><i></i>Now<b>${t.temp==null?'':Math.round(t.temp)+'°'}</b></span><span>Hottest<b>${Math.round(t.live.so_far)}°</b></span><span>We guessed<b>${deg(t.first)}</b></span></div>`:''}<div class="pick${p?'':' nb'}">${p?`<span class="dim">${ver(p).k===3?'We\'d leave this one alone':'The bet'}</span><p class="bet"><b>${p.side==='YES'?'Yes':'No'}</b>${esc(p.range)}</p><p class="pl">${plain(p,t)} On Kalshi, tap <b>${p.side==='YES'?'Yes':'No'}</b> on <b>${esc(p.range)}</b>.</p>${ruler(p,hi(t),t.live?t.live.so_far:null)}<p class="rk"><span><i style="--c:#4fe08d"></i>Wins</span><span><i style="--c:#ff5a48"></i>Loses</span><span>▼ ${t.live?'Where it\'s heading':'Our forecast'}</span></p><p class="dim" style="font-size:14px;margin:14px 0 10px">How likely this bet is to win right now:</p><div class="cmp"><div><span>We say</span><u><i style="--c:var(--t);width:${p.now*100}%"></i></u><b><span data-n="now">${Math.round(p.now*100)}</span>%</b></div><div><span>Bettors say</span><u><i style="--c:var(--mk);width:${paid(p)*100}%"></i></u><b>${pct(paid(p))}</b></div></div>${odds(p)<.5&&odds(p)>paid(p)?`<small class="dim" style="display:block;margin-top:9px">Probably won't happen, but we think it's likelier than the market does.</small>`:''}${t.live&&t.live.pick!=null?`<div class="lv"><div><span>Live at ${clock(t.live.hour)}</span><b>${mood(paid(p)<.5?Math.min(t.live.pick,.64):t.live.pick)}</b></div><small class="dim">Chance of winning is ${Math.max(1,Math.min(99,Math.round(t.live.pick*100)))}%${move(p.now,p.past)}. Last night it was ${pct(side(t))}. The odds move all day. Our bet doesn't.</small>${spark(p)}</div>`:''}<div class="risk" style="--c:var(--t)"><div><span>Risk scale</span><b>${ver(p).name}</b></div><div class="rbar"><i style="left:${spotOn(ver(p).l)}%"></i></div><div class="rends"><span>Too risky</span><span>Good bet</span></div></div>${pcheck(p)}<div class="ten"><div><span class="dim">Costs</span><b>${c(p.check&&p.check.now||p.cost)}</b></div><div><span class="dim">Put in $10, get back</span><b class="y">${cash(10+win(p.check&&p.check.now||p.cost))}</b><small class="dim">${cash(win(p.check&&p.check.now||p.cost))} profit if it wins</small></div></div>`:nobet(t)}</div>${t.event&&t.close?`<p class="cl">Betting ends ${new Date(t.close).toLocaleString('en-US',{weekday:'short',hour:'numeric',minute:'2-digit'})} your time</p>`:''}${t.event?`<a class="go${p&&ver(p).k<2?'':' soft'}" href="${esc(link(t))}" target="_blank" rel="noopener">${p&&ver(p).k<2&&(!p.check||p.check.say==='good')?`Try ${p.side==='YES'?'Yes':'No'} at ${c(paid(p))} on Kalshi`:`See ${esc(t.city)} on Kalshi`} ↗</a>${p&&ver(p).k<2&&(!p.check||p.check.say==='good')?`<p class="tip">On Kalshi, find the <b>${esc(p.range)}</b> row and tap <b>${p.side==='YES'?'Yes':'No'}</b>. It may open on a different row.</p>`:''}`:''}`}
const last={};function roll(){const C=$('card');for(const e of C.querySelectorAll('[data-n]')){const k=e.dataset.n,b=+e.textContent,a=last[k];last[k]=b;if(calm||a==null||a===b)continue;C.setAttribute('aria-busy','true');const t0=performance.now();e.textContent=a;const f=now=>{if(!e.isConnected)return;const q=Math.min(1,(now-t0)/500);e.textContent=Math.round(a+(b-a)*(1-(1-q)**3));if(q<1)requestAnimationFrame(f);else C.removeAttribute('aria-busy')};requestAnimationFrame(f)}}
const RIB='<span class="rib"><svg width="13" height="13" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><path d="M12 2l3 6.6 7 .8-5.200 4.800 1.400 7L12 17.700 5.800 21.200l1.400-7L2 9.400l7-.8z"/></svg>Best price</span>',SAFE4=[['#4fe08d','Low risk'],['#ffd04d','Some risk'],['#ff8a35','Risky'],['#ff4b3a','Coin flip']],fav=(now,yes)=>{const s=now>=.5,p=s?now:1-now,cost=s?yes:1-yes,k=p>=.85?0:p>=.7?1:p>=.58?2:3;return{side:s?'Yes':'No',c:SAFE4[k][0],name:SAFE4[k][1],little:k<2&&cost>=.95}},TS=[[20,[70,130,255]],[45,[120,108,240]],[60,[178,104,226]],[80,[232,104,178]],[110,[240,90,140]]],tint=t=>hue(t),paint=t=>{const c=typeof t==='string'?t:tint(t);document.documentElement.style.setProperty('--sky',c);try{localStorage.setItem('hcsky',c)}catch(e){}};
window.reBet=()=>{const e=document.querySelector('#card .bs b'),t=T[cur];if(e&&t&&t.bettors!=null)e.textContent=deg(t.bettors)};
function show(i){cur=(i+T.length)%T.length;const t=T[cur],p=t.pick;if(stack[stack.length-1]==='city')paint(t);const mx=Math.max(...t.rows.flatMap(r=>[r.now,r.bettors])),P=$('panel'),C=$('card'),at=ORD.indexOf(cur),was=ORD.indexOf(shown),n=ORD.length,hop=((at-was)%n+n)%n,dir=hop===0?0:hop<=n/2?1:-1;
 document.documentElement.style.setProperty('--t',hue(t));document.documentElement.classList.toggle('gold',!p);
 if(shown!==cur){const h0=P.offsetHeight,mk=$('mk'),x0=mk&&mk.style.left;C.innerHTML=card(cur);
  if(shown>=0&&!calm){C.animate([{transform:`translateX(${flung?dir*P.offsetWidth*.9:dir*46}px)`,opacity:flung?.4:0},{transform:'none',opacity:1}],{duration:flung?260:300,easing:'cubic-bezier(.2,.8,.2,1)'});const h1=P.offsetHeight;if(h0&&h1&&h0!==h1)P.animate([{height:h0+'px'},{height:h1+'px'}],{duration:300,easing:'cubic-bezier(.2,.8,.2,1)'});const m=$('mk');if(m&&x0){const x1=m.style.left;m.style.left=x0;m.offsetWidth;m.style.left=x1}}
  shown=cur;roll();const W=$('whyb'),m=C.querySelector('.cmp');W.innerHTML='';if(m){const x=m.nextElementSibling;[m.previousElementSibling,m,x&&x.matches('small')?x:null,C.querySelector('.lv')].forEach(e=>e&&W.append(e))}$('bwhy').hidden=!m;document.querySelector('[data-city]').textContent=p?`${t.city}: ${p.side==='YES'?'Yes':'No'} on ${p.range}`:t.city}
 
 $('ot').textContent=`All the odds for ${t.city}`;
 $('odds').innerHTML=t.rows.map(r=>`<div class="${p&&p.range===r.range?'pk':''}"><div class="pair"><i style="--c:var(--t);height:${r.now/mx*88}%"><em>${Math.round(r.now*100)}</em></i><i style="--c:var(--mk);height:${r.bettors/mx*88}%"><em>${Math.round(r.bettors*100)}</em></i></div><div class="lb">${esc(r.range)}</div></div>`).join('');
 hours();$('pv').onclick=()=>step(-1);$('nx').onclick=()=>step(1);
 document.querySelectorAll('.pin').forEach(e=>e.classList.toggle('on',+e.dataset.i===cur));
 {const S=$('strip'),mid=S.scrollLeft+S.clientWidth/2;let near=null;S.querySelectorAll('button').forEach(e=>{const on=+e.dataset.i===cur;e.setAttribute('aria-pressed',on);if(on){const x=e.offsetLeft-S.offsetLeft+e.clientWidth/2;if(!near||Math.abs(x-mid)<Math.abs(near-mid))near=x}});if(near!=null)S.scrollTo({left:near-S.clientWidth/2,behavior:first||calm?'auto':'smooth'});first=false}fit()}
const SRC=[['nws','Weather Service','#f6cd56'],['nbm','Blend of Models','#6fc3ff'],['lamp','Aviation model','#c9a2ff'],['yr','Yr (Norway)','#84e3ab'],['actual','Real so far','#ffffff']];
function hours(at){const t=T[cur],H=D.hours[t.city]||{},L=SRC.filter(s=>H[s[0]]);$('hr').hidden=$('bhr').hidden=!L.length;if(!L.length)return;
 const all=L.flatMap(s=>H[s[0]]).filter(v=>v!=null),lo=Math.floor(Math.min(...all)/5)*5,hi=Math.ceil((Math.max(...all)+.5)/5)*5,s=$('hc'),w=s.clientWidth,h=270,X=i=>34+i/23*(w-46),Y=v=>12+(hi-v)/(hi-lo)*(h-44);if(w<80)return;
 $('hh').textContent=`Hour by hour in ${t.city}`;$('hd').textContent=at==null?'Highest of the day':clock(at);
 $('src').innerHTML=L.map(([k,n,c])=>{const v=at==null?Math.max(...H[k].filter(x=>x!=null)):H[k][at];return`<div style="--c:${c}">${n}<b>${v==null?'–':Math.round(v)+'°'}</b></div>`}).join('');
 let g='';for(let v=lo;v<=hi;v+=5)g+=`<line x1="34" x2="${w-12}" y1="${Y(v)}" y2="${Y(v)}" stroke="#fff" stroke-opacity=".1"/><text x="0" y="${Y(v)+4}" fill="#aab1ba" font-size="12.5">${v}°</text>`;
 for(const i of w<560?[0,6,12,18]:[0,3,6,9,12,15,18,21])g+=`<text x="${X(i)}" y="${h-6}" fill="#aab1ba" font-size="12.5" text-anchor="${i?'middle':'start'}">${clock(i)}</text>`;
 if(at!=null)g+=`<line x1="${X(at)}" x2="${X(at)}" y1="8" y2="${h-28}" stroke="#fff" stroke-opacity=".5"/>`;
 for(const[k,,c]of L){const p=H[k].map((v,i)=>v==null?null:[X(i).toFixed(1),Y(v).toFixed(1)]).filter(Boolean);g+=`<polyline points="${p.join(' ')}" fill="none" stroke="${c}" stroke-width="${k==='actual'?4:2.4}" stroke-linejoin="round" stroke-linecap="round"/>`;if(p.length===1||k==='actual'){const e=p[p.length-1];g+=`<circle cx="${e[0]}" cy="${e[1]}" r="5" fill="${c}"/>`}}
 s.innerHTML=g;const hs=L.filter(x=>x[0]!=='actual').map(x=>Math.max(...H[x[0]].filter(v=>v!=null))),gap=Math.round(Math.max(...hs)-Math.min(...hs));
 $('hn').textContent=`${hs.length<2?'':gap<=1?'The forecasts agree. ':gap<=3?`The forecasts are up to ${gap}° apart. `:`The forecasts are ${gap}° apart, so this city is hard to call. `}Forecasts only cover hours that hadn't happened at the last update. "Real so far" isn't the official reading.`;hbets(t);}
$('hc').onpointermove=$('hc').onpointerdown=e=>{const b=$('hc').getBoundingClientRect();hours(Math.max(0,Math.min(23,Math.round((e.clientX-b.left-34)/(b.width-46)*23))))};$('hc').onpointerleave=()=>hours();
new ResizeObserver(()=>T.length&&hours()).observe($('hc'));
$('strip').innerHTML=[0,1,2].map(n=>ORD.map(i=>[T[i],i]).map(([t,i])=>`<button data-i="${i}" data-n="${n}"${n===1?'':' tabindex="-1" aria-hidden="true"'}><i style="--c:${hue(t)}"></i><b>${Math.round(hi(t))}°</b>${esc(t.city)}</button>`).join('')).join('');
const SP=$('strip'),lap=()=>{const b=SP.querySelectorAll('button');return b.length?b[ORD.length].offsetLeft-b[0].offsetLeft:0},wrap=()=>{const w=lap();if(!w||SP.scrollWidth<=SP.clientWidth)return;if(SP.scrollLeft<w*.5)SP.scrollLeft+=w;else if(SP.scrollLeft>w*1.5)SP.scrollLeft-=w};
let still;SP.addEventListener('scroll',()=>{clearTimeout(still);const w=lap(),x=SP.scrollLeft;if(x<40||x>SP.scrollWidth-SP.clientWidth-40)wrap();still=setTimeout(wrap,140)},{passive:true});
$('strip').onclick=e=>{const b=e.target.closest('button');if(b)show(+b.dataset.i)};
{const P=$('panel'),C=$('card'),go=d=>{const n=ORD.length;if(n)show(ORD[(ORD.indexOf(cur)+d+n)%n])};window.step=go;let d=null,ate=false;
P.addEventListener('pointerdown',e=>{if(e.button||!e.isPrimary||e.target.closest('#hc,.arrows'))return;d={x:e.clientX,y:e.clientY,t:e.timeStamp,on:false,id:e.pointerId};ate=false});
P.addEventListener('pointermove',e=>{if(!d||e.pointerId!==d.id)return;const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.on){if(Math.abs(dy)>10&&Math.abs(dy)>Math.abs(dx)){d=null;return}if(Math.abs(dx)<10)return;d.on=true;P.setPointerCapture(d.id);P.classList.add('drag')}C.style.transform=`translateX(${dx}px)`;C.style.opacity=1-Math.min(.5,Math.abs(dx)/P.offsetWidth*.7)});
const end=e=>{if(!d||e.pointerId!==d.id)return;const g=d,dx=e.clientX-g.x;d=null;if(!g.on)return;ate=true;setTimeout(()=>ate=false,60);P.classList.remove('drag');const from=C.style.transform,fade=C.style.opacity;C.style.transform=C.style.opacity='';
if(e.type==='pointerup'&&(Math.abs(dx)>70||Math.abs(dx)>24&&Math.abs(dx)/(e.timeStamp-g.t)>.45)){flung=true;go(dx<0?1:-1);flung=false}else if(!calm)C.animate([{transform:from,opacity:fade},{transform:'none',opacity:1}],{duration:220,easing:'cubic-bezier(.2,.8,.2,1)'})};
P.addEventListener('pointerup',end);P.addEventListener('pointercancel',end);P.addEventListener('dragstart',e=>e.preventDefault());P.addEventListener('click',e=>{if(ate){e.preventDefault();e.stopPropagation();ate=false}},true)}
{let c0='';try{c0=sessionStorage.getItem('city')||''}catch(e){}const k=T.findIndex(x=>x.city===c0);if(k>=0)cur=k;const look=async()=>{if(document.hidden)return;try{const h=await(await fetch(location.pathname,{cache:'no-store'})).text(),m=h.match(/"updated": "([^"]+)"/);if(m&&m[1]!==D.updated){try{sessionStorage.setItem('city',T[cur].city)}catch(e){}location.reload()}}catch(e){}};if(location.protocol==='https:'){setInterval(look,3e5);document.addEventListener('visibilitychange',look)}}
$('card').addEventListener('click',e=>{const g=e.target.closest('[data-go]');if(g){show(+g.dataset.go);return}const b=e.target.closest('.rul button');if(!b)return;const t=T[cur];document.querySelectorAll('.rul button').forEach(x=>x.setAttribute('aria-pressed',x===b));$('tell').innerHTML=payoff(t.pick,+b.dataset.x,t.live?t.live.so_far:null)});
if(T.length)show(cur);else document.querySelectorAll('.pop3,.bx,.tabbar,#safe,.mm').forEach(e=>e.hidden=true);
// score
const S=D.score,N=D.daily.length,won=D.daily.filter(d=>d.model<d.market).length;
$('v0').textContent=S.days?pct(S.model_right/S.days):'–';$('v1').textContent=S.days?pct(S.market_right/S.days):'–';$('v3').textContent=S.picks?usd(S.profit10):'–';
const soon=()=>'First results '+day(ago(D.start,-1),{weekday:'long'});
// every day: g = more right than wrong, r = more wrong, w = exactly half, wait = not graded yet, none = no picks
const DAYS=D.days.map(d=>{const b=d.bets.map(b=>{if(b.won!=null||!T.length||d.date!==T[0].date)return b;const t=T.find(t=>t.city===b.city);return{...b,live:t&&t.live&&t.pick?t.pick.now:null}}),G=b.filter(x=>x.won!=null),W=G.filter(x=>x.won).length,L=b.filter(x=>x.won==null&&x.live!=null);
return{...d,bets:b,n:G.length,w:W,p:G.reduce((a,x)=>a+x.profit,0),live:L,k:!b.length?'none':G.length<b.length?'wait':W===G.length?'p':W*2>G.length?'g':W*2<G.length?'r':'w'}}),
lastDay=DAYS.length?DAYS[DAYS.length-1].date:D.start,ago=(d,n)=>{const x=new Date(d+'T12:00Z');x.setUTCDate(x.getUTCDate()-n);return x.toISOString().slice(0,10)};
let SPAN='week';
const endOf=n=>{const e=ago(D.start,1-n);return e>lastDay?e:lastDay};
function record(){const n=SPAN==='week'?7:SPAN==='month'?30:Math.max(30,Math.ceil(DAYS.length/30)*30),from=ago(endOf(n),n-1),R=DAYS.filter(d=>d.date>=from),g=R.reduce((a,d)=>a+d.n,0),w=R.reduce((a,d)=>a+d.w,0),p=R.reduce((a,d)=>a+d.p,0);
$('span').querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',b.dataset.k===SPAN));
$('rv').className='v '+(g?w*2>g?'good':w*2<g?'bad':'':'');$('rv').textContent=g?pct(w/g):soon();
const pend=T.length&&DAYS.find(d=>d.k==='wait'&&d.date<T[0].date&&!d.n),fm=pend?Math.max(...pend.bets.map(b=>{const t=T.find(x=>x.city===b.city);return t&&t.close?Date.parse(t.close)-(Date.parse(T[0].date)-Date.parse(pend.date))+43e4*60:0})):0,fmt=fm>0?`<small class="fmk">Final marks around ${new Date(Math.ceil(fm/9e5)*9e5).toLocaleTimeString('en-US',{timeZone:'America/New_York',hour:'numeric',minute:'2-digit'})} EST</small>`:'';
$('rc').innerHTML=(g?`${w} <span class="lc">of</span> ${g} right`:'Kalshi posts official results the morning after.')+fmt;
$('days').className='d-'+SPAN;
// a flawless day: every pick won. Celebrate the newest one, once per device
{const F=DAYS.filter(d=>d.k==='p'),last=[...DAYS].reverse().find(d=>d.k!=='wait'&&d.k!=='none'),el=$('flaw');if(el&&last&&last.k==='p'&&Date.now()-Date.parse(last.date+'T12:00:00Z')<60*36e5){el.hidden=false;el.innerHTML=`<span class="fx" aria-hidden="true">${Array.from({length:14},(_,i)=>`<i style="--a:${i*360/14}deg;--d:${(i%3)*.08}s"></i>`).join('')}</span><b>★ Flawless day</b><span>${day(last.date,{weekday:'long'})}: all picks won</span>`;el.onclick=()=>openPg('record');let seen=null;try{seen=localStorage.getItem('hcflaw')}catch(e){}if(seen!==last.date){el.classList.add('go');try{localStorage.setItem('hcflaw',last.date)}catch(e){}}}}

{let st=0;for(const d of [...DAYS].reverse()){if(d.k==='wait'||d.k==='none')continue;if(d.k!=='p')break;st++}if(st>=2)$('rc').insertAdjacentHTML('beforeend',`<span class="stk">★ ${st}-day flawless streak</span>`)}
{const nF=DAYS.filter(d=>d.k==='p').length;if(nF)$('rc').insertAdjacentHTML('beforeend',`<span class="flc">★ ${nF} flawless day${nF>1?'s':''} so far</span>`)}
// the newest day is on the right; when a new one arrives, the oldest drops off the week but stays in month and all time
$('days').innerHTML=Array.from({length:n},(_,i)=>{const d=ago(endOf(n),n-1-i),x=DAYS.find(y=>y.date===d),lab=x?x.bets.length?x.n?`${x.w} of ${x.n}`:'going':'no picks':'';return`<button class="k-${x?x.k:'off'}" ${x&&x.bets.length?`data-d="${d}"`:'disabled'} aria-label="${day(d,{weekday:'long',month:'long',day:'numeric'})}${lab?': '+lab:''}">${SPAN==='week'?`<i></i><b>${day(d,{weekday:'narrow'})}</b><small>${x&&x.n?`${x.w}/${x.n}`:x&&x.bets.length?x.live.length?(T.length&&d<T[0].date?'ended':'live'):'next':''}</small>`:SPAN==='month'?`<i>${+d.slice(8)}</i>`:'<i></i>'}</button>`}).join('')}
$('span').onclick=e=>{const b=e.target.closest('button');if(b){SPAN=b.dataset.k;record()}};
$('days').onclick=e=>{const b=e.target.closest('[data-d]'),x=b&&document.querySelector(`#dlist [data-day="${b.dataset.d}"]`);if(x){x.open=true;x.scrollIntoView({behavior:calm?'auto':'smooth',block:'nearest'})}};
record();$('since').textContent=`Record starts ${day(D.start,{month:'long',day:'numeric'})}, our first day of Picks Of The Day.`;
$('allt').innerHTML=S.picks?`<b>${pct(S.wins/S.picks)}</b> right, ${S.wins} <span class="lc">of</span> ${S.picks}`:soon();
$('dlist').innerHTML=DAYS.slice().reverse().map((d,n)=>{const ahead=d.live.filter(b=>b.live>=.5).length,past=T.length&&d.date<T[0].date,v=!d.bets.length?'No picks':d.k==='wait'?d.n?`${d.w} <span class="lc">of</span> ${d.n} so far`:d.live.length?past?`${ahead} <span class="lc">of</span> ${d.live.length} likely won`:d.live.length<d.bets.length?`${ahead} <span class="lc">of</span> ${d.live.length} winning<small class="wt">${d.bets.length-d.live.length} not started yet</small>`:`${ahead} <span class="lc">of</span> ${d.live.length} winning now`:'Not started':`${d.w} <span class="lc">of</span> ${d.n} right`,st=b=>b.won==null?b.live==null?['#8b939d','Waiting']:b.live>=.7?['#4fe08d',pct(Math.min(.99,b.live))+' now']:b.live>=.5?['#ff8a35',pct(b.live)+' now']:['#ff5a48',pct(Math.max(.01,b.live))+' now']:b.won?['#4fe08d','✓ Won']:['#ff5a48','✕ Lost'];
window.dayG=(b,w)=>{const H=b.hrs,S=[['nws','Weather Service','#f6cd56'],['nbm','Blend of Models','#6fc3ff'],['lamp','Aviation model','#c9a2ff'],['yr','Yr (Norway)','#84e3ab'],['actual','Real','#ffffff']].filter(x=>H[x[0]]&&H[x[0]].some(v=>v!=null));if(!S.length)return'';
 const n=(b.range.match(/-?\d+/g)||[]).map(Number),band=/below/.test(b.range)?[-99,n[0]-.5]:/above/.test(b.range)?[n[0]+.5,199]:[n[0]-.5,n[n.length-1]+.5],all=S.flatMap(x=>H[x[0]]).filter(v=>v!=null).concat(band.filter(v=>v>-99&&v<199)),lo=Math.floor(Math.min(...all)/5)*5,hi=Math.ceil((Math.max(...all)+.5)/5)*5,h=210,X=i=>30+i/23*(w-40),Y=v=>10+(hi-Math.max(lo,Math.min(hi,v)))/(hi-lo)*(h-36),ck=i=>`${(i%12)||12}${i<12?'a':'p'}`;
 let g=`<rect x="30" width="${w-40}" y="${Y(band[1])}" height="${Math.max(2,Y(band[0])-Y(band[1]))}" fill="${b.side==='YES'?'#4fe08d':'#ff5a48'}" fill-opacity=".14"/>`;
 for(let v=lo;v<=hi;v+=5)g+=`<line x1="30" x2="${w-10}" y1="${Y(v)}" y2="${Y(v)}" stroke="#fff" stroke-opacity=".1"/><text x="0" y="${Y(v)+4}" fill="#aab1ba" font-size="12">${v}°</text>`;
 for(const i of[0,6,12,18,23])g+=`<text x="${X(i)}" y="${h-4}" fill="#aab1ba" font-size="12" text-anchor="${i?i===23?'end':'middle':'start'}">${ck(i)}</text>`;
 for(const[k,,c]of S){const p=H[k].map((v,i)=>v==null?null:[X(i).toFixed(1),Y(v).toFixed(1)]).filter(Boolean);g+=`<polyline points="${p.join(' ')}" fill="none" stroke="${c}" stroke-width="${k==='actual'?3.5:2}" stroke-opacity="${k==='actual'?1:.8}" stroke-linejoin="round" stroke-linecap="round"/>`}
 const R=H.actual||[],seen=R.map((v,i)=>v==null?-1:i).filter(i=>i>=0),top=seen.length?Math.max(...seen.map(i=>R[i])):null;
 if(top!=null){const ti=R.indexOf(top),li=seen[seen.length-1];if(b.won==null&&li<23&&li!==ti)g+=`<circle cx="${X(li)}" cy="${Y(R[li])}" r="8" fill="#4fe08d" fill-opacity=".25"/><circle cx="${X(li)}" cy="${Y(R[li])}" r="4.5" fill="#4fe08d" stroke="#0b0d10" stroke-width="1.5"/>`;
  g+=`<path transform="translate(${X(ti).toFixed(1)} ${Y(top).toFixed(1)}) scale(.36)" d="M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z" fill="#ffd34d" stroke="#0b0d10" stroke-width="4"/>`}
 window.DGS=window.DGS||{};DGS[b.city+b.range]={S,H,X,Y,h,ck,top};
 return`<div class="dg" data-k="${esc(b.city+b.range)}"><p class="dgt">Touch the graph to see each hour</p><svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(b.city)} temperatures through the day">${g}<g class="cur"></g></svg><div class="dgk">${S.map(([k,nm,c])=>`<span style="--c:${c}" data-s="${k}">${nm}<b></b></span>`).join('')}<span class="bnd" style="--c:${b.side==='YES'?'#4fe08d':'#ff5a48'}">${b.side==='YES'?'Our row':'Row we bet against'}</span></div>${top!=null?`<p><span class="dgs">★</span> Highest: <b>${Math.round(top)}°</b>${b.won==null?' so far':''}</p>`:''}</div>`};
window.dgAt=(el,i)=>{const G=DGS[el.dataset.k];if(!G)return;const cur=el.querySelector('.cur');if(i==null){cur.innerHTML='';el.querySelectorAll('.dgk b').forEach(x=>x.textContent='');el.querySelector('.dgt').textContent='Touch the graph to see each hour';return}
 let g=`<line x1="${G.X(i)}" x2="${G.X(i)}" y1="6" y2="${G.h-22}" stroke="#fff" stroke-opacity=".55" stroke-width="1.5"/>`;
 for(const[k,,c]of G.S){const v=G.H[k][i];if(v!=null)g+=`<circle cx="${G.X(i)}" cy="${G.Y(v)}" r="${k==='actual'?5:3.5}" fill="${c}" stroke="#0b0d10" stroke-width="1.5"/>`;const t=el.querySelector(`[data-s="${k}"] b`);if(t)t.textContent=v==null?'':` ${Math.round(v)}°`}
 cur.innerHTML=g;el.querySelector('.dgt').textContent=`${(i%12)||12}:00 ${i<12?'AM':'PM'}`};
{const at=e=>{const sv=e.target.closest&&e.target.closest('.dg svg');if(!sv)return;const r=sv.getBoundingClientRect(),w=+sv.getAttribute('width'),x=(e.clientX-r.left)*w/r.width;dgAt(sv.parentNode,Math.max(0,Math.min(23,Math.round((x-30)/(w-40)*23))))};
 $('dlist').onpointerdown=at;$('dlist').onpointermove=at;$('dlist').onpointerout=e=>{const sv=e.target.closest&&e.target.closest('.dg svg');if(sv&&e.pointerType==='mouse'&&!sv.contains(e.relatedTarget))dgAt(sv.parentNode,null)}}
$('dlist').onclick=e=>{const r=e.target.closest('.r5.tap');if(!r)return;const nx=r.nextElementSibling;if(nx&&nx.classList.contains('dg')){nx.remove();r.setAttribute('aria-expanded','false');return}const d=DAYS.find(x=>x.date===r.dataset.d),b=d&&d.bets.find(x=>x.city===r.dataset.c);if(!b)return;r.insertAdjacentHTML('afterend','<div class="dg"></div>');const box=r.nextElementSibling;box.outerHTML=dayG(b,Math.max(260,Math.min(box.offsetWidth,($('dlist').clientWidth||box.offsetWidth))-32));r.setAttribute('aria-expanded','true')};
$('dlist').onkeydown=e=>{if((e.key==='Enter'||e.key===' ')&&e.target.matches('.r5.tap')){e.preventDefault();e.target.click()}};
return`<details class="c dd2 k-${d.k}" data-day="${d.date}"${d.bets.length?'':' data-e'}><summary><i></i><strong>${day(d.date,{weekday:'short'})}<small>${day(d.date,{month:'short',day:'numeric'})}</small></strong><span>${v}</span></summary>${d.bets.slice().sort((a,b)=>(b.won==null?b.live||0:+b.won)-(a.won==null?a.live||0:+a.won)).map(b=>{const[c0,w]=st(b);return`<div class="r5${b.hrs?' tap':''}" style="--c:${c0}"${b.hrs?` data-d="${d.date}" data-c="${esc(b.city)}" role="button" tabindex="0" aria-expanded="false"`:''}><strong>${esc(b.city)}</strong><span>${b.side==='YES'?'Yes':'No'} on ${esc(b.range)}</span><b>${w}</b></div>`}).join('')}</details>`}).join('');
$('tiers').innerHTML=S.picks?'<h2 style="margin-bottom:10px">By risk when we picked it</h2>'+['Good bet','Some risk','Risky','Too risky'].map((t,k)=>`<div class="tier" style="--c:${RC[k]}"><span>${t}</span><i><u style="width:${D.tiers[k][1]?D.tiers[k][0]/D.tiers[k][1]*100:0}%"></u></i><span>${D.tiers[k][1]?`${D.tiers[k][0]} <span class="lc">of</span> ${D.tiers[k][1]}`:'none'}</span></div>`).join(''):'';
// hourly bets
function hbets(t){const b=D.bets[t.city],e=$('hb');e.hidden=!b;if(b)e.innerHTML=`Hourly bettors expect <b>${Math.round(b.temp)}°</b> at ${(b.hour%12)||12} ${b.hour<12?'AM':'PM'}.<small>${b.used?"They've been sharper than us here, so they help set today's number.":b.days<b.need?`We're checking them against real temperatures first: day ${Math.max(1,b.days)} of ${b.need}.`:"They haven't clearly beaten our own forecast here, so we don't use them yet."}</small>`}
// the crowd
{const say=p=>p.side==='YES'?'Yes':'No',two=x=>x>=.995?'99%+':x<.01?'<1%':Math.round(x*100)+'%',
// what a $10 bet should earn on average if our chance is right
gain=p=>p.now*(10+win(paid(p)))-10,waitAt=p=>{for(let k=98;k>=1;k--)if(p.now*(10+win(k/100))-10>0)return k;return 0},done=t=>shut(t)||t.over||t.pick.now>=.97||t.pick.now<=.03,
L=T.map((t,i)=>({t,i,p:t.pick})).filter(x=>x.p).map(x=>({...x,g:gain(x.p),x:done(x.t)}));
BEST=off()?null:bestOf();QS=off()?'':qsig();
// the purple best-price pick always goes first, then the rest by chance to win
L.sort((a,b)=>(b.t===BEST)-(a.t===BEST)||qual(b.t)-qual(a.t)||b.p.now-a.p.now);
const col=o=>off()?'#8b939d':pickTone(o.t),mood2=o=>o.x?o.p.now>=.5?'Looks like a win':'Looks like a loss':o.t.live?o.p.now>=.7?'Winning so far':o.p.now>=.5?'Could go either way':'Losing so far':'';
window.pickCol=t=>col(L.find(o=>o.t===t));
$('p3a').hidden=L.length<2;
window.popRows=()=>$('popl').innerHTML=L.map(o=>`<button class="tx" data-i="${o.i}" style="--c:${col(o)}">${o.t===BEST?RIB:''}<u>${Math.round(hi(o.t))}°</u><div><strong><s class="rk1">#${L.indexOf(o)+1}</s>${esc(o.t.city)}</strong><span><b class="yn">${say(o.p)}</b><span style="white-space:nowrap">${esc(o.p.range)}</span></span></div><em>${two(o.p.now)}<small>${mood2(o)||(o.g>0&&o.p.now>=.7?`$10 gets back ${cash(10+win(paid(o.p)))}`:`${c(paid(o.p))} <b class="bp">${o.p.now>=.7?'Skip for now':'Too close'}</b>`)}</small></em></button>`).join('');popRows();
$('popl').onclick=e=>{const b=e.target.closest('button');if(b){show(+b.dataset.i);openPg('city')}};
const card3=o=>{const{t,p}=o,good=!o.x&&!off()&&o.g>0&&p.now>=.7,go=`href="${esc(link(t))}" target="_blank" rel="noopener"`;
return`<article class="pc3${t===BEST?' hot':''}" data-i="${o.i}" data-c="${col(o)}" style="--c:${col(o)}">${t===BEST?RIB:''}<div class="q3"><button class="pn"><span><s class="rk1">#${L.indexOf(o)+1}</s>${esc(t.city)}</span><strong class="do">${good?'Bet':'We say'} <i>${say(p)}</i> on ${esc(p.range)}</strong></button><span class="nowt" data-now="${t.stn}"><span class="lv1"><i></i>Live<b>${t.temp==null?'–':Math.round(t.temp)+'°'}</b></span>${t.bettors==null?'':`<small>Kalshi ${deg(t.bettors)}</small>`}</span></div>
${qual(t)&&!off()?`<p class="ribx">${(x=>x&&x.since?`<b>Spotted ${window.hcSince(x.since)}</b> · `:'')((window.SPOTS||{})[t.city]||(window.SPOT&&window.SPOT.city===t.city?window.SPOT:null))}Prices move fast, so it won't last long. <a href="https://ntfy.sh/highcaller-best-x8k2v" target="_blank" rel="noopener">Get alerts</a></p>`:''}<div class="an"><div><small>We predict</small><b>${deg(hi(t))}</b><small>Last night ${deg(t.first)}</small></div><div><small>Chance to win</small><b>${two(p.now)}</b><small>${mood2(o)||`Costs ${c(paid(p))}`}</small></div></div>
${o.x||off()?`<div class="finr">${o.x?fin(t):''}${off()&&!shut(t)?'<p class="ti">Betting closed for today. New picks at 8 PM Eastern.</p>':''}</div>`:good?`<div><a class="bet1" ${go}>Try ${say(p)} at ${c(paid(p))} on Kalshi ↗<small>$10 gets back ${cash(10+win(paid(p)))}</small></a><p class="ti">Find the row <b>${esc(p.range)}</b> and tap <b>${say(p)}</b>.</p></div>`:`<div>${p.now>=.7?`<p class="otl"><b class="otk">On track</b>${waitAt(p)?`Wait for ${waitAt(p)}¢ or less`:'Price too high to bet'}</p>`:''}<a class="bet1 no" ${go}>See it on Kalshi<small>${c(paid(p))}${p.now>=.7?'<b class="bp">Skip for now</b>':p.now>=.5?'<b class="bp">Too close</b>':''}</small></a><p class="ti">${p.now>=.7?`Likely to win, but at ${c(paid(p))} it costs too much to be worth it.`:p.now>=.5?'The price is fine, but it could easily go either way.':'We wouldn\'t buy this one now.'}</p></div>`}</article>`};
$('p3').innerHTML=L.map(card3).join('')||`<div class="none"><strong>${off()?'Done for today':'No picks yet'}</strong><span>Predictions release at 8 PM Eastern.</span></div>`;
window.reCard=()=>{const was=QS;BEST=off()?null:bestOf();QS=off()?'':qsig();L.sort((a,b)=>(b.t===BEST)-(a.t===BEST)||qual(b.t)-qual(a.t)||b.p.now-a.p.now);[...$('p3').querySelectorAll('.pc3')].forEach(el=>{const o=L.find(x=>x.i===+el.dataset.i);if(!o)return;o.g=gain(o.p);o.x=done(o.t);const w=document.createElement('div');w.innerHTML=card3(o);const n=w.firstElementChild;el.className=n.className;el.dataset.c=n.dataset.c;el.style.cssText=n.style.cssText;const open=[...el.querySelectorAll('.inf[aria-expanded=true]')].length;el.innerHTML=n.innerHTML;if(open){const b=el.querySelector('.inf');if(b)b.click()}});if(QS!==was){const R3=$('p3');L.forEach(o=>{const el=R3.querySelector(`.pc3[data-i="${o.i}"]`);if(el)R3.appendChild(el)});cs.splice(0,cs.length,...R3.querySelectorAll('.pc3'));R3.scrollLeft=0;popRows();window.reMarks&&reMarks()}};
// the Bets list and the map pins were drawn once at load: keep their purple and Best Price label in step with live prices
window.reMarks=()=>{try{document.querySelectorAll('#tb [data-i]').forEach(e=>{const t=T[+e.dataset.i];if(!t)return;e.style.setProperty('--c',off()?'#8b939d':pickTone(t));const r=e.querySelector('.rib');if(t===BEST&&!r)e.insertAdjacentHTML('afterbegin',RIB);else if(t!==BEST&&r)r.remove()});const tb=$('tb');[...tb.children].sort((x,y)=>{const f=e=>{const t=T[+e.dataset.i],l=t.live;return t===BEST?9:qual(t)?8:l&&l.pick!=null?l.pick:-1};return f(y)-f(x)}).forEach((e,i)=>{tb.append(e);const k=e.querySelector('.rk1');if(k)k.textContent='#'+(i+1)});document.querySelectorAll('#map .pin').forEach(e=>{const t=T[+e.dataset.i];if(t)e.style.setProperty('--c',hue(t))})}catch(e){}};
const R=$('p3'),cs=[...R.children];let stops=1;const dots=()=>{const fit=cs.length?Math.max(1,Math.round((R.clientWidth+12)/(cs[0].offsetWidth+12))):1;stops=Math.max(1,cs.length-fit+1);$('swp').hidden=stops<2;$('dots').innerHTML=stops>1?Array.from({length:stops},(_,k)=>`<button aria-label="Show picks from ${k+1}"></button>`).join(''):''};dots();addEventListener('resize',()=>{dots();on3=-1;at()});const at=()=>{let k=0,m=1e9;cs.forEach((e,i)=>{const z=Math.abs(e.offsetLeft-R.offsetLeft-R.scrollLeft);if(z<m){m=z;k=i}});if(R.scrollLeft+R.clientWidth>=R.scrollWidth-4&&R.scrollWidth>R.clientWidth+4)k=stops-1;k=Math.min(k,stops-1);[...$('dots').children].forEach((e,i)=>e.setAttribute('aria-current',i===k));if(k!==on3&&cs[k]){on3=k;if(!stack.length)paint(cs[k].dataset.c||'#7b848e')}};let on3=-1;window.homeSky=()=>{if(cs[on3])paint(cs[on3].dataset.c||'#7b848e')};at();let was0=off();setInterval(()=>{market();if(off()!==was0)location.reload()},6e4);R.addEventListener('scroll',at,{passive:true});R.addEventListener('scroll',()=>{if(R.scrollLeft>20)$('swp').classList.add('gone')},{passive:true});if(!sessionStorage.hcnudge&&innerWidth<=700&&stops>1){sessionStorage.hcnudge=1;setTimeout(()=>{R.classList.add('nudge');setTimeout(()=>R.classList.remove('nudge'),2400)},900)}$('dots').onclick=e=>{const k=[...$('dots').children].indexOf(e.target.closest('button'));if(k>=0)R.scrollTo({left:cs[k].offsetLeft-R.offsetLeft,behavior:calm?'auto':'smooth'})};
R.onclick=e=>{if(e.target.closest('a,.inf'))return;const b=e.target.closest('.pc3');if(b){show(+b.dataset.i);openPg('city')}}}$('popl').onclick=e=>{const b=e.target.closest('button');if(b){show(+b.dataset.i);openPg('city')}};
if(!S.picks)$('full').hidden=true;
$('std').innerHTML='<p style="margin-top:16px">Wins, losses and the hourly tracking are in your report on GitHub, in the file my_report.md.</p>';
{const B=D.board2.sort((a,b)=>a.off-b.off),N2={ours:'High Caller',nws:'Weather Service',nbm:'Blend of Models',lamp:'Aviation model',yr:'Yr (Norway)'};$('lb').hidden=!Object.keys(D.hours).length;$('lrn').textContent='It checks real temperatures against every forecast, every hour.';const m=Math.max(...B.map(b=>b.off),.1);$('lbr').nextElementSibling.hidden=!B.length;$('lbr').innerHTML=B.map(b=>`<div class="lb2"><span>${N2[b.source]}</span><div><i style="width:${b.off/m*100}%"></i></div><span>${b.off.toFixed(1)}° off<br><small class="dim">${Math.abs(b.lean)<.3?'no lean':`runs ${Math.abs(b.lean).toFixed(1)}° ${b.lean<0?'cold':'warm'}`}</small></span></div>`).join('')}
function line(){const s=$('line'),w=s.clientWidth,h=170;if(w<80)return;let a=0;const v=[0,...D.daily.map(d=>a+=d.profit10)],n=Math.max(30,v.length-1),lo=Math.min(-1,...v),hi=Math.max(1,...v),X=i=>i/n*(w-58),Y=k=>10+(hi-k)/(hi-lo)*(h-20),pt=v.map((k,i)=>`${X(i).toFixed(1)},${Y(k).toFixed(1)}`),e=v.length-1;
 s.innerHTML=`<defs><linearGradient id="f" x1="0" y1="0" x2="0" y2="1"><stop stop-color="var(--t)" stop-opacity=".4"/><stop offset="1" stop-color="var(--t)" stop-opacity="0"/></linearGradient></defs><line x1="0" x2="${w}" y1="${Y(0)}" y2="${Y(0)}" stroke="#fff" stroke-opacity=".28" stroke-dasharray="3 6"/>`+(e?`<path d="M0,${h}L${pt.join('L')}L${X(e)},${h}Z" fill="url(#f)"/><polyline points="${pt.join(' ')}" fill="none" stroke="var(--t)" stroke-width="3" stroke-linejoin="round" stroke-linecap="round"/><circle cx="${X(e)}" cy="${Y(v[e])}" r="6" fill="#fff"/><text x="${X(e)+13}" y="${Y(v[e])+5}" fill="#fff" font-size="15" font-weight="650">${usd(v[e])}</text>`:`<circle cx="6" cy="${Y(0)}" r="6" fill="#fff"/><text x="20" y="${Y(0)-12}" fill="#fff" font-size="15" font-weight="650">$0.00</text>`)}
new ResizeObserver(line).observe($('line'));
// picks
const n=T.filter(t=>t.pick).length;{const n=T.filter(x=>x.pick).length;$('ph').textContent=n?`${n} pick${n===1?'':'s'} for ${day(T[0].date,{weekday:'long'})}`:'No picks yet'}
$('tb').innerHTML=$('popl').innerHTML;
const SC=x=>x>=.7?0:x>=.5?1:2,SN=['Looking Good','Toss-Up','In Trouble'],SH=['#4fe08d','#ff8a35','#ff4b3a'],score3=(v,names=SN)=>{const n=[0,1,2].map(k=>v.filter(x=>x===k).length);return`<div class="sbar">${n.map((m,k)=>m?`<i style="--c:${SH[k]};--n:${m}"></i>`:'').join('')}</div><div class="sleg">${n.map((m,k)=>m?`<span style="--c:${SH[k]}"><b>${m}</b>${names[k]}${k===1&&m>1?'s':''}</span>`:'').join('')}</div>`};
{const L=T.filter(x=>x.pick&&x.live&&x.live.pick!=null);if(L.length){$('sb').innerHTML=score3(L.map(x=>SC(x.live.pick)));$('ph').textContent=`${L.filter(x=>SC(x.live.pick)===0).length} of ${L.length} winning`;$('ph').nextElementSibling.textContent='Updates all day.';
 L.forEach(x=>{const e=$('tb').querySelector(`[data-i="${T.indexOf(x)}"]`),k=SC(x.live.pick);e.style.setProperty('--c',off()?'#8b939d':pickTone(x));e.querySelector('em').innerHTML=`${mood(x.live.pick)}<small>${Math.round(x.live.so_far)}° so far, ${Math.max(1,Math.min(99,Math.round(x.live.pick*100)))}%</small>`});[...$('tb').children].sort((a,b)=>{const B=off()?null:bestOf(),g=e=>{const t=T[+e.dataset.i],l=t.live;return t===B?9:l&&l.pick!=null?l.pick:-1};return g(b)-g(a)}).forEach(e=>$('tb').append(e))}}
{const A=T.filter(x=>x.safe),R=D.safe,lst=(h,n,v)=>v.length?`<p class="lvl">${h}<small>${n}</small></p><div class="txs">${v.sort((a,b)=>a.safe.cost<b.safe.cost?1:-1).map(x=>{const f=x.safe,l=x.live&&x.live.safe,k=l==null?0:SC(l);return`<a class="tx" href="${esc(link(x))}" target="_blank" rel="noopener" style="--c:${SH[k]}"><u>${Math.round(hi(x))}°</u><div><strong>${esc(x.city)}</strong><span><b class="yn">${f.side==='YES'?'Yes':'No'}</b><span style="white-space:nowrap">${esc(f.range)}</span></span></div><em>${l==null?`We say ${pct(f.side==='YES'?f.model:1-f.model)}`:mood(l)}<small>Wins ${cash(win(f.cost))} ↗</small></em></a>`}).join('')}</div>`:'';
$('safe').hidden=!T.length;$('up').hidden=!D.news.length;$('news').innerHTML=D.news.slice(0,me?2:1).map((n,i)=>`<div class="nw"><time>${esc(n.at)} update</time><span><b>${esc(n.title)}.</b> ${esc(n.short)}.</span>${me?`<pre>${esc(n.post)}</pre><button data-n="${i}">Copy this post</button>`:''}</div>`).join('');$('news').onclick=e=>{const b=e.target.closest('button');if(b)navigator.clipboard.writeText(D.news[+b.dataset.n].post).then(()=>b.textContent='Copied',()=>b.textContent='Press and hold the text to copy')};const NOW=D.sure.map(s=>{const i=T.findIndex(x=>x.city===s.city);return`<a class="tx" href="${esc(link(T[i]))}" target="_blank" rel="noopener" style="--c:#4fe08d"><u>${Math.round(hi(T[i]))}°</u><div><strong>${esc(s.city)}</strong><span><b class="yn">${s.side==='YES'?'Yes':'No'}</b><span style="white-space:nowrap">${esc(s.range)}</span></span></div><em>${Math.min(99,Math.round(s.now*100))}% chance<small>Wins ${cash(win(s.cost))} ↗</small></em></a>`}).join('');
{const n=A.length+D.sure.length;$('sfn').textContent=n;$('safe').classList.toggle('zero',!n);$('sf2').classList.toggle('zero',!n)}$('sfr').textContent=A.length||NOW?`Tap one to open it on Kalshi. They usually win but pay little, and one loss can erase many wins. Amounts are for a $10 bet.${R.n?` Record so far: ${R.wins} of ${R.n} right.`:''}`:'No safer picks right now. A safer pick only appears when we give a bet at least an 85% chance and Kalshi still prices it low enough to pay after fees. Right now prices have caught up with our odds. We check every update, but some days none qualify. Safer picks do not count toward our record.';
$('sfl').innerHTML=(NOW?`<p class="lvl">Safest right now<small>Not part of our record.</small></p><div class="txs">${NOW}</div>`:'')+lst('Safe picks','Picked last night. Usually win.',A.filter(x=>!x.safe.mini))+lst('Mini safe picks','Picked last night. One loss can erase 10 or more wins.',A.filter(x=>x.safe.mini));
}
$('sfl2').innerHTML=$('sfl').innerHTML;$('sfr2').textContent=$('sfr').textContent;
{const B=T.filter(x=>x.pick),L=B.filter(x=>x.live&&x.live.pick!=null);$('b1').textContent=B.length?`${B.length} pick${B.length>1?'s':''} today`:'No picks yet';if(T.length&&!T[0].live&&B.length)$('b1').textContent=`${B.length} pick${B.length>1?'s':''} for ${day(T[0].date,{weekday:'short'})}`;$('b1s').innerHTML=L.length?score3(L.map(x=>SC(x.live.pick))):B.length?'See what we picked':'They come out after 8 PM Eastern'}
{const s=T.filter(x=>!x.pick).map(x=>x.city);$('sk').hidden=true}
$('tb').onclick=e=>{const r=e.target.closest('.tx');if(r){show(+r.dataset.i);openPg('city')}};
$('skip').textContent=D.skipped.length?'Missing tonight: '+D.skipped.map(s=>s[0]).join(', ')+'.':'';
if(D.board.length)$('board').innerHTML=`<h2>By city</h2><table><tr><th>City</th><th>Us</th><th>Market</th><th>Calls right</th><th class="r">Profit</th></tr>${D.board.map(b=>`<tr><td><strong>${esc(b.city)}</strong></td><td>${pct(b.model_right/b.days)} <small class="dim wide">${b.model_right}/${b.days}</small></td><td>${pct(b.market_right/b.days)}</td><td>${b.wins}/${b.picks}</td><td class="r ${b.profit<0?'n':'y'}">${usd(b.profit10)}</td></tr>`).join('')}</table>`;else $('board').remove();
if(D.recent.length)$('recent').innerHTML=`<h2>Latest results</h2><table><tr><th>Day</th><th>City</th><th>Call</th><th class="r">Result</th></tr>${D.recent.slice(0,20).map(r=>`<tr><td class="dim">${day(r.date,{month:'short',day:'numeric'})}</td><td>${esc(r.city)}</td><td>${r.pick==='YES'?'':'Not '}${esc(r.range)}</td><td class="r ${r.profit>0?'y':'n'}">${usd(r.profit10)}</td></tr>`).join('')}</table>`;else $('recent').remove();
function stamp(){const at=new Date(D.made),f=x=>x.toLocaleTimeString('en-US',{hour:'numeric',minute:'2-digit'}),nx=new Date(Math.ceil((+at+12e5)/18e5)*18e5),old=Date.now()-at>864e5?at.toLocaleDateString('en-US',{weekday:'short'})+' ':'';$('st').innerHTML=`<span>Last updated <b>${old}${f(at)}</b></span><span>Next forecast update <b>${+nx+12e4>Date.now()?f(nx):'any minute now'}</b></span><span class="lvn"><i></i>Prices and live temps update every minute</span>`;$('ft').textContent=`Updated ${f(at)}.`}

// gold frame around the map: the line breaks for the HC on top and a star below
function frame(){const M=document.querySelector('#p-map .mapc'),W=M.offsetWidth,H=M.offsetHeight;if(W<80||M.dataset.f===W+'x'+H)return;M.dataset.f=W+'x'+H;const o=M.querySelector('.fr');if(o)o.remove();
const r=parseFloat(getComputedStyle(M).borderTopLeftRadius)||28,w=W<500?40:44,lh=w*88/128,g=15;
M.insertAdjacentHTML('beforeend',`<svg class="fr" aria-hidden="true" width="${W}" height="${H}" viewBox="0 0 ${W} ${H}"><defs><linearGradient id="frg" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="${W}" y2="${H}">${[0,1,2,3,4].map(k=>`<stop offset="${k/4}" stop-color="#ffb21f">${matchMedia('(prefers-reduced-motion: reduce)').matches?'':`<animate attributeName="stop-color" values="#ffe27a;#ffb21f;#ff7a3c;#ffb21f;#ffe27a" dur="24s" begin="${-k*1.7}s" repeatCount="indefinite"/>`}</stop>`).join('')}</linearGradient><mask id="frm" maskUnits="userSpaceOnUse" x="-9" y="-9" width="${W+18}" height="${H+18}"><rect x="-9" y="-9" width="${W+18}" height="${H+18}" fill="#fff"/><rect x="${W/2-w/2-g}" y="-9" width="${w+2*g}" height="24" fill="#000"/><rect x="${W/2-17}" y="${H-12}" width="34" height="24" fill="#000"/></mask><mask id="frc" maskUnits="userSpaceOnUse" x="0" y="0" width="170" height="100"><rect width="170" height="100" fill="#fff"/><path transform="translate(97.5 0) scale(.849 1) translate(-99 0)" d="M99 27Q101.89 46.09 116 50Q101.89 53.91 99 73Q96.11 53.91 82 50Q96.11 46.09 99 27z" fill="#000"/><path d="M105 50L170 -32.11V132.11z" fill="#000"/></mask></defs>
<g class="frb"><rect x=".75" y=".75" width="${W-1.5}" height="${H-1.5}" rx="${r}" fill="none" stroke="url(#frg)" stroke-width="1.5" stroke-opacity=".34" mask="url(#frm)"/><g class="frk"><g transform="translate(${W/2-w/2} ${.75-lh/2}) scale(${w/128}) translate(-6 -6)"><path d="M6 10H29V38H47V10H70V90H47V61H29V90H6z"/><g transform="translate(60 0) scale(1.178 1) translate(-60 0)"><g mask="url(#frc)"><path d="M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z"/></g></g></g><path transform="translate(${W/2} ${H-.75}) scale(.28)" d="M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z"/></g></g><g class="frh"><rect x=".75" y=".75" width="${W-1.5}" height="${H-1.5}" rx="${r}" fill="none" class="frl" stroke-width="1.5" stroke-opacity=".7" mask="url(#frm)"/><g class="frs"><g transform="translate(${W/2-w/2} ${.75-lh/2}) scale(${w/128}) translate(-6 -6)"><path d="M6 10H29V38H47V10H70V90H47V61H29V90H6z"/><g transform="translate(60 0) scale(1.178 1) translate(-60 0)"><g mask="url(#frc)"><path d="M128.00 50.00L127.98 51.48L127.92 52.96L127.81 54.44L127.67 55.91L127.48 57.38L127.26 58.84L126.99 60.28L126.68 61.71L126.34 63.13L125.95 64.54L125.52 65.92L125.06 67.29L124.56 68.63L124.02 69.95L123.44 71.25L122.83 72.52L122.19 73.77L121.51 74.98L120.79 76.17L120.05 77.32L119.27 78.44L118.46 79.52L117.62 80.57L116.75 81.58L115.85 82.56L114.93 83.49L113.98 84.38L113.01 85.23L112.02 86.04L111.00 86.81L109.96 87.53L108.90 88.20L107.83 88.83L106.74 89.41L105.63 89.94L104.51 90.42L103.37 90.85L102.23 91.24L101.07 91.57L99.90 91.85L98.73 92.09L97.55 92.27L96.37 92.40L95.19 92.47L94.00 92.50L92.81 92.47L91.63 92.40L90.45 92.27L89.27 92.09L88.10 91.85L86.93 91.57L85.77 91.24L84.63 90.85L83.49 90.42L82.37 89.94L81.26 89.41L80.17 88.83L79.10 88.20L78.04 87.53L77.00 86.81L75.98 86.04L74.99 85.23L74.02 84.38L73.07 83.49L72.15 82.56L71.25 81.58L70.38 80.57L69.54 79.52L68.73 78.44L67.95 77.32L67.21 76.17L66.49 74.98L65.81 73.77L65.17 72.52L64.56 71.25L63.98 69.95L63.44 68.63L62.94 67.29L62.48 65.92L62.05 64.54L61.66 63.13L61.32 61.71L61.01 60.28L60.74 58.84L60.52 57.38L60.33 55.91L60.19 54.44L60.08 52.96L60.02 51.48L60.00 50.00L60.02 48.52L60.08 47.04L60.19 45.56L60.33 44.09L60.52 42.62L60.74 41.16L61.01 39.72L61.32 38.29L61.66 36.87L62.05 35.46L62.48 34.08L62.94 32.71L63.44 31.37L63.98 30.05L64.56 28.75L65.17 27.48L65.81 26.23L66.49 25.02L67.21 23.83L67.95 22.68L68.73 21.56L69.54 20.48L70.38 19.43L71.25 18.42L72.15 17.44L73.07 16.51L74.02 15.62L74.99 14.77L75.98 13.96L77.00 13.19L78.04 12.47L79.10 11.80L80.17 11.17L81.26 10.59L82.37 10.06L83.49 9.58L84.63 9.15L85.77 8.76L86.93 8.43L88.10 8.15L89.27 7.91L90.45 7.73L91.63 7.60L92.81 7.53L94.00 7.50L95.19 7.53L96.37 7.60L97.55 7.73L98.73 7.91L99.90 8.15L101.07 8.43L102.23 8.76L103.37 9.15L104.51 9.58L105.63 10.06L106.74 10.59L107.83 11.17L108.90 11.80L109.96 12.47L111.00 13.19L112.02 13.96L113.01 14.77L113.98 15.62L114.93 16.51L115.85 17.44L116.75 18.42L117.62 19.43L118.46 20.48L119.27 21.56L120.05 22.68L120.79 23.83L121.51 25.02L122.19 26.23L122.83 27.48L123.44 28.75L124.02 30.05L124.56 31.37L125.06 32.71L125.52 34.08L125.95 35.46L126.34 36.87L126.68 38.29L126.99 39.72L127.26 41.16L127.48 42.62L127.67 44.09L127.81 45.56L127.92 47.04L127.98 48.52L128.00 50.00z"/></g></g></g><path transform="translate(${W/2} ${H-.75}) scale(.28)" d="M0 -30Q5 -5 30 0Q5 5 0 30Q-5 5 -30 0Q-5 -5 0 -30z"/></g></g></svg>`)}
new ResizeObserver(frame).observe(document.querySelector('#p-map .mapc'));
{const M=document.querySelector('#p-map .mapc');M.addEventListener('pointermove',e=>{if(e.pointerType!=='mouse')return;const h=e.target.closest&&e.target.closest('.hit [data-c]');if(h)M.style.setProperty('--fh',h.dataset.c);M.classList.toggle('hov',!!h)});M.addEventListener('pointerleave',e=>{if(e.pointerType==='mouse')M.classList.remove('hov')});if(matchMedia('(hover: none)').matches){let k=0;const hueOf=c=>{if(/^hsl/.test(c))return parseFloat(c.slice(4));const n=parseInt(c.slice(1),16),r=(n>>16&255)/255,g=(n>>8&255)/255,b=(n&255)/255,mx=Math.max(r,g,b),mn=Math.min(r,g,b),d=mx-mn;if(!d)return -1;const h=mx===r?((g-b)/d)%6:mx===g?(b-r)/d+2:(r-g)/d+4;return(h*60+360)%360},
 cat=c=>{if(c==='#4f7fb5'||c==='#76818e')return null;const h=hueOf(c);return h<0?null:h>=250&&h<=300?'#a974ff':h>=60&&h<=170?'#4fe08d':h>=14&&h<60?'#ff8a35':h<14||h>330?'#ff5a48':null},
 tick=()=>{const C=[...new Set(T.filter(t=>t.pick).map(hue).concat([...M.querySelectorAll('.hit [data-c]')].map(e=>e.dataset.c)).map(cat).filter(Boolean))].sort((x,y)=>['#a974ff','#4fe08d','#ff8a35','#ff5a48'].indexOf(x)-['#a974ff','#4fe08d','#ff8a35','#ff5a48'].indexOf(y));if(!C.length){M.classList.remove('hov');return}M.style.setProperty('--fh',C[k++%C.length]);M.classList.add('hov')};setTimeout(tick,300);setInterval(tick,4500)}}
if(T.length){const A=T.slice().sort((a,b)=>hi(a)-hi(b)),lo=A[0],top=A[A.length-1],sp=Math.max(1,hi(top)-hi(lo)),B=k=>document.querySelector(`.bx [data-pg=${k}]`),dn=DAYS.reduce((a,d)=>a+d.n,0),dw=DAYS.reduce((a,d)=>a+d.w,0);
B('city').innerHTML=`<div class="tl"><h4>All ${T.length} Cities<em>Coldest To Hottest ›</em></h4><div class="hc"><p><span>${esc(lo.city)}<b>${Math.round(hi(lo))}°</b></span><span>${esc(top.city)}<b>${Math.round(hi(top))}°</b></span></p><div class="rg">${A.map(t=>`<i style="left:${2+96*(hi(t)-hi(lo))/sp}%"></i>`).join('')}</div></div></div>`;
B('record').innerHTML=`<div class="tl"><h4>Our Record${DAYS.some(d=>d.k==='p')?`<span class="flc2">★ ${DAYS.filter(d=>d.k==='p').length}</span>`:''}<em>${dn?`${dw} Of ${dn} Right`:soon()} ›</em></h4><div class="w7">${Array.from({length:7},(_,i)=>{const d=ago(endOf(7),6-i),x=DAYS.find(y=>y.date===d);return`<span class="k-${x?x.k:'off'}"><i></i>${day(d,{weekday:'narrow'})}</span>`}).join('')}</div></div>`}
stamp();setInterval(stamp,3e4);addEventListener('hashchange',()=>location.reload());if(me)$('fd').textContent='Day '+Math.max(1,Math.floor((new Date()-new Date(D.start+'T00:00'))/864e5)+1)+' · ';if(!me){$('lb').hidden=true;}
let ours=false;const PG=id=>$('p-'+id),big=matchMedia('(min-width:901px)');
function draw(next,anim){const old=stack;stack=next.filter(PG);const top=stack[stack.length-1],gone=old[old.length-1];
 document.querySelectorAll('.pg').forEach(p=>{const k=stack.indexOf(p.id.slice(2));p.getAnimations({subtree:true}).forEach(a=>a.id==='pg'&&a.cancel());p.firstElementChild.style.transform='';p.hidden=k<0;p.style.zIndex=30+k;p.inert=k!==stack.length-1;p.classList.toggle('under',k>=0&&k<stack.length-1)});
 $('home').parentElement.inert=!!stack.length;document.documentElement.classList.toggle('lock',!!stack.length);
 const slide=big.matches?[{transform:'translateY(18px)',opacity:0},{transform:'none',opacity:1}]:[{transform:'translateX(100%)'},{transform:'none'}],o={duration:big.matches?180:280,easing:'cubic-bezier(.2,.8,.2,1)',id:'pg'};
 if(stack.length>old.length){const p=PG(top);p.querySelector('.bd').scrollTop=0;if(anim&&!calm)p.firstElementChild.animate(slide,o);p.firstElementChild.focus({preventScroll:true})}
 else if(gone&&gone!==top){if(anim&&!calm){const p=PG(gone),s=p.firstElementChild;p.hidden=false;p.style.zIndex=60;const a=s.animate([{transform:anim===true?'none':`translateX(${anim}px)`,opacity:1},slide[0]],{...o,duration:220});a.onfinish=a.oncancel=()=>{if(stack.indexOf(gone)<0)p.hidden=true}}const f=from[old.length-1];if(f&&f.isConnected)f.focus({preventScroll:true})}
 document.querySelectorAll('[data-tab]').forEach(b=>b.setAttribute('aria-current',b.dataset.tab===(stack[0]||'home')?'page':'false'));
 if(top==='city'&&T.length){first=true;show(cur)}if(!top&&window.homeSky)homeSky();market();if(top==='map')fit()}
const from=[];
let later=null,tick=0;const jump=(s,anim)=>{if(ours){later=[s,anim];return}history.pushState({s,p:stack},'');draw(s,anim)};
function openPg(id){if(stack[stack.length-1]===id)return;const k=stack.indexOf(id);from[stack.length]=document.activeElement;jump(k>=0?stack.slice(0,k+1):[...stack,id],true)}
function back(dx){if(ours)return;const t=stack.slice(0,-1),h=history.state;if(h&&JSON.stringify(h.p)===JSON.stringify(t)){ours=dx||true;clearTimeout(tick);tick=setTimeout(()=>{ours=false;later=null},700);history.back()}else jump(t,dx||true)}
addEventListener('popstate',e=>{const a=ours;ours=false;clearTimeout(tick);draw(e.state&&e.state.s||[],a);if(later){const[s,n]=later;later=null;if(JSON.stringify(s)!==JSON.stringify(stack))jump(s,n)}});
let tapped=-1e4;const goTab=id=>{const s=id==='home'?[]:[id];if(ours||JSON.stringify(s)!==JSON.stringify(stack))jump(s,false);else if(!s.length)scrollTo({top:0,behavior:calm?'auto':'smooth'})};
// a touch right after a swipe doesn't always become a click, so the bottom bar listens to the touch itself
{let d=null;const B=document.querySelector('.tabbar');B.addEventListener('pointerdown',e=>{const b=e.target.closest('[data-tab]');d=b&&e.pointerType==='touch'?{b,x:e.clientX,y:e.clientY}:null});B.addEventListener('pointerup',e=>{if(d&&Math.hypot(e.clientX-d.x,e.clientY-d.y)<14){tapped=e.timeStamp;goTab(d.b.dataset.tab)}d=null})}
document.addEventListener('click',e=>{const b=e.target.closest('[data-pg]');if(b)return openPg(b.dataset.pg);const g=e.target.closest('[data-tab]');if(g){if(e.timeStamp-tapped>600)goTab(g.dataset.tab);return}if(e.target.closest('.bk')||e.target.classList.contains('pg'))back()});
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&stack.length)back()});
document.querySelectorAll('.pg').forEach(p=>{const s=p.firstElementChild;let d=null,ate=false;
 p.addEventListener('pointerdown',e=>{ate=false;if(big.matches||!e.isPrimary||e.pointerType==='mouse')return;const edge=e.clientX<28;if(!edge&&e.target.closest('#panel,#strip,#hc,.two,.dg svg'))return;if(edge)e.stopPropagation();d={x:e.clientX,y:e.clientY,t:e.timeStamp,id:e.pointerId,on:false}},true);
 p.addEventListener('pointermove',e=>{if(!d||e.pointerId!==d.id)return;const dx=e.clientX-d.x,dy=e.clientY-d.y;if(!d.on){if(Math.abs(dy)>10&&Math.abs(dy)>dx||dx<-10){d=null;return}if(dx<10)return;d.on=true;s.setPointerCapture(d.id)}s.style.transform=`translateX(${Math.max(0,dx)}px)`});
 const end=e=>{if(!d||e.pointerId!==d.id)return;const g=d,dx=Math.max(0,e.clientX-g.x);d=null;if(!g.on)return;ate=true;setTimeout(()=>ate=false,60);if(e.type==='pointerup'&&(dx>110||dx>36&&dx/(e.timeStamp-g.t)>.5))back(dx);else{s.style.transform='';if(!calm)s.animate([{transform:`translateX(${dx}px)`},{transform:'none'}],{duration:200,easing:'ease-out',id:'pg'})}};
 p.addEventListener('pointerup',end);p.addEventListener('pointercancel',end);p.addEventListener('click',e=>{if(ate){e.preventDefault();e.stopPropagation();ate=false}},true)});
document.addEventListener('click',e=>{const d=$('safe');if(!d.contains(e.target))d.removeAttribute('open')});
draw(history.state&&history.state.s||[],false);
}</script></body></html>
'''


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as err:
        sys.exit(f"Couldn't finish the scan: {err}")
