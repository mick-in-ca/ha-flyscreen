package io.github.mickinca.flyscreen

import org.junit.Assert.assertEquals
import org.junit.Test

class PanelSettingsTest {
    @Test
    fun parsesValidSettings() {
        val parsed = PanelSettings.parse(
            """{"theme":"comic","brightness":45,"idle_timeout":90,"shortcut_package":"com.example.music","return_after":30}""",
        )
        assertEquals(45, parsed.brightness)
        assertEquals(0.45f, parsed.brightnessFraction, 0.001f)
        assertEquals(90, parsed.idleTimeoutSeconds)
        assertEquals("com.example.music", parsed.shortcutPackage)
        assertEquals(30, parsed.returnAfterSeconds)
    }

    @Test
    fun clampsOutOfRangeValuesAndRejectsBadTypes() {
        val fallback = PanelSettings(brightness = 60, idleTimeoutSeconds = 120, shortcutPackage = "org.keep.app")
        val parsed = PanelSettings.parse(
            """{"brightness":200,"idle_timeout":true,"shortcut_package":"not a package","return_after":-5}""",
            fallback = fallback,
        )
        assertEquals(100, parsed.brightness)
        assertEquals(120, parsed.idleTimeoutSeconds)
        assertEquals("org.keep.app", parsed.shortcutPackage)
        assertEquals(0, parsed.returnAfterSeconds)
    }

    @Test
    fun allowsClearingShortcutPackageAndHandlesInvalidJson() {
        val fallback = PanelSettings(shortcutPackage = "org.keep.app")
        assertEquals("", PanelSettings.parse("""{"shortcut_package":""}""", fallback).shortcutPackage)
        assertEquals(fallback, PanelSettings.parse("{bad json", fallback))
    }
}
