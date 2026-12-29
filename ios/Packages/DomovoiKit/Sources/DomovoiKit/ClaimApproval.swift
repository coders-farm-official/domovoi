import Foundation
import Observation

// ===========================================================================
// Claim approval (1.5.0, design-notes CLAIM-APPROVAL.md; the server is
// web/backend/api/claim_requests.py): "This is me" on a second device asks
// the devices already linked to that person, and Home's "Who's using this
// phone?" card. The iPhone half of `web/static/claim_approval.jsx`; every
// word is ``ClaimStrings``', the same as the web's with "phone" for
// "browser".
//
//  - The ASKER (this phone): the claimed_elsewhere refusal offers "Ask
//    <Name>'s devices"; the ask polls every 3 s (and reads again on the
//    house's `claim_request_answered`); a yes is collected ONCE, the claim
//    key and the device row stored exactly as after "This is me".
//  - The APPROVER (a phone that is that person's, proven by its device key):
//    the card "A phone wants to be <Name>'s too: … Is it yours?", Yes / No,
//    read again on every `claim_request` naming its person.
//  - A device key that needs a yes (`device_key_pending` in the registration
//    answer): the ask with `kind: "device_key"`, whose `device_key` is kept
//    INACTIVE until the yes (``DeviceKeyStore/rememberPendingKey(_:for:)``).
//    The phone never starts over by itself.
//  - "Who's using this phone?" on Home for a paired phone that is nobody's.
//  - People → the person → Devices (`GET /api/people/{id}/devices`).
//
// Realtime events carry ids only, at the top level of the frame; every name
// is read with a proven GET.
// ===========================================================================

// MARK: - shapes

/// The registration answer's `device_key_pending` (devices.py `_device_key`,
/// claim_requests.py `key_pending`): a device key that needs a yes.
public struct DeviceKeyPending: Equatable, Sendable, Decodable {
    /// `"person"` or `"chats"` (a first key a yes must confirm), `"lost"`
    /// (the row has a key this phone didn't present).
    public let reason: String
    public let personID: Int?
    public let personName: String?
    public let hasChats: Bool
    /// The ways to a key under the same id: `"approval"`, `"admin"`, and
    /// `"new_id"` when nothing hangs on this id.
    public let via: [String]
    public let approvalAvailable: Bool
    /// The phone's own latest ask, when it presented that ask's key.
    public let requestID: String?
    public let requestStatus: String?
    public let matchCode: String?

    public init(
        reason: String, personID: Int? = nil, personName: String? = nil, hasChats: Bool = false,
        via: [String] = ["admin"], approvalAvailable: Bool = false,
        requestID: String? = nil, requestStatus: String? = nil, matchCode: String? = nil
    ) {
        self.reason = reason
        self.personID = personID
        self.personName = personName
        self.hasChats = hasChats
        self.via = via
        self.approvalAvailable = approvalAvailable
        self.requestID = requestID
        self.requestStatus = requestStatus
        self.matchCode = matchCode
    }

    enum CodingKeys: String, CodingKey {
        case reason
        case personID = "person_id"
        case personName = "person_name"
        case hasChats = "has_chats"
        case via, approval, request
    }

    private struct Approval: Decodable { let available: Bool? }
    private struct Request: Decodable {
        let id: String?
        let status: String?
        let match_code: String?
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        reason = (try? c.decodeIfPresent(String.self, forKey: .reason)) ?? nil ?? "lost"
        personID = (try? c.decodeIfPresent(Int.self, forKey: .personID)) ?? nil
        personName = (try? c.decodeIfPresent(String.self, forKey: .personName)) ?? nil
        hasChats = ((try? c.decodeIfPresent(Bool.self, forKey: .hasChats)) ?? nil) ?? false
        via = ((try? c.decodeIfPresent([String].self, forKey: .via)) ?? nil) ?? ["admin"]
        approvalAvailable = ((try? c.decodeIfPresent(Approval.self, forKey: .approval)) ?? nil)?.available ?? false
        let request = (try? c.decodeIfPresent(Request.self, forKey: .request)) ?? nil
        requestID = request?.id
        requestStatus = request?.status
        matchCode = request?.match_code
    }

    /// Whether the person's own devices can say yes (`via` names it).
    public var askDevices: Bool { via.contains("approval") && personName?.isEmpty == false }
}

/// What a claim ask is for.
public enum ClaimKind: String, Sendable, Equatable {
    /// "Be <Name>'s too", when another device has them.
    case claim
    /// Confirm this phone's (first or lost) device key.
    case deviceKey = "device_key"
    /// "Someone new? Welcome!": add a person by name, and be theirs.
    case newPerson = "new_person"
}

/// This phone's own ask, as the house last answered it (the asker's view,
/// claim_requests.py `_asker_view`). Never holds a key.
public struct ClaimAsk: Equatable, Sendable {
    public let id: String
    public let kind: ClaimKind
    /// The person asked for (a claim), the row's person (a device key), or
    /// the new person once added.
    public let personID: Int?
    /// Their name, as this phone knew it when it asked.
    public let personName: String
    /// "Someone new": the name typed.
    public let name: String?
    /// `pending`, `approved`, `denied`, `expired`, `cancelled` or `closed`.
    public let status: String
    /// The four digits the yes card shows (or, for a key replacement, that
    /// the approver types).
    public let matchCode: String?
    /// The server it was asked of.
    public let server: String
    /// Why a `closed` ask closed: `"too_many_wrong_codes"` (the approver
    /// typed the code wrong five times). Nil otherwise.
    public let closedReason: String?
    /// When it was asked, for the poll's slowing down (1.5.1): this phone's
    /// clock when it asked here, the house's `created_at` for one taken up
    /// again after a restart.
    public let startedAt: Date?

    public init(id: String, kind: ClaimKind, personID: Int?, personName: String, name: String?,
                status: String, matchCode: String?, server: String, closedReason: String? = nil,
                startedAt: Date? = nil) {
        self.id = id
        self.kind = kind
        self.personID = personID
        self.personName = personName
        self.name = name
        self.status = status
        self.matchCode = matchCode
        self.server = server
        self.closedReason = closedReason
        self.startedAt = startedAt
    }

    func with(status: String, matchCode: String? = nil, personID: Int? = nil, closedReason: String? = nil) -> ClaimAsk {
        ClaimAsk(id: id, kind: kind, personID: personID ?? self.personID, personName: personName, name: name,
                 status: status, matchCode: matchCode ?? self.matchCode, server: server,
                 closedReason: closedReason ?? self.closedReason, startedAt: startedAt)
    }

    public var pending: Bool { status == "pending" }
}

/// A waiting request as an approver reads it (`GET
/// /api/people/{id}/claim-requests`, claim_requests.py `_approver_view`).
public struct ClaimApproverRow: Equatable, Sendable, Decodable, Identifiable {
    public let id: String
    public let kind: String
    public let personID: Int?
    public let proposedName: String?
    public let askerDeviceID: String?
    public let askerName: String
    public let askerKind: String
    public let expiresAt: String?
    /// Null for a key replacement: the approver types it instead.
    public let matchCode: String?
    /// A yes signs out the device that uses this key now.
    public let replacesKey: Bool
    /// That key was used in the last 24 hours: only an admin may say yes.
    public let adminOnly: Bool
    /// The person's name, on an admin's list (`GET /api/admin/claim-requests`).
    public let personName: String?

    /// Any device-key yes, a first key or a replacement, carries the code
    /// the asking device shows, typed (owner decision, core-0196). Its
    /// `match_code`, if a house still sends one, is never shown here.
    public var asksForCode: Bool { kind == "device_key" }

    /// Only an admin signed in on this phone now may say yes: a key used in
    /// the last day (`admin_only`), and any replacement of a lost key (owner
    /// decision, core-0196).
    public var needsLiveAdmin: Bool { adminOnly || replacesKey }

    public init(
        id: String, kind: String = "claim", personID: Int? = nil, proposedName: String? = nil,
        askerDeviceID: String? = nil, askerName: String = "", askerKind: String = "",
        expiresAt: String? = nil, matchCode: String? = nil, replacesKey: Bool = false, adminOnly: Bool = false,
        personName: String? = nil
    ) {
        self.id = id
        self.kind = kind
        self.personID = personID
        self.proposedName = proposedName
        self.askerDeviceID = askerDeviceID
        self.askerName = askerName
        self.askerKind = askerKind
        self.expiresAt = expiresAt
        self.matchCode = matchCode
        self.replacesKey = replacesKey
        self.adminOnly = adminOnly
        self.personName = personName
    }

    enum CodingKeys: String, CodingKey {
        case id, kind
        case personID = "person_id"
        case proposedName = "proposed_name"
        case askerDeviceID = "asker_device_id"
        case askerName = "asker_name"
        case askerKind = "asker_kind"
        case expiresAt = "expires_at"
        case matchCode = "match_code"
        case replacesKey = "replaces_key"
        case adminOnly = "admin_only"
        case personName = "person_name"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = ((try? c.decodeIfPresent(String.self, forKey: .kind)) ?? nil) ?? "claim"
        personID = (try? c.decodeIfPresent(Int.self, forKey: .personID)) ?? nil
        proposedName = (try? c.decodeIfPresent(String.self, forKey: .proposedName)) ?? nil
        askerDeviceID = (try? c.decodeIfPresent(String.self, forKey: .askerDeviceID)) ?? nil
        askerName = ((try? c.decodeIfPresent(String.self, forKey: .askerName)) ?? nil) ?? ""
        askerKind = ((try? c.decodeIfPresent(String.self, forKey: .askerKind)) ?? nil) ?? ""
        expiresAt = (try? c.decodeIfPresent(String.self, forKey: .expiresAt)) ?? nil
        matchCode = (try? c.decodeIfPresent(String.self, forKey: .matchCode)) ?? nil
        replacesKey = ((try? c.decodeIfPresent(Bool.self, forKey: .replacesKey)) ?? nil) ?? false
        adminOnly = ((try? c.decodeIfPresent(Bool.self, forKey: .adminOnly)) ?? nil) ?? false
        personName = (try? c.decodeIfPresent(String.self, forKey: .personName)) ?? nil
    }
}

