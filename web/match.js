// Matching logic, ported from sabr/sabr.py. web/test.mjs checks the two agree.
export const OK = 'ok', NEAR = 'near', WRONG = 'wrong', PEEK = 'peek';

export const LETTERS = 'ءابتثجحخدذرزسشصضطظعغفقكلمنهوي';   // what the speech model can write, in its token order
const FOLD = { أ: 'ا', إ: 'ا', آ: 'ا', ٱ: 'ا', ى: 'ي', ئ: 'ي', ؤ: 'و', ة: 'ه' };
/** The bare Uthmani letters of a text, spelled the way the speech model spells them. */
export const letters = s => [...s].map(c => FOLD[c] || c).filter(c => LETTERS.includes(c)).join('');

const OPENINGS = ['أعوذ بالله من الشيطن الرجيم', 'بسم الله الرحمن الرحيم'].map(letters);

/** Letters the model heard, with how sure it was of each. hint(i, c): chance that c was spoken just before letter i. */
export class Heard {
  constructor(words, sure, hint = () => 0) {
    this.words = typeof words === 'string' ? words.split(/\s+/).map(letters).filter(Boolean) : words;
    this.text = this.words.join(''); this.sure = sure || Array(this.text.length).fill(1); this.hint = hint;
    this.starts = new Set(); let at = 0;
    for (const w of this.words) { this.starts.add(at); at += w.length; }
  }
  /** Without the first n words. */
  skip(n) {
    const k = this.words.slice(0, n).join('').length;
    return new Heard(this.words.slice(n), this.sure.slice(k), (i, c) => this.hint(i + k, c));
  }
  part(a, b) { let s = ''; for (let i = a; i < b; i++) s += (i > a && this.starts.has(i) ? ' ' : '') + this.text[i]; return s; }
}

// ---- Harakat: the second model's characters, and the comparison from sabr/harakat.py.
export const CHARS = ' ءأؤإئابةتثجحخدذرزسشصضطظعغـفقكلمنهوىي\u064B\u064C\u064D\u064E\u064F\u0650\u0651\u0652\u0653\u0654\u0670\u0671\u06DC\u06DF\u06E0\u06E2\u06E3\u06E5\u06E6\u06E7\u06E8\u06EA\u06EB\u06EC\u06ED';
const VOWELS = '\u064E\u064F\u0650\u064B\u064C\u064D', SHADDA = '\u0651';
// The letters that hold each short vowel long; \u06E5 and \u06E6 are the small waw and yaa.
const MADD = { '\u064E': 'اى', '\u064F': 'و\u06E5', '\u0650': 'يى\u06E6' };

/** [[character, certainty]] -> letters with their marks attached. */
function clusters(chars, word) {
  const out = [];
  for (const [c, p] of chars) {
    if (/\p{Mn}/u.test(c)) out.at(-1)?.marks.set(c, p);
    else if (c !== ' ' && c !== 'ـ' && CHARS.includes(c)) out.push({ letter: c, sure: p, word, marks: new Map() });
  }
  return out;
}
const vowel = c => [...c.marks].find(([m]) => VOWELS.includes(m)) || [null, 0];
const text = c => c.letter + [...c.marks.keys()].join('');

/** How sure it is that the vowel on seq[k] is long (dagger alif, or a long-vowel letter after it); 0 if short. */
function held(seq, k) {
  const c = seq[k];
  if (c.marks.has('\u0670')) return c.marks.get('\u0670');
  const [v] = vowel(c), n = seq[k + 1];
  return v && MADD[v] && n && MADD[v].includes(n.letter) && !vowel(n)[0] && !n.marks.has(SHADDA) && !n.marks.has('\u0652') ? n.sure : 0;
}

