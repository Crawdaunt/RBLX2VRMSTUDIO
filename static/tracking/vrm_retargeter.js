/**
 * Roblox-Aware Full-Body VRM 0.0 Retargeter for MediaPipe Pose (Full) + Hand + Face Landmarks.
 *
 * Character Local Space in @pixiv/three-vrm@3 (VRM 0.0):
 *   +X = Character Right (rightUpperArm rest dir)
 *   -X = Character Left  (leftUpperArm rest dir)
 *   +Y = Character Up    (spine/chest/upperChest/neck/head rest dir)
 *   -Y = Character Down  (upperLeg/lowerLeg rest dir)
 *   -Z = Character Forward (face & toes rest dir)
 *
 * Features:
 *   - 4-bone articulated torso (hips -> spine -> chest -> upperChest) with seated desk stabilization
 *   - High-precision 478-point FaceLandmarker 4x4 head matrix (with seamless Pose fallback)
 *   - Gimbal-free elbow pole-vector UpperArm + hinge LowerArm kinematics
 *   - 3-DOF mitt-hand wrist solver with anti-dropout hold/decay + dynamic finger support
 *   - World-space camera-tilt calibration (keeps both torso and arms aligned)
 */
import * as THREE from 'three';
import {
  OneEuroFilter,
  OneEuroQuatFilter,
  OneEuroVec3Filter,
  PoseCalibrator,
  presetToOneEuroParams,
  presetToScalarOneEuroParams,
} from './filters.js';

const IDENTITY_Q = new THREE.Quaternion(0, 0, 0, 1);
const DIR_POS_X = new THREE.Vector3(1, 0, 0);
const DIR_NEG_X = new THREE.Vector3(-1, 0, 0);
const DIR_POS_Y = new THREE.Vector3(0, 1, 0);
const DIR_NEG_Y = new THREE.Vector3(0, -1, 0);
const DIR_NEG_Z = new THREE.Vector3(0, 0, -1);

const CORE_BONES = [
  'hips', 'spine', 'chest', 'upperChest', 'neck', 'head',
  'leftShoulder', 'leftUpperArm', 'leftLowerArm', 'leftHand',
  'rightShoulder', 'rightUpperArm', 'rightLowerArm', 'rightHand',
  'leftUpperLeg', 'leftLowerLeg', 'leftFoot',
  'rightUpperLeg', 'rightLowerLeg', 'rightFoot',
];

const FINGER_CHAINS = {
  Thumb:  [[1, 2, 'ThumbProximal'], [2, 3, 'ThumbIntermediate'], [3, 4, 'ThumbDistal']],
  Index:  [[5, 6, 'IndexProximal'], [6, 7, 'IndexIntermediate'], [7, 8, 'IndexDistal']],
  Middle: [[9, 10, 'MiddleProximal'], [10, 11, 'MiddleIntermediate'], [11, 12, 'MiddleDistal']],
  Ring:   [[13, 14, 'RingProximal'], [14, 15, 'RingIntermediate'], [15, 16, 'RingDistal']],
  Little: [[17, 18, 'LittleProximal'], [18, 19, 'LittleIntermediate'], [19, 20, 'LittleDistal']],
};

function clamp(v, lo, hi) {
  return Math.max(lo, Math.min(hi, v));
}

function smoothstep(edge0, edge1, x) {
  const t = clamp((x - edge0) / Math.max(1e-6, edge1 - edge0), 0.0, 1.0);
  return t * t * (3.0 - 2.0 * t);
}

function clampEulerQuat(quat, minX, maxX, minY, maxY, minZ, maxZ, order = 'YXZ') {
  const e = new THREE.Euler().setFromQuaternion(quat, order);
  e.x = clamp(e.x, minX, maxX);
  e.y = clamp(e.y, minY, maxY);
  e.z = clamp(e.z, minZ, maxZ);
  return new THREE.Quaternion().setFromEuler(e);
}

function quatScale(quat, factor) {
  return new THREE.Quaternion().copy(IDENTITY_Q).slerp(quat, clamp(factor, 0, 1));
}

function safeSetFromUnitVectors(fromVec, toVec) {
  const dot = clamp(fromVec.dot(toVec), -1.0, 1.0);
  if (dot < -0.9995) {
    // 180-deg fallback around +Y/+Z instead of undefined axis jump
    const ortho = Math.abs(fromVec.y) < 0.9 ? new THREE.Vector3(0, 1, 0) : new THREE.Vector3(0, 0, 1);
    const axis = new THREE.Vector3().crossVectors(fromVec, ortho).normalize();
    return new THREE.Quaternion().setFromAxisAngle(axis, Math.PI);
  }
  return new THREE.Quaternion().setFromUnitVectors(fromVec, toVec);
}

/**
 * Extract pure pitch+roll (alignment of current upVec to +Y) without horizontal yaw.
 */
function tiltToVerticalQuat(upVec) {
  const u = upVec.clone().normalize();
  if (u.lengthSq() < 1e-6) return IDENTITY_Q.clone();
  return safeSetFromUnitVectors(u, DIR_POS_Y);
}

/**
 * Convert MediaPipe 3D world landmark into VRM 0.0 Character Space (+X Right, +Y Up, -Z Forward).
 */
export function mpPointToVrm(pt, mirror = true, out = new THREE.Vector3()) {
  if (!pt) return out.set(0, 0, 0);
  out.set(mirror ? pt.x : -pt.x, -pt.y, pt.z);
  return out;
}

/**
 * Convert MediaPipe FaceLandmarker 4x4 transformation matrix (column-major)
 * into VRM 0.0 Character Local Space quaternion.
 */
