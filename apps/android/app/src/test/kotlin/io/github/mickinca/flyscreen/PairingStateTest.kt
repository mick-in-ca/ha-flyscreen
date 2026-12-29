package io.github.mickinca.flyscreen

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.security.SecureRandom

class PairingStateTest {
    private class FakeClock(var nowMs: Long = 1_000L)

    private fun fixedRandom(vararg values: Int): SecureRandom = object : SecureRandom() {
        private var idx = 0
        override fun nextInt(bound: Int): Int = values[idx++ % values.size] % bound
    }

    @Test
    fun codeIsSixDigitsZeroPadded() {
        val state = PairingState(random = fixedRandom(42))
        assertEquals("000042", state.snapshot().code)
        assertEquals("000 042", PairingState.formatCode(state.snapshot().code))
    }

    @Test
    fun wrongCodeAllowsRetryUntilFifthAttemptRotatesIt() {
        val clock = FakeClock()
        val state = PairingState(random = fixedRandom(111111, 222222), clockMs = { clock.nowMs })
        assertEquals("111111", state.snapshot().code)

        repeat(4) { attempt ->
            assertEquals(PairingState.CodeCheck.WRONG_OR_EXPIRED, state.verifyCode("000000"))
            assertEquals(attempt + 1, state.snapshot().wrongAttempts)
            assertEquals("111111", state.snapshot().code)
        }

        assertEquals(PairingState.CodeCheck.TOO_MANY_ATTEMPTS, state.verifyCode("000000"))
        assertEquals("222222", state.snapshot().code)
        assertEquals(0, state.snapshot().wrongAttempts)
        assertEquals(PairingState.CodeCheck.VALID, state.verifyCode("222222"))
    }

    @Test
    fun expiredCodeIsRejectedAndRotated() {
        val clock = FakeClock()
        val state = PairingState(random = fixedRandom(123456, 654321), clockMs = { clock.nowMs })

        clock.nowMs += PairingState.CODE_EXPIRY_MS
        assertEquals(PairingState.CodeCheck.WRONG_OR_EXPIRED, state.verifyCode("123456"))
        assertEquals("654321", state.snapshot().code)
        assertEquals(PairingState.CodeCheck.VALID, state.verifyCode("654321"))
    }

    @Test
    fun codeIsSingleUseAndCanBeResetOnUnpair() {
        val clock = FakeClock()
        val state = PairingState(random = fixedRandom(123456, 234567, 345678), clockMs = { clock.nowMs })

        assertEquals(PairingState.CodeCheck.VALID, state.verifyCode("123 456"))
        assertTrue(state.consumeCode("123456"))
        assertTrue(state.isPaired())
        assertFalse(state.consumeCode("123456"))
        assertEquals(PairingState.CodeCheck.WRONG_OR_EXPIRED, state.verifyCode("123456"))

        state.resetForUnpair()
        assertFalse(state.isPaired())
        assertNotEquals("123456", state.snapshot().code)
        assertEquals(PairingState.CodeCheck.VALID, state.verifyCode(state.snapshot().code))
    }

    @Test
    fun normalizeRejectsNonDigitOrWrongLengthCodes() {
        assertEquals("001234", PairingState.normalizeCode(" 001 234 "))
        assertNull(PairingState.normalizeCode("12345"))
        assertNull(PairingState.normalizeCode("1234567"))
        assertNull(PairingState.normalizeCode("12a456"))
        assertNull(PairingState.normalizeCode(null))
    }
}
