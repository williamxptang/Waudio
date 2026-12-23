#!/usr/bin/env python3
"""The model server's GPU controls on the pages (frontend/js/panes/model/llm.js, panes/hub.js), in headless Chrome against
a scratch app and a stand-in model server (hub_pages_kit.py): "Empty the GPU when idle" set to at once is the model
server's own setting and the page says so; "Keep the GPU free" until let go reserves it, the page says it is kept free
and the LLM's line says why it is off, and "Let it go" frees it again. (A caller's GPU class: test_hub_page_caller_class.py.)
# needs: node, chrome, macos

  python3 backend/tests/test_hub_page_gpu.py
"""
import scratch  # first: run on its own too, its temp files go to a test run's folder (scratch.py)
from modelserver_kit import timed
from hub_pages_kit import close, drive, p


def the_gpu_controls_set_the_model_servers_own():
    q = p["sup"].queue
    was = q.free_after_s
    try:
        seen = drive("gpu")
        assert q.free_after_s == 0.0, q.free_after_s
        assert seen["idleSaid"].startswith("After each call"), seen["idleSaid"]
        assert "until you let it go" in seen["reservedSaid"], seen["reservedSaid"]
        assert "kept free" in seen["llmSaid"], seen["llmSaid"]  # why it is off, in words
        assert seen["letGo"] is True and q.reserved_until is None, (seen, q.reserved_until)
    finally:
        q.reserve(None)
        q.set_free_after(was)


try:
    timed(the_gpu_controls_set_the_model_servers_own)
finally:
    close()
print("hub page GPU checks: ok")