function faceMatrixToVrmQuat(matrixArr, mirror = true) {
  if (!matrixArr || matrixArr.length < 16) return null;
  const m = new THREE.Matrix4().fromArray(matrixArr);
  const rotM = new THREE.Matrix4().extractRotation(m);
  const qMp = new THREE.Quaternion().setFromRotationMatrix(rotM).normalize();
  // MediaPipe face metric space: +X viewer-right, +Y up, +Z toward camera.
  // Rotate 180 deg around Y -> VRM Character Space (+X char-right, +Y up, -Z forward),
  // with horizontal reflection when mirror=true.
  const qVrm = mirror
    ? new THREE.Quaternion(-qMp.x, -qMp.y, qMp.z, qMp.w)
    : new THREE.Quaternion(-qMp.x, qMp.y, -qMp.z, qMp.w);
  return qVrm.normalize();
}

export class VRMFullBodyRetargeter {
  constructor() {
    this.mode = 'full';        // 'full' | 'upper'
    this.lockHips = true;      // true = keep avatar centered at origin
    this.trackFace = true;     // map FaceLandmarker blink & mouth blendshapes
    this.smoothing = 0.45;     // 0.0 (fast) .. 1.0 (ultra smooth)

    this.calibrator = new PoseCalibrator();
    this._quatFilters = new Map();
    this._hipPosFilter = new OneEuroVec3Filter(1.8, 0.9, 1.4);
    this._exprFilters = new Map();

    this._legVisibilityBlend = 0.0;
    this._lastApplyTime = null;
    this._lastShoulderPos = null;

    // Anti-dropout wrist memory so 1-3 missed hand frames don't snap wrists back to neutral
    this._handHold = {
      right: { quat: IDENTITY_Q.clone(), twist: 0, ts: -10, fingers: {} },
      left: { quat: IDENTITY_Q.clone(), twist: 0, ts: -10, fingers: {} },
    };

    // Cached per-VRM capabilities (inspected once on VRM load)
    this._inspectedVrm = null;
    this._hasUpperChest = false;
    this._hasLeftFingers = false;
    this._hasRightFingers = false;
    this._availableFingerBones = new Set();

    // Latest solved state (for Three.js render loop & /ws/obs forwarding)
    this.active = false;
    this.lastFrameAgeSec = 999;
    this.lastTimestampSec = 0;
    this.solvedBoneQuats = {};    // boneName -> THREE.Quaternion
    this.solvedHipOffset = new THREE.Vector3(0, 0, 0);
    this.solvedExpressions = {};  // unified expr key -> 0..1
  }

  setSmoothing(strength) {
    this.smoothing = clamp(Number(strength) || 0.45, 0.0, 1.0);
    const qParams = presetToOneEuroParams(this.smoothing);
    const sParams = presetToScalarOneEuroParams(this.smoothing);
    for (const f of this._quatFilters.values()) f.setParams(qParams);
    this._hipPosFilter.setParams(sParams);
    for (const f of this._exprFilters.values()) f.setParams(sParams);
  }

  resetFilters() {
    for (const f of this._quatFilters.values()) f.reset();
    this._hipPosFilter.reset();
    for (const f of this._exprFilters.values()) f.reset();
    this._handHold.right = { quat: IDENTITY_Q.clone(), twist: 0, ts: -10, fingers: {} };
    this._handHold.left = { quat: IDENTITY_Q.clone(), twist: 0, ts: -10, fingers: {} };
    this._lastShoulderPos = null;
    this.solvedBoneQuats = {};
    this.solvedHipOffset.set(0, 0, 0);
    this.solvedExpressions = {};
  }

  inspectVrm(vrm) {
    if (!vrm || !vrm.humanoid) return;
    if (this._inspectedVrm === vrm) return;
    this._inspectedVrm = vrm;
    this._availableFingerBones.clear();

    const hb = vrm.humanoid.humanBones || {};
    this._hasUpperChest = Boolean(hb.upperChest);

    for (const side of ['left', 'right']) {
      for (const segs of Object.values(FINGER_CHAINS)) {
        for (const [, , suffix] of segs) {
          const bname = `${side}${suffix}`;
          if (hb[bname]) {
            this._availableFingerBones.add(bname);
          }
        }
      }
    }
    this._hasLeftFingers = this._availableFingerBones.has('leftIndexProximal');
    this._hasRightFingers = this._availableFingerBones.has('rightIndexProximal');
    this.resetFilters();
  }

  _getQuatFilter(boneName) {
    let f = this._quatFilters.get(boneName);
    if (!f) {
      const p = presetToOneEuroParams(this.smoothing);
      // Spine & hips filter slightly softer than fast hands/head
      const isCore = boneName === 'hips' || boneName === 'spine' || boneName === 'chest' || boneName === 'upperChest';
      f = new OneEuroQuatFilter(isCore ? p.minCutoff * 0.85 : p.minCutoff, p.beta, p.dCutoff);
      this._quatFilters.set(boneName, f);
    }
    return f;
  }

  _getExprFilter(key) {
    let f = this._exprFilters.get(key);
    if (!f) {
      const p = presetToScalarOneEuroParams(Math.max(0.1, this.smoothing * 0.6));
      f = new OneEuroFilter(p.minCutoff, p.beta, p.dCutoff);
      this._exprFilters.set(key, f);
    }
    return f;
  }

