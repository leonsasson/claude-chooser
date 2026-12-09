import AppKit
import Darwin

enum AttachmentPayload: Sendable {
    case files([URL])
    case image(Data, String)
}

enum AttachmentError: LocalizedError {
    case invalid(String)
    var errorDescription: String? {
        switch self { case .invalid(let message): return message }
    }
}

enum AttachmentImporter {
    static let maximumBytes = 100 * 1024 * 1024

    static func prepare(_ payload: AttachmentPayload, home: URL) throws -> [URL] {
        let manager = FileManager.default
        let root = home.appendingPathComponent("Library/Application Support/Claude Chooser/Attachments", isDirectory: true)
        let batch = root.appendingPathComponent(UUID().uuidString.lowercased(), isDirectory: true)
        try manager.createDirectory(at: batch, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        try manager.setAttributes([.posixPermissions: 0o700], ofItemAtPath: root.path)
        do {
            switch payload {
            case .files(let files):
                guard !files.isEmpty, files.count <= 32 else { throw AttachmentError.invalid("Choose between 1 and 32 files.") }
                var imported: [URL] = []
                for (index, original) in files.enumerated() {
                    let access = original.startAccessingSecurityScopedResource()
                    defer { if access { original.stopAccessingSecurityScopedResource() } }
                    let source = original.resolvingSymlinksInPath()
                    var metadata = stat()
                    guard source.withUnsafeFileSystemRepresentation({ stat($0!, &metadata) }) == 0 else {
                        throw AttachmentError.invalid("Cannot read \(original.lastPathComponent). Choose it with Attach Files to grant access.")
                    }
                    // Do not block a filesystem worker indefinitely on an iCloud placeholder.
                    guard metadata.st_flags & 0x40000000 == 0 else {
                        throw AttachmentError.invalid("\(original.lastPathComponent) is stored in iCloud. Download it in Finder, then attach it again.")
                    }
                    guard metadata.st_mode & S_IFMT == S_IFREG else { throw AttachmentError.invalid("Choose files, rather than folders: \(original.lastPathComponent)") }
                    guard metadata.st_size <= maximumBytes else { throw AttachmentError.invalid("\(original.lastPathComponent) is larger than 100 MB.") }
                    let name = original.lastPathComponent.unicodeScalars.map { CharacterSet.controlCharacters.contains($0) ? "_" : String($0) }.joined()
                    let destination = batch.appendingPathComponent("\(index + 1)-\(name)")
                    try manager.copyItem(at: source, to: destination)
                    try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destination.path)
                    imported.append(destination)
                }
                return imported
            case .image(let bytes, let type):
                guard bytes.count <= maximumBytes else { throw AttachmentError.invalid("The clipboard image is larger than 100 MB.") }
                guard let image = NSBitmapImageRep(data: bytes), image.pixelsWide > 0, image.pixelsHigh > 0,
                      Double(image.pixelsWide) * Double(image.pixelsHigh) <= 40_000_000,
                      let png = image.representation(using: .png, properties: [:]) else {
                    throw AttachmentError.invalid("The clipboard does not contain a supported image (\(type)).")
                }
                let destination = batch.appendingPathComponent("Clipboard.png")
                try png.write(to: destination, options: .atomic)
                try manager.setAttributes([.posixPermissions: 0o600], ofItemAtPath: destination.path)
                return [destination]
            }
        } catch {
            try? manager.removeItem(at: batch)
            throw error
        }
    }

    static func promptText(for urls: [URL]) -> String {
        // Quoting preserves spaces and apostrophes. Bracketed paste below prevents
        // file names from being interpreted as keypresses or a submitted prompt.
        urls.map { "'" + $0.path.replacingOccurrences(of: "'", with: "'\\''") + "'" }.joined(separator: " ") + " "
    }
    @MainActor
    static func clipboardPayload(from pasteboard: NSPasteboard) -> AttachmentPayload? {
        if let files = pasteboard.readObjects(forClasses: [NSURL.self], options: [.urlReadingFileURLsOnly: true]) as? [URL], !files.isEmpty {
            return .files(files)
        }
        for type in [NSPasteboard.PasteboardType.png, .tiff] {
            if let data = pasteboard.data(forType: type) { return .image(data, type.rawValue) }
        }
        return nil
    }

}

