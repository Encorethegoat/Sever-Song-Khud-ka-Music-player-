package com.encore.squadbeats

import android.content.Context
import android.webkit.JavascriptInterface
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

class WidgetSyncBridge(
    private val context: Context,
    private val audioEngine: NativeAudioEngine,
    private val onStatus: (String) -> Unit,
    private val onAudioError: (String) -> Unit
) {
    private val ioScope = CoroutineScope(Dispatchers.IO)

    @JavascriptInterface
    fun playVideoId(videoId: String) {
        ioScope.launch {
            try {
                val srv = LocalServerService.serverInstance
                    ?: throw IllegalStateException("Local server starting up...")
                onStatus("RESOLVING TRACK...")
                val (targetUrl, headers) = srv.resolvePlayableTarget(videoId)

                val isRemoteProxy = targetUrl.startsWith("http://") || targetUrl.startsWith("https://")
                audioEngine.playUrl(
                    url = targetUrl,
                    headers = headers,
                    onPlaybackFailed = if (isRemoteProxy) {
                        {
                            // Automatic fallback: download to local cache and play directly from disk
                            ioScope.launch {
                                try {
                                    onStatus("CACHING LOCALLY...")
                                    val localPath = srv.downloadToCachePublic(videoId)
                                    audioEngine.playUrl(localPath, emptyMap(), null)
                                } catch (e: Exception) {
                                    onAudioError(e.message ?: "Local cache playback failed")
                                }
                            }
                        }
                    } else null
                )
            } catch (e: Exception) {
                onAudioError(e.message ?: "Could not load track")
            }
        }
    }

    @JavascriptInterface
    fun prefetchVideoId(videoId: String) {
        if (videoId.isBlank()) return
        ioScope.launch {
            LocalServerService.serverInstance?.prefetch(videoId)
        }
    }

    @JavascriptInterface
    fun toggleNativePlay(): Boolean {
        return audioEngine.togglePlayPause()
    }

    @JavascriptInterface
    fun seekNative(seconds: Int) {
        audioEngine.seekToSeconds(seconds)
    }

    @JavascriptInterface
    fun stopNative() {
        audioEngine.releasePlayer()
    }

    @JavascriptInterface
    fun syncNowPlaying(title: String, artist: String, isPlaying: Boolean) {
        val prefs = context.getSharedPreferences("squad_beats_prefs", Context.MODE_PRIVATE)
        prefs.edit()
            .putString("np_title", title)
            .putString("np_artist", artist)
            .putBoolean("np_playing", isPlaying)
            .apply()
        SquadBeatsWidgetProvider.refreshAll(context)
    }

    @JavascriptInterface
    fun syncTopArtist(artistName: String, loveScore: Int, tierLabel: String) {
        val prefs = context.getSharedPreferences("squad_beats_prefs", Context.MODE_PRIVATE)
        prefs.edit()
            .putString("love_artist", artistName)
            .putInt("love_score", loveScore)
            .putString("love_tier", tierLabel)
            .apply()
        SquadLoveWidgetProvider.refreshAll(context)
    }
}
