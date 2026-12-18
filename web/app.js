// Keep media & YouTube IFrame playing seamlessly when minimized / backgrounded
try {
  Object.defineProperty(document, "hidden", { configurable: true, get: () => false });
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => "visible" });
  document.addEventListener("visibilitychange", (e) => { e.stopImmediatePropagation(); }, true);
} catch (_) {}

const API = window.location.origin.startsWith("http")
  ? window.location.origin
  : "http://127.0.0.1:8000";

const state = {
  mode: localStorage.getItem("sb_web_mode") || "spatial",
  view: "discover",
  expandedWindow: localStorage.getItem("sb_expanded") === "1",
  expandedGrid: false,
  expandedQueue: false,
  autoplay: localStorage.getItem("sb_autoplay") !== "0",
  liked: JSON.parse(localStorage.getItem("sb_liked") || "[]"),
  followed: JSON.parse(localStorage.getItem("sb_followed") || "[]"),
  history: JSON.parse(localStorage.getItem("sb_history") || "[]"),
  downloads: JSON.parse(localStorage.getItem("sb_downloads") || "[]"),
  recommendations: [],
  recommendedArtists: [],
  queue: [],
  searchResults: [],
  searchQuery: "",
  importedPlaylists: JSON.parse(localStorage.getItem("sb_imported_playlists") || "[]"),
  albums: [],
  activeAlbum: null,
  currentIndex: 0
};

function saveState() {
  localStorage.setItem("sb_web_mode", state.mode);
  localStorage.setItem("sb_expanded", state.expandedWindow ? "1" : "0");
  localStorage.setItem("sb_autoplay", state.autoplay ? "1" : "0");
  localStorage.setItem("sb_liked", JSON.stringify(state.liked));
  localStorage.setItem("sb_followed", JSON.stringify(state.followed));
  localStorage.setItem("sb_history", JSON.stringify(state.history.slice(0, 40)));
  localStorage.setItem("sb_imported_playlists", JSON.stringify(state.importedPlaylists));
  localStorage.setItem("sb_downloads", JSON.stringify(state.downloads.slice(0, 100)));
}

const audio = document.getElementById("audioPlayer");
const ambientBg = document.getElementById("ambientBg");

function escapeHtml(s) {
  return String(s || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

// Strips noisy YouTube tags like "(Official Video)", "[Lyric Video]", redundant "Artist - "
function cleanTitle(rawTitle, artist) {
  let t = String(rawTitle || "Untitled");
  t = t.replace(/\s*[\(\[](?:official|lyric|audio|music|hd|4k|visualizer|full|video)[^\)\]]*[\)\]]/gi, "");
  if (artist) {
    const escapedArtist = artist.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    t = t.replace(new RegExp(`^${escapedArtist}\\s*[-–—:]\\s*`, "i"), "");
  }
  return t.trim() || rawTitle;
}

