import AppKit
import SwiftUI
import SwiftTerm
import Darwin
import Combine

enum AppDefaults {
    static let profile = "default"
}

enum AppAppearance: String, CaseIterable, Identifiable {
    case system, light, dark
    var id: String { rawValue }
    var label: String { rawValue.capitalized }
    var colorScheme: ColorScheme? { self == .system ? nil : (self == .dark ? .dark : .light) }
    var native: NSAppearance? { self == .system ? nil : NSAppearance(named: self == .dark ? .darkAqua : .aqua) }
}

enum AppPaths {
    static var home: URL {
        if let path = ProcessInfo.processInfo.environment["CCS_CHOOSER_TEST_HOME"] ?? Bundle.main.object(forInfoDictionaryKey: "CCSChooserTestHome") as? String, path.hasPrefix("/") {
            return URL(fileURLWithPath: path, isDirectory: true)
        }
        return FileManager.default.homeDirectoryForCurrentUser
    }
}

/// Optional settings in ~/.claude-profiles/.chooser.json, read at every launch:
/// {"appendSystemPrompt": "...", "claudeArgs": [], "codexArgs": [], "grokArgs": [],
///  "skipPermissions": false}
struct ChooserConfig {
    var appendSystemPrompt = ""
    var extraArgs: [AgentTool: [String]] = [:]
    var skipPermissionsDefault = false

    static func load(home: URL) -> ChooserConfig {
        var config = ChooserConfig()
        let file = home.appendingPathComponent(".claude-profiles/.chooser.json")
        guard let data = try? Data(contentsOf: file), let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return config }
        config.appendSystemPrompt = value["appendSystemPrompt"] as? String ?? ""
        for tool in AgentTool.allCases { config.extraArgs[tool] = value["\(tool.rawValue)Args"] as? [String] ?? [] }
        config.skipPermissionsDefault = value["skipPermissions"] as? Bool ?? false
        return config
    }

    /// The sidebar switch wins once it has been used; until then the config file decides.
    static func skipPermissions(home: URL) -> Bool {
        if UserDefaults.standard.object(forKey: "skipPermissions") != nil { return UserDefaults.standard.bool(forKey: "skipPermissions") }
        return load(home: home).skipPermissionsDefault
    }
}

struct ChooserPalette {
    let dark: Bool
    var sidebar: SwiftUI.Color { dark ? Color(red: 0.14, green: 0.135, blue: 0.125) : Color(red: 0.96, green: 0.945, blue: 0.92) }
    var canvas: SwiftUI.Color { dark ? Color(red: 0.105, green: 0.105, blue: 0.10) : Color(red: 0.985, green: 0.98, blue: 0.97) }
    var tabStrip: SwiftUI.Color { dark ? Color(red: 0.17, green: 0.165, blue: 0.15) : Color(red: 0.94, green: 0.93, blue: 0.91) }
    var activeTab: SwiftUI.Color { dark ? Color(red: 0.24, green: 0.23, blue: 0.21) : .white }
    var inactiveTab: SwiftUI.Color { dark ? Color.white.opacity(0.035) : Color.black.opacity(0.035) }
    var border: SwiftUI.Color { dark ? Color.white.opacity(0.12) : Color.black.opacity(0.08) }
}

@MainActor final class ChooserStore: NSObject, ObservableObject, LocalProcessTerminalViewDelegate, Identifiable {
    /// Codex picks its own session ids, so tabs claim the rollouts they find.
    static var claimedSessions = Set<String>()
    let id: UUID
    let number: Int
    var onChange: (() -> Void)?
    var closed = false
    let home = AppPaths.home
    var accounts: [Account] { AccountRegistry.shared.accounts }
    var authenticating = false
    @Published var selected = AppDefaults.profile
    @Published var folder = ""
    @Published var status = "Ready when you are"
    @Published var running = false
    @Published var busy = false
    @Published var showTerminal = false
    @Published var sessionID: String? { didSet { if let sessionID { toolSessions[tool.rawValue] = sessionID } } }
    /// Last conversation of each tool in this tab, so switching Claude → Codex → Claude
    /// comes back to the same Claude conversation.
    var toolSessions: [String: String] = [:]
    @Published var ready = false
    @Published var attaching = false
    var startedAt = Date()
    var conversationTitle = "Your conversation"
    @Published private(set) var terminalGeneration = UUID()
    var pendingAccount: String?
    var pendingSession: String?
    var quitWhenStopped = false
    var sessionTimer: Timer?
    lazy var terminal: ChooserTerminalView = makeTerminal()

    private func makeTerminal() -> ChooserTerminalView {
        let view = ChooserTerminalView(frame: NSRect(x: 0, y: 0, width: 860, height: 660))
        view.font = NSFont.monospacedSystemFont(ofSize: 13, weight: .regular)
        view.nativeBackgroundColor = NSColor(calibratedRed: 0.10, green: 0.10, blue: 0.095, alpha: 1)
        view.nativeForegroundColor = NSColor(calibratedRed: 0.94, green: 0.93, blue: 0.90, alpha: 1)
        view.processDelegate = self
        view.enableAttachments()
        view.acceptsAttachments = { [weak self] in self?.canAttach == true }
        view.onAttachment = { [weak self] payload in self?.importAttachment(payload) }
        return view
    }
    var canAttach: Bool { running && !busy && !attaching }

    func chooseAttachments() {
        guard canAttach, let window = terminal.window else { return }
        let panel = NSOpenPanel()
        panel.title = "Attach files to \(tool.label)"
        panel.prompt = "Attach"
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = true
        panel.directoryURL = home
        panel.beginSheetModal(for: window) { [weak self] response in
            guard response == .OK else { return }
            self?.importAttachment(.files(panel.urls))
        }
    }

    func importAttachment(_ payload: AttachmentPayload) {
        guard canAttach else { return }
        let target = terminal
        let pid = target.process.shellPid
        let attachmentHome = home
        attaching = true
        status = "Preparing attachments…"
        Task {
            let result = await Task.detached { Result { try AttachmentImporter.prepare(payload, home: attachmentHome) } }.value
            attaching = false
            guard !closed, running, terminal === target, target.process.shellPid == pid, !busy else { return }
            switch result {
            case .success(let urls):
                target.insertAttachmentPaths(urls)
                status = "Added \(urls.count) \(urls.count == 1 ? "file" : "files") · send your message when ready"
                target.window?.makeFirstResponder(target)
            case .failure(let error):
                status = "Attachment failed: \(error.localizedDescription)"
                let alert = NSAlert()
                alert.messageText = "Couldn’t attach files"
                alert.informativeText = error.localizedDescription
                if let window = target.window { alert.beginSheetModal(for: window, completionHandler: nil) }
            }
            writeState()
        }
    }
    var selectedAccount: Account { AccountRegistry.shared.account(selected) }
    var tool: AgentTool { AgentTool(accountID: selected) }
    var ccs: String { home.appendingPathComponent(".local/bin/ccs").path }
    var profiles: URL { home.appendingPathComponent(".claude-profiles") }
    var testState: URL { profiles.appendingPathComponent(".desktop-state.json") }

