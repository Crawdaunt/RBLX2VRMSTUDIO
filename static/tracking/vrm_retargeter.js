/**
 * Roblox-Aware Full-Body VRM 0.0 Retargeter for MediaPipe Pose + Hand + Face Landmarks.
 *
 * Designed specifically for @pixiv/three-vrm@3 VRM 0.0 normalized bone space:
 *   +X = Character Right (rightUpperArm rest dir)
 *   -X = Character Left  (leftUpperArm rest dir)
 *   +Y = Character Up    (spine/chest/neck/head rest dir)
 *   -Y = Character Down  (upperLeg/lowerLeg rest dir)
 *   -Z = Character Forward (face & toes rest dir)
 *
 * Handles 19-bone Roblox R15/R6 mitt-hand avatars with full 3-DOF wrist orientation
 * and zero missing-finger errors, while dynamically driving finger bones if present.
 */
import * as THREE from 'three';
import {
  OneEuroFilter,
  OneEuroQuatFilter,
  OneEuroVec3Filter,
  PoseCalibrator,
  presetToOneEuroParams,
} from './filters.js';

const IDENTITY_Q = new THREE.Quaternion(0, 0, 0, 1);
const DIR_POS_X = new THREE.Vector3(1, 0, 0);
const DIR_NEG_X = new THREE.Vector3(-1, 0, 0);
const DIR_POS_Y = new THREE.Vector3(0, 1, 0);
const DIR_NEG_Y = new THREE.Vector3(0, -1, 0);
const DIR_NEG_Z = new THREE.Vector3(0, 0, -1);