function fmtTime(sec) {
  if (!isFinite(sec)) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

function isLiked(id) { return state.liked.some(t => t.videoId === id); }
function isFollowed(artist) {
  const k = String(artist || "").toLowerCase();
  return state.followed.some(a => a.toLowerCase() === k);
}

function toggleLike(track) {
  if (!track) return;
  const idx = state.liked.findIndex(t => t.videoId === track.videoId);
  if (idx >= 0) state.liked.splice(idx, 1);
  else state.liked.unshift(track);
  saveState();
  syncAllUI();
}

function toggleFollow(artist) {
  if (!artist) return;
  const idx = state.followed.findIndex(a => a.toLowerCase() === artist.toLowerCase());
  if (idx >= 0) state.followed.splice(idx, 1);
  else state.followed.unshift(artist);
  saveState();
  syncAllUI();
}

function setMode(mode) {
  state.mode = mode;
  document.body.setAttribute("data-mode", mode);
  saveState();
  syncAllUI();
}

function toggleExpandWindow() {
  state.expandedWindow = !state.expandedWindow;
  document.body.classList.toggle("expanded", state.expandedWindow);
  const icon = state.expandedWindow ? "⤡" : "⤢";
  document.getElementById("expandBtn").textContent = icon;
  document.getElementById("railExpand").textContent = icon;
  saveState();
}

// ------------------------------------------------------------------

// ------------------------------------------------------------------
// TOAST NOTIFICATIONS & 320KBPS SONG DOWNLOADER (v6)
// ------------------------------------------------------------------
let toastTimer = null;
function showToast(msg, duration = 2600) {
  const el = document.getElementById("sbToast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), duration);
}

async function downloadTrack(track) {
  if (!track) {
    showToast("Select a song to download first");
    return;
  }
  const title = cleanTitle(track.title, track.artist);
  const artist = track.artist || "";
  showToast(`Preparing download: ${title}...`);

  // Resolve a direct 320kbps URL if not already present
  let dlUrl = track.directUrl || "";
  if (!dlUrl && !track.localUrl) {
    try {
      const p = new URLSearchParams({ videoId: track.resolvedId || track.videoId || "", title, artist });
      if (track.durationSec) p.set("duration", String(track.durationSec));
      const r = await fetch(`${API}/api/resolve-stream?${p.toString()}`);
      if (r.ok) {
        const d = await r.json();
        if (d.mode === "direct" && d.directUrl) {
          dlUrl = d.directUrl.startsWith("/") ? `${API}${d.directUrl}` : d.directUrl;
          track.directUrl = dlUrl;
          track.fallbackUrl = d.fallbackUrl || "";
        }
      }
    } catch (_) {}
  }

  if (!dlUrl && !track.localUrl) {
    showToast("Studio download unavailable for this YouTube-only upload");
    return;
  }

  const safeName = `${title}${artist ? " - " + artist : ""}`.replace(/[\\/*?:"<>|]+/g, "").trim() + ".m4a";

  // Save in Downloads tab history
  state.downloads = state.downloads.filter(t => t.videoId !== track.videoId);
  state.downloads.unshift({ ...track, downloadedAt: Date.now() });
  saveState();
  if (state.view === "downloads") syncAllUI();

  // Android native DownloadManager saves straight to Downloads/SquadBeats/
  if (window.AndroidBridge && typeof window.AndroidBridge.downloadTrack === "function") {
    try {
      window.AndroidBridge.downloadTrack(dlUrl, safeName);
      showToast(`Downloading to phone: ${title}`);
      return;
    } catch (_) {}
  }

  // Desktop / Web: trigger attachment stream via /api/download
  const params = new URLSearchParams({ title, artist, url: dlUrl });
  const link = document.createElement("a");
  link.href = track.localUrl || `${API}/api/download?${params.toString()}`;
  link.download = safeName;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  showToast(`Downloading: ${title}.m4a`);
}

function getPersonalSeeds() {
  const seeds = [];
  const seen = new Set();
  const push = (val) => {
    const clean = String(val || "").split(",")[0].trim();
    if (clean && clean.length > 1 && !seen.has(clean.toLowerCase())) {
      seen.add(clean.toLowerCase());
      seeds.push(clean);
    }
  };
  state.followed.forEach(push);
  state.liked.slice(0, 6).forEach(t => push(t.artist));
  state.history.slice(0, 8).forEach(t => push(t.artist));
  return seeds;
}

async function loadHomeRecommendations(forceRefresh = false) {
  const gh = document.getElementById("gridHeading");
  if (forceRefresh && gh && state.view === "discover") {
    gh.textContent = "Refreshing your mix...";
  }
  try {
    const seeds = getPersonalSeeds();
    const excludeIds = forceRefresh ? state.recommendations.map(t => t.videoId) : [];
    const r = await fetch(`${API}/api/recommendations`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seeds, excludeIds })
    });
    const d = await r.json();
    if (d.tracks && d.tracks.length) {
      state.recommendations = d.tracks;
      if (!state.queue.length) {
        // Populate initial queue with history's last track (if any) + fresh recommendations, WITHOUT auto-playing
        if (state.history.length) {
          const last = state.history[0];
          state.queue = [last, ...d.tracks.filter(t => t.videoId !== last.videoId)];
        } else {
          state.queue = d.tracks;
        }
        state.currentIndex = 0;
      }
      syncAllUI();
    }
  } catch (_) {}
}

async function loadArtistRecommendations() {
  try {
    const seeds = getPersonalSeeds();
    const r = await fetch(`${API}/api/artists/recommended`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seeds, followed: state.followed })
    });
    const d = await r.json();
    if (d.artists && d.artists.length) {
      state.recommendedArtists = d.artists;
      renderRecommendedArtists();
    }
  } catch (_) {}
}

function renderRecommendedArtists() {
  const sec = document.getElementById("artistRecsSection");
  const row = document.getElementById("artistRecsRow");
  if (!sec || !row) return;
  if (state.view !== "discover" || !state.recommendedArtists.length) {
    sec.style.display = "none";
    return;
  }
  sec.style.display = "block";
  row.innerHTML = "";
  state.recommendedArtists.forEach((art) => {
    const card = document.createElement("div");
    card.className = "artist-card";
    const followed = isFollowed(art.name);
    card.innerHTML = `
      <div class="artist-avatar">
        <img loading="lazy" src="${art.thumbnail || '/assets/logo.png'}" alt="" />
      </div>
      <div class="artist-name">${escapeHtml(art.name)}</div>
      <div class="artist-tag">${followed ? "✓ Following" : escapeHtml(art.tag || "Artist")}</div>
    `;
    card.onclick = () => {
      const inp = document.getElementById("spatialSearchInput");
      if (inp) inp.value = art.name;
      runSearch(art.name);
    };
    row.appendChild(card);
  });
}

// ------------------------------------------------------------------
// ADAPTIVE MUSIC-REACTIVE COLOR ENGINE
// Extracts vibrant dominant color from currently playing artwork
// ------------------------------------------------------------------
const paletteCanvas = document.createElement("canvas");
paletteCanvas.width = 28;
paletteCanvas.height = 28;
const paletteCtx = paletteCanvas.getContext("2d", { willReadFrequently: true });
let lastPaletteUrl = "";

function adaptThemeToArt(thumbUrl) {
  if (!thumbUrl || thumbUrl === lastPaletteUrl) return;
  lastPaletteUrl = thumbUrl;

  const src = thumbUrl.startsWith("http")
    ? `${API}/api/proxy-img?url=${encodeURIComponent(thumbUrl)}`
    : thumbUrl;

  const img = new Image();
  img.crossOrigin = "anonymous";
  img.onload = () => {
    try {
      // Sample center 65% to ignore YouTube black bars
      const sx = img.width * 0.15;
      const sy = img.height * 0.18;
      const sw = img.width * 0.70;
      const sh = img.height * 0.64;
      paletteCtx.drawImage(img, sx, sy, sw, sh, 0, 0, 28, 28);
      const data = paletteCtx.getImageData(0, 0, 28, 28).data;

      let bestR = 94, bestG = 234, bestB = 212, bestScore = -1;
      let sumR = 0, sumG = 0, sumB = 0, count = 0;

      for (let i = 0; i < data.length; i += 4) {
        const r = data[i], g = data[i + 1], b = data[i + 2];
        const max = Math.max(r, g, b);
        const min = Math.min(r, g, b);
        const sat = max === 0 ? 0 : (max - min) / max;
        const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;

        if (lum > 0.12 && lum < 0.90) {
          sumR += r; sumG += g; sumB += b; count++;
          const score = sat * 2.2 + (0.6 - Math.abs(lum - 0.52));
          if (score > bestScore) {
            bestScore = score;
            bestR = r; bestG = g; bestB = b;
          }
        }
      }

      // Boost accent brightness slightly so it always pops on dark glass
      const boost = (v) => Math.min(255, Math.round(v * 1.18 + 24));
      const ar = boost(bestR), ag = boost(bestG), ab = boost(bestB);

      const dr = count ? Math.round((sumR / count) * 0.18) : 16;
      const dg = count ? Math.round((sumG / count) * 0.18) : 20;
      const db = count ? Math.round((sumB / count) * 0.18) : 26;

      const root = document.documentElement.style;
      root.setProperty("--dyn-accent", `rgb(${ar}, ${ag}, ${ab})`);
      root.setProperty("--dyn-accent-rgb", `${ar}, ${ag}, ${ab}`);
      root.setProperty("--dyn-glow-1", `rgba(${ar}, ${ag}, ${ab}, 0.42)`);
      root.setProperty("--dyn-glow-2", `rgba(${dr}, ${dg}, ${db}, 0.92)`);
      root.setProperty("--dyn-window", `rgba(${dr + 10}, ${dg + 12}, ${db + 16}, 0.48)`);
    } catch (_) {}
  };
  img.src = src;
}

// ------------------------------------------------------------------

// ------------------------------------------------------------------
// TIME-SYNCED LYRICS ENGINE (LRCLIB + Auto-Scroll + Click-to-Seek)
// ------------------------------------------------------------------
const lyricsState = {
  videoId: "",
  synced: [],
  plain: "",
  loading: false,
  activeIdx: -1,
  offset: 0
};

async function fetchLyricsForTrack(track, force = false) {
  if (!track || (!force && track.videoId === lyricsState.videoId)) return;
  lyricsState.videoId = track.videoId;
  if (!force) {
    lyricsState.offset = 0;
    syncLyricsOffsetUI();
  }
  lyricsState.synced = [];
  lyricsState.plain = "";
  lyricsState.activeIdx = -1;
  lyricsState.loading = true;
  renderLyricsContainers();

  try {
    const params = new URLSearchParams({
      title: cleanTitle(track.title, track.artist),
      artist: track.artist || ""
    });
    const ytVid = track.resolvedId || track.videoId || "";
    if (ytVid && ytVid.length === 11 && !/^(sp_|js_|dz_|it_|bc_|sc_|local_)/.test(ytVid)) {
      params.set("videoId", ytVid);
    }
    if (track.durationSec) params.set("duration", String(track.durationSec));
    const r = await fetch(`${API}/api/lyrics?${params.toString()}`);
    const data = await r.json();
    if (lyricsState.videoId !== track.videoId) return;
    lyricsState.synced = data.synced || [];
    lyricsState.plain = data.plain || "";
  } catch (_) {
    // Keep empty cleanly
  } finally {
    lyricsState.loading = false;
    renderLyricsContainers();
  }
}

function renderLyricsContainers() {
  const containers = [
    document.getElementById("lyricsPanel"),
    document.getElementById("lyricsModalScroll")
  ].filter(Boolean);

  const cur = state.queue[state.currentIndex];
  if (cur) {
    const lmT = document.getElementById("lmTitle");
    const lmA = document.getElementById("lmArtist");
    if (lmT) lmT.textContent = cleanTitle(cur.title, cur.artist);
    if (lmA) lmA.textContent = cur.artist;
  }

  containers.forEach((box) => {
    box.innerHTML = "";
    if (lyricsState.loading) {
      box.innerHTML = `<div style="color:var(--text-sub); padding:24px 0;">Finding time-synced lyrics...</div>`;
      return;
    }
    if (lyricsState.synced.length > 0) {
      const frag = document.createDocumentFragment();
      lyricsState.synced.forEach((line, idx) => {
        const div = document.createElement("div");
        div.className = "lyric-line";
        div.dataset.idx = String(idx);
        div.textContent = line.text;
        div.onclick = () => {
          seekToSeconds(line.time);
        };
        frag.appendChild(div);
      });
      box.appendChild(frag);
      return;
    }
    if (lyricsState.plain) {
      const div = document.createElement("div");
      div.className = "lyric-plain";
      div.textContent = lyricsState.plain;
      box.appendChild(div);
      return;
    }
    box.innerHTML = `<div style="color:var(--text-sub); padding:24px 0;">No lyrics found for this track.</div>`;
  });
}

function updateActiveLyric(currentTime) {
  if (!lyricsState.synced.length) return;
  let idx = -1;
  for (let i = 0; i < lyricsState.synced.length; i++) {
    if (currentTime + (lyricsState.offset || 0) >= lyricsState.synced[i].time - 0.12) idx = i;
    else break;
  }
  if (idx === lyricsState.activeIdx) return;
  lyricsState.activeIdx = idx;

  [document.getElementById("lyricsPanel"), document.getElementById("lyricsModalScroll")].forEach((box) => {
    if (!box) return;
    const nodes = box.querySelectorAll(".lyric-line");
    nodes.forEach((node, i) => {
      node.classList.toggle("active", i === idx);
      node.classList.toggle("past", i < idx);
    });
    if (idx >= 0 && nodes[idx]) {
      const isVisible = box.offsetParent !== null;
      if (isVisible) {
        nodes[idx].scrollIntoView({ behavior: "smooth", block: "center" });
      }
    }
  });
}

// PLAYBACK ENGINE (Dual-Deck A/B YouTube IFrame Pre-Buffer + Local MP3)
// ------------------------------------------------------------------
const decks = {
  A: { player: null, ready: false, videoId: "", prebuffered: false, prebufferTimer: null, pending: null },
  B: { player: null, ready: false, videoId: "", prebuffered: false, prebufferTimer: null, pending: null }
};

let activeDeckKey = "A";
let activeEngine = "yt"; // "yt" | "local"
let isPlayingState = false;
let triedAltIds = new Set();
let altAttempts = 0;
let playSessionToken = 0;
let loadWatchdogTimer = null;

function setStatusNotice(text) {
  ["heroArtist", "cfDockArtist", "ocArtist"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  });
}

function clearLoadWatchdog() {
  if (loadWatchdogTimer) {
    clearTimeout(loadWatchdogTimer);
    loadWatchdogTimer = null;
  }
}

function startLoadWatchdog(token) {
  clearLoadWatchdog();
  loadWatchdogTimer = setTimeout(() => {
    if (token !== playSessionToken || activeEngine !== "yt") return;
    const d = getActiveDeck();
    let st = -1;
    let t = 0;
    try {
      if (d.ready && d.player) {
        st = d.player.getPlayerState();
        t = d.player.getCurrentTime() || 0;
      }
    } catch (_) {}
    // If after 5.5s it still hasn't started playing (stuck UNSTARTED/BUFFERING/CUED), swap to an embeddable upload
    if (st !== YT.PlayerState.PLAYING && t < 0.2) {
      handleYtEmbedError();
    }
  }, 5500);
}

function getActiveDeck() { return decks[activeDeckKey]; }
function getStandbyKey() { return activeDeckKey === "A" ? "B" : "A"; }
function getStandbyDeck() { return decks[getStandbyKey()]; }

function getTargetVolume() {
  return Math.round(Number(document.getElementById("cfVolBar")?.value || 0.9) * 100);
}

function forceSmallQuality(player) {
  try {
    if (player && typeof player.setPlaybackQuality === "function") {
      player.setPlaybackQuality("small");
    }
  } catch (_) {}
}

function createDeckPlayer(key, domId) {
  const deck = decks[key];
  deck.player = new YT.Player(domId, {
    width: "220",
    height: "220",
    playerVars: {
      autoplay: 0,
      controls: 0,
      disablekb: 1,
      fs: 0,
      iv_load_policy: 3,
      modestbranding: 1,
      playsinline: 1,
      rel: 0,
      origin: window.location.origin
    },
    events: {
      onReady: (ev) => {
        deck.ready = true;
        forceSmallQuality(ev.target);
        if (key === activeDeckKey) {
          ev.target.setVolume(getTargetVolume());
          ev.target.unMute();
        } else {
          ev.target.mute();
        }
        if (deck.pending) {
          const { videoId, autoPlay } = deck.pending;
          deck.pending = null;
          if (autoPlay) {
            ev.target.unMute();
            ev.target.setVolume(getTargetVolume());
            ev.target.loadVideoById({ videoId, suggestedQuality: "small" });
          } else {
            startStandbyPrebuffer(key, videoId);
          }
        }
      },
      onStateChange: (ev) => {
        const s = ev.data;
        // Standby deck silently pre-buffers then pauses at 0:00 so skip is instant
        if (key !== activeDeckKey) {
          if (s === YT.PlayerState.PLAYING) {
            try {
              ev.target.mute();
              ev.target.pauseVideo();
              ev.target.seekTo(0, true);
              deck.prebuffered = true;
              if (deck.prebufferTimer) {
                clearTimeout(deck.prebufferTimer);
                deck.prebufferTimer = null;
              }
            } catch (_) {}
          }
          return;
        }

        if (activeEngine !== "yt") return;
        if (s === YT.PlayerState.BUFFERING || s === YT.PlayerState.PLAYING) {
          forceSmallQuality(ev.target);
        }
        if (s === YT.PlayerState.PLAYING) {
          clearLoadWatchdog();
          isPlayingState = true;
          syncAllUI();
        } else if (s === YT.PlayerState.PAUSED) {
          isPlayingState = false;
          syncAllUI();
        } else if (s === YT.PlayerState.ENDED) {
          isPlayingState = false;
          onTrackFinished();
        }
      },
      onError: () => {
        if (key !== activeDeckKey) {
          // Standby deck hit an embed-blocked upcoming track — silently swap its ID before user skips!
          handleStandbyEmbedError(key);
          return;
        }
        if (activeEngine !== "yt") return;
        handleYtEmbedError();
      }
    }
  });
}

window.onYouTubeIframeAPIReady = function () {
  createDeckPlayer("A", "ytDeckA");
  createDeckPlayer("B", "ytDeckB");
};

function startStandbyPrebuffer(key, videoId) {
  const deck = decks[key];
  if (!videoId || /^(sp_|js_|dz_|it_|bc_|sc_)/.test(videoId)) return;
  if (deck.videoId === videoId && deck.prebuffered) return;

  deck.videoId = videoId;
  deck.prebuffered = false;
  if (deck.prebufferTimer) {
    clearTimeout(deck.prebufferTimer);
    deck.prebufferTimer = null;
  }

  if (!deck.ready || !deck.player) {
    deck.pending = { videoId, autoPlay: false };
    return;
  }

  try {
    deck.player.mute();
    deck.player.loadVideoById({ videoId, suggestedQuality: "small" });
    // Safety net: pause after 1.6s even if PLAYING event didn't fire yet
    deck.prebufferTimer = setTimeout(() => {
      if (key !== activeDeckKey && deck.player && !deck.prebuffered) {
        try {
          deck.player.mute();
          deck.player.pauseVideo();
          deck.player.seekTo(0, true);
          deck.prebuffered = true;
        } catch (_) {}
      }
    }, 1600);
  } catch (_) {}
}

async function handleStandbyEmbedError(key) {
  const deck = decks[key];
  if (!state.queue.length) return;
  const nextIdx = (state.currentIndex + 1) % state.queue.length;
  const nextTrack = state.queue[nextIdx];
  if (!nextTrack || nextTrack.localUrl || nextTrack.directUrl) return;
  const badId = deck.videoId;
  if (!badId || nextTrack._standbyFixed) return;
  nextTrack._standbyFixed = true;
  try {
    const params = new URLSearchParams({
      title: cleanTitle(nextTrack.title, nextTrack.artist),
      artist: nextTrack.artist || "",
      exclude: badId
    });
    const r = await fetch(`${API}/api/alt-video?${params.toString()}`);
    if (r.ok) {
      const d = await r.json();
      if (d.videoId && d.videoId !== badId) {
        nextTrack.resolvedId = d.videoId;
        if (key !== activeDeckKey) {
          startStandbyPrebuffer(key, d.videoId);
        }
      }
    }
  } catch (_) {}
}

async function prebufferUpcoming(currentIdx, token) {
  if (state.queue.length <= 1) return;

  // 1. Pre-resolve up to 3 upcoming Spotify (sp_...) tracks in a single concurrent batch
  const upcomingTracks = [];
  for (let step = 1; step <= Math.min(3, state.queue.length - 1); step++) {
    const t = state.queue[(currentIdx + step) % state.queue.length];
    if (t && !t.localUrl && !t.resolvedId && t.videoId.startsWith("sp_")) {
      upcomingTracks.push(t);
    }
  }

  if (upcomingTracks.length) {
    try {
      const r = await fetch(`${API}/api/resolve-batch`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          tracks: upcomingTracks.map(t => ({
            videoId: t.videoId,
            title: cleanTitle(t.title, t.artist),
            artist: t.artist || ""
          }))
        })
      });
      if (token !== playSessionToken) return;
      if (r.ok) {
        const data = await r.json();
        const map = data.resolved || {};
        upcomingTracks.forEach(t => {
          if (map[t.videoId]) t.resolvedId = map[t.videoId];
        });
      }
    } catch (_) {}
  }

  if (token !== playSessionToken) return;

  // 2. Pre-buffer the immediate next track on the standby deck
  const nextTrack = state.queue[(currentIdx + 1) % state.queue.length];
  if (!nextTrack || nextTrack.localUrl) return;
  const nextId = nextTrack.resolvedId || nextTrack.videoId;
  if (nextId && !/^(sp_|js_|dz_|it_|bc_|sc_)/.test(nextId)) {
    startStandbyPrebuffer(getStandbyKey(), nextId);
  }
}

async function handleYtEmbedError() {
  clearLoadWatchdog();
  const cur = state.queue[state.currentIndex];
  if (!cur) return;
  const token = playSessionToken;

  // Step 1: Try SoundCloud progressive MP3 if not already tried (covers indie/label-blocked tracks!)
  if (!cur._triedSoundCloud) {
    cur._triedSoundCloud = true;
    setStatusNotice(`${cur.artist} • Switching to SoundCloud stream...`);
    try {
      const params = new URLSearchParams({
        title: cleanTitle(cur.title, cur.artist),
        artist: cur.artist || ""
      });
      if (cur.durationSec) params.set("duration", String(cur.durationSec));
      const r = await fetch(`${API}/api/sc-audio?${params.toString()}`);
      if (token !== playSessionToken) return;
      if (r.ok) {
        const d = await r.json();
        if (d.directUrl) {
          cur.directUrl = d.directUrl;
          cur.fallbackUrl = "";
          cur._directSource = "soundcloud";
          if (d.thumbnail && d.thumbnail.startsWith("http") && (!cur.thumbnail || cur.thumbnail.includes("/assets/logo.png"))) {
            cur.thumbnail = d.thumbnail;
            cur.isLetterboxed = false;
          }
          playDirectUrl(d.directUrl, token);
          return;
        }
      }
    } catch (_) {}
  }

  // Step 2: Otherwise try verified embeddable YouTube alternatives
  if (altAttempts < 4) {
    altAttempts += 1;
    setStatusNotice(`${cur.artist} • Switching to playable source (${altAttempts}/4)...`);
    try {
      const params = new URLSearchParams({
        title: cleanTitle(cur.title, cur.artist),
        artist: cur.artist || "",
        exclude: Array.from(triedAltIds).join(",")
      });
      const r = await fetch(`${API}/api/alt-video?${params.toString()}`);
      if (token !== playSessionToken) return;
      if (r.ok) {
        const d = await r.json();
        if (d.videoId && !triedAltIds.has(d.videoId)) {
          triedAltIds.add(d.videoId);
          cur.resolvedId = d.videoId;
          loadIntoActiveDeck(d.videoId, token);
          return;
        }
      }
    } catch (_) {}
  }

  // NEVER auto-skip! Pause cleanly so user stays on their chosen song and tapping Play re-resolves cleanly.
  isPlayingState = false;
  cur._triedUniversal = false;
  cur._triedSoundCloud = false;
  cur._triedDirect = false;
  cur._needsRetry = true;
  syncAllUI();
  setStatusNotice(`${cur.artist} • Tap Play to retry`);
}

function loadIntoActiveDeck(videoId, token = playSessionToken) {
  const standbyKey = getStandbyKey();
  const standby = decks[standbyKey];
  const current = getActiveDeck();

  startLoadWatchdog(token);

  // Instant A/B Deck Swap ONLY if standby genuinely finished pre-buffering this exact track
  if (standby.ready && standby.player && standby.videoId === videoId && standby.prebuffered) {
    if (standby.prebufferTimer) {
      clearTimeout(standby.prebufferTimer);
      standby.prebufferTimer = null;
    }
    try {
      if (current.ready && current.player) {
        current.player.mute();
        current.player.pauseVideo();
      }
    } catch (_) {}

    activeDeckKey = standbyKey;
    const newActive = getActiveDeck();
    newActive.prebuffered = false;
    try {
      newActive.player.unMute();
      newActive.player.setVolume(getTargetVolume());
      forceSmallQuality(newActive.player);
      newActive.player.seekTo(0, true);
      newActive.player.playVideo();
    } catch (_) {}
    return;
  }

  // Standard load on active deck
  current.videoId = videoId;
  current.prebuffered = false;
  if (current.ready && current.player && typeof current.player.loadVideoById === "function") {
    try {
      current.player.unMute();
      current.player.setVolume(getTargetVolume());
      current.player.loadVideoById({ videoId, suggestedQuality: "small" });
    } catch (_) {}
  } else {
    current.pending = { videoId, autoPlay: true };
  }
}

function getCurrentTimeSec() {
  if (activeEngine === "local") return isFinite(audio.currentTime) ? audio.currentTime : 0;
  const d = getActiveDeck();
  if (d.ready && d.player && typeof d.player.getCurrentTime === "function") {
    const t = d.player.getCurrentTime();
    return isFinite(t) ? t : 0;
  }
  return 0;
}

function getDurationSec() {
  if (activeEngine === "local") return isFinite(audio.duration) ? audio.duration : 0;
  const d = getActiveDeck();
  if (d.ready && d.player && typeof d.player.getDuration === "function") {
    const dur = d.player.getDuration();
    return isFinite(dur) ? dur : 0;
  }
  return 0;
}

function seekToSeconds(sec) {
  if (!isFinite(sec) || sec < 0) return;
  if (activeEngine === "local") {
    if (isFinite(audio.duration)) {
      audio.currentTime = sec;
      if (audio.paused) audio.play().catch(() => {});
    }
  } else {
    const d = getActiveDeck();
    if (d.ready && d.player && typeof d.player.seekTo === "function") {
      d.player.seekTo(sec, true);
      if (!isPlayingState) d.player.playVideo();
    }
  }
}

function playQueue(tracks, idx = 0) {
  if (!tracks.length) return;
  state.queue = tracks;
  playIndex(idx);
}

function playDirectUrl(url, token = playSessionToken) {
  clearLoadWatchdog();
  activeEngine = "local";
  if (url && /^https?:\/\//i.test(url) && !url.startsWith(API)) {
    url = `${API}/api/proxy-audio?url=${encodeURIComponent(url)}`;
  }
  ["A", "B"].forEach(k => {
    if (decks[k].ready && decks[k].player) {
      try { decks[k].player.pauseVideo(); } catch (_) {}
    }
  });
  audio.pause();
  audio.muted = false;
  if (audio.volume === 0) audio.volume = 0.9;
  audio.src = url;
  audio.load();
  isPlayingState = true;
  audio.play().catch(() => {});
  syncAllUI();
}

async function playIndex(idx) {
  if (idx < 0 || idx >= state.queue.length) return;
  state.currentIndex = idx;
  const track = state.queue[idx];
  const token = ++playSessionToken;

  const _tkKey = `${cleanTitle(track.title, track.artist).toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 26)}|${(track.artist || "").toLowerCase().split(",")[0].replace(/[^a-z0-9]/g, "").slice(0, 16)}`;
  state.history = state.history.filter(h => {
    if (h.videoId === track.videoId) return false;
    const hk = `${cleanTitle(h.title, h.artist).toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 26)}|${(h.artist || "").toLowerCase().split(",")[0].replace(/[^a-z0-9]/g, "").slice(0, 16)}`;
    return hk !== _tkKey;
  });
  state.history.unshift(track);
  saveState();

  fetchLyricsForTrack(track);

  if (track.localUrl || track.directUrl) {
    playDirectUrl(track.localUrl || track.directUrl, token);
    // Still pre-buffer upcoming track in background
    setTimeout(() => {
      if (token === playSessionToken) prebufferUpcoming(idx, token);
    }, 350);
    return;
  }

  activeEngine = "yt";
  audio.pause();
  audio.removeAttribute("src");
  triedAltIds = new Set();
  altAttempts = 0;
  track._triedUniversal = false;
  track._triedSoundCloud = false;
  track._triedDirect = false;
  isPlayingState = true;
  syncAllUI();

  // V10 Universal 4-Tier Resolver (JioSaavn 320k -> Direct YT InnerTube/Piped -> SoundCloud MP3 -> IFrame)
  let targetId = track.resolvedId || track.videoId;
  if (!track._triedUniversal) {
    track._triedUniversal = true;
    setStatusNotice(`${track.artist} • Loading stream...`);
    try {
      const params = new URLSearchParams({
        videoId: targetId || "",
        title: cleanTitle(track.title, track.artist),
        artist: track.artist || ""
      });
      if (track.durationSec) params.set("duration", String(track.durationSec));
      const r = await fetch(`${API}/api/resolve-stream?${params.toString()}`);
      if (token !== playSessionToken) return;
      if (r.ok) {
        const d = await r.json();
        if (d.thumbnail && d.thumbnail.startsWith("http") && (!track.thumbnail || track.thumbnail.includes("/assets/logo.png"))) {
          track.thumbnail = d.thumbnail;
          track.isLetterboxed = (d.source === "youtube");
          saveState();
        }
        if (d.videoId && !d.videoId.startsWith("sp_") && !d.videoId.startsWith("js_")) {
          track.resolvedId = d.videoId;
          targetId = d.videoId;
        }
        if (d.language) track.language = d.language;
        if (d.mode === "direct" && d.directUrl) {
          const finalUrl = d.directUrl.startsWith("/") ? `${API}${d.directUrl}` : d.directUrl;
          track.directUrl = finalUrl;
          track.fallbackUrl = d.fallbackUrl || "";
          track._directSource = d.source || "direct";
          playDirectUrl(finalUrl, token);
          setTimeout(() => {
            if (token === playSessionToken) prebufferUpcoming(idx, token);
          }, 350);
          return;
        }
      }
    } catch (_) {}
  }

  if (/^(sp_|js_|dz_|it_|bc_|sc_)/.test(targetId)) {
    handleYtEmbedError();
    return;
  }

  triedAltIds.add(targetId);
  loadIntoActiveDeck(targetId, token);
  syncAllUI();

  // Pre-resolve upcoming Spotify tracks & pre-buffer next track on standby deck
  setTimeout(() => {
    if (token === playSessionToken) prebufferUpcoming(idx, token);
  }, 350);
}

function togglePlay() {
  if (!state.queue.length) return;
  const curTrack = state.queue[state.currentIndex];
  if (curTrack && curTrack._needsRetry) {
    curTrack._needsRetry = false;
    delete curTrack.directUrl;
    delete curTrack.fallbackUrl;
    playIndex(state.currentIndex);
    return;
  }
  if (activeEngine === "local") {
    if (!audio.src) { playIndex(state.currentIndex); return; }
    if (audio.paused) audio.play().catch(() => {});
    else audio.pause();
    syncAllUI();
    return;
  }
  const d = getActiveDeck();
  if (!d.videoId) {
    playIndex(state.currentIndex);
    return;
  }
  if (d.ready && d.player && typeof d.player.getPlayerState === "function") {
    const st = d.player.getPlayerState();
    if (st === YT.PlayerState.PLAYING) {
      d.player.pauseVideo();
      isPlayingState = false;
    } else {
      d.player.unMute();
      d.player.setVolume(getTargetVolume());
      d.player.playVideo();
      isPlayingState = true;
    }
    syncAllUI();
  }
}

function playNext() {
  if (!state.queue.length) return;
  playIndex((state.currentIndex + 1) % state.queue.length);
}

function playPrev() {
  if (!state.queue.length) return;
  playIndex((state.currentIndex - 1 + state.queue.length) % state.queue.length);
}

audio.addEventListener("play", () => { if (activeEngine === "local") { isPlayingState = true; syncAllUI(); } });
audio.addEventListener("pause", () => { if (activeEngine === "local") { isPlayingState = false; syncAllUI(); } });
audio.addEventListener("ended", () => { if (activeEngine === "local") onTrackFinished(); });
audio.addEventListener("error", () => {
  if (activeEngine !== "local") return;
  const cur = state.queue[state.currentIndex];
  if (!cur || cur.localUrl) return;
  // First try the 160kbps/96kbps fallback URL if 320kbps wasn't available on CDN
  if (cur.fallbackUrl && cur.fallbackUrl !== audio.src) {
    const fb = cur.fallbackUrl;
    cur.fallbackUrl = "";
    cur.directUrl = fb;
    playDirectUrl(fb, playSessionToken);
    return;
  }
  // Direct stream failed — try SoundCloud first (unless it WAS SoundCloud), then YouTube IFrame
  const failedSrc = cur._directSource || "";
  cur.directUrl = "";
  cur._triedDirect = true;
  if (failedSrc === "soundcloud") cur._triedSoundCloud = true;
  activeEngine = "yt";
  if (!cur._triedSoundCloud) {
    handleYtEmbedError();
    return;
  }
  const ytId = cur.resolvedId || cur.videoId || "";
  if (ytId && !/^(sp_|js_|dz_|it_|bc_|sc_)/.test(ytId)) {
    triedAltIds.add(ytId);
    loadIntoActiveDeck(ytId, playSessionToken);
  } else {
    handleYtEmbedError();
  }
});

function updateProgressUI() {
  const cur = getCurrentTimeSec();
  const dur = getDurationSec();
  if (dur > 0) {
    const pct = Math.min(100, Math.max(0, (cur / dur) * 100));
    document.getElementById("spSeekBar").value = pct;
    document.getElementById("cfSeekBar").value = pct;
    document.getElementById("ocSeek").value = pct;
    document.getElementById("spCurTime").textContent = fmtTime(cur);
    document.getElementById("spDurTime").textContent = fmtTime(dur);
    document.getElementById("ocCur").textContent = fmtTime(cur);
    document.getElementById("ocDur").textContent = fmtTime(dur);
    updateActiveLyric(cur);
  }
}

audio.addEventListener("timeupdate", () => { if (activeEngine === "local") updateProgressUI(); });
setInterval(() => { if (activeEngine === "yt" && isPlayingState) updateProgressUI(); }, 150);

["spSeekBar", "cfSeekBar", "ocSeek"].forEach(id => {
  document.getElementById(id).addEventListener("input", (e) => {
    const dur = getDurationSec();
    if (dur > 0) {
      seekToSeconds((Number(e.target.value) / 100) * dur);
    }
  });
});

document.getElementById("cfVolBar").addEventListener("input", (e) => {
  const val = Number(e.target.value);
  audio.volume = val;
  const d = getActiveDeck();
  if (d.ready && d.player && typeof d.player.setVolume === "function") {
    d.player.setVolume(Math.round(val * 100));
    if (val > 0) d.player.unMute();
  }
});

window.addEventListener("keydown", (e) => {
  if (e.target.tagName === "INPUT") return;
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  else if (e.code === "ArrowRight") playNext();
  else if (e.code === "ArrowLeft") playPrev();
  else if (e.key === "f" || e.key === "F") toggleExpandWindow();
});

// ------------------------------------------------------------------
// ALBUMS: FETCH & DETAIL VIEW
// ------------------------------------------------------------------
async function openAlbum(album) {
  const detailSec = document.getElementById("albumDetailSection");
  detailSec.style.display = "block";
  const rightCol = document.querySelector(".spatial-col-right");
  if (rightCol) rightCol.scrollTo({ top: 0, behavior: "smooth" });
  detailSec.innerHTML = `<div style="padding:20px; text-align:center; color:var(--text-sub);">Loading "${escapeHtml(album.title)}"...</div>`;
  try {
    const r = await fetch(`${API}/api/album/${encodeURIComponent(album.albumId)}`);
    const data = await r.json();
    state.activeAlbum = { ...album, ...data };
    renderAlbumDetail();
  } catch (_) {
    detailSec.innerHTML = `<div style="padding:20px; text-align:center; color:var(--text-sub);">Could not load album tracks.</div>`;
  }
}

function renderAlbumDetail() {
  const detailSec = document.getElementById("albumDetailSection");
  const alb = state.activeAlbum;
  if (!alb) {
    detailSec.style.display = "none";
    return;
  }
  const tracks = alb.tracks || [];
  const cropCls = alb.isSquare ? "" : "crop-yt";

  detailSec.style.display = "block";
  detailSec.innerHTML = `
    <div class="album-detail-header">
      <div class="album-detail-art">
        <img class="${cropCls}" src="${alb.thumbnail || '/assets/logo.png'}" alt="" />
      </div>
      <div style="flex:1; min-width:0;">
        <span class="hero-badge">Album ${alb.year ? "• " + escapeHtml(alb.year) : ""}</span>
        <div class="hero-title" style="font-size:1.5rem;">${escapeHtml(alb.title)}</div>
        <div class="hero-sub">${escapeHtml(alb.artist)} • ${tracks.length} tracks</div>
        <div class="hero-actions" style="margin-top:12px;">
          <button id="playAlbumBtn" class="btn-accent">▶ Play Album</button>
          <button id="closeAlbumBtn" class="btn-glass">← Back</button>
        </div>
      </div>
    </div>
    <div id="albumTracksList" style="margin-top:12px;"></div>
  `;

  document.getElementById("playAlbumBtn").onclick = () => {
    if (tracks.length) playQueue(tracks, 0);
  };
  document.getElementById("closeAlbumBtn").onclick = () => {
    state.activeAlbum = null;
    detailSec.style.display = "none";
  };

  const listEl = document.getElementById("albumTracksList");
  tracks.forEach((t, i) => {
    const row = document.createElement("div");
    row.className = "album-track-row";
    row.innerHTML = `
      <span class="time-mono" style="width:24px; text-align:center;">${i + 1}</span>
      <div style="flex:1; min-width:0;">
        <div style="font-family:var(--font-display); font-size:0.86rem; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
        <div style="font-size:0.72rem; color:var(--text-sub);">${escapeHtml(t.artist)}</div>
      </div>
      <span class="time-mono">${escapeHtml(t.duration || "--:--")}</span>
      <button class="row-dl-btn" title="Download 320kbps">⬇</button>
    `;
    row.querySelector(".row-dl-btn").onclick = (ev) => {
      ev.stopPropagation();
      downloadTrack(t);
    };
    row.onclick = () => playQueue(tracks, i);
    listEl.appendChild(row);
  });
}

// ------------------------------------------------------------------
// RENDER ALL 3 MODES
// ------------------------------------------------------------------
function syncAllUI() {
  const cur = state.queue[state.currentIndex];
  const playing = isPlayingState;

  if (cur && cur.thumbnail) {
    ambientBg.style.backgroundImage = `url('${cur.thumbnail}')`;
    adaptThemeToArt(cur.thumbnail);
  }

  // 1. Spatial Hero
  if (cur) {
    const imgEl = document.getElementById("heroImg");
    imgEl.src = cur.thumbnail || "/assets/logo.png";
    imgEl.className = "hero-banner-bg " + (cur.isLetterboxed !== false ? "crop-yt" : "");
    document.getElementById("heroTitle").textContent = cleanTitle(cur.title, cur.artist);
    document.getElementById("heroArtist").textContent = cur.artist;
    document.getElementById("heroPlayBtn").textContent = playing ? "❚❚ Pause" : "▶ Play";
    document.getElementById("heroLikeBtn").textContent = isLiked(cur.videoId) ? "♥ Saved" : "♡ Save";
  }

  // Left Column: Up Next
  const upNext = document.getElementById("upNextCards");
  upNext.innerHTML = "";
  const upCount = state.expandedQueue ? 8 : 2;
  document.getElementById("expandQueueBtn").textContent = state.expandedQueue ? "Show less" : "See all";
  state.queue.slice(0, upCount).forEach((t, i) => {
    const c = document.createElement("div");
    c.className = "mini-feature-card" + (cur && t.videoId === cur.videoId ? " active-playing" : "");
    c.innerHTML = `
      <img data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
      <div class="mini-feature-overlay">
        <div style="min-width:0; flex:1;">
          <div style="font-family:var(--font-display); font-size:0.82rem; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
          <div style="font-size:0.7rem; opacity:0.76;">${escapeHtml(t.artist)}</div>
        </div>
        <span style="color:var(--dyn-accent); font-size:0.9rem;">▶</span>
      </div>`;
    c.onclick = () => playIndex(i);
    upNext.appendChild(c);
  });

  // Left Column: Continue Listening
  const cont = document.getElementById("continueList");
  cont.innerHTML = "";
  (state.history.length ? state.history : state.queue).slice(0, 6).forEach((t, i) => {
    const r = document.createElement("div");
    r.className = "continue-row" + (cur && t.videoId === cur.videoId ? " active-playing" : "");
    r.innerHTML = `
      <div class="thumb-wrap">
        <img data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
      </div>
      <div style="flex:1; min-width:0;">
        <div style="font-family:var(--font-display); font-size:0.8rem; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
        <div style="font-size:0.68rem; color:var(--text-sub);">${escapeHtml(t.artist)}</div>
      </div>`;
    r.onclick = () => playQueue(state.history.length ? state.history : state.queue, i);
    cont.appendChild(r);
  });

  // Right Column Grid (Albums vs Tracks)
  const lyricsSec = document.getElementById("lyricsSection");
  const importSec = document.getElementById("importSection");
  const sleeveSec = document.getElementById("sleeveSection");
  const mainGridSec = document.getElementById("mainGridSection");
  if (state.view === "lyrics") {
    lyricsSec.style.display = "block";
    importSec.style.display = "none";
    if (sleeveSec) sleeveSec.style.display = "none";
    mainGridSec.style.display = "none";
    if (cur && lyricsState.videoId !== cur.videoId) fetchLyricsForTrack(cur);
  } else if (state.view === "import") {
    lyricsSec.style.display = "none";
    importSec.style.display = "block";
    if (sleeveSec) sleeveSec.style.display = "none";
    mainGridSec.style.display = "none";
    renderImportedPlaylists();
  } else if (state.view === "sleeves") {
    lyricsSec.style.display = "none";
    importSec.style.display = "none";
    if (sleeveSec) sleeveSec.style.display = "block";
    mainGridSec.style.display = "none";
  } else {
    lyricsSec.style.display = "none";
    importSec.style.display = "none";
    if (sleeveSec) sleeveSec.style.display = "none";
    mainGridSec.style.display = "block";
  }

  renderRecommendedArtists();
  const grid = document.getElementById("posterGrid");
  const heading = document.getElementById("gridHeading");
  const expandGridBtn = document.getElementById("toggleExpandGridBtn");
  expandGridBtn.textContent = state.expandedGrid ? "Show less" : "Show more";
  grid.innerHTML = "";

  const maxCards = state.expandedGrid ? 16 : 8;

  if (state.view === "albums") {
    heading.textContent = `Albums (${state.albums.length})`;
    if (!state.albums.length) {
      grid.innerHTML = `<div style="grid-column:1/-1; padding:24px; text-align:center; color:var(--text-sub);">Search an artist or album name above to browse albums.</div>`;
    } else {
      state.albums.slice(0, maxCards).forEach((alb) => {
        const card = document.createElement("div");
        card.className = "poster-card";
        card.innerHTML = `
          <img loading="lazy" class="${alb.isSquare ? '' : 'crop-yt'}" src="${alb.thumbnail || '/assets/logo.png'}" alt="" />
          <div class="poster-overlay">
            <div class="poster-title">${escapeHtml(alb.title)}</div>
            <div class="poster-sub">${escapeHtml(alb.artist)}${alb.year ? ' • ' + escapeHtml(alb.year) : ''}</div>
          </div>`;
        card.onclick = () => openAlbum(alb);
        grid.appendChild(card);
      });
    }
  } else {
    const list = state.view === "liked"
      ? state.liked
      : (state.view === "downloads"
        ? state.downloads
        : (state.view === "search"
          ? state.searchResults
          : (state.view === "blend"
            ? state.queue
            : (state.recommendations.length ? state.recommendations : state.queue))));
    heading.textContent = state.view === "liked"
      ? `Liked Songs (${state.liked.length})`
      : (state.view === "downloads"
        ? `Downloads (${state.downloads.length})`
        : (state.view === "search"
          ? `Search: "${state.searchQuery}" (${state.searchResults.length})`
          : (state.view === "blend" ? "Blended Mix" : "Recommended for you")));
    const refBtn = document.getElementById("refreshRecsBtn");
    if (refBtn) refBtn.style.display = state.view === "discover" ? "inline-block" : "none";

    if (!list.length) {
      const emptyMsg = state.view === "downloads"
        ? "No downloaded songs yet. Tap ⬇ on any track to save it."
        : (state.view === "liked"
          ? "No liked songs yet. Tap ♡ on any track to save it."
          : (state.view === "search" ? `No results found for "${escapeHtml(state.searchQuery)}".` : "Loading your personalized mix..."));
      grid.innerHTML = `<div style="grid-column:1/-1; padding:24px; text-align:center; color:var(--text-sub); font-size:0.86rem;">${emptyMsg}</div>`;
    } else {
      list.slice(0, maxCards).forEach((t, i) => {
        const card = document.createElement("div");
        card.className = "poster-card" + (cur && t.videoId === cur.videoId ? " active-playing" : "");
        card.innerHTML = `
          <div class="card-quick-actions">
            <button class="card-mini-btn card-dl-btn" title="Download 320kbps">⬇</button>
            <button class="card-mini-btn card-like-btn" title="Save">${isLiked(t.videoId) ? "♥" : "♡"}</button>
          </div>
          <img loading="lazy" data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
          <div class="poster-overlay">
            <div class="poster-title">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
            <div class="poster-sub">${escapeHtml(t.artist)}</div>
          </div>`;
        card.querySelector(".card-dl-btn").onclick = (ev) => {
          ev.stopPropagation();
          downloadTrack(t);
        };
        card.querySelector(".card-like-btn").onclick = (ev) => {
          ev.stopPropagation();
          toggleLike(t);
        };
        card.onclick = () => playQueue(list, i);
        grid.appendChild(card);
      });
    }
  }

  // 2. CoverFlow Stage
  const cfStage = document.getElementById("cfStage");
  cfStage.innerHTML = "";
  const total = state.queue.length;
  if (total > 0) {
    [-2, -1, 0, 1, 2].forEach(offset => {
      if (total === 1 && offset !== 0) return;
      if (total === 2 && Math.abs(offset) > 1) return;
      const idx = (state.currentIndex + offset + total * 10) % total;
      const t = state.queue[idx];
      const abs = Math.abs(offset);
      const p = document.createElement("div");
      p.className = "cf-poster" + (offset === 0 ? " center" : "");
      const stepX = Math.min(235, Math.max(155, Math.round(window.innerWidth * 0.175)));
      p.style.transform = `translate3d(${offset * stepX}px, 0, ${-abs * 130}px) scale(${offset === 0 ? 1 : (abs === 1 ? 0.84 : 0.68)}) rotateY(${offset * -16}deg)`;
      p.style.opacity = offset === 0 ? 1 : (abs === 1 ? 0.85 : 0.56);
      p.style.zIndex = 10 - abs;
      p.innerHTML = `
        <img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
        <div class="cf-poster-caption">
          <div class="cf-poster-title">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
          <div class="cf-poster-artist">${escapeHtml(t.artist)}</div>
        </div>`;
      p.onclick = () => (offset === 0 ? togglePlay() : playIndex(idx));
      cfStage.appendChild(p);
    });
  }

  document.getElementById("cfPlayBtn").textContent = playing ? "❚❚" : "▶";
  if (cur) {
    const cfImg = document.getElementById("cfDockArt");
    cfImg.src = cur.thumbnail || "/assets/logo.png";
    cfImg.className = cur.isLetterboxed !== false ? "crop-yt" : "";
    document.getElementById("cfDockTitle").textContent = cleanTitle(cur.title, cur.artist);
    document.getElementById("cfDockArtist").textContent = cur.artist;
    document.getElementById("cfLikeBtn").textContent = isLiked(cur.videoId) ? "♥" : "♡";
  }

  // 3. Focus Card
  document.getElementById("ocPlay").textContent = playing ? "❚❚" : "▶";
  if (cur) {
    const ocImg = document.getElementById("ocArt");
    ocImg.src = cur.thumbnail || "/assets/logo.png";
    ocImg.className = cur.isLetterboxed !== false ? "crop-yt" : "";
    document.getElementById("ocTitle").textContent = cleanTitle(cur.title, cur.artist);
    document.getElementById("ocArtist").textContent = cur.artist;
    document.getElementById("ocLikeCheck").style.opacity = isLiked(cur.videoId) ? "1" : "0.4";
    document.getElementById("ocFollowBtn").textContent = isFollowed(cur.artist) ? "✓ Following" : "+ Follow";
  }
}

// ------------------------------------------------------------------
// SEARCH (FETCHES BOTH TRACKS AND ALBUMS IN PARALLEL)
// ------------------------------------------------------------------
let searchReqToken = 0;

async function runSearch(q) {
  const clean = q.trim();
  if (!clean) return;
  const reqId = ++searchReqToken;
  state.activeAlbum = null;
  document.getElementById("albumDetailSection").style.display = "none";
  state.searchQuery = clean;

  if (state.view !== "albums") {
    state.view = "search";
    document.querySelectorAll(".tab-pill, .rail-btn").forEach(b => b.classList.remove("active"));
    const gh = document.getElementById("gridHeading");
    if (gh) gh.textContent = `Searching "${clean}"...`;
  }

  // Fire albums fetch completely in background so audio starts immediately
  fetch(`${API}/api/albums?q=${encodeURIComponent(clean)}`)
    .then(r => r.json())
    .then(albumRes => {
      if (reqId !== searchReqToken) return;
      if (albumRes.albums && albumRes.albums.length) {
        state.albums = albumRes.albums;
        if (state.view === "albums") syncAllUI();
      }
    })
    .catch(() => {});

  try {
    const trackRes = await fetch(`${API}/api/search?q=${encodeURIComponent(clean)}`)
      .then(r => r.json())
      .catch(() => ({ tracks: [] }));
    if (reqId !== searchReqToken) return;
    state.searchResults = trackRes.tracks || [];
    // NEVER auto-play on search — let the user pick which song to play without interrupting current audio!
    syncAllUI();
    if (state.mode !== "spatial") {
      openSearchResultsModal(clean, state.searchResults);
    }
  } catch (_) {
    if (reqId === searchReqToken) syncAllUI();
  }
}

document.getElementById("spatialSearchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch(document.getElementById("spatialSearchInput").value);
});
document.getElementById("cfSearchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch(document.getElementById("cfSearchInput").value);
});

async function runBlendPrompt() {
  const a = prompt("First singer to blend:", "The Weeknd");
  if (!a) return;
  const b = prompt("Second singer to blend:", "Seedhe Maut");
  if (!b) return;
  try {
    const [rA, rB] = await Promise.all([
      fetch(`${API}/api/search?q=${encodeURIComponent(a + " songs")}`).then(r => r.json()),
      fetch(`${API}/api/search?q=${encodeURIComponent(b + " songs")}`).then(r => r.json())
    ]);
    const la = rA.tracks || [], lb = rB.tracks || [], mix = [];
    for (let i = 0; i < Math.max(la.length, lb.length) && mix.length < 14; i++) {
      if (la[i]) mix.push(la[i]);
      if (lb[i]) mix.push(lb[i]);
    }
    if (mix.length) {
      state.view = "blend";
      state.activeAlbum = null;
      document.getElementById("albumDetailSection").style.display = "none";
      playQueue(mix, 0);
    }
  } catch (_) {}
}

// Wire Navigation & Controls
document.querySelectorAll("[data-view]").forEach(btn => {
  btn.addEventListener("click", () => {
    const v = btn.dataset.view;
    if (v === "blend") { runBlendPrompt(); return; }
    state.view = v;
    if (v !== "albums") {
      state.activeAlbum = null;
      document.getElementById("albumDetailSection").style.display = "none";
    }
    document.querySelectorAll(".tab-pill, .rail-btn").forEach(b => b.classList.toggle("active", b.dataset.view === v));
    syncAllUI();
  });
});

document.getElementById("expandBtn").onclick = toggleExpandWindow;
document.getElementById("railExpand").onclick = toggleExpandWindow;
document.getElementById("toggleExpandGridBtn").onclick = () => { state.expandedGrid = !state.expandedGrid; syncAllUI(); };
document.getElementById("expandQueueBtn").onclick = () => { state.expandedQueue = !state.expandedQueue; syncAllUI(); };

document.getElementById("railCoverFlow").onclick = () => setMode("coverflow");
document.getElementById("switchCoverFlowBtn").onclick = () => setMode("coverflow");
document.getElementById("railOcean").onclick = () => setMode("ocean");
document.getElementById("switchOceanBtn").onclick = () => setMode("ocean");
document.getElementById("cfToSpatial").onclick = () => setMode("spatial");
document.getElementById("cfToOcean").onclick = () => setMode("ocean");
document.getElementById("ocToSpatial").onclick = () => setMode("spatial");
document.getElementById("ocToCoverFlow").onclick = () => setMode("coverflow");
document.getElementById("ocQuickSearch").onclick = () => {
  const q = prompt("Search song or album:");
  if (q) runSearch(q);
};

document.getElementById("heroPlayBtn").onclick = togglePlay;

document.getElementById("heroLyricsBtn").onclick = () => {
  state.view = state.view === "lyrics" ? "discover" : "lyrics";
  document.querySelectorAll(".tab-pill, .rail-btn").forEach(b => b.classList.toggle("active", b.dataset.view === state.view));
  syncAllUI();
};

const lyricsModal = document.getElementById("lyricsModal");
function openLyricsModal() {
  const cur = state.queue[state.currentIndex];
  if (cur && lyricsState.videoId !== cur.videoId) fetchLyricsForTrack(cur);
  lyricsModal.classList.add("open");
  updateActiveLyric(getCurrentTimeSec());
}
document.getElementById("cfLyricsBtn").onclick = openLyricsModal;
document.getElementById("ocLyricsBtn").onclick = openLyricsModal;
document.getElementById("closeLyricsModal").onclick = () => lyricsModal.classList.remove("open");
lyricsModal.addEventListener("click", (e) => {
  if (e.target === lyricsModal) lyricsModal.classList.remove("open");
});

document.getElementById("heroNextBtn").onclick = playNext;
document.getElementById("heroLikeBtn").onclick = () => toggleLike(state.queue[state.currentIndex]);

document.getElementById("cfPlayBtn").onclick = togglePlay;
document.getElementById("cfPrevBtn").onclick = playPrev;
document.getElementById("cfNextBtn").onclick = playNext;
document.getElementById("cfPrevTop").onclick = playPrev;
document.getElementById("cfNextTop").onclick = playNext;
document.getElementById("cfLikeBtn").onclick = () => toggleLike(state.queue[state.currentIndex]);

document.getElementById("ocPlay").onclick = togglePlay;
document.getElementById("ocPrev").onclick = playPrev;
document.getElementById("ocNext").onclick = playNext;
document.getElementById("ocLikeCheck").onclick = () => toggleLike(state.queue[state.currentIndex]);
document.getElementById("ocFollowBtn").onclick = () => toggleFollow(state.queue[state.currentIndex]?.artist);

document.getElementById("loadMp3Trigger").onclick = () => document.getElementById("localMp3Input").click();
document.getElementById("localMp3Input").addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  const tracks = files.map((file, i) => ({
    videoId: `local_${Date.now()}_${i}`,
    title: file.name.replace(/\.[^/.]+$/, ""),
    artist: "Device",
    duration: "MP3",
    thumbnail: "/assets/logo.png",
    isLetterboxed: false,
    localUrl: URL.createObjectURL(file)
  }));
  playQueue(tracks, 0);
});


// ------------------------------------------------------------------
// SPOTIFY & YOUTUBE MUSIC IMPORTER
// ------------------------------------------------------------------
function renderImportedPlaylists() {
  const grid = document.getElementById("importedGrid");
  const head = document.getElementById("importedHeading");
  if (!grid) return;
  head.textContent = `Imported Playlists (${state.importedPlaylists.length})`;
  grid.innerHTML = "";

  if (!state.importedPlaylists.length) {
    grid.innerHTML = `<div style="grid-column:1/-1; padding:24px; text-align:center; color:var(--text-sub); font-size:0.84rem;">No playlists imported yet. Paste a Spotify or YouTube Music link above.</div>`;
    return;
  }

  state.importedPlaylists.forEach((pl) => {
    const card = document.createElement("div");
    card.className = "poster-card";
    const srcCls = pl.source === "Spotify" ? "spotify" : "ytmusic";
    card.innerHTML = `
      <span class="source-tag ${srcCls}">${escapeHtml(pl.source)}</span>
      <img loading="lazy" class="${pl.isSquare ? '' : 'crop-yt'}" src="${pl.thumbnail || '/assets/logo.png'}" alt="" />
      <div class="poster-overlay">
        <div class="poster-title">${escapeHtml(pl.name)}</div>
        <div class="poster-sub">${pl.tracks.length} tracks</div>
      </div>`;
    card.onclick = () => {
      state.activeAlbum = {
        title: pl.name,
        artist: `${pl.source} Import`,
        year: `${pl.tracks.length} tracks`,
        thumbnail: pl.thumbnail,
        isSquare: pl.isSquare,
        tracks: pl.tracks
      };
      renderAlbumDetail();
    };
    grid.appendChild(card);
  });
}

document.getElementById("importForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("importUrlInput");
  const statusEl = document.getElementById("importStatus");
  const btn = document.getElementById("importSubmitBtn");
  const url = inp.value.trim();
  if (!url) return;

  btn.disabled = true;
  btn.textContent = "Importing...";
  statusEl.className = "import-status";
  statusEl.textContent = "Fetching playlist tracks...";

  try {
    const r = await fetch(`${API}/api/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url })
    });
    const data = await r.json();
    if (!r.ok) {
      throw new Error(data.detail || "Import failed");
    }

    // Save or replace existing import with same ID
    state.importedPlaylists = state.importedPlaylists.filter(p => p.id !== data.id);
    state.importedPlaylists.unshift(data);
    saveState();

    inp.value = "";
    statusEl.className = "import-status ok";
    statusEl.textContent = `Imported "${data.name}" (${data.tracks.length} tracks from ${data.source})`;
    renderImportedPlaylists();

    // Open the imported playlist tracklist right away
    state.activeAlbum = {
      title: data.name,
      artist: `${data.source} Import`,
      year: `${data.tracks.length} tracks`,
      thumbnail: data.thumbnail,
      isSquare: data.isSquare,
      tracks: data.tracks
    };
    renderAlbumDetail();
  } catch (err) {
    statusEl.className = "import-status err";
    statusEl.textContent = err.message || "Could not import that link.";
  } finally {
    btn.disabled = false;
    btn.textContent = "Import";
  }
});


// Search Results Modal for CoverFlow & Focus modes (lets user pick a track without interrupting playback)
const searchModal = document.getElementById("searchModal");
function openSearchResultsModal(query, tracks) {
  if (!searchModal) return;
  const titleEl = document.getElementById("smTitle");
  const listEl = document.getElementById("searchModalList");
  if (titleEl) titleEl.textContent = `Search: "${query}" (${tracks.length})`;
  listEl.innerHTML = "";
  if (!tracks.length) {
    listEl.innerHTML = `<div style="color:var(--text-sub); padding:24px 0; text-align:center;">No songs found for "${escapeHtml(query)}".</div>`;
  } else {
    tracks.forEach((t, i) => {
      const row = document.createElement("div");
      row.className = "album-track-row";
      row.innerHTML = `
        <div class="thumb-wrap"><img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" /></div>
        <div style="flex:1; min-width:0;">
          <div style="font-family:var(--font-display); font-size:0.86rem; font-weight:700; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
          <div style="font-size:0.72rem; color:var(--text-sub); white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(t.artist)}</div>
        </div>
        <span class="time-mono">${escapeHtml(t.duration || "--:--")}</span>
        <button class="row-dl-btn" title="Download 320kbps">⬇</button>
      `;
      row.querySelector(".row-dl-btn").onclick = (ev) => {
        ev.stopPropagation();
        downloadTrack(t);
      };
      row.onclick = () => {
        searchModal.classList.remove("open");
        playQueue(tracks, i);
      };
      listEl.appendChild(row);
    });
  }
  searchModal.classList.add("open");
}

if (searchModal) {
  document.getElementById("closeSearchModal").onclick = () => searchModal.classList.remove("open");
  searchModal.addEventListener("click", (e) => {
    if (e.target === searchModal) searchModal.classList.remove("open");
  });
}

document.getElementById("heroDownloadBtn").onclick = () => downloadTrack(state.queue[state.currentIndex]);
document.getElementById("cfDownloadBtn").onclick = () => downloadTrack(state.queue[state.currentIndex]);
document.getElementById("ocDownloadBtn").onclick = () => downloadTrack(state.queue[state.currentIndex]);
document.getElementById("refreshRecsBtn").onclick = () => loadHomeRecommendations(true);
document.getElementById("refreshArtistsBtn").onclick = () => loadArtistRecommendations();

// Boot
if (state.expandedWindow) {
  document.body.classList.add("expanded");
  document.getElementById("expandBtn").textContent = "⤡";
  document.getElementById("railExpand").textContent = "⤡";
}
setMode(state.mode);
(function boot() {
  // Restore last played track into hero cleanly (paused, never forced to The Weeknd!)
  if (state.history.length && !state.queue.length) {
    state.queue = state.history.slice(0, 12);
    state.currentIndex = 0;
    syncAllUI();
  }
  loadHomeRecommendations(false);
  loadArtistRecommendations();

  // Preload albums based on user's top seed artist (or varied trending albums)
  const seeds = getPersonalSeeds();
  const albumSeed = seeds[0] || "Top Global Hits";
  fetch(`${API}/api/albums?q=${encodeURIComponent(albumSeed)}`)
    .then(r => r.json())
    .then(al => {
      if (al.albums && al.albums.length) {
        state.albums = al.albums;
        if (state.view === "albums") syncAllUI();
      }
    })
    .catch(() => {});
})();

window.addEventListener("resize", () => { if (state.mode === "coverflow") syncAllUI(); });


// ==================================================================
// V7 UI ENGINE: MOBILE-ONLY EDITORIAL OS + PC STANDBY + SETTINGS
// ==================================================================
const ED_PALETTES = [
  { bg: "#C7CCD1", ink: "#0B0C0E", muted: "rgba(11,12,14,0.62)", tile: "rgba(255,255,255,0.38)", border: "rgba(11,12,14,0.16)" },
  { bg: "#B3191B", ink: "#0B0C0E", muted: "rgba(11,12,14,0.70)", tile: "rgba(255,255,255,0.20)", border: "rgba(11,12,14,0.22)" },
  { bg: "#2B4FC9", ink: "#0B0C0E", muted: "rgba(11,12,14,0.68)", tile: "rgba(255,255,255,0.22)", border: "rgba(11,12,14,0.22)" },
  { bg: "#F5DC16", ink: "#0B0C0E", muted: "rgba(11,12,14,0.68)", tile: "rgba(255,255,255,0.34)", border: "rgba(11,12,14,0.18)" },
  { bg: "#B8A2E4", ink: "#0B0C0E", muted: "rgba(11,12,14,0.64)", tile: "rgba(255,255,255,0.32)", border: "rgba(11,12,14,0.16)" },
  { bg: "#7ADFC5", ink: "#0B0C0E", muted: "rgba(11,12,14,0.64)", tile: "rgba(255,255,255,0.34)", border: "rgba(11,12,14,0.16)" },
  { bg: "#E06641", ink: "#0B0C0E", muted: "rgba(11,12,14,0.68)", tile: "rgba(255,255,255,0.26)", border: "rgba(11,12,14,0.20)" }
];

let edSubView = "hero"; // "hero" | "stack" | "dir"
let edDirTab = "discover"; // "discover" | "artists" | "search" | "liked" | "downloads" | "import"

function isMobileOnlyDevice() {
  return Boolean(window.AndroidBridge) || window.innerWidth <= 768;
}

function getEditorialPalette(keyStr) {
  let h = 0;
  const s = String(keyStr || "sb");
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h) + s.charCodeAt(i);
  return ED_PALETTES[Math.abs(h) % ED_PALETTES.length];
}

function setEditorialSubView(sub) {
  edSubView = sub;
  document.getElementById("edHeroView")?.classList.toggle("active", sub === "hero");
  document.getElementById("edStackView")?.classList.toggle("active", sub === "stack");
  document.getElementById("edDirView")?.classList.toggle("active", sub === "dir");
  const stackBtn = document.getElementById("edStackBtn");
  if (stackBtn) stackBtn.textContent = sub === "stack" ? "⌃" : "⌄";
  if (sub === "stack") renderEditorialStack();
  if (sub === "dir") renderEditorialDirectory();
}

function renderEditorialHero() {
  const shell = document.getElementById("edShell");
  if (!shell) return;
  const cur = state.queue[state.currentIndex];
  const pal = getEditorialPalette(cur ? (cur.artist || cur.title) : "default");

  shell.style.setProperty("--ed-bg", pal.bg);
  shell.style.setProperty("--ed-ink", pal.ink);
  shell.style.setProperty("--ed-muted", pal.muted);
  shell.style.setProperty("--ed-tile-light", pal.tile);
  shell.style.setProperty("--ed-border", pal.border);

  if (cur) {
    document.getElementById("edBigTitle").textContent = cleanTitle(cur.title, cur.artist);
    document.getElementById("edSubArtist").textContent = cur.artist || "Squad Beats";
    const img = document.getElementById("edHeroArt");
    img.src = cur.thumbnail || "/assets/logo.png";
    img.className = cur.isLetterboxed !== false ? "crop-yt" : "";

    document.getElementById("edPlayIcon").textContent = isPlayingState ? "❚❚" : "▶";
    document.getElementById("edPlayLabel").innerHTML = isPlayingState ? "Pause<br />Track" : "Play<br />Track";
    const liked = isLiked(cur.videoId);
    document.getElementById("edSaveIcon").textContent = liked ? "♥" : "+";
    document.getElementById("edSaveLabel").innerHTML = liked ? "Saved<br />Song" : "Save<br />Song";
  }

  // Mini avatar cluster from next 3 tracks
  const avBox = document.getElementById("edMiniAvatars");
  if (avBox) {
    avBox.innerHTML = "";
    state.queue.slice(0, 3).forEach((t) => {
      const im = document.createElement("img");
      im.src = t.thumbnail || "/assets/logo.png";
      avBox.appendChild(im);
    });
  }

  // Bottom mosaic strip
  const mosaic = document.getElementById("edMosaicRow");
  if (mosaic) {
    mosaic.innerHTML = "";
    const list = state.queue.length ? state.queue : state.recommendations;
    list.slice(0, 14).forEach((t, i) => {
      const box = document.createElement("div");
      box.className = "ed-mosaic-item" + (i === state.currentIndex ? " active" : "");
      box.innerHTML = `<img loading="lazy" data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />`;
      box.onclick = () => playQueue(list, i);
      mosaic.appendChild(box);
    });
  }
}

function renderEditorialStack() {
  const listEl = document.getElementById("edStackList");
  if (!listEl) return;
  listEl.innerHTML = "";
  const list = state.queue.length ? state.queue : state.recommendations;
  if (!list.length) {
    listEl.innerHTML = `<div style="color:#fff; padding:28px; text-align:center; opacity:0.7;">Loading your tracks...</div>`;
    return;
  }
  list.slice(0, 16).forEach((t, i) => {
    const pal = ED_PALETTES[i % ED_PALETTES.length];
    const card = document.createElement("div");
    card.className = "ed-stack-card";
    card.style.background = pal.bg;
    card.style.color = pal.ink;
    card.innerHTML = `
      <div style="flex:1; min-width:0;">
        <div class="ed-stack-title">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
        <div class="ed-stack-sub">${escapeHtml(t.artist)} • ${escapeHtml(t.duration || "--:--")}</div>
      </div>
      <div class="ed-stack-thumb">
        <img loading="lazy" data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
      </div>
    `;
    card.onclick = () => {
      playQueue(list, i);
      setEditorialSubView("hero");
    };
    listEl.appendChild(card);
  });
}

function renderEditorialDirectory() {
  const box = document.getElementById("edDirContent");
  const impBox = document.getElementById("edImportBox");
  if (!box) return;
  box.innerHTML = "";
  if (impBox) impBox.style.display = edDirTab === "import" ? "block" : "none";

  document.querySelectorAll(".ed-dir-tab").forEach((b) => {
    b.classList.toggle("active", b.dataset.edtab === edDirTab);
  });

  if (edDirTab === "artists") {
    if (!state.recommendedArtists.length) {
      box.innerHTML = `<div style="padding:20px; text-align:center; opacity:0.6;">Loading recommended artists...</div>`;
      return;
    }
    state.recommendedArtists.forEach((art) => {
      const row = document.createElement("div");
      row.className = "ed-dir-row";
      row.innerHTML = `
        <div class="ed-dir-row-thumb" style="border-radius:50%;"><img src="${art.thumbnail || '/assets/logo.png'}" alt="" /></div>
        <div style="flex:1; min-width:0;">
          <div class="ed-dir-row-title">${escapeHtml(art.name)}</div>
          <div class="ed-dir-row-sub">${escapeHtml(art.tag || "Artist")}</div>
        </div>
        <span style="font-size:0.8rem; font-weight:800; opacity:0.5;">→</span>
      `;
      row.onclick = () => {
        document.getElementById("edSearchInput").value = art.name;
        edDirTab = "search";
        runSearch(art.name);
      };
      box.appendChild(row);
    });
    return;
  }

  if (edDirTab === "import") {
    if (!state.importedPlaylists.length) {
      box.innerHTML = `<div style="padding:20px; text-align:center; opacity:0.6;">Paste any public Spotify or YouTube Music link above.</div>`;
      return;
    }
    state.importedPlaylists.forEach((pl) => {
      const row = document.createElement("div");
      row.className = "ed-dir-row";
      row.innerHTML = `
        <div class="ed-dir-row-thumb"><img src="${pl.thumbnail || '/assets/logo.png'}" alt="" /></div>
        <div style="flex:1; min-width:0;">
          <div class="ed-dir-row-title">${escapeHtml(pl.name)}</div>
          <div class="ed-dir-row-sub">${escapeHtml(pl.source)} • ${pl.tracks.length} tracks</div>
        </div>
        <span style="font-size:0.8rem; font-weight:800;">▶</span>
      `;
      row.onclick = () => {
        playQueue(pl.tracks, 0);
        setEditorialSubView("hero");
      };
      box.appendChild(row);
    });
    return;
  }

  const list = edDirTab === "liked"
    ? state.liked
    : (edDirTab === "downloads"
      ? state.downloads
      : (edDirTab === "search"
        ? state.searchResults
        : (state.recommendations.length ? state.recommendations : state.queue)));

  if (!list.length) {
    box.innerHTML = `<div style="padding:24px; text-align:center; opacity:0.6;">No tracks here yet.</div>`;
    return;
  }

  list.forEach((t, i) => {
    const row = document.createElement("div");
    row.className = "ed-dir-row";
    row.innerHTML = `
      <div class="ed-dir-row-thumb"><img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" /></div>
      <div style="flex:1; min-width:0;">
        <div class="ed-dir-row-title">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
        <div class="ed-dir-row-sub">${escapeHtml(t.artist)} • ${escapeHtml(t.duration || "--:--")}</div>
      </div>
      <button class="ed-dir-dl" title="Download 320kbps">⬇</button>
    `;
    row.querySelector(".ed-dir-dl").onclick = (ev) => {
      ev.stopPropagation();
      downloadTrack(t);
    };
    row.onclick = () => {
      playQueue(list, i);
      setEditorialSubView("hero");
    };
    box.appendChild(row);
  });
}

function renderStandByUI() {
  const cur = state.queue[state.currentIndex];
  const playBtn = document.getElementById("sbPlayBtn");
  if (playBtn) playBtn.textContent = isPlayingState ? "❚❚" : "▶";
  if (!cur) return;
  const img = document.getElementById("sbArt");
  if (img) {
    img.src = cur.thumbnail || "/assets/logo.png";
    img.className = cur.isLetterboxed !== false ? "crop-yt" : "";
  }
  const tEl = document.getElementById("sbTitle");
  const aEl = document.getElementById("sbArtist");
  if (tEl) tEl.textContent = cleanTitle(cur.title, cur.artist);
  if (aEl) aEl.textContent = cur.artist || "Squad Beats";
  const lBtn = document.getElementById("sbLikeBtn");
  if (lBtn) lBtn.textContent = isLiked(cur.videoId) ? "♥" : "♡";
}

// Wrap syncAllUI to also update StandBy Minimal & Editorial OS
const _v6SyncAllUI = syncAllUI;
syncAllUI = function () {
  _v6SyncAllUI();
  renderStandByUI();
  renderEditorialHero();
  if (edSubView === "stack") renderEditorialStack();
  if (edSubView === "dir") renderEditorialDirectory();
};

// Wrap setStatusNotice so StandBy & Editorial also display status updates
const _v6SetStatus = setStatusNotice;
setStatusNotice = function (text) {
  _v6SetStatus(text);
  ["sbArtist", "edSubArtist"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.textContent = text;
  });
};

// Wrap updateProgressUI to sync StandBy, Editorial, and Android iPod widget progress bar
let _lastAndroidProgTs = 0;
const _v6UpdateProgress = updateProgressUI;
updateProgressUI = function () {
  _v6UpdateProgress();
  const cur = getCurrentTimeSec();
  const dur = getDurationSec();
  if (dur > 0) {
    const pct = Math.min(100, Math.max(0, (cur / dur) * 100));
    const sbSeek = document.getElementById("sbSeekBar");
    const edSeek = document.getElementById("edSeekBar");
    if (sbSeek) sbSeek.value = pct;
    if (edSeek) edSeek.value = pct;
    const sbC = document.getElementById("sbCurTime");
    const sbR = document.getElementById("sbRemTime");
    if (sbC) sbC.textContent = fmtTime(cur);
    if (sbR) sbR.textContent = "-" + fmtTime(Math.max(0, dur - cur));
    const edC = document.getElementById("edCurTime");
    const edD = document.getElementById("edDurTime");
    if (edC) edC.textContent = fmtTime(cur);
    if (edD) edD.textContent = fmtTime(dur);

    const now = Date.now();
    if (window.AndroidBridge && typeof window.AndroidBridge.updateProgress === "function" && now - _lastAndroidProgTs > 2000) {
      _lastAndroidProgTs = now;
      try {
        window.AndroidBridge.updateProgress(Math.floor(cur), Math.floor(dur));
      } catch (_) {}
    }
  }
};

// Wrap runSearch so Editorial OS opens Directory -> Search tab (never auto-plays!)
const _v6RunSearch = runSearch;
runSearch = async function (q) {
  if (state.mode === "editorial") {
    const clean = String(q || "").trim();
    if (!clean) return;
    edDirTab = "search";
    setEditorialSubView("dir");
    const box = document.getElementById("edDirContent");
    if (box) box.innerHTML = `<div style="padding:24px; text-align:center; opacity:0.65;">Searching "${escapeHtml(clean)}"...</div>`;
    try {
      const r = await fetch(`${API}/api/search?q=${encodeURIComponent(clean)}`).then(x => x.json());
      state.searchQuery = clean;
      state.searchResults = r.tracks || [];
      renderEditorialDirectory();
    } catch (_) {
      renderEditorialDirectory();
    }
    return;
  }
  await _v6RunSearch(q);
};

// PC Settings Modal logic
const settingsModal = document.getElementById("settingsModal");
function openSettingsModal() {
  if (isMobileOnlyDevice() || !settingsModal) return;
  document.querySelectorAll(".ui-pick-card").forEach((card) => {
    card.classList.toggle("active", card.dataset.pickMode === state.mode);
  });
  settingsModal.classList.add("open");
}

["pcSettingsBtn", "cfSettingsBtn", "ocSettingsBtn", "sbSettingsBtn", "edSettingsBtn"].forEach((id) => {
  const el = document.getElementById(id);
  if (el) el.onclick = openSettingsModal;
});

if (settingsModal) {
  document.getElementById("closeSettingsModal").onclick = () => settingsModal.classList.remove("open");
  settingsModal.addEventListener("click", (e) => {
    if (e.target === settingsModal) settingsModal.classList.remove("open");
  });
  document.querySelectorAll(".ui-pick-card").forEach((card) => {
    card.onclick = () => {
      setMode(card.dataset.pickMode);
      settingsModal.classList.remove("open");
      showToast(`Switched UI to ${card.querySelector(".ui-pick-title").textContent}`);
    };
  });
}

// Wire StandBy Minimal Controls
document.getElementById("sbPlayBtn")?.addEventListener("click", togglePlay);
document.getElementById("sbPrevBtn")?.addEventListener("click", playPrev);
document.getElementById("sbNextBtn")?.addEventListener("click", playNext);
document.getElementById("sbLikeBtn")?.addEventListener("click", () => toggleLike(state.queue[state.currentIndex]));
document.getElementById("sbLyricsBtn")?.addEventListener("click", openLyricsModal);
document.getElementById("sbDownloadBtn")?.addEventListener("click", () => downloadTrack(state.queue[state.currentIndex]));
document.getElementById("sbSearchForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch(document.getElementById("sbSearchInput").value);
});
document.getElementById("sbSeekBar")?.addEventListener("input", (e) => {
  const dur = getDurationSec();
  if (dur > 0) seekToSeconds((Number(e.target.value) / 100) * dur);
});
document.getElementById("sbVolBar")?.addEventListener("input", (e) => {
  const val = Number(e.target.value);
  audio.volume = val;
  const cfVol = document.getElementById("cfVolBar");
  if (cfVol) cfVol.value = val;
  const d = getActiveDeck();
  if (d.ready && d.player && typeof d.player.setVolume === "function") {
    d.player.setVolume(Math.round(val * 100));
    if (val > 0) d.player.unMute();
  }
});

// Wire Editorial OS Controls
document.getElementById("edPlayTile")?.addEventListener("click", togglePlay);
document.getElementById("edArtTap")?.addEventListener("click", togglePlay);
document.getElementById("edSaveTile")?.addEventListener("click", () => toggleLike(state.queue[state.currentIndex]));
document.getElementById("edPrevBtn")?.addEventListener("click", playPrev);
document.getElementById("edNextBtn")?.addEventListener("click", playNext);
document.getElementById("edLyricsBtn")?.addEventListener("click", openLyricsModal);
document.getElementById("edDownloadBtn")?.addEventListener("click", () => downloadTrack(state.queue[state.currentIndex]));
document.getElementById("edRefreshMixBtn")?.addEventListener("click", () => loadHomeRecommendations(true));
document.getElementById("edSeekBar")?.addEventListener("input", (e) => {
  const dur = getDurationSec();
  if (dur > 0) seekToSeconds((Number(e.target.value) / 100) * dur);
});
document.getElementById("edStackBtn")?.addEventListener("click", () => {
  setEditorialSubView(edSubView === "stack" ? "hero" : "stack");
});
document.getElementById("edDirBtn")?.addEventListener("click", () => setEditorialSubView("dir"));
document.getElementById("edDirCloseBtn")?.addEventListener("click", () => setEditorialSubView("hero"));

document.querySelectorAll(".ed-dir-tab").forEach((btn) => {
  btn.addEventListener("click", () => {
    edDirTab = btn.dataset.edtab;
    renderEditorialDirectory();
  });
});

document.getElementById("edSearchForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch(document.getElementById("edSearchInput").value);
});

document.getElementById("edImportForm")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("edImportInput");
  const st = document.getElementById("edImportStatus");
  const url = inp.value.trim();
  if (!url) return;
  st.textContent = "Importing playlist...";
  try {
    const r = await fetch(`${API}/api/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url })
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "Import failed");
    state.importedPlaylists = state.importedPlaylists.filter(p => p.id !== data.id);
    state.importedPlaylists.unshift(data);
    saveState();
    inp.value = "";
    st.textContent = `Imported "${data.name}" (${data.tracks.length} tracks)`;
    renderEditorialDirectory();
  } catch (err) {
    st.textContent = err.message || "Could not import link.";
  }
});

// Swipe Left/Right on Editorial Hero Card for Next/Previous track (just like video_1.mp4!)
let _edTouchX = 0;
const edHeroEl = document.getElementById("edHeroView");
if (edHeroEl) {
  edHeroEl.addEventListener("touchstart", (e) => {
    if (e.touches && e.touches.length === 1) _edTouchX = e.touches[0].clientX;
  }, { passive: true });
  edHeroEl.addEventListener("touchend", (e) => {
    if (!e.changedTouches || !e.changedTouches.length) return;
    const dx = e.changedTouches[0].clientX - _edTouchX;
    if (Math.abs(dx) > 65) {
      if (dx < 0) playNext();
      else playPrev();
    }
  }, { passive: true });
}

// Enforce Mobile-Only Editorial OS UI on phones / Android APK
function enforceMobilePolicy() {
  if (isMobileOnlyDevice()) {
    document.body.classList.add("mobile-locked");
    if (state.mode !== "editorial") {
      state.mode = "editorial";
      document.body.setAttribute("data-mode", "editorial");
      syncAllUI();
    }
  } else {
    document.body.classList.remove("mobile-locked");
  }
}

enforceMobilePolicy();
window.addEventListener("resize", enforceMobilePolicy);


// ==================================================================
// V8 FIXES: SMART AUTOPLAY, NO-LOOP GUARD & PLAYLIST TRACKLIST VIEW
// ==================================================================
let lastEndedToken = -1;
let autoplayInFlight = false;
let edActivePlaylist = null;

function syncAutoplayButtons() {
  const on = Boolean(state.autoplay);
  const b1 = document.getElementById("autoplayToggleBtn");
  if (b1) b1.textContent = on ? "∞ Autoplay: ON" : "∞ Autoplay: OFF";
  const b2 = document.getElementById("sbAutoplayBtn");
  if (b2) b2.textContent = on ? "∞ ON" : "∞ OFF";
  const b3 = document.getElementById("edAutoplayBtn");
  if (b3) b3.textContent = on ? "∞ Auto: ON" : "∞ Auto: OFF";
}

function toggleAutoplay() {
  state.autoplay = !state.autoplay;
  saveState();
  syncAutoplayButtons();
  showToast(state.autoplay ? "Smart Autoplay ON" : "Autoplay OFF");
  if (state.autoplay && state.queue.length && state.currentIndex >= state.queue.length - 2) {
    ensureAutoplayQueue();
  }
}

["autoplayToggleBtn", "sbAutoplayBtn", "edAutoplayBtn"].forEach((id) => {
  const el = document.getElementById(id);
  if (el) el.onclick = toggleAutoplay;
});

async function ensureAutoplayQueue() {
  if (!state.autoplay || autoplayInFlight || !state.queue.length) return [];
  const cur = state.queue[state.currentIndex] || state.queue[state.queue.length - 1];
  if (!cur) return [];
  autoplayInFlight = true;
  try {
    const excludeIds = Array.from(new Set([
      ...state.queue.map(t => t.videoId),
      ...state.history.slice(0, 25).map(t => t.videoId)
    ]));
    const excludeTitles = Array.from(new Set([
      ...state.queue.map(t => cleanTitle(t.title, t.artist)),
      ...state.history.slice(0, 25).map(t => cleanTitle(t.title, t.artist))
    ]));
    const r = await fetch(`${API}/api/autoplay`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        videoId: cur.resolvedId || cur.videoId || "",
        title: cleanTitle(cur.title, cur.artist),
        artist: cur.artist || "",
        language: cur.language || "",
        excludeIds,
        excludeTitles
      })
    });
    if (!r.ok) return [];
    const data = await r.json();
    const fresh = (data.tracks || []).filter(t => !state.queue.some(q => q.videoId === t.videoId));
    if (fresh.length) {
      state.queue = state.queue.concat(fresh);
      syncAllUI();
    }
    return fresh;
  } catch (_) {
    return [];
  } finally {
    autoplayInFlight = false;
  }
}

function onTrackFinished() {
  // Prevent double-ended events from skipping 2 tracks or looping
  if (lastEndedToken === playSessionToken) return;
  lastEndedToken = playSessionToken;
  playNext(true);
}

// Replace playNext so it NEVER loops a 1-song queue or wraps endlessly when Autoplay is ON
playNext = async function (fromEnded = false) {
  if (!state.queue.length) return;
  const nextIdx = state.currentIndex + 1;
  if (nextIdx < state.queue.length) {
    playIndex(nextIdx);
    // Proactively top up queue when 1 song away from the end
    if (state.autoplay && nextIdx >= state.queue.length - 2) {
      ensureAutoplayQueue();
    }
    return;
  }

  // Reached end of queue: fetch Smart Autoplay tracks instead of looping!
  if (state.autoplay) {
    setStatusNotice("Finding similar songs for Autoplay...");
    const added = await ensureAutoplayQueue();
    if (added.length && state.currentIndex + 1 < state.queue.length) {
      playIndex(state.currentIndex + 1);
      return;
    }
  }

  // If Autoplay is OFF (or offline): stop cleanly on single-track queue instead of looping forever
  if (state.queue.length <= 1) {
    isPlayingState = false;
    syncAllUI();
    if (!fromEnded) showToast("End of queue");
    return;
  }
  playIndex(0);
};

// Proactively prefetch autoplay whenever playing near the end of any queue
const _v7PlayIndex = playIndex;
playIndex = async function (idx) {
  await _v7PlayIndex(idx);
  if (state.autoplay && state.queue.length > 0 && idx >= state.queue.length - 2) {
    setTimeout(() => { ensureAutoplayQueue(); }, 900);
  }
};

// Upgrade Editorial Directory Import tab so clicking a playlist opens its full tracklist
// instead of blindly jumping to song #1
const _v7RenderEdDir = renderEditorialDirectory;
renderEditorialDirectory = function () {
  if (edDirTab === "import" && edActivePlaylist) {
    const box = document.getElementById("edDirContent");
    const impBox = document.getElementById("edImportBox");
    if (impBox) impBox.style.display = "none";
    if (!box) return;
    const pl = edActivePlaylist;
    const tracks = pl.tracks || [];
    box.innerHTML = `
      <div style="display:flex; align-items:center; justify-content:space-between; gap:8px; padding:4px 2px 10px;">
        <button id="edPlBackBtn" class="ed-dir-tab">← All Playlists</button>
        <button id="edPlPlayAllBtn" class="ed-dir-tab active">▶ Play All (${tracks.length})</button>
      </div>
      <div style="font-family:var(--font-display); font-size:1.15rem; font-weight:800; padding:0 4px 8px;">${escapeHtml(pl.name)}</div>
    `;
    document.getElementById("edPlBackBtn").onclick = () => {
      edActivePlaylist = null;
      renderEditorialDirectory();
    };
    document.getElementById("edPlPlayAllBtn").onclick = () => {
      if (tracks.length) {
        playQueue(tracks, 0);
        setEditorialSubView("hero");
      }
    };
    tracks.forEach((t, i) => {
      const row = document.createElement("div");
      row.className = "ed-dir-row";
      row.innerHTML = `
        <div class="ed-dir-row-thumb"><img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" /></div>
        <div style="flex:1; min-width:0;">
          <div class="ed-dir-row-title">${i + 1}. ${escapeHtml(cleanTitle(t.title, t.artist))}</div>
          <div class="ed-dir-row-sub">${escapeHtml(t.artist)} • ${escapeHtml(t.duration || "--:--")}</div>
        </div>
        <button class="ed-dir-dl" title="Download 320kbps">⬇</button>
      `;
      row.querySelector(".ed-dir-dl").onclick = (ev) => {
        ev.stopPropagation();
        downloadTrack(t);
      };
      row.onclick = () => {
        playQueue(tracks, i);
        setEditorialSubView("hero");
      };
      box.appendChild(row);
    });
    return;
  }

  _v7RenderEdDir();

  // Re-wire import playlist cards in Editorial Directory to open tracklist
  if (edDirTab === "import" && state.importedPlaylists.length) {
    const box = document.getElementById("edDirContent");
    if (!box) return;
    const rows = box.querySelectorAll(".ed-dir-row");
    rows.forEach((row, idx) => {
      const pl = state.importedPlaylists[idx];
      if (!pl) return;
      row.onclick = () => {
        edActivePlaylist = pl;
        renderEditorialDirectory();
      };
    });
  }
};

syncAutoplayButtons();


// ==================================================================
// V11 BULLETPROOF IMAGE FALLBACK & STALE HISTORY CLEANER
// Guarantees ZERO broken image icons anywhere in the app
// ==================================================================
document.addEventListener("error", (ev) => {
  const img = ev.target;
  if (!img || img.tagName !== "IMG") return;
  const stage = Number(img.dataset.errStage || "0");
  const origSrc = img.dataset.origSrc || img.getAttribute("src") || "";
  if (!img.dataset.origSrc) img.dataset.origSrc = origSrc;

  // Stage 0 -> 1: Try server-side /api/proxy-img for remote artwork URLs
  if (stage === 0 && origSrc.startsWith("http") && !origSrc.includes("/api/proxy-img")) {
    img.dataset.errStage = "1";
    img.src = `${API}/api/proxy-img?url=${encodeURIComponent(origSrc)}`;
    return;
  }

  // Stage 1 -> 2: Try standard YouTube hqdefault thumbnail if 11-char YT ID is present
  const vid = img.dataset.vid || "";
  if (stage <= 1 && vid.length === 11 && !vid.startsWith("sp_") && !vid.startsWith("js_") && !vid.startsWith("local_")) {
    img.dataset.errStage = "2";
    img.classList.add("crop-yt");
    img.src = `https://i.ytimg.com/vi/${vid}/hqdefault.jpg`;
    return;
  }

  // Stage 2 -> 3: Final guaranteed local fallback logo
  if (stage < 3) {
    img.dataset.errStage = "3";
    img.classList.remove("crop-yt");
    img.src = "/assets/logo.png";
  }
}, true);

// Clean duplicate tracks & corrupted lh3 URLs from saved history on v11 boot
(function cleanStaleHistoryV11() {
  if (!Array.isArray(state.history) || !state.history.length) return;
  const seen = new Set();
  const cleaned = [];
  for (const h of state.history) {
    if (!h || !h.title) continue;
    const key = `${cleanTitle(h.title, h.artist).toLowerCase().replace(/[^a-z0-9]/g, "").slice(0, 26)}|${(h.artist || "").toLowerCase().split(",")[0].replace(/[^a-z0-9]/g, "").slice(0, 16)}`;
    if (seen.has(key)) continue;
    seen.add(key);
    // Repair any corrupted lh3 URL from older builds by resetting to YT thumb if 11-char ID
    if (h.thumbnail && h.thumbnail.includes("lh3.googleusercontent.com") && h.videoId && h.videoId.length === 11) {
      h.thumbnail = `https://i.ytimg.com/vi/${h.videoId}/hqdefault.jpg`;
      h.isLetterboxed = true;
    }
    cleaned.push(h);
  }
  if (cleaned.length !== state.history.length) {
    state.history = cleaned;
    saveState();
    syncAllUI();
  }
})();


// ==================================================================
// V12 LYRICS SYNC PRECISION & DURATION ALIGNMENT
// ==================================================================
function syncLyricsOffsetUI() {
  const txt = `${lyricsState.offset >= 0 ? "+" : ""}${lyricsState.offset.toFixed(1)}s`;
  const m1 = document.getElementById("lyricsMeta");
  if (m1) m1.textContent = `Sync: ${txt}`;
  const m2 = document.getElementById("lmSyncVal");
  if (m2) m2.textContent = txt;
}

function nudgeLyricsOffset(delta) {
  lyricsState.offset = Math.round((lyricsState.offset + delta) * 10) / 10;
  syncLyricsOffsetUI();
  updateActiveLyric(getCurrentTimeSec());
}

document.getElementById("lyrMinusBtn")?.addEventListener("click", () => nudgeLyricsOffset(-0.5));
document.getElementById("lyrPlusBtn")?.addEventListener("click", () => nudgeLyricsOffset(0.5));
document.getElementById("lmMinusBtn")?.addEventListener("click", () => nudgeLyricsOffset(-0.5));
document.getElementById("lmPlusBtn")?.addEventListener("click", () => nudgeLyricsOffset(0.5));

// When <audio> loads exact studio duration, re-verify synced lyrics if duration differed significantly
audio.addEventListener("loadedmetadata", () => {
  const cur = state.queue[state.currentIndex];
  if (!cur || !isFinite(audio.duration) || audio.duration < 25) return;
  const realDur = Math.round(audio.duration);
  const oldDur = Number(cur.durationSec || 0);
  if (!oldDur || Math.abs(realDur - oldDur) > 8) {
    cur.durationSec = realDur;
    cur.duration = fmtTime(realDur);
    fetchLyricsForTrack(cur, true);
  }
});


// ==================================================================
// V13 3D ALBUM-SLEEVE STACK ENGINE + LIVE LYRICS WIDGET SYNC
// ==================================================================
const SLEEVE_SPINE_COLORS = [
  { bg: "#2B313B", fg: "#FFFFFF" },
  { bg: "#ECEEF0", fg: "#0E1014" },
  { bg: "#D65A38", fg: "#FFFFFF" },
  { bg: "#2F51B5", fg: "#FFFFFF" },
  { bg: "#17181C", fg: "#FFFFFF" },
  { bg: "#899DB3", fg: "#0C1016" },
  { bg: "#8ACE00", fg: "#0B0D08" },
  { bg: "#C22E3A", fg: "#FFFFFF" },
  { bg: "#D9B338", fg: "#101012" },
  { bg: "#7E67C4", fg: "#FFFFFF" }
];

const sleeveState = {
  source: "queue", // "queue" | "imports"
  activeImportIdx: 0
};

function getSpineStyle(track, idx) {
  let h = idx * 31;
  const s = String((track && (track.title + track.artist)) || idx);
  for (let i = 0; i < s.length; i++) h = ((h << 5) - h) + s.charCodeAt(i);
  return SLEEVE_SPINE_COLORS[Math.abs(h) % SLEEVE_SPINE_COLORS.length];
}

function getActiveSleeveTracks() {
  if (sleeveState.source === "imports" && state.importedPlaylists.length) {
    const idx = Math.min(sleeveState.activeImportIdx, state.importedPlaylists.length - 1);
    const pl = state.importedPlaylists[Math.max(0, idx)];
    if (pl && Array.isArray(pl.tracks) && pl.tracks.length) {
      return { tracks: pl.tracks, label: `${pl.name} (${pl.tracks.length})` };
    }
  }
  const q = state.queue.length ? state.queue : state.recommendations;
  return { tracks: q, label: `Queue Stack (${q.length})` };
}

function updateSleeve3DPerspective(viewport) {
  if (!viewport || viewport.offsetParent === null) return;
  const vpRect = viewport.getBoundingClientRect();
  const vpCenter = vpRect.top + vpRect.height * 0.5;
  const halfH = Math.max(160, vpRect.height * 0.52);
  const slots = viewport.querySelectorAll(".sleeve-slot");

  slots.forEach((slot) => {
    const r = slot.getBoundingClientRect();
    const center = r.top + r.height * 0.5;
    const norm = Math.max(-1.25, Math.min(1.25, (center - vpCenter) / halfH));
    const slab = slot.querySelector(".sleeve-slab");
    const cover = slot.querySelector(".sleeve-cover-wrap");
    if (!slab || !cover) return;

    const isUpper = norm < 0;
    slot.classList.toggle("flip-top", isUpper);

    // Near center (|norm| < 0.14): flat eye-level spine; further away: angled 3D album sleeve!
    const absN = Math.abs(norm);
    const tiltDeg = isUpper
      ? Math.max(44, 82 - absN * 34)
      : -Math.max(44, 82 - absN * 34);
    const scale = Math.max(0.84, 1.0 - absN * 0.08);
    const zIndex = Math.round(50 - absN * 20);

    slot.style.zIndex = String(zIndex);
    slab.style.transform = `scale(${scale.toFixed(3)})`;
    cover.style.transform = `rotateX(${tiltDeg.toFixed(1)}deg)`;
    cover.style.opacity = absN < 0.09 ? "0.28" : "1";
  });
}

function renderSleevePlaylistPills(pillsEl) {
  if (!pillsEl) return;
  if (sleeveState.source !== "imports" || !state.importedPlaylists.length) {
    pillsEl.style.display = "none";
    pillsEl.innerHTML = "";
    return;
  }
  pillsEl.style.display = "flex";
  pillsEl.innerHTML = "";
  state.importedPlaylists.forEach((pl, idx) => {
    const b = document.createElement("button");
    b.className = "sleeve-pill" + (idx === sleeveState.activeImportIdx ? " active" : "");
    b.textContent = `${pl.name} (${pl.tracks.length})`;
    b.onclick = () => {
      sleeveState.activeImportIdx = idx;
      renderAllSleeveViewports();
    };
    pillsEl.appendChild(b);
  });
}

function renderSleeveViewport(viewport) {
  if (!viewport) return;
  const { tracks } = getActiveSleeveTracks();
  const cur = state.queue[state.currentIndex];
  viewport.innerHTML = "";

  if (!tracks.length) {
    viewport.innerHTML = `<div style="color:rgba(255,255,255,0.6); padding:40px 16px; text-align:center; font-size:0.88rem;">${sleeveState.source === "imports" ? "No imported playlists yet. Paste a Spotify or YouTube Music link above." : "No songs in queue yet."}</div>`;
    return;
  }

  const frag = document.createDocumentFragment();
  tracks.slice(0, 40).forEach((t, i) => {
    const pal = getSpineStyle(t, i);
    const slot = document.createElement("div");
    slot.className = "sleeve-slot" + (cur && t.videoId === cur.videoId ? " active-playing" : "");
    slot.innerHTML = `
      <div class="sleeve-slab">
        <div class="sleeve-cover-wrap">
          <img loading="lazy" data-vid="${escapeHtml(t.videoId)}" referrerpolicy="no-referrer" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
        </div>
        <div class="sleeve-spine" style="background:${pal.bg}; color:${pal.fg};">
          <strong>${escapeHtml(cleanTitle(t.title, t.artist))}</strong>
          <span>${escapeHtml(t.artist || "")}</span>
        </div>
      </div>
    `;
    slot.onclick = () => {
      playQueue(tracks, i);
      if (state.mode === "editorial" && edSubView === "stack") {
        setEditorialSubView("hero");
      }
    };
    frag.appendChild(slot);
  });
  viewport.appendChild(frag);

  if (!viewport.dataset.sleeveBound) {
    viewport.dataset.sleeveBound = "1";
    let rafId = 0;
    viewport.addEventListener("scroll", () => {
      if (rafId) return;
      rafId = requestAnimationFrame(() => {
        rafId = 0;
        updateSleeve3DPerspective(viewport);
      });
    }, { passive: true });
  }

  requestAnimationFrame(() => updateSleeve3DPerspective(viewport));
}

function renderAllSleeveViewports() {
  const { label } = getActiveSleeveTracks();
  const head = document.getElementById("sleeveHeading");
  if (head) head.textContent = label;

  document.getElementById("sleeveSrcQueueBtn")?.classList.toggle("active", sleeveState.source === "queue");
  document.getElementById("sleeveSrcImportBtn")?.classList.toggle("active", sleeveState.source === "imports");
  document.getElementById("fsSleeveQueueBtn")?.classList.toggle("active", sleeveState.source === "queue");
  document.getElementById("fsSleeveImportsBtn")?.classList.toggle("active", sleeveState.source === "imports");
  document.getElementById("edSleeveQueueBtn")?.classList.toggle("active", sleeveState.source === "queue");
  document.getElementById("edSleeveImportsBtn")?.classList.toggle("active", sleeveState.source === "imports");

  renderSleevePlaylistPills(document.getElementById("sleevePlaylistPills"));
  renderSleevePlaylistPills(document.getElementById("fsSleevePlPills"));
  renderSleevePlaylistPills(document.getElementById("edSleevePlPills"));

  if (state.mode === "spatial" && state.view === "sleeves") {
    renderSleeveViewport(document.getElementById("spatialSleeveViewport"));
  }
  if (state.mode === "sleeves") {
    renderSleeveViewport(document.getElementById("fsSleeveViewport"));
    const fp = document.getElementById("fsSleevePlayBtn");
    if (fp) fp.textContent = isPlayingState ? "❚❚" : "▶";
  }
  if (state.mode === "editorial" && edSubView === "stack") {
    renderSleeveViewport(document.getElementById("edStackList"));
  }
}

async function quickImportToSleeveStack(rawUrl, inputEl) {
  const url = String(rawUrl || "").trim();
  if (!url) return;
  showToast("Importing playlist into 3D Stack...");
  try {
    const r = await fetch(`${API}/api/import`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url })
    });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "Import failed");
    state.importedPlaylists = state.importedPlaylists.filter(p => p.id !== data.id);
    state.importedPlaylists.unshift(data);
    saveState();
    if (inputEl) inputEl.value = "";
    sleeveState.source = "imports";
    sleeveState.activeImportIdx = 0;
    showToast(`Imported "${data.name}" (${data.tracks.length} tracks)`);
    renderAllSleeveViewports();
  } catch (err) {
    showToast(err.message || "Could not import playlist");
  }
}

// Wire 3D Sleeve Stack controls (Spatial, Full-Screen, and Editorial OS)
document.getElementById("sleeveSrcQueueBtn")?.addEventListener("click", () => { sleeveState.source = "queue"; renderAllSleeveViewports(); });
document.getElementById("sleeveSrcImportBtn")?.addEventListener("click", () => { sleeveState.source = "imports"; renderAllSleeveViewports(); });
document.getElementById("fsSleeveQueueBtn")?.addEventListener("click", () => { sleeveState.source = "queue"; renderAllSleeveViewports(); });
document.getElementById("fsSleeveImportsBtn")?.addEventListener("click", () => { sleeveState.source = "imports"; renderAllSleeveViewports(); });
document.getElementById("edSleeveQueueBtn")?.addEventListener("click", () => { sleeveState.source = "queue"; renderAllSleeveViewports(); });
document.getElementById("edSleeveImportsBtn")?.addEventListener("click", () => { sleeveState.source = "imports"; renderAllSleeveViewports(); });
document.getElementById("edSleeveToggleImpBtn")?.addEventListener("click", () => {
  const f = document.getElementById("edSleeveImportForm");
  if (f) f.style.display = f.style.display === "none" ? "flex" : "none";
});

document.getElementById("sleeveQuickImportForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  const inp = document.getElementById("sleeveImportInput");
  quickImportToSleeveStack(inp.value, inp);
});
document.getElementById("fsSleeveImportForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  const inp = document.getElementById("fsSleeveImportInput");
  quickImportToSleeveStack(inp.value, inp);
});
document.getElementById("edSleeveImportForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  const inp = document.getElementById("edSleeveImportInput");
  quickImportToSleeveStack(inp.value, inp);
});

document.getElementById("fsSleeveSettingsBtn")?.addEventListener("click", openSettingsModal);
document.getElementById("fsSleevePrevBtn")?.addEventListener("click", playPrev);
document.getElementById("fsSleevePlayBtn")?.addEventListener("click", togglePlay);
document.getElementById("fsSleeveNextBtn")?.addEventListener("click", playNext);
document.getElementById("fsSleeveLyricsBtn")?.addEventListener("click", openLyricsModal);

// Override renderEditorialStack so Mobile/Android Stack View uses the 3D Album-Sleeve Stack!
renderEditorialStack = function () {
  renderAllSleeveViewports();
};

const _v12SyncAllUI = syncAllUI;
syncAllUI = function () {
  _v12SyncAllUI();
  renderAllSleeveViewports();
};

// Push live synced lyrics to the 4x2/4x3 Android Home-Screen Lyrics + Artist Widget!
function pushLyricsToAndroidWidget(activeIdx) {
  if (!window.AndroidBridge || typeof window.AndroidBridge.updateLyrics !== "function") return;
  try {
    if (lyricsState.synced.length > 0) {
      const idx = Math.max(0, activeIdx);
      const prev = idx > 0 ? (lyricsState.synced[idx - 1]?.text || "") : "";
      const cur = lyricsState.synced[idx]?.text || "";
      const next = lyricsState.synced[idx + 1]?.text || "";
      window.AndroidBridge.updateLyrics(prev, cur, next);
    } else if (lyricsState.plain) {
      const lines = lyricsState.plain.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
      window.AndroidBridge.updateLyrics("", lines[0] || "Lyrics loaded", lines[1] || "");
    } else {
      window.AndroidBridge.updateLyrics("", "No synced lyrics for this track", "");
    }
  } catch (_) {}
}

const _v12UpdateActiveLyric = updateActiveLyric;
updateActiveLyric = function (currentTime) {
  const prevIdx = lyricsState.activeIdx;
  _v12UpdateActiveLyric(currentTime);
  if (lyricsState.activeIdx !== prevIdx) {
    pushLyricsToAndroidWidget(lyricsState.activeIdx);
  }
};

const _v12RenderLyricsContainers = renderLyricsContainers;
renderLyricsContainers = function () {
  _v12RenderLyricsContainers();
  if (!lyricsState.loading) {
    pushLyricsToAndroidWidget(Math.max(0, lyricsState.activeIdx));
  }
};


// V14 one-time cleanup: clear any stale v13 resolvedId/directUrl so tracks re-resolve with strict exact matching
(function cleanV13Mismatches() {
  if (localStorage.getItem("sb_v14_cleaned") === "1") return;
  const strip = (arr) => {
    if (!Array.isArray(arr)) return;
    arr.forEach((t) => {
      if (!t || typeof t !== "object") return;
      if (t.videoId && /^(sp_|dz_|it_|bc_|sc_)/.test(t.videoId)) {
        delete t.resolvedId;
        delete t.directUrl;
        delete t.fallbackUrl;
      }
    });
  };
  strip(state.history);
  strip(state.liked);
  strip(state.queue);
  if (Array.isArray(state.importedPlaylists)) {
    state.importedPlaylists.forEach((pl) => strip(pl && pl.tracks));
  }
  localStorage.setItem("sb_v14_cleaned", "1");
  saveState();
})();


// V16 one-time cleanup: clear any stale unproxied directUrl/resolvedId from v15
(function cleanV15StaleStreams() {
  if (localStorage.getItem("sb_v16_cleaned") === "1") return;
  const strip = (arr) => {
    if (!Array.isArray(arr)) return;
    arr.forEach((t) => {
      if (!t || typeof t !== "object") return;
      delete t.directUrl;
      delete t.fallbackUrl;
      delete t._needsRetry;
    });
  };
  strip(state.history);
  strip(state.liked);
  strip(state.queue);
  if (Array.isArray(state.importedPlaylists)) {
    state.importedPlaylists.forEach((pl) => strip(pl && pl.tracks));
  }
  localStorage.setItem("sb_v16_cleaned", "1");
  saveState();
})();
