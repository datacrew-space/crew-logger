import { describe, expect, it } from "vitest";
import { TRACE_ID_HEADER, TraceIdMinter, mintTraceId, traceIdHeader } from "./trace.js";

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

describe("mintTraceId", () => {
  it("returns a v4 UUID", () => {
    expect(mintTraceId()).toMatch(UUID_RE);
  });

  it("mints a fresh ID on every call", () => {
    const a = mintTraceId();
    const b = mintTraceId();
    expect(a).not.toBe(b);
  });
});

describe("traceIdHeader", () => {
  it("attaches the trace id under exactly X-Trace-Id", () => {
    expect(traceIdHeader("abc-123")).toEqual({ [TRACE_ID_HEADER]: "abc-123" });
    expect(TRACE_ID_HEADER).toBe("X-Trace-Id");
  });
});

describe("TraceIdMinter", () => {
  it("throws if headers() is called before startTurn()", () => {
    const minter = new TraceIdMinter();
    expect(() => minter.headers()).toThrow(/startTurn/);
  });

  it("startTurn() mints and remembers a trace_id for the turn", () => {
    const minter = new TraceIdMinter();
    const traceId = minter.startTurn();

    expect(traceId).toMatch(UUID_RE);
    expect(minter.traceId).toBe(traceId);
    expect(minter.headers()).toEqual({ "X-Trace-Id": traceId });
  });

  it("startTurn(id) accepts an externally-supplied trace_id instead of minting", () => {
    const minter = new TraceIdMinter();
    const traceId = minter.startTurn("resumed-turn-id");

    expect(traceId).toBe("resumed-turn-id");
    expect(minter.headers()).toEqual({ "X-Trace-Id": "resumed-turn-id" });
  });

  it("a new startTurn() replaces the previous turn's id", () => {
    const minter = new TraceIdMinter();
    const first = minter.startTurn();
    const second = minter.startTurn();

    expect(second).not.toBe(first);
    expect(minter.traceId).toBe(second);
  });
});
