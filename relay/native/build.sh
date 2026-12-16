#!/bin/sh
# Builds ndi_helper, the off-screen wall renderer behind NDI output. Run
# automatically by relay/ndi.py the first time NDI is switched on in a source
# checkout, by macapp/build.sh for the packaged app, or by hand.
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$here/build"
bin="$here/build/ndi_helper"

swiftc -O "$here/ndi_helper.swift" -import-objc-header "$here/ndi.h" -o "$bin"

# disable-library-validation: the NDI library is NDI's, signed by them, and
# installed by the operator - not something this app ships or signs. Under the
# hardened runtime the helper could not load it otherwise. It is confined to
# this one helper; the app itself keeps library validation.
codesign --force --sign - --options runtime --entitlements "$here/Ndi.entitlements" "$bin"
echo "built $bin"
