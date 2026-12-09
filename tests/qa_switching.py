#!/usr/bin/env python3
"""End-to-end switching check against a QA build using the stub CLIs.

    python3 tests/make_qa_home.py HOME
    python3 app/install.py --app-path "/tmp/QA.app" --test-home HOME --adhoc
    open /tmp/QA.app && python3 tests/qa_switching.py HOME
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from qa import command, shot  # noqa: E402

home = sys.argv[1]
out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(home) / '.qa'


def tab():
    return command(home, 'state')['tabs'][0]


def wait(condition, label, seconds=12):
    for _ in range(seconds * 5):
        current = tab()
        if condition(current):
            return current
        time.sleep(0.2)
    raise AssertionError(f'{label}: {current}')


def step(action, **fields):
    result = command(home, action, **fields)
    assert result['ok'], result


def screen():
    step('text')
    return (Path(home) / '.qa/terminal.txt').read_text(errors='replace').replace('\n', '')


step('sidebar', visible=True)
step('open')
first = wait(lambda t: t['running'] and t['status'].startswith('Using'), 'claude opens')
claude_session = first['session']
step('type', text='hello from personal\r')
time.sleep(0.5)

step('select', account='work')
moved = wait(lambda t: t['running'] and t['profile'] == 'work' and not t['busy'] and t['status'].startswith('Using'), 'claude switch')
assert moved['session'] == claude_session, ('same claude conversation', moved)

step('select', account='codex:default')
codex = wait(lambda t: t['running'] and t['profile'] == 'codex:default' and not t['busy'], 'codex opens')
assert codex['session'] == '', ('codex starts fresh', codex)
step('type', text='first codex message\r')
codex = wait(lambda t: t['session'] != '', 'codex session found')
codex_session = codex['session']

step('select', account='codex:team')
team = wait(lambda t: t['running'] and t['profile'] == 'codex:team' and not t['busy'] and t['session'] == codex_session, 'codex resumes on second account')
time.sleep(0.8)
text = screen()
assert f'resume {codex_session}' in text and '.codex-profiles/team' in text, text[-600:]

step('select', account='default')
back = wait(lambda t: t['running'] and t['profile'] == 'default' and not t['busy'] and t['status'].startswith('Using'), 'back to claude')
assert back['session'] == claude_session, ('claude conversation came back', back)
step('type', text='back on claude\r')
time.sleep(0.5)

step('select', account='grok:default')
grok = wait(lambda t: t['running'] and t['profile'] == 'grok:default' and not t['busy'] and t['status'].startswith('Using'), 'grok opens')
grok_session = grok['session']
assert grok_session and grok_session not in (claude_session, codex_session)
step('type', text='hi grok\r')
time.sleep(0.5)
step('stop')
wait(lambda t: not t['running'] and not t['busy'], 'grok stops')
step('open')
again = wait(lambda t: t['running'] and not t['busy'] and t['status'].startswith('Using'), 'grok reopens')
assert again['session'] == grok_session, ('grok resumed', again)
time.sleep(0.8)
text = screen()
assert f'--resume {grok_session}' in text, text[-600:]
time.sleep(0.8)
shot(home, str(out / 'switching.png'))
print('PASS', {'claude': claude_session[:8], 'codex': codex_session[:8], 'grok': grok_session[:8]})
