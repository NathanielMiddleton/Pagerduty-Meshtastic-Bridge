"""PagerDuty REST API v2 helpers (only what the bridge needs)."""
from __future__ import annotations

import logging

import httpx

log = logging.getLogger("pd_client")
API = "https://api.pagerduty.com"


class PagerDutyClient:
    def __init__(self, token: str, from_email: str):
        self.enabled = bool(token and from_email)
        self._headers = {
            "Authorization": f"Token token={token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            "From": from_email,
        }

    def set_status(self, incident_id: str, status: str) -> bool:
        """status: 'acknowledged' or 'resolved'. Returns True on success."""
        if not self.enabled:
            log.warning("PD_API_TOKEN/PD_FROM_EMAIL not set; cannot %s %s", status, incident_id)
            return False
        body = {"incident": {"type": "incident_reference", "status": status}}
        try:
            r = httpx.put(f"{API}/incidents/{incident_id}", headers=self._headers, json=body, timeout=15)
            if r.status_code // 100 == 2:
                return True
            log.error("PagerDuty %s failed: %s %s", status, r.status_code, r.text[:300])
        except httpx.HTTPError as e:
            log.error("PagerDuty %s error: %s", status, e)
        return False

    def find_by_number(self, number: int) -> str | None:
        """Fallback lookup of an incident ID by its human-readable number."""
        if not self.enabled:
            return None
        try:
            r = httpx.get(
                f"{API}/incidents",
                headers=self._headers,
                params={"statuses[]": ["triggered", "acknowledged"], "limit": 100, "sort_by": "created_at:desc"},
                timeout=15,
            )
            r.raise_for_status()
            for inc in r.json().get("incidents", []):
                if inc.get("incident_number") == number:
                    return inc.get("id")
        except httpx.HTTPError as e:
            log.error("PagerDuty lookup error: %s", e)
        return None
