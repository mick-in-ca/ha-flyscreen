package io.github.mickinca.flyscreen

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.BatteryManager
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.webkit.WebView
import kotlin.math.abs

/**
 * Collects versions and live sensor readings (proximity, ambient light, battery)
 * and notifies the panel page with throttling so HA's recorder is not flooded.
 */
class DeviceReporter(
    private val context: Context,
    private val onReadingsChanged: () -> Unit,
) : SensorEventListener {
    private val sensorManager = context.getSystemService(Context.SENSOR_SERVICE) as? SensorManager
    private val proximitySensor = sensorManager?.getDefaultSensor(Sensor.TYPE_PROXIMITY)
    private val lightSensor = sensorManager?.getDefaultSensor(Sensor.TYPE_LIGHT)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val readings = LinkedHashMap<String, PairingProtocol.DeviceReading>()

    private var webviewVersion: String = "unknown"
    private var active = false
    private var notifyScheduled = false
    private var lastNotifyMs = 0L
    private var lastBatteryLevel: Double? = null
    private var lastLightValue: Double? = null

    private val notifyRunnable = Runnable {
        notifyScheduled = false
        lastNotifyMs = System.nanoTime() / 1_000_000L
        onReadingsChanged()
    }

    private val batteryReceiver = object : BroadcastReceiver() {
        override fun onReceive(ctx: Context?, intent: Intent?) {
            if (intent == null) return
            updateBattery(intent)
        }
    }

    fun start(webView: WebView) {
        webviewVersion = detectWebViewVersion(webView)
        if (active) return
        active = true
        proximitySensor?.let {
            sensorManager?.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL)
        }
        lightSensor?.let {
            sensorManager?.registerListener(this, it, SensorManager.SENSOR_DELAY_NORMAL)
        }
        val sticky = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            context.registerReceiver(
                batteryReceiver,
                IntentFilter(Intent.ACTION_BATTERY_CHANGED),
                Context.RECEIVER_NOT_EXPORTED,
            )
        } else {
            context.registerReceiver(batteryReceiver, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        }
        if (sticky != null) {
            updateBattery(sticky, notify = false)
        }
    }

    fun stop() {
        if (!active) return
        active = false
        sensorManager?.unregisterListener(this)
        try {
            context.unregisterReceiver(batteryReceiver)
        } catch (_: IllegalArgumentException) {
        }
        mainHandler.removeCallbacks(notifyRunnable)
        notifyScheduled = false
    }

    @Synchronized
    fun toJson(): String = PairingProtocol.buildDeviceJson(
        appVersion = BuildConfig.VERSION_NAME,
        webviewVersion = webviewVersion,
        osVersion = Build.VERSION.RELEASE ?: "unknown",
        readings = LinkedHashMap(readings),
    )

    override fun onSensorChanged(event: SensorEvent?) {
        if (event == null || event.values.isEmpty()) return
        val value = event.values[0].toDouble()
        if (!value.isFinite()) return

        when (event.sensor.type) {
            Sensor.TYPE_PROXIMITY -> {
                val previous = synchronized(this) { readings["proximity"]?.value }
                if (previous != null && previous == value) return
                synchronized(this) {
                    readings["proximity"] = PairingProtocol.DeviceReading("Proximity", value, "cm")
                }
                scheduleNotify(PROXIMITY_MIN_INTERVAL_MS)
            }
            Sensor.TYPE_LIGHT -> {
                val prev = lastLightValue
                if (prev != null && abs(value - prev) < maxOf(2.0, prev * 0.05)) return
                lastLightValue = value
                synchronized(this) {
                    readings["light"] = PairingProtocol.DeviceReading("Light", value, "lx")
                }
                scheduleNotify(OTHER_MIN_INTERVAL_MS)
            }
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit

    private fun updateBattery(intent: Intent, notify: Boolean = true) {
        val level = intent.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
        val scale = intent.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
        if (level < 0 || scale <= 0) return
        val percent = ((level * 100.0) / scale).coerceIn(0.0, 100.0)
        val rounded = kotlin.math.round(percent)
        if (lastBatteryLevel == rounded) return
        lastBatteryLevel = rounded
        synchronized(this) {
            readings["battery"] = PairingProtocol.DeviceReading("Battery", rounded, "%")
        }
        if (notify) {
            scheduleNotify(OTHER_MIN_INTERVAL_MS)
        }
    }

    private fun scheduleNotify(minIntervalMs: Long) {
        if (!active || notifyScheduled) return
        val now = System.nanoTime() / 1_000_000L
        val elapsed = (now - lastNotifyMs).coerceAtLeast(0L)
        val delay = (minIntervalMs - elapsed).coerceAtLeast(0L)
        notifyScheduled = true
        mainHandler.postDelayed(notifyRunnable, delay)
    }

    private fun detectWebViewVersion(webView: WebView): String {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            WebView.getCurrentWebViewPackage()?.versionName?.let {
                if (it.isNotBlank()) return it
            }
        }
        val ua = webView.settings.userAgentString ?: return "unknown"
        val match = CHROME_VERSION_REGEX.find(ua)
        return match?.groupValues?.get(1) ?: "unknown"
    }

    companion object {
        private const val PROXIMITY_MIN_INTERVAL_MS = 250L
        private const val OTHER_MIN_INTERVAL_MS = 2_000L
        private val CHROME_VERSION_REGEX = Regex("""Chrome/([0-9.]+)""")
    }
}
