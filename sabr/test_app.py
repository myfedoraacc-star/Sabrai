"""Run: python test_app.py   Harakat checks, features, and a drive through every screen (no microphone or models needed)."""
import json, os, random, sys, tempfile, time
from datetime import date
from pathlib import Path

home = tempfile.TemporaryDirectory(); os.environ["XDG_DATA_HOME"] = home.name
import harakat, sabr, study
from sabr import App, Heard, Progress, Session, letters, distance, filter_surahs, OK, NEAR, WRONG

Q = json.loads((sabr.HERE / "quran.json").read_text(encoding="utf-8"))["surahs"]
shown = lambda s, a: [w[0] for w in Q[s - 1]["ayahs"][a - 1]]
hear = lambda words, p=1.0: [(c, p) for c in " ".join(words) if c in harakat.CHARS]
check = lambda heard, words: harakat.compare(heard, words, letters, distance)
rng = random.Random(4)
def wait(ok, t=10):
    end = time.time() + t
    while not ok() and time.time() < end: time.sleep(0.01)
    return ok()

# Reciting any ayah with its own harakat raises nothing, also when the last vowel is dropped at the stop.
bad = []
for s, a in study.all_ayahs(Q):
    r = check(hear(shown(s, a)), shown(s, a))
    if any(v != "same" for v, _ in r.values()): bad.append((s, a, r))
assert not bad, (len(bad), bad[:3])
stopped = shown(1, 2)[:-1] + ["ٱلْعَٰلَمِين"]
assert {v for v, _ in check(hear(stopped), shown(1, 2)).values()} == {"same"}

# One changed vowel anywhere but the final one is caught, on the right word, and nothing else is.
names = {"\u064E": "\u0650", "\u0650": "\u064F", "\u064F": "\u064E"}
caught = tried = 0
for _ in range(1500):
    s = rng.randint(1, 114); a = rng.randint(1, len(Q[s - 1]["ayahs"])); ws = shown(s, a)
    if len(ws) < 3: continue
    w = rng.randrange(len(ws) - 1); at = [i for i, c in enumerate(ws[w]) if c in names]
    if not at: continue
    i = rng.choice(at); said = ws[:w] + [ws[w][:i] + names[ws[w][i]] + ws[w][i + 1:]] + ws[w + 1:]
    r = check(hear(said), ws); tried += 1
    caught += r[w][0] == "vowel" and all(v == "same" for k, (v, _) in r.items() if k != w)
print(f"harakat: {caught} of {tried} changed vowels caught"); assert caught >= 0.99 * tried
# A long vowel cut short, or a short one drawn out, is a length mistake; the whole spoken word is reported.
r = check(hear("مَلِكِ يَوْمِ ٱلدِّينِ".split()), shown(1, 4)); assert r[0] == ("length", "مَلِكِ"), r
r = check(hear("قُلْ هُوَ ٱللَّاهُ أَحَدٌ".split()), shown(112, 1)); assert r[2] == ("length", "ٱللَّاهُ"), r
s = Session(Q, 1, 4); s.commit("ملك يوم الدين"); s.refine(s.start, {0: ("length", "مَلِكِ")}); assert s.lengths == {s.start} and s.state[s.start] == WRONG
# When unsure of the vowel it only marks the word; openings before the ayah do not confuse it.
said = "قُلْ هُوِ ٱللَّهُ أَحَدٌ".split(); r = check(hear(said, 0.7), shown(112, 1)); assert r[1][0] == "unsure"
r = check(hear("بِسْمِ ٱللَّهِ ٱلرَّحْمَٰنِ ٱلرَّحِيمِ".split() + said), shown(112, 1)); assert [v for v, _ in r.values()] == ["same", "vowel", "same", "same"]
assert check(hear("كيف حالك اليوم".split()), shown(112, 1)) == {}

# How both listeners combine.
s = Session(Q, 112); s.commit("قل هو الله احد"); s.refine(0, {1: ("vowel", "هُوِ")}); assert s.state[1] == WRONG and s.vowels == {1} and s.said[1] == "هُوِ"
s = Session(Q, 112); s.commit("قل الله احد"); assert s.state[1] == WRONG; s.refine(0, {1: ("same", "هُوَ")}); assert s.state[1] == NEAR and not s.slips
s = Session(Q, 112); s.commit("قل هي الله احد"); s.refine(0, {1: (None, "هِيَ")}); assert s.state[1] == WRONG and s.said[1] == "هِيَ" and s.slips == {1}

