"""The public entry: Caddy's configuration, the checks before publishing, and the
firewall rules on the hosts. Everything here is a pure function of what is stored.
"""

import fcntl
import json
import stat
from pathlib import Path

import pytest

from opstend.entry import caddy, hostside, preflight
from opstend.entry.hostside import Guard, HostRules, Reach
from opstend.vpn import manager, system
from opstend.workloads import isolation

GOLDEN = Path(__file__).parent / "data" / "entry"

MEDIA = caddy.Route("media.example.org", "192.168.1.21:8096", hsts=True)
ADMIN = caddy.Route(
    "admin.example.org", "kuma-app:3001", ranges=("192.168.1.0/24", "10.213.0.0/24"),
    certificate="internal", max_upload_mb=16,
)  # fmt: skip
OWN_CA = caddy.Options(
    acme_directory="https://ca.example.org/acme/acme/directory",
    acme_email="ops@example.org",
    acme_roots=True,
)


def golden(name: str, document: dict) -> None:
    """Compare with the file; `UPDATE_GOLDEN=1 pytest` writes it after a wanted change."""
    import os

    path = GOLDEN / name
    if os.environ.get("UPDATE_GOLDEN"):
        path.write_text(caddy.text(document))
    assert caddy.text(document) == path.read_text(), f"{name} changed"


def routes_of(document: dict) -> list[dict]:
    return document["apps"]["http"]["servers"][caddy.SERVER]["routes"]


# --- Caddy's configuration ------------------------------------------------------------


def test_an_entry_without_publications_answers_no_name():
    document = caddy.config([])
    golden("empty.json", document)
    assert routes_of(document) == [
        {"handle": [{"handler": "static_response", "status_code": 421,
                     "body": caddy.NO_ROUTE_TEXT}]}
    ]  # fmt: skip
    assert "tls" not in document["apps"], "no name, no certificate"


def test_the_configuration_of_two_publications_with_an_own_authority():
    golden("two-names.json", caddy.config([MEDIA, ADMIN], OWN_CA))


def test_the_same_publications_always_give_the_same_bytes():
    one, other = caddy.config([MEDIA, ADMIN], OWN_CA), caddy.config([ADMIN, MEDIA], OWN_CA)
    assert caddy.text(one) == caddy.text(other) and caddy.digest(one) == caddy.digest(other)
    changed = caddy.config([MEDIA], OWN_CA)
    assert caddy.digest(changed) != caddy.digest(one)
    assert json.loads(caddy.text(one)) == one


def test_the_admin_interface_is_a_socket_inside_the_container():
    document = caddy.config([MEDIA])
    assert document["admin"] == {"listen": "unix//tmp/caddy-admin.sock"}
    listening = [
        address
        for server in document["apps"]["http"]["servers"].values()
        for address in server["listen"]
    ]
    assert listening == [":443"], "nothing but HTTPS; port 80 is Caddy's own redirect"
    assert "metrics" not in document["apps"]["http"], "no counters a stranger can fill"


def test_every_name_leads_to_one_place_and_every_other_name_nowhere():
    served = routes_of(caddy.config([MEDIA, ADMIN]))
    assert [r.get("match") for r in served] == [
        [{"host": ["admin.example.org"]}],
        [{"host": ["media.example.org"]}],
        None,
    ]
    assert all(r["terminal"] for r in served[:-1])
    assert served[-1]["handle"][0]["status_code"] == 421
    proxies = [
        h
        for r in served[:-1]
        for step in r["handle"][0]["routes"]
        for h in step["handle"]
        if h["handler"] == "reverse_proxy"
    ]
    assert [p["upstreams"] for p in proxies] == [
        [{"dial": "kuma-app:3001"}],
        [{"dial": "192.168.1.21:8096"}],
    ]
    server = caddy.config([MEDIA])["apps"]["http"]["servers"][caddy.SERVER]
    assert server["strict_sni_host"] is True
    assert server["protocols"] == ["h1", "h2"], "HTTP/3 would need UDP 443 open as well"
    with pytest.raises(ValueError):
        caddy.config([MEDIA, MEDIA])


