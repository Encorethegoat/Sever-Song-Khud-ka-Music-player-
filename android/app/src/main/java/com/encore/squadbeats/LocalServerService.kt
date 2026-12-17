package com.encore.squadbeats

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.os.PowerManager
import android.util.Log
import androidx.core.app.NotificationCompat
import com.yausername.youtubedl_android.YoutubeDL
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch

class LocalServerService : Service() {

    companion object {
        const val CHANNEL_ID = "squad_beats_local_server"
        const val NOTIF_ID = 101
        private const val TAG = "LocalServerService"

        @Volatile
        var serverInstance: LocalMusicServer? = null
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.IO)
    private var wakeLock: PowerManager.WakeLock? = null

    override fun onCreate() {
        super.onCreate()
        createNotificationChannel()
        startForeground(NOTIF_ID, buildNotification("Local audio engine active on 127.0.0.1:8000"))

        val pm = getSystemService(Context.POWER_SERVICE) as PowerManager
        wakeLock = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "SquadBeats::LocalServerLock").apply {
            setReferenceCounted(false)
            acquire(6 * 60 * 60 * 1000L)
        }

        val localServer = LocalMusicServer(applicationContext, 8000)
        serverInstance = localServer
        try {
            localServer.start(60000, false)
        } catch (e: Exception) {
            Log.e(TAG, "Failed to start local NanoHTTPD server", e)
        }

        scope.launch {
            try {
                YoutubeDL.getInstance().init(applicationContext)
                localServer.engineReady = true
                Log.i(TAG, "youtubedl-android initialized locally")
                // Silently update yt-dlp nightly in background so fallback extractor stays fresh
                try {
                    YoutubeDL.getInstance().updateYoutubeDL(applicationContext, YoutubeDL.UpdateChannel.NIGHTLY)
                } catch (_: Exception) {}
            } catch (e: Exception) {
                Log.e(TAG, "Failed to initialize youtubedl-android", e)
            }
        }
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        return START_STICKY
    }

    override fun onDestroy() {
        serverInstance?.stop()
        serverInstance = null
        wakeLock?.let { if (it.isHeld) it.release() }
        scope.cancel()
        super.onDestroy()
    }

    override fun onBind(intent: Intent?): IBinder? = null

    private fun createNotificationChannel() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            val channel = NotificationChannel(
                CHANNEL_ID,
                "Squad Beats Local Server",
                NotificationManager.IMPORTANCE_LOW
            ).apply {
                description = "Keeps your on-device ad-free music server running in the background"
            }
            val nm = getSystemService(NotificationManager::class.java)
            nm.createNotificationChannel(channel)
        }
    }

    private fun buildNotification(text: String): Notification {
        val openIntent = PendingIntent.getActivity(
            this,
            0,
            Intent(this, MainActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT
        )
        return NotificationCompat.Builder(this, CHANNEL_ID)
            .setContentTitle("SQUAD BEATS • LOCAL ENGINE")
            .setContentText(text)
            .setSmallIcon(R.mipmap.ic_launcher)
            .setOngoing(true)
            .setContentIntent(openIntent)
            .build()
    }
}
