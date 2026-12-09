#!/usr/bin/env python3
"""Codex and Grok accounts for Claude Chooser.

Each extra account gets its own home directory (CODEX_HOME / GROK_HOME), so it
keeps its own sign-in. Everything else in the tool's normal home (settings,
skills, prompts, MCP servers, session history) is symlinked back, so every
account of the same tool sees the same conversations and can resume them.

Account ids: "codex:default" is ~/.codex, "codex:work" is ~/.codex-profiles/work.
The same pattern applies to grok.
"""
import base64
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

TOOLS = {
    'codex': {
        'label': 'Codex',
        'binary': 'codex',
        'env': 'CODEX_HOME',
        'base': '.codex',
        'profiles': '.codex-profiles',
        # Never shared between accounts: sign-in, secrets, and per-process daemons.
        'private': {'auth.json', 'secrets', 'app-server-daemon', 'app-server-control', 'ipc',
                    'tmp', 'installation_id', '.expected-email'},
        'login': ['login'],
        'skip_permissions': ['--dangerously-bypass-approvals-and-sandbox'],
    },
    'grok': {
        'label': 'Grok',
        'binary': 'grok',
        'env': 'GROK_HOME',
        'base': '.grok',
        'profiles': '.grok-profiles',
        'private': {'auth.json', 'auth.json.lock', 'leader.sock', 'leader.lock', 'active_sessions.json',
                    'active_sessions.lock', 'agent_id', 'logs', '.expected-email'},
        'login': ['login'],
        'skip_permissions': ['--always-approve'],
    },
}
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]*')
HOME = None  # set by callers (and tests) that work on another home folder


def home():
    return Path(HOME or os.environ.get('HOME') or Path.home())


def parse(account_id):
    """'codex' / 'codex:default' / 'codex:work' -> ('codex', 'default' | 'work')."""
    tool, _, name = account_id.partition(':')
    name = name or 'default'
    if tool not in TOOLS:
        raise ValueError(f'Unknown tool in account id: {account_id}')
    if name != 'default' and not NAME.fullmatch(name):
        raise ValueError(f'Invalid account name: {name}')
    return tool, name


def base_dir(tool):
    return home() / TOOLS[tool]['base']


def profile_dir(tool, name):
    return base_dir(tool) if name == 'default' else home() / TOOLS[tool]['profiles'] / name


def binary(tool):
    found = shutil.which(TOOLS[tool]['binary'], path=os.environ.get('PATH', '') + os.pathsep + str(home() / '.local/bin'))
    return found


def link_shared(tool, name):
    """Symlink everything shareable from the tool's main home into a profile."""
    if name == 'default':
        return
    source, target = base_dir(tool), profile_dir(tool, name)
    source.mkdir(parents=True, exist_ok=True)
    target.mkdir(parents=True, exist_ok=True)
    target.chmod(0o700)
    private = TOOLS[tool]['private']
    for entry in source.iterdir():
        if entry.name in private:
            continue
        link = target / entry.name
        if link.is_symlink():
            if os.readlink(link) == str(entry):
                continue
            link.unlink()
        elif link.exists():
            continue  # The tool replaced the link with its own file: leave it alone.
        link.symlink_to(entry)


def jwt_claims(token):
    try:
        part = token.split('.')[1]
        part += '=' * (-len(part) % 4)
        return json.loads(base64.urlsafe_b64decode(part))
    except (IndexError, ValueError):
        return {}


def identity(tool, name):
    """(email, plan) of the signed-in account, or ('', '') when signed out."""
    try:
        auth = json.loads((profile_dir(tool, name) / 'auth.json').read_text())
    except (OSError, ValueError):
        return '', ''
    if tool == 'codex':
        claims = jwt_claims(auth.get('tokens', {}).get('id_token', ''))
        plan = claims.get('https://api.openai.com/auth', {}).get('chatgpt_plan_type', '')
        if claims.get('email'):
            return claims['email'], plan.capitalize() if plan else 'ChatGPT'
        return ('API key', 'API') if auth.get('OPENAI_API_KEY') else ('', '')
    for value in auth.values():
        if isinstance(value, dict) and value.get('email'):
            return value['email'], ''
    return '', ''


def expected_email(tool, name):
    file = profile_dir(tool, name) / '.expected-email'
    try:
        return file.read_text().strip()
    except OSError:
        return ''


