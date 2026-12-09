#!/usr/bin/env python3
import copy
from concurrent.futures import ThreadPoolExecutor
import unittest
from shared_chrome import BrowserBroker


class FakeChrome:
    def __init__(self):
        self.generation = 1
        self.tabs = {1: 'https://private-user-tab.example'}
        self.next_id = 2
        self.selected = 1
        self.actions = []

    def start(self): pass

    def new_page(self, arguments): return self.call('new_page', arguments)

    def result(self):
        pages = [{'id': i, 'url': url, 'selected': i == self.selected} for i, url in self.tabs.items()]
        return {'content': [{'type': 'text', 'text': '## Pages\n' + '\n'.join(f"{p['id']}: {p['url']}" for p in pages)}], 'structuredContent': {'pages': pages}}

    def call(self, name, arguments):
        if name == 'new_page':
            self.selected = self.next_id
            self.tabs[self.selected] = arguments['url']
            self.next_id += 1
        elif name == 'select_page': self.selected = arguments['pageId']
        elif name == 'navigate_page': self.tabs[self.selected] = arguments['url']
        elif name == 'close_page': self.tabs.pop(arguments['pageId'])
        self.actions.append((name, dict(arguments), self.selected))
        return copy.deepcopy(self.result())


class BrowserOwnershipChecks(unittest.TestCase):
    def setUp(self):
        self.chrome = FakeChrome()
        self.broker = BrowserBroker(self.chrome)

    def call(self, session, name, **arguments):
        return self.broker.request(session, 'tools/call', {'name': name, 'arguments': arguments})

    def test_independent_tabs_and_cross_terminal_guards(self):
        a = self.call('terminal-a', 'new_page', url='http://localhost/a')['structuredContent']['pages']
        b = self.call('terminal-b', 'new_page', url='http://localhost/b')['structuredContent']['pages']
        self.assertEqual([p['url'] for p in a], ['http://localhost/a'])
        self.assertEqual([p['url'] for p in b], ['http://localhost/b'])
        with self.assertRaisesRegex(RuntimeError, 'another terminal'):
            self.call('terminal-a', 'close_page', pageId=b[0]['id'])
        with self.assertRaisesRegex(RuntimeError, 'another terminal'):
            self.call('terminal-a', 'navigate_page', pageId=1, url='http://localhost/hijacked')
        self.call('terminal-a', 'navigate_page', url='http://localhost/a-updated')
        self.assertEqual(self.chrome.tabs[b[0]['id']], 'http://localhost/b')
        self.assertEqual(self.chrome.tabs[1], 'https://private-user-tab.example')

    def test_closed_own_tab_never_falls_back_to_personal_tab(self):
        result = self.call('a', 'list_pages')
        original = result['structuredContent']['pages'][0]['id']
        self.chrome.tabs.pop(original)
        result = self.call('a', 'navigate_page', url='http://localhost/reopened')
        self.assertEqual(self.chrome.tabs[1], 'https://private-user-tab.example')
        self.assertNotIn('private-user-tab', str(result))

    def test_concurrent_calls_preserve_selection(self):
        def work(i):
            session = f'terminal-{i}'
            self.call(session, 'new_page', url=f'http://localhost/{i}')
            for revision in range(8):
                result = self.call(session, 'navigate_page', url=f'http://localhost/{i}/{revision}')
                self.assertEqual([p['url'] for p in result['structuredContent']['pages']], [f'http://localhost/{i}/{revision}'])
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(work, range(8)))
        self.assertEqual(self.chrome.tabs[1], 'https://private-user-tab.example')

    def test_isolated_profiles_are_not_allowed(self):
        with self.assertRaisesRegex(RuntimeError, 'isolated contexts'):
            self.call('a', 'new_page', url='about:blank', isolatedContext='other')


if __name__ == '__main__': unittest.main()
