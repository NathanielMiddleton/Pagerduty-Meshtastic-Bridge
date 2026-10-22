"""Turn a PagerDuty V3 webhook event into a compact, radio-friendly text message.

LoRa airtime is precious and the Meshtastic text payload is capped at 237 bytes
(less after encryption/overhead), so everything is truncated to `max_bytes`.
Output is plain ASCII by default because many device screens cannot render emoji.
"""
from __future__ import annotations

import re
from typing import Any

TAGS = {
    "incident.triggered": "TRIG",
    "incident.acknowledged": "ACKD",
    "incident.unacknowledged": "UNACK",
    "incident.resolved": "RES",
    "incident.escalated": "ESC",
    "incident.reassigned": "REASSIGN",
    "incident.reopened": "REOPEN",
    "incident.priority_updated": "PRIO",
}

_WS = re.compile(r"\s+")


def _clean(s: Any, limit: int) -> str:
    s = _WS.sub(" ", str(s or "")).strip()
    return s if len(s) <= limit else s[: limit - 1] + "~"


def _truncate_bytes(s: str, max_bytes: int) -> str:
    b = s.encode("utf-8")
    if len(b) <= max_bytes:
        return s
    cut = b[: max_bytes - 1].decode("utf-8", errors="ignore")
    return cut + "~"


def format_event(event: dict, max_bytes: int = 180, include_ack_hint: bool = True) -> str | None:
    """Return the text to send, or None if this event should be ignored."""
    etype = event.get("event_type", "")
    data = event.get("data") or {}
    if data.get("type") != "incident":
        return None

    tag = TAGS.get(etype)
    if tag is None:
        return None

    number = data.get("number")
    title = _clean(data.get("title"), 90)
    service = _clean((data.get("service") or {}).get("summary"), 28)
    urgency = (data.get("urgency") or "").upper()[:4]
    priority = _clean((data.get("priority") or {}).get("summary"), 6)
    assignees = [a.get("summary", "") for a in data.get("assignees") or [] if a.get("summary")]
    who = _clean(assignees[0].split(" ")[0] if assignees else "", 12)

    head = f"PD {tag} #{number}"
    if priority:
        head += f" {priority}"
    if urgency:
        head += f" {urgency}"

    lines = [head, title]
    meta = []
    if service:
        meta.append(f"svc:{service}")
    if who:
        meta.append(f"to:{who}")
    if meta:
        lines.append(" ".join(meta))

    if include_ack_hint and etype in ("incident.triggered", "incident.escalated", "incident.unacknowledged"):
        lines.append(f'reply "ack {number}"')

    return _truncate_bytes("\n".join(lines), max_bytes)
