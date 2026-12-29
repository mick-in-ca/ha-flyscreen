package io.github.mickinca.flyscreen

import java.security.MessageDigest
import java.security.SecureRandom

/**
 * Holds the active 6-digit pairing code and enforces expiry, single use,
 * and the maximum number of wrong attempts.
 */
class PairingState(
    private val random: SecureRandom = SecureRandom(),
    private val clockMs: () -> Long = { System.nanoTime() / 1_000_000L },
) {
    enum class CodeCheck {
        VALID,
        WRONG_OR_EXPIRED,
        TOO_MANY_ATTEMPTS,
    }

    data class Snapshot(
        val code: String,
        val expiresInMs: Long,
        val wrongAttempts: Int,
        val lastNotice: String?,
    )

    private var code: String = generateCode()
    private var createdAtMs: Long = clockMs()
    private var wrongAttempts: Int = 0
    private var paired: Boolean = false
    private var lastNotice: String? = null

    @Synchronized
    fun snapshot(): Snapshot {
        refreshIfExpired()
        val elapsed = (clockMs() - createdAtMs).coerceAtLeast(0L)
        val remaining = (CODE_EXPIRY_MS - elapsed).coerceAtLeast(0L)
        return Snapshot(code, remaining, wrongAttempts, lastNotice)
    }

    @Synchronized
    fun rotate(notice: String? = null) {
        code = generateCode()
        createdAtMs = clockMs()
        wrongAttempts = 0
        lastNotice = notice
    }

    @Synchronized
    fun resetForUnpair() {
        paired = false
        rotate(null)
    }

    @Synchronized
    fun isPaired(): Boolean = paired

    @Synchronized
    fun verifyCode(submitted: String?): CodeCheck {
        if (paired) return CodeCheck.WRONG_OR_EXPIRED
        if (isExpired()) {
            rotate("Previous code expired; showing a new code.")
            return CodeCheck.WRONG_OR_EXPIRED
        }
        val normalized = normalizeCode(submitted)
        if (normalized == null || !constantTimeEquals(code, normalized)) {
            wrongAttempts += 1
            if (wrongAttempts >= MAX_WRONG_ATTEMPTS) {
                rotate("Too many wrong codes; showing a new code.")
                return CodeCheck.TOO_MANY_ATTEMPTS
            }
            val left = MAX_WRONG_ATTEMPTS - wrongAttempts
            lastNotice = "Wrong code ($left attempts left)."
            return CodeCheck.WRONG_OR_EXPIRED
        }
        return CodeCheck.VALID
    }

    /**
     * Marks the code as used once HA connectivity has been confirmed.
     * Returns false if the panel was already paired or the code changed/expired.
     */
    @Synchronized
    fun consumeCode(submitted: String?): Boolean {
        if (paired) return false
        if (isExpired()) {
            rotate("Previous code expired; showing a new code.")
            return false
        }
        val normalized = normalizeCode(submitted) ?: return false
        if (!constantTimeEquals(code, normalized)) return false
        paired = true
        code = generateCode()
        wrongAttempts = 0
        lastNotice = null
        return true
    }

    private fun isExpired(): Boolean = (clockMs() - createdAtMs) >= CODE_EXPIRY_MS

    private fun refreshIfExpired() {
        if (!paired && isExpired()) {
            rotate(null)
        }
    }

    private fun generateCode(): String {
        val value = random.nextInt(1_000_000)
        return value.toString().padStart(CODE_LENGTH, '0')
    }

    companion object {
        const val CODE_LENGTH = 6
        const val CODE_EXPIRY_MS = 5 * 60 * 1000L
        const val MAX_WRONG_ATTEMPTS = 5

        fun normalizeCode(raw: String?): String? {
            if (raw == null) return null
            val stripped = raw.filterNot { it.isWhitespace() }
            if (stripped.length != CODE_LENGTH || !stripped.all { it in '0'..'9' }) return null
            return stripped
        }

        fun formatCode(code: String): String =
            if (code.length == CODE_LENGTH) "${code.substring(0, 3)} ${code.substring(3)}" else code

        private fun constantTimeEquals(expected: String, actual: String): Boolean =
            MessageDigest.isEqual(
                expected.toByteArray(Charsets.UTF_8),
                actual.toByteArray(Charsets.UTF_8),
            )
    }
}
