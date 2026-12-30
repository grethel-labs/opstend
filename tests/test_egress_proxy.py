"""The outbound proxy starts under its own user (#924): Podman 4.3 gives a container that
starts as root an output only root may open, which squid, changed to its user, is not."""

from opstend.agent_rules import check
from opstend.builder.image import Request, proxy_log, sandbox
from opstend.workloads.backends import proxmox_lxc
from opstend.workloads.catalog import load_builtin
from opstend.workloads.plan import egress_proxy_plan


def app():
    w = load_builtin()["uptime-kuma"].instantiate("kuma", "Kuma", {}, {})
    w.network.egress, w.network.egress_hosts = "allowlist", ["example.org"]
    return w


def planned():
    steps = egress_proxy_plan(app())
    config = next(c.stdin_text for c in steps if c.stdin_text)
    return next(c.argv for c in steps if c.argv[1] == "run"), config


def test_the_proxy_runs_as_its_own_user_with_no_capability_at_all():
    argv, config = planned()
    assert "--user=proxy" in argv and "--cap-drop=ALL" in argv and "--userns=auto" in argv
    assert not [a for a in argv if a.startswith(("--cap-add", "--privileged"))]
    lines = config.splitlines()
    # /run is root's: squid as its own user cannot keep a pid file there.
    assert "pid_filename none" in lines and "access_log stdio:/dev/stdout" in lines
    check(argv[0], argv[1:])


def test_the_proxy_leaves_no_volume_behind():
    """Its image declares these two folders as volumes: Podman makes one without a name for
    each that nothing is mounted at, and removing the container leaves it (#1218)."""
    argv, _ = planned()
    kept = dict(a.split("=", 1)[1].split(":") for a in argv if a.startswith("--tmpfs="))
    assert kept.keys() == {"/var/log/squid", "/var/spool/squid"}
    # Podman 5.4 gives them to root with the image's 0755: squid's own user writes there.
    assert all("mode=1777" in options.split(",") for options in kept.values())
    assert not [a for a in argv if a.startswith(("--volume", "-v", "--mount"))]


def test_the_proxy_of_an_lxc_application_keeps_its_configuration():
    """There it is a system service, which keeps its pid file; it writes no log."""
    lines = proxmox_lxc.egress_request(app())["files"][0]["content"].splitlines()
    assert "access_log none" in lines and not [x for x in lines if x.startswith("pid_filename")]


def test_the_refused_destinations_are_read_from_the_log_as_before():
    """Two lines as the proxy wrote them under its own user on Podman 4.3."""
    log = (
        "1798301196.054     80 127.0.0.1 TCP_MISS/200 2606 GET http://deb.debian.org/ - "
        "HIER_DIRECT/151.101.130.132 text/html\n"
        "1798301196.055      0 127.0.0.1 TCP_DENIED/403 3385 GET http://example.org/ - "
        "HIER_NONE/- text/html\n"
    )
    assert proxy_log(log) == (["deb.debian.org"], ["example.org"])


def test_the_proxy_of_an_image_build_is_the_same_one():
    req = Request(build_id="0123456789ab", image="localhost/x",
                  repository="https://example.org/a/b", commit="0" * 40, hosts=["example.org"])  # fmt: skip
    run = next(c.argv for c in egress_proxy_plan(sandbox(req)) if c.argv[1] == "run")
    assert "--user=proxy" in run and not [a for a in run if a.startswith("--cap-add")]
