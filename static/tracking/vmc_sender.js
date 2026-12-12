/**
 * Virtual Motion Capture (VMC) v2.x Binary OSC 1.0 Performer Sender for RBLX2VRM Studio.
 *
 * Encodes standard VMC OSC '#bundle' packets (/VMC/Ext/OK, /VMC/Ext/T, /VMC/Ext/Root/Pos,
 * /VMC/Ext/Bone/Pos, /VMC/Ext/Blend/Val, /VMC/Ext/Blend/Apply) in Unity's left-handed
 * coordinate space (+X Right, +Y Up, +Z Forward) with PascalCase HumanBodyBones names,
 * streaming over WebSocket to either the built-in FastAPI UDP sender (/ws/vmc) or the
 * standalone local relay (scripts/vmc_udp_bridge.py on ws://127.0.0.1:39540).
 */

const TEXT_ENCODER = new TextEncoder();

// VRM camelCase humanoid bone names -> Unity HumanBodyBones PascalCase names
export const VRM_TO_UNITY_BONES = {
  hips: 'Hips',
  spine: 'Spine',
  chest: 'Chest',
  upperChest: 'UpperChest',
  neck: 'Neck',
  head: 'Head',
  leftEye: 'LeftEye',
  rightEye: 'RightEye',
  jaw: 'Jaw',
  leftShoulder: 'LeftShoulder',
  leftUpperArm: 'LeftUpperArm',
  leftLowerArm: 'LeftLowerArm',
  leftHand: 'LeftHand',
  rightShoulder: 'RightShoulder',
  rightUpperArm: 'RightUpperArm',
  rightLowerArm: 'RightLowerArm',
  rightHand: 'RightHand',
  leftUpperLeg: 'LeftUpperLeg',
  leftLowerLeg: 'LeftLowerLeg',
  leftFoot: 'LeftFoot',
  leftToes: 'LeftToes',
  rightUpperLeg: 'RightUpperLeg',
  rightLowerLeg: 'RightLowerLeg',
  rightFoot: 'RightFoot',
  rightToes: 'RightToes',
  // Optional 30 finger bones (included dynamically if present on VRM)
  leftThumbProximal: 'LeftThumbProximal',
  leftThumbIntermediate: 'LeftThumbIntermediate',
  leftThumbDistal: 'LeftThumbDistal',
  leftIndexProximal: 'LeftIndexProximal',
  leftIndexIntermediate: 'LeftIndexIntermediate',
  leftIndexDistal: 'LeftIndexDistal',
  leftMiddleProximal: 'LeftMiddleProximal',
  leftMiddleIntermediate: 'LeftMiddleIntermediate',
  leftMiddleDistal: 'LeftMiddleDistal',
  leftRingProximal: 'LeftRingProximal',
  leftRingIntermediate: 'LeftRingIntermediate',
  leftRingDistal: 'LeftRingDistal',
  leftLittleProximal: 'LeftLittleProximal',
  leftLittleIntermediate: 'LeftLittleIntermediate',
  leftLittleDistal: 'LeftLittleDistal',
  rightThumbProximal: 'RightThumbProximal',
  rightThumbIntermediate: 'RightThumbIntermediate',
  rightThumbDistal: 'RightThumbDistal',
  rightIndexProximal: 'RightIndexProximal',
  rightIndexIntermediate: 'RightIndexIntermediate',
  rightIndexDistal: 'RightIndexDistal',
  rightMiddleProximal: 'RightMiddleProximal',
  rightMiddleIntermediate: 'RightMiddleIntermediate',
  rightMiddleDistal: 'RightMiddleDistal',
  rightRingProximal: 'RightRingProximal',
  rightRingIntermediate: 'RightRingIntermediate',
  rightRingDistal: 'RightRingDistal',
  rightLittleProximal: 'RightLittleProximal',
  rightLittleIntermediate: 'RightLittleIntermediate',
  rightLittleDistal: 'RightLittleDistal',
};

// @pixiv/three-vrm@3 unified expression names -> VRM 0.0 VMC BlendShape clip names
export const UNIFIED_EXPR_TO_VMC = [
  ['blink', 'Blink'],
  ['blinkLeft', 'Blink_L'],
  ['blinkRight', 'Blink_R'],
  ['aa', 'A'],
  ['ih', 'I'],
  ['ou', 'U'],
  ['ee', 'E'],
  ['oh', 'O'],
  ['happy', 'Joy'],
  ['angry', 'Angry'],
  ['sad', 'Sorrow'],
  ['relaxed', 'Fun'],
];

