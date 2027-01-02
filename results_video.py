#!/usr/bin/env python3
"""Makes the video of the week for Discord and Whop, and puts each day's results picture on Whop.

Runs after discord_post.py. A day posts once every pick is graded, and a week once all 7 of its days are. Each post goes out once (see discord_state.json).
A video for every single day is made here too, but it's switched off: see DAILY.
The page it films is discord/video/page.html. The private links and keys come from GitHub secrets, never from this file:
  DISCORD_RESULTS   the results channel, same link the picture uses (DISCORD_TEST sends it there instead)
  WHOP_KEY          the API key of a Whop app that may post in forums (Whop refuses pictures and videos from an account key, seen Dec 28).
                    Nothing goes to Whop until this is saved
  WHOP_FORUM        optional: the id of one forum (exp_...). Without it, posts go in the Whop's public forum
  python3 results_video.py --due                     exit 0 if a day is waiting, 1 if not (so nothing is installed for no reason)
  python3 results_video.py --make 2026-12-27 a.mp4   make one day's video without posting it
  python3 results_video.py --week 2026-12-24 a.mp4   the same for the week that ends on that day
Needs Chrome and: pip install playwright imageio-ffmpeg (the second only if ffmpeg isn't installed)
"""
import csv, functools, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path

import discord_post as dp

HERE = Path(__file__).resolve().parent
ART = HERE / "discord" / "video"
DAILY = False                 # True: a video for every day as well as the week
TO_WHOP = True                # False: nothing goes to Whop
WHOP_ACCOUNT = "biz_ybdJnj7N999ckf"                          # High Caller's own id on Whop, not a secret
WHOP_POSTER = "highcallerresults-agent"                       # the Whop app's account, which the posts come from
FPS, CAMERAS = 30, 4
WHOP, WHOP_VERSION = "https://api.whop.com/api/v1", "2026-11-13-1"
AGENT = {"User-Agent": "HighCaller/1.0"}


def ffmpeg():
    if shutil.which("ffmpeg"):
        return "ffmpeg"
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def edges(text):
    n = [int(x) for x in re.findall(r"-?\d+", text)]
    return (n[0], 999) if "above" in text else (-99, n[0]) if "below" in text else (n[0], n[1])


def clock(text):
    """'4:35 PM' or '435 PM' as hours after midnight."""
    m = re.match(r"(\d{1,2}):?(\d\d) ([AP])M", text or "")
    return int(m[1]) % 12 + (12 if m[3] == "P" else 0) + int(m[2]) / 60 if m else None


@functools.lru_cache(maxsize=None)
def reports(city, year):
    """A city's official daily highs from the National Weather Service reports: {"2026-12-27": (high, when it happened)}. Empty if they can't be read."""
    station = re.search(r'"' + re.escape(city) + r'":\s*\("[A-Z]+",\s*"(K[A-Z]{3})"', (HERE / "weather_desk.py").read_text(encoding="utf-8"))
    url = f"https://mesonet.agron.iastate.edu/json/cli.py?station={station[1]}&year={year}"
    for go in range(2):                                      # it drops a request now and then, and some days it's down for a while
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=12) as reply:
                return {x["valid"]: (int(x["high"]), clock(x.get("high_time"))) for x in json.load(reply)["results"] if str(x.get("high")).lstrip("-").isdigit()}
        except Exception as problem:
            print(f"No official highs for {city} (try {go + 1}): {type(problem).__name__}")
    return {}


def line(actual, high, when):
    """The day's temperature line as [hour, temp]. Hourly readings can miss the peak, so the line is made to reach the official high."""
    pts = [[h, t] for h, t in enumerate(actual) if t is not None and 6 <= h <= 20]
    if high is None or when is None or not pts:
        return pts
    if when < 6:                                             # a high just after midnight: start there
        return [[when, high]] + [[h, min(t, high)] for h, t in enumerate(actual) if t is not None and when + .25 < h <= 20]
    return [[h, min(t, high)] for h, t in enumerate(actual) if t is not None and 6 <= h < when - .25] + [[when, high]]


def pick_data(day, picks, finals):
    """What the page needs to show each pick of a day."""
    try:
        hours = json.loads((HERE / "day_hours.json").read_text()).get(str(day), {})
    except (OSError, ValueError):
        hours = {}
    out = []
    for r in picks:
        final, (lo, hi) = finals[r["city"]], edges(r["range"])
        high, when = reports(r["city"], day.year).get(str(day), (None, None))
        a, b = edges(final)
        if high is None or not a <= high <= b:               # Kalshi's final range decides; never show a temperature that disagrees with it
            high = when = None
        by = None
        if r["won"] and r["daily"] == "NO" and high is not None:
            by = lo - high if high < lo else high - hi
        out.append(dict(city=r["city"], side=r["daily"].title(), range=dp.words(r["range"]), hit=dp.words(final), lo=lo, hi=hi, won=r["won"], top=high, by=by,
                        pts=line((hours.get(r["city"]) or {}).get("actual") or [], high, when) if high is not None else []))
    return out


