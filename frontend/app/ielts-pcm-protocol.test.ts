import { describe, expect, it } from "vitest";
import { getIELTSPcmChunkError, getIELTSPcmEndError, getIELTSPromptRecovery } from "./ielts-pcm-protocol";

describe("IELTS PCM stream recovery", () => {
  it("classifies invalid chunk order and stream IDs as recoverable protocol errors", () => {
    expect(getIELTSPcmChunkError(8, 7, 0, 0, false)).toBe("stream_id_mismatch");
    expect(getIELTSPcmChunkError(7, 7, 2, 1, false)).toBe("invalid_chunk_sequence");
    expect(getIELTSPcmChunkError(7, 7, 1, 1, true)).toBe("invalid_chunk_sequence");
    expect(getIELTSPcmChunkError(7, 7, 0, 0, false)).toBeNull();
  });

  it("detects a missing final PCM chunk before playback can be acknowledged", () => {
    expect(getIELTSPcmEndError(7, 7, 3, 2, false)).toBe("missing_final_chunk");
    expect(getIELTSPcmEndError(7, 7, 2, 2, true)).toBe("missing_final_chunk");
    expect(getIELTSPcmEndError(8, 7, 2, 2, false)).toBe("stream_id_mismatch");
    expect(getIELTSPcmEndError(7, 7, 2, 2, false)).toBeNull();
  });

  it("creates recovery only for the active prompt and preserves its ID", () => {
    expect(getIELTSPromptRecovery("prompt-2", "prompt-2", "Retry audio or use device voice.")).toEqual({
      promptId: "prompt-2",
      message: "Retry audio or use device voice.",
    });
    expect(getIELTSPromptRecovery("prompt-2", "stale-prompt", "Retry audio.")).toBeNull();
  });
});
