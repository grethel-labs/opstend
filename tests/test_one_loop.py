"""Tests drive a node on the loop it runs on (#457, conftest.py): a write from another loop
fails at once instead of rarely waiting out its timeout."""

import asyncio

import pytest
from fastapi.testclient import TestClient

from opstend.api.app import build_app
from opstend.config import Config
from opstend.runtime import Runtime

PUT = {"op": "put", "kind": "probe", "id": "p", "data": {"n": 1}}


def test_a_write_from_another_loop_fails_at_once():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        with pytest.raises(AssertionError, match="another event loop"):
            asyncio.run(rt.write(PUT))
        client.portal.call(rt.write, PUT)  # through the node's own loop
        assert rt.store.get("probe", "p") == {"n": 1}


def test_a_second_client_uses_the_loop_the_app_runs_on():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    app = build_app(rt)
    with TestClient(app) as client:
        other = TestClient(app, client=("10.0.0.2", 4000))
        with other._portal_factory() as portal:
            assert portal is client.portal
