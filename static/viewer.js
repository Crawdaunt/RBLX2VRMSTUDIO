import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { VRMLoaderPlugin, VRMUtils } from '@pixiv/three-vrm';
import { VisionRunner } from '/static/tracking/vision_runner.js?v=2.3.0';
import { VRMFullBodyRetargeter } from '/static/tracking/vrm_retargeter.js?v=2.3.0';
import { VMCPerformerSender } from '/static/tracking/vmc_sender.js?v=2.3.0';
import { BONGO_POSES, BongoDeskRig } from '/static/tracking/bongo_desk.js?v=2.4.4';

// --- DOM refs ---
const canvas = document.getElementById('viewport-canvas');
const statusBox = document.getElementById('status-box');
const vrmStatusText = document.getElementById('vrm-status-text');
const vrmDot = document.getElementById('vrm-dot');
const btnDownloadTop = document.getElementById('btn-download-top');
const btnDownloadMain = document.getElementById('btn-download-main');
const btnDownloadPack = document.getElementById('btn-download-pack');

const statBones = document.getElementById('stat-bones');
const statMorphs = document.getElementById('stat-morphs');
const statSprings = document.getElementById('stat-springs');
const statSize = document.getElementById('stat-size');

let serverHasApiKey = false;
let isPublicWebMode = false;

// --- Modular Webcam Full-Body Tracking State ---
const visionRunner = new VisionRunner();
const retargeter = new VRMFullBodyRetargeter();
const vmcSender = new VMCPerformerSender();
window.__visionRunner = visionRunner;
window.__retargeter = retargeter;
window.__vmcSender = vmcSender;

let webcamActive = false;
let obsMocapWs = null;
let lastObsMocapSend = 0;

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
const studioHeldKeys = new Set();

