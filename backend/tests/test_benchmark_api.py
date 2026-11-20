import json
from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import main


def test_conversation_has_one_cumulative_download_endpoint(tmp_path, monkeypatch) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'api-benchmark.db'}")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(main, "database_engine", engine)
    monkeypatch.setattr(main, "session_factory", factory)
    with TestClient(main.app) as client:
        email = f"benchmark-{uuid4()}@example.com"
        assert client.post(
            "/api/auth/signup",
            json={"email": email, "password": "password123", "display_name": "Benchmark"},
        ).status_code == 201
        conversation = client.post("/api/conversations", json={"topic": "Benchmark"}).json()
        conversation_id = conversation["id"]
        capture_id, export_id = str(uuid4()), str(uuid4())
        payload = {
            "conversation_id": conversation_id,
            "capture_id": capture_id,
            "export_id": export_id,
            "generated_at": "2026-11-15T12:30:00Z",
            "turn_id": str(uuid4()),
            "turn_timestamp": "2026-11-15T12:31:00Z",
            "metadata": {
                "session_id": conversation_id,
                "capture_id": capture_id,
                "export_id": export_id,
                "transport_mode": "buffered",
            },
            "turn": {"frontend_playback_complete_ms": 721.5},
        }
        saved = client.post(f"/api/conversations/{conversation_id}/benchmark/turns", json=payload)
        assert saved.status_code == 200
        assert len(saved.json()["completed_turns"]) == 1

        loaded = client.get(f"/api/conversations/{conversation_id}/benchmark")
        downloaded = client.get(f"/api/conversations/{conversation_id}/benchmark/download")
        assert loaded.json() == downloaded.json() == saved.json()
        assert downloaded.headers["content-disposition"] == f'attachment; filename="benchmark-{conversation_id}.json"'
        assert json.loads(downloaded.content)["completed_turns"][0]["frontend_playback_complete_ms"] == 721.5
