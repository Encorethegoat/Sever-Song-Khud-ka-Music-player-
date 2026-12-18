import asyncio
import base64
import html as html_lib
import json
import os
import random
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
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


CACHE_SCHEMA_VER = 11


def _load_disk_cache() -> None:
    if not META_CACHE_FILE.is_file():
        return
    try:
        data = json.loads(META_CACHE_FILE.read_text(encoding="utf-8"))
        if int(data.get("ver") or 0) != CACHE_SCHEMA_VER:
            return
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
            "ver": CACHE_SCHEMA_VER,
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



def _upgrade_google_thumb(url: str) -> str:
    if not url:
        return ""
    if "lh3.googleusercontent.com" in url or "yt3.ggpht.com" in url:
        # Only replace standard size suffix (=w120-h120-l90-rj); never corrupt signed URLs
        upgraded = re.sub(r"=w\d+-h\d+[^&]*$", "=w544-h544-l90-rj", url)
        return upgraded
    return url


def _parse_dur_sec(dur_str: str) -> int:
    parts = [int(p) for p in dur_str.split(":") if p.isdigit()]
    if len(parts) == 2:
        return parts[0] * 60 + parts[1]
    if len(parts) == 3:
        return parts[0] * 3600 + parts[1] * 60 + parts[2]
    return 180



EMBED_CACHE: Dict[str, Tuple[bool, float]] = {}

SAAVN_CACHE: Dict[str, Tuple[List[Dict[str, Any]], float]] = {}
SAAVN_FALLBACK_APIS = (
    "https://saavn.sumit.co/api/search/songs",
    "https://saavn.dev/api/search/songs",
)

# ------------------------------------------------------------------
# PURE-PYTHON DES-ECB DECRYPTOR (ZERO EXTERNAL CRYPTO DEPENDENCIES)
# Decrypts JioSaavn encrypted_media_url directly on your local PC IP
# ------------------------------------------------------------------
_DES_IP = (
    58,50,42,34,26,18,10,2, 60,52,44,36,28,20,12,4,
    62,54,46,38,30,22,14,6, 64,56,48,40,32,24,16,8,
    57,49,41,33,25,17,9,1,  59,51,43,35,27,19,11,3,
    61,53,45,37,29,21,13,5, 63,55,47,39,31,23,15,7,
)
_DES_FP = (
    40,8,48,16,56,24,64,32, 39,7,47,15,55,23,63,31,
    38,6,46,14,54,22,62,30, 37,5,45,13,53,21,61,29,
    36,4,44,12,52,20,60,28, 35,3,43,11,51,19,59,27,
    34,2,42,10,50,18,58,26, 33,1,41,9,49,17,57,25,
)
_DES_E = (
    32,1,2,3,4,5,     4,5,6,7,8,9,     8,9,10,11,12,13,   12,13,14,15,16,17,
    16,17,18,19,20,21, 20,21,22,23,24,25, 24,25,26,27,28,29, 28,29,30,31,32,1,
)
_DES_P = (
    16,7,20,21, 29,12,28,17, 1,15,23,26, 5,18,31,10,
    2,8,24,14,  32,27,3,9,   19,13,30,6, 22,11,4,25,
)
_DES_PC1 = (
    57,49,41,33,25,17,9,  1,58,50,42,34,26,18,
    10,2,59,51,43,35,27,  19,11,3,60,52,44,36,
    63,55,47,39,31,23,15, 7,62,54,46,38,30,22,
    14,6,61,53,45,37,29,  21,13,5,28,20,12,4,
)
_DES_PC2 = (
    14,17,11,24,1,5,  3,28,15,6,21,10,
    23,19,12,4,26,8,  16,7,27,20,13,2,
    41,52,31,37,47,55, 30,40,51,45,33,48,
    44,49,39,56,34,53, 46,42,50,36,29,32,
)
_DES_SHIFTS = (1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1)
_DES_SBOX = (
    ((14,4,13,1,2,15,11,8,3,10,6,12,5,9,0,7),(0,15,7,4,14,2,13,1,10,6,12,11,9,5,3,8),(4,1,14,8,13,6,2,11,15,12,9,7,3,10,5,0),(15,12,8,2,4,9,1,7,5,11,3,14,10,0,6,13)),
    ((15,1,8,14,6,11,3,4,9,7,2,13,12,0,5,10),(3,13,4,7,15,2,8,14,12,0,1,10,6,9,11,5),(0,14,7,11,10,4,13,1,5,8,12,6,9,3,2,15),(13,8,10,1,3,15,4,2,11,6,7,12,0,5,14,9)),
    ((10,0,9,14,6,3,15,5,1,13,12,7,11,4,2,8),(13,7,0,9,3,4,6,10,2,8,5,14,12,11,15,1),(13,6,4,9,8,15,3,0,11,1,2,12,5,10,14,7),(1,10,13,0,6,9,8,7,4,15,14,3,11,5,2,12)),
    ((7,13,14,3,0,6,9,10,1,2,8,5,11,12,4,15),(13,8,11,5,6,15,0,3,4,7,2,12,1,10,14,9),(10,6,9,0,12,11,7,13,15,1,3,14,5,2,8,4),(3,15,0,6,10,1,13,8,9,4,5,11,12,7,2,14)),
    ((2,12,4,1,7,10,11,6,8,5,3,15,13,0,14,9),(14,11,2,12,4,7,13,1,5,0,15,10,3,9,8,6),(4,2,1,11,10,13,7,8,15,9,12,5,6,3,0,14),(11,8,12,7,1,14,2,13,6,15,0,9,10,4,5,3)),
    ((12,1,10,15,9,2,6,8,0,13,3,4,14,7,5,11),(10,15,4,2,7,12,9,5,6,1,13,14,0,11,3,8),(9,14,15,5,2,8,12,3,7,0,4,10,1,13,11,6),(4,3,2,12,9,5,15,10,11,14,1,7,6,0,8,13)),
    ((4,11,2,14,15,0,8,13,3,12,9,7,5,10,6,1),(13,0,11,7,4,9,1,10,14,3,5,12,2,15,8,6),(1,4,11,13,12,3,7,14,10,15,6,8,0,5,9,2),(6,11,13,8,1,4,10,7,9,5,0,15,14,2,3,12)),
    ((13,2,8,4,6,15,11,1,10,9,3,14,5,0,12,7),(1,15,13,8,10,3,7,4,12,5,6,11,0,14,9,2),(7,11,4,1,9,12,14,2,0,6,10,13,15,3,5,8),(2,1,14,7,4,10,8,13,15,12,9,0,3,5,6,11)),
)


def _des_permute(block: int, table: Tuple[int, ...], in_bits: int) -> int:
    out = 0
    for pos in table:
        out = (out << 1) | ((block >> (in_bits - pos)) & 1)
    return out


def _des_build_decrypt_subkeys(key_bytes: bytes) -> List[int]:
    k56 = _des_permute(int.from_bytes(key_bytes, "big"), _DES_PC1, 64)
    c = (k56 >> 28) & 0xFFFFFFF
    d = k56 & 0xFFFFFFF
    sk = []
    for s in _DES_SHIFTS:
        c = ((c << s) | (c >> (28 - s))) & 0xFFFFFFF
        d = ((d << s) | (d >> (28 - s))) & 0xFFFFFFF
        sk.append(_des_permute((c << 28) | d, _DES_PC2, 56))
    sk.reverse()
    return sk


_SAAVN_DES_SUBKEYS = _des_build_decrypt_subkeys(b"38346591")


