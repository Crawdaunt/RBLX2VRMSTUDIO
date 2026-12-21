// OBS Custom Browser Dock & Keybind Controller

const MAIN_EXPRESSIONS = [
  { id: 'neutral',   name: 'Neutral :3',    sub: 'Default cat face' },
  { id: 'joy',       name: 'Joy ^w^',       sub: 'Happy smile' },
  { id: 'fun',       name: 'Fun Blep',      sub: 'Relaxed :3 tongue' },
  { id: 'angry',     name: 'Angry >:3',     sub: 'Furrowed brows' },
  { id: 'sorrow',    name: 'Sorrow ;_;',    sub: 'Sad expression' },
  { id: 'wink_l',    name: 'Wink Left',     sub: 'Left eye wink' },
  { id: 'wink_r',    name: 'Wink Right',    sub: 'Right eye wink' },
  { id: 'surprised', name: 'Surprised :o',  sub: 'Open O mouth' },
];

const EXTRA_EXPRESSIONS = [
  { id: 'blink',   name: 'Eyes Closed', sub: 'Full blink hold' },
  { id: 'mouth_a', name: 'Mouth A',     sub: 'Wide :3 open' },
  { id: 'mouth_i', name: 'Mouth I',     sub: 'Wide grin' },
  { id: 'mouth_u', name: 'Mouth U',     sub: 'Small U loop' },
  { id: 'mouth_e', name: 'Mouth E',     sub: 'Half-open :3' },
];

const POSES = [
  { id: 'apose',      name: 'VTuber Idle',   sub: 'Breathing A-pose' },
  { id: 'wave',       name: 'Wave Hello',    sub: 'Left hand wave' },
  { id: 'bounce',     name: 'Happy Bounce',  sub: 'Upbeat sway' },
  { id: 'tpose',      name: 'T-Pose',        sub: 'Rest calibration' },
  { id: 'bongo',      name: 'Bongo Gamer',   sub: 'Mouse + Key tap desk' },
  { id: 'bongo_peek', name: 'Bongo Peek :3', sub: 'Low cat peek + keys' },
  { id: 'bongo_hype', name: 'Bongo Dual-Tap', sub: 'Fast gamer bongo' },
];

const DEFAULT_KEYBINDS = {
  'expr:neutral': 'Alt+1',
  'expr:joy': 'Alt+2',
  'expr:fun': 'Alt+3',
  'expr:angry': 'Alt+4',
  'expr:sorrow': 'Alt+5',
  'expr:wink_l': 'Alt+6',
  'expr:wink_r': 'Alt+7',
  'expr:surprised': 'Alt+8',
  'pose:wave': 'Alt+9',
  'pose:bounce': 'Alt+0',
};

let state = {
  vrm_url: '/api/samples/Suspeeek.vrm',
  expression: 'neutral',
  pose: 'apose',
  auto_blink: true,
  demo_talk: false,
  bg_mode: 'transparent',
  camera: { preset: 'upper', zoom: 1.0, offsetX: 0.0, offsetY: 0.0 },
  mic: { enabled: false, device: null, gain: 1.8, threshold: 0.018 },
  hotkeys_enabled: true,
  toggle_to_neutral: true,
  keybinds: { ...DEFAULT_KEYBINDS },
  hotkey_status: {},
};

let bindEditMode = false;
let recordingAction = null; // e.g. 'expr:joy' or 'pose:wave'
let ws = null;

// Populate URLs dynamically based on host
document.getElementById('url-obs').value = `${window.location.origin}/obs`;
document.getElementById('url-dock').value = `${window.location.origin}/dock`;

// Build pads
const padElements = {}; // action -> { btn, badge }

