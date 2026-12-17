const API = "http://127.0.0.1:8000";
const serverBadge = document.getElementById("serverBadge");
const searchForm = document.getElementById("searchForm");
const qInput = document.getElementById("qInput");
const resultsEl = document.getElementById("results");
const miniAudio = document.getElementById("miniAudio");
const playStatus = document.getElementById("playStatus");
const injectBtn = document.getElementById("injectBtn");
const openWebBtn = document.getElementById("openWebBtn");

let currentTheme = "squad-aqua";
let tabBrutalized = false;

chrome.storage.local.get(["squadTheme"], (res) => {
  if (res.squadTheme) setTheme(res.squadTheme);
});

function setTheme(theme) {
  currentTheme = theme;
  document.documentElement.setAttribute("data-theme", theme);
  chrome.storage.local.set({ squadTheme: theme });
  document.querySelectorAll(".theme-opt").forEach((b) => {
    b.classList.toggle("active", b.dataset.theme === theme);
  });
}

document.querySelectorAll(".theme-opt").forEach((btn) => {
  btn.addEventListener("click", () => {
    setTheme(btn.dataset.theme);
    if (tabBrutalized) sendThemeToTab(true);
  });
});

async function pingBackend() {
  try {
    const r = await fetch(`${API}/api/health`);
    if (r.ok) {
      serverBadge.textContent = "PYTHON ONLINE • AD-FREE";
      serverBadge.style.background = "#4ADE80";
      return;
    }
  } catch (_) {}
  serverBadge.textContent = "START server.py FOR STREAMING";
  serverBadge.style.background = "#F3DE8A";
}
pingBackend();

miniAudio.addEventListener("playing", () => {
  playStatus.style.background = "#4ADE80";
});

miniAudio.addEventListener("error", () => {
  playStatus.textContent = "STREAM ERROR — CHECK TERMINAL OR UPDATE yt-dlp";
  playStatus.style.background = "#C84B31";
  playStatus.style.color = "#FAF6EC";
});

searchForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const q = qInput.value.trim();
  if (!q) return;
  resultsEl.innerHTML = `<div class="item">Searching...</div>`;
  try {
    const res = await fetch(`${API}/api/search?q=${encodeURIComponent(q)}`);
    const data = await res.json();
    resultsEl.innerHTML = "";
    (data.tracks || []).slice(0, 8).forEach((t) => {
      const div = document.createElement("div");
      div.className = "item";
      div.innerHTML = `<strong>${t.title}</strong><span>${t.artist} • ${t.duration}</span>`;
      div.addEventListener("click", () => {
        playStatus.style.background = "#F3DE8A";
        playStatus.style.color = "#111111";
        playStatus.textContent = `LOADING: ${t.title.slice(0, 28)}...`;

        miniAudio.pause();
        miniAudio.src = `${API}/api/stream/${encodeURIComponent(t.videoId)}?t=${Date.now()}`;
        miniAudio.load();
        miniAudio.play()
          .then(() => {
            playStatus.textContent = `PLAYING: ${t.title.slice(0, 28)}`;
          })
          .catch((err) => {
            playStatus.textContent = `PLAYBACK FAILED: ${err.message || "TRY AGAIN"}`;
          });
      });
      resultsEl.appendChild(div);
    });
  } catch (_) {
    resultsEl.innerHTML = `<div class="item">Run <b>python backend/server.py</b> first.</div>`;
  }
});

async function sendThemeToTab(enable) {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !tab.id) return;
  chrome.tabs.sendMessage(tab.id, {
    type: "SQUAD_THEME_TOGGLE",
    enabled: enable,
    theme: currentTheme,
  });
}

injectBtn.addEventListener("click", () => {
  tabBrutalized = !tabBrutalized;
  injectBtn.textContent = tabBrutalized ? "RESET TAB THEME" : "THEME THIS TAB";
  sendThemeToTab(tabBrutalized);
});

openWebBtn.addEventListener("click", () => {
  chrome.tabs.create({ url: API });
});
