package ai.chiefofstaff.mobile.core

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Test

class DeviceCryptoTest {
    private fun hex(s: String) = s.chunked(2).map { it.toInt(16).toByte() }.toByteArray()

    /** RFC 8032 §7.1, TEST 1 and TEST 2: the server (Python `cryptography`) verifies the same way. */
    @Test
    fun matchesRfc8032Vectors() {
        val seed1 = hex("9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60")
        assertArrayEquals(
            hex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a"),
            DeviceCrypto.publicKey(seed1),
        )
        assertArrayEquals(
            hex(
                "e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b"
            ),
            DeviceCrypto.sign(seed1, ByteArray(0)),
        )
        val seed2 = hex("4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb")
        assertArrayEquals(
            hex("3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c"),
            DeviceCrypto.publicKey(seed2),
        )
        assertArrayEquals(
            hex(
                "92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00"
            ),
            DeviceCrypto.sign(seed2, hex("72")),
        )
    }

    @Test
    fun authMessageMatchesServerFormat() {
        assertEquals(
            "cos-device-auth:0b8e6f2a-1111-4c4c-9e9e-123456789abc:nonce-abc",
            String(DeviceCrypto.authMessage("0b8e6f2a-1111-4c4c-9e9e-123456789abc", "nonce-abc")),
        )
    }

    @Test
    fun publicKeyIsBase64Of32BytesWithinServerLimits() {
        val b64 = DeviceCrypto.b64(DeviceCrypto.publicKey(DeviceCrypto.newSeed()))
        // PairIn.public_key: min_length=40, max_length=64 (base64 of 32 bytes is 44 chars).
        assertEquals(44, b64.length)
    }

    @Test
    fun seedsAreRandom() {
        assertNotEquals(DeviceCrypto.newSeed().toList(), DeviceCrypto.newSeed().toList())
    }
}
