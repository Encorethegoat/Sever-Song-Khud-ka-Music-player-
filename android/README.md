# SQUAD BEATS — Standalone Android APK Project (Local Server Inside APK)

A standalone Android Studio project (Kotlin + NanoHTTPD + `youtubedl-android` + Mobile-First Neo-Brutalism WebView) that runs its own ad-free music server locally on `127.0.0.1:8000` inside the APK.

## Included Features
1. **Self-Contained Local Server:** Runs inside an Android `ForegroundService` (`LocalServerService`) using `NanoHTTPD` + `io.github.junkfood02.youtubedl-android:library:0.18.1`, with a 1-tap **SYNC** button in the top bar to update `yt-dlp` nightly without rebuilding the APK.
2. **Mobile-First Neo-Brutalism UI:** Bottom navigation bar, sticky mini-player, full-screen Now Playing sheet, your Squirtle Squad logo, and 4 switchable themes (*Squad Aqua*, *Shell Shock*, *Belly Gold*, *Shades Dark*).
3. **Playlists & Liked Songs:** Create/delete playlists, add tracks from anywhere, heart/like songs, and play local MP3 files.
4. **Local Recommendation Engine:** Analyzes your on-device plays, likes, and followed singers to generate personalized vibe mixes locally.
5. **Follow Singers & Artist Love Analyzer:** Follow/unfollow singers and view a 0–100% Love Score, tier badge (*New Crush* → *Squad Leader*), listening minutes, and leaderboard.
6. **2 Android Home Screen Widgets:**
   - **Squad Beats Player (4x2):** Track title, artist, Squirtle logo, and Prev / Play-Pause / Next controls.
   - **Squad Love Meter (2x2):** Live readout of your #1 Loved Artist, Love %, and tier badge.

## How to Build the APK in Android Studio
1. Extract this ZIP and open the `SquadBeatsAndroid` folder in **Android Studio**.
2. Wait for Gradle Sync to finish (it will download `youtubedl-android` and `nanohttpd`).
3. Go to **Build → Build Bundle(s) / APK(s) → Build APK(s)** (or hit **Run ▶** on your Android phone via USB).
4. After installing, long-press your home screen → **Widgets** → **Squad Beats** to add the 4x2 Player or 2x2 Love Meter widgets.
