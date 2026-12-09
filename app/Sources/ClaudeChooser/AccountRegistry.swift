import AppKit
import Combine
import Foundation
import SwiftUI

/// The coding agent CLIs a terminal can run. Claude account ids are plain
/// ("default", "work"); Codex and Grok ids carry a prefix ("codex:default").
enum AgentTool: String, CaseIterable, Identifiable {
    case claude, codex, grok
    var id: String { rawValue }
    var label: String { rawValue.capitalized }

    init(accountID: String) {
        let prefix = accountID.split(separator: ":", maxSplits: 1).first.map(String.init) ?? ""
        self = accountID.contains(":") ? (AgentTool(rawValue: prefix) ?? .claude) : .claude
    }

    var symbol: String {
        switch self {
        case .claude: return "asterisk"
        case .codex: return "chevron.left.forwardslash.chevron.right"
        case .grok: return "bolt.fill"
        }
    }

    var tint: SwiftUI.Color {
        switch self {
        case .claude: return Color(red: 0.80, green: 0.42, blue: 0.29)
        case .codex: return Color(red: 0.13, green: 0.52, blue: 0.42)
        case .grok: return Color(red: 0.27, green: 0.28, blue: 0.33)
        }
    }

    /// Flag that turns off the tool's own permission prompts.
    var skipPermissionsFlag: String {
        switch self {
        case .claude: return "--dangerously-skip-permissions"
        case .codex: return "--dangerously-bypass-approvals-and-sandbox"
        case .grok: return "--always-approve"
        }
    }
}

struct ToolMark: View {
    let tool: AgentTool
    var size: CGFloat = 29
    var body: some View {
        RoundedRectangle(cornerRadius: size * 0.28, style: .continuous).fill(tool.tint)
            .overlay(Image(systemName: tool.symbol).font(.system(size: size * 0.46, weight: .bold)).foregroundStyle(.white))
            .frame(width: size, height: size)
            .accessibilityHidden(true)
    }
}

struct Account: Identifiable, Decodable {
    let id: String
    let name: String
    let email: String
    let plan: String
    let status: String
    let tool: AgentTool
    var isMain: Bool { id == "default" || id.hasSuffix(":default") }

    enum CodingKeys: String, CodingKey { case id, name, email, plan, status, tool }

    init(id: String, name: String, email: String, plan: String, status: String, tool: AgentTool? = nil) {
        self.id = id; self.name = name; self.email = email; self.plan = plan; self.status = status
        self.tool = tool ?? AgentTool(accountID: id)
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decode(String.self, forKey: .id)
        name = try values.decode(String.self, forKey: .name)
        email = try values.decodeIfPresent(String.self, forKey: .email) ?? ""
        plan = try values.decodeIfPresent(String.self, forKey: .plan) ?? ""
        status = try values.decodeIfPresent(String.self, forKey: .status) ?? "unknown"
        tool = (try values.decodeIfPresent(String.self, forKey: .tool)).flatMap(AgentTool.init(rawValue:)) ?? AgentTool(accountID: id)
    }

    /// Shown before the account list has loaded, or for an account that is still signing in.
    static func placeholder(_ id: String) -> Account {
        let tool = AgentTool(accountID: id)
        let name: String
        if id == "default" { name = "Main" }
        else if id.hasSuffix(":default") { name = tool.label }
        else { name = String(id.split(separator: ":").last ?? Substring(id)) }
        return Account(id: id, name: name, email: "", plan: "", status: "unknown", tool: tool)
    }
}

struct RemovedAccount: Identifiable, Decodable {
    let archiveID: String
    let name: String
    var id: String { archiveID }
}

@MainActor final class AccountRegistry: ObservableObject {
    static let shared = AccountRegistry()
    @Published var accounts: [Account] = [.placeholder("default")]
    @Published var removed: [RemovedAccount] = []
    @Published var updating = false
    private let home = AppPaths.home

    init() { refresh() }

    /// Accounts grouped by tool, in a stable Claude, Codex, Grok order.
    var groups: [(tool: AgentTool, accounts: [Account])] {
        AgentTool.allCases.compactMap { tool in
            let rows = accounts.filter { $0.tool == tool }
            return rows.isEmpty ? nil : (tool, rows)
        }
    }

