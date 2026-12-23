# App Store Connect answers: App Privacy, export compliance, age rating

Drafted 2026-11-14, updated 2026-12-18 for the 1.6.0 features (away chat, calls,
friend houses, phone backup), for version 1.0.0 (the iPhone's own version; the build
number comes from `ios/scripts/release.sh`). The counterpart of
`android/play/DATA_SAFETY.md` and `android/play/CONTENT_RATING.md`. Apple
rewords its questionnaires, so match each answer by meaning. Each answer says
what in the app makes it true.

## App Privacy (App Store Connect → App Privacy)

**Data collection: "No, we do not collect data from this app."** The label
then reads **Data Not Collected**.

Why (plan 4.3). Apple counts data as collected when it leaves the device in a
way that lets the developer or its partners get at it beyond serving the
request in real time. Nothing here does:

- **Everything the app sends goes to the household's own Domovoi server**, on
  its home network, which the household runs and Coders Farm never sees.
  That is the person's own server, not ours.
- **The microphone** is used for the talk button, for room mode (a spare
  iPhone set up as a room, listening only while the app is on screen) and for
  drop-ins (the intercom). The audio goes only to the household's own server,
  never to Coders Farm or anyone else, and is not kept by the app. So "Data
  Not Collected" still holds with room mode.
