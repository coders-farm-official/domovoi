#!/usr/bin/env bash
# store-screenshots.sh — App Store screenshots from the Simulator, against a
# stand-in house (ios/scripts/stub_house.py), at the store sizes:
#   iPhone 6.9"  1320 x 2868   (a Pro Max: default "iPhone 16 Pro Max")
#   iPad 13"     2064 x 2752   (default "iPad Pro 13-inch (M4)")
#
# It boots each Simulator, installs a Debug build, starts the stub house on
# 127.0.0.1, launches the app once per screen with the DEBUG-only launch
# arguments (-domovoi-server, -domovoi-token, -domovoi-audit-push,
# -domovoi-server-label and -domovoi-server-pin-key (a friendly name and a pinned
# identity, so the pill reads "Maple House, live"; DEBUG only),
# -domovoi-room-feed (an in-memory room store, so a Simulator that was once a
# room is not photographed as one), -domovoi-audit-settings: see DomovoiApp.store(vault:) and
# WorkspaceView.swift), and saves one PNG per screen, in a fixed order, into
# an UNTRACKED folder. Nothing it makes is committed.
#
#   ios/scripts/build-sim.sh        # first: a Debug build, with
#                                   #   DOMOVOI_DERIVED_DATA=<dir> exported
#   ios/scripts/store-screenshots.sh --derived-data <dir> [--out DIR]
#
# Agents on the shared Mac run this through the Mac lock (the Simulator and the
# build are heavy). It never touches a real house: the only server is the
# stub, and the app is launched with that address.
set -euo pipefail

say() { printf '%s\n' "$*" >&2; }
die() { say "store-screenshots.sh: $*"; exit 1; }

usage() {
	cat <<'USAGE'
usage: store-screenshots.sh [--derived-data DIR | --app PATH] [--out DIR]
                            [--iphone NAME] [--ipad NAME] [--only iphone|ipad]
                            [--wait SECONDS] [--help]

  --derived-data DIR  the DerivedData folder of a Debug Simulator build
                      (build-sim.sh with DOMOVOI_DERIVED_DATA=DIR). The app is
                      DIR/Build/Products/Debug-iphonesimulator/Domovoi.app.
  --app PATH          the Domovoi.app itself, instead.
  --out DIR           where the PNGs go. Default: ios/.store-shots (ignored by git).
  --iphone NAME       Simulator for the 6.9" shots. Default: iPhone 16 Pro Max.
  --ipad NAME         Simulator for the 13" shots. Default: iPad Pro 13-inch (M4).
  --only KIND         iphone or ipad: one family only.
  --wait SECONDS      how long each screen gets to load. Default: 9.
Uses only Simulators that already exist; it creates none and downloads nothing.
Files: OUT/<iphone|ipad>/NN-screen.png in a fixed order.
USAGE
}

derived=""; app=""; iphone="iPhone 16 Pro Max"; ipad="iPad Pro 13-inch (M4)"; only=""; wait_s=9
ios_dir="$(cd "$(dirname "$0")/.." && pwd)"
out="$ios_dir/.store-shots"
while [ $# -gt 0 ]; do
	case "$1" in
		--help|-h) usage; exit 0 ;;
		--derived-data) derived="$2"; shift 2 ;;
		--app) app="$2"; shift 2 ;;
		--out) out="$2"; shift 2 ;;
		--iphone) iphone="$2"; shift 2 ;;
		--ipad) ipad="$2"; shift 2 ;;
		--only) only="$2"; shift 2 ;;
		--wait) wait_s="$2"; shift 2 ;;
		*) die "unknown option: $1 (try --help)" ;;
	esac
done

[ -n "$app" ] || { [ -n "$derived" ] || derived="${DOMOVOI_DERIVED_DATA:-}"; }
[ -n "$app" ] || { [ -n "$derived" ] && app="$derived/Build/Products/Debug-iphonesimulator/Domovoi.app"; }
[ -n "$app" ] && [ -d "$app" ] || die "no Debug Domovoi.app (give --derived-data or --app; build with build-sim.sh first)"
bundle="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$app/Info.plist")"

# The screens, in the order the shots are numbered: name, route, settings key.
# A route is a `Route` raw value (Route.swift); a settings key opens Settings
# on that section.
screens=(
	"home|Home|"
	"music|Music|"
	"audiobooks|Audiobooks|"
	"files|Files|"
	"photos|Photos|"
	"chat|Chat|"
	"rooms|Satellites|"
	"friend-houses|FriendHouses|"
	"calendar|Calendar|"
	"settings|Settings|"
	"room-mode||"
)