function createPadGrid(containerId, items, prefix) {
  const container = document.getElementById(containerId);
  container.innerHTML = '';
  for (const item of items) {
    const action = `${prefix}:${item.id}`;
    const btn = document.createElement('button');
    btn.className = 'expr-pad';
    btn.dataset.action = action;
    btn.title = 'Click to trigger • Right-click (or use Edit Keybinds) to set keybind';
    btn.innerHTML = `
      <div class="pad-top">
        <span class="pad-name">${item.name}</span>
        <span class="kb-badge unbound">—</span>
      </div>
      <span class="pad-sub">${item.sub}</span>
    `;
    const badge = btn.querySelector('.kb-badge');
    padElements[action] = { btn, badge, item, prefix };

    btn.addEventListener('click', () => {
      if (bindEditMode) {
        startRecording(action);
        return;
      }
      if (prefix === 'expr') {
        sendTrigger({ expression: item.id, toggle: true });
      } else {
        sendTrigger({ pose: item.id, toggle: true });
      }
    });

    btn.addEventListener('contextmenu', (e) => {
      e.preventDefault();
      if (!bindEditMode) {
        bindEditMode = true;
        updateBindModeUI();
      }
      startRecording(action);
    });

    container.appendChild(btn);
  }
}

createPadGrid('expr-grid', MAIN_EXPRESSIONS, 'expr');
createPadGrid('viseme-grid', EXTRA_EXPRESSIONS, 'expr');
createPadGrid('pose-grid', POSES, 'pose');

function startRecording(action) {
  recordingAction = action;
  sendPatch({ hotkey_recording: true, recording_timeout_sec: 45 });
  renderState();
}

function updateBindModeUI() {
  const btn = document.getElementById('btn-bind-mode');
  const banner = document.getElementById('bind-banner');
  btn.textContent = bindEditMode ? 'Done Binding' : 'Edit Keybinds';
  btn.classList.toggle('active-pill', bindEditMode);
  banner.classList.toggle('hidden', !bindEditMode);
  if (!bindEditMode && recordingAction) {
    recordingAction = null;
    sendPatch({ hotkey_recording: false });
  }
  renderState();
}

document.getElementById('btn-bind-mode').addEventListener('click', () => {
  bindEditMode = !bindEditMode;
  updateBindModeUI();
});

// --- Communication Helpers ---
async function sendPatch(patch) {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'patch', patch }));
    return;
  }
  const r = await fetch('/api/obs/state', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  const d = await r.json();
  if (d.state) {
    state = d.state;
    renderState();
  }
}

async function sendTrigger(payload) {
  const withSource = { source: 'dock', ...payload };
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: 'trigger', ...withSource }));
    return;
  }
  const r = await fetch('/api/obs/trigger', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(withSource),
  });
  const d = await r.json();
  if (d.state) {
    state = d.state;
    renderState();
  }
}

