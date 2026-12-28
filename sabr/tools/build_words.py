"""Pair every displayed Uthmani word with its plain spelling. Usage: build_words.py TANZIL_DIR OUT"""
import json, re, sys
from functools import lru_cache

def plain(s):
    s = s.replace("\u0670", "ا").replace("ٱ", "ا")
    s = re.sub(r"[^\u0621-\u064A]", "", s).replace("ـ", "")
    return s.translate(str.maketrans("أإآىؤئة", "ااايويه", "ء"))

def dist(a, b):
    row = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        prev, row[0] = row[0], i
        for j, y in enumerate(b, 1):
            prev, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, prev + (x != y))
    return row[-1]

def display_words(text):
    """Pause marks and section signs are separate tokens; glue them to a neighbouring word."""
    out, lead = [], ""
    for t in text.split():
        if plain(t):
            out.append(lead + t); lead = ""
        elif out: out[-1] += " " + t
        else: lead += t + " "
    return out

def pair(shown, spoken):
    @lru_cache(None)
    def go(i, j):
        if i == len(shown) and j == len(spoken): return 0, ()
        best = (10**6, ())
        for a, b in ((1, 1), (1, 2), (2, 1), (1, 3)):
            if i + a <= len(shown) and j + b <= len(spoken):
                c, rest = go(i + a, j + b)
                c += dist("".join(map(plain, shown[i:i+a])), "".join(map(plain, spoken[j:j+b])))
                if c < best[0]: best = (c, ((" ".join(shown[i:i+a]), " ".join(spoken[j:j+b])),) + rest)
        return best
    return go(0, 0)

if __name__ == "__main__":
    src, dst = sys.argv[1:]
    load = lambda n: json.load(open(f"{src}/{n}.json", encoding="utf-8"))
    uth, cln, out, worst = load("uthmani"), load("simple-clean"), [], []
    for c in load("chapters")["chapters"]:
        n, ayahs = c["id"], []
        for u, s in zip(uth[str(n)], cln[str(n)], strict=True):
            shown, spoken = display_words(u["text"]), s["text"].split()
            if u["verse"] == 1 and n not in (1, 9):
                assert spoken[:4] == "بسم الله الرحمن الرحيم".split()
                shown, spoken = shown[4:], spoken[4:]
            cost, words = pair(tuple(shown), tuple(spoken))
            assert words and " ".join(w[0] for w in words) == " ".join(shown) and " ".join(w[1] for w in words) == " ".join(spoken)
            ayahs.append(words)
            worst += [(dist(plain(a), plain(b)) / len(plain(b)), n, u["verse"], a, b) for a, b in words]
        assert len(ayahs) == c["total_verses"]
        out.append({"name": c["transliteration"], "meaning": c["translation"], "ayahs": ayahs})
    assert len(out) == 114 and sum(len(s["ayahs"]) for s in out) == 6236
    json.dump({"credit": "Quran text: Tanzil Project, tanzil.net, CC BY 3.0 (verbatim copies only)", "surahs": out},
              open(dst, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("words", len(worst)); [print(*w) for w in sorted(worst, reverse=True)[:14]]
