#!/usr/bin/env python3
"""Makes the day's results video and posts it: under the results picture on Discord, and with the picture on Whop.

Runs after discord_post.py, once every pick of a day is graded. Each post goes out once (see discord_state.json).
The page it films is discord/video/page.html. The private links and keys come from GitHub secrets, never from this file:
  DISCORD_RESULTS   the results channel, same link the picture uses (DISCORD_TEST sends it there instead)
  WHOP_KEY          a Whop account API key that may post in forums. Nothing goes to Whop until this is saved
  WHOP_FORUM        optional: the id of one forum (exp_...). Without it, posts go in the Whop's public forum
  python3 results_video.py --due                     exit 0 if a day is waiting, 1 if not (so nothing is installed for no reason)
  python3 results_video.py --make 2026-12-27 a.mp4   make one day's video without posting it
Needs Chrome and: pip install playwright imageio-ffmpeg (the second only if ffmpeg isn't installed)
"""
import csv, json, os, re, shutil, subprocess, sys, tempfile, threading, time, urllib.error, urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path

import discord_post as dp

HERE = Path(__file__).resolve().parent
ART = HERE / "discord" / "video"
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


def official(city, day):
    """The day's official high and when it happened, from the National Weather Service report. (None, None) if it can't be read."""
    station = re.search(r'"' + re.escape(city) + r'":\s*\("[A-Z]+",\s*"(K[A-Z]{3})"', (HERE / "weather_desk.py").read_text(encoding="utf-8"))
    try:
        url = f"https://mesonet.agron.iastate.edu/json/cli.py?station={station[1]}&year={day.year}"
        with urllib.request.urlopen(urllib.request.Request(url, headers=AGENT), timeout=20) as reply:
            for x in json.load(reply)["results"]:
                if x["valid"] == str(day):
                    return int(x["high"]), clock(x.get("high_time"))
    except Exception as problem:
        print(f"No official high for {city}: {type(problem).__name__}")
    return None, None


def line(actual, high, when):
    """The day's temperature line as [hour, temp]. Hourly readings can miss the peak, so the line is made to reach the official high."""
    pts = [[h, t] for h, t in enumerate(actual) if t is not None and 6 <= h <= 20]
    if high is None or when is None or not pts:
        return pts
    if when < 6:                                             # a high just after midnight: start there
        return [[when, high]] + [[h, min(t, high)] for h, t in enumerate(actual) if t is not None and when + .25 < h <= 20]
    return [[h, min(t, high)] for h, t in enumerate(actual) if t is not None and 6 <= h < when - .25] + [[when, high]]


def day_data(day, picks, finals, book):
    try:
        hours = json.loads((HERE / "day_hours.json").read_text()).get(str(day), {})
    except (OSError, ValueError):
        hours = {}
    out = []
    for r in picks:
        final, (lo, hi) = finals[r["city"]], edges(r["range"])
        high, when = official(r["city"], day)
        a, b = edges(final)
        if high is None or not a <= high <= b:               # Kalshi's final range decides; never show a temperature that disagrees with it
            high = when = None
        by = None
        if r["won"] and r["daily"] == "NO" and high is not None:
            by = lo - high if high < lo else high - hi
        out.append(dict(city=r["city"], side=r["daily"].title(), range=dp.words(r["range"]), hit=dp.words(final), lo=lo, hi=hi, won=r["won"], top=high, by=by,
                        pts=line((hours.get(r["city"]) or {}).get("actual") or [], high, when) if high is not None else []))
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
    return dict(weekday=f"{day:%A}", short=f"{day:%b} {day.day}", won=won, picks=out, color=look[0], light=look[1], logo=look[4], week=[w, t], weekColor=week[1], cells=cells)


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


