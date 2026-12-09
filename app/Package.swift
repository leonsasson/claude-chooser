// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "ClaudeChooser",
    platforms: [.macOS(.v14)],
    dependencies: [.package(url: "https://github.com/migueldeicaza/SwiftTerm", exact: "1.99.6")],
    targets: [.executableTarget(name: "ClaudeChooser", dependencies: [
        .product(name: "SwiftTerm", package: "SwiftTerm")
    ])],
    swiftLanguageModes: [.v5]
)
