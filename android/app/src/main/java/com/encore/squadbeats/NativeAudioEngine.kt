package com.encore.squadbeats

import android.content.Context
import android.media.AudioAttributes
import android.media.MediaPlayer
import android.os.Handler
import android.os.Looper
import android.util.Log
import java.io.File
import java.io.FileInputStream

class NativeAudioEngine(
    private val context: Context,
    private val onStateChanged: (playing: Boolean, positionSec: Int, durationSec: Int, statusText: String) -> Unit,
    private val onTrackEnded: () -> Unit,
    private val onError: (String) -> Unit
) {
    companion object {
        private const val TAG = "SquadAudioEngine"
    }

    private var player: MediaPlayer? = null
    private var prepared = false
    private val mainHandler = Handler(Looper.getMainLooper())

    private val progressTicker = object : Runnable {
        override fun run() {
            val mp = player
            if (mp != null && prepared) {
                try {
                    val pos = (mp.currentPosition / 1000).coerceAtLeast(0)
                    val dur = (mp.duration / 1000).coerceAtLeast(0)
                    onStateChanged(mp.isPlaying, pos, dur, if (mp.isPlaying) "PLAYING" else "PAUSED")
                } catch (_: Exception) {}
            }
            mainHandler.postDelayed(this, 500)
        }
    }

    init {
        mainHandler.post(progressTicker)
    }

    @Synchronized
    fun playUrl(
        url: String,
        headers: Map<String, String> = emptyMap(),
        onPlaybackFailed: (() -> Unit)? = null
    ) {
        releasePlayer()
        prepared = false
        onStateChanged(false, 0, 0, "BUFFERING AUDIO...")

        try {
            val mp = MediaPlayer().apply {
                setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                        .build()
                )
                setOnPreparedListener { readyPlayer ->
                    prepared = true
                    readyPlayer.start()
                    val dur = (readyPlayer.duration / 1000).coerceAtLeast(0)
                    onStateChanged(true, 0, dur, "PLAYING")
                }
                setOnCompletionListener {
                    prepared = false
                    onStateChanged(false, 0, 0, "ENDED")
                    onTrackEnded()
                }
                setOnErrorListener { _, what, extra ->
                    Log.e(TAG, "MediaPlayer error what=$what extra=$extra url=$url")
                    prepared = false
                    if (onPlaybackFailed != null) {
                        onPlaybackFailed.invoke()
                    } else {
                        onError("Audio error ($what/$extra)")
                    }
                    true
                }
            }

            if (url.startsWith("http://") || url.startsWith("https://")) {
                if (headers.isNotEmpty()) {
                    mp.setDataSource(context, android.net.Uri.parse(url), headers)
                } else {
                    mp.setDataSource(url)
                }
            } else {
                val file = File(url)
                FileInputStream(file).use { fis ->
                    mp.setDataSource(fis.fd)
                }
            }

            player = mp
            mp.prepareAsync()
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start MediaPlayer", e)
            if (onPlaybackFailed != null) {
                onPlaybackFailed.invoke()
            } else {
                onError(e.message ?: "Failed to load audio")
            }
        }
    }

    @Synchronized
    fun togglePlayPause(): Boolean {
        val mp = player ?: return false
        if (!prepared) return false
        return try {
            if (mp.isPlaying) {
                mp.pause()
                val pos = (mp.currentPosition / 1000).coerceAtLeast(0)
                val dur = (mp.duration / 1000).coerceAtLeast(0)
                onStateChanged(false, pos, dur, "PAUSED")
                false
            } else {
                mp.start()
                val pos = (mp.currentPosition / 1000).coerceAtLeast(0)
                val dur = (mp.duration / 1000).coerceAtLeast(0)
                onStateChanged(true, pos, dur, "PLAYING")
                true
            }
        } catch (_: Exception) {
            false
        }
    }

    @Synchronized
    fun seekToSeconds(sec: Int) {
        val mp = player ?: return
        if (!prepared) return
        try {
            mp.seekTo((sec * 1000).coerceAtLeast(0))
        } catch (_: Exception) {}
    }

    @Synchronized
    fun releasePlayer() {
        try {
            player?.reset()
            player?.release()
        } catch (_: Exception) {}
        player = null
        prepared = false
    }

    fun destroy() {
        mainHandler.removeCallbacks(progressTicker)
        releasePlayer()
    }
}