def _decrypt_saavn_media_url(enc_url: str, has_320: bool = True) -> Tuple[str, str]:
    """Decrypt JioSaavn encrypted_media_url -> (best_url, fallback_url)."""
    if not enc_url:
        return "", ""
    try:
        raw = base64.b64decode(enc_url.strip())
        if len(raw) == 0 or len(raw) % 8 != 0:
            return "", ""
        out = bytearray()
        for off in range(0, len(raw), 8):
            b = _des_permute(int.from_bytes(raw[off:off + 8], "big"), _DES_IP, 64)
            L = (b >> 32) & 0xFFFFFFFF
            R = b & 0xFFFFFFFF
            for sk in _SAAVN_DES_SUBKEYS:
                e = _des_permute(R, _DES_E, 32) ^ sk
                s_out = 0
                for i in range(8):
                    chunk = (e >> (42 - i * 6)) & 0x3F
                    row = ((chunk & 0x20) >> 4) | (chunk & 1)
                    col = (chunk >> 1) & 0xF
                    s_out = (s_out << 4) | _DES_SBOX[i][row][col]
                L, R = R, L ^ _des_permute(s_out, _DES_P, 32)
            out.extend(_des_permute((R << 32) | L, _DES_FP, 64).to_bytes(8, "big"))

        # Remove PKCS5 padding
        pad = out[-1]
        if 1 <= pad <= 8 and all(x == pad for x in out[-pad:]):
            out = out[:-pad]
        url = out.decode("utf-8", errors="ignore").strip()
        if not url.startswith("http"):
            return "", ""
        url = url.replace("http://", "https://")
        base_fallback = url
        # Upgrade quality suffix to 320kbps or 160kbps
        if has_320 and "_96.mp4" in url:
            best = url.replace("_96.mp4", "_320.mp4")
            fallback = url.replace("_96.mp4", "_160.mp4")
        elif "_96.mp4" in url:
            best = url.replace("_96.mp4", "_160.mp4")
            fallback = base_fallback
        else:
            best = url
            fallback = base_fallback
        return best, fallback
    except Exception:
        return "", ""


def _norm_tokens(text: str) -> set:
    cleaned = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return {w for w in cleaned.split() if len(w) > 1 and w not in ("the", "feat", "ft", "official", "audio", "video", "lyrics", "song")}


def _pick_best_saavn_url(dl_list: Any) -> Tuple[str, str]:
    if not isinstance(dl_list, list) or not dl_list:
        return "", ""
    urls = []
    for pref in ("320kbps", "160kbps", "96kbps"):
        for item in dl_list:
            if isinstance(item, dict) and item.get("quality") == pref and item.get("url"):
                urls.append(str(item["url"]))
    if not urls and isinstance(dl_list[-1], dict) and dl_list[-1].get("url"):
        urls.append(str(dl_list[-1]["url"]))
    if not urls:
        return "", ""
    return urls[0], (urls[1] if len(urls) > 1 else urls[0])


def _pick_best_saavn_img(img_list: Any) -> str:
    if isinstance(img_list, str) and img_list.startswith("http"):
        return img_list.replace("150x150", "500x500").replace("50x50", "500x500")
    if not isinstance(img_list, list) or not img_list:
        return "/assets/logo.png"
    for pref in ("500x500", "150x150"):
        for item in img_list:
            if isinstance(item, dict) and item.get("quality") == pref and item.get("url"):
                return str(item["url"])
    last = img_list[-1]
    return str(last.get("url") or "/assets/logo.png") if isinstance(last, dict) else "/assets/logo.png"


def _extract_saavn_artist(item: Dict[str, Any]) -> str:
    more = item.get("more_info") if isinstance(item.get("more_info"), dict) else {}
    amap = more.get("artistMap") if isinstance(more.get("artistMap"), dict) else {}
    prim = amap.get("primary_artists") or amap.get("artists") or []
    if isinstance(prim, list) and prim:
        names = [html_lib.unescape(str(a.get("name") or "")).strip() for a in prim if isinstance(a, dict) and a.get("name")]
        if names:
            return ", ".join(dict.fromkeys(names))

    artists = item.get("artists")
    if isinstance(artists, dict):
        p2 = artists.get("primary") or artists.get("all") or []
        names = [html_lib.unescape(str(a.get("name") or "")).strip() for a in p2 if isinstance(a, dict) and a.get("name")]
        if names:
            return ", ".join(dict.fromkeys(names))

    raw = item.get("primaryArtists") or item.get("subtitle") or more.get("music") or "Unknown Artist"
    return html_lib.unescape(str(raw)).strip()


async def _search_saavn_direct(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    """Call https://www.jiosaavn.com/api.php directly from the user's own IP and decrypt
    encrypted_media_url locally (bypasses third-party wrapper WAFs and YouTube Error 150)."""
    client = _get_client()
    tracks: List[Dict[str, Any]] = []
    try:
        r = await client.get(
            "https://www.jiosaavn.com/api.php",
            params={
                "__call": "search.getResults",
                "q": query.strip(),
                "n": limit,
                "p": 1,
                "_format": "json",
                "_marker": "0",
                "ctx": "web6dot0",
                "api_version": "4",
            },
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "Accept": "application/json, text/plain, */*",
                "Referer": "https://www.jiosaavn.com/",
            },
            timeout=6.0,
        )
        if r.status_code != 200:
            return []
        payload = r.json()
        results = payload.get("results") or []
        for item in results:
            if not isinstance(item, dict):
                continue
            more = item.get("more_info") if isinstance(item.get("more_info"), dict) else {}
            enc = more.get("encrypted_media_url") or item.get("encrypted_media_url") or ""
            has_320 = str(more.get("320kbps", item.get("320kbps", "true"))).lower() == "true"
            direct_url, fallback_url = _decrypt_saavn_media_url(str(enc), has_320)
            if not direct_url:
                continue
            sid = str(item.get("id") or "")
            if not sid:
                continue
            name = html_lib.unescape(str(item.get("title") or item.get("song") or "Untitled")).strip()
            artist = _extract_saavn_artist(item)
            try:
                dur_sec = max(1, int(float(more.get("duration") or item.get("duration") or 180)))
            except Exception:
                dur_sec = 180
            dur_str = f"{dur_sec // 60}:{dur_sec % 60:02d}"
            thumb = _pick_best_saavn_img(item.get("image"))
            tracks.append({
                "videoId": f"js_{sid}",
                "title": name,
                "artist": artist,
                "duration": dur_str,
                "durationSec": dur_sec,
                "thumbnail": thumb,
                "isLetterboxed": False,
                "directUrl": direct_url,
                "fallbackUrl": fallback_url,
                "language": str(item.get("language") or more.get("language") or "").strip().lower(),
                "source": "saavn",
            })
    except Exception:
        return []
    return tracks


async def _search_saavn(query: str, limit: int = 10) -> List[Dict[str, Any]]:
    key = f"{query.strip().lower()}|{limit}"
    now = time.time()
    cached = SAAVN_CACHE.get(key)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return cached[0]

    # 1. Primary: Direct jiosaavn.com/api.php + local DES-ECB decryption (no third-party wrapper!)
    tracks = await _search_saavn_direct(query, limit)

    # 2. Secondary fallback: public wrapper APIs if direct call returned empty
    if not tracks:
        client = _get_client()
        for base in SAAVN_FALLBACK_APIS:
            try:
                r = await client.get(
                    base,
                    params={"query": query.strip(), "page": 0, "limit": limit},
                    headers={"User-Agent": "Mozilla/5.0"},
                    timeout=5.0,
                )
                if r.status_code != 200:
                    continue
                payload = r.json()
                results = (payload.get("data") or {}).get("results") or []
                for item in results:
                    if not isinstance(item, dict):
                        continue
                    direct_url, fallback_url = _pick_best_saavn_url(item.get("downloadUrl"))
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
                        "fallbackUrl": fallback_url,
                        "language": str(item.get("language") or "").strip().lower(),
                        "source": "saavn",
                    })
                if tracks:
                    break
            except Exception:
                continue

    if tracks:
        SAAVN_CACHE[key] = (tracks, now)
    return tracks


