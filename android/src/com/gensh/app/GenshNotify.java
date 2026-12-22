package com.gensh.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.graphics.Color;
import android.os.Build;

/** Shared notification helper: Gensh channel + green G status-bar icon. */
class GenshNotify {
    static final String CHANNEL = "gensh_updates";
    static final String PREFS = "gensh_notify";
    static final String KEY_SEEN = "seen";      // unix seconds, aligned with web localStorage
    static final String KEY_DLID = "dl_id";

    static void ensureChannel(Context ctx) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
        if (nm == null || nm.getNotificationChannel(CHANNEL) != null) return;
        NotificationChannel ch = new NotificationChannel(CHANNEL, "إضافات جديدة", NotificationManager.IMPORTANCE_DEFAULT);
        ch.setShowBadge(true);
        ch.enableLights(true);
        ch.setLightColor(Color.rgb(48, 209, 88));
        nm.createNotificationChannel(ch);
    }

    static void post(Context ctx, int id, String title, String body, String big) {
        try {
            NotificationManager nm = (NotificationManager) ctx.getSystemService(Context.NOTIFICATION_SERVICE);
            if (nm == null) return;
            ensureChannel(ctx);
            Intent it = new Intent(ctx, MainActivity.class);
            it.setFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getActivity(ctx, 0, it, flags);
            Notification.Builder b;
            if (Build.VERSION.SDK_INT >= 26) b = new Notification.Builder(ctx, CHANNEL);
            else b = new Notification.Builder(ctx);
            b.setSmallIcon(R.drawable.ic_stat_gensh)
                    .setContentTitle(title == null ? "Gensh" : title)
                    .setContentText(body == null ? "" : body)
                    .setAutoCancel(true)
                    .setContentIntent(pi)
                    .setColor(Color.rgb(48, 209, 88));
            if (big != null && big.length() > 0) b.setStyle(new Notification.BigTextStyle().bigText(big));
            nm.notify(id, b.build());
        } catch (Exception ignored) {
        }
    }
}
