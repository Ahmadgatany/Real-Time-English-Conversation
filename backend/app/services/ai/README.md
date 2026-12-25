# AI provider services

`providers.py` implements Gemini transcription, streamed text generation, and buffered TTS behind small protocols. `live.py` manages the server-side Gemini Live WebSocket. `ielts_streaming_tts.py` streams Gemini Interactions PCM audio for IELTS examiner prompts, and `ielts_stt.py` instruments IELTS transcription requests.

Model names, voice settings, retry limits, and the API key come from backend settings. Provider credentials stay on the server. The standard IELTS streaming TTS configuration is documented in `backend/.env.example`.
