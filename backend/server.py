import asyncio
import mimetypes
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import httpx
import yt_dlp
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

app = FastAPI(title="Squad Beats Web Server")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

ROOT_DIR = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT_DIR / "web"
CACHE_DIR = Path(__file__).resolve().parent / ".audio_cache"
CACHE_DIR.mkdir(exist_ok=True)

STREAM_CACHE: Dict[str, Tuple[str, str, Dict[str, str], float]] = {}
SEARCH_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
ALBUM_SEARCH_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
ALBUM_DETAIL_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
LYRICS_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
STREAM_TTL = 1500

def _get_cookie_file() -> Optional[str]:
    candidates = [
        os.environ.get("YT_COOKIES_PATH", ""),
        "/etc/secrets/cookies.txt",
        str(Path(__file__).resolve().parent / "cookies.txt"),
        str(ROOT_DIR / "cookies.txt"),
    ]
    for path in candidates:
        if path and Path(path).is_file() and Path(path).stat().st_size > 10:
            return path
    return None

SEARCH_TTL = 600


def _parse_dur_sec(dur_str: str) -> int:
    parts = [int(p) for p in dur_str.split(":") if p.isdigit()]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 180


def _extract_video_renderers(node: Any, out: List[Dict[str, Any]], limit: int = 16):
    if node is None or len(out) >= limit:
        return
    if isinstance(node, dict):
        if "videoRenderer" in node:
            vr = node["videoRenderer"]
            vid = vr.get("videoId")
            if vid:
                title_runs = vr.get("title", {}).get("runs", [])
                title = title_runs[0].get("text", "Untitled") if title_runs else "Untitled"
                owner_runs = vr.get("ownerText", {}).get("runs", [])
                artist = (
                    owner_runs[0].get("text", "Unknown Artist").replace(" - Topic", "")
                    if owner_runs
                    else "Unknown Artist"
                )
                dur_str = vr.get("lengthText", {}).get("simpleText", "--:--")
                out.append({
                    "videoId": vid,
                    "title": title,
                    "artist": artist,
                    "duration": dur_str,
                    "durationSec": _parse_dur_sec(dur_str),
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "isLetterboxed": True,
                })
            return
        for val in node.values():
            if len(out) >= limit:
                break
            _extract_video_renderers(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_video_renderers(item, out, limit)


def _extract_ytm_albums(node: Any, out: List[Dict[str, Any]], limit: int = 12):
    if node is None or len(out) >= limit:
        return
    if isinstance(node, dict):
        if "musicResponsiveListItemRenderer" in node:
            item = node["musicResponsiveListItemRenderer"]
            nav = item.get("navigationEndpoint", {}).get("browseEndpoint", {})
            browse_id = nav.get("browseId", "")
            if browse_id:
                cols = item.get("flexColumns", [])
                title = "Album"
                subtitle = ""
                if len(cols) > 0:
                    runs = cols[0].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    if runs:
                        title = runs[0].get("text", "Album")
                if len(cols) > 1:
                    runs = cols[1].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    subtitle = "".join(r.get("text", "") for r in runs)
                thumbs = (
                    item.get("thumbnail", {})
                    .get("musicThumbnailRenderer", {})
                    .get("thumbnail", {})
                    .get("thumbnails", [])
                )
                thumb = thumbs[-1].get("url", "") if thumbs else ""
                if thumb and "lh3.googleusercontent.com" in thumb:
                    thumb = thumb.split("=")[0] + "=w544-h544-l90-rj"
                parts = [p.strip() for p in subtitle.split("•") if p.strip()]
                artist = parts[1] if len(parts) > 1 else (parts[0] if parts else "Artist")
                year = parts[2] if len(parts) > 2 else ""
                out.append({
                    "albumId": browse_id,
                    "title": title,
                    "artist": artist,
                    "year": year,
                    "thumbnail": thumb,
                    "isSquare": True,
                })
            return
        for val in node.values():
            if len(out) >= limit:
                break
            _extract_ytm_albums(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_ytm_albums(item, out, limit)


def _extract_web_playlists(node: Any, out: List[Dict[str, Any]], limit: int = 12):
    if node is None or len(out) >= limit:
        return
    if isinstance(node, dict):
        if "playlistRenderer" in node:
            pr = node["playlistRenderer"]
            pid = pr.get("playlistId")
            if pid:
                title = pr.get("title", {}).get("simpleText", "Album")
                owner_runs = pr.get("shortBylineText", {}).get("runs", [])
                artist = owner_runs[0].get("text", "Artist") if owner_runs else "Artist"
                thumbs = pr.get("thumbnails", [{}])[0].get("thumbnails", [])
                thumb = thumbs[-1].get("url", "") if thumbs else ""
                count = pr.get("videoCount", "")
                out.append({
                    "albumId": pid,
                    "title": title,
                    "artist": artist,
                    "year": f"{count} tracks" if count else "",
                    "thumbnail": thumb,
                    "isSquare": False,
                })
            return
        for val in node.values():
            if len(out) >= limit:
                break
            _extract_web_playlists(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_web_playlists(item, out, limit)


async def _search_innertube(query: str, limit: int = 16) -> List[Dict[str, Any]]:
    payload = {
        "query": query,
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": "2.20261201.00.00",
                "hl": "en",
                "gl": "US",
            }
        },
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        resp = await client.post(
            "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
            json=payload,
            headers=headers,
        )
        if resp.status_code != 200:
            return []
        tracks: List[Dict[str, Any]] = []
        _extract_video_renderers(resp.json(), tracks, limit)
        return tracks


async def _search_albums(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    # 1. Try YouTube Music WEB_REMIX Albums search (gives real square album art!)
    ytm_payload = {
        "query": query,
        "params": "EgWKAQIYAWoKEAMQBBAJEAoQBQ%3D%3D",
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": "1.20261201.01.00",
                "hl": "en",
                "gl": "US",
            }
        },
    }
    ytm_headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/json",
        "Origin": "https://music.youtube.com",
        "Referer": "https://music.youtube.com/",
    }
    albums: List[Dict[str, Any]] = []
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.post(
                "https://music.youtube.com/youtubei/v1/search?prettyPrint=false",
                json=ytm_payload,
                headers=ytm_headers,
            )
            if resp.status_code == 200:
                _extract_ytm_albums(resp.json(), albums, limit)
    except Exception:
        pass

    if albums:
        return albums

    # 2. Fallback to YouTube WEB playlist/album search
    web_payload = {
        "query": f"{query} full album",
        "params": "EgIQAw%3D%3D",
        "context": {
            "client": {
                "clientName": "WEB",
                "clientVersion": "2.20261201.00.00",
                "hl": "en",
                "gl": "US",
            }
        },
    }
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.post(
                "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
                json=web_payload,
                headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            )
            if resp.status_code == 200:
                _extract_web_playlists(resp.json(), albums, limit)
    except Exception:
        pass

    return albums