function ensureObsMocapSocket() {
  if (isPublicWebMode) return null;
  if (obsMocapWs && (obsMocapWs.readyState === WebSocket.OPEN || obsMocapWs.readyState === WebSocket.CONNECTING)) {
    return obsMocapWs;
  }
  try {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    obsMocapWs = new WebSocket(`${proto}//${window.location.host}/ws/obs`);
    obsMocapWs.addEventListener('message', (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'input') {
          const hadKeyActivity = Array.isArray(msg.keys) && msg.keys.length > 0;
          const hadMouseClick = Boolean(msg.lmb || msg.rmb);
          const hadMouseMove = Math.hypot((Number(msg.mx) || 0) - bongoInputState.mx, (Number(msg.my) || 0) - bongoInputState.my) > 0.015;
          const winKeys = Array.isArray(msg.keys) ? msg.keys : [];
          bongoInputState = {
            mx: Number(msg.mx) || 0,
            my: Number(msg.my) || 0,
            lmb: Boolean(msg.lmb),
            rmb: Boolean(msg.rmb),
            keys: Array.from(new Set([...winKeys, ...studioHeldKeys])),
            last_key: String(msg.last_key || bongoInputState.last_key || ''),
            tap_seq: Math.max(Number(msg.tap_seq) || 0, bongoInputState.tap_seq),
          };
          if (hadKeyActivity || hadMouseClick || hadMouseMove) {
            lastWinInputTime = performance.now();
          }
        }
      } catch (_) {}
    });
    obsMocapWs.addEventListener('close', () => { obsMocapWs = null; });
    obsMocapWs.addEventListener('error', () => {
      try { obsMocapWs.close(); } catch (_) {}
      obsMocapWs = null;
    });
  } catch (_) {
    obsMocapWs = null;
  }
  return obsMocapWs;
}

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
window.addEventListener('keydown', (e) => {
  if (e.repeat || ['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement?.tagName)) return;
  const kNorm = e.code.startsWith('Key') ? e.code.slice(3).toUpperCase() : (e.code.startsWith('Digit') ? e.code.slice(5) : e.code.replace('Left', '').replace('Right', '').toUpperCase());
  if (!e.altKey) {
    studioHeldKeys.add(kNorm);
    bongoInputState.keys = Array.from(new Set([...(bongoInputState.keys || []), ...studioHeldKeys]));
    bongoInputState.last_key = kNorm;
    bongoInputState.tap_seq += 1;
  }
});
window.addEventListener('keyup', (e) => {
  const kNorm = e.code.startsWith('Key') ? e.code.slice(3).toUpperCase() : (e.code.startsWith('Digit') ? e.code.slice(5) : e.code.replace('Left', '').replace('Right', '').toUpperCase());
  studioHeldKeys.delete(kNorm);
  bongoInputState.keys = (bongoInputState.keys || []).filter((k) => k !== kNorm || studioHeldKeys.has(k));
});

function sendObsMocapFrame(payload) {
  const syncChk = document.getElementById('chk-sync-obs');
  if (isPublicWebMode || (syncChk && !syncChk.checked)) return;
  const sock = ensureObsMocapSocket();
  if (sock && sock.readyState === WebSocket.OPEN) {
    try {
      sock.send(JSON.stringify(payload));
    } catch (_) {}
  }
}

// --- Top-Level View Navigation ---
function switchMainView(viewName) {
  document.querySelectorAll('.nav-pill').forEach((b) => {
    b.classList.toggle('active', b.dataset.view === viewName);
  });
  document.getElementById('view-studio').classList.toggle('hidden', viewName !== 'studio');
  document.getElementById('view-requirements').classList.toggle('hidden', viewName !== 'requirements');
  document.getElementById('view-launch').classList.toggle('hidden', viewName !== 'launch');
  if (viewName === 'studio') {
    requestAnimationFrame(resizeViewport);
  }
}

document.querySelectorAll('.nav-pill').forEach((btn) => {
  btn.addEventListener('click', () => switchMainView(btn.dataset.view));
});
document.querySelectorAll('.go-studio-btn').forEach((btn) => {
  btn.addEventListener('click', () => switchMainView('studio'));
});
const btnOpenReqs = document.getElementById('btn-open-reqs');
if (btnOpenReqs) {
  btnOpenReqs.addEventListener('click', () => switchMainView('requirements'));
}

// --- Three.js Scene ---
const renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
renderer.outputColorSpace = THREE.SRGBColorSpace;

const scene = new THREE.Scene();

const camera = new THREE.PerspectiveCamera(35, 1, 0.05, 50);
camera.position.set(0.30, 1.05, 3.45);

const controls = new OrbitControls(camera, renderer.domElement);
controls.target.set(0, 0.82, 0);
controls.enableDamping = true;
controls.dampingFactor = 0.08;
controls.update();

// Lighting
const hemi = new THREE.HemisphereLight(0xdbeafe, 0x1e293b, 1.25);
scene.add(hemi);
const keyLight = new THREE.DirectionalLight(0xffffff, 1.7);
keyLight.position.set(1.5, 2.5, 2.5);
scene.add(keyLight);
const rimLight = new THREE.DirectionalLight(0x818cf8, 0.8);
rimLight.position.set(-2.0, 1.8, -2.0);
scene.add(rimLight);

const grid = new THREE.GridHelper(6, 24, 0x334155, 0x1e293b);
scene.add(grid);
const bongoDesk = new BongoDeskRig(scene);

function resizeViewport() {
  const wrap = canvas.parentElement;
  if (!wrap) return;
  const w = wrap.clientWidth;
  const h = wrap.clientHeight;
  if (w <= 0 || h <= 0) return;
  renderer.setSize(w, h, false);
  camera.aspect = w / Math.max(1, h);
  camera.updateProjectionMatrix();
}
window.addEventListener('resize', resizeViewport);
resizeViewport();

// --- VRM State ---
let currentVrm = null;
let skeletonHelper = null;
let showBones = false;
let currentPose = 'apose';
let autoBlink = true;
let micActive = false;
let audioCtx = null;
let analyser = null;
let micStream = null;

const EXPR_LIST = [
  { key: 'blink', label: 'Blink' },
  { key: 'blinkLeft', label: 'Blink L' },
  { key: 'blinkRight', label: 'Blink R' },
  { key: 'aa', label: 'Mouth A' },
  { key: 'ih', label: 'Mouth I' },
  { key: 'ou', label: 'Mouth U' },
  { key: 'ee', label: 'Mouth E' },
  { key: 'oh', label: 'Mouth O' },
  { key: 'happy', label: 'Joy' },
  { key: 'relaxed', label: 'Fun' },
  { key: 'angry', label: 'Angry' },
  { key: 'sad', label: 'Sorrow' },
];

const manualExpr = {};
const smoothedExpr = {};
let demoTalkActive = false;
const sliderInputs = {};
const exprContainer = document.getElementById('expr-sliders');

for (const item of EXPR_LIST) {
  manualExpr[item.key] = 0;
  smoothedExpr[item.key] = 0;
  const row = document.createElement('div');
  row.className = 'slider-row';
  row.innerHTML = `
    <span>${item.label}</span>
    <input type="range" min="0" max="1" step="0.02" value="0" />
    <span>0.00</span>
  `;
  const inp = row.querySelector('input');
  const valSpan = row.querySelectorAll('span')[1];
  const onExprChange = () => {
    const v = parseFloat(inp.value);
    manualExpr[item.key] = v;
    valSpan.textContent = v.toFixed(2);
  };
  inp.addEventListener('input', onExprChange);
  inp.addEventListener('change', onExprChange);
  sliderInputs[item.key] = { inp, valSpan };
  exprContainer.appendChild(row);
}

// 1-click quick expression test buttons
const quickRow = document.createElement('div');
quickRow.className = 'grid-2';
quickRow.style.marginBottom = '4px';
for (const [label, preset] of [
  ['Test Blink', { blink: 1 }],
  ['Test Mouth A', { aa: 1 }],
  ['Test Joy ^w^', { happy: 1 }],
  ['Test Angry', { angry: 1 }],
]) {
  const b = document.createElement('button');
  b.className = 'btn btn-sm';
  b.textContent = label;
  b.addEventListener('click', () => {
    demoTalkActive = false;
    if (demoTalkBtn) {
      demoTalkBtn.textContent = 'Demo Talk (:3 Smooth Cycle): OFF';
      demoTalkBtn.classList.remove('active-pill');
    }
    for (const item of EXPR_LIST) {
      const val = preset[item.key] || 0;
      manualExpr[item.key] = val;
      sliderInputs[item.key].inp.value = val;
      sliderInputs[item.key].valSpan.textContent = val.toFixed(2);
    }
  });
  quickRow.appendChild(b);
}
const demoTalkBtn = document.createElement('button');
demoTalkBtn.className = 'btn btn-sm';
demoTalkBtn.style.gridColumn = '1 / -1';
demoTalkBtn.textContent = 'Demo Talk (:3 Smooth Cycle): OFF';
demoTalkBtn.addEventListener('click', () => {
  demoTalkActive = !demoTalkActive;
  if (demoTalkActive) {
    for (const item of EXPR_LIST) {
      manualExpr[item.key] = 0;
      sliderInputs[item.key].inp.value = 0;
      sliderInputs[item.key].valSpan.textContent = '0.00';
    }
  }
  demoTalkBtn.textContent = demoTalkActive ? 'Demo Talk (:3 Smooth Cycle): ON' : 'Demo Talk (:3 Smooth Cycle): OFF';
  demoTalkBtn.classList.toggle('active-pill', demoTalkActive);
});
quickRow.appendChild(demoTalkBtn);
exprContainer.prepend(quickRow);

document.getElementById('btn-reset-expr').addEventListener('click', () => {
  demoTalkActive = false;
  demoTalkBtn.textContent = 'Demo Talk (:3 Smooth Cycle): OFF';
  demoTalkBtn.classList.remove('active-pill');
  for (const item of EXPR_LIST) {
    manualExpr[item.key] = 0;
    sliderInputs[item.key].inp.value = 0;
    sliderInputs[item.key].valSpan.textContent = '0.00';
  }
});

// --- Loader & Downloads ---
const gltfLoader = new GLTFLoader();
gltfLoader.register((parser) => new VRMLoaderPlugin(parser));

function setDownloadLinks(vrmUrl, filename, packUrl = null) {
  for (const a of [btnDownloadTop, btnDownloadMain]) {
    a.href = vrmUrl;
    a.download = filename;
    a.classList.remove('hidden');
  }
  const obsOverlayLink = document.querySelector('a[href^="/obs"]');
  if (obsOverlayLink && vrmUrl) {
    obsOverlayLink.href = isPublicWebMode
      ? `/obs?preview=1&vrm=${encodeURIComponent(vrmUrl)}`
      : '/obs?preview=1';
  }
  if (btnDownloadPack) {
    if (packUrl) {
      const stem = filename.replace(/\.vrm$/i, '');
      btnDownloadPack.href = packUrl;
      btnDownloadPack.download = `${stem}-VTuber-Pack.zip`;
      btnDownloadPack.classList.remove('hidden');
    } else {
      btnDownloadPack.classList.add('hidden');
    }
  }
}

async function loadVRM(url, filename = 'avatar.vrm', report = null, packUrl = null) {
  vrmStatusText.textContent = `Loading ${filename}...`;
  vrmDot.style.background = '#fbbf24';

  if (currentVrm) {
    scene.remove(currentVrm.scene);
    VRMUtils.deepDispose(currentVrm.scene);
    currentVrm = null;
  }
  restHipsY = null;
  for (const k of Object.keys(smoothedBones)) delete smoothedBones[k];
  if (skeletonHelper) {
    scene.remove(skeletonHelper);
    skeletonHelper = null;
  }

  return new Promise((resolve, reject) => {
    gltfLoader.load(
      url,
      (gltf) => {
        const vrm = gltf.userData.vrm;
        if (!vrm) {
          reject(new Error('Loaded GLTF does not contain valid VRM data.'));
          return;
        }
        VRMUtils.rotateVRM0(vrm);
        currentVrm = vrm;
        window.__vrm = vrm;
        retargeter.inspectVrm(vrm);
        scene.add(vrm.scene);

        vrm.scene.traverse((obj) => {
          obj.frustumCulled = false;
        });

        skeletonHelper = new THREE.SkeletonHelper(vrm.scene);
        skeletonHelper.visible = showBones;
        scene.add(skeletonHelper);

        const boneCount = Object.keys(vrm.humanoid?.humanBones || {}).length;
        const exprNames = vrm.expressionManager ? vrm.expressionManager.expressions.map((e) => e.expressionName) : [];
        const springCount = vrm.springBoneManager ? vrm.springBoneManager.joints.size : 0;

        statBones.textContent = report?.human_bones_count ?? boneCount;
        statMorphs.textContent = report?.mapped_morphs?.length ?? exprNames.length;
        statSprings.textContent = report?.spring_groups_count ?? (springCount > 0 ? 1 : 0);
        if (report?.size_bytes) {
          statSize.textContent = `${(report.size_bytes / (1024 * 1024)).toFixed(2)} MB`;
        } else {
          statSize.textContent = 'Ready';
        }

        vrmStatusText.textContent = `Loaded: ${filename} (${boneCount} humanoid bones)`;
        vrmDot.style.background = '#34d399';
        setDownloadLinks(url, filename, packUrl);
        resolve(vrm);
      },
      undefined,
      (err) => {
        vrmStatusText.textContent = 'Failed to load VRM';
        vrmDot.style.background = '#f87171';
        reject(err);
      }
    );
  });
}

// --- Pipeline Progress Stages ---
let pipeTimer = null;

function startPipelineUI(isUpload = false) {
  const box = document.getElementById('pipeline-box');
  box.classList.remove('hidden');
  const labels = isUpload
    ? ['1. Unpack 3D Upload', '2. Alpha Skin Composite', '3. Blender 19-Bone Rig', '4. UniVRM 0.115 Export']
    : ['1. Fetch Roblox 3D Mesh', '2. Alpha Skin Composite', '3. Blender 19-Bone Rig', '4. UniVRM 0.115 Export'];
  for (let i = 1; i <= 4; i++) {
    const el = document.getElementById(`pstep-${i}`);
    el.textContent = labels[i - 1];
    el.className = i === 1 ? 'pipe-step running' : 'pipe-step';
  }
  let stage = 1;
  clearInterval(pipeTimer);
  pipeTimer = setInterval(() => {
    if (stage < 4) {
      document.getElementById(`pstep-${stage}`).className = 'pipe-step done';
      stage++;
      document.getElementById(`pstep-${stage}`).className = 'pipe-step running';
    }
  }, 1900);
}

function finishPipelineUI(ok) {
  clearInterval(pipeTimer);
  for (let i = 1; i <= 4; i++) {
    const el = document.getElementById(`pstep-${i}`);
    el.className = ok ? 'pipe-step done' : 'pipe-step';
  }
}

// --- Pose & Animation Loop ---
const smoothedBones = {};
let restHipsY = null;

function setTargetBone(targets, boneName, x, y, z) {
  targets[boneName] = [x, y, z];
}

const clock = new THREE.Clock();

function animate() {
  requestAnimationFrame(animate);
  const dt = Math.min(clock.getDelta(), 0.05);
  const t = clock.elapsedTime;

  if (currentVrm && currentVrm.humanoid) {
    const hipsNode = currentVrm.humanoid.getNormalizedBoneNode('hips');
    if (hipsNode && restHipsY === null) {
      restHipsY = hipsNode.position.y;
    }

    const useMocapPose = webcamActive && retargeter.active;
    const useBongoPose = !useMocapPose && BONGO_POSES.has(currentPose);

    if (!useBongoPose) {
      bongoDesk.update(currentVrm, 'none', bongoInputState, t, dt);
    }

    if (useMocapPose) {
      retargeter.applyToVrm(currentVrm, restHipsY, dt);
      // Keep smoothedBones synced so disabling webcam blends seamlessly back into preset poses
      for (const bname of Object.keys(currentVrm.humanoid.humanBones)) {
        const node = currentVrm.humanoid.getNormalizedBoneNode(bname);
        if (node) {
          smoothedBones[bname] = [node.rotation.x, node.rotation.y, node.rotation.z];
        }
      }
    } else if (useBongoPose) {
      bongoDesk.update(currentVrm, currentPose, bongoInputState, t, dt);
      for (const bname of Object.keys(currentVrm.humanoid.humanBones)) {
        const node = currentVrm.humanoid.getNormalizedBoneNode(bname);
        if (node) {
          smoothedBones[bname] = [node.rotation.x, node.rotation.y, node.rotation.z];
        }
      }
    } else {
      const boneTargets = {};
      let hipsHop = 0.0;

      if (currentPose === 'apose') {
        const breathe = Math.sin(t * 2.0) * 0.022;
        const sway = Math.sin(t * 1.1) * 0.028;
        setTargetBone(boneTargets, 'rightUpperArm', 0, 0.16, -1.00 - breathe);
        setTargetBone(boneTargets, 'leftUpperArm', 0, -0.16, 1.00 + breathe);
        setTargetBone(boneTargets, 'rightLowerArm', 0, 0.20, 0.08);
        setTargetBone(boneTargets, 'leftLowerArm', 0, -0.20, -0.08);
        setTargetBone(boneTargets, 'spine', 0, sway * 0.45, sway * 0.2);
        setTargetBone(boneTargets, 'head', Math.sin(t * 1.4) * 0.03, sway * 0.8, Math.sin(t * 0.9) * 0.025);
      } else if (currentPose === 'wave') {
        const wave = Math.sin(t * 5.6) * 0.20;
        setTargetBone(boneTargets, 'rightUpperArm', 0, 0.16, -1.00);
        setTargetBone(boneTargets, 'rightLowerArm', 0, 0.20, 0.08);
        setTargetBone(boneTargets, 'leftUpperArm', 0, -0.22, 0.18);
        setTargetBone(boneTargets, 'leftLowerArm', 0, -0.14, -1.22 + wave);
        setTargetBone(boneTargets, 'spine', 0, -0.03, -0.02);
        setTargetBone(boneTargets, 'head', 0.03, 0.08, 0.04);
      } else if (currentPose === 'bounce') {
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

      const poseAlpha = 1.0 - Math.exp(-dt * 14.0);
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

    if (currentVrm.expressionManager) {
      const mocapExpr = (useMocapPose && retargeter.trackFace) ? retargeter.solvedExpressions : {};
      const mocapDrivingEyes = useMocapPose && retargeter.trackFace;

      let blinkVal = manualExpr.blink;
      if (autoBlink && !mocapDrivingEyes && blinkVal < 0.05) {
        const cycle = t % 3.6;
        if (cycle > 3.42) {
          const p = (cycle - 3.42) / 0.18;
          blinkVal = Math.sin(p * Math.PI);
        }
      }

      let micA = manualExpr.aa;
      let micO = manualExpr.oh;
      if (micActive && analyser) {
        const buf = new Uint8Array(analyser.frequencyBinCount);
        analyser.getByteFrequencyData(buf);
        let sum = 0;
        for (let i = 2; i < 36; i++) sum += buf[i];
        const level = Math.min(1.0, Math.max(0.0, (sum / 34 - 14) / 55));
        micA = Math.max(micA, level);
        micO = Math.max(micO, level * 0.35 * (0.5 + 0.5 * Math.sin(t * 14)));
      }

      const demoTargets = {};
      if (demoTalkActive) {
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
        for (const item of EXPR_LIST) {
          const v0 = seq[i0][item.key] || 0;
          const v1 = seq[i1][item.key] || 0;
          demoTargets[item.key] = v0 * (1 - smoothFrac) + v1 * smoothFrac;
        }
      }

      const easeAlpha = 1.0 - Math.exp(-dt * 18.0);
      for (const item of EXPR_LIST) {
        let targetV = Math.max(
          manualExpr[item.key],
          demoTargets[item.key] || 0,
          mocapExpr[item.key] || 0
        );
        if (item.key === 'blink') targetV = Math.max(targetV, blinkVal);
        if (item.key === 'aa') targetV = Math.max(targetV, micA);
        if (item.key === 'oh') targetV = Math.max(targetV, micO);

        const prev = smoothedExpr[item.key] ?? 0;
        const next = Math.abs(targetV - prev) < 0.001 ? targetV : prev + (targetV - prev) * easeAlpha;
        smoothedExpr[item.key] = next;
        currentVrm.expressionManager.setValue(item.key, next);
      }
      currentVrm.expressionManager.update();
    }

    currentVrm.update(dt);
  }

  controls.update();
  renderer.render(scene, camera);
}
animate();

// --- UI Event Wiring ---
function showStatus(msg, type = 'info') {
  statusBox.textContent = msg;
  statusBox.className = 'status-msg';
  if (type === 'error') statusBox.classList.add('error');
  if (type === 'ok') statusBox.classList.add('ok');
  statusBox.style.display = 'block';
}

// Input mode tabs
document.querySelectorAll('.tab-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab-btn').forEach((b) => b.classList.remove('active'));
    btn.classList.add('active');
    const tab = btn.dataset.tab;
    document.getElementById('tab-roblox').classList.toggle('hidden', tab !== 'roblox');
    document.getElementById('tab-upload').classList.toggle('hidden', tab !== 'upload');
  });
});

