// Worker: runs the speech model so the page stays responsive.
import * as ort from './vendor/ort.js';
import { LETTERS } from './match.js';

const URL_ = 'https://huggingface.co/Abdou/quran-asr-small/resolve/8671b275faf7169c20d2c852520a056c4c4b8cfa/model.int8.onnx';
const SHA = '88f9df290d57b8890275d79187b77515aeeb12626a42bc76cbd0f8bfcaff00f0', SIZE = 36081762;
ort.env.wasm.wasmPaths = new URL('./vendor/', import.meta.url).href;
// Threads need cross-origin isolation, which sw.js provides.
ort.env.wasm.numThreads = self.crossOriginIsolated ? Math.min(4, navigator.hardwareConcurrency || 1) : 1;

async function modelBytes() {
  const cache = await caches.open('sabr-model').catch(() => null), saved = await cache?.match(URL_);
  if (saved) return saved.arrayBuffer();
  const res = await fetch(URL_);
  if (!res.ok) throw new Error(`error ${res.status}`);
  const bytes = new Uint8Array(SIZE); let at = 0;
  for (const reader = res.body.getReader(); ;) {
    const { done, value } = await reader.read();
    if (done) break;
    if (at + value.length > SIZE) throw new Error('unexpected file');
    bytes.set(value, at); at += value.length;
    postMessage({ loaded: at / SIZE });
  }
  const sum = [...new Uint8Array(await crypto.subtle.digest('SHA-256', bytes))].map(b => b.toString(16).padStart(2, '0')).join('');
  if (sum !== SHA) throw new Error('the download was damaged');
  await cache?.put(URL_, new Response(bytes)).catch(() => {});     // no space to keep it: still usable now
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
    for (let half = 1; half < 512; half *= 2)
      for (let s = 0, stride = 256 / half; s < 512; s += 2 * half)
        for (let k = 0; k < half; k++) {
          const a = s + k, b = a + half, c = COS[k * stride], d = SIN[k * stride];
          const x = re[b] * c - im[b] * d, y = re[b] * d + im[b] * c;
          re[b] = re[a] - x; im[b] = im[a] - y; re[a] += x; im[a] += y;
        }
    for (let b = 0; b < 80; b++) {
      let sum = 0;
      for (const [i, v] of BANKS[b]) sum += v * (re[i] * re[i] + im[i] * im[i]);
      out[t * 80 + b] = Math.log(Math.max(sum, 1.1920929e-7));
    }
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

let model;
self.onmessage = async ({ data }) => {
  try {
    if (data.load) {
      model = await ort.InferenceSession.create(await modelBytes(), { executionProviders: ['wasm'] });
      return postMessage({ ready: true });
    }
    const x = fbank(data.audio), t = x.length / 80;
    const { log_probs, log_probs_len } = await model.run({ x: new ort.Tensor('float32', x, [1, t, 80]), x_lens: new ort.Tensor('int64', [BigInt(t)], [1]) });
    const width = log_probs.dims[2];
    postMessage({ id: data.id, ...decode(log_probs.data.slice(0, Number(log_probs_len.data[0]) * width), width) });
  } catch (e) { postMessage({ id: data.id, error: String(e?.message || e) }); }
};
