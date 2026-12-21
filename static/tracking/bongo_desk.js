/**
 * Bongo Cat / Gamer Desk 3D Prop + Real-Time Mouse & Keyboard IK Pose Solver.
 *
 * Orientation & Layout (looking at the avatar across their desk, matching Bongo Cat OBS overlays):
 *   - Viewer's LEFT  (-X) / Avatar's Right Arm: Tilted gaming mousepad + sculpted 3D gaming mouse
 *     (palm grips rear of mouse so LMB/RMB/scroll wheel remain clearly visible as cursor moves).
 *   - Viewer's RIGHT (+X) / Avatar's Left Arm: Mechanical 60% gaming keypad turned toward the avatar
 *     (SPACE/Shift near avatar's chest, A/S/D & Q/W/E/R in center, 1..6 along the outer edge,
 *     rotated 180° to match the avatar sitting behind the desk).
 */
import * as THREE from 'three';

export const BONGO_POSES = new Set(['bongo', 'bongo_peek', 'bongo_hype']);

// Full mechanical gaming keypad layout in keyboard-local space (+X = key left->right for the person typing,
// +Z = top->bottom rows for the person typing). Because the keyboardGroup is rotated 180° around Y to face
// the avatar sitting behind the desk, local (+Z) sits toward the avatar's chest (SPACE), and local (-Z)
// sits toward the camera/front edge (ESC, 1..6).
const KEYCAPS = [
  // Row 0: Number row (top of keyboard for the user behind the desk)
  { key: 'ESC',   label: 'ESC',   col: 0.0, row: 0, w: 1.0 },
  { key: '1',     label: '1',     col: 1.05, row: 0 },
  { key: '2',     label: '2',     col: 2.1,  row: 0 },
  { key: '3',     label: '3',     col: 3.15, row: 0 },
  { key: '4',     label: '4',     col: 4.2,  row: 0 },
  { key: '5',     label: '5',     col: 5.25, row: 0 },
  { key: '6',     label: '6',     col: 6.3,  row: 0 },
  // Row 1: Tab + Q W E R T
  { key: 'TAB',   label: 'TAB',   col: 0.18, row: 1, w: 1.35 },
  { key: 'Q',     label: 'Q',     col: 1.4,  row: 1 },
  { key: 'W',     label: 'W',     col: 2.45, row: 1 },
  { key: 'E',     label: 'E',     col: 3.5,  row: 1 },
  { key: 'R',     label: 'R',     col: 4.55, row: 1 },
  { key: 'T',     label: 'T',     col: 5.6,  row: 1 },
  // Row 2: Caps + A S D F G
  { key: 'CAPS',  label: '',      col: 0.28, row: 2, w: 1.55 },
  { key: 'A',     label: 'A',     col: 1.65, row: 2 },
  { key: 'S',     label: 'S',     col: 2.7,  row: 2 },
  { key: 'D',     label: 'D',     col: 3.75, row: 2 },
  { key: 'F',     label: 'F',     col: 4.8,  row: 2 },
  { key: 'G',     label: 'G',     col: 5.85, row: 2 },
  // Row 3: Shift + Z X C V
  { key: 'SHIFT', label: 'SHF',   col: 0.45, row: 3, w: 1.9 },
  { key: 'Z',     label: 'Z',     col: 2.0,  row: 3 },
  { key: 'X',     label: 'X',     col: 3.05, row: 3 },
  { key: 'C',     label: 'C',     col: 4.1,  row: 3 },
  { key: 'V',     label: 'V',     col: 5.15, row: 3 },
  // Row 4: Ctrl + Alt + Spacebar (closest to the avatar)
  { key: 'CTRL',  label: 'CTRL',  col: 0.25, row: 4, w: 1.4 },
  { key: 'ALT',   label: 'ALT',   col: 1.65, row: 4, w: 1.2 },
  { key: 'SPACE', label: 'SPACE', col: 4.2,  row: 4, w: 3.8 },
];

