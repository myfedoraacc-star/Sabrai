"""Run: python test_sabr.py   (no microphone or model needed)"""
import json, random, tempfile
from pathlib import Path
import sabr
import numpy as np
from sabr import Session, Finder, Progress, Heard, letters, OK, NEAR, WRONG, PEEK

Q = json.loads((sabr.HERE / "quran.json").read_text(encoding="utf-8"))["surahs"]
say = lambda s, a: " ".join(letters(w[0]) for w in Q[s - 1]["ayahs"][a - 1])
states = lambda s: [s.state.get(w) for w in range(s.start, s.pos)]

# Clean recitation of every ayah in the Quran is accepted with no false alarm.
for n, su in enumerate(Q, 1):
    s = Session(Q, n)
    for a in range(1, len(su["ayahs"]) + 1):
        assert s.commit(say(n, a)), (n, a)
    assert s.done and set(s.state.values()) == {OK}, (n, [k for k, v in s.state.items() if v != OK][:5])

# Openings are ignored, unless the basmala is the ayah itself.
s = Session(Q, 112); s.commit("أعوذ بالله من الشيطان الرجيم بسم الله الرحمن الرحيم"); assert s.pos == 0 and not s.state
s.commit("بسم الله الرحمن الرحيم " + say(112, 1)); assert states(s) == [OK] * 4
s = Session(Q, 1); s.commit("أعوذ بالله من الشيطان الرجيم " + say(1, 1)); assert states(s) == [OK] * 4

# Spacing differences do not matter. Any other difference is a mistake, and says what was heard.
s = Session(Q, 2, 255); s.commit(say(2, 255).replace(" ", "", 3)); assert set(states(s)) == {OK}
s = Session(Q, 112); s.commit("قل الله أحد"); assert states(s) == [OK, WRONG, OK, OK] and s.said == {1: ""}
s = Session(Q, 109, 2); s.commit("لا أعبد ما يعبدون"); assert states(s) == [OK, OK, OK, WRONG]
assert s.said[s.start + 3] == "يعبدون" and s.words[s.start + 3] == "تعبدون"
s = Session(Q, 1, 2); s.commit("الحمد لله ملك العالمين"); assert states(s)[2] == WRONG and s.said[6] == "ملك"
s = Session(Q, 112); s.commit("قل هو الله الواحد احد"); assert WRONG in states(s) and "الواحد" in " ".join(s.said.values())

# If the model was unsure of the differing letter, the word is marked unclear rather than wrong.
s = Session(Q, 109, 2); s.commit(Heard("لا أعبد ما يعبدون", [1.0] * 8 + [0.3] + [1.0] * 5)); assert states(s)[3] == NEAR and not s.slips
s = Session(Q, 109, 2); s.commit(Heard("لا أعبد ما يعبدون", None, lambda i, c: 0.6 if c == "ت" else 0)); assert states(s)[3] == NEAR

# Repeating from a few words back fixes the colour but the slip is still remembered.
s = Session(Q, 112); s.commit("قل الله أحد"); s.commit("قل هو الله أحد الله الصمد")
assert set(states(s)) == {OK} and s.pos == 6 and s.slips == {1} and s.mistakes() == [(1, WRONG, "")]

# Skipping a whole ayah marks it. Another passage is not accepted, and what was said is kept.
s = Session(Q, 1); s.commit(say(1, 1)); s.commit(say(1, 3) + " " + say(1, 4)); assert WRONG in states(s) and s.ayah[s.pos] == 5
s = Session(Q, 112); assert not s.commit(say(113, 2)) and s.pos == 0 and s.state == {0: WRONG} and s.said[0].startswith("من شر")
s = Session(Q, 112); assert not s.commit(Heard("كيف حالك", [0.2] * 7)) and not s.state      # mumbling is not a mistake

# Live: finished words are judged at once, the newest two only when right.
s = Session(Q, 112); s.preview("قل هو الل"); assert s.live == {0: OK, 1: OK} and not s.state
s = Session(Q, 2, 255); s.preview("الله لا اله الا هو القيوم لا تاخذه"); k = s.start + 5; assert s.live[k] == WRONG and s.live[k + 1] == OK
s = Session(Q, 112); s.peek(); assert s.state == {0: PEEK} and s.slips == {0}
s.jump(1); assert s.pos == 4; s.jump(-1); assert s.pos == 0 and not s.slips

# Letters are written down from the likeliest sound at each instant.
lp = np.full((9, 31), -9.0); [lp.__setitem__((f, k), -0.01) for f, k in enumerate([22, 22, 0, 24, 30, 27, 0, 28, 28])]
assert sabr.decode(lp).words == ["قل", "هو"]

# Voice search finds a random stretch of any ayah, even with a letter wrong.
f, rnd, hit = Finder(Q), random.Random(1), 0
for _ in range(150):
    n = rnd.randint(1, 114); a = rnd.randint(1, len(Q[n - 1]["ayahs"])); t = say(n, a)
    if len(letters(t)) < 20: hit += 1; continue
    t = t[:9] + "ز" + t[10:]
    hit += any(say(*r) == say(n, a) or r == (n, a) for r in f.find(t))
print("voice search", hit, "/ 150"); assert hit >= 142

# Surah filter
pick = lambda q: sabr.filter_surahs(Q, q)
assert pick("2:255") == [(2, 255)] and pick("36") == [(36, 1)] and pick("115") == pick("1:8") == []
for q, n in (("fatiha", 1), ("yasin", 36), ("rahman", 55), ("baqarah", 2), ("the cow", 2), ("ikhlas", 112)): assert (n, 1) in pick(q), q
assert len(pick("")) == 114

# Progress: slips are saved, a clean recitation clears them, a damaged file is kept aside.
with tempfile.TemporaryDirectory() as d:
    p = Path(d) / "p.json"; s = Session(Q, 112); s.commit("قل الله أحد"); Progress(p).record(s)
    assert Progress(p).data["revise"] == {"112:1": 1} and Progress(p).streak() == 1
    s = Session(Q, 112); s.commit(say(112, 1)); Progress(p).record(s); assert Progress(p).data["revise"] == {}
    p.write_text("{bad"); Progress(p); assert p.with_suffix(".broken").read_text() == "{bad"

assert sabr.parse_keys(b"a\x1b[A\x1b") == ["a", "up", "esc"]

# Splitting at pauses: two phrases over room noise give two pieces; a long phrase is cut but nothing is lost.
rng = np.random.default_rng(0)
noise = lambda sec, level: rng.normal(0, level, int(sec * 16000)).astype(np.float32).reshape(-1, 800)
def split(*parts):
    out = []; g = sabr.Segmenter(lambda a, cut: out.append((len(a) / 16000, cut)))
    for f in np.concatenate(parts): g.push(f)
    g.flush(); return out
for room in (0.0005, 0.008):
    two = split(noise(1, room), noise(2, 0.08), noise(1.5, room), noise(3, 0.08), noise(1.5, room))
    assert len(two) == 2 and 2 < two[0][0] < 2.8 and not two[0][1], two
long = split(noise(1, 0.001), noise(45, 0.08), noise(1, 0.001)); assert len(long) == 3 and long[0][1] and abs(sum(x[0] for x in long) - 45.5) < 0.6, long
assert not split(noise(10, 0.002))
print("all checks passed")
