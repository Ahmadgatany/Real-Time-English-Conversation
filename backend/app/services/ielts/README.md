# IELTS Speaking services

`engine.py` implements the deterministic exam state machine, exam configuration, prompt progression, answer handling, and Part 2 timers. `question_bank.py` contains the configured Part 1 topics, cue cards, and Part 3 questions.

The realtime connection service persists exam state and answers and sends examiner prompts. Gemini TTS is implemented separately under `app/services/ai/`; synthesis does not decide exam transitions. See `backend/.env.example` for question-count and timer defaults.
