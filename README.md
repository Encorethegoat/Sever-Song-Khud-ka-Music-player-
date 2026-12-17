# SQUAD BEATS — Neo-Brutalism Theme Extension & Ad-Free Music Player

A Python + HTML Neo-Brutalism music player and Chrome/Edge/Brave Manifest V3 extension themed directly around your Squirtle Squad logo palette.

## Color Themes (Extracted from Your Logo)
1. **Squad Aqua** — Mint Teal (`#92C7BB`), Warm Cream (`#FAF6EC`), Belly Gold (`#F3DE8A`), Shell Red (`#C84B31`), Shades Black (`#111111`)
2. **Shell Shock** — Shell Red (`#C84B31`) primary with Cream cards & Aqua accents
3. **Belly Gold** — Sunburst Yellow (`#F3DE8A`) primary with Aqua cards & Shell Red buttons
4. **Shades Dark** — Pitch Black (`#121212`) dark brutalism with Neon Aqua borders & Gold offset shadows

## 1. Run the Python + HTML Ad-Free Music Server
```bash
cd backend
pip install -r requirements.txt
python server.py
```
Then open **http://127.0.0.1:8000** in your browser for the full Neo-Brutalism web player (also supports playing local MP3 files directly).

## 2. Install the Browser Extension (Chrome / Edge / Brave)
1. Open `chrome://extensions` (or `edge://extensions`).
2. Enable **Developer mode** (top-right toggle).
3. Click **Load unpacked** and select the `extension/` folder inside this zip.
4. Click the Squirtle Squad icon in your toolbar to:
   - Switch between all 4 Neo-Brutalism themes
   - Click **THEME THIS TAB** to apply the Neo-Brutalism styling to any open webpage
   - Search and stream ad-free music directly in the popup (when `server.py` is running)
