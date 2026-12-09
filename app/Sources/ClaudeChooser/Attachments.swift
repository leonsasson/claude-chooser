import AppKit
import SwiftTerm

@MainActor final class ChooserTerminalView: LocalProcessTerminalView {
    var onAttachment: ((AttachmentPayload) -> Void)?
    var acceptsAttachments: (() -> Bool)?

    func enableAttachments() {
        registerForDraggedTypes([.fileURL, .png, .tiff])
    }


    override func paste(_ sender: Any) {
        if let payload = AttachmentImporter.clipboardPayload(from: .general) {
            guard acceptsAttachments?() == true else { NSSound.beep(); return }
            onAttachment?(payload)
        } else { super.paste(sender) }
    }

    override func draggingEntered(_ sender: NSDraggingInfo) -> NSDragOperation {
        guard acceptsAttachments?() == true,
              sender.draggingPasteboard.availableType(from: [.fileURL, .png, .tiff]) != nil else { return [] }
        return .copy
    }

    override func performDragOperation(_ sender: NSDraggingInfo) -> Bool {
        guard acceptsAttachments?() == true, let payload = AttachmentImporter.clipboardPayload(from: sender.draggingPasteboard) else { return false }
        onAttachment?(payload)
        return true
    }

    func insertAttachmentPaths(_ urls: [URL]) {
        send(txt: "\u{1b}[200~" + AttachmentImporter.promptText(for: urls) + "\u{1b}[201~")
    }
}
