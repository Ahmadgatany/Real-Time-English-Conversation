# Evaluation

`engine.py` calculates transcript speech metrics, combines them with language-model analysis, and produces feedback, recommendations, and coach exercises. Its IELTS path evaluates persisted completed-exam answers and validates criterion band values before returning an estimate.

Pronunciation analysis uses a null implementation unless a provider is injected; phoneme-level analysis is not configured. IELTS results are for practice and are not official scores. HTTP persistence and report shaping are handled by `app/api/evaluation.py`.
