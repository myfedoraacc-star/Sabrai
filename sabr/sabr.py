#!/usr/bin/env python3
"""Sabr: recite the Quran from memory in your terminal and see which words slipped. Runs offline."""
import base64, collections, io, json, os, queue, re, select, shutil, signal, subprocess, sys
import threading, time
try: import fcntl, struct, termios, tty      # Linux terminal only; the Windows window (winui.py) needs none of them
except ImportError: fcntl = struct = termios = tty = None
from datetime import date, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, features

import harakat, study

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "sabr"
RATE = 16000
OK, NEAR, WRONG, PEEK = "ok", "near", "wrong", "peek"

# ---------------------------------------------------------------- matching

LETTERS = "ءابتثجحخدذرزسشصضطظعغفقكلمنهوي"        # what the speech model can write, in its token order
FOLD = str.maketrans("أإآٱىئؤة", "ااااييوه")


def letters(s):
    """The bare Uthmani letters of a text, spelled the way the speech model spells them."""
    return "".join(c for c in s.translate(FOLD) if c in LETTERS)


def distance(q, ref, start=None):
    """Edit-distance table of q against ref; start[j] is the cost of beginning at ref[j]."""
    m = len(ref)
    steps, codes = np.arange(m + 1), np.array([ord(c) for c in ref], np.int32)
    row = steps.astype(np.float64) if start is None else np.array(start, np.float64)
    rows = [row]
    for c in q:
        new = np.empty(m + 1)
        new[0] = row[0] + 1
        new[1:] = np.minimum(row[:-1] + (codes != ord(c)), row[1:] + 1)
        row = np.minimum.accumulate(new - steps) + steps
        rows.append(row)
    return np.array(rows)


OPENINGS = [letters(p) for p in ("أعوذ بالله من الشيطن الرجيم", "بسم الله الرحمن الرحيم")]


class Heard:
    """Letters the model heard, with how sure it was of each. Built from plain text in tests."""

    def __init__(self, text, sure=None, hint=None):
        self.words = [w for w in map(letters, text.split()) if w]
        self.text = "".join(self.words)
        self.sure = sure if sure is not None else [1.0] * len(self.text)
        self.hint = hint or (lambda i, letter: 0.0)      # chance that `letter` was spoken just before heard letter i
        self.starts = {0}
        for w in self.words: self.starts.add(max(self.starts) + len(w))

    def skip(self, k):
        """Without the first k letters."""
        h = Heard.__new__(Heard)
        h.text, h.sure, h.starts = self.text[k:], self.sure[k:], {s - k for s in self.starts if s >= k}
        h.hint = lambda i, letter: self.hint(i + k, letter)
        h.words = []
        cuts = sorted(h.starts | {0, len(h.text)})
        h.words = [h.text[a:b] for a, b in zip(cuts, cuts[1:])]
        return h

    def part(self, a, b):
        return "".join((" " if i in self.starts and i > a else "") + self.text[i] for i in range(a, b))


def drop_openings(heard, phrases):
    """Remove a leading isti'adha / basmala, which are recited but are not part of the ayah."""
    for phrase in phrases:
        best, cut, text = 0, 0, ""
        for w in heard.words[:8]:
            text += w
            like = 1 - distance(text, phrase)[-1][-1] / max(len(text), len(phrase))
            if like > best: best, cut = like, len(text)
        if best >= 0.7: heard = heard.skip(cut)
    return heard


def align(heard, words, pos, ayah, back=12, ahead=300):
    """Match what was heard to the expected words near `pos`, letter by letter.

    Works on letters, not words, so it does not matter where the model puts spaces.
    Returns (first word, last word, {word: Slip}) or None if it does not resemble the text.
    """
    lo = max(0, pos - back)
    ref, owner, starts = [], [], {}          # starts: letter offset -> word
    p0 = 0
    for w in range(lo, len(words)):
        if w == pos: p0 = len(ref)
        if len(ref) > p0 + len(heard.text) + ahead and w > pos: break
        starts[len(ref)] = w
        ref += words[w]; owner += [w] * len(words[w])
    n, m = len(heard.text), len(ref)
    if not n or not m or pos >= len(words): return None
    # Restarting a few words back is normal. Jumping ahead has to be earned, least of all to a new ayah.
    row = [1e6] * (m + 1)
    for j, w in starts.items():
        leap = 3.5 + (j - p0) / 40 if ayah[w] != ayah[w - 1] else 8 + (j - p0) / 10
        row[j] = 0 if j == p0 else 1.5 if j < p0 else min(j - p0, leap)
    rows = distance(heard.text, ref, row)
    j = end = int(np.argmin(rows[n]))
    i, hits, slips = n, 0, collections.defaultdict(lambda: Slip(n, 0))
    while i:
        here = rows[i][j]
        if j and here == rows[i - 1][j - 1] + (heard.text[i - 1] != ref[j - 1]):
            i, j = i - 1, j - 1
            s = slips[owner[j]]
            s.span(i)
            if heard.text[i] == ref[j]: hits += 1
            else: s.wrong += 1; s.doubt = max(s.doubt, 1 - heard.sure[i], heard.hint(i, ref[j]))
        elif j and here == rows[i][j - 1] + 1:       # an expected letter was not heard
            j -= 1
            s = slips[owner[j]]
            s.wrong += 1; s.doubt = max(s.doubt, heard.hint(i, ref[j]))
        else:                                        # a letter was heard that is not in the text
            i -= 1
            # A new spoken word before the word's first letter is still charged to that word.
            s = slips[owner[min(j, m - 1)] if j in starts else owner[j - 1]]
            s.span(i); s.wrong += 1; s.doubt = max(s.doubt, 1 - heard.sure[i])
    if hits < n * 0.55 or end <= j: return None
    first, last = owner[j], owner[end - 1]
    slips[last].wrong += sum(1 for k in range(end, m) if owner[k] == last)
    for w, s in slips.items():
        if heard.text[s.a:s.b] == words[w]: s.wrong = 0      # right letters, merely aligned oddly
    return first, last, slips


class Slip:
    """How one expected word compares with what was heard."""

    def __init__(self, a, b): self.a, self.b, self.wrong, self.doubt = a, b, 0, 0.0
    def span(self, i): self.a, self.b = min(self.a, i), max(self.b, i + 1)

    @property
    def state(self):
        """Any different letter is a mistake, unless the model itself was unsure what it heard."""
        return OK if not self.wrong else NEAR if self.doubt >= 0.5 else WRONG


def buzz():
    """A short sound for a mistake: the terminal bell (kitty plays it), or a beep on Windows."""
    if os.name == "nt":
        import winsound; winsound.Beep(330, 180)
    else:
        sys.stdout.write("\a"); sys.stdout.flush()


