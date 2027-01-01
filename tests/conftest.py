from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from emailarchive.api import create_app
from emailarchive.config import Config

FX = Path(__file__).parent / "fixtures"


@pytest.fixture
def cfg(tmp_path):
    c = Config(tmp_path / "cfg")
    c.update(store_root=tmp_path / "nas", my_addresses=["terrymah@microsoft.com", "fixture@example.test"])
    return c


@pytest.fixture
def client(cfg):
    c = TestClient(create_app(cfg, token=""), base_url="http://127.0.0.1:8765")
    c.headers.update({"X-Requested-With": "emailarchive"})
    assert c.post("/api/location/home").status_code == 200
    return c