port=6601
token="storeshots-token-0000"
mkdir -p "$out"
python3 "$ios_dir/scripts/stub_house.py" --port "$port" --verbose 2>"$out/stub_house.log" &
stub_pid=$!
booted_here=()
cleanup() {
	kill "$stub_pid" 2>/dev/null || true
	for u in ${booted_here[@]+"${booted_here[@]}"}; do xcrun simctl shutdown "$u" 2>/dev/null || true; done
}
trap cleanup EXIT
fingerprint="$(python3 "$ios_dir/scripts/stub_house.py" --print-fingerprint 2>/dev/null || true)"
pin_key="$(python3 "$ios_dir/scripts/stub_house.py" --print-key 2>/dev/null || true)"
sleep 1
kill -0 "$stub_pid" 2>/dev/null || die "the stub house did not start (port $port busy?): $(cat "$out/stub_house.log")"

udid_for() { # name -> first available device with exactly that name
	xcrun simctl list devices available -j | python3 -c '
import json, sys
name = sys.argv[1]
for runtime, devs in json.load(sys.stdin)["devices"].items():
    for d in devs:
        if d["name"] == name and d.get("isAvailable", True):
            print(d["udid"]); sys.exit(0)
sys.exit(1)' "$1"
}

shoot() { # kind name expected_w expected_h
	local kind="$1" name="$2" want_w="$3" want_h="$4" udid
	udid="$(udid_for "$name")" || die "no available Simulator named '$name' (xcrun simctl list devices available). Not creating one."
	say "store-screenshots.sh: $kind on $name ($udid)"
	state="$(xcrun simctl list devices | grep "$udid" | grep -o '(Booted)' || true)"
	if [ -z "$state" ]; then
		xcrun simctl boot "$udid"
		booted_here+=("$udid")
	fi
	xcrun simctl bootstatus "$udid" -b >/dev/null
	xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
		--cellularMode active --cellularBars 4 --wifiMode active --wifiBars 3 2>/dev/null || true
	xcrun simctl ui "$udid" appearance light 2>/dev/null || true
	# A clean install: an earlier run on this Simulator may have left the app
	# in room mode or with a saved house, and either would be photographed.
	xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
	xcrun simctl uninstall "$udid" "$bundle" 2>/dev/null || true
	xcrun simctl install "$udid" "$app"
	mkdir -p "$out/$kind"
	local n=0 entry sname route skey
	for entry in "${screens[@]}"; do
		n=$((n + 1))
		IFS='|' read -r sname route skey <<<"$entry"
		local file; file="$(printf '%s/%s/%02d-%s.png' "$out" "$kind" "$n" "$sname")"
		local extra=(-domovoi-audit-push "$route" -domovoi-audit-push-delay 3)
		if [ "$route" = "Home" ]; then extra=(); fi
		if [ "$sname" = "room-mode" ]; then
			# This phone as a room: the room code names the stub house, in memory
			# (-domovoi-room), with quiet noise for a microphone.
			local fp_enc; fp_enc="$(printf '%s' "$fingerprint" | sed 's/:/%3A/g; s/+/%2B/g; s/\//%2F/g')"
			extra=(-domovoi-room "domovoi-room:1?core=http%3A%2F%2F127.0.0.1%3A$port&fp=$fp_enc&room=Kitchen"
				-domovoi-room-key storeshots-room-key-0000)
		fi
		if [ -n "$skey" ]; then extra+=(-domovoi-audit-settings "$skey"); fi
		xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
		xcrun simctl launch "$udid" "$bundle" \
			-domovoi-server "127.0.0.1:$port" -domovoi-token "$token" \
			-domovoi-server-label "Maple House" \
			${pin_key:+-domovoi-server-pin-key "$pin_key"} \
			-alerts.hint_dismissed YES \
			-domovoi-room-feed \
			-UIPreferredContentSizeCategoryName UICTContentSizeCategoryL \
			${extra[@]+"${extra[@]}"} >/dev/null
		sleep "$wait_s"
		xcrun simctl io "$udid" screenshot --type=png "$file" >/dev/null 2>&1
		w="$(sips -g pixelWidth "$file" | awk '/pixelWidth/ {print $2}')"
		h="$(sips -g pixelHeight "$file" | awk '/pixelHeight/ {print $2}')"
		[ "$w" = "$want_w" ] && [ "$h" = "$want_h" ] \
			|| say "  WARNING: $file is ${w}x${h}, the store wants ${want_w}x${want_h}"
		say "  $file (${w}x${h})"
	done
	xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
	xcrun simctl status_bar "$udid" clear 2>/dev/null || true
}

if [ "$only" != "ipad" ]; then shoot iphone "$iphone" 1320 2868; fi
if [ "$only" != "iphone" ]; then shoot ipad "$ipad" 2064 2752; fi
say "store-screenshots.sh: done. $out (stub house log: $out/stub_house.log)"
