import { describe, expect, it } from "vitest";
import { IELTSIncrementalAudioUpload, sendIELTSRecording, type IELTSUploadSocket } from "./ielts-audio-upload";

class Socket implements IELTSUploadSocket {
  readyState = 1;
  sent: Array<string | ArrayBuffer> = [];
  send(data: string | ArrayBuffer) { this.sent.push(data); }
}

describe("IELTS audio upload", () => {
  it("sends available chunks in order and ends only after the queued chunks", async () => {
    const socket = new Socket();
    const upload = new IELTSIncrementalAudioUpload(socket, "audio/webm;codecs=opus", "turn-1");
    upload.add(new Blob(["first"]));
    upload.add(new Blob(["second"]));

    expect(await upload.finish(123)).toBe(true);
    expect(socket.sent[0]).toBe(JSON.stringify({ type: "audio_start", contentType: "audio/webm;codecs=opus", turnId: "turn-1" }));
    expect(socket.sent.slice(1, 3).map((value) => Buffer.from(value as ArrayBuffer).toString())).toEqual(["first", "second"]);
    expect(socket.sent[3]).toBe(JSON.stringify({ type: "audio_end", turnId: "turn-1", client_stop_epoch_ms: 123 }));
  });

  it("falls back to a complete recording after an incremental upload failure", async () => {
    const socket = new Socket();
    const upload = new IELTSIncrementalAudioUpload(socket, "audio/webm", "turn-2");
    upload.add(new Blob(["partial"]));
    socket.readyState = 3;
    expect(await upload.finish()).toBe(false);

    socket.readyState = 1;
    expect(await sendIELTSRecording(socket, new Blob(["complete"]), "audio/webm", "turn-2", 456)).toBe(true);
    expect(socket.sent.slice(-3, -2)).toEqual([JSON.stringify({ type: "audio_start", contentType: "audio/webm", turnId: "turn-2" })]);
    expect(Buffer.from(socket.sent.at(-2) as ArrayBuffer).toString()).toBe("complete");
    expect(socket.sent.at(-1)).toBe(JSON.stringify({ type: "audio_end", turnId: "turn-2", client_stop_epoch_ms: 456 }));
  });

  it("does not send a full recording when the socket is unavailable", async () => {
    const socket = new Socket();
    socket.readyState = 3;
    expect(await sendIELTSRecording(socket, new Blob(["answer"]), "audio/webm", "turn-3", 789)).toBe(false);
    expect(socket.sent).toEqual([]);
  });
});
