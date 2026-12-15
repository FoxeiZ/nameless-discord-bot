const body = document.body;
const guildId = body.dataset.guildId || "";
const params = new URLSearchParams(window.location.search);
const token = params.get("token") || "";
const encodedToken = encodeURIComponent(token);

const streamPath = `/r/${guildId}/stream?token=${encodedToken}`;
const eventsPath = `/r/${guildId}/events?token=${encodedToken}`;
const npPath = `/r/${guildId}/np?token=${encodedToken}`;

const audioEl = document.getElementById("audio-stream-player");
const listenBtn = document.getElementById("listen-btn");
const copyStreamBtn = document.getElementById("copy-stream-btn");
const muteBtn = document.getElementById("mute-btn");
const volumeSlider = document.getElementById("volume-slider");
const sseIndicator = document.getElementById("sse-indicator");
const sseStatusText = document.getElementById("sse-status-text");
const guildNameLabel = document.getElementById("guild-name-label");
const listenerBadge = document.getElementById("listener-badge");
const sbBadge = document.getElementById("sb-badge");
const playbackBadge = document.getElementById("playback-badge");
const trackTitle = document.getElementById("track-title");
const trackAuthor = document.getElementById("track-author");
const trackChapter = document.getElementById("track-chapter");
const trackDuration = document.getElementById("track-duration");
const queueCountEl = document.getElementById("queue-count");
const autoqueueCountEl = document.getElementById("autoqueue-count");
const queueListEl = document.getElementById("queue-list");
const queueEmptyEl = document.getElementById("queue-empty");
const tabQueueBtn = document.getElementById("tab-queue-btn");
const tabAutoqueueBtn = document.getElementById("tab-autoqueue-btn");
const canvas = document.getElementById("spectrum-canvas");
const canvasCtx = canvas ? canvas.getContext("2d") : null;

let activeTab = "queue";
let isListening = false;
let latestState = null;
let audioCtx = null;
let analyser = null;
let sourceNode = null;
let vizFrame = null;

function formatDuration(ms) {
  if (!ms || ms <= 0) return "--:--";
  const totalSec = Math.floor(ms / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function setSseStatus(status) {
  if (!sseIndicator || !sseStatusText) return;
  sseIndicator.classList.remove(
    "live-indicator--connected",
    "live-indicator--connecting",
    "live-indicator--disconnected",
  );
  sseIndicator.classList.add(`live-indicator--${status}`);
  sseStatusText.textContent = status.toUpperCase();
}

function renderQueue() {
  if (!latestState || !queueListEl || !queueEmptyEl) return;
  const items = activeTab === "autoqueue" ? latestState.auto_queue || [] : latestState.queue || [];
  queueListEl.textContent = "";
  queueEmptyEl.hidden = items.length > 0;

  for (const item of items) {
    const li = document.createElement("li");
    li.className = "queue-item";

    const info = document.createElement("div");
    const title = document.createElement("div");
    title.className = "queue-item-title";
    title.textContent = item.title || "Unknown track";

    const author = document.createElement("div");
    author.className = "queue-item-author";
    author.textContent = item.author || "Unknown";

    info.appendChild(title);
    info.appendChild(author);

    const dur = document.createElement("div");
    dur.className = "queue-item-duration";
    dur.textContent = item.is_stream ? "LIVE" : formatDuration(item.length_ms);

    li.appendChild(info);
    li.appendChild(dur);
    queueListEl.appendChild(li);
  }
}

function applyState(state) {
  latestState = state;
  if (guildNameLabel && state.guild_name) {
    guildNameLabel.textContent = state.guild_name;
  }
  if (listenerBadge) {
    const count = Number(state.listener_count || 0);
    listenerBadge.textContent = `${count} ${count === 1 ? "LISTENER" : "LISTENERS"}`;
  }
  if (sbBadge) {
    const skips = Number(state.sponsorblock_skips || 0);
    sbBadge.hidden = skips <= 0;
    sbBadge.textContent = `${skips} SB SKIPS`;
  }
  if (playbackBadge) {
    if (!state.now_playing) {
      playbackBadge.textContent = "IDLE";
    } else if (state.paused) {
      playbackBadge.textContent = "PAUSED";
    } else {
      playbackBadge.textContent = "LIVE";
    }
  }

  const np = state.now_playing;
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
      trackChapter.textContent = `CHAPTER // ${np.chapter_title}`;
    } else {
      trackChapter.hidden = true;
    }
  }
  if (trackDuration) {
    trackDuration.textContent = np ? (np.is_stream ? "LIVE" : formatDuration(np.length_ms)) : "--:--";
  }

  if (queueCountEl) {
    queueCountEl.textContent = String((state.queue || []).length);
  }
  if (autoqueueCountEl) {
    autoqueueCountEl.textContent = String((state.auto_queue || []).length);
  }
  renderQueue();
}