    func applyAppearance(dark: Bool) {
        terminal.nativeBackgroundColor = dark ? NSColor(calibratedWhite: 0.105, alpha: 1) : NSColor(calibratedRed: 0.985, green: 0.98, blue: 0.97, alpha: 1)
        terminal.nativeForegroundColor = dark ? NSColor(calibratedWhite: 0.94, alpha: 1) : NSColor(calibratedWhite: 0.14, alpha: 1)
        terminal.updateColorScheme(dark ? .dark : .light)
    }

    init(id: UUID = UUID(), number: Int = 1, profile: String = AppDefaults.profile, savedSession: String? = nil, savedFolder: String? = nil, savedToolSessions: [String: String] = [:]) {
        self.id = id
        self.number = number
        super.init()
        selected = profile
        toolSessions = savedToolSessions
        sessionID = savedSession
        folder = savedFolder ?? home.path
        if !FileManager.default.fileExists(atPath: folder) { folder = home.path }
        sessionTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshSession() }
        }
        writeState()
    }

    func markReady() {
        guard !ready else { return }
        ready = true
        status = "Using \(selectedAccount.name)"
        writeState()
    }

    func refreshSession() {
        guard running && !authenticating else { return }
        switch tool {
        case .claude: refreshClaudeSession()
        case .grok: if Date().timeIntervalSince(startedAt) > 1.5 { markReady() }
        case .codex:
            if Date().timeIntervalSince(startedAt) > 1.5 { markReady() }
            if sessionID == nil, let found = findCodexSession() {
                ChooserStore.claimedSessions.insert(found)
                sessionID = found
                UserDefaults.standard.set(found, forKey: "lastSessionID")
                writeState()
            }
        }
    }

    func refreshClaudeSession() {
        let pid = terminal.process.shellPid
        let config = selected == "default" ? home.appendingPathComponent(".claude") : profiles.appendingPathComponent(selected)
        let file = config.appendingPathComponent("sessions/\(pid).json")
        guard let data = try? Data(contentsOf: file), let dict = try? JSONSerialization.jsonObject(with: data) as? [String: Any], let id = dict["sessionId"] as? String else {
            let waiting = "Waiting for Claude to finish starting…"
            if !ready && !busy && Date().timeIntervalSince(startedAt) > 8 && status != waiting {
                status = waiting
                writeState()
            }
            return
        }
        var changed = false
        if !ready { ready = true; status = "Using \(selectedAccount.name)"; changed = true }
        if id != sessionID {
            sessionID = id
            UserDefaults.standard.set(id, forKey: "lastSessionID")
            UserDefaults.standard.set(folder, forKey: "lastSessionFolder")
            changed = true
        }
        if changed { writeState() }
    }

    /// Codex writes ~/.codex/sessions/YYYY/MM/DD/rollout-…-<id>.jsonl once the first
    /// message is sent. Its first line names the working folder.
    func findCodexSession() -> String? {
        let root = home.appendingPathComponent(".codex/sessions")
        let calendar = Calendar(identifier: .gregorian)
        let manager = FileManager.default
        let wanted = URL(fileURLWithPath: folder).resolvingSymlinksInPath().path
        var candidates: [(Date, URL)] = []
        for offset in [0, -1] {
            guard let day = calendar.date(byAdding: .day, value: offset, to: Date()) else { continue }
            let parts = calendar.dateComponents([.year, .month, .day], from: day)
            let directory = root.appendingPathComponent(String(format: "%04d/%02d/%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0))
            guard let files = try? manager.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.creationDateKey]) else { continue }
            for file in files where file.lastPathComponent.hasPrefix("rollout-") && file.pathExtension == "jsonl" {
                let created = (try? file.resourceValues(forKeys: [.creationDateKey]).creationDate) ?? .distantPast
                if created >= startedAt.addingTimeInterval(-2) { candidates.append((created, file)) }
            }
        }
        for (_, file) in candidates.sorted(by: { $0.0 < $1.0 }) {
            guard let handle = try? FileHandle(forReadingFrom: file) else { continue }
            let head = (try? handle.read(upToCount: 65_536)) ?? Data()
            try? handle.close()
            guard let line = head.split(separator: UInt8(ascii: "\n")).first,
                  let value = try? JSONSerialization.jsonObject(with: Data(line)) as? [String: Any],
                  let payload = value["payload"] as? [String: Any], let id = payload["id"] as? String,
                  let cwd = payload["cwd"] as? String else { continue }
            if URL(fileURLWithPath: cwd).resolvingSymlinksInPath().path == wanted && !ChooserStore.claimedSessions.contains(id) { return id }
        }
        return nil
    }

    func codexSessionExists(_ id: String) -> Bool {
        let root = home.appendingPathComponent(".codex/sessions")
        guard let walker = FileManager.default.enumerator(at: root, includingPropertiesForKeys: nil, options: [.skipsHiddenFiles]) else { return false }
        for case let file as URL in walker where file.lastPathComponent.hasSuffix("\(id).jsonl") { return true }
        return false
    }

    func grokSessionExists(_ id: String) -> Bool {
        let root = home.appendingPathComponent(".grok/sessions")
        guard let folders = try? FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil) else { return false }
        return folders.contains { FileManager.default.fileExists(atPath: $0.appendingPathComponent(id).path) }
    }

    func writeState() {
        onChange?()
    }

    var state: [String: Any] {
        ["id": id.uuidString, "number": number, "profile": selected, "folder": folder,
            "running": running, "busy": busy, "sessionID": sessionID ?? "", "toolSessions": toolSessions,
            "childPID": running ? terminal.process.shellPid : 0,
            "terminalBytes": running ? terminal.diagnostics.bytesFed : 0,
            "status": status, "appPID": ProcessInfo.processInfo.processIdentifier]
    }

    func select(_ account: Account) {
        guard !busy, selected != account.id else { return }
        let sameTool = account.tool == tool
        if running {
            refreshSession()
            if sameTool && tool == .claude && sessionID == nil {
                status = "Wait for Claude to open, then switch accounts."
                return
            }
            pendingAccount = account.id
            pendingSession = sameTool ? sessionID : toolSessions[account.tool.rawValue]
            busy = true
            status = sameTool ? "Switching to \(account.name)…" : "Opening \(account.tool.label) in this folder…"
            writeState()
            endOwnedProcess()
        } else {
            activate(account.id, launch: false, resume: nil)
        }
    }

    func openClaude() {
        guard !running, !busy else { return }
        activate(selected, launch: true, resume: sessionID)
    }

    func activate(_ profile: String, launch: Bool, resume: String?) {
        busy = true
        status = launch ? "Opening \(AgentTool(accountID: profile).label)…" : "Selecting account…"
        let executable = ccs
        let accountHome = home.path
        Task {
            let success = await Task.detached {
                let task = Process()
                task.executableURL = URL(fileURLWithPath: executable)
                task.arguments = ["use", profile]
                var environment = ProcessInfo.processInfo.environment
                environment["HOME"] = accountHome
                task.environment = environment
                let output = Pipe()
                task.standardOutput = output
                task.standardError = output
                do { try task.run(); _ = output.fileHandleForReading.readDataToEndOfFile(); task.waitUntilExit(); return task.terminationStatus == 0 }
                catch { return false }
            }.value
            guard !closed else { busy = false; writeState(); return }
            guard success else {
                busy = false
                status = "Couldn’t select that account. Check its sign-in with ccs list."
                writeState()
                return
            }
            let previousTool = tool
            selected = profile
            // A conversation belongs to one tool: show this tool's own last conversation.
            if !launch && tool != previousTool { sessionID = toolSessions[tool.rawValue] }
            busy = false
            if launch { startTerminal(resume: resume) }
            else { status = "\(selectedAccount.name) is selected"; writeState() }
        }
    }

    /// `command` runs a ccs sign-in command (login or add) instead of an agent.
    func startTerminal(resume: String?, login: Bool = false, command: [String]? = nil) {
        guard !terminal.process.running else { return }
        // A restarted process must not inherit the previous TUI's alternate
        // screen, synchronized-output mode, scroll position, or render driver.
        terminal = makeTerminal()
        terminalGeneration = UUID()
        let signingIn = login || command != nil
        authenticating = signingIn
        let tool = self.tool
        switch tool {
        case .claude: sessionID = signingIn ? nil : (resume ?? UUID().uuidString.lowercased())
        case .grok: sessionID = signingIn ? nil : (resume ?? UUID().uuidString.lowercased())
        case .codex: sessionID = signingIn ? nil : resume
        }
        showTerminal = true
        running = true
        ready = false
        startedAt = Date()
        status = signingIn ? "Signing in to \(selectedAccount.name)…" : "Opening \(tool.label)…"
        applyAppearance(dark: NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua)
        UserDefaults.standard.set(folder, forKey: "conversationFolder")
        var env = ProcessInfo.processInfo.environment
        // GUI launch and automation runtime variables are not terminal settings.
        // Keep user connector variables while removing the parent app's runtime.
        for key in Array(env.keys) where key.hasPrefix("XPC_") || key.hasPrefix("__CF") || key.hasPrefix("CODEX_") || key.hasPrefix("GROK_") || key.hasPrefix("BROWSER_USE_") || key.hasPrefix("CCS_") {
            env.removeValue(forKey: key)
        }
        for key in ["MallocNanoZone", "PWD", "OLDPWD", "SHLVL", "_"] { env.removeValue(forKey: key) }
        env["HOME"] = home.path
        env["PATH"] = "\(home.path)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        env["LANG"] = "en_US.UTF-8"
        env.removeValue(forKey: "CLAUDE_CONFIG_DIR")
        env.removeValue(forKey: "CCS_PROFILE")
        env.removeValue(forKey: "CLAUDE_SECURESTORAGE_CONFIG_DIR")
        env["CCS_BROWSER_SESSION"] = id.uuidString
        let config = ChooserConfig.load(home: home)
        let skip = ChooserConfig.skipPermissions(home: home)
        var args: [String]
        if let command {
            args = command
        } else if login {
            args = ["login", selected]
            if !selectedAccount.email.isEmpty && selectedAccount.email != "API key" { args += ["--email", selectedAccount.email] }
        } else {
            args = ["run", selected, "--"]
            if tool == .codex, let id = sessionID {
                if codexSessionExists(id) { args += ["resume", id]; ChooserStore.claimedSessions.insert(id) }
                else { sessionID = nil }  // never sent a message, so Codex never saved it
            }
            if skip { args.append(tool.skipPermissionsFlag) }
            args += config.extraArgs[tool] ?? []
            switch tool {
            case .claude:
                if !config.appendSystemPrompt.isEmpty { args += ["--append-system-prompt", config.appendSystemPrompt] }
                let encoded = folder.replacingOccurrences(of: "[^a-zA-Z0-9]", with: "-", options: .regularExpression)
                let transcript = home.appendingPathComponent(".claude/projects/\(encoded)/\(sessionID!).jsonl")
                if resume != nil, FileManager.default.fileExists(atPath: transcript.path) { args += ["--resume", sessionID!] }
                else { args += ["--session-id", sessionID!] }
            case .grok:
                if resume != nil, grokSessionExists(sessionID!) { args += ["--resume", sessionID!] }
                else { args += ["--session-id", sessionID!] }
            case .codex: break
            }
        }
        let opening = signingIn ? "Opening sign-in…" : "Opening \(tool.label)…"
        terminal.startProcess(executable: "/bin/bash", args: ["-c", "printf '%s\\r\\n' \"$0\"; exec \"$@\"", opening, ccs] + args, environment: env.map { "\($0.key)=\($0.value)" }, currentDirectory: folder)
        writeState()
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.2) { [weak self] in
            guard let self else { return }; self.terminal.window?.makeFirstResponder(self.terminal)
        }
    }

    func stop() {
        guard running, !busy else { return }
        refreshSession()
        busy = true
        status = "Stopping \(tool.label)…"
        endOwnedProcess()
        writeState()
    }

    func endOwnedProcess() {
        let pid = terminal.process.shellPid
        terminal.terminate()
        // A startup permission prompt can hold the agent's filesystem threads.
        // Stop only this tab's owned child if graceful shutdown cannot finish.
        DispatchQueue.main.asyncAfter(deadline: .now() + 6) { [weak self] in
            guard let self, pid > 0, self.terminal.process.running, self.terminal.process.shellPid == pid else { return }
            Darwin.kill(pid, SIGKILL)
        }
    }

    func sizeChanged(source: LocalProcessTerminalView, newCols: Int, newRows: Int) {}
    func setTerminalTitle(source: LocalProcessTerminalView, title: String) { conversationTitle = title }
    func hostCurrentDirectoryUpdate(source: TerminalView, directory: String?) {}
    func processTerminated(source: TerminalView, exitCode: Int32?) {
        guard source === terminal else { return }
        running = false
        busy = false
        if let id = sessionID, tool == .codex { ChooserStore.claimedSessions.remove(id) }
        if authenticating {
            authenticating = false
            AccountRegistry.shared.refresh()
            closed = exitCode == 0
            status = closed ? "Account connected" : "Sign-in did not finish. Choose Reconnect Account to try again."
            writeState()
            return
        }
        if let next = pendingAccount, !closed {
            let resume = pendingSession
            pendingAccount = nil; pendingSession = nil
            activate(next, launch: true, resume: resume)
        } else {
            status = "Conversation saved. Choose an account to continue."
            writeState()
        }
    }
    func processFailedToStart(source: TerminalView, error: LocalProcessError) {
        guard source === terminal else { return }
        running = false; busy = false
        status = "\(tool.label) couldn’t open. Check that its command-line tool is installed."
        writeState()
    }
}