extension ClaimApproverRow {
    /// The same row, naming its person (a person's own list carries no name).
    func named(_ name: String) -> ClaimApproverRow {
        ClaimApproverRow(
            id: id, kind: kind, personID: personID, proposedName: proposedName, askerDeviceID: askerDeviceID,
            askerName: askerName, askerKind: askerKind, expiresAt: expiresAt, matchCode: matchCode,
            replacesKey: replacesKey, adminOnly: adminOnly, personName: name
        )
    }
}

/// People → the person → Devices (`GET /api/people/{id}/devices`).
public struct PersonDeviceRow: Equatable, Sendable, Decodable, Identifiable {
    public let deviceID: String
    public let name: String
    public let kind: String
    public let linkedAt: String?
    /// `"approval"`, `"this_is_me"` or `"admin"`.
    public let linkedBy: String
    public let approvedByName: String?
    public let approvedByAdmin: Bool
    public let approvedAt: String?
    public let thisDevice: Bool
    /// This device's sign-in is confirmed, so the person's chats follow onto
    /// it (`chats_follow`, V133). Nil from a house that doesn't say.
    public let chatsFollow: Bool?

    public var id: String { deviceID }

    public init(
        deviceID: String, name: String = "", kind: String = "", linkedAt: String? = nil, linkedBy: String = "admin",
        approvedByName: String? = nil, approvedByAdmin: Bool = false, approvedAt: String? = nil, thisDevice: Bool = false,
        chatsFollow: Bool? = nil
    ) {
        self.chatsFollow = chatsFollow
        self.deviceID = deviceID
        self.name = name
        self.kind = kind
        self.linkedAt = linkedAt
        self.linkedBy = linkedBy
        self.approvedByName = approvedByName
        self.approvedByAdmin = approvedByAdmin
        self.approvedAt = approvedAt
        self.thisDevice = thisDevice
    }

    enum CodingKeys: String, CodingKey {
        case deviceID = "device_id"
        case name, kind
        case linkedAt = "linked_at"
        case linkedBy = "linked_by"
        case approvedByName = "approved_by_name"
        case approvedByAdmin = "approved_by_admin"
        case approvedAt = "approved_at"
        case thisDevice = "this_device"
        case chatsFollow = "chats_follow"
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        deviceID = try c.decode(String.self, forKey: .deviceID)
        name = ((try? c.decodeIfPresent(String.self, forKey: .name)) ?? nil) ?? deviceID
        kind = ((try? c.decodeIfPresent(String.self, forKey: .kind)) ?? nil) ?? ""
        linkedAt = (try? c.decodeIfPresent(String.self, forKey: .linkedAt)) ?? nil
        linkedBy = ((try? c.decodeIfPresent(String.self, forKey: .linkedBy)) ?? nil) ?? "admin"
        approvedByName = (try? c.decodeIfPresent(String.self, forKey: .approvedByName)) ?? nil
        approvedByAdmin = ((try? c.decodeIfPresent(Bool.self, forKey: .approvedByAdmin)) ?? nil) ?? false
        approvedAt = (try? c.decodeIfPresent(String.self, forKey: .approvedAt)) ?? nil
        thisDevice = ((try? c.decodeIfPresent(Bool.self, forKey: .thisDevice)) ?? nil) ?? false
        chatsFollow = (try? c.decodeIfPresent(Bool.self, forKey: .chatsFollow)) ?? nil
    }

    /// How it was linked, as the web's People → Devices says it.
    public var how: String {
        switch linkedBy {
        case "approval":
            let from = approvedByAdmin ? ClaimStrings.anAdmin : (approvedByName ?? ClaimStrings.anotherDevice)
            return ClaimStrings.linkedByApproval(from: from, on: ClaimStrings.date(approvedAt))
        case "this_is_me":
            return ClaimStrings.saidThisIsMe(on: ClaimStrings.date(linkedAt))
        default:
            return ClaimStrings.linkedByAdmin
        }
    }
}

/// A person another device holds: what the claim route's 403 said, for the
/// "Ask <Name>'s devices" offer. `ClaimOffer` (claim_approval.jsx).
public struct ClaimOffer: Equatable, Sendable {
    public let personID: Int
    public let personName: String
    /// The house's own sentence, shown as is.
    public let detail: String
    /// `approval.available`: one of the person's devices can say yes.
    public let approvalAvailable: Bool

    public init(personID: Int, personName: String, detail: String, approvalAvailable: Bool) {
        self.personID = personID
        self.personName = personName
        self.detail = detail
        self.approvalAvailable = approvalAvailable
    }
}

/// `approval.available` of a refusal (`claimed_elsewhere`), false when absent.
public func claimApprovalAvailable(_ error: DomovoiError) -> Bool {
    ((claimBody(error)?["approval"] as? [String: Any])?["available"] as? Bool) ?? false
}

/// `409 person_exists`: "There's already a Sam. Is that you?" and the people.
public struct ClaimDuplicate: Equatable, Sendable {
    public let detail: String
    public let people: [Person]
}

/// What an ask came to.
public enum ClaimAskResult: Equatable, Sendable {
    case asked
    /// The house's own sentence (403, 409, 429…).
    case refused(String)
    /// "Someone new" named a person who is already here.
    case personExists(ClaimDuplicate)
}

/// The realtime frames claim approval listens to (ids only, top level).
public enum ClaimEvents {
    public static let request = "claim_request"
    public static let answered = "claim_request_answered"
    public static let replaceRequested = "device_key_replace_requested"
    public static let all: Set<String> = [request, answered, replaceRequested]

    static func object(_ frame: String) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: Data(frame.utf8))) as? [String: Any]
    }

    static func int(_ value: Any?) -> Int? {
        guard let n = value as? NSNumber, CFGetTypeID(n) != CFBooleanGetTypeID() else { return nil }
        return n.intValue
    }
}

// MARK: - the words (claim_approval.jsx, "phone" for "browser")

public enum ClaimStrings {
    // The offer after `claimed_elsewhere`.
    public static func askDevices(_ name: String) -> String { "Ask \(name)'s devices" }
    public static let signInAsAdmin = "Sign in as admin"

    // The asker's line.
    public static func waiting(_ name: String) -> String { "Waiting for one of \(name)'s devices to say yes…" }
    public static func welcomeWaiting(_ name: String) -> String { "Welcome, \(name)! Waiting for an admin to say yes." }
    public static func waitingKey(_ name: String?) -> String {
        guard let name, !name.isEmpty else { return "Waiting for an admin to say yes…" }
        return "Waiting for one of \(name)'s devices or an admin to say yes…"
    }
    public static func isNowTheirs(_ name: String) -> String { "This phone is \(name)'s now." }
    public static let keyConfirmed = "Confirmed: this phone's private chats are back."
    public static func deniedBy(_ name: String) -> String { "\(name)'s device said no." }
    public static let deniedByAdmin = "An admin said no."
    public static let cancelled = "Cancelled."
    public static let noAnswer = "No answer. Try again, or ask an admin."
    public static func code(_ code: String) -> String { "code \(code)" }
    public static let cancel = "Cancel"
    public static let ok = "OK"

    /// "Who's using this phone?" when the household could not be read. Android's
    /// read failure line is "Couldn't load this. Try again." (`ApiHooks.kt`);
    /// the card says what it could not load.
    public static let peopleNotRead = "Couldn't load the names. Try again."
    public static let peopleTryAgain = "Try again"

    /// The asker's line for `ask` (``ClaimAskStatus`` on the web).
    public static func line(_ ask: ClaimAsk) -> String {
        let who = ask.personName.isEmpty ? "that person" : ask.personName
        switch ask.status {
        case "pending":
            switch ask.kind {
            case .newPerson: return welcomeWaiting(ask.name ?? "")
            case .deviceKey: return ask.personID != nil ? waitingKey(who) : waitingKey(nil)
            case .claim: return waiting(who)
            }
        case "approved":
            switch ask.kind {
            case .deviceKey: return keyConfirmed
            case .newPerson: return isNowTheirs(ask.name ?? who)
            case .claim: return isNowTheirs(who)
            }
        case "denied":
            return ask.kind == .newPerson || ask.personID == nil ? deniedByAdmin : deniedBy(who)
        case "cancelled":
            return cancelled
        case "closed":
            return closedLine(ask)
        default:
            return noAnswer
        }
    }

    /// `status: "closed"` with `closed_reason: "too_many_wrong_codes"`
    /// (CLAIM-APPROVAL §9.1, core-0192).
    public static let closedWrongCodes = "Closed: the code was typed wrong five times. Ask again, or ask an admin."

    static func closedLine(_ ask: ClaimAsk) -> String {
        ask.closedReason == "too_many_wrong_codes" ? closedWrongCodes : noAnswer
    }

    // The approver's card.
    public static func approverCard(_ row: ClaimApproverRow, personName: String?) -> String {
        let browser = row.askerKind.lowercased() == "browser"
        let noun = browser ? "browser" : "phone"
        let who = (personName?.isEmpty == false ? personName : nil) ?? "someone"
        if row.kind == "new_person" {
            return "A new \(noun) says it belongs to someone new: \(row.proposedName ?? ""). Add them?"
        }
        if row.kind == "device_key" && row.replacesKey {
            let asWhose = row.personID != nil ? " as \(who)'s" : ""
            return "\(row.askerName) (\(row.askerKind)) asks for a new key\(asWhose). "
                + "Yes signs out the device called \(row.askerName) that uses this key now."
        }
        if row.kind == "device_key" {
            return row.personID != nil
                ? "\(row.askerName) (\(row.askerKind)) asks to be confirmed as \(who)'s. Is it yours?"
                : "\(row.askerName) (\(row.askerKind)) asks for its key back (it has earlier chats). Confirm it?"
        }
        return "\(browser ? "A browser" : "A phone") wants to be \(who)'s too: \(row.askerName) (\(row.askerKind)). Is it yours?"
    }
    public static func shouldShowCode(_ code: String) -> String { "It should show the code \(code)." }
    /// On a claim card, when this phone is confirmed for that person (the
    /// dashboard's card): a yes also shows the asker the new chats typed
    /// while signed in (V133).
    public static let yesShowsChats = "Saying yes lets it see and write in the new chats you type while signed in."

