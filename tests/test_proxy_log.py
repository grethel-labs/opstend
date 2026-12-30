"""The outbound proxy writes no line at its start that reads like a failure.

Squid starts an ICMP helper that no container may run: every start logged
"pinger| FATAL: Unable to open any ICMP sockets", which then stood as evidence under
an unrelated failure.
"""

from opstend.workloads.plan import squid_config


def test_the_proxy_starts_no_pinger():
    assert "pinger_enable off" in squid_config(["example.org"]).splitlines()
