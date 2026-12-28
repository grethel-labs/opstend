"""The Internxt WebDAV adapter: it starts with a read-only root, and a rejected sign-in is
not repeated by itself (an account that keeps failing gets locked).

The guard is the file the adapter mounts; it is run here with Node, around a stand-in for
`internxt login-legacy`. `Atomics.wait`, with which it waits, is recorded instead."""

from __future__ import annotations

import json
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from opstend.workloads.catalog import load_builtin

# The guard reads what `internxt login-legacy` of exactly this image prints and does. For a
# new image, try it again with that image (rejected, unreachable, signed in), then change this.
TRIED_WITH = "sha256:589352e12c2de4def62c25e4394041001a5fb8e7c7b66bbcaa11bc66bce4f7c1"

SECRETS = {"INXT_USER": "someone@example.invalid", "INXT_PASSWORD": "pw-4f9a-secret",
           "INXT_OTPTOKEN": "OTPSECRET234567"}  # fmt: skip

# Answers as FAKE says: asks a local server (for the status), prints, ends.
LOGIN = """
const http = require('http'), fake = JSON.parse(process.env.FAKE);
require('fs').appendFileSync(process.env.TRIED, JSON.stringify(process.argv.slice(2)));
const end = () => { if (fake.text) console.log(fake.text); process.exitCode = fake.code; };
if (!fake.status) end(); else {
  const s = http.createServer((q, r) => { r.writeHead(fake.status, fake.headers || {}); r.end(); });
  s.listen(0, () => http.get({port: s.address().port}, (r) => { r.resume(); r.on('end', () => { s.close(); end(); }); }));
}
"""

# Records the waits; the third one ends the process, as a stop of the container would.
CLOCK = """
let n = 0;
Atomics.wait = (a, i, v, ms) => {
  require('fs').appendFileSync(process.env.WAITED, ms + '\\n');
  if (++n >= 3) process.kill(process.pid, 'SIGKILL');
};
"""


def adapter():
    return load_builtin()["internxt-webdav"]


class Container:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        (tmp / ".internxt-cli").mkdir()
        [guard] = adapter().files
        # The container's log, as PID 1 has it.
        self.log = tmp / "container.log"
        assert "/proc/1/fd/1" in guard.content
        (tmp / "guard.js").write_text(guard.content.replace("/proc/1/fd/1", str(self.log)))
        (tmp / "login.js").write_text(LOGIN)
        (tmp / "clock.js").write_text(CLOCK)
        self.state = tmp / ".internxt-cli" / "opstend-signin.json"

    def sign_in(self, *, relogin=False, command="login-legacy", env=None, **fake):
        """One run of the command; what it printed, how often it tried, what it waited."""
        for name in ("tried", "waited", "container.log"):
            (self.tmp / name).unlink(missing_ok=True)
        argv = ["node", "-r", "./clock.js", "-r", "./guard.js", "./login.js", command]
        argv += ["--json"] if relogin else []
        done = subprocess.run(
            argv,
            cwd=self.tmp,
            capture_output=True,
            text=True,
            timeout=60,
            env={"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(self.tmp),
                 "TRIED": str(self.tmp / "tried"), "WAITED": str(self.tmp / "waited"),
                 "FAKE": json.dumps({"code": 1, **fake}), **SECRETS, **(env or {})},
        )  # fmt: skip
        self.tried = (self.tmp / "tried").exists()
        waited = self.tmp / "waited"
        self.waited = [float(x) for x in waited.read_text().split()] if waited.exists() else []
        self.output = done.stdout + done.stderr
        log = self.log.read_text() if self.log.exists() else ""
        printed = log if relogin else done.stdout
        self.said = "".join(x for x in printed.splitlines(True) if "[opstend]" in x)
        return done.returncode


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="Node is not installed")


