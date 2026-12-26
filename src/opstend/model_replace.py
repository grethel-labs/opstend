"""Replacing the model of a local engine, in one job without AI (docs/model-service.md,
"Replacing the model").

The job has fixed steps, each one action of the model service:

1. `model_service.prepare`: the engine downloads and checks the new model while the old
   one keeps answering (`POST /control/v1/models`). If a check fails, nothing has changed.
2. `model_service.switch` (approved by a person): the engine unloads the old model, then
   loads the new one (`POST /control/v1/active`). Never two models at once: there is no
   copy, and the generic change on a copy (`workloads/update_ops.py`) is not used.
3. `model_service.prove`: the standard battery, fixed code with fixed thresholds, against
   the new model through the client and key Zorec uses. If anything fails, the job goes
   back: the switch is undone (the new one unloaded, the old one loaded with its previous
   profile); Zorec never left the old one. The new files stay for inspection.
4. `model_service.keep`: Zorec uses the new model (explicit id), and the old model's files
   are deleted (`DELETE /control/v1/models/{from}`).

Switching only the profile (fast and long) is steps 2 to 4 with one model: nothing is
downloaded and nothing deleted.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from opstend import i18n, model_table
from opstend import model_service as ms
from opstend import model_sizing as sizing
from opstend.core.jobs import NOTE, StepFailed
from opstend.engine_control import ControlError, active_of, control_for, model_of
from opstend.i18n import tr
from opstend.workloads import first_start
from opstend.zorec.providers import Kind, OpenAICompatible, ProviderConfig, ProviderError, ToolSpec

if TYPE_CHECKING:
    from opstend.runtime import Runtime

ACTIVE = "model-service.active"  # store meta: engine id -> {id, profile, at}
BATTERY = "model-service.battery"  # store meta: the last battery, for the page and Zorec
# The standard battery's fixed thresholds (owner-approved design, 2026-12-19).
SPEED_SHARE = 0.8  # of the old model's remembered speed
SPEED_FLOOR = 20.0  # tokens a second, when no speed is remembered
FIRST_TOKEN_S = 3.0  # time to the first token of a short prompt
HOST_FREE_MB = 12 * 1024  # the host keeps at least this much memory available
LONG_TOKENS = 32768  # the long prompt, about
# The battery's prompts, in German on purpose (the owner's language): a data file.
PROMPTS: dict[str, Any] = json.loads((Path(__file__).parent / "model_battery.json").read_text())
FACT_WORD = str(PROMPTS["fact_word"])
LISTED_WAIT = 180.0  # seconds the gateway may take to offer the new model
POLL = 5.0


@dataclass
class Check:
    name: str  # what was checked, in English (rendered in the reader's language)
    ok: bool
    value: str = ""
    limit: str = ""


def _name(text: str) -> str:
    """A check's name as stored: its English template, rendered in each reader's language
    when it is read."""
    return str(getattr(text, "template", text))


def _job(p: dict[str, Any]) -> str | None:
    return p.get("job")


async def _say(rt: Runtime, p: dict[str, Any], text: Any) -> None:
    job = _job(p)
    if job:
        await rt.engine.progress(job, text)


def engine_entry(entry: dict[str, Any]) -> dict[str, Any]:
    """The entry as the engine takes it: the table's schema plus `profiles`, without
    OpsTend's own fields. The engine refuses a profile the model cannot run (more context
    than it has, a draft head it lacks), so the default ones are capped here. It knows the
    memory profiles its release's table names and refuses others: those stay here, for
    OpsTend's own estimate (`model_sizing.arch_of`)."""
    known = {m["memory_profile"] for m in model_table.published() if m.get("memory_profile")}
    out = {k: v for k, v in entry.items() if k not in ("origin", "checks")}
    if out.get("memory_profile") not in known:
        out.pop("memory_profile", None)
    return {**out, "profiles": model_table.profiles(entry)}


