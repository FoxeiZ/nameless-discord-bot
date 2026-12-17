const THEME_STORAGE_KEY = "lavaradio_theme";

function resolveInitialTheme() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch {
    // ignore storage access errors
  }
  if (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches) {
    return "light";
  }
  return "dark";
}

export function setHidden(el, hidden) {
  if (!el) return;
  if (hidden) el.setAttribute("hidden", "");
  else el.removeAttribute("hidden");
}

function applyTheme(theme, btn, sunIcon, moonIcon) {
  document.documentElement.dataset.theme = theme;
  const isLight = theme === "light";
  setHidden(sunIcon, isLight);
  setHidden(moonIcon, !isLight);
  if (btn) {
    const label = isLight ? "Switch to dark theme" : "Switch to light theme";
    btn.title = label;
    btn.setAttribute("aria-label", label);
  }
}

export function initThemeToggle(btn, sunIcon, moonIcon) {
  applyTheme(resolveInitialTheme(), btn, sunIcon, moonIcon);
  if (!btn) return;
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
    applyTheme(next, btn, sunIcon, moonIcon);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, next);
    } catch {
      // ignore storage access errors
    }
  });
}

export function showToast(container, message, variant = "success") {
  if (!container) return;
  const el = document.createElement("div");
  el.className = variant === "error" ? "toast-item toast-item--error" : "toast-item";
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 2600);
}

export function createSvgIcon(paths, size = 14, filled = false) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("width", String(size));
  svg.setAttribute("height", String(size));
  svg.setAttribute("viewBox", "0 0 24 24");
  if (filled) {
    svg.setAttribute("fill", "currentColor");
  } else {
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
  }
  svg.setAttribute("aria-hidden", "true");
  for (const spec of paths) {
    const el = document.createElementNS(ns, spec.tag);
    for (const [key, val] of Object.entries(spec.attrs)) {
      el.setAttribute(key, val);
    }
    svg.appendChild(el);
  }
  return svg;
}

export async function copyStreamUrl(btn, linkIcon, doneIcon, url, toastContainer) {
  if (!navigator.clipboard || !navigator.clipboard.writeText) return;
  await navigator.clipboard.writeText(url);
  setHidden(linkIcon, true);
  setHidden(doneIcon, false);
  btn.classList.add("icon-btn--active");
  showToast(toastContainer, "Copied stream URL");
  setTimeout(() => {
    setHidden(linkIcon, false);
    setHidden(doneIcon, true);
    btn.classList.remove("icon-btn--active");
  }, 1500);
}
