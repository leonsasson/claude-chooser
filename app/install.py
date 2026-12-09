#!/usr/bin/env python3
"""Build Claude Chooser and install it with its ccs command-line helpers.

    python3 app/install.py                 # ~/Applications/Claude Chooser.app + ~/.local/bin/ccs
    python3 app/install.py --adhoc         # skip the persistent signing identity
    python3 app/install.py --app-path /tmp/QA.app --test-home /tmp/qa-home --no-cli --adhoc

Nothing here signs in, changes an account, or starts a conversation.
"""
from pathlib import Path
from datetime import datetime
import argparse
import plistlib
import shutil
import subprocess
import sys
import time

VERSION, BUILD = '2.0.0', '8'
DEFAULT_BUNDLE_ID = 'io.github.claude-chooser'
registry = Path('/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister')
app = Path(__file__).resolve().parent
root = app.parent
CLI_FILES = ['ccs_accounts.py', 'ccs_agents.py', 'ccs_sync.py', 'ccs_terminal.py', 'ccs_union.jq', 'ccs_apply_union.jq']


def install_cli(home):
    library = home / '.local/lib/ccs'
    library.mkdir(parents=True, exist_ok=True)
    (home / '.local/bin').mkdir(parents=True, exist_ok=True)
    targets = [(root / 'cli' / name, library / name) for name in CLI_FILES]
    targets.append((root / 'cli/ccs', home / '.local/bin/ccs'))
    for source, target in targets:
        temporary = target.with_name(target.name + '.installing')
        shutil.copy2(source, temporary)
        temporary.chmod(0o755)
        temporary.replace(target)


def bundle_id(destination):
    """Keep an existing install's identifier so macOS privacy grants and preferences survive."""
    try:
        with (destination / 'Contents/Info.plist').open('rb') as stream:
            return plistlib.load(stream)['CFBundleIdentifier']
    except (OSError, KeyError, plistlib.InvalidFileException):
        return DEFAULT_BUNDLE_ID


def build_icon(build):
    iconset = build / 'AppIcon.iconset'
    iconset.mkdir(parents=True, exist_ok=True)
    for point_size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            pixels = point_size * scale
            suffix = '@2x' if scale == 2 else ''
            subprocess.run(['sips', '-z', str(pixels), str(pixels), str(root / 'assets/icon.png'),
                            '--out', str(iconset / f'icon_{point_size}x{point_size}{suffix}.png')],
                           check=True, stdout=subprocess.DEVNULL)
    icon = build / 'AppIcon.icns'
    subprocess.run(['iconutil', '-c', 'icns', str(iconset), '-o', str(icon)], check=True)
    return icon


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--app-path', type=Path, default=Path.home() / 'Applications' / 'Claude Chooser.app')
    parser.add_argument('--test-home', help='run the app against this folder instead of your home (for testing)')
    parser.add_argument('--no-cli', action='store_true', help='do not install ccs (into ~/.local, or into --test-home)')
    parser.add_argument('--adhoc', action='store_true', help='ad-hoc signature instead of the persistent local identity')
    options = parser.parse_args()
    destination = options.app_path.expanduser().resolve()
    staging = destination.with_name(destination.stem + '.build.app')

    subprocess.run(['swift', 'build', '-c', 'release', '--product', 'ClaudeChooser'], cwd=app, check=True)
    if not options.no_cli:
        install_cli(Path(options.test_home).expanduser().resolve() if options.test_home else Path.home())
    icon = build_icon(app / '.build')
    if staging.exists():
        shutil.rmtree(staging)
    contents = staging / 'Contents'
    (contents / 'MacOS').mkdir(parents=True)
    (contents / 'Resources').mkdir()
    shutil.copy2(app / '.build/release/ClaudeChooser', contents / 'MacOS/ClaudeChooser')
    shutil.copy2(icon, contents / 'Resources/AppIcon.icns')
    license_file = app / '.build/checkouts/SwiftTerm/LICENSE'
    if license_file.exists():
        shutil.copy2(license_file, contents / 'Resources/SwiftTerm-LICENSE')
    shutil.copy2(root / 'LICENSE', contents / 'Resources/LICENSE')
    name = destination.stem
    info = {
        'CFBundleName': name, 'CFBundleDisplayName': name,
        'CFBundleIdentifier': bundle_id(destination) if not options.test_home else DEFAULT_BUNDLE_ID + '.qa',
        'CFBundleExecutable': 'ClaudeChooser',
        'CFBundlePackageType': 'APPL', 'CFBundleIconFile': 'AppIcon.icns',
        'CFBundleShortVersionString': VERSION, 'CFBundleVersion': BUILD,
        'LSMinimumSystemVersion': '14.0', 'NSHighResolutionCapable': True,
        'NSDesktopFolderUsageDescription': 'Your coding agents can read and edit files you work on here.',
        'NSDocumentsFolderUsageDescription': 'Your coding agents can read and edit files you work on here.',
        'NSDownloadsFolderUsageDescription': 'Your coding agents can read and edit files you work on here.',
        'NSHumanReadableCopyright': 'MIT License. Not affiliated with Anthropic, OpenAI or xAI.',
    }
    if options.test_home:
        info['CCSChooserTestHome'] = str(Path(options.test_home).expanduser().resolve())
    with (contents / 'Info.plist').open('wb') as stream:
        plistlib.dump(info, stream)
    if options.adhoc:
        subprocess.run(['codesign', '--force', '--deep', '--sign', '-', str(staging)], check=True)
    else:
        from sign_app import sign
        sign(staging)
    if destination.exists() and options.test_home:
        shutil.rmtree(destination)  # test builds are disposable
    if running(destination):
        # Replacing a running app's bundle can crash it (and every terminal in it).
        log = SUPPORT / 'update.log'
        log.parent.mkdir(parents=True, exist_ok=True)
        subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--swap', str(staging), str(destination)],
                         stdin=subprocess.DEVNULL, stdout=log.open('a'), stderr=subprocess.STDOUT, start_new_session=True)
        print(f'{destination.name} is open. The new version is ready and replaces it when you quit the app.')
        return
    swap(staging, destination)


SUPPORT = Path.home() / 'Library/Application Support/Claude Chooser'


def running(destination):
    executable = str(destination / 'Contents/MacOS/ClaudeChooser')
    result = subprocess.run(['pgrep', '-a', '-f', '-x', '.*' + executable.replace('.', '[.]')], capture_output=True)
    return result.returncode == 0


def swap(staging, destination):
    backup = SUPPORT / 'backups' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + destination.name)
    if destination.exists():
        backup.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([str(registry), '-u', str(destination)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        destination.rename(backup)
    try:
        staging.rename(destination)
    except Exception:
        if backup.exists():
            backup.rename(destination)
            subprocess.run([str(registry), '-f', str(destination)], check=False)
        raise
    subprocess.run([str(registry), '-f', str(destination)], check=True)
    print(destination, flush=True)
    if backup.exists():
        print('Previous version kept at', backup, flush=True)


def swap_when_quit(staging, destination):
    print(datetime.now().isoformat(timespec='seconds'), 'waiting for', destination.name, 'to quit', flush=True)
    while running(destination):
        time.sleep(5)
    if staging.exists():
        swap(staging, destination)


if __name__ == '__main__':
    if len(sys.argv) == 4 and sys.argv[1] == '--swap':
        swap_when_quit(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        main()
