// Sequential chunk uploads with retry. Unsent chunks stay in memory until the server has them, so
// a network blip (or a server restart) delays the upload but loses no audio.

import { backoffMs } from "./pcm";

export type QueueStatus = {
  /** Chunks not yet stored by the server (including the one being sent). */
  pending: number;
  /** Chunks the server has stored. */
  sent: number;
  /** Failed attempts in a row on the current chunk (0 when all is well). */
  attempt: number;
  /** Why the last attempt failed, while retrying. */
  lastError: string | null;
  /** Set when the server refused a chunk for good: the queue has stopped. */
  failed: string | null;
};

export type RetryOptions = {
  /** True when an error won't go away by retrying (the server refused the request). */
  isFatal: (err: unknown) => boolean;
  describe: (err: unknown) => string;
  sleep?: (ms: number, wake: AbortSignal) => Promise<void>;
  random?: () => number;
};

/** setTimeout that ends early when `wake` aborts. */
export function interruptibleSleep(ms: number, wake: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (wake.aborted) return resolve();
    const t = setTimeout(done, ms);
    function done() {
      clearTimeout(t);
      wake.removeEventListener("abort", done);
      resolve();
    }
    wake.addEventListener("abort", done);
  });
}

export class FatalUploadError extends Error {}
export class UploadAborted extends Error {}

export class UploadQueue {
  private items: { seq: number; data: ArrayBuffer }[] = [];
  private nextSeq = 0;
  private sent = 0;
  private attempt = 0;
  private lastError: string | null = null;
  private failed: string | null = null;
  private aborted = false;
  private running: Promise<void> | null = null;
  private wake = new AbortController();
  private readonly put: (seq: number, data: ArrayBuffer) => Promise<unknown>;
  private readonly onChange: (s: QueueStatus) => void;
  private readonly opts: RetryOptions;

  constructor(put: (seq: number, data: ArrayBuffer) => Promise<unknown>, onChange: (s: QueueStatus) => void, opts: RetryOptions) {
    this.put = put;
    this.onChange = onChange;
    this.opts = opts;
  }

  /** Chunks handed to the queue so far (= the chunk count to report when complete). */
  get count(): number {
    return this.nextSeq;
  }

  status(): QueueStatus {
    return { pending: this.items.length, sent: this.sent, attempt: this.attempt, lastError: this.lastError, failed: this.failed };
  }

  /** Add the next chunk; returns its sequence number. */
  enqueue(data: ArrayBuffer): number {
    const seq = this.nextSeq++;
    if (this.aborted || this.failed) return seq;
    this.items.push({ seq, data });
    this.notify();
    this.run();
    return seq;
  }

  /** Retry now instead of waiting out the back-off (e.g. the browser came back online). */
  kick(): void {
    this.wake.abort();
    this.wake = new AbortController();
  }

  /** Resolves once every chunk is stored; rejects with FatalUploadError or UploadAborted. */
  async drain(): Promise<void> {
    for (;;) {
      if (this.aborted) throw new UploadAborted();
      if (this.failed) throw new FatalUploadError(this.failed);
      if (!this.items.length && !this.running) return;
      await (this.running ?? Promise.resolve());
    }
  }

  /** Stop and drop everything (the recording was discarded). */
  abort(): void {
    this.aborted = true;
    this.items = [];
    this.kick();
  }

  private notify() {
    this.onChange(this.status());
  }

  private run() {
    if (this.running) return;
    this.running = (async () => {
      try {
        while (this.items.length && !this.aborted && !this.failed) {
          const item = this.items[0];
          try {
            await this.put(item.seq, item.data);
            if (this.aborted) break;
            this.items.shift();
            this.sent++;
            this.attempt = 0;
            this.lastError = null;
            this.notify();
          } catch (err) {
            if (this.aborted) break;
            if (this.opts.isFatal(err)) {
              this.failed = this.opts.describe(err);
              this.notify();
              break;
            }
            const delay = backoffMs(this.attempt, this.opts.random);
            this.attempt++;
            this.lastError = this.opts.describe(err);
            this.notify();
            await (this.opts.sleep ?? interruptibleSleep)(delay, this.wake.signal);
          }
        }
      } finally {
        this.running = null;
      }
    })();
  }
}

/** Run `fn` until it succeeds, waiting longer after each failure; fatal errors are thrown. */
export async function withRetry<T>(
  fn: () => Promise<T>,
  opts: RetryOptions & { onRetry?: (attempt: number, message: string) => void; cancelled?: () => boolean; wake?: () => AbortSignal },
): Promise<T> {
  for (let attempt = 0; ; attempt++) {
    try {
      return await fn();
    } catch (err) {
      if (opts.isFatal(err)) throw new FatalUploadError(opts.describe(err));
      if (opts.cancelled?.()) throw new UploadAborted();
      opts.onRetry?.(attempt + 1, opts.describe(err));
      await (opts.sleep ?? interruptibleSleep)(backoffMs(attempt, opts.random), opts.wake?.() ?? new AbortController().signal);
      if (opts.cancelled?.()) throw new UploadAborted();
    }
  }
}
