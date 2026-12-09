#!/usr/bin/env python3
"""Merge shared Claude configuration without moving Claude account credentials."""
import copy
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unicodedata

PROJECT_FIELDS = (
    'enabledMcpjsonServers', 'disabledMcpjsonServers', 'enableAllProjectMcpServers',
    'hasTrustDialogAccepted', 'hasClaudeMdExternalIncludesApproved', 'allowedTools',
)
PROJECT_DEFAULTS = dict(allowedTools=[], mcpContextUris=[], mcpServers={},
                        enabledMcpjsonServers=[], disabledMcpjsonServers=[],
                        hasTrustDialogAccepted=False,
                        hasClaudeMdExternalIncludesApproved=False,
                        hasClaudeMdExternalIncludesWarningShown=False)
MISSING = object()


def read_json(file):
    if not file.exists():
        return {}
    value = json.loads(file.read_text())
    if not isinstance(value, dict):
        raise ValueError('expected a JSON object in ' + str(file))
    return value


def atomic_json(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='.' + file.name + '.', dir=str(file.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump(data, stream, indent=2, ensure_ascii=False)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, file)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def flatten(doc):
    flat = {}
    for name, server in (doc.get('mcpServers') or {}).items():
        flat[json.dumps(['user', name])] = server
    for folder, project in (doc.get('projects') or {}).items():
        for name, server in (project.get('mcpServers') or {}).items():
            flat[json.dumps(['project', folder, 'mcpServers', name])] = server
        for field in PROJECT_FIELDS:
            if field in project:
                flat[json.dumps(['project', folder, field])] = project[field]
    return flat


def apply_shared(doc, merged, previous):
    result = copy.deepcopy(doc)
    # Only remove managed keys. All account-specific and unrelated state survives.
    for key in set(previous) | set(flatten(doc)):
        if key in merged:
            continue
        parts = json.loads(key)
        if parts[0] == 'user':
            (result.get('mcpServers') or {}).pop(parts[1], None)
        else:
            project = (result.get('projects') or {}).get(parts[1], {})
            if len(parts) == 4:
                (project.get('mcpServers') or {}).pop(parts[3], None)
            else:
                project.pop(parts[2], None)
    for key, value in merged.items():
        parts = json.loads(key)
        if parts[0] == 'user':
            if result.get('mcpServers') is None:
                result['mcpServers'] = {}
            result.setdefault('mcpServers', {})[parts[1]] = copy.deepcopy(value)
        else:
            if result.get('projects') is None:
                result['projects'] = {}
            project = result.setdefault('projects', {}).setdefault(
                parts[1], copy.deepcopy(PROJECT_DEFAULTS))
            if len(parts) == 4:
                if project.get('mcpServers') is None:
                    project['mcpServers'] = {}
                project.setdefault('mcpServers', {})[parts[3]] = copy.deepcopy(value)
            else:
                project[parts[2]] = copy.deepcopy(value)
    return result


def merge_configs(records, snapshot):
    baseline = snapshot.get('values', {})
    merged = copy.deepcopy(baseline)
    members = set(snapshot.get('members', []))
    for name, file, doc in sorted(records, key=lambda r: (
            r[1].stat().st_mtime_ns if r[1].exists() else 0, r[0])):
        flat = flatten(doc)
        if name not in members:
            for key, value in flat.items():
                merged.setdefault(key, value)
        else:
            for key in set(baseline) | set(flat):
                if flat.get(key, MISSING) != baseline.get(key, MISSING):
                    if key in flat:
                        merged[key] = flat[key]
                    else:
                        merged.pop(key, None)
    return merged


def service_name(name, config):
    suffix = '' if name == 'default' else '-' + hashlib.sha256(
        unicodedata.normalize('NFC', str(config.absolute())).encode()).hexdigest()[:8]
    return 'Claude Code-credentials' + suffix


class Credentials:
    def __init__(self, name, config):
        self.file = config / '.credentials.json'
        self.service = service_name(name, config)
        self.user = os.environ.get('USER') or getpass.getuser()
        self.keychain = sys.platform == 'darwin' and os.environ.get(
            'CCS_CREDENTIAL_BACKEND') != 'file'
        self.last_source = None

    def read(self):
        if self.keychain:
            proc = subprocess.run(['security', 'find-generic-password', '-a',
                                   self.user, '-w', '-s', self.service],
                                  capture_output=True, timeout=10)
            if proc.returncode == 0:
                self.last_source = 'keychain'
                return json.loads(proc.stdout)
            if proc.returncode != 44:
                raise RuntimeError('Keychain is unavailable; sync stopped without changing credentials')
        if self.file.exists():
            self.last_source = 'file'
            return read_json(self.file)
        return None

    def write(self, data):
        if self.last_source == 'file':
            atomic_json(self.file, data)
            return
        encoded = json.dumps(data, separators=(',', ':')).encode().hex()
        command = 'add-generic-password -U -a "{}" -s "{}" -X "{}"\n'.format(
            self.user.replace('"', '\\"'), self.service, encoded)
        if len(command) <= 4032:
            proc = subprocess.run(['security', '-i'], input=command.encode(),
                                  capture_output=True, timeout=10)
        else:
            # This is the same large-payload fallback used by Claude Code itself.
            proc = subprocess.run(['security', 'add-generic-password', '-U',
                                   '-a', self.user, '-s', self.service, '-X', encoded],
                                  capture_output=True, timeout=10)
        if proc.returncode:
            raise RuntimeError('Keychain rejected the MCP credential update')


def expiration(entry):
    try:
        return float(entry.get('expiresAt', 0)) if isinstance(entry, dict) else 0
    except (TypeError, ValueError):
        return 0


def sync_credentials(profiles):
    stores, oauth, clients = [], {}, {}
    for name, config in profiles:
        store = Credentials(name, config)
        data = store.read()
        if data is None or not data.get('claudeAiOauth'):
            continue
        stores.append(store)
        for key, entry in (data.get('mcpOAuth') or {}).items():
            if key not in oauth or expiration(entry) > expiration(oauth[key]):
                oauth[key] = entry
        clients.update(data.get('mcpOAuthClientConfig') or {})
    for store in stores:
        # Re-read just before writing so a concurrent login/refresh is retained.
        latest = store.read()
        if latest is None:
            continue
        revised = copy.deepcopy(latest)
        for key, entry in oauth.items():
            current = revised.setdefault('mcpOAuth', {}).get(key)
            if current is None or expiration(entry) > expiration(current):
                revised['mcpOAuth'][key] = copy.deepcopy(entry)
        if clients:
            revised['mcpOAuthClientConfig'] = dict(clients, **(
                latest.get('mcpOAuthClientConfig') or {}))
        if revised != latest:
            assert revised.get('claudeAiOauth') == latest.get('claudeAiOauth')
            store.write(revised)


def sync_shared_plugins(home, root, base):
    """Expose the main account's already-cached skills/plugins to alias launches."""
    identity = read_json(home / '.claude.json').get('oauthAccount') or {}
    organization, account = identity.get('organizationUuid'), identity.get('accountUuid')
    paths = []
    if organization and account:
        bucket = organization + '_' + account
        plugins = base / 'plugins' / 'synced' / bucket
        manifest = read_json(plugins / 'manifest.json')
        for entry in manifest.get('plugins', []):
            name = entry.get('name', '')
            if not name or Path(name).name != name:
                continue
            path = plugins / name
            if (path / '.claude-plugin/plugin.json').is_file():
                info = read_json(path / '.claude-plugin/plugin.json')
                plugin_name = info.get('name', name)
                if not plugin_name or Path(plugin_name).name != plugin_name:
                    continue
                wrapper = root / '.shared-plugins' / plugin_name
                atomic_json(wrapper / '.claude-plugin/plugin.json', {
                    'name': plugin_name, 'version': info.get('version', '1.0.0'),
                    'description': info.get('description', 'Shared existing Claude skills.')})
                # Share skill resources, not cloud-account MCP auth declarations
                # or startup hooks. Those still belong to their source account.
                for source in path.iterdir():
                    if source.name in ('.claude-plugin', '.mcp.json', '.lsp.json', 'hooks'):
                        continue
                    link = wrapper / source.name
                    if link.is_symlink() and link.resolve() != source.resolve():
                        link.unlink()
                    if not link.exists():
                        link.symlink_to(source, target_is_directory=source.is_dir())
                paths.append(str(wrapper))
        skills = base / 'skills' / 'synced' / bucket
        if (skills / 'manifest.json').is_file():
            wrapper = root / '.shared-plugins/anthropic-skills'
            atomic_json(wrapper / '.claude-plugin/plugin.json', {
                'name': 'anthropic-skills', 'version': '1.0.0',
                'description': 'Existing shared Claude skills from the main account cache.'})
            link = wrapper / 'skills'
            if link.is_symlink() and link.resolve() != skills.resolve():
                link.unlink()
            if not link.exists():
                link.symlink_to(skills, target_is_directory=True)
            paths.append(str(wrapper))
    # A path-only list; never contains credentials or Claude account tokens.
    atomic_json(root / '.shared-plugin-dirs.json', paths)
    target = root / '.shared-plugin-dirs'
    fd, temporary = tempfile.mkstemp(prefix='.shared-plugin-dirs.', dir=str(root))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(''.join(path + '\n' for path in paths))
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def sync_all(home=None):
    home = Path(home or os.environ['HOME'])
    root = Path(os.environ.get('CCS_HOME', str(home / '.claude-profiles')))
    base = Path(os.environ.get('CCS_BASE_DIR', str(home / '.claude')))
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    with (root / '.sync.lock').open('a') as lock:
        os.chmod(root / '.sync.lock', 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        sync_shared_plugins(home, root, base)
        profiles = [('default', base)] + [(d.name, d) for d in sorted(root.iterdir())
                    if d.is_dir() and not d.name.startswith('.')]
        state_file = root / '.sync-state.json'
        snapshot = read_json(state_file)
        for attempt in range(3):
            records = [(name, home / '.claude.json' if name == 'default'
                        else config / '.claude.json', None) for name, config in profiles]
            records = [(n, f, read_json(f)) for n, f, _ in records]
            merged = merge_configs(records, snapshot)
            if any(read_json(file) != doc for _, file, doc in records):
                continue
            for _, file, doc in records:
                result = apply_shared(doc, merged, snapshot.get('values', {}))
                if result != doc:
                    if read_json(file) != doc:
                        break
                    atomic_json(file, result)
            else:
                state = {'version': 1, 'members': [n for n, _ in profiles], 'values': merged}
                if state != snapshot:
                    atomic_json(state_file, state)
                sync_credentials(profiles)
                return len(profiles)
        raise RuntimeError('Claude configuration kept changing; retry ccs sync')


if __name__ == '__main__':
    try:
        count = sync_all()
        if '--quiet' not in sys.argv:
            print('Synced MCP configuration and logins across {} profiles.'.format(count))
    except Exception as exc:
        # Do not include JSON bodies, credential values, or subprocess output.
        print('ccs sync: ' + (str(exc) if isinstance(exc, RuntimeError)
                            else type(exc).__name__ + '; no invalid JSON was overwritten'), file=sys.stderr)
        sys.exit(1)