  /**
   * Solve full-body bone rotations, hip offset, and facial expressions from a VisionRunner packet.
   */
  solveFromPacket(packet, vrm = null) {
    if (vrm) this.inspectVrm(vrm);
    if (!packet) return null;

    const tSec = packet.timestampSec || performance.now() * 0.001;
    const mirror = packet.mirror !== false;
    const pw = packet.poseWorldLandmarks;
    const p2d = packet.poseLandmarks2D;

    const rawLocals = {};
    let rawHipOffset = new THREE.Vector3(0, 0, 0);

    if (pw && pw.length >= 33) {
      const IDX = mirror
        ? {
            nose: 0, rEye: 2, lEye: 5, rEar: 7, lEar: 8,
            rShoulder: 11, lShoulder: 12,
            rElbow: 13, lElbow: 14,
            rWrist: 15, lWrist: 16,
            rHip: 23, lHip: 24,
            rKnee: 25, lKnee: 26,
            rAnkle: 27, lAnkle: 28,
            rFootIdx: 31, lFootIdx: 32,
          }
        : {
            nose: 0, rEye: 5, lEye: 2, rEar: 8, lEar: 7,
            rShoulder: 12, lShoulder: 11,
            rElbow: 14, lElbow: 13,
            rWrist: 16, lWrist: 15,
            rHip: 24, lHip: 23,
            rKnee: 26, lKnee: 25,
            rAnkle: 28, lAnkle: 27,
            rFootIdx: 32, lFootIdx: 31,
          };

      const vis = (i) => (p2d && p2d[i] && p2d[i].visibility !== undefined ? p2d[i].visibility : 1.0);
      const P = (i, origin = null) => {
        const v = mpPointToVrm(pw[i], mirror, new THREE.Vector3());
        if (origin) v.sub(origin);
        this.calibrator.applyWorldTilt(v);
        return v;
      };

      // Raw (unleveled) spine vector for optional camera-tilt calibration capture
      const rawShR = mpPointToVrm(pw[IDX.rShoulder], mirror, new THREE.Vector3());
      const rawShL = mpPointToVrm(pw[IDX.lShoulder], mirror, new THREE.Vector3());
      const rawHipR = mpPointToVrm(pw[IDX.rHip], mirror, new THREE.Vector3());
      const rawHipL = mpPointToVrm(pw[IDX.lHip], mirror, new THREE.Vector3());
      const rawMidSh = rawShR.clone().add(rawShL).multiplyScalar(0.5);
      const rawMidHip = rawHipR.clone().add(rawHipL).multiplyScalar(0.5);
      const rawHipVis = Math.min(vis(IDX.rHip), vis(IDX.lHip));
      const rawSpineAxis = rawMidSh.clone().sub(rawMidHip).normalize();

      // Convert points relative to midHip and apply camera-tilt leveling BEFORE solving torso/head/arms!
      const pNose = P(IDX.nose, rawMidHip);
      const pREar = P(IDX.rEar, rawMidHip);
      const pLEar = P(IDX.lEar, rawMidHip);
      const pRSh = P(IDX.rShoulder, rawMidHip);
      const pLSh = P(IDX.lShoulder, rawMidHip);
      const pREl = P(IDX.rElbow, rawMidHip);
      const pLEl = P(IDX.lElbow, rawMidHip);
      const pRWr = P(IDX.rWrist, rawMidHip);
      const pLWr = P(IDX.lWrist, rawMidHip);
      const pRHip = P(IDX.rHip, rawMidHip);
      const pLHip = P(IDX.lHip, rawMidHip);
      const pRKnee = P(IDX.rKnee, rawMidHip);
      const pLKnee = P(IDX.lKnee, rawMidHip);
      const pRAnk = P(IDX.rAnkle, rawMidHip);
      const pLAnk = P(IDX.lAnkle, rawMidHip);
      const pRFoot = P(IDX.rFootIdx, rawMidHip);
      const pLFoot = P(IDX.lFootIdx, rawMidHip);

      const midHip = pRHip.clone().add(pLHip).multiplyScalar(0.5);
      const midSh = pRSh.clone().add(pLSh).multiplyScalar(0.5);

      const lowerVis = Math.min(vis(IDX.rHip), vis(IDX.lHip), vis(IDX.rKnee), vis(IDX.lKnee));
      const dtVis = this._lastApplyTime ? clamp(tSec - this._lastApplyTime, 0.005, 0.2) : 0.033;
      this._lastApplyTime = tSec;

      const wantLegs = this.mode === 'full' && lowerVis >= 0.46;
      this._legVisibilityBlend += ((wantLegs ? 1.0 : 0.0) - this._legVisibilityBlend) * (1.0 - Math.exp(-dtVis * 5.0));
      const legW = this._legVisibilityBlend;

      // --- 1. Stabilized Core Torso (Hips, Spine, Chest, UpperChest) ---
      const shRight = pRSh.clone().sub(pLSh).normalize();
      const hipRight = pRHip.clone().sub(pLHip).normalize();

      // In seated / desk mode (low hip visibility), MediaPipe's hip Z is noisy/hallucinated!
      // Construct an upright desk spine axis from shoulder lateral offset + softened depth, blending
      // smoothly to true full-body hip-to-shoulder spine when legs/hips are visible.
      const shYawSigned = Math.asin(clamp(-shRight.z, -1, 1));
      const shRollSigned = Math.asin(clamp(-shRight.y, -1, 1));
      const rawSpineFull = midSh.clone().sub(midHip).normalize();

      // Estimate gentle forward/back torso lean in seated mode from shoulder scale or slight damped hip Z
      const deskSpineUp = new THREE.Vector3(
        clamp(rawSpineFull.x * 0.65, -0.35, 0.35),
        1.0,
        clamp(rawSpineFull.z * 0.28, -0.25, 0.25)
      ).normalize();
      const spineUp = deskSpineUp.clone().lerp(rawSpineFull, smoothstep(0.25, 0.85, legW)).normalize();

      // Hips rotation: smooth roll/yaw in desk mode, full grounded follow in standing mode
      const deskHipRight = new THREE.Vector3(Math.cos(shYawSigned * 0.35), 0, -Math.sin(shYawSigned * 0.35)).normalize();
      const effHipRight = deskHipRight.clone().lerp(hipRight, smoothstep(0.35, 0.90, legW)).normalize();
      const hipBack = new THREE.Vector3().crossVectors(effHipRight, spineUp).normalize();
      const hipUpOrtho = new THREE.Vector3().crossVectors(hipBack, effHipRight).normalize();
      const qHipsFull = new THREE.Quaternion().setFromRotationMatrix(
        new THREE.Matrix4().makeBasis(effHipRight, hipUpOrtho, hipBack)
      );

      // Upper torso basis from shoulders & spineUp
      const chBack = new THREE.Vector3().crossVectors(shRight, spineUp).normalize();
      const chUpOrtho = new THREE.Vector3().crossVectors(chBack, shRight).normalize();
      const qChestFull = new THREE.Quaternion().setFromRotationMatrix(
        new THREE.Matrix4().makeBasis(shRight, chUpOrtho, chBack)
      );

      const qHipsWorld = clampEulerQuat(
        quatScale(qHipsFull, 0.38 + 0.32 * legW),
        -0.32, 0.36, -0.65, 0.65, -0.28, 0.28
      );
      const qTorsoTarget = clampEulerQuat(
        qChestFull,
        -0.45, 0.52, -0.82, 0.82, -0.40, 0.40
      );
      const qTorsoRel = qHipsWorld.clone().invert().multiply(qTorsoTarget);

      rawLocals.hips = qHipsWorld;
      if (this._hasUpperChest) {
        rawLocals.spine = quatScale(qTorsoRel, 0.34);
        rawLocals.chest = quatScale(qTorsoRel, 0.34);
        rawLocals.upperChest = quatScale(qTorsoRel, 0.32);
      } else {
        rawLocals.spine = quatScale(qTorsoRel, 0.45);
        rawLocals.chest = quatScale(qTorsoRel, 0.55);
      }

      const qChestWorld = qHipsWorld
        .clone()
        .multiply(rawLocals.spine)
        .multiply(rawLocals.chest)
        .multiply(rawLocals.upperChest || IDENTITY_Q);

      // --- 2. High-Precision Head & Neck (478-pt FaceMatrix Primary + Pose Nose/Ear Fallback) ---
      let qHeadWorld = null;
      const qFaceMatrix = faceMatrixToVrmQuat(packet.faceMatrix, mirror);
      if (qFaceMatrix) {
        // Apply world camera-tilt compensation to FaceMatrix too
        qHeadWorld = this.calibrator.isCalibrated
          ? this.calibrator.cameraLevelInv.clone().multiply(qFaceMatrix).normalize()
          : qFaceMatrix;
      } else {
        const headRight = pREar.clone().sub(pLEar);
        if (headRight.lengthSq() < 1e-5) headRight.copy(shRight);
        else headRight.normalize();
        const midEar = pREar.clone().add(pLEar).multiplyScalar(0.5);
        const noseFwd = pNose.clone().sub(midEar);
        noseFwd.y += 0.025;
        if (noseFwd.lengthSq() < 1e-5) noseFwd.copy(DIR_NEG_Z);
        noseFwd.normalize();

        const headBack = noseFwd.clone().negate();
        const headUp = new THREE.Vector3().crossVectors(headBack, headRight).normalize();
        const headRightOrtho = new THREE.Vector3().crossVectors(headUp, headBack).normalize();
        qHeadWorld = new THREE.Quaternion().setFromRotationMatrix(
          new THREE.Matrix4().makeBasis(headRightOrtho, headUp, headBack)
        );
      }

      const qHeadRelChest = clampEulerQuat(
        qChestWorld.clone().invert().multiply(qHeadWorld),
        -0.62, 0.62,
        -1.00, 1.00,
        -0.50, 0.50
      );
      rawLocals.neck = quatScale(qHeadRelChest, 0.34);
      rawLocals.head = quatScale(qHeadRelChest, 0.66);

      // --- 3. Anatomical Shoulders, Pole-Vector Arms & Anti-Dropout 3-DOF Mitt-Hands ---
      const solveArmSide = (isRight, pSh, pEl, pWr, visArm) => {
        const prefix = isRight ? 'right' : 'left';
        const restDir = isRight ? DIR_POS_X : DIR_NEG_X;

        if (visArm < 0.25) {
          // Arm out of frame -> relax into natural non-clipping VTuber A-pose
          rawLocals[`${prefix}Shoulder`] = IDENTITY_Q.clone();
          rawLocals[`${prefix}UpperArm`] = new THREE.Quaternion().setFromEuler(
            new THREE.Euler(0, isRight ? 0.16 : -0.16, isRight ? -1.00 : 1.00)
          );
          rawLocals[`${prefix}LowerArm`] = new THREE.Quaternion().setFromEuler(
            new THREE.Euler(0, isRight ? 0.20 : -0.20, isRight ? 0.08 : -0.08)
          );
          rawLocals[`${prefix}Hand`] = IDENTITY_Q.clone();
          return;
        }

        // Compute upper-arm vector in Character Space with smooth ribcage clearance (no abrupt jumps!)
        const dUA = pEl.clone().sub(pSh);
        if (dUA.lengthSq() < 1e-5) dUA.copy(restDir);
        dUA.normalize();

        const sideSign = isRight ? 1.0 : -1.0;
        const lowBlend = smoothstep(-0.05, -0.45, dUA.y) * smoothstep(-0.45, -0.10, dUA.z);
        if (lowBlend > 0.001) {
          const minOut = 0.20 * lowBlend;
          if (sideSign * dUA.x < minOut) {
            dUA.x = sideSign * minOut;
            dUA.normalize();
          }
        }

        // Natural clavicle shrug & slight forward reach when raising/reaching arm
        const shSpan = Math.max(0.18, pRSh.distanceTo(pLSh));
        const shrugZ = clamp(((pSh.y - midSh.y) / shSpan) * 0.45 + Math.max(0, dUA.y) * 0.10, -0.08, 0.16);
        const reachY = clamp(-dUA.z * 0.09, -0.10, 0.12);
        const qShoulderLocal = new THREE.Quaternion().setFromEuler(
          new THREE.Euler(0, isRight ? reachY : -reachY, isRight ? shrugZ : -shrugZ, 'YXZ')
        );
        rawLocals[`${prefix}Shoulder`] = qShoulderLocal;
        const qShoulderWorld = qChestWorld.clone().multiply(qShoulderLocal);
        const invShoulderWorld = qShoulderWorld.clone().invert();

        // Forearm vector in Character Space
        const dLA = pWr.clone().sub(pEl);
        if (dLA.lengthSq() < 1e-5) dLA.copy(dUA);
        dLA.normalize();

        const dUAInSh = dUA.clone().applyQuaternion(invShoulderWorld).normalize();
        const dLAInSh = dLA.clone().applyQuaternion(invShoulderWorld).normalize();

        // Shortest-arc fallback orientation for straight arms (with natural subtle palm-down roll)
        const qUA_ShortArc = safeSetFromUnitVectors(restDir, dUAInSh);
        const fallbackPoleY = DIR_POS_Y.clone().applyQuaternion(qUA_ShortArc);

        // Compute anatomical elbow flexion plane normal so elbow always bends naturally!
        const eX = isRight ? dUAInSh.clone() : dUAInSh.clone().negate();
        const bendCross = isRight
          ? new THREE.Vector3().crossVectors(dUAInSh, dLAInSh)
          : new THREE.Vector3().crossVectors(dLAInSh, dUAInSh);
        const sinBend = bendCross.length();

        let poleY = fallbackPoleY.clone();
        if (sinBend > 0.08) {
          bendCross.normalize();
          // Ensure continuous hemisphere with fallbackPoleY when elbow angle is small
          const wPlane = smoothstep(0.10, 0.42, sinBend);
          if (bendCross.dot(fallbackPoleY) < -0.55) {
            // Extreme backward bend noise from MediaPipe -> clamp smoothly toward neutral plane
            poleY.copy(fallbackPoleY);
          } else {
            poleY.lerp(bendCross, wPlane).normalize();
          }
        }

        // Orthonormalize UpperArm basis (eX = along right arm / -left arm, eY = hinge axis, eZ = back)
        const eZ = new THREE.Vector3().crossVectors(eX, poleY);
        if (eZ.lengthSq() < 1e-5) {
          eZ.copy(fallbackPoleY);
        }
        eZ.normalize();
        const eY = new THREE.Vector3().crossVectors(eZ, eX).normalize();
        const qUpperArmLocal = new THREE.Quaternion().setFromRotationMatrix(
          new THREE.Matrix4().makeBasis(eX, eY, eZ)
        ).normalize();

        rawLocals[`${prefix}UpperArm`] = qUpperArmLocal;
        const qUpperArmWorld = qShoulderWorld.clone().multiply(qUpperArmLocal);

        // LowerArm hinge solve in UpperArm local space (anatomical 0..2.30 rad flexion without gimbal lock!)
        const dLAInUpper = dLAInSh.clone().applyQuaternion(qUpperArmLocal.clone().invert()).normalize();
        let qLowerArmLocal = safeSetFromUnitVectors(restDir, dLAInUpper);

        // Prevent hyperextension (angle > 0 flexion only toward forward/inward side of hinge)
        const bendAngle = Math.acos(clamp(restDir.dot(dLAInUpper), -1, 1));
        if (bendAngle > 2.30) {
          qLowerArmLocal = quatScale(qLowerArmLocal, 2.30 / bendAngle);
        }

        // Match HandLandmarker for smooth 3-DOF mitt-hand rotation + forearm twist share (with dropout hold!)
        const matchedHand = this._findMatchingHand(packet, isRight, mirror, p2d?.[isRight ? IDX.rWrist : IDX.lWrist]);
        const holdEntry = this._handHold[prefix];
        let usedWristLocal = null;
        let usedTwist = 0;

        if (matchedHand) {
          const hw = matchedHand.world;
          const hWr = mpPointToVrm(hw[0], mirror, new THREE.Vector3());
          const hIdx = mpPointToVrm(hw[5], mirror, new THREE.Vector3());
          const hMid = mpPointToVrm(hw[9], mirror, new THREE.Vector3());
          const hPnk = mpPointToVrm(hw[17], mirror, new THREE.Vector3());
          this.calibrator.applyWorldTilt(hWr);
          this.calibrator.applyWorldTilt(hIdx);
          this.calibrator.applyWorldTilt(hMid);
          this.calibrator.applyWorldTilt(hPnk);

          const hOut = hMid.clone().sub(hWr).normalize();
          let hx, hy, hz;
          if (isRight) {
            const vPinky = hPnk.clone().sub(hIdx).normalize();
            hx = hOut.clone();
            hy = new THREE.Vector3().crossVectors(vPinky, hx).normalize();
            hz = new THREE.Vector3().crossVectors(hx, hy).normalize();
          } else {
            const vIndex = hIdx.clone().sub(hPnk).normalize();
            hx = hOut.clone().negate();
            hy = new THREE.Vector3().crossVectors(hx, vIndex).normalize();
            hz = new THREE.Vector3().crossVectors(hx, hy).normalize();
          }

          if (hy.lengthSq() > 0.5 && hz.lengthSq() > 0.5) {
            const qHandWorld = new THREE.Quaternion().setFromRotationMatrix(
              new THREE.Matrix4().makeBasis(hx, hy, hz)
            );
            const qLowerArmWorldBase = qUpperArmWorld.clone().multiply(qLowerArmLocal);
            const qHandRel = qLowerArmWorldBase.clone().invert().multiply(qHandWorld);

            const hEuler = new THREE.Euler().setFromQuaternion(qHandRel, 'XYZ');
            const sharedTwist = clamp(hEuler.x * 0.42, -0.82, 0.82);
            const qTwistShare = new THREE.Quaternion().setFromAxisAngle(DIR_POS_X, sharedTwist);
            const qLowerTwisted = qLowerArmLocal.clone().multiply(qTwistShare).normalize();
            const qLowerFinalWorld = qUpperArmWorld.clone().multiply(qLowerTwisted);

            const qWristFinal = clampEulerQuat(
              qLowerFinalWorld.clone().invert().multiply(qHandWorld),
              -1.25, 1.25,
              -0.90, 0.90,
              -1.15, 1.15,
              'XYZ'
            );

            holdEntry.quat.copy(qWristFinal);
            holdEntry.twist = sharedTwist;
            holdEntry.ts = tSec;
            usedWristLocal = qWristFinal;
            usedTwist = sharedTwist;

            const hasFingers = isRight ? this._hasRightFingers : this._hasLeftFingers;
            if (hasFingers) {
              this._solveFingerCurls(hw, isRight, mirror, rawLocals);
            }
          }
        }

        if (!usedWristLocal) {
          // Hold valid wrist orientation briefly across missed frames before relaxing back to neutral
          const missAge = tSec - holdEntry.ts;
          if (missAge < 0.35) {
            usedWristLocal = holdEntry.quat.clone();
            usedTwist = holdEntry.twist;
          } else if (missAge < 0.85) {
            const decay = 1.0 - (missAge - 0.35) / 0.50;
            usedWristLocal = quatScale(holdEntry.quat, decay);
            usedTwist = holdEntry.twist * decay;
          } else {
            usedWristLocal = IDENTITY_Q.clone();
            usedTwist = 0;
          }
        }

        if (Math.abs(usedTwist) > 1e-4) {
          qLowerArmLocal = qLowerArmLocal.clone().multiply(
            new THREE.Quaternion().setFromAxisAngle(DIR_POS_X, usedTwist)
          ).normalize();
        }
        rawLocals[`${prefix}LowerArm`] = qLowerArmLocal;
        rawLocals[`${prefix}Hand`] = usedWristLocal;
      };

      solveArmSide(true, pRSh, pREl, pRWr, Math.min(vis(IDX.rShoulder), vis(IDX.rElbow)));
      solveArmSide(false, pLSh, pLEl, pLWr, Math.min(vis(IDX.lShoulder), vis(IDX.lElbow)));

      // --- 4. Legs, Feet & Seated Desk Occlusion Fallback ---
      const solveLegSide = (isRight, pHip, pKnee, pAnk, pFootTip, ankVis) => {
        const prefix = isRight ? 'right' : 'left';
        if (legW < 0.02) {
          rawLocals[`${prefix}UpperLeg`] = IDENTITY_Q.clone();
          rawLocals[`${prefix}LowerLeg`] = IDENTITY_Q.clone();
          rawLocals[`${prefix}Foot`] = IDENTITY_Q.clone();
          return;
        }

        const dThigh = pKnee.clone().sub(pHip);
        if (dThigh.lengthSq() < 1e-5) dThigh.copy(DIR_NEG_Y);
        dThigh.normalize();

        // Smooth inward leg anti-clip
        if (isRight && dThigh.x < -0.08) dThigh.x = -0.08;
        if (!isRight && dThigh.x > 0.08) dThigh.x = 0.08;
        dThigh.normalize();

        const dThighInHips = dThigh.clone().applyQuaternion(qHipsWorld.clone().invert());
        const qUpperLegFull = clampEulerQuat(
          safeSetFromUnitVectors(DIR_NEG_Y, dThighInHips),
          -0.65, 1.45,
          -0.50, 0.50,
          -0.62, 0.62,
          'XYZ'
        );
        const qUpperLegLocal = quatScale(qUpperLegFull, legW);
        rawLocals[`${prefix}UpperLeg`] = qUpperLegLocal;
        const qUpperLegWorld = qHipsWorld.clone().multiply(qUpperLegLocal);

        const dShin = pAnk.clone().sub(pKnee);
        if (dShin.lengthSq() < 1e-5) dShin.copy(dThigh);
        dShin.normalize();

        const dShinInThigh = dShin.clone().applyQuaternion(qUpperLegWorld.clone().invert());
        const qLowerLegFull = clampEulerQuat(
          safeSetFromUnitVectors(DIR_NEG_Y, dShinInThigh),
          -2.20, 0.02, // Strictly prevent forward knee hyperextension
          -0.22, 0.22,
          -0.20, 0.20,
          'XYZ'
        );
        const qLowerLegLocal = quatScale(qLowerLegFull, legW);
        rawLocals[`${prefix}LowerLeg`] = qLowerLegLocal;
        const qLowerLegWorld = qUpperLegWorld.clone().multiply(qLowerLegLocal);

        if (ankVis >= 0.45) {
          const dFoot = pFootTip.clone().sub(pAnk);
          dFoot.y *= 0.35;
          if (dFoot.lengthSq() > 1e-5) {
            dFoot.normalize();
            const dFootInShin = dFoot.clone().applyQuaternion(qLowerLegWorld.clone().invert());
            const qFootFull = clampEulerQuat(
              safeSetFromUnitVectors(DIR_NEG_Z, dFootInShin),
              -0.58, 0.58,
              -0.42, 0.42,
              -0.30, 0.30,
              'XYZ'
            );
            rawLocals[`${prefix}Foot`] = quatScale(qFootFull, legW);
          } else {
            rawLocals[`${prefix}Foot`] = IDENTITY_Q.clone();
          }
        } else {
          rawLocals[`${prefix}Foot`] = IDENTITY_Q.clone();
        }
      };

      solveLegSide(true, pRHip, pRKnee, pRAnk, pRFoot, vis(IDX.rAnkle));
      solveLegSide(false, pLHip, pLKnee, pLAnk, pLFoot, vis(IDX.lAnkle));

      // --- 5. Root / Hip Position & Grounding ---
      if (!this.lockHips && p2d && p2d[IDX.rShoulder] && p2d[IDX.lShoulder]) {
        const refX = legW > 0.35 && p2d[IDX.rHip]
          ? (p2d[IDX.rHip].x + p2d[IDX.lHip].x) * 0.5
          : (p2d[IDX.rShoulder].x + p2d[IDX.lShoulder].x) * 0.5;
        const refY = legW > 0.35 && p2d[IDX.rHip]
          ? (p2d[IDX.rHip].y + p2d[IDX.lHip].y) * 0.5
          : (p2d[IDX.rShoulder].y + p2d[IDX.lShoulder].y) * 0.5;
        const normX = mirror ? (0.5 - refX) : (refX - 0.5);
        const lateralX = clamp(normX * 1.25, -0.70, 0.70);
        const crouchY = clamp((0.55 - refY) * 0.60, -0.32, 0.22) * legW;
        rawHipOffset.set(lateralX, crouchY, 0);
      }

      // --- 6. Calibration Snapshot (Levels Camera Tilt Globally Without Desyncing Arms) ---
      if (this.calibrator.wantsCapture) {
        const camTilt = rawHipVis >= 0.48 && this.mode === 'full'
          ? tiltToVerticalQuat(rawSpineAxis)
          : (qFaceMatrix ? tiltToVerticalQuat(DIR_POS_Y.clone().applyQuaternion(qFaceMatrix)) : IDENTITY_Q.clone());
        // Capture camera pitch/roll leveling + neutral head posture offset only
        const headResidual = {
          neck: rawLocals.neck?.clone() || IDENTITY_Q.clone(),
          head: rawLocals.head?.clone() || IDENTITY_Q.clone(),
        };
        this.calibrator.capture(headResidual, rawHipOffset, camTilt.clone().invert());
      }

      // Apply residual head offset & One-Euro Quaternion filtering
      const nextSolved = {};
      const tmpCal = new THREE.Quaternion();
      for (const [bname, qRaw] of Object.entries(rawLocals)) {
        if (bname === 'neck' || bname === 'head') {
          this.calibrator.applyBoneOffset(bname, qRaw, tmpCal);
        } else {
          tmpCal.copy(qRaw);
        }
        const filtered = this._getQuatFilter(bname).filter(tmpCal, tSec);
        nextSolved[bname] = filtered.clone();
      }
      this.solvedBoneQuats = nextSolved;

      const calHip = this.calibrator.applyHipOffset(rawHipOffset, new THREE.Vector3());
      if (this.lockHips) {
        this.solvedHipOffset.set(0, 0, 0);
      } else {
        this.solvedHipOffset.copy(this._hipPosFilter.filter(calHip, tSec));
      }
    }

    // --- 7. Face Blendshape Retargeting (ARKit -> VRM 0.0 Unified Expressions) ---
    if (this.trackFace && packet.faceBlendshapes) {
      const cats = {};
      for (const c of packet.faceBlendshapes) {
        cats[c.categoryName] = c.score;
      }

      const rawBlinkR = mirror ? (cats.eyeBlinkLeft || 0) : (cats.eyeBlinkRight || 0);
      const rawBlinkL = mirror ? (cats.eyeBlinkRight || 0) : (cats.eyeBlinkLeft || 0);
      const curveBlink = (v) => clamp((v - 0.08) * 1.55, 0.0, 1.0);
      const bL = curveBlink(rawBlinkL);
      const bR = curveBlink(rawBlinkR);

      let blink = 0, blinkLeft = 0, blinkRight = 0;
      if (Math.abs(bL - bR) < 0.24) {
        blink = (bL + bR) * 0.5;
      } else {
        blinkLeft = bL;
        blinkRight = bR;
      }

      const jaw = clamp(((cats.jawOpen || 0) - 0.04) * 1.45, 0.0, 1.0);
      const funnel = clamp((cats.mouthFunnel || 0) * 1.4, 0.0, 1.0);
      const pucker = clamp((cats.mouthPucker || 0) * 1.35, 0.0, 1.0);
      const smile = clamp(((cats.mouthSmileLeft || 0) + (cats.mouthSmileRight || 0)) * 0.75, 0.0, 1.0);
      const browDown = clamp(((cats.browDownLeft || 0) + (cats.browDownRight || 0)) * 0.85, 0.0, 1.0);
      const browSad = clamp((cats.browInnerUp || 0) * 0.85, 0.0, 1.0);

      let aa = 0, oh = 0, ou = 0, ee = 0, ih = 0;
      if (pucker > 0.38 && jaw < 0.35) {
        ou = clamp(pucker * 0.95, 0, 1);
      } else if (funnel > 0.32) {
        oh = clamp(Math.max(funnel, jaw * 0.8), 0, 1);
      } else if (smile > 0.35 && jaw > 0.18) {
        ee = clamp(jaw * 0.85, 0, 1);
        ih = clamp(smile * 0.45, 0, 1);
      } else if (smile > 0.48 && jaw <= 0.18) {
        ih = clamp((smile - 0.3) * 1.1, 0, 0.85);
      } else {
        aa = jaw;
      }

      const rawExpr = {
        blink,
        blinkLeft,
        blinkRight,
        aa,
        ih,
        ou,
        ee,
        oh,
        happy: smile > 0.52 ? clamp((smile - 0.45) * 1.35, 0, 0.85) : 0,
        angry: browDown > 0.45 ? clamp((browDown - 0.35) * 1.2, 0, 0.75) : 0,
        sad: browSad > 0.50 && smile < 0.25 ? clamp((browSad - 0.42) * 1.2, 0, 0.70) : 0,
      };

      const filteredExpr = {};
      for (const [k, val] of Object.entries(rawExpr)) {
        filteredExpr[k] = this._getExprFilter(k).filter(val, tSec);
      }
      this.solvedExpressions = filteredExpr;
    } else if (!this.trackFace) {
      this.solvedExpressions = {};
    }

    this.active = true;
    this.lastTimestampSec = tSec;
    this.lastFrameAgeSec = 0;
    return {
      bones: this.solvedBoneQuats,
      hipOffset: this.solvedHipOffset,
      expressions: this.solvedExpressions,
    };
  }