/**
 * Encode an OSC 1.0 null-terminated 4-byte-padded UTF-8 string.
 */
export function encodeOscString(str) {
  const raw = TEXT_ENCODER.encode(str);
  const paddedLen = (raw.length + 4) & ~3; // always >= 1 null terminator & multiple of 4
  const out = new Uint8Array(paddedLen);
  out.set(raw, 0);
  return out;
}

// Pre-encode constant OSC address & type-tag strings to eliminate per-frame string allocations
const ADDR_OK = encodeOscString('/VMC/Ext/OK');
const TAGS_OK = encodeOscString(',iii');

const ADDR_TIME = encodeOscString('/VMC/Ext/T');
const TAGS_TIME = encodeOscString(',f');

const ADDR_ROOT = encodeOscString('/VMC/Ext/Root/Pos');
const ADDR_BONE = encodeOscString('/VMC/Ext/Bone/Pos');
const TAGS_POS_ROT = encodeOscString(',sfffffff');
const STR_ROOT = encodeOscString('root');

const ADDR_BLEND_VAL = encodeOscString('/VMC/Ext/Blend/Val');
const TAGS_BLEND_VAL = encodeOscString(',sf');

const ADDR_BLEND_APPLY = encodeOscString('/VMC/Ext/Blend/Apply');
const TAGS_EMPTY = encodeOscString(',');

const BUNDLE_HEADER = new Uint8Array([
  0x23, 0x62, 0x75, 0x6e, 0x64, 0x6c, 0x65, 0x00, // "#bundle\0"
  0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01, // timetag = 1 (immediate)
]);

const BONE_NAME_CACHE = new Map();
function getEncodedBoneName(pascalName) {
  let b = BONE_NAME_CACHE.get(pascalName);
  if (!b) {
    b = encodeOscString(pascalName);
    BONE_NAME_CACHE.set(pascalName, b);
  }
  return b;
}

const BLEND_NAME_CACHE = new Map();
for (const [, clipName] of UNIFIED_EXPR_TO_VMC) {
  BLEND_NAME_CACHE.set(clipName, encodeOscString(clipName));
}

function buildMsgOK(loaded, calibrated, tracking) {
  const len = ADDR_OK.length + TAGS_OK.length + 12;
  const buf = new Uint8Array(len);
  const dv = new DataView(buf.buffer);
  let off = 0;
  buf.set(ADDR_OK, off); off += ADDR_OK.length;
  buf.set(TAGS_OK, off); off += TAGS_OK.length;
  dv.setInt32(off, loaded, false); off += 4;
  dv.setInt32(off, calibrated, false); off += 4;
  dv.setInt32(off, tracking, false);
  return buf;
}

function buildMsgTime(timeSec) {
  const len = ADDR_TIME.length + TAGS_TIME.length + 4;
  const buf = new Uint8Array(len);
  const dv = new DataView(buf.buffer);
  let off = 0;
  buf.set(ADDR_TIME, off); off += ADDR_TIME.length;
  buf.set(TAGS_TIME, off); off += TAGS_TIME.length;
  dv.setFloat32(off, timeSec, false);
  return buf;
}

function buildMsgTransform(addrBytes, nameBytes, px, py, pz, rx, ry, rz, rw) {
  const len = addrBytes.length + TAGS_POS_ROT.length + nameBytes.length + 28;
  const buf = new Uint8Array(len);
  const dv = new DataView(buf.buffer);
  let off = 0;
  buf.set(addrBytes, off); off += addrBytes.length;
  buf.set(TAGS_POS_ROT, off); off += TAGS_POS_ROT.length;
  buf.set(nameBytes, off); off += nameBytes.length;
  dv.setFloat32(off, px, false); off += 4;
  dv.setFloat32(off, py, false); off += 4;
  dv.setFloat32(off, pz, false); off += 4;
  dv.setFloat32(off, rx, false); off += 4;
  dv.setFloat32(off, ry, false); off += 4;
  dv.setFloat32(off, rz, false); off += 4;
  dv.setFloat32(off, rw, false);
  return buf;
}

function buildMsgBlendVal(clipBytes, val) {
  const len = ADDR_BLEND_VAL.length + TAGS_BLEND_VAL.length + clipBytes.length + 4;
  const buf = new Uint8Array(len);
  const dv = new DataView(buf.buffer);
  let off = 0;
  buf.set(ADDR_BLEND_VAL, off); off += ADDR_BLEND_VAL.length;
  buf.set(TAGS_BLEND_VAL, off); off += TAGS_BLEND_VAL.length;
  buf.set(clipBytes, off); off += clipBytes.length;
  dv.setFloat32(off, val, false);
  return buf;
}

