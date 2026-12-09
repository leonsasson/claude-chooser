#!/usr/bin/env python3
import json
from pathlib import Path
import tempfile
import unittest
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "cli"))
from ccs_accounts import Accounts  # noqa: E402


class AccountChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)
        self.root = self.home / '.claude-profiles'
        self.profile = self.root / 'alpha'
        self.profile.mkdir(parents=True)
        (self.home / '.claude/projects').mkdir(parents=True)
        self.transcript = self.home / '.claude/projects/keep.jsonl'
        self.transcript.write_text('conversation must survive')
        (self.profile / 'projects').symlink_to(self.transcript.parent)
        (self.profile / '.expected-email').write_text('alpha@example.com')
        (self.profile / '.claude.json').write_text('{}')
        self.accounts = Accounts(self.home)

    def tearDown(self):
        self.temp.cleanup()

    def test_remove_restore_preserves_shared_history_and_login_path(self):
        self.accounts.remove('alpha')
        self.assertFalse(self.profile.exists())
        self.assertEqual(self.transcript.read_text(), 'conversation must survive')
        inventory = self.accounts.inventory()
        self.assertEqual([a['id'] for a in inventory['accounts']], ['default'])
        archive = inventory['removed'][0]
        self.accounts.restore(archive['archiveID'])
        self.assertTrue((self.profile / 'projects').is_symlink())
        self.assertEqual((self.profile / 'projects/keep.jsonl').read_text(), 'conversation must survive')
        self.assertEqual(self.accounts.inventory()['removed'], [])

    def test_running_account_cannot_be_removed(self):
        (self.root / '.desktop-state.json').write_text(json.dumps({'tabs': [{'profile': 'alpha', 'running': True}]}))
        with self.assertRaisesRegex(ValueError, 'running terminals'):
            self.accounts.remove('alpha')
        self.assertTrue(self.profile.exists())

    def test_identity_and_archive_validation(self):
        self.assertEqual(self.accounts.inventory()['accounts'][1]['status'], 'disconnected')
        (self.profile / '.claude.json').write_text(json.dumps({'oauthAccount': {'emailAddress': 'wrong@example.com'}}))
        self.assertEqual(self.accounts.inventory()['accounts'][1]['status'], 'disconnected')
        for name in ['default', '../alpha', '.hidden', 'a/b']:
            with self.assertRaises(ValueError): self.accounts.remove(name)
        with self.assertRaises(ValueError): self.accounts.restore('../alpha')


if __name__ == '__main__': unittest.main()
