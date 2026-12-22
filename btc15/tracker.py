#!/usr/bin/env python3
"""Hidden test: would picks on Kalshi's 15-minute Bitcoin market make money?

Paper only. It never signs in to Kalshi and has no way to place a bet.
Each minute it writes down the real price and our own chance (data/minutes.csv).
When a rule fires it writes down a $10 pretend bet at the price on offer a moment
later (data/picks.csv), then grades it with Kalshi's own result.
"""
import csv, json, math, subprocess, sys, time, urllib.error, urllib.request
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

KALSHI = "https://api.elections.kalshi.com/trade-api/v2"
COINBASE = "https://api.exchange.coinbase.com/products/BTC-USD"
SERIES = "KXBTC15M"
FEE = 0.07                       # Kalshi's taker fee: 0.07 x contracts x price x (1 - price)
STAKE = 10
WINDOW = 900
RUN_FOR = 5.6 * 3600             # GitHub stops a job at 6 hours; the next one in line carries on
EDGE = 0.03                      # "value": our chance beats the price by 3 cents after the fee
SURE = (0.97, 0.995)             # "sure": the leader once it costs this much
LEADER_MINUTE = 10               # "leader": whoever is ahead at minute 10. The plain comparison
RULES = {"value": "Value (our chance beats the price)",
         "sure": "Near-sure leader (97¢+)",
         "leader": "Whoever leads at minute 10"}

DATA = Path(__file__).resolve().parent / "data"
PICKS, MINUTES, REPORT = DATA / "picks.csv", DATA / "minutes.csv", DATA / "report.md"
PICK_COLS = ["ticker", "close", "rule", "minute", "side", "seen", "price", "size", "chance", "contracts", "fee", "result", "profit"]
MINUTE_COLS = ["ticker", "minute", "btc", "target", "yes_bid", "yes_ask", "chance"]


# ---- the sums ----

def fee(price, n=1):
    return math.ceil(FEE * n * price * (1 - price) * 1e4 - 1e-9) / 1e4       # rounded up to a hundredth of a cent


def yes_chance(spot, target, per_second, left):
    """Chance the last minute's average ends at or above the target. Averaging that minute is worth 40 seconds less movement."""
    z = math.log(spot / target) / (per_second * math.sqrt(max(left - 40, 1)))
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def rules_now(minute, bid, ask, chance):
    """Which rules would bet this minute: {rule: side}."""
    if not 0 < bid < ask < 1:
        return {}
    out = {}
    cost = {"YES": ask, "NO": 1 - bid}
    leader = "YES" if bid + ask >= 1 else "NO"
    if chance is not None:
        edge = {s: (chance if s == "YES" else 1 - chance) - c - FEE * c * (1 - c) for s, c in cost.items()}
        best = max(edge, key=edge.get)
        if edge[best] > EDGE:
            out["value"] = best
    if SURE[0] <= cost[leader] <= SURE[1]:
        out["sure"] = leader
    if minute == LEADER_MINUTE:
        out["leader"] = leader
    return out


def profit(price, n, won):
    return round(n * ((1 if won else 0) - price) - fee(price, n), 4)


# ---- the outside world ----

def get(url, tries=4):
    for attempt in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "weather-desk/1.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            if attempt == tries - 1:
                raise
            time.sleep(0.5 + attempt)


def open_market(close):
    """The market that ends at this time, with its live prices."""
    for m in get(f"{KALSHI}/markets?series_ticker={SERIES}&status=open&limit=20")["markets"]:
        if datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")).timestamp() == close:
            return m
    return None


def quote(m):
    return float(m["yes_bid_dollars"] or 0), float(m["yes_ask_dollars"] or 0)


