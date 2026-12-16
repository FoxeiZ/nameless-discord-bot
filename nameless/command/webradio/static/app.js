const THEMES = {
  sky: { color: "#38bdf8", fg: "#09090b" },
  emerald: { color: "#10b981", fg: "#09090b" },
  violet: { color: "#8b5cf6", fg: "#ffffff" },
  amber: { color: "#f59e0b", fg: "#09090b" },
  coral: { color: "#f43f5e", fg: "#ffffff" },
  monochrome: { color: "#e4e4e7", fg: "#09090b" },
};

const STORAGE_KEY = "lavaradio_visualizer_v2";

const body = document.body;
const guildId = body.dataset.guildId || "";
const authMode = body.dataset.authMode || "token";
const params = new URLSearchParams(window.location.search);
const token = params.get("token") || "";
const encodedToken = encodeURIComponent(token);

const baseStreamPath = body.dataset.streamPath || `/r/${guildId}/stream`;
const baseEventsPath = body.dataset.eventsPath || `/r/${guildId}/events`;
const baseNpPath = body.dataset.npPath || `/r/${guildId}/np`;
const tokenQuery = authMode !== "public" && encodedToken ? `?token=${encodedToken}` : "";

const streamPath = `${baseStreamPath}${tokenQuery}`;
const eventsPath = `${baseEventsPath}${tokenQuery}`;
const npPath = `${baseNpPath}${tokenQuery}`;

const audioEl = document.getElementById("audio-stream-player");
const listenBtn = document.getElementById("listen-btn");
const copyStreamBtn = document.getElementById("copy-stream-btn");
const copyStreamLabel = document.getElementById("copy-stream-label");
const muteBtn = document.getElementById("mute-btn");
const iconVolumeOn = document.getElementById("icon-volume-on");
const iconVolumeMuted = document.getElementById("icon-volume-muted");
const volumeSlider = document.getElementById("volume-slider");
const sseIndicator = document.getElementById("sse-indicator");
const sseStatusText = document.getElementById("sse-status-text");
const guildNameLabel = document.getElementById("guild-name-label");
const listenerBadge = document.getElementById("listener-badge");
const sbBadge = document.getElementById("sb-badge");
const sbCountEl = document.getElementById("sb-count");
const playbackBadge = document.getElementById("playback-badge");
const trackArtwork = document.getElementById("track-artwork");
const artworkFallback = document.getElementById("artwork-fallback");
const trackSource = document.getElementById("track-source");
const trackTitle = document.getElementById("track-title");
const trackAuthor = document.getElementById("track-author");
const trackChapter = document.getElementById("track-chapter");
const progressFill = document.getElementById("progress-fill");
const progressCurrent = document.getElementById("progress-current");
const progressTotal = document.getElementById("progress-total");
const visualizerBand = document.getElementById("visualizer-band");
const idleOverlay = document.getElementById("waveform-idle-message");
const waveformIdleText = document.getElementById("waveform-idle-text");
const toggleWaveformBtn = document.getElementById("toggle-waveform-btn");
const toggleSettingsBtn = document.getElementById("toggle-settings-btn");
const closeSettingsBtn = document.getElementById("close-settings-btn");
const settingsPanel = document.getElementById("settings-panel");
const modeBtnGroup = document.getElementById("mode-btn-group");
const themeSwatchGroup = document.getElementById("theme-swatch-group");
const densitySlider = document.getElementById("density-slider");
const densityVal = document.getElementById("density-val");
const gainSlider = document.getElementById("gain-slider");
const gainVal = document.getElementById("gain-val");
const queueCountEl = document.getElementById("queue-count");
const autoqueueCountEl = document.getElementById("autoqueue-count");
const queueListEl = document.getElementById("queue-list");
const queueEmptyEl = document.getElementById("queue-empty");
const tabQueueBtn = document.getElementById("tab-queue-btn");
const tabAutoqueueBtn = document.getElementById("tab-autoqueue-btn");
const toastContainer = document.getElementById("toast-container");
const canvas = document.getElementById("spectrum-canvas");
const canvasCtx = canvas ? canvas.getContext("2d") : null;

