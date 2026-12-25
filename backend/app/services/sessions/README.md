# Session services

`manager.py` provides in-memory `ConversationSession` state for active realtime turns, including messages, topic, and recent activity. Persistent conversation records and database lifecycle are managed through SQLAlchemy in the API/realtime services; this manager is not a distributed session store.

In production, Redis is used separately for exclusive IELTS WebSocket ownership, not as a general conversation transcript database.
