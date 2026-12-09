package ai.chiefofstaff.mobile.core

import java.net.ConnectException
import java.net.NoRouteToHostException
import java.net.SocketTimeoutException
import java.net.UnknownHostException
import java.security.cert.CertificateException
import javax.net.ssl.SSLException

/** Human messages for what went wrong talking to the server. */
object Errors {
    enum class Step { SIGN_IN_PASSWORD, SIGN_IN_CODE, WORKSPACE }

    fun describe(error: Throwable, step: Step, serverHost: String): String {
        if (error is ApiException) return describeApi(error, step)
        val chain = generateSequence(error) { it.cause }.take(10).toList()
        if (chain.any { it is CertificateException || it is SSLException }) {
            return "Couldn't verify the COS server's certificate, so the app did not connect. " +
                "This build trusts only the server's own certificate authority for $serverHost; " +
                "if the server's certificate changed, ask your administrator for an updated app."
        }
        if (chain.any {
                it is UnknownHostException || it is ConnectException ||
                    it is NoRouteToHostException || it is SocketTimeoutException
            }
        ) {
            return "Can't reach the COS server at $serverHost. Check that this phone is on the " +
                "office network or VPN, then try again."
        }
        return "Something went wrong: ${error.message ?: error.javaClass.simpleName}"
    }

    private fun describeApi(e: ApiException, step: Step): String = when {
        e.status == 429 -> e.detail.replaceFirstChar(Char::uppercase)
        e.status == 401 && e.detail == "wrong code" -> "That two-step code didn't work. Try the current code."
        e.status == 401 && step == Step.SIGN_IN_PASSWORD -> "Wrong email or password."
        e.status == 404 && step == Step.SIGN_IN_PASSWORD ->
            "Password sign-in isn't turned on for this server. Use a pairing code instead."
        e.status == 403 && step == Step.SIGN_IN_PASSWORD -> "This account is suspended."
        e.status in 400..499 && step == Step.SIGN_IN_CODE ->
            "That pairing code didn't work (${e.detail}). Codes are single use and last 10 minutes."
        e.status >= 500 -> "The COS server had a problem (HTTP ${e.status}). Try again in a minute."
        else -> e.detail.replaceFirstChar(Char::uppercase)
    }
}
