#!/usr/bin/env python3
"""Install the shared-profile MCP definition without changing account logins."""
from pathlib import Path
from datetime import datetime
import json
import os
import shutil
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent / 'cli'))
from ccs_sync import atomic_json

here = Path(__file__).resolve().parent
home = Path.home()
library = home / '.local/lib/ccs'
library.mkdir(parents=True, exist_ok=True)
shutil.copy2(here / 'shared_chrome.py', library / 'shared_chrome.py')
definition = {
    'type': 'stdio', 'command': '/usr/bin/python3',
    'args': [str(library / 'shared_chrome.py')],
}
backup = home / '.claude-profiles/.backups' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-browser-definitions')
backup.mkdir(parents=True, mode=0o700)
files = [('default', home / '.claude.json')]
profiles = home / '.claude-profiles'
files += [(p.name, p / '.claude.json') for p in sorted(profiles.iterdir())
          if p.is_dir() and not p.name.startswith('.') and not p.name.endswith('.lock') and (p / '.expected-email').exists()]
for name, file in files:
    original = json.loads(file.read_text())
    old = original.get('mcpServers', {}).get('chrome-devtools')
    atomic_json(backup / (name + '.json'), {'chrome-devtools': old})
    original.setdefault('mcpServers', {})['chrome-devtools'] = definition
    # Retain unrelated project servers and all Claude account identity fields.
    for project in original.get('projects', {}).values():
        servers = project.get('mcpServers', {})
        if 'chrome-devtools' in servers:
            servers['chrome-devtools'] = definition
    atomic_json(file, original)
print('Shared Chrome profile configured for ' + ', '.join(name for name, _ in files))
print('Previous browser definitions:', backup)
