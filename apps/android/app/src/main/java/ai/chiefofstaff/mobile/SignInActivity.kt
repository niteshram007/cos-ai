package ai.chiefofstaff.mobile

import ai.chiefofstaff.mobile.core.ApiException
import ai.chiefofstaff.mobile.core.DeviceCrypto
import ai.chiefofstaff.mobile.core.Errors
import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.Button
import android.widget.EditText
import android.widget.ProgressBar
import android.widget.TextView
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/**
 * Sign-in that pairs this phone: email + password (+ two-step code when the server answers
 * `mfa_required`), or a pairing code from Devices → Pair a device. Same server endpoints as the
 * desktop app (`/devices/pair-password`, `/devices/pair`), with platform=android, kind=mobile.
 */
class SignInActivity : Activity() {
    private enum class Mode { PASSWORD, CODE }

    private val io: ExecutorService = Executors.newSingleThreadExecutor()
    private var mode = Mode.PASSWORD

    /** Kept across the two-step retry so one sign-in creates one key. Never persisted unsealed. */
    private var seed: ByteArray? = null

    private lateinit var email: EditText
    private lateinit var password: EditText
    private lateinit var mfaGroup: View
    private lateinit var mfaCode: EditText
    private lateinit var passwordGroup: View
    private lateinit var codeGroup: View
    private lateinit var pairingCode: EditText
    private lateinit var message: TextView
    private lateinit var submit: Button
    private lateinit var toggle: Button
    private lateinit var progress: ProgressBar

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_sign_in)
        email = findViewById(R.id.email)
        password = findViewById(R.id.password)
        mfaGroup = findViewById(R.id.mfa_group)
        mfaCode = findViewById(R.id.mfa_code)
        passwordGroup = findViewById(R.id.password_group)
        codeGroup = findViewById(R.id.code_group)
        pairingCode = findViewById(R.id.pairing_code)
        message = findViewById(R.id.message)
        submit = findViewById(R.id.submit)
        toggle = findViewById(R.id.toggle_mode)
        progress = findViewById(R.id.progress)
        findViewById<TextView>(R.id.server).text = getString(R.string.server_label, Cos.serverUrl)

        intent.getStringExtra(EXTRA_MESSAGE)?.let(::showMessage)
        submit.setOnClickListener { submit() }
        toggle.setOnClickListener { setMode(if (mode == Mode.PASSWORD) Mode.CODE else Mode.PASSWORD) }
    }

    override fun onDestroy() {
        io.shutdownNow()
        seed?.fill(0)
        super.onDestroy()
    }

    private fun setMode(next: Mode) {
        mode = next
        passwordGroup.visibility = if (next == Mode.PASSWORD) View.VISIBLE else View.GONE
        codeGroup.visibility = if (next == Mode.CODE) View.VISIBLE else View.GONE
        submit.setText(if (next == Mode.PASSWORD) R.string.sign_in else R.string.pair)
        toggle.setText(if (next == Mode.PASSWORD) R.string.use_pairing_code else R.string.use_password)
        message.visibility = View.GONE
    }

    private fun submit() {
        val emailText = email.text.toString().trim()
        val passwordText = password.text.toString()
        val mfaText = mfaCode.text.toString().takeIf { mfaGroup.visibility == View.VISIBLE }
        val codeText = pairingCode.text.toString().trim()
        if (mode == Mode.PASSWORD && (emailText.isEmpty() || passwordText.isEmpty())) {
            showMessage("Enter your work email and password.")
            return
        }
        if (mode == Mode.CODE && codeText.length < 8) {
            showMessage("Enter the 8-character pairing code.")
            return
        }
        setBusy(true)
        val currentMode = mode
        val info = Cos.deviceInfo(this)
        io.execute {
            val key = seed ?: DeviceCrypto.newSeed().also { seed = it }
            val publicKey = DeviceCrypto.b64(DeviceCrypto.publicKey(key))
            try {
                val deviceId = when (currentMode) {
                    Mode.PASSWORD -> Cos.api.pairWithPassword(emailText, passwordText, mfaText, info, publicKey)
                    Mode.CODE -> Cos.api.pairWithCode(codeText, info, publicKey)
                }
                Cos.store(this).save(deviceId, key)
                runOnUiThread {
                    startActivity(Intent(this, WorkspaceActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP))
                    finish()
                }
            } catch (e: ApiException) {
                runOnUiThread {
                    setBusy(false)
                    if (e.status == 401 && e.detail == "mfa_required") {
                        mfaGroup.visibility = View.VISIBLE
                        mfaCode.requestFocus()
                        showMessage("This account uses two-step verification. Enter your code.")
                    } else {
                        showMessage(Errors.describe(e, step(currentMode), Cos.serverHost))
                    }
                }
            } catch (e: Exception) {
                runOnUiThread {
                    setBusy(false)
                    showMessage(Errors.describe(e, step(currentMode), Cos.serverHost))
                }
            }
        }
    }

    private fun step(mode: Mode) =
        if (mode == Mode.PASSWORD) Errors.Step.SIGN_IN_PASSWORD else Errors.Step.SIGN_IN_CODE

    private fun setBusy(busy: Boolean) {
        submit.isEnabled = !busy
        toggle.isEnabled = !busy
        progress.visibility = if (busy) View.VISIBLE else View.GONE
        if (busy) message.visibility = View.GONE
    }

    private fun showMessage(text: String) {
        message.text = text
        message.visibility = View.VISIBLE
    }

    companion object {
        const val EXTRA_MESSAGE = "message"
    }
}
