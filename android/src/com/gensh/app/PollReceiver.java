package com.gensh.app;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;

/** Background new-release poller: works while the app is closed (AlarmManager + goAsync). */
public class PollReceiver extends BroadcastReceiver {
    static final long INTERVAL = 15 * 60 * 1000L; // 15 minutes (doze-friendly)
    static final int NOTIF_ID = 1001;

    static void schedule(Context ctx) {
        try {
            AlarmManager am = (AlarmManager) ctx.getSystemService(Context.ALARM_SERVICE);
            if (am == null) return;
            Intent it = new Intent(ctx, PollReceiver.class).setAction("com.gensh.app.POLL");
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 23) flags |= PendingIntent.FLAG_IMMUTABLE;
            PendingIntent pi = PendingIntent.getBroadcast(ctx, 42, it, flags);
            long at = SystemClock.elapsedRealtime() + INTERVAL;
            if (Build.VERSION.SDK_INT >= 23) am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, pi);
            else am.set(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, pi);
        } catch (Exception ignored) {
        }
    }

    static String baseUrl(Context ctx) {
        try (BufferedReader br = new BufferedReader(new InputStreamReader(ctx.getAssets().open("server.txt"), "UTF-8"))) {
            String line = br.readLine();
            if (line != null) {
                line = line.replace("\uFEFF", "").trim();
                if (line.startsWith("http://") || line.startsWith("https://")) return line.endsWith("/") ? line : line + "/";
            }
        } catch (Exception ignored) {
        }
        return "http://127.0.0.1:8770/";
    }

    static String http(String url) throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(10000);
        c.setRequestProperty("Accept", "application/json");
        try {
            int code = c.getResponseCode();
            if (code < 200 || code >= 300) return null;
            StringBuilder sb = new StringBuilder();
            try (InputStream in = c.getInputStream();
                 BufferedReader br = new BufferedReader(new InputStreamReader(in, "UTF-8"))) {
                String line;
                while ((line = br.readLine()) != null) sb.append(line);
            }
            return sb.toString();
        } finally {
            c.disconnect();
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        final PendingResult pr = goAsync();
        final Context app = context.getApplicationContext();
        new Thread(new Runnable() {
            public void run() {
                try {
                    poll(app);
                } catch (Exception ignored) {
                } finally {
                    schedule(app);
                    try { pr.finish(); } catch (Exception ignored) {}
                }
            }
        }, "gensh-poll").start();
    }

    static void poll(Context app) throws Exception {
        SharedPreferences sp = app.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE);
        long seen = sp.getLong(GenshNotify.KEY_SEEN, 0L);
        String base = sp.getString("base", null);
        if (base == null || base.isEmpty()) base = baseUrl(app);
        String raw = http(base + "api/updates?since=" + seen);
        if (raw == null) return;
        JSONObject d = new JSONObject(raw);
        long now = (long) d.optDouble("now", System.currentTimeMillis() / 1000.0);
        if (seen <= 0L) {
            // first run after install: baseline = now, never notify about the old catalog
            sp.edit().putLong(GenshNotify.KEY_SEEN, now).apply();
            return;
        }
        int total = d.optInt("total", 0);
        JSONArray items = d.optJSONArray("items");
        if (total > 0 && items != null && items.length() > 0) {
            if (!MainActivity.foreground) {
                StringBuilder big = new StringBuilder();
                for (int i = 0; i < items.length() && i < 6; i++) {
                    JSONObject it = items.optJSONObject(i);
                    if (it == null) continue;
                    if (big.length() > 0) big.append("\n");
                    big.append("• ").append(it.optString("title", ""));
                }
                String first = items.optJSONObject(0) != null ? items.optJSONObject(0).optString("title", "") : "";
                String body = total > 1 ? first + " و" + (total - 1) + " جديد تاني" : first;
                GenshNotify.post(app, NOTIF_ID, "Gensh · وصل جديد", "وصل جديد: " + body, big.toString());
            }
            sp.edit().putLong(GenshNotify.KEY_SEEN, now).apply();
        }
    }
}
