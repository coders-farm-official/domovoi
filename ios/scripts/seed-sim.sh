#!/usr/bin/env bash
# seed-sim.sh — get a Simulator ready for the app's functional tests:
# permissions granted up front (so no system alert interrupts a UI test), a
# few made-up photos in the library, and Face ID enrolled.
#
# Runs ON THE MAC, as the account that owns the Simulator (the build user).
# SIMULATOR ONLY: it refuses any UDID that is not one of this account's
# Simulators, and nothing here touches a real iPhone.
set -euo pipefail

say() { printf '%s\n' "$*" >&2; }
die() { say "seed-sim.sh: $*"; exit 1; }

usage() {
	cat <<'USAGE'
usage: seed-sim.sh UDID [--bundle-id ID] [--no-permissions] [--no-photos] [--photos-again]
                   [--no-faceid] [--no-lock]
       seed-sim.sh UDID --face match|nomatch
       seed-sim.sh --help

Boots the Simulator if it is off (and leaves it booted), then:
  permissions  `simctl privacy grant` for what the app's Info.plist asks for
               and simctl can grant: microphone, photos, photos-add, calendar.
               (Camera, local network, Face ID and AlarmKit have no simctl
               switch; camera has no Simulator hardware anyway.)
  photos       four small made-up images (solid colours and a gradient,
               drawn here, no real photos), added with `simctl addmedia`.
               Once per Simulator; --photos-again adds them again.
  Face ID      enrolled, through the Simulator's BiometricKit notifications.
               Enrollment does not survive the Simulator shutting down, so
               run this after each boot, before the tests.
Takes the Mac lock (mac-lock.sh) unless --no-lock or the caller holds it.

--face match|nomatch
  Answers a Face ID prompt that is on screen now, as Features > Face ID >
  Matching Face / Non-matching Face does. A UI test that reaches a Face ID
  prompt waits for it; the session driving the run sends this from the Mac.

Calendar events: simctl cannot add any. Seed them from a test that runs in
the app's process (DomovoiTests is hosted by the app, which has the calendar
usage key): after this script has granted calendar, EKEventStore can save
events there in setUp, and remove them in tearDown.

Options
  --bundle-id ID     the app's bundle id. Default: org.codersfarm.domovoi.dev
                     (the Debug build; Release is com.domovoi.app).
  --no-permissions   skip the grants.
  --no-photos        skip the photos.
  --photos-again     add the photos even if this Simulator already has them.
  --no-faceid        skip Face ID enrollment.
  --no-lock          do not take the Mac lock.
  --help             this text.
USAGE
}

[ $# -gt 0 ] || { usage >&2; exit 1; }
case "$1" in --help|-h) usage; exit 0 ;; esac
orig_args=("$@")
udid="$1"; shift
bundle="org.codersfarm.domovoi.dev"
do_permissions=1 do_photos=1 photos_again=0 do_faceid=1 take_lock=1 face=""

while [ $# -gt 0 ]; do
	case "$1" in
		--help|-h) usage; exit 0 ;;
		--bundle-id) [ $# -ge 2 ] || die "--bundle-id needs a value"; bundle="$2"; shift 2 ;;
		--bundle-id=*) bundle="${1#--bundle-id=}"; shift ;;
		--no-permissions) do_permissions=0; shift ;;
		--no-photos) do_photos=0; shift ;;
		--photos-again) photos_again=1; shift ;;
		--no-faceid) do_faceid=0; shift ;;
		--no-lock) take_lock=0; shift ;;
		--face) [ $# -ge 2 ] || die "--face needs match or nomatch"; face="$2"; shift 2 ;;
		--face=*) face="${1#--face=}"; shift ;;
		*) die "unknown option: $1 (try --help)" ;;
	esac
done

case "$udid" in
	*[!0-9A-Fa-f-]*|'') die "'$udid' is not a Simulator UDID (xcrun simctl list devices)" ;;
esac
case "$bundle" in
	*[!A-Za-z0-9.-]*|'') die "'$bundle' is not a bundle id" ;;
esac
case "$face" in ''|match|nomatch) ;; *) die "--face takes match or nomatch" ;; esac

command -v xcrun >/dev/null 2>&1 || die "xcrun is not on PATH"
# Only this account's Simulators: simctl lists nothing else, real devices
# included, so a UDID it does not list is refused.
line="$(xcrun simctl list devices | grep -F "($udid)" | head -n 1)" || true
[ -n "$line" ] || die "no Simulator with UDID $udid for $(id -un) (xcrun simctl list devices)"
sim_name="$(printf '%s' "$line" | sed 's/^ *//;s/ (.*//')"

notify() { xcrun simctl spawn "$udid" notifyutil "$@"; }

# Answering a prompt that is on screen: quick, and inside a run that already
# holds the lock, so no lock and no boot.
if [ -n "$face" ]; then
	case "$line" in *"(Booted)"*) ;; *) die "$sim_name is not booted" ;; esac
	notify -p "com.apple.BiometricKit_Sim.pearl.$face"
	say "seed-sim.sh: sent Face ID $face to $sim_name"
	exit 0
fi