_VERSION_MARKERS = (
    "remix", "lofi", "lo-fi", "slowed", "reverb", "cover", "acoustic",
    "live", "instrumental", "karaoke", "mashup", "unplugged", "8d",
    "sped up", "speed up", "dj ", "club mix", "extended", "tribute",
    "ringtone", "pitched", "nightcore", "orchestral", "piano version",
)
_INDIC_LANGS = {"hindi", "punjabi", "tamil", "telugu", "bhojpuri", "marathi", "haryanvi", "bengali", "gujarati", "kannada", "malayalam", "urdu"}


def _has_unexpected_version(req_title: str, cand_title: str) -> bool:
    rt = (req_title or "").lower()
    ct = (cand_title or "").lower()
    for m in _VERSION_MARKERS:
        if m in ct and m not in rt:
            return True
    return False


def _artist_matches(target_a: set, clean_a: str, cand_artist: str, cand_title: str) -> float:
    if not target_a:
        return 0.4
    cand_a = _norm_tokens(cand_artist)
    cand_all = cand_a | _norm_tokens(cand_title)
    overlap = len(target_a & cand_all) / max(1, len(target_a))
    # Substring check for compact names like "the weeknd" / "krsna" / "seedhe maut"
    ca_compact = re.sub(r"[^a-z0-9]", "", (clean_a or "").lower())
    cand_compact = re.sub(r"[^a-z0-9]", "", (cand_artist or "").lower())
    if ca_compact and len(ca_compact) >= 4 and (ca_compact in cand_compact or cand_compact in ca_compact):
        overlap = max(overlap, 0.9)
    return overlap