let activeTab = "queue";
let isListening = false;
let latestState = null;
let positionBaseMs = 0;
let positionAnchorAt = performance.now();
let showWaveform = true;
let audioCtx = null;
let analyser = null;
let sourceNode = null;
let vizFrame = null;

const visualizerSettings = {
  mode: "bars",
  theme: "sky",
  barCount: 48,
  multiplier: 1.0,
};

function loadSettings() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return;
    const parsed = JSON.parse(raw);
    if (parsed.mode && ["bars", "waveform", "symmetric", "round_bars"].includes(parsed.mode)) {
      visualizerSettings.mode = parsed.mode;
    }
    if (parsed.theme && THEMES[parsed.theme]) {
      visualizerSettings.theme = parsed.theme;
    }
    if (typeof parsed.barCount === "number") {
      visualizerSettings.barCount = Math.min(128, Math.max(16, parsed.barCount));
    }
    if (typeof parsed.multiplier === "number") {
      visualizerSettings.multiplier = Math.min(2.5, Math.max(0.4, parsed.multiplier));
    }
  } catch {
    // ignore invalid localStorage data
  }
}

function saveSettings() {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(visualizerSettings));
  } catch {
    // ignore storage quota errors
  }
}

function formatTimeMs(ms) {
  if (!ms || ms <= 0) return "00:00";
  const sec = Math.floor(ms / 1000);
  const hours = Math.floor(sec / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  const rem = sec % 60;
  const mm = String(mins).padStart(2, "0");
  const ss = String(rem).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

function formatSourceName(raw) {
  if (!raw || raw === "unknown") return "";
  const map = {
    youtube: "YouTube",
    youtubemusic: "YouTube Music",
    soundcloud: "SoundCloud",
    spotify: "Spotify",
    twitch: "Twitch",
    bandcamp: "Bandcamp",
    http: "Direct stream",
  };
  return map[raw.toLowerCase()] || raw;
}

function showToast(message) {
  if (!toastContainer) return;
  const el = document.createElement("div");
  el.className = "toast-item toast-item--success";
  el.textContent = message;
  toastContainer.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 2400);
}

function syncAccentTheme() {
  const theme = THEMES[visualizerSettings.theme] || THEMES.sky;
  document.documentElement.style.setProperty("--accent-primary", theme.color);
  document.documentElement.style.setProperty("--accent-fg", theme.fg);
  if (themeSwatchGroup) {
    for (const btn of themeSwatchGroup.querySelectorAll("[data-theme]")) {
      btn.classList.toggle("settings-swatch--active", btn.dataset.theme === visualizerSettings.theme);
    }
  }
  if (modeBtnGroup) {
    for (const btn of modeBtnGroup.querySelectorAll("[data-mode]")) {
      btn.classList.toggle("settings-btn--active", btn.dataset.mode === visualizerSettings.mode);
    }
  }
  if (densitySlider && densityVal) {
    densitySlider.value = String(visualizerSettings.barCount);
    densityVal.textContent = String(visualizerSettings.barCount);
  }
  if (gainSlider && gainVal) {
    gainSlider.value = String(visualizerSettings.multiplier.toFixed(1));
    gainVal.textContent = `${visualizerSettings.multiplier.toFixed(1)}x`;
  }
}

function updateVolumeIcons() {
  if (!audioEl || !iconVolumeOn || !iconVolumeMuted || !muteBtn) return;
  const muted = audioEl.muted || audioEl.volume === 0;
  iconVolumeOn.hidden = muted;
  iconVolumeMuted.hidden = !muted;
  muteBtn.setAttribute("aria-label", muted ? "Unmute" : "Mute");
}

function setSseStatus(status) {
  if (!sseIndicator || !sseStatusText) return;
  sseIndicator.classList.remove(
    "live-indicator--connected",
    "live-indicator--connecting",
    "live-indicator--disconnected",
  );
  sseIndicator.classList.add(`live-indicator--${status}`);
  sseStatusText.textContent = status.charAt(0).toUpperCase() + status.slice(1);
}

function updateArtwork(url, title) {
  if (!trackArtwork || !artworkFallback) return;
  if (!url) {
    trackArtwork.hidden = true;
    trackArtwork.removeAttribute("src");
    trackArtwork.alt = "";
    artworkFallback.hidden = false;
    return;
  }
  if (trackArtwork.getAttribute("src") !== url) {
    trackArtwork.src = url;
  }
  trackArtwork.alt = title ? `${title} cover art` : "Track cover art";
  trackArtwork.hidden = false;
  artworkFallback.hidden = true;
}

if (trackArtwork && artworkFallback) {
  trackArtwork.addEventListener("error", () => {
    trackArtwork.hidden = true;
    artworkFallback.hidden = false;
  });
}

function updateProgressUi() {
  if (!progressFill || !progressCurrent || !progressTotal) return;
  const np = latestState && latestState.now_playing ? latestState.now_playing : null;
  if (!np) {
    progressFill.style.width = "0%";
    progressCurrent.textContent = "00:00";
    progressTotal.textContent = "00:00";
    return;
  }

  let currentMs = positionBaseMs;
  if (!latestState.paused) {
    currentMs += Math.max(0, performance.now() - positionAnchorAt);
  }
  const totalMs = Number(np.length_ms || 0);
  if (np.is_stream || totalMs <= 0) {
    progressFill.style.width = "100%";
    progressCurrent.textContent = formatTimeMs(currentMs);
    progressTotal.textContent = "Live";
    return;
  }

  const clamped = Math.min(totalMs, Math.max(0, currentMs));
  const pct = Math.min(100, Math.max(0, (clamped / totalMs) * 100));
  progressFill.style.width = `${pct.toFixed(2)}%`;
  progressCurrent.textContent = formatTimeMs(clamped);
  progressTotal.textContent = formatTimeMs(totalMs);
}

function renderQueue() {
  if (!latestState || !queueListEl || !queueEmptyEl) return;
  const items = activeTab === "autoqueue" ? latestState.auto_queue || [] : latestState.queue || [];
  queueListEl.textContent = "";
  queueEmptyEl.hidden = items.length > 0;
  queueEmptyEl.textContent = activeTab === "autoqueue" ? "Autoplay queue is empty" : "Queue is empty";

  items.forEach((item, index) => {
    const tr = document.createElement("tr");
    tr.className = "tracklist-row";

    const tdNum = document.createElement("td");
    tdNum.className = "tracklist-td tracklist-td--num";
    tdNum.textContent = String(index + 1).padStart(2, "0");

    const tdTitle = document.createElement("td");
    tdTitle.className = "tracklist-td";
    const link = document.createElement("a");
    link.className = "tracklist-link-title";
    link.textContent = item.title || "Untitled track";
    link.href = item.uri || "#";
    if (item.uri) {
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    tdTitle.appendChild(link);

    const tdArtist = document.createElement("td");
    tdArtist.className = "tracklist-td";
    const artistSpan = document.createElement("span");
    artistSpan.className = "tracklist-artist-text";
    artistSpan.textContent = item.author || "Unknown artist";
    tdArtist.appendChild(artistSpan);

    const tdDuration = document.createElement("td");
    tdDuration.className = "tracklist-td tracklist-td--duration";
    tdDuration.textContent = item.is_stream ? "Live" : item.length_ms > 0 ? formatTimeMs(item.length_ms) : "--:--";

    tr.append(tdNum, tdTitle, tdArtist, tdDuration);
    queueListEl.appendChild(tr);
  });
}

function applyState(state) {
  latestState = state;
  positionBaseMs = Math.max(0, Number(state.position_ms || 0));
  positionAnchorAt = performance.now();

  if (guildNameLabel && state.guild_name) {
    guildNameLabel.textContent = state.guild_name;
  }
  const count = Number(state.listener_count || 0);
  if (listenerBadge) {
    listenerBadge.textContent = `${count} listening`;
  }
  if (sbBadge && sbCountEl) {
    const skips = Number(state.sponsorblock_skips || 0);
    sbBadge.hidden = skips <= 0;
    sbCountEl.textContent = String(skips);
  }
  const isStandby = Boolean(state.now_playing && state.paused && count === 0);
  if (playbackBadge) {
    playbackBadge.classList.remove("status-pill--live", "status-pill--standby");
    if (!state.now_playing) {
      playbackBadge.textContent = "Idle";
    } else if (isStandby) {
      playbackBadge.textContent = "Standby";
      playbackBadge.classList.add("status-pill--standby");
    } else if (state.paused) {
      playbackBadge.textContent = "Paused";
    } else {
      playbackBadge.textContent = "Live";
      playbackBadge.classList.add("status-pill--live");
    }
  }
  if (waveformIdleText) {
    waveformIdleText.textContent = isStandby ? "Standby \u00b7 Press Play to wake" : "Click Play to listen live";
  }

  const np = state.now_playing;
  const guildLabel = state.guild_name || "LavaRadio";
  document.title = np ? `${np.title} - ${guildLabel}` : `${guildLabel} - LavaRadio`;

  updateArtwork(np ? np.artwork_url : null, np ? np.title : "");

  if (trackSource) {
    const srcLabel = np ? formatSourceName(np.source_name) : "";
    trackSource.hidden = !srcLabel;
    trackSource.textContent = srcLabel;
  }
  if (trackTitle) {
    trackTitle.textContent = np ? np.title : "Waiting for stream...";
    trackTitle.href = np && np.uri ? np.uri : "#";
  }
  if (trackAuthor) {
    trackAuthor.textContent = np ? np.author : "Discord Voice Channel";
  }
  if (trackChapter) {
    if (np && np.chapter_title) {
      trackChapter.hidden = false;
      trackChapter.textContent = np.chapter_title;
    } else {
      trackChapter.hidden = true;
    }
  }

  if (queueCountEl) {
    queueCountEl.textContent = String((state.queue || []).length);
  }
  if (autoqueueCountEl) {
    autoqueueCountEl.textContent = String((state.auto_queue || []).length);
  }

  updateProgressUi();
  renderQueue();
}

function resizeCanvas() {
  if (!canvas || !canvasCtx) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0) return;
  canvas.width = Math.floor(rect.width * dpr);
  canvas.height = Math.floor(rect.height * dpr);
  canvasCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function drawBars(width, height, freqData, accent) {
  const bars = visualizerSettings.barCount;
  const step = Math.max(1, Math.floor(freqData.length / bars));
  const gap = 3;
  const barWidth = Math.max(2, (width - gap * (bars - 1)) / bars);
  canvasCtx.fillStyle = accent;

  for (let i = 0; i < bars; i += 1) {
    const raw = (freqData[i * step] || 0) / 255;
    const scaled = Math.min(1, raw * visualizerSettings.multiplier);
    const barH = Math.max(2, scaled * (height - 16));
    const x = i * (barWidth + gap);
    if (visualizerSettings.mode === "symmetric") {
      const mid = height / 2;
      canvasCtx.fillRect(x, mid - barH / 2, barWidth, barH);
    } else if (visualizerSettings.mode === "round_bars") {
      const y = height - barH;
      const radius = Math.min(barWidth / 2, barH / 2, 4);
      canvasCtx.beginPath();
      canvasCtx.roundRect(x, y, barWidth, barH, radius);
      canvasCtx.fill();
    } else {
      canvasCtx.fillRect(x, height - barH, barWidth, barH);
    }
  }
}

function drawWaveform(width, height, timeData, accent) {
  canvasCtx.strokeStyle = accent;
  canvasCtx.lineWidth = 2;
  canvasCtx.beginPath();
  const sliceWidth = width / timeData.length;
  for (let i = 0; i < timeData.length; i += 1) {
    const normalized = (timeData[i] - 128) / 128;
    const y = height / 2 + normalized * visualizerSettings.multiplier * (height * 0.42);
    const x = i * sliceWidth;
    if (i === 0) {
      canvasCtx.moveTo(x, y);
    } else {
      canvasCtx.lineTo(x, y);
    }
  }
  canvasCtx.stroke();
}

function startVisualizer() {
  if (!canvas || !canvasCtx || !audioEl) return;
  resizeCanvas();

  if (!audioCtx && typeof AudioContext !== "undefined") {
    audioCtx = new AudioContext();
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.8;
    sourceNode = audioCtx.createMediaElementSource(audioEl);
    sourceNode.connect(analyser);
    analyser.connect(audioCtx.destination);
  }
  if (audioCtx && audioCtx.state === "suspended") {
    audioCtx.resume().catch(() => {});
  }
  if (!analyser || vizFrame !== null) return;

  const freqData = new Uint8Array(analyser.frequencyBinCount);
  const timeData = new Uint8Array(analyser.fftSize);

  const draw = () => {
    if (!isListening) {
      vizFrame = null;
      canvasCtx.clearRect(0, 0, canvas.width, canvas.height);
      return;
    }
    const rect = canvas.getBoundingClientRect();
    const width = rect.width || canvas.width;
    const height = rect.height || canvas.height;
    const theme = THEMES[visualizerSettings.theme] || THEMES.sky;

    canvasCtx.clearRect(0, 0, width, height);
    if (showWaveform) {
      if (visualizerSettings.mode === "waveform") {
        analyser.getByteTimeDomainData(timeData);
        drawWaveform(width, height, timeData, theme.color);
      } else {
        analyser.getByteFrequencyData(freqData);
        drawBars(width, height, freqData, theme.color);
      }
    }
    vizFrame = requestAnimationFrame(draw);
  };
  vizFrame = requestAnimationFrame(draw);
}

function stopListening() {
  isListening = false;
  if (idleOverlay) {
    idleOverlay.hidden = false;
  }
  if (audioEl) {
    audioEl.pause();
    audioEl.removeAttribute("src");
    audioEl.load();
  }
  if (listenBtn) {
    listenBtn.textContent = "Play";
    listenBtn.setAttribute("aria-label", "Play stream");
  }
}

async function toggleListen() {
  if (!audioEl || !listenBtn) return;
  if (!isListening) {
    isListening = true;
    if (idleOverlay) {
      idleOverlay.hidden = true;
    }
    const cacheSep = streamPath.includes("?") ? "&" : "?";
    audioEl.src = `${streamPath}${cacheSep}t=${Date.now()}`;
    listenBtn.textContent = "Stop";
    listenBtn.setAttribute("aria-label", "Stop stream");
    try {
      await audioEl.play();
      startVisualizer();
    } catch {
      stopListening();
    }
  } else {
    stopListening();
  }
}

if (audioEl) {
  audioEl.addEventListener("ended", stopListening);
  audioEl.addEventListener("error", stopListening);
}

if (audioEl && volumeSlider) {
  audioEl.volume = Number(volumeSlider.value);
  updateVolumeIcons();
  volumeSlider.addEventListener("input", () => {
    audioEl.volume = Number(volumeSlider.value);
    if (audioEl.volume > 0 && audioEl.muted) {
      audioEl.muted = false;
    }
    updateVolumeIcons();
  });
}

if (muteBtn && audioEl) {
  muteBtn.addEventListener("click", () => {
    audioEl.muted = !audioEl.muted;
    updateVolumeIcons();
  });
}

if (listenBtn) {
  listenBtn.addEventListener("click", toggleListen);
}

if (copyStreamBtn) {
  copyStreamBtn.addEventListener("click", async () => {
    const fullUrl = `${window.location.origin}${streamPath}`;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(fullUrl);
      if (copyStreamLabel) copyStreamLabel.textContent = "Copied";
      showToast("Copied stream URL");
      setTimeout(() => {
        if (copyStreamLabel) copyStreamLabel.textContent = "Copy stream URL";
      }, 1500);
    }
  });
}

if (toggleWaveformBtn && visualizerBand) {
  toggleWaveformBtn.addEventListener("click", () => {
    showWaveform = !showWaveform;
    visualizerBand.classList.toggle("visualizer-band--collapsed", !showWaveform);
    toggleWaveformBtn.classList.toggle("ctrl-btn--active", showWaveform);
    toggleWaveformBtn.setAttribute("aria-pressed", String(showWaveform));
    if (showWaveform) {
      resizeCanvas();
    }
  });
}

function setSettingsOpen(open) {
  if (!settingsPanel || !toggleSettingsBtn) return;
  settingsPanel.hidden = !open;
  toggleSettingsBtn.classList.toggle("ctrl-btn--active", open);
  toggleSettingsBtn.setAttribute("aria-expanded", String(open));
}

if (toggleSettingsBtn) {
  toggleSettingsBtn.addEventListener("click", () => {
    setSettingsOpen(Boolean(settingsPanel && settingsPanel.hidden));
  });
}

if (closeSettingsBtn) {
  closeSettingsBtn.addEventListener("click", () => setSettingsOpen(false));
}

if (modeBtnGroup) {
  modeBtnGroup.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-mode]");
    if (!btn) return;
    visualizerSettings.mode = btn.dataset.mode;
    saveSettings();
    syncAccentTheme();
  });
}

