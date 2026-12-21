"""Real-time OBS VTuber controller: WebSocket state sync, Windows global hotkeys, and OBS-synced mic lip-sync."""

from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple
import urllib.parse

import numpy as np

try:
    import sounddevice as sd
except Exception:
    sd = None


# Expression presets mapped to VRM unified expression weights
EXPRESSION_PRESETS: Dict[str, Dict[str, float]] = {
    "neutral": {},
    "joy": {"happy": 1.0},
    "fun": {"relaxed": 1.0},
    "angry": {"angry": 1.0},
    "sorrow": {"sad": 1.0},
    "wink_l": {"blinkLeft": 1.0, "relaxed": 0.45},
    "wink_r": {"blinkRight": 1.0, "relaxed": 0.45},
    "surprised": {"oh": 0.92},
    "blink": {"blink": 1.0},
    "mouth_a": {"aa": 1.0},
    "mouth_i": {"ih": 1.0},
    "mouth_u": {"ou": 1.0},
    "mouth_e": {"ee": 1.0},
}

DEFAULT_KEYBINDS: Dict[str, str] = {
    "expr:neutral": "Alt+1",
    "expr:joy": "Alt+2",
    "expr:fun": "Alt+3",
    "expr:angry": "Alt+4",
    "expr:sorrow": "Alt+5",
    "expr:wink_l": "Alt+6",
    "expr:wink_r": "Alt+7",
    "expr:surprised": "Alt+8",
    "pose:wave": "Alt+9",
    "pose:bounce": "Alt+0",
}

ALL_VALID_POSES: Tuple[str, ...] = (
    "apose",
    "tpose",
    "wave",
    "bounce",
    "bongo",
    "bongo_peek",
    "bongo_hype",
)
BONGO_POSES: Set[str] = {"bongo", "bongo_peek", "bongo_hype"}

# Virtual-keys polled for Bongo Cat keyboard/mouse overlay (read-only GetAsyncKeyState, zero OS hooks)
BONGO_MONITORED_KEYS: List[Tuple[str, int]] = [
    ("1", 0x31), ("2", 0x32), ("3", 0x33), ("4", 0x34), ("5", 0x35), ("6", 0x36), ("7", 0x37),
    ("Q", 0x51), ("W", 0x57), ("E", 0x45), ("R", 0x52), ("T", 0x54),
    ("A", 0x41), ("S", 0x53), ("D", 0x44), ("F", 0x46), ("G", 0x47),
    ("Z", 0x5A), ("X", 0x58), ("C", 0x43), ("V", 0x56), ("B", 0x42),
    ("SPACE", 0x20), ("SHIFT", 0x10), ("CTRL", 0x11), ("TAB", 0x09),
]

# Win32 Virtual-Key mapping for RegisterHotKey
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

VK_MAP: Dict[str, int] = {
    **{str(d): 0x30 + d for d in range(10)},
    **{chr(c): c for c in range(ord("A"), ord("Z") + 1)},
    **{f"F{i}": 0x6F + i for i in range(1, 25)},
    **{f"NUMPAD{d}": 0x60 + d for d in range(10)},
    "NUMPADMULTIPLY": 0x6A,
    "NUMPADADD": 0x6B,
    "NUMPADSUBTRACT": 0x6D,
    "NUMPADDECIMAL": 0x6E,
    "NUMPADDIVIDE": 0x6F,
    "SPACE": 0x20,
    "TAB": 0x09,
    "ENTER": 0x0D,
    "CAPSLOCK": 0x14,
    "SCROLLLOCK": 0x91,
    "PAUSE": 0x13,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "HOME": 0x24,
    "END": 0x23,
    "PAGEUP": 0x21,
    "PAGEDOWN": 0x22,
    "INSERT": 0x2D,
    "DELETE": 0x2E,
    "MINUS": 0xBD,
    "EQUAL": 0xBB,
    "BRACKETLEFT": 0xDB,
    "BRACKETRIGHT": 0xDD,
    "BACKSLASH": 0xDC,
    "SEMICOLON": 0xBA,
    "QUOTE": 0xDE,
    "COMMA": 0xBC,
    "PERIOD": 0xBE,
    "SLASH": 0xBF,
    "BACKQUOTE": 0xC0,
}

_WASAPI_LOG_RE = re.compile(
    r"WASAPI:\s+Device\s+'([^']+)'\s+\[\d+\s+Hz\]\s+initialized\s+\(source:\s+([^)]+)\)"
)
_NON_MIC_SOURCE_KEYWORDS = (
    "desktop",
    "output",
    "speaker",
    "application audio",
    "game capture",
    "process",
    "browser",
    "media source",
)
_VIRTUAL_CABLE_KEYWORDS = (
    "cable output",
    "vb-audio",
    "virtual audio",
    "stereo mix",
    "what u hear",
    "loopback",
    "voicemod",
)


def _is_valid_mic_device_label(dev_name: str, src_name: str = "") -> bool:
    dn = dev_name.strip()
    dl = dn.lower()
    sl = src_name.strip().lower()
    if not dn or dn.startswith("[") or dn.startswith("{"):
        return False
    if any(k in sl for k in _NON_MIC_SOURCE_KEYWORDS):
        return False
    if dl.startswith("speakers") or dl.startswith("headphones") or "loopback" in dl:
        return False
    return True


