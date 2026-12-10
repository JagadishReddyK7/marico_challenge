import pytest

from marico_agent import config


@pytest.fixture(autouse=True)
def _isolated_outputs(tmp_path, monkeypatch):
    """Tests must never write call/order records where the sales-ops dashboard reads them."""
    monkeypatch.setattr(config, "OUTPUT_DIR", tmp_path)
