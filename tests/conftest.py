"""Shared test fixtures."""

import pytest

# Import the package under test before Home Assistant mounts its test config directory,
# which ships its own `custom_components` and would otherwise shadow this one.
import custom_components.boneio  # noqa: F401


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Make Home Assistant load the integration under test in every test."""
