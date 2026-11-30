from unittest.mock import AsyncMock, patch

import pytest

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def no_network_suggestions():
    """Suggestions are fetched on every refresh; tests opt in to data explicitly."""
    with patch("custom_components.domyland_ha.api.DomylandClient.fetch_chips", AsyncMock(return_value=[])):
        yield
