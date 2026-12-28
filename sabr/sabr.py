#!/usr/bin/env python3
"""Sabr: recite the Quran from memory in your terminal and see which words slipped. Runs offline."""
import base64, collections, difflib, io, json, os, re, select, shutil, signal, subprocess, sys, tempfile
import fcntl, struct, termios, threading, time, tty
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

sys.path.insert(0, str(Path(__file__).resolve().parent / "tools"))
from build_words import plain

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "sabr"
RATE = 16000
OK, NEAR, WRONG, PEEK = "ok", "near", "wrong", "peek"

# ---------------------------------------------------------------- matching

OPENINGS = [plain(p) for p in ("أعوذ بالله من الشيطان الرجيم", "بسم الله الرحمن الرحيم")]


def drop_openings(heard, phrases):
    """Remove a leading isti'adha / basmala, which are recited but are not part of the ayah."""
    for phrase in phrases:
        best = max(((difflib.SequenceMatcher(None, "".join(heard[:k]), phrase, False).ratio(), k)
                    for k in range(1, len(heard) + 1)), default=(0, 0))
        if best[0] >= 0.8:
            heard = heard[best[1]:]
    return heard


def align(heard, words, pos, ayah, back=12, ahead=300):
    """Match heard letters to the expected words near `pos`.

    Works on letters, not words, so it does not matter where the recogniser puts spaces.
    Returns (first word, last word, {word: wrong letters}, last word complete?) or None if unrecognisable.
    """
    lo = max(0, pos - back)
    ref, owner, starts = [], [], {}          # starts: letter offset -> word
    p0 = 0
    for w in range(lo, len(words)):
        if w == pos: p0 = len(ref)
        if len(ref) > p0 + len(heard) + ahead and w > pos: break
        starts[len(ref)] = w
        ref += words[w]; owner += [w] * len(words[w])
    n, m = len(heard), len(ref)
    if not n or not m or pos >= len(words): return None
    INF = 10**6
    # Restarting a few words back is normal. Jumping ahead has to be earned, least of all to a new ayah.
    row = [INF] * (m + 1)
    for j, w in starts.items():
        leap = 3.5 + (j - p0) / 40 if ayah[w] != ayah[w - 1] else 8 + (j - p0) / 10
        row[j] = 0 if j == p0 else 1.5 if j < p0 else min(j - p0, leap)
    rows = [row]
    for h in heard:
        prev, row = row, [row[0] + 1]
        for j in range(1, m + 1):
            row.append(min(prev[j - 1] + (h != ref[j - 1]), prev[j] + 1, row[j - 1] + 1))
        rows.append(row)
    j = end = min(range(m + 1), key=lambda k: row[k])
    i, hits, errs = n, 0, collections.Counter()
    while i:
        here = rows[i][j]
        if j and here == rows[i - 1][j - 1] + (heard[i - 1] != ref[j - 1]):
            if heard[i - 1] == ref[j - 1]: hits += 1
            else: errs[owner[j - 1]] += 1
            i, j = i - 1, j - 1
        elif j and here == rows[i][j - 1] + 1:
            errs[owner[j - 1]] += 1; j -= 1
        else:
            errs[owner[max(j - 1, 0)] if j not in starts else owner[min(j, m - 1)]] += 1; i -= 1
    if hits < n * 0.55 or end <= j: return None
    first, last = owner[j], owner[end - 1]
    tail = sum(1 for k in range(end, m) if owner[k] == last)
    errs[last] += tail
    return first, last, errs, not tail