def test_a_limited_publication_refuses_other_addresses_before_anything_is_forwarded():
    steps = routes_of(caddy.config([ADMIN]))[0]["handle"][0]["routes"]
    refuse, forward = steps
    assert refuse["match"] == [
        {"not": [{"remote_ip": {"ranges": ["10.213.0.0/24", "192.168.1.0/24"]}}]}
    ]
    assert refuse["handle"][0]["status_code"] == 403 and refuse["terminal"]
    assert forward["handle"][-1]["handler"] == "reverse_proxy"
    open_steps = routes_of(caddy.config([MEDIA]))[0]["handle"][0]["routes"]
    assert len(open_steps) == 1, "an open publication has no such step"


SIGN_IN = caddy.Guard(
    dial="192.168.1.30:9000",
    path="/outpost.goauthentik.io/auth/caddy",
    prefix="/outpost.goauthentik.io/",
    copy_headers=("X-Authentik-Username", "X-Authentik-Groups"),
)
GUARDED = caddy.Route(
    "games.example.org", "192.168.1.21:30000", ranges=("192.168.1.0/24",), guard=SIGN_IN
)


def test_a_guarded_route_checks_sign_in_before_the_application():
    golden("guarded.json", caddy.config([GUARDED, MEDIA]))
    refuse, strip, service, main = routes_of(caddy.config([GUARDED]))[0]["handle"][0]["routes"]
    # Address ranges still come first: nothing is asked of anyone outside them.
    assert refuse["handle"][0]["status_code"] == 403
    # What only the identity service may say is never taken from the client.
    assert strip["handle"] == [{"handler": "headers", "request": {
        "delete": ["X-Authentik-Username", "X-Authentik-Groups"]}}]  # fmt: skip
    # (1) Its own paths go to the identity service.
    assert service["match"] == [{"path": ["/outpost.goauthentik.io/*"]}] and service["terminal"]
    inner = service["handle"][0]
    assert inner["routes"][0]["handle"][0]["upstreams"] == [{"dial": "192.168.1.30:9000"}]
    # (2) Every other request is checked first: as GET, its method and address in headers.
    check = main["handle"][-1]["routes"][0]["handle"][0]
    assert check["upstreams"] == [{"dial": "192.168.1.30:9000"}]
    assert check["rewrite"] == {"method": "GET", "uri": "/outpost.goauthentik.io/auth/caddy"}
    assert check["headers"]["request"]["set"] == {
        "X-Forwarded-Method": ["{http.request.method}"],
        "X-Forwarded-Uri": ["{http.request.uri}"],
    }
    # A 2xx answer: the named headers go to the application, then the request goes on.
    [allowed] = check["handle_response"]
    assert allowed["match"] == {"status_code": [2]}
    copy, then = allowed["routes"][:-1], allowed["routes"][-1]
    assert [list(r["handle"][0]["request"]["set"]) for r in copy] == [
        ["X-Authentik-Username"], ["X-Authentik-Groups"]
    ]  # fmt: skip
    # (3) The application's proxy is the one of an unguarded name: the request itself is
    # not rewritten, so a WebSocket upgrade reaches it as it was sent.
    application = then["handle"][0]["routes"][0]["handle"][0]
    plain = caddy.Route("games.example.org", "192.168.1.21:30000")
    unguarded = routes_of(caddy.config([plain]))[0]["handle"][0]["routes"][-1]["handle"][-1]
    assert application == unguarded and "rewrite" not in application
    assert "headers" not in application
    # Any other answer (the sign-in page, 401, 403) is what the person gets: no route for it.
    assert len(check["handle_response"]) == 1
    # Size limits and security headers hold for guarded names too.
    kinds = [h["handler"] for h in main["handle"][:-1]]
    assert kinds.count("headers") == 3 and "request_body" in kinds


def test_a_guard_that_does_not_answer_gives_503_not_the_application():
    _refuse, _strip, service, main = routes_of(caddy.config([GUARDED]))[0]["handle"][0]["routes"]
    closed = {"routes": [{"handle": [{"handler": "static_response", "status_code": 503,
                                     "body": caddy.NO_SIGN_IN_TEXT}]}]}  # fmt: skip
    assert main["handle"][-1]["errors"] == closed
    assert service["handle"][0]["errors"] == closed
    # A failing application stays the application's failure, not "sign-in unavailable".
    check = main["handle"][-1]["routes"][0]["handle"][0]
    inner = check["handle_response"][0]["routes"][-1]["handle"][0]
    assert inner["errors"]["routes"][0]["handle"][0]["status_code"] == "{http.error.status_code}"
    # No identity service at all: the name answers 503 and leads nowhere.
    nobody = caddy.Route("games.example.org", "192.168.1.21:30000", guard=caddy.Guard(
        dial="", path=SIGN_IN.path, prefix=SIGN_IN.prefix))  # fmt: skip
    steps = routes_of(caddy.config([nobody]))[0]["handle"][0]["routes"]
    assert steps == [{"handle": [{"handler": "static_response", "status_code": 503,
                                  "body": caddy.NO_SIGN_IN_TEXT}], "terminal": True}]  # fmt: skip
    assert "192.168.1.21:30000" not in caddy.text(caddy.config([nobody]))


