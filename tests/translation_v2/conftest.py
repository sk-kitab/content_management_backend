import pytest

from tests.translation.conftest import _preserve_event_loop  # noqa: F401  (same asyncio.run hygiene as v1)


@pytest.fixture
def chapters():
    return {
        "0": {"title": "### **What You'll Take Away? Discover how rest works.**",
              "content": "Recovery takes 3 days, not 1.\n\nGatorade is mostly sugar."},
        "1": {"title": "### **Key Idea 1 of 1: Sleep beats every gadget.**",
              "content": "Sleep is the best recovery tool.\n\n---"},
        "2": {"title": '### **Final "Big-Idea" Summary**', "content": "Rest well and listen to your body."},
    }
