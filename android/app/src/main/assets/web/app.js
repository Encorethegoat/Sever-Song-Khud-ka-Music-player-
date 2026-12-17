const API = "http://127.0.0.1:8000";

const state = {
  liked: JSON.parse(localStorage.getItem("sb_liked") || "[]"),
  playlists: JSON.parse(localStorage.getItem("sb_playlists") || "[]"),
  followed: JSON.parse(localStorage.getItem("sb_followed") || "[]"),
  history: JSON.parse(localStorage.getItem("sb_history") || "[]"),
  artistStats: JSON.parse(localStorage.getItem("sb_artist_stats") || "{}"),
  queue: [],
  currentIndex: 0,
  shuffle: false,
  activeLibTab: "liked"
};

function saveState() {
  localStorage.setItem("sb_liked", JSON.stringify(state.liked));
  localStorage.setItem("sb_playlists", JSON.stringify(state.playlists));
  localStorage.setItem("sb_followed", JSON.stringify(state.followed));
  localStorage.setItem("sb_history", JSON.stringify(state.history.slice(0, 50)));
  localStorage.setItem("sb_artist_stats", JSON.stringify(state.artistStats));
}

const audio = document.getElementById("audioPlayer");
const ambientBg = document.getElementById("ambientBg");
const carouselWrap = document.getElementById("carouselWrap");
const seekBar = document.getElementById("seekBar");
const playlistModal = document.getElementById("playlistModal");

let nativeMode = false;
let nativePlaying = false;
let nativeDur = 0;