// Pose buttons (clicking a pose preset while webcam tracking is active smoothly returns to preset mode)
document.querySelectorAll('.pose-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (webcamActive) {
      stopWebcamTracking();
    }
    document.querySelectorAll('.pose-btn').forEach((b) => b.classList.remove('active-pill'));
    btn.classList.add('active-pill');
    currentPose = btn.dataset.pose;
    if (BONGO_POSES.has(currentPose)) {
      camera.position.set(0.0, 1.34, 1.98);
      controls.target.set(0.0, 1.12, 0.14);
      controls.update();
      ensureObsMocapSocket();
    }
    if (!isPublicWebMode) {
      const sock = ensureObsMocapSocket();
      if (sock && sock.readyState === WebSocket.OPEN) {
        sock.send(JSON.stringify({ type: 'trigger', pose: currentPose, toggle: false, source: 'studio' }));
      }
    }
  });
});

// --- Webcam Full-Body Motion Tracking UI Wiring ---
const btnWebcamToggle = document.getElementById('btn-webcam-toggle');
const webcamStatusLbl = document.getElementById('webcam-status-lbl');
const selWebcamDevice = document.getElementById('sel-webcam-device');
const selTrackingMode = document.getElementById('sel-tracking-mode');
const rngSmoothing = document.getElementById('rng-smoothing');
const lblSmoothing = document.getElementById('lbl-smoothing');
const chkLockHips = document.getElementById('chk-lock-hips');
const chkWebcamMirror = document.getElementById('chk-webcam-mirror');
const chkTrackFace = document.getElementById('chk-track-face');
const btnCalibratePose = document.getElementById('btn-calibrate-pose');
const btnDebugSkeleton = document.getElementById('btn-debug-skeleton');
const debugWrap = document.getElementById('tracking-debug-wrap');
const debugCanvas = document.getElementById('tracking-debug-canvas');

