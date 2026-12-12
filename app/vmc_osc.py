"""Binary OSC 1.0 encoder/decoder and safe UDP relay for Virtual Motion Capture (VMC) protocol."""

from __future__ import annotations

import ipaddress
import socket
import struct
from typing import Any, Dict, List, Tuple, Union


OSCArg = Union[int, float, str]


def pad_osc_string(value: str) -> bytes:
    """Encode an OSC 1.0 string: UTF-8 + >=1 null byte, padded with nulls to a 4-byte boundary."""
    raw = value.encode("utf-8") + b"\x00"
    rem = len(raw) % 4
    if rem:
        raw += b"\x00" * (4 - rem)
    return raw


def read_osc_string(buf: bytes, offset: int) -> Tuple[str, int]:
    """Read a 4-byte aligned null-terminated OSC 1.0 string starting at offset."""
    end = buf.find(b"\x00", offset)
    if end == -1:
        raise ValueError("Unterminated OSC string")
    text = buf[offset:end].decode("utf-8", errors="replace")
    next_off = end + 1
    rem = next_off % 4
    if rem:
        next_off += 4 - rem
    return text, next_off


def encode_osc_message(address: str, args: List[Tuple[str, OSCArg]]) -> bytes:
    """Encode a single binary OSC 1.0 message from (type_tag, value) pairs."""
    tags = "," + "".join(t for t, _ in args)
    parts: List[bytes] = [pad_osc_string(address), pad_osc_string(tags)]
    for tag, val in args:
        if tag == "i":
            parts.append(struct.pack(">i", int(val)))
        elif tag == "f":
            parts.append(struct.pack(">f", float(val)))
        elif tag == "s":
            parts.append(pad_osc_string(str(val)))
        else:
            raise ValueError(f"Unsupported OSC type tag: {tag}")
    return b"".join(parts)


def encode_osc_bundle(messages: List[bytes], timetag: int = 1) -> bytes:
    """Pack multiple encoded OSC messages into an atomic OSC 1.0 '#bundle'."""
    chunks: List[bytes] = [b"#bundle\x00", struct.pack(">Q", timetag)]
    for msg in messages:
        chunks.append(struct.pack(">I", len(msg)))
        chunks.append(msg)
    return b"".join(chunks)


def decode_osc_message(buf: bytes, offset: int = 0, end: int = -1) -> Tuple[str, List[OSCArg]]:
    """Decode a single OSC 1.0 message for validation and diagnostics."""
    if end < 0:
        end = len(buf)
    addr, pos = read_osc_string(buf, offset)
    tags, pos = read_osc_string(buf, pos)
    if not tags.startswith(","):
        raise ValueError(f"Invalid OSC type tag string: {tags}")
    values: List[OSCArg] = []
    for t in tags[1:]:
        if t == "i":
            values.append(struct.unpack_from(">i", buf, pos)[0])
            pos += 4
        elif t == "f":
            values.append(struct.unpack_from(">f", buf, pos)[0])
            pos += 4
        elif t == "s":
            s_val, pos = read_osc_string(buf, pos)
            values.append(s_val)
        else:
            raise ValueError(f"Unsupported OSC tag in decode: {t}")
    return addr, values


def decode_osc_bundle(data: bytes) -> List[Tuple[str, List[OSCArg]]]:
    """Decode an OSC 1.0 '#bundle' (or standalone message) into [(address, args), ...]."""
    if not data.startswith(b"#bundle\x00"):
        return [decode_osc_message(data)]
    if len(data) < 16:
        raise ValueError("OSC bundle too short")
    pos = 16
    out: List[Tuple[str, List[OSCArg]]] = []
    while pos + 4 <= len(data):
        elem_len = struct.unpack_from(">I", data, pos)[0]
        pos += 4
        if elem_len == 0 or pos + elem_len > len(data):
            break
        elem = data[pos : pos + elem_len]
        pos += elem_len
        if elem.startswith(b"#bundle\x00"):
            out.extend(decode_osc_bundle(elem))
        else:
            out.append(decode_osc_message(elem))
    return out


def validate_vmc_target(host: str, port: int) -> Tuple[str, int]:
    """
    Allow loopback (127.0.0.1 / localhost) and private LAN IPs (192.168.x.x / 10.x.x.x / 172.16-31.x.x)
    for 1-PC or 2-PC VTuber streaming setups, while rejecting public WAN IPs to prevent UDP SSRF/amplification.
    """
    clean_host = (host or "127.0.0.1").strip()
    if clean_host.lower() == "localhost":
        clean_host = "127.0.0.1"
    try:
        ip_obj = ipaddress.ip_address(clean_host)
    except ValueError as exc:
        raise ValueError(f"VMC host '{clean_host}' must be a valid IPv4/IPv6 address (e.g. 127.0.0.1).") from exc

    if not (ip_obj.is_loopback or ip_obj.is_private):
        raise ValueError("VMC UDP target must be localhost (127.0.0.1) or a private LAN IP (e.g. 192.168.x.x).")

    p = int(port)
    if not (1024 <= p <= 65535):
        raise ValueError("VMC UDP port must be between 1024 and 65535 (default 39539).")
    return str(ip_obj), p


class VMCUDPRelay:
    """Thread-safe / async-friendly UDP datagram sender for binary VMC OSC bundles."""

    def __init__(self, host: str = "127.0.0.1", port: int = 39539) -> None:
        self.host, self.port = validate_vmc_target(host, port)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setblocking(False)
        self.packets_sent: int = 0
        self.bytes_sent: int = 0

    def set_target(self, host: str, port: int) -> Tuple[str, int]:
        new_host, new_port = validate_vmc_target(host, port)
        self.host = new_host
        self.port = new_port
        return new_host, new_port

    def send_osc_packet(self, payload: bytes) -> None:
        if not payload:
            return
        # Basic sanity check: OSC packet must start with '#bundle\0' or '/'
        if not (payload.startswith(b"#bundle\x00") or payload.startswith(b"/")):
            return
        try:
            self._sock.sendto(payload, (self.host, self.port))
            self.packets_sent += 1
            self.bytes_sent += len(payload)
        except BlockingIOError:
            pass
        except OSError:
            pass

    def get_stats(self) -> Dict[str, Any]:
        return {
            "target": f"{self.host}:{self.port}",
            "host": self.host,
            "port": self.port,
            "packets_sent": self.packets_sent,
            "bytes_sent": self.bytes_sent,
        }

    def close(self) -> None:
        try:
            self._sock.close()
        except Exception:
            pass
