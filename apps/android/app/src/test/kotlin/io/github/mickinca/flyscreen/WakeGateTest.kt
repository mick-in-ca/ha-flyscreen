package io.github.mickinca.flyscreen

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class WakeGateTest {
    @Test
    fun wakingGestureIsCompletelySwallowedAndNextTapPassesThrough() {
        val gate = WakeGate()
        gate.dim()
        assertTrue(gate.isDimmed)

        assertEquals(WakeGate.TouchAction.CONSUME_AND_WAKE, gate.onTouchAction(WakeGate.ACTION_DOWN))
        assertFalse(gate.isDimmed)
        assertEquals(WakeGate.TouchAction.CONSUME_SWALLOWED, gate.onTouchAction(WakeGate.ACTION_MOVE))
        assertEquals(WakeGate.TouchAction.CONSUME_SWALLOWED, gate.onTouchAction(WakeGate.ACTION_UP))

        // Next tap after wake passes straight through to the tile.
        assertEquals(WakeGate.TouchAction.PASS_THROUGH, gate.onTouchAction(WakeGate.ACTION_DOWN))
        assertEquals(WakeGate.TouchAction.PASS_THROUGH, gate.onTouchAction(WakeGate.ACTION_UP))
    }

    @Test
    fun cancelledWakingGestureClearsSwallowingState() {
        val gate = WakeGate()
        gate.dim()
        assertEquals(WakeGate.TouchAction.CONSUME_AND_WAKE, gate.onTouchAction(WakeGate.ACTION_DOWN))
        assertEquals(WakeGate.TouchAction.CONSUME_SWALLOWED, gate.onTouchAction(WakeGate.ACTION_CANCEL))
        assertEquals(WakeGate.TouchAction.PASS_THROUGH, gate.onTouchAction(WakeGate.ACTION_DOWN))
    }

    @Test
    fun externalWakeLeavesNextTapReadyToUse() {
        val gate = WakeGate()
        gate.dim()
        gate.wake()
        assertFalse(gate.isDimmed)
        assertEquals(WakeGate.TouchAction.PASS_THROUGH, gate.onTouchAction(WakeGate.ACTION_DOWN))
    }

    @Test
    fun externalWakeMidGestureKeepsSwallowingUntilRelease() {
        val gate = WakeGate()
        gate.dim()
        assertEquals(WakeGate.TouchAction.CONSUME_AND_WAKE, gate.onTouchAction(WakeGate.ACTION_DOWN))
        gate.wake()
        assertEquals(WakeGate.TouchAction.CONSUME_SWALLOWED, gate.onTouchAction(WakeGate.ACTION_MOVE))
        assertEquals(WakeGate.TouchAction.CONSUME_SWALLOWED, gate.onTouchAction(WakeGate.ACTION_UP))
        assertEquals(WakeGate.TouchAction.PASS_THROUGH, gate.onTouchAction(WakeGate.ACTION_DOWN))
    }
}
