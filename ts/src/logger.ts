/**
 * `Logger<TMetadata>` / `getLogger<TMetadata>()` — crew-logger-ts's emitting
 * API. Serializes one `LogEntry` (see `types.ts`) as one NDJSON line per
 * call.
 */

import type { Correlation, LogEntry, LogEntryError, LogLevel } from "./types.js";

/** Per-call fields layered onto a `Logger`'s fixed `app_name`/`module`. All
 * optional — a bare `logger.info("message")` is a complete, valid call. */
export interface LogCallOptions<TMetadata> {
  action?: string;
  correlation?: Correlation;
  request_id?: string;
  session_id?: string;
  user?: string;
  error?: LogEntryError | Error;
  extra?: Record<string, unknown>;
  metadata?: TMetadata;
}

/** Where a serialized line goes. Defaults to `console.log`; tests and
 * alternate transports (e.g. batching to a collector) supply their own. */
export type LogSink = (line: string) => void;

export interface LoggerOptions {
  sink?: LogSink;
  /**
   * Correlation to attach when a call site doesn't supply its own. Either a
   * fixed value, or a thunk re-evaluated on every call — the latter is how a
   * caller wires crew-logger-ts up to an ambient per-request/per-turn
   * `trace_id` (e.g. read from a `TraceIdMinter`, see `trace.ts`) without
   * threading it through every individual `logger.info(...)` call.
   */
  correlation?: Correlation | (() => Correlation | undefined);
}

/** Normalizes a raw `Error` into `LogEntry`'s plain, JSON-serializable
 * `LogEntryError` shape. A `LogEntryError` passed directly is returned
 * as-is. */
function normalizeError(error: LogEntryError | Error): LogEntryError {
  if (error instanceof Error) {
    return { type: error.name, message: error.message, stack: error.stack };
  }
  return error;
}

/** Minimal ambient shape for `console.log`, declared locally so this
 * package needs neither `lib: ["DOM"]` nor `@types/node` — same rationale
 * as `trace.ts`'s local `crypto` declaration. Available globally in every
 * browser and in Node without either lib. */
interface ConsoleLike {
  log(message: string): void;
}
declare const console: ConsoleLike;

function defaultSink(line: string): void {
  // eslint-disable-next-line no-console -- this IS the logging sink
  console.log(line);
}

/**
 * A structured logger bound to a fixed `app_name`/`module` pair, generic
 * over a consumer-supplied metadata type `TMetadata` (the generic
 * custom-metadata extension point — see `types.ts`'s `LogEntry` doc).
 *
 * Construct via `getLogger<TMetadata>(appName, module)` rather than `new
 * Logger(...)` directly — matches Python `crew_logger.get_logger()`'s call shape.
 */
export class Logger<TMetadata = Record<string, unknown>> {
  constructor(
    private readonly appName: string,
    private readonly moduleName: string,
    private readonly options: LoggerOptions = {},
  ) {}

  /** Builds and emits one `LogEntry`, returning it (mainly for tests —
   * production call sites don't normally need the return value). */
  private emit(
    level: LogLevel,
    message: string,
    opts: LogCallOptions<TMetadata> = {},
  ): LogEntry<TMetadata> {
    const resolvedCorrelation =
      opts.correlation ??
      (typeof this.options.correlation === "function"
        ? this.options.correlation()
        : this.options.correlation);

    const entry: LogEntry<TMetadata> = {
      timestamp: new Date().toISOString(),
      level,
      app_name: this.appName,
      module: this.moduleName,
      message,
    };

    if (opts.action !== undefined) entry.action = opts.action;
    if (resolvedCorrelation !== undefined) entry.correlation = resolvedCorrelation;
    if (opts.request_id !== undefined) entry.request_id = opts.request_id;
    if (opts.session_id !== undefined) entry.session_id = opts.session_id;
    if (opts.user !== undefined) entry.user = opts.user;
    if (opts.error !== undefined) entry.error = normalizeError(opts.error);
    if (opts.extra !== undefined) entry.extra = opts.extra;
    if (opts.metadata !== undefined) entry.metadata = opts.metadata;

    const sink = this.options.sink ?? defaultSink;
    sink(JSON.stringify(entry));

    return entry;
  }

  debug(message: string, opts?: LogCallOptions<TMetadata>): LogEntry<TMetadata> {
    return this.emit("DEBUG", message, opts);
  }

  info(message: string, opts?: LogCallOptions<TMetadata>): LogEntry<TMetadata> {
    return this.emit("INFO", message, opts);
  }

  warning(message: string, opts?: LogCallOptions<TMetadata>): LogEntry<TMetadata> {
    return this.emit("WARNING", message, opts);
  }

  error(message: string, opts?: LogCallOptions<TMetadata>): LogEntry<TMetadata> {
    return this.emit("ERROR", message, opts);
  }

  critical(message: string, opts?: LogCallOptions<TMetadata>): LogEntry<TMetadata> {
    return this.emit("CRITICAL", message, opts);
  }
}

/**
 * Construct a `Logger`, generic over a consumer-supplied metadata type.
 *
 * ```ts
 * interface AppMetadata {
 *   instance_id: string;
 *   dataset_id?: string;
 * }
 *
 * const logger = getLogger<AppMetadata>("my-app", "sync-worker");
 *
 * logger.info("dataset sync started", {
 *   metadata: { instance_id: "abc123" }, // type-checked against AppMetadata
 * });
 * ```
 *
 * crew-logger-ts never has to know `AppMetadata` exists — the generic
 * parameter is purely a compile-time contract between the consumer and its
 * own call sites.
 */
export function getLogger<TMetadata = Record<string, unknown>>(
  appName: string,
  moduleName: string,
  options?: LoggerOptions,
): Logger<TMetadata> {
  return new Logger<TMetadata>(appName, moduleName, options);
}
