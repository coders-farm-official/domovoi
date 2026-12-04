import Foundation
import Observation

/// People → a person: "this phone" and "listening history" (2026-11-12),
/// the dashboard's PersonThisBrowser and PersonListening with "phone" for
/// "browser". The iOS half of `android/.../ui/screens/people/ThisPhone.kt`
/// (a1e611b6); words and rules are ``ListeningStrings``,
/// ``thisPhoneBlock(personID:name:owner:shared:keyHeld:deviceCount:)`` and
/// ``clearCheck(personID:name:owner:shared:keyHeld:nowMs:)``.

/// What a "this is me" / "not me" press came to. `refusal` is set when the
/// server said no; `message` is what to show either way — the SERVER's
/// answer, never what was asked for. `ClaimOutcome` (`ThisPhone.kt`).
public struct ClaimOutcome: Equatable, Sendable {
    public let ok: Bool
    public let message: String
    public let refusal: ClaimRefusal?
    /// `claimed_elsewhere`'s `approval.available` (claim approval, 1.5.0):
    /// one of the person's own devices can say yes to this phone.
    public let approvalAvailable: Bool
    /// The refusal's `code`, as the house sent it (nil from an older house,
    /// or for a refusal that has none).
    public let code: String?
    /// `device_key_missing`'s `update_app` (1.5.1): the house says an app
    /// too old to send its key is the likely cause.
    public let updateApp: Bool

    public init(
        ok: Bool, message: String, refusal: ClaimRefusal? = nil, approvalAvailable: Bool = false,
        code: String? = nil, updateApp: Bool = false
    ) {
        self.ok = ok
        self.message = message
        self.refusal = refusal
        self.approvalAvailable = approvalAvailable
        self.code = code
        self.updateApp = updateApp
    }
}

/// "This is me" (`personID`) or "not me" (nil) for this phone on the
/// active server, as ``ShellModel`` knows it. `claimHere` (`ThisPhone.kt`),
/// which the People page and Settings' "This phone belongs to" both call.
///
/// The server is read BEFORE the await and everything is keyed by it
/// (``claimThisPhone(client:book:server:deviceID:personID:)``). A refusal —
/// a 403 or a 409 above all — comes back as the server's own sentence, never
/// swallowed.
@MainActor
///
/// `phoneChats`: what the person answered about the phone's own chats at the
/// warning (``ShellModel/asksAboutPhoneChats(to:)``). ``PhoneChatsChoice/delete``
/// removes them for good once the house has taken the change; anything else
/// keeps them. Nothing deletes them unasked.
public func claimHere(
    _ shell: ShellModel, personID: Int?, phoneChats: PhoneChatsChoice = .keep, admin: [String: String] = [:],
    onlyAt: String? = nil
) async -> ClaimOutcome {
    let server = ServerCredentials.normalize(shell.container.store.serverURL)
    guard let deviceID = shell.deviceID, !server.isEmpty else {
        return ClaimOutcome(ok: false, message: failureText("claim", .noServer))
    }
    // An admin's headers go only to the house they were made for.
    if let onlyAt, ServerCredentials.normalize(onlyAt) != server {
        return ClaimOutcome(ok: false, message: ClaimStrings.houseChangedTryAgain)
    }
    let had = shell.owners.deviceOwner(for: server)
    // The phone stops being someone's (core-0133): the blocking screen goes
    // up before the PUT, so nothing can be opened while it is out, and the
    // full refresh runs behind it once the house has answered. The caller
    // has already shown ``ShellModel/ownerChangeWarning(to:)``.
    let blocking = shell.beginOwnerChange(to: personID)
    let inFlight = shell.claimStarted(server: server, personID: personID)
    defer { shell.claimLanded(inFlight) }
    do throws(DomovoiError) {
        let answer = try await claimThisPhoneAnswer(
            client: shell.container.client, book: shell.owners, server: server,
            deviceID: deviceID, personID: personID, admin: admin
        )
        let owner = answer.owner
        // Every person-scoped cache goes here, in this turn (``PersonScope``).
        shell.ownersChanged()
        // A claim landed: an earlier ask's result ("… said no.") is over.
        shell.claims.clearFinishedAsk()
        // The person said to delete the phone's own chats: only now that the
        // house has taken the change, behind the blocking screen, before the
        // screens are rebuilt. (Cancel never got this far: it called the
        // whole change off before the PUT.)
        if phoneChats == .delete { shell.deletePhoneChats() }
        if blocking {
            await shell.finishOwnerChange(changed: true)
        } else if answer.refreshFull {
            // The house took the phone away from a person this phone didn't
            // know it had (`"refresh": "full"`): its one full refresh, here,
            // and no second one after.
            await shell.ownerChangedByTheHouse(previous: .some(had), registerAgain: true)
        } else if answer.adminEnded {
            // `"admin_ended": true` without a change of person to clear.
            await shell.container.admin.ownerChanged()
            shell.personIdentityMayHaveMoved()
        }
        // "This is me": the moment to offer chat from away (core-0092).
        if owner != nil {
            let away = shell.away
            Task { await away.offer(after: .profileClaimed) }
        }
        return ClaimOutcome(
            ok: true,
            message: owner.map { ShellStrings.thisPhoneIsNow($0.name) } ?? ShellStrings.thisPhoneIsNobodysNow
        )
    } catch {
        shell.ownersChanged()
        // Refused: whose the phone is did not move, and nothing is cleared.
        if blocking { await shell.finishOwnerChange(changed: false) }
        let detail = claimDetail(error)
        let code = claimCode(error)
        return ClaimOutcome(
            ok: false,
            message: detail ?? failureText("claim", error),
            refusal: error.failure.map { claimRefusal(status: $0.status, detail: detail, code: code) },
            approvalAvailable: claimApprovalAvailable(error),
            code: code,
            updateApp: claimUpdateApp(error)
        )
    }
}

