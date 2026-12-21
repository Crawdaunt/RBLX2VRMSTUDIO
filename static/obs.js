import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '@pixiv/three-vrm';
import { BONGO_POSES, BongoDeskRig } from '/static/tracking/bongo_desk.js?v=2.4.4';

const params = new URLSearchParams(window.location.search);
if (params.get('preview') === '1') {
  document.body.classList.add('checker-preview');
}

const canvas = document.getElementById('obs-canvas');
const renderer = new THREE.WebGLRenderer({
  canvas,
  antialias: true,
  alpha: true,
  premultipliedAlpha: false,
  powerPreference: 'high-performance',
});
renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;
renderer.setClearColor(0x000000, 0);

const scene = new THREE.Scene();
const camera = new THREE.PerspectiveCamera(32, 1, 0.05, 50);
const bongoDesk = new BongoDeskRig(scene);

// Clean VTuber stream lighting (matches studio MToon look without floor grid)
const hemi = new THREE.HemisphereLight(0xdbeafe, 0x1e293b, 1.3);
scene.add(hemi);
const keyLight = new THREE.DirectionalLight(0xffffff, 1.7);
keyLight.position.set(1.5, 2.5, 2.5);
scene.add(keyLight);
const rimLight = new THREE.DirectionalLight(0x818cf8, 0.75);
rimLight.position.set(-2.0, 1.8, -2.0);
scene.add(rimLight);