async def _find_direct_saavn_match(
    title: str,
    artist: str,
    duration_sec: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    clean_t, clean_a = _clean_lyrics_query(title, artist)
    q = f"{clean_t} {clean_a}".strip()
    if not q:
        return None

    # Ignore generic channel names like "Unknown Artist" or "Various Artists"
    if clean_a.lower() in ("unknown artist", "various artists", "music", "lyrics", "device"):
        clean_a = ""

    results = await _search_saavn(q, limit=10)
    if not results and clean_t and not clean_a:
        results = await _search_saavn(clean_t, limit=8)
    if not results:
        return None

    target_t = _norm_tokens(clean_t)
    target_a = _norm_tokens(clean_a)
    best_item = None
    best_score = -1.0

    for item in results:
        cand_title_raw = item.get("title", "")
        cand_artist_raw = item.get("artist", "")
        cand_lang = (item.get("language") or "").lower()

        # 1. Reject unwanted remix/lofi/cover/acoustic/karaoke versions
        if _has_unexpected_version(title, cand_title_raw):
            continue

        cand_t = _norm_tokens(cand_title_raw)
        if not target_t or not cand_t:
            continue

        # Recall & precision on title tokens so single-word overlap doesn't hijack
        inter_t = len(target_t & cand_t)
        t_recall = inter_t / len(target_t)
        t_prec = inter_t / len(cand_t)
        if t_recall < 0.65:
            continue

        # 2. Strict artist verification whenever we know the artist
        a_score = _artist_matches(target_a, clean_a, cand_artist_raw, cand_title_raw)
        if target_a and a_score < 0.55:
            continue

        # 3. Language guard: if searching a non-Indic artist/title and JioSaavn returned an Indic track
        #    without strong artist match, skip it so English tracks never turn into Hindi/Punjabi!
        if cand_lang in _INDIC_LANGS and target_a and a_score < 0.6:
            continue

        # 4. Duration sanity check (if known)
        dur_penalty = 0.0
        if duration_sec and duration_sec > 30:
            c_dur = int(item.get("durationSec") or 0)
            if c_dur > 0:
                diff = abs(c_dur - duration_sec)
                if diff > 60:
                    continue
                if diff > 25:
                    dur_penalty = 0.35

        score = (t_recall * 1.6) + (t_prec * 0.6) + (a_score * 1.4) - dur_penalty
        if cand_lang == "english" and target_a and a_score >= 0.5:
            score += 0.15

        if score > best_score:
            best_score = score
            best_item = item

    # High confidence threshold so wrong songs NEVER hijack playback
    if best_item and best_score >= 2.05:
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
                    thumb = _upgrade_google_thumb(thumb)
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



def _extract_ytm_songs(node: Any, out: List[Dict[str, Any]], limit: int = 14):
    if node is None or len(out) >= limit:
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
            if not vid:
                # Fallback: check flexColumns[0] navigationEndpoint
                cols0 = item.get("flexColumns") or []
                if cols0:
                    r0 = cols0[0].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    if r0:
                        vid = r0[0].get("navigationEndpoint", {}).get("watchEndpoint", {}).get("videoId")
            if vid:
                cols = item.get("flexColumns") or []
                title = "Untitled"
                artist = "Unknown Artist"
                dur_str = "--:--"
                if len(cols) > 0:
                    runs = cols[0].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    if runs:
                        title = runs[0].get("text", "Untitled")
                if len(cols) > 1:
                    runs = cols[1].get("musicResponsiveListItemFlexColumnRenderer", {}).get("text", {}).get("runs", [])
                    # Runs look like: ["Song", " • ", "Artist Name", " • ", "Album", " • ", "3:42"]
                    parts = [r.get("text", "").strip() for r in runs if r.get("text", "").strip() not in ("", "•", "·")]
                    # Extract duration from last part if it looks like M:SS
                    if parts and re.match(r"^\d{1,2}:\d{2}(?::\d{2})?$", parts[-1]):
                        dur_str = parts.pop()
                    # Drop leading "Song" / "Video" / "Single" label
                    if parts and parts[0].lower() in ("song", "video", "single", "ep"):
                        parts.pop(0)
                    # Collect artist names (skip view counts like "12M plays")
                    artist_parts = [p for p in parts[:2] if not re.search(r"\b(plays?|views?)\b", p, re.I)]
                    if artist_parts:
                        artist = artist_parts[0]
                thumbs = (
                    item.get("thumbnail", {})
                    .get("musicThumbnailRenderer", {})
                    .get("thumbnail", {})
                    .get("thumbnails", [])
                )
                thumb = thumbs[-1].get("url", "") if thumbs else ""
                if thumb and "lh3.googleusercontent.com" in thumb:
                    thumb = _upgrade_google_thumb(thumb)
                elif not thumb:
                    thumb = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
                dur_sec = _parse_dur_sec(dur_str)
                out.append({
                    "videoId": vid,
                    "title": title,
                    "artist": artist.replace(" - Topic", ""),
                    "duration": dur_str,
                    "durationSec": dur_sec,
                    "thumbnail": thumb,
                    "isLetterboxed": "i.ytimg.com" in thumb,
                    "source": "ytmusic",
                })
            return
        for val in node.values():
            if len(out) >= limit:
                break
            _extract_ytm_songs(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_ytm_songs(item, out, limit)


async def _search_ytm_songs(query: str, limit: int = 14) -> List[Dict[str, Any]]:
    """Query YouTube Music specifically with the SONGS filter so searches like
    'stress relief' return the actual studio song instead of 3-hour meditation videos."""
    payload = {
        "query": query,
        "params": "EgWKAQIIAWoKEAMQBBAJEAoQBQ%3D%3D",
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
    try:
        client = _get_client()
        resp = await client.post(
            "https://music.youtube.com/youtubei/v1/search?prettyPrint=false",
            json=payload,
            headers=headers,
            timeout=7.0,
        )
        if resp.status_code == 200:
            _extract_ytm_songs(resp.json(), tracks, limit)
    except Exception:
        pass
    return tracks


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
                    thumb = _upgrade_google_thumb(thumb)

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

    # 3. HTML ytInitialData fallback for public YouTube playlists when browse API returns empty
    if not tracks:
        try:
            clean_list_id = album_id[2:] if album_id.startswith("VL") else album_id
            r_html = await client.get(
                f"https://www.youtube.com/playlist?list={clean_list_id}",
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                    "Accept-Language": "en-US,en;q=0.9",
                },
                timeout=10.0,
            )
            if r_html.status_code == 200:
                m_init = re.search(r"var ytInitialData\s*=\s*(\{.*?\});\s*</script>", r_html.text, re.S)
                if not m_init:
                    m_init = re.search(r'ytInitialData"\s*\]\s*=\s*(\{.*?\});', r_html.text, re.S)
                if m_init:
                    init_data = json.loads(m_init.group(1))
                    _extract_web_playlist_videos(init_data, tracks, 60)
                    meta = init_data.get("metadata", {}).get("playlistMetadataRenderer", {})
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
        m = re.search(r"open\.spotify\.com/(?:intl-[a-z]{2}/)?(?:user/[^/]+/)?(playlist|album|track)/([A-Za-z0-9]+)", url)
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

    # Concurrently fetch each song's real cover art via Spotify oEmbed (first 24 tracks)
    if kind != "track":
        async def _hydrate_sp_art(tr: Dict[str, Any]):
            tid = str(tr.get("videoId") or "").removeprefix("sp_")
            if not tid or "_" in tid:
                return
            try:
                r_oe = await client.get(
                    "https://open.spotify.com/oembed",
                    params={"url": f"https://open.spotify.com/track/{tid}"},
                    timeout=3.5,
                )
                if r_oe.status_code == 200:
                    art = r_oe.json().get("thumbnail_url")
                    if art:
                        tr["thumbnail"] = art
            except Exception:
                pass

        await asyncio.gather(*[_hydrate_sp_art(t) for t in tracks[:24]], return_exceptions=True)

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
    matches = await _search_ytm_songs(f"{clean_t} {clean_a}".strip(), 6)
    if not matches:
        matches = await _search_innertube(f"{clean_t} {clean_a} official audio".strip(), 8)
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
        "engine": "squadbeats-v11-original-first+zero-broken-images",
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
        "sndcdn.com",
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
    clean_q = q.strip()
    key = clean_q.lower()
    now = time.time()
    cached = SEARCH_CACHE.get(key)
    if cached and (now - cached[1]) < SEARCH_TTL:
        return {"query": q, "tracks": cached[0]}

    ytm_res, saavn_res = await asyncio.gather(
        _search_ytm_songs(clean_q, 14),
        _search_saavn(clean_q, 10),
        return_exceptions=True,
    )
    ytm_tracks = ytm_res if isinstance(ytm_res, list) else []
    saavn_tracks = saavn_res if isinstance(saavn_res, list) else []

    # Fallback to regular YouTube only if YTM + Saavn together returned very few tracks
    yt_tracks: List[Dict[str, Any]] = []
    if len(ytm_tracks) + len(saavn_tracks) < 5:
        yt_tracks = await _search_innertube(f"{clean_q} song", 10)

    allow_long = bool(re.search(r"\b(hour|mix|podcast|full\s*album|mashup|set|concert|meditation|sleep)\b", clean_q, re.I))
    q_tokens = _norm_tokens(clean_q)

    def _rank_score(t: Dict[str, Any], source_bonus: float) -> float:
        title_raw = str(t.get("title") or "")
        artist_raw = str(t.get("artist") or "")
        dur = int(t.get("durationSec") or 180)
        # Penalize 15+ min meditation/rain/compilation uploads unless explicitly requested
        if not allow_long and dur > 900:
            return -10.0
        t_toks = _norm_tokens(title_raw)
        a_toks = _norm_tokens(artist_raw)
        all_toks = t_toks | a_toks
        overlap = (len(q_tokens & all_toks) / max(1, len(q_tokens))) if q_tokens else 0.5
        exact_title = 1.2 if clean_q.lower() == title_raw.lower().strip() else (0.55 if clean_q.lower() in title_raw.lower() else 0.0)
        exact_artist = 0.65 if clean_q.lower() in artist_raw.lower() else 0.0
        ver_penalty = -1.2 if _has_unexpected_version(clean_q, title_raw) else 0.0
        return (overlap * 2.2) + exact_title + exact_artist + source_bonus + ver_penalty

    # Deduplicate overlapping JioSaavn cards ONLY when title+artist+duration match strictly,
    # without hijacking YTM's original videoId stream!
    used_saavn_ids = set()
    for yt_t in ytm_tracks:
        yt_title = yt_t.get("title", "")
        yt_artist = yt_t.get("artist", "")
        yt_dur = int(yt_t.get("durationSec") or 0)
        t_toks = _norm_tokens(yt_title)
        a_toks = _norm_tokens(yt_artist)
        for js_t in saavn_tracks:
            if js_t["videoId"] in used_saavn_ids:
                continue
            if _has_unexpected_version(yt_title, js_t.get("title", "")):
                continue
            c_toks = _norm_tokens(js_t.get("title", ""))
            if not t_toks or not c_toks:
                continue
            if (len(t_toks & c_toks) / len(t_toks)) < 0.80:
                continue
            a_sc = _artist_matches(a_toks, yt_artist, js_t.get("artist", ""), js_t.get("title", ""))
            if a_toks and a_sc < 0.65:
                continue
            if yt_dur > 30 and int(js_t.get("durationSec") or 0) > 0 and abs(yt_dur - int(js_t["durationSec"])) > 18:
                continue
            used_saavn_ids.add(js_t["videoId"])
            break

    scored: List[Tuple[float, Dict[str, Any]]] = []
    # Preserve YouTube Music's own popularity order (idx 0 = most famous original!)
    for idx, t in enumerate(ytm_tracks):
        pos_bonus = max(0.0, (14 - idx) * 0.14)
        sc = _rank_score(t, 0.75 + pos_bonus)
        if sc > -5.0:
            scored.append((sc, t))
    for idx, t in enumerate(saavn_tracks):
        if t["videoId"] in used_saavn_ids:
            continue
        pos_bonus = max(0.0, (10 - idx) * 0.08)
        sc = _rank_score(t, 0.25 + pos_bonus)
        if sc >= 1.15:
            scored.append((sc, t))
    for idx, t in enumerate(yt_tracks):
        pos_bonus = max(0.0, (10 - idx) * 0.06)
        sc = _rank_score(t, pos_bonus)
        if sc > -5.0:
            scored.append((sc, t))

    scored.sort(key=lambda pair: pair[0], reverse=True)

    merged: List[Dict[str, Any]] = []
    seen_keys = set()
    for _, t in scored:
        ct, ca = _clean_lyrics_query(t.get("title", ""), t.get("artist", ""))
        k = f"{re.sub(r'[^a-z0-9]', '', ct.lower())[:26]}|{re.sub(r'[^a-z0-9]', '', ca.lower())[:16]}"
        if k in seen_keys:
            continue
        seen_keys.add(k)
        merged.append(t)
        if len(merged) >= 18:
            break

    if merged:
        SEARCH_CACHE[key] = (merged, now)
        _schedule_disk_save()
    return {"query": q, "tracks": merged}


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
    duration: Optional[int] = Query(None),
):
    """Find a direct 320kbps JioSaavn studio stream for any track (strict artist/version/language verified)."""
    match = await _find_direct_saavn_match(title, artist, duration)
    if not match or not match.get("directUrl"):
        raise HTTPException(status_code=404, detail="No direct studio stream found")
    return {
        "directUrl": match["directUrl"],
        "fallbackUrl": match.get("fallbackUrl", ""),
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
    duration: Optional[int] = Query(None),
):
    # 1. For Spotify tracks, try direct 320kbps studio stream first (strict match)
    if videoId.startswith("sp_") and title:
        direct = await _find_direct_saavn_match(title, artist, duration)
        if direct and direct.get("directUrl"):
            return {
                "videoId": direct["videoId"],
                "directUrl": direct["directUrl"],
                "fallbackUrl": direct.get("fallbackUrl", ""),
                "thumbnail": direct.get("thumbnail", ""),
                "language": direct.get("language", ""),
                "source": "saavn",
            }

    # 2. Fallback to verified YouTube Music / YouTube videoId
    resolved = await _resolve_single_sp(videoId, title, artist)
    if not resolved:
        raise HTTPException(status_code=404, detail="No playable match found")
    return {"videoId": resolved, "thumbnail": f"https://i.ytimg.com/vi/{resolved}/hqdefault.jpg", "source": "youtube"}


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

    target_t = _norm_tokens(clean_t)
    queries = [
        f"{clean_t} {clean_a} official audio".strip(),
        f"{clean_t} {clean_a} topic".strip(),
        f"{clean_t} {clean_a} lyrics".strip(),
        f"{clean_t} {clean_a}".strip(),
    ]
    for q in queries:
        matches = await _search_innertube(q, 10)
        candidates = []
        for m in matches:
            vid = m.get("videoId")
            if not vid or vid in excluded:
                continue
            m_title = m.get("title", "")
            if _has_unexpected_version(title, m_title):
                continue
            if int(m.get("durationSec") or 180) > 720:
                continue
            c_toks = _norm_tokens(m_title)
            if target_t and c_toks and (len(target_t & c_toks) / len(target_t)) < 0.5:
                continue
            candidates.append(m)
        if not candidates:
            continue
        picked = await _pick_embeddable(candidates, max_check=5)
        if picked:
            return {"videoId": picked["videoId"], "title": picked.get("title", "")}

    raise HTTPException(status_code=404, detail="No embeddable alternative found")



# ------------------------------------------------------------------
# DOWNLOADS, MULTI-ARTIST RECOMMENDATIONS & ARTIST DISCOVERY (v6)
# ------------------------------------------------------------------
_DEFAULT_SEED_QUERIES = [
    "Top Global Hits",
    "Trending Hip Hop",
    "Indie Alternative Classics",
    "Desi Hip Hop Hits",
    "Late Night R&B",
    "Top Bollywood Hits",
    "Electronic Chill Beats",
    "Rock Anthems",
]

_DEFAULT_ARTISTS_POOL = [
    ("Arctic Monkeys", "Indie Rock"),
    ("Seedhe Maut", "Desi Hip-Hop"),
    ("KRSNA", "Desi Hip-Hop"),
    ("Travis Scott", "Hip-Hop"),
    ("Tame Impala", "Psychedelic Pop"),
    ("Frank Ocean", "R&B / Soul"),
    ("Arijit Singh", "Bollywood"),
    ("Kendrick Lamar", "Hip-Hop"),
    ("Cigarettes After Sex", "Dream Pop"),
    ("Metro Boomin", "Trap / Hip-Hop"),
    ("Billie Eilish", "Alt Pop"),
    ("Pritam", "Bollywood"),
    ("Daft Punk", "Electronic"),
    ("Lana Del Rey", "Indie Pop"),
    ("Karan Aujla", "Punjabi Pop"),
    ("Chase Atlantic", "Alt R&B"),
]


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]+', "", name or "track").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return (cleaned[:90] or "squadbeats_track")


