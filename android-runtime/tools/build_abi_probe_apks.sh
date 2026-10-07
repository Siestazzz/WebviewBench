#!/usr/bin/env bash
set -Eeuo pipefail

TOOLS_SDK="${ANDROID_TOOLS_SDK:-/home/d3008/phy/workspace/languages/Android/Sdk}"
NDK_ROOT="${WVB_ANDROID_NDK_ROOT:-/HDD/d3008/webviewbench-android12-houdini/probe-sdk/ndk/27.2.12479018}"
WORK_ROOT="${WVB_ANDROID_IMAGE_WORK_ROOT:-/HDD/d3008/webviewbench-android12-houdini}"
BUILD_TOOLS="${ANDROID_BUILD_TOOLS_VERSION:-36.0.0}"
ANDROID_JAR="$TOOLS_SDK/platforms/android-36/android.jar"
BT="$TOOLS_SDK/build-tools/$BUILD_TOOLS"
JDK_BIN="${JAVA_HOME:-/home/d3008/phy/workspace/languages/Java/jdk-21.0.8}/bin"
TOOLCHAIN="$NDK_ROOT/toolchains/llvm/prebuilt/linux-x86_64/bin"
PROBE_ROOT="$WORK_ROOT/abi-probes"
SRC="$PROBE_ROOT/src"
BUILD="$PROBE_ROOT/build"
OUT="$PROBE_ROOT/output"

die() { echo "error: $*" >&2; exit 1; }
for path in "$ANDROID_JAR" "$BT/aapt2" "$BT/d8" "$BT/apksigner" "$BT/zipalign" "$JDK_BIN/javac" "$JDK_BIN/keytool" "$NDK_ROOT/source.properties"; do
  [[ -e "$path" ]] || die "missing probe build dependency: $path"
done
command -v 7z >/dev/null || die "missing host tool: 7z"

rm -rf "$SRC" "$BUILD" "$OUT"
mkdir -p "$SRC/dev/webviewbench/abiprobe" "$BUILD/classes" "$BUILD/dex" "$OUT"

cat > "$SRC/dev/webviewbench/abiprobe/ProbeActivity.java" <<'JAVA'
package dev.webviewbench.abiprobe;

import android.app.Activity;
import android.os.Bundle;
import android.util.Log;
import android.widget.TextView;

public final class ProbeActivity extends Activity {
    private static native int nativeCode();

    static {
        System.loadLibrary("abiprobe");
    }

    @Override
    public void onCreate(Bundle state) {
        super.onCreate(state);
        int code = nativeCode();
        String result = "WVB_ABI_PROBE=" + code;
        Log.i("WVB_ABI_PROBE", result);
        TextView view = new TextView(this);
        view.setText(result);
        setContentView(view);
    }
}
JAVA

cat > "$SRC/probe.c" <<'C'
typedef int jint;
typedef void JNIEnv;
typedef void *jclass;

__attribute__((visibility("default")))
jint Java_dev_webviewbench_abiprobe_ProbeActivity_nativeCode(JNIEnv *env, jclass clazz) {
    (void)env;
    (void)clazz;
    return PROBE_CODE;
}
C

"$JDK_BIN/javac" -source 8 -target 8 -classpath "$ANDROID_JAR" -d "$BUILD/classes"   "$SRC/dev/webviewbench/abiprobe/ProbeActivity.java"
"$BT/d8" --min-api 31 --output "$BUILD/dex"   "$BUILD/classes/dev/webviewbench/abiprobe/ProbeActivity.class"
"$JDK_BIN/keytool" -genkeypair -noprompt -keystore "$BUILD/probe.keystore"   -storepass android -keypass android -alias probe -keyalg RSA -keysize 2048   -validity 3650 -dname "CN=WebViewBench ABI Probe,O=Local Research,C=XX" >/dev/null 2>&1

abis=(x86_64 arm64-v8a)
triples=(x86_64-linux-android31 aarch64-linux-android31)
codes=(6464 6468)
packages=(x8664 arm64)

for i in "${!abis[@]}"; do
  abi="${abis[$i]}"
  triple="${triples[$i]}"
  code="${codes[$i]}"
  package="dev.webviewbench.abiprobe.${packages[$i]}"
  stage="$BUILD/$abi"
  mkdir -p "$stage/package/lib/$abi"
  cat > "$stage/AndroidManifest.xml" <<EOF
<manifest xmlns:android="http://schemas.android.com/apk/res/android" package="$package">
  <uses-sdk android:minSdkVersion="31" android:targetSdkVersion="31"/>
  <application android:label="WVB ABI Probe $abi" android:theme="@android:style/Theme.Material.Light.NoActionBar">
    <activity android:name="dev.webviewbench.abiprobe.ProbeActivity" android:exported="true">
      <intent-filter>
        <action android:name="android.intent.action.MAIN"/>
        <category android:name="android.intent.category.LAUNCHER"/>
      </intent-filter>
    </activity>
  </application>
</manifest>
EOF
  compiler="$TOOLCHAIN/$triple-clang"
  [[ -x "$compiler" ]] || die "missing NDK compiler: $compiler"
  "$compiler" -fPIC -shared -nostdlib -Wl,-soname,libabiprobe.so     -DPROBE_CODE="$code" "$SRC/probe.c" -o "$stage/package/lib/$abi/libabiprobe.so"
  "$BT/aapt2" link -I "$ANDROID_JAR" --manifest "$stage/AndroidManifest.xml"     --min-sdk-version 31 --target-sdk-version 31 --version-code 1 --version-name 1.0     -o "$stage/unsigned.apk"
  cp "$BUILD/dex/classes.dex" "$stage/package/classes.dex"
  (cd "$stage/package" && 7z a -tzip "$stage/unsigned.apk" classes.dex "lib/$abi/libabiprobe.so" >/dev/null)
  "$BT/zipalign" -f 4 "$stage/unsigned.apk" "$stage/aligned.apk"
  "$BT/apksigner" sign --ks "$BUILD/probe.keystore" --ks-pass pass:android     --key-pass pass:android --ks-key-alias probe --out "$OUT/probe-$abi.apk" "$stage/aligned.apk"
  "$BT/apksigner" verify "$OUT/probe-$abi.apk"
  echo "$package $abi $code $OUT/probe-$abi.apk"
done

sha256sum "$OUT"/*.apk > "$OUT/SHA256SUMS"
