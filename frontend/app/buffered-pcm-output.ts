/** Collects a sequenced PCM response and exposes it only after audio_end. */
export class BufferedPcmOutput {
  private streamId: number | null = null;
  private nextSequence = 0;
  private pendingSequence: number | null = null;
  private chunks: Blob[] = [];

  begin(streamId: number): void {
    this.clear();
    this.streamId = streamId;
  }

  expectChunk(streamId: number, sequence: number): void {
    if (this.streamId !== streamId || sequence !== this.nextSequence || this.pendingSequence !== null) {
      throw new Error("Invalid buffered PCM chunk sequence");
    }
    this.pendingSequence = sequence;
  }

  append(chunk: Blob): void {
    if (this.pendingSequence === null) throw new Error("Buffered PCM data arrived without its chunk event");
    this.chunks.push(chunk);
    this.pendingSequence = null;
    this.nextSequence += 1;
  }

  finish(streamId: number, chunkCount: number): Blob | null {
    if (this.streamId !== streamId || this.pendingSequence !== null || chunkCount !== this.nextSequence) {
      throw new Error("Buffered PCM stream ended before all chunks arrived");
    }
    const output = this.chunks.length ? new Blob(this.chunks, { type: "audio/pcm;rate=24000" }) : null;
    this.clear();
    return output?.size ? output : null;
  }

  clear(): void {
    this.streamId = null;
    this.nextSequence = 0;
    this.pendingSequence = null;
    this.chunks = [];
  }
}
