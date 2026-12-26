"""Sign-in over SSH with keys only (#394): the step run as root, the job, the offer and the
finding about the Directory's `allow_all`."""

from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from subprocess import CompletedProcess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from opstend import directory, ssh_keys
from opstend.actions import LiveBackend
from opstend.adapters import freeipa
from opstend.adapters.runner import Runner
from opstend.agent import check
from opstend.api.app import build_app
from opstend.config import Config
from opstend.core.audit import AuditLog
from opstend.core.jobs import ActionRegistry, Engine, FunctionAction, JobError, JobState
from opstend.core.models import Finding, FindingKind, Host, Platform, Severity
from opstend.core.policy import Autonomy, Governor, Policy
from opstend.core.store import Store
from opstend.runtime import Runtime
from opstend.security import fleet, scanner
from opstend.selfmanage.reconciler import Observations, Reconciler
from opstend.updates import host_mode

KEY = "Accepted publickey for claude from 192.0.2.7 port 50000 ssh2: ED25519 SHA256:x"
PASSWORD = "Accepted password for claude from 192.0.2.7 port 50001 ssh2"


class Sshd:
    """`journalctl`, `sshd` and `systemctl` of a host: its settings follow the drop-in."""

    def __init__(self, drop_in, *, log=KEY, broken=False, ignored=False, pubkey="yes"):
        self.drop_in, self.log, self.broken, self.ignored = drop_in, log, broken, ignored
        self.pubkey, self.calls = pubkey, []

    def __call__(self, argv):
        self.calls.append(argv)
        done = lambda out="", code=0: CompletedProcess(argv, code, out, "")  # noqa: E731
        if argv[0] == "journalctl":
            return done(self.log)
        if argv == ["sshd", "-t"]:
            return done(code=255 if self.broken else 0)
        if argv == ["sshd", "-T"]:
            written = self.drop_in.exists() and "Authentication no" in self.drop_in.read_text()
            off = written and not self.ignored
            word = "no" if off else "yes"
            return done(
                f"passwordauthentication {word}\nkbdinteractiveauthentication {word}\n"
                f"pubkeyauthentication {self.pubkey}\n"
            )
        return done()


def _apply(tmp_path, **kw):
    drop_in = tmp_path / "sshd_config.d" / "01-opstend-ssh.conf"
    sshd = Sshd(drop_in, **kw)
    why = ssh_keys.keys_only(drop_in, sshd, lambda user: user == "claude", tmp_path / "run")
    return why, drop_in, sshd


def test_keys_only_writes_the_file_checks_it_and_reloads(tmp_path):
    why, drop_in, sshd = _apply(tmp_path)
    assert why == ""
    assert "PasswordAuthentication no" in drop_in.read_text()
    assert "KbdInteractiveAuthentication no" in drop_in.read_text()
    assert sshd.calls.index(["sshd", "-t"]) < sshd.calls.index(
        ["systemctl", "reload", "ssh.service"]
    )


@pytest.mark.parametrize(
    "log",
    ["", PASSWORD, KEY.replace("claude", "gone")],
    ids=["no sign-in", "passwords only", "the account is gone"],
)
def test_without_a_proven_key_nothing_is_written(tmp_path, log):
    why, drop_in, sshd = _apply(tmp_path, log=log)
    assert why == ssh_keys.NO_KEY and not drop_in.exists()
    assert ["systemctl", "reload", "ssh.service"] not in sshd.calls


def test_keys_turned_off_nothing_is_written(tmp_path):
    why, drop_in, _ = _apply(tmp_path, pubkey="no")
    assert why == ssh_keys.NO_KEYS_ALLOWED and not drop_in.exists()


@pytest.mark.parametrize(
    "how, why", [({"broken": True}, ssh_keys.BROKEN), ({"ignored": True}, ssh_keys.NOT_USED)]
)
def test_what_fails_puts_the_old_state_back(tmp_path, how, why):
    found, drop_in, sshd = _apply(tmp_path, **how)
    assert found == why and not drop_in.exists()
    assert ["systemctl", "reload", "ssh.service"] not in sshd.calls


def test_an_older_file_comes_back_when_the_new_one_fails(tmp_path):
    drop_in = tmp_path / "sshd_config.d" / "01-opstend-ssh.conf"
    drop_in.parent.mkdir()
    drop_in.write_text("# older\n")
    sshd = Sshd(drop_in, broken=True)
    assert ssh_keys.keys_only(drop_in, sshd, lambda _: True, tmp_path / "run") == ssh_keys.BROKEN
    assert drop_in.read_text() == "# older\n"


