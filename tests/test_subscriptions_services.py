"""The services OpsTend knows for subscription credentials (opstend.subscriptions.services).

See docs/design-subscriptions.md: the list ships with OpsTend, a fleet adds its own.
"""

import collections
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
import yaml

from opstend.subscriptions import services

RAW = yaml.safe_load(services.LIST.read_text())


def test_the_list_loads():
    found = services.load()
    assert len(found) == len(RAW) > 150
    assert all(isinstance(s, services.Service) for s in found.values())


def test_every_id_is_unique_and_valid():
    ids = [e["id"] for e in RAW]
    assert len(ids) == len(set(ids))
    assert all(services.ID.fullmatch(i) for i in ids)


def test_every_entry_has_only_known_keys_and_fields():
    for entry in RAW:
        assert set(entry) <= {"id", "name", "category", "domains", "fields"}, entry["id"]
        assert set(entry.get("fields", [])) <= set(services.FIELDS), entry["id"]
        assert entry["name"].strip()


def test_every_category_is_known_and_used():
    used = {e["category"] for e in RAW}
    assert used <= set(services.CATEGORIES)
    assert used == set(services.CATEGORIES) - {"other"}


def test_domains_are_lower_case_base_domains_of_one_service_each():
    domain = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")
    count = collections.Counter(d for e in RAW for d in e["domains"])
    for entry in RAW:
        for d in entry["domains"]:
            assert domain.fullmatch(d), (entry["id"], d)
    assert [d for d, n in count.items() if n > 1] == []


@pytest.mark.parametrize(
    "sid",
    [
        "prime-video", "disney-plus", "apple-tv-plus", "youtube", "sky", "sky-sport",
        "netflix", "ard-mediathek", "crunchyroll", "spotify", "audible", "kindle-unlimited",
        "dazn", "magentatv", "steam", "google", "apple", "amazon", "microsoft", "tmdb",
        "trakt", "opensubtitles", "listenbrainz", "musicbrainz",
    ],
)  # fmt: skip
def test_the_ids_named_in_the_design_are_there(sid):
    assert sid in services.load()


def test_fields_default_to_user_name_and_password():
    found = services.load()
    assert found["spotify"].fields == ("username", "password")
    assert found["tmdb"].fields == ("api_key",)
    assert found["trakt"].fields == ("client_id", "client_secret")
    assert found["opensubtitles"].fields == ("username", "password", "api_key")
    assert found["listenbrainz"].fields == ("token",)
    assert found["musicbrainz"].fields == ("username", "password")
    assert found["tmdb"].category == "media-data" and found["tmdb"].domains == ("themoviedb.org",)
    assert not found["tmdb"].own


class Store:
    def __init__(self, docs):
        self.docs = docs

    def list(self, kind):
        return self.docs if kind == services.KIND else []


def test_known_adds_the_fleets_own_services():
    own = {"id": "my-radio", "name": "My radio", "category": "music", "domains": ["radio.example"]}
    clash = {"id": "spotify", "name": "Not Spotify", "category": "other", "domains": []}
    found = services.known(Store([own, clash]))
    assert found["my-radio"].own and found["my-radio"].fields == ("username", "password")
    assert found["spotify"].name == "Spotify" and not found["spotify"].own
    assert len(found) == len(services.load()) + 1


def test_known_skips_a_broken_record_of_the_fleet():
    found = services.known(Store([{"id": "Bad Id", "name": "x", "category": "music"}]))
    assert found == services.load()


@pytest.mark.parametrize(
    "doc",
    [
        {"id": "Bad", "name": "x", "category": "music"},
        {"id": "x", "name": "", "category": "music"},
        {"id": "x", "name": "x", "category": "radio"},
        {"id": "x", "name": "x", "category": "music", "fields": ["pin"]},
        {"id": "x", "name": "x", "category": "music", "fields": []},
        {"id": "x", "name": "x", "category": "music", "fields": ["token", "token"]},
        {"id": "x", "name": "x", "category": "music", "domains": ["https://x.example/"]},
        {"id": "x", "name": "x", "category": "music", "colour": "red"},
    ],
)
def test_check_refuses_what_is_not_a_service(doc):
    with pytest.raises(ValueError):
        services.check(doc)


def test_check_takes_a_valid_service():
    s = services.check({"id": "x-1", "name": " X ", "category": "other",
                        "domains": ["X.Example"], "fields": ["token"]}, own=True)  # fmt: skip
    assert s == services.Service("x-1", "X", "other", ("x.example",), ("token",), own=True)


def test_the_list_is_in_the_built_package(tmp_path):
    """The list lies in a folder of its own below catalog/ (the YAML files directly in
    catalog/ are adapters); the wheel an installation gets has to carry it."""
    uv = shutil.which("uv")
    assert uv, "the tests run with uv (uv run pytest)"
    root = Path(__file__).resolve().parent.parent
    subprocess.run([uv, "build", "--wheel", "-o", str(tmp_path)], cwd=root, check=True,
                   capture_output=True)  # fmt: skip
    (wheel,) = tmp_path.glob("*.whl")
    names = zipfile.ZipFile(wheel).namelist()
    assert "opstend/catalog/subscriptions/services.yaml" in names
    assert "opstend/subscriptions/services.py" in names
