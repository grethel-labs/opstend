"""A download of an image that fails for a moment is tried again; a real error is not."""

import pytest

from opstend import i18n
from opstend.adapters.runner import CommandError, Result
from opstend.core import journal
from opstend.workloads import manager, pulling
from opstend.workloads.plan import Command

IMAGE = "docker.io/library/nginx:1"
BAD_GATEWAY = "Error: initializing source: received unexpected HTTP status: 502 Bad Gateway"


@pytest.fixture(autouse=True)
def time_passes(monkeypatch):
    """Pauses pass at once; the clock moves by them."""
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds

    monkeypatch.setattr(pulling, "sleep", sleep)
    monkeypatch.setattr(pulling, "clock", lambda: now[0])
    return now


class Registry:
    """A host whose pulls fail with one text after the other, then work."""

    def __init__(self, *errors, takes=0.0, now=None):
        self.errors, self.calls, self.takes, self.now = list(errors), [], takes, now

    async def run(self, argv, **kw):
        self.calls.append(list(argv))
        if self.now is not None:
            self.now[0] += self.takes
        if argv[:2] != ["podman", "pull"]:
            return Result(argv, 0, "", "")
        if not self.errors:
            return Result(argv, 0, "abc", "")
        error = self.errors.pop(0)
        if error == "timed out":
            raise CommandError(argv, -1, error)
        return Result(argv, 125, "", error)


PLAN = [Command(["podman", "pull", "--quiet", IMAGE], "Download")]


@pytest.mark.parametrize(
    "said",
    [
        BAD_GATEWAY,
        "reading blob: StatusCode: 503, Service Unavailable",
        "Error: net/http: TLS handshake timeout",
        "Error: read tcp 10.0.0.2:1->1.2.3.4:443: read: connection reset by peer",
        "Error: unexpected EOF",
        "Error: toomanyrequests: You have reached your pull rate limit",
        "timed out",
    ],
)
async def test_a_passing_error_is_tried_again(said):
    host = Registry(said, said)
    with journal.collect() as told:
        await manager.execute(PLAN, host, None)
    assert len(host.calls) == 3
    assert "attempt 1 of 4" in told[0] and "seconds: 5" in told[0]
    assert "attempt 2 of 4" in told[1] and "seconds: 20" in told[1]
    assert "at attempt 3 of 4" in told[2]


@pytest.mark.parametrize(
    "said",
    [
        "Error: unauthorized: authentication required",
        "Error: requested access to the resource is denied (403)",
        "Error: manifest unknown",
        "Error: reading manifest: 404 Not Found",
        "Error: dial tcp: lookup registry.example: no such host",
        "Error: writing blob: Digest did not match, expected sha256:1, got sha256:2",
        "Error: something else",
    ],
)
async def test_a_real_error_fails_at_once(said):
    host = Registry(said)
    with journal.collect() as told, pytest.raises(RuntimeError, match="could not be downloaded"):
        await manager.execute(PLAN, host, None)
    assert len(host.calls) == 1 and told == []


async def test_four_attempts_then_the_registry_is_named_not_the_hosts_network(time_passes):
    host = Registry(*[BAD_GATEWAY] * 4)
    with journal.collect() as told, pytest.raises(RuntimeError) as failed:
        await manager.execute(PLAN, host, None)
    assert len(host.calls) == 4 and time_passes[0] == 85
    assert "Not trying again" in told[-1] and len(told) == 4
    said = str(failed.value)
    assert "fails right now" in said and "try again later" in said
    assert "502 Bad Gateway" in said and "Check that the host" not in said


async def test_no_attempt_starts_two_minutes_after_the_first_failure(time_passes):
    host = Registry(*["timed out"] * 4, takes=900, now=time_passes)
    with pytest.raises(RuntimeError):
        await manager.execute(PLAN, host, None)
    assert len(host.calls) == 2


def test_the_attempts_are_told_in_each_readers_language():
    with journal.collect() as told:
        journal.note(i18n.tr("{image} was downloaded at attempt {n} of {total}.",
                             image="x", n=2, total=4))  # fmt: skip
    kept = journal.stored(told)
    assert i18n.localize(kept, "de")[0]["text"] != i18n.localize(kept, "en")[0]["text"]


async def test_a_pull_that_never_returns_keeps_the_callers_command():
    argv = ["podman", "pull", "--quiet", IMAGE]

    async def once():
        raise TimeoutError

    result = await pulling.retried(IMAGE, argv, once)
    assert (result.argv, result.code) == (argv, 124)
