package com.encore.squadbeats

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

class SquadBeatsWidgetProvider : AppWidgetProvider() {

    companion object {
        const val ACTION_CMD = "com.encore.squadbeats.WIDGET_ACTION"
        const val EXTRA_CMD = "widget_cmd"

        fun refreshAll(context: Context) {
            val mgr = AppWidgetManager.getInstance(context)
            val ids = mgr.getAppWidgetIds(ComponentName(context, SquadBeatsWidgetProvider::class.java))
            ids.forEach { updateWidget(context, mgr, it) }
        }

        private fun updateWidget(context: Context, mgr: AppWidgetManager, widgetId: Int) {
            val prefs = context.getSharedPreferences("squad_beats_prefs", Context.MODE_PRIVATE)
            val title = prefs.getString("np_title", "READY TO PLAY") ?: "READY TO PLAY"
            val artist = prefs.getString("np_artist", "Tap to launch local player") ?: "Tap to launch"
            val isPlaying = prefs.getBoolean("np_playing", false)

            val views = RemoteViews(context.packageName, R.layout.widget_player)
            views.setTextViewText(R.id.widget_title, title)
            views.setTextViewText(R.id.widget_artist, artist)
            views.setTextViewText(R.id.btn_play_pause, if (isPlaying) "PAUSE" else "PLAY")

            views.setOnClickPendingIntent(R.id.widget_root, launchPending(context, "open", 10))
            views.setOnClickPendingIntent(R.id.btn_prev, launchPending(context, "prev", 11))
            views.setOnClickPendingIntent(R.id.btn_play_pause, launchPending(context, "toggle", 12))
            views.setOnClickPendingIntent(R.id.btn_next, launchPending(context, "next", 13))

            mgr.updateAppWidget(widgetId, views)
        }

        private fun launchPending(context: Context, cmd: String, reqCode: Int): PendingIntent {
            val intent = Intent(context, MainActivity::class.java).apply {
                action = ACTION_CMD
                putExtra(EXTRA_CMD, cmd)
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            }
            return PendingIntent.getActivity(
                context,
                reqCode,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
        }
    }

    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        appWidgetIds.forEach { updateWidget(context, appWidgetManager, it) }
    }
}
