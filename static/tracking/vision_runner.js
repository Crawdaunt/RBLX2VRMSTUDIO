/**
 * Async Webcam & MediaPipe Tasks Vision Runner (PoseLandmarker + HandLandmarker + FaceLandmarker).
 * Decoupled from Three.js render loop so tracking never stalls 60 FPS WebGL rendering.
 */

const MP_VISION_ESM = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.18/vision_bundle.mjs';
const MP_WASM_ROOT = 'https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@0.10.18/wasm';
const MODEL_BASE = 'https://storage.googleapis.com/mediapipe-models';

const POSE_MODEL_URL = `${MODEL_BASE}/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task`;
const HAND_MODEL_URL = `${MODEL_BASE}/hand_landmarker/hand_landmarker/float16/1/hand_landmarker.task`;
const FACE_MODEL_URL = `${MODEL_BASE}/face_landmarker/face_landmarker/float16/1/face_landmarker.task`;

// 2D Debug Skeleton connections
const POSE_UPPER_EDGES = [
  [11, 12], [11, 13], [13, 15], [12, 14], [14, 16],
  [11, 23], [12, 24], [23, 24], [0, 11], [0, 12],
];
const POSE_LOWER_EDGES = [
  [23, 25], [25, 27], [27, 31],
  [24, 26], [26, 28], [28, 32],
];
const HAND_EDGES = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [0, 5], [5, 6], [6, 7], [7, 8],
  [0, 9], [9, 10], [10, 11], [11, 12],
  [0, 13], [13, 14], [14, 15], [15, 16],
  [0, 17], [17, 18], [18, 19], [19, 20],
  [5, 9], [9, 13], [13, 17],
];

export class VisionRunner {
  constructor() {
    this.video = document.createElement('video');
    this.video.playsInline = true;
    this.video.muted = true;
    this.video.autoplay = true;

    this.stream = null;
    this.running = false;
    this.mirror = true;
    this.showDebug = false;
    this.debugCanvas = null;

    this._mp = null;
    this._fileset = null;
    this._poseLandmarker = null;
    this._handLandmarker = null;
    this._faceLandmarker = null;
    this._initPromise = null;

    this._loopTimer = null;
    this._rvfcHandle = null;
    this._inFlight = false;
    this._lastVideoTime = -1;
    this._lastInferTs = 0;
    this._frameCount = 0;
    this._fps = 0;
    this._fpsWindowStart = performance.now();

    this.latestResult = null;
    this.onResults = null;
    this.onStatus = null;
  }

  static async listCameras() {
    if (!navigator.mediaDevices?.enumerateDevices) return [];
    try {
      const devs = await navigator.mediaDevices.enumerateDevices();
      return devs
        .filter((d) => d.kind === 'videoinput')
        .map((d, idx) => ({
          deviceId: d.deviceId,
          label: d.label || `Camera ${idx + 1}`,
        }));
    } catch (_) {
      return [];
    }
  }

  setDebugCanvas(canvasEl, enabled = false) {
    this.debugCanvas = canvasEl;
    this.showDebug = Boolean(enabled);
  }

  async _ensureModelsLoaded() {
    if (this._poseLandmarker && this._handLandmarker && this._faceLandmarker) {
      return;
    }
    if (this._initPromise) {
      return this._initPromise;
    }

    this._initPromise = (async () => {
      this._emitStatus('Loading MediaPipe Vision WASM & 3D Pose/Hand/Face models...');
      const mp = await import(MP_VISION_ESM);
      this._mp = mp;
      this._fileset = await mp.FilesetResolver.forVisionTasks(MP_WASM_ROOT);

      const createWithFallback = async (Cls, options) => {
        try {
          return await Cls.createFromOptions(this._fileset, {
            ...options,
            baseOptions: { ...options.baseOptions, delegate: 'GPU' },
          });
        } catch (_) {
          return await Cls.createFromOptions(this._fileset, {
            ...options,
            baseOptions: { ...options.baseOptions, delegate: 'CPU' },
          });
        }
      };

      const [poseLm, handLm, faceLm] = await Promise.all([
        createWithFallback(mp.PoseLandmarker, {
          baseOptions: { modelAssetPath: POSE_MODEL_URL },
          runningMode: 'VIDEO',
          numPoses: 1,
          minPoseDetectionConfidence: 0.5,
          minPosePresenceConfidence: 0.5,
          minTrackingConfidence: 0.5,
        }),
        createWithFallback(mp.HandLandmarker, {
          baseOptions: { modelAssetPath: HAND_MODEL_URL },
          runningMode: 'VIDEO',
          numHands: 2,
          minHandDetectionConfidence: 0.5,
          minHandPresenceConfidence: 0.5,
          minTrackingConfidence: 0.5,
        }),
        createWithFallback(mp.FaceLandmarker, {
          baseOptions: { modelAssetPath: FACE_MODEL_URL },
          runningMode: 'VIDEO',
          numFaces: 1,
          outputFaceBlendshapes: true,
          outputFacialTransformationMatrixes: true,
          minFaceDetectionConfidence: 0.5,
          minFacePresenceConfidence: 0.5,
          minTrackingConfidence: 0.5,
        }),
      ]);

      this._poseLandmarker = poseLm;
      this._handLandmarker = handLm;
      this._faceLandmarker = faceLm;
    })();

    try {
      await this._initPromise;
    } catch (err) {
      this._initPromise = null;
      throw err;
    }
  }

