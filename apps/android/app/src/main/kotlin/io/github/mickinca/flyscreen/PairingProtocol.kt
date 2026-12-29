package io.github.mickinca.flyscreen

import org.json.JSONException
import org.json.JSONObject
import java.net.URI

/**
 * Pure-Kotlin helpers for docs/protocol.md version 1.
 */
object PairingProtocol {
    const val PROTOCOL_VERSION = 1
    const val PAIR_PORT = 8126
    const val MAX_KEY_LENGTH = 200
    const val MAX_TEXT_LENGTH = 100
    const val MAX_UNIT_LENGTH = 10
    const val MAX_CANDIDATE_URLS = 5
    private val READING_KEY_REGEX = Regex("^[a-z0-9_]{1,50}$")

    data class PairRequest(
        val protocol: Int?,
        val code: String?,
        val key: String?,
        val urls: List<String>,
        val port: Int?,
    )

    fun parsePairRequest(body: String): PairRequest? {
        val json = try {
            JSONObject(body)
        } catch (_: JSONException) {
            return null
        }
        val protocol = strictInt(json, "protocol")
        val code = strictString(json, "code")
        val key = strictString(json, "key")?.takeIf { it.isNotEmpty() && it.length <= MAX_KEY_LENGTH }
        val port = strictInt(json, "port")?.takeIf { it in 1..65535 }
        val urls = mutableListOf<String>()
        val rawUrls = json.optJSONArray("urls")
        if (rawUrls != null) {
            for (i in 0 until rawUrls.length()) {
                val item = rawUrls.opt(i)
                if (item is String && item.isNotBlank()) {
                    urls.add(item)
                }
            }
        }
        return PairRequest(protocol, code, key, urls, port)
    }

    fun buildCandidateUrls(urls: List<String>, remoteAddress: String?, port: Int?): List<String> {
        val fallback = if (!remoteAddress.isNullOrBlank() && port != null && port in 1..65535) {
            formatHostForUrl(remoteAddress)?.let { cleanBaseUrl("http://$it:$port") }
        } else {
            null
        }
        val candidates = LinkedHashSet<String>()
        val urlLimit = if (fallback != null) MAX_CANDIDATE_URLS - 1 else MAX_CANDIDATE_URLS
        for (raw in urls) {
            if (candidates.size >= urlLimit) break
            cleanBaseUrl(raw)?.let { candidates.add(it) }
        }
        if (fallback != null && candidates.size < MAX_CANDIDATE_URLS) {
            candidates.add(fallback)
        }
        return candidates.toList()
    }

    fun cleanBaseUrl(raw: String): String? {
        val trimmed = raw.trim().trimEnd('/')
        if (trimmed.isEmpty()) return null
        val uri = try {
            URI(trimmed)
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        if (uri.userInfo != null) return null
        val host = uri.host ?: return null
        if (host.isBlank()) return null
        return trimmed
    }

    fun normalizeOrigin(rawUrl: String?): String? {
        if (rawUrl.isNullOrBlank()) return null
        val uri = try {
            URI(rawUrl.trim())
        } catch (_: Exception) {
            return null
        }
        val scheme = uri.scheme?.lowercase() ?: return null
        if (scheme != "http" && scheme != "https") return null
        if (uri.userInfo != null) return null
        val host = uri.host?.lowercase() ?: return null
        if (host.isBlank()) return null
        val port = if (uri.port != -1) uri.port else if (scheme == "https") 443 else 80
        return "$scheme://$host:$port"
    }

    fun isSameOrigin(expectedUrl: String?, candidateUrl: String?): Boolean {
        val expected = normalizeOrigin(expectedUrl) ?: return false
        val candidate = normalizeOrigin(candidateUrl) ?: return false
        return expected == candidate
    }

    fun formatHostForUrl(rawHost: String): String? {
        var host = rawHost.trim()
        if (host.startsWith("[") && host.endsWith("]") && host.length > 2) {
            host = host.substring(1, host.length - 1)
        }
        val zoneIndex = host.indexOf('%')
        if (zoneIndex >= 0) {
            host = host.substring(0, zoneIndex)
        }
        if (host.startsWith("::ffff:", ignoreCase = true) && '.' in host) {
            host = host.substring(7)
        }
        if (host.isBlank() || host.any { it.isWhitespace() || it == '/' || it == '@' }) return null
        return if (':' in host) "[$host]" else host
    }

    fun sanitizePanelText(raw: String?, fallback: String): String {
        val cleaned = raw
            ?.map { if (it.isISOControl()) ' ' else it }
            ?.joinToString("")
            ?.trim()
            ?.take(MAX_TEXT_LENGTH)
            .orEmpty()
        return cleaned.ifEmpty { fallback }
    }

    fun isValidReadingKey(key: String): Boolean = READING_KEY_REGEX.matches(key)

    fun buildPairResponseJson(
        panelId: String,
        name: String,
        model: String,
        appVersion: String,
    ): String {
        return JSONObject()
            .put("protocol", PROTOCOL_VERSION)
            .put("id", panelId)
            .put("name", sanitizePanelText(name, "Flyscreen panel"))
            .put("model", sanitizePanelText(model, "Android"))
            .put("app_version", sanitizePanelText(appVersion, "0.1.0"))
            .toString()
    }

    fun buildErrorJson(reason: String): String =
        JSONObject().put("error", reason).toString()

    fun buildDeviceJson(
        appVersion: String,
        webviewVersion: String,
        osVersion: String,
        readings: Map<String, DeviceReading>,
    ): String {
        val info = JSONObject()
            .put("app_version", sanitizePanelText(appVersion, "unknown"))
            .put("webview", sanitizePanelText(webviewVersion, "unknown"))
            .put("os_version", sanitizePanelText(osVersion, "unknown"))
        val readingsJson = JSONObject()
        for ((key, reading) in readings) {
            if (!isValidReadingKey(key) || !reading.value.isFinite()) continue
            val entry = JSONObject()
                .put("name", sanitizePanelText(reading.name, key))
                .put("value", reading.value)
            if (!reading.unit.isNullOrBlank()) {
                entry.put("unit", reading.unit.trim().take(MAX_UNIT_LENGTH))
            }
            readingsJson.put(key, entry)
        }
        return JSONObject()
            .put("info", info)
            .put("readings", readingsJson)
            .toString()
    }

    data class DeviceReading(
        val name: String,
        val value: Double,
        val unit: String? = null,
    )

    private fun strictInt(json: JSONObject, key: String): Int? {
        if (!json.has(key) || json.isNull(key)) return null
        val value = json.opt(key)
        return if (value is Int) value else null
    }

    private fun strictString(json: JSONObject, key: String): String? {
        if (!json.has(key) || json.isNull(key)) return null
        val value = json.opt(key)
        return if (value is String) value else null
    }
}