let showDebugCam = false;
visionRunner.setDebugCanvas(debugCanvas, false);

async function populateWebcamDevices() {
  if (!selWebcamDevice) return;
  const prev = selWebcamDevice.value;
  const cams = await VisionRunner.listCameras();
  selWebcamDevice.innerHTML = '<option value="">Default Webcam</option>';
  for (const c of cams) {
    if (!c.deviceId) continue;
    const opt = document.createElement('option');
    opt.value = c.deviceId;
    opt.textContent = c.label;
    selWebcamDevice.appendChild(opt);
  }
  if (prev && Array.from(selWebcamDevice.options).some((o) => o.value === prev)) {
    selWebcamDevice.value = prev;
  }
}
populateWebcamDevices();

function setWebcamBadge(text, kind = 'info') {
  if (!webcamStatusLbl) return;
  webcamStatusLbl.textContent = text;
  webcamStatusLbl.className = `pill-tag pill-${kind}`;
}

function stopWebcamTracking() {
  webcamActive = false;
  retargeter.active = false;
  retargeter.calibrator.cancelCountdown();
  visionRunner.stop();
  sendObsMocapFrame({ type: 'mocap', active: false });
  if (btnWebcamToggle) {
    btnWebcamToggle.textContent = 'Enable Webcam Tracking';
    btnWebcamToggle.classList.add('btn-primary');
    btnWebcamToggle.classList.remove('active-pill');
  }
  if (btnCalibratePose) {
    btnCalibratePose.textContent = 'Calibrate Pose (3s)';
  }
  setWebcamBadge('Idle', 'info');
}

