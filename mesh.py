"""Meshtastic transport layer.

- Owns the radio connection (serial / TCP / BLE) and reconnects if it drops.
- Drains a thread-safe queue, pacing sends to respect LoRa airtime.
- Requests a routing ACK and retries on timeout.
- Listens for inbound text on the alert channel and turns "ack <n>" /
  "res <n>" replies into PagerDuty API calls.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from pubsub import pub

from .config import settings

log = logging.getLogger("mesh")

_CMD = re.compile(r"^\s*(ack|res|resolve)\s+#?(\d+)\s*$", re.IGNORECASE)


@dataclass
class OutboundMessage:
    text: str
    incident_number: Optional[int] = None
    incident_id: Optional[str] = None


class MeshSender:
    def __init__(self, on_command: Callable[[str, int, str], Optional[str]]):
        """
        on_command(action, incident_number, from_node_id) -> optional reply text
        """
        self._q: "queue.Queue[OutboundMessage]" = queue.Queue(maxsize=500)
        self._iface = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._on_command = on_command
        self._last_send = 0.0
        # incident number -> incident id, persisted so acks still work after a restart
        self.incidents: dict[int, str] = self._load_state()
        pub.subscribe(self._on_receive_text, "meshtastic.receive.text")
        pub.subscribe(self._on_connection_lost, "meshtastic.connection.lost")
        pub.subscribe(self._on_connection_up, "meshtastic.connection.established")

    # ------------------------------------------------------------------ public
    def start(self) -> None:
        threading.Thread(target=self._worker, name="mesh-worker", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        self._close()

    def enqueue(self, msg: OutboundMessage) -> bool:
        if msg.incident_number and msg.incident_id:
            self.incidents[msg.incident_number] = msg.incident_id
            self._save_state()
        try:
            self._q.put_nowait(msg)
            return True
        except queue.Full:
            log.error("Mesh queue full; dropping message")
            return False

    def queue_depth(self) -> int:
        return self._q.qsize()

    def connected(self) -> bool:
        return self._iface is not None

    # ------------------------------------------------------------- connection
    def _connect(self) -> None:
        with self._lock:
            if self._iface is not None:
                return
            kind = settings.mesh_connection.lower()
            dev = settings.mesh_device or None
            log.info("Connecting to Meshtastic node via %s (%s)", kind, dev or "auto-detect")
            if kind == "tcp":
                import meshtastic.tcp_interface
                self._iface = meshtastic.tcp_interface.TCPInterface(hostname=dev or "meshtastic.local")
            elif kind == "ble":
                import meshtastic.ble_interface
                self._iface = meshtastic.ble_interface.BLEInterface(dev)
            else:
                import meshtastic.serial_interface
                self._iface = meshtastic.serial_interface.SerialInterface(devPath=dev)
            info = self._iface.getMyNodeInfo() or {}
            log.info("Connected. Local node: %s", (info.get("user") or {}).get("id", "?"))

    def _close(self) -> None:
        with self._lock:
            if self._iface is not None:
                try:
                    self._iface.close()
                except Exception:  # noqa: BLE001
                    pass
                self._iface = None

    def _on_connection_lost(self, interface=None, **_):
        log.warning("Meshtastic connection lost; will reconnect")
        self._close()

    def _on_connection_up(self, interface=None, **_):
        log.info("Meshtastic connection established")

    # ---------------------------------------------------------------- sending
    def _worker(self) -> None:
        backoff = 2
        while not self._stop.is_set():
            try:
                self._connect()
                backoff = 2
            except Exception as e:  # noqa: BLE001
                log.error("Connect failed: %s (retry in %ss)", e, backoff)
                time.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue

            try:
                msg = self._q.get(timeout=1)
            except queue.Empty:
                continue

            ok = False
            for attempt in range(1, settings.mesh_max_retries + 1):
                try:
                    ok = self._send_once(msg.text)
                except Exception as e:  # noqa: BLE001
                    log.error("Send error (attempt %d): %s", attempt, e)
                    self._close()
                    break
                if ok:
                    break
                log.warning("No ACK for #%s (attempt %d/%d)", msg.incident_number, attempt, settings.mesh_max_retries)
            if not ok:
                log.error("Giving up on message for #%s", msg.incident_number)
            self._q.task_done()

    def _pace(self) -> None:
        wait = settings.mesh_min_interval_s - (time.monotonic() - self._last_send)
        if wait > 0:
            time.sleep(wait)
        self._last_send = time.monotonic()

    def _send_once(self, text: str) -> bool:
        from meshtastic import portnums_pb2

        self._pace()
        acked = threading.Event()
        failed = {"err": None}

        def on_response(packet):
            routing = (packet.get("decoded") or {}).get("routing") or {}
            err = routing.get("errorReason")
            if err and err not in ("NONE", 0):
                failed["err"] = err
            acked.set()

        dest = settings.mesh_destination
        want_ack = settings.mesh_want_ack
        log.info("Sending %d bytes to %s ch=%d", len(text.encode()), dest, settings.mesh_channel_index)

        try:
            self._iface.sendData(
                text.encode("utf-8"),
                destinationId=dest,
                portNum=portnums_pb2.PortNum.TEXT_MESSAGE_APP,
                wantAck=want_ack,
                onResponse=on_response if want_ack else None,
                onResponseAckPermitted=True,
                channelIndex=settings.mesh_channel_index,
            )
        except TypeError:
            # Older library without onResponseAckPermitted: fall back to sendText (no ack wait).
            self._iface.sendText(text, destinationId=dest, wantAck=want_ack, channelIndex=settings.mesh_channel_index)
            return True

        if not want_ack:
            return True
        if not acked.wait(settings.mesh_ack_timeout_s):
            return False
        if failed["err"]:
            log.warning("Routing error: %s", failed["err"])
            return False
        return True

    # -------------------------------------------------------------- receiving
    def _on_receive_text(self, packet, interface=None):
        try:
            if packet.get("channel", 0) != settings.mesh_channel_index:
                return
            text = (packet.get("decoded") or {}).get("text") or ""
            m = _CMD.match(text)
            if not m or not settings.allow_mesh_commands:
                return
            sender = packet.get("fromId") or f"!{packet.get('from', 0):08x}"
            if settings.command_allowlist and sender not in settings.command_allowlist:
                log.warning("Ignoring command from non-allowlisted node %s", sender)
                return
            action = "resolved" if m.group(1).lower().startswith("res") else "acknowledged"
            number = int(m.group(2))
            log.info("Command from %s: %s #%d", sender, action, number)
            reply = self._on_command(action, number, sender)
            if reply:
                self.enqueue(OutboundMessage(text=reply))
        except Exception as e:  # noqa: BLE001
            log.exception("Error handling inbound text: %s", e)

    # ------------------------------------------------------------------ state
    def _load_state(self) -> dict[int, str]:
        try:
            with open(settings.state_file) as f:
                return {int(k): v for k, v in json.load(f).get("incidents", {}).items()}
        except (OSError, ValueError):
            return {}

    def _save_state(self) -> None:
        try:
            os.makedirs(os.path.dirname(settings.state_file) or ".", exist_ok=True)
            recent = dict(list(self.incidents.items())[-500:])
            with open(settings.state_file, "w") as f:
                json.dump({"incidents": recent}, f)
        except OSError as e:
            log.warning("Could not persist state: %s", e)
