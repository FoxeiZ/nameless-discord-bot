import { copyStreamUrl, createSvgIcon, initThemeToggle, setHidden, showToast } from "./common.js";

const body = document.body;
const guildId = body.dataset.guildId || "";
const authMode = body.dataset.authMode || "token";
const token = new URLSearchParams(window.location.search).get("token") || "";
const encodedToken = encodeURIComponent(token);
const tokenQuery = authMode !== "public" && encodedToken ? `?token=${encodedToken}` : "";

const streamPath = `${body.dataset.streamPath || `/r/${guildId}/stream`}${tokenQuery}`;
const eventsPath = `${body.dataset.eventsPath || `/r/${guildId}/events`}${tokenQuery}`;
const npPath = `${body.dataset.npPath || `/r/${guildId}/np`}${tokenQuery}`;
const authPath = `${body.dataset.authPath || `/r/${guildId}/auth`}${tokenQuery}`;
const controlPath = `${body.dataset.controlPath || `/r/${guildId}/control`}${tokenQuery}`;

const el = (id) => document.getElementById(id);

const audioEl = el("audio-stream-player");
const listenBtn = el("listen-btn");
const iconListenPlay = el("icon-listen-play");
const iconListenStop = el("icon-listen-stop");
const copyStreamBtn = el("copy-stream-btn");
const iconCopyLink = el("icon-copy-link");
const iconCopyDone = el("icon-copy-done");
const authPanel = el("auth-panel");
const authLoginBtn = el("auth-login-btn");
const authUserChip = el("auth-user-chip");
const authAvatar = el("auth-avatar");
const authUsername = el("auth-username");
const authPermPill = el("auth-perm-pill");
const authLogoutBtn = el("auth-logout-btn");
const serverControlsBar = el("server-controls-bar");
const srvPauseBtn = el("srv-pause-btn");
const iconBotPause = el("icon-bot-pause");
const iconBotResume = el("icon-bot-resume");
const srvSkipBtn = el("srv-skip-btn");
const srvShuffleBtn = el("srv-shuffle-btn");
const srvLoopBtn = el("srv-loop-btn");
const loopTrackBadge = el("loop-track-badge");
const srvAutoplayBtn = el("srv-autoplay-btn");
const queueAddForm = el("queue-add-form");
const queueAddInput = el("queue-add-input");
const queueAddNextBtn = el("queue-add-next-btn");
const queueAddBtn = el("queue-add-btn");
const tracklistActionsTh = el("tracklist-actions-th");
const muteBtn = el("mute-btn");
const iconVolumeOn = el("icon-volume-on");
const iconVolumeMuted = el("icon-volume-muted");
const volumeSlider = el("volume-slider");
const statusDot = el("status-dot");
const guildNameLabel = el("guild-name-label");
const listenerBadge = el("listener-badge");
const sbBadge = el("sb-badge");
const sbCountEl = el("sb-count");
const playbackBadge = el("playback-badge");
const trackArtwork = el("track-artwork");
const artworkFallback = el("artwork-fallback");
const trackSource = el("track-source");
const trackTitle = el("track-title");
const trackAuthor = el("track-author");
const trackChapter = el("track-chapter");
const progressTrackLine = el("progress-track-line");
const progressFill = el("progress-fill");
const progressKnob = el("progress-knob");
const progressCurrent = el("progress-current");
const progressTotal = el("progress-total");
const queueCountEl = el("queue-count");
const autoqueueCountEl = el("autoqueue-count");
const queueListEl = el("queue-list");
const queueEmptyEl = el("queue-empty");
const tabQueueBtn = el("tab-queue-btn");
const tabAutoqueueBtn = el("tab-autoqueue-btn");
const toastContainer = el("toast-container");

const SOURCE_LABELS = {
  youtube: "YouTube",
  youtubemusic: "YouTube Music",
  soundcloud: "SoundCloud",
  spotify: "Spotify",
  twitch: "Twitch",
  bandcamp: "Bandcamp",
  http: "Direct stream",
};

let activeTab = "queue";
let isListening = false;
let latestState = null;
let sseConnected = false;
let positionBaseMs = 0;
let positionAnchorAt = performance.now();
let playNext = false;
let controlBusy = false;
let authState = {
  oauth_configured: false,
  authenticated: false,
  user: null,
  can_control: false,
  reason: "",
  csrf_token: null,
};