- **Phone calendars** (Settings → Phone calendars, off until the person
  turns it on; iOS asks for calendar access only then). The events of the
  calendars they tick (title, time, place, the calendar's name and colour)
  go **only to the household's own Domovoi server**, which the household
  runs and Coders Farm never sees; never to Coders Farm or any third party,
  and nothing is kept by the app beyond which calendars were ticked. Apple
  counts data as collected only when it reaches the developer or its
  partners, so **"Data Not Collected" still holds**. Do not tick
  "Contacts" or "Other user content" for this: it is the person's data
  moving to their own device. If the app ever sent calendar data to a
  service of ours, this answer would change the same day.
- **Chat** is answered only by the household's own server. This version has
  no on-device chat (owner answer Q11: Apple's model is not offered; chat
  from the phone itself is hidden) and sends nothing to an AI company.
- **Away chat over Tor.** Away from home, chat goes over Tor to the
  household's own server, end to end between the phone and that server. Tor's
  relays carry encrypted traffic and see no content. No server of ours is on
  the path, so Coders Farm never receives it. Own house only: not collected.
- **Calls** (a room rings the phone at home, and the phone calls a room from
  away). The audio goes directly between the phone and the household's own
  house. To find its own public address the phone asks a **public STUN
  server** (a server on the list the household's house gave it, and only when
  the house allows outside lookups), which sees the phone's IP address and
  nothing else: no audio, no account, no name. The STUN servers are not ours
  and not the developer's, the address is used for that one call and not
  kept by the app, and no identifier ties it to a person. This is the one
  place the phone contacts a server outside the household. It is a network
  lookup needed to connect the call (app functionality, real time), not
  collection by the developer or its partners, so **"Data Not Collected"
  still holds**. Declare it the same day if a STUN server of ours ever logs.
- **Friend houses and sharing.** Messages, lists, photos and files go from
  the household's own server to a friend house's server, only when a person
  chooses to send them and only to houses the household's admin made friends.
  That is a person sending their own content to another household they chose,
  like email; the developer is not a party and gets nothing. Not collected.
- **Phone backup** (off until turned on). The phone's photos and videos are
  copied to the household's own server, at home, and nowhere else. Not
  collected.
- **Problem reports and reply reports** go only if the person sends them, by
  their own email app, to info@codersfarm.org, after seeing the whole report.
  The app never receives or sends it itself (it opens a `mailto:` draft), and
  it meets Apple's "optional disclosure" criteria anyway: not used for
  tracking or advertising, infrequent, optional, and sent only when the
  person chooses to, with their name and address shown as theirs.
- **No analytics, advertising, tracking or crash-reporting SDK.** One
  third-party package is linked: **ONNX Runtime** (Microsoft's
  `onnxruntime-swift-package-manager`, MIT, pinned exactly), which runs room
  mode's wake-word and voice-detection models on the phone. It collects
  nothing and sends nothing; the models it runs come from the household's own
  server, checked against a list that server signed (`ios/licences/README.md`).
- `ios/Domovoi/PrivacyInfo.xcprivacy` says the same: tracking false, no
  tracking domains, no collected data types.

**Tracking: No.** No data is linked with other companies' data or shared with
data brokers; no IDFA, so no App Tracking Transparency prompt.

**Change this the same day** the app sends anything to a service of ours or a
third party (a Wikipedia lookup, an HTTPS report destination, any service of
ours): declare it conservatively (search history or user content, not linked,
app functionality), update the privacy manifest in the same batch and the
privacy policy the same day.

**Privacy policy URL:**
https://github.com/coders-farm-official/domovoi/blob/main/docs/PRIVACY_POLICY.md
(it covers the iPhone app as well as Android).

## Export compliance

**Answer: the app uses encryption. Whether it is exempt is an OWNER
DECISION PENDING** (see below). The build currently says `false` in
`ios/project.yml`, which would mean App Store Connect does not ask per build.

- If asked "Does your app use encryption?": **Yes** (HTTPS, and the crypto
  listed below).
- "Does it qualify for any of the exemptions?": **Not decided.** The
  original 1.0.0 draft said Yes, on the grounds that it used only Apple's
  built-in encryption. That no longer holds (see below).

What was checked (2026-11-14, grep of `ios/Domovoi` and `ios/Packages`):

- **Networking:** `URLSession` (HTTP, HTTPS and WebSocket). TLS is Apple's;
  the app sets no custom TLS (no `NWProtocolTLS`, no `sec_protocol_options`,
  no `SecTrust` override).
- **CryptoKit:** `SHA256` (a fingerprint of the server's identity key, a
  cache key in `ManualStore`/`AppContainer`) and `Curve25519.Signing` public-key
  **verification** of signed server answers (`Ed25519Verify.swift`). Hashing
  and signature checks are authentication, not encryption of content.
- **Security:** the Keychain (`TokenVault.swift`) holds the household token
  with `kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly`; the OS encrypts it.
- **That list is out of date for 1.6.0.** The app also carries its own
  encryption, so the "uses only Apple's encryption" answer above is **not**
  true any more:
  - **Away chat and calls** use the Noise protocol with ChaChaPoly and X25519
    in `DomovoiKit` (`AwayNoise.swift`), and the house's identity is checked
    with Ed25519.
  - **Post-quantum key exchange (ML-KEM)**, in the Tor library (the pinned
    Tor/Arti build in `Vendor/domovoi-tor`) and in the away hybrid
    handshake (`AwayHybrid.swift`).
  - **Tor (Arti)** itself: TLS, ntor and its own onion-service crypto,
    linked as a static library.
  - **libsodium** in the calls library (`Vendor/domovoi-calls`): secret-stream
    (Noise XX with a pre-shared key) for the direct call link, and libopus for
    the audio codec (not encryption).
  This is crypto that is not Apple's, used to protect communication between
  the household's own devices. It is standard, published algorithms, but it
  is not limited to authentication or Apple's own OS libraries.

### ITSAppUsesNonExemptEncryption: OWNER DECISION PENDING

`ios/project.yml` still says `ITSAppUsesNonExemptEncryption: false` and
`ios/scripts/release.sh` still says the question is answered by the app. The
owner has not decided. **Draft answer: YES** (the app uses encryption beyond
Apple's), **mass-market, ECCN 5D992, confirm with someone qualified** (a
lawyer or an export-compliance adviser) before submitting. If the answer is
yes, the key becomes `true` (or is removed), App Store Connect asks the
export questions per build, and Apple may ask for the annual self-classification
report. Open-source software published openly can fall under a different
exception; that is for the qualified person to say. Do not submit on the
old "exempt" wording above.

ONNX Runtime 1.24.2 brings no encryption of its own (it runs models; it opens
no connection). Re-check if another package is added: a LiteRT-LM build, say,
and read its notes.

## Age rating (App Store Connect → App Information → Age Rating)

Apple's questionnaire (updated 2025: ages 4+, 9+, 13+, 16+, 18+).

| Question (by meaning) | Answer | Why |
|---|---|---|
| Violence (cartoon, realistic, prolonged, graphic) | None | The app's own content is UI text. |
| Sexual content or nudity | None | Same. |
| Profanity or crude humour | None | Same. |
| Alcohol, tobacco or drugs | None | Same. |
| Mature or suggestive themes | None | |
| Horror or fear themes | None | |
| Medical or treatment information | None | The Health page is the server's own health (disks, updates), not medical. |
| Simulated gambling / gambling / contests | None / No / No | |
| Loot boxes, in-app purchases | No | Free, no purchases (the nonprofit fee waiver needs that to stay so). |
| **Unrestricted web access** | **No** | The app is not a browser. Links (the dashboard) open in Safari. |
| **User-generated content** | **No** | Nothing is published; files and chats stay on the phone or the household's own server. |
| **Messaging and chat** | **Yes** | Household members talk to each other's rooms through drop-in (the intercom) and calls, and a household can message and share photos, files and lists with friend houses it chose. All of it is user-to-user between people the household knows: no public profiles, no strangers, no search for other users, and an admin chooses which houses are friends. |
| Advertising | No | No ad SDK. |
| Parental controls / age assurance | No | |
| **AI-generated content, an assistant or chatbot** (if asked) | **Yes** | Chat answers with a language model running on the household's own server. Mitigations: the model's safety tuning, a fixed system prompt, and reporting from each reply's menu. |

**Expected rating: 13+** (plan 4.3), because of open-ended AI chat and
messaging, calls and friend-house sharing. If Apple's form gives a lower rating, accept it; don't raise it by
hand. "Made for Kids": **No**.
