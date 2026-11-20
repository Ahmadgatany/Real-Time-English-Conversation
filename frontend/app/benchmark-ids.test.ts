import { describe, expect, it } from "vitest";
import { createBenchmarkId } from "./benchmark-ids";

describe("benchmark IDs", () => {
  it("creates distinct UUIDs for independent capture and export operations", () => {
    const captureId = createBenchmarkId();
    const exportId = createBenchmarkId();

    expect(captureId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(exportId).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i);
    expect(exportId).not.toBe(captureId);
  });
});
