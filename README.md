# PagerDuty → Meshtastic bridge

Delivers PagerDuty incident alerts to Meshtastic LoRa radios, so on-call responders are paged even with no cellular or Wi-Fi coverage. Optionally, responders can reply `ack 4821` / `res 4821` from their radio to acknowledge or resolve the incident in PagerDuty.

```
PagerDuty cloud                 your network                         LoRa mesh (off-grid)
┌──────────────┐  HTTPS POST   ┌──────────────────┐  USB / Wi-Fi  ┌─────────────┐  LoRa  ┌──────────────┐
│ Generic      │ ────────────► │ bridge service   │ ────────────► │ gateway     │ ~~~~~► │ responder    │
│ Webhook (V3) │  signed JSON  │ (this repo)      │  Meshtastic   │ radio node  │ ◄~~~~~ │ radios       │
└──────────────┘               │ verify → format  │  Python API   └─────────────┘        └──────────────┘
      ▲                        │ → queue → send   │                                        "ack 4821"
      └──────── REST API ───── │ (ack/resolve)    │
                 (optional)    └──────────────────┘
```

## Components

| # | Component | What it is | Notes |
|---|-----------|------------|-------|
| 1 | **PagerDuty V3 webhook subscription** | PagerDuty pushes `incident.*` events as signed JSON | Free tier supports webhooks |
| 2 | **Bridge service** (`bridge/`) | Python 3.11+/FastAPI app: verifies HMAC signature, de-dupes retries, formats a ≤180-byte message, queues it, sends via Meshtastic with ACK + retry | Runs in Docker or systemd |
| 3 | **Public HTTPS endpoint** | PagerDuty must reach the bridge from the internet | Cloudflare Tunnel (included in compose), Tailscale Funnel, ngrok, or a reverse proxy with TLS |
| 4 | **Gateway radio node** | A Meshtastic device attached to the bridge host | Serial/USB (most reliable), TCP over Wi-Fi, or BLE |
| 5 | **Responder radio nodes** | One per on-call person, sharing a private encrypted channel | Any Meshtastic device; a screen is useful |
| 6 | **PagerDuty REST API token** *(optional)* | Enables ack/resolve from the mesh | Needs incident write permission |

## Hardware

**Bridge host:** anything that runs Python/Docker 24×7 — a Raspberry Pi 4/5 or Zero 2 W is typical. Put it on a UPS; the whole point is working during outages.

**Gateway radio** (plugged into the host): any Meshtastic-supported LoRa board, for example a Heltec V3 / V4, LILYGO T-Beam or T-Deck, RAK WisBlock 4631, or Seeed SenseCAP/XIAO. Pick the right frequency variant for your region (915 MHz US/ANZ, 868 MHz EU, etc.). Mount it high with a decent antenna; the gateway's placement determines coverage more than anything else. Alternatively run `meshtasticd` (Linux-native Meshtastic) on the Pi itself with a LoRa HAT and connect over TCP to `localhost`.

**Responder radios:** same families. Nodes with a display (T-Deck, T-Echo, Heltec with OLED) show the message without a phone; otherwise responders pair the Meshtastic phone app over Bluetooth, which also gives them notifications and an easy way to type `ack 4821`.

**Optional repeaters:** if the site is large, add nodes in `ROUTER`/`REPEATER` role on roofs/hilltops. Default hop limit is 3.

## Setup

### 1. Configure the radios

Flash all nodes with the same Meshtastic firmware major version. Install the CLI on the host: `pip install meshtastic`.

Run the included script against the **gateway** node. It sets the region, creates an encrypted secondary channel named `pagerduty` (index 1) with a random AES-256 key, disables MQTT uplink/downlink for that channel so alerts never leave the mesh, and prints the channel URL/QR:

```bash
./tools/setup_channel.sh --port /dev/ttyUSB0          # or: --host 192.168.1.50
```

Import that channel on every responder radio (`meshtastic --port ... --seturl '<url>'`, or scan the QR in the phone app). Keep the primary channel's settings identical across nodes too (same modem preset, e.g. `LONG_FAST`).

Note each responder's node ID (`meshtastic --nodes`, looks like `!a1b2c3d4`) if you want to restrict who can ack/resolve.

### 2. Create the PagerDuty webhook

In PagerDuty: **Integrations → Generic Webhooks (v3) → + New Webhook**.

