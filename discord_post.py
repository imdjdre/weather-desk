#!/usr/bin/env python3
"""Posts High Caller's cards to Discord: the night's picks, one free toss-up, the final results, and best-price alerts.

Runs after weather_desk.py and reads weather_log.csv. Each card is sent once (see discord_state.json).
Results wait until every pick of that day is graded.

The private links come from GitHub secrets, never from this file:
  DISCORD_PICKS, DISCORD_TOSSUP, DISCORD_RESULTS   one link per channel
  DISCORD_ALERTS                                   best-price alerts, sent by live_prices.py the minute one appears
  DISCORD_TEST                                     if set, everything goes here instead
Try it without sending anything:  python3 discord_post.py --dry
"""
import base64, csv, html, json, os, re, shutil, subprocess, sys, tempfile, urllib.request, uuid
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
ART, STATE = HERE / "discord", HERE / "discord_state.json"
RECORD_FROM = date(2026, 12, 18)
INVITE = "discord.gg/R3kMxfEZNG"
NOTE = "Not financial advice. You can lose money. 18+"
# background, light text, banner, banner middle, logo, name
LOOK = dict(p=("#a974ff", "#c9a6ff", "#5b2bc4", "#7c3cf0", "purple", "Flawless Day"), g=("#3fe07f", "#92efae", "#12693a", "#1b9152", "green", "Good Day"),
            w=("#c9d1d6", "#f3f6f7", "#3a4047", "#59616a", "white", "Half Right"), r=("#ff5a48", "#ff9a8c", "#8f1f16", "#c23526", "red", "Bad Day"),
            t=("#4da3ff", "#9fcbff", "#174a9c", "#2566cc", "blue", "Toss-Up"))          # blue is only for the toss-up, so people know it isn't an official pick


def kind(won, total):
    return "p" if won == total else "g" if won * 2 > total else "w" if won * 2 == total else "r"


def market(ticker_or_event):
    """The Kalshi page for a city's day, from a market ticker (KXHIGHNY-26DEC20-B44.5) or its event (KXHIGHNY-26DEC20)."""
    parts = ticker_or_event.upper().split("-")
    event = "-".join(parts[:2])
    return f"https://kalshi.com/markets/{parts[0].lower()}/high/{event.lower()}"


def pick_lines(picks):
    """One line per pick for the message itself: what to buy, the Kalshi price and a tap-through link (<> keeps Discord from adding previews)."""
    out = []
    for r in picks:
        side = r["daily"].title()
        out.append(f"**{r['city']}**: {side} on {r['range']} · Price on Kalshi: **{float(r['daily_cost']) * 100:.0f}¢** · [Open on Kalshi](<{market(r['ticker'])}>)")
    return out


COLOR = dict(green=0x4fe08d, purple=0xa974ff, gray=0x8b939d, blue=0x4da3ff, orange=0xff8a35, red=0xff5a48)


def caps(text):
    return re.sub(r"\b(to|or|above|below)\b", lambda m: m[1].title(), text)


def card(color, label, city, side, rng, odds, cost, link, note=None):
    """One colored Discord card: the bar color says what kind it is, the title taps through to Kalshi."""
    e = {"color": COLOR[color], "author": {"name": label}, "title": f"{city} · Bet {side.title()} {caps(rng)}",
         "description": f"Chance To Win **{odds:.0%}** · Price On Kalshi **{cost * 100:.0f}¢**" + (f"\n**[Open On Kalshi →]({link})**" if link else "")}
    if link:
        e["url"] = link
    if note:
        e["footer"] = {"text": note}
    return e


def words(text):
    return html.escape(re.sub(r"\b(to|or|above|below)\b", lambda m: m[1].title(), text))


def b64(data, mime):
    return f"data:{mime};base64," + base64.b64encode(data).decode()


def logo(name, size):
    svg = (ART / f"hc_{name}.svg").read_text()
    return svg.replace("width='128' height='128'", f"width='{size}' height='{size}'")


