"""What a person reads before approving: the preview's sentences say what happens, in
words, in the reader's language (#686, #701, #741, #789, #819)."""

from __future__ import annotations



from opstend.workloads.catalog import load_builtin
from opstend.workloads.models import Egress
from opstend.workloads.plan import isolation_summary


def test_an_empty_allowlist_says_that_nothing_on_the_internet_is_reached() -> None:
    w = load_builtin()["vaultwarden"].instantiate("v", "Vaultwarden", {}, {"admin_token": "s"})
    w.network.egress, w.network.egress_hosts = Egress.ALLOWLIST, []
    texts = [x for x in isolation_summary(w) if "internet" in x["text"].lower()]
    assert [(x["ok"], str(x["text"])) for x in texts] == [
        (True, "No host on the internet can be reached until one is allowed.")
    ]