const KEY_EXTRA_ALIAS = {
  7: '6',
  B: 'SPACE',
};

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function makeKeycapTexture(label) {
  const cvs = document.createElement('canvas');
  cvs.width = 128;
  cvs.height = 96;
  const ctx = cvs.getContext('2d');

  // Tactile keycap face with subtle key-well bevel
  ctx.fillStyle = '#e2e8f0';
  ctx.fillRect(0, 0, 128, 96);
  ctx.fillStyle = '#ffffff';
  ctx.fillRect(10, 6, 108, 76);

  ctx.strokeStyle = '#334155';
  ctx.lineWidth = 5;
  ctx.strokeRect(4, 4, 120, 88);

  if (label) {
    ctx.fillStyle = '#0f172a';
    const fontSize = label.length > 3 ? 28 : (label.length > 1 ? 34 : 46);
    ctx.font = `900 ${fontSize}px Inter, Segoe UI, sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, 64, 44);
  }

  const tex = new THREE.CanvasTexture(cvs);
  tex.colorSpace = THREE.SRGBColorSpace;
  return tex;
}

export class BongoDeskRig {
  constructor(parentScene) {
    this.root = new THREE.Group();
    this.root.visible = false;
    this.root.name = 'BongoDeskRoot';
    parentScene.add(this.root);

    // Desk board angled gently (~16 deg) and deep enough to reach past the bottom of the OBS frame
    this.deskTilt = 0.28;
    this.deskAnchor = new THREE.Group();
    this.deskAnchor.rotation.x = this.deskTilt;
    this.root.add(this.deskAnchor);

    // Wide desk surface extending cleanly to bottom edge (z from -0.15 to +0.67) so hips/legs stay tucked behind desk
    const deskW = 1.68;
    const deskD = 0.82;
    const deskTopMat = new THREE.MeshStandardMaterial({
      color: 0xf8fafc,
      roughness: 0.72,
      metalness: 0.04,
    });
    const deskTrimMat = new THREE.MeshStandardMaterial({
      color: 0x0f172a,
      roughness: 0.60,
      metalness: 0.12,
    });

    const board = new THREE.Mesh(new THREE.BoxGeometry(deskW, 0.024, deskD), deskTopMat);
    board.position.set(0, -0.012, 0.26);
    this.deskAnchor.add(board);

    const trim = new THREE.Mesh(new THREE.BoxGeometry(deskW + 0.022, 0.020, deskD + 0.022), deskTrimMat);
    trim.position.set(0, -0.018, 0.26);
    this.deskAnchor.add(trim);

    // --- Left-of-viewer (-X): Gaming Mousepad + Sculpted 3D Mouse ---
    this.padCenter = new THREE.Vector3(-0.32, 0.002, 0.01);
    this.padHalfW = 0.165;
    this.padHalfD = 0.125;

    const padGroup = new THREE.Group();
    padGroup.position.copy(this.padCenter);
    padGroup.rotation.y = 0.10; // Slight natural desk-mat tilt like Bongo Cat overlay
    this.deskAnchor.add(padGroup);

    const padMat = new THREE.MeshStandardMaterial({
      color: 0x94a3b8,
      roughness: 0.85,
      metalness: 0.05,
    });
    const padMesh = new THREE.Mesh(
      new THREE.BoxGeometry(this.padHalfW * 2.1, 0.007, this.padHalfD * 2.1),
      padMat
    );
    padGroup.add(padMesh);

    const padBorder = new THREE.Mesh(
      new THREE.BoxGeometry(this.padHalfW * 2.18, 0.005, this.padHalfD * 2.18),
      deskTrimMat
    );
    padBorder.position.y = -0.0015;
    padGroup.add(padBorder);

    // Sculpted 3D Gaming Mouse (sized cleanly so LMB / RMB / glowing wheel stay visible ahead of paw)
    this.mouseGroup = new THREE.Group();
    this.mouseGroup.position.set(0, 0.018, 0);
    padGroup.add(this.mouseGroup);
    this.padGroup = padGroup;

    const mouseShellMat = new THREE.MeshStandardMaterial({
      color: 0x1e293b,
      roughness: 0.40,
      metalness: 0.25,
    });
    const mouseBase = new THREE.Mesh(new THREE.BoxGeometry(0.088, 0.024, 0.145), mouseShellMat);
    this.mouseGroup.add(mouseBase);

    // Rounded rear hump
    const mouseHump = new THREE.Mesh(
      new THREE.SphereGeometry(0.044, 16, 12),
      mouseShellMat
    );
    mouseHump.scale.set(1.0, 0.55, 1.45);
    mouseHump.position.set(0, 0.010, -0.016);
    this.mouseGroup.add(mouseHump);

    // Glowing RGB trim strip around mouse base
    const rgbStrip = new THREE.Mesh(
      new THREE.BoxGeometry(0.092, 0.005, 0.149),
      new THREE.MeshStandardMaterial({ color: 0x22d3ee, emissive: 0x06b6d4, emissiveIntensity: 0.9 })
    );
    rgbStrip.position.set(0, -0.009, 0);
    this.mouseGroup.add(rgbStrip);

    // Left / Right click paddles facing the avatar (-Z relative to camera = toward avatar? Wait: mouse buttons point away from palm!)
    // Since avatar sits at -Z and reaches forward toward +Z, mouse buttons sit on the +Z front end of the mouse!
    this.lmbMat = new THREE.MeshStandardMaterial({ color: 0x475569, roughness: 0.35 });
    this.rmbMat = new THREE.MeshStandardMaterial({ color: 0x475569, roughness: 0.35 });
    // Viewer's perspective looking at avatar from front: avatar's LMB (index finger) is on avatar's inner side (+X of mouse), RMB on outer side (-X)
    this.lmbMesh = new THREE.Mesh(new THREE.BoxGeometry(0.039, 0.011, 0.062), this.lmbMat);
    this.lmbMesh.position.set(0.021, 0.016, 0.038);
    this.rmbMesh = new THREE.Mesh(new THREE.BoxGeometry(0.039, 0.011, 0.062), this.rmbMat);
    this.rmbMesh.position.set(-0.021, 0.016, 0.038);
    this.mouseGroup.add(this.lmbMesh, this.rmbMesh);

    const scrollWheel = new THREE.Mesh(
      new THREE.CylinderGeometry(0.010, 0.010, 0.012, 12),
      new THREE.MeshStandardMaterial({ color: 0x22d3ee, emissive: 0x22d3ee, emissiveIntensity: 1.1 })
    );
    scrollWheel.rotation.z = Math.PI * 0.5;
    scrollWheel.position.set(0, 0.020, 0.038);
    this.mouseGroup.add(scrollWheel);

    // --- Right-of-viewer (+X): Realistic Mechanical Gaming Keyboard Oriented for the Avatar ---
    // Placed slightly forward (+0.075) so the avatar's left forearm/hand can rest cleanly on its rear edge
    // while every keycap on the board stays 100% visible to the OBS camera!
    this.kbCenter = new THREE.Vector3(0.24, 0.008, 0.075);
    this.kbGroup = new THREE.Group();
    this.kbGroup.position.copy(this.kbCenter);
    // Rotate 180° around Y so the keyboard faces the avatar sitting behind the desk,
    // with a slight ergonomic gamer angle (-0.10 rad)
    this.kbGroup.rotation.y = Math.PI - 0.10;
    this.deskAnchor.add(this.kbGroup);

    const kbW = 0.45;
    const kbD = 0.27;

    // Angled dark aluminum keyboard chassis
    const kbChassis = new THREE.Mesh(
      new THREE.BoxGeometry(kbW, 0.020, kbD),
      new THREE.MeshStandardMaterial({ color: 0x0f172a, roughness: 0.45, metalness: 0.35 })
    );
    kbChassis.position.set(0, 0.004, 0);
    this.kbGroup.add(kbChassis);

    // Recessed matte switch plate inside bezel
    const kbPlate = new THREE.Mesh(
      new THREE.BoxGeometry(kbW - 0.024, 0.006, kbD - 0.024),
      new THREE.MeshStandardMaterial({ color: 0x1e293b, roughness: 0.7 })
    );
    kbPlate.position.set(0, 0.013, 0);
    this.kbGroup.add(kbPlate);

    // Subtle RGB underglow rim around keyboard frame
    const kbGlow = new THREE.Mesh(
      new THREE.BoxGeometry(kbW + 0.008, 0.006, kbD + 0.008),
      new THREE.MeshStandardMaterial({ color: 0x6366f1, emissive: 0x4f46e5, emissiveIntensity: 0.75 })
    );
    kbGlow.position.set(0, -0.002, 0);
    this.kbGroup.add(kbGlow);

    // Upper-left indicator LEDs + USB cable plug at top edge of keyboard
    const cableStub = new THREE.Mesh(
      new THREE.CylinderGeometry(0.005, 0.005, 0.09, 8),
      new THREE.MeshStandardMaterial({ color: 0x334155, roughness: 0.6 })
    );
    cableStub.rotation.x = Math.PI * 0.5;
    cableStub.position.set(-0.12, 0.004, -kbD * 0.5 - 0.04);
    this.kbGroup.add(cableStub);

    // Sculpted 3D mechanical keycaps on top of the plate + bright press halo ring
    this.keyEntries = new Map();
    const colStep = 0.051;
    const rowStep = 0.048;
    for (const def of KEYCAPS) {
      const kw = (def.w || 1.0) * 0.043;
      const kd = 0.041;
      const mat = new THREE.MeshStandardMaterial({
        map: makeKeycapTexture(def.label),
        color: 0xffffff,
        emissive: 0x000000,
        roughness: 0.45,
      });
      const baseMat = new THREE.MeshStandardMaterial({
        color: 0x475569,
        emissive: 0x000000,
        roughness: 0.60,
      });

      const keyWrap = new THREE.Group();
      const kx = (def.col - 3.15) * colStep;
      const kz = (def.row - 2.0) * rowStep;
      const restY = 0.019;
      keyWrap.position.set(kx, restY, kz);

      // Tapered lower skirt + flat printed top cap for authentic mechanical keycap silhouette
      const capSkirt = new THREE.Mesh(new THREE.BoxGeometry(kw, 0.010, kd), baseMat);
      capSkirt.position.y = -0.002;
      const capTop = new THREE.Mesh(new THREE.BoxGeometry(kw * 0.86, 0.008, kd * 0.84), mat);
      capTop.position.y = 0.0055;
      keyWrap.add(capSkirt, capTop);

      this.kbGroup.add(keyWrap);
      this.keyEntries.set(def.key, {
        mesh: keyWrap,
        mat,
        baseMat,
        restY,
        localPos: new THREE.Vector3(kx, restY + 0.014, kz),
        pressAmt: 0,
      });
    }

    // Internal animation / smoothing state
    this._smoothMx = 0;
    this._smoothMy = 0;
    this._lastTapSeq = -1;
    this._tapPulse = 0;
    this._activeKeyTarget = 'W';
    this._lastHeldSet = new Set();
    this._boneCacheVrm = null;
    this._boneLengths = null;
    this._smoothedBones = {};
    this._curHipsY = null;
  }

  _inspectRigGeometry(vrm) {
    if (this._boneCacheVrm === vrm && this._boneLengths) return this._boneLengths;
    this._boneCacheVrm = vrm;
    vrm.scene.updateMatrixWorld(true);

    const wp = (name) => {
      const n = vrm.humanoid.getNormalizedBoneNode(name);
      return n ? n.getWorldPosition(new THREE.Vector3()) : null;
    };

    const pHips = wp('hips') || new THREE.Vector3(0, 0.74, 0);
    const pChest = wp('chest') || new THREE.Vector3(0, 1.06, 0);
    const pUpperChest = wp('upperChest') || pChest;
    const pHead = wp('head') || new THREE.Vector3(0, 1.26, 0);

    const pRUA = wp('rightUpperArm');
    const pRLA = wp('rightLowerArm');
    const pRH = wp('rightHand');
    const pLUA = wp('leftUpperArm');
    const pLLA = wp('leftLowerArm');
    const pLH = wp('leftHand');

    const dist = (a, b, fallback) => (a && b ? Math.max(0.08, a.distanceTo(b)) : fallback);

    this._boneLengths = {
      hipsY: pHips.y,
      chestY: pChest.y,
      upperChestY: pUpperChest.y,
      headY: pHead.y,
      rLenUA: dist(pRUA, pRLA, 0.14),
      rLenLA: dist(pRLA, pRH, 0.24),
      lLenUA: dist(pLUA, pLLA, 0.14),
      lLenLA: dist(pLLA, pLH, 0.24),
    };
    return this._boneLengths;
  }

  _solveArmIK(vrm, isRight, targetWorld, poleHintWorld, outQuats) {
    const prefix = isRight ? 'right' : 'left';
    const shNode = vrm.humanoid.getNormalizedBoneNode(`${prefix}Shoulder`);
    const uaNode = vrm.humanoid.getNormalizedBoneNode(`${prefix}UpperArm`);
    const laNode = vrm.humanoid.getNormalizedBoneNode(`${prefix}LowerArm`);
    if (!uaNode || !laNode) return;

    const dims = this._boneLengths;
    const L1 = isRight ? dims.rLenUA : dims.lLenUA;
    const L2 = isRight ? dims.rLenLA : dims.lLenLA;
    const restDir = isRight ? new THREE.Vector3(1, 0, 0) : new THREE.Vector3(-1, 0, 0);

    uaNode.parent.updateMatrixWorld(true);
    const pSh = uaNode.getWorldPosition(new THREE.Vector3());
    const vecToTarget = targetWorld.clone().sub(pSh);
    const rawDist = vecToTarget.length();
    const minReach = Math.abs(L1 - L2) + 0.04;
    const maxReach = (L1 + L2) * 0.96;
    const d = clamp(rawDist, minReach, maxReach);
    const dir = rawDist > 1e-5 ? vecToTarget.divideScalar(rawDist) : new THREE.Vector3(0, -1, 0.5).normalize();

    const poleProj = poleHintWorld.clone().addScaledVector(dir, -poleHintWorld.dot(dir));
    if (poleProj.lengthSq() < 1e-5) {
      poleProj.set(isRight ? -0.4 : 0.4, -0.5, -0.5);
      poleProj.addScaledVector(dir, -poleProj.dot(dir));
    }
    poleProj.normalize();

    const cosA = clamp((L1 * L1 + d * d - L2 * L2) / (2.0 * L1 * d), -0.99, 0.99);
    const sinA = Math.sqrt(Math.max(0.0, 1.0 - cosA * cosA));

    const upperWorldDir = dir.clone().multiplyScalar(cosA).addScaledVector(poleProj, sinA).normalize();
    const elbowPos = pSh.clone().addScaledVector(upperWorldDir, L1);
    const targetClamped = pSh.clone().addScaledVector(dir, d);
    const lowerWorldDir = targetClamped.sub(elbowPos).normalize();

    const uaParentWorldQ = uaNode.parent.getWorldQuaternion(new THREE.Quaternion());
    const invUaParentQ = uaParentWorldQ.clone().invert();

    const uLocal = upperWorldDir.clone().applyQuaternion(invUaParentQ).normalize();
    const lLocalInSh = lowerWorldDir.clone().applyQuaternion(invUaParentQ).normalize();

    const eX = isRight ? uLocal.clone() : uLocal.clone().negate();
    const bendAxis = isRight
      ? new THREE.Vector3().crossVectors(uLocal, lLocalInSh)
      : new THREE.Vector3().crossVectors(lLocalInSh, uLocal);
    if (bendAxis.lengthSq() < 1e-4) {
      bendAxis.set(0, 1, 0);
    } else {
      bendAxis.normalize();
    }
    const eZ = new THREE.Vector3().crossVectors(eX, bendAxis).normalize();
    const eY = new THREE.Vector3().crossVectors(eZ, eX).normalize();
    const qUA = new THREE.Quaternion().setFromRotationMatrix(
      new THREE.Matrix4().makeBasis(eX, eY, eZ)
    ).normalize();
    outQuats[`${prefix}UpperArm`] = qUA;

    const qUAWorld = uaParentWorldQ.clone().multiply(qUA);
    const lInUpper = lowerWorldDir.clone().applyQuaternion(qUAWorld.clone().invert()).normalize();
    const qLA = new THREE.Quaternion().setFromUnitVectors(restDir, lInUpper).normalize();
    outQuats[`${prefix}LowerArm`] = qLA;

    if (shNode && !outQuats[`${prefix}Shoulder`]) {
      outQuats[`${prefix}Shoulder`] = new THREE.Quaternion(0, 0, 0, 1);
    }
  }

  /**
   * Update the 3D desk, mouse, mechanical keyboard, and pose the VRM avatar cleanly at 60 FPS.
   */
  update(vrm, poseId, inputState, t, dt) {
    if (!vrm || !vrm.humanoid || !BONGO_POSES.has(poseId)) {
      this.root.visible = false;
      this._curHipsY = null;
      this._smoothedBones = {};
      return false;
    }

    const dims = this._inspectRigGeometry(vrm);
    this.root.visible = true;

    const isPeek = poseId === 'bongo_peek';
    const isHype = poseId === 'bongo_hype';

    // 1. Position Desk cleanly in front of chest/chin (never intersecting head/face, bottom runs past frame edge)
    const deskY = isPeek ? dims.upperChestY - 0.05 : dims.chestY - 0.09;
    const deskZ = isPeek ? 0.36 : 0.36;
    this.root.position.set(0, deskY, deskZ);
    this.root.updateMatrixWorld(true);

    // 2. Track real Mouse movement & clicks + Keyboard presses
    const rawMx = clamp(Number(inputState?.mx ?? 0), -1, 1);
    const rawMy = clamp(Number(inputState?.my ?? 0), -1, 1);
    const lmb = Boolean(inputState?.lmb);
    const rmb = Boolean(inputState?.rmb);
    const keysArr = Array.isArray(inputState?.keys) ? inputState.keys : [];
    const heldSet = new Set(keysArr.map((k) => String(k).toUpperCase()));
    const tapSeq = Number(inputState?.tap_seq ?? 0);
    const lastKey = String(inputState?.last_key || '').toUpperCase();

    let freshTapKey = '';
    if (tapSeq > this._lastTapSeq && lastKey) {
      this._lastTapSeq = tapSeq;
      freshTapKey = lastKey;
    } else {
      for (const k of heldSet) {
        if (!this._lastHeldSet.has(k)) {
          freshTapKey = k;
          break;
        }
      }
    }
    this._lastHeldSet = heldSet;

    if (freshTapKey) {
      this._tapPulse = 1.0;
      const mapped = this.keyEntries.has(freshTapKey)
        ? freshTapKey
        : (KEY_EXTRA_ALIAS[freshTapKey] || 'W');
      this._activeKeyTarget = mapped;
    } else if (heldSet.size > 0) {
      for (const k of heldSet) {
        const mapped = this.keyEntries.has(k) ? k : KEY_EXTRA_ALIAS[k];
        if (mapped) {
          this._activeKeyTarget = mapped;
          break;
        }
      }
      this._tapPulse = Math.max(this._tapPulse * Math.exp(-dt * 12.0), 0.78);
    } else {
      this._tapPulse *= Math.exp(-dt * 14.0);
    }

    const alphaIn = 1.0 - Math.exp(-dt * 28.0);
    this._smoothMx += (rawMx - this._smoothMx) * alphaIn;
    this._smoothMy += (rawMy - this._smoothMy) * alphaIn;

    // Move 3D Mouse inside Mousepad space (slightly forward so front LMB/RMB/wheel show clearly ahead of paw)
    const mouseLocalX = this._smoothMx * (this.padHalfW * 0.58);
    const mouseLocalZ = 0.032 + this._smoothMy * (this.padHalfD * 0.52);
    const clickDip = (lmb || rmb) ? -0.004 : 0.0;
    this.mouseGroup.position.set(mouseLocalX, 0.018 + clickDip, mouseLocalZ);
    this.mouseGroup.rotation.y = -this._smoothMx * 0.22;

    this.lmbMesh.position.y = lmb ? 0.012 : 0.016;
    this.rmbMesh.position.y = rmb ? 0.012 : 0.016;
    this.lmbMat.emissive.setHex(lmb ? 0x06b6d4 : 0x000000);
    this.lmbMat.emissiveIntensity = lmb ? 0.9 : 0.0;
    this.rmbMat.emissive.setHex(rmb ? 0xf472b6 : 0x000000);
    this.rmbMat.emissiveIntensity = rmb ? 0.9 : 0.0;

    // Animate mechanical keycaps lighting, bright switch-plate glow & downward press travel
    for (const [k, entry] of this.keyEntries.entries()) {
      let pressed = heldSet.has(k);
      if (!pressed) {
        for (const held of heldSet) {
          if (KEY_EXTRA_ALIAS[held] === k) {
            pressed = true;
            break;
          }
        }
      }
      const targetPress = pressed ? 1.0 : 0.0;
      entry.pressAmt += (targetPress - entry.pressAmt) * (1.0 - Math.exp(-dt * 34.0));
      entry.mesh.position.y = entry.restY - entry.pressAmt * 0.006;
      if (entry.pressAmt > 0.15) {
        entry.mat.color.setHex(0x67e8f9);
        entry.mat.emissive.setHex(0x06b6d4);
        entry.mat.emissiveIntensity = entry.pressAmt * 1.45;
        entry.baseMat.color.setHex(0x22d3ee);
        entry.baseMat.emissive.setHex(0x22d3ee);
        entry.baseMat.emissiveIntensity = entry.pressAmt * 1.3;
      } else {
        entry.mat.color.setHex(0xffffff);
        entry.mat.emissive.setHex(0x000000);
        entry.mat.emissiveIntensity = 0.0;
        entry.baseMat.color.setHex(0x475569);
        entry.baseMat.emissive.setHex(0x000000);
        entry.baseMat.emissiveIntensity = 0.0;
      }
    }

    // 3. Apply Core Spine / Head / Tucked Seated Legs (hidden neatly behind the desk)
    const bobRate = isHype ? 6.5 : 2.3;
    const bounceWave = Math.sin(t * bobRate);
    const tapHeadBob = this._tapPulse * (isHype ? -0.10 : -0.055);
    const mouseLookYaw = -this._smoothMx * (isHype ? 0.26 : 0.18);
    const mouseLookPitch = -this._smoothMy * 0.10;

    const corePose = {
      hips: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(
          isPeek ? -0.10 : (isHype ? -0.16 : -0.11),
          mouseLookYaw * 0.25,
          bounceWave * (isHype ? 0.035 : 0.015),
          'YXZ'
        )
      ),
      spine: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(
          (isPeek ? -0.06 : -0.10) + tapHeadBob * 0.25,
          mouseLookYaw * 0.25,
          0,
          'YXZ'
        )
      ),
      chest: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(isHype ? -0.08 : -0.04, mouseLookYaw * 0.20, bounceWave * 0.015, 'YXZ')
      ),
      upperChest: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(tapHeadBob * 0.25, mouseLookYaw * 0.18, 0, 'YXZ')
      ),
      neck: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(0.04 + mouseLookPitch * 0.4, mouseLookYaw * 0.35, 0, 'YXZ')
      ),
      head: new THREE.Quaternion().setFromEuler(
        new THREE.Euler(
          0.08 + mouseLookPitch * 0.6 + tapHeadBob + Math.sin(t * 1.8) * 0.02,
          mouseLookYaw * 0.45,
          bounceWave * (isHype ? 0.05 : 0.02) - this._smoothMx * 0.05,
          'YXZ'
        )
      ),
      // Tuck seated legs backward behind the desk so thighs/feet stay out of frame
      rightUpperLeg: new THREE.Quaternion().setFromEuler(new THREE.Euler(1.52, 0.06, -0.08)),
      leftUpperLeg: new THREE.Quaternion().setFromEuler(new THREE.Euler(1.52, -0.06, 0.08)),
      rightLowerLeg: new THREE.Quaternion().setFromEuler(new THREE.Euler(-1.90, 0, 0)),
      leftLowerLeg: new THREE.Quaternion().setFromEuler(new THREE.Euler(-1.90, 0, 0)),
      rightFoot: new THREE.Quaternion().setFromEuler(new THREE.Euler(0.25, 0, 0)),
      leftFoot: new THREE.Quaternion().setFromEuler(new THREE.Euler(0.25, 0, 0)),
    };

    const fastPoseAlpha = 1.0 - Math.exp(-dt * 24.0);
    for (const [bname, targetQ] of Object.entries(corePose)) {
      const node = vrm.humanoid.getNormalizedBoneNode(bname);
      if (!node) continue;
      if (!this._smoothedBones[bname]) {
        this._smoothedBones[bname] = node.quaternion.clone();
      }
      this._smoothedBones[bname].slerp(targetQ, fastPoseAlpha).normalize();
      node.quaternion.copy(this._smoothedBones[bname]);
    }

    const hipsNode = vrm.humanoid.getNormalizedBoneNode('hips');
    if (hipsNode) {
      const hipsTargetY = dims.hipsY + (isPeek ? -0.09 : -0.02) + Math.abs(bounceWave) * (isHype ? 0.015 : 0.004);
      if (this._curHipsY === null) this._curHipsY = hipsNode.position.y;
      this._curHipsY += (hipsTargetY - this._curHipsY) * fastPoseAlpha;
      hipsNode.position.set(0, this._curHipsY, isPeek ? -0.08 : -0.05);
    }

    // 4. Solve Exact 2-Bone Arm IK for Mouse Hand (-X) & Keyboard Hand (+X)
    this.padGroup.updateMatrixWorld(true);
    this.kbGroup.updateMatrixWorld(true);

    // Target 1: Right Wrist anchored BEHIND the mouse hump (-0.115 in mouse local Z) so the blocky Roblox hand
    // touches the palm rest while LMB, RMB, and the glowing cyan scroll wheel remain 100% visible in front!
    const mousePalmWorld = this.mouseGroup.localToWorld(
      new THREE.Vector3(-0.015, 0.068 + clickDip * 1.5, -0.115)
    );
    const rightPole = new THREE.Vector3(-0.62, -0.35, -0.58);
    const armQuats = {};
    armQuats.rightShoulder = new THREE.Quaternion().setFromEuler(new THREE.Euler(0, 0.14, -0.06));
    this._solveArmIK(vrm, true, mousePalmWorld, rightPole, armQuats);

    armQuats.rightHand = new THREE.Quaternion().setFromEuler(
      new THREE.Euler(0.18, 0.14, (lmb || rmb) ? -0.26 : -0.06)
    );

    // Target 2: Left Lower Arm & Hand — Stays resting comfortably on the keyboard's avatar-side wrist rim
    // even when idle (nothing pressed), and shifts/taps subtly toward the active key while keeping the
    // entire keycap layout + glowing pressed key 100% uncovered and visible to the OBS camera!
    const keyEntry = this.keyEntries.get(this._activeKeyTarget) || this.keyEntries.get('W');
    const tapT = clamp(this._tapPulse, 0.0, 1.0);
    const activeKx = keyEntry ? keyEntry.localPos.x : 0.0;
    const activeKz = keyEntry ? keyEntry.localPos.z : 0.0;

    // Rest wrist on the avatar-side (+Z in rotated kbGroup) & slightly outer-right (-X in rotated kbGroup)
    // edge of the keyboard so fingertips lightly frame the rear edge of the keys without occluding them!
    const idleWristLocal = new THREE.Vector3(
      -0.11,
      0.072 + Math.sin(t * 2.2) * 0.004,
      0.165
    );
    const tapWristLocal = new THREE.Vector3(
      clamp(activeKx * 0.55 - 0.09, -0.22, 0.04),
      0.052,
      clamp(activeKz * 0.35 + 0.145, 0.105, 0.185)
    );

    const pawHoverWorld = this.kbGroup.localToWorld(idleWristLocal);
    const keyTapWorld = this.kbGroup.localToWorld(tapWristLocal);
    const leftTargetWorld = pawHoverWorld.clone().lerp(keyTapWorld, tapT);

    const leftPole = new THREE.Vector3(0.65, -0.35, -0.58);
    armQuats.leftShoulder = new THREE.Quaternion().setFromEuler(
      new THREE.Euler(0, -0.14, isHype ? 0.06 * tapT : 0.04)
    );
    this._solveArmIK(vrm, false, leftTargetWorld, leftPole, armQuats);

    // Keep hand flat & resting cleanly over the keyboard rim (slight downward slap dip on press)
    armQuats.leftHand = new THREE.Quaternion().setFromEuler(
      new THREE.Euler(
        0.16,
        -0.16,
        0.08 + tapT * 0.22
      )
    );

    const armAlpha = 1.0 - Math.exp(-dt * 34.0);
    for (const [bname, targetQ] of Object.entries(armQuats)) {
      const node = vrm.humanoid.getNormalizedBoneNode(bname);
      if (!node) continue;
      if (!this._smoothedBones[bname]) {
        this._smoothedBones[bname] = node.quaternion.clone();
      }
      this._smoothedBones[bname].slerp(targetQ, armAlpha).normalize();
      node.quaternion.copy(this._smoothedBones[bname]);
    }

    return true;
  }
}
