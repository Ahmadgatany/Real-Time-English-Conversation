import { describe, expect, it } from "vitest";
import { actualOutputTransportMode } from "./benchmark-metadata";

describe("benchmark transport metadata", () => {
  it("uses the actual mode reported by the active session", () => {
    expect(actualOutputTransportMode({ outputTransportMode: "buffered" })).toBe("buffered");
    expect(actualOutputTransportMode({ outputTransportMode: "incremental" })).toBe("incremental");
    expect(actualOutputTransportMode({ outputTransportMode: "legacy" })).toBe("legacy");
  });

  it("does not infer a mode from missing or unknown server metadata", () => {
    expect(actualOutputTransportMode({})).toBe("unknown");
    expect(actualOutputTransportMode({ outputTransportMode: "requested-buffered" })).toBe("unknown");
  });
});
