#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
SDK="${ANDROID_HOME:-/opt/android-sdk}"
PLATFORM="$SDK/platforms/android-34/android.jar"
BT="$SDK/build-tools/35.0.0"

AAPT2="$BT/aapt2"
D8="$BT/d8"
ZIPALIGN="$BT/zipalign"
APKSIGNER="$BT/apksigner"

WORK="$ROOT/build"
rm -rf "$WORK"
mkdir -p "$WORK/gen" "$WORK/classes" "$WORK/compiled" "$WORK/apk" "$WORK/assets"
STATIC="$ROOT/../dashboard/static"
if [ -d "$STATIC" ]; then
  cp "$STATIC/phone.css" "$STATIC/phone_agent.js" "$STATIC/phone_mindmap.js" "$STATIC/phone_headlines.js" "$STATIC/phone_live.js" "$STATIC/phone.js" "$STATIC/icon.svg" "$WORK/assets/"
  sed -e 's|href="/phone.css"|href="phone.css"|g' \
      -e 's|src="/phone_agent.js"|src="phone_agent.js"|g' \
      -e 's|src="/phone_mindmap.js"|src="phone_mindmap.js"|g' \
      -e 's|src="/phone_headlines.js"|src="phone_headlines.js"|g' \
      -e 's|src="/phone_live.js"|src="phone_live.js"|g' \
      -e 's|src="/phone.js"|src="phone.js"|g' \
      -e 's|href="/icon.svg"|href="icon.svg"|g' \
      -e 's|href="/manifest.webmanifest"|href="#"|g' \
      -e 's|<title>Jarvis</title>|<title>Jarvis Creator</title>|g' \
      -e 's|<div class="brand">J<em>A</em>RVIS</div>|<div class="brand">J<em>A</em>RVIS <small style="font-size:10px;opacity:.85;">CREATOR</small></div>|g' \
      -e 's|<script src="phone_agent.js"></script>|<script>window.JARVIS_CREATOR_MODE=true;window.JARVIS_CREATOR_LEVEL=5;</script>\n  <script src="phone_agent.js"></script>|g' \
      "$STATIC/phone.html" > "$WORK/assets/phone.html"
fi

echo "[1/6] Compiling resources with aapt2..."
"$AAPT2" compile --dir "$ROOT/res" -o "$WORK/compiled/res.zip"

echo "[2/6] Linking resources and manifest..."
"$AAPT2" link \
  -I "$PLATFORM" \
  --manifest "$ROOT/AndroidManifest.xml" \
  --java "$WORK/gen" \
  -A "$WORK/assets" \
  -o "$WORK/apk/base.apk" \
  "$WORK/compiled/res.zip"

echo "[3/6] Compiling Java sources..."
javac --release 8 \
  -cp "$PLATFORM" \
  -d "$WORK/classes" \
  "$WORK/gen/com/jarvis/creator/R.java" \
  "$ROOT"/src/com/jarvis/creator/*.java

echo "[4/6] Converting bytecode to DEX with d8..."
"$D8" --min-api 26 --lib "$PLATFORM" --output "$WORK/apk" \
  $(find "$WORK/classes" -name '*.class')

echo "[5/6] Packaging and aligning APK..."
(cd "$WORK/apk" && zip -q -u base.apk classes.dex)
LLAMA_SO="${LLAMA_SO:-/home/antigravity/llama_android_build/libjarvis_llama.so}"
if [ -f "$LLAMA_SO" ]; then
  echo "    Bundling native llama.cpp engine: $LLAMA_SO"
  mkdir -p "$WORK/apk/lib/arm64-v8a"
  cp "$LLAMA_SO" "$WORK/apk/lib/arm64-v8a/libjarvis_llama.so"
  (cd "$WORK/apk" && zip -q -0 -u base.apk lib/arm64-v8a/libjarvis_llama.so)
fi
"$ZIPALIGN" -f -p 4 "$WORK/apk/base.apk" "$WORK/apk/aligned.apk"

KEYSTORE="$WORK/debug.keystore"
keytool -genkeypair -noprompt \
  -keystore "$KEYSTORE" \
  -storepass android \
  -keypass android \
  -alias androiddebugkey \
  -dname "CN=Jarvis Creator,O=Jarvis,C=BR" \
  -keyalg RSA -keysize 2048 -validity 10000 >/dev/null 2>&1

OUT="$ROOT/jarvis-creator.apk"
echo "[6/6] Signing and verifying APK..."
"$APKSIGNER" sign \
  --ks "$KEYSTORE" \
  --ks-pass pass:android \
  --key-pass pass:android \
  --out "$OUT" \
  "$WORK/apk/aligned.apk"

"$APKSIGNER" verify --verbose "$OUT" | head -n 10
ls -lh "$OUT"
