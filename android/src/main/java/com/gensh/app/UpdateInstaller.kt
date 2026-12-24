package com.gensh.app

import android.app.DownloadManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import java.io.File

/** Downloads the update APK and launches the system installer when it lands. */
class UpdateInstaller : BroadcastReceiver() {
    companion object {
        const val APK_NAME = "gensh-update.apk"

        fun apkFile(ctx: Context): File {
            val d = File(ctx.getExternalFilesDir(null), "updates")
            if (!d.exists()) d.mkdirs()
            return File(d, APK_NAME)
        }

        fun start(ctx: Context, url: String) {
            try {
                val f = apkFile(ctx)
                if (f.exists()) f.delete()
                val dm = ctx.getSystemService(Context.DOWNLOAD_SERVICE) as? DownloadManager ?: return
                val req = DownloadManager.Request(Uri.parse(url))
                    .setTitle("Gensh")
                    .setDescription("جاري تحميل التحديث")
                    .setMimeType("application/vnd.android.package-archive")
                    .setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                    .setDestinationUri(Uri.fromFile(f))
                val id = dm.enqueue(req)
                ctx.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE).edit()
                    .putLong(GenshNotify.KEY_DLID, id).apply()
            } catch (_: Exception) {
            }
        }

        fun install(ctx: Context) {
            try {
                if (Build.VERSION.SDK_INT >= 26 && !ctx.packageManager.canRequestPackageInstalls()) {
                    val s = Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + ctx.packageName))
                    s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                    ctx.startActivity(s)
                    return
                }
                val uri = Uri.parse("content://" + ctx.packageName + ".files/" + APK_NAME)
                val i = Intent(Intent.ACTION_VIEW)
                i.setDataAndType(uri, "application/vnd.android.package-archive")
                i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_GRANT_READ_URI_PERMISSION)
                ctx.startActivity(i)
            } catch (_: Exception) {
            }
        }
    }

    override fun onReceive(context: Context, intent: Intent?) {
        try {
            if (intent == null || DownloadManager.ACTION_DOWNLOAD_COMPLETE != intent.action) return
            val id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L)
            val sp = context.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE)
            val want = sp.getLong(GenshNotify.KEY_DLID, -1L)
            if (want > 0 && id != want) return
            if (!apkFile(context).exists()) return
            install(context)
        } catch (_: Exception) {
        }
    }
}