async function startWebcamTracking() {
  if (!btnWebcamToggle) return;
  btnWebcamToggle.disabled = true;
  setWebcamBadge('Loading AI...', 'warn');
  ensureObsMocapSocket();

  try {
    await visionRunner.start({
      deviceId: selWebcamDevice?.value || '',
      mirror: chkWebcamMirror ? chkWebcamMirror.checked : true,
      onStatus: (msg, isErr) => {
        showStatus(msg, isErr ? 'error' : 'info');
      },
      onResults: (packet) => {
        retargeter.solveFromPacket(packet, currentVrm);
        if (webcamStatusLbl && !retargeter.calibrator.wantsCapture) {
          const modeTag = retargeter.mode === 'upper' ? 'Upper' : 'Full';
          setWebcamBadge(`${modeTag} • ${packet.fps || 30} FPS`, 'ok');
        }
        const now = performance.now();
        if (now - lastObsMocapSend >= 32) {
          lastObsMocapSend = now;
          sendObsMocapFrame(retargeter.toWireFrame());
        }
      },
    });
    webcamActive = true;
    await populateWebcamDevices();
    document.querySelectorAll('.pose-btn').forEach((b) => b.classList.remove('active-pill'));
    btnWebcamToggle.textContent = 'Stop Webcam Tracking';
    btnWebcamToggle.classList.remove('btn-primary');
    btnWebcamToggle.classList.add('active-pill');
    setWebcamBadge('Live', 'ok');
    showStatus('Webcam Full-Body Tracking active! Stand or sit naturally and click Calibrate Pose (3s) if needed.', 'ok');
  } catch (err) {
    stopWebcamTracking();
    setWebcamBadge('Cam Error', 'no');
    showStatus(`Webcam start failed: ${err.message || err}`, 'error');
  } finally {
    btnWebcamToggle.disabled = false;
  }
}

if (btnWebcamToggle) {
  btnWebcamToggle.addEventListener('click', () => {
    if (webcamActive) stopWebcamTracking();
    else startWebcamTracking();
  });
}

if (selWebcamDevice) {
  selWebcamDevice.addEventListener('change', () => {
    if (webcamActive) startWebcamTracking();
  });
}

if (selTrackingMode) {
  selTrackingMode.addEventListener('change', (e) => {
    retargeter.mode = e.target.value;
  });
}

