#!/usr/bin/env python3
"""
Standalone Zero-Config WebSocket -> UDP VMC OSC Bridge (RBLX2VRM Studio).

Use this lightweight local relay when accessing RBLX2VRM Studio from a remote/cloud-hosted
browser URL so your browser's webcam tracking streams binary VMC OSC packets straight into
local VSeeFace, Warudo, or VNyan over UDP!

Usage:
    pip install websockets
    python scripts/vmc_udp_bridge.py --ws-port 39540 --udp-host 127.0.0.1 --udp-port 39539
"""

from __future__ import annotations

import argparse
import asyncio
import ipaddress
import json
import socket
from typing import Tuple

try:
    import websockets
except ImportError as exc:
    raise SystemExit(
        "Missing 'websockets' package. Install it with:  pip install websockets"
    ) from exc


def validate_target(host: str, port: int) -> Tuple[str, int]:
    clean = (host or "127.0.0.1").strip()
    if clean.lower() == "localhost":
        clean = "127.0.0.1"
    ip_obj = ipaddress.ip_address(clean)
    if not (ip_obj.is_loopback or ip_obj.is_private):
        raise ValueError("Target UDP host must be 127.0.0.1 or a private LAN IP.")
    p = int(port)
    if not (1024 <= p <= 65535):
        raise ValueError("Target UDP port must be between 1024 and 65535.")
    return str(ip_obj), p


async def run_bridge(ws_host: str, ws_port: int, default_udp_host: str, default_udp_port: int) -> None:
    target_host, target_port = validate_target(default_udp_host, default_udp_port)
    print("===================================================================")
    print("  RBLX2VRM Studio — VMC WebSocket -> UDP Bridge")
    print(f"  Listening (Browser WS):  ws://{ws_host}:{ws_port}")
    print(f"  Forwarding (VMC UDP):    {target_host}:{target_port} (VSeeFace / Warudo / VNyan)")
    print("===================================================================")

    async def handle_client(ws) -> None:
        udp_host, udp_port = target_host, target_port
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setblocking(False)
        packets = 0
        print(f"[VMC Bridge] Browser connected -> forwarding to UDP {udp_host}:{udp_port}")
        try:
            await ws.send(json.dumps({
                "type": "vmc_stats",
                "ok": True,
                "target": f"{udp_host}:{udp_port}",
                "packets_sent": 0,
            }))
            async for message in ws:
                if isinstance(message, (bytes, bytearray)):
                    if message.startswith(b"#bundle\x00") or message.startswith(b"/"):
                        try:
                            sock.sendto(message, (udp_host, udp_port))
                            packets += 1
                        except OSError:
                            pass
                        if packets % 60 == 0:
                            await ws.send(json.dumps({
                                "type": "vmc_stats",
                                "ok": True,
                                "target": f"{udp_host}:{udp_port}",
                                "packets_sent": packets,
                            }))
                elif isinstance(message, str):
                    try:
                        cfg = json.loads(message)
                        if cfg.get("type") == "vmc_target":
                            udp_host, udp_port = validate_target(
                                cfg.get("host", udp_host),
                                int(cfg.get("port", udp_port)),
                            )
                            print(f"[VMC Bridge] Updated UDP target -> {udp_host}:{udp_port}")
                            await ws.send(json.dumps({
                                "type": "vmc_stats",
                                "ok": True,
                                "target": f"{udp_host}:{udp_port}",
                                "packets_sent": packets,
                            }))
                    except Exception as err:
                        await ws.send(json.dumps({"type": "vmc_error", "error": str(err)}))
        except Exception:
            pass
        finally:
            sock.close()
            print(f"[VMC Bridge] Browser disconnected ({packets} OSC packets forwarded).")

    async with websockets.serve(handle_client, ws_host, ws_port, max_size=262144):
        await asyncio.Future()  # run forever


def main() -> int:
    parser = argparse.ArgumentParser(description="RBLX2VRM WebSocket -> UDP VMC OSC Bridge")
    parser.add_argument("--ws-host", default="127.0.0.1", help="Local WebSocket bind address (default: 127.0.0.1)")
    parser.add_argument("--ws-port", type=int, default=39540, help="Local WebSocket port (default: 39540)")
    parser.add_argument("--udp-host", default="127.0.0.1", help="Default VMC UDP target IP (default: 127.0.0.1)")
    parser.add_argument("--udp-port", type=int, default=39539, help="Default VMC UDP target port (default: 39539)")
    args = parser.parse_args()
    try:
        asyncio.run(run_bridge(args.ws_host, args.ws_port, args.udp_host, args.udp_port))
    except KeyboardInterrupt:
        print("\n[VMC Bridge] Stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
