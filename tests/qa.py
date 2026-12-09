#!/usr/bin/env python3
"""Drive a QA build (install.py --test-home) through its .qa command files.

    python3 tests/qa.py HOME action [key=value ...]   e.g. select account=codex:default
    python3 tests/qa.py HOME shot out.png              window screenshot
"""
import json
from pathlib import Path
import sys
import time
import uuid


def command(home, action, **fields):
    qa = Path(home) / '.qa'
    qa.mkdir(parents=True, exist_ok=True)
    ident = str(uuid.uuid4())
    result = qa / 'result.json'
    (qa / 'command.tmp').write_text(json.dumps({'id': ident, 'action': action, **fields}))
    (qa / 'command.tmp').rename(qa / 'command.json')
    for _ in range(100):
        time.sleep(0.1)
        try:
            value = json.loads(result.read_text())
        except (OSError, ValueError):
            continue
        if value.get('id') == ident:
            return value
    raise TimeoutError(action)


def shot(home, out):
    out = str(Path(out).resolve())
    result = command(home, 'snapshot', path=out)
    if not result['ok']:
        raise RuntimeError(result['error'])
    return out


if __name__ == '__main__':
    home, action, rest = sys.argv[1], sys.argv[2], sys.argv[3:]
    if action == 'shot':
        print(shot(home, rest[0]))
    else:
        fields = {}
        for item in rest:
            key, _, value = item.partition('=')
            fields[key] = json.loads(value) if value[:1] in '[{0123456789' or value in ('true', 'false') else value
        print(json.dumps(command(home, action, **fields), indent=1))
