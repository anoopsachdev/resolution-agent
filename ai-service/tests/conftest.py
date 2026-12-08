import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from resolution_agent import database as db


@pytest.fixture(autouse=True)
def fresh_db():
    db.reset()


@pytest.fixture
def settings():
    return Settings()


@pytest.fixture
def client(settings):
    return TestClient(create_app(settings))


def parse_sse(text: str) -> list[tuple[str, dict]]:
    import json
    events = []
    for block in text.strip().split("\n\n"):
        lines = [l for l in block.splitlines() if not l.startswith(":")]
        if not lines:
            continue
        name = next(l[7:] for l in lines if l.startswith("event: "))
        data = json.loads(next(l[6:] for l in lines if l.startswith("data: ")))
        events.append((name, data))
    return events