  _findMatchingHand(packet, isAvatarRight, mirror, poseWrist2D) {
    const handsW = packet.handsWorld || [];
    const hands2D = packet.hands2D || [];
    const labels = packet.handedness || [];
    if (handsW.length === 0) return null;

    let bestIdx = -1;
    let bestDist = 0.28;

    for (let i = 0; i < handsW.length; i++) {
      const h2d = hands2D[i]?.[0];
      if (poseWrist2D && h2d) {
        const d = Math.hypot(h2d.x - poseWrist2D.x, h2d.y - poseWrist2D.y);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      } else {
        const lbl = String(labels[i] || '').toLowerCase();
        const matchesSide = mirror ? (isAvatarRight ? lbl === 'right' : lbl === 'left') : (isAvatarRight ? lbl === 'left' : lbl === 'right');
        if (matchesSide && bestIdx === -1) bestIdx = i;
      }
    }

    if (bestIdx === -1) return null;
    return { world: handsW[bestIdx], landmarks2D: hands2D[bestIdx] };
  }

  _solveFingerCurls(hw, isRight, mirror, rawLocals) {
    const side = isRight ? 'right' : 'left';
    const signZ = isRight ? -1.0 : 1.0;

    for (const [fname, segs] of Object.entries(FINGER_CHAINS)) {
      for (let s = 0; s < segs.length; s++) {
        const [iA, iB, suffix] = segs[s];
        const bname = `${side}${suffix}`;
        if (!this._availableFingerBones.has(bname)) continue;

        const iPrev = s === 0 ? 0 : segs[s - 1][0];
        const pPrev = mpPointToVrm(hw[iPrev], mirror, new THREE.Vector3());
        const pA = mpPointToVrm(hw[iA], mirror, new THREE.Vector3());
        const pB = mpPointToVrm(hw[iB], mirror, new THREE.Vector3());

        const v1 = pA.clone().sub(pPrev).normalize();
        const v2 = pB.clone().sub(pA).normalize();
        const bendAngle = clamp(Math.acos(clamp(v1.dot(v2), -1.0, 1.0)), 0.0, 1.45);

        if (fname === 'Thumb') {
          rawLocals[bname] = new THREE.Quaternion().setFromEuler(
            new THREE.Euler(0, isRight ? -bendAngle * 0.7 : bendAngle * 0.7, signZ * bendAngle * 0.4)
          );
        } else {
          rawLocals[bname] = new THREE.Quaternion().setFromEuler(
            new THREE.Euler(0, 0, signZ * bendAngle)
          );
        }
      }
    }
  }

