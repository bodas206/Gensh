package com.gensh.app

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/** Re-arm the release poller after reboot or app update. */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        try {
            PollReceiver.schedule(context)
        } catch (_: Exception) {
        }
    }
}
