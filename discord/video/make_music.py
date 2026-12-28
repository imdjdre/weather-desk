#!/usr/bin/env python3
"""Makes the songs and sounds for the daily results video. Only needed to change them: the finished mp3s are saved next to this file.
Our own notes, played with the free FluidR3 sounds.  Needs: fluidsynth, fluid-soundfont-gm, ffmpeg, pip install mido numpy scipy"""
import subprocess, tempfile, wave
from pathlib import Path
import mido, numpy as np
HERE, SF, SR = Path(__file__).resolve().parent, "/usr/share/sounds/sf2/FluidR3_GM.sf2", 44100
KICK, SNARE, CLAP, HAT, OPEN, SHAKE = 36, 38, 39, 42, 46, 70
maj, mnr, maj7, mn7 = (0, 4, 7), (0, 3, 7), (0, 4, 7, 11), (0, 3, 7, 10)
# name: tempo, key, chords (steps up from the key, shape), tune instrument, chord instrument, tune (beat in a 4-bar loop, note), drums
SONGS = {
    "up1": (112, 57, [(0, maj), (7, maj), (9, mnr), (5, maj)], 12, 4, [(0, 12), (.75, 16), (1.5, 19), (3, 16), (4, 14), (4.75, 19), (5.5, 23), (7, 19), (8, 21), (8.75, 16), (9.5, 24), (11, 21), (12, 17), (12.75, 21), (13.5, 24), (14.5, 23), (15.25, 19)], "house"),
    "up2": (96, 53, [(0, maj7), (9, mn7), (2, mn7), (7, maj)], 11, 5, [(0, 16), (1.5, 19), (2, 23), (3.5, 19), (4, 16), (5.5, 12), (6, 16), (8, 14), (9.5, 17), (10, 21), (11.5, 17), (12, 19), (13, 23), (14, 26), (15, 23)], "hop"),
    "up3": (120, 50, [(5, maj), (0, maj), (7, maj), (9, mnr)], 46, 0, [(0, 17), (.5, 21), (1, 24), (2, 21), (2.5, 24), (4, 16), (4.5, 19), (5, 24), (6, 19), (8, 14), (8.5, 19), (9, 23), (10, 19), (10.5, 23), (12, 16), (12.5, 21), (13, 24), (14, 21), (15, 16)], "house"),
    "low1": (84, 57, [(0, mn7), (8, maj7), (3, maj), (10, maj)], 4, 89, [(0, 12), (1.5, 15), (3, 19), (4, 15), (6, 12), (8, 10), (9.5, 15), (11, 19), (12, 17), (14, 14)], "hop"),
    "low2": (90, 52, [(0, mnr), (5, mnr), (8, maj), (7, mnr)], 11, 4, [(0, 19), (1, 15), (2.5, 12), (4, 17), (5, 20), (6.5, 17), (8, 15), (9, 20), (10.5, 24), (12, 22), (13.5, 19)], "hop"),
}