/// The two sections a person's profile draws: "this phone" and "listening
/// history". One per detail, pointed at whoever is open (``show(_:)``), like
/// ``PersonDetailModel``, and keyed the same way: every answer is checked
/// against the person AND the server it was asked for before it is shown.
@MainActor
@Observable
public final class PeopleThisPhoneModel {

    private let shell: ShellModel

    /// `GET /api/music/listens/summary`, keyed to the server.
    public let summary: ApiRead<ListensSummary>

    /// Who the sections are about. Nil before ``show(_:)``.
    public private(set) var personID: Int?

    /// A claim on its way (both buttons are disabled). **Not** reset when
    /// another person is shown: the claim is this phone's, whoever's page
    /// is open, and a second one must wait for it.
    public private(set) var busy = false

    /// The last refused claim: the server's sentence, and what it offers.
    public private(set) var refused: ClaimOutcome?

    /// The press that was refused: a claim ("this is me", "it's theirs
    /// instead") or "not me", and the chats answer given at its warning,
    /// for doing it again (as the admin, or "Try again").
    private var refusedPress: (claim: Bool, phoneChats: PhoneChatsChoice)?

    /// What a press of "clear" came to; nil while nothing is asked.
    public private(set) var ask: ClearAsk?

    /// The answer to "clear", with the server and the person it was worked
    /// out for: a DELETE goes only to that server, for that person.
    public struct ClearAsk: Equatable, Sendable {
        public let check: ClearCheck
        public let server: String
        public let personID: Int
        /// The clear goes as the admin signed in on this phone (1.5.1): the
        /// not-here answer's "Sign in as admin", then this confirm.
        public var asAdmin: Bool = false
    }

    /// A refused DELETE: the server's sentence.
    public private(set) var clearRefused: String?

    public private(set) var clearing = false

    private var generation = 0

    public init(shell: ShellModel) {
        self.shell = shell
        let client = shell.container.client
        self.summary = ApiRead(in: shell.container) {
            try await client.get(ListensSummary.path, as: ListensSummary.self)
        }
        // Whose phone this is moved ("this is me", "not me", an admin from
        // the dashboard): a refusal and a "clear" answer were worked out for
        // the previous owner, and go at once (``PersonScope``).
        shell.container.personScope.observe(self, on: .person) { model in model.ownerMoved() }
    }

    /// The answers worked out for the previous owner, dropped.
    func ownerMoved() {
        // A claim or a clear still on its way was asked by the previous
        // owner: its answer is dropped when it lands, as for another person.
        generation += 1
        refused = nil
        ask = nil
        clearRefused = nil
    }

    /// Point the sections at `person`. Re-showing the same person keeps what
    /// is there; another person starts clean.
    public func show(_ person: Person) {
        if personID != person.id {
            generation += 1
            personID = person.id
            refused = nil
            ask = nil
            clearRefused = nil
        }
        if summary.data == nil, summary.error == nil { summary.refresh() } else { summary.serverChanged() }
    }

    public func stop() { summary.stop() }

    // MARK: - what is drawn

