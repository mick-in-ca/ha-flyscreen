package io.github.mickinca.flyscreen

import java.net.HttpURLConnection
import java.net.URL

/**
 * Checks whether a candidate Home Assistant base URL serves /flyscreen/ with HTTP 200.
 */
object HaProber {
    private const val CONNECT_TIMEOUT_MS = 3000
    private const val READ_TIMEOUT_MS = 3000

    fun isReachable(baseUrl: String): Boolean {
        val target = URL("${baseUrl.trimEnd('/')}/flyscreen/")
        val connection = (target.openConnection() as? HttpURLConnection) ?: return false
        return try {
            connection.requestMethod = "GET"
            connection.connectTimeout = CONNECT_TIMEOUT_MS
            connection.readTimeout = READ_TIMEOUT_MS
            connection.instanceFollowRedirects = false
            connection.useCaches = false
            connection.connect()
            connection.responseCode == HttpURLConnection.HTTP_OK
        } catch (_: Exception) {
            false
        } finally {
            connection.disconnect()
        }
    }
}
