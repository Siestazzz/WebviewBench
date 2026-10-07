#!/usr/bin/env bash
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SDK=${ANDROID_SDK_ROOT:?Set ANDROID_SDK_ROOT}
BT="$SDK/build-tools/36.0.0"
OUT="$HERE/../../.state/ca-smoke-build"
mkdir -p "$OUT/classes" "$OUT/dex"
"$BT/aapt2" link -o "$OUT/resources.apk" -I "$SDK/platforms/android-36/android.jar" --manifest "$HERE/AndroidManifest.xml"
javac -source 8 -target 8 -classpath "$SDK/platforms/android-36/android.jar" -d "$OUT/classes" "$HERE/MainActivity.java"
jar cf "$OUT/classes.jar" -C "$OUT/classes" .
"$BT/d8" --lib "$SDK/platforms/android-36/android.jar" --min-api 29 --output "$OUT/dex" "$OUT/classes.jar"
cp "$OUT/resources.apk" "$OUT/unsigned.apk"
python3 - "$OUT" <<'PY'
from pathlib import Path
import sys, zipfile
p=Path(sys.argv[1])
with zipfile.ZipFile(p/'unsigned.apk', 'a') as z:
    z.write(p/'dex/classes.dex', 'classes.dex')
PY
"$BT/zipalign" -f 4 "$OUT/unsigned.apk" "$OUT/aligned.apk"
if [ ! -f "$OUT/debug.keystore" ]; then
  keytool -genkeypair -keystore "$OUT/debug.keystore" -storepass android -keypass android -alias ca-smoke -keyalg RSA -keysize 2048 -validity 3650 -dname 'CN=WebViewBench CA Smoke'
fi
"$BT/apksigner" sign --ks "$OUT/debug.keystore" --ks-pass pass:android --out "$OUT/ca-smoke.apk" "$OUT/aligned.apk"
"$BT/apksigner" verify "$OUT/ca-smoke.apk"
echo "$OUT/ca-smoke.apk"