/** Check harakat of the words `shown` against what was heard. Map of word number -> [verdict, what was heard]. */
export function compare(heard, shown) {
  const ref = shown.flatMap((t, w) => clusters([...t].map(c => [c, 1]), w)), out = new Map(), spoken = [[]];
  for (const [c, p] of heard) c === ' ' ? spoken.push([]) : spoken.at(-1).push([c, p]);
  const hyp = spoken.flatMap((chars, n) => clusters(chars, n));
  if (!ref.length || !hyp.length) return out;
  const a = ref.map(c => letters(c.letter) || 'ـ').join(''), b = hyp.map(c => letters(c.letter) || 'ـ').join('');
  const rows = table(a, b, Array(b.length + 1).fill(0));
  let i = a.length, j = minAt(rows[i]);
  if (rows[i][j] > 0.4 * a.length) return out;
  const match = new Map(), missing = new Set(), extra = new Map();
  while (i) {
    if (j && rows[i][j] === rows[i - 1][j - 1] + (a[i - 1] !== b[j - 1])) { i--; j--; match.set(i, j); }
    else if (j && rows[i][j] === rows[i][j - 1] + 1) { j--; extra.set(j, ref[Math.min(i, ref.length - 1)].word); }
    else { i--; missing.add(ref[i].word); }
  }
  const end = shown.length - 1;
  let lastVowel = ref.length;
  ref.forEach((c, k) => { if (c.word === end && vowel(c)[0]) lastVowel = k; });
  for (let w = 0; w < shown.length; w++) {
    const at = [...ref.keys()].filter(k => ref[k].word === w), got = at.filter(k => match.has(k)).map(k => match.get(k));
    if (!got.length) { out.set(w, [null, '']); continue; }
    const lo = Math.min(...got), hi = Math.max(...got);
    let verdict = 'same';
    for (const k of at) {
      if (!match.has(k)) continue;
      const want = ref[k], have = hyp[match.get(k)];
      if (a[k] !== b[match.get(k)]) {
        if (have.sure >= 0.9) { if (verdict === 'same') verdict = 'unsure'; }
        else if (verdict === 'same') verdict = null;
        continue;
      }
      if (w === end && k >= lastVowel) continue;           // stopping drops the final vowel, and that is correct
      const [v] = vowel(want), [u, p] = vowel(have);
      if (v && u && v !== u) {
        if (p >= 0.85) verdict = 'vowel';
        else if (verdict !== 'vowel') verdict = 'unsure';
      } else if (verdict !== 'vowel' && !held(ref, k) !== !held(hyp, match.get(k))) {
        // sure of the long letter if one was heard, else of the short vowel that was heard in its place
        if ((held(hyp, match.get(k)) || p) >= 0.85) verdict = 'length';
        else if (verdict === 'same') verdict = 'unsure';
      } else if (k !== at[0] && have.marks.has(SHADDA) && !want.marks.has(SHADDA) && have.marks.get(SHADDA) >= 0.9 && verdict !== 'vowel' && verdict !== 'length')
        verdict = 'unsure';       // a shadda on a word's first letter comes from joining it to the word before
    }
    if (verdict === 'same' && missing.has(w)) verdict = null;
    if (verdict === 'same' && [...extra].some(([x, word]) => word === w && lo < x && x < hi && hyp[x].sure >= 0.9)) verdict = 'unsure';
    let from = lo, to = hi;
    const used = new Set(match.values());
    while (from && !used.has(from - 1) && hyp[from - 1].word === hyp[from].word) from--;
    while (to + 1 < hyp.length && !used.has(to + 1) && hyp[to + 1].word === hyp[to].word) to++;
    out.set(w, [verdict, hyp.slice(from, to + 1).map(text).join('')]);
  }
  return out;
}

/** Edit-distance table of q against ref, where row0[j] is the cost of starting at ref[j]. */
function table(q, ref, row0) {
  const rows = [row0];
  for (const c of q) {
    const prev = rows.at(-1), row = [prev[0] + 1];
    for (let j = 1; j <= ref.length; j++)
      row.push(Math.min(prev[j - 1] + (c !== ref[j - 1]), prev[j] + 1, row[j - 1] + 1));
    rows.push(row);
  }
  return rows;
}
const minAt = row => row.reduce((b, x, j) => x < row[b] ? j : b, 0);

/** Remove a leading isti'adha / basmala, which are recited but are not part of the ayah. */
function dropOpenings(heard, phrases) {
  for (const phrase of phrases) {
    let best = 0, cut = 0, text = '';
    heard.words.slice(0, 8).forEach((w, k) => {
      text += w;
      const d = table(text, phrase, [...Array(phrase.length + 1).keys()]).at(-1).at(-1);
      const like = 1 - d / Math.max(text.length, phrase.length);
      if (like > best) [best, cut] = [like, k + 1];
    });
    if (best >= 0.7) heard = heard.skip(cut);
  }
  return heard;
}

/** Any different letter is a mistake, unless the model itself was unsure what it heard. */
const verdict = s => !s || !s.wrong ? OK : s.doubt >= 0.5 ? NEAR : WRONG;

