package io.github.mickinca.flyscreen

import org.json.JSONException
import org.json.JSONObject

/**
 * Per-panel hardware/behavior settings pushed from Home Assistant.
 * Pure Kotlin so it is unit-tested on the JVM without Android dependencies.
 */
data class PanelSettings(
    val brightness: Int = DEFAULT_BRIGHTNESS,
    val idleTimeoutSeconds: Int = DEFAULT_IDLE_TIMEOUT_SECONDS,
    val shortcutPackage: String = "",
    val returnAfterSeconds: Int = DEFAULT_RETURN_AFTER_SECONDS,
) {
    val brightnessFraction: Float
        get() = (brightness.coerceIn(MIN_BRIGHTNESS, MAX_BRIGHTNESS) / 100f)

    companion object {
        const val MIN_BRIGHTNESS = 5
        const val MAX_BRIGHTNESS = 100
        const val DEFAULT_BRIGHTNESS = 80
        const val DEFAULT_IDLE_TIMEOUT_SECONDS = 120
        const val MAX_IDLE_TIMEOUT_SECONDS = 3600
        const val DEFAULT_RETURN_AFTER_SECONDS = 60
        const val MAX_RETURN_AFTER_SECONDS = 600
        private val PACKAGE_REGEX = Regex("^[a-zA-Z][a-zA-Z0-9_]*(\\.[a-zA-Z][a-zA-Z0-9_]*)+$")

        fun parse(rawJson: String?, fallback: PanelSettings = PanelSettings()): PanelSettings {
            if (rawJson.isNullOrBlank()) return fallback
            val json = try {
                JSONObject(rawJson)
            } catch (_: JSONException) {
                return fallback
            }
            val brightness = strictInt(json, "brightness")
                ?.coerceIn(MIN_BRIGHTNESS, MAX_BRIGHTNESS)
                ?: fallback.brightness
            val idleTimeout = strictInt(json, "idle_timeout")
                ?.coerceIn(0, MAX_IDLE_TIMEOUT_SECONDS)
                ?: fallback.idleTimeoutSeconds
            val returnAfter = strictInt(json, "return_after")
                ?.coerceIn(0, MAX_RETURN_AFTER_SECONDS)
                ?: fallback.returnAfterSeconds
            val shortcutPackage = if (json.has("shortcut_package") && !json.isNull("shortcut_package")) {
                val raw = json.opt("shortcut_package")
                if (raw is String) {
                    val trimmed = raw.trim()
                    if (trimmed.isEmpty() || (trimmed.length <= 120 && PACKAGE_REGEX.matches(trimmed))) {
                        trimmed
                    } else {
                        fallback.shortcutPackage
                    }
                } else {
                    fallback.shortcutPackage
                }
            } else {
                fallback.shortcutPackage
            }
            return PanelSettings(
                brightness = brightness,
                idleTimeoutSeconds = idleTimeout,
                shortcutPackage = shortcutPackage,
                returnAfterSeconds = returnAfter,
            )
        }

        private fun strictInt(json: JSONObject, key: String): Int? {
            if (!json.has(key) || json.isNull(key)) return null
            val value = json.opt(key)
            return if (value is Int) value else null
        }
    }
}
