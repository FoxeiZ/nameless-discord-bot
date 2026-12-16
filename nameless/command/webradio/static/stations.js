const stationsGrid = document.getElementById("stations-grid");
const stationsEmpty = document.getElementById("stations-empty");
const countBadge = document.getElementById("stations-count-badge");
const refreshBtn = document.getElementById("refresh-stations-btn");
const toastContainer = document.getElementById("toast-container");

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

function statusMeta(status) {
  switch (status) {
    case "live":
      return { label: "Live", cls: "status-pill--live" };
    case "standby":
      return { label: "Standby", cls: "status-pill--standby" };
    case "paused":
      return { label: "Paused", cls: "" };
    default:
      return { label: "Idle", cls: "" };
  }
}

function renderStations(stations) {
  if (!stationsGrid || !stationsEmpty) return;
  stationsGrid.textContent = "";

  const total = stations.length;
  if (countBadge) {
    countBadge.textContent = total === 1 ? "1 station" : `${total} stations`;
  }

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

    if (station.is_station) {
      const kindPill = document.createElement("span");
      kindPill.className = "status-pill station-pill";
      kindPill.textContent = "24/7 Station";
      titleGroup.appendChild(kindPill);
    }

    const badges = document.createElement("div");
    badges.className = "station-card-badges";

    const listenersPill = document.createElement("span");
    listenersPill.className = "status-pill";
    listenersPill.textContent = `${Number(station.listener_count || 0)} listening`;

    const meta = statusMeta(station.status);
    const statePill = document.createElement("span");
    statePill.className = meta.cls ? `status-pill ${meta.cls}` : "status-pill";
    statePill.textContent = meta.label;

    badges.append(listenersPill, statePill);
    header.append(titleGroup, badges);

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

    const actions = document.createElement("div");
    actions.className = "station-card-actions";

    const openLink = document.createElement("a");
    openLink.className = "ctrl-btn ctrl-btn--play";
    openLink.href = station.player_url || `/public/${station.guild_id}`;
    openLink.textContent = "Open player";

    const copyBtn = document.createElement("button");
    copyBtn.type = "button";
    copyBtn.className = "ctrl-btn ctrl-btn--ghost";
    copyBtn.textContent = "Copy stream URL";
    copyBtn.addEventListener("click", async () => {
      const fullUrl = `${window.location.origin}${station.stream_url || ""}`;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(fullUrl);
        copyBtn.textContent = "Copied";
        showToast("Copied stream URL");
        setTimeout(() => {
          copyBtn.textContent = "Copy stream URL";
        }, 1500);
      }
    });

    actions.append(openLink, copyBtn);
    card.append(header, trackRow, actions);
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

if (refreshBtn) {
  refreshBtn.addEventListener("click", fetchStations);
}

fetchStations();
setInterval(() => {
  if (!document.hidden) {
    fetchStations();
  }
}, 15000);
