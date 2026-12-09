#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p .build
swiftc -O Sources/ClaudeChooser/AttachmentImporter.swift Checks/main.swift -o .build/attachment-checks
.build/attachment-checks
