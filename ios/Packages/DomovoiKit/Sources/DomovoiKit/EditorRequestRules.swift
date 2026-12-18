import Foundation

/// The content-rule list the document editor's web view installs while its
/// gate is shut (``EditorEgressGate``).
///
/// One list that blocks every load, so a request the page makes never leaves
/// the phone and the household token the page holds is not sent with it. It
/// lives here, and not in the app's view code, so the live web-view test
/// installs the very same JSON the app does.
public enum EditorRequestRules {

    /// The store identifier the list is compiled under.
    public static let identifier = "domovoi-editor-egress"

    /// `WKContentRuleListStore.compileContentRuleList`'s JSON: block everything.
    public static let blockEverything = #"[{"trigger":{"url-filter":".*"},"action":{"type":"block"}}]"#
}