function escapeHtml(s) {
  return String(s || "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
}

function normalizeArtist(name) {
  return String(name || "Unknown Artist").split(",")[0].split("feat.")[0].trim();
}

function fmtTime(sec) {
  if (!isFinite(sec)) return "0:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

function isLiked(id) { return state.liked.some(t => t.videoId === id); }
function isFollowed(artist) {
  const k = normalizeArtist(artist).toLowerCase();
  return state.followed.some(a => a.toLowerCase() === k);
}

function toggleLike(track) {
  if (!track) return;
  const idx = state.liked.findIndex(t => t.videoId === track.videoId);
  if (idx >= 0) state.liked.splice(idx, 1);
  else state.liked.unshift(track);
  saveState();
  updateDockUI();
  if (document.getElementById("page-liked").classList.contains("active")) renderLikedPage();
  syncWidgets();
}

function toggleFollow(artist) {
  const clean = normalizeArtist(artist);
  if (!clean) return;
  const idx = state.followed.findIndex(a => a.toLowerCase() === clean.toLowerCase());
  if (idx >= 0) state.followed.splice(idx, 1);
  else state.followed.unshift(clean);
  saveState();
  if (document.getElementById("page-blend").classList.contains("active")) renderBlendPage();
  syncWidgets();
}

function recordPlay(track) {
  state.history = state.history.filter(h => h.videoId !== track.videoId);
  state.history.unshift({ ...track, ts: Date.now() });
  const artist = normalizeArtist(track.artist);
  const k = artist.toLowerCase();
  if (!state.artistStats[k]) state.artistStats[k] = { name: artist, plays: 0, seconds: 0, thumb: track.thumbnail || "" };
  state.artistStats[k].plays += 1;
  state.artistStats[k].seconds += (track.durationSec || 180);
  if (track.thumbnail) state.artistStats[k].thumb = track.thumbnail;
  saveState();
  syncWidgets();
}

function computeLoveRankings() {
  const map = {};
  const ensure = (raw, thumb) => {
    const clean = normalizeArtist(raw);
    const k = clean.toLowerCase();
    if (!map[k]) map[k] = { key: k, name: clean, plays: 0, seconds: 0, likes: 0, playlistAdds: 0, followed: false, thumb: thumb || "" };
    if (thumb && !map[k].thumb) map[k].thumb = thumb;
    return map[k];
  };
  Object.values(state.artistStats).forEach(st => { const e = ensure(st.name, st.thumb); e.plays += st.plays; e.seconds += st.seconds; });
  state.liked.forEach(t => { ensure(t.artist, t.thumbnail).likes += 1; });
  state.playlists.forEach(pl => pl.tracks.forEach(t => { ensure(t.artist, t.thumbnail).playlistAdds += 1; }));
  state.followed.forEach(a => { ensure(a, "").followed = true; });

  return Object.values(map).map(e => {
    const score = Math.min(100, Math.min(45, e.plays * 6) + Math.min(25, e.likes * 8) + Math.min(12, Math.floor(e.seconds / 180) * 2) + Math.min(8, e.playlistAdds * 3) + (e.followed ? 10 : 0));
    const tier = score >= 90 ? "Top Listener" : score >= 70 ? "Super Fan" : score >= 45 ? "Regular" : score >= 20 ? "Listener" : "New";
    return { ...e, score, tier, minutes: Math.max(1, Math.round(e.seconds / 60)) };
  }).sort((a, b) => b.score - a.score);
}

function syncWidgets() {
  if (!window.AndroidBridge) return;
  const cur = state.queue[state.currentIndex];
  if (cur) window.AndroidBridge.syncNowPlaying(cur.title, cur.artist, nativeMode ? nativePlaying : !audio.paused);
  const ranked = computeLoveRankings();
  if (ranked.length) window.AndroidBridge.syncTopArtist(ranked[0].name, ranked[0].score, ranked[0].tier);
}

// ------------------------------------------------------------------
// PAGE NAVIGATION
// ------------------------------------------------------------------
function switchPage(pageName) {
  document.querySelectorAll(".page").forEach(p => p.classList.remove("active"));
  document.getElementById(`page-${pageName}`)?.classList.add("active");
  document.querySelectorAll(".nav-tab").forEach(t => t.classList.toggle("active", t.dataset.page === pageName));

  if (pageName === "liked") renderLikedPage();
  if (pageName === "blend") renderBlendPage();
}

document.querySelectorAll(".nav-tab").forEach(tab => {
  tab.addEventListener("click", () => switchPage(tab.dataset.page));
});

// ------------------------------------------------------------------
// HOME: 3D COVERFLOW CAROUSEL
// ------------------------------------------------------------------
function renderCarousel() {
  carouselWrap.innerHTML = "";
  if (!state.queue.length) {
    carouselWrap.innerHTML = `
      <div class="cf-card" style="transform:translate3d(0,0,0) scale(1); z-index:5;">
        <img src="assets/logo.png" alt="Squad Beats" />
        <div class="cf-footer">
          <div class="cf-artist">Squad Beats</div>
          <div class="cf-title">Search a song to begin</div>
        </div>
      </div>`;
    return;
  }

  const total = state.queue.length;
  [-2, -1, 0, 1, 2].forEach(offset => {
    if (total === 1 && offset !== 0) return;
    if (total === 2 && Math.abs(offset) > 1) return;
    const idx = (state.currentIndex + offset + total * 10) % total;
    const track = state.queue[idx];
    const abs = Math.abs(offset);

    const card = document.createElement("div");
    card.className = "cf-card";
    card.style.transform = `translate3d(${offset * 68}px, 0, ${-abs * 90}px) scale(${offset === 0 ? 1 : (abs === 1 ? 0.84 : 0.70)}) rotateY(${offset * -18}deg)`;
    card.style.opacity = offset === 0 ? 1 : (abs === 1 ? 0.86 : 0.55);
    card.style.zIndex = 10 - abs;
    card.innerHTML = `
      <img src="${track.thumbnail || 'assets/logo.png'}" alt="" />
      <div class="cf-footer">
        <div class="cf-artist">${escapeHtml(track.artist)}</div>
        <div class="cf-title">${escapeHtml(track.title)}</div>
      </div>
    `;
    card.addEventListener("click", () => {
      if (offset === 0) togglePlay();
      else playIndex(idx);
    });
    carouselWrap.appendChild(card);
  });

  const active = state.queue[state.currentIndex];
  if (active && active.thumbnail) {
    ambientBg.style.backgroundImage = `url('${active.thumbnail}')`;
  }
  updateDockUI();
}

let touchStartX = 0;
carouselWrap.addEventListener("touchstart", (e) => { touchStartX = e.changedTouches[0].clientX; }, { passive: true });
carouselWrap.addEventListener("touchend", (e) => {
  const dx = e.changedTouches[0].clientX - touchStartX;
  if (Math.abs(dx) > 40) {
    if (dx < 0) playNext();
    else playPrev();
  }
}, { passive: true });

function updateDockUI() {
  const t = state.queue[state.currentIndex];
  const playing = nativeMode ? nativePlaying : (!audio.paused && !!audio.src);
  document.getElementById("playBtn").textContent = playing ? "❚❚" : "▶";
  if (t) {
    document.getElementById("dockArt").src = t.thumbnail || "assets/logo.png";
    document.getElementById("dockArtist").textContent = t.artist;
    document.getElementById("dockTitle").textContent = t.title;
    const likeBtn = document.getElementById("likeBtn");
    const liked = isLiked(t.videoId);
    likeBtn.textContent = liked ? "♥" : "♡";
    likeBtn.classList.toggle("liked", liked);
  }
}

// ------------------------------------------------------------------
// PLAYBACK + ADJACENT PREFETCH
// ------------------------------------------------------------------
function prefetchAdjacent() {
  if (!window.AndroidBridge?.prefetchVideoId || state.queue.length < 2) return;
  const total = state.queue.length;
  const nextT = state.queue[(state.currentIndex + 1) % total];
  const prevT = state.queue[(state.currentIndex - 1 + total) % total];
  if (nextT && !nextT.localUrl) window.AndroidBridge.prefetchVideoId(nextT.videoId);
  if (prevT && prevT.videoId !== nextT?.videoId && !prevT.localUrl) window.AndroidBridge.prefetchVideoId(prevT.videoId);
}

function playQueue(tracks, startIdx = 0) {
  if (!tracks.length) return;
  state.queue = tracks;
  playIndex(startIdx);
}

function playIndex(idx) {
  if (idx < 0 || idx >= state.queue.length) return;
  state.currentIndex = idx;
  const track = state.queue[idx];
  recordPlay(track);
  renderCarousel();

  seekBar.value = 0;
  document.getElementById("curTime").textContent = "0:00";
  document.getElementById("durTime").textContent = track.duration || "0:00";

  if (!track.localUrl && window.AndroidBridge?.playVideoId) {
    nativeMode = true;
    audio.pause();
    window.AndroidBridge.playVideoId(track.videoId);
    setTimeout(prefetchAdjacent, 300);
  } else {
    nativeMode = false;
    if (window.AndroidBridge?.stopNative) window.AndroidBridge.stopNative();
    audio.pause();
    audio.src = track.localUrl || `${API}/api/stream/${encodeURIComponent(track.videoId)}?t=${Date.now()}`;
    audio.load();
    audio.play().catch(() => {});
  }
}

function togglePlay() {
  if (nativeMode && window.AndroidBridge?.toggleNativePlay) {
    window.AndroidBridge.toggleNativePlay();
    return;
  }
  if (!audio.src && state.queue.length) { playIndex(state.currentIndex); return; }
  if (audio.paused) audio.play().catch(() => {});
  else audio.pause();
  updateDockUI();
}

function playNext() {
  if (!state.queue.length) return;
  if (state.shuffle && state.queue.length > 1) {
    let n = Math.floor(Math.random() * state.queue.length);
    if (n === state.currentIndex) n = (n + 1) % state.queue.length;
    playIndex(n);
  } else {
    playIndex((state.currentIndex + 1) % state.queue.length);
  }
}

function playPrev() {
  if (!state.queue.length) return;
  playIndex((state.currentIndex - 1 + state.queue.length) % state.queue.length);
}

window.onNativeAudioState = (playing, pos, dur) => {
  nativePlaying = playing;
  nativeDur = dur || 0;
  if (dur > 0) {
    seekBar.value = Math.min(100, (pos / dur) * 100);
    document.getElementById("curTime").textContent = fmtTime(pos);
    document.getElementById("durTime").textContent = fmtTime(dur);
  }
  updateDockUI();
  syncWidgets();
};

window.onNativeAudioEnded = () => playNext();
window.onNativeAudioError = () => { nativePlaying = false; updateDockUI(); };

window.squadWidgetCommand = (cmd) => {
  if (cmd === "toggle") togglePlay();
  else if (cmd === "next") playNext();
  else if (cmd === "prev") playPrev();
  else if (cmd === "open_artists") switchPage("blend");
};

window.squadHandleBack = () => {
  if (playlistModal.classList.contains("open")) {
    playlistModal.classList.remove("open");
    return true;
  }
  if (!document.getElementById("page-home").classList.contains("active")) {
    switchPage("home");
    return true;
  }
  return false;
};

seekBar.addEventListener("input", () => {
  if (nativeMode && nativeDur > 0 && window.AndroidBridge?.seekNative) {
    const sec = Math.floor((seekBar.value / 100) * nativeDur);
    window.AndroidBridge.seekNative(sec);
    document.getElementById("curTime").textContent = fmtTime(sec);
  } else if (isFinite(audio.duration)) {
    audio.currentTime = (seekBar.value / 100) * audio.duration;
  }
});

document.getElementById("playBtn").addEventListener("click", togglePlay);
document.getElementById("prevBtn").addEventListener("click", playPrev);
document.getElementById("nextBtn").addEventListener("click", playNext);
document.getElementById("likeBtn").addEventListener("click", () => toggleLike(state.queue[state.currentIndex]));
document.getElementById("addPlBtn").addEventListener("click", openPlaylistModal);
document.getElementById("dockCenterPill").addEventListener("click", () => switchPage("blend"));

// ------------------------------------------------------------------
// SHARED TRACK LIST RENDERER
// ------------------------------------------------------------------
function renderTrackList(container, tracks, emptyMsg) {
  container.innerHTML = "";
  if (!tracks.length) {
    container.innerHTML = `<div style="text-align:center; padding:24px; color:var(--text-sub); font-size:0.84rem;">${emptyMsg}</div>`;
    return;
  }
  const frag = document.createDocumentFragment();
  tracks.forEach((t, idx) => {
    const el = document.createElement("div");
    el.className = "row-item";
    el.innerHTML = `
      <img loading="lazy" src="${t.thumbnail || 'assets/logo.png'}" alt="" />
      <div class="row-meta">
        <div class="row-title">${escapeHtml(t.title)}</div>
        <div class="row-sub">${escapeHtml(t.artist)} • ${escapeHtml(t.duration || '--:--')}</div>
      </div>
      <button class="dock-btn ${isLiked(t.videoId) ? 'liked' : ''}">${isLiked(t.videoId) ? '♥' : '♡'}</button>
    `;
    el.addEventListener("click", (e) => {
      if (e.target.closest("button")) {
        e.stopPropagation();
        toggleLike(t);
        renderTrackList(container, tracks, emptyMsg);
        return;
      }
      playQueue(tracks, idx);
      switchPage("home");
    });
    frag.appendChild(el);
  });
  container.appendChild(frag);
}

// ------------------------------------------------------------------
// PAGE 2: SEARCH
// ------------------------------------------------------------------
async function runSearch(q) {
  if (!q.trim()) return;
  const resEl = document.getElementById("searchResults");
  resEl.innerHTML = `<div style="text-align:center; padding:20px; color:var(--text-sub);">Searching...</div>`;
  try {
    const r = await fetch(`${API}/api/search?q=${encodeURIComponent(q.trim())}`);
    const d = await r.json();
    renderTrackList(resEl, d.tracks || [], "No tracks found.");
  } catch (_) {
    resEl.innerHTML = `<div style="text-align:center; padding:20px; color:var(--text-sub);">Try again in a moment.</div>`;
  }
}

document.getElementById("searchForm").addEventListener("submit", (e) => {
  e.preventDefault();
  runSearch(document.getElementById("searchInput").value);
});
document.querySelectorAll(".quick-q").forEach(b => b.addEventListener("click", () => {
  document.getElementById("searchInput").value = b.dataset.q;
  runSearch(b.dataset.q);
}));

document.getElementById("localMp3Input").addEventListener("change", (e) => {
  const files = Array.from(e.target.files || []);
  if (!files.length) return;
  const tracks = files.map((file, i) => ({
    videoId: `local_${Date.now()}_${i}`,
    title: file.name.replace(/\.[^/.]+$/, ""),
    artist: "Device",
    duration: "MP3",
    durationSec: 180,
    thumbnail: "assets/logo.png",
    localUrl: URL.createObjectURL(file)
  }));
  playQueue(tracks, 0);
  switchPage("home");
});

// ------------------------------------------------------------------
// PAGE 3: LIKED & PLAYLISTS
// ------------------------------------------------------------------
function renderLikedPage() {
  const chips = document.getElementById("libraryChips");
  const list = document.getElementById("libraryList");
  chips.innerHTML = "";

  const tabs = [
    { id: "liked", label: `Liked (${state.liked.length})`, tracks: state.liked },
    { id: "recents", label: `Recents (${state.history.length})`, tracks: state.history },
    ...state.playlists.map(pl => ({ id: pl.id, label: `${pl.name} (${pl.tracks.length})`, tracks: pl.tracks }))
  ];

  let active = tabs.find(t => t.id === state.activeLibTab) || tabs[0];
  tabs.forEach(tab => {
    const b = document.createElement("button");
    b.className = "glass-btn" + (tab.id === active.id ? " accent" : "");
    b.textContent = tab.label;
    b.addEventListener("click", () => {
      state.activeLibTab = tab.id;
      renderLikedPage();
    });
    chips.appendChild(b);
  });

  renderTrackList(list, active.tracks, "No songs here yet.");
}

document.getElementById("newPlaylistBtn").addEventListener("click", () => {
  const name = prompt("Playlist name:");
  if (!name || !name.trim()) return;
  const pl = { id: `pl_${Date.now()}`, name: name.trim(), tracks: [] };
  state.playlists.unshift(pl);
  saveState();
  state.activeLibTab = pl.id;
  renderLikedPage();
});

// ------------------------------------------------------------------
// PAGE 4: BLEND & ARTIST SPOTLIGHT CARD (image_2a8462.jpg style)
// ------------------------------------------------------------------
function renderBlendPage() {
  const ranked = computeLoveRankings();
  const curTrack = state.queue[state.currentIndex];
  const hero = ranked[0] || {
    name: curTrack ? normalizeArtist(curTrack.artist) : "The Weeknd",
    score: 0,
    plays: 0,
    likes: 0,
    minutes: 0,
    tier: "New",
    followed: curTrack ? isFollowed(curTrack.artist) : false,
    thumb: curTrack?.thumbnail || "assets/logo.png"
  };

  const heroCard = document.getElementById("artistHeroCard");
  heroCard.innerHTML = `
    <div class="artist-card-top">
      <img class="artist-portrait" src="${hero.thumb || 'assets/logo.png'}" alt="" />
      <div class="artist-bio-col">
        <div class="artist-hero-name">${escapeHtml(hero.name)}</div>
        <div class="artist-hero-desc">
          ${hero.score}% Love Match • ${escapeHtml(hero.tier)}<br/>
          ${hero.plays} plays • ${hero.likes} liked • ${hero.minutes} min listened
        </div>
        <div class="meter-track"><div class="meter-fill" style="width:${hero.score}%;"></div></div>
      </div>
    </div>
    <div class="artist-card-bottom">
      <div class="circle-controls">
        <button id="heroPrev" class="circle-btn">⏮</button>
        <button id="heroNext" class="circle-btn">⏭</button>
        <button id="heroPlay" class="circle-btn primary">▶</button>
        <button id="heroShuffle" class="circle-btn">⇄</button>
      </div>
      <button id="heroFollowBtn" class="follow-pill-dark">
        ${hero.followed ? "✓ Following" : "+ Follow"}
      </button>
    </div>
  `;

  document.getElementById("heroPrev").onclick = playPrev;
  document.getElementById("heroNext").onclick = playNext;
  document.getElementById("heroPlay").onclick = async () => {
    await runArtistMix(hero.name);
  };
  document.getElementById("heroShuffle").onclick = () => {
    state.shuffle = !state.shuffle;
  };
  document.getElementById("heroFollowBtn").onclick = () => toggleFollow(hero.name);

  const lb = document.getElementById("loveLeaderboard");
  lb.innerHTML = "";
  if (!ranked.length) {
    lb.innerHTML = `<div style="text-align:center; padding:18px; color:var(--text-sub); font-size:0.82rem;">Listen to tracks to rank your favorite artists.</div>`;
    return;
  }
  ranked.slice(0, 8).forEach((r, i) => {
    const el = document.createElement("div");
    el.className = "row-item";
    el.innerHTML = `
      <div style="font-weight:800; width:24px; color:var(--accent);">#${i + 1}</div>
      <img src="${r.thumb || 'assets/logo.png'}" alt="" />
      <div class="row-meta">
        <div class="row-title">${escapeHtml(r.name)}</div>
        <div class="row-sub">${escapeHtml(r.tier)} • ${r.plays} plays • ${r.minutes}m</div>
      </div>
      <div style="font-weight:800;">${r.score}%</div>
    `;
    el.addEventListener("click", () => runArtistMix(r.name));
    lb.appendChild(el);
  });
}

async function runArtistMix(artistName) {
  try {
    const r = await fetch(`${API}/api/search?q=${encodeURIComponent(artistName + " best songs")}`);
    const d = await r.json();
    if (d.tracks && d.tracks.length) {
      playQueue(d.tracks.slice(0, 10), 0);
      switchPage("home");
    }
  } catch (_) {}
}

document.getElementById("createBlendBtn").addEventListener("click", async () => {
  const a = document.getElementById("blendArtistA").value.trim() || "The Weeknd";
  const b = document.getElementById("blendArtistB").value.trim() || "Seedhe Maut";
  const st = document.getElementById("blendStatus");
  st.textContent = `Blending ${a} + ${b}...`;
  try {
    const [rA, rB] = await Promise.all([
      fetch(`${API}/api/search?q=${encodeURIComponent(a + " songs")}`).then(r => r.json()),
      fetch(`${API}/api/search?q=${encodeURIComponent(b + " songs")}`).then(r => r.json())
    ]);
    const listA = rA.tracks || [];
    const listB = rB.tracks || [];
    const blended = [];
    for (let i = 0; i < Math.max(listA.length, listB.length) && blended.length < 12; i++) {
      if (listA[i]) blended.push(listA[i]);
      if (listB[i]) blended.push(listB[i]);
    }
    if (blended.length) {
      st.textContent = "";
      playQueue(blended, 0);
      switchPage("home");
    } else {
      st.textContent = "Could not blend those artists right now.";
    }
  } catch (_) {
    st.textContent = "Try again in a moment.";
  }
});

// ------------------------------------------------------------------
// ADD TO PLAYLIST MODAL
// ------------------------------------------------------------------
function openPlaylistModal() {
  const cur = state.queue[state.currentIndex];
  const list = document.getElementById("modalPlList");
  list.innerHTML = "";
  state.playlists.forEach(pl => {
    const el = document.createElement("div");
    el.className = "row-item";
    el.innerHTML = `<div class="row-meta"><div class="row-title">+ ${escapeHtml(pl.name)}</div><div class="row-sub">${pl.tracks.length} songs</div></div>`;
    el.addEventListener("click", () => {
      if (cur && !pl.tracks.some(t => t.videoId === cur.videoId)) {
        pl.tracks.push(cur);
        saveState();
      }
      playlistModal.classList.remove("open");
    });
    list.appendChild(el);
  });
  playlistModal.classList.add("open");
}

document.getElementById("closePlModal").addEventListener("click", () => playlistModal.classList.remove("open"));
document.getElementById("modalNewPlForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const cur = state.queue[state.currentIndex];
  const inp = document.getElementById("modalNewPlInput");
  const name = inp.value.trim();
  if (!name) return;
  state.playlists.unshift({ id: `pl_${Date.now()}`, name, tracks: cur ? [cur] : [] });
  inp.value = "";
  saveState();
  playlistModal.classList.remove("open");
});

// ------------------------------------------------------------------
// BOOT
// ------------------------------------------------------------------
async function bootCarousel() {
  if (state.history.length >= 3) {
    state.queue = state.history.slice(0, 10);
    state.currentIndex = 0;
    renderCarousel();
    return;
  }
  renderCarousel();
  try {
    const r = await fetch(`${API}/api/search?q=${encodeURIComponent("The Weeknd best songs")}`);
    const d = await r.json();
    if (d.tracks && d.tracks.length) {
      state.queue = d.tracks.slice(0, 10);
      state.currentIndex = 0;
      renderCarousel();
    }
  } catch (_) {
    setTimeout(bootCarousel, 700);
  }
}

bootCarousel();
