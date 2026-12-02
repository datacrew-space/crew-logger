import { describe, expect, it } from "vitest";
import { LOG_LEVEL_ORDER, LOG_LEVELS } from "./types.js";
import { getLogger } from "./logger.js";

/** Captures every line a `Logger` sink emits, for assertion. */
function captureSink() {
  const lines: string[] = [];
  return { lines, sink: (line: string) => lines.push(line) };
}

describe("LOG_LEVELS canonical ordering", () => {
  it("is exactly DEBUG < INFO < WARNING < ERROR < CRITICAL", () => {
    expect(LOG_LEVELS).toEqual(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]);
  });

  it("LOG_LEVEL_ORDER ranks each level strictly higher than the previous", () => {
    for (let i = 1; i < LOG_LEVELS.length; i++) {
      const prev = LOG_LEVELS[i - 1] as keyof typeof LOG_LEVEL_ORDER;
      const curr = LOG_LEVELS[i] as keyof typeof LOG_LEVEL_ORDER;
      expect(LOG_LEVEL_ORDER[curr]).toBeGreaterThan(LOG_LEVEL_ORDER[prev]);
    }
  });
});

describe("Logger NDJSON serialization", () => {
  it("emits exactly one JSON line per call", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("my-app", "sync-worker", { sink });

    logger.info("hello");

    expect(lines).toHaveLength(1);
    expect(() => JSON.parse(lines[0] as string)).not.toThrow();
  });

  it("includes the fixed baseline fields with correct level/app_name/module/message", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("my-app", "sync-worker", { sink });

    logger.warning("disk usage high");
    const entry = JSON.parse(lines[0] as string);

    expect(entry.level).toBe("WARNING");
    expect(entry.app_name).toBe("my-app");
    expect(entry.module).toBe("sync-worker");
    expect(entry.message).toBe("disk usage high");
    expect(typeof entry.timestamp).toBe("string");
    expect(new Date(entry.timestamp).toString()).not.toBe("Invalid Date");
  });

  it("each of debug/info/warning/error/critical stamps its own level", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.debug("d");
    logger.info("i");
    logger.warning("w");
    logger.error("e");
    logger.critical("c");

    const levels = lines.map((l) => JSON.parse(l).level);
    expect(levels).toEqual(["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]);
  });

  it("omits optional fields entirely when not supplied (no null/undefined padding)", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.info("bare call");
    const entry = JSON.parse(lines[0] as string);

    for (const key of [
      "action",
      "correlation",
      "request_id",
      "session_id",
      "user",
      "error",
      "extra",
      "metadata",
    ]) {
      expect(entry).not.toHaveProperty(key);
    }
  });

  it("serializes correlation {trace_id, span_id, parent_span_id} verbatim", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.info("hop", {
      correlation: {
        trace_id: "trace-1",
        span_id: "span-1",
        parent_span_id: "span-0",
      },
    });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.correlation).toEqual({
      trace_id: "trace-1",
      span_id: "span-1",
      parent_span_id: "span-0",
    });
  });

  it("normalizes a raw Error into the plain LogEntryError shape", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.error("boom", { error: new TypeError("bad input") });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.error.type).toBe("TypeError");
    expect(entry.error.message).toBe("bad input");
    expect(typeof entry.error.stack).toBe("string");
  });

  it("passes a plain LogEntryError object through unchanged", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.error("boom", { error: { type: "Custom", message: "nope", code: 42 } });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.error).toEqual({ type: "Custom", message: "nope", code: 42 });
  });

  it("falls back to an ambient correlation thunk when a call doesn't supply one", () => {
    const { lines, sink } = captureSink();
    let currentTraceId = "turn-a";
    const logger = getLogger("app", "mod", {
      sink,
      correlation: () => ({ trace_id: currentTraceId }),
    });

    logger.info("first");
    currentTraceId = "turn-b";
    logger.info("second");

    const [first, second] = lines.map((l) => JSON.parse(l));
    expect(first.correlation).toEqual({ trace_id: "turn-a" });
    expect(second.correlation).toEqual({ trace_id: "turn-b" });
  });

  it("a per-call correlation overrides the ambient thunk", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", {
      sink,
      correlation: () => ({ trace_id: "ambient" }),
    });

    logger.info("explicit wins", { correlation: { trace_id: "explicit" } });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.correlation).toEqual({ trace_id: "explicit" });
  });
});

describe("metadata vs extra separation", () => {
  interface AppMetadata {
    instance_id: string;
    dataset_id?: string;
  }

  it("serializes typed metadata to its own `metadata` key", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger<AppMetadata>("my-app", "sync-worker", { sink });

    logger.info("dataset sync started", {
      metadata: { instance_id: "abc123", dataset_id: "ds-1" },
    });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.metadata).toEqual({ instance_id: "abc123", dataset_id: "ds-1" });
    expect(entry).not.toHaveProperty("extra");
  });

  it("keeps `extra` and `metadata` as distinct keys when both are present", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger<AppMetadata>("my-app", "sync-worker", { sink });

    logger.info("both present", {
      metadata: { instance_id: "abc123" },
      extra: { free_form: true, count: 3 },
    });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.metadata).toEqual({ instance_id: "abc123" });
    expect(entry.extra).toEqual({ free_form: true, count: 3 });
    expect(Object.keys(entry.metadata)).not.toContain("free_form");
    expect(Object.keys(entry.extra)).not.toContain("instance_id");
  });

  it("untyped Logger defaults metadata to an untyped Record<string, unknown>", () => {
    const { lines, sink } = captureSink();
    const logger = getLogger("app", "mod", { sink });

    logger.info("default metadata type", { metadata: { anything: [1, 2, 3] } });
    const entry = JSON.parse(lines[0] as string);

    expect(entry.metadata).toEqual({ anything: [1, 2, 3] });
  });
});
