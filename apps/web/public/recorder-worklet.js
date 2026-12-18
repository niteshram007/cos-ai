// AudioWorklet of the in-browser meeting recorder (apps/web/lib/recorder/engine.ts).
//
// Input: one input with `channels` discrete channels (0 = the microphone, 1 = the meeting sound)
// at the AudioContext's own rate (the global `sampleRate`: often 48000 or 44100, never assumed).
// To the main thread: 16 kHz signed 16-bit interleaved PCM in blocks of `blockFrames` frames,
// with each channel's RMS level for the meters. The node's audio output stays silent.
//
// Resampling: a windowed-sinc low-pass (Blackman window, cut-off below the 8 kHz Nyquist of the
// target rate) removes what would alias, then each output sample is linearly interpolated
// between the two filtered input samples around its fractional position. State is carried
// across render quanta, so the stream has no seams.
/* global AudioWorkletProcessor, registerProcessor, sampleRate */

const TARGET_RATE = 16000;
const CUTOFF_HZ = 6800;

/** Low-pass FIR taps for `inRate` → 16 kHz (unity gain at DC); a single tap when not downsampling. */
function designLowPass(inRate) {
  const ratio = inRate / TARGET_RATE;
  if (ratio <= 1) return new Float32Array([1]);
  const taps = Math.ceil(ratio * 32) | 1; // odd: 97 taps at 48 kHz
  const fc = CUTOFF_HZ / inRate; // cycles per input sample
  const h = new Float32Array(taps);
  const mid = (taps - 1) / 2;
  let sum = 0;
  for (let i = 0; i < taps; i++) {
    const n = i - mid;
    const sinc = n === 0 ? 2 * fc : Math.sin(2 * Math.PI * fc * n) / (Math.PI * n);
    const w = 0.42 - 0.5 * Math.cos((2 * Math.PI * i) / (taps - 1)) + 0.08 * Math.cos((4 * Math.PI * i) / (taps - 1));
    h[i] = sinc * w;
    sum += h[i];
  }
  for (let i = 0; i < taps; i++) h[i] /= sum;
  return h;
}

/** Float sample in [-1, 1] → signed 16-bit integer (clipped). */
function toInt16(x) {
  if (!(x > -1)) return -32768; // also NaN
  if (x >= 1) return 32767;
  return x < 0 ? Math.round(x * 32768) : Math.round(x * 32767);
}

class RecorderProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.channels = opts.channels === 2 ? 2 : 1;
    this.blockFrames = Math.max(1, opts.blockFrames | 0 || 1600);
    this.inRate = sampleRate;
    this.step = this.inRate / TARGET_RATE; // input samples per output sample
    this.h = designLowPass(this.inRate);
    const keep = this.h.length - 1;
    // Per channel: [previous `keep` raw samples | this quantum], grown on demand.
    this.ext = [];
    this.prev = new Float64Array(this.channels); // filtered value at the last sample of the previous quantum
    for (let c = 0; c < this.channels; c++) this.ext.push(new Float32Array(keep + 128));
    this.pos = 0; // position of the next output sample, in input samples from this quantum's start
    this.alive = true;
    this.newBlock();
    this.port.onmessage = (e) => {
      const msg = e.data || {};
      if (msg.type === "flush") {
        this.post();
        this.port.postMessage({ type: "flushed" });
      } else if (msg.type === "stop") {
        this.alive = false;
      }
    };
  }

  newBlock() {
    this.out = new Int16Array(this.blockFrames * this.channels);
    this.outFrames = 0;
    this.sumSq = new Float64Array(this.channels);
  }

  post() {
    if (this.outFrames === 0) return;
    const frames = this.outFrames;
    const pcm = this.out.buffer.slice(0, frames * this.channels * 2);
    const levels = [];
    for (let c = 0; c < this.channels; c++) levels.push(Math.sqrt(this.sumSq[c] / frames));
    this.port.postMessage({ type: "pcm", pcm, frames, levels }, [pcm]);
    this.newBlock();
  }

  /** Filtered value of channel `c` at input index `i` of the current quantum (0 ≤ i < n). */
  filtered(c, i) {
    const h = this.h;
    const x = this.ext[c];
    let acc = 0;
    for (let k = 0; k < h.length; k++) acc += h[k] * x[i + k];
    return acc;
  }

  process(inputs) {
    if (!this.alive) return false;
    const input = inputs[0] || [];
    // No connected input (all sources gone): keep time running with silence.
    const n = input.length && input[0] ? input[0].length : 128;
    const keep = this.h.length - 1;
    for (let c = 0; c < this.channels; c++) {
      if (this.ext[c].length < keep + n) {
        const bigger = new Float32Array(keep + n);
        bigger.set(this.ext[c].subarray(0, keep));
        this.ext[c] = bigger;
      }
      const src = input[c];
      if (src) this.ext[c].set(src, keep);
      else this.ext[c].fill(0, keep, keep + n);
    }

    const ch = this.channels;
    while (this.pos < n - 1) {
      const i0 = Math.floor(this.pos);
      const frac = this.pos - i0;
      const o = this.outFrames * ch;
      for (let c = 0; c < ch; c++) {
        const a = i0 < 0 ? this.prev[c] : this.filtered(c, i0);
        const b = this.filtered(c, i0 + 1);
        const y = a + (b - a) * frac;
        this.out[o + c] = toInt16(y);
        this.sumSq[c] += y * y;
      }
      this.outFrames++;
      if (this.outFrames === this.blockFrames) this.post();
      this.pos += this.step;
    }
    this.pos -= n;
    for (let c = 0; c < ch; c++) {
      this.prev[c] = this.filtered(c, n - 1);
      // Keep the last `keep` raw samples for the next quantum's filter.
      this.ext[c].copyWithin(0, n, n + keep);
    }
    return true;
  }
}

if (typeof registerProcessor === "function") registerProcessor("cos-recorder", RecorderProcessor);