def detect_obs_active_mic_name(available_input_names: Optional[Set[str]] = None) -> Optional[str]:
    """Read recent OBS Studio logs to detect which physical/active WASAPI microphone OBS uses."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    logs_dir = Path(appdata) / "obs-studio" / "logs"
    if not logs_dir.is_dir():
        return None

    avail_low: Optional[Set[str]] = (
        {n.strip().lower() for n in available_input_names if n.strip()}
        if available_input_names is not None
        else None
    )

    def _is_present(candidate: str) -> bool:
        if avail_low is None:
            return True
        cl = candidate.strip().lower()
        return any(cl == a or cl in a or a in cl for a in avail_low)

    try:
        log_files = sorted(logs_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not log_files:
            return None

        # 1. Check the current/latest OBS log first for an explicit Mic/Aux or Audio Input Capture initialization
        latest_txt = log_files[0].read_text(encoding="utf-8", errors="replace")
        latest_matches = _WASAPI_LOG_RE.findall(latest_txt)
        valid_latest = [
            dev_name.strip()
            for dev_name, src_name in latest_matches
            if _is_valid_mic_device_label(dev_name, src_name) and _is_present(dev_name)
        ]
        if valid_latest:
            return valid_latest[-1]

        # 2. If OBS Desktop Audio initialized a headset (e.g. 'Speakers (dbE Nimbo Three)') whose Mic GUID changed,
        #    prefer the matching headset microphone ('Microphone (dbE Nimbo Three)') if currently connected!
        if avail_low:
            for dev_name, _src_name in reversed(latest_matches):
                m_paren = re.search(r"\(([^)]+)\)", dev_name)
                if m_paren:
                    hw_tag = m_paren.group(1).strip().lower()
                    if hw_tag and not any(v in hw_tag for v in _VIRTUAL_CABLE_KEYWORDS):
                        for avail_name in (available_input_names or set()):
                            if hw_tag in avail_name.lower() and _is_valid_mic_device_label(avail_name):
                                return avail_name.strip()

        # 3. Check previous recent OBS logs for the user's known OBS microphone that is currently connected
        for prev_log in log_files[1:5]:
            txt = prev_log.read_text(encoding="utf-8", errors="replace")
            matches = _WASAPI_LOG_RE.findall(txt)
            valid_prev = [
                dev_name.strip()
                for dev_name, src_name in matches
                if _is_valid_mic_device_label(dev_name, src_name) and _is_present(dev_name)
            ]
            if valid_prev:
                return valid_prev[-1]
    except Exception:
        pass
    return None


def parse_hotkey_combo(combo: str) -> Optional[Tuple[int, int]]:
    """Parse a human-readable hotkey like 'Alt+2', 'F5', or 'Ctrl+Shift+Numpad1' into (modifiers, vk)."""
    if not combo or not combo.strip():
        return None
    parts = [p.strip().upper() for p in combo.split("+") if p.strip()]
    if not parts:
        return None
    mods = MOD_NOREPEAT
    vk = None
    for part in parts:
        if part in ("ALT", "OPTION"):
            mods |= MOD_ALT
        elif part in ("CTRL", "CONTROL"):
            mods |= MOD_CONTROL
        elif part == "SHIFT":
            mods |= MOD_SHIFT
        elif part in ("WIN", "META", "SUPER"):
            mods |= MOD_WIN
        else:
            key_norm = re.sub(r"^(OBS_KEY_|DIGIT|KEY|ARROW)", "", part)
            if key_norm in VK_MAP:
                vk = VK_MAP[key_norm]
            else:
                return None
    if vk is None:
        return None
    return mods, vk


class Win32GlobalHotkeys:
    """Dedicated Win32 message-loop thread for focus-independent global keybinds on Windows."""

    def __init__(self, on_action: Callable[[str], None]) -> None:
        self._on_action = on_action
        self._thread: Optional[threading.Thread] = None
        self._thread_id: Optional[int] = None
        self._ready = threading.Event()
        self._lock = threading.Lock()
        self._bindings: Dict[str, str] = {}
        self._enabled: bool = True
        self._registered_status: Dict[str, bool] = {}

    def start(self, bindings: Dict[str, str], enabled: bool = True) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            self._bindings = dict(bindings)
            self._enabled = enabled
        self._stop_existing()
        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, name="Win32Hotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    def update(self, bindings: Dict[str, str], enabled: bool = True) -> Dict[str, bool]:
        self.start(bindings, enabled)
        with self._lock:
            return dict(self._registered_status)

    def get_status(self) -> Dict[str, bool]:
        with self._lock:
            return dict(self._registered_status)

    def _stop_existing(self) -> None:
        if sys.platform != "win32":
            return
        tid = self._thread_id
        if tid is not None and self._thread is not None and self._thread.is_alive():
            ctypes.windll.user32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
            self._thread.join(timeout=1.5)
        self._thread_id = None

    def _run_loop(self) -> None:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        self._thread_id = kernel32.GetCurrentThreadId()

        msg = ctypes.wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        id_to_action: Dict[int, str] = {}
        status: Dict[str, bool] = {}

        with self._lock:
            bindings_copy = dict(self._bindings)
            enabled = self._enabled

        if enabled:
            hk_id = 100
            for action, combo in bindings_copy.items():
                if not combo or not combo.strip():
                    continue
                parsed = parse_hotkey_combo(combo)
                if parsed is None:
                    status[action] = False
                    continue
                mods, vk = parsed
                ok = bool(user32.RegisterHotKey(None, hk_id, mods, vk))
                status[action] = ok
                if ok:
                    id_to_action[hk_id] = action
                    hk_id += 1

        with self._lock:
            self._registered_status = status
        self._ready.set()

        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
                if msg.message == WM_HOTKEY:
                    act = id_to_action.get(int(msg.wParam))
                    if act:
                        try:
                            self._on_action(act)
                        except Exception:
                            pass
        finally:
            for hk_id in id_to_action:
                user32.UnregisterHotKey(None, hk_id)


class Win32GlobalInputTracker:
    """
    Lightweight ~60 Hz Windows cursor & key-tap poller for Bongo Cat OBS poses.
    Uses non-intrusive GetCursorPos + GetAsyncKeyState (no LL hooks that could stall games)
    and automatically sleeps when no Bongo pose is active.
    """

    def __init__(self, on_input: Callable[[Dict[str, Any]], None]) -> None:
        self._on_input = on_input
        self._active = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._tap_seq = 0
        self._last_key = ""
        self._last_sig: Optional[Tuple[Any, ...]] = None
        self._last_emit_ts = 0.0

    def start(self) -> None:
        if sys.platform != "win32":
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run_loop, name="Win32BongoInput", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._active.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None

    def set_active(self, enabled: bool) -> None:
        if enabled:
            self._active.set()
        else:
            self._active.clear()

    def _run_loop(self) -> None:
        user32 = ctypes.windll.user32
        pt = ctypes.wintypes.POINT()
        prev_down: Set[str] = set()
        prev_lmb = False
        prev_rmb = False

        while not self._stop.is_set():
            if not self._active.wait(timeout=0.35):
                prev_down.clear()
                continue
            if self._stop.is_set():
                break

            try:
                user32.GetCursorPos(ctypes.byref(pt))
                vx = user32.GetSystemMetrics(76) or 0
                vy = user32.GetSystemMetrics(77) or 0
                vw = max(1, user32.GetSystemMetrics(78) or user32.GetSystemMetrics(0) or 1920)
                vh = max(1, user32.GetSystemMetrics(79) or user32.GetSystemMetrics(1) or 1080)

                nx = max(0.0, min(1.0, (pt.x - vx) / float(vw)))
                ny = max(0.0, min(1.0, (pt.y - vy) / float(vh)))
                mx = round(nx * 2.0 - 1.0, 3)
                my = round(ny * 2.0 - 1.0, 3)

                lmb = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
                rmb = bool(user32.GetAsyncKeyState(0x02) & 0x8000)

                alt_held = bool(user32.GetAsyncKeyState(0x12) & 0x8000)
                now_down: List[str] = []
                if not alt_held:
                    for label, vk in BONGO_MONITORED_KEYS:
                        if user32.GetAsyncKeyState(vk) & 0x8000:
                            now_down.append(label)

                now_set = set(now_down)
                fresh_keys = [k for k in now_down if k not in prev_down]
                if fresh_keys:
                    self._tap_seq += 1
                    self._last_key = fresh_keys[-1]
                elif (lmb and not prev_lmb) or (rmb and not prev_rmb):
                    # Mouse clicks remain distinct flags while keyboard tap_seq tracks keyboard slams
                    pass

                prev_down = now_set
                prev_lmb = lmb
                prev_rmb = rmb

                sig = (round(mx, 2), round(my, 2), lmb, rmb, tuple(now_down), self._tap_seq)
                now_t = time.monotonic()
                if sig != self._last_sig or (now_t - self._last_emit_ts) > 0.25:
                    self._last_sig = sig
                    self._last_emit_ts = now_t
                    self._on_input({
                        "type": "input",
                        "mx": mx,
                        "my": my,
                        "lmb": lmb,
                        "rmb": rmb,
                        "keys": now_down,
                        "last_key": self._last_key,
                        "tap_seq": self._tap_seq,
                    })
            except Exception:
                pass

            time.sleep(0.016)


class ServerMicLipSync:
    """Low-latency Windows microphone capture synced to OBS's active microphone."""

    def __init__(self, on_viseme: Callable[[Dict[str, float]], None]) -> None:
        self._on_viseme = on_viseme
        self._stream = None
        self._lock = threading.Lock()
        self.enabled: bool = True
        self.device: Optional[int] = None  # None = Auto-follow OBS microphone
        self.gain: float = 2.4
        self.threshold: float = 0.0035
        self.obs_muted: bool = False
        self.obs_volume: float = 1.0
        self.obs_hint_name: Optional[str] = None
        self.active_device_index: Optional[int] = None
        self.active_device_name: str = "None"
        self.last_error: Optional[str] = None
        self._last_emit: float = 0.0
        self._last_callback_mono: float = 0.0
        self._smooth_level: float = 0.0

    @staticmethod
    def available_input_names() -> Set[str]:
        if sd is None:
            return set()
        names: Set[str] = set()
        try:
            for d in sd.query_devices():
                if d.get("max_input_channels", 0) > 0 and d.get("hostapi", 99) < 3:
                    nm = d.get("name", "").strip()
                    if nm and nm not in ("Microsoft Sound Mapper - Input", "Primary Sound Capture Driver"):
                        names.add(nm)
        except Exception:
            pass
        return names

    def refresh_audio_backend(self) -> None:
        """Safely reinitialize PortAudio so newly connected/disconnected USB headsets or closed virtual mics update."""
        if sd is None:
            return
        was_enabled = self.enabled
        cur_dev = self.device
        cur_gain = self.gain
        cur_thresh = self.threshold
        self._stop_stream()
        try:
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        if was_enabled:
            self._start_stream(cur_dev)
            self.gain = cur_gain
            self.threshold = cur_thresh

    def is_stream_healthy(self) -> bool:
        if not self.enabled:
            return True
        if self._stream is None:
            return False
        try:
            if not self._stream.active:
                return False
        except Exception:
            return False
        if self._last_callback_mono > 0 and (time.monotonic() - self._last_callback_mono) > 2.5:
            return False
        return True

    @staticmethod
    def list_input_devices() -> List[Dict[str, Any]]:
        if sd is None:
            return []
        out: List[Dict[str, Any]] = []
        try:
            default_in = sd.default.device[0]
        except Exception:
            default_in = -1
        try:
            hostapis = sd.query_hostapis()
            api_names = {i: h.get("name", f"API {i}") for i, h in enumerate(hostapis)}
            seen_names: Set[str] = set()
            devices = list(enumerate(sd.query_devices()))
            # Prefer MME (0) and DirectSound (1) first for clean shared capture, then WASAPI (2)
            devices.sort(key=lambda pair: (pair[1].get("hostapi", 99), pair[0]))
            for idx, dev in devices:
                if dev.get("max_input_channels", 0) <= 0:
                    continue
                h_idx = dev.get("hostapi", 0)
                if h_idx >= 3:  # Skip raw WDM-KS duplicates in dropdown
                    continue
                name = dev.get("name", f"Input {idx}").strip()
                if name in ("Microsoft Sound Mapper - Input", "Primary Sound Capture Driver"):
                    continue
                api_label = api_names.get(h_idx, "")
                # Deduplicate identical device names across MME/DirectSound/WASAPI in UI list
                key = name.lower()
                if key in seen_names:
                    continue
                seen_names.add(key)
                out.append({
                    "index": idx,
                    "name": name,
                    "hostapi": api_label,
                    "samplerate": int(dev.get("default_samplerate", 44100) or 44100),
                    "is_default": idx == default_in,
                })
        except Exception:
            pass
        return out

    def _resolve_candidates(self, device: Optional[int]) -> List[Tuple[int, Dict[str, Any]]]:
        """Return ordered list of candidate (index, dev_dict) to open."""
        if sd is None:
            return []
        all_devs = list(enumerate(sd.query_devices()))
        inputs = [(i, d) for i, d in all_devs if d.get("max_input_channels", 0) > 0]

        target_name: Optional[str] = None
        if device is not None:
            # Explicit device index requested; also gather same-name fallbacks on MME/DirectSound
            match = next(((i, d) for i, d in inputs if i == device), None)
            if match:
                target_name = match[1].get("name", "").strip()
                same_name = [
                    (i, d) for i, d in inputs
                    if i != device and d.get("name", "").strip().lower() == target_name.lower()
                ]
                same_name.sort(key=lambda p: p[1].get("hostapi", 99))
                return [match] + same_name

        # Auto-follow OBS microphone (from valid Lua hint or recent OBS logs)
        valid_hint = (
            self.obs_hint_name
            if (self.obs_hint_name and _is_valid_mic_device_label(self.obs_hint_name))
            else None
        )
        avail_names = {d.get("name", "").strip() for _, d in inputs if d.get("name")}
        obs_name = valid_hint or detect_obs_active_mic_name(avail_names)
        if obs_name:
            obs_low = obs_name.strip().lower()
            exact = [(i, d) for i, d in inputs if d.get("name", "").strip().lower() == obs_low]
            partial = [
                (i, d) for i, d in inputs
                if (obs_low in d.get("name", "").strip().lower() or d.get("name", "").strip().lower() in obs_low)
                and (i, d) not in exact
            ]
            # Sort by hostapi so MME (0) / DirectSound (1) come before WASAPI (2) & WDM-KS (3)
            exact.sort(key=lambda p: p[1].get("hostapi", 99))
            partial.sort(key=lambda p: p[1].get("hostapi", 99))
            if exact or partial:
                return exact + partial

        # Fallback: prefer real physical hardware microphones over virtual loopback cables (Voicemod / VB-Cable),
        # while still keeping system default and virtual devices as secondary fallbacks.
        def _is_virtual(dev_dict: Dict[str, Any]) -> int:
            nm = dev_dict.get("name", "").strip().lower()
            if nm in ("microsoft sound mapper - input", "primary sound capture driver"):
                return 2
            return 1 if any(k in nm for k in _VIRTUAL_CABLE_KEYWORDS) else 0

        try:
            def_in = int(sd.default.device[0])
        except Exception:
            def_in = -1

        ranked = sorted(
            inputs,
            key=lambda p: (
                _is_virtual(p[1]),
                0 if p[0] == def_in else 1,
                p[1].get("hostapi", 99),
                p[0],
            ),
        )
        return ranked

    def configure(
        self,
        enabled: bool,
        device: Optional[int] = None,
        gain: float = 2.4,
        threshold: float = 0.0035,
        force_restart: bool = False,
    ) -> None:
        with self._lock:
            need_restart = force_restart or (enabled != self.enabled) or (device != self.device) or (enabled and self._stream is None)
            self.enabled = enabled
            self.device = device
            self.gain = max(0.2, min(10.0, float(gain)))
            self.threshold = max(0.0005, min(0.15, float(threshold)))

        if need_restart:
            self._stop_stream()
            if enabled and sd is not None:
                self._start_stream(device)
            elif not enabled:
                self.active_device_index = None
                self.active_device_name = "Off"
                self._on_viseme({"aa": 0.0, "ee": 0.0, "oh": 0.0, "ih": 0.0, "level": 0.0})

    def sync_obs_hint(
        self,
        mic_name: Optional[str] = None,
        muted: Optional[bool] = None,
        volume: Optional[float] = None,
    ) -> bool:
        """Update OBS mic device/mute/volume state; returns True if stream changed."""
        changed = False
        need_reopen = False
        with self._lock:
            if muted is not None and bool(muted) != self.obs_muted:
                self.obs_muted = bool(muted)
                changed = True
                if self.obs_muted:
                    self._on_viseme({"aa": 0.0, "ee": 0.0, "oh": 0.0, "ih": 0.0, "level": 0.0})
            if volume is not None:
                v = max(0.0, min(3.0, float(volume)))
                if abs(v - self.obs_volume) > 0.01:
                    self.obs_volume = v
                    changed = True
            if mic_name and mic_name.strip():
                clean = mic_name.strip()
                if _is_valid_mic_device_label(clean) and clean != self.obs_hint_name:
                    self.obs_hint_name = clean
                    changed = True
                    if self.device is None and self.enabled:
                        need_reopen = True

        if need_reopen:
            self.configure(
                enabled=self.enabled,
                device=self.device,
                gain=self.gain,
                threshold=self.threshold,
                force_restart=True,
            )
        return changed or need_reopen

    def _stop_stream(self) -> None:
        st = self._stream
        self._stream = None
        if st is not None:
            try:
                st.stop()
                st.close()
            except Exception:
                pass

    def _start_stream(self, device: Optional[int]) -> None:
        candidates = self._resolve_candidates(device)
        if not candidates:
            self.last_error = "No audio input devices found"
            self.active_device_name = "No Mic Found"
            return

        last_err = None
        for idx, dev_info in candidates:
            sample_rate = int(dev_info.get("default_samplerate", 44100) or 44100)
            channels = min(2, max(1, int(dev_info.get("max_input_channels", 1) or 1)))
            block_size = max(256, int(sample_rate * 0.025))
            dev_name = dev_info.get("name", f"Input {idx}").strip()

            def make_callback(sr: int):
                def callback(indata, frames, time_info, status) -> None:
                    now = time.monotonic()
                    self._last_callback_mono = now
                    if now - self._last_emit < 0.028:  # ~35 Hz WebSocket update rate
                        return
                    self._last_emit = now

                    if self.obs_muted:
                        self._smooth_level = 0.0
                        self._on_viseme({"aa": 0.0, "ee": 0.0, "oh": 0.0, "ih": 0.0, "level": 0.0})
                        return

                    arr = indata.astype(np.float32)
                    if arr.ndim == 2 and arr.shape[1] > 1:
                        ch_rms = np.sqrt(np.mean(arr * arr, axis=0) + 1e-12)
                        best_ch = int(np.argmax(ch_rms))
                        mono = arr[:, best_ch]
                        rms = float(ch_rms[best_ch]) * self.obs_volume
                    else:
                        mono = arr[:, 0] if arr.ndim == 2 else arr
                        rms = float(np.sqrt(np.mean(mono * mono) + 1e-12)) * self.obs_volume

                    if rms <= self.threshold:
                        lvl = 0.0
                    else:
                        # Soft-knee speech curve so both quiet and normal headset mic speech open the mouth cleanly
                        norm = (rms - self.threshold) * 28.0 * self.gain
                        lvl = min(1.0, float(norm ** 0.68))

                    if lvl >= self._smooth_level:
                        self._smooth_level = self._smooth_level * 0.25 + lvl * 0.75  # Fast attack
                    else:
                        self._smooth_level = self._smooth_level * 0.55 + lvl * 0.45  # Smooth release
                    sl = self._smooth_level

                    if sl < 0.02:
                        self._on_viseme({"aa": 0.0, "ee": 0.0, "oh": 0.0, "ih": 0.0, "level": round(sl, 3)})
                        return

                    spec = np.abs(np.fft.rfft(mono))
                    freqs = np.fft.rfftfreq(len(mono), d=1.0 / sr)
                    low_e = float(np.sum(spec[(freqs >= 140) & (freqs < 800)]) + 1e-6)
                    mid_e = float(np.sum(spec[(freqs >= 800) & (freqs < 2200)]) + 1e-6)
                    high_e = float(np.sum(spec[(freqs >= 2200) & (freqs < 4500)]) + 1e-6)
                    total_e = low_e + mid_e + high_e

                    r_low = low_e / total_e
                    r_mid = mid_e / total_e
                    r_high = high_e / total_e

                    if r_high > 0.34:
                        vis = {"aa": 0.0, "ee": round(sl * 0.70, 3), "oh": 0.0, "ih": round(sl * 0.55, 3)}
                    elif r_low > 0.68:
                        vis = {"aa": round(sl * 0.30, 3), "ee": 0.0, "oh": round(sl * 0.88, 3), "ih": 0.0}
                    elif r_mid > 0.42:
                        vis = {"aa": round(sl * 0.60, 3), "ee": round(sl * 0.55, 3), "oh": 0.0, "ih": 0.0}
                    else:
                        vis = {"aa": round(sl * 0.95, 3), "ee": round(sl * 0.18, 3), "oh": 0.0, "ih": 0.0}

                    vis["level"] = round(sl, 3)
                    self._on_viseme(vis)

                return callback

            try:
                st = sd.InputStream(
                    samplerate=sample_rate,
                    blocksize=block_size,
                    device=idx,
                    channels=channels,
                    dtype="float32",
                    callback=make_callback(sample_rate),
                )
                st.start()
                self._stream = st
                self._last_callback_mono = time.monotonic()
                self.active_device_index = idx
                self.active_device_name = dev_name
                self.last_error = None
                return
            except Exception as exc:
                last_err = str(exc)
                continue

        self.last_error = last_err or "Failed to open microphone stream"
        self.active_device_index = None
        self.active_device_name = "Error"
        self._stream = None


