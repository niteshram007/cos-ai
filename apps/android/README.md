# COS AI for Android

A native Kotlin shell around the COS AI workspace. It pairs the phone as a device (Ed25519 key
sealed in the Android Keystore), signs in with password and two-step code or a pairing code, and
shows the web workspace in a WebView locked to the server origin. It trusts the server's private
CA for the server host only.

The plan, the build steps, signing, the release process and the open items are in
[docs/runbooks/android-app.md](../../docs/runbooks/android-app.md).

```bash
export JAVA_HOME=~/android-toolchain/jdk-17 ANDROID_HOME=~/android-toolchain/sdk
cp /path/to/ca.crt certs/cos-ca.crt          # server's private CA (public cert), gitignored
./gradlew testDebugUnitTest assembleDebug    # → app/build/outputs/apk/debug/app-debug.apk
```

| Path | What |
|---|---|
| `app/build.gradle.kts` | Build settings (`cos.*` properties) and the generated network security config |
| `core/CosApi.kt` | Device API: pair, challenge, token, session handoff |
| `core/DeviceCrypto.kt`, `core/KeySealer.kt`, `core/DeviceStore.kt` | Device key and pairing storage |
| `core/NavPolicy.kt` | Where the WebView may navigate (mirrors the desktop's `workspace.rs`) |
| `SignInActivity.kt`, `WorkspaceActivity.kt` | The two screens |