    /// Whether the claim card carries ``yesShowsChats``: only a claim, for the
    /// person this phone is, and only while this phone's own sign-in is
    /// confirmed (`chats_follow`); an unconfirmed phone's yes shows nothing.
    public static func yesShowsChats(_ row: ClaimApproverRow, owner: DeviceOwner?) -> Bool {
        guard row.kind == "claim", let owner, owner.chatsFollow == true, let person = row.personID else { return false }
        return person == owner.id
    }

    /// On a claim card, for an admin signed in on this phone while this phone
    /// isn't confirmed for that person (the dashboard's words): the house
    /// confirms the asker through the admin's yes only when none of the
    /// person's own devices shows their chats yet.
    public static let adminYesShowsChats =
        "If none of their phones or browsers shows their chats yet, saying yes lets this one see and write "
        + "in the new chats they type while signed in."

    /// A claim card's detail line: the chats sentence (this phone's own, or the
    /// live admin's), then the code, joined as the dashboard joins them. Nil
    /// when none is there.
    public static func claimDetail(_ row: ClaimApproverRow, owner: DeviceOwner?, adminLive: Bool = false) -> String? {
        var parts: [String] = []
        if yesShowsChats(row, owner: owner) {
            parts.append(yesShowsChats)
        } else if row.kind == "claim", adminLive {
            parts.append(adminYesShowsChats)
        }
        if let code = row.matchCode { parts.append(shouldShowCode(code)) }
        return parts.isEmpty ? nil : parts.joined(separator: " ")
    }
    public static let typeTheCodeToSayYes = "To say yes, type the 4-digit code the asking device shows."
    /// A replacement of a lost key: only an admin may say yes (core-0196).
    public static let replaceAdminOnly =
        "Only an admin signed in on this phone can replace a key. Say no if it isn't you."
    public static let adminOnly =
        "That key was used in the last day, so only an admin (signed in) can say yes. Say no if it isn't you."
    public static let yes = "Yes"
    public static let no = "No"
    public static let yesAddThem = "Yes, add them"
    public static let typeCodeTitle = "Type the code"
    public static func typeCodePrompt(_ asker: String) -> String { "Type the 4-digit code \(asker) shows" }
    public static let sayYes = "Say yes"
    /// `claim_code_mismatch` (help desk's title).
    public static let codeMismatch = "That isn't the code the phone shows."
    /// `409 claim_request_closed`, said plainly.
    public static let alreadyAnswered = "That ask was already answered, cancelled, or ran out of time."
    /// `409 claim_request_closed` for a device-key yes when that phone's key
    /// or person changed since it asked (the row is no longer the person's).
    public static let changedSinceAsked =
        "That phone's key or person changed since it asked, so nothing changed. It can ask again."

    // Someone asked, under this phone's id, for a new key.
    public static let replaceAsked = "Someone asked to replace this phone's key."
    public static let replaceDetail = "If that wasn't you, say no: a yes would sign this phone out of its private chats."
    public static let noKeepMine = "No, keep mine"
    /// An admin claim whose house changed while signing in.
    public static let houseChangedTryAgain = "The house changed while you signed in. Try again."
    /// "No, keep mine" didn't reach the house.
    public static let noNotSent = "Couldn't send your no. Try again."
    public static let dismiss = "Dismiss"

    // A device key that needs a yes (`device_key_pending`).
    public static let keyLost = "This phone lost its key, so its private chats are hidden here."
    public static let keyNeedsYes = "This phone needs a yes before its private chats show here."
    public static func keyAskDevices(_ name: String) -> String { "Ask \(name)'s devices or an admin to confirm this phone." }
    public static let keyAskAdmin = "Ask an admin to confirm this phone."
    public static let ask = "Ask"
    /// Settings' way back for a lost key (`device_key_ok: false`).
    public static let askToConfirmThisPhone = "Ask to confirm this phone"
    public static let keyWaiting = "Waiting for a yes for this phone…"
    /// The asker's code for a device-key ask: the device that says yes types
    /// it (owner decision, core-0196).
    public static func keyCode(_ code: String) -> String { "The device that says yes will ask for this code: \(code)." }
    public static let keyDenied = "The answer was no."

    /// The device-key notice's line for `ask` (``ClaimApprovalHost``).
    public static func keyLine(_ ask: ClaimAsk) -> String {
        switch ask.status {
        case "pending": return keyWaiting
        case "approved": return keyConfirmed
        case "denied": return keyDenied
        case "closed": return closedLine(ask)
        default: return noAnswer
        }
    }

    // "Who's using this phone?"
    public static let whoTitle = "Who's using this phone?"
    public static let whoSub = "Pick your name so your chats, music and reminders are yours."
    public static let someoneNew = "Someone new? Welcome!"
    public static let sharedScreen = "This is a shared screen"
    public static let notNow = "Not now"
    public static let yourName = "Your name"
    public static let addMe = "Add me"
    public static func thatsMe(_ name: String) -> String { "That's me (\(name))" }
    /// Marking a shared screen is an admin's (the web's button title).
    public static let sharedNeedsAdmin = "An admin signs in to mark it."

    // People → the person → Devices.
    public static let devicesLabel = "Devices"
    public static func noDevices(_ name: String) -> String { "No phone or browser is \(name)'s." }
    public static let thisOne = "This one"
    public static let anAdmin = "an admin"
    public static let anotherDevice = "another device"
    public static func linkedByApproval(from: String, on date: String) -> String {
        "linked by approval from \(from) on \(date)"
    }
    public static func saidThisIsMe(on date: String) -> String { "said \u{201C}this is me\u{201D} on \(date)" }
    public static let linkedByAdmin = "linked by an admin"

    /// A server timestamp (`isoformat()`, microseconds and offset) as a
    /// medium date, or the text as it came.
    public static func date(_ iso: String?, locale: Locale = .current) -> String {
        guard let iso, let when = claimDate(iso) else { return iso ?? "" }
        let f = DateFormatter()
        f.locale = locale
        f.dateStyle = .medium
        f.timeStyle = .none
        return f.string(from: when)
    }
}

/// A server timestamp, with or without its fraction of a second.
public func claimDate(_ iso: String) -> Date? {
    let trimmed = iso.replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression)
    let f = ISO8601DateFormatter()
    return f.date(from: trimmed)
}

// MARK: - "Who's using this phone?": who sees it, and "Not now"

/// Whether Home shows "Who's using this phone?": a paired phone that is
/// nobody's, not a shared screen, not a guest (unpaired), not a room, and
/// not hidden by "Not now" these 7 days.
public func whoIsUsingShows(
    paired: Bool, hasOwner: Bool, sharedScreen: Bool, roomMode: Bool, snoozed: Bool, hasDeviceID: Bool
) -> Bool {
    paired && !hasOwner && !sharedScreen && !roomMode && !snoozed && hasDeviceID
}

/// "Not now", kept on the phone per server (the web's `domovoi-who-snooze`,
/// per server): it hides the card 7 days. It goes when the phone stops
/// being someone's, so the card asks the next person.
public final class WhoSnoozeBook: Sendable {
    public static let key = "domovoi.who.snooze"
    public static let hideMs: Int64 = 7 * 24 * 3600 * 1000

    private let place: any SavedState

    public init(place: any SavedState = SavedStateBox()) {
        self.place = place
    }

    private func all() -> [String: Int64] {
        place.read().flatMap { try? JSONDecoder().decode([String: Int64].self, from: $0) } ?? [:]
    }

    private func write(_ value: [String: Int64]) {
        if let blob = try? JSONEncoder().encode(value) { place.write(blob) }
    }

    public func snoozed(server: String, nowMs: Int64) -> Bool {
        guard let at = all()[ServerCredentials.normalize(server)] else { return false }
        return nowMs - at < Self.hideMs
    }

    public func snooze(server: String, nowMs: Int64) {
        var value = all()
        value[ServerCredentials.normalize(server)] = nowMs
        write(value)
    }

    public func reopen(server: String) {
        var value = all()
        guard value.removeValue(forKey: ServerCredentials.normalize(server)) != nil else { return }
        write(value)
    }
}

// MARK: - the cat's animation, as a decision

/// The "Who's using this?" cat (web/static/img/who-cat.svg): a head tilt, an
/// ear twitch, a blink and a tail sway, once when it appears and then now and
/// then, 6 to 15 seconds apart, chosen at random: never a constant loop.
/// STILL when the system's Reduce Motion is on (owner's rule). The view
/// draws; this decides.
public struct WhoCatMotion: Equatable, Sendable {
    /// Whether it moves at all.
    public let animates: Bool

    public init(reduceMotion: Bool) {
        animates = !reduceMotion
    }

    /// The shortest and longest wait between two moves.
    public static let gap: ClosedRange<Double> = 6...15

    /// The wait before the next move, from a number in 0..<1.
    public static func nextGap(_ unit: Double) -> Double {
        let u = min(max(unit, 0), 1)
        return gap.lowerBound + (gap.upperBound - gap.lowerBound) * u
    }

    /// One move, as the svg's keyframes name them.
    public enum Move: CaseIterable, Sendable {
        case tilt, twitchLeft, twitchRight, blink, sway
    }

    /// The moves in one round: all of them on appear, one or two at random
    /// after that.
    public static func round(first: Bool, pick: Double) -> [Move] {
        if first { return [.tilt, .blink, .twitchLeft, .sway] }
        let all = Move.allCases
        let i = min(Int(min(max(pick, 0), 0.999) * Double(all.count)), all.count - 1)
        return i % 2 == 0 ? [all[i], .blink] : [all[i]]
    }
}

// MARK: - the model

/// Claim approval's state for this phone, owned by ``ShellModel/claims``: the
/// one ask this phone has out (module state on the web: it survives moving
/// between screens), the approval cards, the "replace this phone's key"
/// asks, the device-key notice and the "Who's using this phone?" card.
@MainActor
@Observable
public final class ClaimModel {

    @ObservationIgnored private weak var shell: ShellModel?

    /// This phone's ask, or nil.
    public private(set) var ask: ClaimAsk?

