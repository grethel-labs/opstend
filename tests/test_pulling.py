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


# What Podman 5.7.0 really said (`pull --retry 0` against a stand-in registry), digests
# shortened.
_FROM = "Error: unable to copy from source docker://localhost:5998/lab/x:1: "
_OPEN = _FROM + "initializing source docker://localhost:5998/lab/x:1: "
_MANIFEST = _OPEN + "reading manifest 1 in localhost:5998/lab/x: "
_BLOB = _FROM + 'writing blob: storing blob to file "/var/tmp/storage1/1": happened during read: '


@pytest.mark.parametrize(
    "said",
    [
        _OPEN + 'Get "http://localhost:5998/v2/lab/x/manifests/1": EOF',
        _MANIFEST + 'StatusCode: 429, ""',
        _MANIFEST + "received unexpected HTTP status: 500 Internal Server Error",
        _MANIFEST + "received unexpected HTTP status: 503 Service Unavailable",
        _MANIFEST + "received unexpected HTTP status: 504 Gateway Timeout",
        _BLOB + "unexpected EOF (after reconnecting, server did not process a Range: header, "
        "status 200)",
        _OPEN + 'pinging container registry localhost:5997: Get "http://localhost:5997/v2/": '
        "dial tcp [::1]:5997: connect: connection refused",
    ],
)
def test_podmans_own_words_for_a_passing_failure(said):
    assert pulling.passing(said)
    assert pulling.passing(said + "\n")


@pytest.mark.parametrize(
    "said",
    [
        _BLOB + "Digest did not match, expected sha256:aa, got sha256:bb",
        _MANIFEST + "authentication required",
        _MANIFEST + 'StatusCode: 403, ""',
        _MANIFEST + 'StatusCode: 404, ""',
        _OPEN + 'pinging container registry nowhere.invalid: Get "https://nowhere.invalid/v2/": '
        "dial tcp: lookup nowhere.invalid on 127.0.0.53:53: no such host",
        # EOF counts only where it ends the message as what went wrong.
        "Error: reading config: EOF marker missing in /etc/containers/registries.conf",
        "Error: parsing reference docker.io/library/EOF",
    ],
)
def test_podmans_own_words_for_a_real_answer(said):
    assert not pulling.passing(said)


async def test_a_long_reason_is_shortened_at_a_word_and_says_so():
    said = _MANIFEST + "received unexpected HTTP status: 502 Bad Gateway " + "again " * 20
    host = Registry(said)
    with journal.collect() as told:
        await manager.execute(PLAN, host, None)
    reason = told[0].split("): ", 1)[1].split(". Trying", 1)[0]
    assert reason.startswith("…") and len(reason) <= 301
    assert said.strip().endswith(reason[1:])
    assert said.strip()[-len(reason) :][0] == " "  # cut between two words


DIGEST = "docker.io/library/nginx@sha256:" + "a" * 64


class Store:
    """A host with the images `there`, whose registry is gone."""

    def __init__(self, *there):
        self.there, self.pulled = set(there), []

    async def run(self, argv, **kw):
        if argv[:3] == ["podman", "image", "exists"]:
            return Result(argv, 0 if argv[3] in self.there else 1, "", "")
        if argv[:2] == ["podman", "pull"]:
            self.pulled.append(argv[-1])
        return Result(argv, 0, "", "")


async def test_an_image_that_is_there_by_its_digest_is_not_asked_for_again():
    host = Store(DIGEST)
    await manager.execute([Command(["podman", "pull", "--quiet", DIGEST], "Download")], host, None)
    assert host.pulled == []


@pytest.mark.parametrize(("there", "image"), [((), DIGEST), ((IMAGE,), IMAGE)])
async def test_a_missing_digest_and_every_tag_are_downloaded(there, image):
    host = Store(*there)
    await manager.execute([Command(["podman", "pull", "--quiet", image], "Download")], host, None)
    assert host.pulled == [image]