# Scopes, goals, tests, similar ayahs.
find = lambda t: filter_surahs(Q, t)
assert len(study.all_ayahs(Q)) == 6236 and sum(len(study.scope(Q, f"juz {n}", find)[1]) for n in range(1, 31)) == 6236
assert study.scope(Q, "juz 31", find) is None and study.scope(Q, "2:5-3", find) is None and study.scope(Q, "2:1-5", find)[1] == [(2, k) for k in range(1, 6)]
g = study.parse_goal(Q, "kahf every friday", find); assert g["when"] == "friday" and study.goal_progress(g, {"18:1"}, Q, find) == (1, 110)
assert study.parse_goal(Q, "20 ayahs daily", find)["count"] == 20 and study.parse_goal(Q, "kahf", find) is None and study.parse_goal(Q, "zzz daily", find) is None
rounds = study.test_rounds(Q, study.scope(Q, "juz 30", find)[1], rng=rng); assert len(rounds) == 5 and all(c[1] + 1 == a <= last for c, a, last in rounds)
assert study.Similar(Q, letters).find((2, 48))[0][0] == (2, 123)
assert study.best_streak(["2026-01-01", "2026-01-02", "2026-01-04"]) == 2

# ---- Drive the app itself.
made = []
class Fake(sabr.Listener):
    """A microphone that hears whatever the test says."""
    def start(self): made.append(self); return self
    def stop(self):
        if not self.stopping: self.stopping = True; self.on_end()
def speak(heard, live=False):
    m = made[-1]; m.on_live(Heard(heard)) if live else m.on_final(Heard(heard), False, sabr.np.zeros(1600, sabr.np.float32))
def settle(): 
    for _ in range(200):
        if not app.pending: return
        time.sleep(0.01)
    raise AssertionError("check never finished")
def press(*keys):
    for k in keys: app.key(k); assert app.draw(100, 40, 10, 20)
row = lambda name: next(i for i, r in enumerate(app.rows) if name in r.name)
def go(name): app.at = row(name); press("enter")
sabr.Listener = Fake
text = {}
progress = Progress(); app = App(Q, progress, lambda audio: Heard(""), checker=lambda audio: text.get("heard", []), play_with=["true"])
app.finder = sabr.Finder(Q)

press(*"112"); assert app.rows[0].name == "Al-Ikhlaas" or "khl" in app.rows[0].name; press("enter"); assert app.screen == "recite"
text["heard"] = hear("قُلْ هُوِ ٱللَّهُ أَحَدٌ".split()); speak("قل هو", live=True); assert app.session.live
speak("قل هو الله احد"); settle(); assert app.session.vowels == {1}; press("b", "h", "h", "p", "m"); assert app.screen in ("recite", "list")
if app.screen == "list": press("esc")
assert app.screen == "recite"; press("esc"); settle(); assert app.screen == "summary", app.screen
assert progress.data["log"][0]["kind"] == "vowel" and progress.data["log"][0]["clip"] and progress.data["bookmarks"] == [[112, 2]]
press("down", "r"); text["heard"] = []; speak("قل هو الله احد الله الصمد"); speak(" ".join(letters(w) for a in (3, 4) for w in shown(112, a))); settle()
assert app.screen == "summary" and "112:1" not in progress.data["revise"] and "112:1" in progress.data["known"]
press("enter"); assert app.screen == "list" and not app.parent

press("esc") if app.query else None; press("tab"); assert app.title == "Menu"
go("Mistake history"); assert "wrong harakat" in app.rows[-1].info; press("enter", "esc")
go("Statistics"); assert any("Streak" == r.name for r in app.rows); press("esc")
go("Goals"); press(*"20 ayahs daily", "enter"); assert progress.data["goals"] and "of 20" in app.rows[0].info; press("del"); assert not progress.data["goals"]; press("esc")
go("Bookmarks"); assert app.rows; press("del"); assert not app.rows and progress.data["bookmarks"] == []; press("esc")
go("Reciter"); press("enter"); assert progress.data["repeat"] == 2; press(*"husary"); go("Husary"); assert "Husary" in progress.data["reciter"]
go("Find by voice"); speak(" ".join(letters(w) for w in shown(2, 255)[:8])); assert app.rows[0].label == "2:255"; press("esc")
folder = sabr.DATA / "translations"; folder.mkdir(parents=True); (folder / "english_pickthall.json").write_text(json.dumps({"1": [{"verse": 1, "text": "word " * 90}]}))
go("Translation"); press(*"pickthall", "enter"); wait(lambda: (app.translation or {}).get((1, 1), "").startswith("word")); assert app.translation[1, 1].startswith("word")

