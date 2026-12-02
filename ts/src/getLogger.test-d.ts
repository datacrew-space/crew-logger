/**
 * Type-level test: proves `getLogger<TMetadata>()` gives compile-time
 * checking on a consumer-supplied metadata type (the generic
 * custom-metadata extension point). This file is checked by TypeScript
 * itself (via vitest's `typecheck` mode, `npm test` / `vitest run
 * --typecheck`) — it asserts nothing at runtime and vitest never executes
 * its function bodies; a `// @ts-expect-error` line here fails the test run
 * if the marked expression is NOT actually a type error, and fails `tsc`
 * (surfaced as a vitest typecheck failure) if it IS one without the
 * annotation. That's the whole test: get this file to type-check clean.
 */

import { describe, expectTypeOf, test } from "vitest";
import { getLogger, type LogCallOptions } from "./logger.js";
import type { LogEntry } from "./types.js";

interface AppMetadata {
  instance_id: string;
  dataset_id?: string;
}

describe("getLogger<TMetadata> compile-time checking", () => {
  test("metadata option is typed as the supplied TMetadata, not unknown", () => {
    const logger = getLogger<AppMetadata>("my-app", "sync-worker");

    expectTypeOf(logger.info)
      .parameter(1)
      .toEqualTypeOf<LogCallOptions<AppMetadata> | undefined>();

    // Valid: matches AppMetadata exactly.
    logger.info("ok", { metadata: { instance_id: "abc123" } });

    // Valid: optional field omitted.
    logger.info("ok", { metadata: { instance_id: "abc123", dataset_id: "ds-1" } });
  });

  test("a metadata object missing a required field is a compile error", () => {
    const logger = getLogger<AppMetadata>("my-app", "sync-worker");

    // @ts-expect-error -- AppMetadata.instance_id is required, not supplied here
    logger.info("missing required field", { metadata: {} });
  });

  test("a metadata object with a field of the wrong type is a compile error", () => {
    const logger = getLogger<AppMetadata>("my-app", "sync-worker");

    // @ts-expect-error -- instance_id must be string, not number
    logger.info("wrong type", { metadata: { instance_id: 123 } });
  });

  test("a metadata object with an unknown extra key is a compile error", () => {
    const logger = getLogger<AppMetadata>("my-app", "sync-worker");

    logger.info("excess property", {
      // @ts-expect-error -- `unrelated_field` is not part of AppMetadata
      metadata: { instance_id: "abc123", unrelated_field: true },
    });
  });

  test("the resulting LogEntry's metadata field is typed as TMetadata", () => {
    const logger = getLogger<AppMetadata>("my-app", "sync-worker");
    const entry = logger.info("ok", { metadata: { instance_id: "abc123" } });

    expectTypeOf(entry).toEqualTypeOf<LogEntry<AppMetadata>>();
    expectTypeOf(entry.metadata).toEqualTypeOf<AppMetadata | undefined>();
  });

  test("omitting the generic parameter defaults metadata to Record<string, unknown>", () => {
    const logger = getLogger("app", "mod");

    expectTypeOf(logger).toEqualTypeOf<ReturnType<typeof getLogger<Record<string, unknown>>>>();

    // Any plain object is assignable to the default Record<string, unknown>.
    logger.info("ok", { metadata: { anything: [1, 2, 3] } });
  });
});