class Session:
    """What has been recited so far, for one surah from one ayah onwards (or up to `last`, after a `cue` ayah)."""

    def __init__(self, quran, surah, ayah=1, last=None, cue=None):
        self.surah, self.name = surah, quran[surah - 1]["name"]
        self.last, self.quiet = last, False          # quiet: keep mistakes back until the summary
        self.shown, self.words, self.ayah = [], [], []
        for a, ws in enumerate(quran[surah - 1]["ayahs"][:last], 1):
            for shown, _ in ws:
                self.shown.append(shown); self.words.append(letters(shown)); self.ayah.append(a)
        self.start = self.pos = self.ayah.index(ayah)
        self.state, self.said, self.slips, self.live, self.last_slip = {}, {}, set(), {}, None
        self.vowels, self.clips, self.heard_at = set(), {}, None      # harakat slips, recordings, words of the last phrase
        self.lengths, self.stray = set(), None                       # length slips; word blamed for speech that fit nowhere
        self.stuck = False                                           # do not go on past a mistake until it is recited right
        self.from_memory, self.first = True, self.ayah.index(cue) if cue else self.start
        self.openings = OPENINGS[:1] if (surah, ayah) == (1, 1) else OPENINGS

    @property
    def done(self): return self.pos >= len(self.words)

    def _align(self, heard):
        if isinstance(heard, str): heard = Heard(heard)
        if not self.state: heard = drop_openings(heard, self.openings)
        return heard, align(heard, self.words, self.pos, self.ayah)

    def preview(self, heard):
        """While reciting: judge finished words at once; the last two may still change, so only show them if right."""
        heard, hit = self._align(heard)
        self.live = {}
        if not hit: return
        first, last, slips = hit
        for w in range(self.pos, last + 1):
            state = slips[w].state if w >= first else WRONG
            if state == OK or w <= last - 2:
                self.live[w] = state
                if state != OK: self.said[w] = heard.part(slips[w].a, slips[w].b) if w >= first else ""

    def commit(self, heard, cut=False):
        """After a pause: judge every word. Returns False if what was heard is not this passage."""
        self.live, self.heard_at, self.stray = {}, None, None
        heard, hit = self._align(heard)
        if not heard.text: return True
        if not hit:
            if len(heard.text) >= 4 and sorted(heard.sure)[len(heard.sure) // 2] >= 0.6 and not self.done:
                self._slip(self.pos, WRONG, heard.part(0, min(len(heard.text), 40))); self.stray = self.pos
            return False
        first, last, slips = hit
        self.heard_at = None
        if cut and slips[last].wrong: last -= 1      # audio was cut mid-word, so judge it next time
        for w in range(self.pos, first): self._mark(w, WRONG, "")
        start = self.pos
        for w in range(first, last + 1): self._mark(w, slips[w].state, heard.part(slips[w].a, slips[w].b))
        self.pos = max(self.pos, last + 1)
        wrong = [w for w in range(start, last + 1) if self.state.get(w) == WRONG]
        if self.stuck and wrong: self.pos = wrong[0]        # the next phrase starts at the mistake, to be said again
        self.heard_at = (first, last) if last >= first else None
        return True

    def _mark(self, w, state, said):
        if w < self.pos:                             # a repeat can fix a word, never spoil one
            if state == OK: self.state[w] = OK
        elif state == OK: self.state[w] = OK
        else: self._slip(w, state, said)

    def _slip(self, w, state, said):
        self.state[w], self.said[w], self.last_slip = state, said, w
        if state != NEAR: self.slips.add(w)

    def refine(self, first, results):
        """Apply the second listener's opinion of the phrase that began at word `first`."""
        for k, (verdict, said) in results.items():
            w = first + k; state = self.state.get(w)
            if state is None or state == PEEK: continue
            if verdict in ("vowel", "length"):
                self._slip(w, WRONG, said); self.vowels.add(w)
                (self.lengths.add if verdict == "length" else self.lengths.discard)(w)
            elif verdict == "unsure" and state == OK and w not in self.slips: self._slip(w, NEAR, said)
            elif state in (WRONG, NEAR) and verdict == "same":
                # Two listeners disagree: do not accuse, but leave it marked to check.
                self.state[w], self.said[w] = NEAR, said; self.slips.discard(w)
            elif state in (WRONG, NEAR) and said and self.said[w]: self.said[w] = said     # keep "skipped" as skipped

    def peek(self):
        if not self.done:
            self._slip(self.pos, PEEK, ""); self.pos += 1

    def jump(self, step):
        """Move to the start of a neighbouring ayah when tracking and reciter disagree."""
        here = self.ayah[min(self.pos, len(self.ayah) - 1)]
        target = min(max(here + step, self.ayah[self.start]), self.ayah[-1])
        self.pos, self.live = self.ayah.index(target), {}
        for w in [w for w in self.state if w >= self.pos]:
            del self.state[w]; self.slips.discard(w); self.vowels.discard(w); self.lengths.discard(w); self.said.pop(w, None)
        self.last_slip = None

    def summary(self):
        judged = len(self.state)
        clean = sum(1 for w in self.state if w not in self.slips)
        slipped = collections.Counter(self.ayah[w] for w in self.slips)
        return judged, clean, slipped

    def mistakes(self):
        """[(word, kind, what was said)] in order, including words later corrected."""
        return [(w, PEEK if self.state.get(w) == PEEK else NEAR if w not in self.slips else WRONG, self.said[w])
                for w in sorted(self.said) if w in self.slips or self.state.get(w) == NEAR]


class Finder:
    """Find where in the Quran a recited snippet comes from, by voting on shared 4-letter runs."""

    def __init__(self, quran):
        self.where, parts = [], []
        for s, surah in enumerate(quran, 1):
            for a, ws in enumerate(surah["ayahs"], 1):
                t = "".join(letters(w[0]) for w in ws)
                parts.append(t); self.where += [(s, a)] * len(t)
        self.text = "".join(parts)
        self.index = collections.defaultdict(list)
        for i in range(len(self.text) - 3): self.index[self.text[i:i + 4]].append(i)

    def find(self, heard, limit=6, least=0.6):
        if isinstance(heard, str): heard = Heard(heard)
        q = drop_openings(heard, OPENINGS[:1]).text
        votes = collections.Counter()
        for i in range(len(q) - 3):
            for p in self.index.get(q[i:i + 4], ()): votes[(p - i) // 6] += 1
        scored = []
        for b, _ in votes.most_common(40):
            at = max(b * 6 - 6, 0)
            near = self.text[at:at + len(q) + 18]
            rows = distance(q, near, [0] * (len(near) + 1))
            i, j = len(q), int(np.argmin(rows[-1]))
            score = 1 - rows[i][j] / len(q)
            if score < least: continue
            while i:
                if j and rows[i][j] == rows[i - 1][j - 1] + (q[i - 1] != near[j - 1]): i, j = i - 1, j - 1
                elif j and rows[i][j] == rows[i][j - 1] + 1: j -= 1
                else: i -= 1
            scored.append((-score, self.where[min(at + j, len(self.where) - 1)]))
        out = []
        for _, ref in sorted(scored):
            if ref not in out: out.append(ref)
        return out[:limit]

# ---------------------------------------------------------------- listening


def recorder_command():
    """Whichever recorder the desktop already has, writing raw 16 kHz mono to stdout."""
    if os.name == "nt": return [sys.executable, str(HERE / "winui.py"), "--mic"]
    for cmd in (["parec", "--raw", "--format=s16le", f"--rate={RATE}", "--channels=1", "--latency-msec=100"],
                ["arecord", "-q", "-t", "raw", "-f", "S16_LE", "-r", str(RATE), "-c", "1"],
                ["ffmpeg", "-v", "error", "-f", "pulse", "-i", "default", "-ac", "1", "-ar", str(RATE), "-f", "s16le", "-"]):
        if shutil.which(cmd[0]): return cmd
    raise RuntimeError("No recorder found. Install pulseaudio-utils (parec) or alsa-utils (arecord).")


def mel_banks():
    mel = lambda f: 1127.0 * np.log(1.0 + f / 700.0)
    low, high = mel(20.0), mel(RATE / 2 - 400.0)
    at, edge = mel(RATE / 512 * np.arange(256)), low + (high - low) / 81 * np.arange(82)
    up = (at[None] - edge[:80, None]) / (edge[1:81] - edge[:80])[:, None]
    down = (edge[2:, None] - at[None]) / (edge[2:] - edge[1:81])[:, None]
    return np.maximum(0, np.minimum(up, down)).astype(np.float32).T


BANKS = mel_banks()
WINDOW = ((0.5 - 0.5 * np.cos(2 * np.pi * np.arange(400) / 399)) ** 0.85).astype(np.float32)


def fbank(wave):
    """The exact 80-band features the speech model was trained on (Kaldi's recipe)."""
    n = len(wave)
    at = np.arange((n + 80) // 160)[:, None] * 160 - 120 + np.arange(400)[None]
    at = np.where(at < 0, -at - 1, at)
    f = wave[np.clip(np.where(at >= n, 2 * n - 1 - at, at), 0, n - 1)]
    f = f - f.mean(1, keepdims=True)
    f = np.concatenate([f[:, :1] * 0.03, f[:, 1:] - 0.97 * f[:, :-1]], 1) * WINDOW
    return np.log(np.maximum((np.abs(np.fft.rfft(f, 512)) ** 2)[:, :256].astype(np.float32) @ BANKS, np.finfo(np.float32).eps))


def decode(log_probs):
    """Plain CTC: write down the likeliest letter at each instant, with no language model to 'correct' it."""
    p = np.exp(log_probs)
    best, text, sure, frames = p.argmax(1), [], [], []
    for f, k in enumerate(best):
        if not k or (f and best[f - 1] == k):
            if k and k <= len(LETTERS): sure[-1] = max(sure[-1], float(p[f, k]))
            continue
        if k > len(LETTERS): text.append(" "); continue
        text.append(LETTERS[k - 1]); sure.append(float(p[f, k])); frames.append(f)

    def hint(i, letter):
        a = frames[i - 1] + 1 if i else 0
        b = frames[i + 1] if i + 1 < len(frames) else len(p)
        return float(p[a:b, LETTERS.index(letter) + 1].max()) if b > a else 0.0
    return Heard("".join(text), sure, hint)


def load_model():
    import onnxruntime as ort
    path = DATA / "model" / "quran-asr-small.int8.onnx"
    if not path.exists(): raise RuntimeError("The speech model is missing. Run install.sh again.")
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(4, os.cpu_count() or 1)
    model = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def transcribe(audio):
        x = fbank(audio)[None]
        out, length = model.run(None, {"x": x, "x_lens": np.array([x.shape[1]], np.int64)})
        return decode(out[0, :int(length[0])])
    return transcribe


class Segmenter:
    """Splits 50 ms frames into phrases at pauses; calls final(audio, cut). Same logic as web/listen.js."""
    # shortcut: loudness decides what is speech, swap in a voice detector if noisy rooms cause trouble
    FRAME, PAUSE, ONSET, KEEP, LONGEST = 800, 12, 3, 6, 400

    def __init__(self, final): self.final, self.floor, self.level = final, 0.01, 0.0; self.reset()
    def reset(self): self.frames, self.power, self.loud, self.quiet, self.speaking = [], [], 0, 0, False

    def push(self, frame):
        p = self.level = float(np.sqrt(np.mean(frame ** 2)))
        # The noise floor drops fast and rises slowly, so a long phrase is not mistaken for background.
        self.floor = max(0.0003, self.floor * 0.7 + p * 0.3) if p < self.floor else min(0.03, self.floor * 1.002)
        loud = p > max(0.0015, self.floor * 3)
        self.frames.append(frame); self.power.append(p)
        self.loud, self.quiet = (self.loud + 1, 0) if loud else (0, self.quiet + 1)
        if not self.speaking:
            if self.loud >= self.ONSET: self.speaking = True
            elif len(self.frames) > self.KEEP + self.ONSET: del self.frames[0], self.power[0]
        elif self.quiet >= self.PAUSE: self.flush()
        elif len(self.frames) >= self.LONGEST: self._split()

    def current(self): return np.concatenate(self.frames)

    def flush(self):
        if self.speaking: self.final(np.concatenate(self.frames[:len(self.frames) - max(0, self.quiet - 4)]), False)
        self.reset()

    def _split(self):
        """Nobody paused for 20 s: cut at the quietest 0.2 s in the last five seconds."""
        cut = min(range(len(self.frames) - 100, len(self.frames) - 3), key=lambda i: sum(self.power[i:i + 4])) + 2
        self.final(np.concatenate(self.frames[:cut]), True)
        del self.frames[:cut], self.power[:cut]


class Listener:
    """Records and calls on_live(heard) several times a second and on_final(heard, cut, audio) at each pause."""

    def __init__(self, transcribe, on_live, on_final, on_error, command=None, on_end=lambda: None):
        self.transcribe, self.on_live, self.on_final, self.on_error = transcribe, on_live, on_final, on_error
        self.command, self.stopping, self.proc, self.frames, self.on_end = command, False, None, queue.Queue(), on_end
        self.cutter = Segmenter(lambda audio, cut: self.on_final(self.transcribe(audio), cut, audio))

    @property
    def level(self): return self.cutter.level

    def start(self):
        self.proc = subprocess.Popen(self.command or recorder_command(), stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for job in (self._read, self._work): threading.Thread(target=self._guard, args=(job,), daemon=True).start()
        return self

    def stop(self):
        """Stop recording. Speech already heard is still judged."""
        self.stopping = True
        if self.proc and self.proc.poll() is None: self.proc.terminate()

    def _guard(self, job):
        try: job()
        except Exception as e: self.on_error(f"Listening stopped: {e}")

    def _read(self):
        size = Segmenter.FRAME * 2
        while len(data := self.proc.stdout.read(size)) == size:
            self.frames.put(np.frombuffer(data, np.int16).astype(np.float32) / 32768)
        self.frames.put(None)
        if not self.stopping:
            err = self.proc.stderr.read().decode(errors="replace").strip()
            if err or self.proc.wait(): self.on_error(f"Microphone stopped: {(err or 'no details').splitlines()[-1]}")

    def _work(self):
        tried = 0
        while (frame := self.frames.get()) is not None:
            self.cutter.push(frame)
            now = len(self.cutter.frames) if self.cutter.speaking else 0
            if now < tried: tried = 0
            if now - tried >= 8 and self.frames.empty() and not self.stopping:
                tried = now
                self.on_live(self.transcribe(self.cutter.current()))
        self.cutter.flush()
        self.on_end()

# ---------------------------------------------------------------- saved progress


class Progress:
    def __init__(self, path=None):
        self.path = path or DATA / "progress.json"
        self.data = {"revise": {}, "days": {}, "last": {}, "log": [], "clean": {}, "ayahs": {}, "known": {}, "bookmarks": [],
                     "goals": [], "tests": 0, "translation": None, "reciter": "Alafasy", "repeat": 1, "when": "live", "buzz": True, "stuck": False}
        if self.path.exists():
            try: self.data.update(json.loads(self.path.read_text()))
            except ValueError: self.path.rename(self.path.with_suffix(".broken"))   # keep it, never overwrite

    def record(self, session):
        d, (judged, clean, slipped) = self.data, session.summary()
        if not judged: return
        today = date.today().isoformat()
        left = {session.ayah[w] for w in range(session.start, len(session.words)) if w not in session.state}
        for a in {session.ayah[w] for w in session.state}:
            ref = f"{session.surah}:{a}"
            if a in left: continue
            if ref not in d["ayahs"].setdefault(today, []): d["ayahs"][today].append(ref)
            if not slipped[a]:
                d["revise"].pop(ref, None)
                if session.from_memory: d["known"][ref] = today
        for a, n in slipped.items():
            d["revise"][f"{session.surah}:{a}"] = n; d["known"].pop(f"{session.surah}:{a}", None)
        for w, kind, said in session.mistakes():
            if kind == NEAR: continue
            d["log"].append({"day": today, "ref": f"{session.surah}:{session.ayah[w]}", "word": session.shown[w], "said": said,
                             "kind": "length" if w in session.lengths else "vowel" if w in session.vowels else "peek" if kind == PEEK else "skip" if not said else "word",
                             "clip": session.clips.get(w)})
        del d["log"][:-1000]
        d["days"][today] = d["days"].get(today, 0) + judged
        d["clean"][today] = d["clean"].get(today, 0) + clean
        d["last"][str(session.surah)] = [clean, judged, today]
        self.save()

    def save(self): study.write_whole(self.path, json.dumps(self.data, ensure_ascii=False).encode())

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
        self.place, self.marks, self.inked = {}, [], {}          # word -> (line, right edge, width)
        room = width - 2 * self.pad
        for w in range(session.first, len(session.shown)):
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

    def ink(self, im, text, right, y, color):
        """Draw Arabic, shaping each word only once."""
        if text not in self.inked:
            wide = int(self.font.getlength(text, direction="rtl", language="ar")) + 2 * self.pad
            mask = Image.new("L", (wide, self.step * 2))
            ImageDraw.Draw(mask).text((wide - self.pad, self.step), text, fill=255, font=self.font, anchor="rs", direction="rtl", language="ar")
            box = mask.getbbox() or (0, 0, 1, 1)
            self.inked[text] = mask.crop(box), box[0] - wide + self.pad, box[1] - self.step
        mask, dx, dy = self.inked[text]
        im.paste(color, (round(right) + dx, round(y) + dy), mask)

    def png(self, hidden, playing=None):
        s = self.s
        here = max([s.pos, *(w + 1 for w in s.live)])
        slip = None if s.quiet else max((w for w in s.live if s.live[w] != OK), default=s.last_slip)
        full, self_h = self.h, self.h - (self.step if slip is not None else 0)
        fit = max(1, self_h // self.step)
        focus = s.ayah.index(playing) if playing in s.ayah else here
        first = self.place.get(min(focus, len(s.shown) - 1), (0,))[0]
        top = min(max(0, first - fit // 2), max(0, self.lines - fit))
        im = Image.new("RGB", (self.w, full), BG); d = ImageDraw.Draw(im)
        base = lambda line: (line - top) * self.step + int(self.step * 0.66)
        for w, (line, right, wide) in self.place.items():
            if not top <= line < top + fit: continue
            y, state = base(line), s.live.get(w) or s.state.get(w)
            if s.quiet and state in (NEAR, WRONG): state = OK
            if s.ayah[w] == playing or w < s.start: self.ink(im, s.shown[w], right, y, GOLD if s.ayah[w] == playing else INK); continue
            if state is None and hidden:
                box = (right - wide, y - self.step * 0.27, right, y + self.step * 0.05)
                d.rounded_rectangle(box, self.step * 0.09, fill=PANEL, outline=GOLD if w == here else None, width=2)
                continue
            color = {OK: INK, NEAR: AMBER, WRONG: RED, PEEK: DIM}.get(state, DIM if not hidden else INK)
            self.ink(im, s.shown[w], right, y, GOLD if state is None and w == here else color)
            under = y + int(self.step * 0.24)
            if state == WRONG: d.line((right - wide, under, right, under), fill=RED, width=3)
            if state == NEAR:
                for x in range(int(right - wide), int(right), 9): d.line((x, under, x + 4, under), fill=AMBER, width=3)
        for line, right, mark in self.marks:
            if top <= line < top + fit:
                self.ink(im, mark, right, base(line), GOLD)
        if slip is not None:
            d.line((0, self_h, self.w, self_h), fill=PANEL, width=2)
            self.explain(d, slip, s.live.get(slip) or s.state.get(slip, WRONG), self_h + int(self.step * 0.66))
        return png_bytes(im)

    def explain(self, d, w, kind, y):
        """One line: what was said and what it should have been."""
        s, x = self.s, self.pad
        said, small = s.said.get(w, ""), ImageFont.load_default(max(13, self.font.size * 0.5))
        def label(text, color=DIM):
            nonlocal x
            d.text((x, y), text, fill=color, font=small, anchor="ls"); x += small.getlength(text) + self.pad * 0.5
        def arabic(text, color):
            nonlocal x
            x += self.font.getlength(text, direction="rtl", language="ar")
            d.text((x, y), text, fill=color, font=self.font, anchor="rs", direction="rtl", language="ar"); x += self.pad * 0.8
        label(f"{s.surah}:{s.ayah[w]}", GOLD)
        if kind == PEEK: label("You peeked at")
        elif said:
            label("Unclear, heard" if kind == NEAR else "Wrong length, you said" if w in s.lengths else "Wrong harakat, you said" if w in s.vowels else "You said")
            arabic(said, AMBER if kind == NEAR else RED); label("should be")
        else: label("You skipped", RED)
        arabic(s.shown[w], INK)

    def report(self, top):
        """The summary's list of mistakes, from number `top` on."""
        im = Image.new("RGB", (self.w, self.h), BG); d = ImageDraw.Draw(im); row = int(self.step * 0.9)
        for i, (w, kind, _) in enumerate(self.s.mistakes()[top:top + max(1, self.h // row)]):
            self.explain(d, w, kind, i * row + int(row * 0.68))
        return png_bytes(im)


def png_bytes(im):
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


class Item:
    """One row of a list: what it shows, what enter does and, sometimes, what delete does."""
    def __init__(self, label, name, info="", go=None, drop=None): self.label, self.name, self.info, self.go, self.drop = label, name, info, go, drop


class App:
    def __init__(self, quran, progress, model=None, command=None, checker=None, play_with=None):
        self.quran, self.progress, self.command, self.play_with = quran, progress, command, play_with
        self.transcribe, self.checker, self.model_error = model, checker, None
        self.finder = self.similar = self.session = self.listener = self.page = self.reciter = self.translation = None
        self.finishing, self.checks, self.pending, self.test, self.playing = False, queue.Queue(), 0, None, None
        self.redo = []                               # wrong ayahs still to be recited again
        self.clips = study.Clips(DATA / "clips")
        self.sources = json.loads((HERE / "sources.json").read_text(encoding="utf-8"))
        self.lock, self.dirty, self.image, self.hidden, self.note = threading.RLock(), True, 1, True, ""
        self.screen = "list"
        self.home()
        if not model: threading.Thread(target=self._load, daemon=True).start()
        threading.Thread(target=self._check, daemon=True).start()
        if progress.data["translation"]: self.load_translation(progress.data["translation"])

    def _load(self):
        try:
            self.transcribe = load_model()
            self.finder = Finder(self.quran)
        except Exception as e: self.model_error = str(e)
        self.dirty = True
        path = DATA / "model" / "quran-harakat.int8.onnx"
        if path.exists():
            try: self.checker = harakat.load(path)
            except Exception as e: self.note = f"Harakat checking is off: {e}"
        self.dirty = True

    def locked(self, fn):
        def run(*a):
            with self.lock: self.dirty = not fn(*a) or self.dirty
        return run

    def find_surahs(self, text): return filter_surahs(self.quran, text)
    def name(self, ref): return self.quran[ref[0] - 1]["name"]

    # -- lists
    def open(self, title, source, prompt=None, parent=None, hint="open"):
        """Show a list. `source(query)` makes its rows; `parent` is where esc goes."""
        self.screen, self.title, self.source, self.prompt, self.parent, self.hint = "list", title, source, prompt, parent, hint
        self.query, self.at, self.note, self.page = "", 0, "", None
        self.refresh()

    def refresh(self):
        self.rows = self.source(self.query)
        self.at = max(0, min(self.at, len(self.rows) - 1)); self.dirty = True

    def home(self):
        self.redo = []
        def rows(q):
            out = []
            for s, a in self.find_surahs(q):
                last = self.progress.data["last"].get(str(s))
                info = f"{self.quran[s - 1]['meaning']}  ({len(self.quran[s - 1]['ayahs'])} ayahs" + (f", last {round(100 * last[0] / last[1])}%)" if last else ")")
                out.append(Item(f"{s}:{a}" if a > 1 else str(s), self.name((s, a)), info, lambda r=(s, a): self.recite(*r)))
            if not out and (got := study.scope(self.quran, q, self.find_surahs)):
                out = [Item(f"{got[1][0][0]}:{got[1][0][1]}", got[0], f"{len(got[1])} ayahs", lambda: self.recite(*got[1][0]))]
            return out
        self.open(None, rows, "surah name, number, 2:255, or juz 30", hint="recite")

    def menu(self):
        d = self.progress.data
        self.open("Menu", lambda q: [
            Item("", "Find by voice", "recite any part of an ayah and find where it is", self.search),
            Item("", "Test me", "continue from a random ayah", self.tests),
            Item("", "Revise", f"{len(d['revise'])} ayahs you slipped on", self.revise),
            Item("", "Mistake history", f"{len(d['log'])} mistakes, with your recordings", self.history),
            Item("", "Goals", f"{len(d['goals'])} set", self.goals),
            Item("", "Statistics", f"{self.progress.streak()}-day streak", self.stats),
            Item("", "Bookmarks", str(len(d["bookmarks"])), self.bookmarks),
            Item("", "Translation", (d["translation"] or ["off"])[0], self.translations),
            Item("", "Reciter", f"{next((n for n, i in self.sources['reciters'] if i == d['reciter']), d['reciter'])[:24]}, each ayah {d['repeat']}x", self.reciters),
            Item("", "Show mistakes", "at the end" if d["when"] == "end" else "as you recite", self.toggle_when),
            Item("", "Buzz on a mistake", "on" if d.get("buzz") else "off", self.toggle("buzz")),
            Item("", "Don't go on until fixed", "on" if d.get("stuck") else "off", self.toggle("stuck")),
            Item("", "Delete my recordings", "the saved clips of your mistakes", self.clear_clips)], parent=self.home)

    def toggle(self, key):
        def flip():
            self.progress.data[key] = not self.progress.data.get(key, False)
            self.save(); self.refresh()
        return flip

    def toggle_when(self):
        d = self.progress.data; d["when"] = "live" if d["when"] == "end" else "end"
        self.save(); self.refresh()

    def next_redo(self):
        surah, a = self.redo.pop(0)
        self.recite(surah, a, a)                     # just that ayah

    def refs(self, refs, info=lambda r: "", drop=None):
        return [Item(f"{s}:{a}", self.name((s, a)), info((s, a)), lambda r=(s, a): self.recite(*r), drop and (lambda r=(s, a): drop(r))) for s, a in refs]

    def revise(self):
        d = self.progress.data["revise"]
        self.open("Ayahs you slipped on. A clean recitation clears one.", lambda q: self.refs(sorted(tuple(map(int, k.split(":"))) for k in d),
                  lambda r: f"{d[f'{r[0]}:{r[1]}']} words"), parent=self.menu, hint="recite")

    def history(self):
        log = self.progress.data["log"]
        often = collections.Counter((x["ref"], x["word"]) for x in log)
        kinds = {"vowel": "wrong harakat", "length": "wrong vowel length", "peek": "peeked", "skip": "skipped", "word": "wrong word"}
        def row(x):
            def go():
                if x.get("clip") and (self.clips.folder / x["clip"]).exists(): self.play_clip(x["clip"])
                else: self.note = "There is no recording of this one."
            s, a = map(int, x["ref"].split(":"))
            n = often[x["ref"], x["word"]]
            return Item(x["ref"], self.name((s, a)), f"{x['day']}  {kinds[x['kind']]}" + (f", {n} times" if n > 1 else "") + ("  [recording]" if x.get("clip") else ""), go)
        self.open("Mistake history, newest first. Enter plays your recording.", lambda q: [row(x) for x in reversed(log)], parent=self.menu, hint="play")

    def goals(self):
        d = self.progress.data
        done = set(d["ayahs"].get(date.today().isoformat(), []))
        def add(g): d["goals"].append(g); self.save(); self.goals()
        def drop(g): d["goals"].remove(g); self.save(); self.refresh()
        def rows(q):
            new = study.parse_goal(self.quran, q, self.find_surahs) if q else None
            out = [Item("new", f"{new['what']}", f"{new['when']}  (enter to add)", lambda: add(new))] if new else []
            for g in d["goals"]:
                have, need = study.goal_progress(g, done, self.quran, self.find_surahs)
                now = ("done today" if have >= need else f"{have} of {need} today") if study.due(g, date.today()) else "not today"
                out.append(Item("", g["what"], f"{g['when']}  {now}", None, lambda g=g: drop(g)))
            return out
        self.open("Goals", rows, "add one: 20 ayahs daily, kahf friday, juz 30 daily", self.menu, "add")

    def stats(self):
        d = self.progress.data
        def rows(q):
            words, clean = sum(d["days"].values()), sum(d["clean"].values())
            judged = sum(n for day, n in d["days"].items() if day in d["clean"])
            best, top = study.best_streak(d["days"]), max([d["days"].get(k, 0) for k in week] + [1])
            out = [Item("", "Words recited", f"{words}"), Item("", "Right first time", f"{round(100 * clean / judged)}%" if judged else "nothing yet"),
                   Item("", "Streak", f"{self.progress.streak()} days, best {best}"),
                   Item("", "Known by heart", f"{len(d['known'])} ayahs, recited from memory without a mistake"),
                   Item("", "Tests passed", str(d["tests"]))]
            out += [Item("", date.fromisoformat(k).strftime("%a %d %b"), "▇" * round(24 * d["days"].get(k, 0) / top) + f" {d['days'].get(k, 0)}") for k in week]
            return out + [Item("★" if got else "", n, "earned" if got else far) for n, got, far in study.badges(d, best, self.quran)]
        week = [(date.today() - timedelta(k)).isoformat() for k in range(6, -1, -1)]
        self.open("Statistics and badges", rows, parent=self.menu, hint=None)

    def bookmarks(self):
        d = self.progress.data
        def drop(r): d["bookmarks"].remove(list(r)); self.save(); self.refresh()
        self.open("Bookmarks. Press b while reciting to add one.", lambda q: self.refs(map(tuple, d["bookmarks"]), drop=drop), parent=self.menu, hint="recite")

    def translations(self):
        def pick(x):
            self.progress.data["translation"] = x; self.save(); self.menu()
            if x: self.load_translation(x)
            else: self.translation = None
        self.open("Translation", lambda q: [Item("", "Off", "", lambda: pick(None))] * (not q)
                  + [Item("", x[0][:44], x[1], lambda x=x: pick(x)) for x in self.sources["translations"] if q.lower() in x[0].lower()], "language or name", self.menu, "choose")

    def load_translation(self, x):
        def run():
            try:
                raw = json.loads(study.fetch(study.TEXTS + x[2], DATA / "translations" / Path(x[2]).name).read_text(encoding="utf-8"))
                self.translation = {(int(s), v["verse"]): v["text"] for s, vs in raw.items() for v in vs}
            except Exception as e: self.note = f"Could not get the translation: {e}"
            self.dirty = True
        threading.Thread(target=run, daemon=True).start()

    def reciters(self):
        d = self.progress.data
        def pick(i): d["reciter"] = i; self.save(); self.menu()
        def times(n): d["repeat"] = n; self.save(); self.refresh()
        self.open("Reciter", lambda q: [Item("", "Each ayah", f"{d['repeat']}x  (enter to change)", lambda: times({1: 2, 2: 3, 3: 5, 5: 10}.get(d["repeat"], 1)))] * (not q)
                  + [Item("*" if i == d["reciter"] else "", n, "", lambda i=i: pick(i)) for n, i in self.sources["reciters"] if q.lower() in n.lower()], "name", self.menu, "choose")

    def clear_clips(self):
        self.clips.clear()
        for x in self.progress.data["log"]: x["clip"] = None
        self.save(); self.note = "Your recordings are deleted."

    def save(self):
        try: self.progress.save()
        except OSError as e: self.note = f"Could not save: {e}"

    # -- playing sound
    def play_clip(self, name):
        self.quiet()
        def run(mine):
            try: mine._run([*(self.play_with or study.player()), str(self.clips.folder / name)])
            except Exception as e: self.note = f"Could not play: {e}"; self.dirty = True
        self.reciter = study.Reciter(None, None, None)
        threading.Thread(target=run, args=(self.reciter,), daemon=True).start()

    def play(self):
        """Listen from the current ayah to the end of the surah."""
        s = self.session; self.hush()
        a = s.ayah[min(s.pos, len(s.ayah) - 1)]
        def on_ayah(ref): self.playing = ref[1]
        def on_end(problem): self.playing = self.reciter = None; self.note = problem
        self.note = ""
        self.reciter = study.Reciter(DATA / "audio", self.locked(on_ayah), self.locked(on_end), self.play_with).play(
            self.progress.data["reciter"], [(s.surah, k) for k in range(a, s.ayah[-1] + 1)], self.progress.data["repeat"])

    def quiet(self):
        if self.reciter: self.reciter.stop()
        self.reciter = self.playing = None

    # -- microphone
    def listen(self, live, final):
        if not self.transcribe:
            self.note = self.model_error or "Still loading the speech model, one moment."; return
        self.hush(); self.quiet()
        try:
            self.listener = Listener(self.transcribe, self.locked(live), self.locked(final), self.locked(self.trouble), self.command,
                                     self.locked(self.ended)).start()
        except (RuntimeError, OSError) as e: self.trouble(str(e))

    def trouble(self, message): self.note = message; self.hush()

    def ended(self): self.heard_all = True; self.maybe_finish()

    def hush(self):
        if self.listener: self.listener.stop()
        self.listener = None

    # -- reciting
    def recite(self, surah, ayah, last=None, cue=None):
        self.session = Session(self.quran, surah, ayah, last, cue)
        self.session.quiet = self.progress.data["when"] == "end"; self.session.stuck = self.progress.data.get("stuck", False)
        self.screen, self.note, self.page, self.hidden, self.finishing = "recite", "", None, True, False
        self.resume()

    def resume(self):
        s = self.session
        self.heard_all = False
        def final(heard, cut, audio):
            if s is not self.session or self.screen != "recite": return
            before = {w: s.state.get(w) for w in s.said}
            self.note = "" if s.commit(heard, cut) else self.elsewhere(heard)
            fresh = {w for w in s.said if s.state.get(w) in (WRONG, NEAR) and before.get(w) != s.state.get(w)}
            if self.progress.data.get("buzz") and any(s.state.get(w) == WRONG for w in fresh): buzz()
            self.checks.put((s, s.heard_at, s.stray, fresh, audio)); self.pending += 1
            if s.done: self.stop_and_finish()
        def live(heard):
            if s is not self.session or not self.listener: return
            old = s.live; s.preview(heard)
            return s.live == old                             # nothing new to draw
        self.listen(live, final)

    def _check(self):
        """Background: re-check each phrase's harakat and keep a recording of its mistakes."""
        while True:
            s, span, stray, fresh, audio = self.checks.get()
            results, text, problem = {}, "", ""
            try:
                if self.checker and span: results = harakat.compare(self.checker(audio), s.shown[span[0]:span[1] + 1], letters, distance)
                elif self.checker and stray is not None: text = "".join(c for c, _ in self.checker(audio))[:80]
            except Exception as e: problem = f"Harakat check failed: {e}"
            with self.lock:
                try:
                    had = set(s.slips)
                    if results: s.refine(span[0], results)
                    if text and s.said.get(stray): s.said[stray] = text
                    bad = (fresh | (s.slips - had)) & s.slips
                    if bad:
                        clip = self.clips.save(audio)
                        for w in bad: s.clips[w] = clip
                except Exception as e: problem = f"Could not keep a recording: {e}"
                if problem: self.note = problem
                self.pending -= 1; self.dirty = True
                self.maybe_finish()

    def elsewhere(self, heard):
        """Speech that does not fit here: say which ayah it is, if it is one."""
        s, refs = self.session, self.finder.find(heard, 1, 0.8) if self.finder and len(heard.text) >= 8 else []
        at = (s.surah, s.ayah[min(s.pos, len(s.ayah) - 1)]); here = f"{at[0]}:{at[1]}"
        if refs and refs[0] != at: return f"That is {refs[0][0]}:{refs[0][1]}, {self.name(refs[0])}. You are in {here}."
        return f"That does not match {here}. Go on from the marked word."

    def stop_and_finish(self):
        """Stop, let the last phrase be checked, then show the summary."""
        self.finishing = True
        if not self.listener: self.heard_all = True
        self.hush(); self.quiet()
        if not self.heard_all or self.pending: self.note = "Checking your last words."
        self.maybe_finish()

    def maybe_finish(self):
        if self.finishing and self.heard_all and not self.pending and self.screen == "recite": self.finish()

    def finish(self):
        self.finishing = False; self.hush(); self.quiet(); self.page = None
        s, self.note = self.session, ""
        if not s.state: self.test = None; return self.home()
        if self.test:
            self.test["words"] += len(s.state); self.test["clean"] += s.summary()[1]; self.test["done"] += 1
            if self.test_over() and self.test["clean"] >= 0.9 * self.test["words"]: self.progress.data["tests"] += 1
        try: self.progress.record(s)
        except OSError as e: self.note = f"Could not save progress: {e}"
        self.screen, self.at = "summary", 0

    def search(self):
        self.open("Recite any part of an ayah.", lambda q: [], parent=self.menu, hint="recite from here")
        mine = self.source
        def final(heard, cut, audio):
            if self.screen != "list" or self.source not in (mine, getattr(self, "found", None)): return
            refs = self.finder.find(heard) if self.finder else []
            self.found = self.source = lambda q: self.refs(refs)
            self.title = "Matches" if refs else "No match. Recite a little more."
            self.at = 0; self.refresh()
        self.listen(lambda heard: None, final)

    # -- tests
    def tests(self):
        def rows(q):
            if q:
                got = study.scope(self.quran, q, self.find_surahs)
                return [Item("", f"Test {got[0]}", "5 rounds", lambda: self.start_test(got[1]))] if got else []
            weak, known = study.suggested(self.progress.data), [tuple(map(int, k.split(":"))) for k in self.progress.data["known"]]
            return [Item("", "Suggested for you", f"around {len(weak) // 2} ayahs you slip on", lambda: self.start_test(weak))] * bool(weak) \
                + [Item("", "What I know by heart", f"{len(known)} ayahs", lambda: self.start_test(known))] * bool(known) \
                + [Item("", "Juz 30", "", lambda: self.start_test(study.scope(self.quran, "juz 30", self.find_surahs)[1])),
                   Item("", "The whole Quran", "", lambda: self.start_test(study.all_ayahs(self.quran)))]
        self.open("Test: you see one ayah, then recite what follows", rows, "or type: juz 29, yasin, 2:1-50", self.menu, "start")

    def start_test(self, refs):
        rounds = study.test_rounds(self.quran, refs)
        if not rounds: self.note = "There are too few ayahs there for a test."; return
        self.test = {"rounds": rounds, "done": 0, "words": 0, "clean": 0}
        self.next_round()

    def test_over(self): return self.test["done"] >= len(self.test["rounds"])

    def next_round(self):
        (s, cue), a, last = self.test["rounds"][self.test["done"]]
        self.recite(s, a, last, cue)

    # -- keys
    def key(self, k):
        self.dirty = True
        if k == "ctrl-c": raise KeyboardInterrupt
        getattr(self, f"key_{self.screen}")(k)

    def key_recite(self, k):
        s = self.session
        if self.finishing: return
        at = s.ayah[min(s.pos, len(s.ayah) - 1)]
        if k == "esc": self.stop_and_finish()
        elif k in (" ", "s"):
            if self.listener: self.hush(); s.live = {}
            else: self.note = ""; self.resume()
        elif k == "l":
            if self.reciter: self.quiet()
            else: self.play()
        elif k == "h":
            self.hidden = not self.hidden
            if not self.hidden: s.from_memory = False
        elif k == "p":
            s.peek()
            if s.done: self.stop_and_finish()
        elif k in ("left", "right"): s.jump(1 if k == "left" else -1); self.note = ""
        elif k == "r": self.recite(s.surah, s.ayah[s.start], s.last, s.ayah[s.first] if self.test else None)
        elif k == "b":
            marks = self.progress.data["bookmarks"]; ref = [s.surah, at]
            if ref in marks: marks.remove(ref); self.note = f"Bookmark {s.surah}:{at} removed."
            else: marks.append(ref); self.note = f"Bookmarked {s.surah}:{at}."
            self.save()
        elif k == "m" and not self.test:
            self.similar = self.similar or study.Similar(self.quran, letters)
            found, ref = self.similar.find((s.surah, at)), (s.surah, at)
            if not found: self.note = f"No other ayah shares three words in a row with {s.surah}:{at}."; return
            self.hush(); self.quiet()
            def back(): self.screen, self.page, self.note = "recite", None, ""
            self.open(f"Similar to {s.surah}:{at}", lambda q: self.refs([r for r, _ in found], lambda r: f"{dict(found)[r]} words in a row the same"), parent=back)

    def key_summary(self, k):
        s = self.session
        if k == "r" and not self.test: self.recite(s.surah, s.ayah[s.start], s.last)
        elif k == "w" and not self.test and s.summary()[2]:
            wrong = [(s.surah, a) for a in sorted(s.summary()[2])]
            self.redo = wrong + [r for r in self.redo if r not in wrong]
            self.next_redo()
        elif k == "enter" and self.redo: self.next_redo()
        elif k in ("up", "down"): self.at = max(0, min(len(s.mistakes()) - 1, self.at + (1 if k == "down" else -1)))
        elif k == "enter" and self.test and not self.test_over(): self.next_round()
        elif k in ("esc", "enter"): self.test = None; self.home()

    def key_list(self, k):
        step = {"up": -1, "down": 1, "pgup": -10, "pgdn": 10}.get(k)
        if step: self.at = max(0, min(len(self.rows) - 1, self.at + step))
        elif k == "enter":
            if self.rows and self.rows[self.at].go: self.hush(); self.quiet(); self.rows[self.at].go()
        elif k == "del":
            if self.rows and self.rows[self.at].drop: self.rows[self.at].drop()
        elif k == "esc":
            self.hush(); self.quiet()
            if self.query: self.query = ""; self.at = 0; self.refresh()
            elif self.parent: self.parent()
            else: raise KeyboardInterrupt
        elif k == "tab" and not self.parent: self.menu()
        elif self.prompt and (k == "backspace" or len(k) == 1 and k.isprintable()):
            self.query = self.query[:-1] if k == "backspace" else self.query + k
            self.at = 0; self.note = ""; self.refresh()

    # -- screen
    def status(self):
        if self.model_error: return paint(self.model_error, RED)
        if self.playing: return paint(f"playing ayah {self.playing}", GOLD)
        if not self.transcribe: return paint("loading speech model", DIM)
        if not self.listener: return paint("mic off", DIM)
        bars = min(8, int(self.listener.level ** 0.5 * 16))
        return paint("listening ", GOLD) + paint("▮" * bars, GOLD) + paint("▯" * (8 - bars), DIM)

    def header(self):
        head = "  " + paint("sabr", GOLD, bold=True)
        if self.screen == "list": return f"{head}   {self.status()}"
        s = self.session; at = min(s.pos, len(s.ayah) - 1)
        rounds = paint(f"round {min(self.test['done'] + (self.screen == 'recite'), len(self.test['rounds']))} of {len(self.test['rounds'])}   ", GOLD) if self.test else ""
        return f"{head}   {rounds}{paint(s.name, bold=True)} {paint(f'{s.surah}:{s.ayah[at]}', DIM)}   {self.status()}"

    def draw(self, cols, rows, cw, ch):
        """Returns (text lines, png or None, the image's first row)."""
        out, png, top, side, s = [""] * rows, None, 3, "  ", self.session
        out[1] = self.header()
        if self.screen == "recite":
            keys = [("s", "pause" if self.listener else "recite"), ("h", "show" if self.hidden else "hide"), ("p", "peek"),
                    ("l", "stop" if self.reciter else "listen"), ("←", "next"), ("→", "back"), ("m", "similar"), ("b", "bookmark"), ("r", "restart"), ("esc", "finish")]
            lines = []
            if self.translation:
                at = self.playing or s.ayah[min(s.pos, len(s.ayah) - 1)]
                words, width = self.translation.get((s.surah, at), "").split(), cols - 6
                line = f"{s.surah}:{at}"
                for w in words:
                    if len(line) + len(w) + 1 > width: lines.append(line); line = w
                    else: line += " " + w
                lines.append(line)
                if len(lines) > 3: lines = [*lines[:2], lines[2][:width - 3] + "..."]
            below = 4 if self.translation else 0
            for i, text in enumerate(lines): out[rows - 3 - below + i] = side + paint(text, DIM)
            size = (cols * cw, (rows - 6 - below) * ch)
            if not self.page or (self.page.w, self.page.h) != size or self.page.s is not s: self.page = Page(s, *size, ch)
            png = self.page.png(self.hidden, self.playing)
        elif self.screen == "summary":
            keys = [("enter", "next round" if self.test and not self.test_over() else f"next wrong ayah ({len(self.redo)} left)" if self.redo else "surah list")]
            if not self.test: keys.insert(0, ("r", "again"))
            if not self.test and s.summary()[2]: keys.insert(0, ("w", "redo wrong ayahs"))
            if self.redo: keys.append(("esc", "surah list"))
            judged, clean, slipped = s.summary()
            near = sum(1 for v in s.state.values() if v == NEAR)
            out[4] = side + paint(f"{clean} of {judged} words from memory" if s.from_memory else f"{clean} of {judged} words right", bold=True)
            out[5] = side + paint(f"{len(s.slips)} mistakes ({len(s.vowels & s.slips)} harakat), {near} unclear, {self.progress.streak()}-day streak", DIM)
            if self.test and self.test_over():
                score = round(100 * self.test["clean"] / max(1, self.test["words"]))
                out[6] = side + paint(f"Test finished: {score}%. " + ("Passed." if score >= 90 else "90% passes."), GOLD, bold=True)
            if len(s.mistakes()) > 1: keys.insert(1, ("↑↓", "scroll"))
            out[7] = side + (paint("Revise ", GOLD) + paint(", ".join(f"{s.surah}:{a}" for a in sorted(slipped))[:cols - 12]) if slipped
                             else paint("Nothing to revise here.", GOLD))
            top = 10
            if s.mistakes(): png = Page(s, cols * cw, (rows - 12) * ch, ch).report(self.at)
        else:
            keys = [("enter", self.hint)] if self.hint else []
            if not self.parent: keys += [("tab", "menu")]
            if any(r.drop for r in self.rows): keys += [("del", "remove")]
            keys += [("esc", "back" if self.parent else "quit")]
            if self.title: out[3] = side + paint(self.title[:cols - 4], GOLD)
            if self.prompt:
                out[4 if self.title else 3] = side + paint("› ", GOLD) + (paint(self.query) if self.query else paint(self.prompt[:cols - 6], DIM))
            fit = rows - 10; first = max(0, min(self.at - fit // 2, len(self.rows) - fit))
            for i, r in enumerate(self.rows[first:first + fit]):
                on = first + i == self.at; bg = PANEL if on else BG
                wide = min(46, max(20, max(len(x.name) for x in self.rows) + 2)); room = max(0, cols - 4 - 8 - wide)
                out[6 + i] = side + paint(r.label.rjust(7) + " ", GOLD if on or r.label == "★" else DIM, bg) + paint(r.name[:wide - 1].ljust(wide), INK, bg, on) \
                    + paint(r.info[:room].ljust(room), DIM, bg)
            if not self.rows: out[6] = side + paint("Nothing matches that." if self.query else "Nothing here yet.", DIM)
        if self.note: out[rows - 3] = side + paint(self.note[:cols - 4], AMBER)
        line, used = side, 2
        for k, label in keys:
            if used + len(k) + len(label) + 3 > cols: break
            line += paint(k, INK) + paint(f" {label}  ", DIM); used += len(k) + len(label) + 3
        out[rows - 2] = line
        return out, png, top

    def render(self, size):
        cols, rows, cw, ch = size
        if cols < 50 or rows < 16:
            return "\x1b[?2026h\x1b_Ga=d,d=A,q=2\x1b\\" + paint("") + "\x1b[2J\x1b[HMake the window a little bigger.\x1b[?2026l"
        lines, png, top = self.draw(*size)
        blank = paint("")
        buf = ["\x1b[?2026h", *(f"\x1b[{i + 1};1H{blank}\x1b[2K{t}" for i, t in enumerate(lines))]
        old, self.image = self.image, 3 - self.image
        if png:
            data = base64.b64encode(png).decode()
            parts = [data[i:i + 4096] for i in range(0, len(data), 4096)]
            buf.append(f"\x1b[{top};1H")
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
                if select.select([fd], [], [], 0.03)[0]:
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
                    if cols >= 50 and rows >= 16:
                        with self.lock: write(f"\x1b[2;1H{paint('')}\x1b[2K{self.header()}")
        except KeyboardInterrupt: pass
        finally:
            with self.lock:
                self.hush(); self.quiet()
                if self.screen == "recite": self.finish()
            write("\x1b_Ga=d,d=A,q=2\x1b\\\x1b[0m\x1b[?25h\x1b[?1049l")
            termios.tcsetattr(fd, termios.TCSADRAIN, saved)
            if self.note.startswith("Could not save"): print(self.note, file=sys.stderr)


KEYS = {"\x1b[A": "up", "\x1b[B": "down", "\x1b[C": "right", "\x1b[D": "left", "\x1b[5~": "pgup", "\x1b[6~": "pgdn", "\x1b[3~": "del",
        "\r": "enter", "\n": "enter", "\t": "tab", "\x7f": "backspace", "\x08": "backspace", "\x1b": "esc", "\x03": "ctrl-c"}


def parse_keys(data):
    text = data.decode(errors="ignore").replace("\x1bO", "\x1b[")
    return [KEYS.get(t, t) for t in re.findall(r"\x1b\[[0-9;]*[A-Za-z~]|.", text, re.S)]


def window():
    rows, cols, w, h = struct.unpack("HHHH", fcntl.ioctl(sys.stdout, termios.TIOCGWINSZ, b"\0" * 8))
    return cols, rows, (w // cols if w else 9), (h // rows if h else 18)


def main():
    if len(sys.argv) > 1:
        return print("Usage: sabr\nRun it in kitty (or Ghostty). Everything else is on screen.")
    if os.name == "nt":
        if not features.check("raqm"): sys.exit("Arabic shaping needs Raqm. Reinstall Pillow: py -m pip install --force-reinstall pillow")
        import winui
        return winui.run(App(json.loads((HERE / "quran.json").read_text(encoding="utf-8"))["surahs"], Progress()), BG)
    if not (sys.stdin.isatty() and sys.stdout.isatty()): sys.exit("sabr needs an interactive terminal.")
    if os.environ.get("TMUX") or not ("KITTY_WINDOW_ID" in os.environ or re.search("kitty|ghostty", os.environ.get("TERM", ""))):
        sys.exit("sabr draws the Arabic as images, so run it directly in kitty or Ghostty, not inside tmux.")
    if not features.check("raqm"): sys.exit("Arabic shaping needs FriBidi. Install your distro's fribidi (libfribidi0) package.")
    App(json.loads((HERE / "quran.json").read_text(encoding="utf-8"))["surahs"], Progress()).run()


if __name__ == "__main__": main()
