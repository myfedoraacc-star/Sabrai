// Worker: runs the speech model so the page stays responsive.
import * as ort from './vendor/ort.js';
import { LETTERS, CHARS } from './match.js';

const URL_ = 'https://huggingface.co/Abdou/quran-asr-small/resolve/8671b275faf7169c20d2c852520a056c4c4b8cfa/model.int8.onnx';
const SHA = '88f9df290d57b8890275d79187b77515aeeb12626a42bc76cbd0f8bfcaff00f0', SIZE = 36081762;
ort.env.wasm.wasmPaths = new URL('./vendor/', import.meta.url).href;
// Threads need cross-origin isolation, which sw.js provides.
ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;

const HARAKAT = { url: 'https://huggingface.co/mrmuminov/quran-fastconformer-ctc-ar/resolve/8610befc93003013c54570f3c0b5319111dc0d35/onnx/model_int8.onnx',
  sha: 'acfecea696b8ab2e99cf40cd7463bc3a4e323a4771dd7e54db372d076d51a97c', size: 173847393 };
let harakat = false;

async function modelBytes() {
  const [URL_M, SHA_M, SIZE_M] = harakat ? [HARAKAT.url, HARAKAT.sha, HARAKAT.size] : [URL_, SHA, SIZE];
  const cache = await caches.open('sabr-model').catch(() => null), saved = await cache?.match(URL_M);
  if (saved) return saved.arrayBuffer();
  const res = await fetch(URL_M);
  if (!res.ok) throw new Error(`error ${res.status}`);
  const bytes = new Uint8Array(SIZE_M); let at = 0;
  for (const reader = res.body.getReader(); ;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (at + value.length > SIZE_M) throw new Error('unexpected file');
    bytes.set(value, at); at += value.length;
    postMessage({ loaded: at / SIZE_M });
  }
  const sum = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');
  if (sum !== SHA_M) throw new Error('the download was damaged');
  try { await cache.put(URL_M, new Response(bytes)); } catch { postMessage({ unsaved: true }); }     // still usable now
  return bytes.buffer;
}

// ---- The exact 80-band features the model was trained on (Kaldi's recipe); same as fbank() in sabr/sabr.py.
const mel = f => 1127 * Math.log(1 + f / 700), LOW = mel(20), STEP = (mel(7600) - LOW) / 81;
const BANKS = Array.from({ length: 80 }, (_, b) => {
  const w = [];
  for (let i = 0; i < 256; i++) {
    const x = (mel(i * 31.25) - LOW) / STEP - b, v = Math.min(x, 2 - x);
    if (v > 0) w.push([i, v]);
  }
  return w;
});
const WINDOW = Float64Array.from({ length: 400 }, (_, i) => (0.5 - 0.5 * Math.cos(2 * Math.PI * i / 399)) ** 0.85);
const COS = Float64Array.from({ length: 256 }, (_, i) => Math.cos(2 * Math.PI * i / 512));
const SIN = Float64Array.from({ length: 256 }, (_, i) => -Math.sin(2 * Math.PI * i / 512));
const FLIP = Uint16Array.from({ length: 512 }, (_, i) => parseInt(i.toString(2).padStart(9, '0').split('').reverse().join(''), 2));

function fft(re, im) {          // 512 points, input already in bit-reversed order
  for (let half = 1; half < 512; half *= 2)
    for (let s = 0, stride = 256 / half; s < 512; s += 2 * half)
      for (let k = 0; k < half; k++) {
        const a = s + k, b = a + half, c = COS[k * stride], d = SIN[k * stride];
        const x = re[b] * c - im[b] * d, y = re[b] * d + im[b] * c;
        re[b] = re[a] - x; im[b] = im[a] - y; re[a] += x; im[a] += y;
      }
}

export function fbank(wave) {
  const n = wave.length, frames = Math.floor((n + 80) / 160), out = new Float32Array(frames * 80);
  const re = new Float64Array(512), im = new Float64Array(512), f = new Float64Array(400);
  for (let t = 0; t < frames; t++) {
    let mean = 0;
    for (let i = 0; i < 400; i++) {
      let k = t * 160 - 120 + i;
      if (k < 0) k = -k - 1;
      if (k >= n) k = 2 * n - 1 - k;
      mean += f[i] = wave[Math.min(Math.max(k, 0), n - 1)];
    }
    mean /= 400; re.fill(0); im.fill(0);
    for (let i = 0; i < 400; i++) re[FLIP[i]] = (f[i] - mean - 0.97 * (f[Math.max(i - 1, 0)] - mean)) * WINDOW[i];
    fft(re, im);
    for (let b = 0; b < 80; b++) {
      let sum = 0;
      for (const [i, v] of BANKS[b]) sum += v * (re[i] * re[i] + im[i] * im[i]);
      out[t * 80 + b] = Math.log(Math.max(sum, 1.1920929e-7));
    }
  }
  return out;
}