/** Match what was heard to the expected words near `pos`, letter by letter. Returns {first, last, slips} or null. */
export function align(heard, words, pos, ayah, back = 12, ahead = 300) {
  const lo = Math.max(0, pos - back), starts = new Map(), owner = [], q = heard.text;
  let ref = '', p0 = 0;
  for (let w = lo; w < words.length; w++) {
    if (w === pos) p0 = ref.length;
    if (ref.length > p0 + q.length + ahead && w > pos) break;
    starts.set(ref.length, w);
    ref += words[w];
    for (const _ of words[w]) owner.push(w);
  }
  const n = q.length, m = ref.length;
  if (!n || !m || pos >= words.length) return null;
  // Restarting a few words back is normal. Jumping ahead has to be earned, least of all to a new ayah.
  const row0 = Array(m + 1).fill(1e6);
  for (const [j, w] of starts) {
    const leap = ayah[w] !== ayah[w - 1] ? 3.5 + (j - p0) / 40 : 8 + (j - p0) / 10;
    row0[j] = j === p0 ? 0 : j < p0 ? 1.5 : Math.min(j - p0, leap);
  }
  const rows = table(q, ref, row0), slips = new Map();
  const slip = w => { if (!slips.has(w)) slips.set(w, { a: n, b: 0, wrong: 0, doubt: 0 }); return slips.get(w); };
  const span = (s, i) => { s.a = Math.min(s.a, i); s.b = Math.max(s.b, i + 1); };
  const err = (s, ...doubt) => { s.wrong++; s.doubt = Math.max(s.doubt, ...doubt); };
  const end = minAt(rows[n]);
  let i = n, j = end, hits = 0;
  while (i) {
    const here = rows[i][j];
    if (j && here === rows[i - 1][j - 1] + (q[i - 1] !== ref[j - 1])) {
      i--; j--;
      const s = slip(owner[j]); span(s, i);
      if (q[i] === ref[j]) hits++; else err(s, 1 - heard.sure[i], heard.hint(i, ref[j]));
    } else if (j && here === rows[i][j - 1] + 1) {          // an expected letter was not heard
      j--; err(slip(owner[j]), heard.hint(i, ref[j]));
    } else {                                                // a letter was heard that is not in the text
      i--; const s = slip(starts.has(j) ? owner[Math.min(j, m - 1)] : owner[j - 1]);
      span(s, i); err(s, 1 - heard.sure[i]);
    }
  }
  if (hits < n * 0.55 || end <= j) return null;
  const first = owner[j], last = owner[end - 1];
  for (let k = end; k < m && owner[k] === last; k++) slip(last).wrong++;
  for (const [w, s] of slips) if (q.slice(s.a, s.b) === words[w]) s.wrong = 0;   // right letters, merely aligned oddly
  return { first, last, slips };
}

