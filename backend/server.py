import asyncio
import html as html_lib
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import Body, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

if sys.platform == "win32":
    try:
        from asyncio.proactor_events import _ProactorBasePipeTransport

        _orig_call_conn_lost = _ProactorBasePipeTransport._call_connection_lost

        def _silent_call_conn_lost(self, exc):
            try:
                _orig_call_conn_lost(self, exc)
            except ConnectionResetError:
                pass

        _ProactorBasePipeTransport._call_connection_lost = _silent_call_conn_lost
    except Exception:
        pass

if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    ROOT_DIR = Path(sys._MEIPASS)
    WEB_DIR = ROOT_DIR / "web"
else:
    ROOT_DIR = Path(__file__).resolve().parent.parent
    WEB_DIR = ROOT_DIR / "web"

if sys.platform == "win32":
    APP_DATA_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SquadBeats"
else:
    APP_DATA_DIR = Path.home() / ".squadbeats"
APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
META_CACHE_FILE = APP_DATA_DIR / "meta_cache.json"

SEARCH_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
ALBUM_SEARCH_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
ALBUM_DETAIL_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
LYRICS_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}
SP_MATCH_CACHE: Dict[str, str] = {}

SEARCH_TTL = 1800
DISK_SEARCH_TTL = 86400  # 24h on disk for instant cold-start recall
HTTP2_ENABLED = False
_HTTP_CLIENT: Optional[httpx.AsyncClient] = None
_SAVE_TASK: Optional[asyncio.Task] = None


def _load_disk_cache() -> None:
    if not META_CACHE_FILE.is_file():
        return
    try:
        data = json.loads(META_CACHE_FILE.read_text(encoding="utf-8"))
        sp = data.get("sp_matches") or {}
        if isinstance(sp, dict):
            SP_MATCH_CACHE.update({str(k): str(v) for k, v in sp.items()})
        now = time.time()
        searches = data.get("searches") or {}
        if isinstance(searches, dict):
            for k, entry in searches.items():
                if (
                    isinstance(entry, dict)
                    and isinstance(entry.get("tracks"), list)
                    and (now - float(entry.get("ts", 0))) < DISK_SEARCH_TTL
                ):
                    SEARCH_CACHE[str(k)] = (entry["tracks"], float(entry["ts"]))
    except Exception:
        pass


def _write_disk_cache_sync() -> None:
    try:
        now = time.time()
        # Keep most recent 120 searches + up to 2000 Spotify matches
        recent_searches = sorted(
            ((k, v) for k, v in SEARCH_CACHE.items() if (now - v[1]) < DISK_SEARCH_TTL),
            key=lambda kv: kv[1][1],
            reverse=True,
        )[:120]
        payload = {
            "sp_matches": dict(list(SP_MATCH_CACHE.items())[-2000:]),
            "searches": {k: {"tracks": v[0], "ts": v[1]} for k, v in recent_searches},
        }
        tmp = META_CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(META_CACHE_FILE)
    except Exception:
        pass


def _schedule_disk_save() -> None:
    global _SAVE_TASK
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    if _SAVE_TASK and not _SAVE_TASK.done():
        return

    async def _debounced():
        await asyncio.sleep(1.5)
        await asyncio.to_thread(_write_disk_cache_sync)

    _SAVE_TASK = loop.create_task(_debounced())


def _create_http_client() -> httpx.AsyncClient:
    global HTTP2_ENABLED
    limits = httpx.Limits(max_keepalive_connections=20, max_connections=40, keepalive_expiry=60.0)
    timeout = httpx.Timeout(connect=8.0, read=12.0, write=10.0, pool=8.0)
    try:
        import h2  # noqa: F401
        HTTP2_ENABLED = True
        return httpx.AsyncClient(http2=True, follow_redirects=True, limits=limits, timeout=timeout)
    except Exception:
        HTTP2_ENABLED = False
        return httpx.AsyncClient(http2=False, follow_redirects=True, limits=limits, timeout=timeout)


