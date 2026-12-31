#!/usr/bin/env bash
# 构建 macOS（Apple Silicon / arm64）声鉴 VoiceTrace.app 与 DMG / ZIP。
# 需要在 macOS 14+（Xcode Command Line Tools / Swift 5.9+）上运行，通常在 GitHub Actions 的 macos-14 runner 中执行。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

VERSION="$(tr -d ' \r\n' < VERSION)"
TAG="${VOICETRACE_TAG:-${GITHUB_REF_NAME:-v${VERSION}}}"
PY_RUNTIME_URL="${VOICETRACE_PYTHON_RUNTIME_URL:-https://github.com/astral-sh/python-build-standalone/releases/download/20261215/cpython-3.12.16%2B20261215-aarch64-apple-darwin-install_only.tar.gz}"
APP_NAME="VoiceTrace"
BUNDLE_ID="com.voicetrace.app"
BUILD_DIR="$REPO_ROOT/build/macos"
DIST_DIR="$REPO_ROOT/dist"
APP_DIR="$BUILD_DIR/$APP_NAME.app"
RES_DIR="$APP_DIR/Contents/Resources"
mkdir -p "$BUILD_DIR" "$DIST_DIR"

echo "[1/7] Swift release 构建（arm64）"
swift build -c release --arch arm64 --package-path "$REPO_ROOT/mac"
BIN_DIR=""
for cand in "$REPO_ROOT/mac/.build/arm64-apple-macosx/release" "$REPO_ROOT/mac/.build/release"; do
  if [ -x "$cand/VoiceTrace" ] && [ -x "$cand/VoiceTraceAudioHelper" ]; then
    BIN_DIR="$cand"
    break
  fi
done
if [ -z "$BIN_DIR" ]; then
  echo "未找到 Swift 构建产物 VoiceTrace / VoiceTraceAudioHelper" >&2
  ls -la "$REPO_ROOT/mac/.build" || true
  exit 1
fi
echo "构建产物目录：$BIN_DIR"

echo "[2/7] 组装 .app 包"
rm -rf "$APP_DIR"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Helpers/VoiceTraceAudioHelper.app/Contents/MacOS" "$RES_DIR"
cp "$BIN_DIR/VoiceTrace" "$APP_DIR/Contents/MacOS/VoiceTrace"
cp "$BIN_DIR/VoiceTraceAudioHelper" "$APP_DIR/Contents/Helpers/VoiceTraceAudioHelper.app/Contents/MacOS/VoiceTraceAudioHelper"
chmod +x "$APP_DIR/Contents/MacOS/VoiceTrace" "$APP_DIR/Contents/Helpers/VoiceTraceAudioHelper.app/Contents/MacOS/VoiceTraceAudioHelper"
sed "s/__VERSION__/$VERSION/g" "$REPO_ROOT/mac/Resources/AudioHelper-Info.plist" > "$APP_DIR/Contents/Helpers/VoiceTraceAudioHelper.app/Contents/Info.plist"

sed "s/__VERSION__/$VERSION/g" "$REPO_ROOT/mac/Resources/Info.plist" > "$APP_DIR/Contents/Info.plist"
printf '%s\n' "$VERSION" > "$RES_DIR/VERSION"

echo "[3/7] 生成应用图标 .icns"
ICON_SRC="$REPO_ROOT/static/assets/voicetrace-icon-1024.png"
if [ -f "$ICON_SRC" ]; then
  ICONSET="$BUILD_DIR/VoiceTrace.iconset"
  rm -rf "$ICONSET"
  mkdir -p "$ICONSET"
  for sz in 16 32 128 256 512; do
    sips -z "$sz" "$sz" "$ICON_SRC" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
    dbl=$((sz * 2))
    sips -z "$dbl" "$dbl" "$ICON_SRC" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$RES_DIR/VoiceTrace.icns"
else
  echo "警告：缺少 $ICON_SRC，跳过图标生成" >&2
fi

echo "[4/7] 打包内嵌 Python 运行时（arm64）"
RUNTIME_CACHE="$REPO_ROOT/.cache/macos-runtime/python-runtime.tar.gz"
if [ ! -s "$RUNTIME_CACHE" ]; then
  mkdir -p "$(dirname "$RUNTIME_CACHE")"
  curl -fL --retry 4 --retry-delay 3 --connect-timeout 20 -o "$RUNTIME_CACHE.part" "$PY_RUNTIME_URL"
  mv "$RUNTIME_CACHE.part" "$RUNTIME_CACHE"