function formatTimeMs(ms) {
  if (!ms || ms <= 0) return "00:00";
  const sec = Math.floor(ms / 1000);
  const hours = Math.floor(sec / 3600);
  const mm = String(Math.floor((sec % 3600) / 60)).padStart(2, "0");
  const ss = String(sec % 60).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

function canControlNow() {
  return Boolean(authState.can_control && latestState && latestState.connected);
}

function nextLoopMode(mode) {
  const upper = String(mode || "OFF").toUpperCase();
  if (upper === "OFF") return "TRACK";
  if (upper === "TRACK") return "QUEUE";
  return "OFF";
}

function syncStatusDot() {
  if (!statusDot) return;
  statusDot.className = "status-dot";
  if (!sseConnected && latestState === null) {
    statusDot.classList.add("status-dot--disconnected");
  } else if (!latestState || !latestState.now_playing) {
    statusDot.classList.add("status-dot--paused");
  } else if (latestState.paused && Number(latestState.listener_count || 0) === 0) {
    statusDot.classList.add("status-dot--standby");
  } else if (latestState.paused) {
    statusDot.classList.add("status-dot--paused");
  } else {
    statusDot.classList.add("status-dot--live");
  }
}

function syncListenUi() {
  setHidden(iconListenPlay, isListening);
  setHidden(iconListenStop, !isListening);
  if (!listenBtn) return;
  const standby = Boolean(latestState && latestState.now_playing && latestState.paused && Number(latestState.listener_count || 0) === 0);
  const label = isListening ? "Stop listening" : standby ? "Wake stream" : "Listen live";
  listenBtn.title = label;
  listenBtn.setAttribute("aria-label", label);
}

function renderAuthUi() {
  if (!authPanel || !authLoginBtn || !authUserChip) return;
  if (!authState.oauth_configured) {
    authPanel.hidden = true;
    return;
  }
  authPanel.hidden = false;
  authLoginBtn.href = `/auth/login?next=${encodeURIComponent(`${window.location.pathname}${window.location.search}`)}`;

  const signedIn = Boolean(authState.authenticated && authState.user);
  authLoginBtn.hidden = signedIn;
  authUserChip.hidden = !signedIn;
  if (!signedIn) return;

  if (authUsername) {
    authUsername.textContent = authState.user.name || authState.user.username || "Discord";
  }
  if (authAvatar) {
    if (authState.user.avatar_url) {
      authAvatar.src = authState.user.avatar_url;
      authAvatar.hidden = false;
    } else {
      authAvatar.hidden = true;
      authAvatar.removeAttribute("src");
    }
  }
  if (authPermPill) {
    authPermPill.textContent = authState.can_control ? "DJ" : "Read-only";
    authPermPill.title = authState.reason || "";
  }
}

function renderControllerUi() {
  const controllable = canControlNow();
  if (serverControlsBar) serverControlsBar.hidden = !controllable;
  if (queueAddForm) queueAddForm.hidden = !controllable;
  if (!controllable) {
    if (progressTrackLine) progressTrackLine.classList.remove("progress-track-line--seekable");
    return;
  }

  const np = latestState ? latestState.now_playing : null;
  const hasTrack = Boolean(np);
  const queueCount = latestState && Array.isArray(latestState.queue) ? latestState.queue.length : 0;
  if (srvPauseBtn) {
    const paused = Boolean(latestState && latestState.paused);
    const label = paused ? "Resume playback" : "Pause playback";
    srvPauseBtn.disabled = controlBusy || !hasTrack;
    srvPauseBtn.title = label;
    srvPauseBtn.setAttribute("aria-label", label);
    setHidden(iconBotPause, paused);
    setHidden(iconBotResume, !paused);
  }
  if (srvSkipBtn) srvSkipBtn.disabled = controlBusy || !hasTrack;
  if (srvShuffleBtn) srvShuffleBtn.disabled = controlBusy || queueCount < 2;
  if (srvLoopBtn) {
    const mode = String(latestState ? latestState.loop_mode : "OFF").toUpperCase();
    const label = mode === "TRACK" ? "Loop: Track" : mode === "QUEUE" ? "Loop: Queue" : "Loop: Off";
    srvLoopBtn.disabled = controlBusy;
    srvLoopBtn.title = label;
    srvLoopBtn.setAttribute("aria-label", label);
    srvLoopBtn.classList.toggle("icon-btn--active", mode !== "OFF");
    if (loopTrackBadge) loopTrackBadge.hidden = mode !== "TRACK";
  }
  if (srvAutoplayBtn) {
    const autoplayOn = latestState ? latestState.autoplay !== false : true;
    const label = autoplayOn ? "Autoplay: On" : "Autoplay: Off";
    srvAutoplayBtn.disabled = controlBusy;
    srvAutoplayBtn.title = label;
    srvAutoplayBtn.setAttribute("aria-label", label);
    srvAutoplayBtn.setAttribute("aria-pressed", String(autoplayOn));
    srvAutoplayBtn.classList.toggle("icon-btn--active", autoplayOn);
  }
  if (queueAddBtn) queueAddBtn.disabled = controlBusy;
  if (progressTrackLine) {
    const seekable = Boolean(np && !np.is_stream && Number(np.length_ms || 0) > 0);
    progressTrackLine.classList.toggle("progress-track-line--seekable", seekable);
  }
}

async function fetchAuthStatus() {
  try {
    const res = await fetch(authPath, { credentials: "same-origin" });
    if (!res.ok) return;
    authState = await res.json();
    renderAuthUi();
    renderControllerUi();
    renderQueue();
  } catch {
    // keep current state on transient network failure
  }
}

async function sendControlAction(payload, successToast = "") {
  if (!authState.can_control || !authState.csrf_token) {
    showToast(toastContainer, "Discord controller access required", "error");
    return null;
  }
  if (controlBusy) return null;
  controlBusy = true;
  renderControllerUi();
  try {
    const res = await fetch(controlPath, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": authState.csrf_token,
      },
      body: JSON.stringify(payload),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      showToast(toastContainer, data.error || "Controller request failed", "error");
      if (res.status === 401 || res.status === 403) await fetchAuthStatus();
      return null;
    }
    if (data && data.state) applyState(data.state);
    if (successToast) showToast(toastContainer, successToast);
    return data;
  } catch {
    showToast(toastContainer, "Network error contacting server", "error");
    return null;
  } finally {
    controlBusy = false;
    renderControllerUi();
    renderQueue();
  }
}