class Session:
    """What has been recited so far, for one surah from one ayah onwards."""

    def __init__(self, quran, surah, ayah=1):
        self.surah, self.name = surah, quran[surah - 1]["name"]
        self.shown, self.words, self.ayah = [], [], []
        for a, ws in enumerate(quran[surah - 1]["ayahs"], 1):
            for shown, spoken in ws:
                self.shown.append(shown); self.words.append(plain(spoken)); self.ayah.append(a)
        self.start = self.pos = self.ayah.index(ayah)
        self.state, self.slips, self.live = {}, set(), set()
        self.openings = OPENINGS[:1] if (surah, ayah) == (1, 1) else OPENINGS

    @property
    def done(self): return self.pos >= len(self.words)

    def _align(self, text):
        heard = [w for w in map(plain, text.split()) if w]
        if not self.state: heard = drop_openings(heard, self.openings)
        return heard, align("".join(heard), self.words, self.pos, self.ayah)

    def preview(self, text):
        """While reciting: only reveal words already right; mistakes wait for the pause."""
        _, hit = self._align(text)
        self.live = {w for w in range(hit[0], hit[1] + 1) if w >= self.pos and not hit[2][w]} if hit else set()

    def commit(self, text, cut=False):
        """After a pause: judge every word. Returns False if speech was heard but not recognised."""
        self.live = set()
        heard, hit = self._align(text)
        if not heard: return True
        if not hit: return False
        first, last, errs, _ = hit
        if cut and errs[last]: last -= 1   # audio was cut mid-word, so judge it next time
        for w in range(self.pos, first): self._mark(w, WRONG)
        for w in range(first, last + 1):
            bad = errs[w] / len(self.words[w])
            self._mark(w, OK if not bad else NEAR if bad <= 0.34 else WRONG)
        self.pos = max(self.pos, last + 1)
        return True

    def _mark(self, w, state):
        if w < self.pos:                    # a repeat can fix a word, never spoil one
            if state == OK: self.state[w] = OK
            return
        self.state[w] = state
        if state in (WRONG, PEEK): self.slips.add(w)

    def peek(self):
        if not self.done:
            self._mark(self.pos, PEEK); self.pos += 1

    def jump(self, step):
        """Move to the start of a neighbouring ayah when tracking and reciter disagree."""
        here = self.ayah[min(self.pos, len(self.ayah) - 1)]
        target = min(max(here + step, 1), self.ayah[-1])
        self.pos, self.live = self.ayah.index(target), set()
        for w in [w for w in self.state if w >= self.pos]: del self.state[w]
        self.slips = {w for w in self.slips if w < self.pos}

    def summary(self):
        judged = len(self.state)
        clean = sum(1 for w in self.state if w not in self.slips)
        slipped = collections.Counter(self.ayah[w] for w in self.slips)
        return judged, clean, slipped


