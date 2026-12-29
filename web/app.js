import { Session, Finder, Heard, Progress, filterSurahs, LETTERS, OK, NEAR, WRONG, PEEK, compare } from './match.js';
import { openMic, Segmenter } from './listen.js';

const $ = id => document.getElementById(id);
let quran, progress, finder, session, spans = [], painted = [], screen = 'pick', hidden = true;
let stopMic = null, segmenter = null, wake = null, opening = false;

const note = t => { $('note').textContent = t; };

// ---------------------------------------------------------------- speech model
// In the Android app a native engine runs the models (several cores, much faster). In a browser the worker does.
const native = window.SabrNative, natives = new Map();
window.sabrNative = r => natives.get(r.m)?.(r);
function base64(floats) {
  const b = new Uint8Array(floats.buffer, floats.byteOffset, floats.byteLength);
  let s = '';
  for (let i = 0; i < b.length; i += 32768) s += String.fromCharCode.apply(null, b.subarray(i, i + 32768));
  return btoa(s);
}
/** A worker for one model ('live' or 'harakat'). Natively it only makes the features and reads the answer. */
function speechWorker(name) {
  const w = new Worker(new URL('./asr.js', import.meta.url), { type: 'module' });
  if (!native) return w;
  const shim = {
    postMessage: (m, transfer) => m.load ? native.load(name) : w.postMessage(m, transfer || []),
    terminate: () => { w.terminate(); natives.delete(name); },
  };
  w.postMessage({ native: name });
  w.onerror = e => shim.onerror?.(e);
  w.onmessage = ({ data }) => data.run ? native.run(name, data.run.rid, base64(data.run.features), data.run.frames) : shim.onmessage({ data });
  natives.set(name, r => r.rid ? w.postMessage({ output: r }) : shim.onmessage({ data: r }));
  return shim;
}
const worker = speechWorker('live');
const waiting = new Map();
let ready = false, loading = false, nextId = 1;

worker.onmessage = ({ data }) => {
  if (data.loaded) { $('model-bar').value = data.loaded; if (screen !== 'pick') note(`Downloading the speech model: ${Math.round(data.loaded * 100)}%`); return; }
  if (data.ready) { ready = true; loading = false; $('model').hidden = true; setTimeout(() => finder ||= new Finder(quran)); navigator.storage?.persist?.(); note(screen === 'pick' ? '' : 'Speech model ready. Tap Recite.'); paint(); return; }
  if (data.unsaved) { note('The speech model could not be saved on this phone, so it will download again next time.'); return; }
  if (data.id) { waiting.get(data.id)(data); waiting.delete(data.id); return; }
  modelFailed(data.error);
};
worker.onerror = e => modelFailed(e.message || 'the browser could not start it');
function modelFailed(why) {
  loading = false; $('model').hidden = false; $('model-bar').hidden = true; $('get-model').disabled = false;
  $('get-model').textContent = 'Try again';
  $('model-text').textContent = `The speech model did not load (${why}). Check your connection and free space, then try again.`;
  if (screen !== 'pick') note(`The speech model did not load (${why}). Tap Recite to try again.`);
}
function loadModel(text) {
  if (ready || loading) return;
  loading = true; $('model').hidden = false; $('model-bar').hidden = false; $('get-model').disabled = true;
  $('model-text').textContent = text;
  worker.postMessage({ load: true });
}
$('get-model').onclick = () => loadModel('Downloading the speech model. Keep this page open.');
const transcribe = audio => new Promise((done, fail) => {
  const id = nextId++;
  waiting.set(id, d => d.error ? fail(new Error(d.error)) : done(new Heard(d.words, d.sure, (i, c) => {
    const a = i ? d.frames[i - 1] + 1 : 0, b = d.frames[i + 1] ?? d.probs.length / d.width, k = LETTERS.indexOf(c) + 1;
    let best = 0;
    for (let f = a; f < b; f++) best = Math.max(best, d.probs[f * d.width + k]);
    return best;
  })));
  worker.postMessage({ id, audio }, [audio.buffer]);
});

