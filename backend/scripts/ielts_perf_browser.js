/* Paste into DevTools before opening/starting an IELTS session. Metadata only. */
(() => {
  if (window.__ieltsPerfInstalled) return;
  window.__ieltsPerfInstalled = true;
  const NativeWebSocket = window.WebSocket;
  const nativeSend = NativeWebSocket.prototype.send;
  let conversationId = "", sessionId = "", promptId = "", audioPromptId = "", turnId = "";
  let firstAudioReceived = false;
  const emit = (event, fields = {}) => console.info("IELTS_PERF " + JSON.stringify({
    component: "browser", event, wall_ms: Date.now(), mono_ms: Number(performance.now().toFixed(3)),
    conversation_id: conversationId, session_id: sessionId, turn_id: fields.turn_id ?? turnId, prompt_id: fields.prompt_id ?? promptId,
    ...fields,
  }));
  function InstrumentedWebSocket(url, protocols) {
    const ws = protocols === undefined ? new NativeWebSocket(url) : new NativeWebSocket(url, protocols);
    let isIelts = false;
    try { const parsed = new URL(url, location.href); isIelts = parsed.searchParams.get("mode") === "ielts"; conversationId = parsed.searchParams.get("conversation_id") || ""; } catch {}
    if (!isIelts) return ws;
    const send = ws.send;
    ws.send = function (data) {
      if (typeof data === "string") {
        try {
          const msg = JSON.parse(data);
          if (msg.type === "audio_start") {
            turnId = crypto.randomUUID();
            msg.perfTurnId = turnId;
            data = JSON.stringify(msg);
            emit("recording_finalized", { stage: "recording" });
            emit("upload_started", { stage: "upload" });
          }
          if (msg.type === "audio_end") {
            msg.perfTurnId = turnId;
            data = JSON.stringify(msg);
            emit("upload_end_sent", { stage: "upload" });
          }
          if (msg.type === "exam_prompt_played") emit("prompt_ack_sent", { stage: "prompt_ack", prompt_id: msg.promptId || promptId });
        } catch {}
      }
      return send.call(this, data);
    };
    ws.addEventListener("message", (event) => {
      if (typeof event.data === "string") {
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === "session_ready") { sessionId = msg.sessionId || ""; emit("session_ready"); }
          if (msg.type === "assistant_text") { promptId = msg.promptId || promptId; emit("prompt_text_received", { stage: "prompt_text", prompt_id: promptId }); }
          if (msg.type === "audio_start") { audioPromptId = msg.promptId || promptId; firstAudioReceived = false; emit("audio_start_received", { stage: "audio_transfer", prompt_id: audioPromptId }); }
          if (msg.type === "audio_end") emit("audio_transfer_completed", { stage: "audio_transfer", prompt_id: msg.promptId || audioPromptId });
          if (msg.type === "exam_state") emit("exam_state_received", { stage: "exam_state" });
        } catch {}
      } else if (!firstAudioReceived) {
        firstAudioReceived = true;
        emit("first_audio_bytes_received", { stage: "audio_transfer", bytes: event.data?.size ?? event.data?.byteLength ?? 0, prompt_id: audioPromptId });
      }
    });
    return ws;
  }
  InstrumentedWebSocket.prototype = NativeWebSocket.prototype;
  Object.setPrototypeOf(InstrumentedWebSocket, NativeWebSocket);
  window.WebSocket = InstrumentedWebSocket;

  const renderedPromptIds = new Set();
  const assistantTextObserver = new MutationObserver((records) => {
    for (const record of records) for (const node of record.addedNodes) {
      if (!(node instanceof Element)) continue;
      const lines = [node, ...node.querySelectorAll(".transcript-line.assistant")];
      for (const line of lines) {
        if (!line.matches?.(".transcript-line.assistant")) continue;
        const key = promptId || `${turnId}:assistant_text`;
        if (renderedPromptIds.has(key)) continue;
        renderedPromptIds.add(key);
        emit("assistant_text_rendered", { stage: "text_render", prompt_id: promptId || "" });
      }
    }
  });
  assistantTextObserver.observe(document.documentElement, { childList: true, subtree: true });

  const resume = AudioContext.prototype.resume;
  AudioContext.prototype.resume = function (...args) {
    const started = performance.now();
    return resume.apply(this, args).then((value) => { emit("audio_context_resume_completed", { stage: "audio_context_resume", duration_ms: Number((performance.now() - started).toFixed(3)) }); return value; });
  };
  const decode = AudioContext.prototype.decodeAudioData;
  AudioContext.prototype.decodeAudioData = function (...args) {
    const started = performance.now();
    const result = decode.apply(this, args);
    if (result?.then) return result.then((value) => { emit("audio_decode_completed", { stage: "decode", duration_ms: Number((performance.now() - started).toFixed(3)), prompt_id: audioPromptId || promptId }); return value; }, (error) => { emit("audio_decode_failed", { stage: "decode", duration_ms: Number((performance.now() - started).toFixed(3)), error_name: error?.name || "unknown", prompt_id: audioPromptId || promptId }); throw error; });
    return result;
  };
  const sourceProto = AudioBufferSourceNode.prototype;
  const sourceStart = sourceProto.start;
  sourceProto.start = function (...args) {
    emit("playback_started", { stage: "playback", prompt_id: audioPromptId || promptId });
    this.addEventListener("ended", () => emit("playback_completed", { stage: "playback", prompt_id: audioPromptId || promptId }), { once: true });
    return sourceStart.apply(this, args);
  };
  emit("instrumentation_ready");
})();