    /// The waiting requests for this phone's person, as last read.
    public private(set) var approvals: [ClaimApproverRow] = []
    /// Ids answered (or gone) here, kept off the cards until the next read.
    private var gone: Set<String> = []
    /// An answer on its way (its card's buttons are off).
    public private(set) var answering: String?
    /// A "No, keep mine" on its way: its own slot, so it is never blocked
    /// (silently) by an approver's answer in flight.
    public private(set) var refusing: String?
    /// What the last answer came to, when it needs saying (a 409, a wrong code).
    public private(set) var answerNote: String?

    /// "Someone asked to replace this phone's key" (request ids), at the
    /// ACTIVE house only: they are tied to the house that sent them and
    /// never shown (or answered) at another.
    public var replaceAsks: [String] {
        guard let shell, let replaceServer,
              replaceServer == ServerCredentials.normalize(shell.container.store.serverURL) else { return [] }
        return replaceIDs
    }
    private var replaceIDs: [String] = []
    /// The house ``replaceIDs`` came from.
    private var replaceServer: String?

    /// The device-key notice was dismissed (until the next registration says
    /// it again).
    public var keyNoticeDismissed = false

    // "Who's using this phone?"
    /// The household of the ACTIVE house, for the card's buttons; nil while
    /// unread, or when what was read is another house's (``peopleServer``).
    public var people: [Person]? {
        guard let shell, let peopleServer,
              peopleServer == ServerCredentials.normalize(shell.container.store.serverURL) else { return nil }
        return roster
    }
    private var roster: [Person]?
    /// The house ``roster`` was read from.
    private var peopleServer: String?
    public private(set) var cardOffer: ClaimOffer?

    /// An action refused for want of an admin, done again once this phone
    /// signs in as admin at the same house (1.5.1, ``signInThenRetry(_:)``).
    @ObservationIgnored private var adminRetry: AdminRetry?
    public private(set) var cardDuplicate: ClaimDuplicate?
    public private(set) var cardMessage: String?
    public private(set) var cardBusy = false
    /// Bumped by "Not now" and by its undoing, so a view drawing the card follows.
    public private(set) var snoozeRevision = 0

    @ObservationIgnored public let snoozes: WhoSnoozeBook

    /// How often a waiting ask is read at first (3 s, for 2 minutes; then
    /// 30 s, and 60 s after 30 minutes: ``ClaimWaitingRules/pollDelay(waited:first:slow:slowest:)``).
    /// A test shortens it.
    @ObservationIgnored public var pollInterval: Duration = .seconds(3)
    /// The slower steps of the poll (1.5.1: a "Someone new" ask waits days).
    @ObservationIgnored public var slowPollInterval: Duration = .seconds(30)
    @ObservationIgnored public var slowestPollInterval: Duration = .seconds(60)
    /// How often a waiting count above 0 is read again (about once a minute).
    @ObservationIgnored public var waitingRereadInterval: Duration = ClaimWaitingRules.reread
    @ObservationIgnored public var sleep: @Sendable (Duration) async -> Void = { try? await Task.sleep(for: $0) }
    @ObservationIgnored public var now: @Sendable () -> Date = { Date() }

    @ObservationIgnored private var pollTask: Task<Void, Never>?
    /// The read of the ask in flight, which a second ``poll()`` awaits
    /// rather than skipping (the echo of our own yes must see its answer).
    @ObservationIgnored private var pollRun: Task<Void, Never>?
    @ObservationIgnored private var approvalsAsked = 0

    init(shell: ShellModel, snoozes: WhoSnoozeBook) {
        self.shell = shell
        self.snoozes = snoozes
        // Whose the phone is moved: the cards were read for the previous
        // owner, and go; the new owner's are read.
        shell.container.personScope.observe(self, on: .person) { model in model.ownerMoved() }
    }

    // MARK: where it all goes

    private var server: String { shell.map { ServerCredentials.normalize($0.container.store.serverURL) } ?? "" }
    private var deviceID: String? { shell?.deviceID }

    private func asksPath(_ id: String? = nil) -> String? {
        guard let deviceID else { return nil }
        let base = "/api/devices/\(DeviceRegistry.pathEscaped(deviceID))/claim-requests"
        return id.map { "\(base)/\(DeviceRegistry.pathEscaped($0))" } ?? base
    }

    // MARK: - the asker

    /// Ask: `{person_id}` (a claim), `{kind: "device_key"}` or `{kind:
    /// "new_person", name}`. A `device_key` 201 hands this phone its key
    /// once: kept INACTIVE (``DeviceKeyStore/rememberPendingKey(_:for:)``)
    /// until a yes. A waiting ask is read every 3 s.
    @discardableResult
    public func submit(_ kind: ClaimKind, personID: Int? = nil, personName: String = "", name: String? = nil) async -> ClaimAskResult {
        guard let shell, let path = asksPath(), !server.isEmpty, let deviceID else {
            return .refused(failureText("claim", .noServer))
        }
        var object: [String: Any] = [:]
        switch kind {
        case .claim: object["person_id"] = personID ?? 0
        case .deviceKey: object["kind"] = kind.rawValue
        case .newPerson:
            object["kind"] = kind.rawValue
            object["name"] = name ?? ""
        }
        guard let body = try? JSONSerialization.data(withJSONObject: object) else { return .refused(ClaimStrings.noAnswer) }
        let at = server
        let before = shell.owners.deviceOwner(for: at)
        let outcome = await call(method: "POST", path: path, body: body, kind: kind, at: at, deviceID: deviceID)
        switch outcome {
        case .failure(let error):
            if error.failure?.status == 409, claimCode(error) == "person_exists" {
                let people = ((claimBody(error)?["people"] as? [[String: Any]]) ?? []).compactMap { row -> Person? in
                    guard let id = ClaimEvents.int(row["id"]) else { return nil }
                    return Person(id: id, name: row["name"] as? String ?? "")
                }
                return .personExists(ClaimDuplicate(detail: claimDetail(error) ?? "", people: people))
            }
            return .refused(claimDetail(error) ?? failureText("claim", error))
        case .success(let object):
            guard let id = object["id"] as? String else { return .refused(ClaimStrings.noAnswer) }
            ask = ClaimAsk(
                id: id, kind: kind, personID: ClaimEvents.int(object["person_id"]) ?? personID,
                personName: personName, name: (object["proposed_name"] as? String) ?? name,
                status: "pending", matchCode: object["match_code"] as? String, server: at,
                startedAt: now()
            )
            if (object["status"] as? String) == "pending" {
                startPolling()
            } else {
                await apply(object, before: before)
            }
            return .asked
        }
    }

