#!/bin/bash
# Build an unsigned Grail.ipa for SideStore (which signs it with your Apple ID).
# Run on the Mac, from this folder: ./build-ipa.sh   → build/Grail.ipa
# Extra arguments go to xcodebuild, e.g. MARKETING_VERSION=1.2.0 (the release workflow does that).
set -euo pipefail
cd "$(dirname "$0")"
command -v xcodegen >/dev/null || { echo "Install XcodeGen first: brew install xcodegen"; exit 1; }
xcodebuild -version >/dev/null 2>&1 || {
  echo "Full Xcode is needed (not just Command Line Tools). Install Xcode from the App Store, then:"
  echo "  sudo xcode-select -s /Applications/Xcode.app/Contents/Developer"
  echo "  sudo xcodebuild -license accept"
  exit 1
}
xcodegen generate
mkdir -p build
xcodebuild -project Grail.xcodeproj -scheme Grail -configuration Release \
  -sdk iphoneos -destination 'generic/platform=iOS' -derivedDataPath build/dd \
  CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY="" "$@" \
  build > build/xcodebuild.log 2>&1 || {
  grep -E "error:|warning: .*(deprecated|unavailable)" build/xcodebuild.log | head -40
  echo "Build failed — full log: $(pwd)/build/xcodebuild.log"
  exit 1
}
rm -rf build/Payload build/Grail.ipa
mkdir -p build/Payload
cp -R build/dd/Build/Products/Release-iphoneos/Grail.app build/Payload/
(cd build && zip -qr Grail.ipa Payload)
echo "Built: $(pwd)/build/Grail.ipa"