class OBSController:
    """Central state hub connecting OBS Browser Source (/obs), OBS Dock (/dock), and Hotkeys."""

    def __init__(self, config_path: Path) -> None:
        self._config_path = config_path
        self._clients: Set[Any] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._lock = threading.Lock()
        self._stop_watcher = threading.Event()
        self._watcher_thread: Optional[threading.Thread] = None
        # Per-action debounce prevents Win32 RegisterHotKey + OBS GetAsyncKeyState + Browser keydown
        # from double-firing on the same physical keypress and canceling toggle_to_neutral back to neutral.
        self._trigger_debounce_sec: float = 0.28
        self._last_expr_trigger_key: str = ""
        self._last_expr_trigger_ts: float = -10.0
        self._last_pose_trigger_key: str = ""
        self._last_pose_trigger_ts: float = -10.0
        self._recording_pause_until: float = 0.0

        saved = self._load_config()
        # Upgrade old unconfigured mic defaults (threshold 0.018 / mic_enabled False) so OBS lip-sync works out of the box
        saved_thresh = float(saved.get("mic_threshold", 0.0035))
        if abs(saved_thresh - 0.018) < 1e-4:
            saved_thresh = 0.0035
        saved_gain = float(saved.get("mic_gain", 2.4))
        if abs(saved_gain - 1.8) < 1e-4:
            saved_gain = 2.4
        saved_mic_en = bool(saved.get("mic_enabled", True))
        if "mic_v2_auto" not in saved:
            saved_mic_en = True

        self.state: Dict[str, Any] = {
            "vrm_url": saved.get("vrm_url", "/api/samples/Suspeeek.vrm"),
            "vrm_name": saved.get("vrm_name", "Suspeeek.vrm"),
            "expression": "neutral",
            "expression_weights": {},
            "pose": saved.get("pose", "apose"),
            "auto_blink": saved.get("auto_blink", True),
            "demo_talk": False,
            "bg_mode": saved.get("bg_mode", "transparent"),
            "camera": saved.get(
                "camera",
                {"preset": "upper", "zoom": 1.0, "offsetX": 0.0, "offsetY": 0.0},
            ),
            "mic": {
                "enabled": saved_mic_en,
                "device": saved.get("mic_device", None),  # None = Auto-follow OBS Mic
                "gain": saved_gain,
                "threshold": saved_thresh,
                "active_device_name": "Initializing...",
                "obs_muted": False,
                "error": None,
            },
            "hotkeys_enabled": saved.get("hotkeys_enabled", True),
            "hotkey_recording": False,
            "toggle_to_neutral": saved.get("toggle_to_neutral", True),
            "keybinds": {**DEFAULT_KEYBINDS, **saved.get("keybinds", {})},
            "hotkey_status": {},
        }

        self.hotkeys = Win32GlobalHotkeys(self._handle_hotkey_action)
        self.mic = ServerMicLipSync(self._handle_mic_viseme)
        self.input_tracker = Win32GlobalInputTracker(self._handle_bongo_input)

    def _load_config(self) -> Dict[str, Any]:
        if self._config_path.is_file():
            try:
                return json.loads(self._config_path.read_text(encoding="utf-8"))
            except Exception:
                return {}
        return {}

    def _sync_mic_runtime_fields(self) -> None:
        with self._lock:
            self.state["mic"]["active_device_name"] = self.mic.active_device_name
            self.state["mic"]["obs_muted"] = self.mic.obs_muted
            self.state["mic"]["error"] = self.mic.last_error

    def save_config(self) -> None:
        with self._lock:
            payload = {
                "mic_v2_auto": True,
                "vrm_url": self.state["vrm_url"],
                "vrm_name": self.state["vrm_name"],
                "pose": self.state["pose"],
                "auto_blink": self.state["auto_blink"],
                "bg_mode": self.state["bg_mode"],
                "camera": self.state["camera"],
                "mic_enabled": self.state["mic"]["enabled"],
                "mic_device": self.state["mic"]["device"],
                "mic_gain": self.state["mic"]["gain"],
                "mic_threshold": self.state["mic"]["threshold"],
                "hotkeys_enabled": self.state["hotkeys_enabled"],
                "toggle_to_neutral": self.state["toggle_to_neutral"],
                "keybinds": self.state["keybinds"],
            }
        try:
            self._config_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        except Exception:
            pass

    def startup(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        st = self.hotkeys.update(self.state["keybinds"], enabled=self.state["hotkeys_enabled"])
        with self._lock:
            self.state["hotkey_status"] = st
            is_bongo = str(self.state.get("pose", "")).lower() in BONGO_POSES

        self.input_tracker.start()
        self.input_tracker.set_active(is_bongo)

        obs_mic = detect_obs_active_mic_name(ServerMicLipSync.available_input_names())
        if obs_mic:
            self.mic.obs_hint_name = obs_mic

        self.mic.configure(
            enabled=bool(self.state["mic"]["enabled"]),
            device=self.state["mic"]["device"],
            gain=float(self.state["mic"]["gain"]),
            threshold=float(self.state["mic"]["threshold"]),
            force_restart=True,
        )
        self._sync_mic_runtime_fields()
        self.save_config()

        self._stop_watcher.clear()
        self._watcher_thread = threading.Thread(target=self._watch_obs_log_loop, name="OBSMicWatcher", daemon=True)
        self._watcher_thread.start()

    def shutdown(self) -> None:
        self._stop_watcher.set()
        self.input_tracker.stop()
        self.hotkeys.update({}, enabled=False)
        self.mic.configure(enabled=False)

    def _watch_obs_log_loop(self) -> None:
        """Auto-follow microphone changes made inside OBS Studio and auto-resume paused Win32 hotkeys."""
        while not self._stop_watcher.wait(2.0):
            try:
                # Auto-resume Win32 hotkeys if a temporary recording pause timed out
                resume_binds = None
                resume_en = False
                with self._lock:
                    if self.state.get("hotkey_recording") and time.monotonic() >= self._recording_pause_until:
                        self.state["hotkey_recording"] = False
                        resume_binds = dict(self.state["keybinds"])
                        resume_en = bool(self.state["hotkeys_enabled"])
                if resume_binds is not None:
                    st = self.hotkeys.update(resume_binds, enabled=resume_en)
                    with self._lock:
                        self.state["hotkey_status"] = st
                    self.broadcast_sync({"type": "state", "state": self.get_state()})

                if not self.state["mic"]["enabled"]:
                    continue

                # Auto-recover if active microphone was unplugged or virtual mic driver closed
                if not self.mic.is_stream_healthy():
                    self.mic.refresh_audio_backend()
                    self._sync_mic_runtime_fields()
                    self.broadcast_sync({"type": "state", "state": self.get_state()})
                    continue

                if self.state["mic"]["device"] is not None:
                    continue
                detected = detect_obs_active_mic_name(ServerMicLipSync.available_input_names())
                if detected and detected != self.mic.obs_hint_name:
                    if self.mic.sync_obs_hint(mic_name=detected):
                        self._sync_mic_runtime_fields()
                        self.broadcast_sync({"type": "state", "state": self.get_state()})
            except Exception:
                pass

    def sync_from_obs_plugin(
        self,
        mic_name: Optional[str] = None,
        muted: Optional[bool] = None,
        volume: Optional[float] = None,
    ) -> Dict[str, Any]:
        if mic_name:
            mic_name = urllib.parse.unquote(mic_name)
        changed = self.mic.sync_obs_hint(mic_name=mic_name, muted=muted, volume=volume)
        self._sync_mic_runtime_fields()
        snap = self.get_state()
        if changed:
            self.broadcast_sync({"type": "state", "state": snap})
        return snap

    async def register_ws(self, ws: Any) -> None:
        self._clients.add(ws)
        self._sync_mic_runtime_fields()
        await ws.send_json({"type": "state", "state": self.get_state()})

    def unregister_ws(self, ws: Any) -> None:
        self._clients.discard(ws)

    def get_state(self) -> Dict[str, Any]:
        self._sync_mic_runtime_fields()
        with self._lock:
            return json.loads(json.dumps(self.state))

    def broadcast_sync(self, message: Dict[str, Any]) -> None:
        loop = self._loop
        if loop is None or not self._clients:
            return
        asyncio.run_coroutine_threadsafe(self.broadcast_async(message), loop)

    async def broadcast_async(self, message: Dict[str, Any]) -> None:
        dead = []
        for ws in list(self._clients):
            try:
                await ws.send_json(message)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._clients.discard(ws)

    def trigger(
        self,
        expression: Optional[str] = None,
        pose: Optional[str] = None,
        toggle: bool = True,
        source: str = "api",
    ) -> Dict[str, Any]:
        now = time.monotonic()
        changed = False
        with self._lock:
            if expression is not None:
                raw_expr = expression.strip().lower()
                if raw_expr in EXPRESSION_PRESETS:
                    # Deduplicate simultaneous triggers (e.g. Win32 WM_HOTKEY + OBS Lua GetAsyncKeyState on one keypress)
                    is_dup = (
                        toggle
                        and raw_expr == self._last_expr_trigger_key
                        and (now - self._last_expr_trigger_ts) < self._trigger_debounce_sec
                    )
                    if not is_dup:
                        self._last_expr_trigger_key = raw_expr
                        self._last_expr_trigger_ts = now
                        expr_key = raw_expr
                        if (
                            toggle
                            and self.state["toggle_to_neutral"]
                            and self.state["expression"] == expr_key
                            and expr_key != "neutral"
                        ):
                            expr_key = "neutral"
                        self.state["expression"] = expr_key
                        self.state["expression_weights"] = dict(EXPRESSION_PRESETS[expr_key])
                        changed = True

            if pose is not None:
                raw_pose = pose.strip().lower()
                if raw_pose in ALL_VALID_POSES:
                    is_dup_pose = (
                        toggle
                        and raw_pose == self._last_pose_trigger_key
                        and (now - self._last_pose_trigger_ts) < self._trigger_debounce_sec
                    )
                    if not is_dup_pose:
                        self._last_pose_trigger_key = raw_pose
                        self._last_pose_trigger_ts = now
                        p_key = raw_pose
                        if toggle and self.state["pose"] == p_key and p_key != "apose":
                            p_key = "apose"
                        self.state["pose"] = p_key
                        self.input_tracker.set_active(p_key in BONGO_POSES)
                        changed = True

            snap = json.loads(json.dumps(self.state))

        if changed:
            self.broadcast_sync({"type": "state", "state": snap})
        return snap

    def update_state(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        rebind_hotkeys = False
        reconf_mic = False

        with self._lock:
            for k in ("vrm_url", "vrm_name", "pose", "auto_blink", "demo_talk", "bg_mode", "toggle_to_neutral"):
                if k in patch:
                    if k == "pose":
                        pv = str(patch[k]).strip().lower()
                        if pv in ALL_VALID_POSES:
                            self.state["pose"] = pv
                    else:
                        self.state[k] = patch[k]
            cur_pose = str(self.state.get("pose", "apose")).lower()

            if "expression" in patch:
                ek = str(patch["expression"]).lower()
                if ek in EXPRESSION_PRESETS:
                    self.state["expression"] = ek
                    self.state["expression_weights"] = dict(EXPRESSION_PRESETS[ek])

            if "expression_weights" in patch and isinstance(patch["expression_weights"], dict):
                self.state["expression_weights"] = {
                    str(k): float(v) for k, v in patch["expression_weights"].items()
                }

            if "camera" in patch and isinstance(patch["camera"], dict):
                self.state["camera"].update(patch["camera"])

            if "mic" in patch and isinstance(patch["mic"], dict):
                self.state["mic"].update(patch["mic"])
                reconf_mic = True

            if "hotkeys_enabled" in patch:
                self.state["hotkeys_enabled"] = bool(patch["hotkeys_enabled"])
                rebind_hotkeys = True

            if "hotkey_recording" in patch:
                rec = bool(patch["hotkey_recording"])
                self.state["hotkey_recording"] = rec
                pause_sec = float(patch.get("recording_timeout_sec", 45.0))
                self._recording_pause_until = (time.monotonic() + max(5.0, min(120.0, pause_sec))) if rec else 0.0
                rebind_hotkeys = True

            if "keybinds" in patch and isinstance(patch["keybinds"], dict):
                self.state["keybinds"].update({str(k): str(v) for k, v in patch["keybinds"].items()})
                rebind_hotkeys = True

            kb_copy = dict(self.state["keybinds"])
            hk_en = bool(self.state["hotkeys_enabled"]) and not bool(self.state.get("hotkey_recording", False))
            is_rec = bool(self.state.get("hotkey_recording", False))
            mic_cfg = dict(self.state["mic"])

        self.input_tracker.set_active(cur_pose in BONGO_POSES)

        if rebind_hotkeys:
            st = self.hotkeys.update(kb_copy, enabled=hk_en)
            if not is_rec:
                with self._lock:
                    self.state["hotkey_status"] = st

        if reconf_mic:
            self.mic.configure(
                enabled=bool(mic_cfg.get("enabled", True)),
                device=mic_cfg.get("device"),
                gain=float(mic_cfg.get("gain", 2.4)),
                threshold=float(mic_cfg.get("threshold", 0.0035)),
            )
            self._sync_mic_runtime_fields()

        self.save_config()
        snap = self.get_state()
        self.broadcast_sync({"type": "state", "state": snap})
        return snap

    def _handle_hotkey_action(self, action: str) -> None:
        if action.startswith("expr:"):
            self.trigger(expression=action.split(":", 1)[1], toggle=True, source="win32")
        elif action.startswith("pose:"):
            self.trigger(pose=action.split(":", 1)[1], toggle=True, source="win32")

    def _handle_mic_viseme(self, vis: Dict[str, float]) -> None:
        self.broadcast_sync({"type": "audio", "visemes": vis})

    def _handle_bongo_input(self, payload: Dict[str, Any]) -> None:
        self.broadcast_sync(payload)