function resize() {
  const w = window.innerWidth || 1280;
  const h = window.innerHeight || 720;
  renderer.setSize(w, h, false);
  camera.aspect = w / Math.max(1, h);
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', resize);
resize();

// --- State synced from /ws/obs ---
const ALL_EXPR_KEYS = [
  'blink', 'blinkLeft', 'blinkRight',
  'aa', 'ih', 'ou', 'ee', 'oh',
  'happy', 'relaxed', 'angry', 'sad',
];

let currentVrm = null;
let loadedVrmUrl = null;
let loadingVrmUrl = null;
let restHipsY = null;
const smoothedBones = {};
const smoothedExpr = {};
for (const k of ALL_EXPR_KEYS) smoothedExpr[k] = 0;

let obsState = {
  vrm_url: '/api/samples/Suspeeek.vrm',
  expression: 'neutral',
  expression_weights: {},
  pose: 'apose',
  auto_blink: true,
  demo_talk: false,
  bg_mode: 'transparent',
  camera: { preset: 'upper', zoom: 1.0, offsetX: 0.0, offsetY: 0.0 },
  keybinds: {},
};

let micVisemes = { aa: 0, ee: 0, oh: 0, ih: 0, level: 0 };
let lastAudioTime = 0;

let mocapState = { active: false, bones: {}, hip: [0, 0, 0], expr: {} };
let lastMocapTime = 0;
const _tmpMocapQuat = new THREE.Quaternion();
const _identityQuat = new THREE.Quaternion(0, 0, 0, 1);

let bongoInputState = {
  mx: 0,
  my: 0,
  lmb: false,
  rmb: false,
  keys: [],
  last_key: '',
  tap_seq: 0,
};
let lastWinInputTime = 0;
const localHeldKeys = new Set();

// Camera presets (base position & lookAt target before zoom/offsets)
const CAM_PRESETS = {
  upper: { pos: [0.0, 1.18, 1.92], target: [0.0, 1.12, 0.0] },
  face:  { pos: [0.0, 1.35, 1.06], target: [0.0, 1.31, 0.0] },
  full:  { pos: [0.0, 0.96, 3.35], target: [0.0, 0.82, 0.0] },
  bongo: { pos: [0.0, 1.34, 1.98], target: [0.0, 1.12, 0.14] },
};

const camCurPos = new THREE.Vector3(0.0, 1.18, 1.92);
const camCurTarget = new THREE.Vector3(0.0, 1.12, 0.0);
camera.position.copy(camCurPos);
camera.lookAt(camCurTarget);

function applyBackground(bgMode) {
  if (bgMode === 'green') {
    document.body.classList.remove('checker-preview');
    renderer.setClearColor(0x00ff00, 1);
  } else if (bgMode === 'blue') {
    document.body.classList.remove('checker-preview');
    renderer.setClearColor(0x0047ff, 1);
  } else if (bgMode === 'studio') {
    document.body.classList.remove('checker-preview');
    renderer.setClearColor(0x0f1420, 1);
  } else {
    if (params.get('preview') === '1') {
      document.body.classList.add('checker-preview');
    }
    renderer.setClearColor(0x000000, 0);
  }
}

// --- VRM Loader ---
const gltfLoader = new GLTFLoader();
gltfLoader.register((parser) => new VRMLoaderPlugin(parser));

function ensureVrmLoaded(url) {
  if (!url || url === loadedVrmUrl || url === loadingVrmUrl) return;
  loadingVrmUrl = url;

  gltfLoader.load(
    url,
    (gltf) => {
      const vrm = gltf.userData.vrm;
      loadingVrmUrl = null;
      if (!vrm) return;

      if (currentVrm) {
        scene.remove(currentVrm.scene);
        VRMUtils.deepDispose(currentVrm.scene);
        currentVrm = null;
      }
      restHipsY = null;
      for (const k of Object.keys(smoothedBones)) delete smoothedBones[k];

      VRMUtils.rotateVRM0(vrm);
      vrm.scene.traverse((obj) => {
        obj.frustumCulled = false;
      });

      currentVrm = vrm;
      loadedVrmUrl = url;
      window.__obsVrm = vrm;
      window.__obsState = obsState;
      scene.add(vrm.scene);
    },
    undefined,
    (err) => {
      console.error('Failed to load VRM in OBS overlay:', err);
      loadingVrmUrl = null;
    }
  );
}

function applyIncomingState(nextState) {
  if (!nextState) return;
  obsState = { ...obsState, ...nextState };
  window.__obsState = obsState;
  applyBackground(obsState.bg_mode);
  ensureVrmLoaded(obsState.vrm_url);
}

// --- WebSocket Connection with Auto-Reconnect ---
let ws = null;
function connectWS() {
  const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
  ws = new WebSocket(`${proto}//${window.location.host}/ws/obs`);

  ws.addEventListener('message', (ev) => {
    try {
      const msg = JSON.parse(ev.data);
      if (msg.type === 'state') {
        applyIncomingState(msg.state);
      } else if (msg.type === 'audio' && msg.visemes) {
        micVisemes = msg.visemes;
        lastAudioTime = performance.now();
      } else if (msg.type === 'mocap') {
        mocapState = {
          active: Boolean(msg.active),
          bones: msg.bones || {},
          hip: msg.hip || [0, 0, 0],
          expr: msg.expr || {},
        };
        lastMocapTime = performance.now();
      } else if (msg.type === 'input') {
        const hadKeyActivity = Array.isArray(msg.keys) && msg.keys.length > 0;
        const hadMouseClick = Boolean(msg.lmb || msg.rmb);
        const hadMouseMove = Math.hypot((Number(msg.mx) || 0) - bongoInputState.mx, (Number(msg.my) || 0) - bongoInputState.my) > 0.015;
        const winKeys = Array.isArray(msg.keys) ? msg.keys : [];
        const mergedKeys = Array.from(new Set([...winKeys, ...localHeldKeys]));
        bongoInputState = {
          mx: Number(msg.mx) || 0,
          my: Number(msg.my) || 0,
          lmb: Boolean(msg.lmb),
          rmb: Boolean(msg.rmb),
          keys: mergedKeys,
          last_key: String(msg.last_key || bongoInputState.last_key || ''),
          tap_seq: Math.max(Number(msg.tap_seq) || 0, bongoInputState.tap_seq),
        };
        if (hadKeyActivity || hadMouseClick || hadMouseMove) {
          lastWinInputTime = performance.now();
        }
      } else if (msg.type === 'reload' && (!msg.target || msg.target === 'all' || msg.target === 'obs')) {
        window.location.reload();
      }
    } catch (e) {
      console.error('WS parse error:', e);
    }
  });

  ws.addEventListener('close', () => {
    setTimeout(connectWS, 1500);
  });

  ws.addEventListener('error', () => {
    try { ws.close(); } catch (_) {}
  });
}

// Standalone public visitor mode ONLY on remote public hosts (never disable WS sync on localhost!)
const standaloneVrmParam = params.get('vrm');
const isLocalHost = ['127.0.0.1', 'localhost', '::1'].includes(window.location.hostname);
const isStandaloneOverlay = Boolean(!isLocalHost && standaloneVrmParam && standaloneVrmParam.startsWith('/api/'));

// Initial state fetch + WS connect (always active on localhost so /dock & hotkeys control /obs live)
if (isStandaloneOverlay) {
  applyBackground(params.get('bg') || 'transparent');
  ensureVrmLoaded(standaloneVrmParam);
} else {
  fetch('/api/obs/state')
    .then((r) => {
      if (!r.ok) throw new Error('local obs disabled');
      return r.json();
    })
    .then((d) => applyIncomingState(d.state))
    .catch(() => ensureVrmLoaded(standaloneVrmParam || obsState.vrm_url));
  connectWS();
}

// Optional in-window keybind support when testing /obs directly in a browser
function formatKeyEvent(e) {
  if (['Alt', 'Control', 'Shift', 'Meta'].includes(e.key)) return null;
  const parts = [];
  if (e.ctrlKey) parts.push('Ctrl');
  if (e.altKey) parts.push('Alt');
  if (e.shiftKey) parts.push('Shift');
  if (e.metaKey) parts.push('Win');

  let keyName = '';
  if (e.code.startsWith('Digit')) keyName = e.code.slice(5);
  else if (e.code.startsWith('Key')) keyName = e.code.slice(3).toUpperCase();
  else if (/^F([1-9]|1[0-2])$/.test(e.code)) keyName = e.code;
  else if (e.code.startsWith('Numpad') && e.code.length === 7) keyName = e.code.toUpperCase();
  else if (e.code === 'Space') keyName = 'SPACE';
  else keyName = e.code.replace('Arrow', '').toUpperCase();

  parts.push(keyName);
  return parts.join('+');
}

const STANDALONE_PRESETS = {
  '1': { expr: 'neutral', weights: {} },
  '2': { expr: 'joy', weights: { happy: 1.0 } },
  '3': { expr: 'fun', weights: { relaxed: 1.0 } },
  '4': { expr: 'angry', weights: { angry: 1.0 } },
  '5': { expr: 'sorrow', weights: { sad: 1.0 } },
  '6': { expr: 'wink_l', weights: { blinkLeft: 1.0, relaxed: 0.45 } },
  '7': { expr: 'wink_r', weights: { blinkRight: 1.0, relaxed: 0.45 } },
  '8': { expr: 'surprised', weights: { oh: 0.92 } },
  '9': { pose: 'wave' },
  '0': { pose: 'bounce' },
};

window.addEventListener('pointermove', (e) => {
  if (performance.now() - lastWinInputTime < 500) return;
  const w = Math.max(1, window.innerWidth);
  const h = Math.max(1, window.innerHeight);
  bongoInputState.mx = (e.clientX / w) * 2 - 1;
  bongoInputState.my = (e.clientY / h) * 2 - 1;
});
window.addEventListener('pointerdown', (e) => {
  if (performance.now() - lastWinInputTime < 500) return;
  if (e.button === 0) bongoInputState.lmb = true;
  if (e.button === 2) bongoInputState.rmb = true;
});
window.addEventListener('pointerup', (e) => {
  if (performance.now() - lastWinInputTime < 500) return;
  if (e.button === 0) bongoInputState.lmb = false;
  if (e.button === 2) bongoInputState.rmb = false;
});
window.addEventListener('keyup', (e) => {
  const k = e.code.startsWith('Key') ? e.code.slice(3).toUpperCase() : (e.code.startsWith('Digit') ? e.code.slice(5) : e.code.replace('Left', '').replace('Right', '').toUpperCase());
  localHeldKeys.delete(k);
  bongoInputState.keys = (bongoInputState.keys || []).filter((held) => held !== k || localHeldKeys.has(held));
});

window.addEventListener('keydown', (e) => {
  if (e.repeat) return;
  const kNorm = e.code.startsWith('Key') ? e.code.slice(3).toUpperCase() : (e.code.startsWith('Digit') ? e.code.slice(5) : e.code.replace('Left', '').replace('Right', '').toUpperCase());
  if (!e.altKey) {
    localHeldKeys.add(kNorm);
    bongoInputState.keys = Array.from(new Set([...(bongoInputState.keys || []), ...localHeldKeys]));
    bongoInputState.last_key = kNorm;
    bongoInputState.tap_seq += 1;
  }
  if (isStandaloneOverlay) {
    const keyDigit = e.code.startsWith('Digit') ? e.code.slice(5) : null;
    const preset = keyDigit ? STANDALONE_PRESETS[keyDigit] : null;
    if (preset) {
      e.preventDefault();
      if (preset.expr) {
        const nextExpr = obsState.expression === preset.expr && preset.expr !== 'neutral' ? 'neutral' : preset.expr;
        obsState.expression = nextExpr;
        obsState.expression_weights = nextExpr === 'neutral' ? {} : preset.weights;
      } else if (preset.pose) {
        obsState.pose = obsState.pose === preset.pose ? 'apose' : preset.pose;
      }
    }
    return;
  }

  // Local OBS WebSocket mode
  const combo = formatKeyEvent(e);
  if (!combo || !obsState.keybinds) return;
  for (const [action, bound] of Object.entries(obsState.keybinds)) {
    if (bound && bound.toUpperCase() === combo.toUpperCase()) {
      e.preventDefault();
      if (ws && ws.readyState === WebSocket.OPEN) {
        const [kind, val] = action.split(':');
        ws.send(JSON.stringify({
          type: 'trigger',
          expression: kind === 'expr' ? val : null,
          pose: kind === 'pose' ? val : null,
          toggle: true,
          source: 'obs_page',
        }));
      }
      break;
    }
  }
});

// --- 60 FPS Render & Animation Loop ---
function setTargetBone(targets, boneName, x, y, z) {
  targets[boneName] = [x, y, z];
}

const clock = new THREE.Clock();

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.05);
  const t = clock.elapsedTime;

  // Smooth camera framing updates (uses Bongo desk framing automatically when Bongo pose is active unless zoomed to face)
  const camCfg = obsState.camera || {};
  const isBongoPose = BONGO_POSES.has(obsState.pose || '');
  const basePresetKey = isBongoPose && camCfg.preset !== 'face' ? 'bongo' : (camCfg.preset || 'upper');
  const preset = CAM_PRESETS[basePresetKey] || CAM_PRESETS.upper;
  const zoom = Math.max(0.4, Math.min(3.0, Number(camCfg.zoom) || 1.0));
  const offX = Number(camCfg.offsetX) || 0.0;
  const offY = Number(camCfg.offsetY) || 0.0;

  const desiredTargetX = preset.target[0] - offX;
  const desiredTargetY = preset.target[1] + offY;
  const desiredTargetZ = preset.target[2];

  const desiredPosX = preset.pos[0] - offX;
  const desiredPosY = preset.target[1] + (preset.pos[1] - preset.target[1]) / zoom + offY;
  const desiredPosZ = preset.pos[2] / zoom;

  const camAlpha = 1.0 - Math.exp(-dt * 12.0);
  camCurPos.x += (desiredPosX - camCurPos.x) * camAlpha;
  camCurPos.y += (desiredPosY - camCurPos.y) * camAlpha;
  camCurPos.z += (desiredPosZ - camCurPos.z) * camAlpha;
  camCurTarget.x += (desiredTargetX - camCurTarget.x) * camAlpha;
  camCurTarget.y += (desiredTargetY - camCurTarget.y) * camAlpha;
  camCurTarget.z += (desiredTargetZ - camCurTarget.z) * camAlpha;
  camera.position.copy(camCurPos);
  camera.lookAt(camCurTarget);

  if (currentVrm && currentVrm.humanoid) {
    const hipsNode = currentVrm.humanoid.getNormalizedBoneNode('hips');
    if (hipsNode && restHipsY === null) {
      restHipsY = hipsNode.position.y;
    }

    // Verified non-clipping VRM 0.0 poses, Bongo Cat Desk poses, or live Webcam Full-Body Mocap stream
    const mocapFresh = mocapState.active && (performance.now() - lastMocapTime < 650);
    const useBongoPose = !mocapFresh && BONGO_POSES.has(obsState.pose || '');
    const poseAlpha = 1.0 - Math.exp(-dt * (mocapFresh ? 18.0 : 14.0));

    if (!useBongoPose) {
      bongoDesk.update(currentVrm, 'none', bongoInputState, t, dt);
    }

    if (mocapFresh) {
      for (const bname of Object.keys(currentVrm.humanoid.humanBones)) {
        const node = currentVrm.humanoid.getNormalizedBoneNode(bname);
        if (!node) continue;
        const arr = mocapState.bones[bname];
        if (arr && arr.length === 4) {
          _tmpMocapQuat.set(arr[0], arr[1], arr[2], arr[3]);
          node.quaternion.slerp(_tmpMocapQuat, poseAlpha);
        } else {
          node.quaternion.slerp(_identityQuat, poseAlpha);
        }
        smoothedBones[bname] = [node.rotation.x, node.rotation.y, node.rotation.z];
      }
      if (hipsNode && restHipsY !== null) {
        const hx = mocapState.hip[0] || 0;
        const hy = Math.max(0.28, restHipsY + (mocapState.hip[1] || 0));
        const hz = mocapState.hip[2] || 0;
        hipsNode.position.x += (hx - hipsNode.position.x) * poseAlpha;
        hipsNode.position.y += (hy - hipsNode.position.y) * poseAlpha;
        hipsNode.position.z += (hz - hipsNode.position.z) * poseAlpha;
      }
    } else if (useBongoPose) {
      bongoDesk.update(currentVrm, obsState.pose, bongoInputState, t, dt);
      for (const bname of Object.keys(currentVrm.humanoid.humanBones)) {
        const node = currentVrm.humanoid.getNormalizedBoneNode(bname);
        if (node) {
          smoothedBones[bname] = [node.rotation.x, node.rotation.y, node.rotation.z];
        }
      }
    } else {
      const boneTargets = {};
      let hipsHop = 0.0;
      const pose = obsState.pose || 'apose';

      if (pose === 'apose') {
        const breathe = Math.sin(t * 2.0) * 0.022;
        const sway = Math.sin(t * 1.1) * 0.028;
        setTargetBone(boneTargets, 'rightUpperArm', 0, 0.16, -1.00 - breathe);
        setTargetBone(boneTargets, 'leftUpperArm', 0, -0.16, 1.00 + breathe);
        setTargetBone(boneTargets, 'rightLowerArm', 0, 0.20, 0.08);
        setTargetBone(boneTargets, 'leftLowerArm', 0, -0.20, -0.08);
        setTargetBone(boneTargets, 'spine', 0, sway * 0.45, sway * 0.2);
        setTargetBone(boneTargets, 'head', Math.sin(t * 1.4) * 0.03, sway * 0.8, Math.sin(t * 0.9) * 0.025);
      } else if (pose === 'wave') {
        const wave = Math.sin(t * 5.6) * 0.20;
        setTargetBone(boneTargets, 'rightUpperArm', 0, 0.16, -1.00);
        setTargetBone(boneTargets, 'rightLowerArm', 0, 0.20, 0.08);
        setTargetBone(boneTargets, 'leftUpperArm', 0, -0.22, 0.18);
        setTargetBone(boneTargets, 'leftLowerArm', 0, -0.14, -1.22 + wave);
        setTargetBone(boneTargets, 'spine', 0, -0.03, -0.02);
        setTargetBone(boneTargets, 'head', 0.03, 0.08, 0.04);
      } else if (pose === 'bounce') {
        const b = Math.abs(Math.sin(t * 4.2));
        const side = Math.sin(t * 2.1);
        hipsHop = b * 0.022;
        setTargetBone(boneTargets, 'hips', 0, side * 0.07, side * 0.025);
        setTargetBone(boneTargets, 'spine', 0, side * 0.04, 0);
        setTargetBone(boneTargets, 'rightUpperArm', 0, 0.24, -0.82 + b * 0.12);
        setTargetBone(boneTargets, 'leftUpperArm', 0, -0.24, 0.82 - b * 0.12);
        setTargetBone(boneTargets, 'rightLowerArm', 0, 0.42, 0.46 + b * 0.08);
        setTargetBone(boneTargets, 'leftLowerArm', 0, -0.42, -0.46 - b * 0.08);
        setTargetBone(boneTargets, 'head', 0.04 * b, side * 0.08, side * 0.04);
      }

      for (const bname of Object.keys(currentVrm.humanoid.humanBones)) {
        const node = currentVrm.humanoid.getNormalizedBoneNode(bname);
        if (!node) continue;
        const tgt = boneTargets[bname] || [0, 0, 0];
        const cur = smoothedBones[bname] || [0, 0, 0];
        cur[0] += (tgt[0] - cur[0]) * poseAlpha;
        cur[1] += (tgt[1] - cur[1]) * poseAlpha;
        cur[2] += (tgt[2] - cur[2]) * poseAlpha;
        smoothedBones[bname] = cur;
        node.rotation.set(cur[0], cur[1], cur[2]);
      }
      if (hipsNode && restHipsY !== null) {
        hipsNode.position.x += (0 - hipsNode.position.x) * poseAlpha;
        hipsNode.position.y += (restHipsY + hipsHop - hipsNode.position.y) * poseAlpha;
        hipsNode.position.z += (0 - hipsNode.position.z) * poseAlpha;
      }
    }

    // Expressions: active keybind preset (overrides mocap when active) + mocap face + auto-blink + server mic lip-sync
    if (currentVrm.expressionManager) {
      const weights = obsState.expression_weights || {};
      const hotkeyActive = obsState.expression && obsState.expression !== 'neutral';
      const mocapExpr = mocapFresh ? (mocapState.expr || {}) : {};
      const mocapHasBlink = mocapFresh && ((mocapExpr.blink || 0) > 0.02 || (mocapExpr.blinkLeft || 0) > 0.02 || (mocapExpr.blinkRight || 0) > 0.02);

      let blinkVal = Number(weights.blink) || 0;
      const eyeOccupied = (weights.happy || 0) > 0.3 || (weights.blinkLeft || 0) > 0.3 || (weights.blinkRight || 0) > 0.3;
      if (obsState.auto_blink && blinkVal < 0.05 && !eyeOccupied && !mocapHasBlink) {
        const cycle = t % 3.6;
        if (cycle > 3.42) {
          const p = (cycle - 3.42) / 0.18;
          blinkVal = Math.sin(p * Math.PI);
        }
      }

      const audioFresh = performance.now() - lastAudioTime < 280;
      const activeMic = audioFresh ? micVisemes : { aa: 0, ee: 0, oh: 0, ih: 0 };

      const demoTargets = {};
      if (obsState.demo_talk) {
        const seq = [
          { aa: 0.0 },
          { ee: 0.75 },
          { aa: 1.0 },
          { ee: 0.45, oh: 0.45 },
          { oh: 0.90 },
          { ih: 0.85 },
          { ou: 0.85 },
          { relaxed: 0.90 },
          { aa: 0.0 },
        ];
        const phase = (t * 2.2) % seq.length;
        const i0 = Math.floor(phase);
        const i1 = (i0 + 1) % seq.length;
        const frac = phase - i0;
        const smoothFrac = frac * frac * (3 - 2 * frac);
        for (const k of ALL_EXPR_KEYS) {
          const v0 = seq[i0][k] || 0;
          const v1 = seq[i1][k] || 0;
          demoTargets[k] = v0 * (1 - smoothFrac) + v1 * smoothFrac;
        }
      }

      const easeAlpha = 1.0 - Math.exp(-dt * 18.0);
      for (const k of ALL_EXPR_KEYS) {
        const mocapVal = hotkeyActive && ['happy', 'relaxed', 'angry', 'sad'].includes(k)
          ? 0
          : (Number(mocapExpr[k]) || 0);
        let targetV = Math.max(Number(weights[k]) || 0, demoTargets[k] || 0, mocapVal);
        if (k === 'blink') targetV = Math.max(targetV, blinkVal);
        if (k === 'aa') targetV = Math.max(targetV, activeMic.aa || 0);
        if (k === 'ee') targetV = Math.max(targetV, activeMic.ee || 0);
        if (k === 'oh') targetV = Math.max(targetV, activeMic.oh || 0);
        if (k === 'ih') targetV = Math.max(targetV, activeMic.ih || 0);

        const prev = smoothedExpr[k] ?? 0;
        const next = Math.abs(targetV - prev) < 0.001 ? targetV : prev + (targetV - prev) * easeAlpha;
        smoothedExpr[k] = next;
        currentVrm.expressionManager.setValue(k, next);
      }
      currentVrm.expressionManager.update();
    }

    currentVrm.update(dt);
  }

  renderer.render(scene, camera);
}
animate();