// --- Render UI from State ---
function renderState() {
  const kb = state.keybinds || {};
  const hkStatus = state.hotkey_status || {};

  for (const [action, entry] of Object.entries(padElements)) {
    const isActive =
      (entry.prefix === 'expr' && state.expression === entry.item.id) ||
      (entry.prefix === 'pose' && state.pose === entry.item.id);
    const isRec = recordingAction === action;

    entry.btn.classList.toggle('active', isActive);
    entry.btn.classList.toggle('recording', isRec);

    const combo = kb[action] || '';
    if (isRec) {
      entry.badge.textContent = 'Press key...';
      entry.badge.className = 'kb-badge';
    } else if (!combo) {
      entry.badge.textContent = 'None';
      entry.badge.className = 'kb-badge unbound';
    } else {
      const conflict = state.hotkeys_enabled && hkStatus[action] === false;
      entry.badge.textContent = conflict ? `${combo} !` : combo;
      entry.badge.className = conflict ? 'kb-badge conflict' : 'kb-badge';
    }
  }

  document.getElementById('active-readout').textContent = `${state.expression} • ${state.pose}`;
  const bongoLbl = document.getElementById('bongo-input-readout');
  if (bongoLbl && !['bongo', 'bongo_peek', 'bongo_hype'].includes(state.pose)) {
    bongoLbl.textContent = 'Bongo Mouse/Key Tracker: Standby (Select a Bongo pose to track mouse + keys globally)';
    bongoLbl.style.color = 'var(--muted)';
  }
  document.getElementById('chk-global-hk').checked = Boolean(state.hotkeys_enabled);
  document.getElementById('chk-toggle-neutral').checked = Boolean(state.toggle_to_neutral);

  // Hotkey registration summary
  const boundActions = Object.entries(kb).filter(([, v]) => v && v.trim());
  const okCount = boundActions.filter(([k]) => hkStatus[k] !== false).length;
  const hkSummary = document.getElementById('hk-summary');
  if (state.hotkey_recording) {
    hkSummary.textContent = 'Recording keybind — press any key combo now (Win32 capture paused)';
  } else if (!state.hotkeys_enabled) {
    hkSummary.textContent = 'Global Win32 hotkeys paused (browser/OBS Lua hotkeys still work)';
  } else {
    hkSummary.textContent = `${okCount}/${boundActions.length} global hotkeys registered in Windows`;
  }

  // Mic & Idle controls
  const micOn = Boolean(state.mic?.enabled);
  const btnMic = document.getElementById('btn-mic-toggle');
  btnMic.textContent = micOn ? 'Mic Lip-Sync: ON' : 'Mic Lip-Sync: OFF';
  btnMic.classList.toggle('active-pill', micOn);
  if (!micOn) {
    document.getElementById('vu-fill').style.width = '0%';
  }

  const btnBlink = document.getElementById('btn-blink-toggle');
  btnBlink.textContent = state.auto_blink ? 'Auto-Blink: ON' : 'Auto-Blink: OFF';
  btnBlink.classList.toggle('active-pill', Boolean(state.auto_blink));

  const btnDemo = document.getElementById('btn-demo-talk');
  btnDemo.textContent = state.demo_talk ? 'Demo Talk (:3 Cycle): ON' : 'Demo Talk (:3 Cycle): OFF';
  btnDemo.classList.toggle('active-pill', Boolean(state.demo_talk));

  const gain = Number(state.mic?.gain ?? 2.4);
  document.getElementById('rng-gain').value = gain;
  document.getElementById('lbl-gain').textContent = `${gain.toFixed(1)}x`;

  const thresh = Number(state.mic?.threshold ?? 0.0035);
  const rngThresh = document.getElementById('rng-thresh');
  if (rngThresh) {
    rngThresh.value = thresh;
    document.getElementById('lbl-thresh').textContent = thresh.toFixed(3);
  }

  const micLbl = document.getElementById('mic-active-lbl');
  if (micLbl) {
    if (!micOn) {
      micLbl.textContent = 'Lip-Sync Off';
      micLbl.style.color = 'var(--muted)';
    } else if (state.mic?.error) {
      micLbl.textContent = `Err: ${state.mic.error}`;
      micLbl.style.color = 'var(--danger)';
    } else if (state.mic?.obs_muted) {
      micLbl.textContent = 'Muted in OBS';
      micLbl.style.color = 'var(--warn)';
    } else {
      micLbl.textContent = `Active: ${state.mic?.active_device_name || 'OBS Mic'}`;
      micLbl.style.color = 'var(--success)';
    }
  }

  const selMic = document.getElementById('sel-mic');
  if (selMic.options.length > 0) {
    const devVal = state.mic?.device === null || state.mic?.device === undefined ? '' : String(state.mic.device);
    selMic.value = devVal;
  }

  // Camera & background
  const cam = state.camera || { preset: 'upper', zoom: 1.0, offsetX: 0, offsetY: 0 };
  document.querySelectorAll('.cam-preset-btn').forEach((b) => {
    b.classList.toggle('active-pill', b.dataset.preset === cam.preset);
  });
  document.getElementById('rng-zoom').value = cam.zoom ?? 1.0;
  document.getElementById('lbl-zoom').textContent = Number(cam.zoom ?? 1.0).toFixed(2);
  document.getElementById('rng-offy').value = cam.offsetY ?? 0.0;
  document.getElementById('lbl-offy').textContent = Number(cam.offsetY ?? 0.0).toFixed(2);
  document.getElementById('rng-offx').value = cam.offsetX ?? 0.0;
  document.getElementById('lbl-offx').textContent = Number(cam.offsetX ?? 0.0).toFixed(2);

  document.getElementById('sel-bg').value = state.bg_mode || 'transparent';

  const selModel = document.getElementById('sel-model');
  if (selModel.options.length > 0 && state.vrm_url) {
    selModel.value = state.vrm_url;
  }
}