def _checks(doc: dict[str, Any], found: dict[str, Any] | None) -> dict[str, Any]:
    """The entry's checks after a download: the engine's new ones, and the record of its
    admission, which a later download does not repeat."""
    kept = doc.get("checks") or {}
    out = dict(found or kept)
    if "admission" in kept:
        out["admission"] = kept["admission"]
    return out


def _engine_model(m: dict[str, Any] | None) -> tuple[bool, str]:
    """(downloaded, why it failed or "")."""
    if not m:
        return False, ""
    download = m.get("download") or {}
    if download.get("state") == "failed":
        return False, str(download.get("error") or download.get("reason") or "failed")
    return bool(m.get("downloaded")), ""


# -- 1. prepare ----------------------------------------------------------------------


async def add(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Have the engine download and check an entry, then keep it in the live table.
    The entry is stored only once the engine's checks passed."""
    entry = model_table.check_entry(p["entry"])
    found = await _download(rt, p, entry)
    doc = rt.store.get(model_table.KIND, entry["id"])
    doc = (
        model_table.added(entry, p.get("by") or "", found.get("checks") or {})
        if doc is None
        else {**doc, "checks": _checks(doc, found.get("checks"))}
    )
    if p.get("admission"):  # a discovered candidate: what the engine had verified
        doc["checks"] = {**doc["checks"], "admission": p["admission"]}
    await rt.write({"op": "put", "kind": model_table.KIND, "id": doc["id"], "data": doc})
    return {"model": entry["id"], "downloaded": True}


async def prepare(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """The new model on the engine's disk, checked, and fitting the profile. The old one
    keeps answering."""
    entry = model_table.get(p["to"], rt.store)
    if entry is None:
        raise RuntimeError(tr("The model table has no model {model}.", model=p["to"]))
    found = await _download(rt, p, entry)
    fits = ((found.get("profiles") or {}).get(p["profile"]) or {}).get("fits")
    if fits is False:
        raise RuntimeError(
            tr(
                "{model} does not fit this engine's memory with the profile {profile}.",
                model=p["to"],
                profile=p["profile"],
            )
        )
    if found.get("checks"):
        doc = rt.store.get(model_table.KIND, entry["id"])
        if doc is not None:
            await rt.write(
                {
                    "op": "put",
                    "kind": model_table.KIND,
                    "id": doc["id"],
                    "data": {**doc, "checks": _checks(doc, found["checks"])},
                }
            )
    return {"model": entry["id"], "downloaded": True}


async def _download(rt: Runtime, p: dict[str, Any], entry: dict[str, Any]) -> dict[str, Any]:
    control = control_for(rt, p["workload"])
    listed = await control.models()
    found = model_of(listed, entry["id"])
    if _engine_model(found)[0] and not p.get("refresh"):
        return found or {}
    said = await control.add(engine_entry(entry))
    if said.get("state") == "updated":  # the same files with other options
        found = model_of(await control.models(), entry["id"])
        if _engine_model(found)[0]:
            told = tr("{model} takes its new options at the next load.", model=entry["id"])
            await _say(rt, p, told)
            return found or {}
        # It only knew the entry, not the files: the same entry again fetches them.
        await control.add(engine_entry(entry))
    size = sizing.files_bytes(entry)
    patience = first_start.patience(size)
    started = moved = time.monotonic()
    last = -1
    while True:
        await asyncio.sleep(POLL if ms.transport is None else 0)
        listed = await control.models()
        found = model_of(listed, entry["id"])
        done, failed = _engine_model(found)
        refused = (listed.get("refused") or {}).get(entry["id"])
        if failed or refused:
            reason = failed or str((refused or {}).get("error") or refused)
            raise RuntimeError(
                tr(
                    "The engine did not take {model}: {reason}",
                    model=entry["id"],
                    reason=reason[:300],
                )
            )
        if done:
            await _say(rt, p, tr("{model} is downloaded and checked.", model=entry["id"]))
            return found or {}
        have = int(((found or {}).get("download") or {}).get("bytes") or 0)
        now = time.monotonic()
        if have != last:
            last, moved = have, now
            await _say(
                rt,
                p,
                tr(
                    "Downloading {model}: {done} of {total} GB",
                    model=entry["id"],
                    done=f"{have / 1e9:.1f}",
                    total=f"{size / 1e9:.1f}",
                ),
            )
        if now - moved > first_start.STALL or now - started > patience:
            raise RuntimeError(tr("The download of {model} stopped moving.", model=entry["id"]))


# -- 2. switch -----------------------------------------------------------------------


async def switch(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Unload the old model, load the new one. If the new one does not load, the old one
    is loaded again before the step fails."""
    control = control_for(rt, p["workload"])
    await _say(
        rt,
        p,
        tr(
            "The AI pauses now: {old} is unloaded, then {new} is loaded.",
            old=p["from"],
            new=p["to"],
        ),
    )
    try:
        said = await control.activate(p["to"], p["profile"])
    except ControlError as exc:
        # The engine refuses before it unloads anything (400, 404, 409, 422 "fit"), or
        # loads the previous model again itself (502, `restored`). Only when it says it
        # could not, or did not answer, is the old model loaded from here.
        if exc.status in (400, 404, 409, 422) or (
            exc.status == 502 and exc.body.get("restored") is True
        ):
            raise RuntimeError(
                tr(
                    "{new} did not load, so {old} runs as before: {reason}",
                    new=p["to"],
                    old=p["from"],
                    reason=i18n.said(exc),
                )
            ) from None
        try:
            await control.activate(p["from"], p["previous_profile"])
        except ControlError as again:
            raise RuntimeError(
                tr(
                    "{new} did not load ({reason}), and {old} did not load again either: {again}",
                    new=p["to"],
                    reason=i18n.said(exc),
                    old=p["from"],
                    again=i18n.said(again),
                )
            ) from None
        raise RuntimeError(
            tr(
                "{new} did not load, so {old} runs again: {reason}",
                new=p["to"],
                old=p["from"],
                reason=i18n.said(exc),
            )
        ) from None
    await _remember_active(rt, p["workload"], p["to"], p["profile"])
    return {
        "from": p["from"],
        "previous_profile": p["previous_profile"],
        "loaded_s": said.get("loaded_s"),
    }


async def switch_back(rt: Runtime, p: dict[str, Any]) -> None:
    control = control_for(rt, p["workload"])
    await control.activate(p["from"], p["previous_profile"])
    await _remember_active(rt, p["workload"], p["from"], p["previous_profile"])


async def _remember_active(rt: Runtime, workload: str, model_id: str, profile: str) -> None:
    now = json.loads(rt.store.meta(ACTIVE) or "{}") or {}
    now[workload] = {"id": model_id, "profile": profile, "at": time.time()}
    await rt.write({"op": "meta", "key": ACTIVE, "value": json.dumps(now, sort_keys=True)})


def active(rt: Runtime, workload: str) -> tuple[str, str]:
    """(model, profile) an engine runs as OpsTend last switched it; else its setting."""
    said = (json.loads(rt.store.meta(ACTIVE) or "{}") or {}).get(workload) or {}
    if said.get("id"):
        return str(said["id"]), str(said.get("profile") or "")
    doc = rt.store.get("workload", workload) or {}
    return str((doc.get("settings") or {}).get(ms.MODEL_SETTING) or ""), ""


# -- 3. prove ------------------------------------------------------------------------


def zorec_name(rt: Runtime, workload: str, model_id: str) -> str:
    """The name Zorec asks for the model by: `local:<id>` through the gateway."""
    managed = ms.load(rt)
    if managed is not None and managed.workload != workload and managed.model.startswith("local:"):
        return f"local:{model_id}"
    return model_id


def _client(rt: Runtime, workload: str, model_id: str) -> OpenAICompatible:
    """The client and key Zorec uses, asking for this model; the engine itself when Zorec
    does not use the model service."""
    managed = ms.load(rt)
    cfg = rt.ai.provider(managed.provider) if managed else None
    if cfg is not None and managed is not None:
        key = rt.vault.reveal(cfg.secret_id) if cfg.secret_id else None
        wanted = zorec_name(rt, workload, model_id)
        return OpenAICompatible(
            cfg.model_copy(update={"model": wanted, "timeout_s": 900}), key, ms.transport
        )
    from opstend.workloads import engines
    from opstend.workloads.models import Workload

    w = Workload.model_validate(rt.store.get("workload", workload) or {})
    address, port, _ = engines.listens(rt, w)
    ca = str((engines.known(rt).get(workload) or {}).get("ca_pem") or "") or None
    cfg = ProviderConfig(
        id="battery",
        label="battery",
        kind=Kind.OPENAI,
        url=f"https://{address}:{port}/v1",
        model=model_id,
        ca_pem=ca,
        timeout_s=900,
    )
    return OpenAICompatible(cfg, ms.workload_key(rt, workload), ms.transport)


def host_free_mb(rt: Runtime, workload: str) -> int | None:
    doc = rt.store.get("workload", workload) or {}
    host = rt.store.get("host", doc.get("host_id") or "") or {}
    total = (host.get("capacity") or {}).get("memory_mb")
    used = (host.get("usage") or {}).get("memory_mb")
    return (
        int(total - used)
        if isinstance(total, (int, float)) and isinstance(used, (int, float))
        else None
    )


def remembered_speed(rt: Runtime, workload: str, model_id: str) -> float | None:
    said = json.loads(rt.store.meta(ms.SPEED) or "null") or {}
    if said.get("model") in (model_id, f"local:{model_id}") and isinstance(
        said.get("tokens_per_s"), (int, float)
    ):
        return float(said["tokens_per_s"])
    return None


def long_prompt() -> str:
    """About `LONG_TOKENS` tokens of plain lines with one fact in the middle."""
    lines = [str(PROMPTS["line"]).format(n=n) for n in range(1, 2001)]
    lines.insert(len(lines) // 2, str(PROMPTS["fact"]))
    return "\n".join(lines)


def _json(text: str) -> Any:
    body = text.strip()
    if body.startswith("```"):
        body = body.split("\n", 1)[1] if "\n" in body else ""
        body = body.rsplit("```", 1)[0]
    return json.loads(body)


async def _first_token_s(client: OpenAICompatible) -> float:
    body = {
        "model": client.model,
        "stream": True,
        "max_tokens": 8,
        "messages": [{"role": "user", "content": PROMPTS["first_token"]}],
    }
    start = time.monotonic()
    async with client.client.stream(
        "POST", f"{client.url}/chat/completions", json=body, headers=client.headers
    ) as r:
        if r.status_code != 200:
            raise ProviderError(f"the model returned {r.status_code}")
        async for line in r.aiter_lines():
            if not line.startswith("data:") or line.strip() == "data: [DONE]":
                continue
            try:
                delta = (json.loads(line[5:])["choices"] or [{}])[0].get("delta") or {}
            except (ValueError, KeyError, IndexError):
                continue
            if delta.get("content") or delta.get("reasoning_content"):
                return time.monotonic() - start
    raise ProviderError("the stream ended without a token")


async def battery(rt: Runtime, workload: str, to: str, old: str) -> list[Check]:
    """The standard battery against `to`. Every check runs; none decides by a model."""
    from opstend.ai_tools.catalog import BY_NAME

    client = _client(rt, workload, to)
    checks: list[Check] = []
    lowest: list[int | None] = [host_free_mb(rt, workload)]

    async def run(name: str, probe: Any, limit: str = "") -> None:
        try:
            ok, value = await probe()
        except (ProviderError, ValueError, KeyError, TypeError) as exc:
            ok, value = False, str(exc)[:200]
        checks.append(Check(name, bool(ok), str(value)[:200], limit))
        lowest.append(host_free_mb(rt, workload))

    async def listed() -> tuple[bool, str]:
        waited = 0.0
        while True:
            names = await client.models()
            if client.model in names or waited >= LISTED_WAIT:
                return client.model in names, ", ".join(names)[:200]
            await asyncio.sleep(POLL if ms.transport is None else 0)
            waited += POLL

    async def german() -> tuple[bool, str]:
        reply = await client.complete(
            PROMPTS["question_system"],
            [
                {
                    "role": "user",
                    "content": PROMPTS["question"],
                }
            ],
            32,
        )
        return str(PROMPTS["answer"]) in reply.text, reply.text.strip()

    async def tool() -> tuple[bool, str]:
        spec = BY_NAME["get_system"]
        reply = await client.chat(
            PROMPTS["tool_system"],
            [{"role": "user", "content": PROMPTS["tool"]}],
            [ToolSpec(spec.name, spec.description, spec.input_schema())],
            256,
        )
        call = next(iter(reply.tool_calls), None)
        ok = (
            call is not None
            and call.name == spec.name
            and not call.broken
            and isinstance(call.arguments.get("id"), str)
            and bool(call.arguments["id"])
        )
        return ok, json.dumps(
            {"name": call.name, "arguments": call.arguments}
        ) if call else reply.text.strip()

    async def as_json() -> tuple[bool, str]:
        reply = await client.complete(
            PROMPTS["json_system"],
            [
                {
                    "role": "user",
                    "content": PROMPTS["json"],
                }
            ],
            128,
        )
        found = _json(reply.text)
        keys = PROMPTS["json_keys"]
        return isinstance(found, dict) and all(k in found for k in keys), reply.text.strip()

    async def long() -> tuple[bool, str]:
        reply = await client.complete(
            PROMPTS["long_system"],
            [
                {
                    "role": "user",
                    "content": long_prompt() + "\n\n" + PROMPTS["long_question"],
                }
            ],
            64,
        )
        return FACT_WORD in reply.text, f"{reply.tokens_in or '?'} tokens in: {reply.text.strip()}"

    speed: list[float] = []

    async def writes() -> tuple[bool, str]:
        reply = await client.complete(
            PROMPTS["story_system"],
            [
                {
                    "role": "user",
                    "content": PROMPTS["story"],
                }
            ],
            256,
        )
        rate = reply.tokens_per_s or 0.0
        speed.append(rate)
        return rate >= need, f"{rate:.1f}"

    async def first() -> tuple[bool, str]:
        seconds = await _first_token_s(client)
        return seconds < FIRST_TOKEN_S, f"{seconds:.2f}"

    before = remembered_speed(rt, workload, old)
    need = round(before * SPEED_SHARE, 1) if before else SPEED_FLOOR
    await run(_name(tr("The engine offers the model")), listed, to)
    await run(_name(tr("A short German question with a known answer")), german, "7")
    await run(_name(tr("A well-formed tool call")), tool, "get_system")
    await run(_name(tr("A reply in JSON that parses")), as_json)
    await run(
        _name(tr("A long prompt with one fact in the middle")), long, f"~{LONG_TOKENS} tokens"
    )
    await run(_name(tr("Writing speed in tokens a second")), writes, f">= {need}")
    await run(_name(tr("Seconds to the first token")), first, f"< {FIRST_TOKEN_S}")
    seen = [x for x in lowest if x is not None]
    if len(seen) < len(lowest):
        checks.append(
            Check(
                _name(tr("Memory the host keeps available, in MB")),
                False,
                "unknown",
                f"> {HOST_FREE_MB}",
            )
        )
    else:
        checks.append(
            Check(
                _name(tr("Memory the host keeps available, in MB")),
                min(seen) > HOST_FREE_MB,
                str(min(seen)),
                f"> {HOST_FREE_MB}",
            )
        )
    if speed and speed[0]:
        await rt.write(
            {
                "op": "meta",
                "key": BATTERY + ".speed",
                "value": json.dumps(
                    {"model": client.model, "tokens_per_s": speed[0], "at": time.time()}
                ),
            }
        )
    return checks


async def prove(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    checks = await battery(rt, p["workload"], p["to"], p["from"])
    record = {
        "workload": p["workload"],
        "model": p["to"],
        "profile": p.get("profile"),
        "at": time.time(),
        "checks": [asdict(c) for c in checks],
        "ok": all(c.ok for c in checks),
    }
    await rt.write({"op": "meta", "key": BATTERY, "value": json.dumps(record)})
    failed = [c for c in checks if not c.ok]
    if failed:
        raise StepFailed(
            tr(
                "{model} did not pass the standard battery: {checks}",
                model=p["to"],
                checks=i18n.joined(
                    [tr("{name} ({value})", name=tr(c.name), value=c.value) for c in failed], "; "
                ),
            ),
            {"checks": record["checks"]},
        )
    return {"checks": record["checks"]}


# -- 4. keep -------------------------------------------------------------------------


async def keep(rt: Runtime, p: dict[str, Any]) -> dict[str, Any]:
    """Zorec uses the new model; the engine's setting names it; the old files go."""
    to, old, workload = p["to"], p["from"], p["workload"]
    entry = model_table.get(to, rt.store) or {}
    context = model_table.profile(entry, p["profile"])["context"] if entry else None
    managed = ms.load(rt)
    if managed is not None and managed.model in (old, f"local:{old}", to, f"local:{to}"):
        name = zorec_name(rt, workload, to)
        ai = rt.ai.model_copy(deep=True)
        for cfg in ai.providers:
            if cfg.id == managed.provider:
                cfg.model = name
                if context:
                    cfg.context_tokens = min(context, 2_000_000)
                    cfg.max_reply_tokens = sizing.reply_budget(context)
        await rt.save_ai(ai)
        await ms.save(rt, managed.model_copy(update={"model": name}))
        rt.publish({"type": "zorec.settings"})
    doc = rt.store.get("workload", workload)
    if doc is not None:
        settings = {**(doc.get("settings") or {}), ms.MODEL_SETTING: to}
        if context:
            settings[ms.CONTEXT_SETTING] = context
        await rt.write(
            {"op": "put", "kind": "workload", "id": workload, "data": {**doc, "settings": settings}}
        )
    said = json.loads(rt.store.meta(BATTERY + ".speed") or "null")
    if said:
        await rt.write({"op": "meta", "key": ms.SPEED, "value": json.dumps(said)})
    if old == to:
        return {"model": to, "profile": p["profile"]}
    try:
        await control_for(rt, workload).delete(old)
    except ControlError as exc:
        return {
            "model": to,
            NOTE: tr(
                "{new} runs; the files of {old} could not be deleted: {reason}",
                new=to,
                old=old,
                reason=i18n.said(exc),
            ),
        }
    return {"model": to, "deleted": old}


async def verify_keep(rt: Runtime, p: dict[str, Any]) -> bool:
    listed = await control_for(rt, p["workload"]).models()
    return active_of(listed)[0] == p["to"]


async def action(rt: Runtime, name: str, p: dict[str, Any]) -> Any:
    """The steps of this module, their readback and their way back."""
    steps = {
        "model_service.add": add,
        "model_service.prepare": prepare,
        "model_service.switch": switch,
        "model_service.prove": prove,
        "model_service.keep": keep,
    }
    if name in steps:
        return await steps[name](rt, p)
    if name == "verify:model_service.switch":
        return active_of(await control_for(rt, p["workload"]).models())[0] == p["to"]
    if name == "verify:model_service.keep":
        return await verify_keep(rt, p)
    if name.startswith("verify:"):
        return True
    if name == "undo:model_service.switch":
        await switch_back(rt, p)
        return {}
    if name == "undo:model_service.prepare":
        return {}  # the new files stay for inspection (design: kept until a person deletes them)
    raise RuntimeError(f"unknown action {name}")


STEPS = frozenset(
    {
        "model_service.add",
        "model_service.prepare",
        "model_service.switch",
        "model_service.prove",
        "model_service.keep",
    }
)
REVERSIBLE = frozenset({"model_service.prepare", "model_service.switch"})