def test_hsts_only_for_a_name_whose_certificate_was_seen_working():
    def headers(route):
        handlers = routes_of(caddy.config([route]))[0]["handle"][0]["routes"][-1]["handle"]
        return [h["response"]["set"] for h in handlers if h["handler"] == "headers"]

    fresh = caddy.Route("media.example.org", "192.168.1.21:8096")
    assert not any("Strict-Transport-Security" in h for h in headers(fresh))
    assert {"Strict-Transport-Security": [caddy.HSTS]} in headers(MEDIA)
    assert "includeSubDomains" not in caddy.HSTS, "one name says nothing about its siblings"
    for name in ("Referrer-Policy", "X-Content-Type-Options", "X-Frame-Options"):
        assert any(name in h for h in headers(fresh))


def test_requests_are_limited_in_size_and_time():
    handlers = routes_of(caddy.config([ADMIN]))[0]["handle"][0]["routes"][-1]["handle"]
    body = next(h for h in handlers if h["handler"] == "request_body")
    assert body["max_size"] == 16 * 1024 * 1024
    proxy = handlers[-1]
    assert proxy["transport"]["dial_timeout"] == "5s"
    server = caddy.config([ADMIN])["apps"]["http"]["servers"][caddy.SERVER]
    assert server["read_header_timeout"] == "10s" and server["max_header_bytes"] == 65536


def test_certificates_come_from_the_entrys_authority_or_from_caddys_own():
    policies = caddy.config([MEDIA, ADMIN], OWN_CA)["apps"]["tls"]["automation"]["policies"]
    assert policies == [
        {
            "subjects": ["media.example.org"],
            "issuers": [
                {
                    "module": "acme",
                    "ca": "https://ca.example.org/acme/acme/directory",
                    "email": "ops@example.org",
                    "trusted_roots_pem_files": ["/etc/caddy/acme-roots.pem"],
                }
            ],
        },
        {"subjects": ["admin.example.org"], "issuers": [{"module": "internal"}]},
    ]
    own = caddy.config([MEDIA, ADMIN], OWN_CA)["apps"]["pki"]["certificate_authorities"]
    assert own == {"local": {"install_trust": False}}, "its root stays in the entry's volume"
    assert "pki" not in caddy.config([MEDIA])["apps"]
    default = caddy.config([MEDIA])["apps"]["tls"]["automation"]["policies"]
    assert default == [
        {"subjects": ["media.example.org"],
         "issuers": [{"module": "acme", "ca": caddy.LETS_ENCRYPT}]}
    ]  # fmt: skip


def test_the_access_log_rotates():
    document = caddy.config([MEDIA], OWN_CA)
    writer = document["logging"]["logs"]["access"]["writer"]
    assert writer["filename"] == "/var/log/caddy/access.log"
    assert (writer["roll_size_mb"], writer["roll_keep"], writer["roll_keep_days"]) == (20, 5, 30)
    assert document["apps"]["http"]["servers"][caddy.SERVER]["logs"] == {}
    assert "logging" not in caddy.config([MEDIA], caddy.Options(access_log=""))


def line(host, status=200):
    return json.dumps({"ts": 1.0, "request": {"host": host, "uri": "/"}, "status": status})


