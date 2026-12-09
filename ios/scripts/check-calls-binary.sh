#!/usr/bin/env bash
# check-calls-binary.sh — the app's calls library is the one SHA256SUMS names.
#
# Calls from away's native library (native/domovoi-calls) comes in as
# Vendor/domovoi-calls's binary target. Its release is published
# (Package.swift's `published` is true), so SwiftPM downloads the release zip
# and checks it against Package.swift's checksum. While a new version isn't
# published yet (`published` false) the package is an empty stand-in and
# nothing is linked. With DOMOVOI_CALLS_XCFRAMEWORK the package
# takes a local build by path and checks nothing, which is fine for a
# developer's Debug build and never for a release. As check-tor-binary.sh
# does for the Tor library.
#
# The Domovoi target runs this as a build phase (project.yml) in every
# configuration, and release.sh runs it before the archive. It checks:
#
#   1. Release: DOMOVOI_CALLS_XCFRAMEWORK must not be set. Refused.
#   2. The libdomovoi_calls.a Xcode linked (the xcframework slice it copies
#      into BUILT_PRODUCTS_DIR), when there is one, must hash to the line for
#      that slice in Vendor/domovoi-calls/SHA256SUMS. That also catches a
#      local build Xcode kept from an earlier package resolution after the
#      variable went away. While `published` is true there must be one.
#
# Release: any of these failing fails the build. Debug: a warning, so a local
# build still works while it is being made.
#
# Environment (Xcode sets the first four; the script can also be run by hand)
#   CONFIGURATION              Debug or Release.
#   PLATFORM_NAME              iphoneos or iphonesimulator.
#   BUILT_PRODUCTS_DIR         where Xcode put libdomovoi_calls.a.
#   SRCROOT                    the ios/ folder (default: this script's parent).
#   DOMOVOI_CALLS_XCFRAMEWORK  a local build, if any.
#   DOMOVOI_CALLS_CHECK_ENV_ONLY=1  only check 1 (release.sh, before it builds).
set -euo pipefail

configuration="${CONFIGURATION:-Debug}"
srcroot="${SRCROOT:-$(cd "$(dirname "$0")/.." && pwd)}"
sums="$srcroot/Vendor/domovoi-calls/SHA256SUMS"
package="$srcroot/Vendor/domovoi-calls/Package.swift"
local_calls="${DOMOVOI_CALLS_XCFRAMEWORK:-}"

failed=0
problem() {
	if [ "$configuration" = "Release" ]; then
		printf 'error: %s\n' "$*" >&2
		failed=1
	else
		printf 'warning: %s\n' "$*" >&2
	fi
}

if [ -n "$local_calls" ]; then
	problem "DOMOVOI_CALLS_XCFRAMEWORK is set ($local_calls): this build links a local calls library that no checksum checked (fine for Debug only). A Release build must use Vendor/domovoi-calls/Package.swift's pins; unset it (and, in Xcode, File > Packages > Reset Package Caches)."
fi

if [ "${DOMOVOI_CALLS_CHECK_ENV_ONLY:-}" != "1" ]; then
	case "${PLATFORM_NAME:-}" in
		iphoneos) slice="ios-arm64" ;;
		iphonesimulator) slice="ios-arm64_x86_64-simulator" ;;
		*) slice="" ;;
	esac
	lib="${BUILT_PRODUCTS_DIR:-}/libdomovoi_calls.a"
	if grep -q '^let published = true' "$package" 2>/dev/null; then published=yes; else published=no; fi
	if [ -z "$slice" ]; then
		problem "no calls library slice for platform '${PLATFORM_NAME:-}' to check."
	elif [ ! -f "$lib" ]; then
		# Before the release: the stand-in links nothing, and away calling stays hidden.
		if [ "$published" = yes ] || [ -n "$local_calls" ]; then
			problem "the linked calls library isn't where it should be ($lib)."
		fi
	elif [ ! -f "$sums" ]; then
		problem "$sums is missing."
	else
		want="$(awk -v f="DomovoiCalls.xcframework/$slice/libdomovoi_calls.a" '$2 == f { print $1 }' "$sums")"
		got="$(shasum -a 256 "$lib" | awk '{ print $1 }')"
		if [ -z "$want" ]; then
			problem "SHA256SUMS has no line for $slice/libdomovoi_calls.a."
		elif [ "$got" != "$want" ]; then
			problem "the linked libdomovoi_calls.a ($slice) is $got, not SHA256SUMS's $want: not the recorded calls build."
		fi
	fi
fi

if [ "$failed" -ne 0 ]; then
	printf 'check-calls-binary.sh: a Release build only links the published, checksummed calls library (native/domovoi-calls/README.md, "Releases").\n' >&2
	exit 1
fi
exit 0
