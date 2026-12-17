package com.encore.squadbeats

import android.app.PendingIntent
import android.appwidget.AppWidgetManager
import android.appwidget.AppWidgetProvider
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.widget.RemoteViews

class SquadLoveWidgetProvider : AppWidgetProvider() {

    companion object {
        fun refreshAll(context: Context) {
            val mgr = AppWidgetManager.getInstance(context)
            val ids = mgr.getAppWidgetIds(ComponentName(context, SquadLoveWidgetProvider::class.java))
            ids.forEach { updateWidget(context, mgr, it) }
        }

        private fun updateWidget(context: Context, mgr: AppWidgetManager, widgetId: Int) {
            val prefs = context.getSharedPreferences("squad_beats_prefs", Context.MODE_PRIVATE)
            val artist = prefs.getString("love_artist", "PLAY TO ANALYZE") ?: "PLAY TO ANALYZE"
            val score = prefs.getInt("love_score", 0)
            val tier = prefs.getString("love_tier", "OPEN ANALYZER") ?: "OPEN ANALYZER"

            val views = RemoteViews(context.packageName, R.layout.widget_love)
            views.setTextViewText(R.id.love_score_value, "$score%")
            views.setTextViewText(R.id.love_artist_name, artist.uppercase())
            views.setTextViewText(R.id.love_tier_badge, tier.uppercase())

            val intent = Intent(context, MainActivity::class.java).apply {
                action = SquadBeatsWidgetProvider.ACTION_CMD
                putExtra(SquadBeatsWidgetProvider.EXTRA_CMD, "open_artists")
                flags = Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_SINGLE_TOP
            }
            val pi = PendingIntent.getActivity(
                context,
                21,
                intent,
                PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            )
            views.setOnClickPendingIntent(R.id.love_widget_root, pi)
            mgr.updateAppWidget(widgetId, views)
        }
    }

    override fun onUpdate(context: Context, appWidgetManager: AppWidgetManager, appWidgetIds: IntArray) {
        appWidgetIds.forEach { updateWidget(context, appWidgetManager, it) }
    }
}
