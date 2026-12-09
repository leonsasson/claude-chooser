#!/usr/bin/env python3
"""Adds a Codex, a Grok and a Claude account through a QA build (stub sign-in)."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa import command  # noqa: E402

home = sys.argv[1]
for tool, name, email in [('codex', 'qa', 'qa-codex@example.com'), ('grok', 'qa', 'qa-grok@example.com'), ('claude', 'qa', 'qa-claude@example.com')]:
    result = command(home, 'addAccount', tool=tool, name=name, email=email)
    assert result['ok'], result
    account = name if tool == 'claude' else f'{tool}:{name}'
    for _ in range(60):
        time.sleep(0.25)
        state = command(home, 'state')
        if account in state['accounts'] and not any(t['running'] for t in state['tabs'] if t['profile'] == account):
            break
    else:
        raise AssertionError((account, state))
    print('added', account)
inventory = Path(home) / '.codex-profiles/qa/.expected-email'
assert inventory.read_text().strip() == 'qa-codex@example.com'
assert (Path(home) / '.codex-profiles/qa/sessions').is_symlink()
assert (Path(home) / '.grok-profiles/qa/auth.json').exists()
print('PASS')