here="$(cd "$(dirname "$0")" && pwd)"
if [ "$take_lock" -eq 1 ] && [ -z "${DOMOVOI_MAC_LOCK_HELD:-}" ]; then
	exec "$here/mac-lock.sh" run --label "seed-sim.sh $udid" -- "$here/seed-sim.sh" "${orig_args[@]}"
fi

say "seed-sim.sh: $sim_name ($udid), app $bundle"
case "$line" in
	*"(Booted)"*) ;;
	*) say "seed-sim.sh: booting it"; xcrun simctl boot "$udid" 2>/dev/null || true ;;
esac
xcrun simctl bootstatus "$udid" >/dev/null

# ---- permissions ---------------------------------------------------------------

if [ "$do_permissions" -eq 1 ]; then
	# From project.yml's Info.plist keys: NSMicrophoneUsageDescription,
	# NSPhotoLibraryUsageDescription, NSPhotoLibraryAddUsageDescription,
	# NSCalendarsFullAccessUsageDescription. Nothing the app does not ask for.
	for service in microphone photos photos-add calendar; do
		xcrun simctl privacy "$udid" grant "$service" "$bundle" || die "could not grant $service to $bundle"
	done
	say "seed-sim.sh: granted microphone, photos, photos-add, calendar to $bundle"
fi

# ---- photos --------------------------------------------------------------------

# A 24-bit BMP, drawn byte by byte, then made a JPEG by sips (part of macOS).
le32() { # a number as four little-endian bytes, as printf escapes
	printf '\\%03o\\%03o\\%03o\\%03o' $(( $1 & 255 )) $(( ($1 >> 8) & 255 )) $(( ($1 >> 16) & 255 )) $(( ($1 >> 24) & 255 ))
}
draw_bmp() { # file width height kind(solid|gradient) r g b
	local file="$1" w="$2" h="$3" kind="$4" r="$5" g="$6" b="$7"
	local rowbytes=$(( (w * 3 + 3) / 4 * 4 )) pad size y x row px
	size=$(( 54 + rowbytes * h ))
	pad=$(( rowbytes - w * 3 ))
	{
		printf 'BM'; printf "$(le32 $size)"; printf '\0\0\0\0'; printf "$(le32 54)"
		printf "$(le32 40)$(le32 $w)$(le32 $h)"; printf '\001\0\030\0'
		printf "$(le32 0)$(le32 $(( rowbytes * h )))$(le32 2835)$(le32 2835)$(le32 0)$(le32 0)"
		if [ "$kind" = solid ]; then
			printf -v px '\\%03o\\%03o\\%03o' "$b" "$g" "$r"
			row=""; x=0; while [ $x -lt $w ]; do row="$row$px"; x=$(( x + 1 )); done
			x=0; while [ $x -lt $pad ]; do row="$row\\0"; x=$(( x + 1 )); done
			y=0; while [ $y -lt $h ]; do printf "$row"; y=$(( y + 1 )); done
		else
			y=0; while [ $y -lt $h ]; do
				row=""; x=0
				while [ $x -lt $w ]; do
					printf -v px '\\%03o\\%03o\\%03o' $(( 255 * y / h )) $(( 255 * x / w )) "$r"
					row="$row$px"
					x=$(( x + 1 ))
				done
				x=0; while [ $x -lt $pad ]; do row="$row\\0"; x=$(( x + 1 )); done
				printf "$row"; y=$(( y + 1 ))
			done
		fi
	} > "$file"
}

marker="$HOME/Library/Developer/CoreSimulator/Devices/$udid/data/.domovoi-seeded-photos"
if [ "$do_photos" -eq 1 ]; then
	if [ -f "$marker" ] && [ "$photos_again" -eq 0 ]; then
		say "seed-sim.sh: photos were added on $(cat "$marker"); --photos-again adds them again"
	else
		work="$(mktemp -d "${TMPDIR:-/tmp}/domovoi-seed.XXXXXX")"
		trap 'rm -rf "$work"' EXIT
		draw_bmp "$work/amber.bmp" 64 48 solid 242 166 24
		draw_bmp "$work/night.bmp" 48 64 solid 30 40 70
		draw_bmp "$work/moss.bmp" 64 64 solid 90 130 60
		draw_bmp "$work/sky.bmp" 64 48 gradient 200 0 0
		photos=()
		for bmp in "$work"/*.bmp; do
			jpg="$work/domovoi-fixture-$(basename "$bmp" .bmp).jpg"
			sips -s format jpeg "$bmp" --out "$jpg" >/dev/null || die "sips could not convert $bmp"
			photos+=("$jpg")
		done
		xcrun simctl addmedia "$udid" "${photos[@]}"
		date '+%Y-%m-%d %H:%M' > "$marker" 2>/dev/null || true
		say "seed-sim.sh: added ${#photos[@]} made-up photos"
	fi
fi

# ---- Face ID -------------------------------------------------------------------

if [ "$do_faceid" -eq 1 ]; then
	notify -s com.apple.BiometricKit.enrollmentChanged 1
	notify -p com.apple.BiometricKit.enrollmentChanged
	say "seed-sim.sh: Face ID enrolled (seed-sim.sh $udid --face match answers a prompt)"
fi

say "seed-sim.sh: $sim_name is ready and left booted"