function buildMsgBlendApply() {
  const len = ADDR_BLEND_APPLY.length + TAGS_EMPTY.length;
  const buf = new Uint8Array(len);
  buf.set(ADDR_BLEND_APPLY, 0);
  buf.set(TAGS_EMPTY, ADDR_BLEND_APPLY.length);
  return buf;
}

const MSG_BLEND_APPLY = buildMsgBlendApply();

/**
 * Pack an array of Uint8Array OSC messages into an OSC 1.0 '#bundle' Uint8Array.
 */
export function packOscBundle(messages) {
  let total = BUNDLE_HEADER.length;
  for (let i = 0; i < messages.length; i++) {
    total += 4 + messages[i].length;
  }
  const out = new Uint8Array(total);
  const dv = new DataView(out.buffer);
  out.set(BUNDLE_HEADER, 0);
  let off = BUNDLE_HEADER.length;
  for (let i = 0; i < messages.length; i++) {
    const m = messages[i];
    dv.setUint32(off, m.length, false);
    off += 4;
    out.set(m, off);
    off += m.length;
  }
  return out;
}

/**
 * Convert VRM 0.0 Right-Handed Normalized Space (+X Right, +Y Up, -Z Forward)
 * into Unity Left-Handed Humanoid Space (+X Right, +Y Up, +Z Forward).
 */
export function vrmToUnityTransform(pos, quat) {
  return {
    px: pos.x,
    py: pos.y,
    pz: -pos.z,
    rx: -quat.x,
    ry: -quat.y,
    rz: quat.z,
    rw: quat.w,
  };
}

/**
 * Serialize a complete VMC Performer OSC '#bundle' frame from a live Three-VRM instance.
 */
export function buildVmcFrameBundle(vrm, elapsedSec, { calibrated = 1, tracking = 1 } = {}) {
  const loaded = Boolean(vrm && vrm.humanoid) ? 1 : 0;
  const messages = [
    buildMsgOK(loaded, calibrated ? 1 : 0, tracking ? 1 : 0),
    buildMsgTime(elapsedSec),
    buildMsgTransform(ADDR_ROOT, STR_ROOT, 0, 0, 0, 0, 0, 0, 1),
  ];

  if (!loaded) {
    return packOscBundle(messages);
  }

  const humanBones = vrm.humanoid.humanBones || {};
  for (const [vrmBone, unityBone] of Object.entries(VRM_TO_UNITY_BONES)) {
    if (!humanBones[vrmBone]) continue;
    const normNode = vrm.humanoid.getNormalizedBoneNode(vrmBone);
    if (!normNode) continue;
    const rawNode = vrm.humanoid.getRawBoneNode(vrmBone);

    // Use live normNode position for hips (contains grounding/crouch/room translation),
    // and rest rawNode local translation for child bones so skeleton proportions match in Unity
    const srcPos = vrmBone === 'hips' ? normNode.position : (rawNode ? rawNode.position : normNode.position);
    const u = vrmToUnityTransform(srcPos, normNode.quaternion);

    messages.push(
      buildMsgTransform(
        ADDR_BONE,
        getEncodedBoneName(unityBone),
        u.px, u.py, u.pz,
        u.rx, u.ry, u.rz, u.rw
      )
    );
  }

  if (vrm.expressionManager) {
    for (const [unifiedKey, clipName] of UNIFIED_EXPR_TO_VMC) {
      const val = Number(vrm.expressionManager.getValue(unifiedKey)) || 0.0;
      messages.push(buildMsgBlendVal(BLEND_NAME_CACHE.get(clipName), val));
    }
    messages.push(MSG_BLEND_APPLY);
  }

  return packOscBundle(messages);
}

/**
 * Manages the WebSocket transport and 30/60 Hz VMC OSC Performer tick loop.
 */
export class VMCPerformerSender {
  constructor() {
    this.enabled = false;
    this.host = '127.0.0.1';
    this.port = 39539;
    this.relayUrl = '';
    this.rateHz = 30;

    this.ws = null;
    this._timer = null;
    this._startTimeMs = performance.now();
    this._getVrm = null;
    this._getTrackingFlags = null;

    this.localPacketsSent = 0;
    this.ackPacketsSent = 0;
    this.connected = false;
    this.onStatusChange = null;
  }

  static defaultRelayUrl(isPublicWebMode = false) {
    if (isPublicWebMode) {
      return 'ws://127.0.0.1:39540';
    }
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    return `${proto}//${window.location.host}/ws/vmc`;
  }

