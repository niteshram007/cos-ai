package ai.chiefofstaff.mobile.core

import java.net.InetAddress
import java.net.ServerSocket
import kotlin.concurrent.thread
import java.util.Base64
import org.bouncycastle.crypto.params.Ed25519PublicKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Before
import org.junit.Test

/**
 * The client against a fake server that answers like backend/app/api/v1/devices.py. Plain HTTP on
 * loopback for the test only; the app itself is HTTPS-only (build check + network security config).
 */
class CosApiTest {
    private lateinit var server: ServerSocket
    private lateinit var api: CosApi
    private val requests = mutableListOf<Triple<String, String, JSONObject?>>()
    private val headers = mutableListOf<Map<String, String>>()
    private var publicKey: ByteArray? = null
    private var revoked = false
    private val deviceId = "3f0c1b9e-5d7a-4c11-9a43-0d6c2b7e8f10"

    @Before
    fun start() {
        server = ServerSocket(0, 50, InetAddress.getLoopbackAddress())
        thread(isDaemon = true) {
            while (!server.isClosed) {
                val socket = try { server.accept() } catch (_: Exception) { break }
                socket.use { serve(it) }
            }
        }
        api = CosApi("http://127.0.0.1:${server.localPort}/", "ChiefOfStaffMobile/0.1.0 (test)")
    }

    /** Minimal HTTP/1.1: one request per connection (the JVM unit-test classpath has no HTTP server). */
    private fun serve(socket: java.net.Socket) {
        val input = socket.getInputStream().buffered()
        fun line(): String {
            val sb = StringBuilder()
            while (true) {
                val c = input.read()
                if (c == -1 || c == '\n'.code) break
                if (c != '\r'.code) sb.append(c.toChar())
            }
            return sb.toString()
        }
        val (method, target) = line().split(" ").let { it[0] to it[1] }
        val hdrs = mutableMapOf<String, String>()
        while (true) {
            val h = line()
            if (h.isEmpty()) break
            val (k, v) = h.split(":", limit = 2)
            hdrs[k.trim().lowercase()] = v.trim()
        }
        val length = hdrs["content-length"]?.toInt() ?: 0
        val body = ByteArray(length).also { var n = 0; while (n < length) n += input.read(it, n, length - n) }
            .toString(Charsets.UTF_8)
        val json = body.takeIf { it.isNotBlank() }?.let(::JSONObject)
        requests += Triple(method, target, json)
        headers += hdrs
        val (status, out) = route(target.substringBefore('?'), json, hdrs["authorization"])
        val bytes = out.toString().toByteArray()
        val head = "HTTP/1.1 $status X\r\nContent-Type: application/json\r\n" +
            "Content-Length: ${bytes.size}\r\nConnection: close\r\n\r\n"
        socket.getOutputStream().apply { write(head.toByteArray()); write(bytes); flush() }
    }

    @After
    fun stop() = server.close()

    private fun detail(text: String) = JSONObject().put("detail", text)

    private fun route(path: String, json: JSONObject?, auth: String?): Pair<Int, JSONObject> = when (path) {
        "/api/v1/devices/pair-password" -> when {
            json!!.getString("password") != "right" -> 401 to detail("wrong email or password")
            !json.has("code") -> 401 to detail("mfa_required")
            json.getString("code") != "123456" -> 401 to detail("wrong code")
            else -> {
                publicKey = Base64.getDecoder().decode(json.getString("public_key"))
                201 to JSONObject().put("device_id", deviceId)
            }
        }
        "/api/v1/devices/pair" -> 400 to detail("invalid or expired pairing code")
        "/api/v1/devices/$deviceId/challenge" ->
            if (revoked) 404 to detail("unknown or revoked device") else 200 to JSONObject().put("nonce", "n-1")
        "/api/v1/devices/$deviceId/token" -> {
            val sig = Base64.getDecoder().decode(json!!.getString("signature"))
            val ok = Ed25519Signer().run {
                init(false, Ed25519PublicKeyParameters(publicKey, 0))
                val msg = "cos-device-auth:$deviceId:${json.getString("nonce")}".toByteArray()
                update(msg, 0, msg.size)
                verifySignature(sig)
            }
            if (ok) 200 to JSONObject().put("access_token", "tok-1").put("expires_in", 900)
            else 401 to detail("bad signature")
        }
        "/api/v1/devices/$deviceId/session-handoff" ->
            if (auth == "Bearer tok-1") 200 to JSONObject().put("url", "https://172.16.5.123/api/v1/auth/desktop?code=x")
            else 401 to detail("invalid or expired device token")
        "/api/v1/devices/bad/challenge" ->
            422 to JSONObject().put("detail", org.json.JSONArray().put(JSONObject().put("msg", "value is not a valid uuid")))
        else -> 404 to detail("Not Found")
    }

