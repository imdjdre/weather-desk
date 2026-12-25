#!/usr/bin/env python3
"""Kalshi prices for the site, every minute.

Writes live.json to the "live" branch so the page can show prices as they move,
instead of waiting for the half-hourly update. Runs for a few hours, then stops.
"""
import json, os, random, subprocess, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import discord_post  # noqa: E402
from weather_desk import CITIES  # noqa: E402

API = "https://api.elections.kalshi.com/trade-api/v2"
SITE = "https://imdjdre.github.io/weather-desk/"
ALERTS = "https://ntfy.sh/highcaller-best-x8k2v"   # phones subscribed to this topic get a push for each new best price
FEE = 0.07
EVERY = 60                       # seconds between price checks
RUN_FOR = 3600                   # then the next run starts, so new code and new private links are picked up within the hour
AGAIN = 0.03                     # the same bet only pings people twice in a day if it got this much cheaper
STALE = 100 * 60                 # the site updates every half hour; past this, something is stuck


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
        return [t for t in data["today"] if t.get("pick") and t.get("event")], datetime.fromisoformat(data["made"])
    except Exception:
        return None, None


def best_now(picks, got):
    """The site's top purple pick: the likely winner that pays the most."""
    found = best_all(picks, got)
    return found[0] if found else None


def best_all(picks, got):
    """Every pick the site shows in purple, worked out with the newest prices: likely winners (70%+) whose price still pays. Best first."""
    found = []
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
        if worth > 0:
            found.append((worth, dict(city=t["city"], side=p["side"], range=p["range"], cost=round(cost, 2), now=round(now, 3), event=t["event"].upper())))
    return [b for _, b in sorted(found, key=lambda x: -x[0])]


def key_of(b):
    return f"{b['event']}|{b['side']}|{b['range']}"


def push(title, msg):
    """A notification to the owner's phone."""
    req = urllib.request.Request(ALERTS, data=msg.encode("utf-8"), method="POST", headers={"Title": title, "Tags": "star", "Click": SITE})
    try:
        urllib.request.urlopen(req, timeout=15)
    except Exception:
        pass


def updates():
    """Slipping and losing picks go to their own Pro channel, so pro-alerts only holds buy alerts. Until that link is saved, they post quietly in pro-alerts."""
    return os.environ.get("DISCORD_TEST") or os.environ.get("DISCORD_UPDATES") or os.environ.get("DISCORD_ALERTS")


def channel():
    return os.environ.get("DISCORD_TEST") or os.environ.get("DISCORD_ALERTS")


def alert(spot, told, cards, ping=True):
    """Tell people about a new best price, once per bet unless it gets clearly cheaper. Members hear it in Discord;
    until that private link is saved, it goes to the owner's phone as before.
    cards: the Discord message of each bet, so one that went gray turns purple again if the bet is back on top, like on the site."""
    key = key_of(spot)
    if key in told and spot["cost"] > told[key] - AGAIN + 1e-9:
        if channel():
            try:                                       # nobody gets pinged twice for the same bet
                spot["message"] = cards[key] = discord_post.post_alert(channel(), spot, ping=False, edit=cards.get(key))
            except Exception as problem:
                print(f"Couldn't bring the alert back: {type(problem).__name__}", flush=True)
        return
    told[key] = spot["cost"]
    if channel():
        for wait in (3, 10, 0):
            try:
                spot["message"] = cards[key] = discord_post.post_alert(channel(), spot, ping=ping)   # only the top one pings
                return
            except Exception as problem:              # never print the link: it is private
                print(f"Couldn't post the alert: {type(problem).__name__}", flush=True)
                time.sleep(wait)
        push("High Caller: a Discord alert failed", "A best price came up but Discord didn't take it. Check the DISCORD_ALERTS link.")
        return
    if not ping:
        return
    word = "Yes" if spot["side"] == "YES" else "No"
    push("New best price on High Caller", f"{spot['city']}: {word} on {spot['range']} at {round(spot['cost'] * 100)}c. Prices move, so it won't last long.")


def finish(spot):
    """Turn a past alert gray so nobody chases a price that has gone."""
    if spot and spot.get("message") and channel():
        try:
            discord_post.end_alert(channel(), spot, datetime.now(timezone.utc).astimezone(discord_post.ZoneInfo("America/New_York")))
        except Exception as problem:
            print(f"Couldn't mark the alert gone: {type(problem).__name__}", flush=True)


STARTER_ODDS, STARTER_SURE = 0.5, 15     # each new purple has a 1 in 2 chance to be Starter's; from 3 PM ET the next one is taken for sure


def starter_channel():
    return os.environ.get("DISCORD_TEST") or os.environ.get("DISCORD_STARTER")   # nothing posts until this link is saved