def inventory(labels=None):
    labels = labels or {}
    accounts = []
    for tool, spec in TOOLS.items():
        names = []
        if binary(tool) or base_dir(tool).exists():
            names.append('default')
        root = home() / spec['profiles']
        if root.is_dir():
            names += sorted(p.name for p in root.iterdir()
                            if p.is_dir() and not p.is_symlink() and NAME.fullmatch(p.name))
        for name in names:
            email, plan = identity(tool, name)
            expected = expected_email(tool, name)
            account_id = f'{tool}:{name}'
            label = labels.get(account_id, {})
            accounts.append({
                'id': account_id, 'tool': tool,
                'name': label.get('name') or (spec['label'] if name == 'default' else name),
                'email': expected or email, 'plan': label.get('plan', plan),
                'status': 'signedIn' if email and (not expected or email == expected) else 'disconnected',
            })
    return accounts


def environment(tool, name):
    env = dict(os.environ)
    if name == 'default':
        env.pop(TOOLS[tool]['env'], None)
    else:
        env[TOOLS[tool]['env']] = str(profile_dir(tool, name))
    # Like Claude's ANTHROPIC_API_KEY: an exported key would bill the API, not the account.
    if not env.get('CCS_ALLOW_API_KEY'):
        env.pop({'codex': 'OPENAI_API_KEY', 'grok': 'XAI_API_KEY'}[tool], None)
    return env


def run(account_id, args):
    tool, name = parse(account_id)
    if name != 'default' and not profile_dir(tool, name).is_dir():
        raise ValueError(f'No such account: {account_id}. Add it with: ccs add {account_id}')
    link_shared(tool, name)
    executable = binary(tool)
    if not executable:
        raise ValueError(f'{TOOLS[tool]["label"]} CLI not found on PATH. Install it first.')
    if args and args[0] == '--skip-permissions':
        args = TOOLS[tool]['skip_permissions'] + args[1:]
    os.execvpe(executable, [executable] + args, environment(tool, name))


def login(account_id, args):
    tool, name = parse(account_id)
    email = ''
    if '--email' in args:
        index = args.index('--email')
        email = args[index + 1] if index + 1 < len(args) else ''
        args = args[:index] + args[index + 2:]
    target = profile_dir(tool, name)
    target.mkdir(parents=True, exist_ok=True)
    if name != 'default':
        target.chmod(0o700)
    link_shared(tool, name)
    if email:
        (target / '.expected-email').write_text(email + '\n')
        (target / '.expected-email').chmod(0o600)
    executable = binary(tool)
    if not executable:
        raise ValueError(f'{TOOLS[tool]["label"]} CLI not found on PATH. Install it first.')
    label = TOOLS[tool]['label']
    print(f'Signing in to {label} for "{account_id}". A browser window will open.', flush=True)
    if email:
        print(f'Choose {email} in the browser. If another account is already signed in there, sign out of it first.', flush=True)
    result = subprocess.run([executable] + TOOLS[tool]['login'] + args, env=environment(tool, name))
    signed_in, _ = identity(tool, name)
    if result.returncode != 0 or not signed_in:
        raise ValueError(f'{label} sign-in did not finish.')
    if email and signed_in != email:
        raise ValueError(f'Signed in as {signed_in}, not {email}. Reconnect and choose {email}.')
    print(f'✓ {account_id} signed in as {signed_in}', flush=True)


def add(account_id, args):
    tool, name = parse(account_id)
    if name == 'default':
        raise ValueError(f'"{account_id}" is the main {TOOLS[tool]["label"]} account; use: ccs login {account_id}')
    if profile_dir(tool, name).exists():
        raise ValueError(f'{account_id} already exists. Sign in again with: ccs login {account_id}')
    if '--no-login' in args:
        profile_dir(tool, name).mkdir(parents=True, mode=0o700)
        link_shared(tool, name)
        print(f'Created {account_id}')
        return
    login(account_id, args)


def main():
    action, account_id, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    if args and args[0] == '--':
        args = args[1:]
    if action == 'run':
        run(account_id, args)
    elif action == 'login':
        login(account_id, args)
    elif action == 'add':
        add(account_id, args)
    elif action == 'home':
        print(profile_dir(*parse(account_id)))
    else:
        raise ValueError(f'Unknown action: {action}')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, IndexError) as error:
        print(f'ccs: {error}', file=sys.stderr)
        sys.exit(1)
