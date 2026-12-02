/**
 * crew-logger-ts's core schema types.
 *
 * Mirrors `crew_logger.client.models.LogEntry` (crew-logger's Python `LogEntry`) by
 * design: Datadog-shaped structured logs
 * correlated by plain IDs, not a Langfuse/LangSmith-style typed observation
 * graph. HTTP- and tenancy-specific fields Python carries (`entity`, `http_details`,
 * `multi_tenant`, `method`) are deliberately NOT ported here. `module` has
 * no Python equivalent and is kept as-is (TS-only field).
 */

/** Canonical 5-level severity ladder, low to high. Both crew-logger
 * (Python) and crew-logger-ts share this exact ordering */
export type LogLevel = "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";

/** `LOG_LEVELS[i]` is strictly less severe than `LOG_LEVELS[i + 1]`. */
export const LOG_LEVELS: readonly LogLevel[] = [
  "DEBUG",
  "INFO",
  "WARNING",
  "ERROR",
  "CRITICAL",
] as const;

/** Numeric rank for a level, for ordering/threshold comparisons — e.g.
 * `LOG_LEVEL_ORDER.ERROR > LOG_LEVEL_ORDER.INFO`. Not emitted on the wire;
 * `LogEntry.level` always carries the string form. */
export const LOG_LEVEL_ORDER: Readonly<Record<LogLevel, number>> = {
  DEBUG: 0,
  INFO: 1,
  WARNING: 2,
  ERROR: 3,
  CRITICAL: 4,
};

/**
 * A chatbot turn's correlation IDs (their fixed meanings):
 * - `trace_id` — one turn (user hits send -> final response, every hop
 *   included). Minted client-side at turn start (see `mintTraceId` in
 *   `trace.ts`) — the backend only ever adopts one, never mints it.
 * - `span_id` / `parent_span_id` — one hop within a request (an LLM call, a
 *   tool call), chained.
 *
 * `trace_id` and `span_id` are defined so they can be handed directly to a
 * future Langfuse integration as its own `trace_id` / `observation_id` with
 * zero translation (the ID-compatibility commitment).
 */
export interface Correlation {
  trace_id?: string;
  span_id?: string;
  parent_span_id?: string;
}

/** Structured error payload for `LogEntry.error`. Deliberately a plain bag
 * (not `Error` itself) so it survives `JSON.stringify` unchanged — `Error`
 * instances passed to a logging call get normalized into this shape (see
 * `Logger`'s `error()`/`critical()` methods in `logger.ts`). */
export interface LogEntryError {
  type?: string;
  message?: string;
  stack?: string;
  [key: string]: unknown;
}

/**
 * crew-logger-ts's baseline log line shape. Serializes to one NDJSON line
 * per entry (see `Logger` in `logger.ts`).
 *
 * `TMetadata` is the generic custom-metadata extension point: a
 * consumer supplies its own type — e.g. `AppMetadata` —
 * to `getLogger<TMetadata>()` and gets compile-time checking on every call
 * site, serialized to this dedicated `metadata` key, kept separate from the
 * free-form, untyped `extra` bag.
 */
export interface LogEntry<TMetadata = Record<string, unknown>> {
  timestamp: string;
  level: LogLevel;
  app_name: string;
  module: string;
  message: string;
  action?: string;
  correlation?: Correlation;
  request_id?: string;
  session_id?: string;
  user?: string;
  error?: LogEntryError;
  extra?: Record<string, unknown>;
  metadata?: TMetadata;
}
