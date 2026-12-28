import { Session, Finder, Heard, Progress, filterSurahs, LETTERS, OK, NEAR, WRONG, PEEK } from './match.js';
import { openMic, Segmenter } from './listen.js';

const $ = id => document.getElementById(id);
let quran, progress, finder, session, spans = [], painted = [], screen = 'pick', hidden = true;
let stopMic = null, segmenter = null, wake = null, opening = false;

const note = t => { $('note').textContent = t; };

// ---------------------------------------------------------------- speech model
const worker = new Worker(new URL('./asr.js', import.meta.url), { type: 'module' });
const waiting = new Map();
let ready = false, loading = false, nextId = 1;

worker.onmessage = ({ data }) => {
  if (data.loaded) { $('model-bar').value = data.loaded; if (screen !== 'pick') note(`Downloading the speech model: ${Math.round(data.loaded * 100)}%`); return; }
  if (data.ready) { ready = true; loading = false; $('model').hidden = true; setTimeout(() => finder ||= new Finder(quran)); navigator.storage?.persist?.(); note(screen === 'pick' ? '' : 'Speech model ready. Tap Recite.'); paint(); return; }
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
    queue = queue.then(() => transcribe(audio)).then(t => final(t, cut)).catch(e => note(`Could not check that: ${e.message}`))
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
        .finally(() => { busy = false; slow = performance.now() - began > 2500; });   // too slow to help: keep to pauses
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
  $('back').textContent = name === 'recite' ? 'Finish' : 'Back';
  $('title').textContent = 'Sabr'; $('where').textContent = '';
  if (name === 'pick') paintPick();
  if (name !== 'pick' && !pushed) { pushed = true; history.pushState(null, ''); }
  else if (name === 'pick' && pushed) { pushed = false; history.back(); }
  scrollTo(0, 0);
}
addEventListener('popstate', () => { if (pushed) { pushed = false; back(); } });
function back() { if (screen === 'recite') finish(); else { hush(); note(''); show('pick'); } }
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
function recite(surah, ayah) {
  hush(); note('');
  session = new Session(quran, surah, ayah); hidden = true; asked = null;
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
  listen(t => { if (mine()) { asked = null; s.preview(t); paint(); } }, (t, cut) => {
    if (s !== session) return;
    asked = null;
    const fits = s.commit(t, cut);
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
  else if (said) { add(kind === NEAR ? 'Unclear, heard' : 'You said'); add(said, 'said'); add('should be'); }
  else add('You skipped');
  add(session.shown[w], 'right');
  return el;
}
let asked = null;                                    // a marked word the reader tapped
$('page').onclick = e => { const w = spans.indexOf(e.target); if (session.said.has(w)) { asked = w; paint(); } };
function paint() {
  if (screen !== 'recite') return;
  const s = session, here = Math.max(s.pos, ...[...s.live.keys()].map(w => w + 1));
  for (let w = s.start; w < s.words.length; w++) {
    const state = s.live.get(w) || s.state.get(w), hid = !state && hidden;
    const cls = `w ${state || ''}${hid ? ' hid' : ''}${w === here ? ' here' : ''}`;
    if (painted[w] !== cls) { painted[w] = spans[w].className = cls; hid ? spans[w].setAttribute('aria-hidden', 'true') : spans[w].removeAttribute('aria-hidden'); }
  }
  const at = Math.min(here, s.words.length - 1), box = spans[at].getBoundingClientRect();
  if (box.top < 80 || box.bottom > innerHeight * 0.65)
    scrollBy({ top: box.top - innerHeight * 0.3, behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  $('where').textContent = `${s.surah}:${s.ayah[at]}`;
  $('hide').textContent = hidden ? 'Show text' : 'Hide text';
  const liveSlip = [...s.live].filter(([, v]) => v !== OK).at(-1)?.[0], slip = asked ?? liveSlip ?? s.lastSlip;
  $('slip').hidden = slip == null || !s.said.has(slip);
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
  if (!session.state.size) return show('pick');
  try { progress.record(session); } catch { note('Could not save your progress. The browser storage is full or turned off.'); }
  const { judged, clean, near, slipped } = session.summary(), slips = session.slips.size;
  show('summary'); $('title').textContent = session.name;
  $('score').textContent = `${clean} of ${judged} words from memory`;
  $('detail').textContent = `${slips} mistake${slips === 1 ? '' : 's'}, ${near} unclear, ${progress.streak}-day streak`;
  $('mistakes').replaceChildren(...session.mistakes().map(([w, kind]) => explain(document.createElement('li'), w, kind)));
  $('slip-title').textContent = slipped.size ? 'Ayahs to revise' : 'Nothing to revise here.';
  fill($('slips'), [...slipped].sort((x, y) => x[0] - y[0]).map(([a, n]) =>
    row([session.surah, a], `${session.surah}:${a}`, session.name, 'Recite from here', `${n} word${n > 1 ? 's' : ''}`, true)));
}
$('mic').onclick = () => { if (stopMic) { hush(); session.live.clear(); paint(); } else startReciting(); };
$('hide').onclick = () => { hidden = !hidden; paint(); };
$('peek').onclick = () => { asked = null; session.peek(); paint(); if (session.done) finish(); };
$('prev').onclick = () => { asked = null; session.jump(-1); paint(); };
$('next').onclick = () => { asked = null; session.jump(1); paint(); };
$('again').onclick = () => recite(session.surah, session.ayah[session.start]);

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
  paintPick();
  const saved = await caches.open('sabr-model').then(c => c.keys()).catch(() => []);
  caches.delete('transformers-cache');               // the first version's model
  if (saved.length) loadModel('Loading the speech model.');
  else $('model').hidden = false;
}
start().catch(e => note(`Sabr could not start: ${e.message}. Check your connection and reload.`));