function startVisualizer() {
  if (!canvas || !canvasCtx || !audioEl) return;
  if (!audioCtx && typeof AudioContext !== "undefined") {
    audioCtx = new AudioContext();
    analyser = audioCtx.createAnalyser();
    analyser.fftSize = 128;
    sourceNode = audioCtx.createMediaElementSource(audioEl);
    sourceNode.connect(analyser);
    analyser.connect(audioCtx.destination);
  }
  if (audioCtx && audioCtx.state === "suspended") {
    audioCtx.resume().catch(() => {});
  }
  if (!analyser || vizFrame !== null) return;

  const data = new Uint8Array(analyser.frequencyBinCount);
  const draw = () => {
    if (!isListening) {
      vizFrame = null;
      canvasCtx.clearRect(0, 0, canvas.width, canvas.height);
      return;
    }
    analyser.getByteFrequencyData(data);
    canvasCtx.clearRect(0, 0, canvas.width, canvas.height);
    const barCount = 32;
    const barWidth = canvas.width / barCount;
    canvasCtx.fillStyle = "#06b6d4";
    for (let i = 0; i < barCount; i += 1) {
      const value = data[i] || 0;
      const height = Math.max(2, (value / 255) * (canvas.height - 6));
      canvasCtx.fillRect(i * barWidth + 1, canvas.height - height, barWidth - 3, height);
    }
    vizFrame = requestAnimationFrame(draw);
  };
  vizFrame = requestAnimationFrame(draw);
}

function stopListening() {
  isListening = false;
  if (audioEl) {
    audioEl.pause();
    audioEl.removeAttribute("src");
    audioEl.load();
  }
  if (listenBtn) {
    listenBtn.textContent = "LISTEN LIVE";
    listenBtn.classList.remove("primary-btn--active");
  }
}

async function toggleListen() {
  if (!audioEl || !listenBtn) return;
  if (!isListening) {
    isListening = true;
    audioEl.src = `${streamPath}&t=${Date.now()}`;
    listenBtn.textContent = "STOP STREAM";
    listenBtn.classList.add("primary-btn--active");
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
  volumeSlider.addEventListener("input", () => {
    audioEl.volume = Number(volumeSlider.value);
    if (audioEl.volume > 0 && audioEl.muted) {
      audioEl.muted = false;
      if (muteBtn) muteBtn.textContent = "MUTE";
    }
  });
}

if (muteBtn && audioEl) {
  muteBtn.addEventListener("click", () => {
    audioEl.muted = !audioEl.muted;
    muteBtn.textContent = audioEl.muted ? "UNMUTE" : "MUTE";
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
      copyStreamBtn.textContent = "COPIED";
      setTimeout(() => {
        copyStreamBtn.textContent = "COPY OGG STREAM URL";
      }, 1500);
    }
  });
}

if (tabQueueBtn && tabAutoqueueBtn) {
  tabQueueBtn.addEventListener("click", () => {
    activeTab = "queue";
    tabQueueBtn.classList.add("tab-btn--active");
    tabAutoqueueBtn.classList.remove("tab-btn--active");
    renderQueue();
  });
  tabAutoqueueBtn.addEventListener("click", () => {
    activeTab = "autoqueue";
    tabAutoqueueBtn.classList.add("tab-btn--active");
    tabQueueBtn.classList.remove("tab-btn--active");
    renderQueue();
  });
}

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

fetch(npPath)
  .then((res) => (res.ok ? res.json() : null))
  .then((data) => {
    if (data) applyState(data);
  })
  .catch(() => {})
  .finally(connectSse);
