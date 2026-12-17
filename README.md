# Squad Beats (Fast IFrame Edition v2)

A fast, zero-setup local music player with 3 spatial UI modes, music-adaptive colors, full albums, time-synced lyrics, and a Spotify / YouTube Music playlist importer.

### Speed Upgrades in v2
- **Dual-Deck A/B Pre-Buffering:** Two hidden YouTube IFrame decks silently pre-buffer the next song muted at `0:00` for near-instant skips.
- **Decoupled Search Playback:** Audio starts the moment `/api/search` responds without waiting on `/api/albums`.
- **Persistent HTTP/2 Connection Pool:** Reuses warm sockets to YouTube, YouTube Music, and LRCLIB.
- **Background Spotify Batch Pre-Resolution & Non-VEVO Prioritization:** Resolves upcoming Spotify tracks ahead of time and avoids embed-blocked VEVO uploads.
- **Low-Overhead Video Quality & Preconnect Hints:** Drops hidden video resolution to `small` and preconnects YouTube/thumbnail domains on page load.
- **Persistent Disk Cache:** Saves Spotify matches and recent searches to `%LOCALAPPDATA%\SquadBeats\meta_cache.json` for instant cold-start recall.

---

## How to Run (Windows)
1. Extract this ZIP into any folder.
2. Pick how you want to launch it:
   - **Native Desktop GUI Window:** Double-click **`Run_Desktop_GUI.bat`**
   - **Silent Browser Mode (Zero Terminal):** Double-click **`SquadBeats.vbs`** (stop anytime with **`Stop_SquadBeats.vbs`**)
   - **Build Standalone `.exe`:** Double-click **`Build_SquadBeats_EXE.bat`** to compile **`SquadBeats.exe`** with the Squirtle icon.
   - **Desktop Shortcut:** Double-click **`Create_Squirtle_Shortcut.bat`**.

## Keyboard Shortcuts
- `Space` — Play / Pause
- `←` / `→` — Previous / Next track
- `F` — Expand / Collapse Spatial Window
