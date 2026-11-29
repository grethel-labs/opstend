"""What must hold in each setup (see scripts/scenarios.py)."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from scenarios import SCENARIOS, evaluate

from opstend.workloads.models import Workload
from opstend.workloads.plan import isolation_summary

FOUND = {s.key: (s, evaluate(s)) for s in SCENARIOS}


@pytest.mark.parametrize("key", list(FOUND))
def test_every_setup_has_a_cluster_that_decides_and_never_trusts_managed_nodes(key):
    scenario, found = FOUND[key]
    assert len(found.voters) in (1, 3, 5), found.voters
    assert not set(found.voters) & set(found.managed)
    for m in scenario.machines:
        if m.external and m.trust != "member":
            assert f"node-{m.name}" in found.managed, m.name


@pytest.mark.parametrize(
    "key", ["local-cluster", "external-cluster", "local-plus-external", "multi-provider", "multi-site", "mixed"]
)  # fmt: skip
def test_three_or_more_trusted_machines_survive_losing_any_one(key):
    _, found = FOUND[key]
    assert found.lose_any_machine, found
    assert found.apps_fail_over, "applications need somewhere to go"
    assert found.backups_on_another_machine


def test_one_or_two_machines_cannot_survive_a_loss_and_do_not_claim_to():
    for key in ("one-local", "one-vps", "two-local"):
        assert not FOUND[key][1].lose_any_machine, key
        assert not FOUND[key][1].apps_fail_over, "without a majority nothing restarts"
    assert not FOUND["one-local"][1].backups_on_another_machine
    assert FOUND["two-local"][1].backups_on_another_machine


def test_surviving_a_whole_site_needs_votes_in_three_places():
    assert FOUND["multi-provider"][1].lose_any_site is True
    assert FOUND["multi-site"][1].lose_any_site is True
    # All votes at home: if home is gone, nothing decides. OpsTend says so.
    assert FOUND["local-plus-external"][1].lose_any_site is False


def test_the_users_setup_keeps_every_vote_at_home():
    _, found = FOUND["local-plus-external"]
    assert found.voters == ["node-home1", "node-home2", "node-home3"]
    assert found.managed == ["node-vps1", "node-vps2"]


def test_a_port_on_a_public_address_is_called_what_it_is():
    app = Workload.model_validate(
        {"id": "a", "name": "a", "services": [{"name": "web", "ports": [{"container": 80, "exposure": "lan"}]}]}
    )  # fmt: skip
    warned = [x for x in isolation_summary(app, "93.184.216.34") if not x["ok"]]
    assert any("93.184.216.34" in x["text"] for x in warned)
    for private in ("192.168.1.10", "10.213.0.2", "nas.home.arpa", None):
        assert all("public address" not in x["text"] for x in isolation_summary(app, private))