if (rngSmoothing) {
  rngSmoothing.addEventListener('input', (e) => {
    const v = parseFloat(e.target.value);
    retargeter.setSmoothing(v);
    if (lblSmoothing) {
      lblSmoothing.textContent = v < 0.28 ? 'Low' : v < 0.68 ? 'Med' : 'High';
    }
  });
}

if (chkLockHips) {
  chkLockHips.addEventListener('change', (e) => {
    retargeter.lockHips = e.target.checked;
  });
}

if (chkWebcamMirror) {
  chkWebcamMirror.addEventListener('change', (e) => {
    visionRunner.mirror = e.target.checked;
    retargeter.calibrator.reset();
    retargeter.resetFilters();
  });
}

if (chkTrackFace) {
  chkTrackFace.addEventListener('change', (e) => {
    retargeter.trackFace = e.target.checked;
  });
}

if (btnCalibratePose) {
  btnCalibratePose.addEventListener('click', () => {
    if (!webcamActive && !retargeter.active) {
      showStatus('Enable Webcam Tracking first, then click Calibrate Pose.', 'info');
      return;
    }
    retargeter.calibrator.startCountdown(
      3,
      (sec) => {
        btnCalibratePose.textContent = `Hold Pose... ${sec}s`;
        setWebcamBadge(`Calibrating ${sec}s`, 'warn');
      },
      () => {
        btnCalibratePose.textContent = 'Calibrated ✓';
        setWebcamBadge('Calibrated', 'ok');
        showStatus('Neutral posture & camera angle calibrated!', 'ok');
        setTimeout(() => {
          if (btnCalibratePose) btnCalibratePose.textContent = 'Calibrate Pose (3s)';
        }, 1800);
      }
    );
  });
}

if (btnDebugSkeleton) {
  btnDebugSkeleton.addEventListener('click', () => {
    showDebugCam = !showDebugCam;
    visionRunner.setDebugCanvas(debugCanvas, showDebugCam);
    if (debugWrap) debugWrap.classList.toggle('hidden', !showDebugCam);
    btnDebugSkeleton.textContent = showDebugCam ? 'Debug Cam: ON' : 'Debug Cam: OFF';
    btnDebugSkeleton.classList.toggle('active-pill', showDebugCam);
  });
}

window.addEventListener('beforeunload', () => {
  sendObsMocapFrame({ type: 'mocap', active: false });
  vmcSender.dispose();
  visionRunner.dispose();
});

// --- VMC Protocol OSC Output UI Wiring ---
const btnVmcToggle = document.getElementById('btn-vmc-toggle');
const vmcStatusLbl = document.getElementById('vmc-status-lbl');
const inpVmcHost = document.getElementById('inp-vmc-host');
const inpVmcPort = document.getElementById('inp-vmc-port');
const selVmcRate = document.getElementById('sel-vmc-rate');
const inpVmcRelay = document.getElementById('inp-vmc-relay');

if (inpVmcRelay && !inpVmcRelay.value) {
  inpVmcRelay.value = VMCPerformerSender.defaultRelayUrl(false);
}

function updateVmcUI({ enabled, statusText, kind }) {
  if (vmcStatusLbl) {
    vmcStatusLbl.textContent = statusText || (enabled ? 'Streaming' : 'Off');
    vmcStatusLbl.className = `pill-tag pill-${kind || 'info'}`;
  }
  if (btnVmcToggle) {
    const pVal = inpVmcPort?.value || '39539';
    btnVmcToggle.textContent = enabled ? 'Stop VMC Stream' : `Enable VMC Stream (${pVal})`;
    btnVmcToggle.classList.toggle('active-pill', Boolean(enabled));
  }
}
vmcSender.onStatusChange = updateVmcUI;

if (btnVmcToggle) {
  btnVmcToggle.addEventListener('click', () => {
    if (vmcSender.enabled) {
      vmcSender.stop();
    } else {
      vmcSender.start({
        host: inpVmcHost?.value || '127.0.0.1',
        port: Number(inpVmcPort?.value) || 39539,
        relayUrl: inpVmcRelay?.value || VMCPerformerSender.defaultRelayUrl(isPublicWebMode),
        rateHz: Number(selVmcRate?.value) || 30,
        getVrm: () => currentVrm,
        getTrackingFlags: () => ({
          calibrated: 1,
          tracking: 1,
        }),
        onStatusChange: updateVmcUI,
      });
    }
  });
}

for (const el of [inpVmcHost, inpVmcPort]) {
  if (el) {
    el.addEventListener('change', () => {
      const pVal = inpVmcPort?.value || '39539';
      if (!vmcSender.enabled && btnVmcToggle) {
        btnVmcToggle.textContent = `Enable VMC Stream (${pVal})`;
      } else if (vmcSender.enabled) {
        vmcSender.sendTargetConfig(inpVmcHost?.value || '127.0.0.1', Number(pVal) || 39539);
      }
    });
  }
}

if (selVmcRate) {
  selVmcRate.addEventListener('change', (e) => {
    vmcSender.setRateHz(Number(e.target.value) || 30);
  });
}

document.getElementById('btn-toggle-bones').addEventListener('click', (e) => {
  showBones = !showBones;
  e.target.textContent = showBones ? 'Bones: ON' : 'Bones: OFF';
  if (skeletonHelper) skeletonHelper.visible = showBones;
});

document.getElementById('btn-face-cam').addEventListener('click', () => {
  camera.position.set(0.08, 1.38, 1.05);
  controls.target.set(0, 1.32, 0);
  controls.update();
});

document.getElementById('btn-reset-cam').addEventListener('click', () => {
  camera.position.set(0.30, 1.05, 3.45);
  controls.target.set(0, 0.82, 0);
  controls.update();
});

document.getElementById('btn-autoblink').addEventListener('click', (e) => {
  autoBlink = !autoBlink;
  e.target.textContent = autoBlink ? 'Auto-Blink: ON' : 'Auto-Blink: OFF';
  e.target.classList.toggle('active-pill', autoBlink);
});

