#!/usr/bin/env python3
"""A thin terminal supervisor: Ctrl+] chooses an account and resumes the same session."""
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import termios
import time
import tty

ROOT = Path(os.environ.get('CCS_HOME', str(Path.home()/'.claude-profiles')))
LIB = Path(os.environ.get('CCS_LIB_DIR', str(Path.home()/'.local/lib/ccs')))
CCS = os.environ.get('CCS_EXECUTABLE', str(Path.home()/'.local/bin/ccs'))


def active():
    if os.environ.get('CCS_PROFILE'):
        return os.environ['CCS_PROFILE']
    try:
        return (ROOT/'.active').read_text().strip() or 'default'
    except FileNotFoundError:
        return 'default'


def config_dir(profile):
    return Path(os.environ.get('CCS_BASE_DIR', str(Path.home()/'.claude'))) if profile == 'default' else ROOT/profile


def choices():
    names = []
    for name in ['default'] + sorted(d.name for d in (ROOT.iterdir() if ROOT.exists() else [])
                                    if d.is_dir() and not d.name.startswith('.')):
        file = Path.home()/'.claude.json' if name == 'default' else ROOT/name/'.claude.json'
        try:
            email = json.loads(file.read_text()).get('oauthAccount', {}).get('emailAddress')
        except (OSError, ValueError):
            email = None
        expected_file = ROOT/name/'.expected-email'
        if name != 'default' and expected_file.exists():
            if email != expected_file.read_text().strip():
                email = None
        if email:
            names.append(name)
    return names


def choose():
    names = choices()
    if not names:
        return ''
    helper = LIB/'account-chooser'
    if sys.platform == 'darwin' and helper.exists():
        result = subprocess.run([str(helper), *names], capture_output=True, text=True)
        selected = result.stdout.strip() if result.returncode == 0 else ''
        return selected if selected in names else ''
    print('\nChoose Claude account:', file=sys.stderr)
    for i, name in enumerate(names, 1):
        print('  {}) {}{}'.format(i, name, ' (current)' if name == active() else ''), file=sys.stderr)
    try:
        selected = input('Number, or Enter to cancel: ').strip()
        return names[int(selected)-1] if selected.isdigit() and 0 < int(selected) <= len(names) else ''
    except (EOFError, KeyboardInterrupt):
        return ''


def session_for(pid, profile):
    try:
        data = json.loads((config_dir(profile)/'sessions'/('{}.json'.format(pid))).read_text())
        if data.get('pid') == pid:
            return data.get('sessionId')
    except (OSError, ValueError):
        pass
    return None


def resume_args(original, session):
    # Conversation state supplies model/agent; preserve explicit permission and provider options.
    values = {'--model', '--effort', '--permission-mode', '--add-dir', '--agent',
              '--settings', '--setting-sources', '--mcp-config', '--plugin-dir'}
    switches = {'--dangerously-skip-permissions', '--allow-dangerously-skip-permissions',
                '--strict-mcp-config', '--chrome', '--no-chrome'}
    result, i = ['--resume', session], 0
    while i < len(original):
        arg = original[i]
        if arg in values and i+1 < len(original):
            result.extend(original[i:i+2])
            i += 2
        else:
            if arg in switches or (arg.startswith('--') and '=' in arg and arg.split('=')[0] in values):
                result.append(arg)
            i += 1
    return result


def terminal_main(args):
    profile = active()
    # Auth, MCP management, headless requests, help, and pipes remain ordinary CLI calls.
    subcommands = {'auth', 'mcp', 'agents', 'attach', 'stop', 'update', 'doctor',
                   'install', 'plugin', 'plugins', 'setup-token', 'remote-control',
                   'config', 'init', 'completion'}
    passthrough = not sys.stdin.isatty() or not sys.stdout.isatty() or any(
        a in {'-p', '--print', '-v', '--version', '-h', '--help', '--bg'} or
        a.startswith('--print=') for a in args) or (bool(args) and args[0] in subcommands)
    if passthrough:
        os.execv(CCS, [CCS, 'run', profile, *args])
    original_attrs = termios.tcgetattr(sys.stdin.fileno())
    original_args = args[:]
    session, child_pid, master = None, None, None

    def resize(*_):
        if master is not None:
            try:
                size = fcntl.ioctl(sys.stdin, termios.TIOCGWINSZ, b'\0'*8)
                fcntl.ioctl(master, termios.TIOCSWINSZ, size)
            except OSError:
                pass

    old_resize = signal.signal(signal.SIGWINCH, resize)
    try:
        while True:
            print('\033[36mClaude plan: {}  |  Ctrl+] to choose another plan and keep this conversation\033[0m'.format(profile), flush=True)
            child_pid, master = pty.fork()
            if child_pid == 0:
                os.environ['CCS_PROFILE'] = profile
                os.execv(CCS, [CCS, 'run', profile, *args])
            resize()
            tty.setraw(sys.stdin.fileno())
            switching = False
            while True:
                session = session_for(child_pid, profile) or session
                ready, _, _ = select.select([master, sys.stdin], [], [], 0.25)
                if master in ready:
                    try:
                        data = os.read(master, 65536)
                    except OSError as exc:
                        if exc.errno == errno.EIO:
                            break
                        raise
                    if not data:
                        break
                    os.write(sys.stdout.fileno(), data)
                if sys.stdin in ready:
                    data = os.read(sys.stdin.fileno(), 65536)
                    if not data:
                        os.killpg(child_pid, signal.SIGTERM)
                        break
                    if data == b'\x1d':
                        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original_attrs)
                        if not session:
                            print('\r\nClaude has not saved a session yet; try again after it opens.', flush=True)
                            tty.setraw(sys.stdin.fileno())
                            continue
                        chosen = choose()
                        tty.setraw(sys.stdin.fileno())
                        if not chosen or chosen == profile:
                            resize()
                            continue
                        # Stop this process before reopening the transcript; no duplicate session.
                        os.killpg(child_pid, signal.SIGTERM)
                        deadline = time.monotonic() + 12
                        stopped = False
                        while time.monotonic() < deadline:
                            done, status = os.waitpid(child_pid, os.WNOHANG)
                            if done:
                                stopped = True
                                break
                            if select.select([master], [], [], 0.1)[0]:
                                try:
                                    out = os.read(master, 65536)
                                    if out:
                                        os.write(sys.stdout.fileno(), out)
                                except OSError:
                                    pass
                        if not stopped:
                            os.write(sys.stdout.fileno(), b'\r\nClaude is still stopping. Account switch cancelled; no second copy was started.\r\n')
                            continue
                        subprocess.run([CCS, 'use', chosen], check=True,
                                       env=dict(os.environ, CCS_PROFILE=''), stdout=subprocess.DEVNULL)
                        profile = chosen
                        args = resume_args(original_args, session)
                        switching = True
                        break
                    os.write(master, data)
            os.close(master)
            master = None
            termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original_attrs)
            if not switching:
                try:
                    _, status = os.waitpid(child_pid, 0)
                except ChildProcessError:
                    status = 0
                return os.waitstatus_to_exitcode(status)
    finally:
        termios.tcsetattr(sys.stdin, termios.TCSADRAIN, original_attrs)
        signal.signal(signal.SIGWINCH, old_resize)
        if master is not None:
            os.close(master)


if __name__ == '__main__':
    if sys.argv[1:] == ['--choose']:
        print(choose())
    else:
        sys.exit(terminal_main(sys.argv[1:]))