    private val info = DeviceInfo("Pixel 9", "0.1.0")

    @Test
    fun passwordSignInWithTwoStepThenWorkspaceLink() {
        val seed = DeviceCrypto.newSeed()
        val pub = DeviceCrypto.b64(DeviceCrypto.publicKey(seed))

        try {
            api.pairWithPassword("ceo@example.com", "right", null, info, pub)
            fail("expected mfa_required")
        } catch (e: ApiException) {
            assertEquals(401, e.status)
            assertEquals("mfa_required", e.detail)
        }
        val id = api.pairWithPassword("ceo@example.com", "right", "123456", info, pub)
        assertEquals(deviceId, id)

        val sent = requests.last().third!!
        assertEquals("android", sent.getString("platform"))
        assertEquals("mobile", sent.getString("kind"))
        assertEquals("Pixel 9", sent.getString("name"))
        assertEquals(0, sent.getJSONObject("capabilities").getJSONArray("tools").length())

        val link = api.workspaceLink(id, seed)
        assertEquals("https://172.16.5.123/api/v1/auth/desktop?code=x", link)
        assertTrue(headers.all { it["user-agent"]?.startsWith("ChiefOfStaffMobile/") == true })
        // The device token goes in a header, never in a URL.
        assertFalse(requests.any { it.second.contains("tok-1") })
    }

    @Test
    fun wrongPasswordAndWrongCode() {
        val pub = DeviceCrypto.b64(DeviceCrypto.publicKey(DeviceCrypto.newSeed()))
        val wrong = runCatching { api.pairWithPassword("a@b.c", "nope", null, info, pub) }.exceptionOrNull() as ApiException
        assertEquals("Wrong email or password.", Errors.describe(wrong, Errors.Step.SIGN_IN_PASSWORD, "h"))
        val badCode = runCatching { api.pairWithPassword("a@b.c", "right", "000000", info, pub) }.exceptionOrNull() as ApiException
        assertEquals("wrong code", badCode.detail)
    }

    @Test
    fun revokedOrRekeyedDeviceIsSignedOut() {
        val seed = DeviceCrypto.newSeed()
        api.pairWithPassword("a@b.c", "right", "123456", info, DeviceCrypto.b64(DeviceCrypto.publicKey(seed)))
        // A different key than the one paired: the server says "bad signature".
        assertTrue(runCatching { api.workspaceLink(deviceId, DeviceCrypto.newSeed()) }.exceptionOrNull() is SignedOutException)
        revoked = true
        assertTrue(runCatching { api.workspaceLink(deviceId, seed) }.exceptionOrNull() is SignedOutException)
    }

    @Test
    fun validationErrorsAreReadable() {
        val e = runCatching { api.challenge("bad") }.exceptionOrNull() as ApiException
        assertEquals(422, e.status)
        assertEquals("value is not a valid uuid", e.detail)
        assertEquals("HTTP 502", CosApi.errorDetail("<html>bad gateway</html>", 502))
    }

    @Test
    fun pairingCodeErrorsExplainCodes() {
        val e = runCatching {
            api.pairWithCode("GDM6-45QU", info, DeviceCrypto.b64(DeviceCrypto.publicKey(DeviceCrypto.newSeed())))
        }.exceptionOrNull() as ApiException
        assertTrue(Errors.describe(e, Errors.Step.SIGN_IN_CODE, "h").contains("single use"))
    }

    @Test
    fun unreachableServerAndBadCertificatesGetClearMessages() {
        val down = CosApi("http://127.0.0.1:1", "ua", timeoutMs = 2_000)
        val e = runCatching { down.challenge(deviceId) }.exceptionOrNull()!!
        assertTrue(Errors.describe(e, Errors.Step.WORKSPACE, "172.16.5.123").startsWith("Can't reach the COS server"))
        val tls = javax.net.ssl.SSLHandshakeException("PKIX path building failed")
        assertTrue(Errors.describe(tls, Errors.Step.WORKSPACE, "h").startsWith("Couldn't verify"))
    }
}