// --- Keybind Recorder & Direct Keyboard Trigger ---
const CODE_TO_KEY = {
  Space: 'SPACE',
  Tab: 'TAB',
  Enter: 'ENTER',
  NumpadEnter: 'ENTER',
  CapsLock: 'CAPSLOCK',
  ScrollLock: 'SCROLLLOCK',
  Pause: 'PAUSE',
  ArrowUp: 'UP',
  ArrowDown: 'DOWN',
  ArrowLeft: 'LEFT',
  ArrowRight: 'RIGHT',
  Home: 'HOME',
  End: 'END',
  PageUp: 'PAGEUP',
  PageDown: 'PAGEDOWN',
  Insert: 'INSERT',
  Delete: 'DELETE',
  Minus: 'MINUS',
  Equal: 'EQUAL',
  BracketLeft: 'BRACKETLEFT',
  BracketRight: 'BRACKETRIGHT',
  Backslash: 'BACKSLASH',
  Semicolon: 'SEMICOLON',
  Quote: 'QUOTE',
  Comma: 'COMMA',
  Period: 'PERIOD',
  Slash: 'SLASH',
  Backquote: 'BACKQUOTE',
  NumpadAdd: 'NUMPADADD',
  NumpadSubtract: 'NUMPADSUBTRACT',
  NumpadMultiply: 'NUMPADMULTIPLY',
  NumpadDivide: 'NUMPADDIVIDE',
  NumpadDecimal: 'NUMPADDECIMAL',
};

function parseEventToCombo(e) {
  if (['Alt', 'Control', 'Shift', 'Meta'].includes(e.key)) return null;
  const parts = [];
  if (e.ctrlKey) parts.push('Ctrl');
  if (e.altKey) parts.push('Alt');
  if (e.shiftKey) parts.push('Shift');
  if (e.metaKey) parts.push('Win');

  let base = null;
  if (e.code.startsWith('Digit')) base = e.code.slice(5);
  else if (e.code.startsWith('Key')) base = e.code.slice(3).toUpperCase();
  else if (/^F([1-9]|1[0-9]|2[0-4])$/.test(e.code)) base = e.code;
  else if (/^Numpad[0-9]$/.test(e.code)) base = e.code.toUpperCase();
  else if (CODE_TO_KEY[e.code]) base = CODE_TO_KEY[e.code];

  if (!base) return null;
  parts.push(base);
  return parts.join('+');
}

window.addEventListener('keydown', (e) => {
  if (e.repeat) return;
  if (recordingAction) {
    e.preventDefault();
    e.stopPropagation();

    if (e.code === 'Escape') {
      recordingAction = null;
      sendPatch({ hotkey_recording: false });
      renderState();
      return;
    }
    if (e.code === 'Backspace' || e.code === 'Delete') {
      const targetAct = recordingAction;
      recordingAction = null;
      sendPatch({ keybinds: { [targetAct]: '' }, hotkey_recording: false });
      return;
    }

    const combo = parseEventToCombo(e);
    if (!combo) return;

    // Remove duplicate binding from any other action
    const updatedBinds = { ...(state.keybinds || {}) };
    for (const [act, existing] of Object.entries(updatedBinds)) {
      if (act !== recordingAction && existing && existing.toUpperCase() === combo.toUpperCase()) {
        updatedBinds[act] = '';
      }
    }
    updatedBinds[recordingAction] = combo;
    recordingAction = null;
    sendPatch({ keybinds: updatedBinds, hotkey_recording: false });
    return;
  }

  // Ignore if typing inside an input/select
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;

  const combo = parseEventToCombo(e);
  if (!combo) return;
  for (const [action, bound] of Object.entries(state.keybinds || {})) {
    if (bound && bound.toUpperCase() === combo.toUpperCase()) {
      e.preventDefault();
      const [kind, val] = action.split(':');
      sendTrigger({
        expression: kind === 'expr' ? val : null,
        pose: kind === 'pose' ? val : null,
        toggle: true,
      });
      break;
    }
  }
});

