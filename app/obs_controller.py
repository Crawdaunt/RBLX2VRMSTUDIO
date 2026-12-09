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
    **{f"F{i}": 0x6F + i for i in range(1, 13)},
    **{f"NUMPAD{d}": 0x60 + d for d in range(10)},
    "SPACE": 0x20,
    "TAB": 0x09,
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


def detect_obs_active_mic_name() -> Optional[str]:
    """Read the latest OBS Studio log file to detect which WASAPI microphone OBS initialized most recently."""
    appdata = os.environ.get("APPDATA")
    if not appdata:
        return None
    logs_dir = Path(appdata) / "obs-studio" / "logs"
    if not logs_dir.is_dir():
        return None
    try:
        log_files = sorted(logs_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not log_files:
            return None
        txt = log_files[0].read_text(encoding="utf-8", errors="replace")
        matches = _WASAPI_LOG_RE.findall(txt)
        input_matches = [
            dev_name.strip()
            for dev_name, src_name in matches
            if not any(w in src_name.lower() for w in ("desktop", "output", "speaker"))
            and not dev_name.lower().startswith("speakers")
            and not dev_name.lower().startswith("headphones")
        ]
        if input_matches:
            return input_matches[-1]
    except Exception:
        pass
    return None


def parse_hotkey_combo(combo: str) -> Optional[Tuple[int, int]]:
    """Parse a human-readable hotkey like 'Alt+2' or 'Ctrl+Shift+F5' into (modifiers, vk)."""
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
            key_norm = part.replace("DIGIT", "").replace("KEY", "")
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
        self._smooth_level: float = 0.0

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

        # Auto-follow OBS microphone (from Lua hint or latest OBS log)
        obs_name = self.obs_hint_name or detect_obs_active_mic_name()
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

        # Fallback to system default input
        try:
            def_in = int(sd.default.device[0])
            def_match = [(i, d) for i, d in inputs if i == def_in]
        except Exception:
            def_match = []
        rest = [(i, d) for i, d in inputs if (i, d) not in def_match]
        rest.sort(key=lambda p: p[1].get("hostapi", 99))
        return def_match + rest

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
                if clean != self.obs_hint_name:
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
            "toggle_to_neutral": saved.get("toggle_to_neutral", True),
            "keybinds": {**DEFAULT_KEYBINDS, **saved.get("keybinds", {})},
            "hotkey_status": {},
        }

        self.hotkeys = Win32GlobalHotkeys(self._handle_hotkey_action)
        self.mic = ServerMicLipSync(self._handle_mic_viseme)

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

        obs_mic = detect_obs_active_mic_name()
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
        self.hotkeys.update({}, enabled=False)
        self.mic.configure(enabled=False)

    def _watch_obs_log_loop(self) -> None:
        """Auto-follow microphone changes made inside OBS Studio (Mic/Aux or Audio Input Capture)."""
        while not self._stop_watcher.wait(2.0):
            try:
                if not self.state["mic"]["enabled"] or self.state["mic"]["device"] is not None:
                    continue
                detected = detect_obs_active_mic_name()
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
    ) -> Dict[str, Any]:
        with self._lock:
            if expression is not None:
                expr_key = expression.strip().lower()
                if expr_key in EXPRESSION_PRESETS:
                    if toggle and self.state["toggle_to_neutral"] and self.state["expression"] == expr_key and expr_key != "neutral":
                        expr_key = "neutral"
                    self.state["expression"] = expr_key
                    self.state["expression_weights"] = dict(EXPRESSION_PRESETS[expr_key])

            if pose is not None:
                p_key = pose.strip().lower()
                if p_key in ("apose", "tpose", "wave", "bounce"):
                    if toggle and self.state["pose"] == p_key and p_key != "apose":
                        p_key = "apose"
                    self.state["pose"] = p_key

            snap = json.loads(json.dumps(self.state))

        self.broadcast_sync({"type": "state", "state": snap})
        return snap

    def update_state(self, patch: Dict[str, Any]) -> Dict[str, Any]:
        rebind_hotkeys = False
        reconf_mic = False

        with self._lock:
            for k in ("vrm_url", "vrm_name", "pose", "auto_blink", "demo_talk", "bg_mode", "toggle_to_neutral"):
                if k in patch:
                    self.state[k] = patch[k]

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

            if "keybinds" in patch and isinstance(patch["keybinds"], dict):
                self.state["keybinds"].update({str(k): str(v) for k, v in patch["keybinds"].items()})
                rebind_hotkeys = True

            kb_copy = dict(self.state["keybinds"])
            hk_en = bool(self.state["hotkeys_enabled"])
            mic_cfg = dict(self.state["mic"])

        if rebind_hotkeys:
            st = self.hotkeys.update(kb_copy, enabled=hk_en)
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
            self.trigger(expression=action.split(":", 1)[1], toggle=True)
        elif action.startswith("pose:"):
            self.trigger(pose=action.split(":", 1)[1], toggle=True)

    def _handle_mic_viseme(self, vis: Dict[str, float]) -> None:
        self.broadcast_sync({"type": "audio", "visemes": vis})
