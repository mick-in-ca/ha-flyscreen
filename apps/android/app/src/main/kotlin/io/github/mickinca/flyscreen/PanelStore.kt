package io.github.mickinca.flyscreen

import android.content.Context
import android.content.SharedPreferences
import java.util.UUID

/**
 * Private storage for the panel's stable ID, pairing key and Home Assistant address.
 * Never backed up (android:allowBackup="false").
 */
class PanelStore(context: Context) {
    data class Pairing(val key: String, val haUrl: String)

    private val prefs: SharedPreferences =
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

    @Synchronized
    fun panelId(): String {
        val existing = prefs.getString(KEY_PANEL_ID, null)
        if (!existing.isNullOrBlank()) return existing
        val created = UUID.randomUUID().toString()
        prefs.edit().putString(KEY_PANEL_ID, created).apply()
        return created
    }

    @Synchronized
    fun loadPairing(): Pairing? {
        val key = prefs.getString(KEY_SECRET, null)
        val haUrl = prefs.getString(KEY_HA_URL, null)
        if (key.isNullOrBlank() || haUrl.isNullOrBlank()) return null
        return Pairing(key, haUrl)
    }

    @Synchronized
    fun savePairing(key: String, haUrl: String) {
        prefs.edit()
            .putString(KEY_SECRET, key)
            .putString(KEY_HA_URL, haUrl)
            .commit()
    }

    @Synchronized
    fun clearPairing() {
        prefs.edit()
            .remove(KEY_SECRET)
            .remove(KEY_HA_URL)
            .commit()
    }

    companion object {
        private const val PREFS_NAME = "flyscreen_panel"
        private const val KEY_PANEL_ID = "panel_id"
        private const val KEY_SECRET = "panel_key"
        private const val KEY_HA_URL = "ha_url"
    }
}
