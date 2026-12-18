import Foundation
import XCTest
@testable import DomovoiKit

/// Routines and Recipes (1.6.0): the routes, the Routines screen's reads and
/// words, and the `cooking` part of the room display.
final class RoutinesRecipesTests: XCTestCase {

    // MARK: the routes

    func testRoutinesAndRecipesAreInToolsBeforeFiles() {
        XCTAssertEqual("routines", navKeys[.routines])
        XCTAssertEqual("recipes", navKeys[.recipes])
        XCTAssertEqual(.routines, routeForNavKey("routines"))
        XCTAssertEqual(.recipes, routeForNavKey("recipes"))
        XCTAssertEqual("tools", defaultNav.groupOf[.routines])
        XCTAssertEqual("tools", defaultNav.groupOf[.recipes])
        XCTAssertEqual("Routines", Route.routines.label)
        XCTAssertEqual("Recipes", Route.recipes.label)
        XCTAssertNil(Route.routines.requiredCapability)
        XCTAssertNil(Route.recipes.requiredCapability)
        // The kitchen tablet keeps both.
        let shared = RouteVisibility(capabilities: .empty, sharedScreen: true, phoneCanChat: false)
        XCTAssertTrue(Route.routines.visibleOn(shared))
        XCTAssertTrue(Route.recipes.visibleOn(shared))
        XCTAssertTrue(PhoneBar.choices.contains(.routines))
        XCTAssertNil(settingsTabFor(.routines))
    }

    func testTheDashboardPagesAddress() {
        XCTAssertEqual("http://192.168.1.20:6369/#recipes", DashboardPage.url(serverURL: "http://192.168.1.20:6369//", page: "recipes"))
        XCTAssertEqual("http://192.168.1.20:6369/#routines", DashboardPage.url(serverURL: " http://192.168.1.20:6369 ", page: "routines"))
        XCTAssertNil(DashboardPage.url(serverURL: "", page: "recipes"))
        XCTAssertNil(DashboardPage.url(serverURL: nil, page: "recipes"))
    }

    // MARK: the list and the log