@MainActor final class WorkspaceStore: ObservableObject {
    let id: UUID
    @Published var tabs: [ChooserStore] = []
    @Published var selectedID: UUID?
    @Published var sidebarVisible: Bool
    var onSave: (() -> Void)?
    var onNewWindow: ((String) -> Void)?
    var onMoveToWindow: (() -> Void)?
    var nextNumber: (() -> Int)?
    var allTabsProvider: (() -> [ChooserStore])?
    var onReconnect: ((Account) -> Void)?
    var onAddAccount: ((AgentTool) -> Void)?
    @Published var skipPermissions = ChooserConfig.skipPermissions(home: AppPaths.home) {
        didSet { UserDefaults.standard.set(skipPermissions, forKey: "skipPermissions") }
    }
    let accountRegistry = AccountRegistry.shared
    var subscriptions: [UUID: AnyCancellable] = [:]
    var quitting = false
    let home = AppPaths.home
    @Published var appearance = AppAppearance(rawValue: UserDefaults.standard.string(forKey: "appearance") ?? "system") ?? .system {
        didSet { UserDefaults.standard.set(appearance.rawValue, forKey: "appearance"); applyAppearance(); save() }
    }
    var appearanceObservation: NSKeyValueObservation?
    var checks: [String: [String: Any]] = [:]
    var current: ChooserStore { tabs.first { $0.id == selectedID } ?? tabs[0] }
    var profiles: URL { home.appendingPathComponent(".claude-profiles") }

