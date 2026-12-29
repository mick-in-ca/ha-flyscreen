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
    private val allSensors: List<Sensor> = sensorManager?.getSensorList(Sensor.TYPE_ALL).orEmpty()
    private val proximitySensor: Sensor? = findSensor(Sensor.TYPE_PROXIMITY)
    private val lightSensor: Sensor? = findSensor(Sensor.TYPE_LIGHT)
    private val mainHandler = Handler(Looper.getMainLooper())
    private val readings = LinkedHashMap<String, PairingProtocol.DeviceReading>()

    private var webviewVersion: String = "unknown"
    private var active = false
    private var notifyScheduled = false
    private var lastNotifyMs = 0L
    private var lastBatteryLevel: Double? = null
    private var lastLightValue: Double? = null
    private var proximityEvents = 0
    private var lightEvents = 0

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
        synchronized(this) {
            readings["sensor_count"] = PairingProtocol.DeviceReading("Sensor count", allSensors.size.toDouble())
            readings["proximity_sensor"] = PairingProtocol.DeviceReading(
                "Proximity sensor",
                if (proximitySensor != null) 1.0 else 0.0,
            )
            proximitySensor?.maximumRange?.toDouble()?.takeIf { it.isFinite() }?.let { range ->
                readings["proximity_max_range"] = PairingProtocol.DeviceReading("Proximity max range", range, "cm")
            }
            readings["proximity_events"] = PairingProtocol.DeviceReading("Proximity events", proximityEvents.toDouble())
            readings["light_sensor"] = PairingProtocol.DeviceReading(
                "Light sensor",
                if (lightSensor != null) 1.0 else 0.0,
            )
            readings["light_events"] = PairingProtocol.DeviceReading("Light events", lightEvents.toDouble())
        }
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

        when (event.sensor.type) {
            Sensor.TYPE_PROXIMITY -> {
                val count = synchronized(this) {
                    proximityEvents += 1
                    readings["proximity_events"] = PairingProtocol.DeviceReading(
                        "Proximity events",
                        proximityEvents.toDouble(),
                    )
                    if (value.isFinite()) {
                        readings["proximity"] = PairingProtocol.DeviceReading("Proximity", value, "cm")
                    }
                    proximityEvents
                }
                if (count > 0) scheduleNotify(PROXIMITY_MIN_INTERVAL_MS)
            }
            Sensor.TYPE_LIGHT -> {
                synchronized(this) {
                    lightEvents += 1
                    readings["light_events"] = PairingProtocol.DeviceReading("Light events", lightEvents.toDouble())
                }
                if (!value.isFinite()) {
                    scheduleNotify(OTHER_MIN_INTERVAL_MS)
                    return
                }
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

    private fun findSensor(type: Int): Sensor? {
        val manager = sensorManager ?: return null
        return manager.getDefaultSensor(type, true)
            ?: manager.getDefaultSensor(type, false)
            ?: manager.getSensorList(type).firstOrNull()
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
