#!/usr/bin/env python3
"""Codex and Grok account homes: inventory, sharing, isolation and launch."""
import base64
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'cli'))
import ccs_agents  # noqa: E402
from ccs_accounts import Accounts  # noqa: E402


def jwt(claims):
    encode = lambda value: base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip('=')
    return f'{encode({"alg": "none"})}.{encode(claims)}.x'


class AgentAccounts(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        ccs_agents.HOME = self.home
        codex = self.home / '.codex'
        (codex / 'sessions').mkdir(parents=True)
        (codex / 'config.toml').write_text('model = "x"\n')
        (codex / 'auth.json').write_text(json.dumps({'tokens': {'id_token': jwt(
            {'email': 'me@example.com', 'https://api.openai.com/auth': {'chatgpt_plan_type': 'plus'}})}}))
        (codex / 'secrets').mkdir()
        grok = self.home / '.grok'
        (grok / 'sessions').mkdir(parents=True)
        (grok / 'auth.json').write_text(json.dumps({'https://auth.x.ai::id': {'email': 'me@example.com'}}))

    def tearDown(self):
        ccs_agents.HOME = None
        self.temp.cleanup()

    def test_inventory_reads_codex_and_grok_identities(self):
        accounts = {a['id']: a for a in ccs_agents.inventory()}
        self.assertEqual(accounts['codex:default']['email'], 'me@example.com')
        self.assertEqual(accounts['codex:default']['plan'], 'Plus')
        self.assertEqual(accounts['grok:default']['status'], 'signedIn')

    def test_profile_shares_history_but_not_sign_in(self):
        ccs_agents.add('codex:work', ['--no-login'])
        profile = self.home / '.codex-profiles/work'
        self.assertTrue((profile / 'sessions').is_symlink())
        self.assertEqual(os.readlink(profile / 'config.toml'), str(self.home / '.codex/config.toml'))
        self.assertFalse((profile / 'auth.json').exists())
        self.assertFalse((profile / 'secrets').exists())
        work = next(a for a in ccs_agents.inventory() if a['id'] == 'codex:work')
        self.assertEqual(work['status'], 'disconnected')

    def test_expected_email_mismatch_is_disconnected(self):
        ccs_agents.add('grok:side', ['--no-login'])
        profile = self.home / '.grok-profiles/side'
        (profile / '.expected-email').write_text('side@example.com\n')
        (profile / 'auth.json').write_text(json.dumps({'k': {'email': 'other@example.com'}}))
        side = next(a for a in ccs_agents.inventory() if a['id'] == 'grok:side')
        self.assertEqual(side['status'], 'disconnected')

    def test_run_sets_the_account_home_and_drops_api_keys(self):
        ccs_agents.add('codex:work', ['--no-login'])
        with mock.patch.object(ccs_agents, 'binary', return_value='/bin/codex'), \
             mock.patch.dict(os.environ, {'OPENAI_API_KEY': 'secret'}), \
             mock.patch.object(os, 'execvpe') as launch:
            ccs_agents.run('codex:work', ['resume', 'abc'])
        executable, argv, env = launch.call_args[0]
        self.assertEqual(argv, ['/bin/codex', 'resume', 'abc'])
        self.assertEqual(env['CODEX_HOME'], str(self.home / '.codex-profiles/work'))
        self.assertNotIn('OPENAI_API_KEY', env)
        with mock.patch.object(ccs_agents, 'binary', return_value='/bin/grok'), \
             mock.patch.dict(os.environ, {'GROK_HOME': '/elsewhere'}), \
             mock.patch.object(os, 'execvpe') as launch:
            ccs_agents.run('grok:default', [])
        self.assertNotIn('GROK_HOME', launch.call_args[0][2])

    def test_invalid_ids_are_refused(self):
        for bad in ['codex:../x', 'codex:.hidden', 'other:x', 'grok:a/b']:
            with self.assertRaises(ValueError):
                ccs_agents.parse(bad)

    def test_remove_and_restore_an_agent_account(self):
        ccs_agents.add('codex:work', ['--no-login'])
        accounts = Accounts(self.home)
        accounts.remove('codex:work')
        self.assertFalse((self.home / '.codex-profiles/work').exists())
        removed = accounts.inventory(every_tool=True)['removed']
        self.assertEqual(removed[0]['id'], 'codex:work')
        self.assertEqual(accounts.inventory()['removed'], [])  # legacy list stays Claude-only
        accounts.restore(removed[0]['archiveID'])
        self.assertTrue((self.home / '.codex-profiles/work/sessions').is_symlink())
        with self.assertRaises(ValueError):
            accounts.remove('codex:default')


if __name__ == '__main__':
    unittest.main()
