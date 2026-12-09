import importlib.util
import json
import os
from pathlib import Path
import pty
import select
import signal
import sys
import tempfile
import time
import unittest

MODULE = Path(__file__).resolve().parent.parent / 'cli' / 'ccs_terminal.py'
spec = importlib.util.spec_from_file_location('terminal', MODULE)
terminal = importlib.util.module_from_spec(spec)
spec.loader.exec_module(terminal)


class TerminalTests(unittest.TestCase):
    def test_chooser_excludes_an_account_signed_in_under_the_wrong_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, email in [('alpha', 'gamma@test.invalid'), ('gamma', 'gamma@test.invalid')]:
                folder = root/name
                folder.mkdir()
                (folder/'.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': email}}))
                (folder/'.expected-email').write_text(name+'@test.invalid')
            old_root = terminal.ROOT
            terminal.ROOT = root
            try:
                self.assertNotIn('alpha', terminal.choices())
                self.assertIn('gamma', terminal.choices())
            finally:
                terminal.ROOT = old_root

    def test_resume_does_not_resubmit_original_prompt(self):
        self.assertEqual(terminal.resume_args(['--model', 'test', '--continue', 'original prompt'], 'abc'),
                         ['--resume', 'abc', '--model', 'test'])

    @unittest.skipUnless(sys.platform == 'darwin', 'native chooser test uses macOS dispatch')
    def test_hotkey_stops_previous_process_and_resumes_exact_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profiles = root/'.claude-profiles'
            for name in ['alpha', 'beta']:
                config = profiles/name
                config.mkdir(parents=True)
                (config/'.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': name+'@test.invalid'}}))
            (profiles/'.active').write_text('alpha')
            chooser = root/'account-chooser'
            chooser.write_text('#!/bin/sh\nprintf beta\n')
            chooser.chmod(0o755)
            fake = root/'ccs'
            fake.write_text('''#!/usr/bin/python3
import json,os,signal,sys,time
from pathlib import Path
root=Path(os.environ['HOME'])/'.claude-profiles'
if sys.argv[1]=='use':
 (root/'.active').write_text(sys.argv[2]);sys.exit(0)
profile=sys.argv[2]
config=root/profile/'sessions';config.mkdir(exist_ok=True)
sid='12345678-1234-1234-1234-123456789abc'
(config/(str(os.getpid())+'.json')).write_text(json.dumps({'pid':os.getpid(),'sessionId':sid}))
with (root/'log').open('a') as f:f.write(json.dumps({'profile':profile,'args':sys.argv[3:],'pid':os.getpid()})+'\\n')
print('STARTED '+profile,flush=True)
def stop(*args):
 with (root/'log').open('a') as f:f.write('STOPPED '+profile+'\\n')
 sys.exit(0)
signal.signal(signal.SIGTERM,stop)
while True:time.sleep(.05)
''')
            fake.chmod(0o755)
            pid, fd = pty.fork()
            if pid == 0:
                env = dict(os.environ, HOME=str(root), CCS_LIB_DIR=str(root),
                           CCS_EXECUTABLE=str(fake), CCS_HOME=str(profiles))
                env.pop('CCS_PROFILE', None)
                os.execve('/usr/bin/python3', ['python3', str(MODULE), 'original prompt'], env)
            output = b''
            switched = False
            deadline = time.monotonic()+12
            try:
                while time.monotonic() < deadline:
                    if select.select([fd], [], [], .1)[0]:
                        output += os.read(fd, 65536)
                    if b'STARTED alpha' in output and not switched:
                        os.write(fd, b'\x1d')
                        switched = True
                    if b'STARTED beta' in output:
                        break
                self.assertIn(b'STARTED beta', output)
                lines = (profiles/'log').read_text().splitlines()
                self.assertEqual(lines[1], 'STOPPED alpha')
                resumed = json.loads(lines[2])
                self.assertEqual(resumed['args'], ['--resume', '12345678-1234-1234-1234-123456789abc'])
                os.kill(resumed['pid'], signal.SIGTERM)
                os.waitpid(pid, 0)
                pid = None
            finally:
                os.close(fd)
                if pid:
                    os.kill(pid, signal.SIGTERM)
                    os.waitpid(pid, 0)


if __name__ == '__main__':
    unittest.main(verbosity=2)