// The harakat model is large, so it is only fetched when asked for, and runs in its own worker.
const HARAKAT_URL = 'quran-fastconformer-ctc-ar';
let checker = null, checkerReady = false, checkerSaved = false, checks = Promise.resolve();
const unchecked = new Map();                          // session -> phrases still being checked for harakat
const checking = new Map();                           // its own replies, so its failure cannot cancel the live model's
function loadHarakat(saved = false) {
  if (checker) return;
  checkerSaved = saved;
  $('get-harakat').disabled = true; $('harakat-bar').hidden = false;
  const failed = why => {
    checker?.terminate(); checker = null; checkerReady = false;
    for (const done of checking.values()) done({ error: why });
    checking.clear(); note(`Harakat checking is off: ${why}`);
    $('harakat').hidden = false; $('harakat-bar').hidden = true; $('get-harakat').disabled = false; $('get-harakat').hidden = false; $('get-harakat').textContent = 'Try again';
    $('harakat-text').textContent = `Harakat checking is off: ${why}`;
  };
  checker = speechWorker('harakat');
  checker.onerror = e => failed(e.message || 'it could not start');
  checker.onmessage = ({ data }) => {
    if (data.loaded) { $('harakat-bar').value = data.loaded; return; }
    if (data.unsaved) { note('The harakat model could not be saved on this phone, so it will download again next time.'); return; }
    if (data.ready) { checkerReady = true; $('harakat').hidden = false; $('get-harakat').hidden = $('harakat-bar').hidden = true; $('harakat-text').textContent = 'Harakat checking is on.'; return; }
    if (data.id) { checking.get(data.id)?.(data); checking.delete(data.id); return; }
    failed(data.error);
  };
  checker.postMessage({ load: 'harakat' });
}
$('get-harakat').onclick = () => { $('harakat-text').textContent = 'Downloading the harakat model (174 MB). Keep the app open.'; loadHarakat(); };
/** Queue the harakat check of one judged phrase; the result updates the page or summary when it arrives. */
function checkHarakat(s, audio) {
  const stray = s.heardAt ? null : s.stray;
  if (!s.heardAt && stray == null) return;
  // A saved model still opening takes the phrase too and answers when ready; a first download is too long to wait for.
  if (!checker || !(checkerReady || checkerSaved)) { s.unheard = true; return; }
  const [first, last] = s.heardAt || [], id = nextId++;
  unchecked.set(s, (unchecked.get(s) || 0) + 1);
  const heard = new Promise((done, fail) => {
    checking.set(id, d => d.error ? fail(new Error(d.error)) : done(d.chars));
    checker.postMessage({ id, audio }, [audio.buffer]);
  });
  checks = checks.then(() => heard)
    .then(chars => {
      if (stray == null) s.refine(first, compare(chars, s.shown.slice(first, last + 1)));
      else if (s.said.get(stray)) s.said.set(stray, chars.map(c => c[0]).join('').slice(0, 80) || s.said.get(stray));
      if (s === session) paint();
    })
    .catch(e => { s.unheard = true; note(`Harakat check failed: ${e.message}`); })
    .finally(() => unchecked.set(s, unchecked.get(s) - 1));
}

function paintWhen() {
  $('when').textContent = `Show mistakes: ${progress.data.when === 'end' ? 'at the end' : 'as you recite'}`;
  $('buzz').textContent = `Buzz on a mistake: ${progress.data.buzz ? 'on' : 'off'}`;
  $('stuck').textContent = `Don't go on until fixed: ${progress.data.stuck ? 'on' : 'off'}`;
}
$('buzz').onclick = () => { progress.data.buzz = !progress.data.buzz; progress.save(); paintWhen(); };
$('stuck').onclick = () => { progress.data.stuck = !progress.data.stuck; progress.save(); paintWhen(); };
/** A short beep for a mistake, made in the page (the Android app has no terminal bell). */
let ding = null;
function buzz() {
  try {
    ding ||= new AudioContext();
    const o = ding.createOscillator(), g = ding.createGain();
    o.type = 'square'; o.frequency.value = 330; g.gain.value = 0.15;
    o.connect(g).connect(ding.destination); o.start(); o.stop(ding.currentTime + 0.18);
  } catch { }
}
$('when').onclick = () => { progress.data.when = progress.data.when === 'end' ? 'live' : 'end'; progress.save(); paintWhen(); };

