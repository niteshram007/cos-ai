package ai.chiefofstaff.mobile

import ai.chiefofstaff.mobile.core.Errors
import ai.chiefofstaff.mobile.core.Nav
import ai.chiefofstaff.mobile.core.NavPolicy
import ai.chiefofstaff.mobile.core.Origin
import ai.chiefofstaff.mobile.core.SignedOutException
import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.net.http.SslError
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.View
import android.webkit.CookieManager
import android.webkit.RenderProcessGoneDetail
import android.webkit.SslErrorHandler
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.ProgressBar
import android.widget.TextView
import android.window.OnBackInvokedDispatcher
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * The COS AI workspace (the web app) from the paired server, in a WebView locked to the server's
 * origin and signed in with a session bound to this phone. Mirrors the desktop workspace window
 * (apps/desktop/src-tauri/src/workspace.rs):
 *
 * - sign-in: device key → `POST /devices/{id}/session-handoff` → load the one-time link; the server
 *   sets the session cookie and redirects to /app;
 * - the page gets no JavaScript bridge; it reaches the shell only by navigating to
 *   `/__desktop/reauth` (or landing on /login), which signs in again;
 * - other origins open outside the app; certificate errors are never bypassed.
 */
class WorkspaceActivity : Activity() {
    private val io: ExecutorService = Executors.newSingleThreadExecutor()
    private val origin: Origin = Cos.serverOrigin
    private var lastReauth = 0L
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    /** The current main-frame load failed; keep the error overlay up when it "finishes". */
    private var loadFailed = false

    private lateinit var web: WebView
    private lateinit var overlay: View
    private lateinit var overlayText: TextView
    private lateinit var overlayProgress: ProgressBar
    private lateinit var retry: Button
    private lateinit var signOut: Button

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (Cos.store(this).load() == null) {
            toSignIn(null)
            return
        }
        setContentView(R.layout.activity_workspace)
        web = findViewById(R.id.web)
        overlay = findViewById(R.id.overlay)
        overlayText = findViewById(R.id.overlay_text)
        overlayProgress = findViewById(R.id.overlay_progress)
        retry = findViewById(R.id.overlay_retry)
        signOut = findViewById(R.id.overlay_sign_out)
        retry.setOnClickListener { openWorkspace() }
        signOut.setOnClickListener { signOut(null) }
        configureWebView()
        registerBack()
        if (savedInstanceState == null || web.restoreState(savedInstanceState) == null) {
            openWorkspace()
        } else {
            overlay.visibility = View.GONE
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        if (::web.isInitialized) web.saveState(outState)
    }

    override fun onDestroy() {
        io.shutdownNow()
        if (::web.isInitialized) {
            web.stopLoading()
            web.destroy()
        }
        super.onDestroy()
    }

    // --- sign-in -------------------------------------------------------------------------------

    /** Fetches a one-time sign-in link with the device key and loads it. */
    private fun openWorkspace() {
        showOverlay(getString(R.string.opening_workspace), busy = true)
        lastReauth = SystemClock.elapsedRealtime()
        val context = applicationContext
        io.execute {
            try {
                val paired = Cos.store(context).load() ?: throw SignedOutException("not paired")
                val link = Cos.api.workspaceLink(paired.deviceId, paired.seed)
                paired.seed.fill(0)
                if (Origin.of(link) != origin) {
                    // PUBLIC_BASE_URL on the server differs from the address this app was built for.
                    throw IllegalStateException(
                        "the server sent a sign-in link for another address; " +
                            "rebuild the app with cos.serverUrl set to the server's PUBLIC_BASE_URL"
                    )
                }
                runOnUiThread {
                    if (!isDestroyed) web.loadUrl(link)
                }
            } catch (e: SignedOutException) {
                Log.i(TAG, "device no longer paired: ${e.message}")
                runOnUiThread {
                    signOut("This phone was signed out (it may have been revoked under Devices). Sign in again.")
                }
            } catch (e: Exception) {
                Log.w(TAG, "could not open the workspace", e)
                runOnUiThread { showError(Errors.describe(e, Errors.Step.WORKSPACE, Cos.serverHost)) }
            }
        }
    }

    /** A page that keeps bouncing to /login is not re-signed in more than once per 10 s. */
    private fun reauthAllowed(): Boolean =
        SystemClock.elapsedRealtime() - lastReauth > REAUTH_MIN_INTERVAL_MS

    private fun signOut(message: String?) {
        Cos.store(this).clear()
        CookieManager.getInstance().removeAllCookies(null)
        if (::web.isInitialized) {
            web.clearCache(true)
            web.clearHistory()
        }
        toSignIn(message)
    }

    private fun toSignIn(message: String?) {
        val intent = Intent(this, SignInActivity::class.java)
        if (message != null) intent.putExtra(SignInActivity.EXTRA_MESSAGE, message)
        startActivity(intent)
        finish()
    }

