package ai.chiefofstaff.mobile.core

import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL
import org.json.JSONArray
import org.json.JSONObject

/** The server answered with an error status; [detail] is FastAPI's `detail` text. */
class ApiException(val status: Int, val detail: String) : IOException("HTTP $status: $detail")

/** The device was revoked or its key no longer matches: forget it and sign in again. */
class SignedOutException(message: String) : IOException(message)

data class DeviceInfo(val name: String, val appVersion: String)

/**
 * The device-side API (backend/app/api/v1/devices.py). Plain HttpURLConnection: TLS goes through
 * the platform's trust manager, which applies the app's network security config (system CAs plus
 * the COS server's own CA for the COS host only). Never call from the main thread.
 */
class CosApi(baseUrl: String, private val userAgent: String, private val timeoutMs: Int = 20_000) {
    val base: String = baseUrl.trimEnd('/')

    /** Email + password (+ two-step code) sign-in that also pairs this phone. Returns the device id. */
    fun pairWithPassword(
        email: String,
        password: String,
        code: String?,
        device: DeviceInfo,
        publicKeyB64: String,
    ): String {
        val body = pairBody(device, publicKeyB64)
            .put("email", email)
            .put("password", password)
        if (!code.isNullOrBlank()) body.put("code", code.trim())
        return request("POST", "/api/v1/devices/pair-password", body).getString("device_id")
    }

    /** Pairing code from Devices → Pair a device on the website or desktop app. Returns the device id. */
    fun pairWithCode(code: String, device: DeviceInfo, publicKeyB64: String): String {
        val body = pairBody(device, publicKeyB64).put("code", code.trim())
        return request("POST", "/api/v1/devices/pair", body).getString("device_id")
    }

    fun challenge(deviceId: String): String =
        request("POST", "/api/v1/devices/$deviceId/challenge", null).getString("nonce")

    fun token(deviceId: String, nonce: String, signatureB64: String): String =
        request(
            "POST",
            "/api/v1/devices/$deviceId/token",
            JSONObject().put("nonce", nonce).put("signature", signatureB64),
        ).getString("access_token")

    /** One-time link (60 s) that opens a device-bound session in the workspace WebView. */
    fun sessionHandoff(deviceId: String, accessToken: String): String =
        request("POST", "/api/v1/devices/$deviceId/session-handoff", null, bearer = accessToken)
            .getString("url")

    /**
     * challenge → sign → token → handoff link. Throws [SignedOutException] when the server no
     * longer knows this device (revoked, deleted, or its key does not verify).
     */
    fun workspaceLink(deviceId: String, seed: ByteArray): String = try {
        val nonce = challenge(deviceId)
        val signature = DeviceCrypto.sign(seed, DeviceCrypto.authMessage(deviceId, nonce))
        val token = token(deviceId, nonce, DeviceCrypto.b64(signature))
        sessionHandoff(deviceId, token)
    } catch (e: ApiException) {
        if (e.status == 403 || e.status == 404 || (e.status == 401 && e.detail == "bad signature")) {
            throw SignedOutException(e.detail)
        }
        throw e
    }

    private fun pairBody(device: DeviceInfo, publicKeyB64: String): JSONObject =
        JSONObject()
            .put("name", device.name.take(128))
            .put("platform", "android")
            .put("kind", "mobile")
            .put("public_key", publicKeyB64)
            .put("app_version", device.appVersion.take(32))
            // A phone offers no device tools to the agent (no files, apps or computer control).
            .put("capabilities", JSONObject().put("tools", JSONArray()))

    private fun request(method: String, path: String, body: JSONObject?, bearer: String? = null): JSONObject {
        val conn = URL(base + path).openConnection() as HttpURLConnection
        try {
            conn.requestMethod = method
            conn.connectTimeout = timeoutMs
            conn.readTimeout = timeoutMs
            conn.instanceFollowRedirects = false
            conn.useCaches = false
            conn.setRequestProperty("Accept", "application/json")
            conn.setRequestProperty("User-Agent", userAgent)
            if (bearer != null) conn.setRequestProperty("Authorization", "Bearer $bearer")
            if (body != null) {
                conn.doOutput = true
                conn.setRequestProperty("Content-Type", "application/json")
                conn.outputStream.use { it.write(body.toString().toByteArray(Charsets.UTF_8)) }
            } else if (method == "POST") {
                conn.setFixedLengthStreamingMode(0)
                conn.doOutput = true
                conn.outputStream.close()
            }
            val status = conn.responseCode
            val stream = if (status >= 400) conn.errorStream else conn.inputStream
            val text = stream?.use { it.readBytes().toString(Charsets.UTF_8) }.orEmpty()
            if (status !in 200..299) throw ApiException(status, errorDetail(text, status))
            return if (text.isBlank()) JSONObject() else JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    companion object {
        /** FastAPI errors: {"detail": "text"} or {"detail": [{"msg": ...}, ...]} for validation. */
        fun errorDetail(text: String, status: Int): String = try {
            when (val detail = JSONObject(text).opt("detail")) {
                is String -> detail
                is JSONArray -> (0 until detail.length())
                    .mapNotNull { detail.optJSONObject(it)?.optString("msg")?.takeIf(String::isNotEmpty) }
                    .joinToString("; ")
                    .ifEmpty { "HTTP $status" }
                else -> "HTTP $status"
            }
        } catch (_: Exception) {
            "HTTP $status"
        }
    }
}