class Finder:
    """Find where in the Quran a recited snippet comes from, by voting on shared 4-letter runs."""

    def __init__(self, quran):
        self.where, self.text = [], ""
        parts = []
        for s, surah in enumerate(quran, 1):
            for a, ws in enumerate(surah["ayahs"], 1):
                t = "".join(plain(w[1]) for w in ws)
                parts.append(t); self.where += [(s, a)] * len(t)
        self.text = "".join(parts)
        self.index = collections.defaultdict(list)
        for i in range(len(self.text) - 3): self.index[self.text[i:i + 4]].append(i)

    def find(self, text, limit=6):
        q = "".join(drop_openings([w for w in map(plain, text.split()) if w], OPENINGS[:1]))
        votes = collections.Counter()
        for i in range(len(q) - 3):
            for p in self.index.get(q[i:i + 4], ()): votes[(p - i) // 6] += 1
        scored = []
        for b, _ in votes.most_common(60):
            at = max(b * 6, 0)
            near = self.text[at:at + len(q) + 6]
            blocks = difflib.SequenceMatcher(None, q, near, False).get_matching_blocks()
            score = sum(x.size for x in blocks) / len(q)
            if score >= 0.6: scored.append((-score, self.where[min(at + blocks[0].b, len(self.where) - 1)]))
        out = []
        for _, ref in sorted(scored):
            if ref not in out: out.append(ref)
        return out[:limit]

# ---------------------------------------------------------------- listening


def recorder_command():
    """Whichever recorder the desktop already has, writing raw 16 kHz mono to stdout."""
    for cmd in (["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=100"],
                ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1"],
                ["ffmpeg", "-v", "error", "-f", "pulse", "-i", "default", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]):
        if shutil.which(cmd[0]): return cmd
    raise RuntimeError("No recorder found. Install pulseaudio-utils (parec) or alsa-utils (arecord).")


def load_model():
    from faster_whisper import WhisperModel
    folder = DATA / "model"
    if not (folder / "model.bin").exists():
        raise RuntimeError("The speech model is missing. Run install.sh again.")
    model = WhisperModel(str(folder), device="cpu", compute_type="int8", local_files_only=True)

    def transcribe(audio, beam):
        segments, _ = model.transcribe(audio, language="ar", beam_size=beam, temperature=0,
                                       condition_on_previous_text=False, without_timestamps=True)
        return " ".join(s.text for s in segments)
    return transcribe


def speech_spans(audio):
    from faster_whisper.vad import VadOptions, get_speech_timestamps
    return get_speech_timestamps(audio, VadOptions(min_silence_duration_ms=500, speech_pad_ms=150))


class Listener:
    """Records, splits at pauses, and calls on_live(text) and on_final(text, cut)."""
    PAUSE, LONGEST = int(0.8 * RATE), 24 * RATE

    def __init__(self, transcribe, on_live, on_final, on_error, command=None):
        self.transcribe, self.on_live, self.on_final, self.on_error = transcribe, on_live, on_final, on_error
        self.command, self.level, self.stopping = command, 0.0, False
        self.chunks, self.lock, self.proc = [], threading.Lock(), None
        self.ended = False

    def start(self):
        self.proc = subprocess.Popen(self.command or recorder_command(), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=self._guard, daemon=True).start()
        return self

    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None: self.proc.terminate()

    def _read(self):
        while data := self.proc.stdout.read(RATE // 10 * 2):
            chunk = np.frombuffer(data[:len(data) // 2 * 2], np.int16).astype(np.float32) / 32768
            if not len(chunk): continue
            self.level = float(np.sqrt(np.mean(chunk ** 2)))
            with self.lock: self.chunks.append(chunk)
        if not self.stopping:
            err = self.proc.stderr.read().decode(errors="replace").strip()
            if err or self.proc.wait(): self.on_error(f"Microphone stopped: {(err or 'no details').splitlines()[-1]}")
        self.ended = True

    def _guard(self):
        try: self._work()
        except Exception as e: self.on_error(f"Listening stopped: {e}")

    def _work(self):
        audio, tried = np.zeros(0, np.float32), 0
        while not self.stopping:
            with self.lock: new, self.chunks = self.chunks, []
            if new: audio = np.concatenate([audio, *new])
            elif self.ended:
                if len(audio) and speech_spans(audio): self.on_final(self.transcribe(audio, 5), False)
                return
            if not new or len(audio) < RATE // 2:
                time.sleep(0.05); continue
            spans = speech_spans(audio)
            if not spans:
                audio, tried = audio[-RATE // 2:], 0
                time.sleep(0.05); continue
            end = min(spans[-1]["end"], len(audio))
            if len(audio) - end >= self.PAUSE:
                text = self.transcribe(audio[:end], 5)
                if self.stopping: return
                self.on_final(text, False)
                audio, tried = audio[end:], 0
            elif len(audio) >= self.LONGEST:
                cut = self._quietest(audio)
                text = self.transcribe(audio[:cut], 5)
                if self.stopping: return
                self.on_final(text, True)
                audio, tried = audio[cut:], 0
            elif len(audio) - tried >= RATE:
                tried = len(audio)
                text = self.transcribe(audio, 1)
                if self.stopping: return
                self.on_live(text)
            else: time.sleep(0.05)

    @staticmethod
    def _quietest(audio):
        """Nobody paused for 24 s: cut at the quietest fifth of a second in the last five."""
        step, tail = RATE // 5, len(audio) - 5 * RATE
        power = [float(np.mean(audio[i:i + step] ** 2)) for i in range(tail, len(audio) - step, step)]
        return tail + int(np.argmin(power)) * step + step // 2

# ---------------------------------------------------------------- saved progress


class Progress:
    def __init__(self, path=None):
        self.path = path or DATA / "progress.json"
        self.data = {"revise": {}, "days": {}, "last": {}}
        if self.path.exists():
            try: self.data.update(json.loads(self.path.read_text()))
            except ValueError: self.path.rename(self.path.with_suffix(".broken"))   # keep it, never overwrite

    def record(self, session):
        judged, clean, slipped = session.summary()
        if not judged: return
        for w in session.state:
            ref = f"{session.surah}:{session.ayah[w]}"
            whole = all(k in session.state for k in range(len(session.ayah)) if session.ayah[k] == session.ayah[w])
            if whole and not slipped[session.ayah[w]]: self.data["revise"].pop(ref, None)
        for a, n in slipped.items(): self.data["revise"][f"{session.surah}:{a}"] = n
        today = date.today().isoformat()
        self.data["days"][today] = self.data["days"].get(today, 0) + judged
        self.data["last"][str(session.surah)] = [clean, judged, today]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", dir=self.path.parent, delete=False) as f: json.dump(self.data, f)
        os.replace(f.name, self.path)

    def streak(self):
        day, n = date.today(), 0
        if day.isoformat() not in self.data["days"]: day -= timedelta(1)
        while day.isoformat() in self.data["days"]: n, day = n + 1, day - timedelta(1)
        return n

# ---------------------------------------------------------------- drawing

BG, PANEL, INK, DIM = (14, 28, 27), (27, 47, 45), (243, 234, 215), (138, 160, 152)
GOLD, RED, AMBER = (222, 184, 104), (255, 128, 108), (245, 200, 80)


def paint(text, color=INK, bg=BG, bold=False):
    return f"\x1b[{'1;' if bold else '22;'}38;2;{';'.join(map(str, color))};48;2;{';'.join(map(str, bg))}m{text}"


class Page:
    """Typesets the ayahs as an image: terminals cannot lay out Quranic script correctly themselves."""

    def __init__(self, session, width, height, cell):
        self.s, self.w, self.h = session, width, height
        size = max(22, int(cell * 1.75))
        self.font = ImageFont.truetype(str(HERE / "AmiriQuran-Regular.ttf"), size, layout_engine=ImageFont.Layout.RAQM)
        self.step, self.pad = int(size * 2.15), size
        gap, x, line = size * 0.32, 0, 0
        self.place, self.marks = {}, []          # word -> (line, right edge, width)
        room = width - 2 * self.pad
        for w in range(session.start, len(session.shown)):
            wide = self.font.getlength(session.shown[w], direction="rtl", language="ar")
            if x and x + wide > room: x, line = 0, line + 1
            self.place[w] = (line, width - self.pad - x, wide)
            x += wide + gap
            if w + 1 == len(session.ayah) or session.ayah[w + 1] != session.ayah[w]:
                mark = "\u06dd" + "".join(chr(0x660 + int(d)) for d in str(session.ayah[w]))
                wide = self.font.getlength(mark, direction="rtl", language="ar")
                if x + wide > room: x, line = 0, line + 1
                self.marks.append((line, width - self.pad - x, mark))
                x += wide + gap
        self.lines = line + 1

    def png(self, hidden):
        s, fit = self.s, max(1, self.h // self.step)
        here = max([s.pos, *(w + 1 for w in s.live)])
        first = self.place.get(min(here, len(s.shown) - 1), (0,))[0]
        top = min(max(0, first - fit // 2), max(0, self.lines - fit))
        im = Image.new("RGB", (self.w, self.h), BG); d = ImageDraw.Draw(im)
        base = lambda line: (line - top) * self.step + int(self.step * 0.66)
        for w, (line, right, wide) in self.place.items():
            if not top <= line < top + fit: continue
            y, state = base(line), OK if w in s.live else s.state.get(w)
            if state is None and hidden:
                box = (right - wide, y - self.step * 0.27, right, y + self.step * 0.05)
                d.rounded_rectangle(box, self.step * 0.09, fill=PANEL, outline=GOLD if w == here else None, width=2)
                continue
            color = {OK: INK, NEAR: AMBER, WRONG: RED, PEEK: DIM}.get(state, DIM if not hidden else INK)
            d.text((right, y), s.shown[w], fill=GOLD if state is None and w == here else color,
                   font=self.font, anchor="rs", direction="rtl", language="ar")
            under = y + int(self.step * 0.24)
            if state == WRONG: d.line((right - wide, under, right, under), fill=RED, width=3)
            if state == NEAR:
                for x in range(int(right - wide), int(right), 9): d.line((x, under, x + 4, under), fill=AMBER, width=3)
        for line, right, mark in self.marks:
            if top <= line < top + fit:
                d.text((right, base(line)), mark, fill=GOLD, font=self.font, anchor="rs", direction="rtl", language="ar")
        out = io.BytesIO(); im.save(out, "PNG", compress_level=1)
        return out.getvalue()

# ---------------------------------------------------------------- the app


def simple_name(s):
    s = re.sub(r"[^a-z0-9]", "", s.lower())
    return s.replace("aa", "a").replace("ee", "i").replace("oo", "u").replace("ou", "u").rstrip("h")


def filter_surahs(quran, query):
    """'2:255', '36', 'yasin' or 'the cow' -> [(surah, ayah)]"""
    if m := re.fullmatch(r"\s*(\d+)(?:[\s:]+(\d*))?\s*", query):
        s, a = int(m[1]), int(m[2] or 1)
        return [(s, a)] if 1 <= s <= 114 and 1 <= a <= len(quran[s - 1]["ayahs"]) else []
    q = simple_name(query)
    return [(i, 1) for i, s in enumerate(quran, 1) if q in simple_name(s["name"]) or q in simple_name(s["meaning"])]


class App:
    def __init__(self, quran, progress, model=None, command=None):
        self.quran, self.progress, self.command = quran, progress, command
        self.transcribe, self.model_error = model, None
        self.finder = self.session = self.listener = self.page = None
        self.screen, self.query, self.at, self.note, self.hidden = "pick", "", 0, "", True
        self.rows, self.lock, self.dirty, self.image = [], threading.RLock(), True, 1
        self.refresh()
        if not model: threading.Thread(target=self._load, daemon=True).start()

    def _load(self):
        try: self.transcribe = load_model()
        except Exception as e: self.model_error = str(e)
        self.dirty = True

    # -- lists
    def refresh(self):
        if self.screen == "revise":
            self.rows = sorted(tuple(map(int, k.split(":"))) for k in self.progress.data["revise"])
        elif self.screen == "pick": self.rows = filter_surahs(self.quran, self.query)
        self.at = min(self.at, max(0, len(self.rows) - 1)); self.dirty = True

    def show(self, screen, note=""):
        self.screen, self.at, self.note = screen, 0, note
        self.page = None
        self.refresh()

    # -- microphone
    def listen(self, live, final):
        if not self.transcribe:
            self.note = self.model_error or "Still loading the speech model, one moment."; return
        self.hush()
        def locked(fn):
            def run(*a):
                with self.lock: fn(*a); self.dirty = True
            return run
        try: self.listener = Listener(self.transcribe, locked(live), locked(final), locked(self.trouble), self.command).start()
        except (RuntimeError, OSError) as e: self.trouble(str(e))

    def trouble(self, message): self.note = message; self.hush()

    def hush(self):
        if self.listener: self.listener.stop()
        self.listener = None

    # -- reciting
    def recite(self, surah, ayah):
        self.session = Session(self.quran, surah, ayah)
        self.show("recite"); self.resume()

    def resume(self):
        s = self.session
        def final(text, cut):
            if s is not self.session or self.screen != "recite": return
            self.note = "" if s.commit(text, cut) else "Didn't catch that. Repeat from the gold word."
            if s.done: self.finish()
        def live(text):
            if s is self.session: s.preview(text)
        self.listen(live, final)

    def finish(self):
        self.hush()
        if not self.session.state: return self.show("pick")
        note = ""
        try: self.progress.record(self.session)
        except OSError as e: note = f"Could not save progress: {e}"
        self.show("summary", note)

    def search(self):
        self.rows = []; self.show("search"); self.rows = []
        def final(text, cut):
            if self.screen != "search": return
            self.finder = self.finder or Finder(self.quran)
            self.rows, self.at = self.finder.find(text), 0
            self.note = "" if self.rows else "No match. Recite a little more."
        self.listen(lambda text: None, final)

    # -- keys
    def key(self, k):
        self.dirty = True
        if k == "ctrl-c": raise KeyboardInterrupt
        if self.screen == "recite":
            s = self.session
            if k == "esc": self.finish()
            elif k in (" ", "s"):
                if self.listener: self.hush(); s.live = set()
                else: self.note = ""; self.resume()
            elif k == "h": self.hidden = not self.hidden
            elif k == "p":
                s.peek()
                if s.done: self.finish()
            elif k in ("left", "right"): s.jump(1 if k == "left" else -1)
            elif k == "r": self.recite(s.surah, s.ayah[s.start])
        elif self.screen == "summary":
            if k == "r": self.recite(self.session.surah, self.session.ayah[self.session.start])
            elif k in ("esc", "enter"): self.show("pick")
        elif k in ("up", "down"): self.at = max(0, min(len(self.rows) - 1, self.at + (1 if k == "down" else -1)))
        elif k in ("pgup", "pgdn"): self.at = max(0, min(len(self.rows) - 1, self.at + (10 if k == "pgdn" else -10)))
        elif k == "enter":
            if self.rows:
                ref = self.rows[self.at]; self.hush(); self.recite(*ref)
        elif k == "esc":
            if self.screen == "pick" and not self.query: raise KeyboardInterrupt
            self.hush(); self.query = ""; self.show("pick")
        elif self.screen == "pick":
            if k == "tab": self.search()
            elif k == "ctrl-r": self.show("revise")
            elif k == "backspace": self.query = self.query[:-1]; self.at = 0; self.refresh()
            elif len(k) == 1 and k.isprintable(): self.query += k; self.at = 0; self.refresh()

    # -- screen
    def status(self):
        if self.model_error: return paint(self.model_error, RED)
        if not self.transcribe: return paint("loading speech model", DIM)
        if not self.listener: return paint("mic off", DIM)
        bars = min(8, int(self.listener.level ** 0.5 * 16))
        return paint("listening ", GOLD) + paint("▮" * bars, GOLD) + paint("▯" * (8 - bars), DIM)

    def draw(self, cols, rows, cw, ch):
        """Returns (text lines, png or None)."""
        out, png = [""] * rows, None
        side = "  "
        out[1], s = self.header(), self.session
        if self.screen == "recite":
            keys = [("s", "pause" if self.listener else "recite"), ("h", "show text" if self.hidden else "hide text"),
                    ("p", "peek"), ("←", "next ayah"), ("→", "previous"), ("r", "restart"), ("esc", "finish")]
            size = (cols * cw, (rows - 6) * ch)
            if not self.page or (self.page.w, self.page.h) != size or self.page.s is not s: self.page = Page(s, *size, ch)
            png = self.page.png(self.hidden)
        elif self.screen == "summary":
            keys = [("r", "again"), ("enter", "surah list")]
            judged, clean, slipped = s.summary()
            near = sum(1 for v in s.state.values() if v == NEAR)
            out[4] = side + paint(f"{clean} of {judged} words from memory", bold=True)
            out[5] = side + paint(f"{len(s.slips)} missed or wrong, {near} to double-check, {self.progress.streak()}-day streak", DIM)
            out[7] = side + paint("Ayahs to revise" if slipped else "Nothing to revise here.", GOLD)
            for i, (a, n) in enumerate(sorted(slipped.items())[:max(0, rows - 12)]):
                out[8 + i] = side + paint(f"{s.surah}:{a}".ljust(9)) + paint(f"{n} word{'s' * (n > 1)}", RED)
        else:
            if self.screen == "pick":
                keys = [("enter", "recite"), ("tab", "find by voice"), ("ctrl+r", "revise"), ("esc", "quit")]
                out[3] = side + paint("› ", GOLD) + (paint(self.query) if self.query else paint("surah name, number, or 2:255", DIM))
            else:
                keys = [("enter", "recite from here"), ("esc", "back")]
                empty = "Recite any part of an ayah." if self.screen == "search" else "No ayahs to revise yet."
                title = "Ayahs you slipped on" if self.screen == "revise" else "Matches"
                out[3] = side + paint(title if self.rows else empty, GOLD)
            fit = rows - 9; top = max(0, min(self.at - fit // 2, len(self.rows) - fit))
            for i, (n, a) in enumerate(self.rows[top:top + fit]):
                su, on = self.quran[n - 1], top + i == self.at
                bg, last = PANEL if on else BG, self.progress.data["last"].get(str(n))
                ref = f"{n}:{a}" if self.screen != "pick" or a > 1 else str(n)
                info = f"{len(su['ayahs'])} ayahs"
                if last and self.screen == "pick": info += f", last {round(100 * last[0] / last[1])}%"
                room = max(0, cols - 4 - 8 - 18)
                out[5 + i] = side + paint(ref.rjust(7) + " ", GOLD if on else DIM, bg) + paint(su["name"][:17].ljust(18), INK, bg, on) \
                    + paint(f"{su['meaning']}  ({info})"[:room].ljust(room), DIM, bg)
            if self.screen == "pick" and not self.rows: out[5] = side + paint("No surah matches that.", DIM)
        if self.note: out[rows - 3] = side + paint(self.note[:cols - 4], AMBER)
        line, used = side, 2
        for k, label in keys:
            if used + len(k) + len(label) + 4 > cols: break
            line += paint(k, INK) + paint(f" {label}   ", DIM); used += len(k) + len(label) + 4
        out[rows - 2] = line
        return out, png

    def render(self, size):
        cols, rows, cw, ch = size
        if cols < 50 or rows < 14:
            return "\x1b[?2026h\x1b_Ga=d,d=A,q=2\x1b\\" + paint("") + "\x1b[2J\x1b[HMake the window a little bigger.\x1b[?2026l"
        lines, png = self.draw(*size)
        blank = paint("")
        buf = ["\x1b[?2026h", *(f"\x1b[{i + 1};1H{blank}\x1b[2K{t}" for i, t in enumerate(lines))]
        old, self.image = self.image, 3 - self.image
        if png:
            data = base64.b64encode(png).decode()
            parts = [data[i:i + 4096] for i in range(0, len(data), 4096)]
            buf.append("\x1b[3;1H")
            for i, part in enumerate(parts):
                opts = f"a=T,f=100,i={self.image},p=1,q=2,C=1," if not i else "q=2,"
                buf.append(f"\x1b_G{opts}m={int(i < len(parts) - 1)};{part}\x1b\\")
        buf.append(f"\x1b_Ga=d,d=I,i={old},q=2\x1b\\\x1b[?2026l")
        return "".join(buf)

    def run(self):
        fd, saved = sys.stdin.fileno(), termios.tcgetattr(sys.stdin)
        def resized(*_): self.dirty = True
        signal.signal(signal.SIGWINCH, resized)
        signal.signal(signal.SIGTERM, signal.default_int_handler)
        write = lambda t: (sys.stdout.write(t), sys.stdout.flush())
        try:
            tty.setraw(fd); write("\x1b[?1049h\x1b[?25l")
            ticked = 0
            while True:
                if select.select([fd], [], [], 0.05)[0]:
                    data = os.read(fd, 1024)
                    if not data: return
                    with self.lock:
                        for k in parse_keys(data): self.key(k)
                # The level meter only touches the header, so Arabic is not re-typeset for it.
                if self.dirty:
                    self.dirty = False
                    with self.lock: write(self.render(window()))
                elif self.listener and time.time() - ticked > 0.15:
                    ticked = time.time(); cols, rows, cw, ch = window()
                    if cols >= 50 and rows >= 14:
                        with self.lock: write(f"\x1b[2;1H{paint('')}\x1b[2K{self.header()}")
        except KeyboardInterrupt: pass
        finally:
            self.hush()
            if self.screen == "recite": self.finish()
            write("\x1b_Ga=d,d=A,q=2\x1b\\\x1b[0m\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            if self.note.startswith("Could not save"): print(self.note, file=sys.stderr)

    def header(self):
        head = "  " + paint("sabr", GOLD, bold=True)
        if self.screen not in ("recite", "summary"): return f"{head}   {self.status()}"
        s = self.session; at = min(s.pos, len(s.ayah) - 1)
        return f"{head}   {paint(s.name, bold=True)} {paint(f'{s.surah}:{s.ayah[at]}', DIM)}   {self.status()}"


KEYS = {"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left", "\x1b[5~": "pgup", "\x1b[6~": "pgdn",
        "\r": "enter", "\n": "enter", "\t": "tab", "\x7f": "backspace", "\x08": "backspace", "\x1b": "esc",
        "\x03": "ctrl-c", "\x12": "ctrl-r"}


def parse_keys(data):
    text = data.decode(errors="ignore").replace("\x1bO", "\x1b[")
    return [KEYS.get(t, t) for t in re.findall(r"\x1b\[[0-9;]*[A-Za-z~]|.", text, re.S)]


def window():
    rows, cols, w, h = struct.unpack("HHHH", fcntl.ioctl(sys.stdout, termios.TIOCGWINSZ, b"\0" * 8))
    return cols, rows, (w // cols if w else 9), (h // rows if h else 18)


def main():
    if len(sys.argv) > 1:
        return print("Usage: sabr\nRun it in kitty (or Ghostty). Everything else is on screen.")
    if not (sys.stdin.isatty() and sys.stdout.isatty()): sys.exit("sabr needs an interactive terminal.")
    if os.environ.get("TMUX") or not ("KITTY_WINDOW_ID" in os.environ or re.search("kitty|ghostty", os.environ.get("TERM", ""))):
        sys.exit("sabr draws the Arabic as images, so run it directly in kitty or Ghostty, not inside tmux.")
    if not features.check("raqm"): sys.exit("Arabic shaping needs FriBidi. Install your distro's fribidi (libfribidi0) package.")
    App(json.loads((HERE / "quran.json").read_text(encoding="utf-8"))["surahs"], Progress()).run()


if __name__ == "__main__": main()
