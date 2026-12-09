import AppKit
import Foundation

/// Test-only remote control. Active only in builds made with
/// `install.py --test-home DIR`: the app reads DIR/.qa/command.json, runs it and
/// writes DIR/.qa/result.json. A normal install never reads these files.
@MainActor final class QAHooks {
    weak var delegate: AppDelegate?
    var timer: Timer?
    let folder: URL

    init?(delegate: AppDelegate) {
        guard Bundle.main.object(forInfoDictionaryKey: "CCSChooserTestHome") is String else { return nil }
        self.delegate = delegate
        folder = AppPaths.home.appendingPathComponent(".qa")
        try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
        timer = Timer.scheduledTimer(withTimeInterval: 0.3, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
    }

    func poll() {
        let command = folder.appendingPathComponent("command.json")
        guard let data = try? Data(contentsOf: command),
              let value = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return }
        try? FileManager.default.removeItem(at: command)
        var result: [String: Any] = ["id": value["id"] ?? "", "ok": true]
        if let error = run(value) { result["ok"] = false; result["error"] = error }
        result["tabs"] = delegate?.allTabs.map { tab in
            ["number": tab.number, "profile": tab.selected, "tool": tab.tool.rawValue, "running": tab.running, "busy": tab.busy,
             "session": tab.sessionID ?? "", "toolSessions": tab.toolSessions, "status": tab.status] as [String: Any]
        } ?? []
        result["windows"] = NSApp.windows.filter(\.isVisible).map { ["number": $0.windowNumber, "title": $0.title] }
        result["accounts"] = AccountRegistry.shared.accounts.map(\.id)
        if let out = try? JSONSerialization.data(withJSONObject: result, options: [.prettyPrinted, .sortedKeys]) {
            try? out.write(to: folder.appendingPathComponent("result.json"), options: .atomic)
        }
    }

    func run(_ command: [String: Any]) -> String? {
        guard let delegate, let workspace = delegate.activeWorkspace ?? delegate.workspaces.values.first else { return "no window" }
        let store = workspace.current
        switch command["action"] as? String ?? "" {
        case "select":
            let id = command["account"] as? String ?? ""
            store.select(AccountRegistry.shared.account(id))
        case "open": store.openClaude()
        case "stop": store.stop()
        case "newTab": workspace.add(profile: command["account"] as? String)
        case "selectTab":
            let number = command["number"] as? Int ?? 0
            guard let tab = workspace.tabs.first(where: { $0.number == number }) else { return "no tab \(number)" }
            workspace.selectedID = tab.id; workspace.save()
        case "type":
            guard store.running else { return "terminal not running" }
            store.terminal.send(txt: command["text"] as? String ?? "")
        case "sidebar":
            workspace.sidebarVisible = command["visible"] as? Bool ?? true; workspace.save()
        case "appearance":
            workspace.appearance = AppAppearance(rawValue: command["mode"] as? String ?? "system") ?? .system
        case "frame":
            guard let window = NSApp.keyWindow ?? NSApp.windows.first(where: \.isVisible),
                  let frame = command["frame"] as? [Double], frame.count == 4 else { return "no frame" }
            window.setFrame(NSRect(x: frame[0], y: frame[1], width: frame[2], height: frame[3]), display: true)
        case "refresh": AccountRegistry.shared.refresh()
        case "addAccount":
            // Same as Manage accounts → Add … Account, without the name prompt.
            let tool = AgentTool(rawValue: command["tool"] as? String ?? "") ?? .claude
            let name = command["name"] as? String ?? "new"
            let id = tool == .claude ? name : "\(tool.rawValue):\(name)"
            var arguments = ["add", id]
            if let email = command["email"] as? String { arguments += ["--email", email] }
            let tab = ChooserStore(number: delegate.nextNumber(), profile: id)
            workspace.attach(tab); workspace.selectedID = tab.id
            tab.startTerminal(resume: nil, command: arguments)
        case "snapshot":
            // Renders the window's own views, so no screen-recording permission is needed.
            guard let window = NSApp.keyWindow ?? NSApp.windows.first(where: \.isVisible), let view = window.contentView,
                  let rep = view.bitmapImageRepForCachingDisplay(in: view.bounds) else { return "no window" }
            view.cacheDisplay(in: view.bounds, to: rep)
            guard let png = rep.representation(using: .png, properties: [:]) else { return "encode failed" }
            do { try png.write(to: URL(fileURLWithPath: command["path"] as? String ?? "/dev/null")) } catch { return error.localizedDescription }
        case "text":
            let data = store.terminal.getBufferAsData()
            try? data.write(to: folder.appendingPathComponent("terminal.txt"))
        case "state": break
        default: return "unknown action"
        }
        return nil
    }
}