def test_requests_are_counted_per_name_from_where_the_last_count_stopped(tmp_path):
    log = tmp_path / "access.log"
    asked = {"workload": "entry", "names": ["media.example.org", "admin.example.org"]}
    assert hostside.count(hostside.Counting(**asked), str(tmp_path)) == {
        "inode": 0, "offset": 0, "counts": {},
    }  # fmt: skip
    log.write_text("".join(line(h) + "\n" for h in (
        "media.example.org", "MEDIA.example.org:443", "media.example.org:8443",
        "admin.example.org", "other.example.org", "media.example.org.evil.example",
    )) + "not json\n" + '{"request": {"host": 7}}\n')  # fmt: skip
    first = hostside.count(hostside.Counting(**asked), str(tmp_path))
    assert first["counts"] == {"media.example.org": 3, "admin.example.org": 1}
    assert first["offset"] == log.stat().st_size and first["inode"] == log.stat().st_ino
    # Nothing new: nothing counted twice.
    mark = {"inode": first["inode"], "offset": first["offset"]}
    again = hostside.count(hostside.Counting(**asked, **mark), str(tmp_path))
    assert again == {**mark, "counts": {}}
    # A line that is not written to its end waits for the next count.
    with log.open("a") as f:
        f.write(line("admin.example.org") + "\n" + line("media.example.org")[:20])
    more = hostside.count(hostside.Counting(**asked, **mark), str(tmp_path))
    assert more["counts"] == {"admin.example.org": 1}
    assert more["offset"] < log.stat().st_size
    # Rotated: a new file is read from its start.
    log.rename(tmp_path / "access-2026.log")
    log.write_text(line("media.example.org") + "\n")
    after = hostside.count(
        hostside.Counting(**asked, inode=more["inode"], offset=more["offset"]), str(tmp_path)
    )
    assert after["counts"] == {"media.example.org": 1} and after["inode"] != more["inode"]


def test_counting_follows_no_link_and_survives_what_a_stranger_sends(tmp_path, monkeypatch):
    secret = tmp_path / "secret"
    secret.write_text(line("media.example.org") + "\n")
    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "access.log").symlink_to(secret)
    asked = hostside.Counting(workload="entry", names=["media.example.org"])
    with pytest.raises(OSError):
        hostside.count(asked, str(folder))
    (folder / "access.log").unlink()
    # A line longer than any request is passed over; the count goes on behind it.
    monkeypatch.setattr(hostside, "MAX_LINE", 200)
    (folder / "access.log").write_text(
        line("media.example.org") + "\n" + "x" * 500 + "\n" + line("media.example.org") + "\n"
    )
    seen = hostside.count(asked, str(folder))
    assert seen["counts"] == {"media.example.org": 2}
    assert seen["offset"] == (folder / "access.log").stat().st_size
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    with pytest.raises(PermissionError):
        hostside.count(asked)
    for wrong in ({"workload": "../etc"}, {"workload": "entry", "offset": -1},
                  {"workload": "entry", "path": "/etc/shadow"}):  # fmt: skip
        with pytest.raises(ValueError):
            hostside.Counting.model_validate(wrong)


# --- the checks before publishing -----------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["*.example.org", "media", "Media.Example.org", "media example.org", "192.168.1.5",
     "-a.example.org", "a..example.org", "a" * 64 + ".example.org", "exa_mple.org", ""],
)  # fmt: skip
def test_names_that_are_no_single_host_name_are_refused(name):
    assert preflight.hostname_problem(name)


def test_a_full_host_name_passes_and_a_wildcard_says_why_not():
    assert preflight.hostname_problem("media.example.org") is None
    assert preflight.hostname_problem("a-1.b.example.org") is None
    assert "many names" in preflight.hostname_problem("*.example.org")


def test_address_ranges_are_checked_and_written_one_way():
    assert preflight.ranges_problem(["192.168.1.0/24", "10.8.0.5"]) is None
    assert "home" in preflight.ranges_problem(["home"])
    assert preflight.normal_ranges(["192.168.1.7/24", "10.8.0.5"]) == [
        "10.8.0.5/32",
        "192.168.1.0/24",
    ]


def resolver(v4=(), v6=()):
    async def resolve(name):
        return list(v4), list(v6)

    return resolve


def prober(open_ports=(80, 443)):
    async def answers(address, port):
        return port in open_ports

    return answers


HOME = preflight.Entry(name="host-a", address="192.168.1.20", public=["203.0.113.7"], running=True)


async def run(name="media.example.org", certificate="acme", entry=HOME, taken=None, **kw):
    kw.setdefault("resolver", resolver(["203.0.113.7"]))
    kw.setdefault("prober", prober())
    checks = await preflight.run(
        name, certificate=certificate, entry=entry, taken=taken or {}, **kw
    )
    return {c.id: c for c in checks}


