#!/usr/bin/env python3
"""Post a correctly-signed sample PagerDuty V3 incident.triggered event to the bridge.

Usage:  PD_WEBHOOK_SECRET=... python tools/send_test_event.py [http://localhost:8080/webhooks/pagerduty]
"""
import hashlib, hmac, json, os, sys, time, uuid, urllib.request

url = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8080/webhooks/pagerduty"
secret = os.environ.get("PD_WEBHOOK_SECRET", "")

payload = {
    "event": {
        "id": str(uuid.uuid4()),
        "event_type": "incident.triggered",
        "resource_type": "incident",
        "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "agent": {"type": "service_reference", "summary": "Checkout API"},
        "data": {
            "id": "Q1TESTINCIDENT",
            "type": "incident",
            "number": 4821,
            "status": "triggered",
            "title": "Checkout API: HTTP 5xx rate above 5% for 10 minutes",
            "urgency": "high",
            "priority": {"summary": "P1"},
            "service": {"summary": "Checkout API"},
            "assignees": [{"summary": "Alice Nguyen"}],
            "html_url": "https://example.pagerduty.com/incidents/Q1TESTINCIDENT",
        },
    }
}
body = json.dumps(payload).encode()
headers = {"Content-Type": "application/json", "User-Agent": "PagerDuty-Webhook/V3.0"}
if secret:
    headers["X-PagerDuty-Signature"] = "v1=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()

req = urllib.request.Request(url, data=body, headers=headers, method="POST")
with urllib.request.urlopen(req) as r:
    print(r.status, r.read().decode())