def _extract_ytm_album_tracks(node: Any, out: List[Dict[str, Any]], default_artist: str, default_thumb: str):
    if node is None:
        return
    if isinstance(node, dict):
        if "musicResponsiveListItemRenderer" in node:
            item = node["musicResponsiveListItemRenderer"]
            vid = item.get("playlistItemData", {}).get("videoId")
            if not vid:
                vid = (
                    item.get("overlay", {})
                    .get("musicItemThumbnailOverlayRenderer", {})
                    .get("content", {})
                    .get("musicPlayButtonRenderer", {})
                    .get("playNavigationEndpoint", {})
                    .get("watchEndpoint", {})
                    .get("videoId")
                )
            if vid:
                cols = item.get("flexColumns", [])
                title = "Track"
                artist = default_artist
                if len(cols) > 0:
                    runs = cols[0].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    if runs:
                        title = runs[0].get("text", "Track")
                if len(cols) > 1:
                    runs = cols[1].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    if runs:
                        cand = runs[0].get("text", "")
                        if cand and not cand.replace(",", "").isdigit():
                            artist = cand
                fixed = item.get("fixedColumns", [])
                dur_str = "--:--"
                if fixed:
                    runs = fixed[0].get("musicResponsiveListItemFixedColumnRenderer", {}).get("text", {}).get("runs", [])
                    if runs:
                        dur_str = runs[0].get("text", "--:--")
                out.append({
                    "videoId": vid,
                    "title": title,
                    "artist": artist,
                    "duration": dur_str,
                    "durationSec": _parse_dur_sec(dur_str),
                    "thumbnail": default_thumb or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "isLetterboxed": not bool(default_thumb),
                })
            return
        for val in node.values():
            _extract_ytm_album_tracks(val, out, default_artist, default_thumb)
    elif isinstance(node, list):
        for item in node:
            _extract_ytm_album_tracks(item, out, default_artist, default_thumb)


