"""Keep private filename receipts away from repository and real app data."""
import pytest


@pytest.fixture(autouse=True)
def private_media_receipts(monkeypatch, tmp_path):
    from backend import config
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "private-data")