def make(day, picks, finals, book, out):
    data = day_data(day, picks, finals, book)
    logos = {n: "data:image/svg+xml;base64," + dp.b64((dp.ART / f"hc_{n}.svg").read_bytes(), "x").split(",")[1] for n in {data["logo"], "gold"}}
    page = (ART / "page.html").read_text(encoding="utf-8").replace("@FONT", dp.b64((dp.ART / "font.woff2").read_bytes(), "font/woff2"))
    page = page.replace("@DAY", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")).replace("@LOGO", json.dumps(logos))
    won, total = book[day]
    songs = sorted(ART.glob("up*.mp3" if won * 2 > total else "low*.mp3"))      # a brighter song on a good day, a calmer one otherwise
    song = songs[day.toordinal() % len(songs)]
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


def whop(path, body=None):
    """One call to Whop. The error says what Whop answered, never the key."""
    req = urllib.request.Request(WHOP + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={**AGENT, "Authorization": "Bearer " + os.environ["WHOP_KEY"].strip(), "Api-Version-Date": WHOP_VERSION, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as problem:
        raise RuntimeError(f"Whop answered {problem.code} on {path.split('/')[1]}: {problem.read(300).decode(errors='replace')}") from None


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
        body.update(experience_id="public", account_id=whop("/accounts/me")["id"], visibility="globally_visible")
    whop("/forum_posts", body)


def waiting(sent, graded, today):
    """The posts still to make, oldest day first: [(day, video on Discord?, Whop?)]. Only yesterday and today, so turning this on doesn't post old days."""
    prefix = "test:" if os.environ.get("DISCORD_TEST") else ""
    out = []
    for d in sorted(d for d in graded if d >= today - timedelta(days=1)):
        discord = bool(os.environ.get("DISCORD_TEST") or os.environ.get("DISCORD_RESULTS")) and f"{prefix}{d}-results" in sent and f"{prefix}{d}-video" not in sent
        on_whop = bool((os.environ.get("WHOP_KEY") or "").strip()) and f"{d}-whop" not in sent
        if discord or on_whop:
            out.append((d, discord, on_whop))
    return out


def main():
    with open(HERE / "weather_log.csv", newline="", encoding="utf-8") as f:
        _, book, graded = dp.finished(csv.DictReader(f))
    if "--make" in sys.argv:
        day, out = sys.argv[sys.argv.index("--make") + 1:][:2]
        day = date.fromisoformat(day)
        print("Made", make(day, *graded[day], book, out))
        return
    try:
        sent = json.loads(dp.STATE.read_text())
    except (OSError, ValueError):
        sent = []
    due = waiting(sent, graded, datetime.now(dp.ZoneInfo("America/New_York")).date())
    if "--due" in sys.argv:
        sys.exit(0 if due else 1)
    folder, failed, prefix = HERE / "discord_out", [], "test:" if os.environ.get("DISCORD_TEST") else ""
    folder.mkdir(exist_ok=True)

    def done(key):
        sent.append(key)
        dp.STATE.write_text(json.dumps(sent[-60:], indent=0))
        print("Posted", key, flush=True)

    for d, discord, on_whop in due:
        name, (won, total) = f"High Caller {d:%A} {d:%b} {d.day}", book[d]
        film_ = None
        try:
            film_ = make(d, *graded[d], book, folder / f"{name}.mp4")
        except Exception as problem:
            failed.append("video")
            print(f"Couldn't make the {d} video: {type(problem).__name__}: {str(problem)[:300]}", flush=True)
        if discord and film_:
            try:
                url = os.environ.get("DISCORD_TEST") or os.environ["DISCORD_RESULTS"]
                dp.send(url, f"**{d:%A}, {d:%b} {d.day}: The Video** {won} of {total} right.", film_, name=film_.name.replace(" ", "-"), kind_="video/mp4")
                done(f"{prefix}{d}-video")
            except Exception as problem:                     # never print the link: it is private
                failed.append("Discord")
                print(f"Couldn't post the {d} video: {type(problem).__name__}", flush=True)
        if on_whop:                                          # if the video didn't work out, the picture still goes up
            try:
                markup, height, (_, _, w, t) = dp.results_card(d, *graded[d], book)
                card = dp.picture(markup, height, folder / f"{name}.png")
                whop_post(f"{d:%A}, {d:%b} {d.day}: {won} Of {total} Right", f"Week so far: {w} of {t} ({w / t:.0%}).\n\nSee every pick at https://{dp.SITE}\n\nPast results don't promise future wins. {dp.NOTE}",
                          [card] + ([film_] if film_ else []))
                done(f"{d}-whop")
            except Exception as problem:
                failed.append("Whop")
                print(f"Couldn't post {d} on Whop: {str(problem)[:400]}", flush=True)
    if failed:
        print("Not everything went out:", ", ".join(sorted(set(failed))))
    sys.exit(bool(failed))


if __name__ == "__main__":
    main()
