#!/usr/bin/env python3
"""Stand-in for the claude, codex and grok CLIs, used by the QA app and tests.

It never contacts a service. It prints which account home and session it was
started with, records sessions the way the real tools do (so the app can
resume them), and echoes typed lines until "exit".
"""
import datetime
import json
import os
from pathlib import Path
import sys
import uuid

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
home = Path(os.environ['HOME'])


def value_after(flag):
    return args[args.index(flag) + 1] if flag in args and args.index(flag) + 1 < len(args) else None


def claude_config():
    return Path(os.environ['CLAUDE_CONFIG_DIR']) if os.environ.get('CLAUDE_CONFIG_DIR') else home / '.claude'


def claude_email():
    state = claude_config() / '.claude.json' if os.environ.get('CLAUDE_CONFIG_DIR') else home / '.claude.json'
    try:
        return json.loads(state.read_text()).get('oauthAccount', {}).get('emailAddress', '')
    except (OSError, ValueError):
        return ''


if tool == 'claude' and args[:2] == ['auth', 'status']:
    email = claude_email()
    print(json.dumps({'loggedIn': bool(email), 'email': email}))
    sys.exit(0)

if (tool == 'claude' and args[:2] == ['auth', 'login']) or (tool != 'claude' and args[:1] == ['login']):
    email = value_after('--email') or f'new-{tool}@example.com'
    print(f'{tool} (stub): signing in as {email}')
    if tool == 'claude':
        state = claude_config() / '.claude.json' if os.environ.get('CLAUDE_CONFIG_DIR') else home / '.claude.json'
        doc = json.loads(state.read_text()) if state.exists() else {}
        doc['oauthAccount'] = {'emailAddress': email, 'organizationType': 'claude_pro'}
        state.write_text(json.dumps(doc))
    else:
        folder = Path(os.environ.get('CODEX_HOME' if tool == 'codex' else 'GROK_HOME') or home / f'.{tool}')
        expected = folder / '.expected-email'
        email = expected.read_text().strip() if expected.exists() else email
        auth = {'tokens': {'id_token': '.'.join([
            'e30', __import__('base64').urlsafe_b64encode(json.dumps({'email': email}).encode()).decode().rstrip('='), 'x'])}} \
            if tool == 'codex' else {'https://auth.x.ai::stub': {'email': email}}
        (folder / 'auth.json').write_text(json.dumps(auth))
    sys.exit(0)

cwd = os.getcwd()
session = None
color = {'claude': '38;5;173', 'codex': '38;5;36', 'grok': '38;5;250'}[tool]
print(f'\033[1;{color}m{tool} (stub)\033[0m  args: {" ".join(args)}')
if tool == 'claude':
    session = value_after('--resume') or value_after('--session-id')
    print(f'account: {claude_email() or "signed out"}   config: {claude_config()}')
    sessions = claude_config() / 'sessions'
    sessions.mkdir(parents=True, exist_ok=True)
    (sessions / f'{os.getpid()}.json').write_text(json.dumps({'sessionId': session}))
elif tool == 'codex':
    codex_home = Path(os.environ.get('CODEX_HOME') or home / '.codex')
    print(f'CODEX_HOME: {codex_home}')
    if 'resume' in args:
        session = value_after('resume')
        print(f'resumed codex session {session}')
elif tool == 'grok':
    grok_home = Path(os.environ.get('GROK_HOME') or home / '.grok')
    print(f'GROK_HOME: {grok_home}')
    session = value_after('--resume') or value_after('--session-id')
    folder = grok_home / 'sessions' / cwd.replace('/', '%2F') / session
    folder.mkdir(parents=True, exist_ok=True)
print(f'session: {session or "(created on first message)"}   folder: {cwd}')
sys.stdout.flush()
for line in sys.stdin:
    text = line.strip()
    if text in ('exit', '/exit', 'quit'):
        break
    if tool == 'codex' and session is None:
        session = str(uuid.uuid4())
        now = datetime.datetime.now()
        day = Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'sessions' / now.strftime('%Y/%m/%d')
        day.mkdir(parents=True, exist_ok=True)
        (day / f'rollout-{now.strftime("%Y-%m-%dT%H-%M-%S")}-{session}.jsonl').write_text(
            json.dumps({'type': 'session_meta', 'payload': {'id': session, 'cwd': cwd}}) + '\n')
        print(f'codex saved session {session}')
    print(f'{tool} heard: {text}')
    sys.stdout.flush()