  _emitStatus(msg, isError = false) {
    if (this.onStatus) this.onStatus(msg, isError);
  }

  async start({ deviceId = '', mirror = true, onResults = null, onStatus = null } = {}) {
    this.stopStreamOnly();
    this.mirror = Boolean(mirror);
    if (onResults) this.onResults = onResults;
    if (onStatus) this.onStatus = onStatus;

    await this._ensureModelsLoaded();

    this._emitStatus('Starting webcam stream...');
    const videoConstraints = {
      width: { ideal: 640 },
      height: { ideal: 480 },
      frameRate: { ideal: 30, max: 30 },
    };
    if (deviceId) {
      videoConstraints.deviceId = { exact: deviceId };
    }

    this.stream = await navigator.mediaDevices.getUserMedia({
      video: videoConstraints,
      audio: false,
    });

    this.video.srcObject = this.stream;
    await this.video.play();

    this.running = true;
    this._lastVideoTime = -1;
    this._frameCount = 0;
    this._fpsWindowStart = performance.now();
    this._emitStatus('Webcam Full-Body Tracking active!');
    this._scheduleNextTick();
  }

  _scheduleNextTick() {
    if (!this.running) return;
    if (typeof this.video.requestVideoFrameCallback === 'function') {
      this._rvfcHandle = this.video.requestVideoFrameCallback(() => {
        this._rvfcHandle = null;
        this._processFrame();
      });
    } else {
      this._loopTimer = setTimeout(() => {
        this._loopTimer = null;
        this._processFrame();
      }, 16);
    }
  }

  _processFrame() {
    if (!this.running || this._inFlight) {
      if (this.running) this._scheduleNextTick();
      return;
    }
    if (this.video.readyState < 2 || this.video.videoWidth === 0) {
      this._scheduleNextTick();
      return;
    }

    const vTime = this.video.currentTime;
    if (vTime === this._lastVideoTime) {
      this._scheduleNextTick();
      return;
    }
    this._lastVideoTime = vTime;
    this._inFlight = true;

    try {
      // Strictly monotonic timestamp for MediaPipe VIDEO mode
      const nowMs = Math.max(performance.now(), this._lastInferTs + 1.0);
      this._lastInferTs = nowMs;

      const poseRes = this._poseLandmarker.detectForVideo(this.video, nowMs);
      const handRes = this._handLandmarker.detectForVideo(this.video, nowMs + 0.05);
      const faceRes = this._faceLandmarker.detectForVideo(this.video, nowMs + 0.10);

      this._frameCount += 1;
      const elapsed = nowMs - this._fpsWindowStart;
      if (elapsed >= 1000) {
        this._fps = Math.round((this._frameCount * 1000) / elapsed);
        this._frameCount = 0;
        this._fpsWindowStart = nowMs;
      }

      const packet = {
        timestampSec: nowMs * 0.001,
        fps: this._fps,
        mirror: this.mirror,
        poseLandmarks2D: poseRes?.landmarks?.[0] || null,
        poseWorldLandmarks: poseRes?.worldLandmarks?.[0] || null,
        hands2D: handRes?.landmarks || [],
        handsWorld: handRes?.worldLandmarks || [],
        handedness: (handRes?.handednesses || handRes?.handedness || []).map(
          (h) => h?.[0]?.categoryName || h?.[0]?.displayName || 'Right'
        ),
        faceBlendshapes: faceRes?.faceBlendshapes?.[0]?.categories || null,
        faceLandmarks2D: faceRes?.faceLandmarks?.[0] || null,
        faceMatrix: faceRes?.facialTransformationMatrixes?.[0]?.data || null,
      };

      this.latestResult = packet;
      if (this.showDebug && this.debugCanvas) {
        this._drawDebugOverlay(packet);
      }
      if (this.onResults) {
        this.onResults(packet);
      }
    } catch (err) {
      console.warn('MediaPipe frame skipped:', err);
    } finally {
      this._inFlight = false;
      if (this.running) {
        this._scheduleNextTick();
      }
    }
  }