/** What has been recited so far, for one surah from one ayah onwards. */
export class Session {
  constructor(quran, surah, ayah = 1, last) {
    this.surah = surah; this.name = quran[surah - 1].name;
    this.shown = []; this.words = []; this.ayah = [];
    quran[surah - 1].ayahs.slice(0, last).forEach((ws, a) => ws.forEach(([shown]) => {
      this.shown.push(shown); this.words.push(letters(shown)); this.ayah.push(a + 1);
    }));
    this.start = this.pos = this.ayah.indexOf(ayah);
    this.state = new Map(); this.said = new Map(); this.slips = new Set(); this.live = new Map(); this.lastSlip = null;
    this.last = last; this.vowels = new Set(); this.heardAt = null;
    this.lengths = new Set(); this.stray = null; this.stuck = false;
    this.openings = surah === 1 && ayah === 1 ? OPENINGS.slice(0, 1) : OPENINGS;
  }
  get done() { return this.pos >= this.words.length; }
  #align(heard) {
    if (typeof heard === 'string') heard = new Heard(heard);
    if (!this.state.size) heard = dropOpenings(heard, this.openings);
    return [heard, align(heard, this.words, this.pos, this.ayah)];
  }
  /** While reciting: judge finished words at once; the last two may still change, so only show them if right. */
  preview(text) {
    const [heard, hit] = this.#align(text);
    this.live = new Map();
    if (!hit) return;
    for (let w = this.pos; w <= hit.last; w++) {
      const s = hit.slips.get(w), state = w >= hit.first ? verdict(s) : WRONG;
      if (state !== OK && w > hit.last - 2) continue;
      this.live.set(w, state);
      if (state !== OK) this.said.set(w, w >= hit.first ? heard.part(s.a, s.b) : '');
    }
  }
  /** After a pause: judge every word. Returns false if what was heard is not this passage. */
  commit(text, cut = false) {
    this.live = new Map(); this.heardAt = null; this.stray = null;
    const [heard, hit] = this.#align(text);
    if (!heard.text) return true;
    if (!hit) {
      const sure = [...heard.sure].sort((a, b) => a - b)[heard.sure.length >> 1];
      if (heard.text.length >= 4 && sure >= 0.6 && !this.done) {
        this.#slip(this.pos, WRONG, heard.part(0, Math.min(heard.text.length, 40))); this.stray = this.pos;
      }
      return false;
    }
    let { first, last, slips } = hit;
    if (cut && verdict(slips.get(last)) !== OK) last--;       // audio was cut mid-word, so judge it next time
    for (let w = this.pos; w < first; w++) this.#mark(w, WRONG, '');
    for (let w = first; w <= last; w++) { const s = slips.get(w); this.#mark(w, verdict(s), s ? heard.part(s.a, s.b) : ''); }
    const start = this.pos;
    this.pos = Math.max(this.pos, last + 1);
    const wrong = [];
    for (let w = start; w <= last; w++) if (this.state.get(w) === WRONG) wrong.push(w);
    if (this.stuck && wrong.length) this.pos = wrong[0];       // the next phrase starts at the mistake, to be said again
    if (last >= first) this.heardAt = [first, last];
    return true;
  }
  /** Apply the harakat model's opinion of the phrase that began at word `first`. */
  refine(first, results) {
    for (const [k, [verdict, said]] of results) {
      const w = first + k, state = this.state.get(w);
      if (!state || state === PEEK) continue;
      if (verdict === 'vowel' || verdict === 'length') {
        this.#slip(w, WRONG, said); this.vowels.add(w); verdict === 'length' ? this.lengths.add(w) : this.lengths.delete(w);
      } else if (verdict === 'unsure' && state === OK && !this.slips.has(w)) this.#slip(w, NEAR, said);
      else if (state !== OK && verdict === 'same') {       // two listeners disagree: mark to check, do not accuse
        this.state.set(w, NEAR); this.said.set(w, said); this.slips.delete(w);
      } else if (state !== OK && said && this.said.get(w)) this.said.set(w, said);       // keep "skipped" as skipped
    }
  }
  #mark(w, state, said) {
    if (state === OK) this.state.set(w, OK);                  // a repeat can fix a word...
    else if (w >= this.pos) this.#slip(w, state, said);       // ...never spoil one
  }
  #slip(w, state, said) {
    this.state.set(w, state); this.said.set(w, said); this.lastSlip = w;
    if (state !== NEAR) this.slips.add(w);
  }
  peek() { if (!this.done) { this.#slip(this.pos, PEEK, ''); this.pos++; } }
  /** Move to the start of a neighbouring ayah when tracking and reciter disagree. */
  jump(step) {
    const here = this.ayah[Math.min(this.pos, this.ayah.length - 1)];
    const target = Math.min(Math.max(here + step, this.ayah[this.start]), this.ayah.at(-1));
    this.pos = this.ayah.indexOf(target); this.live = new Map(); this.lastSlip = null;
    for (const w of [...this.state.keys()]) if (w >= this.pos) { this.state.delete(w); this.slips.delete(w); this.vowels.delete(w); this.lengths.delete(w); this.said.delete(w); }
  }
  summary() {
    const slipped = new Map();
    for (const w of this.slips) slipped.set(this.ayah[w], (slipped.get(this.ayah[w]) || 0) + 1);
    return { judged: this.state.size, clean: [...this.state.keys()].filter(w => !this.slips.has(w)).length,
             near: [...this.state.values()].filter(s => s === NEAR).length, slipped };
  }
  /** [[word, kind, what was said]] in order, including words later corrected. */
  mistakes() {
    return [...this.said.keys()].filter(w => this.slips.has(w) || this.state.get(w) === NEAR).sort((a, b) => a - b)
      .map(w => [w, this.state.get(w) === PEEK ? PEEK : this.slips.has(w) ? WRONG : NEAR, this.said.get(w)]);
  }
}

/** Find where in the Quran a recited snippet comes from, by voting on shared 4-letter runs. */
export class Finder {
  constructor(quran) {
    this.where = []; this.index = new Map();
    const parts = [];
    quran.forEach((s, i) => s.ayahs.forEach((ws, a) => {
      const t = ws.map(w => letters(w[0])).join('');
      parts.push(t);
      for (const _ of t) this.where.push([i + 1, a + 1]);
    }));
    this.text = parts.join('');
    for (let i = 0; i < this.text.length - 3; i++) {
      const k = this.text.slice(i, i + 4), at = this.index.get(k);
      at ? at.push(i) : this.index.set(k, [i]);
    }
  }
  find(text, limit = 6, least = 0.6) {
    const heard = typeof text === 'string' ? new Heard(text) : text;
    const q = dropOpenings(heard, OPENINGS.slice(0, 1)).text, votes = new Map();
    for (let i = 0; i < q.length - 3; i++)
      for (const p of this.index.get(q.slice(i, i + 4)) || []) {
        const b = Math.floor((p - i) / 6); votes.set(b, (votes.get(b) || 0) + 1);
      }
    const scored = [];
    for (const [b] of [...votes].sort((x, y) => y[1] - x[1]).slice(0, 40)) {
      const at = Math.max(b * 6 - 6, 0), near = this.text.slice(at, at + q.length + 18);
      const rows = table(q, near, Array(near.length + 1).fill(0));
      let i = q.length, j = minAt(rows[i]);
      const score = 1 - rows[i][j] / q.length;
      if (score < least) continue;
      while (i) {
        if (j && rows[i][j] === rows[i - 1][j - 1] + (q[i - 1] !== near[j - 1])) { i--; j--; }
        else if (j && rows[i][j] === rows[i][j - 1] + 1) j--;
        else i--;
      }
      scored.push([score, this.where[Math.min(at + j, this.where.length - 1)]]);
    }
    const out = new Map();
    for (const [, r] of scored.sort((x, y) => y[0] - x[0])) if (!out.has(r.join(':'))) out.set(r.join(':'), r);
    return [...out.values()].slice(0, limit);
  }
}

const simpleName = s => s.toLowerCase().replace(/[^a-z0-9]/g, '').replaceAll('aa', 'a').replaceAll('ee', 'i')
  .replaceAll('oo', 'u').replaceAll('ou', 'u').replace(/h+$/, '');

/** '2:255', '36', 'yasin' or 'the cow' -> [[surah, ayah]] */
export function filterSurahs(quran, query) {
  const m = query.match(/^\s*(\d+)(?:[\s:]+(\d*))?\s*$/);
  if (m) {
    const s = +m[1], a = +(m[2] || 1);
    return quran[s - 1] && a >= 1 && a <= quran[s - 1].ayahs.length ? [[s, a]] : [];
  }
  const q = simpleName(query);
  return quran.flatMap((s, i) => simpleName(s.name).includes(q) || simpleName(s.meaning).includes(q) ? [[i + 1, 1]] : []);
}

const day = (ago = 0) => { const d = new Date(); d.setDate(d.getDate() - ago); return d.toLocaleDateString('sv'); };

/** Saved progress; same shape as the desktop app's progress.json. */
export class Progress {
  constructor(store) {
    this.store = store; this.data = { revise: {}, days: {}, last: {}, when: 'live', buzz: true, stuck: false };
    let raw = null;
    try { raw = store.getItem('sabr'); if (raw) Object.assign(this.data, JSON.parse(raw)); }
    catch { if (raw) store.setItem('sabr-broken', raw); }      // keep damaged data, never overwrite it
  }
  save() { this.store.setItem('sabr', JSON.stringify(this.data)); }
  /** again: the same recitation, re-judged once harakat were checked, so its words are not counted twice. */
  record(s, again = false) {
    const { judged, clean, slipped } = s.summary();
    if (!judged) return;
    const left = new Set();
    for (let w = 0; w < s.words.length; w++) if (!s.state.has(w)) left.add(s.ayah[w]);
    for (const w of s.state.keys())
      if (!left.has(s.ayah[w]) && !slipped.has(s.ayah[w])) delete this.data.revise[`${s.surah}:${s.ayah[w]}`];
    for (const [a, n] of slipped) this.data.revise[`${s.surah}:${a}`] = n;
    if (!again) this.data.days[day()] = (this.data.days[day()] || 0) + judged;
    this.data.last[s.surah] = [clean, judged, day()];
    this.save();
  }
  get revise() {
    return Object.keys(this.data.revise).map(k => k.split(':').map(Number)).sort((x, y) => x[0] - y[0] || x[1] - y[1]);
  }
  get streak() {
    let n = 0, ago = this.data.days[day()] ? 0 : 1;
    while (this.data.days[day(ago)]) { n++; ago++; }
    return n;
  }
}