@app.get("/api/download")
async def download_song(
    title: str = Query(..., min_length=1),
    artist: str = Query(""),
    url: str = Query(""),
):
    """Stream a 320kbps studio audio file as a browser/desktop attachment."""
    direct_url = url.strip()
    fallback_url = ""
    if direct_url.startswith("/api/yt-stream/"):
        yt_vid = direct_url.removeprefix("/api/yt-stream/").strip()
        yt_res = await _resolve_yt_direct_audio(yt_vid)
        if yt_res:
            direct_url = yt_res[0]
        else:
            direct_url = ""

    if not direct_url or not direct_url.startswith("http"):
        match = await _find_direct_saavn_match(title, artist)
        if match and match.get("directUrl"):
            direct_url = match["directUrl"]
            fallback_url = match.get("fallbackUrl", "")
        else:
            sc_match = await _find_soundcloud_match(title, artist)
            if sc_match and sc_match.get("directUrl"):
                direct_url = sc_match["directUrl"]
            else:
                raise HTTPException(
                    status_code=404,
                    detail="Direct download is not available for this track.",
                )

    clean_t, clean_a = _clean_lyrics_query(title, artist)
    fname = _safe_filename(f"{clean_t} - {clean_a}" if clean_a else clean_t) + ".m4a"
    client = _get_client()

    candidates = [u for u in (direct_url, fallback_url) if u and u.startswith("http")]
    for cand in candidates:
        try:
            req = client.build_request(
                "GET",
                cand,
                headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.jiosaavn.com/"},
            )
            upstream = await client.send(req, stream=True)
            if upstream.status_code < 400:
                headers = {
                    "Content-Disposition": f'attachment; filename="{fname}"',
                    "Cache-Control": "no-store",
                }
                if "content-length" in upstream.headers:
                    headers["Content-Length"] = upstream.headers["content-length"]

                async def _iter():
                    try:
                        async for chunk in upstream.aiter_bytes(chunk_size=65536):
                            yield chunk
                    finally:
                        await upstream.aclose()

                return StreamingResponse(
                    _iter(),
                    media_type="audio/mp4",
                    headers=headers,
                )
            await upstream.aclose()
        except Exception:
            continue

    raise HTTPException(status_code=502, detail="Could not download audio stream from CDN.")


@app.post("/api/recommendations")
async def get_recommendations(payload: Dict[str, Any] = Body(default={})):
    """Generate a varied, multi-artist recommendation feed from user seeds (or fresh mixed hits)."""
    raw_seeds = payload.get("seeds") or []
    exclude_ids = {str(x) for x in (payload.get("excludeIds") or []) if x}

    seeds: List[str] = []
    seen_s = set()
    for s in raw_seeds:
        st = str(s or "").strip()
        if st and st.lower() not in seen_s:
            seen_s.add(st.lower())
            seeds.append(st)

    if len(seeds) < 4:
        pool = list(_DEFAULT_SEED_QUERIES)
        random.shuffle(pool)
        for q in pool:
            if q.lower() not in seen_s:
                seeds.append(q)
                seen_s.add(q.lower())
            if len(seeds) >= 4:
                break
    else:
        random.shuffle(seeds)
        seeds = seeds[:4]

    async def _fetch_seed(q: str) -> List[Dict[str, Any]]:
        saavn_list = await _search_saavn(q, 6)
        if len(saavn_list) >= 3:
            return saavn_list
        yt_list = await _search_innertube(q, 6)
        return saavn_list + yt_list

    batches = await asyncio.gather(*[_fetch_seed(s) for s in seeds], return_exceptions=True)
    valid_batches: List[List[Dict[str, Any]]] = [b for b in batches if isinstance(b, list) and b]

    # Interleave across all seed batches & cap max 2 tracks per artist so feed is always varied
    merged: List[Dict[str, Any]] = []
    seen_titles = set()
    artist_counts: Dict[str, int] = {}
    max_len = max((len(b) for b in valid_batches), default=0)

    for i in range(max_len):
        for b in valid_batches:
            if i >= len(b):
                continue
            t = b[i]
            vid = str(t.get("videoId") or "")
            if not vid or vid in exclude_ids:
                continue
            title_k = re.sub(r"[^a-z0-9]", "", (t.get("title") or "").lower())[:28]
            if not title_k or title_k in seen_titles:
                continue
            primary_artist = (t.get("artist") or "unknown").split(",")[0].strip().lower()
            if artist_counts.get(primary_artist, 0) >= 2:
                continue
            seen_titles.add(title_k)
            artist_counts[primary_artist] = artist_counts.get(primary_artist, 0) + 1
            merged.append(t)
            if len(merged) >= 18:
                break
        if len(merged) >= 18:
            break

    return {"tracks": merged, "seedsUsed": seeds}