// ---------------------------------------------------------------- listening
let queue = Promise.resolve(), pending = 0;

/** Opens the microphone; final(text, cut) runs in order after each pause, live(text) in between. */
async function listen(live, final) {
  if (!ready) {
    loadModel('Downloading the speech model. Keep this page open.');       // no model, no microphone: fetch it now
    note('Getting the speech model ready (36 MB, the first time only). Wait, then tap Recite again.'); return;
  }
  if (stopMic || opening) return;
  opening = true; note('');
  const on = screen;
  let busy = false, tried = 0, slow = false;
  const seg = segmenter = new Segmenter((audio, cut) => {
    tried = 0; pending++; paintMic();
    const copy = audio.slice();                        // the live model takes the original
    queue = queue.then(() => transcribe(audio)).then(t => final(t, cut, copy)).catch(e => note(`Could not check that: ${e.message}`))
      .finally(() => { pending--; paintMic(); });
  });
  try {
    const stop = await openMic(frame => {
      seg.push(frame);
      $('meter').style.transform = `scaleX(${Math.min(1, Math.sqrt(seg.level) * 2)})`;
      const now = seg.speaking ? seg.frames.length : 0;
      if (!live || slow || busy || pending || now - tried < 8 || now < 8) return;
      busy = true; tried = now;
      const began = performance.now();
      transcribe(seg.current()).then(t => { if (!pending && seg.speaking) live(t); }).catch(() => {})
        .finally(() => { busy = false; slow = performance.now() - began > 1200; });   // too slow to help: keep to pauses
    }, () => { hush(); note('The microphone was taken by something else. Tap Recite to go on.'); });
    if (screen !== on) stop(); else stopMic = stop;
  } catch (e) {
    note(e.name === 'NotAllowedError' ? 'Microphone access is blocked. Allow it for this site in your browser settings, then tap Recite.'
      : e.name === 'NotFoundError' ? 'No microphone found.' : `Microphone problem: ${e.message}`);
  }
  opening = false;
  if (stopMic) wake = await navigator.wakeLock?.request('screen').catch(() => null);
  paintMic();
}
/** Stops the microphone. Speech already heard is still judged. */
function hush() {
  if (!stopMic) return;
  stopMic(); stopMic = null; segmenter.flush();
  wake?.release(); wake = null; $('meter').style.transform = ''; paintMic();
}
document.addEventListener('visibilitychange', () => { if (document.hidden) hush(); });

// ---------------------------------------------------------------- screens
let pushed = false;     // exactly one history entry exists while away from the surah list, for the phone's back button
function show(name) {
  screen = name;
  for (const id of ['pick', 'list', 'recite', 'summary']) $(id).hidden = id !== name;
  $('back').hidden = name === 'pick'; $('bar').hidden = name !== 'recite';
  if (name !== 'recite') $('slip').hidden = true;
  $('back').textContent = name === 'recite' ? 'Finish' : 'Back';
  $('title').textContent = 'Sabr'; $('where').textContent = '';
  if (name === 'pick') paintPick();
  if (name !== 'pick' && !pushed) { pushed = true; history.pushState(null, ''); }
  else if (name === 'pick' && pushed) { pushed = false; history.back(); }
  scrollTo(0, 0);
}
addEventListener('popstate', () => { if (pushed) { pushed = false; back(); } });
function back() { if (screen === 'recite') finish(); else { redo = []; hush(); note(''); show('pick'); } }
$('back').onclick = back;

