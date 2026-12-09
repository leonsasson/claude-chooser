#!/usr/bin/env python3
"""Local account inventory and reversible removal for Claude Chooser.

Claude accounts keep their historic ids ("default", "work", ...). Codex and
Grok accounts use "codex:<name>" and "grok:<name>" (see ccs_agents.py).
Optional display labels live in ~/.claude-profiles/.labels.json:
    {"default": {"name": "Me", "plan": "Max"}, "codex:default": {"name": "Codex"}}
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ccs_agents  # noqa: E402

PLANS = {'claude_max': 'Max', 'claude_pro': 'Pro', 'claude_team': 'Team', 'claude_enterprise': 'Enterprise'}


def read(file):
    try:
        return json.loads(file.read_text())
    except (OSError, ValueError):
        return {}


class Accounts:
    def __init__(self, home=None):
        self.home = Path(home or Path.home())
        ccs_agents.HOME = self.home
        self.root = self.home / '.claude-profiles'
        self.removed = self.root / '.removed-accounts'

    def valid(self, name):
        return bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]*', name)) and name != 'default' and not name.endswith('.lock')

    def labels(self):
        value = read(self.root / '.labels.json')
        return value if isinstance(value, dict) else {}

    def claude_accounts(self, labels):
        names = ['default']
        if self.root.exists():
            names += sorted(p.name for p in self.root.iterdir()
                            if p.is_dir() and not p.is_symlink() and self.valid(p.name)
                            and ((p / '.claude.json').exists() or (p / '.expected-email').exists()))
        accounts = []
        for name in names:
            config = self.home / '.claude' if name == 'default' else self.root / name
            doc = read(self.home / '.claude.json' if name == 'default' else config / '.claude.json')
            oauth = doc.get('oauthAccount', {})
            email = oauth.get('emailAddress', '')
            expected = config / '.expected-email'
            expected_email = expected.read_text().strip() if expected.exists() else email
            label = labels.get(name, {})
            accounts.append({
                'id': name, 'tool': 'claude',
                'name': label.get('name') or ('Main' if name == 'default' else name),
                'email': expected_email or email,
                'plan': label.get('plan', PLANS.get(oauth.get('organizationType') or '', '')),
                'status': 'signedIn' if email and email == expected_email else 'disconnected'})
        binary = shutil.which('claude', path=str(self.home / '.local/bin') + os.pathsep + os.environ.get('PATH', ''))
        if binary:
            def verify(account):
                environment = {**os.environ, 'HOME': str(self.home)}
                for key in ('CLAUDE_CONFIG_DIR', 'ANTHROPIC_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN'):
                    environment.pop(key, None)
                if account['id'] != 'default':
                    environment['CLAUDE_CONFIG_DIR'] = str(self.root / account['id'])
                try:
                    result = subprocess.run([binary, 'auth', 'status', '--json'],
                        env=environment, capture_output=True, text=True, timeout=10)
                    status = json.loads(result.stdout)
                    account['status'] = 'signedIn' if status.get('loggedIn') and status.get('email') == account['email'] else 'disconnected'
                except (OSError, ValueError, subprocess.TimeoutExpired):
                    account['status'] = 'unknown'
                return account
            with ThreadPoolExecutor(max_workers=8) as pool:
                accounts = list(pool.map(verify, accounts))
        return accounts

    def inventory(self, every_tool=False):
        labels = self.labels()
        accounts = self.claude_accounts(labels)
        if every_tool:
            accounts += ccs_agents.inventory(labels)
        archived = []
        if self.removed.exists():
            for path in sorted(self.removed.iterdir()):
                value = read(path / 'account.json')
                tool = value.get('tool', 'claude')
                if not value.get('id') or (tool == 'claude' and not self.valid(value['id'])):
                    continue
                if tool != 'claude' and not every_tool:
                    continue
                archived.append({'archiveID': path.name, **value})
        return {'accounts': accounts, 'removed': archived}

    def location(self, account_id):
        """Profile directory for a removable account id."""
        if ':' in account_id:
            tool, name = ccs_agents.parse(account_id)
            if name == 'default':
                raise ValueError('The main account of each tool cannot be removed.')
            return ccs_agents.profile_dir(tool, name)
        if not self.valid(account_id):
            raise ValueError('The main account cannot be removed.')
        return self.root / account_id

    def remove(self, name):
        source = self.location(name)
        if not source.is_dir() or source.is_symlink():
            raise ValueError('That account is not available.')
        state = read(self.root / '.desktop-state.json')
        if any(t.get('profile') == name and (t.get('running') or t.get('busy')) for t in state.get('tabs', [])):
            raise ValueError('Close this account’s running terminals before removing it.')
        account = next(a for a in self.inventory(every_tool=True)['accounts'] if a['id'] == name)
        self.root.mkdir(mode=0o700, exist_ok=True)
        self.removed.mkdir(mode=0o700, exist_ok=True)
        target = self.removed / str(uuid.uuid4())
        target.mkdir(mode=0o700)
        try:
            (target / 'account.json').write_text(json.dumps(account))
            os.chmod(target / 'account.json', 0o600)
            source.rename(target / 'profile')
        except Exception:
            shutil.rmtree(target)
            raise
        active = self.root / '.active'
        if active.exists() and active.read_text().strip() == name:
            active.write_text('default\n')
        checks = self.root / '.account-checks.json'
        values = read(checks)
        if isinstance(values, list):
            checks.write_text(json.dumps([v for v in values if v.get('profile') != name]))
            os.chmod(checks, 0o600)
        return account

    def restore(self, archive_id):
        if not re.fullmatch(r'[a-f0-9-]{36}', archive_id):
            raise ValueError('Invalid removed account identifier.')
        source = self.removed / archive_id
        account = read(source / 'account.json')
        name = account.get('id', '')
        target = self.location(name) if name else None
        if not target or not (source / 'profile').is_dir():
            raise ValueError('The removed account could not be found.')
        if target.exists():
            raise ValueError('An account with that name already exists.')
        target.parent.mkdir(parents=True, exist_ok=True)
        (source / 'profile').rename(target)
        (source / 'account.json').unlink()
        source.rmdir()
        return account


def main():
    accounts = Accounts()
    action = sys.argv[1] if len(sys.argv) > 1 else 'list'
    if action == 'list':
        print(json.dumps(accounts.inventory(every_tool='--all' in sys.argv[2:])))
    elif action == 'remove':
        print(json.dumps(accounts.remove(sys.argv[2])))
    elif action == 'restore':
        print(json.dumps(accounts.restore(sys.argv[2])))
    else:
        raise ValueError('Unknown account action.')


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