go("Test me"); press(*"juz 30"); press("enter"); assert app.test and app.screen == "recite"
for n in range(5):
    s = app.session; assert s.first < s.start; speak(" ".join(s.words[s.start:])); settle(); assert app.screen == "summary" and app.test["done"] == n + 1; press("enter")
assert app.test is None and progress.data["tests"] == 1 and app.screen == "list"

# Listening: each ayah is played as often as asked, from the saved files, then it stops.
audio = sabr.DATA / "audio" / progress.data["reciter"]; audio.mkdir(parents=True)
for a in range(1, 5): (audio / f"112{a:03d}.mp3").write_bytes(b"x")
heard = []; r = study.Reciter(sabr.DATA / "audio", heard.append, lambda p: heard.append(p), ["true"]).play(progress.data["reciter"], [(112, 3), (112, 4)], 2)
for _ in range(100):
    if "" in heard: break
    time.sleep(0.02)
assert heard == [(112, 3)] * 2 + [(112, 4)] * 2 + [""], heard
heard = []; study.Reciter(sabr.DATA / "audio", heard.append, lambda p: heard.append(p), ["false"]).play(progress.data["reciter"], [(112, 3)], 1); wait(lambda: heard and "Could not play" in heard[-1]); assert "Could not play" in heard[-1]
app.recite(112, 1); press("left", "right", "l"); time.sleep(0.4); press("l", "esc")

# Every screen survives odd window sizes, and saved data loads again.
for size in ((50, 16, 8, 16), (200, 60, 12, 24)):
    for screen in (app.home, app.menu, app.stats, app.tests, lambda: app.recite(1, 1)): screen(); assert app.render(size)
app.recite(1, 1); app.key("esc"); settle()
assert Progress().data["tests"] == 1
go_menu = app.menu(); go("Delete my recordings"); assert not list(app.clips.folder.glob("*.wav"))
old = Path(home.name) / "old.json"; old.write_text('{"revise": {"2:1": 1}, "days": {"2026-01-01": 5}, "last": {}}'); p = Progress(old); assert p.data["revise"] and p.data["log"] == []
print("all checks passed")

# Redo: only the wrong ayahs come back, one at a time. "At the end" hides mistakes until the summary.
app.home(); progress = app.progress; progress.data["when"] = "live"; app.menu(); go("Show mistakes"); assert progress.data["when"] == "end"
app.recite(112, 1); s = app.session; assert s.quiet
s.commit("قل هي الله احد الله الصمد"); s.commit("لم يلد ولم يولد ولم يكن له كفوا احد"); assert s.slips and app.draw(100, 40, 10, 20)[1]
app.finish(); wrong = sorted(s.summary()[2]); assert app.screen == "summary" and wrong
press("w"); r = app.session; assert app.screen == "recite" and r.ayah[r.start] == wrong[0] and r.ayah[-1] == wrong[0] and len(app.redo) == len(wrong) - 1
press("r"); assert app.session.ayah[-1] == wrong[0]
while True:
    r = app.session; r.commit(" ".join(r.words[r.start:])); app.finish()
    if not app.redo: break
    press("enter")
press("enter"); assert app.screen == "list" and not app.redo
progress.data["when"] = "live"; app.save()
print("redo and end-only mistakes: passed")
# "Don't go on until fixed": the next phrase starts at the first mistake, so it has to be said again.
s = Session(Q, 112); s.stuck = True; s.commit("قل الله احد"); assert s.state[1] == WRONG and s.pos == 1, s.pos
s = Session(Q, 112); s.commit("قل الله احد"); assert s.pos == 4          # without it, you go on
# buzz() sounds the terminal bell on a mistake
import io, contextlib
buf = io.StringIO()
with contextlib.redirect_stdout(buf): sabr.buzz()
assert buf.getvalue() == "\a" or os.name == "nt"
print("stuck and buzz: passed")
