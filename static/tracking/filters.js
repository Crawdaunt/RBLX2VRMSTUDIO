/**
 * One-Euro Filters (Scalar, Vector3, and Unit Quaternion on S^3) + Pose Calibration
 * for low-latency, jitter-free VRM webcam full-body motion capture.
 */
import * as THREE from 'three';

function smoothingAlpha(dt, cutoffHz) {
  const tau = 1.0 / (2.0 * Math.PI * Math.max(0.01, cutoffHz));
  return 1.0 / (1.0 + tau / Math.max(1e-4, dt));
}

export function presetToOneEuroParams(strength = 0.45) {
  const s = Math.max(0.0, Math.min(1.0, Number(strength) || 0.45));
  return {
    // Low smoothing (0.0) -> minCutoff 1.75 Hz, beta 1.55 (snappy, minimal latency)
    // Med smoothing (0.45) -> minCutoff 1.15 Hz, beta 1.05 (steady idle, fast waves)
    // High smoothing (1.0) -> minCutoff 0.42 Hz, beta 0.35 (ultra-silky)
    minCutoff: 1.75 - s * 1.33,
    beta: 1.55 - s * 1.20,
    dCutoff: 1.4,
  };
}

export function presetToScalarOneEuroParams(strength = 0.45) {
  const s = Math.max(0.0, Math.min(1.0, Number(strength) || 0.45));
  return {
    minCutoff: 2.2 - s * 1.35,
    beta: 1.6 - s * 1.1,
    dCutoff: 1.5,
  };
}

export class OneEuroFilter {
  constructor(minCutoff = 1.4, beta = 0.35, dCutoff = 1.2) {
    this.minCutoff = minCutoff;
    this.beta = beta;
    this.dCutoff = dCutoff;
    this._x = null;
    this._dx = 0.0;
    this._lastT = null;
  }

  setParams({ minCutoff, beta, dCutoff }) {
    if (minCutoff !== undefined) this.minCutoff = minCutoff;
    if (beta !== undefined) this.beta = beta;
    if (dCutoff !== undefined) this.dCutoff = dCutoff;
  }

  reset() {
    this._x = null;
    this._dx = 0.0;
    this._lastT = null;
  }

  filter(value, timestampSec) {
    if (this._x === null || this._lastT === null) {
      this._x = value;
      this._dx = 0.0;
      this._lastT = timestampSec;
      return value;
    }
    const dt = Math.max(1e-3, Math.min(0.25, timestampSec - this._lastT));
    this._lastT = timestampSec;

    const rawDx = (value - this._x) / dt;
    const aD = smoothingAlpha(dt, this.dCutoff);
    this._dx = aD * rawDx + (1.0 - aD) * this._dx;

    const cutoff = this.minCutoff + this.beta * Math.abs(this._dx);
    const aX = smoothingAlpha(dt, cutoff);
    this._x = aX * value + (1.0 - aX) * this._x;
    return this._x;
  }
}

export class OneEuroVec3Filter {
  constructor(minCutoff = 1.4, beta = 0.35, dCutoff = 1.2) {
    this.fx = new OneEuroFilter(minCutoff, beta, dCutoff);
    this.fy = new OneEuroFilter(minCutoff, beta, dCutoff);
    this.fz = new OneEuroFilter(minCutoff, beta, dCutoff);
    this._out = new THREE.Vector3();
  }

  setParams(params) {
    this.fx.setParams(params);
    this.fy.setParams(params);
    this.fz.setParams(params);
  }

  reset() {
    this.fx.reset();
    this.fy.reset();
    this.fz.reset();
  }

  filter(vec3, timestampSec) {
    this._out.set(
      this.fx.filter(vec3.x, timestampSec),
      this.fy.filter(vec3.y, timestampSec),
      this.fz.filter(vec3.z, timestampSec)
    );
    return this._out;
  }
}

export class OneEuroQuatFilter {
  constructor(minCutoff = 1.35, beta = 0.38, dCutoff = 1.2) {
    this.minCutoff = minCutoff;
    this.beta = beta;
    this.dCutoff = dCutoff;
    this._q = null;
    this._omega = 0.0;
    this._lastT = null;
    this._tmp = new THREE.Quaternion();
  }

  setParams({ minCutoff, beta, dCutoff }) {
    if (minCutoff !== undefined) this.minCutoff = minCutoff;
    if (beta !== undefined) this.beta = beta;
    if (dCutoff !== undefined) this.dCutoff = dCutoff;
  }

  reset() {
    this._q = null;
    this._omega = 0.0;
    this._lastT = null;
  }

