package io.github.mickinca.flyscreen

/**
 * Pure-Kotlin state machine for screen dimming and wake-touch swallowing.
 * Guarantees the entire touch gesture that wakes a dimmed screen is consumed
 * and never reaches a WebView tile underneath.
 */
class WakeGate {
    var isDimmed: Boolean = false
        private set
    private var swallowingGesture: Boolean = false

    enum class TouchAction {
        /** Pass the event through to the WebView and reset the idle timer. */
        PASS_THROUGH,
        /** Swallow the event and wake the screen now. */
        CONSUME_AND_WAKE,
        /** Swallow remaining events from the gesture that woke the screen. */
        CONSUME_SWALLOWED,
    }

    fun dim() {
        isDimmed = true
    }

    fun wake() {
        isDimmed = false
    }

    fun reset() {
        isDimmed = false
        swallowingGesture = false
    }

    /**
     * Decide whether to pass or swallow a MotionEvent actionMasked value.
     * Constants match android.view.MotionEvent: DOWN=0, UP=1, CANCEL=3.
     */
    fun onTouchAction(actionMasked: Int): TouchAction {
        if (swallowingGesture) {
            if (actionMasked == ACTION_UP || actionMasked == ACTION_CANCEL) {
                swallowingGesture = false
            }
            return TouchAction.CONSUME_SWALLOWED
        }
        if (isDimmed && actionMasked == ACTION_DOWN) {
            isDimmed = false
            swallowingGesture = true
            return TouchAction.CONSUME_AND_WAKE
        }
        return TouchAction.PASS_THROUGH
    }

    companion object {
        const val ACTION_DOWN = 0
        const val ACTION_UP = 1
        const val ACTION_MOVE = 2
        const val ACTION_CANCEL = 3
    }
}