    private static let list = #"""
    {"routines":[
      {"id":3,"name":"Goodnight","enabled":true,
       "definition":{"phrases":["bedtime"],"room":null,"schedules":[],"conditions":[],
                     "actions":[{"type":"stop_music","room":"all","args":{}},{"type":"announce","room":"here","args":{"text":"Sleep well."}}]},
       "next_run_at":null,"last_run_at":"2026-12-06T22:30:00+00:00","last_result":"partial",
       "last_detail":"One step didn't work.","schedule_text":[],"condition_text":["it's between 20:00 and 02:00"],
       "say":["Goodnight","bedtime"],"name_note":null},
      {"id":4,"name":"Morning","enabled":false,"definition":{"actions":[{"type":"calendar_weather"}]},
       "next_run_at":"2026-12-08T07:00:00+00:00","schedule_text":["Weekdays at 7:00"],"say":["Morning"]},
      {"id":"bad"}
    ],"actions":[],"conditions":[],"example":{},"timezone_note":""}
    """#

    func testTheListReadsAndAnOddRowIsLeftOut() throws {
        let list = try JSONDecoder().decode(RoutinesList.self, from: Data(Self.list.utf8))
        XCTAssertEqual(list.routines.map(\.id), [3, 4])
        let night = list.routines[0]
        XCTAssertEqual(night.stepCount, 2)
        XCTAssertEqual(night.lastResult, "partial")
        XCTAssertEqual(night.say, ["Goodnight", "bedtime"])
        XCTAssertNil(night.nameNote)
        XCTAssertEqual(RoutinesStrings.say(night.say), "say \u{201C}Goodnight\u{201D}, \u{201C}bedtime\u{201D}")
        XCTAssertEqual(RoutinesStrings.onlyIf(night.conditionText), "Only if it's between 20:00 and 02:00.")
        XCTAssertEqual(RoutinesStrings.scheduleLine(night), "No schedule: it runs when someone starts it.")
        XCTAssertEqual(RoutinesStrings.steps(night.stepCount), "2 steps.")
        XCTAssertEqual(RoutinesStrings.steps(1), "1 step.")
        let morning = list.routines[1]
        XCTAssertFalse(morning.enabled)
        // Off: no "Next:", as the dashboard.
        XCTAssertEqual(RoutinesStrings.scheduleLine(morning), "Weekdays at 7:00")
    }

    func testTheNextRunIsSaidWhenItIsOn() {
        let r = Routine(id: 1, name: "Morning", nextRunAt: "2026-12-08T07:00:00+00:00", scheduleText: ["Weekdays at 7:00"])
        let line = RoutinesStrings.scheduleLine(r, locale: Locale(identifier: "en_US"), timeZone: TimeZone(identifier: "UTC")!)
        XCTAssertTrue(line.hasPrefix("Weekdays at 7:00 Next: "), line)
        XCTAssertTrue(line.contains("Dec 8"), line)
        XCTAssertTrue(line.contains("7:00"), line)
    }

    func testTheLogSaysWhatDidntWork() throws {
        let detail = try JSONDecoder().decode(RoutineDetail.self, from: Data(#"""
        {"id":3,"name":"Goodnight","runs":[
          {"id":9,"trigger":"button","room_id":null,"started_at":"2026-12-06T22:30:00+00:00","result":"partial","detail":"",
           "steps":[{"n":1,"type":"stop_music","label":"Stop the music","room":"all","status":"ok","detail":""},
                    {"n":2,"type":"announce","label":"Say something","room":"here","status":"failed","detail":"no room to say it in"}]},
          {"id":8,"trigger":"schedule","started_at":"2026-12-05T22:30:00+00:00","result":"missed","steps":[]}]}
        """#.utf8))
        XCTAssertEqual(detail.runs.map(\.id), [9, 8])
        XCTAssertNil(detail.runs[0].detail, "an empty detail says nothing")
        XCTAssertEqual(detail.runs[0].problems, ["Step 2 (Say something): no room to say it in"])
        XCTAssertEqual(RoutineResult.trigger(detail.runs[0].trigger), "with Run now")
        XCTAssertEqual(RoutineResult.trigger("schedule"), "on schedule")
        XCTAssertEqual(RoutineResult.label(detail.runs[1].result), "missed")
    }

    func testTheResultsWordsAndTones() {
        XCTAssertEqual(RoutineResult.label("ok"), "worked")
        XCTAssertEqual(RoutineResult.label("partial"), "partly worked")
        XCTAssertEqual(RoutineResult.label("failed"), "didn't work")
        XCTAssertEqual(RoutineResult.label("whatever"), "skipped")
        XCTAssertEqual(RoutineResult.tone("ok"), .ok)
        XCTAssertEqual(RoutineResult.tone("partial"), .warn)
        XCTAssertEqual(RoutineResult.tone("failed"), .err)
        XCTAssertEqual(RoutineResult.tone("skipped"), .idle)
        XCTAssertEqual(RoutinesStrings.ran("Goodnight", result: "ok", detail: nil, said: nil), "Goodnight: worked")
        XCTAssertEqual(RoutinesStrings.ran("Goodnight", result: "partial", detail: "One step didn't work.", said: "Sleep well."),
                       "Goodnight: partly worked — One step didn't work. (it said: \u{201C}Sleep well.\u{201D})")
        XCTAssertEqual(RoutinesStrings.couldNotRun("Goodnight", detail: nil), "Goodnight: couldn’t run it.")
    }

    // MARK: cooking in room mode

    private func frames() throws -> RoomJSON {
        try XCTUnwrap(try RoomTestKit.json("docs/uml/satellite-fixtures.json")["room_display_frames"])
    }

    private func feed(cooking part: RoomJSON?) throws -> RoomFeed {
        guard case .object(var o)? = try frames()["media_cleared"] else { throw XCTSkip("no frame") }
        o["cooking"] = part ?? .null
        guard case .display(let f) = RoomProtocol.parse(RoomJSON.object(o).serialized) else {
            XCTFail("not a room_display")
            return RoomFeed(nowPlaying: nil, timers: [], ringing: nil)
        }
        return f
    }

    private func state(_ f: RoomFeed?) -> RoomDisplayModel.State {
        RoomDisplayModel.build(RoomDisplayModel.Input(
            status: RoomStatus(link: .ready, wakeReady: true), running: true, feed: f, volume: 40,
            now: Date(timeIntervalSince1970: 0), elapsedMS: 0, timeZone: TimeZone(identifier: "UTC")!,
            locale: Locale(identifier: "en_US"), use24h: false, width: 411, height: 891
        ))
    }

    func testTheFixturesCookingStepReadsAndShows() throws {
        let sample = try XCTUnwrap(try frames()["cooking_sample"])
        let c = try XCTUnwrap(try feed(cooking: sample).cooking)
        XCTAssertEqual(c.recipeID, 12)
        XCTAssertEqual(c.title, "Banana bread")
        XCTAssertEqual(c.step, 3)
        XCTAssertEqual(c.of, 7)
        XCTAssertEqual(c.text, "Bake for 55 minutes, until a skewer comes out clean.")
        XCTAssertEqual(c.section, "Bake")
        guard case .array(let keys)? = try frames()["cooking_keys"] else { return XCTFail("no keys") }
        XCTAssertEqual(Set(keys.compactMap(\.stringValue)), ["recipe_id", "title", "step", "of", "text", "section"])

        let shown = try XCTUnwrap(state(try feed(cooking: sample)).cooking)
        // Android's heading, and the kiosk's hint under the step.
        XCTAssertEqual(shown.heading, "Banana bread · Step 3 of 7 · Bake")
        XCTAssertEqual(shown.text, "Bake for 55 minutes, until a skewer comes out clean.")
        XCTAssertEqual(RoomDisplayModel.cookingHint, #"Say "next", "repeat", "go back" or "stop cooking"."#)
        XCTAssertEqual(RoomDisplayModel.cookingHeading(title: "", step: 1, of: 2, section: nil), "Step 1 of 2")
        XCTAssertTrue(state(try feed(cooking: sample)).hasCards)
        XCTAssertNil(state(try feed(cooking: nil)).cooking, "null: done cooking")
    }

    func testABadStepIsNone() throws {
        func part(step: Int64, of: Int64, text: String) -> RoomJSON {
            .object(["recipe_id": .int(1), "title": .string("Soup"), "step": .int(step), "of": .int(of),
                     "text": .string(text), "section": .null])
        }
        XCTAssertNotNil(try feed(cooking: part(step: 1, of: 1, text: "Stir.")).cooking)
        XCTAssertNil(try feed(cooking: part(step: 0, of: 3, text: "Stir.")).cooking)
        XCTAssertNil(try feed(cooking: part(step: 4, of: 3, text: "Stir.")).cooking)
        XCTAssertNil(try feed(cooking: part(step: 1, of: 3, text: "  ")).cooking)
        XCTAssertNil(try feed(cooking: part(step: 1, of: 3, text: "Stir.")).cooking?.section)
    }
}