  _emit(statusText, kind = 'info') {
    if (this.onStatusChange) {
      this.onStatusChange({
        enabled: this.enabled,
        connected: this.connected,
        packets: Math.max(this.localPacketsSent, this.ackPacketsSent),
        target: `${this.host}:${this.port}`,
        statusText,
        kind,
      });
    }
  }

  start({
    host = '127.0.0.1',
    port = 39539,
    relayUrl = '',
    rateHz = 30,
    getVrm,
    getTrackingFlags = null,
    onStatusChange = null,
  }) {
    this.stop();
    this.host = (host || '127.0.0.1').trim();
    this.port = Number(port) || 39539;
    this.relayUrl = (relayUrl || VMCPerformerSender.defaultRelayUrl(false)).trim();
    this.rateHz = Number(rateHz) === 60 ? 60 : 30;
    this._getVrm = getVrm;
    this._getTrackingFlags = getTrackingFlags;
    if (onStatusChange) this.onStatusChange = onStatusChange;

    this.enabled = true;
    this.localPacketsSent = 0;
    this.ackPacketsSent = 0;
    this._startTimeMs = performance.now();

    this._emit('Connecting Relay...', 'warn');

    try {
      this.ws = new WebSocket(this.relayUrl);
      this.ws.binaryType = 'arraybuffer';
    } catch (err) {
      this.enabled = false;
      this._emit(`Bad WS URL: ${err.message}`, 'no');
      return;
    }

    this.ws.addEventListener('open', () => {
      if (!this.enabled) return;
      this.connected = true;
      this.sendTargetConfig(this.host, this.port);
      this._emit(`Streaming -> ${this.host}:${this.port}`, 'ok');
      this._startTickLoop();
    });

    this.ws.addEventListener('message', (ev) => {
      if (typeof ev.data !== 'string') return;
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === 'vmc_stats') {
          this.ackPacketsSent = msg.packets_sent || this.localPacketsSent;
          this._emit(`UDP ${msg.target} • ${this.ackPacketsSent} pkts`, 'ok');
        } else if (msg.type === 'vmc_error') {
          this._emit(msg.error || 'VMC target error', 'no');
        }
      } catch (_) {}
    });

    this.ws.addEventListener('close', (ev) => {
      this.connected = false;
      this._stopTickLoop();
      if (this.enabled) {
        this.enabled = false;
        const hint = this.relayUrl.includes(':39540')
          ? 'Relay offline (run scripts/vmc_udp_bridge.py)'
          : `Relay closed (${ev.code})`;
        this._emit(hint, 'no');
      }
    });

    this.ws.addEventListener('error', () => {
      try { this.ws?.close(); } catch (_) {}
    });
  }

  sendTargetConfig(host, port) {
    this.host = (host || '127.0.0.1').trim();
    this.port = Number(port) || 39539;
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({
        type: 'vmc_target',
        host: this.host,
        port: this.port,
      }));
    }
  }

  setRateHz(rateHz) {
    this.rateHz = Number(rateHz) === 60 ? 60 : 30;
    if (this.enabled && this.connected) {
      this._startTickLoop();
    }
  }

  _startTickLoop() {
    this._stopTickLoop();
    const intervalMs = Math.round(1000 / this.rateHz);
    this._timer = setInterval(() => {
      if (!this.enabled || !this.ws || this.ws.readyState !== WebSocket.OPEN) return;
      if (this.ws.bufferedAmount > 65536) return; // Backpressure guard

      const vrm = this._getVrm ? this._getVrm() : null;
      const flags = this._getTrackingFlags ? this._getTrackingFlags() : { calibrated: 1, tracking: 1 };
      const elapsedSec = (performance.now() - this._startTimeMs) * 0.001;

      const bundle = buildVmcFrameBundle(vrm, elapsedSec, flags);
      this.ws.send(bundle);
      this.localPacketsSent += 1;

      if (this.localPacketsSent % 30 === 0) {
        this._emit(`UDP ${this.host}:${this.port} • ${this.localPacketsSent} pkts`, 'ok');
      }
    }, intervalMs);
  }

  _stopTickLoop() {
    if (this._timer) {
      clearInterval(this._timer);
      this._timer = null;
    }
  }

  stop() {
    this.enabled = false;
    this.connected = false;
    this._stopTickLoop();
    if (this.ws) {
      try { this.ws.close(); } catch (_) {}
      this.ws = null;
    }
    this._emit('Off', 'info');
  }

  dispose() {
    this.stop();
  }
}