def test_the_server_writes_only_where_it_may() -> None:
    env = {e.name: e.value for e in adapter().services[0].env if not e.secret}
    assert env["PM2_HOME"].startswith("/tmp/"), "the root is read-only, /root/.pm2 too"
    assert env["NODE_ENV"] == "production", "else pm2's log fills the small /tmp"
    assert env["NODE_OPTIONS"] == f"--require={adapter().files[0].path}"


def test_the_sign_in_guard_was_tried_with_this_image() -> None:
    assert adapter().services[0].image.endswith(TRIED_WITH)


@needs_node
@pytest.mark.parametrize("answer", [{"status": 401}, {"text": "Error: something new"}])
def test_a_rejected_sign_in_is_not_tried_again(tmp_path: Path, answer: dict) -> None:
    c = Container(tmp_path)
    c.sign_in(**answer)
    assert c.tried and c.waited, "it stays, so that the container is not started again"
    assert "Sign-in rejected" in c.said
    assert stat.S_IMODE(c.state.stat().st_mode) == 0o600
    assert not any(v in c.state.read_text() for v in SECRETS.values())
    c.sign_in(**answer)  # a restart, by a person, a reboot or OpsTend
    assert not c.tried and c.waited and "Sign-in rejected" in c.said
    c.sign_in(env={"INXT_PASSWORD": "another"}, code=0)
    assert c.tried and not c.state.exists()


