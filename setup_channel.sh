#!/usr/bin/env bash
# Configure the GATEWAY node (the radio plugged into the bridge host) with a
# private, encrypted secondary channel for PagerDuty traffic, then print the
# channel URL / QR to import on every responder's radio.
#
# Usage: ./setup_channel.sh [--port /dev/ttyUSB0 | --host 192.168.1.50] [REGION]
set -euo pipefail

CONN=("$@")
REGION="${REGION:-US}"   # US, EU_868, EU_433, ANZ, etc. Must match the field radios.

echo ">> Setting region/role on gateway node"
meshtastic "${CONN[@]}" --set lora.region "$REGION" --set device.role CLIENT

echo ">> Adding private 'pagerduty' secondary channel (index 1) with a random AES key"
meshtastic "${CONN[@]}" --ch-add pagerduty
meshtastic "${CONN[@]}" --ch-index 1 --ch-set uplink_enabled false --ch-set downlink_enabled false

echo ">> Giving the node a recognizable name"
meshtastic "${CONN[@]}" --set-owner "PD-Gateway" --set-owner-short "PDGW"

echo
echo ">> Channel URL (import on each responder radio with: meshtastic --seturl '<url>')"
meshtastic "${CONN[@]}" --info | grep -i "Complete URL" || true
echo
echo ">> Or scan this QR with the Meshtastic phone app:"
meshtastic "${CONN[@]}" --qr || true
