# Backend services

This package contains application behavior used by HTTP and WebSocket entry points: AI provider adapters, conversation behavior and lifecycle, IELTS exam state, evaluation, personalization, session state, realtime coordination, and benchmark exports.

Transport handlers should delegate domain and provider work to these modules. Service interfaces keep the deterministic IELTS state machine separate from speech generation and keep the general conversation engine separate from WebSocket/audio handling.