async def test_a_name_that_points_to_the_entry_with_open_ports_passes():
    checks = await run()
    assert all(c.ok for c in checks.values()) and {"name", "dns", "ports"} <= checks.keys()
    assert not preflight.blocking(list(checks.values()))


async def test_without_an_entry_nothing_else_is_asked():
    checks = await run(entry=None)
    assert not checks["entry"].ok and "Settings" in checks["entry"].todo
    assert "dns" not in checks
    stopped = preflight.Entry(name="host-a", address="192.168.1.20", public=[], running=False)
    assert "not running" in (await run(entry=stopped))["entry"].text


async def test_a_name_in_use_is_refused_with_the_application_it_leads_to():
    checks = await run(taken={"media.example.org": "Jellyfin"})
    assert not checks["unique"].ok and "Jellyfin" in checks["unique"].text
    assert checks["unique"].blocking


async def test_a_name_without_a_record_says_which_record_to_create():
    checks = await run(resolver=resolver())
    assert not checks["dns"].ok and checks["dns"].blocking
    assert "type A" in checks["dns"].todo and "203.0.113.7" in checks["dns"].todo
    # For Caddy's own authority nobody outside has to find the name.
    internal = await run(certificate="internal", resolver=resolver())
    assert not internal["dns"].ok and not internal["dns"].blocking


async def test_a_name_that_points_elsewhere_blocks_a_public_certificate():
    checks = await run(resolver=resolver(["198.51.100.9"]))
    assert not checks["dns"].ok and checks["dns"].blocking
    assert "198.51.100.9" in checks["dns"].text and "203.0.113.7" in checks["dns"].todo


async def test_behind_a_router_without_a_known_public_address_opstend_says_it_cannot_tell():
    unknown = preflight.Entry(name="host-a", address="192.168.1.20", public=[], running=True)
    checks = await run(entry=unknown, resolver=resolver(["8.8.4.4"]))
    assert not checks["dns"].ok and not checks["dns"].blocking
    assert "cannot tell" in checks["dns"].text
    # The entry's own address in the local network is accepted as it is.
    assert (await run(entry=unknown, resolver=resolver(["192.168.1.20"])))["dns"].ok


async def test_an_ipv6_record_blocks_because_the_entry_answers_over_ipv4_only():
    checks = await run(resolver=resolver(["203.0.113.7"], ["2001:db8::7"]))
    assert not checks["dns6"].ok and checks["dns6"].blocking
    assert "AAAA" in checks["dns6"].todo


async def test_closed_ports_are_a_warning_that_names_the_router():
    checks = await run(prober=prober(open_ports=(443,)))
    assert not checks["ports"].ok and not checks["ports"].blocking
    assert "port 80" in checks["ports"].text and "192.168.1.20" in checks["ports"].todo


async def test_an_entry_at_another_site_is_never_named_by_its_address_inside_the_vpn():
    """Found in the lab: for an entry on a host reached through OpsTend's VPN, the advice
    named the tunnel address as the one to point a DNS record or a router to."""
    away = preflight.Entry(name="edge", address="10.213.0.2", public=[], tunnel=True)
    nothing = await run(entry=away, resolver=resolver([]))
    assert not nothing["dns"].ok and nothing["dns"].blocking
    assert "public address of edge" in nothing["dns"].todo
    assert "10.213.0.2" not in nothing["dns"].todo
    # A name that points somewhere: OpsTend cannot tell, and does not stand in the way.
    somewhere = await run(entry=away, resolver=resolver(["198.51.100.4"]), prober=prober(()))
    assert not somewhere["dns"].ok and not somewhere["dns"].blocking
    assert "cannot tell" in somewhere["dns"].text and "edge" in somewhere["dns"].todo
    assert "router" not in somewhere["ports"].todo and "10.213.0.2" not in somewhere["ports"].todo
    # Not even the tunnel address itself counts as the entry.
    assert not (await run(entry=away, resolver=resolver(["10.213.0.2"])))["dns"].ok
    # With the public address entered, everything is checked against it.
    known = preflight.Entry(name="edge", address="10.213.0.2", public=["198.51.100.4"], tunnel=True)
    assert (await run(entry=known, resolver=resolver(["198.51.100.4"])))["dns"].ok
    wrong = await run(entry=known, resolver=resolver(["198.51.100.9"]))
    assert wrong["dns"].blocking and "198.51.100.4" in wrong["dns"].todo