def pattern():
    inner = re.sub(r"^<svg[^>]*>|</svg>$", "", (ART / "hc_green.svg").read_text().strip())
    inner = re.sub(r"stop-color='[^']*'", "stop-color='#9fe8bd'", inner)
    star = "<path d='M{0} {1}q3 17 18 20q-15 3 -18 20q-3 -17 -18 -20q15 -3 18 -20z' fill='#9fe8bd'/>"
    svg = ("<svg xmlns='http://www.w3.org/2000/svg' width='180' height='180' viewBox='0 0 180 180'><svg x='14' y='14' width='62' height='62' viewBox='13 12 134 136'>"
           + inner + "</svg><svg x='104' y='104' width='62' height='62' viewBox='13 12 134 136'>" + inner.replace("hcg", "hch") + "</svg>" + star.format(135, 25) + star.format(45, 115) + "</svg>")
    return base64.b64encode(svg.encode()).decode()


def page(look, height, pill, title, sub, body, foot, pct_color="#92efae"):
    accent, light, d1, d2, mark, _ = LOOK[look]
    css = (ART / "style.html").read_text()
    css = re.sub(r"file://@F", b64((ART / "font.woff2").read_bytes(), "font/woff2"), css).replace("@PAT", pattern()).replace("@HT", str(height))
    for key, value in (("@AC", accent), ("@HI", light), ("@D1", d1), ("@D2", d2), ("@HW", pct_color)):
        css = css.replace(key, value)
    if look == "t":
        css += "<style>.big{border-color:#4da3ff99;background:linear-gradient(165deg,#4da3ff30,#0f1114fa 70%)}.big i{background:#4da3ff}.m strong{color:#8fc4ff}</style>"
    return (f"<!doctype html>{css}<div class=pt></div><main><header>{logo(mark, 92)}HIGH CALLER<span>{pill}</span></header>"
            f"<h1>{title}</h1><h2>{sub}</h2>{body}<footer>{foot}</footer></main>")


