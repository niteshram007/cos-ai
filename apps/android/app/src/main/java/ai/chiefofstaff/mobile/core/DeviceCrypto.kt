package ai.chiefofstaff.mobile.core

import java.security.SecureRandom
import java.util.Base64
import org.bouncycastle.crypto.params.Ed25519PrivateKeyParameters
import org.bouncycastle.crypto.signers.Ed25519Signer

/**
 * The device key: Ed25519, as the server expects (docs/device-protocol.md §1-2).
 *
 * The 32-byte seed is generated on the phone and stored only sealed by an Android Keystore key
 * (see [KeySealer]); it never leaves the phone. Only the raw 32-byte public key is sent.
 */
object DeviceCrypto {
    const val SEED_BYTES = 32

    fun newSeed(): ByteArray = ByteArray(SEED_BYTES).also { SecureRandom().nextBytes(it) }

    fun publicKey(seed: ByteArray): ByteArray = privateKey(seed).generatePublicKey().encoded

    fun sign(seed: ByteArray, message: ByteArray): ByteArray =
        Ed25519Signer().run {
            init(true, privateKey(seed))
            update(message, 0, message.size)
            generateSignature()
        }

    /** What the server verifies at `POST /devices/{id}/token` (backend/app/devices/service.py). */
    fun authMessage(deviceId: String, nonce: String): ByteArray =
        "cos-device-auth:$deviceId:$nonce".toByteArray(Charsets.UTF_8)

    fun b64(bytes: ByteArray): String = Base64.getEncoder().encodeToString(bytes)

    private fun privateKey(seed: ByteArray): Ed25519PrivateKeyParameters {
        require(seed.size == SEED_BYTES) { "device key seed must be $SEED_BYTES bytes" }
        return Ed25519PrivateKeyParameters(seed, 0)
    }
}
