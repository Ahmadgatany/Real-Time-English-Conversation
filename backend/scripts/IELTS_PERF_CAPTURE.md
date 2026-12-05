# Temporary IELTS timing capture

This diagnostic path is opt-in. It wraps IELTS `RealtimeConnection` instances at runtime and leaves application, General Conversation, provider, and frontend source files unchanged.

## Start a capture

1. From the `backend` directory, start the backend with `python scripts/run_ielts_perf.py`. Keep its console output.
2. Open browser DevTools before starting an IELTS exam. Paste the contents of `scripts/ielts_perf_browser.js` into the console and run it. The script reports `IELTS_PERF` console records and instruments only WebSockets whose URL has `mode=ielts`.
3. Start and complete at least one real IELTS answer. Save the backend `IELTS_PERF` log lines and the browser console `IELTS_PERF` lines. Do not include application transcripts, audio, credentials, or unrelated console output.

The standard backend command remains unchanged when the diagnostics are not desired. The diagnostic runner disables auto-reload so its wrappers are installed exactly once in the serving process.

## Events

Backend logs distinguish prompt delivery, STT, usage persistence (including operation), IELTS transition lock wait, answer/state persistence, exam state send, TTS, audio byte transfer, upload receipt, and prompt acknowledgement. The browser logs prompt/audio receipt, AudioContext resume, WAV decoding, playback start/end, recording finalization, upload send, exam state receipt, and acknowledgement send.

Each record includes conversation ID, WebSocket session ID, prompt ID when available, wall time, and that process's monotonic time. Use `mono_ms` to calculate durations within one process. `wall_ms` helps order backend and browser records approximately; do not calculate cross-process durations from monotonic clocks. `audio_end_received.duration_ms` measures the backend interval from audio_start event receipt through audio_end receipt, including network transfer. The browser's `upload_end_sent` is only the local send call; the server's `audio_end_received` is the upload completion observation.

IELTS answer transitions use the local exam state machine; they do not call an LLM. `ielts_transition` and lock/persistence timings therefore describe that work. STT and TTS are reported separately.

## Privacy and limits

The backend logger uses an explicit field allowlist. The browser script parses message type and IDs but never logs message text, audio, or payload contents; binary output is limited to the first-received byte count. TTS duration includes the provider iterator being consumed. If browser speech mode is selected, there is no backend TTS stage. The temporary WebSocket wrappers report completed send calls, not packet-level network acknowledgements.

