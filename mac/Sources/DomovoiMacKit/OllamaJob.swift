import Foundation

/// Domovoi's own Ollama's launchd job (`mac/launchd/com.domovoi.mac.ollama.plist`),
/// rendered for one Ollama program: the install's `ollama` step and the
/// helper's AI engine swap (AIEngine.swift) both come here, so a swap's job
/// is the install's job with another binary.
public enum OllamaJob {
    public static func plist(share: URL, bin: URL, port: Int, layout: Layout, parallel: Int, role: String?) throws -> LaunchdPlist {
        let u = share.appendingPathComponent("launchd/\(Labels.ollama).plist")
        guard let template = try? String(contentsOf: u, encoding: .utf8) else { throw HelperError("can't read \(u.path)") }
        // The system install's Ollama never runs as root: the job must name the role account.
        if layout.mode == .system {
            guard let role, !role.isEmpty else { throw HelperError("Domovoi's Ollama needs its own account: it won't be started as root") }
        }
        let rendered = try LaunchdPlist.render(template: template, values: [
            "LABEL": Labels.ollama, "OLLAMA_BIN": bin.path, "OLLAMA_PORT": String(port),
            "OLLAMA_MODELS": layout.ollamaModels.path, "JOB_HOME": layout.jobHome.path,
            "LOG_FILE": layout.logs.appendingPathComponent("ollama.log").path,
            "OLLAMA_NUM_PARALLEL": String(min(4, max(1, parallel))),
        ], role: role)
        if layout.mode == .system, let role {
            guard rendered.userName == role, rendered.dictionary["GroupName"] as? String == role else {
                throw HelperError("the Ollama job file doesn't name \(role) as its user and group: it won't be started as root")
            }
        }
        return rendered
    }
}
