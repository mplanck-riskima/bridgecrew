import os

# Set env vars before any app module is imported by test collection
os.environ.setdefault("JWT_SECRET", "test-secret-key-for-unit-tests")
os.environ.setdefault("ALLOWED_EMAILS", "allowed@example.com")
os.environ.setdefault("GOOGLE_CLIENT_ID", "fake-client-id.apps.googleusercontent.com")
os.environ.setdefault("BRIDGECREW_API_KEY", "test-api-key-12345")
os.environ.setdefault("MONGODB_URI", "mongodb://localhost:27017/?serverSelectionTimeoutMS=100")


import mongomock  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture
def mongo(monkeypatch):
    """Back the ticket/WhatsApp collection accessors with an in-memory mongomock DB."""
    from pymongo import ASCENDING

    from app import db

    database = mongomock.MongoClient()["test"]

    def tickets_col():
        col = database["tickets"]
        col.create_index([("project_id", ASCENDING), ("status", ASCENDING)])
        return col

    def whatsapp_channels_col():
        col = database["whatsapp_channels"]
        col.create_index([("external_id", ASCENDING)], unique=True)
        return col

    def whatsapp_messages_col():
        col = database["whatsapp_messages"]
        col.create_index([("wa_message_id", ASCENDING)], unique=True)
        return col

    monkeypatch.setattr(db, "get_db", lambda: database)
    monkeypatch.setattr(db, "tickets_col", tickets_col)
    monkeypatch.setattr(db, "whatsapp_channels_col", whatsapp_channels_col)
    monkeypatch.setattr(db, "whatsapp_messages_col", whatsapp_messages_col)
    return database


@pytest.fixture(autouse=True)
def _reset_reply_limits():
    """Reply rate-limit windows are process-global; isolate every test."""
    from app import reply_limits

    reply_limits.reset()
    yield
    reply_limits.reset()