    init(id: UUID = UUID(), saved: [[String: Any]] = [], initialTab: ChooserStore? = nil, selected: UUID? = nil, sidebarVisible: Bool = false) {
        self.id = id
        self.sidebarVisible = sidebarVisible
        if let data = try? Data(contentsOf: profiles.appendingPathComponent(".account-checks.json")), let rows = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] {
            for row in rows { if let profile = row["profile"] as? String { checks[profile] = row } }
        }
        if initialTab == nil {
            for row in saved {
                guard let raw = row["id"] as? String, let id = UUID(uuidString: raw), let number = row["number"] as? Int, let profile = row["profile"] as? String else { continue }
                let savedID = row["sessionID"] as? String
                attach(ChooserStore(id: id, number: number, profile: profile, savedSession: savedID?.isEmpty == false ? savedID : nil, savedFolder: row["folder"] as? String, savedToolSessions: row["toolSessions"] as? [String: String] ?? [:]))
            }
        }
        if let initialTab { attach(initialTab) }
        if tabs.isEmpty { attach(ChooserStore()) }
        subscriptions[UUID()] = accountRegistry.objectWillChange.sink { [weak self] _ in self?.objectWillChange.send() }
        subscriptions[UUID()] = accountRegistry.$accounts.dropFirst().sink { [weak self] accounts in
            guard let self else { return }
            let available = Set(accounts.map(\.id))
            for tab in self.tabs where !tab.running && !tab.busy && !available.contains(tab.selected) {
                tab.selected = AppDefaults.profile
                tab.status = "Account removed. Choose an account to resume this conversation."
            }
            self.save()
        }
        selectedID = tabs.contains { $0.id == selected } ? selected : tabs[0].id
        applyAppearance()
        appearanceObservation = NSApp.observe(\.effectiveAppearance, options: [.new]) { [weak self] _, _ in
            Task { @MainActor [weak self] in self?.updateTerminalAppearance() }
        }
        save()
    }

    func applyAppearance() {
        NSApp.appearance = appearance.native
        updateTerminalAppearance()
    }

    func updateTerminalAppearance() {
        let dark = NSApp.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua
        for tab in tabs { tab.applyAppearance(dark: dark) }
    }

    func attach(_ tab: ChooserStore) {
        tabs.append(tab)
        subscriptions[tab.id] = tab.objectWillChange.sink { [weak self] _ in self?.objectWillChange.send() }
        tab.onChange = { [weak self, weak tab] in
            guard let self, let tab else { return }
            if tab.closed && !self.quitting && !tab.running && !tab.busy { self.remove(tab) }
            self.save()
        }
    }

    func add(profile: String? = nil) {
        let chosen = profile ?? current.selected
        let number = nextNumber?() ?? ((tabs.map(\.number).max() ?? 0) + 1)
        let tab = ChooserStore(number: number, profile: chosen)
        attach(tab); selectedID = tab.id
        tab.openClaude(); save()
    }

    func close(_ tab: ChooserStore) {
        tab.closed = true; tab.pendingAccount = nil; tab.pendingSession = nil
        if tab.running { if !tab.busy { tab.stop() } else { tab.endOwnedProcess() } }
        else if !tab.busy { remove(tab) }
        save()
    }

    func remove(_ tab: ChooserStore) {
        tab.sessionTimer?.invalidate(); tab.sessionTimer = nil; tab.onChange = nil
        subscriptions.removeValue(forKey: tab.id)
        tabs.removeAll { $0.id == tab.id }
        if tabs.isEmpty && !quitting { attach(ChooserStore(number: nextNumber?() ?? 1)) }
        if selectedID == tab.id { selectedID = tabs.first?.id }
    }

    func save() {
        onSave?()
    }

    func stopAll() {
        quitting = true
        for tab in tabs {
            tab.closed = true; tab.pendingAccount = nil; tab.pendingSession = nil
            if tab.running { tab.refreshSession(); tab.endOwnedProcess() }
        }
    }

    func detachCurrent() -> ChooserStore {
        let tab = current
        subscriptions.removeValue(forKey: tab.id)
        tab.onChange = nil
        tabs.removeAll { $0.id == tab.id }
        if tabs.isEmpty { attach(ChooserStore(number: nextNumber?() ?? 1)) }
        selectedID = tabs.first?.id
        return tab
    }
}

struct TerminalHost: NSViewRepresentable {
    let terminal: LocalProcessTerminalView
    func makeNSView(context: Context) -> LocalProcessTerminalView { terminal }
    func updateNSView(_ nsView: LocalProcessTerminalView, context: Context) {}
}

