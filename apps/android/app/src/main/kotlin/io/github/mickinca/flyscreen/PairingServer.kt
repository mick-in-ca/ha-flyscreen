package io.github.mickinca.flyscreen

import java.io.BufferedInputStream
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import java.net.SocketTimeoutException
import java.util.concurrent.ArrayBlockingQueue
import java.util.concurrent.ThreadPoolExecutor
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Minimal HTTP/1.1 server that accepts POST /pair while the panel is unpaired.
 * Stops listening as soon as a pairing succeeds.
 */
class PairingServer(
    private val pairingState: PairingState,
    private val panelIdentity: () -> PanelIdentity,
    private val probeHa: (String) -> Boolean,
    private val onPaired: (key: String, haUrl: String) -> Unit,
    private val onStateChanged: () -> Unit = {},
    private val port: Int = PairingProtocol.PAIR_PORT,
) {
    data class PanelIdentity(
        val id: String,
        val name: String,
        val model: String,
        val appVersion: String,
    )

    private val running = AtomicBoolean(false)
    private val pairLock = Any()
    @Volatile
    private var serverSocket: ServerSocket? = null
    private var acceptThread: Thread? = null
    private var executor = newExecutor()

    val listeningPort: Int
        get() = serverSocket?.localPort ?: -1

    fun start() {
        if (!running.compareAndSet(false, true)) return
        if (executor.isShutdown) {
            executor = newExecutor()
        }
        val socket = ServerSocket()
        socket.reuseAddress = true
        socket.bind(InetSocketAddress(port))
        serverSocket = socket
        acceptThread = Thread({ acceptLoop(socket) }, "flyscreen-accept").apply {
            isDaemon = true
            start()
        }
    }

    fun stop() {
        if (!running.compareAndSet(true, false)) return
        try {
            serverSocket?.close()
        } catch (_: IOException) {
        }
        serverSocket = null
        acceptThread = null
        executor.shutdownNow()
    }

    private fun acceptLoop(socket: ServerSocket) {
        while (running.get() && !socket.isClosed) {
            val client = try {
                socket.accept()
            } catch (_: SocketException) {
                break
            } catch (_: IOException) {
                break
            }
            if (!running.get()) {
                try {
                    client.close()
                } catch (_: IOException) {
                }
                break
            }
            try {
                executor.execute { handleClient(client) }
            } catch (_: Exception) {
                try {
                    client.close()
                } catch (_: IOException) {
                }
            }
        }
    }

    private fun handleClient(client: Socket) {
        client.use { socket ->
            val deadlineNs = System.nanoTime() + REQUEST_DEADLINE_MS * 1_000_000L
            socket.soTimeout = SOCKET_TIMEOUT_MS
            val input = BufferedInputStream(socket.getInputStream())
            val output = socket.getOutputStream()
            val request = try {
                readHttpRequest(socket, input, deadlineNs)
            } catch (_: SocketTimeoutException) {
                ReadResult.Error(408, "invalid_request")
            }
            val response = when (request) {
                is ReadResult.Error -> HttpResponse(request.status, PairingProtocol.buildErrorJson(request.reason))
                is ReadResult.Ok -> route(request, socket.inetAddress?.hostAddress)
            }
            writeResponse(output, response)
            if (response.stopAfterSend) {
                stop()
            }
        }
    }

    private fun route(request: ReadResult.Ok, remoteAddress: String?): HttpResponse {
        val path = request.path.substringBefore('?')
        if (path != "/pair") {
            return HttpResponse(404, PairingProtocol.buildErrorJson("not_found"))
        }
        if (request.method != "POST") {
            return HttpResponse(405, PairingProtocol.buildErrorJson("method_not_allowed"))
        }
        val parsed = PairingProtocol.parsePairRequest(request.body)
            ?: return HttpResponse(400, PairingProtocol.buildErrorJson("invalid_request"))
        return synchronized(pairLock) {
            handlePair(parsed, remoteAddress)
        }
    }

    private fun handlePair(request: PairingProtocol.PairRequest, remoteAddress: String?): HttpResponse {
        // Code must be checked before anything else per docs/protocol.md.
        when (pairingState.verifyCode(request.code)) {
            PairingState.CodeCheck.TOO_MANY_ATTEMPTS -> {
                onStateChanged()
                return HttpResponse(429, PairingProtocol.buildErrorJson("too_many_attempts"))
            }
            PairingState.CodeCheck.WRONG_OR_EXPIRED -> {
                onStateChanged()
                return HttpResponse(403, PairingProtocol.buildErrorJson("wrong_code"))
            }
            PairingState.CodeCheck.VALID -> Unit
        }
        if (request.protocol != PairingProtocol.PROTOCOL_VERSION) {
            return HttpResponse(400, PairingProtocol.buildErrorJson("unsupported_protocol"))
        }
        val key = request.key ?: return HttpResponse(400, PairingProtocol.buildErrorJson("invalid_request"))
        val candidates = PairingProtocol.buildCandidateUrls(request.urls, remoteAddress, request.port)
        val matchedUrl = candidates.firstOrNull { candidate ->
            try {
                probeHa(candidate)
            } catch (_: Exception) {
                false
            }
        } ?: return HttpResponse(502, PairingProtocol.buildErrorJson("cannot_reach_ha"))

        if (!pairingState.consumeCode(request.code)) {
            onStateChanged()
            return HttpResponse(403, PairingProtocol.buildErrorJson("wrong_code"))
        }

        val identity = panelIdentity()
        onPaired(key, matchedUrl)
        val body = PairingProtocol.buildPairResponseJson(
            panelId = identity.id,
            name = identity.name,
            model = identity.model,
            appVersion = identity.appVersion,
        )
        return HttpResponse(200, body, stopAfterSend = true)
    }

    private fun readHttpRequest(socket: Socket, input: BufferedInputStream, deadlineNs: Long): ReadResult {
        val requestLine = readLine(socket, input, MAX_LINE_BYTES, deadlineNs)
            ?: return ReadResult.Error(400, "invalid_request")
        val parts = requestLine.split(' ')
        if (parts.size < 2) return ReadResult.Error(400, "invalid_request")
        val method = parts[0]
        val path = parts[1]

        var headerBytes = 0
        var headerCount = 0
        var contentLength: Int? = null
        while (true) {
            val line = readLine(socket, input, MAX_LINE_BYTES, deadlineNs)
                ?: return ReadResult.Error(400, "invalid_request")
            if (line.isEmpty()) break
            headerCount += 1
            headerBytes += line.length
            if (headerCount > MAX_HEADERS || headerBytes > MAX_HEADER_BYTES) {
                return ReadResult.Error(400, "invalid_request")
            }
            val colon = line.indexOf(':')
            if (colon <= 0) continue
            val name = line.substring(0, colon).trim().lowercase()
            val value = line.substring(colon + 1).trim()
            if (name == "content-length") {
                val parsed = value.toIntOrNull()
                if (parsed == null || parsed < 0) return ReadResult.Error(400, "invalid_request")
                if (parsed > MAX_BODY_BYTES) return ReadResult.Error(413, "body_too_large")
                contentLength = parsed
            }
        }

        val length = contentLength ?: 0
        val bodyBytes = ByteArray(length)
        var offset = 0
        while (offset < length) {
            applyRemainingTimeout(socket, deadlineNs)
            val read = input.read(bodyBytes, offset, length - offset)
            if (read < 0) return ReadResult.Error(400, "invalid_request")
            offset += read
        }
        return ReadResult.Ok(method, path, bodyBytes.toString(Charsets.UTF_8))
    }

    private fun readLine(socket: Socket, input: BufferedInputStream, maxBytes: Int, deadlineNs: Long): String? {
        val buffer = ByteArrayOutputStream()
        while (true) {
            applyRemainingTimeout(socket, deadlineNs)
            val b = input.read()
            if (b < 0) {
                return if (buffer.size() == 0) null else String(buffer.toByteArray(), Charsets.ISO_8859_1)
            }
            if (b == '\n'.code) {
                val bytes = buffer.toByteArray()
                val end = if (bytes.isNotEmpty() && bytes[bytes.size - 1] == '\r'.code.toByte()) {
                    bytes.size - 1
                } else {
                    bytes.size
                }
                return String(bytes, 0, end, Charsets.ISO_8859_1)
            }
            if (buffer.size() >= maxBytes) return null
            buffer.write(b)
        }
    }

    private fun applyRemainingTimeout(socket: Socket, deadlineNs: Long) {
        val remainingMs = (deadlineNs - System.nanoTime()) / 1_000_000L
        if (remainingMs <= 0L) throw SocketTimeoutException("request deadline exceeded")
        socket.soTimeout = remainingMs.coerceAtMost(SOCKET_TIMEOUT_MS.toLong()).toInt()
    }

    private fun writeResponse(output: java.io.OutputStream, response: HttpResponse) {
        val bodyBytes = response.body.toByteArray(Charsets.UTF_8)
        val reason = statusText(response.status)
        val header = buildString {
            append("HTTP/1.1 ").append(response.status).append(' ').append(reason).append("\r\n")
            append("Content-Type: application/json; charset=utf-8\r\n")
            append("Content-Length: ").append(bodyBytes.size).append("\r\n")
            append("Connection: close\r\n")
            append("\r\n")
        }.toByteArray(Charsets.ISO_8859_1)
        output.write(header)
        output.write(bodyBytes)
        output.flush()
    }

    private fun statusText(status: Int): String = when (status) {
        200 -> "OK"
        400 -> "Bad Request"
        403 -> "Forbidden"
        404 -> "Not Found"
        405 -> "Method Not Allowed"
        408 -> "Request Timeout"
        413 -> "Payload Too Large"
        429 -> "Too Many Requests"
        502 -> "Bad Gateway"
        else -> "Error"
    }

    private fun newExecutor() = ThreadPoolExecutor(
        MAX_THREADS,
        MAX_THREADS,
        0L,
        TimeUnit.MILLISECONDS,
        ArrayBlockingQueue(MAX_QUEUED_CONNECTIONS),
    ) { runnable ->
        Thread(runnable, "flyscreen-pair").apply { isDaemon = true }
    }

    private sealed class ReadResult {
        data class Ok(val method: String, val path: String, val body: String) : ReadResult()
        data class Error(val status: Int, val reason: String) : ReadResult()
    }

    private data class HttpResponse(
        val status: Int,
        val body: String,
        val stopAfterSend: Boolean = false,
    )

    companion object {
        const val SOCKET_TIMEOUT_MS = 5000
        const val REQUEST_DEADLINE_MS = 10_000L
        const val MAX_BODY_BYTES = 8 * 1024
        const val MAX_HEADER_BYTES = 8 * 1024
        const val MAX_LINE_BYTES = 2048
        const val MAX_HEADERS = 64
        const val MAX_THREADS = 4
        const val MAX_QUEUED_CONNECTIONS = 8
    }
}