function updateVolumeIcons() {
  if (!audioEl || !iconVolumeOn || !iconVolumeMuted || !muteBtn) return;
  const muted = audioEl.muted || audioEl.volume === 0;
  setHidden(iconVolumeOn, muted);
  setHidden(iconVolumeMuted, !muted);
  const label = muted ? "Unmute" : "Mute";
  muteBtn.title = label;
  muteBtn.setAttribute("aria-label", label);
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
  if (trackArtwork.getAttribute("src") !== url) trackArtwork.src = url;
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
    if (progressKnob) progressKnob.style.left = "0%";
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
    if (progressKnob) progressKnob.style.left = "100%";
    progressCurrent.textContent = formatTimeMs(currentMs);
    progressTotal.textContent = "Live";
    return;
  }

  const clamped = Math.min(totalMs, Math.max(0, currentMs));
  const pct = `${Math.min(100, Math.max(0, (clamped / totalMs) * 100)).toFixed(2)}%`;
  progressFill.style.width = pct;
  if (progressKnob) progressKnob.style.left = pct;
  progressCurrent.textContent = formatTimeMs(clamped);
  progressTotal.textContent = formatTimeMs(totalMs);
}

function makeRowIconBtn(title, disabled, paths, onClick) {
  const btn = document.createElement("button");
  btn.className = "icon-btn icon-btn--sm";
  btn.type = "button";
  btn.title = title;
  btn.setAttribute("aria-label", title);
  btn.disabled = disabled;
  btn.appendChild(createSvgIcon(paths));
  btn.addEventListener("click", onClick);
  return btn;
}

function renderQueue() {
  if (!latestState || !queueListEl || !queueEmptyEl) return;
  const items = activeTab === "autoqueue" ? latestState.auto_queue || [] : latestState.queue || [];
  const showActions = canControlNow() && activeTab === "queue";
  if (tracklistActionsTh) tracklistActionsTh.hidden = !showActions;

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
    tdArtist.className = "tracklist-td tracklist-td--artist";
    const artistSpan = document.createElement("span");
    artistSpan.className = "tracklist-artist-text";
    artistSpan.textContent = item.author || "Unknown artist";
    tdArtist.appendChild(artistSpan);

    const tdDuration = document.createElement("td");
    tdDuration.className = "tracklist-td tracklist-td--duration";
    tdDuration.textContent = item.is_stream ? "Live" : item.length_ms > 0 ? formatTimeMs(item.length_ms) : "--:--";

    tr.append(tdNum, tdTitle, tdArtist, tdDuration);

    if (showActions) {
      const tdActions = document.createElement("td");
      tdActions.className = "tracklist-td tracklist-td--actions";
      const wrap = document.createElement("div");
      wrap.className = "queue-row-actions";

      wrap.append(
        makeRowIconBtn("Move up", controlBusy || index === 0, [{ tag: "polyline", attrs: { points: "18 15 12 9 6 15" } }], () =>
          sendControlAction({ action: "move", from_index: index, to_index: index - 1, expected_identifier: item.identifier || "" }),
        ),
        makeRowIconBtn("Move down", controlBusy || index >= items.length - 1, [{ tag: "polyline", attrs: { points: "6 9 12 15 18 9" } }], () =>
          sendControlAction({ action: "move", from_index: index, to_index: index + 1, expected_identifier: item.identifier || "" }),
        ),
        makeRowIconBtn(
          "Remove track",
          controlBusy,
          [
            { tag: "line", attrs: { x1: "18", y1: "6", x2: "6", y2: "18" } },
            { tag: "line", attrs: { x1: "6", y1: "6", x2: "18", y2: "18" } },
          ],
          async () => {
            const res = await sendControlAction({ action: "remove", index, expected_identifier: item.identifier || "" });
            if (res && res.removed_title) showToast(toastContainer, `Removed ${res.removed_title}`);
          },
        ),
      );
      tdActions.appendChild(wrap);
      tr.appendChild(tdActions);
    }

    queueListEl.appendChild(tr);
  });
}

