import pytest

from opstend import i18n


@pytest.fixture(autouse=True)
def english():
    token = i18n.current.set("en")
    yield
    i18n.current.reset(token)


@pytest.fixture(autouse=True)
def unbound_model_table():
    """Each test reads the model table of its own runtime, never one a test before made."""
    from opstend import model_table

    model_table.bind(None)
    yield
    model_table.bind(None)


@pytest.fixture(autouse=True)
def no_release_downloads(request, monkeypatch):
    """The scan reads the signed SBOMs of running versions from GitHub; tests never do.
    test_release_coverage.py gives its own files."""
    if request.module.__name__ != "test_release_coverage":
        from opstend.security import release

        monkeypatch.setattr(release, "verified_sboms", lambda version, get: [])
