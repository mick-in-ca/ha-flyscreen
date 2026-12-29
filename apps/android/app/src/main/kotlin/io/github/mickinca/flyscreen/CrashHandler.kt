package io.github.mickinca.flyscreen

import android.app.AlarmManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent

/**
 * Restarts the panel after an unexpected crash, with a cooldown to avoid crash loops.
 */
object CrashHandler {
    private const val PREFS = "flyscreen_crash"
    private const val KEY_LAST_CRASH_MS = "last_crash_ms"
    private const val COOLDOWN_MS = 15_000L
    private const val RESTART_DELAY_MS = 2_000L
    private var installed = false

    @Synchronized
    fun install(context: Context) {
        if (installed) return
        installed = true
        val appContext = context.applicationContext
        val previous = Thread.getDefaultUncaughtExceptionHandler()
        Thread.setDefaultUncaughtExceptionHandler { thread, throwable ->
            try {
                scheduleRestartIfCooledDown(appContext)
            } catch (_: Exception) {
            }
            previous?.uncaughtException(thread, throwable)
        }
    }

    private fun scheduleRestartIfCooledDown(context: Context) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val now = System.currentTimeMillis()
        val last = prefs.getLong(KEY_LAST_CRASH_MS, 0L)
        if (last > 0L && now - last < COOLDOWN_MS) return
        prefs.edit().putLong(KEY_LAST_CRASH_MS, now).commit()

        val intent = Intent(context, MainActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_CLEAR_TASK)
        }
        val pending = PendingIntent.getActivity(
            context,
            1,
            intent,
            PendingIntent.FLAG_ONE_SHOT or PendingIntent.FLAG_IMMUTABLE,
        )
        val alarm = context.getSystemService(Context.ALARM_SERVICE) as? AlarmManager ?: return
        alarm.set(AlarmManager.RTC, now + RESTART_DELAY_MS, pending)
    }
}
