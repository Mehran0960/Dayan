package ir.dayan.aparatagent

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import java.security.KeyFactory
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PrivateKey
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.security.spec.X509EncodedKeySpec

@RunWith(AndroidJUnit4::class)
class KeystoreRestoreTest {
    @Test
    fun keyAndAppDataSurviveUserdataImageRestore() {
        val instrumentation = InstrumentationRegistry.getInstrumentation()
        val context = instrumentation.targetContext
        val arguments = InstrumentationRegistry.getArguments()
        val mode = arguments.getString("mode")
        assertNotNull("Pass -e mode create or verify", mode)

        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)

        when (mode) {
            "create" -> {
                val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
                createProbeKey(keyStore, prefs)
            }
            "verify" -> {
                val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
                verifyRestoredProbeKey(keyStore, prefs)
            }
            "verify_data" -> verifyRestoredAppData(prefs)
            else -> throw AssertionError("Unsupported probe mode")
        }
    }

    private fun verifyRestoredAppData(prefs: android.content.SharedPreferences) {
        assertTrue("Probe app preferences were not restored", prefs.contains(KEY_PAYLOAD))
        assertTrue(
            "Restored app preference payload does not match",
            prefs.getString(KEY_PAYLOAD, null) == PROBE_PAYLOAD
        )
    }

    private fun createProbeKey(keyStore: KeyStore, prefs: android.content.SharedPreferences) {
        keyStore.deleteEntry(KEY_ALIAS)

        val generator = KeyPairGenerator.getInstance(
            KeyProperties.KEY_ALGORITHM_EC,
            ANDROID_KEYSTORE
        )
        generator.initialize(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY
            )
                .setAlgorithmParameterSpec(ECGenParameterSpec("secp256r1"))
                .setDigests(KeyProperties.DIGEST_SHA256)
                .build()
        )
        val pair = generator.generateKeyPair()
        val payload = PROBE_PAYLOAD.toByteArray(Charsets.UTF_8)
        val signer = Signature.getInstance(SIGNATURE_ALGORITHM)
        signer.initSign(pair.private)
        signer.update(payload)
        val signature = signer.sign()

        val saved = prefs.edit()
            .putString(KEY_PUBLIC, Base64.encodeToString(pair.public.encoded, Base64.NO_WRAP))
            .putString(KEY_SIGNATURE, Base64.encodeToString(signature, Base64.NO_WRAP))
            .putString(KEY_PAYLOAD, PROBE_PAYLOAD)
            .commit()
        assertTrue("Could not save Keystore probe metadata", saved)
        assertTrue("Android Keystore alias was not created", keyStore.containsAlias(KEY_ALIAS))
    }

    private fun verifyRestoredProbeKey(
        keyStore: KeyStore,
        prefs: android.content.SharedPreferences
    ) {
        assertTrue("Probe app data was not restored", prefs.contains(KEY_SIGNATURE))
        assertTrue("Android Keystore alias was not restored", keyStore.containsAlias(KEY_ALIAS))

        val publicBytes = Base64.decode(
            prefs.getString(KEY_PUBLIC, null) ?: throw AssertionError("Missing saved public key"),
            Base64.NO_WRAP
        )
        val originalSignature = Base64.decode(
            prefs.getString(KEY_SIGNATURE, null) ?: throw AssertionError("Missing saved signature"),
            Base64.NO_WRAP
        )
        val payload = (prefs.getString(KEY_PAYLOAD, null)
            ?: throw AssertionError("Missing saved payload")).toByteArray(Charsets.UTF_8)
        val publicKey = KeyFactory.getInstance("EC")
            .generatePublic(X509EncodedKeySpec(publicBytes))

        val originalVerifier = Signature.getInstance(SIGNATURE_ALGORITHM)
        originalVerifier.initVerify(publicKey)
        originalVerifier.update(payload)
        assertTrue("The original signature did not verify after restore", originalVerifier.verify(originalSignature))

        val privateKey = keyStore.getKey(KEY_ALIAS, null) as? PrivateKey
            ?: throw AssertionError("Restored Keystore private key is unavailable")
        val newSigner = Signature.getInstance(SIGNATURE_ALGORITHM)
        newSigner.initSign(privateKey)
        newSigner.update(payload)
        val freshSignature = newSigner.sign()

        val freshVerifier = Signature.getInstance(SIGNATURE_ALGORITHM)
        freshVerifier.initVerify(publicKey)
        freshVerifier.update(payload)
        assertTrue("The restored private key could not create a valid signature", freshVerifier.verify(freshSignature))
    }

    companion object {
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
        private const val SIGNATURE_ALGORITHM = "SHA256withECDSA"
        private const val KEY_ALIAS = "dayan.aparat.session.restore.probe.v1"
        private const val PREFS_NAME = "dayan_session_restore_probe"
        private const val KEY_PUBLIC = "public_key"
        private const val KEY_SIGNATURE = "signature"
        private const val KEY_PAYLOAD = "payload"
        private const val PROBE_PAYLOAD = "dayan-aparat-keystore-restore-probe-v1"
    }
}