document.getElementById('btn-mic-lipsync').addEventListener('click', async (e) => {
  if (!micActive) {
    try {
      micStream = await navigator.mediaDevices.getUserMedia({ audio: true });
      audioCtx = new AudioContext();
      const src = audioCtx.createMediaStreamSource(micStream);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 256;
      src.connect(analyser);
      micActive = true;
      e.target.textContent = 'Browser Mic: ON';
      e.target.classList.add('active-pill');
    } catch (err) {
      showStatus(`Mic permission denied: ${err.message}`, 'error');
    }
  } else {
    micActive = false;
    if (micStream) micStream.getTracks().forEach((t) => t.stop());
    if (audioCtx) audioCtx.close();
    e.target.textContent = 'Browser Mic: OFF';
    e.target.classList.remove('active-pill');
  }
});

// Copy Lua snippet
const btnCopyLua = document.getElementById('btn-copy-lua');
if (btnCopyLua) {
  btnCopyLua.addEventListener('click', async () => {
    const code = document.getElementById('studio-lua-snippet').textContent;
    try {
      await navigator.clipboard.writeText(code);
      btnCopyLua.textContent = 'Copied!';
      setTimeout(() => { btnCopyLua.textContent = 'Copy Lua'; }, 1200);
    } catch (_) {}
  });
}

// Height slider
const optHeight = document.getElementById('opt-height');
const optHeightVal = document.getElementById('opt-height-val');
optHeight.addEventListener('input', () => {
  optHeightVal.textContent = parseFloat(optHeight.value).toFixed(2);
});

// Remember API key in localStorage only
const apiKeyInput = document.getElementById('rblx-apikey');
const rememberCheck = document.getElementById('remember-key');
const savedKey = localStorage.getItem('rblx2vrm_api_key');
if (savedKey) {
  apiKeyInput.value = savedKey;
  rememberCheck.checked = true;
}
rememberCheck.addEventListener('change', () => {
  if (rememberCheck.checked && apiKeyInput.value) {
    localStorage.setItem('rblx2vrm_api_key', apiKeyInput.value);
  } else {
    localStorage.removeItem('rblx2vrm_api_key');
  }
});
apiKeyInput.addEventListener('input', () => {
  if (rememberCheck.checked) {
    localStorage.setItem('rblx2vrm_api_key', apiKeyInput.value);
  }
});

// Lookup & Pre-Flight Compatibility Check for ANY Roblox User
async function doLookup() {
  const username = document.getElementById('rblx-username').value.trim();
  if (!username) return;
  showStatus('Analyzing Roblox avatar & VTuber rig compatibility...', 'info');
  try {
    const resp = await fetch('/api/roblox/lookup', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || 'Lookup failed');

    document.getElementById('lookup-preview').classList.remove('hidden');
    document.getElementById('lookup-thumb').src = data.thumbnailUrl;
    document.getElementById('lookup-name').textContent = `${data.displayName} (@${data.username})`;
    document.getElementById('lookup-meta').textContent = `ID: ${data.userId} • ${data.avatarType} • ${data.assets.length} equipped items`;
    document.getElementById('opt-title').value = data.username;

    // Update Roblox Studio zero-key snippet with this exact userId
    const luaEl = document.getElementById('studio-lua-snippet');
    if (luaEl) {
      luaEl.textContent = `local m = game.Players:CreateHumanoidModelFromDescription(game.Players:GetHumanoidDescriptionFromUserId(${data.userId}), Enum.HumanoidRigType.R15); m.Parent = workspace`;
    }

    // Render itemized compatibility report
    const comp = data.compatibility || {};
    const gradeEl = document.getElementById('lookup-grade');
    gradeEl.textContent = comp.rig_grade || 'Ready to Rig';

    const checksEl = document.getElementById('compat-checks');
    checksEl.innerHTML = '';
    for (const chk of comp.checks || []) {
      const color = chk.status === 'ok' ? '#34d399' : chk.status === 'warn' ? '#fbbf24' : '#22d3ee';
      const row = document.createElement('div');
      row.className = 'compat-item';
      row.innerHTML = `
        <span class="compat-dot" style="background:${color};"></span>
        <div><b style="color:var(--text);">${chk.label}:</b> <span style="color:var(--muted);">${chk.detail}</span></div>
      `;
      checksEl.appendChild(row);
    }

    const hint = serverHasApiKey
      ? `Pre-flight passed for @${data.username}! Click Convert Avatar to VTuber (.VRM).`
      : `Pre-flight passed for @${data.username}! Paste an Open Cloud key or use Upload 3D Export.`;
    showStatus(hint, 'ok');
  } catch (err) {
    showStatus(err.message, 'error');
  }
}

document.getElementById('btn-lookup').addEventListener('click', doLookup);
document.getElementById('rblx-username').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') doLookup();
});

// Convert Roblox Username -> VRM
document.getElementById('btn-convert-roblox').addEventListener('click', async () => {
  const username = document.getElementById('rblx-username').value.trim();
  const apiKey = apiKeyInput.value.trim();
  const tosOk = document.getElementById('chk-tos-roblox')?.checked ?? true;
  if (!tosOk) {
    return showStatus('Please confirm avatar ownership/permission & Terms of Use before converting.', 'error');
  }
  if (!username) return showStatus('Enter a Roblox username or numeric User ID.', 'error');
  if (!apiKey && !serverHasApiKey) {
    return showStatus('Paste a free Roblox Open Cloud API key, or switch to "2. Upload 3D Export" (no key needed).', 'error');
  }

  const btn = document.getElementById('btn-convert-roblox');
  btn.disabled = true;
  startPipelineUI(false);
  showStatus('Fetching 3D avatar from Roblox & auto-rigging in headless Blender...', 'info');

  try {
    const resp = await fetch('/api/convert/roblox', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        username,
        api_key: apiKey,
        target_height: parseFloat(optHeight.value),
        shader_mode: document.getElementById('opt-shader').value,
        mouth_style: document.getElementById('opt-mouth').value,
        enable_face_rig: document.getElementById('opt-facerig').checked,
        enable_spring_bones: document.getElementById('opt-springs').checked,
        tos_accepted: tosOk,
        title: document.getElementById('opt-title').value.trim() || username,
        author: username,
      }),
    });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || 'Conversion failed');
    finishPipelineUI(true);
    await loadVRM(data.vrm_url, data.filename, data, data.pack_url);
    showStatus(`Ready! Converted ${data.filename} (${data.human_bones_count} bones, ${data.mapped_morphs.length} expressions). Download .VRM or Full .ZIP Pack on the right!`, 'ok');
  } catch (err) {
    finishPipelineUI(false);
    showStatus(err.message, 'error');
  } finally {
    btn.disabled = false;
  }
});