// --- Controls Wiring ---
document.getElementById('chk-global-hk').addEventListener('change', (e) => {
  sendPatch({ hotkeys_enabled: e.target.checked });
});

document.getElementById('chk-toggle-neutral').addEventListener('change', (e) => {
  sendPatch({ toggle_to_neutral: e.target.checked });
});

document.getElementById('btn-reset-binds').addEventListener('click', () => {
  const cleared = {};
  for (const k of Object.keys(padElements)) cleared[k] = DEFAULT_KEYBINDS[k] || '';
  sendPatch({ keybinds: cleared });
});

document.getElementById('btn-mic-toggle').addEventListener('click', () => {
  sendPatch({ mic: { enabled: !state.mic?.enabled } });
});

document.getElementById('btn-blink-toggle').addEventListener('click', () => {
  sendPatch({ auto_blink: !state.auto_blink });
});

document.getElementById('btn-demo-talk').addEventListener('click', () => {
  sendPatch({ demo_talk: !state.demo_talk });
});

document.getElementById('sel-mic').addEventListener('change', (e) => {
  const val = e.target.value === '' ? null : Number(e.target.value);
  sendPatch({ mic: { device: val } });
});

document.getElementById('rng-gain').addEventListener('input', (e) => {
  const g = parseFloat(e.target.value);
  document.getElementById('lbl-gain').textContent = `${g.toFixed(1)}x`;
  sendPatch({ mic: { gain: g } });
});

const rngThreshEl = document.getElementById('rng-thresh');
if (rngThreshEl) {
  rngThreshEl.addEventListener('input', (e) => {
    const th = parseFloat(e.target.value);
    document.getElementById('lbl-thresh').textContent = th.toFixed(3);
    sendPatch({ mic: { threshold: th } });
  });
}

document.querySelectorAll('.cam-preset-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    sendPatch({ camera: { preset: btn.dataset.preset, zoom: 1.0, offsetX: 0.0, offsetY: 0.0 } });
  });
});

document.getElementById('btn-reset-cam').addEventListener('click', () => {
  sendPatch({ camera: { preset: 'upper', zoom: 1.0, offsetX: 0.0, offsetY: 0.0 } });
});

document.getElementById('rng-zoom').addEventListener('input', (e) => {
  const v = parseFloat(e.target.value);
  document.getElementById('lbl-zoom').textContent = v.toFixed(2);
  sendPatch({ camera: { zoom: v } });
});

document.getElementById('rng-offy').addEventListener('input', (e) => {
  const v = parseFloat(e.target.value);
  document.getElementById('lbl-offy').textContent = v.toFixed(2);
  sendPatch({ camera: { offsetY: v } });
});

document.getElementById('rng-offx').addEventListener('input', (e) => {
  const v = parseFloat(e.target.value);
  document.getElementById('lbl-offx').textContent = v.toFixed(2);
  sendPatch({ camera: { offsetX: v } });
});

document.getElementById('sel-bg').addEventListener('change', (e) => {
  sendPatch({ bg_mode: e.target.value });
});

document.getElementById('sel-model').addEventListener('change', (e) => {
  const opt = e.target.selectedOptions[0];
  sendPatch({
    vrm_url: e.target.value,
    vrm_name: opt?.dataset?.filename || 'avatar.vrm',
  });
});

document.querySelectorAll('.copy-btn').forEach((btn) => {
  btn.addEventListener('click', async () => {
    const inp = document.getElementById(btn.dataset.target);
    try {
      await navigator.clipboard.writeText(inp.value);
      const old = btn.textContent;
      btn.textContent = 'Copied!';
      setTimeout(() => { btn.textContent = old; }, 1100);
    } catch (_) {
      inp.select();
      document.execCommand('copy');
    }
  });
});