    private var server: String { ServerCredentials.normalize(shell.container.store.serverURL) }

    /// Whose this phone is here, as the server last said. Reads
    /// ``ShellModel/ownerRevision`` so a view drawing it follows a claim.
    public var owner: DeviceOwner? {
        _ = shell.ownerRevision
        return shell.owners.deviceOwner(for: server)
    }

    public var shared: Bool {
        _ = shell.ownerRevision
        return shell.owners.sharedScreen(for: server) == true
    }

    public var keyHeld: Bool {
        _ = shell.ownerRevision
        return shell.owners.holdsClaimKey(for: server)
    }

    /// The warning to confirm before a press of the block's button
    /// (core-0133), or nil when it needs none:
    /// ``ShellModel/ownerChangeWarning(to:)`` for `person` ("this is me",
    /// "it's theirs instead") or nobody ("not me").
    /// Whether the warning for `person` goes on to ask about the phone's own
    /// chats (``ShellModel/asksAboutPhoneChats(to:)``).
    public func asksAboutPhoneChats(_ person: Person, claim: Bool) -> Bool {
        shell.asksAboutPhoneChats(to: claim ? person.id : nil)
    }

    public func ownerChangeWarning(_ person: Person, claim: Bool) -> String? {
        shell.ownerChangeWarning(to: claim ? person.id : nil)
    }

    /// The house said this phone's device key isn't its row's (core-0131):
    /// said under the block, in its own words, pointing to an admin.
    public var needsAdminToReconnect: Bool { shell.needsAdminToReconnect }

    /// Unpaired, a claim would only be refused: no button (no misleading
    /// controls), as on Android.
    public var paired: Bool { shell.container.client.deviceToken != nil }

    public func block(for person: Person) -> ThisPhoneBlock {
        thisPhoneBlock(
            personID: person.id, name: person.name, owner: owner, shared: shared,
            keyHeld: keyHeld, deviceCount: person.deviceCount
        )
    }

    /// The listening-history line.
    public func line(for person: Person) -> String {
        if let data = summary.data { return ListeningStrings.line(data, personID: person.id, name: person.name) }
        if let why = summary.error { return ListeningStrings.couldNotRead(why) }
        return ListeningStrings.reading
    }

    public func count(for person: Person) -> Int { summary.data?.count(for: person.id) ?? 0 }

    /// Whether "clear" is drawn: paired, and something is kept for them.
    public func showsClear(for person: Person) -> Bool {
        guard paired, let data = summary.data, !data.off else { return false }
        return data.count(for: person.id) > 0
    }

    /// The dashboard's People settings on the server this phone talks to.
    public var dashboardURL: URL? {
        systemSettingsDashboardURL(serverURL: shell.container.store.serverURL, section: "people")
            .flatMap(URL.init(string:))
    }

    // MARK: - "this is me" / "not me"

    /// `press` (`ThisPhone.kt`): the claim, the server's answer as a toast,
    /// or its refusal under the block. A person who has gone, or who another
    /// phone has, refreshes the roster.
    public func press(
        _ person: Person, claim: Bool, phoneChats: PhoneChatsChoice = .keep,
        onPeopleChanged: @escaping @MainActor () -> Void = {}
    ) {
        guard !busy else { return }
        busy = true
        refused = nil
        refusedPress = (claim, phoneChats)
        let mine = generation
        Task { @MainActor [weak self] in
            guard let self else { return }
            let out = await claimHere(self.shell, personID: claim ? person.id : nil, phoneChats: phoneChats)
            self.busy = false
            if out.ok || out.refusal == .gone || out.refusal == .takenByAnother { onPeopleChanged() }
            // Another person's page by now: the answer is still said, as a
            // toast, rather than dropped or drawn under the wrong person.
            guard self.generation == mine else { return self.shell.showToast(out.message) }
            if out.ok { self.shell.showToast(out.message) } else { self.refused = out }
        }
    }

    /// Whether the refusal under the block offers the dashboard: an admin's
    /// yes (another phone has them, or this phone can't prove whose it is).
    public var refusalOffersDashboard: Bool {
        refused?.refusal == .takenByAnother || refused?.refusal == .cantProve || refused?.refusal == .needsAdmin
    }

    /// `claim_needs_approval`: this phone's key needs a yes first, so the
    /// refusal offers "Ask <Name>'s devices" (a device-key ask), as Android.
    public var refusalOffersKeyAsk: Bool { refused?.refusal == .needsApproval }

