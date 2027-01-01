(function () {
  if (typeof window.__bwDlCleanup === "function") window.__bwDlCleanup();
  const STORAGE_KEY = "bw_dl_crop_v1";
  const SAVE_URL = "http://127.0.0.1:@@SERVER_PORT@@/save";
  const SETTING_URL = "http://127.0.0.1:@@SERVER_PORT@@/setting";
  const OPEN_FOLDER_URL = "http://127.0.0.1:@@SERVER_PORT@@/open-folder";
  const LAST_PAGE_URL = "http://127.0.0.1:@@SERVER_PORT@@/last-page";
  const CONFIG = {
    IDLE_MS: @@IDLE_MS@@,
    MIN_WAIT_MS: @@MIN_WAIT_MS@@,
    START_PAGE: @@START_PAGE@@,
    MAX_WAIT_MS: 15000,
    MOVE_WAIT_MS: 10000,
    POLL_INTERVAL_MS: 40,
    AFTER_CLICK_MS: 40,
    DPR_SCALE: @@DPR@@,
    AUTO_FIT_ON_START: @@AUTO_FIT_ON_START@@,
    LOAD_PREV_CROP: @@LOAD_PREV_CROP@@,
    RESUME_PAGE: @@RESUME_PAGE@@,
    RESUME_AUTO: @@RESUME_AUTO@@,
    RESUME_JUMP_TO_PAGE: @@RESUME_JUMP_TO_PAGE@@,
    READ_DIRECTION: "RTL",
    IMAGE_STABLE_COUNT: 2,
    MIN_CANVAS_STABLE_MS: 100,
    MAX_INFLIGHT_UPLOADS: 4,
    WIDE_ILLUST: @@WIDE_ILLUST@@,
    WIDE_ILLUST_MIN_RUN_PX: 20,
    WIDE_ILLUST_WHITE_THRESHOLD: 240,
  };
  const DEFAULT_CROP = { top: 0, bottom: 0, left: 0, right: 0 };
  const MODE_CROPS = {
    horizontal: { ...DEFAULT_CROP },
    vertical: { ...DEFAULT_CROP },
  };
  function loadCrop() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (parsed && (parsed.horizontal || parsed.vertical)) {
        if (parsed.horizontal) Object.assign(MODE_CROPS.horizontal, DEFAULT_CROP, parsed.horizontal);
        if (parsed.vertical) Object.assign(MODE_CROPS.vertical, DEFAULT_CROP, parsed.vertical);
      } else if (parsed && typeof parsed === "object") {
        Object.assign(MODE_CROPS.horizontal, DEFAULT_CROP, parsed);
        Object.assign(MODE_CROPS.vertical, DEFAULT_CROP, parsed);
      }
    } catch {}
  }
  if (CONFIG.LOAD_PREV_CROP && !CONFIG.AUTO_FIT_ON_START) loadCrop();
  const CROP = { ...DEFAULT_CROP };
  let cropSaveTimer = null;
  function applyParsedCropSettings(parsed) {
    if (!parsed || typeof parsed !== "object") return false;
    let changed = false;
    if (parsed.horizontal || parsed.vertical) {
      if (parsed.horizontal) { Object.assign(MODE_CROPS.horizontal, DEFAULT_CROP, parsed.horizontal); changed = true; }
      if (parsed.vertical) { Object.assign(MODE_CROPS.vertical, DEFAULT_CROP, parsed.vertical); changed = true; }
    } else if ("top" in parsed || "bottom" in parsed || "left" in parsed || "right" in parsed) {
      Object.assign(MODE_CROPS.horizontal, DEFAULT_CROP, parsed);
      Object.assign(MODE_CROPS.vertical, DEFAULT_CROP, parsed);
      changed = true;
    }
    return changed;
  }
  async function loadCropFromServer() {
    try {
      const res = await fetch(SETTING_URL, { method: "GET", cache: "no-store" });
      if (!res.ok) return;
      const parsed = await res.json();
      if (applyParsedCropSettings(parsed)) {
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(MODE_CROPS)); } catch {}
        if (typeof applyCropMode === "function") applyCropMode(true);
        if (typeof syncInputsFromState === "function") syncInputsFromState();
        if (typeof updateCropVisuals === "function") updateCropVisuals();
      }
    } catch {}
  }
  function pushCropToServer(payload) {
    fetch(SAVE_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }).catch(() => {});
  }
  function saveCrop() {
    try {
      if (cropMode === "horizontal" || cropMode === "vertical") {
        MODE_CROPS[cropMode] = { ...CROP };
      }
      const snapshot = {
        horizontal: { ...MODE_CROPS.horizontal },
        vertical: { ...MODE_CROPS.vertical },
      };
      localStorage.setItem(STORAGE_KEY, JSON.stringify(snapshot));
      if (cropSaveTimer) clearTimeout(cropSaveTimer);
      cropSaveTimer = setTimeout(() => {
        cropSaveTimer = null;
        pushCropToServer(snapshot);
      }, 120);
    } catch {}
  }
  const nativeDpr = window.devicePixelRatio || 1;
  const ownDprDesc = Object.getOwnPropertyDescriptor(window, "devicePixelRatio");
  function applyDprOverride() {
    if (CONFIG.DPR_SCALE <= 1) return;
    try {
      const requested = Math.max(1, Math.min(4, Number(CONFIG.DPR_SCALE) || 1));
      const maxSafe = Math.max(1, Math.floor(12000 / Math.max(1, window.innerWidth, window.innerHeight)));
      const target = Math.min(requested, maxSafe);
      if (target <= nativeDpr) return;
      Object.defineProperty(window, "devicePixelRatio", { configurable: true, get: () => target });
      window.dispatchEvent(new Event("resize"));
      if (window.jQuery) {
        try { window.jQuery(window).trigger("resize"); } catch {}
      }
    } catch {}
  }
  function restoreDprOverride() {
    if (CONFIG.DPR_SCALE <= 1) return;
    try {
      if (ownDprDesc) Object.defineProperty(window, "devicePixelRatio", ownDprDesc);
      else delete window.devicePixelRatio;
      window.dispatchEvent(new Event("resize"));
      if (window.jQuery) {
        try { window.jQuery(window).trigger("resize"); } catch {}
      }
    } catch {}
  }
  applyDprOverride();
  let isRunning = false;
  let showCutLines = true;
  let didAutoFitOnStart = false;
  let lastNetworkTime = Date.now();
  let pageNum = 1;
  let rafId = null;
  let readyAt = Date.now() + 600;
  let cropMode = "";
  let forceCaptureRequested = false;
  let forceMoveRequested = false;
  let sleepResolve = null;
  let sleepTimer = null;
  const observer = new PerformanceObserver((list) => {
    for (const entry of list.getEntries()) {
      const url = entry.name || "";
      if (@@TARGET@@) lastNetworkTime = Date.now();
    }
  });
  observer.observe({ entryTypes: ["resource"] });
  const styleEl = document.createElement("style");
  styleEl.id = "bw-dl-style";
  styleEl.textContent = `
    #bw-dl-panel {
      position: fixed; top: 16px; right: 16px; z-index: 2147483644;
      background: #18181b; color: #e4e4e7; border: 1px solid #3f3f46;
      border-radius: 4px; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      font-size: 12px; width: 230px; user-select: none; box-sizing: border-box;
    }
    #bw-dl-panel * { box-sizing: border-box; font-family: inherit; }
    #bw-dl-header {
      display: flex; align-items: center; justify-content: space-between;
      padding: 6px 10px; background: #27272a; border-bottom: 1px solid #3f3f46;
      cursor: move; font-weight: 600;
    }
    #bw-dl-body { padding: 8px 10px; display: flex; flex-direction: column; gap: 7px; }
    .bw-status { color: #a1a1aa; font-size: 11px; }
    .bw-row { display: flex; gap: 5px; }
    .bw-btn {
      padding: 6px 8px; border: 1px solid #3f3f46; border-radius: 3px;
      color: #e4e4e7; cursor: pointer; font-weight: 600; font-size: 12px; background: #27272a;
    }
    .bw-btn:hover:not(:disabled) { background: #3f3f46; }
    .bw-btn:disabled { opacity: 0.5; cursor: not-allowed; }
    .bw-btn-primary { background: #3f3f46; color: #fff; flex: 1; }
    .bw-btn-folder { white-space: nowrap; }
    .bw-btn-auto, .bw-btn-crop { flex: 1; }
    .bw-btn-crop.active { background: #52525b; color: #fff; border-color: #71717a; }
    .bw-btn-sm { padding: 2px 7px; font-size: 11px; }
    .bw-grid-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 5px; }
    .bw-field { display: flex; align-items: center; gap: 4px; }
    .bw-field label { font-size: 11px; color: #a1a1aa; width: 16px; }
    .bw-field input[type="number"] {
      width: 100%; background: #09090b; color: #e4e4e7;
      border: 1px solid #3f3f46; border-radius: 3px; padding: 3px 5px; font-size: 12px;
    }
    .bw-field input:disabled { opacity: .4; cursor: not-allowed; }
    .bw-crop-info { font-size: 11px; color: #a1a1aa; }
    .bw-progress-wrap { display: flex; flex-direction: column; gap: 4px; width: 100%; }
    .bw-progress-head {
      display: flex; align-items: center; justify-content: space-between;
      font-size: 11px; color: #d4d4d8; font-weight: 600;
    }
    .bw-progress-bar {
      width: 100%; height: 6px; background: #09090b; border: 1px solid #3f3f46;
      border-radius: 999px; overflow: hidden;
    }
    .bw-progress-fill {
      width: 0%; height: 100%; background: #e4e4e7;
      transition: width 0.2s ease;
    }
    .bw-rec-progress { margin: 2px 0; }
    #bw-crop-overlay {
      position: fixed; z-index: 2147483643; pointer-events: none;
      display: none; box-sizing: border-box;
    }
    .bw-mask { position: absolute; background: rgba(0, 0, 0, .35); pointer-events: none; }
    #bw-crop-box { position: absolute; border: 1px solid rgba(255, 255, 255, .4); pointer-events: none; }
    #bw-center-line {
      position: absolute; top: 0; bottom: 0; left: 50%;
      border-left: 1px dashed #facc15;
      box-shadow: 0 0 3px rgba(0, 0, 0, .9);
      pointer-events: none;
    }
    .bw-edge-handle { position: absolute; pointer-events: auto; }
    #bw-crop-overlay.locked .bw-edge-handle,
    #bw-crop-overlay.locked .bw-corner-handle,
    #bw-crop-overlay.locked .bw-pill { pointer-events: none; }
    .bw-edge-top, .bw-edge-bottom { left: 0; right: 0; height: 14px; margin-top: -7px; cursor: ns-resize; }
    .bw-edge-left, .bw-edge-right { top: 0; bottom: 0; width: 14px; margin-left: -7px; cursor: ew-resize; }
    .bw-line-h {
      position: absolute; left: 0; right: 0; top: 6px; height: 0;
      border-top: 1px dashed #e4e4e7; box-shadow: 0 0 2px rgba(0, 0, 0, .8); pointer-events: none;
    }
    .bw-line-v {
      position: absolute; top: 0; bottom: 0; left: 6px; width: 0;
      border-left: 1px dashed #e4e4e7; box-shadow: 0 0 2px rgba(0, 0, 0, .8); pointer-events: none;
    }
    .bw-pill {
      position: absolute; background: #27272a; color: #e4e4e7;
      border: 1px solid #52525b; font-size: 10px; font-weight: 600;
      padding: 1px 5px; border-radius: 2px; white-space: nowrap; pointer-events: auto;
    }
    .bw-pill-top { top: 9px; left: 50%; transform: translateX(-50%); cursor: ns-resize; }
    .bw-pill-bottom { bottom: 9px; left: 50%; transform: translateX(-50%); cursor: ns-resize; }
    .bw-pill-left { left: 9px; top: 50%; transform: translateY(-50%); cursor: ew-resize; }
    .bw-pill-right { right: 9px; top: 50%; transform: translateY(-50%); cursor: ew-resize; }
    .bw-corner-handle {
      position: absolute; width: 8px; height: 8px; margin-left: -4px; margin-top: -4px;
      background: #e4e4e7; border: 1px solid #18181b; pointer-events: auto;
    }
    #bw-rec-overlay {
      position: fixed; inset: 0; z-index: 2147483645; background: rgba(0, 0, 0, .25);
      display: none; align-items: center; justify-content: center;
      user-select: none; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }
    #bw-rec-box {
      position: relative; z-index: 2147483647; background: #18181b;
      border: 1px solid #3f3f46; border-radius: 4px; padding: 18px 24px;
      min-width: 260px; display: flex; flex-direction: column;
      align-items: center; gap: 10px; text-align: center; color: #e4e4e7;
    }
    #bw-rec-status { font-size: 13px; font-weight: 600; color: #f4f4f5; }
    #bw-rec-warn { font-size: 12px; color: #a1a1aa; line-height: 1.45; }
    .bw-rec-actions {
      display: flex; flex-wrap: wrap; justify-content: center; gap: 6px; width: 100%;
    }
    .bw-rec-btn {
      padding: 7px 12px; border: 1px solid #52525b; border-radius: 3px;
      background: #27272a; color: #fff; font-size: 12px; font-weight: 600; cursor: pointer;
    }
    .bw-rec-btn:hover { background: #3f3f46; }
    #bw-stop-btn { padding: 7px 16px; }
  `;
  document.head.appendChild(styleEl);
  const panel = document.createElement("div");
  panel.id = "bw-dl-panel";
  panel.innerHTML = `
    <div id="bw-dl-header"><span>캡처</span><button type="button" id="bw-collapse-btn" class="bw-btn bw-btn-sm">-</button></div>
    <div id="bw-dl-body">
      <div class="bw-row">
        <button type="button" id="bw-start-btn" class="bw-btn bw-btn-primary">시작</button>
        <button type="button" id="bw-open-folder-btn" class="bw-btn bw-btn-folder">폴더 열기</button>
      </div>
      <div class="bw-row">
        <button type="button" id="bw-crop-toggle-btn" class="bw-btn bw-btn-crop active">커트라인</button>
        <button type="button" id="bw-crop-autofit-btn" class="bw-btn bw-btn-auto">여백 맞춤</button>
        <button type="button" id="bw-crop-reset-btn" class="bw-btn bw-btn-sm">초기화</button>
      </div>
      <div class="bw-grid-2">
        <div class="bw-field"><label>상</label><input type="number" id="bw-crop-top" min="0" max="47.5" step="0.1"></div>
        <div class="bw-field"><label>하</label><input type="number" id="bw-crop-bottom" min="0" max="47.5" step="0.1"></div>
        <div class="bw-field"><label>좌</label><input type="number" id="bw-crop-left" min="0" max="47.5" step="0.1"></div>
        <div class="bw-field"><label>우</label><input type="number" id="bw-crop-right" min="0" max="47.5" step="0.1"></div>
      </div>
      <div id="bw-crop-info" class="bw-crop-info"></div>
      <div class="bw-progress-wrap">
        <div class="bw-progress-head"><span>진행도</span><span id="bw-progress-text">- / -</span></div>
        <div class="bw-progress-bar"><div id="bw-progress-fill" class="bw-progress-fill"></div></div>
      </div>
      <div id="bw-status" class="bw-status">대기</div>
    </div>
  `;
  document.body.appendChild(panel);
  for (const evt of ["keydown", "keyup", "keypress"]) panel.addEventListener(evt, (e) => e.stopPropagation());
  const overlay = document.createElement("div");
  overlay.id = "bw-crop-overlay";
  overlay.innerHTML = `
    <div id="bw-mask-top" class="bw-mask"></div>
    <div id="bw-mask-bottom" class="bw-mask"></div>
    <div id="bw-mask-left" class="bw-mask"></div>
    <div id="bw-mask-right" class="bw-mask"></div>
    <div id="bw-crop-box"></div>
    <div id="bw-center-line"></div>
    <div class="bw-edge-handle bw-edge-top" data-handle="top"><div class="bw-line-h"></div><span id="bw-pill-top" class="bw-pill bw-pill-top">0%</span></div>
    <div class="bw-edge-handle bw-edge-bottom" data-handle="bottom"><div class="bw-line-h"></div><span id="bw-pill-bottom" class="bw-pill bw-pill-bottom">0%</span></div>
    <div class="bw-edge-handle bw-edge-left" data-handle="left"><div class="bw-line-v"></div><span id="bw-pill-left" class="bw-pill bw-pill-left">0%</span></div>
    <div class="bw-edge-handle bw-edge-right" data-handle="right"><div class="bw-line-v"></div><span id="bw-pill-right" class="bw-pill bw-pill-right">0%</span></div>
    <div class="bw-corner-handle" data-handle="tl" style="cursor:nwse-resize;"></div>
    <div class="bw-corner-handle" data-handle="tr" style="cursor:nesw-resize;"></div>
    <div class="bw-corner-handle" data-handle="bl" style="cursor:nesw-resize;"></div>
    <div class="bw-corner-handle" data-handle="br" style="cursor:nwse-resize;"></div>
  `;
  document.body.appendChild(overlay);
  const recOverlay = document.createElement("div");
  recOverlay.id = "bw-rec-overlay";
  recOverlay.innerHTML = `
    <div id="bw-rec-box">
      <div id="bw-rec-status">0장</div>
      <div class="bw-progress-wrap bw-rec-progress">
        <div class="bw-progress-head"><span id="bw-rec-page-text">- / -</span><span id="bw-rec-pct-text">0%</span></div>
        <div class="bw-progress-bar"><div id="bw-rec-progress-fill" class="bw-progress-fill"></div></div>
      </div>
      <div id="bw-rec-warn">창을 끄거나 브라우저 화면 크기를<br>바꾸지 말고 그대로 켜두세요.</div>
      <div class="bw-rec-actions">
        <button type="button" id="bw-force-capture-btn" class="bw-rec-btn">강제 촬영</button>
        <button type="button" id="bw-force-move-btn" class="bw-rec-btn">강제 움직이기</button>
        <button type="button" id="bw-rec-open-folder-btn" class="bw-rec-btn">폴더 열기</button>
        <button type="button" id="bw-stop-btn" class="bw-rec-btn">중지하기</button>
      </div>
    </div>
  `;
  document.body.appendChild(recOverlay);
  const $ = (id) => document.getElementById(id);
  const statusEl = $("bw-status");
  const startBtn = $("bw-start-btn");
  const openFolderBtn = $("bw-open-folder-btn");
  const recOpenFolderBtn = $("bw-rec-open-folder-btn");
  const stopBtn = $("bw-stop-btn");
  const forceCaptureBtn = $("bw-force-capture-btn");
  const forceMoveBtn = $("bw-force-move-btn");
  const recBox = $("bw-rec-box");
  const recStatusEl = $("bw-rec-status");
  const progressTextEl = $("bw-progress-text");
  const progressFillEl = $("bw-progress-fill");
  const recPageTextEl = $("bw-rec-page-text");
  const recPctTextEl = $("bw-rec-pct-text");
  const recProgressFillEl = $("bw-rec-progress-fill");
  const collapseBtn = $("bw-collapse-btn");
  const bodyEl = $("bw-dl-body");
  const cropToggleBtn = $("bw-crop-toggle-btn");
  const cropResetBtn = $("bw-crop-reset-btn");
  const cropAutoFitBtn = $("bw-crop-autofit-btn");
  const cropInfoEl = $("bw-crop-info");
  const cropInputs = {
    top: $("bw-crop-top"),
    bottom: $("bw-crop-bottom"),
    left: $("bw-crop-left"),
    right: $("bw-crop-right"),
  };
  function getPageCounter() {
    const el = document.getElementById("pageSliderCounter");
    if (!el) return null;
    const text = (el.textContent || "").trim();
    const match = text.match(/(\d+)\s*\/\s*(\d+)/);
    if (!match) return null;
    const current = parseInt(match[1], 10);
    const total = parseInt(match[2], 10);
    if (!Number.isFinite(current) || !Number.isFinite(total) || total <= 0) return null;
    return { current, total, raw: `${current}/${total}` };
  }
  function updateProgressUI() {
    const counter = getPageCounter();
    if (!counter) {
      progressTextEl.textContent = "- / -";
      progressFillEl.style.width = "0%";
      recPageTextEl.textContent = "- / -";
      recPctTextEl.textContent = "0%";
      recProgressFillEl.style.width = "0%";
      return;
    }
    const pct = Math.max(0, Math.min(100, (counter.current / counter.total) * 100));
    const pctLabel = `${Math.round(pct * 10) / 10}%`;
    progressTextEl.textContent = `${counter.current} / ${counter.total} (${pctLabel})`;
    progressFillEl.style.width = `${pct}%`;
    recPageTextEl.textContent = `${counter.current} / ${counter.total}`;
    recPctTextEl.textContent = pctLabel;
    recProgressFillEl.style.width = `${pct}%`;
  }
  function isRecButtonTarget(target) {
    return !!(target && recBox && recBox.contains(target) && target.closest("button"));
  }
  function wakeWaiter() {
    if (sleepTimer) {
      clearTimeout(sleepTimer);
      sleepTimer = null;
    }
    if (sleepResolve) {
      const resolve = sleepResolve;
      sleepResolve = null;
      resolve();
    }
  }
  function getCropMode() {
    const canvases = getVisibleCanvases();
    if (!canvases.length) return cropMode || "horizontal";
    const union = getCanvasesUnionRect();
    if (!union) return cropMode || "horizontal";
    return union.width >= union.height ? "horizontal" : "vertical";
  }
  function setSymmetricCrop(edge, value) {
    value = Number(value);
    if (!Number.isFinite(value)) value = 0;
    value = Math.max(0, Math.min(47.5, value));
    value = round1(value);
    if (cropMode === "vertical") {
      if (edge !== "top" && edge !== "bottom") return;
      CROP.top = value;
      CROP.bottom = value;
    } else {
      if (edge !== "left" && edge !== "right") return;
      CROP.left = value;
      CROP.right = value;
    }
  }
  function applyCropMode(force = false) {
    if (isRunning && !force) return;
    const nextMode = getCropMode();
    if (!force && nextMode === cropMode) return;
    if (cropMode === "horizontal" || cropMode === "vertical") {
      MODE_CROPS[cropMode] = { ...CROP };
    }
    cropMode = nextMode;
    const saved = MODE_CROPS[cropMode] || DEFAULT_CROP;
    if (cropMode === "horizontal") {
      const value = round1((Number(saved.left || 0) + Number(saved.right || 0)) / 2);
      CROP.top = 0;
      CROP.bottom = 0;
      CROP.left = value;
      CROP.right = value;
    } else {
      const value = round1((Number(saved.top || 0) + Number(saved.bottom || 0)) / 2);
      CROP.left = 0;
      CROP.right = 0;
      CROP.top = value;
      CROP.bottom = value;
    }
    cropInputs.top.disabled = cropMode !== "vertical";
    cropInputs.bottom.disabled = cropMode !== "vertical";
    cropInputs.left.disabled = cropMode !== "horizontal";
    cropInputs.right.disabled = cropMode !== "horizontal";
    saveCrop();
    syncInputsFromState();
    updateCropVisuals();
  }
  let panelDrag = null;
  $("bw-dl-header").addEventListener("mousedown", (e) => {
    if (isRunning || e.target === collapseBtn) return;
    e.preventDefault();
    const rect = panel.getBoundingClientRect();
    panelDrag = { offsetX: e.clientX - rect.left, offsetY: e.clientY - rect.top };
  });
  collapseBtn.onclick = () => {
    const isHidden = bodyEl.style.display === "none";
    bodyEl.style.display = isHidden ? "flex" : "none";
    collapseBtn.textContent = isHidden ? "-" : "+";
  };
  function round1(n) { return Math.round(n * 10) / 10; }
  function syncInputsFromState() {
    for (const edge of ["top", "bottom", "left", "right"]) cropInputs[edge].value = CROP[edge];
    updateCropInfoText();
  }
  function updateCropInfoText() {
    const wPct = round1(100 - CROP.left - CROP.right);
    const hPct = round1(100 - CROP.top - CROP.bottom);
    const canvases = getVisibleCanvases();
    if (canvases.length) {
      const c = canvases[0];
      cropInfoEl.textContent = `${Math.round(c.width * wPct / 100)}x${Math.round(c.height * hPct / 100)} (${c.width}x${c.height})`;
    } else cropInfoEl.textContent = `${wPct}% x ${hPct}%`;
  }
  for (const edge of ["top", "bottom", "left", "right"]) {
    cropInputs[edge].addEventListener("input", () => {
      if (cropInputs[edge].disabled || isRunning) return;
      setSymmetricCrop(edge, cropInputs[edge].value);
      saveCrop();
      syncInputsFromState();
      updateCropVisuals();
    });
  }
  cropResetBtn.onclick = () => {
    if (isRunning) return;
    Object.assign(CROP, DEFAULT_CROP);
    saveCrop();
    syncInputsFromState();
    updateCropVisuals();
  };
  async function openDownloadFolder() {
    try {
      const res = await fetch(OPEN_FOLDER_URL, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: document.title || "untitled" }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      setStatus("다운로드 폴더 열림");
    } catch (err) {
      setStatus(`폴더 열기 실패: ${err.message}`);
    }
  }
  openFolderBtn.onclick = openDownloadFolder;
  recOpenFolderBtn.onclick = openDownloadFolder;
  function getVisibleCanvases() {
    const list = [];
    for (const canvas of document.querySelectorAll("canvas")) {
      const style = getComputedStyle(canvas);
      const rect = canvas.getBoundingClientRect();
      if (style.display === "none" || style.visibility === "hidden" || parseFloat(style.opacity || "1") === 0 || rect.width < 100 || rect.height < 100) continue;
      list.push({ canvas, left: rect.left });
    }
    if (CONFIG.READ_DIRECTION === "RTL") list.sort((a, b) => b.left - a.left);
    else list.sort((a, b) => a.left - b.left);
    return list.map((item) => item.canvas);
  }
  function getCanvasesUnionRect() {
    const canvases = getVisibleCanvases();
    if (!canvases.length) return null;
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const c of canvases) {
      const r = c.getBoundingClientRect();
      left = Math.min(left, r.left);
      top = Math.min(top, r.top);
      right = Math.max(right, r.right);
      bottom = Math.max(bottom, r.bottom);
    }
    return { left, top, right, bottom, width: right - left, height: bottom - top };
  }
  function findScrollableContainer(canvases) {
    const checked = new Set();
    for (const canvas of canvases) {
      let el = canvas.parentElement;
      while (el && el !== document.body && el !== document.documentElement) {
        if (!checked.has(el)) {
          checked.add(el);
          const style = getComputedStyle(el);
          if ((style.overflowY === "auto" || style.overflowY === "scroll") && el.scrollHeight > el.clientHeight + 4) {
            return el;
          }
        }
        el = el.parentElement;
      }
    }
    const docEl = document.scrollingElement || document.documentElement;
    if (docEl && docEl.scrollHeight > docEl.clientHeight + 4) {
      const style = getComputedStyle(docEl);
      if (style.overflowY !== "hidden") return docEl;
    }
    return null;
  }
  function isScrollablePage(canvases) {
    if (!canvases.length) return false;
    if (findScrollableContainer(canvases)) return true;
    const union = getCanvasesUnionRect();
    return !!(union && union.height > window.innerHeight + 8);
  }
  function detectMarginsOnSingleCanvas(canvas) {
    const w = canvas.width, h = canvas.height;
    if (w < 20 || h < 20) return null;
    const scale = Math.min(1, 1600 / Math.max(w, h));
    const pw = Math.max(10, Math.round(w * scale));
    const ph = Math.max(10, Math.round(h * scale));
    const probe = document.createElement("canvas");
    probe.width = pw;
    probe.height = ph;
    const ctx = probe.getContext("2d", { willReadFrequently: true });
    ctx.drawImage(canvas, 0, 0, pw, ph);
    let data;
    try { data = ctx.getImageData(0, 0, pw, ph).data; } catch { return null; }
    const getPx = (x, y) => {
      const idx = (y * pw + x) * 4;
      return [data[idx], data[idx + 1], data[idx + 2], data[idx + 3]];
    };
    const tol = 12;
    const matchColor = (px, ref) => {
      if (ref[3] < 20) return px[3] < 20;
      return Math.abs(px[0] - ref[0]) <= tol && Math.abs(px[1] - ref[1]) <= tol && Math.abs(px[2] - ref[2]) <= tol && Math.abs(px[3] - ref[3]) <= tol;
    };
    const pickEdgeRef = (samples) => {
      let best = samples[0], bestCount = -1;
      for (const s of samples) {
        let cnt = 0;
        for (const o of samples) if (matchColor(o, s)) cnt++;
        if (cnt > bestCount) { bestCount = cnt; best = s; }
      }
      return best;
    };
    const isRowMargin = (y, ref) => {
      const maxMismatch = Math.max(1, Math.floor(pw * 0.0015));
      let mismatch = 0;
      for (let x = 0; x < pw; x++) if (!matchColor(getPx(x, y), ref) && ++mismatch > maxMismatch) return false;
      return true;
    };
    const isColMargin = (x, ref) => {
      const maxMismatch = Math.max(1, Math.floor(ph * 0.0015));
      let mismatch = 0;
      for (let y = 0; y < ph; y++) if (!matchColor(getPx(x, y), ref) && ++mismatch > maxMismatch) return false;
      return true;
    };
    const xs = [2, Math.floor(pw * .25), Math.floor(pw * .5), Math.floor(pw * .75), pw - 3];
    const ys = [2, Math.floor(ph * .25), Math.floor(ph * .5), Math.floor(ph * .75), ph - 3];
    const topRef = pickEdgeRef(xs.map((x) => getPx(x, 0)));
    const bottomRef = pickEdgeRef(xs.map((x) => getPx(x, ph - 1)));
    const leftRef = pickEdgeRef(ys.map((y) => getPx(0, y)));
    const rightRef = pickEdgeRef(ys.map((y) => getPx(pw - 1, y)));
    let topPx = 0, bottomPx = 0, leftPx = 0, rightPx = 0;
    while (topPx < ph && isRowMargin(topPx, topRef)) topPx++;
    while (bottomPx < ph - topPx && isRowMargin(ph - 1 - bottomPx, bottomRef)) bottomPx++;
    while (leftPx < pw && isColMargin(leftPx, leftRef)) leftPx++;
    while (rightPx < pw - leftPx && isColMargin(pw - 1 - rightPx, rightRef)) rightPx++;
    if (topPx + bottomPx >= ph * .92 || leftPx + rightPx >= pw * .92) return null;
    const pad = 2;
    topPx = Math.max(0, topPx - pad);
    bottomPx = Math.max(0, bottomPx - pad);
    leftPx = Math.max(0, leftPx - pad);
    rightPx = Math.max(0, rightPx - pad);
    return { top: topPx / ph * 100, bottom: bottomPx / ph * 100, left: leftPx / pw * 100, right: rightPx / pw * 100 };
  }
  function autoFitCrop(isInitial = false) {
    const canvases = getVisibleCanvases();
    if (!canvases.length) {
      if (!isInitial) statusEl.textContent = "캔버스 없음";
      return false;
    }
    if (canvases.every((c) => isBlankCanvas(c))) {
      if (!isInitial) statusEl.textContent = "화면 로딩 중";
      return false;
    }
    let result = null;
    if (canvases.length === 1) result = detectMarginsOnSingleCanvas(canvases[0]);
    else {
      const union = getCanvasesUnionRect();
      if (!union || union.width <= 0 || union.height <= 0) return false;
      let minLeft = Infinity, maxRight = -Infinity, minTop = Infinity, maxBottom = -Infinity;
      let validCount = 0;
      for (const c of canvases) {
        const m = detectMarginsOnSingleCanvas(c);
        if (!m) continue;
        validCount++;
        const r = c.getBoundingClientRect();
        minLeft = Math.min(minLeft, r.left + r.width * m.left / 100);
        maxRight = Math.max(maxRight, r.right - r.width * m.right / 100);
        minTop = Math.min(minTop, r.top + r.height * m.top / 100);
        maxBottom = Math.max(maxBottom, r.bottom - r.height * m.bottom / 100);
      }
      if (validCount) result = {
        top: (minTop - union.top) / union.height * 100,
        bottom: (union.bottom - maxBottom) / union.height * 100,
        left: (minLeft - union.left) / union.width * 100,
        right: (union.right - maxRight) / union.width * 100,
      };
    }
    if (!result) {
      if (!isInitial) statusEl.textContent = "여백 감지 실패";
      return false;
    }
    Object.assign(CROP, DEFAULT_CROP);
    if (cropMode === "vertical") setSymmetricCrop("top", (result.top + result.bottom) / 2);
    else setSymmetricCrop("left", (result.left + result.right) / 2);
    saveCrop();
    syncInputsFromState();
    updateCropVisuals();
    statusEl.textContent = `여백 맞춤: ${CROP.top} / ${CROP.bottom} / ${CROP.left} / ${CROP.right}`;
    return true;
  }
  cropAutoFitBtn.onclick = () => {
    if (!isRunning) autoFitCrop(false);
  };
  function updateCropVisuals() {
    if (!showCutLines) return;
    const { top: topPct, bottom: bottomPct, left: leftPct, right: rightPct } = CROP;
    const mTop = $("bw-mask-top").style;
    mTop.left = "0"; mTop.right = "0"; mTop.top = "0"; mTop.height = `${topPct}%`;
    const mBot = $("bw-mask-bottom").style;
    mBot.left = "0"; mBot.right = "0"; mBot.bottom = "0"; mBot.height = `${bottomPct}%`;
    const mLeft = $("bw-mask-left").style;
    mLeft.left = "0"; mLeft.top = `${topPct}%`; mLeft.bottom = `${bottomPct}%`; mLeft.width = `${leftPct}%`;
    const mRight = $("bw-mask-right").style;
    mRight.right = "0"; mRight.top = `${topPct}%`; mRight.bottom = `${bottomPct}%`; mRight.width = `${rightPct}%`;
    const box = $("bw-crop-box").style;
    box.top = `${topPct}%`; box.bottom = `${bottomPct}%`; box.left = `${leftPct}%`; box.right = `${rightPct}%`;
    overlay.querySelector(".bw-edge-top").style.top = `${topPct}%`;
    overlay.querySelector(".bw-edge-bottom").style.top = `${100 - bottomPct}%`;
    overlay.querySelector(".bw-edge-left").style.left = `${leftPct}%`;
    overlay.querySelector(".bw-edge-right").style.left = `${100 - rightPct}%`;
    $("bw-pill-top").textContent = `${topPct}%`;
    $("bw-pill-bottom").textContent = `${bottomPct}%`;
    $("bw-pill-left").textContent = `${leftPct}%`;
    $("bw-pill-right").textContent = `${rightPct}%`;
    overlay.querySelector('[data-handle="tl"]').style.left = `${leftPct}%`;
    overlay.querySelector('[data-handle="tl"]').style.top = `${topPct}%`;
    overlay.querySelector('[data-handle="tr"]').style.left = `${100 - rightPct}%`;
    overlay.querySelector('[data-handle="tr"]').style.top = `${topPct}%`;
    overlay.querySelector('[data-handle="bl"]').style.left = `${leftPct}%`;
    overlay.querySelector('[data-handle="bl"]').style.top = `${100 - bottomPct}%`;
    overlay.querySelector('[data-handle="br"]').style.left = `${100 - rightPct}%`;
    overlay.querySelector('[data-handle="br"]').style.top = `${100 - bottomPct}%`;
  }
  let lastRectKey = "";
  let lastCanvasDimKey = "";
  let lastCounterKey = "";
  function syncOverlayLoop() {
    if (!isRunning) applyCropMode();
    const counter = getPageCounter();
    const counterKey = counter ? counter.raw : "";
    if (counterKey !== lastCounterKey) {
      lastCounterKey = counterKey;
      updateProgressUI();
    }
    if (!showCutLines && didAutoFitOnStart) {
      rafId = requestAnimationFrame(syncOverlayLoop);
      return;
    }
    const union = getCanvasesUnionRect();
    const canvases = getVisibleCanvases();
    if (!isRunning && !didAutoFitOnStart && CONFIG.AUTO_FIT_ON_START && Date.now() >= readyAt && union && union.width > 0) {
      if (autoFitCrop(true)) didAutoFitOnStart = true;
    }
    if (canvases.length) {
      const dimKey = `${canvases[0].width}x${canvases[0].height}`;
      if (dimKey !== lastCanvasDimKey) {
        lastCanvasDimKey = dimKey;
        updateCropInfoText();
      }
    }
    if (showCutLines) {
      if (union && union.width > 0 && union.height > 0) {
        const key = `${Math.round(union.left)},${Math.round(union.top)},${Math.round(union.width)},${Math.round(union.height)}`;
        if (key !== lastRectKey) {
          lastRectKey = key;
          overlay.style.display = "block";
          overlay.style.left = `${union.left}px`;
          overlay.style.top = `${union.top}px`;
          overlay.style.width = `${union.width}px`;
          overlay.style.height = `${union.height}px`;
          updateCropVisuals();
          updateCropInfoText();
        }
      } else if (lastRectKey !== "none") {
        lastRectKey = "none";
        overlay.style.display = "none";
        updateCropInfoText();
      }
    }
    rafId = requestAnimationFrame(syncOverlayLoop);
  }
  function setShowCutLines(on) {
    showCutLines = on;
    cropToggleBtn.classList.toggle("active", on);
    if (on) {
      lastRectKey = "";
      if (cropSaveTimer) { clearTimeout(cropSaveTimer); cropSaveTimer = null; }
    if (rafId) cancelAnimationFrame(rafId);
      syncOverlayLoop();
    } else overlay.style.display = "none";
  }
  cropToggleBtn.onclick = () => setShowCutLines(!showCutLines);
  let cropDrag = null;
  overlay.addEventListener("mousedown", (e) => {
    if (isRunning) return;
    const handle = e.target.closest("[data-handle]")?.dataset?.handle;
    if (!handle) return;
    const union = getCanvasesUnionRect();
    if (!union) return;
    const verticalHandle = ["top", "bottom", "tl", "tr", "bl", "br"].includes(handle);
    const horizontalHandle = ["left", "right", "tl", "tr", "bl", "br"].includes(handle);
    if (cropMode === "vertical" && !verticalHandle) return;
    if (cropMode === "horizontal" && !horizontalHandle) return;
    e.preventDefault();
    e.stopPropagation();
    cropDrag = { handle, union };
  });
  function onMouseMove(e) {
    if (panelDrag) {
      const maxX = Math.max(0, window.innerWidth - panel.offsetWidth);
      const maxY = Math.max(0, window.innerHeight - panel.offsetHeight);
      panel.style.left = `${Math.max(0, Math.min(maxX, e.clientX - panelDrag.offsetX))}px`;
      panel.style.top = `${Math.max(0, Math.min(maxY, e.clientY - panelDrag.offsetY))}px`;
      panel.style.right = "auto";
      return;
    }
    if (cropDrag) {
      const { handle, union } = cropDrag;
      if (cropMode === "vertical") {
        if (["top", "tl", "tr"].includes(handle)) setSymmetricCrop("top", ((e.clientY - union.top) / union.height) * 100);
        if (["bottom", "bl", "br"].includes(handle)) setSymmetricCrop("bottom", ((union.bottom - e.clientY) / union.height) * 100);
      } else {
        if (["left", "tl", "bl"].includes(handle)) setSymmetricCrop("left", ((e.clientX - union.left) / union.width) * 100);
        if (["right", "tr", "br"].includes(handle)) setSymmetricCrop("right", ((union.right - e.clientX) / union.width) * 100);
      }
      syncInputsFromState();
      updateCropVisuals();
    }
  }
  function onMouseUp() {
    if (cropDrag) { saveCrop(); cropDrag = null; }
    panelDrag = null;
  }
  function blockKeyInput(e) {
    if (!isRunning || !e.isTrusted) return;
    if (isRecButtonTarget(e.target)) return;
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
  }
  function blockWheelInput(e) {
    if (!isRunning || !e.isTrusted) return;
    if (e.cancelable) e.preventDefault();
    e.stopPropagation();
  }
  recOverlay.addEventListener("mousedown", (e) => {
    if (!e.isTrusted) return;
    if (isRecButtonTarget(e.target)) return;
    e.stopPropagation();
  });
  window.addEventListener("mousemove", onMouseMove);
  window.addEventListener("mouseup", onMouseUp);
  window.addEventListener("keydown", blockKeyInput, true);
  window.addEventListener("keyup", blockKeyInput, true);
  window.addEventListener("keypress", blockKeyInput, true);
  window.addEventListener("wheel", blockWheelInput, { passive: false, capture: true });
  window.addEventListener("touchmove", blockWheelInput, { passive: false, capture: true });
  window.addEventListener("resize", () => applyCropMode());
  applyCropMode(true);
  syncInputsFromState();
  updateProgressUI();
  setShowCutLines(true);
  if (CONFIG.LOAD_PREV_CROP && !CONFIG.AUTO_FIT_ON_START) loadCropFromServer();
  const sleep = (ms) => new Promise((resolve) => {
    sleepResolve = resolve;
    sleepTimer = setTimeout(() => {
      sleepTimer = null;
      if (sleepResolve === resolve) sleepResolve = null;
      resolve();
    }, ms);
  });
  function isEndOfBook() {
    const dialog = document.querySelector("#dialog div.dialogEndOfBook");
    return dialog && getComputedStyle(dialog).display === "block";
  }
  async function waitForNetworkIdle() {
    const start = Date.now();
    await sleep(CONFIG.MIN_WAIT_MS);
    while (isRunning && !forceCaptureRequested && !forceMoveRequested) {
      const now = Date.now();
      if (now - lastNetworkTime >= CONFIG.IDLE_MS) return true;
      if (now - start >= CONFIG.MAX_WAIT_MS) return true;
      await sleep(CONFIG.POLL_INTERVAL_MS);
    }
    return isRunning;
  }
  function extractSubCanvas(sourceCanvas, sx, sy, sw, sh) {
    const c = document.createElement("canvas");
    c.width = sw;
    c.height = sh;
    const ctx = c.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(sourceCanvas, sx, sy, sw, sh, 0, 0, sw, sh);
    return c;
  }
  function hasCrop() {
    return CROP.top > 0 || CROP.bottom > 0 || CROP.left > 0 || CROP.right > 0;
  }
  function hasVerticalNonWhiteRun(canvas, x, minRun = 20, whiteThreshold = 240) {
    const w = canvas.width;
    const h = canvas.height;
    if (w < 2 || h < minRun) return false;
    const sx = Math.max(0, Math.min(w - 1, Math.round(x)));
    const probe = document.createElement("canvas");
    probe.width = 1;
    probe.height = h;
    const ctx = probe.getContext("2d", { willReadFrequently: true });
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(canvas, sx, 0, 1, h, 0, 0, 1, h);
    let data;
    try {
      data = ctx.getImageData(0, 0, 1, h).data;
    } catch {
      return false;
    }
    let run = 0;
    for (let y = 0; y < h; y++) {
      const idx = y * 4;
      const r = data[idx], g = data[idx + 1], b = data[idx + 2], a = data[idx + 3];
      const isNonWhite = a >= 20 && (r < whiteThreshold || g < whiteThreshold || b < whiteThreshold);
      if (isNonWhite) {
        run++;
        if (run >= minRun) return true;
      } else {
        run = 0;
      }
    }
    return false;
  }
  function shouldUncropWideIllustration(rawCanvases) {
    if (!CONFIG.WIDE_ILLUST) return false;
    if (CROP.left <= 0 && CROP.right <= 0) return false;
    if (!rawCanvases.length) return false;
    const minRun = CONFIG.WIDE_ILLUST_MIN_RUN_PX || 20;
    const whiteThreshold = CONFIG.WIDE_ILLUST_WHITE_THRESHOLD || 240;
    if (rawCanvases.length === 1) {
      const single = rawCanvases[0];
      const w = single.width;
      if (CROP.left > 0) {
        const leftX = Math.max(0, Math.round(w * CROP.left / 100) - 1);
        if (hasVerticalNonWhiteRun(single, leftX, minRun, whiteThreshold)) return true;
      }
      if (CROP.right > 0) {
        const rightX = Math.min(w - 1, Math.round(w * (1 - CROP.right / 100)));
        if (hasVerticalNonWhiteRun(single, rightX, minRun, whiteThreshold)) return true;
      }
      return false;
    }
    const union = getCanvasesUnionRect();
    if (!union || union.width <= 0) return false;
    const keepLeft = union.left + union.width * CROP.left / 100;
    const keepRight = union.right - union.width * CROP.right / 100;
    for (const c of rawCanvases) {
      const r = c.getBoundingClientRect();
      if (r.width <= 0) continue;
      const scaleX = c.width / r.width;
      if (CROP.left > 0 && keepLeft > r.left && keepLeft < r.right) {
        const leftX = Math.max(0, Math.round((keepLeft - r.left) * scaleX) - 1);
        if (hasVerticalNonWhiteRun(c, leftX, minRun, whiteThreshold)) return true;
      }
      if (CROP.right > 0 && keepRight > r.left && keepRight < r.right) {
        const rightX = Math.min(c.width - 1, Math.round((keepRight - r.left) * scaleX));
        if (hasVerticalNonWhiteRun(c, rightX, minRun, whiteThreshold)) return true;
      }
    }
    return false;
  }
  function buildTargetCanvases(rawCanvases) {
    if (!rawCanvases.length) return [];
    if (!hasCrop()) return rawCanvases;
    const wideDetected = shouldUncropWideIllustration(rawCanvases);
    if (wideDetected) {
      setStatus(`가로 긴 삽화 감지 - 전체 폭 캡처 (${pageNum - 1}장)`);
    }
    const effLeft = wideDetected ? 0 : CROP.left;
    const effRight = wideDetected ? 0 : CROP.right;
    const effTop = CROP.top;
    const effBottom = CROP.bottom;
    if (effTop <= 0 && effBottom <= 0 && effLeft <= 0 && effRight <= 0) return rawCanvases;
    if (rawCanvases.length === 1) {
      const single = rawCanvases[0];
      const w = single.width, h = single.height;
      const x1 = Math.round(w * effLeft / 100);
      const x2 = Math.round(w * (1 - effRight / 100));
      const y1 = Math.round(h * effTop / 100);
      const y2 = Math.round(h * (1 - effBottom / 100));
      const sw = x2 - x1, sh = y2 - y1;
      if (sw < 5 || sh < 5) return [];
      return [extractSubCanvas(single, x1, y1, sw, sh)];
    }
    const union = getCanvasesUnionRect();
    if (!union) return rawCanvases;
    const keepLeft = union.left + union.width * effLeft / 100;
    const keepRight = union.right - union.width * effRight / 100;
    const keepTop = union.top + union.height * effTop / 100;
    const keepBottom = union.bottom - union.height * effBottom / 100;
    const out = [];
    for (const c of rawCanvases) {
      const r = c.getBoundingClientRect();
      const ix1 = Math.max(r.left, keepLeft);
      const ix2 = Math.min(r.right, keepRight);
      const iy1 = Math.max(r.top, keepTop);
      const iy2 = Math.min(r.bottom, keepBottom);
      if (ix2 - ix1 < 5 || iy2 - iy1 < 5) continue;
      const scaleX = c.width / r.width;
      const scaleY = c.height / r.height;
      const sx = Math.max(0, Math.round((ix1 - r.left) * scaleX));
      const sy = Math.max(0, Math.round((iy1 - r.top) * scaleY));
      const sw = Math.min(c.width - sx, Math.round((ix2 - ix1) * scaleX));
      const sh = Math.min(c.height - sy, Math.round((iy2 - iy1) * scaleY));
      if (sw >= 5 && sh >= 5) out.push(extractSubCanvas(c, sx, sy, sw, sh));
    }
    return out;
  }
  function getContainerViewportRect(scrollContainer) {
    if (scrollContainer === document.documentElement || scrollContainer === document.body || scrollContainer === document.scrollingElement) {
      return { left: 0, top: 0, right: window.innerWidth, bottom: window.innerHeight, width: window.innerWidth, height: window.innerHeight };
    }
    return scrollContainer.getBoundingClientRect();
  }
  function captureViewportSlice(canvases, vpRect, topCssOffset = 0) {
    const slices = [];
    for (const c of canvases) {
      const r = c.getBoundingClientRect();
      const ix1 = Math.max(r.left, vpRect.left);
      const ix2 = Math.min(r.right, vpRect.right);
      const iy1 = Math.max(r.top, vpRect.top + topCssOffset);
      const iy2 = Math.min(r.bottom, vpRect.bottom);
      if (ix2 - ix1 < 5 || iy2 - iy1 < 5) continue;
      const scaleX = c.width / r.width;
      const scaleY = c.height / r.height;
      const sx = Math.max(0, Math.round((ix1 - r.left) * scaleX));
      const sy = Math.max(0, Math.round((iy1 - r.top) * scaleY));
      const sw = Math.min(c.width - sx, Math.round((ix2 - ix1) * scaleX));
      const sh = Math.min(c.height - sy, Math.round((iy2 - iy1) * scaleY));
      if (sw >= 5 && sh >= 5) {
        slices.push(extractSubCanvas(c, sx, sy, sw, sh));
      }
    }
    return slices;
  }
  function stitchVerticalCanvases(parts) {
    if (!parts.length) return null;
    if (parts.length === 1) return parts[0];
    const maxW = Math.max(...parts.map((p) => p.width));
    const totalH = parts.reduce((sum, p) => sum + p.height, 0);
    const out = document.createElement("canvas");
    out.width = maxW;
    out.height = totalH;
    const ctx = out.getContext("2d");
    ctx.imageSmoothingEnabled = false;
    let y = 0;
    for (const part of parts) {
      const x = Math.round((maxW - part.width) / 2);
      ctx.drawImage(part, x, y);
      y += part.height;
    }
    return out;
  }
  async function captureScrollablePage(rawCanvases, forced) {
    const scrollContainer = findScrollableContainer(rawCanvases);
    if (!scrollContainer) {
      return rawCanvases;
    }
    const prevTop = scrollContainer.scrollTop;
    scrollContainer.scrollTop = 0;
    await sleep(250);
    await waitForNetworkIdle();
    const initialCanvases = getVisibleCanvases();
    const maxTop = Math.max(0, scrollContainer.scrollHeight - scrollContainer.clientHeight);
    if (maxTop <= 4) {
      return initialCanvases.length ? initialCanvases : rawCanvases;
    }
    const singleFullCanvas =
      initialCanvases.length === 1 &&
      initialCanvases[0].getBoundingClientRect().height >= scrollContainer.scrollHeight - 24;
    if (singleFullCanvas) {
      const step = Math.max(120, Math.floor(scrollContainer.clientHeight * 0.85));
      for (let pos = step; pos <= maxTop && isRunning; pos += step) {
        scrollContainer.scrollTop = Math.min(pos, maxTop);
        await sleep(200);
        await waitForNetworkIdle();
      }
      scrollContainer.scrollTop = maxTop;
      await sleep(200);
      await waitForNetworkIdle();
      const finalCanvases = getVisibleCanvases();
      scrollContainer.scrollTop = prevTop;
      return finalCanvases.length ? finalCanvases : initialCanvases;
    }
    const parts = [];
    const vpRect = getContainerViewportRect(scrollContainer);
    const step = Math.max(120, Math.floor(scrollContainer.clientHeight * 0.85));
    function getViewportSliceHash(targetVpRect) {
      if (isViewportLoading()) return null;
      const curCanvases = getVisibleCanvases();
      if (!curCanvases.length) return null;
      const hashes = [];
      for (const c of curCanvases) {
        const r = c.getBoundingClientRect();
        const ix1 = Math.max(r.left, targetVpRect.left);
        const ix2 = Math.min(r.right, targetVpRect.right);
        const iy1 = Math.max(r.top, targetVpRect.top);
        const iy2 = Math.min(r.bottom, targetVpRect.bottom);
        if (ix2 - ix1 < 5 || iy2 - iy1 < 5) continue;
        const scaleX = c.width / r.width;
        const scaleY = c.height / r.height;
        const sx = Math.max(0, Math.round((ix1 - r.left) * scaleX));
        const sy = Math.max(0, Math.round((iy1 - r.top) * scaleY));
        const sw = Math.min(c.width - sx, Math.round((ix2 - ix1) * scaleX));
        const sh = Math.min(c.height - sy, Math.round((iy2 - iy1) * scaleY));
        if (sw < 5 || sh < 5) continue;
        sigProbeCtx.clearRect(0, 0, 64, 64);
        sigProbeCtx.drawImage(c, sx, sy, sw, sh, 0, 0, 64, 64);
        const data = sigProbeCtx.getImageData(0, 0, 64, 64).data;
        let transparentCount = 0;
        let h = 2166136261 >>> 0;
        for (let y = 0; y < 64; y++) {
          for (let x = 0; x < 64; x++) {
            const i = (y * 64 + x) * 4;
            const r0 = data[i], g0 = data[i + 1], b0 = data[i + 2], a0 = data[i + 3];
            if (x >= 2 && x <= 61 && y >= 2 && y <= 61 && a0 < 250) {
              transparentCount++;
              if (transparentCount >= 4) return null;
            }
            h ^= r0; h = Math.imul(h, 16777619) >>> 0;
            h ^= g0; h = Math.imul(h, 16777619) >>> 0;
            h ^= b0; h = Math.imul(h, 16777619) >>> 0;
            h ^= a0; h = Math.imul(h, 16777619) >>> 0;
          }
        }
        hashes.push(`${sw}x${sh}:${h.toString(16)}`);
      }
      return hashes.length ? hashes.join("|") : null;
    }
    async function waitForScrollSliceReady(prevHash, requireDiff) {
      const start = Date.now();
      let candidate = null;
      let candidateSince = 0;
      let stableCount = 0;
      while (isRunning && !forceCaptureRequested && !forceMoveRequested && Date.now() - start < CONFIG.MOVE_WAIT_MS) {
        const curHash = getViewportSliceHash(vpRect);
        const now = Date.now();
        const diffOk = !requireDiff || prevHash === null || curHash !== prevHash;
        if (curHash && diffOk) {
          if (curHash === candidate) {
            stableCount++;
            if (stableCount >= CONFIG.IMAGE_STABLE_COUNT && now - candidateSince >= CONFIG.MIN_CANVAS_STABLE_MS) {
              return curHash;
            }
          } else {
            candidate = curHash;
            candidateSince = now;
            stableCount = 1;
          }
        } else {
          candidate = null;
          candidateSince = 0;
          stableCount = 0;
        }
        await sleep(CONFIG.POLL_INTERVAL_MS);
      }
      return getViewportSliceHash(vpRect);
    }
    let capturedBottomCss = 0;
    let prevSliceHash = null;
    let pos = 0;
    while (isRunning) {
      scrollContainer.scrollTop = pos;
      await sleep(CONFIG.AFTER_CLICK_MS);
      const curTop = scrollContainer.scrollTop;
      const curHash = await waitForScrollSliceReady(prevSliceHash, pos > 0);
      if (curHash) prevSliceHash = curHash;
      const curCanvases = getVisibleCanvases();
      if (curCanvases.length) {
        const overlapCss = Math.max(0, capturedBottomCss - curTop);
        const slices = captureViewportSlice(curCanvases, vpRect, overlapCss);
        for (const s of slices) {
          if (forced || !isBlankCanvas(s)) parts.push(s);
        }
        capturedBottomCss = Math.max(capturedBottomCss, curTop + vpRect.height);
      }
      if (curTop >= maxTop - 2) break;
      const nextPos = Math.min(maxTop, curTop + step);
      if (nextPos <= curTop) break;
      pos = nextPos;
    }
    scrollContainer.scrollTop = 0;
    const stitched = stitchVerticalCanvases(parts);
    return stitched ? [stitched] : initialCanvases;
  }
  function isBlankCanvas(canvas) {
    const probe = document.createElement("canvas");
    probe.width = 32;
    probe.height = 32;
    const ctx = probe.getContext("2d");
    ctx.drawImage(canvas, 0, 0, 32, 32);
    const data = ctx.getImageData(0, 0, 32, 32).data;
    const r0 = data[0], g0 = data[1], b0 = data[2], a0 = data[3];
    for (let i = 4; i < data.length; i += 4) {
      if (Math.abs(data[i] - r0) > 3 || Math.abs(data[i + 1] - g0) > 3 || Math.abs(data[i + 2] - b0) > 3 || Math.abs(data[i + 3] - a0) > 3) return false;
    }
    return true;
  }
  function canvasToBlob(canvas) {
    return new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
  }
  const sigProbeCanvas = document.createElement("canvas");
  sigProbeCanvas.width = 64;
  sigProbeCanvas.height = 64;
  const sigProbeCtx = sigProbeCanvas.getContext("2d", { willReadFrequently: true });
  function isViewportLoading() {
    const vp = document.querySelector(".currentScreen") || document.getElementById("renderer") || document;
    const loaders = vp.querySelectorAll(".loading");
    for (const el of loaders) {
      const cs = getComputedStyle(el);
      if (cs.visibility === "hidden" || cs.display === "none") continue;
      const rect = el.getBoundingClientRect();
      if (rect.width > 1 && rect.height > 1) return true;
    }
    return false;
  }
  function fastCanvasHash(canvas) {
    sigProbeCtx.clearRect(0, 0, 64, 64);
    sigProbeCtx.drawImage(canvas, 0, 0, 64, 64);
    const data = sigProbeCtx.getImageData(0, 0, 64, 64).data;
    const r0 = data[0], g0 = data[1], b0 = data[2], a0 = data[3];
    let blank = true;
    let transparentCount = 0;
    let h = 2166136261 >>> 0;
    for (let y = 0; y < 64; y++) {
      for (let x = 0; x < 64; x++) {
        const i = (y * 64 + x) * 4;
        const r = data[i], g = data[i + 1], b = data[i + 2], a = data[i + 3];
        if (x >= 2 && x <= 61 && y >= 2 && y <= 61 && a < 250) {
          transparentCount++;
          if (transparentCount >= 4) return null;
        }
        if (blank && (Math.abs(r - r0) > 3 || Math.abs(g - g0) > 3 || Math.abs(b - b0) > 3 || Math.abs(a - a0) > 3)) {
          blank = false;
        }
        h ^= r; h = Math.imul(h, 16777619) >>> 0;
        h ^= g; h = Math.imul(h, 16777619) >>> 0;
        h ^= b; h = Math.imul(h, 16777619) >>> 0;
        h ^= a; h = Math.imul(h, 16777619) >>> 0;
      }
    }
    return blank ? null : h.toString(16);
  }
  async function getCanvasSignature() {
    if (isViewportLoading()) return null;
    const canvases = getVisibleCanvases();
    if (!canvases.length) return null;
    const signatures = [];
    for (const canvas of canvases) {
      if (canvas.width < 10 || canvas.height < 10) return null;
      const hash = fastCanvasHash(canvas);
      if (!hash) return null;
      signatures.push(`${canvas.width}x${canvas.height}:${hash}`);
    }
    return signatures.join("|");
  }
  async function waitForCanvasStable(previousSignature, previousCounter, requireChange) {
    const start = Date.now();
    let candidate = null;
    let candidateSince = 0;
    let stableCount = 0;
    while (isRunning && !forceCaptureRequested && !forceMoveRequested && Date.now() - start < CONFIG.MOVE_WAIT_MS) {
      if (isEndOfBook()) return null;
      const currentCounter = getPageCounter();
      const counterChanged = !!(previousCounter && currentCounter && currentCounter.current !== previousCounter.current);
      const current = await getCanvasSignature();
      const now = Date.now();
      const changedEnough = !requireChange || (previousSignature === null) || counterChanged || (current !== previousSignature);
      const quietTarget = (current && candidate === current && counterChanged)
        ? Math.min(CONFIG.IDLE_MS, 250)
        : CONFIG.IDLE_MS;
      const netQuiet = (now - lastNetworkTime >= quietTarget) || (now - start >= CONFIG.MAX_WAIT_MS);
      if (current && changedEnough && netQuiet) {
        if (current === candidate) {
          stableCount++;
          if (stableCount >= CONFIG.IMAGE_STABLE_COUNT && now - candidateSince >= CONFIG.MIN_CANVAS_STABLE_MS) {
            return current;
          }
        } else {
          candidate = current;
          candidateSince = now;
          stableCount = 1;
        }
      } else {
        if (current && changedEnough) {
          if (current !== candidate) {
            candidate = current;
            candidateSince = now;
            stableCount = 1;
          }
        } else {
          candidate = null;
          candidateSince = 0;
          stableCount = 0;
        }
      }
      await sleep(CONFIG.POLL_INTERVAL_MS);
    }
    return null;
  }
  async function waitForPageAdvance(previousSignature, previousCounter) {
    return waitForCanvasStable(previousSignature, previousCounter, true);
  }
  async function blobToBase64(blob) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result.split(",")[1]);
      reader.onerror = reject;
      reader.readAsDataURL(blob);
    });
  }
  async function saveImageToLocal(filename, blob) {
    const res = await fetch(SAVE_URL, {
      method: "POST",
      headers: {
        "Content-Type": "image/png",
        "X-Title": encodeURIComponent(document.title || "untitled"),
        "X-Filename": encodeURIComponent(filename),
      },
      body: blob,
    });
    if (!res.ok) throw new Error(`저장 실패 (${res.status})`);
  }
  async function sha256(blob) {
    const buf = await blob.arrayBuffer();
    const hashBuf = await crypto.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(hashBuf)).map((b) => b.toString(16).padStart(2, "0")).join("");
  }
  function moveSliderToPage(targetPage, counter) {
    const sliderEl = document.getElementById("pageSliderBar");
    if (!sliderEl || !counter || !counter.total || counter.total <= 1) {
      return false;
    }
    const rect = sliderEl.getBoundingClientRect();
    if (!rect || rect.width < 10) return false;
    const total = Math.max(1, Number(counter.total));
    const clampedPage = Math.max(1, Math.min(total, Number(targetPage) || 1));
    const isRtl = CONFIG.READ_DIRECTION === "RTL";
    const ratio = isRtl
      ? Math.max(0, Math.min(1, 1 - (clampedPage - 1) / Math.max(1, total - 1)))
      : Math.max(0, Math.min(1, (clampedPage - 1) / Math.max(1, total - 1)));
    const jq = window.jQuery || window.$;
    if (jq && typeof jq === "function") {
      try {
        const $s = jq(sliderEl);
        if (typeof $s.slider === "function" && ($s.data("ui-slider") || $s.data("uiSlider"))) {
          const min = Number($s.slider("option", "min") || 0);
          const max = Number($s.slider("option", "max") || total);
          const targetVal = Math.round(min + (max - min) * ratio);
          $s.slider("value", targetVal);
          $s.trigger("slidestop", [{ value: targetVal, handle: sliderEl.querySelector(".ui-slider-handle") }]);
          return true;
        }
      } catch {}
    }
    const x = Math.round(rect.left + rect.width * ratio);
    const y = Math.round(rect.top + rect.height / 2);
    const prevPtr = recOverlay.style.pointerEvents;
    recOverlay.style.pointerEvents = "none";
    try {
      const opts = { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: 1 };
      sliderEl.dispatchEvent(new MouseEvent("mousedown", opts));
      document.dispatchEvent(new MouseEvent("mouseup", { ...opts, buttons: 0 }));
      return true;
    } catch {
      return false;
    } finally {
      recOverlay.style.pointerEvents = prevPtr;
    }
  }
  function moveSliderToNextPage(previousCounter) {
    if (!previousCounter || !previousCounter.total || previousCounter.current >= previousCounter.total) {
      return false;
    }
    return moveSliderToPage(previousCounter.current + 1, previousCounter);
  }
  async function jumpToTargetPage(targetPage) {
    const initialCounter = getPageCounter();
    if (!initialCounter || initialCounter.total <= 1) return false;
    const goal = Math.max(1, Math.min(initialCounter.total, Number(targetPage) || 1));
    if (initialCounter.current === goal) return true;
    for (let attempt = 0; attempt < 3 && isRunning && !forceCaptureRequested && !forceMoveRequested; attempt++) {
      const beforeCounter = getPageCounter();
      if (!beforeCounter) return false;
      if (beforeCounter.current === goal || (attempt > 0 && Math.abs(beforeCounter.current - goal) <= 1)) {
        return true;
      }
      setStatus(`${goal}페이지로 이동 중`);
      const beforeSig = await getCanvasSignature();
      lastNetworkTime = Date.now();
      const moved = moveSliderToPage(goal, beforeCounter);
      if (!moved) return false;
      await sleep(CONFIG.AFTER_CLICK_MS + 120);
      await waitForCanvasStable(beforeSig, beforeCounter, true);
      const afterCounter = getPageCounter();
      if (!afterCounter || afterCounter.current === goal || Math.abs(afterCounter.current - goal) <= 1) {
        return true;
      }
      if (afterCounter.current === beforeCounter.current) {
        break;
      }
    }
    return true;
  }
  async function advancePage(previousCounter) {
    clickLeftCenter();
  }
  function clickLeftCenter() {
    const x = 20;
    const y = Math.round(window.innerHeight / 2);
    const prevPtr = recOverlay.style.pointerEvents;
    recOverlay.style.pointerEvents = "none";
    try {
      const target = document.elementFromPoint(x, y) || document.body;
      const opts = { bubbles: true, cancelable: true, view: window, clientX: x, clientY: y, button: 0, buttons: 1 };
      target.dispatchEvent(new PointerEvent("pointerdown", opts));
      target.dispatchEvent(new MouseEvent("mousedown", opts));
      target.dispatchEvent(new PointerEvent("pointerup", { ...opts, buttons: 0 }));
      target.dispatchEvent(new MouseEvent("mouseup", { ...opts, buttons: 0 }));
      target.dispatchEvent(new MouseEvent("click", { ...opts, buttons: 0 }));
    } finally { recOverlay.style.pointerEvents = prevPtr; }
  }
  function setStatus(msg) {
    statusEl.textContent = msg;
    recStatusEl.textContent = msg;
    updateProgressUI();
  }
  forceCaptureBtn.onclick = () => {
    if (!isRunning) return;
    forceCaptureRequested = true;
    wakeWaiter();
  };
  forceMoveBtn.onclick = () => {
    if (!isRunning) return;
    forceMoveRequested = true;
    wakeWaiter();
  };
  stopBtn.onclick = () => {
    isRunning = false;
    wakeWaiter();
    window.__bwDlCleanup();
  };
  startBtn.onclick = async () => {
    if (isRunning) return;
    isRunning = true;
    forceCaptureRequested = false;
    forceMoveRequested = false;
    startBtn.disabled = true;
    panel.style.display = "none";
    overlay.classList.add("locked");
    recOverlay.style.display = "flex";
    let startPage = 1;
    let shouldResume = false;
    if (CONFIG.RESUME_PAGE) {
      if (CONFIG.RESUME_AUTO) {
        setStatus("이전 저장 페이지 확인 중");
        try {
          const url = `${LAST_PAGE_URL}?title=${encodeURIComponent(document.title || "untitled")}`;
          const res = await fetch(url, { method: "GET", cache: "no-store" });
          if (res.ok) {
            const info = await res.json();
            const nextPage = Math.max(1, parseInt(info && info.next_page, 10) || 1);
            startPage = nextPage;
            shouldResume = nextPage > 1;
          }
        } catch {}
      } else if (CONFIG.START_PAGE > 1) {
        startPage = CONFIG.START_PAGE;
        shouldResume = true;
      }
    }
    pageNum = shouldResume ? startPage : 1;
    let screenIndex = 1;
    let previousSignature = null;
    let previousCounter = null;
    let lastSavedSig = null;
    let emptyWaitStart = null;
    const pendingUploads = new Set();
    let uploadError = null;
    async function enqueueUpload(filename, blob) {
      if (uploadError) throw uploadError;
      if (pendingUploads.size >= CONFIG.MAX_INFLIGHT_UPLOADS) {
        await Promise.race(pendingUploads);
        if (uploadError) throw uploadError;
      }
      const task = saveImageToLocal(filename, blob)
        .catch((err) => { uploadError = err; })
        .finally(() => { pendingUploads.delete(task); });
      pendingUploads.add(task);
    }
    try {
      if (shouldResume && CONFIG.RESUME_AUTO) {
        if (!CONFIG.RESUME_JUMP_TO_PAGE) {
          setStatus("다음 페이지로 이동 중");
          const beforeCounter = getPageCounter();
          const beforeSig = await getCanvasSignature();
          lastNetworkTime = Date.now();
          await advancePage(beforeCounter);
          await sleep(CONFIG.AFTER_CLICK_MS);
          await waitForPageAdvance(beforeSig, beforeCounter);
          if (!isRunning || isEndOfBook()) {
            window.__bwDlCleanup();
            return;
          }
        }
      } else if (shouldResume && CONFIG.RESUME_JUMP_TO_PAGE) {
        await jumpToTargetPage(startPage);
        if (!isRunning) {
          window.__bwDlCleanup();
          return;
        }
      }
      while (isRunning) {
        if (forceMoveRequested) {
          forceMoveRequested = false;
          emptyWaitStart = null;
          setStatus(`강제 이동 중 (${pageNum - 1}장)`);
          previousCounter = getPageCounter();
          lastNetworkTime = Date.now();
          clickLeftCenter();
          await sleep(CONFIG.AFTER_CLICK_MS);
          screenIndex++;
          continue;
        }
        setStatus(`${screenIndex}화면 / ${pageNum - 1}장`);
        if (!forceCaptureRequested) {
          if (!isRunning || isEndOfBook()) break;
          if (forceMoveRequested) continue;
        }
        let currentSignature = await getCanvasSignature();
        if (!forceCaptureRequested && !currentSignature) {
          if (emptyWaitStart === null) emptyWaitStart = Date.now();
          if (Date.now() - emptyWaitStart >= CONFIG.MOVE_WAIT_MS) {
            setStatus(`로딩 지연 - 자동 강제 이동 (${pageNum - 1}장)`);
            forceMoveRequested = true;
            continue;
          }
          await sleep(CONFIG.POLL_INTERVAL_MS);
          continue;
        }
        emptyWaitStart = null;
        const currentCounter = getPageCounter();
        const sameCounter = !!(previousCounter && currentCounter && previousCounter.current === currentCounter.current);
        if (!forceCaptureRequested && previousSignature !== null && (currentSignature === previousSignature || sameCounter)) {
          setStatus(`화면 로딩 대기 중 (${pageNum - 1}장)`);
          currentSignature = await waitForPageAdvance(previousSignature, previousCounter);
          if (!isRunning || isEndOfBook()) break;
          if (forceMoveRequested) continue;
          if (!forceCaptureRequested && !currentSignature) {
            if (previousCounter && previousCounter.current >= previousCounter.total) {
              break;
            }
            setStatus(`움직임 없음 - 자동 강제 이동 (${pageNum - 1}장)`);
            forceMoveRequested = true;
            continue;
          }
        } else if (!forceCaptureRequested) {
          setStatus(`캔버스 로딩 완료 대기 중 (${pageNum - 1}장)`);
          const stableSig = await waitForCanvasStable(previousSignature, previousCounter, false);
          if (!isRunning || isEndOfBook()) break;
          if (forceMoveRequested) continue;
          if (!stableSig) {
            await sleep(CONFIG.POLL_INTERVAL_MS);
            continue;
          }
          currentSignature = stableSig;
        }
        const forced = forceCaptureRequested;
        forceCaptureRequested = false;
        const rawCanvases = getVisibleCanvases();
        let targetCanvases;
        if (isScrollablePage(rawCanvases)) {
          setStatus(`긴 페이지 전체 스캔 중 (${pageNum - 1}장)`);
          targetCanvases = await captureScrollablePage(rawCanvases, forced);
        } else {
          targetCanvases = buildTargetCanvases(rawCanvases);
        }
        let savedAny = false;
        for (const canvas of targetCanvases) {
          if (!isRunning) break;
          if (!forced && isViewportLoading()) continue;
          if (!forced && isBlankCanvas(canvas)) continue;
          const imgHash = fastCanvasHash(canvas);
          if (!forced && !imgHash) continue;
          const fullSig = imgHash ? `${canvas.width}x${canvas.height}:${imgHash}` : null;
          if (!forced && fullSig && fullSig === lastSavedSig) {
            setStatus(`중복 이미지 건너뜀 (${pageNum - 1}장)`);
            continue;
          }
          const blob = await canvasToBlob(canvas);
          if (!blob || (!forced && blob.size < 2000)) continue;
          await enqueueUpload(`p${pageNum}.png`, blob);
          if (fullSig) lastSavedSig = fullSig;
          savedAny = true;
          pageNum++;
        }
        if (!forced && !savedAny) {
          setStatus(`새 이미지 로딩 대기 중 (${pageNum - 1}장)`);
          await sleep(CONFIG.POLL_INTERVAL_MS);
          continue;
        }
        previousSignature = currentSignature || await getCanvasSignature();
        previousCounter = getPageCounter();
        screenIndex++;
        if (previousCounter && previousCounter.current >= previousCounter.total) {
          setStatus(`마지막 페이지 저장 완료 (${pageNum - 1}장)`);
          lastNetworkTime = Date.now();
          clickLeftCenter();
          await sleep(CONFIG.AFTER_CLICK_MS + 400);
          if (isEndOfBook()) break;
          const afterCounter = getPageCounter();
          if (afterCounter && afterCounter.current >= afterCounter.total) break;
        } else {
          setStatus(`이동 중 (${pageNum - 1}장)`);
          lastNetworkTime = Date.now();
          await advancePage(previousCounter);
          await sleep(CONFIG.AFTER_CLICK_MS);
        }
      }
      if (pendingUploads.size > 0) {
        setStatus(`남은 저장 완료 대기 중 (${pendingUploads.size}건)`);
        await Promise.all(pendingUploads);
      }
      if (uploadError) throw uploadError;
      window.__bwDlCleanup();
    } catch (err) {
      isRunning = false;
      startBtn.disabled = false;
      panel.style.display = "block";
      overlay.classList.remove("locked");
      recOverlay.style.display = "none";
      setStatus(`오류: ${err.message}`);
    }
  };
  window.__bwDlCleanup = () => {
    isRunning = false;
    wakeWaiter();
    if (rafId) cancelAnimationFrame(rafId);
    observer.disconnect();
    window.removeEventListener("mousemove", onMouseMove);
    window.removeEventListener("mouseup", onMouseUp);
    window.removeEventListener("keydown", blockKeyInput, true);
    window.removeEventListener("keyup", blockKeyInput, true);
    window.removeEventListener("keypress", blockKeyInput, true);
    window.removeEventListener("wheel", blockWheelInput, { passive: false, capture: true });
    window.removeEventListener("touchmove", blockWheelInput, { passive: false, capture: true });
    restoreDprOverride();
    panel.remove();
    overlay.remove();
    recOverlay.remove();
    styleEl.remove();
    delete window.__bwDlCleanup;
  };
})();