function populateMicDropdown(micResp) {
  const selMic = document.getElementById('sel-mic');
  const obsHint = micResp.obs_detected_mic ? ` (${micResp.obs_detected_mic})` : '';
  selMic.innerHTML = `<option value="">★ Auto-Follow OBS Microphone${obsHint}</option>`;
  for (const d of micResp.devices || []) {
    const opt = document.createElement('option');
    opt.value = String(d.index);
    opt.textContent = d.name;
    selMic.appendChild(opt);
  }
}

const btnRefreshMics = document.getElementById('btn-refresh-mics');
if (btnRefreshMics) {
  btnRefreshMics.addEventListener('click', async () => {
    btnRefreshMics.disabled = true;
    const oldTxt = btnRefreshMics.textContent;
    btnRefreshMics.textContent = 'Scanning...';
    try {
      const micResp = await fetch('/api/obs/mics?refresh=true').then((r) => r.json());
      populateMicDropdown(micResp);
      if (micResp.state) {
        state = micResp.state;
      }
      renderState();
    } catch (err) {
      console.error('Mic refresh failed:', err);
    } finally {
      btnRefreshMics.textContent = oldTxt;
      btnRefreshMics.disabled = false;
    }
  });
}
// --- Populate Microphones, Models & Initial State ---
async function initMetadata() {
  try {
    const [stResp, micResp, modResp] = await Promise.all([
      fetch('/api/obs/state').then((r) => r.json()),
      fetch('/api/obs/mics').then((r) => r.json()),
      fetch('/api/obs/models').then((r) => r.json()),
    ]);

    if (stResp.lua_plugin_path) {
      document.getElementById('path-lua').value = stResp.lua_plugin_path;
    }

    populateMicDropdown(micResp);

    const selModel = document.getElementById('sel-model');
    selModel.innerHTML = '';
    for (const m of modResp.models || []) {
      const opt = document.createElement('option');
      opt.value = m.url;
      opt.dataset.filename = m.filename;
      opt.textContent = m.name;
      selModel.appendChild(opt);
    }

    if (stResp.state) {
      state = stResp.state;
      renderState();
    }
  } catch (err) {
    console.error('Init metadata failed:', err);
  }
}

// --- WebSocket Live Sync ---
function connectWS() {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  const dot = document.getElementById('ws-dot');
  const txt = document.getElementById('ws-text');

  ws = new WebSocket(`${proto}//${window.location.host}/ws/obs`);

  ws.addEventListener('open', () => {
    dot.style.background = '#34d399';
    txt.textContent = 'OBS Synced';
  });

  ws.addEventListener('message', (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'state' && msg.state) {
        state = msg.state;
        renderState();
      } else if (msg.type === 'audio' && msg.visemes) {
        const pct = Math.min(100, Math.round((msg.visemes.level || 0) * 100));
        document.getElementById('vu-fill').style.width = `${pct}%`;
      } else if (msg.type === 'input') {
        const lbl = document.getElementById('bongo-input-readout');
        if (lbl) {
          const keysTxt = (msg.keys && msg.keys.length) ? msg.keys.join('+') : (msg.last_key || 'Idle');
          const clkTxt = msg.lmb ? 'LMB ' : (msg.rmb ? 'RMB ' : '');
          lbl.textContent = `Bongo Tracker: Mouse (${Number(msg.mx).toFixed(2)}, ${Number(msg.my).toFixed(2)}) ${clkTxt}• Key: ${keysTxt}`;
          lbl.style.color = 'var(--cyan)';
        }
      } else if (msg.type === 'reload' && (!msg.target || msg.target === 'all' || msg.target === 'dock')) {
        window.location.reload();
      }
    } catch (_) {}
  });

  ws.addEventListener('close', () => {
    dot.style.background = '#f87171';
    txt.textContent = 'Reconnecting';
    setTimeout(connectWS, 1500);
  });

  ws.addEventListener('error', () => {
    try { ws.close(); } catch (_) {}
  });
}

initMetadata().then(connectWS);
