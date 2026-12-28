#!/usr/bin/env bash
# Builds Sabr.apk without Gradle. Needs a JDK, zip, and:
#   ORT_AAR=<onnxruntime-android-1.32.0.aar from repo1.maven.org/maven2/com/microsoft/onnxruntime/onnxruntime-android>
#   BUILD_TOOLS=<sdk>/build-tools/35.x  ANDROID_JAR=<sdk>/platforms/android-35/android.jar
#   KEYSTORE=<your .jks>  KEYSTORE_PASS_FILE=<file holding its password>   (keep both out of git)
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"; root="$here/.."; out="$(mktemp -d)"; trap 'rm -rf "$out"' EXIT
VERSION_CODE="${VERSION_CODE:-5}"; VERSION="${VERSION:-0.5}"
mkdir -p "$out/assets/web" "$out/assets/sabr" "$out/res/drawable" "$out/classes"
cp "$root/index.html" "$root/manifest.webmanifest" "$out/assets/"
cp -r "$root/web/"{app.js,asr.js,listen.js,match.js,style.css,icon-192.png,icon-512.png,vendor} "$out/assets/web/"
rm "$out/assets/web/vendor/"ort-wasm*      # browser engine, not used by the app
unzip -q "$ORT_AAR" classes.jar 'jni/arm*' -d "$out/ort"
mv "$out/ort/jni" "$out/lib"
cp "$here/ONNXRUNTIME-LICENSE.txt" "$out/assets/"
cp "$root/sabr/"{quran.json,AmiriQuran-Regular.ttf,OFL.txt} "$out/assets/sabr/"
cp "$root/web/icon-192.png" "$out/res/drawable/icon.png"
"$BUILD_TOOLS/aapt2" compile --dir "$out/res" -o "$out/res.zip"
"$BUILD_TOOLS/aapt2" link -I "$ANDROID_JAR" --manifest "$here/AndroidManifest.xml" -A "$out/assets" "$out/res.zip" \
  --min-sdk-version 26 --target-sdk-version 34 --version-code "$VERSION_CODE" --version-name "$VERSION" -o "$out/base.apk"
javac -Xlint:-options --release 11 -classpath "$ANDROID_JAR:$out/ort/classes.jar" -d "$out/classes" "$here/"*.java
"$BUILD_TOOLS/d8" --release --min-api 26 --lib "$ANDROID_JAR" --output "$out" $(find "$out/classes" -name '*.class') "$out/ort/classes.jar"
(cd "$out" && zip -qj base.apk classes.dex && zip -qr base.apk lib)
"$BUILD_TOOLS/zipalign" -f -p 4 "$out/base.apk" "$out/aligned.apk"
"$BUILD_TOOLS/apksigner" sign --ks "$KEYSTORE" --ks-pass "file:$KEYSTORE_PASS_FILE" --out "$root/Sabr.apk" "$out/aligned.apk"
rm -f "$root/Sabr.apk.idsig"
"$BUILD_TOOLS/apksigner" verify --print-certs "$root/Sabr.apk" | head -3