async def _fetch_album_detail(album_id: str) -> Dict[str, Any]:
    # 1. Try YouTube Music browse endpoint (works for MPREb_... and VLPL...)
    browse_id = album_id if album_id.startswith(("MPREb_", "VL")) else f"VL{album_id}"
    payload = {
        "browseId": browse_id,
        "context": {
            "client": {
                "clientName": "WEB_REMIX",
                "clientVersion": "1.20261201.01.00",
                "hl": "en",
                "gl": "US",
            }
        },
    }
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        "Content-Type": "application/json",
        "Origin": "https://music.youtube.com",
        "Referer": "https://music.youtube.com/",
    }
    tracks: List[Dict[str, Any]] = []
    title = "Album"
    artist = "Artist"
    thumb = ""

    try:
        async with httpx.AsyncClient(timeout=9.0, follow_redirects=True) as client:
            resp = await client.post(
                "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false",
                json=payload,
                headers=headers,
            )
            if resp.status_code == 200:
                data = resp.json()
                hdr = data.get("header", {}).get("musicDetailHeaderRenderer") or {}
                if not hdr:
                    # Newer YTM responsive header
                    tabs = data.get("contents", {}).get("twoColumnBrowseResultsRenderer", {}).get("tabs", [])
                    if tabs:
                        sec = tabs[0].get("tabRenderer", {}).get("content", {}).get("sectionListRenderer", {}).get("contents", [])
                        if sec:
                            hdr = sec[0].get("musicResponsiveHeaderRenderer") or {}
                t_runs = hdr.get("title", {}).get("runs", [])
                if t_runs:
                    title = t_runs[0].get("text", title)
                s_runs = hdr.get("subtitle", {}).get("runs", [])
                if s_runs:
                    parts = [r.get("text", "").strip() for r in s_runs if r.get("text", "").strip() not in ("", "•")]
                    if len(parts) > 1:
                        artist = parts[1]
                    elif parts:
                        artist = parts[0]
                thumbs = (
                    hdr.get("thumbnail", {})
                    .get("croppedSquareThumbnailRenderer", {})
                    .get("thumbnail", {})
                    .get("thumbnails", [])
                ) or (
                    hdr.get("thumbnail", {})
                    .get("musicThumbnailRenderer", {})
                    .get("thumbnail", {})
                    .get("thumbnails", [])
                )
                if thumbs:
                    thumb = thumbs[-1].get("url", "")
                    if "lh3.googleusercontent.com" in thumb:
                        thumb = thumb.split("=")[0] + "=w544-h544-l90-rj"

                _extract_ytm_album_tracks(data, tracks, artist, thumb)
    except Exception:
        pass

    if tracks:
        return {"albumId": album_id, "title": title, "artist": artist, "thumbnail": thumb, "tracks": tracks}

    # 2. Fallback to yt-dlp playlist extraction
    def _ytdlp_pl():
        url = f"https://www.youtube.com/playlist?list={album_id}"
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
            out_tracks = []
            for e in (info.get("entries") or [])[:30]:
                vid = e.get("id")
                if not vid:
                    continue
                dur = e.get("duration")
                dur_str = f"{int(dur)//60}:{int(dur)%60:02d}" if isinstance(dur, (int, float)) else "--:--"
                out_tracks.append({
                    "videoId": vid,
                    "title": e.get("title") or "Track",
                    "artist": (e.get("uploader") or info.get("uploader") or "Artist").replace(" - Topic", ""),
                    "duration": dur_str,
                    "durationSec": int(dur) if isinstance(dur, (int, float)) else 180,
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                    "isLetterboxed": True,
                })
            return {
                "albumId": album_id,
                "title": info.get("title") or "Album",
                "artist": info.get("uploader") or "Artist",
                "thumbnail": out_tracks[0]["thumbnail"] if out_tracks else "",
                "tracks": out_tracks,
            }

    return await asyncio.to_thread(_ytdlp_pl)


