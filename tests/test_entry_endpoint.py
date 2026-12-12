"""What a publication points at: an application, a hypervisor guest, a host or a private
address; how each is turned into an address and port, and how old documents are read.
"""

import pytest
from pydantic import ValidationError

from opstend.core.models import Publication
from opstend.entry.endpoint import Endpoint, SignIn, endpoint_of

OLD = {
    "id": "pub-media-example-org",
    "hostname": "media.example.org",
    "service_id": "wl-media",
    "proxy_host": "linux:edge",
    "target": "192.0.2.21:80",
    "workload_id": "media",
    "service": "web",
    "port": 80,
}


# --- the model ---------------------------------------------------------------------------


def test_an_old_publication_is_read_as_a_workload_endpoint():
    assert endpoint_of(OLD) == Endpoint(kind="workload", workload="media", service="web", port=80)
    pub = Publication.model_validate(OLD)
    assert pub.endpoint == Endpoint(kind="workload", workload="media", service="web", port=80)
    assert pub.protocol == "http" and pub.public_port is None
    assert pub.sign_in == SignIn() and pub.sign_in.mode == "none"
    # Old readers keep finding the application where they look for it.
    again = Publication.model_validate(pub.model_dump(mode="json"))
    assert (again.workload_id, again.service, again.port) == ("media", "web", 80)


def test_a_workload_endpoint_keeps_the_old_fields_filled():
    pub = Publication.model_validate(
        {
            **{k: v for k, v in OLD.items() if k not in ("workload_id", "service", "port")},
            "endpoint": {"kind": "workload", "workload": "media", "service": "web", "port": 8080},
        }
    )
    assert (pub.workload_id, pub.service, pub.port) == ("media", "web", 8080)


def test_other_targets_have_no_application():
    pub = Publication.model_validate(
        {
            **{k: v for k, v in OLD.items() if k not in ("workload_id", "service", "port")},
            "endpoint": {"kind": "guest", "guest": "pve:home:4242", "port": 8080},
        }
    )
    assert pub.workload_id is None and pub.service is None and pub.port is None
    assert endpoint_of(pub.model_dump(mode="json")).guest == "pve:home:4242"


def test_endpoint_requires_the_fields_of_its_kind():
    with pytest.raises(ValidationError):
        Endpoint(kind="guest", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="address", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="host", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="workload", workload="media", port=80)
    with pytest.raises(ValidationError):
        Endpoint(kind="guest", guest="pve:home:1", port=0)
    with pytest.raises(ValidationError):
        Endpoint(kind="address", address="not an address", port=80)
    assert Endpoint(kind="address", address="192.0.2.5", port=22).via is None


def test_sign_in_groups_are_checked():
    with pytest.raises(ValidationError):
        SignIn(mode="required", groups=["Admins!"])
    with pytest.raises(ValidationError):
        SignIn(mode="sometimes")
    assert SignIn(mode="required", groups=["family", "ops.team_1"]).groups == [
        "family",
        "ops.team_1",
    ]