- **Webhook URL:** `https://<your-public-host>/webhooks/pagerduty`
- **Scope:** a Service (or Team/Account to cover everything)
- **Event subscriptions:** `incident.triggered`, `incident.acknowledged`, `incident.resolved`, `incident.escalated`, `incident.unacknowledged`, `incident.priority_updated` (adjust `PD_EVENT_TYPES` to match)
- Click **Add Webhook**. PagerDuty shows the **signing secret once** — copy it into `PD_WEBHOOK_SECRET`.

Use **Send Test Event** afterwards; the bridge answers the `pagey.ping` with 200.

### 3. (Optional) PagerDuty API token for ack/resolve

**Integrations → API Access Keys → Create** (or a user token under My Profile → User Settings). Set `PD_API_TOKEN` and `PD_FROM_EMAIL` (a valid PagerDuty user email; the API requires a `From` header for incident updates). Leave both empty to make the bridge one-way.

### 4. Deploy the bridge

```bash
cp .env.example .env     # fill in secrets, serial device, channel index
cd deploy
docker compose up -d --build
curl -s localhost:8080/healthz
```

For a Cloudflare Tunnel, create a tunnel in the Cloudflare dashboard, set its public hostname to route to `http://pd-mesh-bridge:8080`, and put the token in `.env` as `TUNNEL_TOKEN`. Any other way of terminating TLS and forwarding to port 8080 works equally well.

Without Docker, see `deploy/pd-mesh-bridge.service` (venv + `pip install -r requirements.txt`, user in the `dialout` group).

### 5. Test end to end

```bash
PD_WEBHOOK_SECRET=... python tools/send_test_event.py https://<your-public-host>/webhooks/pagerduty
```

A responder radio should show:

```
PD TRIG #4821 P1 HIGH
Checkout API: HTTP 5xx rate above 5% for 10 minutes
svc:Checkout API to:Alice
reply "ack 4821"
```

Then trigger a real test incident on the subscribed service, reply `ack 4821` from a radio, and confirm the incident turns acknowledged in PagerDuty and the mesh receives `PD: #4821 acknowledged via mesh (!a1b2c3d4)`.

## How it behaves

- **Security:** every webhook is verified with HMAC-SHA256 against `X-PagerDuty-Signature` (header may carry several `v1=` values; any match passes). Unsigned/invalid requests get 401. Mesh traffic is AES-encrypted on the private channel. Ack/resolve commands can be limited to `COMMAND_ALLOWLIST` node IDs.
- **Reliability:** webhooks are accepted and queued immediately (PagerDuty needs a fast 2xx). The radio worker paces sends (`MESH_MIN_INTERVAL_S`), requests a routing ACK and retries up to `MESH_MAX_RETRIES`. If the queue is full the bridge returns 503 so PagerDuty retries with backoff. Duplicate deliveries are dropped by event ID. The radio connection auto-reconnects.
- **Broadcast vs direct:** `MESH_DESTINATION=^all` broadcasts to everyone on the channel; the ACK you get back is only an *implicit* one (a neighbour rebroadcast). Setting a specific node ID (`!a1b2c3d4`) gives a true end-to-end ACK. For a small team, a common pattern is one bridge instance per on-call schedule, each targeting the current responder's node.
- **Size limits:** Meshtastic text payloads are hard-capped at 237 bytes; the formatter truncates to `MESH_MAX_BYTES` (180 by default) to leave headroom and keep airtime short.
- **Incident lookup:** incident number → ID mappings are persisted in `STATE_FILE` so `ack N` works after restarts; if a number is unknown it falls back to a PagerDuty API search.

## Repo layout

```
bridge/app.py        FastAPI webhook receiver, signature check, dedup, /healthz
bridge/formatter.py  PagerDuty event → compact radio message
bridge/mesh.py       Meshtastic connection, send queue, ACK/retry, inbound "ack/res" commands
bridge/pd_client.py  PagerDuty REST calls (acknowledge/resolve, lookup by number)
bridge/config.py     Environment-driven settings
deploy/              Dockerfile, docker-compose (with optional cloudflared), systemd unit
tools/               setup_channel.sh (radio config), send_test_event.py (signed test webhook)
```

## Extending

- **Per-schedule routing:** call the PagerDuty on-call API to look up who is on call and send direct to their node ID.
- **Severity filtering:** drop `low` urgency before enqueueing to save airtime.
- **Local redundancy:** run the bridge on two hosts behind the same tunnel; dedup is per-process, so prefer active/standby.
- **Heartbeat:** send a short `PD-GW ok` every N hours so responders can tell the gateway is alive.
