import pytest

from bot import economy


@pytest.fixture(autouse=True)
def _no_reserved_budget(monkeypatch):
    """Unit tests build states with small money values: switch the reserve (economy.RESERVED_MONEY) off."""
    monkeypatch.setattr(economy, "RESERVED_MONEY", 0)
