# Conversation services

`engine.py` manages general conversation turn behavior: response length, topic continuity, repetition avoidance, and closing detection. It consumes a session and language-model interface and does not handle WebSocket frames or audio bytes.

`lifecycle.py` contains persistent general-conversation timing and finalization behavior used by the API and realtime connection service.
