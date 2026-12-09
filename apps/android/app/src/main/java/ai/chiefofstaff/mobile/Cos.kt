package ai.chiefofstaff.mobile

import ai.chiefofstaff.mobile.core.CosApi
import ai.chiefofstaff.mobile.core.DeviceInfo
import ai.chiefofstaff.mobile.core.DeviceStore
import ai.chiefofstaff.mobile.core.Origin
import android.content.Context
import android.os.Build
import android.provider.Settings
import android.webkit.WebSettings

/** App-wide wiring: the configured server, the API client and this phone's pairing. */
object Cos {
    const val UA_TOKEN = "ChiefOfStaffMobile"

    val serverUrl: String = BuildConfig.SERVER_URL
    val serverOrigin: Origin = requireNotNull(Origin.of(serverUrl)) { "bad SERVER_URL" }
    val serverHost: String get() = serverOrigin.host

    val api: CosApi by lazy {
        CosApi(serverUrl, "$UA_TOKEN/${BuildConfig.VERSION_NAME} (Android ${Build.VERSION.RELEASE})")
    }

    fun store(context: Context) = DeviceStore(context, serverUrl)

    fun deviceInfo(context: Context): DeviceInfo {
        val named = Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
        val name = named?.takeIf { it.isNotBlank() }
            ?: "${Build.MANUFACTURER.replaceFirstChar(Char::uppercase)} ${Build.MODEL}"
        return DeviceInfo(name.trim().take(128), BuildConfig.VERSION_NAME)
    }

    /**
     * The WebView's own user agent plus ` ChiefOfStaffMobile/<version>`, so the server can tell the
     * page runs inside the app (it gates the one-time sign-in link on this; see the runbook).
     */
    fun webUserAgent(context: Context): String =
        "${WebSettings.getDefaultUserAgent(context)} $UA_TOKEN/${BuildConfig.VERSION_NAME}"
}
