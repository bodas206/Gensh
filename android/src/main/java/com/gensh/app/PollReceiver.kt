package com.gensh.app

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.SystemClock
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.net.HttpURLConnection
import java.net.URL

/** Background new-release poller: works while the app is closed (AlarmManager + goAsync). */
class PollReceiver : BroadcastReceiver() {
    companion object {
        const val INTERVAL = 15 * 60 * 1000L // 15 minutes (doze-friendly)
        const val NOTIF_ID = 1001

        fun schedule(ctx: Context) {
            try {
                val am = ctx.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
                val it = Intent(ctx, PollReceiver::class.java).setAction("com.gensh.app.POLL")
                val flags = PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE
                val pi = PendingIntent.getBroadcast(ctx, 42, it, flags)
                val at = SystemClock.elapsedRealtime() + INTERVAL
                am.setAndAllowWhileIdle(AlarmManager.ELAPSED_REALTIME_WAKEUP, at, pi)
            } catch (_: Exception) {
            }
        }

        fun baseUrl(ctx: Context): String {
            try {
                ctx.assets.open("server.txt").use { input ->
                    BufferedReader(InputStreamReader(input, "UTF-8")).readLine()?.let { raw ->
                        val line = raw.replace("\uFEFF", "").trim()
                        if (line.startsWith("http://") || line.startsWith("https://")) {
                            return if (line.endsWith("/")) line else "$line/"
                        }
                    }
                }
            } catch (_: Exception) {
            }
            return MainActivity.DEFAULT_HOME
        }

        fun http(url: String): String? {
            val c = URL(url).openConnection() as HttpURLConnection
            c.connectTimeout = 8000
            c.readTimeout = 10000
            c.setRequestProperty("Accept", "application/json")
            try {
                val code = c.responseCode
                if (code < 200 || code >= 300) return null
                val sb = StringBuilder()
                c.inputStream.use { input ->
                    BufferedReader(InputStreamReader(input, "UTF-8")).forEachLine { sb.append(it) }
                }
                return sb.toString()
            } finally {
                c.disconnect()
            }
        }

        fun poll(app: Context) {
            val sp = app.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE)
            val seen = sp.getLong(GenshNotify.KEY_SEEN, 0L)
            var base = sp.getString("base", null)
            if (base.isNullOrEmpty()) base = baseUrl(app)
            val raw = http(base + "api/updates?since=$seen") ?: return
            val d = JSONObject(raw)
            val now = d.optDouble("now", System.currentTimeMillis() / 1000.0).toLong()
            if (seen <= 0L) {
                // first run after install: baseline = now, never notify about the old catalog
                sp.edit().putLong(GenshNotify.KEY_SEEN, now).apply()
                return
            }
            val total = d.optInt("total", 0)
            val items = d.optJSONArray("items")
            if (total > 0 && items != null && items.length() > 0) {
                if (!MainActivity.foreground) {
                    val big = StringBuilder()
                    for (i in 0 until minOf(items.length(), 6)) {
                        val it = items.optJSONObject(i) ?: continue
                        if (big.isNotEmpty()) big.append("\n")
                        big.append("• ").append(it.optString("title", ""))
                    }
                    val first = items.optJSONObject(0)?.optString("title", "") ?: ""
                    val body = if (total > 1) "$first و${total - 1} جديد تاني" else first
                    GenshNotify.post(app, NOTIF_ID, "Gensh · وصل جديد", "وصل جديد: $body", big.toString())
                }
                sp.edit().putLong(GenshNotify.KEY_SEEN, now).apply()
            }
        }
    }

    override fun onReceive(context: Context, intent: Intent?) {
        val pr = goAsync()
        val app = context.applicationContext
        Thread({
            try {
                poll(app)
            } catch (_: Exception) {
            } finally {
                schedule(app)
                try {
                    pr.finish()
                } catch (_: Exception) {
                }
            }
        }, "gensh-poll").start()
    }
}