function row(ref, label, name, small, end, bad) {
  const li = document.createElement('li'), b = li.appendChild(document.createElement('button'));
  const add = (cls, text, to = b) => { const e = to.appendChild(document.createElement(cls === 'small' ? 'small' : 'span')); if (cls !== 'small') e.className = cls; e.textContent = text; return e; };
  add('n', label); add('small', small, add('', name)); add(bad ? 'end bad' : 'end', end);
  b.onclick = () => recite(...ref);
  return li;
}
function fill(ul, items, empty) {
  ul.replaceChildren(...items);
  if (!items.length && empty) { const li = document.createElement('li'); li.className = 'empty'; li.textContent = empty; ul.append(li); }
}
function paintPick() {
  fill($('surahs'), filterSurahs(quran, $('query').value).map(([s, a]) => {
    const last = progress.data.last[s];
    return row([s, a], a > 1 ? `${s}:${a}` : `${s}`, quran[s - 1].name, `${quran[s - 1].meaning}, ${quran[s - 1].ayahs.length} ayahs`,
      last ? `last ${Math.round(100 * last[0] / last[1])}%` : '');
  }), 'No surah matches that.');
  $('revise').textContent = progress.revise.length ? `Revise (${progress.revise.length})` : 'Revise';
}
$('query').oninput = paintPick;
const matchRows = refs => refs.map(([s, a]) => row([s, a], `${s}:${a}`, quran[s - 1].name, quran[s - 1].meaning, ''));

$('revise').onclick = () => {
  note(''); show('list'); $('title').textContent = 'Revise';
  const refs = progress.revise;
  $('list-lead').textContent = refs.length ? 'Ayahs you slipped on. Recite one without a slip to clear it.' : 'No ayahs to revise yet.';
  fill($('matches'), matchRows(refs));
};
$('search').onclick = () => {
  show('list'); $('title').textContent = 'Find by voice'; fill($('matches'), []);
  $('list-lead').textContent = 'Recite any part of an ayah, then pause.';
  listen(null, text => {
    if (screen !== 'list') return;
    finder ||= new Finder(quran);
    const refs = finder.find(text);
    fill($('matches'), matchRows(refs));
    $('list-lead').textContent = refs.length ? 'Matches. Tap one to recite from there.' : 'No match. Recite a little more.';
  });
};

