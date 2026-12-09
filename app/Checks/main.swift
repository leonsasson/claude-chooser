import AppKit

func check(_ condition: @autoclosure () -> Bool, _ message: String) throws {
    if !condition() { throw AttachmentError.invalid("Regression: \(message)") }
}

func runChecks() throws {
    let manager = FileManager.default
    let home = manager.temporaryDirectory.appendingPathComponent(UUID().uuidString)
    try manager.createDirectory(at: home, withIntermediateDirectories: true)
    defer { try? manager.removeItem(at: home) }
    let source = home.appendingPathComponent("customer's file\nreport.txt")
    try Data("unchanged contents".utf8).write(to: source)
    let urls = try AttachmentImporter.prepare(.files([source, source]), home: home)
    try check(urls.count == 2 && urls[0] != urls[1], "duplicate file names collide")
    try manager.removeItem(at: source)
    for url in urls {
        let contents = try String(contentsOf: url, encoding: .utf8)
        try check(contents == "unchanged contents", "attachment must outlive original")
        let permissions = try manager.attributesOfItem(atPath: url.path)[.posixPermissions] as? NSNumber
        try check(permissions?.intValue == 0o600, "attachment must stay private")
    }
    let prompt = AttachmentImporter.promptText(for: urls)
    try check(!prompt.contains("\n") && !prompt.contains("\u{1b}"), "file name can inject input")
    try check(prompt.contains("'\\''"), "apostrophes must be quoted")
    guard let bitmap = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 2, pixelsHigh: 2,
        bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB,
        bytesPerRow: 0, bitsPerPixel: 0), let data = bitmap.representation(using: .png, properties: [:]) else {
        throw AttachmentError.invalid("Cannot prepare test image")
    }
    let images = try AttachmentImporter.prepare(.image(data, "png"), home: home)
    let saved = NSBitmapImageRep(data: try Data(contentsOf: images[0]))
    try check(saved?.pixelsWide == 2 && saved?.pixelsHigh == 2, "clipboard image is corrupted")
    try check(images[0].path.contains("/Library/Application Support/Claude Chooser/Attachments/"), "attachment depends on a protected folder")
    let large = home.appendingPathComponent("large.dat")
    manager.createFile(atPath: large.path, contents: nil)
    let handle = try FileHandle(forWritingTo: large)
    try handle.truncate(atOffset: UInt64(AttachmentImporter.maximumBytes + 1))
    try handle.close()
    let root = home.appendingPathComponent("Library/Application Support/Claude Chooser/Attachments")
    let before = try manager.contentsOfDirectory(atPath: root.path).sorted()
    for payload in [AttachmentPayload.files([home]), .files([large]), .files([home.appendingPathComponent("missing")]), .image(Data("bad".utf8), "png")] {
        do {
            _ = try AttachmentImporter.prepare(payload, home: home)
            throw AttachmentError.invalid("Regression: invalid attachment was accepted")
        } catch {
            if error.localizedDescription.hasPrefix("Regression:") { throw error }
        }
    }
    let after = try manager.contentsOfDirectory(atPath: root.path).sorted()
    try check(before == after, "failed attachment leaves partial copies")
    try MainActor.assumeIsolated {
        let clipboard = NSPasteboard.withUniqueName()
        defer { clipboard.releaseGlobally() }
        let file = home.appendingPathComponent("photo.png")
        clipboard.writeObjects([file as NSURL])
        clipboard.addTypes([.png], owner: nil)
        clipboard.setData(data, forType: .png)
        guard case .files(let files) = AttachmentImporter.clipboardPayload(from: clipboard), files == [file] else {
            throw AttachmentError.invalid("Regression: Finder preview overrides the actual file")
        }
        clipboard.clearContents()
        clipboard.setString("ordinary text", forType: .string)
        try check(AttachmentImporter.clipboardPayload(from: clipboard) == nil, "text paste changed")
        clipboard.clearContents()
        clipboard.setData(data, forType: .png)
        guard case .image = AttachmentImporter.clipboardPayload(from: clipboard) else {
            throw AttachmentError.invalid("Regression: clipboard image not recognized")
        }
    }
    print("Attachment checks passed: durable copies, private modes, quoting, PNG round-trip, invalid-file cleanup, Finder file priority, and text/image clipboard handling.")
}

do { try runChecks() }
catch { fputs(error.localizedDescription + "\n", stderr); exit(1) }