def test_the_agent_runs_the_step_and_nothing_else_of_it():
    check(["opstend", "ssh-keys-only"])
    with pytest.raises(PermissionError):
        check(["opstend", "ssh-keys-only", "--force"])


def test_every_refusal_has_a_sentence():
    for why in (ssh_keys.NO_KEY, ssh_keys.NO_KEYS_ALLOWED, ssh_keys.NOT_USED, ssh_keys.BROKEN):
        assert ssh_keys.refusal(why).startswith("Nothing was changed")


async def test_a_node_with_an_older_agent_says_to_update_it_first():
    """While a fleet updates, the older agent does not know the step and refuses it (#696)."""

    class Older(Runner):
        async def run(self, argv, **kw):
            raise PermissionError("opstend is not allowed through the agent")

    store = Store()
    store.put("host", "linux:b", {"id": "linux:b", "name": "node-b"})
    backend = SimpleNamespace(linux={"linux:b": SimpleNamespace(runner=Older())}, store=store)
    with pytest.raises(JobError, match="OpsTend on node-b has to be updated first"):
        await LiveBackend._keys_only(backend, "linux:b")  # type: ignore[arg-type]


def test_the_finding_offers_the_change_and_the_job_waits_for_approval():
    rt = Runtime(Config(), demo=True, demo_delay=0.0)
    with TestClient(build_app(rt)) as client:
        session = client.get("/api/session", headers={"accept-language": "en"}).json()
        client.headers["x-csrf-token"] = session["csrf"]
        r = client.post("/api/security/findings/hard-nuc-c-ssh/fix")
        assert r.status_code == 200, r.text
        job = r.json()
        assert job["state"] == "awaiting_approval"
        assert job["category"] == "hardening"  # not the rule for switches and VLANs (#859)
        assert job["steps"][0]["action"] == ssh_keys.ACTION
        assert job["steps"][0]["params"]["host"] == "linux:nuc-c"
        assert "keys only" in job["title"]
        assert client.post("/api/security/findings/hard-pi-updates/fix").status_code == 404
        approved = client.post(
            f"/api/jobs/{job['id']}/approve", json={"fingerprint": job["fingerprint"]}
        )
        assert approved.status_code == 200, approved.text


def _reconciler():
    reg = ActionRegistry()

    async def ok(params, ctx):
        return {}

    reg.register(FunctionAction(ssh_keys.ACTION, "x", describe=lambda p: "keys", execute=ok))
    return Reconciler(Governor(Policy()), Engine(Store(), AuditLog(), reg))


def _seen(*, exposed=True):
    finding = Finding(
        id="hard-ssh-password-1",
        target="linux:entry",
        kind=FindingKind.HARDENING,
        severity=Severity.HIGH,
        title="SSH accepts passwords",
        action=ssh_keys.ACTION,
        exposed=exposed,
    )
    host = Host(id="linux:entry", name="entry", platform=Platform.LINUX, address="192.0.2.2")
    return Observations(findings=[finding], hosts=[host])


def _offers(r, obs, now):
    return [p for p in r.propose(obs, now) if p.key.startswith("ssh-keys-only:")]


def test_a_host_the_internet_reaches_is_offered_keys_only_for_a_person():
    r, now = _reconciler(), datetime.now(UTC)
    (offer,) = _offers(r, _seen(), now)
    assert offer.ask and "entry" in offer.title
    assert _offers(r, _seen(exposed=False), now) == []


async def test_declining_keeps_the_passwords_for_good():
    r, now = _reconciler(), datetime.now(UTC)
    await r.act(r.propose(_seen(), now), now)
    (job,) = [j for j in r.engine.list() if j.idempotency_key.startswith("ssh-keys-only:")]
    assert job.state == JobState.AWAITING_APPROVAL
    await r.engine.reject(job.id, "admin")
    assert _offers(r, _seen(), now + timedelta(days=30)) == []


def _setting(r):
    return r.engine.store.get(host_mode.KIND, "linux:entry") or {}


async def _declined(r, now):
    await r.act(r.propose(_seen(), now), now)
    job = next(j for j in r.engine.list() if j.state == JobState.AWAITING_APPROVAL)
    await r.engine.reject(job.id, "admin")
    await r.act(r.propose(_seen(), now), now)
    return job


async def test_the_no_is_a_setting_of_the_host_and_outlives_the_job():
    r, now = _reconciler(), datetime.now(UTC)
    job = await _declined(r, now)
    assert _setting(r)["keep_passwords"] is True
    r.engine.store.delete("job", job.id)  # thinned out
    assert _offers(r, _seen(), now + timedelta(days=30)) == []