if (themeSwatchGroup) {
  themeSwatchGroup.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-theme]");
    if (!btn) return;
    visualizerSettings.theme = btn.dataset.theme;
    saveSettings();
    syncAccentTheme();
  });
}

if (densitySlider) {
  densitySlider.addEventListener("input", () => {
    visualizerSettings.barCount = Number(densitySlider.value);
    saveSettings();
    syncAccentTheme();
  });
}

if (gainSlider) {
  gainSlider.addEventListener("input", () => {
    visualizerSettings.multiplier = Number(gainSlider.value);
    saveSettings();
    syncAccentTheme();
  });
}

if (tabQueueBtn && tabAutoqueueBtn) {
  tabQueueBtn.addEventListener("click", () => {
    activeTab = "queue";
    tabQueueBtn.classList.add("tab-link--active");
    tabAutoqueueBtn.classList.remove("tab-link--active");
    renderQueue();
  });
  tabAutoqueueBtn.addEventListener("click", () => {
    activeTab = "autoqueue";
    tabAutoqueueBtn.classList.add("tab-link--active");
    tabQueueBtn.classList.remove("tab-link--active");
    renderQueue();
  });
}

window.addEventListener("resize", resizeCanvas);

function connectSse() {
  setSseStatus("connecting");
  const source = new EventSource(eventsPath);
  const handleUpdate = (event) => {
    try {
      const parsed = JSON.parse(event.data);
      applyState(parsed);
    } catch {
      // ignore malformed payloads
    }
  };
  source.onopen = () => setSseStatus("connected");
  source.onerror = () => {
    setSseStatus("disconnected");
    if (source.readyState === EventSource.CLOSED) {
      stopListening();
    }
  };
  for (const name of ["state", "nowplaying", "queue", "chapter"]) {
    source.addEventListener(name, handleUpdate);
  }
  source.addEventListener("listeners", (event) => {
    try {
      const parsed = JSON.parse(event.data);
      if (latestState) {
        applyState({ ...latestState, listener_count: parsed.listener_count });
      }
    } catch {
      // ignore malformed payloads
    }
  });
}

loadSettings();
syncAccentTheme();
setInterval(updateProgressUi, 500);

fetch(npPath)
  .then((res) => (res.ok ? res.json() : null))
  .then((data) => {
    if (data) applyState(data);
  })
  .catch(() => {})
  .finally(connectSse);
