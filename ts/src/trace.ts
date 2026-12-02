/**
 * Browser-side `trace_id` minting + `X-Trace-Id` propagation.
 *
 * By design, a chatbot turn can produce
 * browser-side console lines before any network call happens, so the
 * backend cannot be the one to mint `trace_id` — the browser mints a UUID
 * when the turn starts (e.g. on send) and sends it as an `X-Trace-Id`
 * request header on every API/WS call belonging to that turn. The backend
 * adopts it as the trace root (a backend middleware that reads this header).
 *
 * Deliberately has no dependency on `fetch`/DOM types: it hands back a
 * plain header object a caller spreads into whatever HTTP client it already
 * uses (browser `fetch`, `axios`, a WebSocket handshake, ...), so this
 * module type-checks identically in a browser bundle, a Node script, or a
 * React Native app.
 */

/** The wire header name both crew-logger-ts and a
 * backend trace-correlation middleware agree on. */
export const TRACE_ID_HEADER = "X-Trace-Id";

/** Minimal ambient shape for the Web Crypto API's `randomUUID`, available
 * globally in every modern browser and Node >= 19 — declared locally so
 * this package needs neither `lib: ["DOM"]` nor `@types/node` just to type
 * one call, keeping its type surface runtime-agnostic. */
interface CryptoLike {
  randomUUID(): string;
}
declare const crypto: CryptoLike;

/** Mint a turn's `trace_id`. This is the ONLY place in the browser->backend
 * flow a new trace_id is created — the backend only ever
 * adopts one handed to it, never mints its own. */
export function mintTraceId(): string {
  return crypto.randomUUID();
}

/** Build the single-header object to spread into an outbound request's
 * headers: `fetch(url, { headers: { ...traceIdHeader(traceId) } })`. */
export function traceIdHeader(traceId: string): Record<string, string> {
  return { [TRACE_ID_HEADER]: traceId };
}

/**
 * Tracks the current turn's `trace_id` across however many outbound
 * requests that turn makes, so a caller doesn't have to thread the ID
 * through every call site by hand.
 *
 * ```ts
 * const turns = new TraceIdMinter();
 *
 * // when the user hits send:
 * const traceId = turns.startTurn();
 *
 * // on every request/WS message that belongs to this turn:
 * fetch("/api/v1/chat", { headers: turns.headers() });
 * ```
 */
export class TraceIdMinter {
  private currentTraceId: string | undefined;

  /** Starts a new turn, minting a fresh `trace_id` unless one is supplied
   * (e.g. resuming a turn whose ID was minted elsewhere). Returns the ID. */
  startTurn(traceId: string = mintTraceId()): string {
    this.currentTraceId = traceId;
    return traceId;
  }

  /** The active turn's `trace_id`, or `undefined` if `startTurn()` hasn't
   * been called yet. */
  get traceId(): string | undefined {
    return this.currentTraceId;
  }

  /** The header object for the active turn. Throws if called before
   * `startTurn()` — attaching a stale/absent trace_id silently would defeat
   * the point of correlation. */
  headers(): Record<string, string> {
    if (!this.currentTraceId) {
      throw new Error("TraceIdMinter.headers() called before startTurn()");
    }
    return traceIdHeader(this.currentTraceId);
  }
}
