// Pure helpers of the in-browser meeting recorder: chunk sizes, chunking, retry delays, display.
// No browser APIs here, so they can be checked in Node.

/** What the server stores: 16 kHz signed 16-bit little-endian PCM, interleaved. */
export const TARGET_RATE = 16000;
export const BYTES_PER_SAMPLE = 2;
/** Audio per uploaded chunk. */
export const CHUNK_SECONDS = 30;
/** The server refuses longer recordings; the recorder stops by itself at this length. */
export const MAX_RECORDING_SECONDS = 4 * 60 * 60;

/** Bytes of one frame (one sample of every channel). */
export function frameBytes(channels: number): number {
  return BYTES_PER_SAMPLE * channels;
}

/** Bytes per chunk: 30 s of audio, never above the server's limit, always whole frames. */
export function chunkBytesFor(channels: number, maxBytes?: number | null): number {
  const fb = frameBytes(channels);
  let bytes = CHUNK_SECONDS * TARGET_RATE * fb;
  if (maxBytes && maxBytes > 0) bytes = Math.min(bytes, Math.floor(maxBytes / fb) * fb);
  return Math.max(fb, bytes);
}

/**
 * Collects PCM bytes into fixed-size chunks. `push` returns the chunks it completed (each exactly
 * `chunkBytes` long); `flush` returns what is left (or null when nothing is), for the last chunk.
 */
export class ChunkAccumulator {
  readonly chunkBytes: number;
  private buf: Uint8Array;
  private filled = 0;

  constructor(chunkBytes: number) {
    this.chunkBytes = chunkBytes;
    this.buf = new Uint8Array(chunkBytes);
  }

  get buffered(): number {
    return this.filled;
  }

  push(bytes: Uint8Array): ArrayBuffer[] {
    const done: ArrayBuffer[] = [];
    let off = 0;
    while (off < bytes.length) {
      const take = Math.min(this.chunkBytes - this.filled, bytes.length - off);
      this.buf.set(bytes.subarray(off, off + take), this.filled);
      this.filled += take;
      off += take;
      if (this.filled === this.chunkBytes) {
        done.push(this.buf.buffer as ArrayBuffer);
        this.buf = new Uint8Array(this.chunkBytes);
        this.filled = 0;
      }
    }
    return done;
  }

  flush(): ArrayBuffer | null {
    if (this.filled === 0) return null;
    const last = this.buf.slice(0, this.filled).buffer as ArrayBuffer;
    this.filled = 0;
    return last;
  }
}

/** Wait before retry number `attempt` (0-based): 1 s, 2 s, 4 s … up to 30 s, ±20 % jitter. */
export function backoffMs(attempt: number, random: () => number = Math.random): number {
  const base = Math.min(30_000, 1000 * 2 ** Math.min(Math.max(0, attempt), 5));
  return Math.round(base * (0.8 + 0.4 * random()));
}

/** HTTP statuses worth retrying: no answer (0), timeouts, rate limits, server errors, an expired
 * sign-in (the person can sign in again in another tab). Other 4xx answers won't change. */
export function retryableStatus(status: number): boolean {
  return status === 0 || status === 401 || status === 408 || status === 425 || status === 429 || status >= 500;
}

/** "4:05" or "1:02:03". */
export function formatElapsed(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}

/** RMS level (0…1) → meter fill (0…1) on a -60…0 dBFS scale. */
export function meterFill(rms: number): number {
  if (!(rms > 0)) return 0;
  const db = 20 * Math.log10(rms);
  return Math.min(1, Math.max(0, (db + 60) / 60));
}
