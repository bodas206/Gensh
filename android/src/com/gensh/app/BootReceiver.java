package com.gensh.app;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;

/** Re-arm the release poller after reboot or app update. */
public class BootReceiver extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        try { PollReceiver.schedule(context); } catch (Exception ignored) {}
    }
}