@app.post("/api/artists/recommended")
async def get_recommended_artists(payload: Dict[str, Any] = Body(default={})):
    """Return a diverse list of recommended artists with real artwork."""
    raw_seeds = payload.get("seeds") or []
    followed = {str(a).strip().lower() for a in (payload.get("followed") or []) if a}

    # Build candidate artist list: related from seeds + shuffled default pool
    artist_candidates: List[Tuple[str, str]] = []
    seen_names = set()

    for s in raw_seeds[:4]:
        name = str(s or "").split(",")[0].strip()
        if name and len(name) > 1 and name.lower() not in seen_names:
            seen_names.add(name.lower())
            artist_candidates.append((name, "Because you listen"))

    pool = list(_DEFAULT_ARTISTS_POOL)
    random.shuffle(pool)
    for name, genre in pool:
        if name.lower() not in seen_names:
            seen_names.add(name.lower())
            artist_candidates.append((name, genre))
        if len(artist_candidates) >= 10:
            break

    async def _hydrate_artist(name: str, tag: str) -> Dict[str, Any]:
        thumb = "/assets/logo.png"
        try:
            tracks = await _search_saavn(name, 2)
            if tracks and tracks[0].get("thumbnail"):
                thumb = tracks[0]["thumbnail"]
            else:
                yt = await _search_innertube(f"{name} topic", 1)
                if yt and yt[0].get("thumbnail"):
                    thumb = yt[0]["thumbnail"]
        except Exception:
            pass
        return {
            "name": name,
            "tag": "Following" if name.lower() in followed else tag,
            "thumbnail": thumb,
        }

    artists = await asyncio.gather(
        *[_hydrate_artist(n, g) for n, g in artist_candidates[:10]],
        return_exceptions=True,
    )
    valid_artists = [a for a in artists if isinstance(a, dict)]
    return {"artists": valid_artists}



def _extract_playlist_panel_videos(node: Any, out: List[Dict[str, Any]], limit: int = 16):
    if node is None or len(out) >= limit:
        return
    if isinstance(node, dict):
        if "playlistPanelVideoRenderer" in node:
            vr = node["playlistPanelVideoRenderer"]
            vid = vr.get("videoId")
            if vid:
                t_runs = vr.get("title", {}).get("runs", [])
                title = vr.get("title", {}).get("simpleText") or (t_runs[0].get("text", "Track") if t_runs else "Track")
                a_runs = vr.get("shortBylineText", {}).get("runs", []) or vr.get("longBylineText", {}).get("runs", [])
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
            _extract_playlist_panel_videos(val, out, limit)
    elif isinstance(node, list):
        for item in node:
            if len(out) >= limit:
                break
            _extract_playlist_panel_videos(item, out, limit)


async def _fetch_yt_radio(video_id: str, limit: int = 12) -> List[Dict[str, Any]]:
    if not video_id or len(video_id) != 11 or video_id.startswith(("sp_", "js_", "local_")):
        return []
    client = _get_client()
    payload = {
        "videoId": video_id,
        "playlistId": f"RD{video_id}",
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
            "https://www.youtube.com/youtubei/v1/next?prettyPrint=false",
            json=payload,
            headers={"User-Agent": "Mozilla/5.0", "Content-Type": "application/json"},
            timeout=7.0,
        )
        if resp.status_code != 200:
            return []
        out: List[Dict[str, Any]] = []
        _extract_playlist_panel_videos(resp.json(), out, limit)
        return _prioritize_embeddable([t for t in out if t.get("videoId") != video_id])
    except Exception:
        return []


@app.post("/api/autoplay")
async def get_autoplay(payload: Dict[str, Any] = Body(default={})):
    """Smart Autoplay Radio: fetches related tracks matching the current song's artist, vibe, and language."""
    video_id = str(payload.get("videoId") or "").strip()
    title = str(payload.get("title") or "").strip()
    artist = str(payload.get("artist") or "").strip()
    language = str(payload.get("language") or "").strip().lower()
    exclude_ids = {str(x) for x in (payload.get("excludeIds") or []) if x}
    exclude_titles = {
        re.sub(r"[^a-z0-9]", "", str(x).lower())[:26]
        for x in (payload.get("excludeTitles") or [])
        if x
    }
    if video_id:
        exclude_ids.add(video_id)
    if title:
        exclude_titles.add(re.sub(r"[^a-z0-9]", "", title.lower())[:26])

    clean_t, clean_a = _clean_lyrics_query(title, artist)
    primary_artist = clean_a.split(",")[0].strip() if clean_a else ""

    tasks = []
    if video_id and len(video_id) == 11:
        tasks.append(_fetch_yt_radio(video_id, 12))
    if primary_artist:
        tasks.append(_search_saavn(primary_artist, 8))
        tasks.append(_search_innertube(f"{primary_artist} similar songs mix", 8))
    elif clean_t:
        tasks.append(_search_saavn(clean_t, 8))

    if not tasks:
        tasks.append(_search_saavn(random.choice(_DEFAULT_SEED_QUERIES), 8))

    batches = await asyncio.gather(*tasks, return_exceptions=True)
    candidates: List[Dict[str, Any]] = []
    for b in batches:
        if isinstance(b, list):
            candidates.extend(b)

    # Filter strictly: no repeats, no unexpected remixes/covers, respect language if known, max 2 per artist
    out: List[Dict[str, Any]] = []
    seen_ids = set(exclude_ids)
    seen_titles = set(exclude_titles)
    artist_counts: Dict[str, int] = {}

    for t in candidates:
        vid = str(t.get("videoId") or "")
        if not vid or vid in seen_ids:
            continue
        t_title = str(t.get("title") or "")
        if _has_unexpected_version(title, t_title):
            continue
        t_lang = str(t.get("language") or "").lower()
        # Keep language consistent (e.g. English song -> don't mix random Hindi/Punjabi tracks)
        if language == "english" and t_lang in _INDIC_LANGS:
            continue
        if language in _INDIC_LANGS and t_lang and t_lang == "english":
            continue
        tk = re.sub(r"[^a-z0-9]", "", t_title.lower())[:26]
        if not tk or tk in seen_titles:
            continue
        pa = (t.get("artist") or "unknown").split(",")[0].strip().lower()
        if artist_counts.get(pa, 0) >= 2:
            continue
        seen_ids.add(vid)
        seen_titles.add(tk)
        artist_counts[pa] = artist_counts.get(pa, 0) + 1
        out.append(t)
        if len(out) >= 10:
            break

    return {"tracks": out}



# ------------------------------------------------------------------
# V10 UNIVERSAL PLAYBACK ENGINE (ZERO ERROR-150 WATERFALL)
# Tier 1: Direct JioSaavn 320kbps
# Tier 2: Direct YouTube InnerTube Mobile (ANDROID_VR / IOS) + Piped/Invidious
# Tier 3: SoundCloud Progressive MP3 (Dynamic client_id, huge indie catalog)
# Tier 4: YouTube IFrame Fallback
# ------------------------------------------------------------------
YT_STREAM_CACHE: Dict[str, Tuple[str, str, Dict[str, str], float]] = {}
YT_STREAM_TTL = 1200  # 20 minutes
SC_CLIENT_ID_CACHE: Tuple[str, float] = ("", 0.0)
SC_MATCH_CACHE: Dict[str, Tuple[Dict[str, Any], float]] = {}

