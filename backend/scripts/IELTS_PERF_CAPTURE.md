# Temporary IELTS timing capture

This diagnostic path is opt-in. It wraps IELTS `RealtimeConnection` instances at runtime and leaves application, General Conversation, provider, and frontend source files unchanged.

## Start a capture

1. From the `backend` directory, start the backend with `python scripts/run_ielts_perf.py`. Keep its console output.
2. Open browser DevTools before starting an IELTS exam. Paste the contents of `scripts/ielts_perf_browser.js` into the console and run it. The script reports `IELTS_PERF` console records and instruments only WebSockets whose URL has `mode=ielts`. In diagnostic mode it attaches a random `perfTurnId` to the IELTS `audio_start`/`audio_end` messages; the application ignores this metadata.
3. Start and complete at least one real IELTS answer. Save the backend `IELTS_PERF` log lines and the browser console `IELTS_PERF` lines. Do not include application transcripts, audio, credentials, or unrelated console output.

The standard backend command remains unchanged when the diagnostics are not desired. The diagnostic runner disables auto-reload so its wrappers are installed exactly once in the serving process.

## Events

Backend logs distinguish prompt delivery, STT request/response/failure/cancellation, usage persistence (including operation), IELTS transition lock wait, state-machine work, answer/state persistence, exam state send, TTS first audio and completion, audio byte transfer, upload receipt, and prompt acknowledgement. The browser logs prompt/audio receipt, actual assistant transcript DOM insertion, AudioContext resume, audio decoding success/failure, playback start/end, recording finalization, upload send, exam state receipt, and acknowledgement send. Completed timing wrappers include outcome and elapsed time. The temporary provider probe reports first yielded audio separately from iterator completion only for `ai_provider.synthesize` (the legacy buffered TTS path); it does not wrap the streaming `IELTSStreamingTTS` adapter.

Each record includes conversation ID, WebSocket session ID, unique capture `turn_id`, prompt ID when available, wall time, and that process's monotonic time. `request_id` for STT is the turn ID plus `:stt`. Use `mono_ms` to calculate durations within one process. `wall_ms` helps order backend and browser records approximately; do not calculate cross-process durations from monotonic clocks. `audio_end_received.duration_ms` measures the backend interval from audio_start event receipt through audio_end receipt, including network transfer. The browser's `upload_end_sent` is only the local send call; the server's `audio_end_received` is the upload completion observation.

IELTS answer transitions use the local exam state machine; they do not call an LLM. `ielts_transition` and lock/persistence timings therefore describe that work. STT and TTS are reported separately.

For a per-turn breakdown, join backend and browser records by `turn_id` and order each process by `mono_ms`; use the subsequent `prompt_id` to join prompt playback and acknowledgment events. `audio_end_received.duration_ms` is the upload interval (including network transfer); `stt_response_received.duration_ms` is total STT call latency; `state_processing_completed.duration_ms` is the deterministic `handle_candidate` call; `answer_state_persistence_completed.duration_ms` and `exam_state_persistence_completed.duration_ms` measure the respective DB operations; `assistant_text_rendered` is the browser DOM insertion point. Gemini retry counts and individual attempt timings are not exposed by the current provider interface, and its current network-retry warnings lack turn IDs. Exact Gemini service time versus request/response network time therefore remains inseparable without a shared provider diagnostic hook. The temporary `_ProviderProbe` in this capture script wraps `ai_provider.synthesize`, which is the legacy buffered TTS path; it does not directly instrument the separate `IELTSStreamingTTS` adapter selected by `IELTS_TTS_MODE=streaming`. The streaming IELTS path emits its own `tts_started`, first chunk/send, completion, and failure application logs, but the temporary probe's `tts_first_audio_available` and `tts_generation_complete` events must not be used to describe that path. Gemini retry counts are not currently exposed through the provider interface; provider warning logs are not enough to calculate an exact per-attempt breakdown.

The UI metrics keep their existing meanings: TTFT, first audio, playback start, and playback completion remain measured from the browser's manual recording finalization. Backend upload and internal stages are supplementary and use the server clock. Cross-process wall times are approximate; do not derive exact one-way network latency from them.

## Privacy and limits

The backend logger uses an explicit field allowlist. The browser script parses message type and IDs but never logs message text, audio, or payload contents; binary output is limited to the first-received byte count. TTS duration includes the provider iterator being consumed. If browser speech mode is selected, there is no backend TTS stage. The temporary WebSocket wrappers report completed send calls, not packet-level network acknowledgements. The legacy provider iterator may yield one fully generated audio file; the probe measures this honestly and does not create artificial chunks.