def starter_pick(spot, starter):
    """Starter's one purple a day, picked at random from the purples as they come. Never touches Pro: any error stays here."""
    try:
        url, now = starter_channel(), datetime.now(timezone.utc).astimezone(discord_post.ZoneInfo("America/New_York"))
        if not url or starter.get("day") == now.date().isoformat():
            return
        if now.hour < STARTER_SURE and random.random() >= STARTER_ODDS:
            return
        card = dict(spot, message=None)
        card["message"] = discord_post.post_alert(url, card, ping=True, starter=True)
        starter.clear()
        starter.update(day=now.date().isoformat(), key=key_of(spot), card=card)
    except Exception as problem:
        print(f"Couldn't post Starter's alert: {type(problem).__name__}", flush=True)


def starter_end(spot, starter):
    """Turn Starter's card gray, with its ended time, when the same deal ends for Pro."""
    try:
        card = starter.get("card")
        if not card or starter.get("key") != key_of(spot) or starter.get("ended") or not card.get("message") or not starter_channel():
            return
        starter["ended"] = True
        card.update(cost=spot["cost"], now=spot["now"])
        discord_post.end_alert(starter_channel(), card, datetime.now(timezone.utc).astimezone(discord_post.ZoneInfo("America/New_York")), starter=True)
    except Exception as problem:
        print(f"Couldn't mark Starter's alert gone: {type(problem).__name__}", flush=True)


def slipping(picks, got, seen):
    """Official picks that were likely winners (70% or better) and just stopped being one. Each is told once a day, and once more if it starts losing."""
    out = []
    for t in picks:
        p, m = t["pick"], got.get(t["event"].upper()) or {}
        row = next((r for r in t["rows"] if r["range"] == p["range"]), None)
        quotes = [m.get(r["range"]) for r in t["rows"]]
        if row is None or row.get("now") is None or not all(quotes) or any(q[2] != "active" for q in quotes):
            continue                                              # no chance to show, or the day is already decided
        now = row["now"] if p["side"] == "YES" else 1 - row["now"]
        key = f"{t['event'].upper()}|{p['side']}|{p['range']}"
        was, level = seen.get(key) or [None, 0]                   # level: 0 fine, 1 told it's slipping, 2 told it's losing
        if now >= 0.7:
            seen[key] = [round(now, 3), level]
            continue
        reached = 2 if now < 0.5 else 1
        if was is not None and reached > level:
            q = m[p["range"]]
            cost = q[1] if p["side"] == "YES" else (None if q[0] is None else round(1 - q[0], 4))
            out.append(dict(city=t["city"], side=p["side"], range=p["range"], was=was, now=round(now, 3), cost=cost,
                            at=datetime.now(timezone.utc).isoformat(timespec="seconds")))
            seen[key] = [was, reached]
    return out


