import os
import tempfile

import pytest

from app import app, init_db


@pytest.fixture
def client():
    fd, db_path = tempfile.mkstemp(suffix=".sqlite3")
    os.close(fd)
    original = app.config.copy()
    app.config.update(TESTING=True, DATABASE=db_path, SECRET_KEY="test-secret-key")
    with app.app_context():
        init_db()
    with app.test_client() as test_client:
        yield test_client
    os.unlink(db_path)
    app.config.clear()
    app.config.update(original)


@pytest.fixture
def csrf(client):
    client.get("/")  # выполняет before_request и создаёт токен в сессии
    with client.session_transaction() as session:
        return session["_csrf_token"]