async def test_changing_the_setting_back_brings_the_offer_and_a_new_no_counts():
    r, now = _reconciler(), datetime.now(UTC)
    await _declined(r, now)
    r.engine.store.put(host_mode.KIND, "linux:entry", {**_setting(r), "keep_passwords": False})
    # At once, and the old rejected job does not set it again.
    assert len(_offers(r, _seen(), now)) == 1
    await _declined(r, now)
    assert _setting(r)["keep_passwords"] is True
    assert _offers(r, _seen(), now + timedelta(days=30)) == []


async def test_the_setting_keeps_what_else_is_set_for_the_host():
    r, now = _reconciler(), datetime.now(UTC)
    r.engine.store.put(host_mode.KIND, "linux:entry", {"id": "linux:entry", "updates": "all"})
    await _declined(r, now)
    assert _setting(r)["updates"] == "all"


def test_the_scanner_names_the_change_for_passwords_only():
    found = scanner.hardening_findings("linux:h", {"passwordauthentication": "yes"}, "", [], False)
    assert {f.action for f in found if f.title == "SSH accepts passwords"} == {ssh_keys.ACTION}
    assert {f.action for f in found if f.title != "SSH accepts passwords"} == {""}


async def _directory_pass(monkeypatch, answer):
    async def ask(rt):
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(directory, "everyone_may_sign_in", ask)
    done = fleet.Pass()
    await fleet.directory_rules(None, done)  # type: ignore[arg-type]
    return done


async def test_allow_all_is_reported_and_an_unreadable_directory_stays_unknown(monkeypatch):
    on = await _directory_pass(monkeypatch, True)
    assert [f.id for f in on.findings] == ["hard-directory-allow-all"]
    assert "directory" in on.scanned
    off = await _directory_pass(monkeypatch, False)
    assert off.findings == [] and "directory" in off.scanned
    none = await _directory_pass(monkeypatch, None)
    assert none.findings == [] and not none.scanned
    broken = await _directory_pass(monkeypatch, freeipa.Unavailable("down"))
    assert ("directory", "hardening") in broken.unknown and not broken.scanned
    assert "could not be read" in str(broken.findings[0].detail)


@pytest.mark.parametrize(
    "answer, expected",
    [
        ({"ipaenabledflag": [True]}, True),
        ({"ipaenabledflag": ["TRUE"]}, True),
        ({"ipaenabledflag": ["FALSE"]}, False),
        (freeipa.Unavailable("NotFound"), False),
    ],
)
async def test_the_rule_is_read_from_the_directory(monkeypatch, answer, expected):
    asked = []

    class IPA:
        def __init__(self, *a, **kw):
            pass

        @asynccontextmanager
        async def signed_in(self):
            async def call(method, args, options):
                asked.append((method, args))
                if isinstance(answer, Exception):
                    raise answer
                return answer

            yield call

    class Connection:
        ca_pem = ""

        def config(self):
            return None

    rt = type("RT", (), {"demo": False})()
    monkeypatch.setattr(directory, "_connection", lambda rt: Connection())
    monkeypatch.setattr(directory, "selected", lambda rt: "external")
    monkeypatch.setattr(directory, "account_login", lambda rt: None)
    monkeypatch.setattr(freeipa, "FreeIPA", IPA)
    monkeypatch.setattr(freeipa, "not_found", lambda exc: "NotFound" in str(exc))
    assert await directory.everyone_may_sign_in(rt) is expected
    assert asked == [("hbacrule_show", ["allow_all"])]


async def _asked(autonomy):
    """The jobs OpsTend offers on its own under a stored policy."""
    r, now = _reconciler(), datetime.now(UTC)
    r.governor = Governor(Policy.model_validate({"autonomy": autonomy}))
    await r.act(r.propose(_seen(), now), now)
    return [(j.category, j.state) for j in r.engine.list()]


@pytest.mark.parametrize("network", list(Autonomy))
async def test_a_policy_stored_without_hardening_offers_as_network_did(network):
    """(#859) The offer ran under `network`; its rule holds until somebody changes it."""
    offered = [] if network == Autonomy.OBSERVE else [("hardening", JobState.AWAITING_APPROVAL)]
    assert await _asked({"network": network}) == offered


async def test_hardening_set_on_its_own_rules_the_offer_and_leaves_the_network_alone():
    assert await _asked({"network": "observe", "hardening": "propose"}) == [
        ("hardening", JobState.AWAITING_APPROVAL)
    ]
    assert await _asked({"network": "auto", "hardening": "observe"}) == []
    policy = Policy.model_validate({"autonomy": {"network": "auto", "hardening": "observe"}})
    assert policy.autonomy["network"] == Autonomy.AUTO