fi
cp "$RUNTIME_CACHE" "$RES_DIR/python-runtime.tar.gz"
# 校验归档内确有 python/bin/python3（install_only 归档顶层为 python/）
if ! tar -tzf "$RES_DIR/python-runtime.tar.gz" | grep '^python/bin/python3$' >/dev/null; then
  echo "Python 运行时归档结构异常：缺少 python/bin/python3" >&2
  tar -tzf "$RES_DIR/python-runtime.tar.gz" | head -20 >&2 || true
  exit 1
fi

echo "[5/7] 打包检测引擎源码（backend-src.tar.gz）"
SRC_TAR="$RES_DIR/backend-src.tar.gz"
rm -f "$SRC_TAR"
COPYFILE_DISABLE=1 tar -czf "$SRC_TAR" \
  --exclude='./.git' \
  --exclude='./.venv' \
  --exclude='./models' \
  --exclude='./data' \
  --exclude='./dist' \
  --exclude='./build' \
  --exclude='./runtime' \
  --exclude='./.cache' \
  --exclude='./mac/.build' \
  --exclude='./design' \
  --exclude='./tools' \
  --exclude='./tests' \
  --exclude='./node_modules' \
  --exclude='*/__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.log' \
  --exclude='.DS_Store' \
  -C "$REPO_ROOT" .
if ! tar -tzf "$SRC_TAR" | grep -E '^(\./)?app\.py$' >/dev/null; then
  echo "源码归档结构异常：缺少 ./app.py" >&2
  exit 1
fi
ls -lh "$RES_DIR"

echo "[6/7] 签名（ad-hoc；若配置 Developer ID 可改为正式签名与公证）"
xattr -cr "$APP_DIR" || true
codesign --force --deep --sign - "$APP_DIR"
codesign --verify --deep --strict --verbose=2 "$APP_DIR" || true

echo "[7/7] 生成 DMG 与 ZIP 以及 sha256"
STAGE="$BUILD_DIR/dmg-stage"
rm -rf "$STAGE"
mkdir -p "$STAGE"
cp -R "$APP_DIR" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cat > "$STAGE/首次使用说明.txt" <<'EOF'
声鉴 VoiceTrace（macOS Apple Silicon / arm64，要求 macOS 14.2 及以上）

1. 将 VoiceTrace.app 拖入 Applications（应用程序）文件夹。
2. 首次启动：在"应用程序"中右键 VoiceTrace → 打开（本构建暂未做 Apple 公证，首次需要手动确认）。
   若提示"已损坏，无法打开"，请在终端执行：
   xattr -dr com.apple.quarantine /Applications/VoiceTrace.app
3. 首次启动会引导选择「极速轻量版」或「完整版」，并联网下载运行环境与模型权重（约 4 GB / 6 GB）。
   两个版本共存，可在菜单栏波形图标右键切换。
4. 关闭主窗口后应用常驻菜单栏；悬浮码表可在应用内或菜单栏打开。
5. 实时麦克风 / 本机应用声音采集需要授予系统权限；系统音频使用 macOS 14.2+ Core Audio Tap。
6. 在线更新会更新程序源码并自动重启检测引擎，无需重新安装应用。
EOF

DMG="$DIST_DIR/VoiceTrace-${TAG}-macOS-arm64.dmg"
ZIP="$DIST_DIR/VoiceTrace-${TAG}-macOS-arm64.zip"
rm -f "$DMG" "$DMG.sha256" "$ZIP" "$ZIP.sha256"
hdiutil create -volname "VoiceTrace" -srcfolder "$STAGE" -ov -format UDZO "$DMG" >/dev/null
( cd "$STAGE" && zip -qry "$ZIP" VoiceTrace.app )
( cd "$DIST_DIR" && shasum -a 256 "$(basename "$DMG")" > "$(basename "$DMG").sha256" )
( cd "$DIST_DIR" && shasum -a 256 "$(basename "$ZIP")" > "$(basename "$ZIP").sha256" )
ls -lh "$DMG" "$ZIP" "$DMG.sha256" "$ZIP.sha256"
echo "MAC_BUILD_OK"
