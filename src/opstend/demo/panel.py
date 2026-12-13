"""The panel of the demo's push service (ntfy), and what its commands answer in the demo.

On real systems these commands run in the service's container and print the envelope of
panel v1 (docs/reference/panels.md). In the demo this module answers in their place, with
the same envelope, so the web app and the API follow the same path. What the actions
change is kept in the demo's store.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from opstend.core.store import Store

STATE = "demo.panel.push"  # store meta: the topics the demo's push service has

ACTIONS: list[dict[str, Any]] = [
    {"id": "status", "label": "State", "service": "ntfy", "command": ["ntfy-panel", "status"],
     "read": True},
    {"id": "topics", "label": "Topics", "service": "ntfy", "command": ["ntfy-panel", "topics"],
     "read": True},
    {"id": "topic-close", "label": "Close a topic", "service": "ntfy",
     "command": ["ntfy-panel", "topic-close"], "preview": True,
     "input": {"type": "object", "properties": {"topic": {"type": "string", "title": "Topic"}},
               "required": ["topic"]}},
    {"id": "topic-add", "label": "Add a topic", "service": "ntfy",
     "command": ["ntfy-panel", "topic-add"], "preview": True, "secret": ["token"],
     "input": {"type": "object", "required": ["topic"], "properties": {
         "topic": {"type": "string", "title": "Topic", "pattern": "^[a-z0-9][a-z0-9-]{0,31}$"},
         "closed": {"type": "boolean", "title": "Only with a token", "default": True}}}},
    {"id": "settings-get", "label": "Settings", "service": "ntfy",
     "command": ["ntfy-panel", "settings-get"], "read": True},
    {"id": "settings-set", "label": "Change the settings", "service": "ntfy",
     "command": ["ntfy-panel", "settings-set"], "role": "admin",
     "input": {"type": "object", "properties": {
         "attachment_limit_mb": {"type": "integer", "title": "Largest attachment (MB)",
                                 "minimum": 1, "maximum": 100},
         "visitor_limit": {"type": "integer", "title": "Messages per visitor and hour",
                           "minimum": 1, "maximum": 10000},
         "cache": {"type": "string", "title": "Keep messages", "enum": ["12h", "1d", "7d"]}}}},
]  # fmt: skip

PANEL: dict[str, Any] = {
    # Its translations, as a service ships them (data, not code).
    "texts": json.loads(Path(__file__).with_name("panel-texts.json").read_text()),
    "pages": [
        {"id": "topics", "title": "Topics", "sections": [
            {"type": "facts", "title": "State", "source": "status", "items": [
                {"key": "ok", "label": "Answers", "format": "bool"},
                {"key": "since", "label": "Running since", "format": "datetime"},
                {"key": "messages_today", "label": "Messages today", "format": "number"},
                {"key": "cache_bytes", "label": "Message cache", "format": "bytes"}]},
            {"type": "table", "title": "Topics", "source": "topics", "key": "topic", "columns": [
                {"key": "topic", "label": "Topic"},
                {"key": "subscribers", "label": "Subscribers", "format": "number"},
                {"key": "closed", "label": "Closed", "format": "bool"},
                {"key": "last", "label": "Last message", "format": "datetime"}],
             "row_actions": [{"action": "topic-close", "label": "Close", "args": {"topic": "topic"}}]},
            {"type": "actions", "actions": [{"action": "topic-add", "label": "Add a topic"}]}]},
        {"id": "settings", "title": "Settings", "sections": [
            {"type": "form", "title": "Settings", "source": "settings-get", "submit": "settings-set"},
            {"type": "link", "label": "Open ntfy", "service": "ntfy", "port": 80}]},
    ],
}  # fmt: skip


def _topics(store: Store) -> list[dict[str, Any]]:
    kept = store.meta(STATE)
    if kept:
        return list(json.loads(kept))
    now = datetime.now(UTC)
    return [
        {"topic": "alerts", "subscribers": 3, "closed": True,
         "last": (now - timedelta(minutes=12)).isoformat()},
        {"topic": "backups", "subscribers": 2, "closed": True,
         "last": (now - timedelta(hours=9)).isoformat()},
        {"topic": "garden", "subscribers": 1, "closed": False,
         "last": (now - timedelta(days=2)).isoformat()},
    ]  # fmt: skip


def answer(store: Store, action: str, given: dict[str, Any], preview: bool) -> str:
    """What the command `action` prints, as the service's would."""
    topics = _topics(store)
    names = {t["topic"]: t for t in topics}

    def said(**doc: Any) -> str:
        return json.dumps({"format": 1, **doc})

    if action == "status":
        since = (datetime.now(UTC) - timedelta(days=6, hours=4)).isoformat()
        return said(data={"ok": True, "since": since, "messages_today": 48,
                          "cache_bytes": 52_428_800})  # fmt: skip
    if action == "topics":
        return said(data=topics)
    if action == "settings-get":
        return said(data={"attachment_limit_mb": 15, "visitor_limit": 60, "cache": "12h"})
    if action == "topic-close":
        topic = names.get(given.get("topic", ""))
        if topic is None:
            return said(error=f"There is no topic {given.get('topic')}.")
        if preview:
            return said(effect=f"Only clients with a token can read {topic['topic']} afterwards.")
        topic["closed"] = True
    elif action == "topic-add":
        if given["topic"] in names:
            return said(error=f"The topic {given['topic']} exists already.")
        if preview:
            return said(effect=f"Add the topic {given['topic']}.")
        topics.append({"topic": given["topic"], "subscribers": 0,
                       "closed": given.get("closed", True), "last": None})  # fmt: skip
        store.set_meta(STATE, json.dumps(topics))
        return said(data={"topic": given["topic"], "token": "tk_" + secrets.token_hex(12)})
    elif action == "settings-set":
        if preview:
            return said(effect="Change the settings.")
        return said(data={"changed": sorted(given)})
    else:
        return "command not found"
    store.set_meta(STATE, json.dumps(topics))
    return said(data={"topic": given["topic"]})
