package io.github.mickinca.flyscreen

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Starts Flyscreen automatically after a reboot, only when the tablet is already paired.
 * Note: Android 10+ restricts background activity launches on BOOT_COMPLETED without
 * overlay permission; this targets Android 6–9 wall tablets directly.
 */
class BootReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent?) {
        val action = intent?.action ?: return
        if (action != Intent.ACTION_BOOT_COMPLETED && action != "android.intent.action.QUICKBOOT_POWERON") {
            return
        }
        if (PanelStore(context).loadPairing() == null) return
        val launch = Intent(context, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TOP)
        }
        context.startActivity(launch)
    }
}