function applyState(state) {
  latestState = state;
  positionBaseMs = Math.max(0, Number(state.position_ms || 0));
  positionAnchorAt = performance.now();

  if (guildNameLabel && state.guild_name) guildNameLabel.textContent = state.guild_name;
  const count = Number(state.listener_count || 0);
  if (listenerBadge) listenerBadge.textContent = `${count} listening`;
  if (sbBadge && sbCountEl) {
    const skips = Number(state.sponsorblock_skips || 0);
    sbBadge.hidden = skips <= 0;
    sbCountEl.textContent = String(skips);
  }

  const isStandby = Boolean(state.now_playing && state.paused && count === 0);
  if (playbackBadge) {
    playbackBadge.textContent = !state.now_playing ? "Idle" : isStandby ? "Standby" : state.paused ? "Paused" : "Live";
  }
  syncStatusDot();
  syncListenUi();

  const np = state.now_playing;
  const guildLabel = state.guild_name || "Radio";
  document.title = np ? `${np.title} - ${guildLabel}` : guildLabel;

  updateArtwork(np ? np.artwork_url : null, np ? np.title : "");

  if (trackSource) {
    const rawSource = np ? np.source_name : "";
    const srcLabel = !rawSource || rawSource === "unknown" ? "" : SOURCE_LABELS[rawSource.toLowerCase()] || rawSource;
    trackSource.hidden = !srcLabel;
    trackSource.textContent = srcLabel;
  }
  if (trackTitle) {
    trackTitle.textContent = np ? np.title : "Waiting for stream...";
    trackTitle.href = np && np.uri ? np.uri : "#";
  }
  if (trackAuthor) trackAuthor.textContent = np ? np.author : "Discord Voice Channel";
  if (trackChapter) {
    trackChapter.hidden = !(np && np.chapter_title);
    if (np && np.chapter_title) trackChapter.textContent = np.chapter_title;
  }

  if (queueCountEl) queueCountEl.textContent = String((state.queue || []).length);
  if (autoqueueCountEl) autoqueueCountEl.textContent = String((state.auto_queue || []).length);

  updateProgressUi();
  renderControllerUi();
  renderQueue();
}

function stopListening() {
  isListening = false;
  if (audioEl) {
    audioEl.pause();
    audioEl.removeAttribute("src");
    audioEl.load();
  }
  syncListenUi();
}

async function toggleListen() {
  if (!audioEl || !listenBtn) return;
  if (!isListening) {
    isListening = true;
    const cacheSep = streamPath.includes("?") ? "&" : "?";
    audioEl.src = `${streamPath}${cacheSep}t=${Date.now()}`;
    syncListenUi();
    try {
      await audioEl.play();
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
    if (audioEl.volume > 0 && audioEl.muted) audioEl.muted = false;
    updateVolumeIcons();
  });
}

if (muteBtn && audioEl) {
  muteBtn.addEventListener("click", () => {
    audioEl.muted = !audioEl.muted;
    updateVolumeIcons();
  });
}

if (listenBtn) listenBtn.addEventListener("click", toggleListen);

if (authLogoutBtn) {
  authLogoutBtn.addEventListener("click", async () => {
    if (!authState.csrf_token) return;
    try {
      await fetch("/auth/logout", {
        method: "POST",
        credentials: "same-origin",
        headers: { "X-CSRF-Token": authState.csrf_token },
      });
    } finally {
      await fetchAuthStatus();
    }
  });
}