def _search_ytdlp(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": True,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        res = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        entries = res.get("entries", []) if res else []
        tracks = []
        for item in entries:
            vid = item.get("id")
            if not vid:
                continue
            dur = item.get("duration")
            dur_str = f"{int(dur)//60}:{int(dur)%60:02d}" if isinstance(dur, (int, float)) else "--:--"
            artist = (item.get("uploader") or item.get("channel") or "Unknown Artist").replace(" - Topic", "")
            tracks.append({
                "videoId": vid,
                "title": item.get("title") or "Untitled",
                "artist": artist,
                "duration": dur_str,
                "durationSec": int(dur) if isinstance(dur, (int, float)) else 180,
                "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "isLetterboxed": True,
            })
        return tracks


async def _resolve_innertube_single(
    video_id: str, client_name: str, client_version: str, ua: str
) -> Optional[Tuple[str, str, Dict[str, str]]]:
    client_ctx: Dict[str, Any] = {
        "clientName": client_name,
        "clientVersion": client_version,
        "hl": "en",
        "gl": "US",
    }
    if client_name == "ANDROID_VR":
        client_ctx.update({
            "deviceMake": "Oculus",
            "deviceModel": "Quest 3",
            "osName": "Android",
            "osVersion": "12L",
            "androidSdkVersion": 32,
        })
    elif client_name == "IOS":
        client_ctx.update({
            "deviceMake": "Apple",
            "deviceModel": "iPhone16,2",
            "osName": "iPhone",
            "osVersion": "18.3.2.22D82",
        })

    payload = {
        "videoId": video_id,
        "contentCheckOk": True,
        "racyCheckOk": True,
        "context": {"client": client_ctx},
    }
    headers = {
        "User-Agent": ua,
        "Content-Type": "application/json",
        "X-YouTube-Client-Name": "5" if client_name == "IOS" else "28",
        "X-YouTube-Client-Version": client_version,
    }
    try:
        async with httpx.AsyncClient(timeout=6.0, follow_redirects=True) as client:
            resp = await client.post(
                "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
                json=payload,
                headers=headers,
            )
            if resp.status_code != 200:
                return None
            sd = resp.json().get("streamingData") or {}
            best_url = None
            best_mime = "audio/mp4"
            best_score = -1

            for fmt in (sd.get("adaptiveFormats") or []) + (sd.get("formats") or []):
                url = fmt.get("url")
                if not url or ".m3u8" in url:
                    continue
                mime = fmt.get("mimeType", "")
                bitrate = int(fmt.get("bitrate") or 0)
                if mime.startswith("audio/mp4"):
                    score = 3_000_000 + bitrate
                elif mime.startswith("audio/webm"):
                    score = 2_000_000 + bitrate
                elif mime.startswith("audio/"):
                    score = 1_500_000 + bitrate
                elif mime.startswith("video/mp4"):
                    score = 500_000 + bitrate
                else:
                    score = -1
                if score > best_score:
                    best_score = score
                    best_url = url
                    best_mime = mime.split(";")[0] or "audio/mp4"

            if best_url:
                return best_url, best_mime, {"User-Agent": ua}
    except Exception:
        return None
    return None


async def _resolve_audio_url(video_id: str) -> Tuple[str, str, Dict[str, str]]:
    now = time.time()
    cached = STREAM_CACHE.get(video_id)
    if cached and (now - cached[3]) < STREAM_TTL:
        return cached[0], cached[1], cached[2]

    tasks = [
        asyncio.create_task(
            _resolve_innertube_single(
                video_id,
                "ANDROID_VR",
                "1.60.19",
                "com.google.android.apps.youtube.vr.oculus/1.60.19 (Linux; U; Android 12L) gzip",
            )
        ),
        asyncio.create_task(
            _resolve_innertube_single(
                video_id,
                "IOS",
                "20.10.4",
                "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)",
            )
        ),
        asyncio.create_task(
            _resolve_innertube_single(
                video_id,
                "ANDROID_TESTSUITE",
                "1.9",
                "com.google.android.youtube/1.9 (Linux; U; Android 14) gzip",
            )
        ),
    ]
    for fut in asyncio.as_completed(tasks):
        res = await fut
        if res is not None:
            for t in tasks:
                if not t.done():
                    t.cancel()
            STREAM_CACHE[video_id] = (res[0], res[1], res[2], now)
            return res

    def _ytdlp_extract():
        url = f"https://www.youtube.com/watch?v={video_id}"
        for extra in [
            {"extractor_args": {"youtube": {"player_client": ["visionos", "android_vr"]}}},
            {},
        ]:
            cookie_file = _get_cookie_file()
            opts = {
                "format": "bestaudio[ext=m4a]/bestaudio/best/18",
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                **({"cookiefile": cookie_file} if cookie_file else {}),
                **extra,
            }
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(url, download=False)
                    s_url = info.get("url")
                    if s_url and ".m3u8" not in s_url:
                        ext = info.get("ext", "m4a")
                        mime = "audio/mp4" if ext in ("m4a", "mp4") else "audio/webm"
                        return s_url, mime, dict(info.get("http_headers") or {})
            except Exception:
                continue
        raise RuntimeError("Could not resolve audio stream")

    res = await asyncio.to_thread(_ytdlp_extract)
    STREAM_CACHE[video_id] = (res[0], res[1], res[2], now)
    return res


def _find_cached_file(video_id: str) -> Optional[Path]:
    for p in CACHE_DIR.glob(f"{video_id}.*"):
        if p.is_file() and p.stat().st_size > 1024 and not p.name.endswith(".part"):
            return p
    return None


def _download_to_cache(video_id: str) -> Path:
    existing = _find_cached_file(video_id)
    if existing:
        return existing
    out_tmpl = str(CACHE_DIR / f"{video_id}.%(ext)s")
    cookie_file = _get_cookie_file()
    opts = {
        "format": "bestaudio[ext=m4a]/bestaudio/best/18",
        "outtmpl": out_tmpl,
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        **({"cookiefile": cookie_file} if cookie_file else {}),
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
    cached = _find_cached_file(video_id)
    if not cached:
        raise RuntimeError("Audio download failed")
    return cached


@app.get("/api/health")
async def health():
    return {"status": "ok"}


@app.get("/api/proxy-img")
async def proxy_img(url: str = Query(...)):
    parsed = urlparse(url)
    allowed_hosts = ("i.ytimg.com", "lh3.googleusercontent.com", "yt3.ggpht.com")
    if parsed.scheme not in ("http", "https") or not any(parsed.netloc.endswith(h) for h in allowed_hosts):
        raise HTTPException(status_code=400, detail="Disallowed image host")
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
        r = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
        if r.status_code != 200:
            raise HTTPException(status_code=404, detail="Image fetch failed")
        return Response(
            content=r.content,
            media_type=r.headers.get("content-type", "image/jpeg"),
            headers={"Cache-Control": "public, max-age=86400", "Access-Control-Allow-Origin": "*"},
        )


@app.get("/api/search")
async def search(q: str = Query(..., min_length=1)):
    key = q.strip().lower()
    now = time.time()
    cached = SEARCH_CACHE.get(key)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return {"query": q, "tracks": cached[0]}

    tracks = await _search_innertube(q.strip(), 16)
    if not tracks:
        tracks = await asyncio.to_thread(_search_ytdlp, q.strip(), 12)
    if tracks:
        SEARCH_CACHE[key] = (tracks, now)
    return {"query": q, "tracks": tracks}


@app.get("/api/albums")
async def search_albums(q: str = Query(..., min_length=1)):
    key = q.strip().lower()
    now = time.time()
    cached = ALBUM_SEARCH_CACHE.get(key)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return {"query": q, "albums": cached[0]}

    albums = await _search_albums(q.strip(), 12)
    if albums:
        ALBUM_SEARCH_CACHE[key] = (albums, now)
    return {"query": q, "albums": albums}


@app.get("/api/album/{album_id}")
async def get_album(album_id: str):
    now = time.time()
    cached = ALBUM_DETAIL_CACHE.get(album_id)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return cached[0]

    detail = await _fetch_album_detail(album_id)
    if detail.get("tracks"):
        ALBUM_DETAIL_CACHE[album_id] = (detail, now)
    return detail



def _clean_lyrics_query(title: str, artist: str) -> Tuple[str, str]:
    t = re.sub(r"\s*[\(\[](?:official|lyric|audio|music|hd|4k|visualizer|full|video|feat\.?|ft\.?)[^\)\]]*[\)\]]", "", title, flags=re.I)
    a = re.sub(r"\s*(?:-|–|—)\s*topic$", "", artist, flags=re.I).strip()
    a = re.split(r",|&|feat\.?|ft\.?", a, flags=re.I)[0].strip()
    if a:
        t = re.sub(rf"^{re.escape(a)}\s*[-–—:]\s*", "", t, flags=re.I)
    t = re.sub(r"\s+(?:feat\.?|ft\.?)\s+.*$", "", t, flags=re.I)
    return t.strip() or title.strip(), a or artist.strip()


def _parse_lrc(lrc_text: str) -> List[Dict[str, Any]]:
    lines: List[Dict[str, Any]] = []
    pattern = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")
    for raw_line in lrc_text.splitlines():
        matches = list(pattern.finditer(raw_line))
        if not matches:
            continue
        text = pattern.sub("", raw_line).strip()
        if not text:
            continue
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            ms_str = m.group(3) or "0"
            frac = int(ms_str) / (1000.0 if len(ms_str) == 3 else (100.0 if len(ms_str) == 2 else 10.0))
            lines.append({"time": round(mins * 60 + secs + frac, 2), "text": text})
    lines.sort(key=lambda x: x["time"])
    return lines


@app.get("/api/lyrics")
async def get_lyrics(
    title: str = Query(..., min_length=1),
    artist: str = Query(""),
    duration: Optional[int] = Query(None),
):
    clean_t, clean_a = _clean_lyrics_query(title, artist)
    cache_key = f"{clean_t.lower()}|{clean_a.lower()}"
    now = time.time()
    cached = LYRICS_CACHE.get(cache_key)
    if cached and (now - cached[1]) < 3600:
        return cached[0]

    headers = {"User-Agent": "SquadBeats/1.0 (https://localhost)"}
    result: Dict[str, Any] = {"synced": [], "plain": "", "source": "lrclib"}

    try:
        async with httpx.AsyncClient(timeout=7.0, follow_redirects=True) as client:
            # 1. Exact get first
            params: Dict[str, Any] = {"track_name": clean_t}
            if clean_a:
                params["artist_name"] = clean_a
            if duration and duration > 0:
                params["duration"] = duration
            r = await client.get("https://lrclib.net/api/get", params=params, headers=headers)
            data = r.json() if r.status_code == 200 else None

            # 2. Fallback to LRCLIB search
            if not data or (not data.get("syncedLyrics") and not data.get("plainLyrics")):
                q = f"{clean_t} {clean_a}".strip()
                r2 = await client.get("https://lrclib.net/api/search", params={"q": q}, headers=headers)
                if r2.status_code == 200:
                    items = r2.json() or []
                    # Prefer items with syncedLyrics
                    synced_item = next((x for x in items if x.get("syncedLyrics")), None)
                    data = synced_item or (items[0] if items else None)

            if data:
                if data.get("syncedLyrics"):
                    result["synced"] = _parse_lrc(data["syncedLyrics"])
                if data.get("plainLyrics"):
                    result["plain"] = data["plainLyrics"]
    except Exception:
        pass

    LYRICS_CACHE[cache_key] = (result, now)
    return result


@app.get("/api/prefetch/{video_id}")
async def prefetch(video_id: str):
    try:
        await _resolve_audio_url(video_id)
        return {"ok": True}
    except Exception:
        return {"ok": False}


@app.get("/api/stream/{video_id}")
async def stream_audio(video_id: str, request: Request):
    cached_file = _find_cached_file(video_id)
    if cached_file:
        media_type = mimetypes.guess_type(str(cached_file))[0] or "audio/mp4"
        return FileResponse(cached_file, media_type=media_type)

    try:
        stream_url, mime, ytdlp_headers = await _resolve_audio_url(video_id)
        headers = dict(ytdlp_headers)
        headers.setdefault("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36")
        if "range" in request.headers:
            headers["Range"] = request.headers["range"]

        client = httpx.AsyncClient(follow_redirects=True, timeout=20.0)
        req = client.build_request("GET", stream_url, headers=headers)
        upstream = await client.send(req, stream=True)

        content_type = upstream.headers.get("content-type", mime)
        if upstream.status_code < 400 and "mpegurl" not in content_type.lower():
            resp_headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
            for k in ("content-length", "content-range"):
                if k in upstream.headers:
                    resp_headers[k.title()] = upstream.headers[k]

            async def iterator():
                try:
                    async for chunk in upstream.aiter_bytes(chunk_size=65536):
                        yield chunk
                finally:
                    await upstream.aclose()
                    await client.aclose()

            return StreamingResponse(
                iterator(),
                status_code=upstream.status_code,
                media_type=content_type,
                headers=resp_headers,
            )

        await upstream.aclose()
        await client.aclose()
        STREAM_CACHE.pop(video_id, None)
    except Exception:
        STREAM_CACHE.pop(video_id, None)

    try:
        cached_file = await asyncio.to_thread(_download_to_cache, video_id)
        media_type = mimetypes.guess_type(str(cached_file))[0] or "audio/mp4"
        return FileResponse(cached_file, media_type=media_type)
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


if WEB_DIR.exists():
    app.mount("/assets", StaticFiles(directory=str(WEB_DIR / "assets")), name="assets")

    @app.get("/styles.css")
    async def get_css():
        return FileResponse(WEB_DIR / "styles.css")

    @app.get("/app.js")
    async def get_js():
        return FileResponse(WEB_DIR / "app.js")

    @app.get("/")
    async def get_index():
        return FileResponse(WEB_DIR / "index.html")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="127.0.0.1", port=8000, reload=True)
