import Foundation
import XCTest
@testable import DomovoiKit

/// The guest Wi-Fi card (1.6.0): the `guest_wifi` part of `room_display`,
/// against docs/uml/satellite-fixtures.json's `guest_wifi_sample`, the
/// Home card's read and its QR rows, and Settings' link to the dashboard.
final class GuestWifiTests: XCTestCase {

    private func frames() throws -> RoomJSON {
        try XCTUnwrap(try RoomTestKit.json("docs/uml/satellite-fixtures.json")["room_display_frames"])
    }

    /// The fixture's `media_cleared` frame with `guest_wifi` set to `part`.
    private func frame(guestWifi part: RoomJSON?) throws -> RoomFeed {
        guard case .object(var o)? = try frames()["media_cleared"] else { throw XCTSkip("no frame") }
        o["guest_wifi"] = part ?? .null
        guard case .display(let f) = RoomProtocol.parse(RoomJSON.object(o).serialized) else {
            XCTFail("not a room_display")
            return RoomFeed(nowPlaying: nil, timers: [], ringing: nil)
        }
        return f
    }

    private func state(_ f: RoomFeed?, elapsed: Int64) -> RoomDisplayModel.State {
        RoomDisplayModel.build(RoomDisplayModel.Input(
            status: RoomStatus(link: .ready, wakeReady: true), running: true, feed: f, volume: 40,
            now: Date(timeIntervalSince1970: 0), elapsedMS: elapsed, timeZone: TimeZone(identifier: "UTC")!,
            locale: Locale(identifier: "en_US"), use24h: false, width: 411, height: 891
        ))
    }

    // MARK: room mode

    func testTheFixturesCardReads() throws {
        let sample = try XCTUnwrap(try frames()["guest_wifi_sample"])
        let w = try XCTUnwrap(try frame(guestWifi: sample).guestWifi)
        XCTAssertEqual(w.ssid, "Guests")
        XCTAssertEqual(w.password, "hunter2hunter")
        XCTAssertEqual(w.securityLabel, "WPA2")
        XCTAssertEqual(w.qr, ["#######.", "#.....#.", "#######."])
        XCTAssertEqual(w.expiresInMS, 120_000)
        // Every key the fixture lists is one this app knows of.
        guard case .array(let keys)? = try frames()["guest_wifi_keys"] else { return XCTFail("no keys") }
        XCTAssertEqual(Set(keys.compactMap(\.stringValue)),
                       ["ssid", "password", "security", "security_label", "qr_text", "qr", "expires_in_ms"])
    }

    func testTheCardShowsForItsTimeThenGoes() throws {
        let sample = try XCTUnwrap(try frames()["guest_wifi_sample"])
        let f = try frame(guestWifi: sample)
        let shown = try XCTUnwrap(state(f, elapsed: 0).guestWifi)
        XCTAssertEqual(shown.ssid, "Guests")
        XCTAssertTrue(shown.description.contains("hunter2hunter"))
        XCTAssertTrue(state(f, elapsed: 0).hasCards)
        XCTAssertTrue(state(f, elapsed: 0).ticks, "it goes on time, not a minute later")
        XCTAssertNotNil(state(f, elapsed: 119_999).guestWifi)
        XCTAssertNil(state(f, elapsed: 120_000).guestWifi)
        XCTAssertNil(state(try frame(guestWifi: nil), elapsed: 0).guestWifi, "null: none")
    }

    func testAnOpenNetworkOrABadCodeStillShowsTheName() throws {
        let part: RoomJSON = .object([
            "ssid": .string("Guests"), "password": .null, "security": .string("nopass"),
            "security_label": .string("Open"), "qr": .array([.string("#<script>")]), "expires_in_ms": .int(60_000),
        ])
        let w = try XCTUnwrap(try frame(guestWifi: part).guestWifi)
        XCTAssertNil(w.password)
        XCTAssertNil(w.qr, "rows that aren't modules draw no code")
        let shown = try XCTUnwrap(state(try frame(guestWifi: part), elapsed: 0).guestWifi)
        XCTAssertTrue(shown.description.hasSuffix(GuestWifiStrings.noPassword))
        XCTAssertNil(try frame(guestWifi: .object(["ssid": .string(""), "expires_in_ms": .int(1)])).guestWifi,
                     "no name, no card")
    }

    // MARK: the QR rows

    func testOnlyAGridOfModulesIsDrawn() {
        XCTAssertEqual(GuestWifiQR.rows(["#.", ".#"]), ["#.", ".#"])
        XCTAssertNil(GuestWifiQR.rows([]))
        XCTAssertNil(GuestWifiQR.rows(nil))
        XCTAssertNil(GuestWifiQR.rows(["#.", "#"]), "ragged")
        XCTAssertNil(GuestWifiQR.rows(["#x"]))
        XCTAssertNil(GuestWifiQR.rows(Array(repeating: "#", count: 178)), "bigger than a QR code")
        XCTAssertTrue(GuestWifiQR.dark(["#.", ".#"], x: 1, y: 1))
        XCTAssertFalse(GuestWifiQR.dark(["#.", ".#"], x: 1, y: 0))
        XCTAssertFalse(GuestWifiQR.dark(["#."], x: 5, y: 5))
    }

    // MARK: Home

    func testTheHomeReadDecodes() throws {
        let answer = try JSONDecoder().decode(GuestWifiAnswer.self, from: Data(#"""
        {"configured":true,"card":{"ssid":"Guests","security":"WPA2","security_label":"WPA2","hidden":false,
         "password":"hunter2hunter","broken":false,"qr_text":"WIFI:T:WPA;S:Guests;P:hunter2hunter;;",
         "qr":["#.#",".#.","#.#"],"updated_at":"2026-12-01T10:00:00+00:00"}}
        """#.utf8))
        XCTAssertTrue(answer.configured)
        XCTAssertEqual(answer.card?.ssid, "Guests")
        XCTAssertEqual(answer.card?.password, "hunter2hunter")
        XCTAssertEqual(answer.card?.qr?.count, 3)
        let broken = try JSONDecoder().decode(GuestWifiAnswer.self, from: Data(#"""
        {"configured":true,"card":{"ssid":"Guests","security":"WPA2","hidden":false,"password":null,
         "broken":true,"qr_text":null,"qr":null}}
        """#.utf8))
        XCTAssertEqual(broken.card?.broken, true)
        XCTAssertNil(broken.card?.qr)
        let none = try JSONDecoder().decode(GuestWifiAnswer.self, from: Data(#"{"configured":false,"card":null}"#.utf8))
        XCTAssertNil(none.card)
    }

    func testHomeOffersItToTheHouseholdOnly() {
        XCTAssertTrue(guestWifiOnHome(paired: true, shared: false))
        XCTAssertFalse(guestWifiOnHome(paired: false, shared: false), "a guest")
        XCTAssertFalse(guestWifiOnHome(paired: true, shared: true), "a shared screen")
    }

    // MARK: Settings

    func testSettingsLinksToTheDashboard() throws {
        let section = try XCTUnwrap(SettingsSection.named("guest-wifi"))
        XCTAssertEqual(section.group, .household)
        XCTAssertEqual(section.label, "Guest Wi-Fi")
        XCTAssertEqual(section.dashboard, "guest-wifi")
    }
}