// Upload files conversion
let selectedFiles = [];
const dropzone = document.getElementById('dropzone');
const fileInput = document.getElementById('file-input');
const fileListEl = document.getElementById('file-list');
const btnConvertUpload = document.getElementById('btn-convert-upload');

function handleFiles(files) {
  selectedFiles = Array.from(files);
  if (selectedFiles.length === 0) {
    fileListEl.textContent = 'No files selected';
    btnConvertUpload.disabled = true;
  } else {
    fileListEl.textContent = `${selectedFiles.length} file(s): ` + selectedFiles.map((f) => f.name).join(', ');
    btnConvertUpload.disabled = false;
  }
}

dropzone.addEventListener('click', () => fileInput.click());
fileInput.addEventListener('change', () => handleFiles(fileInput.files));
dropzone.addEventListener('dragover', (e) => {
  e.preventDefault();
  dropzone.classList.add('dragover');
});
dropzone.addEventListener('dragleave', () => dropzone.classList.remove('dragover'));
dropzone.addEventListener('drop', (e) => {
  e.preventDefault();
  dropzone.classList.remove('dragover');
  handleFiles(e.dataTransfer.files);
});

btnConvertUpload.addEventListener('click', async () => {
  if (selectedFiles.length === 0) return;
  const tosOk = document.getElementById('chk-tos-upload')?.checked ?? true;
  if (!tosOk) {
    return showStatus('Please confirm 3D asset ownership/permission before converting.', 'error');
  }
  btnConvertUpload.disabled = true;
  startPipelineUI(true);
  showStatus('Uploading 3D files & auto-rigging in headless Blender...', 'info');
  try {
    const fd = new FormData();
    for (const f of selectedFiles) fd.append('files', f);
    fd.append('target_height', optHeight.value);
    fd.append('shader_mode', document.getElementById('opt-shader').value);
    fd.append('mouth_style', document.getElementById('opt-mouth').value);
    fd.append('enable_face_rig', document.getElementById('opt-facerig').checked);
    fd.append('enable_spring_bones', document.getElementById('opt-springs').checked);
    fd.append('tos_accepted', tosOk);
    fd.append('title', document.getElementById('opt-title').value.trim() || 'CustomAvatar');

    const resp = await fetch('/api/convert/upload', { method: 'POST', body: fd });
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.detail || 'Upload conversion failed');
    finishPipelineUI(true);
    await loadVRM(data.vrm_url, data.filename, data, data.pack_url);
    showStatus(`Ready! Converted ${data.filename} — download your .VRM or Full .ZIP Pack on the right!`, 'ok');
  } catch (err) {
    finishPipelineUI(false);
    showStatus(err.message, 'error');
  } finally {
    btnConvertUpload.disabled = false;
  }
});

// Load sample Suspeeek.vrm
async function loadSample() {
  try {
    await loadVRM(
      '/api/samples/Suspeeek.vrm',
      'Suspeeek.vrm',
      {
        human_bones_count: 20,
        mapped_morphs: EXPR_LIST,
        spring_groups_count: 1,
      },
      '/api/samples/Suspeeek-VTuber-Pack.zip'
    );
    showStatus('Loaded demo avatar Suspeeek.vrm! Check any Roblox username on the left or test poses & expressions.', 'ok');
  } catch (err) {
    showStatus('Sample not built yet: ' + err.message, 'error');
  }
}
document.getElementById('btn-load-sample').addEventListener('click', () => {
  switchMainView('studio');
  loadSample();
});

// Auto-configure from /api/health on boot
fetch('/api/health')
  .then((r) => r.json())
  .then((h) => {
    serverHasApiKey = Boolean(h.server_api_key_configured);
    isPublicWebMode = Boolean(h.public_web_mode);
    if (isPublicWebMode) {
      document.querySelector('a[href="/dock"]')?.classList.add('hidden');
      document.getElementById('row-sync-obs')?.classList.add('hidden');
      if (inpVmcRelay) {
        inpVmcRelay.value = VMCPerformerSender.defaultRelayUrl(true);
      }
    }
    const badge = document.getElementById('server-key-badge');
    const lbl = document.getElementById('apikey-label');
    if (serverHasApiKey) {
      badge.textContent = '1-Click Public Mode';
      badge.className = 'pill-tag pill-ok';
      lbl.textContent = 'Personal Open Cloud Key (Optional — Server Key Active)';
    } else {
      badge.textContent = 'API Key or Upload';
      badge.className = 'pill-tag pill-info';
    }
    if (h.sample_available) {
      loadSample();
    } else {
      document.getElementById('btn-load-sample')?.classList.add('hidden');
      const uIn = document.getElementById('rblx-username');
      if (uIn && uIn.value === 'Suspeeek') uIn.value = '';
      const tIn = document.getElementById('opt-title');
      if (tIn && tIn.value === 'Suspeeek') tIn.value = 'MyRobloxVTuber';
    }
  })
  .catch(() => {});
