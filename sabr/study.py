"""Everything around reciting: translations, reciters, similar ayahs, tests, goals, statistics."""
import collections, os, random, re, shutil, subprocess, tempfile, threading, time, urllib.request, wave
from datetime import date, timedelta

import numpy as np

JUZ = [(1, 1), (2, 142), (2, 253), (3, 93), (4, 24), (4, 148), (5, 82), (6, 111), (7, 88), (8, 41), (9, 93), (11, 6), (12, 53),
       (15, 1), (17, 1), (18, 75), (21, 1), (23, 1), (25, 21), (27, 56), (29, 46), (33, 31), (36, 28), (39, 32), (41, 47),
       (46, 1), (51, 31), (58, 1), (67, 1), (78, 1)]
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
TEXTS = "https://raw.githubusercontent.com/risan/quran-json/dfc8819e08ee3f10a800132375729cc6ac46202c/data/"
AUDIO = "https://everyayah.com/data/"


def write_whole(path, data):
    """Write a file so that a crash or full disk never leaves half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as f:
        try: f.write(data)
        except OSError: f.close(); os.unlink(f.name); raise
    os.replace(f.name, path)


def fetch(url, path):
    """Download once, then use the saved copy."""
    if not path.exists():
        request = urllib.request.Request(url, headers={"User-Agent": "sabr"})
        with urllib.request.urlopen(request, timeout=30) as r: write_whole(path, r.read())
    return path


# ---------------------------------------------------------------- scopes: "juz 30", "36", "yasin", "2:1-50"

def all_ayahs(quran): return [(s, a) for s, su in enumerate(quran, 1) for a in range(1, len(su["ayahs"]) + 1)]


def scope(quran, text, find_surahs):
    """Turn words into (name, [(surah, ayah)]), or None."""
    text = text.strip().lower()
    if m := re.fullmatch(r"juz\s*(\d+)", text):
        n = int(m[1])
        if not 1 <= n <= 30: return None
        every = all_ayahs(quran)
        return f"Juz {n}", every[every.index(JUZ[n - 1]):every.index(JUZ[n]) if n < 30 else None]
    if m := re.fullmatch(r"(\d+)\s*:\s*(\d+)\s*-\s*(\d+)", text):
        s, a, b = map(int, m.groups())
        if 1 <= s <= 114 and 1 <= a <= b <= len(quran[s - 1]["ayahs"]):
            return f"{quran[s - 1]['name']} {a}-{b}", [(s, k) for k in range(a, b + 1)]
        return None
    found = find_surahs(text) if text else []
    if not found: return None
    s, a = found[0]
    return quran[s - 1]["name"], [(s, k) for k in range(a, len(quran[s - 1]["ayahs"]) + 1)]


# ---------------------------------------------------------------- similar ayahs (mutashabihat)

class Similar:
    """Other places that share a run of three or more words with an ayah."""

    def __init__(self, quran, letters):
        self.words = {(s, a): [letters(w[0]) for w in ws] for s, su in enumerate(quran, 1) for a, ws in enumerate(su["ayahs"], 1)}
        self.index = collections.defaultdict(set)
        for ref, ws in self.words.items():
            for i in range(len(ws) - 2): self.index[tuple(ws[i:i + 3])].add(ref)

    def find(self, ref, limit=30):
        """[(ref, longest shared run in words)], longest first."""
        ws, runs = self.words[ref], collections.Counter()
        near = {r for i in range(len(ws) - 2) for r in self.index[tuple(ws[i:i + 3])]} - {ref}
        for r in near:
            row = [0] * (len(ws) + 1)
            for x in self.words[r]:
                row = [0] + [row[k] + 1 if x == ws[k] else 0 for k in range(len(ws))]
                runs[r] = max(runs[r], max(row))
        return sorted(runs.items(), key=lambda x: (-x[1], x[0]))[:limit]


# ---------------------------------------------------------------- playing sound

def player():
    for cmd in (["mpv", "--no-video", "--really-quiet"], ["ffplay", "-nodisp", "-autoexit", "-loglevel", "error"], ["pw-play"], ["paplay"]):
        if shutil.which(cmd[0]): return cmd
    raise RuntimeError("Nothing here can play sound. Install mpv.")


class Reciter:
    """Plays ayahs one after another, each `repeat` times, keeping downloads for offline use."""

    def __init__(self, folder, on_ayah, on_end, command=None):
        self.folder, self.on_ayah, self.on_end, self.command = folder, on_ayah, on_end, command
        self.stopping, self.proc = False, None

    def file(self, reciter, s, a):
        name = f"{s:03d}{a:03d}.mp3"
        return fetch(f"{AUDIO}{reciter}/{name}", self.folder / reciter / name)

    def play(self, reciter, refs, repeat):
        def run():
            problem = ""
            try:
                command = self.command or player()
                for k, ref in enumerate(refs):
                    path = self.file(reciter, *ref)
                    if k + 1 < len(refs): threading.Thread(target=self._ahead, args=(reciter, refs[k + 1]), daemon=True).start()
                    for _ in range(repeat):
                        if self.stopping: return
                        self.on_ayah(ref)
                        self._run([*command, str(path)])
            except Exception as e:
                if not self.stopping: problem = f"Could not play: {e}"
            finally:
                if not self.stopping: self.on_end(problem)
        threading.Thread(target=run, daemon=True).start()
        return self

    def _ahead(self, reciter, ref):
        try: self.file(reciter, *ref)
        except Exception: pass          # tried again, and reported, when its turn comes

    def _run(self, command):
        self.proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        if self.stopping: self.proc.terminate()
        _, err = self.proc.communicate()
        if self.proc.returncode and not self.stopping:
            raise RuntimeError((err.decode(errors="replace").strip() or "the player failed").splitlines()[-1])

    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None: self.proc.terminate()


# ---------------------------------------------------------------- recordings of mistakes

class Clips:
    """Your own voice at each mistake, kept only on this computer."""
    KEEP = 200

    def __init__(self, folder): self.folder = folder

    def save(self, audio):
        path = self.folder / f"{time.time_ns()}.wav"
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as f:
            f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
            f.writeframes((np.clip(audio, -1, 1) * 32767).astype(np.int16).tobytes())
        for old in sorted(self.folder.glob("*.wav"))[:-self.KEEP]: old.unlink()
        return path.name

    def clear(self):
        for f in self.folder.glob("*.wav"): f.unlink()


# ---------------------------------------------------------------- goals, statistics, tests

def parse_goal(quran, text, find_surahs):
    """'20 ayahs daily', 'kahf friday', 'juz 30 daily' -> {"what", "when", ...} or None."""
    words = text.lower().replace("every", " ").split()
    if len(words) < 2: return None
    when = "daily" if words[-1] in ("day", "daily") else next((d for d in DAYS if len(words[-1]) >= 3 and d.startswith(words[-1])), None)
    if not when: return None
    what = " ".join(words[:-1])
    if m := re.fullmatch(r"(\d+) ayahs?", what):
        return {"what": f"{int(m[1])} ayahs", "when": when, "count": int(m[1])} if int(m[1]) else None
    got = scope(quran, what, find_surahs)
    return got and {"what": got[0], "when": when, "scope": what}


def goal_progress(goal, done, quran, find_surahs):
    """(ayahs done today, ayahs needed)"""
    if "count" in goal: return min(len(done), goal["count"]), goal["count"]
    refs = scope(quran, goal["scope"], find_surahs)[1]
    return sum(f"{s}:{a}" in done for s, a in refs), len(refs)


def due(goal, day): return goal["when"] == "daily" or goal["when"] == DAYS[day.weekday()]


def badges(data, best, quran):
    known = data["known"]
    whole = [su["name"] for s, su in enumerate(quran, 1) if all(f"{s}:{a}" in known for a in range(1, len(su["ayahs"]) + 1))]
    words = sum(data["days"].values())
    return [(name, have >= need, f"{min(have, need)}/{need}") for name, have, need in (
        ("First steps: 100 words", words, 100), ("Steady: 1,000 words", words, 1000), ("Ocean: 10,000 words", words, 10000),
        ("3-day streak", best, 3), ("7-day streak", best, 7), ("30-day streak", best, 30), ("40-day streak", best, 40),
        ("First surah without a mistake", len(whole), 1), ("10 surahs without a mistake", len(whole), 10),
        ("Al-Mulk without a mistake", int("Al-Mulk" in whole), 1), ("First test passed", data["tests"], 1))]


def best_streak(days):
    best = run = 0; last = None
    for d in sorted(map(date.fromisoformat, days)):
        run = run + 1 if last and d - last == timedelta(1) else 1
        best, last = max(best, run), d
    return best


def test_rounds(quran, refs, rounds=5, length=3, rng=random):
    """[(cue ayah, first ayah to recite, last ayah to recite)]: recite what comes after the cue."""
    refs = set(refs)
    cues = [(s, a) for s, a in refs if a < len(quran[s - 1]["ayahs"]) and ((s, a + 1) in refs or len(refs) == 1)]
    rng.shuffle(cues)
    return [((s, a), a + 1, min(a + length, len(quran[s - 1]["ayahs"]))) for s, a in cues[:rounds]]


def suggested(data):
    """Ayahs just before the ones you slip on most, weakest first."""
    weak = collections.Counter(x["ref"] for x in data["log"] if x["ref"] in data["revise"])
    weak.update(data["revise"].keys())
    out = []
    for ref, _ in weak.most_common(20):
        s, a = map(int, ref.split(":"))
        if a > 1: out += [(s, a - 1), (s, a)]
    return out
