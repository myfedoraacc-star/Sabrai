"""Second listener: a larger model that writes full harakat. It re-checks each phrase after the pause."""
import os
import unicodedata

import numpy as np

CHARS = " ءأؤإئابةتثجحخدذرزسشصضطظعغـفقكلمنهوىي" + "".join(map(chr, (
    0x64B, 0x64C, 0x64D, 0x64E, 0x64F, 0x650, 0x651, 0x652, 0x653, 0x654, 0x670, 0x671, 0x6DC, 0x6DF, 0x6E0, 0x6E2,
    0x6E3, 0x6E5, 0x6E6, 0x6E7, 0x6E8, 0x6EA, 0x6EB, 0x6EC, 0x6ED)))
VOWELS = {"\u064E": "a", "\u064F": "u", "\u0650": "i", "\u064B": "an", "\u064C": "un", "\u064D": "in"}
SHADDA = "\u0651"
# The letters that hold each short vowel long; \u06E5 and \u06E6 are the small waw and yaa.
MADD = {"a": "اى", "u": "و\u06E5", "i": "يى\u06E6"}
WINDOW = np.pad(np.hanning(400), 56).astype(np.float32)


def slaney_banks():
    """librosa's default mel filters: 80 bands, 0 to 8000 Hz, 512-point FFT."""
    hz = lambda m: np.where(m < 15, m * 200 / 3, 1000 * np.exp((m - 15) * np.log(6.4) / 27))
    edge = hz(np.linspace(0, 15 + np.log(8) * 27 / np.log(6.4), 82))
    at = np.arange(257) * 31.25
    up = (at - edge[:80, None]) / (edge[1:81] - edge[:80])[:, None]
    down = (edge[2:, None] - at) / (edge[2:] - edge[1:81])[:, None]
    return (np.maximum(0, np.minimum(up, down)) * (2 / (edge[2:] - edge[:80]))[:, None]).astype(np.float32)


BANKS = slaney_banks()


def features(wave):
    """NeMo's log-mel features, normalised per band: [80, frames]."""
    n = len(wave) // 160
    x = np.pad(np.concatenate([wave[:1], wave[1:] - 0.97 * wave[:-1]]), 256)
    frames = np.lib.stride_tricks.sliding_window_view(x, 512)[::160][:n] * WINDOW
    mel = np.log(BANKS @ (np.abs(np.fft.rfft(frames)) ** 2).astype(np.float32).T + 2.0 ** -24)
    return ((mel - mel.mean(1, keepdims=True)) / (mel.std(1, ddof=1, keepdims=True) + 1e-5)).astype(np.float32)


class Cluster:
    """One letter with its marks, and how sure the model was of each."""

    def __init__(self, letter, sure, word=None): self.letter, self.sure, self.marks, self.word = letter, sure, {}, word

    @property
    def vowel(self): return next(((VOWELS[m], p) for m, p in self.marks.items() if m in VOWELS), (None, 0.0))
    @property
    def text(self): return self.letter + "".join(self.marks)


def clusters(chars, word=None):
    """[(character, certainty)] -> letters with their marks attached."""
    out = []
    for c, p in chars:
        if unicodedata.combining(c) or unicodedata.category(c) == "Mn":
            if out: out[-1].marks[c] = p
        elif c not in " ـ" and c in CHARS: out.append(Cluster(c, p, word))
    return out


def held(seq, k):
    """How sure it is that the vowel on seq[k] is long (dagger alif, or a long-vowel letter after it); 0 if short."""
    c = seq[k]
    if "\u0670" in c.marks: return c.marks["\u0670"]
    vowel = c.vowel[0]
    if vowel in MADD and k + 1 < len(seq):
        n = seq[k + 1]
        if n.letter in MADD[vowel] and not n.vowel[0] and SHADDA not in n.marks and "\u0652" not in n.marks: return n.sure
    return 0.0


def decode(log_probs):
    p = np.exp(log_probs)
    best = p.argmax(1)
    return [(CHARS[k], float(p[f, k])) for f, k in enumerate(best) if k < len(CHARS) and not (f and best[f - 1] == k)]


