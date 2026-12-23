import os
import tempfile

import pytest

_tmp = tempfile.mkdtemp()
os.environ.update(
    SHOPZZY_DB=os.path.join(_tmp, "test.db"),
    SHOPZZY_DATA=os.path.join(_tmp, "seller_data"),
    SHOPZZY_DEV="1",
    SHOPZZY_PINCODE_API="",
)  # tests never call the internet; online lookups are faked where needed

from fastapi.testclient import TestClient  # noqa: E402

from app import main, shopzzy  # noqa: E402


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(shopzzy.secrets, "randbelow", lambda n: 123456)
    return TestClient(main.app)


@pytest.fixture
def login(client):
    """Sign in a fresh phone number; returns (headers, first turn)."""
    counter = iter(range(10**6))

    def _login(phone=None, **extra):
        phone = phone or f"98{next(counter) + int.from_bytes(os.urandom(3)):08d}"[:10]
        assert client.post("/auth/otp/send", json={"phone": phone}).status_code == 200
        r = client.post("/auth/otp/verify", json={"phone": phone, "otp": "123456", **extra})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}, r.json()["turn"]
    return _login
