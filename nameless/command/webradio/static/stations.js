import { copyStreamUrl, createSvgIcon, initThemeToggle, setHidden } from "./common.js";

const stationsGrid = document.getElementById("stations-grid");
const stationsEmpty = document.getElementById("stations-empty");
const countBadge = document.getElementById("stations-count-badge");
const refreshBtn = document.getElementById("refresh-stations-btn");
const toastContainer = document.getElementById("toast-container");

function statusMeta(status) {
  switch (status) {
    case "live":
      return { label: "Live", dotClass: "status-dot status-dot--live", labelClass: "station-status-live" };
    case "standby":
      return { label: "Standby", dotClass: "status-dot status-dot--standby", labelClass: "" };
    case "paused":
      return { label: "Paused", dotClass: "status-dot status-dot--paused", labelClass: "" };
    default:
      return { label: "Idle", dotClass: "status-dot status-dot--paused", labelClass: "" };
  }
}

function appendMetaSep(parent) {
  const sep = document.createElement("span");
  sep.textContent = "\u00b7";
  sep.setAttribute("aria-hidden", "true");
  parent.appendChild(sep);
}

function renderStations(stations) {
  if (!stationsGrid || !stationsEmpty) return;
  stationsGrid.textContent = "";

  const total = stations.length;
  if (countBadge) countBadge.textContent = total === 1 ? "1 station" : `${total} stations`;

  stationsGrid.hidden = total === 0;
  stationsEmpty.hidden = total > 0;

  for (const station of stations) {
    const card = document.createElement("article");
    card.className = "station-card";

    const header = document.createElement("div");
    header.className = "station-card-header";

    const titleGroup = document.createElement("div");
    titleGroup.className = "station-card-titles";

    const nameEl = document.createElement("h2");
    nameEl.className = "station-card-name";
    nameEl.textContent = station.guild_name || `Server ${station.guild_id}`;
    titleGroup.appendChild(nameEl);

    const metaRow = document.createElement("div");
    metaRow.className = "station-card-meta";

    const meta = statusMeta(station.status);
    const dot = document.createElement("span");
    dot.className = meta.dotClass;
    const statusLabel = document.createElement("span");
    if (meta.labelClass) statusLabel.className = meta.labelClass;
    statusLabel.textContent = meta.label;

    const listenersEl = document.createElement("span");
    listenersEl.textContent = `${Number(station.listener_count || 0)} listening`;

    metaRow.append(dot, statusLabel);
    appendMetaSep(metaRow);
    metaRow.appendChild(listenersEl);

    if (station.is_station) {
      appendMetaSep(metaRow);
      const kindEl = document.createElement("span");
      kindEl.textContent = "24/7";
      metaRow.appendChild(kindEl);
    }

    titleGroup.appendChild(metaRow);

    const actions = document.createElement("div");
    actions.className = "station-card-actions";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "icon-btn icon-btn--sm";
    copyBtn.title = "Copy stream URL";
    copyBtn.setAttribute("aria-label", "Copy stream URL");
    const linkSvg = createSvgIcon(
      [
        { tag: "path", attrs: { d: "M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" } },
        { tag: "path", attrs: { d: "M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" } },
      ],
      15,
    );
    const checkSvg = createSvgIcon([{ tag: "polyline", attrs: { points: "20 6 9 17 4 12" } }], 15);
    setHidden(checkSvg, true);
    copyBtn.append(linkSvg, checkSvg);
    copyBtn.addEventListener("click", () =>
      copyStreamUrl(copyBtn, linkSvg, checkSvg, `${window.location.origin}${station.stream_url || ""}`, toastContainer),
    );

    const openLink = document.createElement("a");
    openLink.className = "play-fab play-fab--sm";
    openLink.href = station.player_url || `/public/${station.guild_id}`;
    openLink.title = "Open player";
    openLink.setAttribute("aria-label", `Open ${station.guild_name || "station"} player`);
    openLink.appendChild(createSvgIcon([{ tag: "polygon", attrs: { points: "6 3 20 12 6 21 6 3" } }], 14, true));

    actions.append(copyBtn, openLink);
    header.append(titleGroup, actions);

    const trackRow = document.createElement("div");
    trackRow.className = "station-card-track";
    const np = station.now_playing;
    if (np && np.title) {
      const trackTitle = document.createElement("span");
      trackTitle.className = "station-track-title";
      trackTitle.textContent = np.title;

      const trackAuthor = document.createElement("span");
      trackAuthor.className = "station-track-author";
      trackAuthor.textContent = np.author || "Discord Voice";
      trackRow.append(trackTitle, trackAuthor);
    } else {
      const emptyTrack = document.createElement("span");
      emptyTrack.className = "station-track-author";
      emptyTrack.textContent = "Waiting for playback";
      trackRow.appendChild(emptyTrack);
    }

    card.append(header, trackRow);
    stationsGrid.appendChild(card);
  }
}

async function fetchStations() {
  try {
    const res = await fetch("/api/stations", { cache: "no-store" });
    if (!res.ok) return;
    const data = await res.json();
    renderStations(Array.isArray(data.stations) ? data.stations : []);
  } catch {
    // keep previously rendered stations on transient fetch errors
  }
}

if (refreshBtn) refreshBtn.addEventListener("click", fetchStations);

initThemeToggle(
  document.getElementById("theme-toggle-btn"),
  document.getElementById("icon-theme-sun"),
  document.getElementById("icon-theme-moon"),
);
fetchStations();
setInterval(() => {
  if (!document.hidden) fetchStations();
}, 15000);