def test_ports_in_use_on_the_entry_host_are_found():
    out = """\
LISTEN 0 4096 0.0.0.0:80 0.0.0.0:*
LISTEN 0 4096 127.0.0.1:8443 0.0.0.0:*
LISTEN 0 511 [::]:443 [::]:*
LISTEN 0 128 192.168.1.20:22 0.0.0.0:*
"""
    assert preflight.listeners(out) >= {80, 443, 22}


# --- the firewall of the hosts --------------------------------------------------------

NETWORKS = isolation.parse_networks(
    [
        {"name": "opstend-wl-entry", "network_interface": "podman3",
         "labels": {"opstend.workload": "entry"}},
        {"name": "opstend-wl-media", "network_interface": "podman4",
         "labels": {"opstend.workload": "media"}},
    ]
)  # fmt: skip
RULES = HostRules(
    reach=[Reach(network="opstend-wl-entry", address="192.168.1.21", port=8096)],
    guards=[
        Guard(address="192.168.1.21", port=8096, sources=("192.168.1.20", "10.213.0.2")),
        Guard(address="192.168.1.21", port=3001),
    ],
)


def test_the_entry_reaches_exactly_the_published_port_and_nothing_else_private():
    table = isolation.rules(NETWORKS, RULES)
    forward = table.split("chain forward")[1].split("chain guard")[0]
    # By the address the sender used: a port of this host itself is forwarded on to a
    # container, and then only the original destination still names it.
    way = (
        'iifname "podman3" meta l4proto tcp ct original ip daddr 192.168.1.21 '
        "ct original proto-dst 8096 accept"
    )
    assert way in forward
    assert forward.index(way) < forward.index("10.0.0.0/8"), "before private networks are dropped"
    assert "podman4" not in way and forward.count("proto-dst") == 1
    # The entry's network is still closed to every other private address.
    drop = next(line for line in forward.splitlines() if "192.168.0.0/16" in line)
    assert '"podman3"' in drop and drop.strip().endswith("drop")


def test_a_published_port_is_open_to_the_entry_only():
    table = isolation.rules(NETWORKS, RULES)
    guard = table.split("chain guard")[1]
    assert "type filter hook prerouting priority -150" in guard, "before ports are forwarded"
    assert (
        "ip daddr 192.168.1.21 tcp dport 8096 ct state new "
        "ip saddr != { 10.213.0.2, 192.168.1.20 } drop"
    ) in guard
    # Entry and application on one host talk over their own network: nobody opens the port.
    assert "ip daddr 192.168.1.21 tcp dport 3001 ct state new drop" in guard


def test_guards_hold_on_a_host_without_workload_networks_and_nothing_means_no_table():
    only = isolation.rules([], HostRules(guards=RULES.guards))
    assert "chain guard" in only and "chain forward" not in only
    assert "chain" not in isolation.rules([], HostRules())
    assert "chain guard" not in isolation.rules(NETWORKS)


def test_a_network_that_is_not_on_this_host_gets_no_way_out():
    gone = HostRules(reach=[Reach(network="opstend-wl-other", address="192.168.1.21", port=1)])
    assert hostside.reach_lines(gone, {"opstend-wl-entry": "podman3"}) == []


@pytest.mark.parametrize(
    "doc",
    [
        {"reach": [{"network": "podman", "address": "192.168.1.21", "port": 80}]},
        {"reach": [{"network": "opstend-wl-a; drop", "address": "192.168.1.21", "port": 80}]},
        {"reach": [{"network": "opstend-wl-a", "address": "0.0.0.0/0", "port": 80}]},
        {"reach": [{"network": "opstend-wl-a", "address": "192.168.1.21", "port": 0}]},
        {"guards": [{"address": "192.168.1.21", "port": 80, "sources": ["1.2.3.4 } accept"]}]},
        {"guards": [{"address": "::1", "port": 80}]},
        {"guards": [], "extra": 1},
    ],
)
def test_what_does_not_look_like_a_rule_never_reaches_the_firewall(doc):
    with pytest.raises(ValueError):
        HostRules.model_validate(doc)


def test_the_stored_rules_survive_and_a_broken_file_is_an_error(tmp_path, monkeypatch):
    path = tmp_path / "entry.json"
    assert hostside.stored(path).empty()
    path.write_text(RULES.model_dump_json())
    assert hostside.stored(path) == RULES
    path.write_text("{not json")
    with pytest.raises(ValueError):
        hostside.stored(path)
    monkeypatch.setattr("os.geteuid", lambda: 1000)
    with pytest.raises(PermissionError):
        hostside.apply(RULES, path)


