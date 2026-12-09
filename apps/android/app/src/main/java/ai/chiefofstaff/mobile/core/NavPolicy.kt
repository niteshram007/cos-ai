package ai.chiefofstaff.mobile.core

import java.net.URI
import java.net.URLDecoder

/** scheme://host:port, lower-cased, default ports filled in. */
data class Origin(val scheme: String, val host: String, val port: Int) {
    companion object {
        fun of(url: String): Origin? = try {
            val uri = URI(url)
            val scheme = uri.scheme?.lowercase()
            val host = uri.host?.lowercase()
            if ((scheme != "https" && scheme != "http") || host.isNullOrEmpty()) {
                null
            } else {
                val port = if (uri.port != -1) uri.port else if (scheme == "https") 443 else 80
                Origin(scheme, host, port)
            }
        } catch (_: Exception) {
            null
        }
    }
}

sealed interface Nav {
    /** Load it in the workspace WebView. */
    data object Allow : Nav

    /** Another site, or mailto:/tel: — hand it to the system (browser, mail app, dialer). */
    data object External : Nav

    /** The web app bounced to its login page: sign in again with the device key. */
    data class Login(val error: String?) : Nav

    /** The web app asked the shell to re-authenticate (`/__desktop/reauth`). */
    data object Reauth : Nav

    data object Block : Nav
}

/**
 * Where the workspace WebView may go. Mirrors `decide` in apps/desktop/src-tauri/src/workspace.rs:
 * navigation stays on the server's origin; anything else leaves the app.
 *
 * The desktop-only shell actions (controls, permissions, activity) do not exist on the phone; the
 * web app only offers them when its user agent says ChiefOfStaffDesktop, which this app's does not.
 */
object NavPolicy {
    fun decide(origin: Origin, target: String): Nav {
        val uri = try {
            URI(target)
        } catch (_: Exception) {
            return Nav.Block
        }
        when (uri.scheme?.lowercase()) {
            "about" -> return if (uri.schemeSpecificPart in setOf("blank", "srcdoc")) Nav.Allow else Nav.Block
            "mailto", "tel" -> return Nav.External
            "blob" -> return if (Origin.of(uri.schemeSpecificPart) == origin) Nav.Allow else Nav.Block
            "http", "https" -> {}
            else -> return Nav.Block // intent:, file:, content:, javascript:, data:, custom schemes
        }
        val targetOrigin = Origin.of(target) ?: return Nav.Block
        if (targetOrigin != origin) return Nav.External
        val path = uri.rawPath.orEmpty()
        if (path == "/__desktop" || path.startsWith("/__desktop/")) {
            return if (path.removePrefix("/__desktop/").trimEnd('/') == "reauth") Nav.Reauth else Nav.Block
        }
        if (path == "/login" || path == "/login/") return Nav.Login(queryParam(uri.rawQuery, "error"))
        return Nav.Allow
    }

    private fun queryParam(rawQuery: String?, name: String): String? =
        rawQuery?.split('&')?.firstNotNullOfOrNull { part ->
            val (key, value) = part.split('=', limit = 2).let { it[0] to it.getOrElse(1) { "" } }
            if (key == name) URLDecoder.decode(value, "UTF-8") else null
        }
}