def movement(now):
    """How much Bitcoin has moved per second over the last 30 minutes."""
    rows = sorted(c for c in get(f"{COINBASE}/candles?granularity=60") if c[0] + 60 <= now)[-31:]
    if len(rows) < 31 or rows[-1][0] < now - 300:
        raise ValueError("Coinbase's recent minutes are missing")
    steps = [math.log(b[4] / a[4]) for a, b in zip(rows, rows[1:])]
    return max(math.sqrt(sum(s * s for s in steps) / len(steps) / 60), 1e-7)


# ---- the record ----

def read(path):
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def write(path, cols, rows):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, cols, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def add(path, cols, row):
    new = not path.exists()
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, cols, lineterminator="\n")
        if new:
            w.writeheader()
        w.writerow(row)


def grade():
    """Fill in Kalshi's own result for every finished pick that doesn't have one yet."""
    rows = read(PICKS)
    waiting = {r["ticker"] for r in rows if not r["result"] and int(r["close"]) + 20 < time.time()}
    for ticker in waiting:
        result = get(f"{KALSHI}/markets/{ticker}")["market"].get("result")
        if result not in ("yes", "no"):
            continue
        for r in rows:
            if r["ticker"] == ticker and not r["result"]:
                r["result"] = result.upper()
                r["profit"] = profit(float(r["price"]), int(r["contracts"]), r["side"] == r["result"])
    if waiting:
        write(PICKS, PICK_COLS, rows)


def report():
    rows = [r for r in read(PICKS) if r["result"]]
    seen = {r["ticker"] for r in read(MINUTES)}
    out = ["# Bitcoin 15-minute test", "",
           f"Pretend $10 bets only. No real money. {len(seen)} markets watched, updated {datetime.now(timezone.utc):%b %d %H:%M} UTC.", "",
           "| Rule | Bets | Won | Needed to win | Profit after fees | Could just be luck? |", "|---|---|---|---|---|---|"]
    for rule, name in RULES.items():
        got = [r for r in rows if r["rule"] == rule]
        if not got:
            out.append(f"| {name} | 0 | | | | No bets yet |")
            continue
        n = len(got)
        gains = [float(r["profit"]) for r in got]
        total, mean = sum(gains), sum(gains) / n
        won = sum(r["side"] == r["result"] for r in got) / n
        need = sum(float(r["price"]) + float(r["fee"]) / int(r["contracts"]) for r in got) / n
        swing = 1.96 * math.sqrt(sum((g - mean) ** 2 for g in gains) / max(n - 1, 1) * n)
        luck = "Yes, too few bets" if n < 200 else "Yes" if abs(total) <= swing else "Probably not"
        out.append(f"| {name} | {n} | {won:.1%} | {need:.1%} | {'-' if total < 0 else '+'}${abs(total):.2f} (luck alone: ±${swing:.0f}) | {luck} |")
    REPORT.write_text("\n".join(out) + "\n")


def save(tries=1):
    """Send the record to this test's own branch. Never main."""
    report()
    git = ["git", "-C", str(DATA)]
    subprocess.run(git + ["add", "."], check=False)
    if subprocess.run(git + ["diff", "--cached", "--quiet"]).returncode:
        subprocess.run(git + ["commit", "-q", "-m", "Bitcoin test record"], check=False)
    for _ in range(tries):
        pulled = subprocess.run(git + ["pull", "-q", "--rebase"], timeout=60).returncode
        if pulled:
            subprocess.run(git + ["rebase", "--abort"], check=False)
        elif subprocess.run(git + ["push", "-q"], timeout=60).returncode == 0:
            return
        time.sleep(3)
    print("Couldn't save the record this time; it goes with the next save", flush=True)


# ---- the clock ----

