import asyncio
import warnings

import pytest


@pytest.fixture(autouse=True)
def _preserve_event_loop():
    """Tests here call asyncio.run() (directly or via the CLI's main), which
    finishes with set_event_loop(None). Restore the previous loop so later
    tests that use asyncio.get_event_loop() keep working."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = None
    yield
    if loop is not None and not loop.is_closed():
        asyncio.set_event_loop(loop)
