"""The catalog ships with the release, so no request reads and parses it again.

Reading it anew took about 0.4 s in `GET /api/model-service`, on the loop every other request
waits on: a dozen of those and the AI settings had no first data after 3 seconds (#974).
"""

from opstend import model_service as ms
from opstend.config import Config
from opstend.runtime import Runtime
from opstend.workloads import catalog


def _no_parsing(monkeypatch):
    def parsed(*_):
        raise AssertionError("the catalog was parsed again")

    monkeypatch.setattr(catalog.yaml, "safe_load", parsed)


async def test_the_model_service_page_does_not_parse_the_catalog_again(monkeypatch):
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    await rt.start()
    try:
        before = ms.overview(rt)
        _no_parsing(monkeypatch)
        assert ms.overview(rt) == before
    finally:
        await rt.stop()


def test_what_one_caller_changes_is_not_seen_by_the_next(monkeypatch):
    first = catalog.load_builtin()["gitea"]
    _no_parsing(monkeypatch)
    before = first.model_dump(mode="json")
    first.settings.clear()
    first.services[0].image = "changed"
    assert catalog.load_builtin()["gitea"].model_dump(mode="json") == before


def test_a_file_that_changed_is_read_anew(tmp_path, monkeypatch):
    text = (catalog.CATALOG_DIR / "whoami.yaml").read_text()
    (tmp_path / "whoami.yaml").write_text(text)
    monkeypatch.setattr(catalog, "CATALOG_DIR", tmp_path)
    assert list(catalog.load_builtin()) == ["whoami"]
    name = catalog.load_builtin()["whoami"].name
    (tmp_path / "whoami.yaml").write_text(text.replace(f"name: {name}", "name: Changed", 1))
    assert catalog.load_builtin()["whoami"].name == "Changed"