def picture(markup, height, out):
    chrome = next((c for c in ("google-chrome", "chromium", "chromium-browser") if shutil.which(c)), None)
    if not chrome:
        raise RuntimeError("Chrome isn't installed, so the card can't be drawn")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "card.html"
        src.write_text(markup.replace("</style>", "html{zoom:.5}</style>", 1), encoding="utf-8")      # half size at double sharpness: tall windows get cut off
        subprocess.run([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--user-data-dir={tmp}/p", f"--window-size=540,{height // 2}", "--force-device-scale-factor=2",
                        f"--screenshot={out}", src.as_uri()], check=True, capture_output=True, timeout=90)
    return out


def chance(row, side):
    return float(row["model"]) if side == "YES" else 1 - float(row["model"])


def nice(day):
    return f"{day:%A}, {day:%B} {day.day}"


def picks_card(day, picks):
    rows = "".join(f'<div class=q><div><b>{html.escape(r["city"])}</b><p>We Say <i>{r["daily"].title()}</i> On {words(r["range"])}</p></div>'
                   f'<div class=m><small>We Predict</small><strong>{float(r["guess"]):.1f}°</strong></div><div class=m><small>Our Chance</small><strong>{chance(r, r["daily"]):.0%}</strong></div>'
                   f'<div class=m><small>Price</small><strong>{float(r["daily_cost"]) * 100:.0f}¢</strong></div></div>' for r in picks)
    height = 440 + 142 * len(picks)
    return page("g", height, "Members", "Picks Of The Day", nice(day), rows, f"<p>Odds and prices from when the picks locked.<br>{NOTE}</p>"), height


def tossup(rows, picked):
    """The closest thing to a coin flip, from a city that isn't one of the official picks."""
    found = [r for r in rows if r["city"] not in picked and r["guess"] and r["market"] and 0.4 <= float(r["model"]) <= 0.6]
    return min(found, key=lambda r: abs(float(r["model"]) - 0.5), default=None)


def tossup_card(day, r):
    side = "YES" if float(r["model"]) >= 0.5 else "NO"
    price = float(r["market"]) if side == "YES" else 1 - float(r["market"])
    body = (f'<div class=big><b>{html.escape(r["city"])}</b><p class=s>We Lean <i>{side.title()}</i> On {words(r["range"])}</p><div class=row>'
            f'<div class=m><small>We Predict</small><strong>{float(r["guess"]):.1f}°</strong></div><div class=m><small>Our Chance</small><strong>{chance(r, side):.0%}</strong></div>'
            f'<div class=m><small>Price About</small><strong>{price * 100:.0f}¢</strong></div></div></div>')
    return page("t", 760, "Free", "Toss-Up Of The Day", nice(day), body, f"<p>Close to 50/50, and not one of our official picks.<br>{NOTE}</p>"), 760


def results_card(day, picks, finals, book):
    won, total = sum(r["won"] for r in picks), len(picks)
    look = kind(won, total)
    rows = "".join(f'<div class="r{"" if r["won"] else " lose"}"><div><b>{html.escape(r["city"])}</b><p>We Said <i>{r["daily"].title()}</i> On {words(r["range"])}</p></div>'
                   f'<div class=h><small>High Was</small><b>{words(finals[r["city"]])}</b></div><span>{"Won" if r["won"] else "Lost"}</span></div>' for r in picks)
    first = RECORD_FROM + timedelta(days=(day - RECORD_FROM).days // 7 * 7)
    star = ('<svg viewBox="0 0 24 24" width="84" height="84"><defs><linearGradient id="pp" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#c9a6ff"/><stop offset="1" stop-color="#6d35e0"/></linearGradient></defs>'
            '<path fill="url(#pp)" d="M12 1.5l3.1 6.9 7.4.8-5.5 5 1.6 7.3L12 17.8l-6.600 3.700L7 14.200l-5.500-5 7.400-.8z"/></svg>')
    cells, w, t = "", 0, 0
    for i in range(7):
        d = first + timedelta(days=i)
        score = book.get(d) if d <= day else None
        k = kind(*score) if score else None
        if score:
            w, t = w + score[0], t + score[1]
        cells += (f'<div class="d{" now" if d == day else ""}"><u class="{"s" if k == "p" else ""}" style="{"" if k in (None, "p") else f"background:{LOOK[k][0]}"}">{star if k == "p" else ""}</u>'
                  f'<b>{d:%a}</b><small>{f"{score[0]}/{score[1]}" if score else "&nbsp;"}</small></div>'.replace(f"<b>{d:%a}</b>", f"<b>{d.strftime('%a')[0]}</b>"))
    key = "".join(f'<span><i style="background:{LOOK[x][0]}"></i>{"Flawless" if x == "p" else LOOK[x][5]}</span>' for x in "pgwr")
    body = (f'<div class=b>{"★ " if look == "p" else ""}{LOOK[look][5]}: {won} Of {total} Right</div>{rows}<div class=w><div class=t><div><em>This Week: {w} Of {t} Right</em>'
            f'<p>Record starts December 18. Finished days only.</p></div><strong>{w / t:.0%}</strong></div><div class=g>{cells}</div><div class=key>{key}</div></div>')
    height = 980 + 124 * total
    return page(look, height, "Final", f"{day:%A}'s Results", f"{day:%B} {day.day}", body,
                f"<b>Join: {INVITE}</b><p>Past results don't promise future wins. {NOTE}</p>", LOOK[kind(w, t)][1]), height, (won, total, w, t)


def alert_card(a, gone=None):
    """The purple card. a: city, side, range, cost, now (our chance), since. gone: when it ended, for the gray version."""
    seen = datetime.fromisoformat(a["since"]).astimezone(ZoneInfo("America/New_York"))
    clock = lambda t: f"{t:%I:%M %p} ET".lstrip("0")
    c, word = a["cost"], "Yes" if a["side"] == "YES" else "No"
    pays = 10 / (c + 0.07 * c * (1 - c))
    top = round(c * 100)                                   # the most worth paying: 2 cents more, but never past where our edge runs out
    while top < round(c * 100) + 2 and (top + 1) / 100 + 0.07 * (top + 1) / 100 * (1 - (top + 1) / 100) < a["now"]:
        top += 1
    ac, hi = ("#8b939d", "#c3cbd1") if gone else ("#a974ff", "#c9a6ff")
    mark = logo("gray" if gone else "purple", 92)
    font = b64((ART / "font.woff2").read_bytes(), "font/woff2")
    if gone:
        lasted = max(1, round((gone - seen).total_seconds() / 60))
        warn = f"<b>This One Is Gone</b><span>Lasted {lasted} minute{'' if lasted == 1 else 's'}. Keep alerts on.</span>"
    else:
        warn = f"<b>This Won't Last</b><span>Prices can move any minute. Over {top}¢, skip it.</span>"
    right = f"Ended <em>{clock(gone)}</em>" if gone else f"{seen:%A, %b} {seen.day}"
    return f"""<!doctype html><meta charset=utf8><style>@font-face{{font-family:A;src:url({font});font-weight:100 900;font-stretch:62% 125%}}
*{{box-sizing:border-box;margin:0}}body{{width:1080px;height:940px;background:#07080a;color:#f3f6f7;font:500 26px A;position:relative;overflow:hidden;padding:52px 48px;font-variant-numeric:tabular-nums}}
body:before{{content:"";position:absolute;inset:0;background:radial-gradient(950px 850px at 12% 5%,{ac}66,#0000),radial-gradient(900px 900px at 100% 75%,{ac}4d,#0000)}}
.pt{{position:absolute;inset:0;background:url(data:image/svg+xml;base64,{pattern()});opacity:.05}}
main{{position:relative;height:100%;display:flex;flex-direction:column}}header{{display:flex;align-items:center;gap:14px;font:800 38px A;font-stretch:118%}}
header span{{margin-left:auto;font:600 24px A;background:#ffffff14;border:1px solid #ffffff22;border-radius:99px;padding:10px 22px}}
.card{{margin-top:34px;border:3px solid {ac};border-radius:40px;background:linear-gradient(180deg,{ac}33,#0f1114f2 65%);padding:38px 40px 40px}}
.rib{{display:inline-block;background:{ac};color:#0d0618;font:750 28px A;border-radius:99px;padding:9px 24px}}
h1{{font:750 66px/1.05 A;letter-spacing:-.025em;margin-top:26px}}.say{{font:700 50px/1.2 A;letter-spacing:-.02em;margin-top:12px}}.say i{{font-style:normal;background:{ac};color:#0d0618;border-radius:14px;padding:0 18px}}
.g{{display:flex;gap:16px;margin-top:32px}}.s{{flex:1;background:#ffffff12;border-radius:26px;padding:20px 8px;text-align:center}}.s small{{display:block;font:500 25px A;color:#cfd5da}}.s b{{font:750 62px/1.15 A;letter-spacing:-.03em;color:{hi}}}
.w{{margin-top:28px;display:flex;align-items:center;gap:24px;background:{ac}2e;border-radius:26px;padding:22px 30px}}.w b{{font:750 36px A;white-space:nowrap}}.w span{{font:500 25px/1.3 A;color:#e4e0ee}}
.t{{margin-top:26px;display:flex;justify-content:space-between;font:600 28px A;color:#dfe3e7}}.t em{{font-style:normal;color:{hi}}}
footer{{margin-top:auto;color:#b4bcc3;font:500 22px A;text-align:center}}</style><div class=pt></div><main><header>{mark}HIGH CALLER<span>Pro</span></header>
<div class=card><span class=rib>★ Best Price {"Gone" if gone else "Right Now"}</span><h1>{html.escape(a["city"])}</h1><p class=say>We Say <i>{word}</i> On {words(a["range"])}</p>
<div class=g><div class=s><small>Price {"Was" if gone else "Now"}</small><b>{c * 100:.0f}¢</b></div><div class=s><small>Our Chance</small><b>{a["now"]:.0%}</b></div><div class=s><small>$10 Pays If It Wins</small><b>${pays:.2f}</b></div></div>
<div class=w>{warn}</div><p class=t><span>First Seen <em>{clock(seen)}</em></span><span>{right}</span></p></div>
<footer>Payout includes your $10 and Kalshi fees. {NOTE}</footer></main>""", top


def slip_card(s):
    """Orange card: an official pick that was likely to win and no longer is. s: city, side, range, was, now, cost (None if no price)."""
    base, _ = alert_card(dict(s, cost=s["cost"] or 0.5, since=s["at"]))
    losing = s["now"] < 0.5
    ac, hi, mark = ("#ff5a48", "#ff9a8c", "red") if losing else ("#ff8a35", "#ffbe8a", "orange")
    a, b = base.index("<span class=rib>"), base.index("<p class=t>")
    price = f"{s['cost'] * 100:.0f}¢" if s["cost"] else "None"
    warn = ("<b>Now Losing</b><span>Our chance dropped under 50%.</span>" if losing
            else "<b>Could Go Either Way</b><span>It's no longer a likely winner.</span>")
    base = (base[:a] + f"<span class=rib>{'Losing' if losing else 'Slipping'}</span><h1>{html.escape(s['city'])}</h1><p class=say>We Said <i>{'Yes' if s['side'] == 'YES' else 'No'}</i> On {words(s['range'])}</p>"
            f"<div class=g><div class=s><small>Chance Before</small><b>{s['was']:.0%}</b></div><div class=s><small>Chance Now</small><b>{s['now']:.0%}</b></div><div class=s><small>Price Now</small><b>{price}</b></div></div><div class=w>{warn}</div>" + base[b:])
    base = base.replace(logo("purple", 92), logo(mark, 92)).replace("#a974ff", ac).replace("#c9a6ff", hi).replace("First Seen", "Changed")
    return base.replace("Payout includes your $10 and Kalshi fees. ", "")


def post_slip(url, s):
    word, side = ("losing", "under 50%") if s["now"] < 0.5 else ("slipping", "could go either way"), "Yes" if s["side"] == "YES" else "No"
    e = {"color": COLOR["red" if s["now"] < 0.5 else "orange"], "author": {"name": word[0].title()},
         "title": f"{s['city']} · {side} {caps(s['range'])}", "description": f"Chance To Win went from **{s['was']:.0%}** to **{s['now']:.0%}**, {word[1]}."}
    return send(url, f"@everyone **{s['city']} is {word[0]}**", None, ping=True, embeds=[e])


def post_alert(url, a):
    """Send a new best price straight away. Returns the message's id so it can be marked gone later."""
    markup, top = alert_card(a)
    word = "Yes" if a["side"] == "YES" else "No"
    # @everyone only reaches people who can see the channel, so in a Pro-only channel that means Pro members
    link = market(a["event"]) if a.get("event") else None
    e = card("purple", "★ Best Price · Right Now", a["city"], a["side"], a["range"], a["now"], a["cost"], link, f"Prices can move any minute. Over {top}¢, skip it. {NOTE}")
    return send(url, f"@everyone **★ Best Price: {a['city']}**", None, ping=True, embeds=[e])


def end_alert(url, a, ended):
    seen = datetime.fromisoformat(a["since"]).astimezone(ZoneInfo("America/New_York"))
    lasted = max(1, round((ended - seen).total_seconds() / 60))
    e = card("gray", "Gone · No Longer Our Best Price", a["city"], a["side"], a["range"], a["now"], a["cost"], None,
             f"Lasted {lasted} minute{'' if lasted == 1 else 's'}. Keep alerts on.")
    send(url, f"**Gone: {a['city']}**", None, edit=a["message"], embeds=[e])


def draw(markup):
    """The card, or nothing if it can't be drawn: an alert without a picture beats no alert."""
    try:
        return picture(markup, 940, Path(tempfile.gettempdir()) / f"alert-{uuid.uuid4().hex}.png")
    except Exception as problem:
        print(f"Couldn't draw the alert: {type(problem).__name__}")
        return None


def send(url, text, image, ping=False, edit=None, embeds=None):
    """Posts a message, or changes one already sent (edit = its id). Returns the message id."""
    note = {"content": text, "allowed_mentions": {"parse": ["everyone"] if ping else []}}
    if embeds is not None:
        note["embeds"] = embeds
    if edit:
        note["attachments"] = []                           # drop the old picture
    if edit:
        url = f"{url}/messages/{edit}"
    else:
        url += "?wait=true"
    edge = uuid.uuid4().hex
    body = f'--{edge}\r\nContent-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json\r\n\r\n'.encode() + json.dumps(note).encode()
    if image:
        body += (f'\r\n--{edge}\r\nContent-Disposition: form-data; name="files[0]"; filename="high-caller.png"\r\nContent-Type: image/png\r\n\r\n'.encode()
                 + Path(image).read_bytes())
    body += f"\r\n--{edge}--\r\n".encode()
    req = urllib.request.Request(url, data=body, method="PATCH" if edit else "POST", headers={"Content-Type": f"multipart/form-data; boundary={edge}", "User-Agent": "HighCaller/1.0"})
    with urllib.request.urlopen(req, timeout=30) as reply:
        if reply.status not in (200, 204):
            raise RuntimeError(f"Discord answered {reply.status}")
        try:
            return json.load(reply).get("id")
        except ValueError:
            return None


def plan(log, now):
    """What should be posted right now, as (id, channel, message, page, height)."""
    days = defaultdict(list)
    for r in log:
        days[date.fromisoformat(r["date"])].append(r)
    book, graded = {}, {}
    for d, rows in days.items():
        picks = [r for r in rows if r["daily"]]
        finals = {r["city"]: r["range"] for r in rows if r["result"] == "yes"}
        if d >= RECORD_FROM and picks and all(r["result"] in ("yes", "no") and r["city"] in finals for r in picks):
            for r in picks:
                r["won"] = r["daily"].lower() == r["result"]
            book[d], graded[d] = (sum(r["won"] for r in picks), len(picks)), (picks, finals)
    out, today = [], now.date()
    for d in (today - timedelta(days=n) for n in (3, 2, 1, 0)):          # a late grade still gets posted
        if d in graded:
            page_, height, (won, total, w, t) = results_card(d, *graded[d], book)
            out.append((f"{d}-results", "DISCORD_RESULTS", f"**{d:%A}, {d:%b} {d.day}: FINAL** {won} of {total} right. Week so far: {w} of {t} ({w / t:.0%}).", page_, height, None))
    for d in (today, today + timedelta(days=1)):
        rows = days.get(d, [])
        picks = [r for r in rows if r["daily"]]
        if not picks or d == today and now.hour >= 10:          # too late: the day has already started giving answers away
            continue
        picks.sort(key=lambda r: -(chance(r, r["daily"]) - float(r["daily_cost"])))
        cards = [card("green", f"Pick {i + 1} Of {len(picks)}", r["city"], r["daily"], r["range"], chance(r, r["daily"]), float(r["daily_cost"]), market(r["ticker"]))
                 for i, r in enumerate(picks)]
        cards[-1]["footer"] = {"text": f"Prices from when the picks locked. They move, so check before you buy. {NOTE}"}
        out.append((f"{d}-picks", "DISCORD_PICKS", f"**Tonight's Picks · {d:%A}, {d:%b} {d.day}**", None, 0, cards))
        flip = tossup(rows, {r["city"] for r in picks})
        if flip:
            side = "YES" if float(flip["model"]) >= 0.5 else "NO"
            price = float(flip["market"]) if side == "YES" else 1 - float(flip["market"])
            out.append((f"{d}-tossup", "DISCORD_TOSSUP", f"**Free Toss-Up · {d:%A}, {d:%b} {d.day}**", None, 0,
                        [card("blue", "Free Toss-Up · Not An Official Pick", flip["city"], side, flip["range"], chance(flip, side), price, market(flip["ticker"]), NOTE)]))
    return out


def main():
    dry = "--dry" in sys.argv
    with open(HERE / "weather_log.csv", newline="", encoding="utf-8") as f:
        log = list(csv.DictReader(f))
    now = datetime.now(ZoneInfo("America/New_York"))
    if "--at" in sys.argv:
        now = datetime.fromisoformat(sys.argv[sys.argv.index("--at") + 1]).replace(tzinfo=ZoneInfo("America/New_York"))
    testing = os.environ.get("DISCORD_TEST")
    try:
        sent = json.loads(STATE.read_text())
    except (OSError, ValueError):
        sent = []
    folder, failed = HERE / "discord_out", False
    folder.mkdir(exist_ok=True)
    for key, channel, text, markup, height, cards in plan(log, now):
        tag = ("test:" if testing else "") + key
        url = testing or os.environ.get(channel)
        if not dry and (tag in sent or not url):
            continue
        try:
            image = picture(markup, height, folder / f"{key}.png") if markup else None
            if dry and cards:
                print(json.dumps(cards, indent=1))
            if not dry:
                send(url, text, image, embeds=cards)
                sent = (sent + [tag])[-60:]
                STATE.write_text(json.dumps(sent, indent=0))
            print("Drew" if dry else "Posted", key)
        except Exception as problem:                # never print the link: it is private
            failed = True
            print(f"Couldn't post {key}: {type(problem).__name__}")
    if failed and not dry:
        import live_prices
        live_prices.push("High Caller: a Discord post failed", "A card didn't post. It tries again at the next update, in about 30 minutes.")
    sys.exit(failed)


if __name__ == "__main__":
    main()
