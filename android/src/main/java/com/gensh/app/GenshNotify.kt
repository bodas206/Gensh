package com.gensh.app

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.graphics.Color
import android.os.Build

/** Shared notification helper: Gensh channel + branded status-bar icon. */
object GenshNotify {
    const val CHANNEL = "gensh_updates"
    const val PREFS = "gensh_notify"
    const val KEY_SEEN = "seen" // unix seconds, aligned with web localStorage
    const val KEY_DLID = "dl_id"
    private val ACCENT = Color.rgb(255, 61, 127)

    fun ensureChannel(ctx: Context) {
        if (Build.VERSION.SDK_INT < 26) return
        val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
        if (nm.getNotificationChannel(CHANNEL) != null) return
        val ch = NotificationChannel(CHANNEL, "إضافات جديدة", NotificationManager.IMPORTANCE_DEFAULT)
        ch.setShowBadge(true)
        ch.enableLights(true)
        ch.lightColor = ACCENT
        nm.createNotificationChannel(ch)
    }

    fun post(ctx: Context, id: Int, title: String?, body: String?, big: String? = null) {
        try {
            val nm = ctx.getSystemService(Context.NOTIFICATION_SERVICE) as? NotificationManager ?: return
            ensureChannel(ctx)
            val it = Intent(ctx, MainActivity::class.java)
                .setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP or Intent.FLAG_ACTIVITY_CLEAR_TOP)
            val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
            val pi = PendingIntent.getActivity(ctx, 0, it, flags)
            val builder = if (Build.VERSION.SDK_INT >= 26) Notification.Builder(ctx, CHANNEL)
            else @Suppress("DEPRECATION") Notification.Builder(ctx)
            builder.setSmallIcon(R.drawable.ic_stat_gensh)
                .setContentTitle(title ?: "Gensh")
                .setContentText(body ?: "")
                .setAutoCancel(true)
                .setContentIntent(pi)
                .setColor(ACCENT)
            if (!big.isNullOrEmpty()) builder.setStyle(Notification.BigTextStyle().bigText(big))
            nm.notify(id, builder.build())
        } catch (_: Exception) {
        }
    }
}
