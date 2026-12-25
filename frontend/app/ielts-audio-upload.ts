export interface IELTSUploadSocket {
  readonly readyState: number;
  send(data: string | ArrayBuffer): void;
}

const OPEN = 1;

export class IELTSIncrementalAudioUpload {
  private tail: Promise<void> = Promise.resolve();
  private failed = false;

  constructor(
    private readonly socket: IELTSUploadSocket,
    private readonly contentType: string,
    readonly turnId: string = crypto.randomUUID(),
  ) {
    try {
      if (socket.readyState !== OPEN) throw new Error("IELTS socket is not open");
      socket.send(JSON.stringify({ type: "audio_start", contentType, turnId }));
    } catch {
      this.failed = true;
    }
  }

  add(chunk: Blob): void {
    if (this.failed || chunk.size === 0) return;
    this.tail = this.tail.then(async () => {
      if (this.socket.readyState !== OPEN) throw new Error("IELTS socket closed during upload");
      this.socket.send(await chunk.arrayBuffer());
    }).catch(() => {
      this.failed = true;
    });
  }

  async finish(clientStopEpochMs = Date.now()): Promise<boolean> {
    await this.tail;
    if (this.failed || this.socket.readyState !== OPEN) return false;
    try {
      this.socket.send(JSON.stringify({ type: "audio_end", turnId: this.turnId, client_stop_epoch_ms: clientStopEpochMs }));
      return true;
    } catch {
      return false;
    }
  }
}

export async function sendIELTSRecording(
  socket: IELTSUploadSocket,
  recording: Blob,
  contentType: string,
  turnId: string = crypto.randomUUID(),
  clientStopEpochMs = Date.now(),
): Promise<boolean> {
  if (socket.readyState !== OPEN) return false;
  try {
    socket.send(JSON.stringify({ type: "audio_start", contentType, turnId }));
    socket.send(await recording.arrayBuffer());
    if (socket.readyState !== OPEN) return false;
    socket.send(JSON.stringify({ type: "audio_end", turnId, client_stop_epoch_ms: clientStopEpochMs }));
    return true;
  } catch {
    return false;
  }
}
