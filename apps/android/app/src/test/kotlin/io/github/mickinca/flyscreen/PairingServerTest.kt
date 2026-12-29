package io.github.mickinca.flyscreen

import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.net.HttpURLConnection
import java.net.URL
import java.security.SecureRandom

class PairingServerTest {
    private var server: PairingServer? = null

    @After
    fun tearDown() {
        server?.stop()
    }

    private fun startServer(
        code: Int = 123456,
        probe: (String) -> Boolean = { true },
        onPaired: (String, String) -> Unit = { _, _ -> },
    ): Pair<PairingState, PairingServer> {
        val random = object : SecureRandom() {
            private var next = code
            override fun nextInt(bound: Int): Int {
                val value = next % bound
                next += 111111
                return value
            }
        }
        val state = PairingState(random = random)
        val srv = PairingServer(
            pairingState = state,
            panelIdentity = {
                PairingServer.PanelIdentity(
                    id = "12345678-1234-1234-1234-123456789012",
                    name = "Hall tablet",
                    model = "Test Tablet",
                    appVersion = "0.1.0",
                )
            },
            probeHa = probe,
            onPaired = onPaired,
            port = 0,
        )
        srv.start()
        server = srv
        return state to srv
    }

    private fun send(
        port: Int,
        method: String = "POST",
        path: String = "/pair",
        body: String? = null,
    ): Pair<Int, String> {
        val conn = URL("http://127.0.0.1:$port$path").openConnection() as HttpURLConnection
        conn.requestMethod = method
        conn.connectTimeout = 2000
        conn.readTimeout = 2000
        if (body != null) {
            conn.doOutput = true
            conn.setRequestProperty("Content-Type", "application/json")
            conn.outputStream.use { it.write(body.toByteArray(Charsets.UTF_8)) }
        }
        val status = conn.responseCode
        val stream = if (status in 200..299) conn.inputStream else conn.errorStream
        val text = stream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        conn.disconnect()
        return status to text
    }

    @Test
    fun checksCodeBeforeProtocolAndReachability() {
        val (state, srv) = startServer(probe = { false })
        val port = srv.listeningPort

        val (wrongStatus, wrongBody) = send(
            port,
            body = """{"protocol":99,"code":"000000","key":"secret","urls":[],"port":8123}""",
        )
        assertEquals(403, wrongStatus)
        assertEquals("wrong_code", JSONObject(wrongBody).getString("error"))

        val (protoStatus, protoBody) = send(
            port,
            body = """{"protocol":2,"code":"123456","key":"secret","urls":[],"port":8123}""",
        )
        assertEquals(400, protoStatus)
        assertEquals("unsupported_protocol", JSONObject(protoBody).getString("error"))

        val (reachStatus, reachBody) = send(
            port,
            body = """{"protocol":1,"code":"123456","key":"secret","urls":["http://192.0.2.10:8123"],"port":8123}""",
        )
        assertEquals(502, reachStatus)
        assertEquals("cannot_reach_ha", JSONObject(reachBody).getString("error"))
        assertEquals(PairingState.CodeCheck.VALID, state.verifyCode("123456"))
    }

    @Test
    fun locksOutAfterFiveWrongAttemptsAndRotatesCode() {
        val (state, srv) = startServer()
        val port = srv.listeningPort

        repeat(4) {
            val (status, _) = send(port, body = """{"protocol":1,"code":"000000","key":"s","urls":[],"port":8123}""")
            assertEquals(403, status)
        }
        val (status, body) = send(port, body = """{"protocol":1,"code":"000000","key":"s","urls":[],"port":8123}""")
        assertEquals(429, status)
        assertEquals("too_many_attempts", JSONObject(body).getString("error"))
        assertEquals("234567", state.snapshot().code)
    }

    @Test
    fun pairsWithFallbackAddressSavesAndStopsListening() {
        val probed = mutableListOf<String>()
        var savedKey: String? = null
        var savedUrl: String? = null
        val (_, srv) = startServer(
            probe = { url ->
                probed.add(url)
                url == "http://127.0.0.1:8123"
            },
            onPaired = { key, url ->
                savedKey = key
                savedUrl = url
            },
        )
        val port = srv.listeningPort
        val (status, body) = send(
            port,
            body = """{"protocol":1,"code":"123456","key":"panel-secret","urls":["http://192.0.2.5:8123"],"port":8123}""",
        )
        assertEquals(200, status)
        val json = JSONObject(body)
        assertEquals(1, json.getInt("protocol"))
        assertEquals("12345678-1234-1234-1234-123456789012", json.getString("id"))
        assertEquals("panel-secret", savedKey)
        assertEquals("http://127.0.0.1:8123", savedUrl)
        assertEquals(listOf("http://192.0.2.5:8123", "http://127.0.0.1:8123"), probed)

        // Wait briefly for server socket close after flushing 200.
        Thread.sleep(100)
        assertEquals(-1, srv.listeningPort)
    }

    @Test
    fun rejectsUnknownPathWrongMethodAndOversizedBody() {
        val (_, srv) = startServer()
        val port = srv.listeningPort
        assertEquals(404, send(port, path = "/other").first)
        assertEquals(405, send(port, method = "GET").first)
        val big = "x".repeat(PairingServer.MAX_BODY_BYTES + 10)
        val (status, body) = send(port, body = """{"pad":"$big"}""")
        assertEquals(413, status)
        assertEquals("body_too_large", JSONObject(body).getString("error"))
        assertTrue(srv.listeningPort > 0)
    }
}
