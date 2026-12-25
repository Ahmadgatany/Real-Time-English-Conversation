# Realtime services

`connection.py` implements the `/ws/conversation` protocol for general, practice, and IELTS sessions. It handles audio and control events, provider orchestration, persistence, examiner prompt state, and latency instrumentation. `exam_ownership.py` implements the Redis lease used to keep one active WebSocket controller per IELTS exam across workers.

Local development can use a single-process in-memory ownership guard if Redis is unavailable. Production requires reachable shared TLS Redis; the API closes IELTS connections if ownership cannot be acquired or renewed. Audio chunk encoding and browser playback are implemented in the frontend.
