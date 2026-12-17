const API = window.location.origin.startsWith("http")
  ? window.location.origin
  : "http://127.0.0.1:8000";

const state = {
  mode: localStorage.getItem("sb_web_mode") || "spatial",
  view: "discover",
  expandedWindow: localStorage.getItem("sb_expanded") === "1",
  expandedGrid: false,
  expandedQueue: false,
  liked: JSON.parse(localStorage.getItem("sb_liked") || "[]"),
  followed: JSON.parse(localStorage.getItem("sb_followed") || "[]"),
  history: JSON.parse(localStorage.getItem("sb_history") || "[]"),
  queue: [],
  albums: [],
  activeAlbum: null,
  currentIndex: 0
};

function saveState() {
  localStorage.setItem("sb_web_mode", state.mode);
  localStorage.setItem("sb_expanded", state.expandedWindow ? "1" : "0");
  localStorage.setItem("sb_liked", JSON.stringify(state.liked));
  localStorage.setItem("sb_followed", JSON.stringify(state.followed));
  localStorage.setItem("sb_history", JSON.stringify(state.history.slice(0, 40)));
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
  activeIdx: -1
};

async function fetchLyricsForTrack(track) {
  if (!track || track.videoId === lyricsState.videoId) return;
  lyricsState.videoId = track.videoId;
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
          if (isFinite(audio.duration)) {
            audio.currentTime = line.time;
            if (audio.paused) audio.play().catch(() => {});
          }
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
    if (currentTime >= lyricsState.synced[i].time - 0.15) idx = i;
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

// PLAYBACK ENGINE
// ------------------------------------------------------------------
function playQueue(tracks, idx = 0) {
  if (!tracks.length) return;
  state.queue = tracks;
  playIndex(idx);
}

function playIndex(idx) {
  if (idx < 0 || idx >= state.queue.length) return;
  state.currentIndex = idx;
  const track = state.queue[idx];

  state.history = state.history.filter(h => h.videoId !== track.videoId);
  state.history.unshift(track);
  saveState();

  audio.pause();
  audio.src = track.localUrl || `${API}/api/stream/${encodeURIComponent(track.videoId)}`;
  audio.load();
  audio.play().catch(() => {});

  if (state.queue.length > 1) {
    const nextT = state.queue[(idx + 1) % state.queue.length];
    if (nextT && !nextT.localUrl) {
      fetch(`${API}/api/prefetch/${encodeURIComponent(nextT.videoId)}`).catch(() => {});
    }
  }
  fetchLyricsForTrack(track);
  syncAllUI();
}

function togglePlay() {
  if (!audio.src && state.queue.length) { playIndex(state.currentIndex); return; }
  if (audio.paused) audio.play().catch(() => {});
  else audio.pause();
  syncAllUI();
}

function playNext() {
  if (!state.queue.length) return;
  playIndex((state.currentIndex + 1) % state.queue.length);
}

function playPrev() {
  if (!state.queue.length) return;
  playIndex((state.currentIndex - 1 + state.queue.length) % state.queue.length);
}

audio.addEventListener("play", syncAllUI);
audio.addEventListener("pause", syncAllUI);
audio.addEventListener("ended", playNext);

audio.addEventListener("timeupdate", () => {
  if (!isFinite(audio.duration)) return;
  const pct = (audio.currentTime / audio.duration) * 100;
  document.getElementById("spSeekBar").value = pct;
  document.getElementById("cfSeekBar").value = pct;
  document.getElementById("ocSeek").value = pct;
  document.getElementById("spCurTime").textContent = fmtTime(audio.currentTime);
  document.getElementById("spDurTime").textContent = fmtTime(audio.duration);
  document.getElementById("ocCur").textContent = fmtTime(audio.currentTime);
  document.getElementById("ocDur").textContent = fmtTime(audio.duration);
  updateActiveLyric(audio.currentTime);
});

["spSeekBar", "cfSeekBar", "ocSeek"].forEach(id => {
  document.getElementById(id).addEventListener("input", (e) => {
    if (isFinite(audio.duration)) {
      audio.currentTime = (Number(e.target.value) / 100) * audio.duration;
    }
  });
});

document.getElementById("cfVolBar").addEventListener("input", (e) => {
  audio.volume = Number(e.target.value);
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
    `;
    row.onclick = () => playQueue(tracks, i);
    listEl.appendChild(row);
  });
}

// ------------------------------------------------------------------
// RENDER ALL 3 MODES
// ------------------------------------------------------------------
function syncAllUI() {
  const cur = state.queue[state.currentIndex];
  const playing = !audio.paused && !!audio.src;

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
    c.className = "mini-feature-card";
    c.innerHTML = `
      <img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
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
    r.className = "continue-row";
    r.innerHTML = `
      <div class="thumb-wrap">
        <img class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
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
  const mainGridSec = document.getElementById("mainGridSection");
  if (state.view === "lyrics") {
    lyricsSec.style.display = "block";
    mainGridSec.style.display = "none";
    if (cur && lyricsState.videoId !== cur.videoId) fetchLyricsForTrack(cur);
  } else {
    lyricsSec.style.display = "none";
    mainGridSec.style.display = "block";
  }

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
    const list = state.view === "liked" ? state.liked : state.queue;
    heading.textContent = state.view === "liked" ? `Liked Songs (${state.liked.length})` : (state.view === "blend" ? "Blended Mix" : "You might like");
    list.slice(0, maxCards).forEach((t, i) => {
      const card = document.createElement("div");
      card.className = "poster-card";
      card.innerHTML = `
        <img loading="lazy" class="${t.isLetterboxed !== false ? 'crop-yt' : ''}" src="${t.thumbnail || '/assets/logo.png'}" alt="" />
        <div class="poster-overlay">
          <div class="poster-title">${escapeHtml(cleanTitle(t.title, t.artist))}</div>
          <div class="poster-sub">${escapeHtml(t.artist)}</div>
        </div>`;
      card.onclick = () => playQueue(list, i);
      grid.appendChild(card);
    });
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
      p.style.transform = `translate3d(${offset * 155}px, 0, ${-abs * 115}px) scale(${offset === 0 ? 1 : (abs === 1 ? 0.86 : 0.72)}) rotateY(${offset * -15}deg)`;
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
async function runSearch(q) {
  const clean = q.trim();
  if (!clean) return;
  state.activeAlbum = null;
  document.getElementById("albumDetailSection").style.display = "none";

  try {
    const [trackRes, albumRes] = await Promise.all([
      fetch(`${API}/api/search?q=${encodeURIComponent(clean)}`).then(r => r.json()).catch(() => ({ tracks: [] })),
      fetch(`${API}/api/albums?q=${encodeURIComponent(clean)}`).then(r => r.json()).catch(() => ({ albums: [] }))
    ]);
    if (albumRes.albums && albumRes.albums.length) {
      state.albums = albumRes.albums;
    }
    if (trackRes.tracks && trackRes.tracks.length) {
      if (state.view !== "albums") state.view = "discover";
      playQueue(trackRes.tracks, 0);
    } else {
      syncAllUI();
    }
  } catch (_) {}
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
  updateActiveLyric(audio.currentTime);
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

// Boot
if (state.expandedWindow) {
  document.body.classList.add("expanded");
  document.getElementById("expandBtn").textContent = "⤡";
  document.getElementById("railExpand").textContent = "⤡";
}
setMode(state.mode);
(async function boot() {
  try {
    const [tr, al] = await Promise.all([
      fetch(`${API}/api/search?q=${encodeURIComponent("The Weeknd After Hours")}`).then(r => r.json()),
      fetch(`${API}/api/albums?q=${encodeURIComponent("The Weeknd")}`).then(r => r.json())
    ]);
    if (al.albums && al.albums.length) state.albums = al.albums;
    if (tr.tracks && tr.tracks.length) {
      state.queue = tr.tracks;
      state.currentIndex = 0;
      syncAllUI();
    }
  } catch (_) {}
})();
