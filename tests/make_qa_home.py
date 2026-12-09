#!/usr/bin/env python3
"""Builds a fake home with example accounts for the QA app (no real sign-ins).

    python3 tests/make_qa_home.py /tmp/qa-home
"""
import base64
import json
from pathlib import Path
import shutil
import sys

home = Path(sys.argv[1]).expanduser().resolve()
stub = Path(__file__).resolve().parent / 'stubs/agent_stub.py'


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value) if not isinstance(value, str) else value)


def jwt(claims):
    encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')
    return f'{encode({"alg": "none"})}.{encode(claims)}.signature'


for name in ['.claude', '.claude-profiles', '.codex', '.codex-profiles', '.grok', '.grok-profiles']:
    shutil.rmtree(home / name, ignore_errors=True)
bin_dir = home / '.local/bin'
bin_dir.mkdir(parents=True, exist_ok=True)
for tool in ['claude', 'codex', 'grok']:
    link = bin_dir / tool
    link.unlink(missing_ok=True)
    link.symlink_to(stub)

write(home / '.claude.json', {'oauthAccount': {'emailAddress': 'you@example.com', 'organizationType': 'claude_max'}})
(home / '.claude').mkdir(exist_ok=True)
for name, email in [('work', 'work@example.com'), ('side', 'side@example.com')]:
    profile = home / '.claude-profiles' / name
    write(profile / '.claude.json', {'oauthAccount': {'emailAddress': email, 'organizationType': 'claude_team'}})
    write(profile / '.expected-email', email + '\n')
write(home / '.codex/auth.json', {'tokens': {'id_token': jwt({'email': 'you@example.com', 'https://api.openai.com/auth': {'chatgpt_plan_type': 'pro'}})}})
write(home / '.codex/config.toml', 'model = "example"\n')
(home / '.codex/sessions').mkdir(parents=True, exist_ok=True)
write(home / '.codex-profiles/team/auth.json', {'tokens': {'id_token': jwt({'email': 'team@example.com', 'https://api.openai.com/auth': {'chatgpt_plan_type': 'team'}})}})
write(home / '.grok/auth.json', {'https://auth.x.ai::example': {'email': 'you@example.com'}})
(home / '.grok/sessions').mkdir(parents=True, exist_ok=True)
write(home / '.claude-profiles/.labels.json', {'default': {'name': 'Personal'}})
print(home)
