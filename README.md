# Squad Beats

A self-hosted, ad-free music player ecosystem featuring a **Spatial Web App**, a **Standalone Android App** (with its own on-device server), and a **Neo-Brutalist Browser Extension**.

---

## Features

### Web Player (`web/` + `backend/`)
- **3 Switchable Spatial Modes:**
  - **Spatial Window:** Frosted glass desktop layout with a vertical icon rail, `Up Next` & `Continue Listening` sidebar, `Now Playing` hero banner, and expandable full-viewport mode (`F`).
  - **CoverFlow Stage:** 3D fanned album-art carousel with floating glass transport dock.
  - **Focus Card:** Centered ambient music card with adaptive glow and quick follow/save controls.
- **Music-Adaptive Theme:** Automatically extracts the dominant color palette from the active track's artwork and updates the ambient backdrop, glass tint, accents, and seek bar.
- **Albums & Tracklists:** Browse full albums (`/api/albums`) and open complete numbered album tracklists (`/api/album/{id}`).
- **Time-Synced Lyrics:** Powered by LRCLIB (`/api/lyrics`) with live line highlighting, auto-scroll, and click-to-seek.
- **Fast Local Engine:** Parallel InnerTube client racing with `yt-dlp` fallback, background next-track prefetching, and local `.audio_cache` streaming with HTTP `Range` support.
- **1-Click Windows Launcher:** Double-click `Start_SquadBeats.bat` to auto-install dependencies, create a Desktop shortcut with the Squirtle icon, start the server, and open the app.

### Standalone Android App (`android/`)
- **Self-Contained Local Server:** Runs `NanoHTTPD` + `youtubedl-android` inside an Android `ForegroundService` with a native `MediaPlayer` audio engine.
- **Mobile UI:** 3D CoverFlow Home, Search, Liked/Playlists, and a Blend & Artist Spotlight page with love-score analytics.
- **Home-Screen Widgets:** Includes a `4x2` Player Control widget and a `2x2` Top Artist Love Meter widget.

### Browser Extension (`extension/`)
- **Manifest V3 Extension** for Chrome, Edge, and Brave with 4 Neo-Brutalist themes (*Squad Aqua*, *Shell Shock*, *Belly Gold*, *Shades Dark*), popup player, and 1-click tab theme injection.

---

## Repository Structure

```text
SquadBeats/
├── backend/                     # FastAPI local music & lyrics server
│   ├── server.py
│   └── requirements.txt
├── web/                         # Spatial Web UI (HTML, CSS, JS, logo)
│   ├── index.html
│   ├── styles.css
│   ├── app.js
│   └── assets/logo.png
├── android/                     # Standalone Android Studio project (Kotlin)
├── extension/                   # Chrome/Edge/Brave Manifest V3 extension
├── assets/                      # Launcher icons (squirtle.ico / squirtle.png)
├── Start_SquadBeats.bat         # 1-click Windows launcher
├── Create_Squirtle_Shortcut.bat # Creates Desktop shortcut with Squirtle icon
├── .gitignore
├── .gitattributes
└── LICENSE
```

---

## Quick Start

### 1. Web App (Windows — 1-Click)
Double-click **`Start_SquadBeats.bat`**. It automatically detects Python 3, installs packages from `backend/requirements.txt`, creates your Desktop shortcut, and opens `http://127.0.0.1:8000`.

### 2. Web App (Linux / macOS / Manual)
```bash
pip install -r backend/requirements.txt
python backend/server.py
```
Open **`http://127.0.0.1:8000`** in your browser.

**Keyboard Shortcuts:**
- `Space` — Play / Pause
- `←` / `→` — Previous / Next track
- `F` — Expand / Collapse Spatial Window

### 3. Android APK
1. Open the `android/` folder in **Android Studio**.
2. Let Gradle Sync finish, then click **Build → Build Bundle(s) / APK(s) → Build APK(s)** (or **Run ▶** directly to your phone).

### 4. Browser Extension
1. Open `chrome://extensions` (or `edge://extensions`) and enable **Developer mode**.
2. Click **Load unpacked** and select the `extension/` folder.
3. Make sure `backend/server.py` is running for popup streaming.

---

## Disclaimer
Built for personal, educational, and local use.