  filter(targetQuat, timestampSec) {
    this._tmp.copy(targetQuat).normalize();
    if (this._q === null || this._lastT === null) {
      this._q = this._tmp.clone();
      this._omega = 0.0;
      this._lastT = timestampSec;
      return this._q;
    }

    const dt = Math.max(1e-3, Math.min(0.25, timestampSec - this._lastT));
    this._lastT = timestampSec;

    // Ensure shortest-arc hemisphere continuity on S^3
    let dot = this._q.dot(this._tmp);
    if (dot < 0.0) {
      this._tmp.set(-this._tmp.x, -this._tmp.y, -this._tmp.z, -this._tmp.w);
      dot = -dot;
    }

    const clampedDot = Math.min(1.0, Math.max(-1.0, dot));
    const angle = 2.0 * Math.acos(clampedDot);
    const instOmega = angle / dt;

    const aD = smoothingAlpha(dt, this.dCutoff);
    this._omega = aD * instOmega + (1.0 - aD) * this._omega;

    const cutoff = this.minCutoff + this.beta * this._omega;
    const alpha = smoothingAlpha(dt, cutoff);
    this._q.slerp(this._tmp, alpha).normalize();
    return this._q;
  }
}

/**
 * Stores neutral posture & camera-tilt compensation offsets.
 * Camera pitch/roll tilt is leveled in world space BEFORE solving arms & torso so
 * calibrating a tilted webcam keeps both torso and arm directions accurate.
 */
const CALIBRATABLE_BONES = new Set(['hips', 'spine', 'chest', 'upperChest', 'neck', 'head']);

export class PoseCalibrator {
  constructor() {
    this.cameraLevelInv = new THREE.Quaternion(0, 0, 0, 1);
    this.offsetsInv = new Map(); // boneName -> Quaternion (inverse of neutral captured local rotation)
    this.hipNeutralPos = null;
    this.isCalibrated = false;
    this._pendingCapture = false;
    this._countdownTimer = null;
  }

  cancelCountdown() {
    if (this._countdownTimer) {
      clearInterval(this._countdownTimer);
      this._countdownTimer = null;
    }
    this._pendingCapture = false;
  }

  startCountdown(seconds = 3, onTick = null, onArmed = null) {
    this.cancelCountdown();
    let remaining = Math.max(0, Math.floor(seconds));
    if (remaining === 0) {
      this._pendingCapture = true;
      if (onArmed) onArmed();
      return;
    }
    if (onTick) onTick(remaining);
    this._countdownTimer = setInterval(() => {
      remaining -= 1;
      if (remaining > 0) {
        if (onTick) onTick(remaining);
      } else {
        clearInterval(this._countdownTimer);
        this._countdownTimer = null;
        this._pendingCapture = true;
        if (onArmed) onArmed();
      }
    }, 1000);
  }

  get wantsCapture() {
    return this._pendingCapture;
  }

  capture(rawBoneQuats, rawHipPos = null, neutralTorsoWorld = null) {
    this.offsetsInv.clear();
    if (neutralTorsoWorld) {
      this.cameraLevelInv.copy(neutralTorsoWorld).normalize().invert();
    } else {
      this.cameraLevelInv.set(0, 0, 0, 1);
    }
    for (const [bname, q] of Object.entries(rawBoneQuats)) {
      if (CALIBRATABLE_BONES.has(bname) && q) {
        this.offsetsInv.set(bname, q.clone().normalize().invert());
      }
    }
    this.hipNeutralPos = rawHipPos ? rawHipPos.clone() : null;
    this.isCalibrated = true;
    this._pendingCapture = false;
  }

  reset() {
    this.cancelCountdown();
    this.cameraLevelInv.set(0, 0, 0, 1);
    this.offsetsInv.clear();
    this.hipNeutralPos = null;
    this.isCalibrated = false;
  }

  applyWorldTilt(vec) {
    if (this.isCalibrated) {
      vec.applyQuaternion(this.cameraLevelInv);
    }
    return vec;
  }

  applyBoneOffset(boneName, rawQuat, outQuat) {
    const inv = this.offsetsInv.get(boneName);
    if (!inv) {
      return outQuat.copy(rawQuat);
    }
    return outQuat.copy(inv).multiply(rawQuat).normalize();
  }

  applyHipOffset(rawHipVec, outVec) {
    outVec.copy(rawHipVec);
    if (this.hipNeutralPos) {
      outVec.sub(this.hipNeutralPos);
    }
    return outVec;
  }
}