def minute_mark(close, minute, spot, gap, per_second, done):
    m = open_market(close)
    if not m or m.get("floor_strike") is None:
        print(f"minute {minute}: no market or target yet", flush=True)
        return gap
    target, (bid, ask) = float(m["floor_strike"]), quote(m)
    if gap["ours"] and gap["shift"] is None:
        gap["shift"] = target - gap["ours"]            # Kalshi's index and Coinbase sit a few dollars apart
    chance = None
    if spot and per_second and gap["shift"] is not None:
        chance = yes_chance(spot + gap["shift"], target, per_second, close - time.time())
    add(MINUTES, MINUTE_COLS, dict(ticker=m["ticker"], minute=minute, btc=spot, target=target, yes_bid=bid, yes_ask=ask,
                                   chance="" if chance is None else round(chance, 4)))
    fired = {r: s for r, s in rules_now(minute, bid, ask, chance).items() if (m["ticker"], r) not in done}
    if not fired:
        return gap
    time.sleep(1)                                      # a real bet isn't instant: pay whatever is on offer a moment later
    m = open_market(close)
    if not m:
        return gap
    bid2, ask2 = quote(m)
    for rule, side in fired.items():
        price = round(ask2 if side == "YES" else 1 - bid2, 4)
        if not 0 < price < 1:
            continue
        n = int(STAKE / (price + FEE * price * (1 - price)))
        size = float(m.get("yes_ask_size_fp" if side == "YES" else "yes_bid_size_fp") or 0)
        done.add((m["ticker"], rule))
        add(PICKS, PICK_COLS, dict(ticker=m["ticker"], close=close, rule=rule, minute=minute, side=side,
                                   seen=round(ask if side == "YES" else 1 - bid, 4), price=price, size=size,
                                   chance="" if chance is None else round(chance if side == "YES" else 1 - chance, 4),
                                   contracts=n, fee=fee(price, n), result="", profit=""))
        print(f"{m['ticker']} minute {minute}: {rule} {side} at {price}", flush=True)
    return gap


def main():
    DATA.mkdir(exist_ok=True)
    stop = time.time() + float(sys.argv[1] if len(sys.argv) > 1 else RUN_FOR)
    ticks, handled, saved = deque(maxlen=120), None, 0      # 0: save soon after starting, so a broken start shows early
    done = {(r["ticker"], r["rule"]) for r in read(PICKS)}
    gap, per_second, measured, window = {"ours": None, "shift": None}, None, 0, None
    while True:
        now = time.time()
        opened = int(now // WINDOW) * WINDOW
        minute = int((now - opened) // 60)
        if opened != window:                           # a new market: compare Kalshi's target with Coinbase over the same minute
            before = [p for t, p in ticks if opened - 60 <= t < opened]
            window, gap = opened, {"ours": sum(before) / len(before) if len(before) >= 20 else None, "shift": None}
        try:
            ticks.append((now, float(get(f"{COINBASE}/ticker", 1)["price"])))
        except Exception as problem:
            print(f"Coinbase: {type(problem).__name__}", flush=True)
        mark = (opened, minute)
        if mark != handled and 1 <= minute <= 13 and now - opened - minute * 60 < 15:
            handled = mark
            fresh = ticks[-1][1] if ticks and time.time() - ticks[-1][0] < 6 else None
            try:
                per_second, measured = movement(now), now
            except Exception as problem:
                if now - measured > 600:               # it's a 30-minute average, so the last one still holds for a few minutes
                    per_second = None
                print(f"Coinbase minutes: {type(problem).__name__}: {problem}", flush=True)
            try:
                gap = minute_mark(opened + WINDOW, minute, fresh, gap, per_second, done)
                if minute == 2:
                    grade()
                    if now - saved > 3300:
                        save()
                        saved = now
            except Exception as problem:
                print(f"minute {minute}: {type(problem).__name__}: {problem}", flush=True)
        if now >= stop and (minute == 13 or len(sys.argv) > 1):    # hand over late in a market, so the next job catches the next one
            break
        time.sleep(max(0.1, 2 - (time.time() - now)))
    try:
        grade()
    except Exception as problem:
        print(f"grading waits for the next run: {type(problem).__name__}", flush=True)
    save(tries=5)


if __name__ == "__main__":
    main()
