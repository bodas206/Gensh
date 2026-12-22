package com.gensh.app;

import android.app.DownloadManager;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;

import java.io.File;

/** Downloads the update APK and launches the system installer when it lands. */
public class UpdateInstaller extends BroadcastReceiver {
    static final String APK_NAME = "gensh-update.apk";

    static File apkFile(Context ctx) {
        File d = new File(ctx.getExternalFilesDir(null), "updates");
        if (!d.exists()) d.mkdirs();
        return new File(d, APK_NAME);
    }

    static void start(Context ctx, String url) {
        try {
            File f = apkFile(ctx);
            if (f.exists()) f.delete();
            DownloadManager dm = (DownloadManager) ctx.getSystemService(Context.DOWNLOAD_SERVICE);
            if (dm == null) return;
            DownloadManager.Request req = new DownloadManager.Request(Uri.parse(url));
            req.setTitle("Gensh " + MainActivity.VERSION_NAME);
            req.setDescription("جاري تحميل التحديث");
            req.setMimeType("application/vnd.android.package-archive");
            req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            req.setDestinationUri(Uri.fromFile(f));
            long id = dm.enqueue(req);
            SharedPreferences sp = ctx.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE);
            sp.edit().putLong(GenshNotify.KEY_DLID, id).apply();
        } catch (Exception ignored) {
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        try {
            if (intent == null || !DownloadManager.ACTION_DOWNLOAD_COMPLETE.equals(intent.getAction())) return;
            long id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1L);
            SharedPreferences sp = context.getSharedPreferences(GenshNotify.PREFS, Context.MODE_PRIVATE);
            long want = sp.getLong(GenshNotify.KEY_DLID, -1L);
            if (want > 0 && id != want) return;
            if (!apkFile(context).exists()) return;
            install(context);
        } catch (Exception ignored) {
        }
    }

    static void install(Context ctx) {
        try {
            if (Build.VERSION.SDK_INT >= 26 && !ctx.getPackageManager().canRequestPackageInstalls()) {
                Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                        Uri.parse("package:" + ctx.getPackageName()));
                s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                ctx.startActivity(s);
                return;
            }
            Uri uri = Uri.parse("content://com.gensh.app.files/" + APK_NAME);
            Intent i = new Intent(Intent.ACTION_VIEW);
            i.setDataAndType(uri, "application/vnd.android.package-archive");
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            ctx.startActivity(i);
        } catch (Exception ignored) {
        }
    }
}
