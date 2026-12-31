"""`opstend plan` and `apply` on a node talk to that node's own web app, wherever it
listens (the Directory's VM uses another port, #1336)."""

import pytest

from opstend.declare import cli


@pytest.mark.parametrize(
    ("config", "url"),
    [
        ("listen:\n  web: 127.0.0.1:18443\n", "https://127.0.0.1:18443"),
        ("listen:\n  web: 0.0.0.0:8443\n", "https://127.0.0.1:8443"),
        (None, "https://127.0.0.1:8443"),
    ],
)
def test_the_web_app_of_this_node(tmp_path, monkeypatch, config, url):
    path = tmp_path / "opstend.yaml"
    if config:
        path.write_text(config)
    monkeypatch.setattr(cli, "LOCAL_CONFIG", path)
    assert cli.local_url() == url
