#!/usr/bin/env bash
# check-tor-binary.sh — the app's Tor library is the one SHA256SUMS names.
#
# Away chat's Tor (Arti, native/domovoi-tor) comes in as
# Vendor/domovoi-tor's binary target. Without DOMOVOI_TOR_XCFRAMEWORK, SwiftPM
# downloads the release zip and checks it against Package.swift's checksum.
# With it, the package takes a local build by path and checks nothing, which
# is fine for a developer's Debug build and never for a release (R7-TOR-6).
#
# The Domovoi target runs this as a build phase (project.yml) in every
# configuration, and release.sh runs it before the archive. It checks:
#
#   1. Release: DOMOVOI_TOR_XCFRAMEWORK must not be set. Refused.
#   2. The libdomovoi_tor.a Xcode actually linked (the xcframework slice it
#      copies into BUILT_PRODUCTS_DIR) must hash to the line for that slice in
#      Vendor/domovoi-tor/SHA256SUMS. That also catches a local build Xcode
#      kept from an earlier package resolution after the variable went away.
#
# Release: either one failing fails the build. Debug: a warning, so a local
# Tor build still works while it is being made.
#
# Environment (Xcode sets the first four; the script can also be run by hand)
#   CONFIGURATION            Debug or Release.
#   PLATFORM_NAME            iphoneos or iphonesimulator.
#   BUILT_PRODUCTS_DIR       where Xcode put libdomovoi_tor.a.
#   SRCROOT                  the ios/ folder (default: this script's parent).
#   DOMOVOI_TOR_XCFRAMEWORK  a local Tor build, if any.
#   DOMOVOI_TOR_CHECK_ENV_ONLY=1  only check 1 (release.sh, before it builds).
set -euo pipefail

configuration="${CONFIGURATION:-Debug}"
srcroot="${SRCROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
sums="$srcroot/Vendor/domovoi-tor/SHA256SUMS"
local_tor="${DOMOVOI_TOR_XCFRAMEWORK:-}"

failed=0
problem() {
	if [ "$configuration" = "Release" ]; then
		printf 'error: %s\n' "$*" >&2
		failed=1
	else
		printf 'warning: %s\n' "$*" >&2
	fi
}

if [ -n "$local_tor" ]; then
	problem "DOMOVOI_TOR_XCFRAMEWORK is set ($local_tor): this build links a local Tor build that no checksum checked (fine for Debug only). A Release build must use the release Vendor/domovoi-tor/Package.swift pins; unset it (and, in Xcode, File > Packages > Reset Package Caches)."
fi

if [ "${DOMOVOI_TOR_CHECK_ENV_ONLY:-}" != "1" ]; then
	case "${PLATFORM_NAME:-}" in
		iphoneos) slice="ios-arm64" ;;
		iphonesimulator) slice="ios-arm64_x86_64-simulator" ;;
		*) slice="" ;;
	esac
	if [ -z "$slice" ]; then
		problem "no Tor slice for platform '${PLATFORM_NAME:-}' to check."
	elif [ ! -f "$sums" ]; then
		problem "$sums is missing."
	else
		want="$(awk -v f="DomovoiTor.xcframework/$slice/libdomovoi_tor.a" '$2 == f { print $1 }' "$sums")"
		lib="${BUILT_PRODUCTS_DIR:-}/libdomovoi_tor.a"
		if [ -z "$want" ]; then
			problem "SHA256SUMS has no line for $slice/libdomovoi_tor.a."
		elif [ ! -f "$lib" ]; then
			problem "the linked Tor library isn't where it should be ($lib)."
		else
			got="$(shasum -a 256 "$lib" | awk '{ print $1 }')"
			if [ "$got" != "$want" ]; then
				problem "the linked libdomovoi_tor.a ($slice) is $got, not SHA256SUMS's $want: not the published Tor build."
			fi
		fi
	fi
fi

if [ "$failed" -ne 0 ]; then
	printf 'check-tor-binary.sh: a Release build only links the published, checksummed Tor (ios/README.md, "Away chat").\n' >&2
	exit 1
fi
exit 0