// ---- The harakat model's features (NeMo's), same as features() in sabr/harakat.py: [80 bands, frames].
const slaney = m => m < 15 ? m * 200 / 3 : 1000 * Math.exp((m - 15) * Math.log(6.4) / 27);
const EDGES = Array.from({ length: 82 }, (_, i) => slaney((15 + Math.log(8) * 27 / Math.log(6.4)) * i / 81));
const SLANEY = Array.from({ length: 80 }, (_, b) => {
  const [lo, mid, hi] = EDGES.slice(b, b + 3), w = [];
  for (let i = 0; i < 257; i++) {
    const v = Math.min((i * 31.25 - lo) / (mid - lo), (hi - i * 31.25) / (hi - mid));
    if (v > 0) w.push([i, v * 2 / (hi - lo)]);
  }
  return w;
});
const HANN = Float64Array.from({ length: 400 }, (_, i) => 0.5 - 0.5 * Math.cos(2 * Math.PI * i / 399));

export function features(wave) {
  const n = Math.floor(wave.length / 160), out = new Float32Array(80 * n);
  const x = new Float64Array(wave.length + 512), re = new Float64Array(512), im = new Float64Array(512);
  for (let i = 0; i < wave.length; i++) x[256 + i] = wave[i] - (i ? 0.97 * wave[i - 1] : 0);
  for (let t = 0; t < n; t++) {
    re.fill(0); im.fill(0);
    for (let i = 0; i < 400; i++) re[FLIP[56 + i]] = x[t * 160 + 56 + i] * HANN[i];
    fft(re, im);
    for (let b = 0; b < 80; b++) {
      let sum = 0;
      for (const [i, v] of SLANEY[b]) sum += v * (re[i] * re[i] + im[i] * im[i]);
      out[b * n + t] = Math.log(sum + 2 ** -24);
    }
  }
  for (let b = 0; b < 80; b++) {                       // each band normalised over the phrase
    const row = out.subarray(b * n, (b + 1) * n), mean = row.reduce((s, v) => s + v, 0) / n;
    const std = Math.sqrt(row.reduce((s, v) => s + (v - mean) ** 2, 0) / Math.max(n - 1, 1));
    for (let t = 0; t < n; t++) row[t] = (row[t] - mean) / (std + 1e-5);
  }
  return out;
}

/** [[character, certainty]] from the harakat model's output. */
export function decodeChars(logProbs, width, frames) {
  const out = [];
  for (let f = 0, prev = -1; f < frames; f++) {
    let k = 0;
    for (let i = 1; i < width; i++) if (logProbs[f * width + i] > logProbs[f * width + k]) k = i;
    if (k < CHARS.length && k !== prev) out.push([CHARS[k], Math.exp(logProbs[f * width + k])]);
    prev = k;
  }
  return out;
}

/** Plain CTC: write down the likeliest letter at each instant, with no language model to 'correct' it. */
export function decode(logProbs, width) {
  const probs = logProbs.map(Math.exp), words = [''], sure = [], frames = [];
  let before = 0;
  for (let f = 0; f < probs.length / width; f++) {
    let k = 0;
    for (let i = 1; i < width; i++) if (probs[f * width + i] > probs[f * width + k]) k = i;
    const p = probs[f * width + k];
    if (k && k <= LETTERS.length) {
      if (k === before) sure[sure.length - 1] = Math.max(sure.at(-1), p);
      else { words[words.length - 1] += LETTERS[k - 1]; sure.push(p); frames.push(f); }
    } else if (k && k !== before) words.push('');
    before = k;
  }
  return { words: words.filter(Boolean), sure, frames, probs, width };
}

let opening;             // a promise, so audio sent while the model is still opening waits for it

// In the Android app the model runs natively: the page passes the features on and returns the answer.
const answers = new Map();
let asked = 0;
const native = () => ({
  outputNames: ['log_probs', 'log_probs_len'],
  run: feeds => new Promise((done, fail) => {
    const rid = ++asked, x = (feeds.x || feeds.features).data;
    answers.set(rid, r => r.error ? fail(new Error(r.error)) : done({
      log_probs: { data: new Float32Array(Uint8Array.from(atob(r.data), c => c.charCodeAt(0)).buffer), dims: r.dims },
      log_probs_len: { data: [r.len] } }));
    postMessage({ run: { rid, features: x, frames: x.length / 80 } }, [x.buffer]);
  }),
});
self.onmessage = async ({ data }) => {
  if (data.native) { harakat = data.native === 'harakat'; opening = native(); return; }
  if (data.output) { answers.get(data.output.rid)(data.output); answers.delete(data.output.rid); return; }
  try {
    if (data.load) {
      harakat = data.load === 'harakat';
      opening = modelBytes().then(bytes => ort.InferenceSession.create(bytes, { executionProviders: ['wasm'] }));
      await opening;
      return postMessage({ ready: true });
    }
    const model = await opening;
    if (harakat) {
      const f = features(data.audio), n = f.length / 80;
      const out = await model.run({ features: new ort.Tensor('float32', f, [1, 80, n]), lengths: new ort.Tensor('int64', [BigInt(n)], [1]) });
      const [y, len] = model.outputNames.map(k => out[k]);
      return postMessage({ id: data.id, chars: decodeChars(y.data, y.dims[2], Number(len.data[0])) });
    }
    const x = fbank(data.audio), t = x.length / 80;
    const { log_probs, log_probs_len } = await model.run({ x: new ort.Tensor('float32', x, [1, t, 80]), x_lens: new ort.Tensor('int64', [BigInt(t)], [1]) });
    const width = log_probs.dims[2];
    postMessage({ id: data.id, ...decode(log_probs.data.slice(0, Number(log_probs_len.data[0]) * width), width) });
  } catch (e) { postMessage({ id: data.id, error: String(e?.message || e) }); }
};