    private struct Inventory: Decodable {
        let accounts: [Account]
        let removed: [RemovedAccount]
    }

    private func run(_ arguments: [String]) async -> (Int32, Data) {
        let executable = home.appendingPathComponent(".local/bin/ccs").path
        let accountHome = home.path
        return await Task.detached {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: executable)
            process.arguments = ["accounts"] + arguments
            var environment = ProcessInfo.processInfo.environment
            environment["HOME"] = accountHome
            environment["PATH"] = "\(accountHome)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            process.environment = environment
            let output = Pipe()
            process.standardOutput = output; process.standardError = output
            do {
                try process.run()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                process.waitUntilExit()
                return (process.terminationStatus, data)
            } catch { return (1, Data(error.localizedDescription.utf8)) }
        }.value
    }

    func refresh() {
        Task {
            let (code, data) = await run(["list", "--all"])
            guard code == 0, let inventory = try? JSONDecoder().decode(Inventory.self, from: data), !inventory.accounts.isEmpty else { return }
            accounts = inventory.accounts; removed = inventory.removed
        }
    }

    func account(_ id: String) -> Account { accounts.first { $0.id == id } ?? .placeholder(id) }

    func remove(_ account: Account) {
        guard !account.isMain, !updating else { return }
        let alert = NSAlert()
        alert.messageText = "Remove \(account.name) from Claude Chooser?"
        alert.informativeText = "Its local account profile will be kept in Removed Accounts so you can restore it. Shared conversations, skills and other accounts stay available. Close this account’s running terminals first."
        alert.addButton(withTitle: "Remove Account")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        perform(["remove", account.id])
    }

    func restore(_ account: RemovedAccount) { perform(["restore", account.archiveID]) }

    /// Asks for a new account's name and optional email. Returns the `ccs add` arguments.
    static func promptForNewAccount(_ tool: AgentTool, existing: [Account]) -> (id: String, arguments: [String])? {
        let alert = NSAlert()
        alert.messageText = "Add a \(tool.label) account"
        alert.informativeText = "Give it a short name, such as work or personal. A sign-in tab opens next; sign in to the \(tool.label) account you want in the browser."
        let name = NSTextField(frame: NSRect(x: 0, y: 30, width: 260, height: 24))
        name.placeholderString = "Name (letters, numbers, . _ -)"
        let email = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        email.placeholderString = "Email to expect (optional)"
        let stack = NSView(frame: NSRect(x: 0, y: 0, width: 260, height: 54))
        stack.addSubview(name); stack.addSubview(email)
        alert.accessoryView = stack
        alert.addButton(withTitle: "Continue")
        alert.addButton(withTitle: "Cancel")
        alert.window.initialFirstResponder = name
        guard alert.runModal() == .alertFirstButtonReturn else { return nil }
        let raw = name.stringValue.trimmingCharacters(in: .whitespaces)
        guard raw.range(of: "^[A-Za-z0-9][A-Za-z0-9._-]*$", options: .regularExpression) != nil, raw != "default", !raw.hasSuffix(".lock") else {
            let error = NSAlert()
            error.messageText = "Choose a different name"
            error.informativeText = "Use letters, numbers, dots, dashes or underscores. “default” is reserved."
            error.runModal()
            return nil
        }
        let id = tool == .claude ? raw : "\(tool.rawValue):\(raw)"
        guard !existing.contains(where: { $0.id == id }) else {
            let error = NSAlert()
            error.messageText = "\(raw) already exists"
            error.informativeText = "Use Reconnect Account from its … menu to sign in again."
            error.runModal()
            return nil
        }
        var arguments = ["add", id]
        let address = email.stringValue.trimmingCharacters(in: .whitespaces)
        if !address.isEmpty { arguments += ["--email", address] }
        return (id, arguments)
    }

    private func perform(_ arguments: [String]) {
        guard !updating else { return }
        updating = true
        Task {
            let (code, data) = await run(arguments)
            updating = false
            if code != 0 {
                let alert = NSAlert()
                alert.messageText = "Couldn’t update the account"
                alert.informativeText = String(data: data, encoding: .utf8) ?? "Please try again."
                alert.runModal()
            }
            refresh()
        }
    }
}
