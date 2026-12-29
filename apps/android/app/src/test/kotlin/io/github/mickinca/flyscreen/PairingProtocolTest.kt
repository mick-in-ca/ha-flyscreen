package io.github.mickinca.flyscreen

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PairingProtocolTest {
    @Test
    fun parseRejectsBooleanProtocolAndPort() {
        val parsed = PairingProtocol.parsePairRequest(
            """{"protocol": true, "code": "123456", "key": "secret", "port": false, "urls": []}""",
        )
        assertNull(parsed!!.protocol)
        assertNull(parsed.port)
        assertEquals("123456", parsed.code)
        assertEquals("secret", parsed.key)
    }

    @Test
    fun buildCandidateUrlsDeduplicatesAndFormatsIpv6() {
        val candidates = PairingProtocol.buildCandidateUrls(
            urls = listOf("http://192.0.2.10:8123/", "ftp://ignored.example", "http://192.0.2.10:8123"),
            remoteAddress = "fe80::1%wlan0",
            port = 8123,
        )
        assertEquals(
            listOf("http://192.0.2.10:8123", "http://[fe80::1]:8123"),
            candidates,
        )
    }

    @Test
    fun buildCandidateUrlsStripsIpv4MappedIpv6Prefix() {
        val candidates = PairingProtocol.buildCandidateUrls(
            urls = emptyList(),
            remoteAddress = "::ffff:192.0.2.9",
            port = 8123,
        )
        assertEquals(listOf("http://192.0.2.9:8123"), candidates)
    }

    @Test
    fun buildCandidateUrlsCapsListAndKeepsFallback() {
        val many = (1..20).map { "http://192.0.2.$it:8123" }
        val candidates = PairingProtocol.buildCandidateUrls(
            urls = many,
            remoteAddress = "192.0.2.99",
            port = 8123,
        )
        assertEquals(PairingProtocol.MAX_CANDIDATE_URLS, candidates.size)
        assertEquals("http://192.0.2.99:8123", candidates.last())
    }

    @Test
    fun isSameOriginHandlesDefaultPortsAndRejectsMismatch() {
        assertTrue(PairingProtocol.isSameOrigin("http://192.0.2.10", "http://192.0.2.10:80/flyscreen/"))
        assertTrue(PairingProtocol.isSameOrigin("https://HA.LOCAL", "https://ha.local:443/api/flyscreen/ws"))
        assertFalse(PairingProtocol.isSameOrigin("http://192.0.2.10:8123", "http://192.0.2.10:8124/flyscreen/"))
        assertFalse(PairingProtocol.isSameOrigin("http://192.0.2.10:8123", "https://192.0.2.10:8123/flyscreen/"))
        assertFalse(PairingProtocol.isSameOrigin("http://192.0.2.10:8123", "http://192.0.2.10.evil.test:8123/"))
        assertFalse(PairingProtocol.isSameOrigin("http://192.0.2.10:8123", "http://user@192.0.2.10:8123/"))
        assertFalse(PairingProtocol.isSameOrigin("http://192.0.2.10:8123", "about:blank"))
    }

    @Test
    fun buildDeviceJsonSkipsInvalidKeysAndNonFiniteValues() {
        val json = JSONObject(
            PairingProtocol.buildDeviceJson(
                appVersion = "0.1.0",
                webviewVersion = "44.0.2403.119",
                osVersion = "6.0.1",
                readings = mapOf(
                    "proximity" to PairingProtocol.DeviceReading("Proximity", 5.0, "cm"),
                    "Bad Key" to PairingProtocol.DeviceReading("Bad", 1.0, "x"),
                    "light" to PairingProtocol.DeviceReading("Light", Double.NaN, "lx"),
                ),
            ),
        )
        assertEquals("44.0.2403.119", json.getJSONObject("info").getString("webview"))
        val readings = json.getJSONObject("readings")
        assertTrue(readings.has("proximity"))
        assertFalse(readings.has("Bad Key"))
        assertFalse(readings.has("light"))
        assertEquals("cm", readings.getJSONObject("proximity").getString("unit"))
    }
}