    /// "Ask <Name>'s devices" for a phone whose key needs a yes: the
    /// device-key ask, under the person's name; its line is ``claims``'.
    public func askForKey(_ person: Person) {
        guard !busy else { return }
        busy = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            let out = await self.shell.claims.submit(.deviceKey, personID: person.id, personName: person.name)
            self.busy = false
            if case .refused(let said) = out { self.shell.showToast(said) } else { self.refused = nil }
        }
    }

    /// Claim approval (1.5.0): a person another device holds comes back as
    /// the offer: "Ask <Name>'s devices" when one of theirs can say yes, and
    /// "Sign in as admin" where this phone has it.
    public func offer(for person: Person) -> ClaimOffer? {
        refused?.offer(for: person)
    }

    /// What the refusal under the block offers in place of the house's bare
    /// sentence (1.5.1, core-0204/0205, ``claimRefusalHelp``): "Sign in as
    /// admin" for one an admin can get past, or the key's own trouble in its
    /// own words. Nil for the offer above and for the rest.
    public var refusalHelp: ClaimRefusalHelp? {
        guard let refused, refused.refusal != .takenByAnother else { return nil }
        return shell.claims.refusalHelp(refused)
    }

    /// "Sign in as admin" under a refusal: the same press again, as the
    /// admin, once signed in (Face ID for today's grant, else Settings →
    /// Admin on this phone, then it goes). Its answer replaces the refusal,
    /// or is a toast on another person's page.
    public func retryAsAdmin(_ person: Person, onPeopleChanged: @escaping @MainActor () -> Void = {}) {
        guard !busy, let press = refusedPress else { return }
        busy = true
        let mine = generation
        Task { @MainActor [weak self] in
            guard let self else { return }
            await self.shell.claims.claimAsAdmin(
                personID: press.claim ? person.id : nil, phoneChats: press.phoneChats
            ) { [weak self] out in
                guard let self else { return }
                if out.ok || out.refusal == .gone || out.refusal == .takenByAnother { onPeopleChanged() }
                if out.ok {
                    if self.generation == mine { self.refused = nil }
                    return
                }
                if self.generation == mine { self.refused = out } else { self.shell.showToast(out.message) }
            }
            self.busy = false
        }
    }

    /// "Try again" after the Keychain didn't answer: the same press again.
    public func tryAgain(_ person: Person, onPeopleChanged: @escaping @MainActor () -> Void = {}) {
        guard let last = refusedPress else { return }
        press(person, claim: last.claim, phoneChats: last.phoneChats, onPeopleChanged: onPeopleChanged)
    }

    /// Whether the lost-key route can be offered here: the house said this
    /// phone's key needs a yes (``ClaimModel/keyRequestOffered``).
    public var lostKeyAskOffered: Bool { shell.claims.keyRequestOffered }

    /// "Ask an admin" for a lost key: the device-key ask (to an admin, or
    /// the person's devices), its line Settings' and the notices'.
    public func askAnAdmin() {
        guard !busy else { return }
        busy = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            let out = await self.shell.claims.askForKey()
            self.busy = false
            switch out {
            case .asked: self.refused = nil
            case .refused(let said): self.shell.showToast(said)
            case .personExists(let dup): self.shell.showToast(dup.detail)
            }
        }
    }

    /// Claim approval's state (the ask outlives this page).
    public var claims: ClaimModel { shell.claims }

    /// Whether the offer shows "Sign in as admin".
    public var offersAdminSignIn: Bool { shell.claims.offersAdminSignIn }

    /// "Ask <Name>'s devices": the ask goes out; the waiting line is
    /// ``ShellModel/claims``' (it outlives this page).
    public func askDevices(_ offer: ClaimOffer) {
        guard !busy else { return }
        busy = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            let said = await self.shell.claims.askDevices(offer)
            self.busy = false
            if let said { self.shell.showToast(said) } else { self.refused = nil }
        }
    }

    /// "Sign in as admin": the claim as the admin, or Settings → Admin on
    /// this phone to sign in first.
    public func claimAsAdmin(_ offer: ClaimOffer, onPeopleChanged: @escaping @MainActor () -> Void = {}) {
        guard !busy else { return }
        busy = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            let out = await self.shell.claims.claimAsAdmin(offer)
            self.busy = false
            guard let out else { return }
            if out.ok {
                self.refused = nil
                onPeopleChanged()
            } else {
                self.refused = out
            }
        }
    }

    // MARK: - clearing

    /// "clear" pressed: may this phone do it?
    public func askToClear(_ person: Person, nowMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000)) {
        clearRefused = nil
        ask = ClearAsk(
            check: clearCheck(
                personID: person.id, name: person.name, owner: owner, shared: shared,
                keyHeld: keyHeld, nowMs: nowMs, adminOffered: shell.claims.offersAdminSignIn
            ),
            server: server,
            personID: person.id
        )
    }

    /// Whether admin is signed in here now: the not-here answer's offer
    /// then reads "Clear as admin" rather than "Sign in as admin".
    public var adminLive: Bool { shell.claims.adminLive }

    /// The not-here answer's "Sign in as admin" (1.5.1): once signed in, the
    /// clear is asked again as the admin, with the usual "can't be undone"
    /// confirm; nothing is deleted before that yes.
    public func signInToClear(_ person: Person) {
        guard let asked = ask, asked.personID == person.id else { return }
        ask = nil
        Task { @MainActor [weak self] in
            await self?.shell.claims.signInThenRetry { [weak self] in
                guard let self, self.personID == person.id else { return }
                self.clearRefused = nil
                self.ask = ClearAsk(check: .allowed, server: asked.server, personID: person.id, asAdmin: true)
            }
        }
    }

    public func dismissAsk() { ask = nil }

    /// The confirm dialog's "Clear": the DELETE, as this phone's person —
    /// only after ``askToClear(_:nowMs:)`` said ``ClearCheck/allowed`` for
    /// THIS person, and only to the server that answer was worked out for.
    /// A server switched since is refused: nothing is sent.
    public func confirmClear(_ person: Person) {
        guard let asked = ask, asked.check == .allowed, asked.personID == person.id,
              !clearing, let deviceID = shell.deviceID
        else { return }
        guard asked.server == server else {
            // Said, not dropped silently: the person pressed "Clear" and is
            // owed a reason nothing happened (integration fix B6).
            ask = nil
            shell.showToast(ListeningStrings.clearNotSentServerChanged)
            return
        }
        clearing = true
        let mine = generation
        let at = asked.server
        let client = shell.container.client
        let book = shell.owners
        let admin = shell.container.admin
        Task { @MainActor [weak self] in
            var said: String?
            var refusedText: String?
            if asked.asAdmin {
                // As the admin signed in here: its Bearer, to its own house.
                do {
                    let n: Int = try await admin.act { headers, server in
                        // Only to the house the ask was worked out for: the
                        // admin session's server must be that one (Android's
                        // `requireSameServer`), else nothing is sent.
                        try requireSameServer(server, at)
                        return try await clearListeningHistoryAsAdmin(
                            client: client, server: server, personID: person.id, headers: headers
                        )
                    }
                    said = ListeningStrings.cleared(person.name, n)
                } catch DomovoiError.unreachable(DomovoiClient.serverChanged) {
                    refusedText = ListeningStrings.clearNotSentServerChanged
                } catch let error as DomovoiError {
                    refusedText = claimDetail(error) ?? failureText("clear", error)
                } catch {
                    refusedText = ClaimHelpStrings.adminNotSignedIn
                }
            } else {
                do throws(DomovoiError) {
                    let n = try await clearListeningHistory(
                        client: client, book: book, server: at, deviceID: deviceID, personID: person.id
                    )
                    said = ListeningStrings.cleared(person.name, n)
                } catch {
                    // A 403 says why in its own words.
                    refusedText = claimDetail(error) ?? failureText("clear", error)
                }
            }
            guard let self else { return }
            self.clearing = false
            self.ask = nil
            if let said {
                self.shell.showToast(said)
                self.summary.refresh()
            }
            if let refusedText {
                // Another person's page by now: said as a toast, not dropped.
                if self.generation == mine { self.clearRefused = refusedText } else { self.shell.showToast(refusedText) }
            }
        }
    }

    /// The not-here dialog's "this is me": the claim, its answer as a toast.
    /// One claim at a time, with the block's buttons (``busy``).
    /// The caller has already shown the warning (and the on-phone chats
    /// question) for `person`, as for ``press(_:claim:phoneChats:onPeopleChanged:)``.
    public func thisIsMeFromClear(_ person: Person, phoneChats: PhoneChatsChoice = .keep) {
        ask = nil
        guard !busy else { return }
        busy = true
        Task { @MainActor [weak self] in
            guard let self else { return }
            let out = await claimHere(self.shell, personID: person.id, phoneChats: phoneChats)
            self.busy = false
            self.shell.showToast(out.message)
        }
    }
}