def call_picks(now):
    """Start the update that puts tonight's picks out at 8 PM Eastern. It gets ready and waits for 8 by itself.

    The half-hourly updates drift, so left alone they can reach 8 PM up to half an hour late. True once it's been started.
    """
    if not "19:46" <= f"{now:%H:%M}" < "19:54":
        return False
    try:
        subprocess.run(["gh", "workflow", "run", "nightly.yml", "--ref", "main"], check=True, timeout=30)
        print("Started the 8 PM picks update", flush=True)
        return True
    except Exception as problem:                   # tried again a minute later
        print(f"Couldn't start the 8 PM picks update: {type(problem).__name__}", flush=True)
        return False


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "live-out")
    out.mkdir(exist_ok=True)
    stop, last = time.time() + RUN_FOR, None
    picks, picked_at, spot, last_spot, made, spots = None, 0, None, None, None, {}
    told, warned, seen, cards, last_cards, last_spots = {}, {}, {}, {}, {}, {}
    starter, last_starter = {}, None
    try:                                   # carry on from the last run so "spotted" times and alerts don't restart
        before = json.loads((out / "live.json").read_text())
        spot, told, warned = before.get("best"), before.get("told") or {}, before.get("warned") or {}
        seen, cards = before.get("seen") or {}, before.get("cards") or {}
        starter = before.get("starter") or {}
        spots = before.get("spots") or ({key_of(spot): spot} if spot and spot.get("event") else {})
        for s_ in spots.values():
            if channel() and not s_.get("message"):     # the site shows this one but Discord doesn't: catch up once, quietly
                alert(s_, told, cards, ping=False)
            elif channel() and s_.get("drawn") != 2:     # redraw a card sent before the color box worked, quietly, once
                try:
                    discord_post.post_alert(channel(), s_, ping=False, edit=s_["message"])
                    s_["drawn"] = 2
                except Exception as problem:
                    print(f"Couldn't redraw the alert: {type(problem).__name__}", flush=True)
    except Exception:
        pass
    if channel():
        discord_post.unbox(["DISCORD_UPDATES" if os.environ.get("DISCORD_UPDATES") else "DISCORD_ALERTS"])
    try:                                   # cards someone deleted by mistake: send each once more, gray, quietly
        for a in json.loads((Path(__file__).resolve().parent / "discord_resend.json").read_text()):
            done = "resent3:" + key_of(a) + str(a.get("message", ""))
            if channel() and not warned.get(done) and not (warned.get("resent2:" + key_of(a)) and not a.get("message")):
                discord_post.resend_gone(channel(), a, edit=a.get("message"))   # with a message id: fix that post in place
                warned[done] = True
    except OSError:
        pass
    except Exception as problem:
        print(f"Couldn't resend a card: {type(problem).__name__}", flush=True)
    if starter_channel():                  # check the freebie link works without posting anything: a webhook answers a plain read
        try:
            req = urllib.request.Request(starter_channel(), headers={"User-Agent": "HighCaller/1.0"})
            with urllib.request.urlopen(req, timeout=20) as reply:
                warned["starter_link"] = "ok" if json.load(reply).get("channel_id") else "odd"
        except Exception as problem:
            warned["starter_link"] = f"broken ({type(problem).__name__})"
    else:
        warned["starter_link"] = "not saved"
    no_prices, called = 0, False
    while time.time() < stop:
        began = time.time()
        called = called or call_picks(datetime.now(discord_post.ZoneInfo("America/New_York")))
        with ThreadPoolExecutor(4) as pool:
            got = {e: m for e, m in pool.map(one, events()) if m}
        if time.time() - picked_at > 300:
            fresh, when = site_picks()
            picks, made, picked_at = fresh if fresh is not None else picks, when or made, time.time()
            today = {e for e in events()}
            told = {k: v for k, v in told.items() if k.split("|")[0] in today}
            seen = {k: v for k, v in seen.items() if k.split("|")[0] in today}
            cards = {k: v for k, v in cards.items() if k.split("|")[0] in today}
            for s in slipping(picks or [], got, seen) if got and updates() else []:
                try:
                    discord_post.post_slip(updates(), s, role=os.environ.get("DISCORD_UPDATES_ROLE"))   # members who opted in get a ping
                except Exception as problem:
                    print(f"Couldn't post a slipping alert: {type(problem).__name__}", flush=True)
        no_prices = 0 if got else no_prices + 1
        troubles = {"prices": no_prices >= 10, "site": bool(made) and (datetime.now(timezone.utc) - made).total_seconds() > STALE}
        for name, bad in troubles.items():            # one message when it breaks, one when it's back
            if bad and not warned.get(name):
                push("High Caller needs a look", "Kalshi prices haven't come through for 10 minutes, so alerts are paused." if name == "prices"
                     else "The site hasn't updated in over 90 minutes. Picks and results may be late.")
            elif not bad and warned.get(name):
                push("High Caller is back", "Prices are coming through again." if name == "prices" else "The site is updating again.")
            warned[name] = bad
        if got and picks is not None:
            found = best_all(picks, got)             # every purple pick gets its own card; a card turns gray when its price is gone
            keys = [key_of(b) for b in found]
            for k in [k for k in spots if k not in keys]:
                gone = spots.pop(k)
                finish(gone)
                starter_end(gone, starter)
            for i, b in enumerate(found):
                k = key_of(b)
                if k in spots:
                    spots[k].update(cost=b["cost"], now=b["now"], event=b["event"])
                else:
                    spots[k] = dict(b, since=datetime.now(timezone.utc).isoformat(timespec="seconds"), drawn=2)
                    alert(spots[k], told, cards, ping=i == 0)
                    starter_pick(spots[k], starter)              # after Pro's alert, so Pro is never held up
            spot = spots[keys[0]] if keys else None
        if got and (got != last or (spot or {}).get("city") != (last_spot or {}).get("city") or cards != last_cards or sorted(spots) != sorted(last_spots) or json.dumps(starter, sort_keys=True) != last_starter):
            last_spot = dict(spot) if spot else None          # only save when a price moved, so browsers can reuse what they have
            last, last_cards, last_spots, last_starter = got, dict(cards), dict(spots), json.dumps(starter, sort_keys=True)
            (out / "live.json").write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "best": spot, "spots": spots, "told": told, "warned": warned, "seen": seen, "cards": cards, "starter": starter, "m": got}, separators=(",", ":")))
            subprocess.run(["git", "-C", str(out), "add", "live.json"], check=True)
            subprocess.run(["git", "-C", str(out), "commit", "-q", "--amend", "--allow-empty", "-m", "Live prices"], check=True)
            subprocess.run(["git", "-C", str(out), "push", "-q", "-f", "origin", "HEAD:live"], check=False)
        time.sleep(max(5, EVERY - (time.time() - began)))


if __name__ == "__main__":
    main()
