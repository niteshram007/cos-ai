package ai.chiefofstaff.mobile.core

import android.annotation.SuppressLint
import android.content.Context
import android.util.Log

data class Paired(val deviceId: String, val seed: ByteArray)

/**
 * This phone's pairing: device id and the sealed device key, in app-private storage (excluded
 * from backup and device transfer). A pairing belongs to one server; a build for another server
 * starts signed out.
 */
class DeviceStore(context: Context, private val serverUrl: String) {
    private val prefs = context.applicationContext.getSharedPreferences("cos_device", Context.MODE_PRIVATE)

    fun load(): Paired? {
        if (prefs.getString(KEY_SERVER, null) != serverUrl) return null
        val id = prefs.getString(KEY_DEVICE, null) ?: return null
        val sealed = prefs.getString(KEY_SEED, null) ?: return null
        return try {
            Paired(id, KeySealer.open(sealed))
        } catch (e: Exception) {
            // Keystore key gone (e.g. the lock screen was reset on some phones): pair again.
            Log.w(TAG, "device key could not be unsealed; signing out", e)
            clear()
            null
        }
    }

    // commit(), not apply(): the pairing must be on disk before the app moves on.
    @SuppressLint("ApplySharedPref")
    fun save(deviceId: String, seed: ByteArray) {
        val sealed = KeySealer.seal(seed)
        check(
            prefs.edit()
                .putString(KEY_SERVER, serverUrl)
                .putString(KEY_DEVICE, deviceId)
                .putString(KEY_SEED, sealed)
                .commit()
        ) { "could not save the pairing" }
    }

    @SuppressLint("ApplySharedPref")
    fun clear() {
        prefs.edit().clear().commit()
        try {
            KeySealer.deleteKey()
        } catch (e: Exception) {
            Log.w(TAG, "could not delete the sealing key", e)
        }
    }

    private companion object {
        const val TAG = "CosDeviceStore"
        const val KEY_SERVER = "server_url"
        const val KEY_DEVICE = "device_id"
        const val KEY_SEED = "sealed_seed"
    }
}