def song(name, seconds=36):
    bpm, key, chords, lead, pad, tune, beat = SONGS[name]
    rng, notes = np.random.default_rng(len(name) * bpm), []                      # (start beat, length, channel, note, loudness)
    for b in range(int(seconds * bpm / 240) + 1):
        root, shape = chords[b % 4]
        for n in shape:
            for s in ((0, 3.8),) if beat == "hop" else ((0, .7), (1.5, .7), (3, .9)):
                notes.append((b * 4 + s[0], s[1], 1, key + root % 12 + n, 62))
        low = key - 24 + root % 12
        for s, d in ((0, 1.2), (1.5, .4), (2.5, 1.2)) if beat == "hop" else ((.5, .4), (1.5, .4), (2.5, .4), (3.5, .4)):
            notes.append((b * 4 + s, d, 2, low + (12 if low < 28 else 0), 92))
        if beat == "house":
            drums = [(x, KICK, 100) for x in range(4)] + [(1, CLAP, 72), (3, CLAP, 72)] + [(x + .5, OPEN if x == 3 else HAT, 52) for x in range(4)]
        else:
            drums = [(0, KICK, 104), (1.75, KICK, 74), (2.5, KICK, 92), (1, SNARE, 76), (3, SNARE, 80)] + [(x / 2 + (.07 if x % 2 else 0), HAT, 50 if x % 2 else 62) for x in range(8)]
        drums += [(x / 4, SHAKE, 26 + 8 * (x % 2)) for x in range(16)]
        notes += [(b * 4 + s, .2, 9, n, v + int(rng.integers(-5, 6))) for s, n, v in drums]
    for loop in range(int(seconds * bpm / 960) + 1):
        notes += [(loop * 16 + s, 1, 0, key + n, 84 + int(rng.integers(-6, 7))) for s, n in tune]
    mid, track = mido.MidiFile(ticks_per_beat=480), mido.MidiTrack()
    mid.tracks.append(track)
    track.append(mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm)))
    for ch, prog, vol, room in ((0, lead, 100, 60), (1, pad, 78, 70), (2, 38 if beat == "house" else 33, 104, 10), (9, 0, 100, 25)):
        track += [mido.Message("program_change", channel=ch, program=prog), mido.Message("control_change", channel=ch, control=7, value=vol),
                  mido.Message("control_change", channel=ch, control=91, value=room)]
    events = sorted([(round(s * 480), 1, c, n, v) for s, d, c, n, v in notes] + [(round((s + d) * 480) - 1, 0, c, n, 0) for s, d, c, n, v in notes])
    at = 0
    for when, on, c, n, v in events:
        track.append(mido.Message("note_on" if on else "note_off", channel=c, note=n, velocity=v, time=max(0, when - at)))
        at = max(at, when)
    with tempfile.TemporaryDirectory() as tmp:
        mid.save(f"{tmp}/a.mid")
        subprocess.run(["fluidsynth", "-ni", "-q", "-g", "0.6", "-r", str(SR), "-F", f"{tmp}/a.wav", SF, f"{tmp}/a.mid"], check=True, capture_output=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", f"{tmp}/a.wav", "-t", str(round(960 / bpm * int(seconds * bpm / 960), 4)),      # whole loops, so it can repeat
                        "-af", "loudnorm=I=-17:TP=-2:LRA=9", "-ar", str(SR), "-b:a", "112k", str(HERE / f"{name}.mp3")], check=True)


def sounds():
    t = lambda d: np.arange(int(SR * d)) / SR
    bell = lambda f, d, k: (np.sin(2 * np.pi * f * t(d)) + .35 * np.sin(2 * np.pi * f * 2.76 * t(d)) * np.exp(-t(d) * 12)) * np.exp(-t(d) * k) * np.minimum(1, t(d) * 500)

    def notes(seq, d, k):
        y = np.zeros(int(SR * (d + seq[-1][0])) + 1)
        for s, f in seq:
            x, i = bell(f, d, k), int(s * SR)
            y[i:i + len(x)] += x
        return y
    n, u = np.random.default_rng(1).standard_normal(int(SR * .42)), t(.42) / .42
    soft = np.convolve(n, np.ones(12) / 12, "same") * np.sin(np.pi * u ** .7) ** 2
    made = dict(pop=(notes([(0, 880)], .18, 26), .5), miss=(notes([(0, 233)], .2, 20), .5), whoosh=(soft, .22), soft=(notes([(0, 523.3), (.09, 784)], 1, 5), .4),
                win=(notes([(0, 659.3), (.08, 830.6), (.16, 987.8)], .9, 6), .5), lose=(notes([(0, 311.1), (.16, 233.1)], .8, 6), .5))
    for name, (x, loud) in made.items():
        x = x / abs(x).max() * loud
        with tempfile.TemporaryDirectory() as tmp:
            with wave.open(f"{tmp}/a.wav", "wb") as w:
                w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
                w.writeframes((x * 32767).astype(np.int16).tobytes())
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", f"{tmp}/a.wav", "-b:a", "96k", str(HERE / f"{name}.mp3")], check=True)


if __name__ == "__main__":
    sounds()
    for name in SONGS:
        song(name)
