import { describe, expect, it } from "vitest";
import { BufferedPcmOutput } from "./buffered-pcm-output";

describe("BufferedPcmOutput", () => {
  it("keeps chunks unavailable until the complete response is signaled", async () => {
    const output = new BufferedPcmOutput();
    output.begin(7);
    output.expectChunk(7, 0);
    output.append(new Blob([new Uint8Array([1, 0])]));
    output.expectChunk(7, 1);
    output.append(new Blob([new Uint8Array([2, 0])]));

    const complete = output.finish(7, 2);
    expect(complete).not.toBeNull();
    expect([...new Uint8Array(await complete!.arrayBuffer())]).toEqual([1, 0, 2, 0]);
  });

  it("rejects out of order chunks and incomplete end events", () => {
    const output = new BufferedPcmOutput();
    output.begin(3);
    expect(() => output.expectChunk(3, 1)).toThrow("Invalid buffered PCM chunk sequence");
    output.expectChunk(3, 0);
    expect(() => output.finish(3, 1)).toThrow("Buffered PCM stream ended");
    output.clear();
    expect(() => output.append(new Blob([new Uint8Array([1, 0])]))).toThrow("without its chunk event");
  });

  it("clears canceled and empty responses", () => {
    const output = new BufferedPcmOutput();
    output.begin(4);
    output.clear();
    expect(() => output.finish(4, 0)).toThrow("Buffered PCM stream ended");
    output.begin(5);
    expect(output.finish(5, 0)).toBeNull();
  });
});