struct AccountRow: View {
    @Environment(\.colorScheme) private var colorScheme
    @ObservedObject var workspace: WorkspaceStore
    @ObservedObject var store: ChooserStore
    let account: Account
    let orange = Color(red: 0.79, green: 0.38, blue: 0.25)
    var signedIn: Bool { account.status == "signedIn" }
    var count: Int { (workspace.allTabsProvider?() ?? workspace.tabs).filter { $0.selected == account.id && $0.running }.count }
    var body: some View {
        HStack(spacing: 5) {
            Button { store.select(account) } label: {
                HStack(spacing: 9) {
                    ToolMark(tool: account.tool, size: 26)
                    VStack(alignment: .leading, spacing: 3) {
                        HStack(spacing: 5) {
                            Circle().fill(signedIn ? Color.green : Color.gray).frame(width: 6, height: 6)
                                .help(signedIn ? "Signed in" : "Disconnected · use Reconnect Account")
                            Text(account.name).font(.system(size: 13, weight: .semibold)).lineLimit(1)
                            Spacer(minLength: 4)
                            Text(account.plan).font(.system(size: 9)).foregroundStyle(.secondary)
                        }
                        Text(signedIn ? (account.email + (count > 0 ? " · \(count) open" : "")) : "Disconnected · reconnect")
                            .font(.system(size: 9)).foregroundStyle(.secondary).lineLimit(1)
                    }
                }.padding(.vertical, 9).padding(.leading, 10)
            }.buttonStyle(.plain).disabled(store.busy).accessibilityLabel("Use \(account.name) in selected terminal")
            Button { workspace.add(profile: account.id) } label: {
                Image(systemName: "plus").font(.system(size: 12, weight: .semibold)).frame(width: 26, height: 36)
            }.buttonStyle(.plain).help("New terminal on \(account.name)").accessibilityLabel("New terminal on \(account.name)")
            Menu {
                Button("Reconnect Account…") { workspace.onReconnect?(account) }
                Button("Remove Account…") { workspace.accountRegistry.remove(account) }
                    .disabled(account.isMain || count > 0 || workspace.accountRegistry.updating)
            } label: { Image(systemName: "ellipsis").frame(width: 18, height: 32) }
                .menuStyle(.borderlessButton).fixedSize().accessibilityLabel("Manage \(account.name) account")
        }.contextMenu {
            Button("New terminal tab on \(account.name)") { workspace.add(profile: account.id) }
            Button("New window on \(account.name)") { workspace.onNewWindow?(account.id) }
            Divider()
            Button("Reconnect Account…") { workspace.onReconnect?(account) }
            Button("Remove Account…") { workspace.accountRegistry.remove(account) }.disabled(account.isMain || count > 0)
        }.padding(.trailing, 6).background(store.selected == account.id ? account.tool.tint.opacity(0.12) : Color.clear)
            .clipShape(RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(store.selected == account.id ? account.tool.tint.opacity(0.5) : ChooserPalette(dark: colorScheme == .dark).border, lineWidth: 1))
            .padding(.bottom, 6)
    }
}

struct TerminalTabs: View {
    @ObservedObject var workspace: WorkspaceStore
    @Environment(\.colorScheme) private var colorScheme
    var palette: ChooserPalette { ChooserPalette(dark: colorScheme == .dark) }
    var body: some View {
        HStack(spacing: 0) {
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 5) {
                    ForEach(workspace.tabs) { tab in
                        HStack(spacing: 5) {
                            Button {
                                workspace.selectedID = tab.id; workspace.save()
                                DispatchQueue.main.async { tab.terminal.window?.makeFirstResponder(tab.terminal) }
                            } label: {
                                HStack(spacing: 7) {
                                    Circle().fill(tab.running ? Color.green : Color.gray.opacity(0.5)).frame(width: 6, height: 6)
                                    ToolMark(tool: tab.tool, size: 14)
                            Text("\(tab.number) · \(tab.selectedAccount.name)").font(.system(size: 12, weight: .medium))
                                }.padding(.leading, 11).padding(.vertical, 12)
                            }.buttonStyle(.plain).accessibilityLabel("Show terminal \(tab.number) on \(tab.selectedAccount.name)")
                            Button { workspace.close(tab) } label: { Image(systemName: "xmark").font(.system(size: 9)).frame(width: 25, height: 30) }
                                .buttonStyle(.plain).accessibilityLabel("Close terminal \(tab.number)")
                        }.background(workspace.selectedID == tab.id ? palette.activeTab : palette.inactiveTab).clipShape(RoundedRectangle(cornerRadius: 8))
                    }
                }.padding(.horizontal, 10)
            }
            Button { workspace.add() } label: { Image(systemName: "plus").frame(width: 42, height: 42) }
                .buttonStyle(.plain).accessibilityLabel("New terminal")
        }.frame(height: 50).background(palette.tabStrip)
    }
}

