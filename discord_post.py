#!/usr/bin/env python3
"""Posts High Caller's cards to Discord: the night's picks, one free toss-up, and the final results.

Runs after weather_desk.py and reads weather_log.csv. Each card is sent once (see discord_state.json).
Results wait until every pick of that day is graded.

The private links come from GitHub secrets, never from this file:
  DISCORD_PICKS, DISCORD_TOSSUP, DISCORD_RESULTS   one link per channel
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


def send(url, text, image):
    edge = uuid.uuid4().hex
    body = (f'--{edge}\r\nContent-Disposition: form-data; name="payload_json"\r\nContent-Type: application/json\r\n\r\n'.encode()
            + json.dumps({"content": text, "allowed_mentions": {"parse": []}}).encode()
            + f'\r\n--{edge}\r\nContent-Disposition: form-data; name="files[0]"; filename="high-caller.png"\r\nContent-Type: image/png\r\n\r\n'.encode()
            + Path(image).read_bytes() + f"\r\n--{edge}--\r\n".encode())
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": f"multipart/form-data; boundary={edge}", "User-Agent": "HighCaller/1.0"})
    with urllib.request.urlopen(req, timeout=30) as reply:
        if reply.status not in (200, 204):
            raise RuntimeError(f"Discord answered {reply.status}")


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
    for d in (today - timedelta(days=1), today):
        if d in graded:
            page_, height, (won, total, w, t) = results_card(d, *graded[d], book)
            out.append((f"{d}-results", "DISCORD_RESULTS", f"**{d:%A}, {d:%b} {d.day}: FINAL** {won} of {total} right. Week so far: {w} of {t} ({w / t:.0%}).", page_, height))
    for d in (today, today + timedelta(days=1)):
        rows = days.get(d, [])
        picks = [r for r in rows if r["daily"]]
        if not picks or d == today and now.hour >= 10:          # too late: the day has already started giving answers away
            continue
        picks.sort(key=lambda r: -(chance(r, r["daily"]) - float(r["daily_cost"])))
        out.append((f"{d}-picks", "DISCORD_PICKS", f"**Picks for {d:%A}, {d:%b} {d.day}**", *picks_card(d, picks)))
        flip = tossup(rows, {r["city"] for r in picks})
        if flip:
            out.append((f"{d}-tossup", "DISCORD_TOSSUP", f"**Free toss-up for {d:%A}, {d:%b} {d.day}**", *tossup_card(d, flip)))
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
    for key, channel, text, markup, height in plan(log, now):
        tag = ("test:" if testing else "") + key
        url = testing or os.environ.get(channel)
        if not dry and (tag in sent or not url):
            continue
        try:
            image = picture(markup, height, folder / f"{key}.png")
            if not dry:
                send(url, text, image)
                sent = (sent + [tag])[-60:]
                STATE.write_text(json.dumps(sent, indent=0))
            print("Drew" if dry else "Posted", key)
        except Exception as problem:                # never print the link: it is private
            failed = True
            print(f"Couldn't post {key}: {type(problem).__name__}")
    sys.exit(failed)


if __name__ == "__main__":
    main()
