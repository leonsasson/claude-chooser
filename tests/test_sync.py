import copy
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('ccs_sync', Path(__file__).resolve().parent.parent / 'cli' / 'ccs_sync.py')
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.env = os.environ.copy()
        os.environ.update(HOME=str(self.home), CCS_CREDENTIAL_BACKEND='file')
        for var in ['CCS_HOME', 'CCS_BASE_DIR']:
            os.environ.pop(var, None)
        self.base = self.home / '.claude.json'
        self.a = self.home / '.claude-profiles/alpha/.claude.json'
        self.b = self.home / '.claude-profiles/beta/.claude.json'
        sync.atomic_json(self.base, {'oauthAccount': {'emailAddress': 'main'},
            'mcpServers': {'shared': {'command': 'one'}},
            'projects': {'/work': dict(copy.deepcopy(sync.PROJECT_DEFAULTS),
                                     mcpServers={'local': {'command': 'local'}},
                                     hasTrustDialogAccepted=True)}})
        sync.atomic_json(self.a, {'oauthAccount': {'emailAddress': 'one'}, 'unrelated': 42})
        sync.atomic_json(self.b, {'oauthAccount': {'emailAddress': 'two'}})

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self.env)
        self.tmp.cleanup()

    def test_add_edit_delete_and_new_profile(self):
        sync.sync_all()
        self.assertEqual(sync.flatten(sync.read_json(self.a)), sync.flatten(sync.read_json(self.base)))
        d = sync.read_json(self.a)
        d['mcpServers']['shared']['command'] = 'changed'
        d['mcpServers']['new'] = {'command': 'new'}
        d['projects']['/work']['hasTrustDialogAccepted'] = False
        del d['projects']['/work']['mcpServers']['local']
        sync.atomic_json(self.a, d)
        sync.sync_all()
        for file in [self.base, self.a, self.b]:
            value = sync.read_json(file)
            self.assertEqual(value['mcpServers']['shared']['command'], 'changed')
            self.assertNotIn('local', value['projects']['/work']['mcpServers'])
            self.assertFalse(value['projects']['/work']['hasTrustDialogAccepted'])
        fresh = self.home / '.claude-profiles/gamma/.claude.json'
        sync.atomic_json(fresh, {'mcpServers': {'shared': {'command': 'stale'}, 'extra': {}}})
        sync.sync_all()
        self.assertEqual(sync.read_json(fresh)['mcpServers']['shared']['command'], 'changed')
        self.assertIn('extra', sync.read_json(self.base)['mcpServers'])
        self.assertEqual(sync.read_json(self.a)['oauthAccount']['emailAddress'], 'one')
        self.assertEqual(sync.read_json(self.a)['unrelated'], 42)

    def test_newest_edit_wins_and_noop_preserves_mtime(self):
        sync.sync_all()
        for file, command in [(self.a, 'older'), (self.b, 'newer')]:
            d = sync.read_json(file)
            d['mcpServers']['shared']['command'] = command
            sync.atomic_json(file, d)
        os.utime(self.a, ns=(1_000_000_000, 1_000_000_000))
        sync.sync_all()
        self.assertEqual(sync.read_json(self.base)['mcpServers']['shared']['command'], 'newer')
        times = [p.stat().st_mtime_ns for p in [self.base, self.a, self.b]]
        sync.sync_all()
        self.assertEqual(times, [p.stat().st_mtime_ns for p in [self.base, self.a, self.b]])
        self.assertEqual((self.home/'.claude-profiles/.sync-state.json').stat().st_mode & 0o777, 0o600)

    def test_mcp_tokens_rotate_without_touching_claude_login(self):
        stores = [self.home/'.claude/.credentials.json', self.a.parent/'.credentials.json']
        logins = []
        for i, file in enumerate(stores):
            login = {'accessToken': 'CLAUDE-' + str(i), 'refreshToken': 'PRIVATE-' + str(i)}
            logins.append(login)
            sync.atomic_json(file, {'claudeAiOauth': login,
                'mcpOAuth': {'server': {'accessToken': 'MCP-'+str(i), 'expiresAt': i+1}},
                'mcpOAuthClientConfig': {'client'+str(i): {'id': i}}, 'other': i})
        sync.sync_all()
        for i, file in enumerate(stores):
            d = sync.read_json(file)
            self.assertEqual(d['claudeAiOauth'], logins[i])
            self.assertEqual(d['mcpOAuth']['server']['accessToken'], 'MCP-1')
            self.assertEqual(len(d['mcpOAuthClientConfig']), 2)
            self.assertEqual(d['other'], i)
        self.assertFalse((self.b.parent/'.credentials.json').exists())

    def test_invalid_json_stops_without_overwriting(self):
        self.a.write_text('{invalid')
        original = self.base.read_bytes()
        with self.assertRaises(ValueError):
            sync.sync_all()
        self.assertEqual(self.base.read_bytes(), original)
        self.assertEqual(self.a.read_text(), '{invalid')

    def test_cached_skills_share_without_changing_command_or_login(self):
        doc = sync.read_json(self.base)
        doc['oauthAccount'].update(organizationUuid='org-main', accountUuid='user-main')
        sync.atomic_json(self.base, doc)
        plugin = self.home/'.claude/plugins/synced/org-main_user-main/plugin one'
        sync.atomic_json(plugin/'.claude-plugin/plugin.json', {'name': 'shared-example'})
        sync.atomic_json(plugin/'.mcp.json', {'mcpServers': {'unsupported': {'url': 'https://example.invalid'}}})
        sync.atomic_json(plugin.parent/'manifest.json', {'plugins': [{'name': 'plugin one'}]})
        skills = self.home/'.claude/skills/synced/org-main_user-main'
        sync.atomic_json(skills/'manifest.json', {'skills': []})
        (skills/'example').mkdir()
        (skills/'example/SKILL.md').write_text('---\nname: example\n---\nShared example')
        fake = self.home/'fake-claude'
        fake.write_text('#!/usr/bin/env python3\nimport json,os,sys\nprint(json.dumps({"args":sys.argv[1:],"config":os.getenv("CLAUDE_CONFIG_DIR")}))\n')
        fake.chmod(0o755)
        env = dict(os.environ, CCS_LIB_DIR=str(Path(__file__).resolve().parent.parent / 'cli'), CCS_CLAUDE_BIN=str(fake))
        ccs = str(Path(__file__).resolve().parent.parent / 'cli' / 'ccs')
        result = subprocess.run([ccs, 'run', 'alpha', 'mcp', 'list'], env=env, check=True, capture_output=True, text=True)
        launched = json.loads(result.stdout)
        self.assertEqual(launched['args'][-2:], ['mcp', 'list'])
        shared_plugin = self.home/'.claude-profiles/.shared-plugins/shared-example'
        self.assertIn('--plugin-dir=' + str(shared_plugin), launched['args'])
        self.assertFalse((shared_plugin/'.mcp.json').exists())
        self.assertEqual(launched['config'], str(self.a.parent))
        wrapper = self.home/'.claude-profiles/.shared-plugins/anthropic-skills/skills'
        self.assertTrue((wrapper/'example/SKILL.md').samefile(skills/'example/SKILL.md'))
        self.assertEqual(sync.read_json(self.a)['oauthAccount']['emailAddress'], 'one')
        result = subprocess.run([ccs, 'run', 'default', 'mcp', 'list'], env=env, check=True, capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout)['args'], ['mcp', 'list'])

    def test_installer_cli_and_shared_conversation(self):
        env = dict(os.environ, CCS_LIB_DIR=str(Path(__file__).resolve().parent.parent / 'cli'),
                   CCS_CLAUDE_BIN='/usr/bin/true', SHELL='/bin/zsh')
        ccs = str(Path(__file__).resolve().parent.parent / 'cli' / 'ccs')
        subprocess.run([ccs, 'add', 'gamma', '--no-login'], env=env, check=True, capture_output=True)
        for name in ['projects', 'history.jsonl', 'settings.json', 'settings.local.json', 'file-history']:
            link = self.home/'.claude-profiles/gamma'/name
            self.assertTrue(link.is_symlink(), str(link))
            self.assertEqual(link.resolve(), (self.home/'.claude'/name).resolve())
        subprocess.run([ccs, 'use', 'gamma'], env=env, check=True, capture_output=True)
        self.assertEqual((self.home/'.claude-profiles/.active').read_text().strip(), 'gamma')
        result = subprocess.run([ccs, 'init', 'zsh'], env=env, check=True, capture_output=True, text=True)
        subprocess.run(['/bin/zsh', '-n'], input=result.stdout, text=True, check=True)


if __name__ == '__main__':
    unittest.main(verbosity=2)
