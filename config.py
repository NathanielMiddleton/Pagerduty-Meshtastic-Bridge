"""Runtime configuration, read from environment variables (see .env.example)."""
import os
from dataclasses import dataclass, field


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _bool(name: str, default: bool) -> bool:
    v = _env(name, "")
    return default if v == "" else v.lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    # --- PagerDuty ---
    pd_webhook_secret: str = _env("PD_WEBHOOK_SECRET")           # from the V3 webhook subscription
    pd_api_token: str = _env("PD_API_TOKEN")                     # optional: enables ack/resolve from the mesh
    pd_from_email: str = _env("PD_FROM_EMAIL")                   # required by PagerDuty for write calls
    event_types: list = field(default_factory=lambda: [
        e.strip() for e in _env(
            "PD_EVENT_TYPES",
            "incident.triggered,incident.acknowledged,incident.resolved,"
            "incident.escalated,incident.unacknowledged,incident.priority_updated",
        ).split(",") if e.strip()
    ])

    # --- Meshtastic ---
    mesh_connection: str = _env("MESH_CONNECTION", "serial")     # serial | tcp | ble
    mesh_device: str = _env("MESH_DEVICE", "")                   # /dev/ttyUSB0 | 192.168.1.50 | AA:BB:CC:DD:EE:FF
    mesh_channel_index: int = int(_env("MESH_CHANNEL_INDEX", "1"))
    mesh_destination: str = _env("MESH_DESTINATION", "^all")     # ^all (broadcast) or !a1b2c3d4 (specific node)
    mesh_want_ack: bool = _bool("MESH_WANT_ACK", True)
    mesh_ack_timeout_s: float = float(_env("MESH_ACK_TIMEOUT_S", "30"))
    mesh_max_retries: int = int(_env("MESH_MAX_RETRIES", "3"))
    mesh_max_bytes: int = int(_env("MESH_MAX_BYTES", "180"))      # keep well under the 237-byte payload cap
    mesh_min_interval_s: float = float(_env("MESH_MIN_INTERVAL_S", "3"))  # pacing between sends (airtime)

    # --- Bridge ---
    listen_host: str = _env("LISTEN_HOST", "0.0.0.0")
    listen_port: int = int(_env("LISTEN_PORT", "8080"))
    state_file: str = _env("STATE_FILE", "/data/state.json")
    allow_mesh_commands: bool = _bool("ALLOW_MESH_COMMANDS", True)  # "ack 123" / "res 123" from the mesh
    command_allowlist: list = field(default_factory=lambda: [
        n.strip() for n in _env("COMMAND_ALLOWLIST", "").split(",") if n.strip()
    ])  # node IDs (!a1b2c3d4) allowed to ack/resolve; empty = any node on the channel
    log_level: str = _env("LOG_LEVEL", "INFO")


settings = Settings()