def load(path):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = max(1, min(4, (os.cpu_count() or 2) // 2))     # leave room for the live model
    model = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])

    def transcribe(audio):
        x = features(audio)[None]
        out, length = model.run(None, {"features": x, "lengths": np.array([x.shape[2]], np.int64)})
        return decode(out[0, :int(length[0])])
    return transcribe


def compare(heard, shown, letters, distance):
    """Check harakat of the words `shown` (all recited in one breath) against what was heard.

    Returns {word number: (verdict, what was heard)}; verdict is "vowel", "length" (a long vowel cut short or a
    short one drawn out), "unsure" (a shadda or letter that differs), "same", or None when this model heard the word too poorly to say.
    """
    ref = [c for w, text in enumerate(shown) for c in clusters([(ch, 1.0) for ch in text], w)]
    hyp, spoken = [], [[]]
    for c, p in heard:
        if c == " ": spoken.append([])
        else: spoken[-1].append((c, p))
    for n, chars in enumerate(spoken): hyp += clusters(chars, n)
    if not ref or not hyp: return {}
    a, b = "".join(letters(c.letter) or "ـ" for c in ref), "".join(letters(c.letter) or "ـ" for c in hyp)
    rows = distance(a, b, [0] * (len(b) + 1))
    i, j = len(a), int(np.argmin(rows[-1]))
    if rows[i][j] > 0.4 * len(a): return {}
    match, missing, extra = {}, set(), {}
    while i:
        if j and rows[i][j] == rows[i - 1][j - 1] + (a[i - 1] != b[j - 1]): i, j = i - 1, j - 1; match[i] = j
        elif j and rows[i][j] == rows[i][j - 1] + 1: j -= 1; extra[j] = ref[min(i, len(ref) - 1)].word
        else: i -= 1; missing.add(ref[i].word)
    out, end = {}, len(shown) - 1
    last_vowel = max((k for k, c in enumerate(ref) if c.word == end and c.vowel[0]), default=len(ref))
    for w in range(len(shown)):
        at = [k for k, c in enumerate(ref) if c.word == w]
        got = [match[k] for k in at if k in match]
        if not got: out[w] = (None, ""); continue
        verdict = "same"
        for k in at:
            if k not in match: continue
            want, have = ref[k], hyp[match[k]]
            if a[k] != b[match[k]]:
                if have.sure >= 0.9: verdict = "unsure" if verdict == "same" else verdict
                elif verdict == "same": verdict = None
                continue
            if w == end and k >= last_vowel: continue        # stopping drops the final vowel, and that is correct
            (v, _), (u, p) = want.vowel, have.vowel
            if v and u and v != u:
                if p >= 0.85: verdict = "vowel"
                elif verdict != "vowel": verdict = "unsure"
            elif verdict != "vowel" and (not held(ref, k)) != (not held(hyp, match[k])):
                # sure of the long letter if one was heard, else of the short vowel that was heard in its place
                if (held(hyp, match[k]) or p) >= 0.85: verdict = "length"
                elif verdict == "same": verdict = "unsure"
            # A shadda on a word's first letter comes from joining it to the word before.
            elif k != at[0] and SHADDA in have.marks and SHADDA not in want.marks and have.marks[SHADDA] >= 0.9 and verdict not in ("vowel", "length"):
                verdict = "unsure"
        if verdict == "same" and w in missing: verdict = None
        if verdict == "same" and any(hyp[x].sure >= 0.9 for x, word in extra.items() if word == w and min(got) < x < max(got)): verdict = "unsure"
        lo, hi, used = min(got), max(got), set(match.values())
        while lo and lo - 1 not in used and hyp[lo - 1].word == hyp[lo].word: lo -= 1
        while hi + 1 < len(hyp) and hi + 1 not in used and hyp[hi + 1].word == hyp[hi].word: hi += 1
        out[w] = (verdict, "".join(c.text for c in hyp[lo:hi + 1]))
    return out
