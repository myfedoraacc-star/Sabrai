"""Run: python test_sabr.py   (no microphone or model needed)"""
import json, random, tempfile
from pathlib import Path
import sabr
from sabr import Session, Finder, Progress, plain, OK, NEAR, WRONG, PEEK

Q = json.loads((sabr.HERE / "quran.json").read_text(encoding="utf-8"))["surahs"]
say = lambda s, a: " ".join(w[1] for w in Q[s - 1]["ayahs"][a - 1])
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

# Spacing differences do not matter; skipped, swapped and slightly changed words do.
s = Session(Q, 2, 255); s.commit(say(2, 255).replace(" ", "", 3)); assert set(states(s)) == {OK}
s = Session(Q, 112); s.commit("قل الله أحد"); assert states(s) == [OK, WRONG, OK, OK]
s = Session(Q, 109, 2); s.commit("لا أعبد ما يعبدون"); assert states(s) == [OK, OK, OK, NEAR]
s = Session(Q, 1, 2); s.commit("الحمد لله ملك العالمين"); assert states(s)[2] == WRONG and s.slips

# Repeating from a few words back fixes the colour but the slip is still remembered.
s = Session(Q, 112); s.commit("قل الله أحد"); s.commit("قل هو الله أحد الله الصمد")
assert set(states(s)) == {OK} and s.pos == 6 and s.slips == {1}

# Skipping a whole ayah marks it; unrelated speech changes nothing.
s = Session(Q, 1); s.commit(say(1, 1)); s.commit(say(1, 3) + " " + say(1, 4)); assert WRONG in states(s) and s.ayah[s.pos] == 5
s = Session(Q, 112); assert not s.commit("كيف حالك يا صديقي") and s.pos == 0

# Live preview never shows a mistake; peeking counts as a slip.
s = Session(Q, 112); s.preview("قل هو الل"); assert s.live == {0, 1} and not s.state
s.peek(); assert s.state == {0: PEEK} and s.slips == {0}
s.jump(1); assert s.pos == 4; s.jump(-1); assert s.pos == 0 and not s.slips

# Voice search finds a random stretch of any ayah, even with a letter wrong.
f, rnd, hit = Finder(Q), random.Random(1), 0
for _ in range(150):
    n = rnd.randint(1, 114); a = rnd.randint(1, len(Q[n - 1]["ayahs"])); t = say(n, a)
    if len(plain(t)) < 20: hit += 1; continue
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
print("all checks passed")
