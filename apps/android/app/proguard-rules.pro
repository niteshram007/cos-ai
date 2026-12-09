# Only BouncyCastle's lightweight Ed25519 classes are used, directly (no JCA provider, no
# reflection), so R8 keeps what is referenced. Silence warnings for parts of BC we never load.
-dontwarn javax.naming.**
-dontwarn org.bouncycastle.jsse.**
-dontwarn org.bouncycastle.jce.provider.**