  /**
   * Apply solved mocap bones & hip offset smoothly onto a loaded Three-VRM instance.
   */
  applyToVrm(vrm, restHipsY, dt) {
    if (!vrm || !vrm.humanoid || !this.active) return false;
    this.inspectVrm(vrm);

    // Match 60 Hz Three.js slerp rate smoothly to user's Smoothing slider (14..26) so 30 Hz camera updates never stutter
    const followSpeed = 26.0 - this.smoothing * 12.0;
    const slerpAlpha = 1.0 - Math.exp(-dt * followSpeed);
    const allBones = Object.keys(vrm.humanoid.humanBones || {});

    for (const bname of allBones) {
      const node = vrm.humanoid.getNormalizedBoneNode(bname);
      if (!node) continue;
      const targetQ = this.solvedBoneQuats[bname] || IDENTITY_Q;
      node.quaternion.slerp(targetQ, slerpAlpha);
    }

    const hipsNode = vrm.humanoid.getNormalizedBoneNode('hips');
    if (hipsNode && restHipsY !== null) {
      const tx = this.solvedHipOffset.x;
      const ty = Math.max(0.28, restHipsY + this.solvedHipOffset.y);
      const tz = this.solvedHipOffset.z;
      hipsNode.position.x += (tx - hipsNode.position.x) * slerpAlpha;
      hipsNode.position.y += (ty - hipsNode.position.y) * slerpAlpha;
      hipsNode.position.z += (tz - hipsNode.position.z) * slerpAlpha;
    }
    return true;
  }

  /**
   * Serialize lightweight mocap frame for /ws/obs real-time OBS Browser Source forwarding.
   */
  toWireFrame() {
    const qMap = {};
    for (const bname of CORE_BONES) {
      const q = this.solvedBoneQuats[bname];
      if (q) {
        qMap[bname] = [
          Number(q.x.toFixed(4)),
          Number(q.y.toFixed(4)),
          Number(q.z.toFixed(4)),
          Number(q.w.toFixed(4)),
        ];
      }
    }
    const eMap = {};
    for (const [k, v] of Object.entries(this.solvedExpressions)) {
      if (v > 0.01) eMap[k] = Number(v.toFixed(3));
    }
    return {
      type: 'mocap',
      active: this.active,
      bones: qMap,
      hip: [
        Number(this.solvedHipOffset.x.toFixed(3)),
        Number(this.solvedHipOffset.y.toFixed(3)),
        Number(this.solvedHipOffset.z.toFixed(3)),
      ],
      expr: eMap,
    };
  }
}