def day_data(day, picks, finals, book):
    won, total = book[day]
    first = dp.RECORD_FROM + timedelta(days=(day - dp.RECORD_FROM).days // 7 * 7)
    cells, w, t = [], 0, 0
    for i in range(7):
        d = first + timedelta(days=i)
        score = book.get(d) if d <= day else None
        if score:
            w, t = w + score[0], t + score[1]
        cells.append(dict(day=f"{d:%a}"[0], now=d == day, score=f"{score[0]}/{score[1]}" if score else "", color=dp.LOOK[dp.kind(*score)][0] if score else None,
                          star=bool(score) and dp.kind(*score) == "p"))
    look, week = dp.LOOK[dp.kind(won, total)], dp.LOOK[dp.kind(w, t)]
    return dict(weekday=f"{day:%A}", short=f"{day:%b} {day.day}", won=won, picks=pick_data(day, picks, finals), color=look[0], light=look[1], logo=look[4], week=[w, t], weekColor=week[1], cells=cells)


def week_of(day):
    """The record's week that a day is in. Weeks run Friday to Thursday, because the record starts on a Friday."""
    first = dp.RECORD_FROM + timedelta(days=(day - dp.RECORD_FROM).days // 7 * 7)
    return [first + timedelta(days=i) for i in range(7)]


def week_data(week, graded, book):
    won, total = (sum(book[d][i] for d in week) for i in (0, 1))
    with ThreadPoolExecutor(8) as crew:                      # all cities at once, so a slow source can't use up the step's time
        list(crew.map(lambda c: reports(*c), {(r["city"], d.year) for d in week for r in graded[d][0]}))
    close = []                                               # the wins that came down to the fewest degrees, one per city
    for d in week:
        close += [dict(p, date=f"{d:%A}, {d:%b} {d.day}") for p in pick_data(d, *graded[d]) if p["by"] and len(p["pts"]) > 5]
    best = {}
    for p in sorted(close, key=lambda p: p["by"]):
        best.setdefault(p["city"], p)
    look = dp.LOOK[dp.kind(won, total)]
    return dict(weekly=True, short=f"{week[0]:%b} {week[0].day} To {f'{week[-1]:%b} ' if week[-1].month != week[0].month else ''}{week[-1].day}", won=won, total=total, color=look[0], light=look[1],
                logo=look[4], flawless=sum(dp.kind(*book[d]) == "p" for d in week), picks=list(best.values())[:3],
                days=[dict(day=f"{d:%a}", date=f"{d:%b} {d.day}", marks=[r["won"] for r in graded[d][0]], star=dp.kind(*book[d]) == "p") for d in week])


def film(html, folder):
    """Every frame of the page as a picture. Returns its length and the sound cues."""
    from playwright.sync_api import sync_playwright
    chrome = next((c for c in ("/usr/bin/google-chrome", "/usr/bin/chromium") if Path(c).exists()), None)
    found, broken = {}, []

    def camera(n):
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
                page = browser.new_page(viewport={"width": 1080, "height": 1920})
                page.on("pageerror", lambda e: broken.append(str(e)))
                page.goto(html.as_uri())
                page.evaluate("document.fonts.load('800 40px A').then(()=>{show(LENGTH-.1);return document.fonts.ready})")
                found["length"], found["cues"] = page.evaluate("[LENGTH,CUES]")
                for i in range(n, round(found["length"] * FPS), CAMERAS):
                    page.evaluate("t=>show(t)", i / FPS)
                    page.screenshot(path=str(folder / f"{i:05d}.jpg"), type="jpeg", quality=92)
                browser.close()
        except Exception as problem:
            broken.append(f"{type(problem).__name__}: {problem}")
    crew = [threading.Thread(target=camera, args=(n,), daemon=True) for n in range(CAMERAS)]
    [c.start() for c in crew]
    stop = time.time() + 270
    [c.join(max(0, stop - time.time())) for c in crew]
    if broken or any(c.is_alive() for c in crew):
        raise RuntimeError(broken[0] if broken else "Filming took too long")
    return found["length"], found["cues"]


def make(data, day, out):
    """Film a day or a week (from day_data or week_data). day picks the song."""
    logos = {n: "data:image/svg+xml;base64," + dp.b64((dp.ART / f"hc_{n}.svg").read_bytes(), "x").split(",")[1] for n in {data["logo"], "gold"}}
    page = (ART / "page.html").read_text(encoding="utf-8").replace("@FONT", dp.b64((dp.ART / "font.woff2").read_bytes(), "font/woff2"))
    page = page.replace("@DAY", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")).replace("@LOGO", json.dumps(logos))
    won, total = data["won"], data.get("total") or len(data["picks"])
    songs = sorted(ART.glob("up*.mp3" if won * 2 > total else "low*.mp3"))      # a brighter song on a good day, a calmer one otherwise
    song = songs[day.toordinal() // (7 if data.get("weekly") else 1) % len(songs)]
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "page.html").write_text(page, encoding="utf-8")
        length, cues = film(tmp / "page.html", tmp)
        args, mix = ["-stream_loop", "-1", "-i", str(song)], [f"[1:a]volume=0.8,afade=t=out:st={length - 1:.2f}:d=1[m]"]
        for i, (at, name) in enumerate(cues):
            args += ["-i", str(ART / f"{name}.mp3")]
            mix.append(f"[{i + 2}:a]adelay={round(at * 1000)}:all=1,volume=0.7[s{i}]")
        mix.append("[m]" + "".join(f"[s{i}]" for i in range(len(cues))) + f"amix=inputs={len(cues) + 1}:normalize=0:duration=first,alimiter=limit=0.85[a]")
        subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-y", "-framerate", str(FPS), "-i", str(tmp / "%05d.jpg"), *args, "-filter_complex", ";".join(mix),
                        "-map", "0:v", "-map", "[a]", "-t", f"{length:.3f}", "-c:v", "libx264", "-preset", "fast", "-crf", "20", "-maxrate", "2400k", "-bufsize", "4800k",
                        "-vf", "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
                        "-c:a", "aac", "-ar", "44100", "-b:a", "160k", "-movflags", "+faststart", str(out)], check=True, capture_output=True, timeout=180)
    return Path(out)


def whop_key():
    """The key itself, even if it was saved the way Whop's copy button gives it: WHOP_API_KEY="apik_..." with more lines around it."""
    saved = os.environ.get("WHOP_KEY") or ""
    found = re.search(r"WHOP_API_KEY\s*=\s*[\"']?([^\s\"']+)", saved)
    return found[1] if found else saved.strip()


def whop(path, body=None, method=None):
    """One call to Whop. The error says what Whop answered, never the key."""
    req = urllib.request.Request(WHOP + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers={**AGENT, "Authorization": "Bearer " + whop_key(), "Api-Version-Date": WHOP_VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as problem:
        raise RuntimeError(f"Whop answered {problem.code} on {path.split('/')[1].split('?')[0]}: {problem.read(300).decode(errors='replace')}") from None


def whop_file(path):
    """Hand Whop a file and wait until it's ready to use in a post."""
    made = whop("/files", {"filename": path.name})
    put = urllib.request.Request(made["upload_url"], data=path.read_bytes(), method="PUT", headers=made.get("upload_headers") or {})
    with urllib.request.urlopen(put, timeout=90):
        pass
    for _ in range(45):
        state = whop(f"/files/{made['id']}")["upload_status"]
        if state == "ready":
            return {"id": made["id"]}
        if state == "failed":
            break
        time.sleep(2)
    raise RuntimeError("Whop couldn't finish reading a file")


def whop_post(title, text, files):
    body = dict(title=title, content=text, attachments=[whop_file(f) for f in files])
    forum = (os.environ.get("WHOP_FORUM") or "").strip()
    if forum:
        body["experience_id"] = forum
    else:
        body.update(experience_id="public", account_id=WHOP_ACCOUNT, visibility="globally_visible")
    whop("/forum_posts", body)


def whop_picture():
    """Put the HC Results picture on the account that posts to Whop. Names that account, so nobody else's picture can change."""
    picture = whop_file(HERE / "discord" / "hc_results_pfp.png")
    print("Whop has the picture as", picture["id"])        # Whop's support can set it from this id when the app's key may not
    who = whop(f"/users/{WHOP_POSTER}?account_id={WHOP_ACCOUNT}")
    if who.get("username") != WHOP_POSTER:
        raise RuntimeError("That isn't the posting account, so nothing was changed")
    whop(f"/users/{who['id']}?account_id={WHOP_ACCOUNT}", {"profile_picture": picture}, "PATCH")


def waiting(sent, graded, today):
    """The posts still to make, as (kind, day). Only the last few days, so turning something on doesn't post old ones."""
    test = "test:" if os.environ.get("DISCORD_TEST") else ""
    discord = bool(os.environ.get("DISCORD_TEST") or os.environ.get("DISCORD_RESULTS"))
    on_whop = TO_WHOP and bool(whop_key())
    out = []
    for d in sorted(graded):
        if d >= today - timedelta(days=1):
            if DAILY and discord and f"{test}{d}-results" in sent and f"{test}{d}-video" not in sent:
                out.append(("video", d))
            if on_whop and f"{d}-whop" not in sent:
                out.append(("whop", d))
        if d == week_of(d)[-1] and d >= today - timedelta(days=3) and all(x in graded for x in week_of(d)):
            if discord and f"{test}{d}-week" not in sent:
                out.append(("week", d))
            if on_whop and f"{d}-whopweek" not in sent:
                out.append(("whopweek", d))
    return out


def main():
    with open(HERE / "weather_log.csv", newline="", encoding="utf-8") as f:
        _, book, graded = dp.finished(csv.DictReader(f))
    if "--whop-picture" in sys.argv:
        whop_picture()
        print("Whop took the HC Results picture")
        return
    for flag in ("--make", "--week"):
        if flag in sys.argv:
            day, out = sys.argv[sys.argv.index(flag) + 1:][:2]
            day = date.fromisoformat(day)
            print("Made", make(week_data(week_of(day), graded, book) if flag == "--week" else day_data(day, *graded[day], book), day, out))
            return
    try:
        sent = json.loads(dp.STATE.read_text())
    except (OSError, ValueError):
        sent = []
    due = waiting(sent, graded, datetime.now(dp.ZoneInfo("America/New_York")).date())
    if "--due" in sys.argv:
        sys.exit(0 if due else 1)
    folder, failed, test = HERE / "discord_out", False, "test:" if os.environ.get("DISCORD_TEST") else ""
    folder.mkdir(exist_ok=True)
    fine = f"See every pick at https://{dp.SITE}\n\nPast results don't promise future wins. {dp.NOTE}"

    @functools.lru_cache(maxsize=None)
    def video(d, weekly):
        name = f"High Caller Week {d:%b} {d.day}" if weekly else f"High Caller {d:%A} {d:%b} {d.day}"
        return make(week_data(week_of(d), graded, book) if weekly else day_data(d, *graded[d], book), d, folder / f"{name}.mp4")

    def post(kind, d):
        won, total = book[d]
        week = week_of(d)
        w, t = (sum(book[x][i] for x in week if x in book and x <= d) for i in (0, 1))
        dates = f"{week[0]:%b} {week[0].day} to {week[-1]:%b} {week[-1].day}"
        if kind in ("video", "week"):
            text = f"**{d:%A}, {d:%b} {d.day}: The Video** {won} of {total} right." if kind == "video" else f"**Video Of The Week: {dates}** {w} of {t} right ({w / t:.0%}).\n-# See every pick at <https://{dp.SITE}>"
            clip = video(d, kind == "week")
            dp.send(os.environ.get("DISCORD_TEST") or os.environ["DISCORD_RESULTS"], text, clip, name=clip.name.replace(" ", "-"), kind_="video/mp4")
        elif kind == "whop":
            markup, height, _ = dp.results_card(d, *graded[d], book)
            card = dp.picture(markup, height, folder / f"High Caller {d:%A} {d:%b} {d.day}.png")
            whop_post(f"{d:%A}, {d:%b} {d.day}: {won} Of {total} Right", f"Week so far: {w} of {t} ({w / t:.0%}).\n\n{fine}", [card] + ([video(d, False)] if DAILY else []))
        else:
            whop_post(f"Video Of The Week: {w} Of {t} Right", f"Every pick from {dates}, wins and losses.\n\n{fine}", [video(d, True)])

    for kind, d in due:
        key = f"{test if kind in ('video', 'week') else ''}{d}-{kind}"
        try:
            post(kind, d)
            sent.append(key)
            dp.STATE.write_text(json.dumps(sent[-60:], indent=0))
            print("Posted", key, flush=True)
        except Exception as problem:                         # a Discord problem can hold the private link, so only its type is shown
            failed = True
            print(f"Couldn't post {key}: {type(problem).__name__}" + (f": {str(problem)[:400]}" if isinstance(problem, RuntimeError) else ""), flush=True)
    sys.exit(failed)


if __name__ == "__main__":
    main()