def _get_client() -> httpx.AsyncClient:
    global _HTTP_CLIENT
    if _HTTP_CLIENT is None or _HTTP_CLIENT.is_closed:
        _HTTP_CLIENT = _create_http_client()
    return _HTTP_CLIENT


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _HTTP_CLIENT
    _load_disk_cache()
    _HTTP_CLIENT = _create_http_client()
    try:
        yield
    finally:
        _write_disk_cache_sync()
        if _HTTP_CLIENT and not _HTTP_CLIENT.is_closed:
            await _HTTP_CLIENT.aclose()


app = FastAPI(title="Squad Beats Fast IFrame Server", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


def _parse_dur_sec(dur_str: str) -> int:
    parts = [int(p) for p in dur_str.split(":") if p.isdigit()]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 180



EMBED_CACHE: Dict[str, Tuple[bool, float]] = {}

SAAVN_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
SAAVN_APIS = (
    "https://saavn.sumit.co/api/search/songs",
    "https://saavn.dev/api/search/songs",
)


def _norm_tokens(text: str) -> set:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return {w for w in cleaned.split() if len(w) > 1 and w not in ("the", "feat", "ft", "official", "audio", "video", "lyrics", "song")}


def _pick_best_saavn_url(dl_list: Any) -> str:
    if not isinstance(dl_list, list) or not dl_list:
        return ""
    for pref in ("320kbps", "160kbps", "96kbps"):
        for item in dl_list:
            if isinstance(item, dict) and item.get("quality") == pref and item.get("url"):
                return str(item["url"])
    last = dl_list[-1]
    return str(last.get("url") or "") if isinstance(last, dict) else ""


def _pick_best_saavn_img(img_list: Any) -> str:
    if not isinstance(img_list, list) or not img_list:
        return "/assets/logo.png"
    for pref in ("500x500", "150x150"):
        for item in img_list:
            if isinstance(item, dict) and item.get("quality") == pref and item.get("url"):
                return str(item["url"])
    last = img_list[-1]
    return str(last.get("url") or "/assets/logo.png") if isinstance(last, dict) else "/assets/logo.png"


def _extract_saavn_artist(item: Dict[str, Any]) -> str:
    artists = item.get("artists")
    if isinstance(artists, dict):
        prim = artists.get("primary") or artists.get("all") or []
        names = [html_lib.unescape(str(a.get("name") or "")).strip() for a in prim if isinstance(a, dict) and a.get("name")]
        if names:
            return ", ".join(dict.fromkeys(names))
    raw = item.get("primaryArtists") or item.get("subtitle") or "Unknown Artist"
    return html_lib.unescape(str(raw)).strip()


async def _search_saavn(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    key = f"{query.strip().lower()}|{limit}"
    now = time.time()
    cached = SAAVN_CACHE.get(key)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return cached[0]

    client = _get_client()
    tracks: List[Dict[str, Any]] = []
    for base in SAAVN_APIS:
        try:
            r = await client.get(
                base,
                params={"query": query.strip(), "page": 0, "limit": limit},
                headers={"User-Agent": "Mozilla/5.0"},
                timeout=5.5,
            )
            if r.status_code != 200:
                continue
            payload = r.json()
            results = (payload.get("data") or {}).get("results") or []
            for item in results:
                if not isinstance(item, dict):
                    continue
                direct_url = _pick_best_saavn_url(item.get("downloadUrl"))
                if not direct_url:
                    continue
                sid = str(item.get("id") or "")
                if not sid:
                    continue
                name = html_lib.unescape(str(item.get("name") or item.get("title") or "Untitled")).strip()
                artist = _extract_saavn_artist(item)
                try:
                    dur_sec = max(1, int(float(item.get("duration") or 180)))
                except Exception:
                    dur_sec = 180
                dur_str = f"{dur_sec // 60}:{dur_sec % 60:02d}"
                tracks.append({
                    "videoId": f"js_{sid}",
                    "title": name,
                    "artist": artist,
                    "duration": dur_str,
                    "durationSec": dur_sec,
                    "thumbnail": _pick_best_saavn_img(item.get("image")),
                    "isLetterboxed": False,
                    "directUrl": direct_url,
                    "source": "saavn",
                })
            if tracks:
                break
        except Exception:
            continue

    if tracks:
        SAAVN_CACHE[key] = (tracks, now)
    return tracks


async def _find_direct_saavn_match(title: str, artist: str) -> Optional[Dict[str, Any]]:
    clean_t, clean_a = _clean_lyrics_query(title, artist)
    q = f"{clean_t} {clean_a}".strip()
    if not q:
        return None
    results = await _search_saavn(q, limit=6)
    if not results and clean_t:
        results = await _search_saavn(clean_t, limit=6)
    if not results:
        return None

    target_t = _norm_tokens(clean_t)
    target_a = _norm_tokens(clean_a)
    best_item = None
    best_score = -1.0

    for item in results:
        cand_t = _norm_tokens(item.get("title", ""))
        cand_a = _norm_tokens(item.get("artist", ""))
        t_overlap = len(target_t & cand_t) / max(1, len(target_t)) if target_t else 0.0
        a_overlap = len(target_a & cand_a) / max(1, len(target_a)) if target_a else 0.3
        score = t_overlap * 2.0 + a_overlap
        if score > best_score:
            best_score = score
            best_item = item

    # Require reasonable title similarity so remixes/unrelated songs don't mismatch
    if best_item and best_score >= 0.75:
        return best_item
    return None



async def _is_embeddable(video_id: str) -> bool:
    """Verify via YouTube's official oEmbed endpoint whether a video allows embedding.
    Returns True for 200 OK, False for 401/403/404 (embedding disabled or unavailable)."""
    now = time.time()
    cached = EMBED_CACHE.get(video_id)
    if cached and (now - cached[1]) < 3600:
        return cached[0]
    try:
        client = _get_client()
        r = await client.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={video_id}", "format": "json"},
            timeout=4.0,
        )
        ok = r.status_code == 200
        EMBED_CACHE[video_id] = (ok, now)
        return ok
    except Exception:
        return True


async def _pick_embeddable(candidates: List[Dict[str, Any]], max_check: int = 5) -> Optional[Dict[str, Any]]:
    """Concurrently verify up to max_check candidates and return the first embeddable track."""
    batch = candidates[:max_check]
    if not batch:
        return None
    results = await asyncio.gather(
        *[_is_embeddable(c["videoId"]) for c in batch],
        return_exceptions=True,
    )
    for cand, ok in zip(batch, results):
        if ok is True:
            return cand
    return batch[0]


def _prioritize_embeddable(tracks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Keep relevance order while nudging VEVO uploads lower so the player rarely
    wastes 1-2s hitting embed blocks (Error 101/150) before falling back."""
    preferred: List[Dict[str, Any]] = []
    vevo: List[Dict[str, Any]] = []
    for t in tracks:
        artist_l = (t.get("artist") or "").lower()
        if "vevo" in artist_l:
            vevo.append(t)
        else:
            preferred.append(t)
    return preferred + vevo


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
                raw_artist = owner_runs[0].get("text", "Unknown Artist") if owner_runs else "Unknown Artist"
                artist = raw_artist.replace(" - Topic", "")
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
    try:
        client = _get_client()
        resp = await client.post(
            "https://www.youtube.com/youtubei/v1/search?prettyPrint=false",
            json=payload,
            headers=headers,
        )
        if resp.status_code != 200:
            return []
        tracks: List[Dict[str, Any]] = []
        _extract_video_renderers(resp.json(), tracks, limit)
        return _prioritize_embeddable(tracks)
    except Exception:
        return []


async def _search_albums(query: str, limit: int = 12) -> List[Dict[str, Any]]:
    client = _get_client()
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


def _extract_web_playlist_videos(node: Any, out: List[Dict[str, Any]], limit: int = 40):
    if node is None or len(out) >= limit:
        return
    if isinstance(node, dict):
        if "playlistVideoRenderer" in node:
            vr = node["playlistVideoRenderer"]
            vid = vr.get("videoId")
            if vid:
                t_runs = vr.get("title", {}).get("runs", [])
                title = t_runs[0].get("text", "Track") if t_runs else "Track"
                a_runs = vr.get("shortBylineText", {}).get("runs", [])
                artist = (a_runs[0].get("text", "Artist") if a_runs else "Artist").replace(" - Topic", "")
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
            _extract_web_playlist_videos(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_web_playlist_videos(item, out, limit)


async def _fetch_album_detail(album_id: str) -> Dict[str, Any]:
    client = _get_client()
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
        resp = await client.post(
            "https://music.youtube.com/youtubei/v1/browse?prettyPrint=false",
            json=payload,
            headers=headers,
        )
        if resp.status_code == 200:
            data = resp.json()
            hdr = data.get("header", {}).get("musicDetailHeaderRenderer") or {}
            if not hdr:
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
                parts = [
                    r.get("text", "").strip()
                    for r in s_runs
                    if r.get("text", "").strip() not in ("", "•", "Album", "EP", "Single")
                    and not (r.get("text", "").strip().isdigit() and len(r.get("text", "").strip()) == 4)
                ]
                if parts:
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

    web_payload = {
        "browseId": browse_id,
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
        resp = await client.post(
            "https://www.youtube.com/youtubei/v1/browse?prettyPrint=false",
            json=web_payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
        )
        if resp.status_code == 200:
            data = resp.json()
            _extract_web_playlist_videos(data, tracks, 40)
            meta = data.get("metadata", {}).get("playlistMetadataRenderer", {})
            if meta.get("title"):
                title = meta["title"]
    except Exception:
        pass

    return {
        "albumId": album_id,
        "title": title,
        "artist": artist,
        "thumbnail": thumb or (tracks[0]["thumbnail"] if tracks else ""),
        "tracks": tracks,
    }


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


def _format_ms(ms: Any) -> Tuple[str, int]:
    try:
        sec = max(1, int(int(ms) / 1000))
        return f"{sec // 60}:{sec % 60:02d}", sec
    except Exception:
        return "--:--", 180


async def _import_spotify_url(raw_url: str) -> Dict[str, Any]:
    client = _get_client()
    url = raw_url.strip()
    uri_match = re.match(r"^spotify:(playlist|album|track):([A-Za-z0-9]+)$", url)
    if uri_match:
        kind, sp_id = uri_match.group(1), uri_match.group(2)
    else:
        if any(h in url for h in ("spotify.link", "spoti.fi")):
            r_redir = await client.get(url, headers={"User-Agent": "Mozilla/5.0"})
            url = str(r_redir.url)
        m = re.search(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?(playlist|album|track)/([A-Za-z0-9]+)", url)
        if not m:
            raise HTTPException(status_code=400, detail="Unsupported Spotify link. Paste a public playlist, album, or track URL.")
        kind, sp_id = m.group(1), m.group(2)

    embed_url = f"https://open.spotify.com/embed/{kind}/{sp_id}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    }
    resp = await client.get(embed_url, headers=headers)
    if resp.status_code != 200:
        raise HTTPException(status_code=502, detail="Could not read Spotify page. Make sure the playlist is set to Public.")
    html = resp.text

    m_data = re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m_data:
        raise HTTPException(status_code=502, detail="Spotify embed data not found. Ensure the link is public.")

    try:
        next_json = json.loads(m_data.group(1))
        entity = next_json["props"]["pageProps"]["state"]["data"]["entity"]
    except Exception:
        raise HTTPException(status_code=502, detail="Failed to parse Spotify playlist data.")

    pl_name = entity.get("name") or entity.get("title") or "Spotify Import"
    cover = ""
    sources = (
        (entity.get("coverArt") or {}).get("sources")
        or (entity.get("visualIdentity") or {}).get("image")
        or []
    )
    if sources:
        cover = sources[0].get("url", "")

    tracks: List[Dict[str, Any]] = []
    if kind == "track":
        artists_list = entity.get("artists") or []
        artist_name = ", ".join(a.get("name", "") for a in artists_list if a.get("name")) or entity.get("subtitle") or "Unknown Artist"
        dur_str, dur_sec = _format_ms(entity.get("duration") or entity.get("duration_ms") or 180000)
        vid = f"sp_{sp_id}"
        t_obj: Dict[str, Any] = {
            "videoId": vid,
            "title": pl_name,
            "artist": artist_name,
            "duration": dur_str,
            "durationSec": dur_sec,
            "thumbnail": cover or "/assets/logo.png",
            "isLetterboxed": False,
            "source": "spotify",
        }
        if vid in SP_MATCH_CACHE:
            t_obj["resolvedId"] = SP_MATCH_CACHE[vid]
        tracks.append(t_obj)
    else:
        track_list = entity.get("trackList") or []
        for idx, item in enumerate(track_list):
            t_title = item.get("title") or "Untitled"
            t_artist = (item.get("subtitle") or "Unknown Artist").replace("\u00a0", " ")
            t_uri = item.get("uri") or ""
            tid = t_uri.split(":")[-1] if ":" in t_uri else f"{sp_id}_{idx}"
            dur_str, dur_sec = _format_ms(item.get("duration") or 180000)
            vid = f"sp_{tid}"
            t_obj = {
                "videoId": vid,
                "title": t_title,
                "artist": t_artist,
                "duration": dur_str,
                "durationSec": dur_sec,
                "thumbnail": cover or "/assets/logo.png",
                "isLetterboxed": False,
                "source": "spotify",
            }
            if vid in SP_MATCH_CACHE:
                t_obj["resolvedId"] = SP_MATCH_CACHE[vid]
            tracks.append(t_obj)

    if not tracks:
        raise HTTPException(status_code=404, detail="No tracks found in this Spotify link (check if the playlist is public).")

    return {
        "id": f"imp_sp_{sp_id}",
        "name": pl_name,
        "source": "Spotify",
        "thumbnail": cover or "/assets/logo.png",
        "isSquare": True,
        "tracks": tracks,
    }


async def _import_youtube_url(raw_url: str) -> Dict[str, Any]:
    client = _get_client()
    url = raw_url.strip()
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)

    list_id = (qs.get("list") or [None])[0]
    if not list_id and "/browse/" in parsed.path:
        list_id = parsed.path.split("/browse/")[-1].split("/")[0]

    if list_id:
        detail = await _fetch_album_detail(list_id)
        tracks = detail.get("tracks") or []
        if not tracks:
            raise HTTPException(status_code=404, detail="No tracks found in this YouTube / YT Music playlist (make sure it is Public or Unlisted).")
        return {
            "id": f"imp_yt_{list_id}",
            "name": detail.get("title") or "YouTube Music Import",
            "source": "YT Music" if "music.youtube.com" in parsed.netloc else "YouTube",
            "thumbnail": detail.get("thumbnail") or tracks[0].get("thumbnail") or "/assets/logo.png",
            "isSquare": "music.youtube.com" in parsed.netloc,
            "tracks": tracks,
        }

    vid = (qs.get("v") or [None])[0]
    if not vid and "youtu.be" in parsed.netloc:
        vid = parsed.path.strip("/").split("/")[0]
    if not vid:
        raise HTTPException(status_code=400, detail="Could not find a playlist or video ID in that YouTube URL.")

    title = "Imported Track"
    artist = "Unknown Artist"
    try:
        r = await client.get(
            "https://www.youtube.com/oembed",
            params={"url": f"https://www.youtube.com/watch?v={vid}", "format": "json"},
        )
        if r.status_code == 200:
            meta = r.json()
            title = meta.get("title") or title
            artist = (meta.get("author_name") or artist).replace(" - Topic", "")
    except Exception:
        pass

    track = {
        "videoId": vid,
        "title": title,
        "artist": artist,
        "duration": "--:--",
        "durationSec": 180,
        "thumbnail": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
        "isLetterboxed": True,
    }
    return {
        "id": f"imp_yt_{vid}",
        "name": title,
        "source": "YT Music" if "music.youtube.com" in parsed.netloc else "YouTube",
        "thumbnail": track["thumbnail"],
        "isSquare": False,
        "tracks": [track],
    }


async def _resolve_single_sp(video_id: str, title: str, artist: str) -> Optional[str]:
    if not video_id.startswith("sp_"):
        return video_id
    if video_id in SP_MATCH_CACHE:
        return SP_MATCH_CACHE[video_id]
    clean_t, clean_a = _clean_lyrics_query(title, artist)
    matches = await _search_innertube(f"{clean_t} {clean_a} lyrics audio".strip(), 8)
    if not matches:
        matches = await _search_innertube(f"{clean_t} {clean_a}".strip(), 6)
    if not matches:
        return None
    picked_obj = await _pick_embeddable(matches, max_check=5)
    if not picked_obj:
        return None
    picked = picked_obj["videoId"]
    SP_MATCH_CACHE[video_id] = picked
    _schedule_disk_save()
    return picked


@app.get("/api/health")
async def health():
    return {
        "status": "ok",
        "engine": "hybrid-320k-saavn+youtube-iframe",
        "http2": HTTP2_ENABLED,
        "cached_matches": len(SP_MATCH_CACHE),
    }


@app.post("/api/shutdown")
async def shutdown_server():
    _write_disk_cache_sync()

    async def _die():
        await asyncio.sleep(0.25)
        os._exit(0)

    asyncio.create_task(_die())
    return {"status": "shutting_down"}


@app.get("/api/proxy-img")
async def proxy_img(url: str = Query(...)):
    parsed = urlparse(url)
    allowed_hosts = (
        "i.ytimg.com",
        "lh3.googleusercontent.com",
        "yt3.ggpht.com",
        "yt3.googleusercontent.com",
        "scdn.co",
        "spotifycdn.com",
        "saavncdn.com",
    )
    if parsed.scheme not in ("http", "https") or not any(parsed.netloc.endswith(h) for h in allowed_hosts):
        raise HTTPException(status_code=400, detail="Disallowed image host")
    client = _get_client()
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

    saavn_res, yt_res = await asyncio.gather(
        _search_saavn(q.strip(), 8),
        _search_innertube(q.strip(), 12),
        return_exceptions=True,
    )
    saavn_tracks = saavn_res if isinstance(saavn_res, list) else []
    yt_tracks = yt_res if isinstance(yt_res, list) else []

    # Merge: studio 320kbps direct tracks first, followed by YouTube tracks (remixes, live, covers)
    merged: List[Dict[str, Any]] = []
    seen_keys = set()
    for t in saavn_tracks:
        k = f"{t.get('title', '').lower().strip()}|{t.get('artist', '').lower().split(',')[0].strip()}"
        seen_keys.add(k)
        merged.append(t)
    for t in yt_tracks:
        ct, ca = _clean_lyrics_query(t.get("title", ""), t.get("artist", ""))
        k = f"{ct.lower().strip()}|{ca.lower().strip()}"
        if k in seen_keys and len(merged) >= 6:
            continue
        merged.append(t)

    tracks = merged[:18]
    if tracks:
        SEARCH_CACHE[key] = (tracks, now)
        _schedule_disk_save()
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

    client = _get_client()
    headers = {"User-Agent": "SquadBeats/2.1 (https://localhost)"}
    result: Dict[str, Any] = {"synced": [], "plain": "", "source": "lrclib"}

    try:
        params: Dict[str, Any] = {"track_name": clean_t}
        if clean_a:
            params["artist_name"] = clean_a
        if duration and duration > 0:
            params["duration"] = duration
        r = await client.get("https://lrclib.net/api/get", params=params, headers=headers)
        data = r.json() if r.status_code == 200 else None

        if not data or (not data.get("syncedLyrics") and not data.get("plainLyrics")):
            q = f"{clean_t} {clean_a}".strip()
            r2 = await client.get("https://lrclib.net/api/search", params={"q": q}, headers=headers)
            if r2.status_code == 200:
                items = r2.json() or []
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


@app.post("/api/import")
async def import_playlist(payload: Dict[str, Any] = Body(...)):
    url = str(payload.get("url") or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="Please paste a Spotify or YouTube Music URL.")
    lower = url.lower()
    if "spotify.com" in lower or lower.startswith("spotify:") or "spotify.link" in lower or "spoti.fi" in lower:
        return await _import_spotify_url(url)
    if "youtube.com" in lower or "youtu.be" in lower:
        return await _import_youtube_url(url)
    raise HTTPException(status_code=400, detail="Only Spotify and YouTube / YouTube Music links are supported.")


@app.get("/api/direct-audio")
async def get_direct_audio(
    title: str = Query(..., min_length=1),
    artist: str = Query(""),
):
    """Find a direct 320kbps JioSaavn studio stream for any track (bypasses all YouTube Error 150 blocks)."""
    match = await _find_direct_saavn_match(title, artist)
    if not match or not match.get("directUrl"):
        raise HTTPException(status_code=404, detail="No direct studio stream found")
    return {
        "directUrl": match["directUrl"],
        "title": match["title"],
        "artist": match["artist"],
        "thumbnail": match["thumbnail"],
        "source": "saavn",
    }


@app.get("/api/resolve-id")
async def resolve_id(
    videoId: str = Query(...),
    title: str = Query(""),
    artist: str = Query(""),
):
    # 1. For Spotify tracks, try direct 320kbps studio stream first (instant & never embed-blocked)
    if videoId.startswith("sp_") and title:
        direct = await _find_direct_saavn_match(title, artist)
        if direct and direct.get("directUrl"):
            return {"videoId": direct["videoId"], "directUrl": direct["directUrl"], "source": "saavn"}

    # 2. Fallback to verified YouTube videoId
    resolved = await _resolve_single_sp(videoId, title, artist)
    if not resolved:
        raise HTTPException(status_code=404, detail="No playable match found")
    return {"videoId": resolved}


@app.post("/api/resolve-batch")
async def resolve_batch(payload: Dict[str, Any] = Body(...)):
    """Pre-resolve up to 4 upcoming Spotify tracks concurrently in one round-trip."""
    items = (payload.get("tracks") or [])[:4]
    tasks = []
    keys = []
    for item in items:
        vid = str(item.get("videoId") or "")
        if not vid:
            continue
        keys.append(vid)
        tasks.append(_resolve_single_sp(vid, str(item.get("title") or ""), str(item.get("artist") or "")))

    resolved_list = await asyncio.gather(*tasks, return_exceptions=True)
    out: Dict[str, str] = {}
    for k, res in zip(keys, resolved_list):
        if isinstance(res, str) and res:
            out[k] = res
    return {"resolved": out}


@app.get("/api/alt-video")
async def find_alt_video(
    title: str = Query(...),
    artist: str = Query(""),
    exclude: str = Query(""),
):
    excluded = {x.strip() for x in exclude.split(",") if x.strip()}
    clean_t, clean_a = _clean_lyrics_query(title, artist)

    # Mark excluded IDs as non-embeddable so we don't keep returning them
    now = time.time()
    for bad_id in excluded:
        EMBED_CACHE[bad_id] = (False, now)

    queries = [
        f"{clean_t} {clean_a} lyrics".strip(),
        f"{clean_t} {clean_a} audio".strip(),
        f"{clean_t} {clean_a} topic".strip(),
        f"{clean_t} lyrics".strip(),
    ]
    for q in queries:
        matches = await _search_innertube(q, 10)
        candidates = [m for m in matches if m.get("videoId") and m["videoId"] not in excluded]
        if not candidates:
            continue
        picked = await _pick_embeddable(candidates, max_check=5)
        if picked:
            return {"videoId": picked["videoId"], "title": picked.get("title", "")}

    raise HTTPException(status_code=404, detail="No embeddable alternative found")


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
    if sys.stdout is None or sys.stderr is None:
        log_file = open(Path(__file__).resolve().parent / "server.log", "a", encoding="utf-8")
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False, log_level="warning", use_colors=False)