@needs_node
def test_the_waiting_ends_when_somebody_asks_for_another_try(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(status=401)
    (tmp_path / "clock.js").write_text(
        "Atomics.wait = () => require('fs').rmSync(process.env.HOME + '/.internxt-cli/opstend-signin.json');"
    )
    assert c.sign_in() == 1 and not c.tried  # it ends; the next start signs in


@needs_node
@pytest.mark.parametrize(
    "answer",
    [
        {"text": "getaddrinfo EAI_AGAIN gateway.internxt.com"},
        {"text": "connect ETIMEDOUT 10.0.0.1:443"},
        {"status": 429},
        {"status": 503},
    ],
)
def test_what_passes_is_tried_again_ever_later(tmp_path: Path, answer: dict) -> None:
    c = Container(tmp_path)
    waits = []
    for _ in range(9):
        assert c.sign_in(**answer) == 1 and c.tried
        waits += c.waited
    assert [w / 60000 for w in waits] == [1, 2, 4, 8, 16, 32, 60, 60, 60]
    c.sign_in(code=0)
    assert not c.state.exists()


@needs_node
def test_a_server_that_says_how_long_to_wait_is_heard(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(status=429, headers={"Retry-After": "7200"})
    assert c.waited == [7200000]


@needs_node
def test_while_it_runs_only_a_clear_rejection_takes_the_server_away(tmp_path: Path) -> None:
    c = Container(tmp_path)
    called = tmp_path / "disabled"
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "internxt").write_text(f'#!/bin/sh\necho "$@" >> {called}\n')
    (bin_ / "internxt").chmod(0o755)
    path = {"PATH": f"{bin_}:/usr/bin:/bin:/usr/local/bin"}
    c.sign_in(relogin=True, env=path, text="Error: something new")
    assert not called.exists() and c.waited == [60000]
    assert "[opstend]" not in c.output, "the image reads this output as JSON"
    assert "Next try" in c.said, "and still the container's log says it"
    c.sign_in(relogin=True, env=path, text="getaddrinfo EAI_AGAIN gateway.internxt.com")
    assert not called.exists() and c.waited
    c.sign_in(relogin=True, env=path, status=401)
    assert called.read_text() == "webdav disable\n" and "Sign-in rejected" in c.said


@needs_node
def test_nothing_of_the_credentials_gets_into_its_lines(tmp_path: Path) -> None:
    c = Container(tmp_path)
    echoed = "Error: internxt login-legacy -x -e={INXT_USER} -p={INXT_PASSWORD} -t={INXT_OTPTOKEN}"
    c.sign_in(text=echoed.format(**SECRETS))
    assert "Sign-in rejected" in c.said
    c_said = c.said.lower()
    c.sign_in()
    for value in SECRETS.values():
        assert value.lower() not in c_said + c.said.lower()


@needs_node
def test_it_does_nothing_in_other_commands(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(status=401)
    assert c.sign_in(command="webdav", code=0, text="ok") == 0
    assert c.tried and not c.waited and not c.said


@needs_node
def test_a_password_cut_by_the_length_limit_does_not_stay_in_part(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(text="Error: " + "x" * 289 + SECRETS["INXT_PASSWORD"] + " and more")
    assert "Sign-in rejected" in c.said
    assert "pw-" not in c.said and "pw-" not in c.state.read_text()


@needs_node
def test_what_the_command_itself_prints_is_blacked_out_too(tmp_path: Path) -> None:
    c = Container(tmp_path)
    echoed = (
        "Error: Unexpected argument {INXT_PASSWORD}\n  at run -e={INXT_USER} -t={INXT_OTPTOKEN}"
    )
    c.sign_in(text=echoed.format(**SECRETS))
    for value in SECRETS.values():
        assert value.lower() not in c.output.lower()
    c.sign_in(
        env={"INXT_PASSWORD": "two words-here"}, text="Error: Unexpected argument: words-here"
    )
    assert "words-here" not in c.output


@needs_node
def test_a_password_with_spaces_reaches_the_command_whole(tmp_path: Path) -> None:
    # The image's script passes it unquoted, so the command gets it in pieces.
    c = Container(tmp_path)
    password = "alpha --bravo *"
    c.sign_in(relogin=True, env={"INXT_PASSWORD": password, "INXT_OTPTOKEN": ""}, code=0)
    assert json.loads((tmp_path / "tried").read_text()) == [
        "login-legacy", "-x", f"-e={SECRETS['INXT_USER']}", f"-p={password}", "--json"
    ]  # fmt: skip


@needs_node
def test_the_reason_is_the_line_that_says_what_happened(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(text=" \u203a   Error: Unexpected argument: x\nHELPER FLAGS\n  and will throw errors")
    assert "Unexpected argument" in c.said and "will throw" not in c.said


@needs_node
@pytest.mark.parametrize(
    "password",
    ['a "quoted" \'one\'', "pa$word $(id) `id`", "star * and ? [a-z]", "back\\slash\\n",
     "-leading minus", "\u00dcmlaut p\u00e4ssw\u00f6rd", "tab\there"],
)  # fmt: skip
def test_any_password_arrives_as_it_is_from_the_images_script(
    tmp_path: Path, password: str
) -> None:
    """The image's script, as far as it matters: it expands its arguments unquoted."""
    Container(tmp_path)
    script = (
        'A="-x -e=$INXT_USER -p=$INXT_PASSWORD"; exec node -r ./guard.js ./login.js login-legacy $A'
    )
    env = {"PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(tmp_path), **SECRETS,
           "TRIED": str(tmp_path / "tried"), "FAKE": json.dumps({"code": 0}),
           "INXT_PASSWORD": password, "INXT_OTPTOKEN": ""}  # fmt: skip
    subprocess.run(["/bin/sh", "-ec", script], cwd=tmp_path, env=env, check=True, timeout=60)
    assert json.loads((tmp_path / "tried").read_text()) == [
        "login-legacy", "-x", f"-e={SECRETS['INXT_USER']}", f"-p={password}"
    ]  # fmt: skip


@needs_node
def test_after_a_day_a_rejected_sign_in_is_tried_once_more(tmp_path: Path) -> None:
    c = Container(tmp_path)
    c.sign_in(status=401)
    state = json.loads(c.state.read_text())
    c.sign_in(status=401)
    assert not c.tried and json.loads(c.state.read_text()) == state, "a restart starts no new day"
    c.state.write_text(json.dumps({**state, "at": state["at"] - 86_400_000}))
    assert c.sign_in() == 1 and not c.tried and not c.state.exists()  # ends; the next start tries
    c.sign_in(status=401)
    assert c.tried
