// Microphone capture and splitting speech at pauses.
export const RATE = 16000;
const FRAME = 800;                                  // 50 ms
const PAUSE = 12, ONSET = 3, KEEP = 6, LONGEST = 400; // in frames

const rms = f => Math.sqrt(f.reduce((s, x) => s + x * x, 0) / f.length);
const join = frames => { const a = new Float32Array(frames.length * FRAME); frames.forEach((f, i) => a.set(f, i * FRAME)); return a; };

/** Feed it 50 ms frames; it calls final(audio, cut) at each pause. `current()` is the unfinished phrase. */
export class Segmenter {
  // shortcut: loudness decides what is speech, swap in a voice detector if noisy rooms cause trouble
  constructor(final) { this.final = final; this.floor = 0.01; this.reset(); }
  reset() { this.frames = []; this.power = []; this.loud = 0; this.quiet = 0; this.speaking = false; }
  push(frame) {
    const p = this.level = rms(frame);
    // The noise floor drops fast and rises slowly, so a long phrase is not mistaken for background.
    this.floor = p < this.floor ? Math.max(0.0003, this.floor * 0.7 + p * 0.3) : Math.min(0.03, this.floor * 1.002);
    const loud = p > Math.max(0.0015, this.floor * 3);
    this.frames.push(frame); this.power.push(p);
    this.loud = loud ? this.loud + 1 : 0;
    this.quiet = loud ? 0 : this.quiet + 1;
    if (!this.speaking) {
      if (this.loud >= ONSET) this.speaking = true;
      else if (this.frames.length > KEEP + ONSET) { this.frames.shift(); this.power.shift(); }
    } else if (this.quiet >= PAUSE) this.flush();
    else if (this.frames.length >= LONGEST) this.#split();
  }
  current() { return this.speaking ? join(this.frames) : null; }
  flush() {
    if (this.speaking) this.final(join(this.frames.slice(0, this.frames.length - Math.max(0, this.quiet - 4))), false);
    this.reset();
  }
  /** Nobody paused for 20 s: cut at the quietest 0.2 s in the last five seconds. */
  #split() {
    let best = Infinity, cut = this.frames.length;
    for (let i = this.frames.length - 100; i + 4 <= this.frames.length; i++) {
      const p = this.power[i] + this.power[i + 1] + this.power[i + 2] + this.power[i + 3];
      if (p < best) [best, cut] = [p, i + 2];
    }
    this.final(join(this.frames.slice(0, cut)), true);
    this.frames = this.frames.slice(cut); this.power = this.power.slice(cut);
  }
}

const WORKLET = `registerProcessor('tap', class extends AudioWorkletProcessor {
  constructor() { super(); this.buf = new Float32Array(${FRAME}); this.n = 0; }
  process([[ch]]) {
    if (ch) for (const x of ch) { this.buf[this.n++] = x; if (this.n === ${FRAME}) { this.port.postMessage(this.buf); this.buf = new Float32Array(${FRAME}); this.n = 0; } }
    return true;
  }
})`;

/** Opens the microphone and sends frames to onFrame. Returns a stop function. */
export async function openMic(onFrame, onLost) {
  if (!navigator.mediaDevices) throw new Error('This browser gives no microphone access here. Open the https link in Chrome, Brave or Safari.');
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: false, noiseSuppression: false, autoGainControl: true } });
  const ctx = new AudioContext({ sampleRate: RATE });
  const stop = () => { stream.getTracks().forEach(t => t.stop()); if (ctx.state !== 'closed') ctx.close(); };
  try {
    const url = URL.createObjectURL(new Blob([WORKLET], { type: 'text/javascript' }));
    await ctx.audioWorklet.addModule(url); URL.revokeObjectURL(url);
    const tap = new AudioWorkletNode(ctx, 'tap', { numberOfOutputs: 0 });
    tap.port.onmessage = e => onFrame(e.data);
    ctx.createMediaStreamSource(stream).connect(tap);
    await ctx.resume();
  } catch (e) { stop(); throw e; }
  stream.getTracks()[0].onended = onLost;            // a call or another app took the microphone
  return stop;
}