// ---------------------------------------------------------------- reciting
let redo = [];                                        // wrong ayahs still to be recited again
function nextRedo() { const [surah, a] = redo.shift(); recite(surah, a, a); }
function recite(surah, ayah, last) {
  hush(); note('');
  session = new Session(quran, surah, ayah, last); session.quiet = progress.data.when === 'end'; session.stuck = !!progress.data.stuck; hidden = true; asked = null;
  const page = document.createDocumentFragment(); spans = []; painted = [];
  for (let w = session.start; w < session.words.length; w++) {
    const s = page.appendChild(document.createElement('span'));
    s.textContent = session.shown[w]; spans[w] = s; page.append(' ');
    if (session.ayah[w + 1] !== session.ayah[w]) {
      const m = page.appendChild(document.createElement('span'));
      m.className = 'end-mark'; m.textContent = '\u06dd' + String(session.ayah[w]).replace(/\d/g, d => String.fromCharCode(0x660 + +d)); page.append(' ');
    }
  }
  $('page').replaceChildren(page);
  show('recite'); $('title').textContent = session.name; paint();
  startReciting();
}
function startReciting() {
  const s = session, mine = () => s === session && screen === 'recite';
  listen(t => { if (mine()) { asked = null; s.preview(t); paint(); } }, (t, cut, audio) => {
    if (s !== session) return;
    asked = null;
    const before = new Map(s.state), fits = s.commit(t, cut);
    if (progress.data.buzz && [...s.state].some(([w, v]) => v === WRONG && before.get(w) !== WRONG)) buzz();
    checkHarakat(s, audio);
    if (!mine()) return;
    note(fits ? '' : elsewhere(t)); paint();
    if (s.done) finish();
  });
}
/** Speech that does not fit here: say which ayah it is, if it is one. */
function elsewhere(heard) {
  const here = [session.surah, session.ayah[Math.min(session.pos, session.ayah.length - 1)]];
  const [ref] = heard.text.length >= 8 ? (finder ||= new Finder(quran)).find(heard, 1, 0.8) : [];
  return ref && String(ref) !== String(here) ? `That is ${ref.join(':')}, ${quran[ref[0] - 1].name}. You are in ${here.join(':')}.`
    : `That does not match ${here.join(':')}. Go on from the marked word.`;
}
/** One line: what was said and what it should have been. */
function explain(el, w, kind) {
  const add = (text, cls) => { const e = el.appendChild(document.createElement(cls ? 'bdi' : 'span')); e.textContent = text; if (cls) { e.className = cls; e.lang = 'ar'; } };
  const said = session.said.get(w);
  el.replaceChildren(); el.dataset.kind = kind;
  add(`${session.surah}:${session.ayah[w]}`);
  if (kind === PEEK) add('You peeked at');
  else if (said) { add(kind === NEAR ? 'Unclear, heard' : session.lengths.has(w) ? 'Wrong length, you said' : session.vowels.has(w) ? 'Wrong harakat, you said' : 'You said'); add(said, 'said'); add('should be'); }
  else add('You skipped');
  add(session.shown[w], 'right');
  return el;
}
let asked = null;                                    // a marked word the reader tapped
$('page').onclick = e => { const w = spans.indexOf(e.target); if (!session.quiet && session.said.has(w)) { asked = w; paint(); } };
function paint() {
  if (screen !== 'recite') return;
  const s = session, here = Math.max(s.pos, ...[...s.live.keys()].map(w => w + 1));
  for (let w = s.start; w < s.words.length; w++) {
    let state = s.live.get(w) || s.state.get(w);
    if (s.quiet && (state === WRONG || state === NEAR)) state = OK;        // mistakes wait for the summary
    const hid = !state && hidden;
    const cls = `w ${state || ''}${hid ? ' hid' : ''}${w === here ? ' here' : ''}`;
    if (painted[w] !== cls) { painted[w] = spans[w].className = cls; hid ? spans[w].setAttribute('aria-hidden', 'true') : spans[w].removeAttribute('aria-hidden'); }
  }
  const at = Math.min(here, s.words.length - 1), box = spans[at].getBoundingClientRect();
  if (box.top < 80 || box.bottom > innerHeight * 0.65)
    scrollBy({ top: box.top - innerHeight * 0.3, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  $('where').textContent = `${s.surah}:${s.ayah[at]}`;
  $('hide').textContent = hidden ? 'Show text' : 'Hide text';
  const liveSlip = [...s.live].filter(([, v]) => v !== OK).at(-1)?.[0], slip = asked ?? liveSlip ?? s.lastSlip;
  $('slip').hidden = s.quiet || slip == null || !s.said.has(slip);
  if (!$('slip').hidden) explain($('slip'), slip, s.live.get(slip) || (s.state.get(slip) === OK ? WRONG : s.state.get(slip) || WRONG));
  paintMic();
}
function paintMic() { $('mic-label').textContent = stopMic ? 'Pause' : pending ? 'Checking' : 'Recite'; }

let finishing = false;
async function finish() {
  if (finishing) return;
  finishing = true; hush();
  if (pending) note('Checking your last words.');
  await queue;
  finishing = false; note('');
  const s = session;
  if (!s.state.size) { redo = []; return show('pick'); }
  const save = again => { try { progress.record(s, again); } catch { note('Could not save your progress. The browser storage is full or turned off.'); } };
  save(false);
  show('summary'); summarize();
  if (!unchecked.get(s)) return;
  note('Checking your harakat.');
  await checks;
  save(true);
  if (session === s && screen === 'summary') { note(''); summarize(); }
}
function summarize() {
  const { judged, clean, near, slipped } = session.summary(), slips = session.slips.size, surah = session.surah;
  $('title').textContent = session.name;
  $('score').textContent = `${clean} of ${judged} words from memory`;
  $('detail').textContent = `${slips} mistake${slips === 1 ? '' : 's'} (${[...session.vowels].filter(w => session.slips.has(w)).length} harakat), ${near} unclear, ${progress.streak}-day streak`;
  if (session.unheard) $('detail').textContent += '. Harakat were NOT all checked';
  else if (unchecked.get(session)) $('detail').textContent += '. Still checking harakat';
  $('mistakes').replaceChildren(...session.mistakes().map(([w, kind]) => explain(document.createElement('li'), w, kind)));
  $('slip-title').textContent = slipped.size ? 'Ayahs to revise' : 'Nothing to revise here.';
  const wrong = [...slipped].sort((x, y) => x[0] - y[0]);
  $('redo').hidden = !wrong.length;
  $('redo').onclick = () => { redo = [...wrong.map(([a]) => [surah, a]), ...redo.filter(([s2, a]) => s2 !== surah || !slipped.has(a))]; nextRedo(); };
  $('next-redo').hidden = !redo.length;
  $('next-redo').textContent = `Next wrong ayah (${redo.length} left)`;
  fill($('slips'), wrong.map(([a, n]) => {
    const li = row([surah, a], `${surah}:${a}`, session.name, 'Recite this ayah', `${n} word${n > 1 ? 's' : ''}`, true);
    li.querySelector('button').onclick = () => { redo = []; recite(surah, a, a); };
    return li;
  }));
}
$('next-redo').onclick = nextRedo;
$('mic').onclick = () => { if (stopMic) { hush(); session.live.clear(); paint(); } else startReciting(); };
$('hide').onclick = () => { hidden = !hidden; paint(); };
$('peek').onclick = () => { asked = null; session.peek(); paint(); if (session.done) finish(); };
$('prev').onclick = () => { asked = null; session.jump(-1); paint(); };
$('next').onclick = () => { asked = null; session.jump(1); paint(); };
$('again').onclick = () => recite(session.surah, session.ayah[session.start], session.last);

// ---------------------------------------------------------------- start
async function start() {
  if ('serviceWorker' in navigator) {
    // The first visit has to reload once so the service worker's headers apply to the page.
    navigator.serviceWorker.addEventListener('controllerchange', () => {
      if (!crossOriginIsolated && screen === 'pick' && !loading && !sessionStorage.reloaded) { sessionStorage.reloaded = 1; location.reload(); }
    });
    navigator.serviceWorker.register('sw.js').catch(() => {});
  }
  progress = new Progress(localStorage);
  const res = await fetch('sabr/quran.json');
  if (!res.ok) throw new Error(`error ${res.status}`);
  quran = (await res.json()).surahs;
  paintPick(); paintWhen();
  const saved = await caches.open('sabr-model').then(c => c.keys()).catch(() => []);
  caches.delete('transformers-cache');               // the first version's model
  const has = name => native ? native.has(name) : saved.some(k => k.url.includes(HARAKAT_URL) === (name === 'harakat'));
  if (native && saved.length) {                      // version 0.4 and older kept models where the engine cannot read them
    caches.delete('sabr-model');
    note('This faster version needs the speech models downloaded once more.');
  }
  if (has('live')) loadModel('Loading the speech model.');
  else $('model').hidden = false;
  if (has('harakat')) { $('harakat').hidden = false; $('get-harakat').hidden = true; $('harakat-text').textContent = 'Opening the harakat model.'; loadHarakat(true); }
  else $('harakat').hidden = false;
}
start().catch(e => note(`Sabr could not start: ${e.message}. Check your connection and reload.`));