if (srvPauseBtn) {
  srvPauseBtn.addEventListener("click", () => {
    const paused = Boolean(latestState && latestState.paused);
    sendControlAction({ action: paused ? "resume" : "pause" });
  });
}
if (srvSkipBtn) srvSkipBtn.addEventListener("click", () => sendControlAction({ action: "skip" }, "Skipped track"));
if (srvShuffleBtn) srvShuffleBtn.addEventListener("click", () => sendControlAction({ action: "shuffle" }, "Shuffled queue"));
if (srvLoopBtn) {
  srvLoopBtn.addEventListener("click", () => {
    const nextMode = nextLoopMode(latestState ? latestState.loop_mode : "OFF");
    sendControlAction({ action: "loop", mode: nextMode }, `Loop set to ${nextMode.toLowerCase()}`);
  });
}
if (srvAutoplayBtn) {
  srvAutoplayBtn.addEventListener("click", () => {
    const currentlyOn = latestState ? latestState.autoplay !== false : true;
    sendControlAction({ action: "autoplay", enabled: !currentlyOn }, !currentlyOn ? "Autoplay enabled" : "Autoplay disabled");
  });
}

if (progressTrackLine) {
  progressTrackLine.addEventListener("click", (event) => {
    if (!canControlNow() || !latestState || !latestState.now_playing) return;
    const np = latestState.now_playing;
    const totalMs = Number(np.length_ms || 0);
    if (np.is_stream || totalMs <= 0) return;
    const rect = progressTrackLine.getBoundingClientRect();
    if (rect.width <= 0) return;
    const ratio = Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width));
    sendControlAction({ action: "seek", position_ms: Math.round(ratio * totalMs) });
  });
}

if (queueAddNextBtn) {
  queueAddNextBtn.addEventListener("click", () => {
    playNext = !playNext;
    queueAddNextBtn.classList.toggle("queue-next-toggle--active", playNext);
    queueAddNextBtn.setAttribute("aria-pressed", String(playNext));
  });
}

if (queueAddForm && queueAddInput) {
  queueAddForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const rawUrl = queueAddInput.value.trim();
    if (!rawUrl.startsWith("http://") && !rawUrl.startsWith("https://")) {
      showToast(toastContainer, "Enter an http:// or https:// track or playlist URL", "error");
      return;
    }
    const result = await sendControlAction({ action: "add", url: rawUrl, play_next: playNext });
    if (result) {
      queueAddInput.value = "";
      playNext = false;
      if (queueAddNextBtn) {
        queueAddNextBtn.classList.remove("queue-next-toggle--active");
        queueAddNextBtn.setAttribute("aria-pressed", "false");
      }
      const count = Number(result.added || 1);
      showToast(toastContainer, count > 1 ? `Added ${count} tracks` : `Added ${result.title || "track"}`);
    }
  });
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) fetchAuthStatus();
});

if (copyStreamBtn) {
  copyStreamBtn.addEventListener("click", () =>
    copyStreamUrl(copyStreamBtn, iconCopyLink, iconCopyDone, `${window.location.origin}${streamPath}`, toastContainer),
  );
}

if (tabQueueBtn && tabAutoqueueBtn) {
  const switchTab = (tab) => {
    activeTab = tab;
    tabQueueBtn.classList.toggle("tab-link--active", tab === "queue");
    tabAutoqueueBtn.classList.toggle("tab-link--active", tab === "autoqueue");
    renderQueue();
  };
  tabQueueBtn.addEventListener("click", () => switchTab("queue"));
  tabAutoqueueBtn.addEventListener("click", () => switchTab("autoqueue"));
}

function connectSse() {
  sseConnected = false;
  syncStatusDot();
  const source = new EventSource(eventsPath);
  const handleUpdate = (event) => {
    try {
      applyState(JSON.parse(event.data));
    } catch {
      // ignore malformed payloads
    }
  };
  source.onopen = () => {
    sseConnected = true;
    syncStatusDot();
  };
  source.onerror = () => {
    sseConnected = false;
    syncStatusDot();
    if (source.readyState === EventSource.CLOSED) stopListening();
  };
  for (const name of ["state", "nowplaying", "queue", "chapter"]) {
    source.addEventListener(name, handleUpdate);
  }
  source.addEventListener("listeners", (event) => {
    try {
      const parsed = JSON.parse(event.data);
      if (latestState) applyState({ ...latestState, listener_count: parsed.listener_count });
    } catch {
      // ignore malformed payloads
    }
  });
}

initThemeToggle(el("theme-toggle-btn"), el("icon-theme-sun"), el("icon-theme-moon"));
setInterval(updateProgressUi, 500);
fetchAuthStatus();

fetch(npPath)
  .then((res) => (res.ok ? res.json() : null))
  .then((data) => {
    if (data) applyState(data);
  })
  .catch(() => {})
  .finally(connectSse);