const CORE_19_BONES = [
  'hips', 'spine', 'chest', 'neck', 'head',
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

function clampEulerQuat(quat, minX, maxX, minY, maxY, minZ, maxZ, order = 'XYZ') {
  const e = new THREE.Euler().setFromQuaternion(quat, order);
  e.x = clamp(e.x, minX, maxX);
  e.y = clamp(e.y, minY, maxY);
  e.z = clamp(e.z, minZ, maxZ);
  return new THREE.Quaternion().setFromEuler(e);
}

function quatScale(quat, factor) {
  return new THREE.Quaternion().copy(IDENTITY_Q).slerp(quat, clamp(factor, 0, 1));
}

/**
 * Convert MediaPipe 3D world landmark into VRM 0.0 Character Space (+X Right, +Y Up, -Z Forward).
 */
export function mpPointToVrm(pt, mirror = true, out = new THREE.Vector3()) {
  if (!pt) return out.set(0, 0, 0);
  // mirror=true:  (+mp.x, -mp.y, +mp.z) with Left/Right landmarks swapped
  // mirror=false: (-mp.x, -mp.y, +mp.z) anatomical mapping (det = +1)
  out.set(mirror ? pt.x : -pt.x, -pt.y, pt.z);
  return out;
}

export class VRMFullBodyRetargeter {
  constructor() {
    this.mode = 'full';        // 'full' | 'upper'
    this.lockHips = true;      // true = keep avatar centered at origin
    this.trackFace = true;     // map FaceLandmarker blink & mouth blendshapes
    this.smoothing = 0.45;     // 0.0 (fast) .. 1.0 (ultra smooth)

    this.calibrator = new PoseCalibrator();
    this._quatFilters = new Map();
    this._hipPosFilter = new OneEuroVec3Filter(1.5, 0.35, 1.2);
    this._exprFilters = new Map();

    this._legVisibilityBlend = 0.0;
    this._lastApplyTime = null;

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
    const params = presetToOneEuroParams(this.smoothing);
    for (const f of this._quatFilters.values()) f.setParams(params);
    this._hipPosFilter.setParams(params);
    for (const f of this._exprFilters.values()) f.setParams(params);
  }

  resetFilters() {
    for (const f of this._quatFilters.values()) f.reset();
    this._hipPosFilter.reset();
    for (const f of this._exprFilters.values()) f.reset();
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
      f = new OneEuroQuatFilter(p.minCutoff, p.beta, p.dCutoff);
      this._quatFilters.set(boneName, f);
    }
    return f;
  }

  _getExprFilter(key) {
    let f = this._exprFilters.get(key);
    if (!f) {
      const p = presetToOneEuroParams(Math.max(0.15, this.smoothing * 0.7));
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
      // Index mapping: in mirror mode, user's physical Right (12,14,16,24,26,28,32) drives Avatar Left (-X, screen right)
      // and user's physical Left (11,13,15,23,25,27,31) drives Avatar Right (+X, screen left)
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

      const P = (i) => mpPointToVrm(pw[i], mirror, new THREE.Vector3());
      const vis = (i) => (p2d && p2d[i] && p2d[i].visibility !== undefined ? p2d[i].visibility : 1.0);

      const pNose = P(IDX.nose);
      const pREar = P(IDX.rEar);
      const pLEar = P(IDX.lEar);
      const pRSh = P(IDX.rShoulder);
      const pLSh = P(IDX.lShoulder);
      const pREl = P(IDX.rElbow);
      const pLEl = P(IDX.lElbow);
      const pRWr = P(IDX.rWrist);
      const pLWr = P(IDX.lWrist);
      const pRHip = P(IDX.rHip);
      const pLHip = P(IDX.lHip);
      const pRKnee = P(IDX.rKnee);
      const pLKnee = P(IDX.lKnee);
      const pRAnk = P(IDX.rAnkle);
      const pLAnk = P(IDX.lAnkle);
      const pRFoot = P(IDX.rFootIdx);
      const pLFoot = P(IDX.lFootIdx);

      const midHip = pRHip.clone().add(pLHip).multiplyScalar(0.5);
      const midSh = pRSh.clone().add(pLSh).multiplyScalar(0.5);

      // --- 1. Core Torso (Hips, Spine, Chest / UpperChest) ---
      const hipRight = pRHip.clone().sub(pLHip).normalize();
      const shRight = pRSh.clone().sub(pLSh).normalize();
      const spineUp = midSh.clone().sub(midHip).normalize();

      // Build Hips world rotation basis
      const hipBack = new THREE.Vector3().crossVectors(hipRight, spineUp).normalize();
      const hipUpOrtho = new THREE.Vector3().crossVectors(hipBack, hipRight).normalize();
      const qHipsFull = new THREE.Quaternion().setFromRotationMatrix(
        new THREE.Matrix4().makeBasis(hipRight, hipUpOrtho, hipBack)
      );

      // Build Upper Chest world rotation basis
      const chBack = new THREE.Vector3().crossVectors(shRight, spineUp).normalize();
      const chUpOrtho = new THREE.Vector3().crossVectors(chBack, shRight).normalize();
      const qChestFull = new THREE.Quaternion().setFromRotationMatrix(
        new THREE.Matrix4().makeBasis(shRight, chUpOrtho, chBack)
      );

      // Dampen depth-noise pitch on hips & chest and distribute smoothly along spine
      const qHipsWorld = clampEulerQuat(quatScale(qHipsFull, 0.55), -0.35, 0.40, -0.70, 0.70, -0.32, 0.32);
      const qTorsoTarget = clampEulerQuat(qChestFull, -0.48, 0.55, -0.85, 0.85, -0.42, 0.42);
      const qTorsoRel = qHipsWorld.clone().invert().multiply(qTorsoTarget);

      rawLocals.hips = qHipsWorld;
      if (this._hasUpperChest) {
        rawLocals.spine = quatScale(qTorsoRel, 0.35);
        rawLocals.chest = quatScale(qTorsoRel, 0.35);
        rawLocals.upperChest = quatScale(qTorsoRel, 0.30);
      } else {
        rawLocals.spine = quatScale(qTorsoRel, 0.45);
        rawLocals.chest = quatScale(qTorsoRel, 0.55);
      }

      // Compute effective Chest world orientation after clamping/calibration preview
      const qChestWorld = qHipsWorld
        .clone()
        .multiply(rawLocals.spine)
        .multiply(rawLocals.chest)
        .multiply(rawLocals.upperChest || IDENTITY_Q);

      // --- 2. Neck & Head ---
      const headRight = pREar.clone().sub(pLEar);
      if (headRight.lengthSq() < 1e-5) {
        headRight.copy(shRight);
      } else {
        headRight.normalize();
      }
      const midEar = pREar.clone().add(pLEar).multiplyScalar(0.5);
      // Vector from mid-ear to nose tilts slightly down slightly in natural posture; bias +0.03m in Y for level rest gaze
      const noseFwd = pNose.clone().sub(midEar);
      noseFwd.y += 0.025;
      if (noseFwd.lengthSq() < 1e-5) noseFwd.copy(DIR_NEG_Z);
      noseFwd.normalize();

      // In VRM 0.0 rest: +X = Right, +Y = Up, +Z = Backward (-noseFwd)
      const headBack = noseFwd.clone().negate();
      const headUp = new THREE.Vector3().crossVectors(headBack, headRight).normalize();
      const headRightOrtho = new THREE.Vector3().crossVectors(headUp, headBack).normalize();
      const qHeadWorld = new THREE.Quaternion().setFromRotationMatrix(
        new THREE.Matrix4().makeBasis(headRightOrtho, headUp, headBack)
      );

      const qHeadRelChest = clampEulerQuat(
        qChestWorld.clone().invert().multiply(qHeadWorld),
        -0.58, 0.58,
        -0.95, 0.95,
        -0.48, 0.48
      );
      rawLocals.neck = quatScale(qHeadRelChest, 0.32);
      rawLocals.head = quatScale(qHeadRelChest, 0.68);

      // --- 3. Shoulders, Arms & 3-DOF Mitt-Hands ---
      const solveArmSide = (isRight, pSh, pEl, pWr, visArm) => {
        const prefix = isRight ? 'right' : 'left';
        const restDir = isRight ? DIR_POS_X : DIR_NEG_X;

        if (visArm < 0.25) {
          // Arm out of frame -> relax into comfortable VTuber A-pose clear of torso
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

        // Subtle shoulder shrug (kept gentle so shoulder plushies never tilt excessively)
        const shSpan = Math.max(0.18, pRSh.distanceTo(pLSh));
        const shrugAngle = clamp(((pSh.y - midSh.y) / shSpan) * 0.45, -0.10, 0.16);
        const qShoulderLocal = new THREE.Quaternion().setFromEuler(
          new THREE.Euler(0, 0, isRight ? shrugAngle : -shrugAngle)
        );
        rawLocals[`${prefix}Shoulder`] = qShoulderLocal;
        const qShoulderWorld = qChestWorld.clone().multiply(qShoulderLocal);

        // Upper arm direction in Character Space with Roblox blocky torso anti-clip guard
        const dUA = pEl.clone().sub(pSh);
        if (dUA.lengthSq() < 1e-5) dUA.copy(restDir);
        dUA.normalize();

        // Prevent arm from slicing inward through blocky ribcage/skirt when lowered
        if (dUA.y < -0.12 && dUA.z > -0.36) {
          if (isRight && dUA.x < 0.17) dUA.x = 0.17;
          if (!isRight && dUA.x > -0.17) dUA.x = -0.17;
          dUA.normalize();
        }

        const dUAInShoulder = dUA.clone().applyQuaternion(qShoulderWorld.clone().invert());
        const qUpperArmLocal = clampEulerQuat(
          new THREE.Quaternion().setFromUnitVectors(restDir, dUAInShoulder),
          -1.45, 1.45,
          -1.45, 1.45,
          -1.45, 1.45
        );
        rawLocals[`${prefix}UpperArm`] = qUpperArmLocal;
        const qUpperArmWorld = qShoulderWorld.clone().multiply(qUpperArmLocal);

        // Forearm direction
        const dLA = pWr.clone().sub(pEl);
        if (dLA.lengthSq() < 1e-5) dLA.copy(dUA);
        dLA.normalize();

        const dLAInUpper = dLA.clone().applyQuaternion(qUpperArmWorld.clone().invert());
        let qLowerArmLocal = clampEulerQuat(
          new THREE.Quaternion().setFromUnitVectors(restDir, dLAInUpper),
          -1.60, 1.60,
          -2.25, 2.25,
          -2.25, 2.25
        );

        // Match HandLandmarker for full 3-DOF mitt-hand wrist rotation (+ optional fingers!)
        const matchedHand = this._findMatchingHand(packet, isRight, mirror, p2d?.[isRight ? IDX.rWrist : IDX.lWrist]);
        if (matchedHand) {
          const hw = matchedHand.world;
          const hWr = mpPointToVrm(hw[0], mirror, new THREE.Vector3());
          const hIdx = mpPointToVrm(hw[5], mirror, new THREE.Vector3());
          const hMid = mpPointToVrm(hw[9], mirror, new THREE.Vector3());
          const hPnk = mpPointToVrm(hw[17], mirror, new THREE.Vector3());

          const hOut = hMid.clone().sub(hWr).normalize();
          let eX, eY, eZ;
          if (isRight) {
            // Rest T-pose: hOut = +X, index->pinky = +Z, back-of-hand = +Y
            const vPinky = hPnk.clone().sub(hIdx).normalize();
            eX = hOut.clone();
            eY = new THREE.Vector3().crossVectors(vPinky, eX).normalize();
            eZ = new THREE.Vector3().crossVectors(eX, eY).normalize();
          } else {
            // Rest T-pose: hOut = -X (so eX = -hOut = +X), pinky->index = -Z, back-of-hand = +Y
            const vIndex = hIdx.clone().sub(hPnk).normalize();
            eX = hOut.clone().negate();
            eY = new THREE.Vector3().crossVectors(eX, vIndex).normalize();
            eZ = new THREE.Vector3().crossVectors(eX, eY).normalize();
          }

          if (eY.lengthSq() > 0.5 && eZ.lengthSq() > 0.5) {
            const qHandWorld = new THREE.Quaternion().setFromRotationMatrix(
              new THREE.Matrix4().makeBasis(eX, eY, eZ)
            );
            const qLowerArmWorldBase = qUpperArmWorld.clone().multiply(qLowerArmLocal);
            const qHandRel = qLowerArmWorldBase.clone().invert().multiply(qHandWorld);

            // Share 35% of X-axis pronation/supination twist with LowerArm so blocky cuffs twist naturally
            const hEuler = new THREE.Euler().setFromQuaternion(qHandRel, 'XYZ');
            const sharedTwist = clamp(hEuler.x * 0.35, -0.75, 0.75);
            const qTwistShare = new THREE.Quaternion().setFromAxisAngle(DIR_POS_X, sharedTwist);
            qLowerArmLocal = qLowerArmLocal.clone().multiply(qTwistShare).normalize();

            const qLowerArmWorldFinal = qUpperArmWorld.clone().multiply(qLowerArmLocal);
            const qWristFinal = clampEulerQuat(
              qLowerArmWorldFinal.clone().invert().multiply(qHandWorld),
              -1.35, 1.35, // Pronation / Supination twist
              -0.95, 0.95, // Ulnar / Radial wave
              -1.20, 1.20  // Wrist flexion / extension
            );
            rawLocals[`${prefix}Hand`] = qWristFinal;

            // Optional dynamic finger curl retargeting ONLY if VRM actually contains finger bones!
            const hasFingers = isRight ? this._hasRightFingers : this._hasLeftFingers;
            if (hasFingers) {
              this._solveFingerCurls(hw, isRight, mirror, rawLocals);
            }
          } else {
            rawLocals[`${prefix}Hand`] = IDENTITY_Q.clone();
          }
        } else {
          rawLocals[`${prefix}Hand`] = IDENTITY_Q.clone();
        }

        rawLocals[`${prefix}LowerArm`] = qLowerArmLocal;
      };

      solveArmSide(true, pRSh, pREl, pRWr, Math.min(vis(IDX.rShoulder), vis(IDX.rElbow)));
      solveArmSide(false, pLSh, pLEl, pLWr, Math.min(vis(IDX.lShoulder), vis(IDX.lElbow)));

      // --- 4. Legs, Feet & Desk/Seated Occlusion Fallback ---
      const lowerVis = Math.min(
        vis(IDX.rHip), vis(IDX.lHip),
        vis(IDX.rKnee), vis(IDX.lKnee)
      );
      const wantLegs = this.mode === 'full' && lowerVis >= 0.46;
      const dtVis = this._lastApplyTime ? clamp(tSec - this._lastApplyTime, 0.005, 0.2) : 0.033;
      this._lastApplyTime = tSec;

      const targetBlend = wantLegs ? 1.0 : 0.0;
      this._legVisibilityBlend += (targetBlend - this._legVisibilityBlend) * (1.0 - Math.exp(-dtVis * 4.5));
      const legW = this._legVisibilityBlend;

      const solveLegSide = (isRight, pHip, pKnee, pAnk, pFootTip, ankVis) => {
        const prefix = isRight ? 'right' : 'left';
        if (legW < 0.02) {
          rawLocals[`${prefix}UpperLeg`] = IDENTITY_Q.clone();
          rawLocals[`${prefix}LowerLeg`] = IDENTITY_Q.clone();
          rawLocals[`${prefix}Foot`] = IDENTITY_Q.clone();
          return;
        }

        // Thigh direction (rest = -Y)
        const dThigh = pKnee.clone().sub(pHip);
        if (dThigh.lengthSq() < 1e-5) dThigh.copy(DIR_NEG_Y);
        dThigh.normalize();

        // Prevent legs from crossing inward through each other on blocky Roblox legs
        if (isRight && dThigh.x < -0.10) dThigh.x = -0.10;
        if (!isRight && dThigh.x > 0.10) dThigh.x = 0.10;
        dThigh.normalize();

        const dThighInHips = dThigh.clone().applyQuaternion(qHipsWorld.clone().invert());
        const qUpperLegFull = clampEulerQuat(
          new THREE.Quaternion().setFromUnitVectors(DIR_NEG_Y, dThighInHips),
          -0.65, 1.45, // +X lifts knee forward (-Z), -X extends leg back
          -0.55, 0.55,
          -0.65, 0.65
        );
        const qUpperLegLocal = quatScale(qUpperLegFull, legW);
        rawLocals[`${prefix}UpperLeg`] = qUpperLegLocal;
        const qUpperLegWorld = qHipsWorld.clone().multiply(qUpperLegLocal);

        // Shin / Knee flexion (rest = -Y; knee can ONLY bend backward: Euler X <= 0.02!)
        const dShin = pAnk.clone().sub(pKnee);
        if (dShin.lengthSq() < 1e-5) dShin.copy(dThigh);
        dShin.normalize();

        const dShinInThigh = dShin.clone().applyQuaternion(qUpperLegWorld.clone().invert());
        const qLowerLegFull = clampEulerQuat(
          new THREE.Quaternion().setFromUnitVectors(DIR_NEG_Y, dShinInThigh),
          -2.20, 0.02, // Strictly prevent forward knee hyperextension!
          -0.25, 0.25,
          -0.22, 0.22
        );
        const qLowerLegLocal = quatScale(qLowerLegFull, legW);
        rawLocals[`${prefix}LowerLeg`] = qLowerLegLocal;
        const qLowerLegWorld = qUpperLegWorld.clone().multiply(qLowerLegLocal);

        // Foot / Ankle pitch (rest toes point forward = -Z)
        if (ankVis >= 0.45) {
          const dFoot = pFootTip.clone().sub(pAnk);
          dFoot.y *= 0.4; // Stabilize noisy vertical toe jitter
          if (dFoot.lengthSq() > 1e-5) {
            dFoot.normalize();
            const dFootInShin = dFoot.clone().applyQuaternion(qLowerLegWorld.clone().invert());
            const qFootFull = clampEulerQuat(
              new THREE.Quaternion().setFromUnitVectors(DIR_NEG_Z, dFootInShin),
              -0.60, 0.60,
              -0.45, 0.45,
              -0.35, 0.35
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

      // --- 5. Root / Hip Position & Foot Grounding ---
      if (!this.lockHips && p2d && p2d[IDX.rHip] && p2d[IDX.lHip]) {
        const cx2d = (p2d[IDX.rHip].x + p2d[IDX.lHip].x) * 0.5;
        const cy2d = (p2d[IDX.rHip].y + p2d[IDX.lHip].y) * 0.5;
        // Map normalized camera center (0.5, 0.55) to VRM Character Space (-X = screen right because of rotateVRM0)
        const normX = mirror ? (0.5 - cx2d) : (cx2d - 0.5);
        const lateralX = clamp(normX * 1.35, -0.75, 0.75);
        const crouchY = clamp((0.55 - cy2d) * 0.65, -0.35, 0.25) * legW;
        const depthZ = clamp(midHip.z * 0.5, -0.45, 0.45);
        rawHipOffset.set(lateralX, crouchY, depthZ);
      }

      // --- 6. Capture Calibration Snapshot If Armed ---
      if (this.calibrator.wantsCapture) {
        this.calibrator.capture(rawLocals, rawHipOffset);
      }

      // Apply calibration offsets & One-Euro Quaternion filtering
      const nextSolved = {};
      const tmpCal = new THREE.Quaternion();
      for (const [bname, qRaw] of Object.entries(rawLocals)) {
        this.calibrator.applyBoneOffset(bname, qRaw, tmpCal);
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

      // Swap L/R eye blinks in mirror mode
      const rawBlinkR = mirror ? (cats.eyeBlinkLeft || 0) : (cats.eyeBlinkRight || 0);
      const rawBlinkL = mirror ? (cats.eyeBlinkRight || 0) : (cats.eyeBlinkLeft || 0);
      const curveBlink = (v) => clamp((v - 0.08) * 1.55, 0.0, 1.0);
      const bL = curveBlink(rawBlinkL);
      const bR = curveBlink(rawBlinkR);

      // Symmetric blink -> 'blink'; asymmetric wink -> 'blinkLeft' / 'blinkRight'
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

      // Single-dominant :3 / oval vowel blending so morphs stay crisp and non-stacked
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
    let bestDist = 0.28; // max 2D normalized distance from pose wrist

    for (let i = 0; i < handsW.length; i++) {
      const h2d = hands2D[i]?.[0];
      if (poseWrist2D && h2d) {
        const d = Math.hypot(h2d.x - poseWrist2D.x, h2d.y - poseWrist2D.y);
        if (d < bestDist) {
          bestDist = d;
          bestIdx = i;
        }
      } else {
        // Fallback to MediaPipe handedness label
        const lbl = String(labels[i] || '').toLowerCase();
        // MediaPipe HandLandmarker assumes mirrored selfie input for 'Left'/'Right' labels;
        // proximity to poseWrist2D above is primary and label is fallback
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

    const slerpAlpha = 1.0 - Math.exp(-dt * 24.0);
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
    for (const bname of CORE_19_BONES) {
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
