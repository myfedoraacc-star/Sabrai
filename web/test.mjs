// Run: node web/test.mjs   (no microphone or model needed)
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { Session, Finder, Progress, filterSurahs, plain } from './match.js';
import { Segmenter } from './listen.js';

const Q = JSON.parse(readFileSync(new URL('../sabr/quran.json', import.meta.url))).surahs;
const say = (s, a) => Q[s - 1].ayahs[a - 1].map(w => w[1]).join(' ');
const states = s => Array.from({ length: s.pos - s.start }, (_, i) => s.state.get(s.start + i));
const fresh = (n, a, ...texts) => { const s = new Session(Q, n, a); texts.forEach(t => s.commit(t)); return s; };

// Clean recitation of every ayah in the Quran is accepted with no false alarm.
Q.forEach((su, i) => {
  const s = new Session(Q, i + 1);
  su.ayahs.forEach((_, a) => assert(s.commit(say(i + 1, a + 1)), `${i + 1}:${a + 1}`));
  assert(s.done && [...s.state.values()].every(v => v === 'ok'), `surah ${i + 1}`);
});

const ok4 = ['ok', 'ok', 'ok', 'ok'];
let s = fresh(112, 1, 'أعوذ بالله من الشيطان الرجيم بسم الله الرحمن الرحيم'); assert(s.pos === 0 && !s.state.size);
s.commit('بسم الله الرحمن الرحيم ' + say(112, 1)); assert.deepEqual(states(s), ok4);
assert.deepEqual(states(fresh(1, 1, 'أعوذ بالله من الشيطان الرجيم ' + say(1, 1))), ok4);
assert.deepEqual(states(fresh(112, 1, 'قُلْ هُوَ اللَّٰهُ أَحَدٌ')), ok4);
assert.deepEqual(states(fresh(112, 1, 'قل الله أحد')), ['ok', 'wrong', 'ok', 'ok']);
assert.deepEqual(states(fresh(109, 2, 'لا أعبد ما يعبدون')), ['ok', 'ok', 'ok', 'near']);
s = fresh(112, 1, 'قل الله أحد', 'قل هو الله أحد الله الصمد'); assert(s.pos === 6 && states(s).every(v => v === 'ok') && [...s.slips].join() === '1');
s = fresh(1, 1, say(1, 1), say(1, 3) + ' ' + say(1, 4)); assert(states(s).includes('wrong') && s.ayah[s.pos] === 5);
s = new Session(Q, 112); assert(!s.commit('كيف حالك يا صديقي') && s.pos === 0);
s.preview('قل هو الل'); assert([...s.live].join() === '0,1' && !s.state.size);
s.peek(); assert(s.state.get(0) === 'peek' && s.slips.has(0)); s.jump(1); assert(s.pos === 4); s.jump(-1); assert(s.pos === 0 && !s.slips.size);
s = new Session(Q, 2, 255); s.jump(-1); assert(s.pos === s.start);

const f = new Finder(Q); let hits = 0, n = 0;
for (let k = 0; k < 6236; k += 41) {
  let i = k, su = 0; while (i >= Q[su].ayahs.length) i -= Q[su++].ayahs.length;
  const t = say(su + 1, i + 1); if (plain(t).length < 20) continue;
  n++; hits += f.find(t.slice(0, 9) + 'ز' + t.slice(10)).some(r => say(...r) === t);
}
console.log(`voice search ${hits} / ${n}`); assert(hits >= n * 0.95);

const pick = q => filterSurahs(Q, q).map(String);
assert.deepEqual([pick('2:255'), pick('36'), pick('115'), pick('1:8'), pick('').length], [['2,255'], ['36,1'], [], [], 114]);
for (const [q, n] of [['fatiha', 1], ['yasin', 36], ['baqarah', 2], ['the cow', 2]]) assert(pick(q).includes(`${n},1`), q);

const m = new Map(), store = { getItem: k => m.get(k) ?? null, setItem: (k, v) => m.set(k, v) };
new Progress(store).record(fresh(112, 1, 'قل الله أحد')); assert.deepEqual(new Progress(store).revise, [[112, 1]]); assert(new Progress(store).streak === 1);
new Progress(store).record(fresh(112, 1, say(112, 1))); assert.deepEqual(new Progress(store).revise, []);
m.set('sabr', '{bad'); new Progress(store); assert(m.get('sabr-broken') === '{bad');

// Splitting at pauses: two phrases over room noise give two pieces; a long phrase is cut but nothing is lost.
const noise = (sec, level) => Array.from({ length: sec * 20 }, () => Float32Array.from({ length: 800 }, () => (Math.random() - 0.5) * 2 * level * 1.73));
const run = frames => { const out = []; const g = new Segmenter((a, cut) => out.push([a.length / 16000, cut])); frames.forEach(x => g.push(x)); g.flush(); return out; };
for (const room of [0.001, 0.008]) {
  const two = run([...noise(1, room), ...noise(2, 0.08), ...noise(1.5, room), ...noise(3, 0.08), ...noise(1.5, room)]);
  assert(two.length === 2 && two.every(x => !x[1]) && two[0][0] > 2 && two[0][0] < 2.8, JSON.stringify(two));
}
const long = run([...noise(1, 0.001), ...noise(45, 0.08), ...noise(1, 0.001)]);
assert(long.length === 3 && long[0][1] && !long[2][1] && Math.abs(long.reduce((t, x) => t + x[0], 0) - 45.5) < 0.6, JSON.stringify(long));
assert(run(noise(10, 0.002)).length === 0);
console.log('all checks passed');