def test_a_failed_firewall_load_keeps_the_rules_that_were_in_use(tmp_path, monkeypatch):
    path = tmp_path / "entry.json"
    before = HostRules(guards=[Guard(address="192.168.1.21", port=3001)])
    path.write_text(before.model_dump_json())
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr(isolation, "LOCK", tmp_path / "isolation.lock")

    def broken():
        raise RuntimeError("nft: syntax error")

    monkeypatch.setattr(isolation, "apply_locked", broken)
    with pytest.raises(RuntimeError):
        hostside.apply(RULES, path)
    assert hostside.stored(path) == before
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    monkeypatch.setattr(isolation, "apply_locked", lambda: "2 network(s)")
    assert "1 way(s) out" in hostside.apply(RULES, path) and hostside.stored(path) == RULES


@pytest.mark.parametrize("filename", ["entry.json", "uses.json"])
def test_writing_firewall_state_through_rollback_holds_the_rebuild_lock(
    tmp_path, monkeypatch, filename
):
    """Jobs and the entry watcher must be unable to change rules during a rebuild."""
    path = tmp_path / filename
    lock = tmp_path / "isolation.lock"
    before = HostRules(guards=[Guard(address="192.168.1.21", port=3001)])
    path.write_text(before.model_dump_json())
    monkeypatch.setattr("os.geteuid", lambda: 0)
    monkeypatch.setattr(isolation, "LOCK", lock)

    events = []
    write = hostside._write

    def assert_locked():
        # A separate open file descriptor contends for the same lock as another process.
        with lock.open("rb") as fd, pytest.raises(BlockingIOError):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def save(target, text):
        assert_locked()
        events.append(HostRules.model_validate_json(text))
        write(target, text)

    def fail_rebuild():
        assert_locked()
        assert hostside.stored(path) == RULES
        events.append("rebuild")
        raise RuntimeError("nft did not load the table")

    monkeypatch.setattr(hostside, "_write", save)
    monkeypatch.setattr(isolation, "apply_locked", fail_rebuild)
    with pytest.raises(RuntimeError, match="nft did not load the table"):
        hostside.apply(RULES, path)
    assert events == [RULES, "rebuild", before]
    assert hostside.stored(path) == before

    # A failed load releases the lock for the next update.
    with lock.open("rb") as fd:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


# --- the way through the VPN ----------------------------------------------------------


def hub(passages):
    key = system.new_private_key()
    vpn = manager.Vpn(
        subnet="10.213.0.0/24", hub_node="a", vip="192.168.1.250/24",
        endpoint="192.168.1.250:51820", public_key=system.public_key(key),
        networks=["192.168.1.0/24"],
        peers=[manager.Peer(name="vps", public_key=system.public_key(system.new_private_key()),
                            address="10.213.0.2", direction="hub_dials")],
        passages=passages,
    )  # fmt: skip
    return manager.hub_config(vpn, key, targets=["192.168.1.11"])


def test_an_entry_on_a_restricted_peer_reaches_one_port_through_the_hub():
    cfg = hub([manager.Passage(peer="10.213.0.2", target="192.168.1.21", port=8096)])
    through = system.nft_rules(cfg).split("chain forward")[1]
    way = (
        'iifname "opstend0" ip saddr 10.213.0.2 '
        "ct original ip daddr 192.168.1.21 tcp dport 8096 accept"
    )
    assert way in through
    assert through.index(way) < through.index("ip saddr { 10.213.0.2 } drop")
    assert system.access_of(cfg)["passages"] == ["10.213.0.2>192.168.1.21:8096"]


def test_no_passage_means_the_hub_reports_what_it_always_did():
    cfg = hub([])
    assert "ct original" not in system.nft_rules(cfg)
    assert "passages" not in system.access_of(cfg)
    # A peer that is not restricted needs no passage, and gets no rule.
    cfg.passages = [system.Passage(source="10.213.0.9", target="192.168.1.21", port=80)]
    assert "ct original" not in system.nft_rules(cfg)
    with pytest.raises(ValueError):
        system.Passage(source="10.213.0.2 accept", target="192.168.1.21", port=80)