    /// One call of the ask's own, in the claim line (a collect stores a claim
    /// key, and must not cross a registration), with the claim key this
    /// phone holds there and, for a `device_key` ask, the inactive key it
    /// was handed. A collecting answer's device row is stored in the same
    /// step, exactly as a claim's (``rememberDeviceAnswer(_:server:data:forgetCount:)``).
    private func call(
        method: String, path: String, body: Data? = nil, kind: ClaimKind, at server: String, deviceID: String
    ) async -> Result<[String: Any], DomovoiError> {
        guard let shell else { return .failure(.noServer) }
        let client = shell.container.client
        let book = shell.owners
        let keys = shell.container.deviceKeys
        let pending = kind == .deviceKey ? keys.pendingKey(for: server) : nil
        let under = asksPath() ?? path
        let result: Result<Data, DomovoiError> = await book.line.run {
            let forgets = book.forgetCount(for: server)
            let headers = claimHeaders(deviceID: deviceID, claimKey: book.claimKey(for: server))
            let send: @Sendable () async throws(DomovoiError) -> Data = { () async throws(DomovoiError) -> Data in
                try await client.raw(method: method, path: path, body: body, headers: headers, onlyTo: server)
            }
            do throws(DomovoiError) {
                let data: Data
                if let pending {
                    data = try await DomovoiClient.presenting(pendingKey: pending, under: under, send)
                } else {
                    data = try await send()
                }
                // A device_key 201: its key, once, kept inactive.
                if let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                    // Only the POST 201 of a device-key ask hands a key: one in
                    // a poll's answer, or another kind's, is never kept
                    // (R7F-IOS-ID-3).
                    if method == "POST", kind == .deviceKey,
                       let key = headerSafeDeviceKey(object["device_key"] as? String) {
                        keys.rememberPendingKey(key, for: server)
                    }
                    // The collecting read: the device row, with its claim key.
                    if object["claim_key"] != nil, let device = object["device"] as? [String: Any],
                       let row = try? JSONSerialization.data(withJSONObject: device) {
                        rememberDeviceAnswer(book, server: server, data: row, forgetCount: forgets)
                    }
                }
                return .success(data)
            } catch {
                return .failure(error)
            }
        }
        switch result {
        case .failure(let error): return .failure(error)
        case .success(let data):
            guard let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any] else {
                return .failure(.notDomovoi("that isn't Domovoi: the answer is not what this app understands"))
            }
            // Strip the keys before the object goes anywhere else.
            var safe = object
            safe["device_key"] = nil
            safe["claim_key"] = safe["claim_key"] == nil ? nil : true
            if var device = safe["device"] as? [String: Any] {
                device["claim_key"] = nil
                safe["device"] = device
            }
            return .success(safe)
        }
    }

    /// What a read of the ask said.
    private func apply(_ object: [String: Any], before: DeviceOwner?) async {
        guard let current = ask, (object["id"] as? String) == current.id, let shell else { return }
        let status = object["status"] as? String ?? current.status
        let next = current.with(status: status, matchCode: object["match_code"] as? String,
                                personID: ClaimEvents.int(object["person_id"]),
                                closedReason: object["closed_reason"] as? String)
        ask = next
        if status != "pending" { stopPolling() }
        // Collected (once): stored in the line already; now the claim's own
        // refresh, as after "This is me".
        if object["claim_key"] != nil {
            let device = (object["device"] as? [String: Any]).flatMap { try? JSONSerialization.data(withJSONObject: $0) }
            let row = device.flatMap { try? DomovoiClient.decode($0, as: DeviceRegistry.DeviceRow.self) }
            await collected(before: before, row: row, at: next.server)
        }
        if status == "approved", next.kind == .deviceKey {
            // The yes made the inactive key this row's: it is this phone's now.
            shell.container.deviceKeys.activatePendingKey(for: next.server)
            keyNoticeDismissed = false
            shell.personIdentityMayHaveMoved()
            shell.ownersChanged()
            shell.sendRegister()
        }
        if status == "denied" || status == "expired" || status == "cancelled" || status == "closed",
           next.kind == .deviceKey {
            shell.container.deviceKeys.rememberPendingKey(nil, for: next.server)
        }
    }

    /// The claim landed by approval: the same as after "This is me". A phone
    /// that was someone else's runs the one full refresh (`refresh: "full"`),
    /// which ends admin; otherwise only an `admin_ended` ends it.
    private func collected(before: DeviceOwner?, row: DeviceRegistry.DeviceRow?, at server: String) async {
        guard let shell else { return }
        shell.ownersChanged()
        let after = shell.owners.deviceOwner(for: server)
        if let before, before.id != after?.id || row?.refreshFull == true {
            await shell.ownerChangedByTheHouse(previous: .some(before), registerAgain: true)
        } else if row?.adminEnded == true {
            await shell.container.admin.ownerChanged()
            shell.personIdentityMayHaveMoved()
        }
        if after != nil {
            let away = shell.away
            Task { await away.offer(after: .profileClaimed) }
        }
    }

    /// Read the ask now (every 3 s, and on the house's word). A read already
    /// in flight is awaited first, never skipped: it may have been sent
    /// before the yes, so when the ask is still waiting after it, it is read
    /// again. The house's echo of our own yes therefore always sees the
    /// collected answer before it decides anything (no needless refresh).
    public func poll() async {
        if let running = pollRun {
            await running.value
        }
        guard ask?.pending == true else { return }
        let run = Task { @MainActor [weak self] () -> Void in await self?.readAsk() }
        pollRun = run
        await run.value
        if pollRun == run { pollRun = nil }
    }

    /// One read of the ask.
    private func readAsk() async {
        guard let current = ask, current.pending, let shell, let deviceID,
              let path = asksPath(current.id) else { return }
        guard ServerCredentials.normalize(shell.container.store.serverURL) == current.server else {
            stopPolling()
            return
        }
        let before = shell.owners.deviceOwner(for: current.server)
        let answer = await call(method: "GET", path: path, kind: current.kind, at: current.server, deviceID: deviceID)
        // Still the house it was asked of? A read that lands after a switch
        // is not applied here (its device row, if any, was stored for that
        // house only, in the claim line).
        guard ServerCredentials.normalize(shell.container.store.serverURL) == current.server else {
            stopPolling()
            return
        }
        switch answer {
        case .success(let object):
            await apply(object, before: before)
        case .failure(let error):
            // Anyone but the asker gets 404: run out, or gone.
            if error.failure?.status == 404, ask?.id == current.id {
                ask = current.with(status: "expired")
                stopPolling()
                if current.kind == .deviceKey { shell.container.deviceKeys.rememberPendingKey(nil, for: current.server) }
            }
        }
    }

    /// The wait before the next read of the ask: 3 s for its first 2
    /// minutes, then 30 s, then 60 s after 30 minutes (the web's).
    public var nextPollDelay: Duration {
        let waited = ask?.startedAt.map { now().timeIntervalSince($0) } ?? 0
        return ClaimWaitingRules.pollDelay(
            waited: waited, first: pollInterval, slow: slowPollInterval, slowest: slowestPollInterval
        )
    }

    private func startPolling() {
        pollTask?.cancel()
        pollTask = Task { @MainActor [weak self] in
            while !Task.isCancelled {
                guard let interval = self?.nextPollDelay, let sleep = self?.sleep else { return }
                await sleep(interval)
                guard !Task.isCancelled, let self, self.ask?.pending == true else { return }
                await self.poll()
            }
        }
    }

    /// A waiting ask stops being read while the app is at another house;
    /// once its house is the active one again (any identity move runs
    /// ``ownerMoved()``), it is read again, at once and every 3 s.
    private func resumePollingIfHome() {
        guard let ask, ask.pending, pollTask == nil, let shell,
              ask.server == ServerCredentials.normalize(shell.container.store.serverURL) else { return }
        startPolling()
        Task { @MainActor [weak self] in await self?.poll() }
    }

    private func stopPolling() {
        pollTask?.cancel()
        pollTask = nil
    }

    /// Cancel: the approvers' cards go (`DELETE`). A run-out ask answers 409,
    /// which changes nothing here.
    public func cancel() async {
        guard let current = ask else { return }
        stopPolling()
        ask = nil
        guard current.pending, let deviceID, let path = asksPath(current.id) else { return }
        _ = await call(method: "DELETE", path: path, kind: current.kind, at: current.server, deviceID: deviceID)
        if current.kind == .deviceKey {
            shell?.container.deviceKeys.rememberPendingKey(nil, for: current.server)
        }
    }

    /// This phone's own open ask from before (1.5.1: a "Someone new" ask
    /// waits days, and the app may have been closed or the phone off): `GET
    /// /api/devices/{id}/claim-requests`, newest first, proven by the device
    /// key (anyone else is answered `[]`). The newest is taken up again and
    /// read at once, which collects a yes that came meanwhile. After every
    /// registration that landed; nothing when an ask is already held.
    public func resumeOwnAsk() async {
        guard ask == nil, let shell, let deviceID, let path = asksPath(), !server.isEmpty else { return }
        let at = server
        guard shell.container.deviceKeys.holdsDeviceKey(for: at) else { return }
        let data: Data
        do throws(DomovoiError) {
            data = try await shell.container.client.raw(
                method: "GET", path: path, headers: claimHeaders(deviceID: deviceID, claimKey: nil), onlyTo: at
            )
        } catch {
            return
        }
        guard ask == nil, server == at,
              let rows = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]] else { return }
        let open = rows.first { row in
            guard let kind = (row["kind"] as? String).flatMap(ClaimKind.init(rawValue:)), kind != .deviceKey,
                  let status = row["status"] as? String else { return false }
            return status == "pending" || status == "approved"
        }
        guard let row = open, let id = row["id"] as? String,
              let kind = (row["kind"] as? String).flatMap(ClaimKind.init(rawValue:)) else { return }
        let personID = ClaimEvents.int(row["person_id"])
        let known = personID.flatMap { id in roster?.first { $0.id == id }?.name } ?? ""
        ask = ClaimAsk(
            id: id, kind: kind, personID: personID, personName: known, name: row["proposed_name"] as? String,
            status: "pending", matchCode: row["match_code"] as? String, server: at,
            startedAt: (row["created_at"] as? String).flatMap(claimDate) ?? now()
        )
        startPolling()
        await poll()
    }

    /// "OK" under an answered ask.
    public func clear() {
        stopPolling()
        ask = nil
    }

    /// The asker's last result goes once whose the phone is has moved, or a
    /// claim landed another way ("Alex's device said no." must not outlive a
    /// later "This is me"). An ask still waiting stays, and so does the yes
    /// that moved the owner ("This phone is Sam's now.").
    func clearFinishedAsk() {
        guard let ask, !ask.pending, ask.status != "approved" else { return }
        stopPolling()
        self.ask = nil
    }

    /// Whether a `device_owner_changed` naming `owner` for this phone is the
    /// echo of this phone's own ask being collected (read it; no blocking
    /// refresh for it).
    ///
    /// Only while the ask is still WAITING and was made of the active house:
    /// an answered ask on screen (it stays until OK) or one made of another
    /// house never claims the house's word as its own, so an admin's change
    /// of owner runs its full refresh. A new person's id is known once the
    /// house says; until then any person is read, and the read decides.
    func expects(owner: Int??) -> Bool {
        guard let ask, ask.pending, let shell,
              ask.server == ServerCredentials.normalize(shell.container.store.serverURL) else { return false }
        switch ask.kind {
        case .claim:
            if case .some(.some(let id)) = owner { return id == ask.personID }
            return false
        case .newPerson:
            if case .some(.some(let id)) = owner { return ask.personID == nil || id == ask.personID }
            return false
        case .deviceKey:
            return false
        }
    }

    // MARK: - the approver

    /// This phone's person at the active server, when it can say yes: not a
    /// shared screen, and holding its device key.
    private var approverPerson: DeviceOwner? {
        guard let shell, !shell.visibility.sharedScreen else { return nil }
        let at = shell.container.store.serverURL
        guard shell.container.deviceKeys.holdsDeviceKey(for: at) else { return nil }
        return shell.owners.deviceOwner(for: at)
    }

    /// Ids of the cards that came from an admin's list only (1.5.1): they
    /// are answered as the admin (a "Someone new" has nobody else to ask).
    private var adminRowIDs: Set<String> = []

    /// Read this person's waiting requests again (`GET
    /// /api/people/{id}/claim-requests`); a 403 (not an approver) shows none.
    /// With an admin signed in here now, every waiting request too (`GET
    /// /api/admin/claim-requests`, 1.5.1), the web's admin cards: "Someone
    /// new" asks reach an admin's phone, after the notification's sign-in.
    public func refreshApprovals() async {
        guard let shell else {
            approvals = []
            return
        }
        let owner = approverPerson
        let live = adminLive
        guard owner != nil || live else {
            approvals = []
            adminRowIDs = []
            return
        }
        approvalsAsked += 1
        let mine = approvalsAsked
        let at = shell.container.store.serverURL
        var rows: [ClaimApproverRow] = []
        if let owner {
            do throws(DomovoiError) {
                let data = try await shell.container.client.raw(
                    method: "GET", path: "/api/people/\(owner.id)/claim-requests", onlyTo: at
                )
                rows = ((try? DomovoiClient.decode(data, as: [ClaimApproverRow].self)) ?? [])
                    .map { $0.personName == nil ? $0.named(owner.name) : $0 }
            } catch {
                rows = []
            }
        }
        var adminRows: [ClaimApproverRow] = []
        if live {
            let client = shell.container.client
            let data = try? await shell.container.admin.call { headers, server in
                try await client.raw(method: "GET", path: "/api/admin/claim-requests", headers: headers, onlyTo: server)
            }
            adminRows = data.flatMap { try? DomovoiClient.decode($0, as: AdminClaimList.self) }?.requests ?? []
        }
        guard mine == approvalsAsked, approverPerson?.id == owner?.id else { return }
        let personIDs = Set(rows.map(\.id))
        let extra = adminRows.filter { !personIDs.contains($0.id) }
        approvals = rows + extra
        adminRowIDs = Set(extra.map(\.id))
    }

    /// `GET /api/admin/claim-requests`'s `requests`.
    private struct AdminClaimList: Decodable {
        let requests: [ClaimApproverRow]
    }

    /// The cards to draw now: not answered here, not run out, not this
    /// phone's own ask.
    public var cards: [ClaimApproverRow] {
        let at = now()
        return approvals.filter { row in
            !gone.contains(row.id)
                && row.askerDeviceID != deviceID
                && (row.expiresAt.flatMap(claimDate).map { $0 > at } ?? true)
        }
    }

    /// The person the cards are for (their name).
    public var approverName: String? { approverPerson?.name }

    /// The person this phone is, as the house last said, when it can say yes
    /// (``ClaimStrings/claimDetail(_:owner:)`` reads whether it is confirmed).
    public var approverOwner: DeviceOwner? { approverPerson }

    /// Whether an admin is signed in on this phone now (a live session, not
    /// only kept today): what an `admin_only` yes needs.
    public var adminLive: Bool {
        guard let shell else { return false }
        if case .signedIn = shell.admin.state { return true }
        return false
    }

    /// Whether the card offers Yes: an `admin_only` key replacement (that key
    /// was used in the last day) only to a live admin; No always.
    public func offersYes(_ row: ClaimApproverRow) -> Bool {
        !row.needsLiveAdmin || adminLive
    }

    /// Answer a card (`POST /api/claim-requests/{id}/answer`). A yes that
    /// replaces a key carries the code typed; an `admin_only` yes goes as the
    /// live admin (its Bearer). The first answer wins: a 409 says so plainly
    /// and the card goes; a wrong code keeps it.
    public func answer(_ row: ClaimApproverRow, yes: Bool, code: String? = nil) async {
        guard let shell, answering == nil else { return }
        answering = row.id
        answerNote = nil
        defer { answering = nil }
        var object: [String: Any] = ["answer": yes ? "yes" : "no"]
        if yes, row.asksForCode { object["code"] = (code ?? "").trimmingCharacters(in: .whitespaces) }
        guard let body = try? JSONSerialization.data(withJSONObject: object) else { return }
        let path = "/api/claim-requests/\(DeviceRegistry.pathEscaped(row.id))/answer"
        let client = shell.container.client
        do {
            if adminRowIDs.contains(row.id), !(yes && row.needsLiveAdmin) {
                // From the admin's list: answered as the admin (today's
                // grant may open it with Face ID first).
                _ = try await shell.container.admin.act { headers, server in
                    try await client.raw(method: "POST", path: path, body: body, headers: headers, onlyTo: server)
                }
            } else if yes, row.needsLiveAdmin {
                // Only a live admin may say yes here (never the day's grant
                // unasked): no session, no yes.
                guard adminLive else {
                    answerNote = row.adminOnly ? ClaimStrings.adminOnly : ClaimStrings.replaceAdminOnly
                    return
                }
                _ = try await shell.container.admin.call { headers, server in
                    try await client.raw(method: "POST", path: path, body: body, headers: headers, onlyTo: server)
                }
            } else {
                _ = try await client.raw(method: "POST", path: path, body: body, onlyTo: shell.container.store.serverURL)
            }
            gone.insert(row.id)
        } catch is AdminSession.NotSignedIn {
            answerNote = adminRowIDs.contains(row.id) ? ClaimStrings.signInToSeeWho : ClaimStrings.adminOnly
            return
        } catch let unavailable as AdminSession.AdminUnavailable {
            answerNote = unavailable.reason
            return
        } catch {
            let failed = error as? DomovoiError
            let code = failed.flatMap(claimCode)
            if code == "claim_code_mismatch" {
                // The house's own sentence, as sent: it says how many tries
                // are left (core-0192). The card stays.
                answerNote = failed.flatMap(claimDetail) ?? ClaimStrings.codeMismatch
                return
            }
            if code == "claim_needs_admin" {
                // Only an admin (signed in) can say yes to this one: the
                // house's words, and the card stays for an admin or a no.
                answerNote = failed.flatMap(claimDetail) ?? ClaimStrings.adminOnly
                return
            }
            if failed?.failure?.status == 409 {
                let detail = failed.flatMap(claimDetail) ?? ""
                answerNote = detail.contains("changed since it asked")
                    ? ClaimStrings.changedSinceAsked
                    // The fifth wrong code closed it: said as the house said it.
                    : detail.contains("wrong code") ? detail : ClaimStrings.alreadyAnswered
            } else {
                answerNote = failed.flatMap(claimDetail) ?? failed.map { failureText("claim", $0) } ?? ClaimStrings.noAnswer
            }
            gone.insert(row.id)
        }
        await refreshApprovals()
    }

    public func dismissAnswerNote() { answerNote = nil }

    /// The device holding this phone's key may refuse a replacement ask.
    /// The card stays until the house has the no: a failure keeps it and
    /// says so plainly; a 409 (already answered or closed) takes it away.
    /// Sent only to the house that asked.
    public func refuseReplace(_ requestID: String) async {
        guard let shell, let at = replaceServer, replaceAsks.contains(requestID), refusing == nil else { return }
        refusing = requestID
        defer { refusing = nil }
        answerNote = nil
        let body = Data(#"{"answer":"no"}"#.utf8)
        do {
            _ = try await shell.container.client.raw(
                method: "POST", path: "/api/claim-requests/\(DeviceRegistry.pathEscaped(requestID))/answer",
                body: body, onlyTo: at
            )
            replaceIDs.removeAll { $0 == requestID }
        } catch {
            if (error as? DomovoiError)?.failure?.status == 409 {
                replaceIDs.removeAll { $0 == requestID }
                answerNote = ClaimStrings.alreadyAnswered
            } else {
                answerNote = ClaimStrings.noNotSent
            }
        }
    }

    public func dismissReplace(_ requestID: String) {
        replaceIDs.removeAll { $0 == requestID }
    }

    func ownerMoved() {
        clearFinishedAsk()
        keyAskRefusal = nil
        resumePollingIfHome()
        approvals = []
        gone = []
        answerNote = nil
        cardOffer = nil
        cardDuplicate = nil
        cardMessage = nil
        roster = nil
        peopleServer = nil
        peopleFailed = false
        peopleGeneration += 1
        Task { @MainActor [weak self] in
            await self?.refreshApprovals()
            await self?.refreshWaiting()
            // The names are read again here, not only by the card's `.task`:
            // the card is usually already on screen when the owner moves
            // ("This is not me", a registration answer at start), so its
            // task has run and won't again, and the card that came back had
            // nobody to pick (devcore check 2026-11-30).
            await self?.loadPeople()
        }
    }

    // MARK: - the house's word

    /// A frame from the state socket: ids only, at the top level.
    public func eventArrived(_ frame: StateEvent) {
        guard ClaimEvents.all.contains(frame.type), let shell else { return }
        if !frame.server.isEmpty,
           ServerCredentials.normalize(frame.server) != ServerCredentials.normalize(shell.container.store.serverURL) {
            return
        }
        guard let object = ClaimEvents.object(frame.frame) else { return }
        switch frame.type {
        case ClaimEvents.request:
            // An admin sees every ask; a person's phone its person's.
            if adminLive || (ClaimEvents.int(object["person_id"]).map { $0 == approverPerson?.id } ?? false) {
                Task { @MainActor [weak self] in await self?.refreshApprovals() }
            }
            // How many wait for an admin, on every ask, answer, cancel and
            // run-out (1.5.1).
            Task { @MainActor [weak self] in await self?.refreshWaiting() }
        case ClaimEvents.answered:
            guard let device = object["device_id"] as? String, device == deviceID,
                  let request = object["request_id"] as? String else { return }
            replaceIDs.removeAll { $0 == request }
            if ask?.id == request { Task { @MainActor [weak self] in await self?.poll() } }
        case ClaimEvents.replaceRequested:
            guard let device = object["device_id"] as? String, device == deviceID,
                  let request = object["request_id"] as? String, ask?.id != request,
                  !replaceAsks.contains(request) else { return }
            let here = ServerCredentials.normalize(shell.container.store.serverURL)
            if replaceServer != here {
                replaceIDs = []
                replaceServer = here
            }
            replaceIDs.append(request)
        default:
            break
        }
    }

    // MARK: - someone waits for an admin (1.5.1)

    /// What `GET /api/claim-requests/waiting` last said at the active house.
    public private(set) var waiting: ClaimWaiting?
    /// Bumped by "Dismiss", so a view drawing the line follows.
    public private(set) var waitingRevision = 0
    @ObservationIgnored private var waitingAsked = 0
    @ObservationIgnored private var waitingTask: Task<Void, Never>?

    /// Where the notified and dismissed `latest_at`s and the admin-phone
    /// mark rest (``ShellModel/claimWaitingPlace``), read at each use.
    var waitingBook: ClaimWaitingBook { ClaimWaitingBook(place: shell?.claimWaitingPlace ?? SavedStateBox()) }

    /// Read how many wait for an admin's yes (a count and a time only), then
    /// notify an admin phone once for a newer ask, withdraw the notification
    /// when nobody waits, and read again in a minute while someone does.
    /// Sends this phone's id, so its own asks never count.
    public func refreshWaiting() async {
        guard let shell, let deviceID, shell.isPaired, !server.isEmpty else {
            waiting = nil
            stopWaitingRereads()
            return
        }
        waitingAsked += 1
        let mine = waitingAsked
        let at = server
        let answer: ClaimWaiting?
        do throws(DomovoiError) {
            let data = try await shell.container.client.raw(
                method: "GET", path: "/api/claim-requests/waiting",
                headers: claimHeaders(deviceID: deviceID, claimKey: nil), onlyTo: at
            )
            answer = ClaimWaiting.decode(data, server: at)
        } catch {
            // An older house (404) or a refusal: nothing to say. A house out
            // of reach keeps what was last read.
            guard error.failure != nil else { return }
            answer = nil
        }
        guard mine == waitingAsked, server == at else { return }
        waiting = answer
        if let answer { await noteWaiting(answer) }
        scheduleWaitingReread()
    }

    /// Whether this phone is an admin phone for the active house
    /// (``ClaimWaitingRules/isAdminPhone(state:server:signedInHereBefore:sharedScreen:roomMode:)``).
    public var isAdminPhone: Bool {
        guard let shell else { return false }
        let at = server
        return ClaimWaitingRules.isAdminPhone(
            state: shell.admin.state, server: at, signedInHereBefore: waitingBook.isAdminPhone(server: at),
            sharedScreen: shell.visibility.sharedScreen, roomMode: shell.container.lock.roomModeActive
        )
    }

    /// The notification: posted once per newer `latest_at` (kept per
    /// server across launches), on an admin phone only, and taken back when
    /// nobody waits any more.
    private func noteWaiting(_ now: ClaimWaiting) async {
        guard let shell, let centre = shell.claimNotifications else { return }
        let key = AppContainer.serverKey(now.server) ?? now.server
        let id = ClaimWaitingNotice.identifier(serverKey: key)
        if now.count == 0 {
            await centre.removeDelivered([id])
            await centre.removePending([id])
            return
        }
        let book = waitingBook
        guard ClaimWaitingRules.shouldNotify(
            count: now.count, latestAt: now.latestAt, lastNotified: book.lastNotified(server: now.server),
            adminPhone: isAdminPhone
        ) else { return }
        guard await centre.authorizationState().canPost else { return }
        // Asked again after the await: a second read may have notified, or
        // the house switched, meanwhile.
        guard let latest = now.latestAt, waiting == now, server == now.server,
              ClaimWaitingRules.shouldNotify(
                  count: now.count, latestAt: latest, lastNotified: book.lastNotified(server: now.server),
                  adminPhone: isAdminPhone
              ) else { return }
        book.setNotified(latest, server: now.server)
        await centre.add(ClaimWaitingNotice.request(serverKey: key))
    }

    private func scheduleWaitingReread() {
        stopWaitingRereads()
        guard (waiting?.count ?? 0) > 0 else { return }
        waitingTask = Task { @MainActor [weak self] in
            guard let interval = self?.waitingRereadInterval, let sleep = self?.sleep else { return }
            await sleep(interval)
            guard !Task.isCancelled else { return }
            await self?.refreshWaiting()
        }
    }

    private func stopWaitingRereads() {
        waitingTask?.cancel()
        waitingTask = nil
    }

    /// The in-app line, when it shows: someone waits, no admin is signed in
    /// here now, and "Dismiss" was not said to this `latest_at`.
    public var waitingHint: ClaimWaiting? {
        guard let shell, let waiting, waiting.server == server else { return nil }
        _ = waitingRevision
        let shows = ClaimWaitingRules.hintShows(
            count: waiting.count, latestAt: waiting.latestAt, dismissed: waitingBook.dismissed(server: waiting.server),
            adminLive: adminLive, sharedScreen: shell.visibility.sharedScreen,
            roomMode: shell.container.lock.roomModeActive
        )
        return shows ? waiting : nil
    }

    /// "Dismiss": hidden until `latest_at` changes (kept on this phone).
    public func dismissWaiting() {
        guard let waiting else { return }
        waitingBook.dismiss(waiting.latestAt ?? "", server: waiting.server)
        waitingRevision += 1
    }

    /// "sign in" (the line's, the notification's tap, and whose-phone's):
    /// today's grant opens with Face ID when this phone keeps one; otherwise
    /// (or when that didn't work) Settings → Admin on this phone, for the
    /// password. Once signed in, the approvals show above every screen.
    public func signInAsAdmin() async {
        guard let shell, offersAdminSignIn else { return }
        if case .kept = shell.admin.state {
            await shell.admin.resume()
            if adminLive {
                await adminChanged()
                return
            }
        }
        if !adminLive { shell.openSettingsTab("admin-on-phone") }
    }

    /// Admin on this phone started or ended: the cards and the count are
    /// read again (the admin's list, or the line).
    func adminChanged() async {
        // A refused action waiting on this sign-in goes first, once, and
        // only at the house it was refused at.
        if adminLive, let pending = adminRetry {
            adminRetry = nil
            if pending.due(server: server, nowMs: nowMs) { await pending.run() }
        }
        await refreshApprovals()
        await refreshWaiting()
    }

    /// "Sign in as admin" for an action the house refused for want of an
    /// admin (1.5.1, core-0204), then the action again, like the dashboard's
    /// prompt. Signed in already: at once. Today's grant kept: Face ID, then
    /// at once. Otherwise Settings → Admin on this phone for the password,
    /// and `retry` runs once that sign-in lands at this same house (within
    /// ten minutes). Nothing on a phone that can't sign in as admin.
    public func signInThenRetry(_ retry: @escaping @MainActor () async -> Void) async {
        guard let shell, offersAdminSignIn else { return }
        if !adminLive, case .kept = shell.admin.state { _ = await shell.admin.resume() }
        if adminLive {
            adminRetry = nil
            await retry()
            return
        }
        adminRetry = AdminRetry(server: server, askedAtMs: nowMs, run: retry)
        shell.openSettingsTab("admin-on-phone")
    }

    /// Whether an action waits on the admin sign-in (for a test).
    var adminRetryPending: Bool { adminRetry != nil }

    // MARK: - the device key that needs a yes

    /// What the last registration said, unless dismissed or this phone's own
    /// device-key ask is out.
    public var keyPending: DeviceKeyPending? {
        guard let shell, !keyNoticeDismissed, ask?.kind != .deviceKey else { return nil }
        _ = shell.deviceKeyTick
        return shell.container.deviceKeys.keyPending(at: shell.container.store.serverURL)
    }

    /// Whether a device-key ask can be offered now (the registration said
    /// `device_key_pending`, `device_key_ok: false` included, and none is
    /// out), whatever the notice's dismissal: Settings offers it beside "This
    /// phone needs an admin to reconnect it".
    public var keyRequestOffered: Bool {
        guard let shell, ask?.kind != .deviceKey else { return false }
        _ = shell.deviceKeyTick
        return shell.container.deviceKeys.keyPending(at: shell.container.store.serverURL) != nil
    }

    /// What the house said to the last device-key ask it refused, for the
    /// place that asked (Settings' "Ask to confirm this phone").
    public private(set) var keyAskRefusal: String?

    public func askForKey() async -> ClaimAskResult {
        let pending = shell.flatMap { $0.container.deviceKeys.keyPending(at: $0.container.store.serverURL) }
        let out = await submit(.deviceKey, personID: pending?.personID, personName: pending?.personName ?? "")
        switch out {
        case .refused(let said):
            // The house's own sentence (a 429, a 409 claim_request_pending,
            // a block), said where the notice was, and in Settings.
            keyNoticeDismissed = true
            answerNote = said
            keyAskRefusal = said
        case .personExists(let dup):
            answerNote = dup.detail
            keyAskRefusal = dup.detail
        case .asked:
            keyAskRefusal = nil
        }
        return out
    }

    // MARK: - "Who's using this phone?"

    /// Whether Home draws the card: its rule, or an ask from it still on screen.
    public var whoIsUsingVisible: Bool {
        guard let shell else { return false }
        _ = shell.ownerRevision
        _ = snoozeRevision
        let at = shell.container.store.serverURL
        let shows = whoIsUsingShows(
            paired: shell.isPaired,
            hasOwner: shell.owners.deviceOwner(for: at) != nil,
            sharedScreen: shell.visibility.sharedScreen,
            roomMode: shell.container.lock.roomModeActive,
            snoozed: snoozes.snoozed(server: at, nowMs: nowMs),
            hasDeviceID: shell.deviceID != nil
        )
        return shows || (ask.map { $0.kind != .deviceKey } ?? false)
    }

    private var nowMs: Int64 { Int64(now().timeIntervalSince1970 * 1000) }

    /// "Not now": hidden 7 days, on this phone.
    public func notNow() {
        guard let shell else { return }
        snoozes.snooze(server: shell.container.store.serverURL, nowMs: nowMs)
        snoozeRevision += 1
    }

    /// The card asks again (the phone stopped being someone's, or People's
    /// "who's using this?").
    public func reopen(server: String? = nil) {
        guard let shell else { return }
        snoozes.reopen(server: server ?? shell.container.store.serverURL)
        snoozeRevision += 1
    }

    /// The household, for the card's buttons.
    /// Keyed to the house it was read from, and checked against the active
    /// one after the await: a roster that lands after a switch is dropped.
    ///
    /// **A read that failed is not an answer.** It used to be turned into an
    /// empty household and recorded against the server, and the
    /// `people == nil` guard then refused every later read: one failed before
    /// the token existed (a fresh install's first minute) left the card with
    /// no names until the app was restarted. Now a failure leaves the roster
    /// unread (``people`` stays nil), says so (``peopleFailed``, which the
    /// card turns into "try again"), and is read again when the token or the
    /// house changes (``houseInputsMayHaveChanged()``), when the socket comes
    /// up, and when the person asks (``retryPeople()``). A household that
    /// really is empty still reads as an empty list.
    public func loadPeople() async {
        guard let shell, people == nil, peopleLoadingGeneration != peopleGeneration else { return }
        let at = ServerCredentials.normalize(shell.container.store.serverURL)
        let generation = peopleGeneration
        peopleLoadingGeneration = generation
        peopleAttemptKey = peopleKey(shell)
        let read: [Person]?
        do throws(DomovoiError) {
            let data = try await shell.container.client.raw(method: "GET", path: PeoplePath.roster, onlyTo: at)
            read = try? DomovoiClient.decode(data, as: [Person].self)
        } catch {
            read = nil
        }
        // Something moved while it was on its way (the token, the house): the
        // answer is about what was, and whoever moved it has asked again.
        guard generation == peopleGeneration else { return }
        peopleLoadingGeneration = nil
        guard ServerCredentials.normalize(shell.container.store.serverURL) == at else { return }
        guard let read else {
            peopleFailed = true
            return
        }
        peopleFailed = false
        roster = read
        peopleServer = at
    }

    /// The roster could not be read the last time it was tried: the card says
    /// "try again" instead of drawing a household of nobody.
    public private(set) var peopleFailed = false
    private var peopleGeneration = 0
    private var peopleLoadingGeneration: Int?
    /// The house and the pairing the last read was tried under, so a change of
    /// either (and nothing else) reads again.
    private var peopleAttemptKey: String?

    private func peopleKey(_ shell: ShellModel) -> String {
        ServerCredentials.normalize(shell.container.store.serverURL) + (shell.isPaired ? "|paired" : "|open")
    }

    /// "Try again" on the card.
    public func retryPeople() {
        peopleFailed = false
        peopleGeneration += 1
        Task { @MainActor [weak self] in await self?.loadPeople() }
    }

    /// The token arrived, went, or was replaced, or the house changed: what
    /// was read (or failed) under the old one is not about this one. Cheap to
    /// call on every refresh: it acts only when the house or the pairing is
    /// not what the last read was tried under.
    public func houseInputsMayHaveChanged(force: Bool = false) {
        // Only once the card has asked at all: before that there is nothing
        // read (or failed) to redo, and the card's own `.task` reads when it
        // first appears.
        guard let shell, peopleAttemptKey != nil else { return }
        let key = peopleKey(shell)
        guard force || key != peopleAttemptKey else { return }
        peopleAttemptKey = key
        roster = nil
        peopleServer = nil
        peopleFailed = false
        peopleGeneration += 1
        Task { @MainActor [weak self] in await self?.loadPeople() }
    }

    /// The live link came up: a read that failed is tried once more.
    public func socketCameUp() {
        guard peopleFailed else { return }
        retryPeople()
    }

    /// A name pressed: "This is me" for them; a person another device holds
    /// comes back as the offer.
    public func pick(_ person: Person) async {
        // Only a person of the ACTIVE house's roster: never house A's id
        // claimed at house B.
        guard let shell, !cardBusy, people?.contains(where: { $0.id == person.id }) == true else { return }
        cardBusy = true
        cardDuplicate = nil
        cardOffer = nil
        cardMessage = nil
        defer { cardBusy = false }
        let out = await claimHere(shell, personID: person.id)
        if out.ok {
            shell.showToast(out.message)
        } else if let offer = out.offer(for: person) {
            cardOffer = offer
        } else {
            // 1.5.1: a refusal an admin could get past offers the admin
            // sign-in in place (the offer, with no ask), and the key's own
            // troubles are said in their own words.
            switch refusalHelp(out) {
            case .signInAsAdmin?:
                cardOffer = ClaimOffer(personID: person.id, personName: person.name, detail: out.message,
                                       approvalAvailable: false)
            case .keyUnreadable?: cardMessage = ClaimHelpStrings.keyUnreadable
            case .keyLost?: cardMessage = ClaimHelpStrings.keyLost
            case .updateApp?:
                // The words, and the admin sign-in where this phone has it.
                if offersAdminSignIn {
                    cardOffer = ClaimOffer(personID: person.id, personName: person.name,
                                           detail: ClaimHelpStrings.updateApp, approvalAvailable: false)
                } else {
                    cardMessage = ClaimHelpStrings.updateApp
                }
            case nil: cardMessage = out.message
            }
        }
    }

    /// "Someone new? Welcome!": the ask (`new_person`). With "New people can
    /// add themselves" on, the house adds them at once and the answer is the
    /// claim; otherwise an admin says yes.
    public func addNew(_ name: String) async -> Bool {
        let typed = name.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !typed.isEmpty, !cardBusy else { return false }
        cardBusy = true
        cardDuplicate = nil
        cardMessage = nil
        defer { cardBusy = false }
        switch await submit(.newPerson, name: typed) {
        case .asked: return true
        case .personExists(let dup):
            cardDuplicate = dup
            return false
        case .refused(let text):
            cardMessage = text
            return false
        }
    }

    /// "Ask <Name>'s devices", from the offer.
    public func askDevices(_ offer: ClaimOffer) async -> String? {
        switch await submit(.claim, personID: offer.personID, personName: offer.personName) {
        case .asked:
            cardOffer = nil
            return nil
        case .refused(let text): return text
        case .personExists(let dup): return dup.detail
        }
    }

    /// Whether this phone can offer the admin sign-in: it has one (1.5.0)
    /// except on a shared screen or as a room.
    public var offersAdminSignIn: Bool {
        guard let shell else { return false }
        return !shell.visibility.sharedScreen && !shell.container.lock.roomModeActive
    }

    /// "Sign in as admin": with admin live (or kept today, after Face ID) the
    /// claim goes as the admin, the house's bypass; otherwise Settings → Admin
    /// on this phone opens to sign in. Answers what to say, or nil.
    ///
    /// 1.5.1: signed out, the claim is done again once the sign-in in
    /// Settings lands (``signInThenRetry(_:)``); its answer is then said as a
    /// toast, and this answers nil.
    public func claimAsAdmin(_ offer: ClaimOffer) async -> ClaimOutcome? {
        let box = LandedBox()
        await claimAsAdmin(personID: offer.personID) { [weak self] out in
            // After the sign-in, nobody is waiting for the answer: a refusal
            // is said as a toast (a yes already was).
            if box.returned {
                if !out.ok { self?.shell?.showToast(out.message) }
            } else {
                box.out = out
            }
        }
        box.returned = true
        return box.out
    }

    /// The answer of a claim that may land now or after a sign-in.
    @MainActor private final class LandedBox {
        var out: ClaimOutcome?
        var returned = false
    }

    /// The claim (`personID`, or nil for nobody) as the admin
    /// (``signInThenRetry(_:)``): `landed` gets the house's answer, at once
    /// or after the sign-in. A yes is said as a toast here; a refusal is the
    /// caller's to show.
    public func claimAsAdmin(
        personID: Int?, phoneChats: PhoneChatsChoice = .keep,
        landed: @escaping @MainActor (ClaimOutcome) -> Void
    ) async {
        guard shell != nil else { return }
        await signInThenRetry { [weak self] in
            guard let self, let shell = self.shell else { return }
            let signed: (headers: [String: String], server: String)
            do {
                // The block's server too: the session's house, proved by act().
                signed = try await shell.container.admin.act { headers, server in (headers, server) }
            } catch {
                landed(ClaimOutcome(ok: false, message: ClaimHelpStrings.adminNotSignedIn))
                return
            }
            // The admin's Bearer goes only to the house it belongs to:
            // claimHere refuses when the active house moved meanwhile
            // (R7F-IOS-ID-2).
            let out = await claimHere(
                shell, personID: personID, phoneChats: phoneChats, admin: signed.headers, onlyAt: signed.server
            )
            if out.ok {
                self.cardOffer = nil
                shell.showToast(out.message)
            }
            landed(out)
        }
    }

    /// "This is a shared screen": an admin's (`PATCH
    /// /api/devices/{id}/shared-screen`); without admin, the sign-in.
    public func markShared() async {
        guard let shell, let deviceID, !cardBusy else { return }
        cardBusy = true
        cardMessage = nil
        defer { cardBusy = false }
        let at = ServerCredentials.normalize(shell.container.store.serverURL)
        let client = shell.container.client
        let path = "/api/devices/\(DeviceRegistry.pathEscaped(deviceID))/shared-screen"
        let body = Data(#"{"shared_screen":true}"#.utf8)
        let data: Data
        do {
            data = try await shell.container.admin.act { headers, server in
                try await client.raw(method: "PATCH", path: path, body: body, headers: headers, onlyTo: server)
            }
        } catch is AdminSession.NotSignedIn {
            cardMessage = ClaimStrings.sharedNeedsAdmin
            shell.openSettingsTab("admin-on-phone")
            return
        } catch {
            cardMessage = (error as? DomovoiError).flatMap(claimDetail) ?? ClaimStrings.sharedNeedsAdmin
            return
        }
        rememberDeviceAnswer(shell.owners, server: at, data: data)
        if let row = try? DomovoiClient.decode(data, as: DeviceRegistry.DeviceRow.self) {
            shell.sharedScreenAnswered(DeviceRegistry.sharedScreenAnswer(row), for: at)
        }
        shell.ownersChanged()
    }

    public func dismissOffer() { cardOffer = nil }

    /// What a refused claim from this phone offers (``claimRefusalHelp``),
    /// read against this phone's key at the active house now.
    public func refusalHelp(_ out: ClaimOutcome) -> ClaimRefusalHelp? {
        guard let shell, !out.ok else { return nil }
        let at = shell.container.store.serverURL
        let keys = shell.container.deviceKeys
        return claimRefusalHelp(
            refusal: out.refusal, code: out.code, updateApp: out.updateApp,
            keyHolding: ServerCredentials.isBlank(at) ? .none : keys.keyHolding(at: at),
            keyLost: !ServerCredentials.isBlank(at) && keys.keyLost(at: at),
            adminOffered: offersAdminSignIn
        )
    }

    // MARK: - People → the person → Devices

    /// The person's phones and browsers, or nil when this phone may not see
    /// them (not theirs, not an admin: a 403 shows nothing).
    public func devices(of personID: Int) async -> [PersonDeviceRow]? {
        guard let shell else { return nil }
        do throws(DomovoiError) {
            let data = try await shell.container.client.raw(
                method: "GET", path: "/api/people/\(personID)/devices", onlyTo: shell.container.store.serverURL
            )
            return try? DomovoiClient.decode(data, as: [PersonDeviceRow].self)
        } catch {
            return nil
        }
    }
}

public extension ClaimOutcome {
    /// The offer this refusal makes for `person`: another device has them.
    func offer(for person: Person) -> ClaimOffer? {
        guard refusal == .takenByAnother else { return nil }
        return ClaimOffer(personID: person.id, personName: person.name, detail: message,
                          approvalAvailable: approvalAvailable)
    }
}