struct ChooserView: View {
    @ObservedObject var workspace: WorkspaceStore
    @Environment(\.colorScheme) private var colorScheme
    var palette: ChooserPalette { ChooserPalette(dark: colorScheme == .dark) }
    var store: ChooserStore { workspace.current }
    let orange = Color(red: 0.79, green: 0.38, blue: 0.25)
    var body: some View {
        HStack(spacing: 0) {
            if workspace.sidebarVisible {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 10) {
                    Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 44, height: 44)
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Claude Chooser").font(.system(size: 19, weight: .semibold, design: .serif))
                        Text("Your accounts. As many terminals as you need.").font(.system(size: 9)).foregroundStyle(.secondary)
                    }
                }.padding(.bottom, 20)
                ScrollView(.vertical, showsIndicators: false) {
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(workspace.accountRegistry.groups, id: \.tool) { group in
                            Text(group.tool.label.uppercased()).font(.system(size: 10, weight: .semibold)).tracking(1.6).foregroundStyle(.secondary).padding(.bottom, 10).padding(.top, 4)
                            ForEach(group.accounts) { account in
                                AccountRow(workspace: workspace, store: store, account: account)
                            }
                        }
                    }
                }
                Menu("Manage accounts") {
                    ForEach(AgentTool.allCases) { tool in
                        Button("Add \(tool.label) Account…") { workspace.onAddAccount?(tool) }
                    }
                    Divider()
                    Button("Refresh accounts") { workspace.accountRegistry.refresh() }
                    Menu("Restore removed account") {
                        ForEach(workspace.accountRegistry.removed) { account in
                            Button(account.name) { workspace.accountRegistry.restore(account) }
                        }
                    }.disabled(workspace.accountRegistry.removed.isEmpty)
                }.font(.system(size: 11)).disabled(workspace.accountRegistry.updating)
                Text("Click an account to switch this tab.\nClick + to open a separate terminal.").font(.system(size: 10)).foregroundStyle(.secondary).lineSpacing(4).padding(.top, 8)
                Spacer(minLength: 20)
                Toggle("Skip permission prompts", isOn: $workspace.skipPermissions).toggleStyle(.switch).controlSize(.mini).font(.system(size: 11))
                    .help("Starts Claude, Codex and Grok without asking before each command or edit. Applies to terminals opened after the change.")
                    .padding(.bottom, 14)
                Text("APPEARANCE").font(.system(size: 9, weight: .semibold)).tracking(1.2).foregroundStyle(.secondary).padding(.bottom, 8)
                Picker("Appearance", selection: $workspace.appearance) {
                    ForEach(AppAppearance.allCases) { choice in Text(choice.label).tag(choice) }
                }.pickerStyle(.segmented).controlSize(.small).labelsHidden().accessibilityLabel("Appearance")
                Button { workspace.add() } label: {
                    HStack { Spacer(); Image(systemName: "plus"); Text("New terminal").fontWeight(.semibold); Spacer() }.padding(.vertical, 12)
                }.buttonStyle(.plain).foregroundStyle(.white).background(orange).clipShape(RoundedRectangle(cornerRadius: 10)).padding(.top, 17)
                Text("⌘T new tab     ⇧⌘N new window").font(.system(size: 9)).foregroundStyle(.secondary).padding(.top, 9)
                Text("Your history, settings, and skills stay with you.").font(.system(size: 10)).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true).padding(.top, 15)
            }.padding(22).frame(width: 280).background(palette.sidebar)
            Rectangle().fill(palette.border).frame(width: 1)
            }
            VStack(spacing: 0) {
                TerminalTabs(workspace: workspace)
                HStack {
                    Button { workspace.sidebarVisible.toggle(); workspace.save() } label: { Image(systemName: "sidebar.left") }
                        .buttonStyle(.plain).help("Show or hide accounts (⌥⌘S)").accessibilityLabel(workspace.sidebarVisible ? "Hide account sidebar" : "Show account sidebar")
                    Menu {
                        ForEach(workspace.accountRegistry.groups, id: \.tool) { group in
                            Section(group.tool.label) {
                                ForEach(group.accounts) { account in
                                    Button(account.id == store.selected ? "✓ \(account.name)" : account.name) { store.select(account) }
                                }
                            }
                        }
                        Divider()
                        Menu("New window on account") {
                            ForEach(store.accounts) { account in Button("\(account.name) · \(account.tool.label)") { workspace.onNewWindow?(account.id) } }
                        }
                    } label: { Text(store.selectedAccount.name).fontWeight(.medium) }
                        .fixedSize().accessibilityLabel("Choose account for this terminal")
                    Button { workspace.onNewWindow?(store.selected) } label: { Image(systemName: "plus.rectangle.on.rectangle") }
                        .buttonStyle(.plain).help("New terminal window (⇧⌘N)").accessibilityLabel("New terminal window")
                    Button { workspace.onMoveToWindow?() } label: { Image(systemName: "arrow.up.forward.app") }
                        .buttonStyle(.plain).help("Move this terminal to its own window (⇧⌘D)").accessibilityLabel("Move terminal to new window")
                    Circle().fill(store.running ? Color.green : orange).frame(width: 7, height: 7)
                    Text(store.status).font(.system(size: 12)).foregroundStyle(.secondary).lineLimit(1)
                    Spacer()
                    Button(action: store.chooseAttachments) { Image(systemName: "paperclip") }
                        .buttonStyle(.plain).help("Attach images or files (⇧⌘A). You can also paste or drop files.")
                        .accessibilityLabel("Attach files to this terminal").disabled(!store.canAttach)
                    if store.attaching { ProgressView().controlSize(.small) }
                    if store.busy { ProgressView().controlSize(.small) }
                    if store.running { Button("Stop", action: store.stop).controlSize(.small).disabled(store.busy) }
                    else { Button("Open \(store.tool.label)", action: store.openClaude).controlSize(.small).disabled(store.busy) }
                }.padding(.horizontal, 19).frame(height: 44).background(palette.canvas)
                if store.showTerminal {
                    TerminalHost(terminal: store.terminal).id(store.terminalGeneration)
                } else {
                    VStack(spacing: 17) {
                        Spacer()
                        Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 120, height: 120)
                        Text("Your terminals.\nYour accounts.").font(.system(size: 33, weight: .regular, design: .serif)).multilineTextAlignment(.center)
                        Text("⌘T opens a tab. ⇧⌘N opens another window.\nChoose an account above, or show the account sidebar.").font(.system(size: 13)).foregroundStyle(.secondary).multilineTextAlignment(.center).lineSpacing(4)
                        Button("Open \(store.tool.label)", action: store.openClaude).buttonStyle(.borderedProminent).tint(store.tool.tint).controlSize(.large).disabled(store.busy)
                        Spacer()
                    }.frame(maxWidth: .infinity, maxHeight: .infinity).background(palette.canvas)
                }
            }
        }.frame(minWidth: workspace.sidebarVisible ? 900 : 540, minHeight: workspace.sidebarVisible ? 700 : 360).preferredColorScheme(workspace.appearance.colorScheme)
    }
}

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate, NSWindowDelegate {
    var windows: [UUID: NSWindow] = [:]
    var workspaces: [UUID: WorkspaceStore] = [:]
    var windowOrder: [UUID] = []
    var sequence = 0
    var launching = true
    var saving = false
    var terminating = false
    var terminationReplySent = false
    var diagnosticsTimer: Timer?
    var lastWrittenState: [String: Data] = [:]
    var lastAccountCounts: [String: Int] = [:]
    var attachmentKeyMonitor: Any?
    var qaHooks: QAHooks?
    let home = AppPaths.home
    var profiles: URL { home.appendingPathComponent(".claude-profiles") }
    var baseTitle: String { Bundle.main.object(forInfoDictionaryKey: "CFBundleDisplayName") as? String ?? "Claude Chooser" }
    var activeID: UUID? {
        if let raw = NSApp.keyWindow?.identifier?.rawValue, let id = UUID(uuidString: raw), windows[id] != nil { return id }
        return windowOrder.first { windows[$0] != nil }
    }
    var activeWorkspace: WorkspaceStore? { activeID.flatMap { workspaces[$0] } }
    var allTabs: [ChooserStore] { workspaces.values.flatMap(\.tabs) }

    func nextNumber() -> Int { sequence += 1; return sequence }

    func applicationDidFinishLaunching(_ notification: Notification) {
        // App-local only: no global keyboard monitoring or macOS input access.
        attachmentKeyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { event in
            let modifiers = event.modifierFlags.intersection([.command, .control, .option, .shift])
            guard modifiers == .control, event.charactersIgnoringModifiers?.lowercased() == "v",
                  let target = NSApp.keyWindow?.firstResponder as? ChooserTerminalView,
                  AttachmentImporter.clipboardPayload(from: .general) != nil else { return event }
            target.paste(target)
            return nil
        }
        let mainMenu = NSMenu()
        let appItem = NSMenuItem(); mainMenu.addItem(appItem)
        let appMenu = NSMenu()
        appMenu.addItem(withTitle: "About Claude Chooser", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(withTitle: "macOS File Access…", action: #selector(showFileAccess), keyEquivalent: "").target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Hide Claude Chooser", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "Quit Claude Chooser", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        appItem.submenu = appMenu
        let editItem = NSMenuItem(); mainMenu.addItem(editItem)
        let editMenu = NSMenu(title: "Edit")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")
        editMenu.addItem(.separator())
        let attachItem = editMenu.addItem(withTitle: "Attach Files…", action: #selector(attachFiles), keyEquivalent: "a")
        attachItem.keyEquivalentModifierMask = [.command, .shift]; attachItem.target = self
        editItem.submenu = editMenu
        let terminalItem = NSMenuItem(); mainMenu.addItem(terminalItem)
        let terminalMenu = NSMenu(title: "Terminal")
        terminalMenu.addItem(withTitle: "New Terminal Tab", action: #selector(newTerminal), keyEquivalent: "t").target = self
        let newWindowItem = terminalMenu.addItem(withTitle: "New Terminal Window", action: #selector(newTerminalWindow), keyEquivalent: "n")
        newWindowItem.keyEquivalentModifierMask = [.command, .shift]; newWindowItem.target = self
        let moveItem = terminalMenu.addItem(withTitle: "Move Terminal to New Window", action: #selector(moveTerminalToWindow), keyEquivalent: "d")
        moveItem.keyEquivalentModifierMask = [.command, .shift]; moveItem.target = self
        terminalMenu.addItem(.separator())
        terminalMenu.addItem(withTitle: "Close Terminal Tab", action: #selector(closeTerminal), keyEquivalent: "w").target = self
        let closeWindowItem = terminalMenu.addItem(withTitle: "Close Window", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        closeWindowItem.keyEquivalentModifierMask = [.command, .shift]
        terminalItem.submenu = terminalMenu
        let viewItem = NSMenuItem(); mainMenu.addItem(viewItem)
        let viewMenu = NSMenu(title: "View")
        let sidebarItem = viewMenu.addItem(withTitle: "Show or Hide Account Sidebar", action: #selector(toggleSidebar), keyEquivalent: "s")
        sidebarItem.keyEquivalentModifierMask = [.command, .option]; sidebarItem.target = self
        viewItem.submenu = viewMenu
        let windowItem = NSMenuItem(); mainMenu.addItem(windowItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Zoom", action: #selector(NSWindow.performZoom(_:)), keyEquivalent: "")
        windowMenu.addItem(withTitle: "Tile Terminal Windows", action: #selector(tileWindows), keyEquivalent: "").target = self
        windowMenu.addItem(.separator())
        windowMenu.addItem(withTitle: "Bring All to Front", action: #selector(NSApplication.arrangeInFront(_:)), keyEquivalent: "")
        windowItem.submenu = windowMenu
        NSApp.windowsMenu = windowMenu
        NSApp.mainMenu = mainMenu

        let saved = readRows(".desktop-tabs.json")
        let savedWindows = readRows(".desktop-windows.json")
        sequence = saved.compactMap { $0["number"] as? Int }.max() ?? 0
        if saved.isEmpty {
            createWindow()
        } else {
            let legacy = UUID()
            let groups = Dictionary(grouping: saved) { row in (row["windowID"] as? String).flatMap(UUID.init(uuidString:)) ?? legacy }
            var order = savedWindows.compactMap { ($0["id"] as? String).flatMap(UUID.init(uuidString:)) }.filter { groups[$0] != nil }
            order += groups.keys.filter { !order.contains($0) }.sorted { $0.uuidString < $1.uuidString }
            for id in order {
                let options = savedWindows.first { $0["id"] as? String == id.uuidString }
                createWindow(id: id, saved: groups[id] ?? [], selected: (options?["selectedTab"] as? String).flatMap(UUID.init(uuidString:)), sidebarVisible: options?["sidebarVisible"] as? Bool ?? false)
            }
        }
        launching = false
        saveAll()
        // Diagnostics can change with output, but do not invalidate SwiftUI.
        diagnosticsTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.saveAll() }
        }
        NSApp.activate(ignoringOtherApps: true)
        qaHooks = QAHooks(delegate: self)
    }

    func readRows(_ name: String) -> [[String: Any]] {
        guard let data = try? Data(contentsOf: profiles.appendingPathComponent(name)), let rows = try? JSONSerialization.jsonObject(with: data) as? [[String: Any]] else { return [] }
        return rows
    }

    func createWindow(id: UUID = UUID(), saved: [[String: Any]] = [], selected: UUID? = nil, sidebarVisible: Bool = false, profile: String = AppDefaults.profile, initialTab: ChooserStore? = nil, launch: Bool = false) {
        let first = initialTab ?? (saved.isEmpty ? ChooserStore(number: nextNumber(), profile: profile) : nil)
        let workspace = WorkspaceStore(id: id, saved: saved, initialTab: first, selected: selected, sidebarVisible: sidebarVisible)
        workspaces[id] = workspace; windowOrder.append(id)
        workspace.onSave = { [weak self] in self?.saveAll() }
        workspace.onNewWindow = { [weak self] profile in self?.createWindow(profile: profile, launch: true) }
        workspace.onMoveToWindow = { [weak self] in self?.moveTerminal(from: id) }
        workspace.nextNumber = { [weak self] in self?.nextNumber() ?? 1 }
        workspace.allTabsProvider = { [weak self] in self?.allTabs ?? [] }
        workspace.onReconnect = { [weak self] account in self?.reconnect(account, in: id) }
        workspace.onAddAccount = { [weak self] tool in self?.addAccount(tool, in: id) }
        let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 940, height: 660), styleMask: [.titled, .closable, .miniaturizable, .resizable], backing: .buffered, defer: false)
        window.identifier = NSUserInterfaceItemIdentifier(id.uuidString)
        window.tabbingMode = .disallowed
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.minSize = NSSize(width: 540, height: 390)
        window.contentView = NSHostingView(rootView: ChooserView(workspace: workspace))
        windows[id] = window
        let autosaveName = "TerminalWindow-\(id.uuidString)"
        if !window.setFrameUsingName(autosaveName) {
            window.center()
            if let previous = windowOrder.dropLast().last.flatMap({ windows[$0] }) {
                _ = window.cascadeTopLeft(from: NSPoint(x: previous.frame.minX + 28, y: previous.frame.maxY - 28))
            }
        }
        window.setFrameAutosaveName(autosaveName)
        window.makeKeyAndOrderFront(nil)
        if launch { workspace.current.openClaude() }
        saveAll()
    }

    func saveAll() {
        guard !launching, !saving else { return }
        saving = true
        defer { saving = false }
        let appearance = AppAppearance(rawValue: UserDefaults.standard.string(forKey: "appearance") ?? "system") ?? .system
        for workspace in workspaces.values where workspace.appearance != appearance { workspace.appearance = appearance }
        for id in Array(workspaces.keys) where windows[id] == nil {
            guard let workspace = workspaces[id], workspace.tabs.allSatisfy({ !$0.running && !$0.busy }) else { continue }
            for tab in workspace.tabs { tab.sessionTimer?.invalidate(); tab.onChange = nil }
            workspace.onSave = nil
            workspaces.removeValue(forKey: id)
        }
        let open = windowOrder.compactMap { workspaces[$0] }
        let rows: [[String: Any]] = open.flatMap { workspace in workspace.tabs.map { tab in var row = tab.state; row["windowID"] = workspace.id.uuidString; return row } }
        let windowRows: [[String: Any]] = open.map { workspace in
            windows[workspace.id]?.minSize = NSSize(width: workspace.sidebarVisible ? 900 : 540, height: workspace.sidebarVisible ? 730 : 390)
            windows[workspace.id]?.title = "\(baseTitle) · \(workspace.current.selectedAccount.name) · Terminal \(workspace.current.number)"
            let window = windows[workspace.id]
            let frame = window?.frame ?? .zero
            return ["id": workspace.id.uuidString, "selectedTab": workspace.selectedID?.uuidString ?? "", "sidebarVisible": workspace.sidebarVisible, "tabs": workspace.tabs.map { $0.id.uuidString }, "frame": [frame.minX, frame.minY, frame.width, frame.height], "minimized": window?.isMiniaturized ?? false]
        }
        var state = activeWorkspace?.current.state ?? [:]
        state["tabs"] = rows; state["windows"] = windowRows
        state["selectedTab"] = activeWorkspace?.selectedID?.uuidString ?? ""
        state["activeWindow"] = activeID?.uuidString ?? ""
        state["appearance"] = appearance.rawValue
        var writes: [(String, Any)] = [(".desktop-state.json", state)]
        if !terminating { writes += [(".desktop-tabs.json", rows), (".desktop-windows.json", windowRows)] }
        for (name, value) in writes {
            guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.prettyPrinted, .sortedKeys]) else { continue }
            guard lastWrittenState[name] != data else { continue }
            let url = profiles.appendingPathComponent(name)
            do {
                try data.write(to: url, options: .atomic)
                try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: url.path)
                lastWrittenState[name] = data
            } catch { NSLog("Could not save %@: %@", name, error.localizedDescription) }
        }
        let counts = Dictionary(grouping: allTabs.filter(\.running), by: \.selected).mapValues(\.count)
        if counts != lastAccountCounts {
            lastAccountCounts = counts
            for workspace in open { workspace.objectWillChange.send() }
        }
        if terminating && !terminationReplySent && allTabs.allSatisfy({ !$0.running && !$0.busy }) {
            terminationReplySent = true
            DispatchQueue.main.async { NSApp.reply(toApplicationShouldTerminate: true) }
        }
    }

    func windowDidBecomeKey(_ notification: Notification) { saveAll() }
    func windowDidMiniaturize(_ notification: Notification) { saveAll() }
    func windowDidDeminiaturize(_ notification: Notification) { saveAll() }

    func windowWillClose(_ notification: Notification) {
        guard !terminating, let window = notification.object as? NSWindow, let raw = window.identifier?.rawValue, let id = UUID(uuidString: raw), let workspace = workspaces[id] else { return }
        window.contentView = nil
        windows.removeValue(forKey: id); windowOrder.removeAll { $0 == id }
        workspace.stopAll()
        saveAll()
    }

    func moveTerminal(from id: UUID) {
        guard let workspace = workspaces[id], !workspace.current.busy else { return }
        let wasLast = workspace.tabs.count == 1
        let tab = workspace.detachCurrent()
        createWindow(initialTab: tab)
        if wasLast { windows[id]?.performClose(nil) }
        DispatchQueue.main.async { tab.terminal.window?.makeFirstResponder(tab.terminal) }
        saveAll()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        if let id = activeID, let window = windows[id] {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        } else { createWindow() }
        return true
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        saveAll()
        guard allTabs.contains(where: { $0.running || $0.busy }) else { return .terminateNow }
        terminating = true
        for workspace in Array(workspaces.values) { workspace.stopAll() }
        return .terminateLater
    }
    @objc func newTerminal() { if let workspace = activeWorkspace { workspace.add() } else { createWindow(launch: true) } }
    @objc func attachFiles() { activeWorkspace?.current.chooseAttachments() }
    @objc func showFileAccess() {
        let alert = NSAlert()
        alert.messageText = "macOS file access"
        alert.informativeText = "Permission prompts inside Claude, Codex and Grok follow the Skip permission prompts switch in the sidebar. macOS separately protects Desktop, Documents, and Downloads. You can allow its folder prompts, or enable Claude Chooser in Privacy & Security → Full Disk Access for broader access. Choose the app in your Applications folder, then restart it. Future local updates retain this app’s signing identity.\n\nAttach Files, image paste, and file drops store private copies locally so Claude can keep reading your attachments. The app cannot approve macOS privacy requests for you."
        alert.addButton(withTitle: "Open System Settings")
        alert.addButton(withTitle: "Close")
        if alert.runModal() == .alertFirstButtonReturn,
           let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_AllFiles") {
            NSWorkspace.shared.open(url)
        }
    }
    @objc func newTerminalWindow() { createWindow(profile: activeWorkspace?.current.selected ?? AppDefaults.profile, launch: true) }
    @objc func closeTerminal() { if let workspace = activeWorkspace { workspace.close(workspace.current) } }
    @objc func moveTerminalToWindow() { if let id = activeID { moveTerminal(from: id) } }
    @objc func toggleSidebar() { if let workspace = activeWorkspace { workspace.sidebarVisible.toggle(); workspace.save() } }
    @objc func newWindowOnAccount(_ sender: NSMenuItem) { createWindow(profile: sender.representedObject as? String ?? AppDefaults.profile, launch: true) }

    func reconnect(_ account: Account, in windowID: UUID) {
        guard let workspace = workspaces[windowID] else { return }
        let tab = ChooserStore(number: nextNumber(), profile: account.id)
        workspace.attach(tab); workspace.selectedID = tab.id
        tab.startTerminal(resume: nil, login: true)
        saveAll()
    }

    func addAccount(_ tool: AgentTool, in windowID: UUID) {
        guard let workspace = workspaces[windowID],
              let request = AccountRegistry.promptForNewAccount(tool, existing: AccountRegistry.shared.accounts) else { return }
        let tab = ChooserStore(number: nextNumber(), profile: request.id)
        workspace.attach(tab); workspace.selectedID = tab.id
        tab.startTerminal(resume: nil, command: request.arguments)
        saveAll()
    }

    @objc func tileWindows() {
        guard let screen = NSApp.keyWindow?.screen ?? NSScreen.main else { return }
        let visible = windowOrder.compactMap { windows[$0] }
        guard !visible.isEmpty else { return }
        let area = screen.visibleFrame.insetBy(dx: 6, dy: 6)
        let desired = visible.count == 2 ? 2 : Int(ceil(sqrt(Double(visible.count))))
        let columns = max(1, min(desired, Int(area.width / 540)))
        let rows = Int(ceil(Double(visible.count) / Double(columns)))
        for (index, window) in visible.enumerated() {
            if let raw = window.identifier?.rawValue, let id = UUID(uuidString: raw) { workspaces[id]?.sidebarVisible = false }
            window.minSize = NSSize(width: 540, height: 390)
            let width = area.width / Double(columns), height = area.height / Double(rows)
            let rect = NSRect(x: area.minX + Double(index % columns) * width, y: area.maxY - Double(index / columns + 1) * height, width: width - 6, height: height - 6)
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.setFrame(rect, display: true, animate: false)
            window.orderFront(nil)
        }
        saveAll()
    }

    func applicationDockMenu(_ sender: NSApplication) -> NSMenu? {
        let menu = NSMenu()
        menu.addItem(withTitle: "New Terminal Window", action: #selector(newTerminalWindow), keyEquivalent: "").target = self
        menu.addItem(.separator())
        for account in AccountRegistry.shared.accounts {
            let item = menu.addItem(withTitle: "New window on \(account.name)", action: #selector(newWindowOnAccount(_:)), keyEquivalent: "")
            item.target = self; item.representedObject = account.id
        }
        return menu
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}

MainActor.assumeIsolated {
    let app = NSApplication.shared
    let delegate = AppDelegate()
    app.setActivationPolicy(.regular)
    app.delegate = delegate
    withExtendedLifetime(delegate) { app.run() }
}