  _drawDebugOverlay(packet) {
    const cvs = this.debugCanvas;
    if (!cvs) return;
    const ctx = cvs.getContext('2d');
    const w = cvs.width || 280;
    const h = cvs.height || 210;

    ctx.save();
    ctx.clearRect(0, 0, w, h);

    // Draw webcam video background (mirrored if mirror=true)
    ctx.save();
    if (this.mirror) {
      ctx.translate(w, 0);
      ctx.scale(-1, 1);
    }
    ctx.globalAlpha = 0.78;
    ctx.drawImage(this.video, 0, 0, w, h);
    ctx.restore();

    const mapX = (nx) => (this.mirror ? (1.0 - nx) * w : nx * w);
    const mapY = (ny) => ny * h;

    const p2d = packet.poseLandmarks2D;
    if (p2d) {
      // Upper body skeleton (cyan)
      ctx.lineWidth = 2.2;
      ctx.strokeStyle = '#22d3ee';
      for (const [a, b] of POSE_UPPER_EDGES) {
        if (p2d[a] && p2d[b]) {
          ctx.beginPath();
          ctx.moveTo(mapX(p2d[a].x), mapY(p2d[a].y));
          ctx.lineTo(mapX(p2d[b].x), mapY(p2d[b].y));
          ctx.stroke();
        }
      }

      // Lower body skeleton (emerald when visible, amber dashed when desk-occluded)
      for (const [a, b] of POSE_LOWER_EDGES) {
        if (!p2d[a] || !p2d[b]) continue;
        const vis = Math.min(p2d[a].visibility ?? 1, p2d[b].visibility ?? 1);
        ctx.strokeStyle = vis >= 0.48 ? '#34d399' : 'rgba(251, 191, 36, 0.45)';
        ctx.beginPath();
        ctx.moveTo(mapX(p2d[a].x), mapY(p2d[a].y));
        ctx.lineTo(mapX(p2d[b].x), mapY(p2d[b].y));
        ctx.stroke();
      }

      // Joints
      for (let i = 0; i < p2d.length; i++) {
        const pt = p2d[i];
        if (!pt || (pt.visibility !== undefined && pt.visibility < 0.35)) continue;
        ctx.fillStyle = i >= 23 ? '#34d399' : '#eef2ff';
        ctx.beginPath();
        ctx.arc(mapX(pt.x), mapY(pt.y), 2.6, 0, Math.PI * 2);
        ctx.fill();
      }
    }

    // Hand skeletons
    ctx.lineWidth = 1.6;
    ctx.strokeStyle = '#a78bfa';
    for (const hPts of packet.hands2D || []) {
      for (const [a, b] of HAND_EDGES) {
        if (hPts[a] && hPts[b]) {
          ctx.beginPath();
          ctx.moveTo(mapX(hPts[a].x), mapY(hPts[a].y));
          ctx.lineTo(mapX(hPts[b].x), mapY(hPts[b].y));
          ctx.stroke();
        }
      }
    }

    // FPS badge
    ctx.fillStyle = 'rgba(11, 14, 20, 0.78)';
    ctx.fillRect(6, 6, 98, 20);
    ctx.fillStyle = '#22d3ee';
    ctx.font = 'bold 11px Inter, sans-serif';
    ctx.fillText(`Mocap: ${packet.fps || '--'} FPS`, 12, 20);
    ctx.restore();
  }

  stopStreamOnly() {
    this.running = false;
    if (this._loopTimer) {
      clearTimeout(this._loopTimer);
      this._loopTimer = null;
    }
    if (this._rvfcHandle !== null && typeof this.video.cancelVideoFrameCallback === 'function') {
      try { this.video.cancelVideoFrameCallback(this._rvfcHandle); } catch (_) {}
      this._rvfcHandle = null;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((t) => {
        try { t.stop(); } catch (_) {}
      });
      this.stream = null;
    }
    try {
      this.video.pause();
      this.video.srcObject = null;
    } catch (_) {}
    this.latestResult = null;
  }

  stop() {
    this.stopStreamOnly();
    this._emitStatus('Webcam tracking stopped.');
  }

  dispose() {
    this.stopStreamOnly();
    for (const key of ['_poseLandmarker', '_handLandmarker', '_faceLandmarker']) {
      if (this[key]) {
        try { this[key].close(); } catch (_) {}
        this[key] = null;
      }
    }
    this._initPromise = null;
  }
}
