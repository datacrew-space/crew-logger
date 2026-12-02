# crew-logger-ts

TypeScript sibling of [`crew_logger` (crew-logger)](../README.md) — Datadog-shaped
structured logging, generic per-consumer metadata, and browser<->backend
trace correlation. The schema is Datadog-shaped: structured logs correlated by
plain IDs, not a typed observation graph.

## Install

This package is not published to any registry yet. Build it from source (see
[Development](#development)).

## Usage

```ts
import { getLogger } from "crew-logger-ts";

const logger = getLogger("my-app", "sync-worker");

logger.info("dataset sync started", { action: "sync_start" });
```

### Generic metadata

`getLogger<TMetadata>()` gives compile-time checking on a consumer-supplied
metadata type, serialized to the emitted line's own `metadata` key —
separate from the free-form, untyped `extra` bag:

```ts
interface AppMetadata {
  instance_id: string;
  dataset_id?: string;
}

const logger = getLogger<AppMetadata>("my-app", "sync-worker");

logger.info("dataset sync started", {
  metadata: { instance_id: "abc123" }, // type-checked against AppMetadata
});
```

### Browser trace_id minting

A chatbot turn can produce browser-side log lines before any network call
happens, so the backend cannot be the one to mint `trace_id` — the browser
mints a UUID at turn start and sends it as an `X-Trace-Id` header on every
request belonging to that turn (the backend adopts that header as the trace root):

```ts
import { TraceIdMinter } from "crew-logger-ts";

const turns = new TraceIdMinter();

// when the user hits send:
const traceId = turns.startTurn();

// on every request/WS message that belongs to this turn:
fetch("/api/v1/chat", { headers: turns.headers() });
```

Wire the same trace_id into your logger calls via the ambient `correlation`
option so every log line for the turn carries it automatically:

```ts
const logger = getLogger("my-app", "chat-ui", {
  correlation: () => (turns.traceId ? { trace_id: turns.traceId } : undefined),
});
```

## LogEntry shape

```ts
interface LogEntry<TMetadata = Record<string, unknown>> {
  timestamp: string;
  level: "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";
  app_name: string;
  module: string;
  message: string;
  action?: string;
  correlation?: { trace_id?: string; span_id?: string; parent_span_id?: string };
  request_id?: string;
  session_id?: string;
  user?: string;
  error?: { type?: string; message?: string; stack?: string; [key: string]: unknown };
  extra?: Record<string, unknown>;
  metadata?: TMetadata;
}
```

Mirrors Python `crew_logger.LogEntry` minus its HTTP- and tenancy-specific fields (`entity`,
`http_details`, `multi_tenant`, `method`); keeps TS's `module` field (no
Python equivalent).

## Development

```bash
npm install
npm test        # unit tests + type-level tests (vitest --typecheck)
npm run build   # emit dist/ (tsc)
```