PIPED_INSTANCES = (
    "https://pipedapi.kavin.rocks",
    "https://pipedapi.adminforge.de",
    "https://api.piped.private.coffee",
)
INVIDIOUS_INSTANCES = (
    "https://inv.nadeko.net",
    "https://invidious.nerdvpn.de",
)


async def _resolve_innertube_audio_single(
    video_id: str,
    client_name: str,
    client_version: str,
    ua: str,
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
        client = _get_client()
        resp = await client.post(
            "https://www.youtube.com/youtubei/v1/player?prettyPrint=false",
            json=payload,
            headers=headers,
            timeout=5.5,
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        sd = data.get("streamingData") or {}
        best_url = ""
        best_mime = "audio/mp4"
        best_score = -1

        for fmt in (sd.get("adaptiveFormats") or []) + (sd.get("formats") or []):
            url = fmt.get("url")
            if not url or ".m3u8" in url:
                continue
            mime = str(fmt.get("mimeType") or "")
            # Skip surround/incompatible codecs
            low_m = mime.lower()
            if any(bad in low_m for bad in ("ec-3", "ac-3", "ac-4", "dtsc", "iamf")):
                continue
            bitrate = int(fmt.get("bitrate") or 0)
            if low_m.startswith("audio/mp4"):
                score = 3_000_000 + bitrate
            elif low_m.startswith("audio/webm"):
                score = 2_500_000 + bitrate
            elif low_m.startswith("audio/"):
                score = 1_800_000 + bitrate
            elif low_m.startswith("video/mp4"):
                score = 500_000 + bitrate
            else:
                continue
            if score > best_score:
                best_score = score
                best_url = url
                best_mime = mime.split(";")[0] or "audio/mp4"

        if best_url:
            return best_url, best_mime, {"User-Agent": ua}
    except Exception:
        return None
    return None


async def _resolve_piped_single(base: str, video_id: str) -> Optional[Tuple[str, str, Dict[str, str]]]:
    try:
        client = _get_client()
        r = await client.get(
            f"{base}/streams/{video_id}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=4.5,
        )
        if r.status_code != 200:
            return None
        streams = r.json().get("audioStreams") or []
        best_url = ""
        best_mime = "audio/mp4"
        best_score = -1
        for s in streams:
            u = s.get("url")
            if not u or ".m3u8" in u:
                continue
            m = str(s.get("mimeType") or "audio/mp4").lower()
            br = int(s.get("bitrate") or 0)
            score = (3_000_000 if "mp4" in m else 2_500_000) + br
            if score > best_score:
                best_score = score
                best_url = u
                best_mime = m.split(";")[0]
        if best_url:
            return best_url, best_mime, {"User-Agent": "Mozilla/5.0"}
    except Exception:
        return None
    return None


async def _resolve_invidious_single(base: str, video_id: str) -> Optional[Tuple[str, str, Dict[str, str]]]:
    try:
        client = _get_client()
        r = await client.get(
            f"{base}/api/v1/videos/{video_id}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=4.5,
        )
        if r.status_code != 200:
            return None
        fmts = r.json().get("adaptiveFormats") or []
        best_url = ""
        best_mime = "audio/mp4"
        best_score = -1
        for f in fmts:
            u = f.get("url")
            t = str(f.get("type") or "").lower()
            if not u or not t.startswith("audio/"):
                continue
            br = int(str(f.get("bitrate") or "0") or 0)
            score = (3_000_000 if "mp4" in t else 2_500_000) + br
            if score > best_score:
                best_score = score
                best_url = u
                best_mime = t.split(";")[0]
        if best_url:
            return best_url, best_mime, {"User-Agent": "Mozilla/5.0"}
    except Exception:
        return None
    return None


async def _resolve_yt_direct_audio(video_id: str) -> Optional[Tuple[str, str, Dict[str, str]]]:
    """Resolve a direct audio URL for any YouTube videoId (bypasses Error 150 embed restrictions)."""
    if not video_id or len(video_id) != 11 or video_id.startswith(("sp_", "js_", "local_")):
        return None
    now = time.time()
    cached = YT_STREAM_CACHE.get(video_id)
    if cached and (now - cached[3]) < YT_STREAM_TTL:
        return cached[0], cached[1], cached[2]

    # Race InnerTube mobile clients first (fastest, direct to YouTube, ignores Error 150)
    tasks = [
        asyncio.create_task(
            _resolve_innertube_audio_single(
                video_id,
                "ANDROID_VR",
                "1.62.27",
                "com.google.android.apps.youtube.vr.oculus/1.62.27 (Linux; U; Android 12L) gzip",
            )
        ),
        asyncio.create_task(
            _resolve_innertube_audio_single(
                video_id,
                "IOS",
                "20.10.4",
                "com.google.ios.youtube/20.10.4 (iPhone16,2; U; CPU iOS 18_3_2 like Mac OS X;)",
            )
        ),
        asyncio.create_task(
            _resolve_innertube_audio_single(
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
            YT_STREAM_CACHE[video_id] = (res[0], res[1], res[2], now)
            return res

    # Fallback: race public Piped & Invidious instances in parallel
    ext_tasks = [asyncio.create_task(_resolve_piped_single(b, video_id)) for b in PIPED_INSTANCES] + [
        asyncio.create_task(_resolve_invidious_single(b, video_id)) for b in INVIDIOUS_INSTANCES
    ]
    for fut in asyncio.as_completed(ext_tasks):
        res = await fut
        if res is not None:
            for t in ext_tasks:
                if not t.done():
                    t.cancel()
            YT_STREAM_CACHE[video_id] = (res[0], res[1], res[2], now)
            return res

    return None


async def _get_soundcloud_client_id() -> str:
    global SC_CLIENT_ID_CACHE
    cid, ts = SC_CLIENT_ID_CACHE
    now = time.time()
    if cid and (now - ts) < 43200:
        return cid

    client = _get_client()
    try:
        r = await client.get(
            "https://soundcloud.com",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36"},
            timeout=6.0,
        )
        if r.status_code != 200:
            return ""
        scripts = re.findall(r'https://a-v2\.sndcdn\.com/assets/[^"\']+\.js', r.text)
        for js_url in reversed(scripts[-6:]):
            try:
                rj = await client.get(js_url, headers={"User-Agent": "Mozilla/5.0"}, timeout=5.0)
                if rj.status_code != 200:
                    continue
                m = re.search(r'client_id\s*:\s*"([a-zA-Z0-9]{32})"', rj.text)
                if not m:
                    m = re.search(r'client_id=([a-zA-Z0-9]{32})', rj.text)
                if m:
                    SC_CLIENT_ID_CACHE = (m.group(1), now)
                    return m.group(1)
            except Exception:
                continue
    except Exception:
        pass
    return ""


async def _find_soundcloud_match(
    title: str,
    artist: str,
    duration_sec: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Find a direct progressive MP3 stream on SoundCloud (covers indie bands like late night drive home)."""
    clean_t, clean_a = _clean_lyrics_query(title, artist)
    if clean_a.lower() in ("unknown artist", "various artists", "music", "lyrics", "device"):
        clean_a = ""
    q = f"{clean_t} {clean_a}".strip()
    if not q:
        return None

    cache_key = q.lower()
    now = time.time()
    cached = SC_MATCH_CACHE.get(cache_key)
    if cached and (now - cached[1]) < 900:
        return cached[0]

    cid = await _get_soundcloud_client_id()
    if not cid:
        return None

    client = _get_client()
    try:
        r = await client.get(
            "https://api-v2.soundcloud.com/search/tracks",
            params={"q": q, "client_id": cid, "limit": 10},
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=6.0,
        )
        if r.status_code != 200:
            return None
        items = r.json().get("collection") or []
    except Exception:
        return None

    target_t = _norm_tokens(clean_t)
    target_a = _norm_tokens(clean_a)
    best_item = None
    best_transcoding = ""
    best_score = -1.0

    for item in items:
        if not isinstance(item, dict) or not item.get("streamable"):
            continue
        # Skip 30-second Go+ previews ("snipped")
        if item.get("policy") == "SNIP" or int(item.get("full_duration") or 0) > int(item.get("duration") or 0) + 15000:
            continue
        transcodings = (item.get("media") or {}).get("transcodings") or []
        prog_url = ""
        for tr in transcodings:
            if not isinstance(tr, dict):
                continue
            fmt = tr.get("format") or {}
            if fmt.get("protocol") == "progressive" and tr.get("url"):
                prog_url = str(tr["url"])
                break
        if not prog_url:
            continue

        c_title = str(item.get("title") or "")
        c_user = str((item.get("user") or {}).get("username") or "")
        if _has_unexpected_version(title, c_title):
            continue

        cand_t = _norm_tokens(c_title)
        if not target_t or not cand_t:
            continue
        inter_t = len(target_t & cand_t)
        t_recall = inter_t / len(target_t)
        if t_recall < 0.60:
            continue

        a_score = _artist_matches(target_a, clean_a, c_user, c_title)
        if target_a and a_score < 0.30:
            continue

        dur_penalty = 0.0
        c_dur = int(int(item.get("duration") or 0) / 1000)
        if c_dur < 35:
            continue
        if duration_sec and duration_sec > 30 and c_dur > 0:
            diff = abs(c_dur - duration_sec)
            if diff > 65:
                continue
            if diff > 25:
                dur_penalty = 0.35

        score = (t_recall * 1.7) + (a_score * 1.3) - dur_penalty
        if score > best_score:
            best_score = score
            best_item = item
            best_transcoding = prog_url

    if not best_item or best_score < 1.35 or not best_transcoding:
        return None

    try:
        sep = "&" if "?" in best_transcoding else "?"
        r2 = await client.get(
            f"{best_transcoding}{sep}client_id={cid}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=5.0,
        )
        if r2.status_code != 200:
            return None
        stream_url = r2.json().get("url") or ""
        if not stream_url.startswith("http"):
            return None
        art = str(best_item.get("artwork_url") or "").replace("-large", "-t500x500")
        res = {
            "directUrl": stream_url,
            "title": str(best_item.get("title") or clean_t),
            "artist": str((best_item.get("user") or {}).get("username") or clean_a),
            "thumbnail": art if art.startswith("http") else "",
            "source": "soundcloud",
        }
        SC_MATCH_CACHE[cache_key] = (res, now)
        return res
    except Exception:
        return None


@app.get("/api/yt-stream/{video_id}")
async def proxy_yt_stream(video_id: str, request: Request):
    """Stream direct YouTube audio with Range seeking & automatic 1-time refresh on expired CDN URLs."""
    client = _get_client()
    for attempt in range(2):
        resolved = await _resolve_yt_direct_audio(video_id)
        if not resolved:
            break
        stream_url, mime, base_hdrs = resolved
        headers = dict(base_hdrs)
        if "range" in request.headers:
            headers["Range"] = request.headers["range"]
        try:
            req = client.build_request("GET", stream_url, headers=headers)
            upstream = await client.send(req, stream=True)
            ct = upstream.headers.get("content-type", mime)
            if upstream.status_code < 400 and "mpegurl" not in ct.lower():
                resp_headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
                for k in ("content-length", "content-range"):
                    if k in upstream.headers:
                        resp_headers[k.title()] = upstream.headers[k]

                async def _iter():
                    try:
                        async for chunk in upstream.aiter_bytes(chunk_size=65536):
                            yield chunk
                    finally:
                        await upstream.aclose()

                return StreamingResponse(
                    _iter(),
                    status_code=upstream.status_code,
                    media_type=ct,
                    headers=resp_headers,
                )
            await upstream.aclose()
        except Exception:
            pass
        # Expired or rejected URL -> evict cache and re-resolve once
        YT_STREAM_CACHE.pop(video_id, None)

    raise HTTPException(status_code=502, detail="Upstream audio stream failed")


@app.get("/api/sc-audio")
async def get_soundcloud_audio(
    title: str = Query(..., min_length=1),
    artist: str = Query(""),
    duration: Optional[int] = Query(None),
):
    match = await _find_soundcloud_match(title, artist, duration)
    if not match:
        raise HTTPException(status_code=404, detail="No SoundCloud stream found")
    return match


@app.get("/api/resolve-stream")
async def resolve_universal_stream(
    videoId: str = Query(""),
    title: str = Query(""),
    artist: str = Query(""),
    duration: Optional[int] = Query(None),
    skipSaavn: bool = Query(False),
):
    """Original-First 4-Tier Resolver:
    - For an 11-char YouTube/YTM track: plays THAT EXACT videoId directly via InnerTube/Piped first
      so you NEVER get a different version or wrong artist!
    - Falls back to strict JioSaavn (artist+title+duration verified) -> strict SoundCloud -> IFrame.
    """
    vid = videoId.strip()
    is_yt_id = (len(vid) == 11 and not vid.startswith(("sp_", "js_", "local_")))
    is_yt_edit = bool(re.search(
        r"\b(slowed|reverb|remix|mashup|8d|sped\s*up|cover|live|concert|freestyle|unplugged|karaoke|instrumental|type\s*beat)\b",
        title or "",
        re.I,
    ))

    # 1. If we already have an exact 11-char YouTube/YTM videoId, stream THAT EXACT ORIGINAL TRACK FIRST!
    if is_yt_id:
        yt_res = await _resolve_yt_direct_audio(vid)
        if yt_res is not None:
            return {
                "mode": "direct",
                "videoId": vid,
                "directUrl": f"/api/yt-stream/{vid}",
                "fallbackUrl": "",
                "source": "yt-direct",
            }

    # 2. For Spotify IDs, find the exact official YouTube Music song first & stream it directly
    resolved_yt_id = vid
    if vid.startswith("sp_") and title:
        r_id = await _resolve_single_sp(vid, title, artist)
        if r_id:
            resolved_yt_id = r_id
            yt_res2 = await _resolve_yt_direct_audio(r_id)
            if yt_res2 is not None:
                return {
                    "mode": "direct",
                    "videoId": r_id,
                    "directUrl": f"/api/yt-stream/{r_id}",
                    "thumbnail": f"https://i.ytimg.com/vi/{r_id}/hqdefault.jpg",
                    "source": "yt-direct",
                }

    # 3. Fallback: Strict JioSaavn 320kbps match (high artist + title + duration verification)
    if title and not skipSaavn and not is_yt_edit:
        saavn_res = await _find_direct_saavn_match(title, artist, duration)
        if saavn_res and saavn_res.get("directUrl"):
            return {
                "mode": "direct",
                "directUrl": saavn_res["directUrl"],
                "fallbackUrl": saavn_res.get("fallbackUrl", ""),
                "thumbnail": saavn_res.get("thumbnail", ""),
                "language": saavn_res.get("language", ""),
                "source": "saavn",
            }

    # 4. Fallback: Strict SoundCloud Progressive MP3 (indie / underground tracks)
    if title:
        sc_res = await _find_soundcloud_match(title, artist, duration)
        if sc_res and sc_res.get("directUrl"):
            return {
                "mode": "direct",
                "directUrl": sc_res["directUrl"],
                "fallbackUrl": "",
                "thumbnail": sc_res.get("thumbnail", ""),
                "source": "soundcloud",
            }

    # 5. Final fallback: YouTube IFrame on exact videoId
    if resolved_yt_id and len(resolved_yt_id) == 11:
        return {"mode": "iframe", "videoId": resolved_yt_id, "source": "iframe"}

    raise HTTPException(status_code=404, detail="No playable stream found")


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