    // --- WebView -------------------------------------------------------------------------------

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        WebView.setWebContentsDebuggingEnabled(BuildConfig.DEBUG)
        CookieManager.getInstance().apply {
            setAcceptCookie(true)
            setAcceptThirdPartyCookies(web, false)
        }
        web.settings.apply {
            javaScriptEnabled = true
            domStorageEnabled = true
            allowFileAccess = false
            allowContentAccess = false
            mixedContentMode = WebSettings.MIXED_CONTENT_NEVER_ALLOW
            setSupportMultipleWindows(false) // target=_blank / window.open navigate this view (policy applies)
            javaScriptCanOpenWindowsAutomatically = false
            mediaPlaybackRequiresUserGesture = true
            userAgentString = Cos.webUserAgent(this@WorkspaceActivity)
        }
        web.webViewClient = Client()
        web.webChromeClient = Chrome()
    }

    private inner class Client : WebViewClient() {
        override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
            val url = request.url.toString()
            val nav = NavPolicy.decide(origin, url)
            if (!request.isForMainFrame) return nav != Nav.Allow
            return when (nav) {
                Nav.Allow -> false
                Nav.External -> {
                    openExternal(request.url)
                    true
                }
                Nav.Reauth -> {
                    if (reauthAllowed()) openWorkspace() else Log.w(TAG, "re-authentication requested again too soon")
                    true
                }
                is Nav.Login -> when {
                    nav.error == "desktop_link_invalid" -> {
                        showError(
                            "The COS server did not accept this app's sign-in link. The server " +
                                "needs the update that recognises the Android app (see the Android runbook)."
                        )
                        true
                    }
                    reauthAllowed() -> {
                        openWorkspace()
                        true
                    }
                    else -> false // just re-signed in and bounced again: let the page show
                }
                Nav.Block -> {
                    Log.w(TAG, "blocked navigation to ${request.url.scheme}://${request.url.host}")
                    true
                }
            }
        }

        override fun onPageStarted(view: WebView, url: String, favicon: android.graphics.Bitmap?) {
            loadFailed = false
        }

        override fun onPageFinished(view: WebView, url: String) {
            if (!loadFailed && NavPolicy.decide(origin, url) == Nav.Allow) overlay.visibility = View.GONE
        }

        @SuppressLint("WebViewClientOnReceivedSslError")
        override fun onReceivedSslError(view: WebView, handler: SslErrorHandler, error: SslError) {
            // Never proceed: a certificate the app does not trust means we do not talk to that host.
            handler.cancel()
            if (Origin.of(error.url) == origin) {
                loadFailed = true
                showError(Errors.describe(javax.net.ssl.SSLException("certificate"), Errors.Step.WORKSPACE, Cos.serverHost))
            }
        }

        override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
            if (request.isForMainFrame) {
                loadFailed = true
                showError(
                    "Couldn't load your workspace (${error.description}). Check that this phone " +
                        "can reach ${Cos.serverHost}, then try again."
                )
            }
        }

        override fun onRenderProcessGone(view: WebView, detail: RenderProcessGoneDetail): Boolean {
            Log.w(TAG, "WebView renderer gone (crash=${detail.didCrash()}); restarting")
            recreate()
            return true
        }
    }

    private inner class Chrome : WebChromeClient() {
        /** `<input type=file>` in the workspace (document upload) uses the system picker. */
        override fun onShowFileChooser(
            webView: WebView,
            callback: ValueCallback<Array<Uri>>,
            params: FileChooserParams,
        ): Boolean {
            fileCallback?.onReceiveValue(null)
            fileCallback = callback
            return try {
                @Suppress("DEPRECATION")
                startActivityForResult(params.createIntent(), REQUEST_FILE)
                true
            } catch (_: ActivityNotFoundException) {
                fileCallback = null
                false
            }
        }
    }

    @Deprecated("Framework Activity result API; fine without AndroidX.")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == REQUEST_FILE) {
            fileCallback?.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data))
            fileCallback = null
            return
        }
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
    }

    private fun openExternal(uri: Uri) {
        val intent = Intent(Intent.ACTION_VIEW, uri).addCategory(Intent.CATEGORY_BROWSABLE)
        try {
            startActivity(intent)
        } catch (_: ActivityNotFoundException) {
            Log.w(TAG, "no app to open ${uri.scheme} links")
        }
    }

    // --- chrome around the page ----------------------------------------------------------------

    private fun registerBack() {
        if (Build.VERSION.SDK_INT >= 33) {
            onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) {
                goBackOrFinish()
            }
        }
    }

    /** Below Android 13 only; from 13 on, [registerBack]'s OnBackInvokedCallback handles back (incl. predictive back). */
    @SuppressLint("GestureBackNavigation")
    @Deprecated("Used below Android 13 only.")
    override fun onBackPressed() {
        goBackOrFinish()
    }

    private fun goBackOrFinish() {
        if (::web.isInitialized && overlay.visibility != View.VISIBLE && web.canGoBack()) web.goBack() else finish()
    }

    private fun showOverlay(text: String, busy: Boolean) {
        overlay.visibility = View.VISIBLE
        overlayText.text = text
        overlayProgress.visibility = if (busy) View.VISIBLE else View.GONE
        retry.visibility = if (busy) View.GONE else View.VISIBLE
        signOut.visibility = if (busy) View.GONE else View.VISIBLE
    }

    private fun showError(text: String) = showOverlay(text, busy = false)

    private companion object {
        const val TAG = "CosWorkspace"
        const val REQUEST_FILE = 41
        const val REAUTH_MIN_INTERVAL_MS = 10_000L
    }
}
