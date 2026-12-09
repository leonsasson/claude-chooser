#!/usr/bin/env python3
"""One Chrome connection, with separately owned tabs for every Claude terminal.

The stdio clients speak MCP. A private Unix socket serializes calls through one
Google Chrome DevTools MCP process, so selected-page state cannot race between
terminals. Chrome itself keeps the user's existing profile and sign-ins.
"""
import fcntl
import json
import os
from pathlib import Path
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import uuid

HOME = Path.home()
ROOT = HOME / '.claude-profiles'
SOCKET = ROOT / '.shared-chrome.sock'
# The Google account whose Chrome profile every terminal shares.
EMAIL = os.environ.get('CHOOSER_CHROME_EMAIL') or (json.loads((ROOT / '.chooser.json').read_text()).get('chromeProfileEmail', '') if (ROOT / '.chooser.json').exists() else '')
CHROME_DATA = HOME / 'Library/Application Support/Google/Chrome'
UPSTREAM = HOME / '.local/share/claude-browser/node_modules/chrome-devtools-mcp/build/src/bin/chrome-devtools-mcp.js'
CHROME = '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
TOOLS = {
    'list_pages', 'new_page', 'select_page', 'close_page', 'navigate_page',
    'click', 'fill', 'fill_form', 'hover', 'drag', 'press_key', 'upload_file',
    'handle_dialog', 'evaluate_script', 'take_snapshot', 'take_screenshot',
    'wait_for', 'resize_page', 'list_console_messages', 'get_console_message',
    'list_network_requests', 'get_network_request',
}


def chrome_profile():
    state = json.loads((CHROME_DATA / 'Local State').read_text())
    matches = [name for name, value in state.get('profile', {}).get('info_cache', {}).items()
               if value.get('user_name', '').lower() == EMAIL]
    if not EMAIL:
        raise RuntimeError('Set chromeProfileEmail in ~/.claude-profiles/.chooser.json (or CHOOSER_CHROME_EMAIL) to the Google account of the Chrome profile to share.')
    if len(matches) != 1:
        raise RuntimeError('Chrome profile for ' + EMAIL + ' was not uniquely found. Open that profile in Chrome and try again.')
    return matches[0]


class Upstream:
    def __init__(self):
        self.process = None
        self.buffer = b''
        self.counter = 0
        self.generation = 0
        self.cleaned_bootstrap_tabs = False

    def start(self):
        if self.process and self.process.poll() is None:
            return
        chrome_profile()  # Refuse to silently substitute another Google account.
        self.process = subprocess.Popen([
            shutil.which('node', path='/opt/homebrew/bin:/usr/local/bin:' + os.environ.get('PATH', '')) or '/usr/local/bin/node', str(UPSTREAM), '--autoConnect',
            '--experimental-structured-content',
            '--no-usage-statistics', '--no-performance-crux', '--no-category-memory',
            '--filesystem-root=' + str(HOME),
        ], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=sys.stderr,
            env={**os.environ, 'CHROME_DEVTOOLS_MCP_NO_UPDATE_CHECKS': '1'}, bufsize=0)
        self.buffer = b''
        self.generation += 1
        self.cleaned_bootstrap_tabs = False
        self.request('initialize', {'protocolVersion': '2024-11-05',
            'clientInfo': {'name': 'claude-chooser-shared-chrome', 'version': '1.0'},
            'capabilities': {}})
        self.send({'jsonrpc': '2.0', 'method': 'notifications/initialized'})

    def send(self, data):
        self.process.stdin.write((json.dumps(data) + '\n').encode())
        self.process.stdin.flush()

    def request(self, method, params, timeout=75):
        self.counter += 1
        request_id = self.counter
        self.send({'jsonrpc': '2.0', 'id': request_id, 'method': method, 'params': params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if b'\n' not in self.buffer:
                if not select.select([self.process.stdout], [], [], min(1, max(.01, deadline-time.monotonic())))[0]:
                    continue
                chunk = os.read(self.process.stdout.fileno(), 1048576)
                if not chunk:
                    raise RuntimeError('Chrome connection closed. Retry the browser tool to reconnect.')
                self.buffer += chunk
            while b'\n' in self.buffer:
                line, self.buffer = self.buffer.split(b'\n', 1)
                if not line:
                    continue
                message = json.loads(line)
                if message.get('id') != request_id:
                    continue
                if 'error' in message:
                    raise RuntimeError(message['error'].get('message', 'Browser tool failed'))
                return message['result']
        self.process.terminate()
        self.process.wait(timeout=8)
        raise RuntimeError('Chrome did not connect in time. Enable remote debugging in your Chrome profile and allow its connection request, then retry.')

    def call(self, name, arguments):
        result = self.request('tools/call', {'name': name, 'arguments': arguments})
        if result.get('isError'):
            raise RuntimeError('\n'.join(c.get('text', '') for c in result.get('content', [])))
        return result

    def new_page(self, arguments):
        # Chrome's default CDP context follows the last-used profile. Opening a
        # uniquely marked tab through Chrome's profile-specific command line
        # pins creation to the shared profile even if another profile is in the foreground.
        staging = ROOT / '.browser-tabs'
        staging.mkdir(mode=0o700, exist_ok=True)
        file = staging / (uuid.uuid4().hex + '.html')
        file.write_text('<!doctype html><title>Claude Chooser · Connecting browser</title><body style="font:20px system-ui;padding:50px">Connecting this terminal to your Chrome profile…</body>')
        os.chmod(file, 0o600)
        marker = file.as_uri()
        environment = chrome_environment()
        with (ROOT / '.chrome-launch.log').open('ab') as log:
            os.chmod(log.name, 0o600)
            launch = subprocess.Popen([CHROME, '--profile-directory=' + chrome_profile(), marker],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, start_new_session=True, env=environment)
        deadline = time.monotonic() + 20
        page_id = None
        while time.monotonic() < deadline:
            result = self.call('list_pages', {})
            if not self.cleaned_bootstrap_tabs:
                for page in pages(result):
                    if page['url'] != marker and (page['url'].startswith(staging.as_uri() + '/') or page['url'].startswith('about:blank#claude-chooser-')):
                        self.call('close_page', {'pageId': page['id']})
                self.cleaned_bootstrap_tabs = True
            page_id = next((page['id'] for page in pages(result) if page['url'] == marker), None)
            if page_id is not None:
                break
            time.sleep(.1)
        if page_id is None:
            raise RuntimeError('The new shared-profile tab was not visible to Chrome’s connection '
                f'(launcher status {launch.poll()}, {len(pages(result))} listed pages). '
                'Reconnect Chrome while the shared profile is open; no other profile was used.')
        self.call('select_page', {'pageId': page_id, 'bringToFront': not arguments.get('background', False)})
        try:
            return self.call('navigate_page', {**{k: arguments[k] for k in ('url', 'timeout') if k in arguments}, 'pageId': page_id, 'type': 'url'})
        except Exception:
            self.call('close_page', {'pageId': page_id})
            raise
        finally:
            file.unlink(missing_ok=True)


def pages(result):
    return result.get('structuredContent', {}).get('pages', [])


def private_result(result, owned):
    result = json.loads(json.dumps(result))
    structured = result.get('structuredContent', {})
    for name in ('pages', 'openedPages'):
        if name in structured:
            structured[name] = [page for page in structured[name] if page.get('id') in owned]
    # Google's text response mirrors its structured page list. Strip other
    # terminals' rows there as well, without touching snapshots/console output.
    for content in result.get('content', []):
        if content.get('type') != 'text':
            continue
        output = []
        page_section = False
        for line in content['text'].splitlines():
            if line.startswith('## '):
                page_section = line in ('## Pages', '## Opened pages')
            if page_section and ': ' in line and line.split(':', 1)[0].isdigit():
                if int(line.split(':', 1)[0]) not in owned:
                    continue
            output.append(line)
        content['text'] = '\n'.join(output)
    return result


class BrowserBroker:
    def __init__(self, upstream):
        self.upstream = upstream
        self.lock = threading.Lock()
        self.sessions = {}
        self.generation = None

    def request(self, session, method, params):
        with self.lock:
            self.upstream.start()
            if self.generation != self.upstream.generation:
                self.sessions.clear()
                self.generation = self.upstream.generation
            if method == 'initialize':
                return {'protocolVersion': params.get('protocolVersion', '2024-11-05'),
                    'capabilities': {'tools': {}},
                    'serverInfo': {'name': 'claude-chooser-chrome', 'version': '1.0'},
                    'instructions': 'All terminals share one signed-in Chrome profile, but each terminal can only use its own tabs. Use new_page for another tab.'}
            if method == 'ping':
                return {}
            if method == 'tools/list':
                tools = self.upstream.request(method, params)['tools']
                result = []
                for tool in tools:
                    if tool['name'] not in TOOLS:
                        continue
                    tool = json.loads(json.dumps(tool))
                    tool.pop('outputSchema', None)
                    if tool['name'] == 'new_page':
                        tool['inputSchema'].get('properties', {}).pop('isolatedContext', None)
                    result.append(tool)
                return {'tools': result}
            if method != 'tools/call':
                raise RuntimeError('Unsupported browser request: ' + method)
            name, arguments = params['name'], dict(params.get('arguments', {}))
            if name not in TOOLS:
                raise RuntimeError('That tool is not available in shared Chrome.')
            if arguments.get('isolatedContext') is not None:
                raise RuntimeError('Use the shared profile; isolated contexts are disabled.')
            current = self.sessions.setdefault(session, {'owned': set(), 'selected': None})
            owned = current['owned']
            if name == 'new_page':
                listing = {'structuredContent': {'pages': [{'id': i} for i in owned]}}
            elif not owned:
                listing = self.upstream.new_page({'url': 'about:blank', 'background': True})
                selected = next((p['id'] for p in pages(listing) if p.get('selected')), None)
                if selected is not None:
                    owned.add(selected)
                    current['selected'] = selected
            else:
                listing = self.upstream.call('list_pages', {})
            if listing.get('structuredContent', {}).get('reconnected'):
                self.sessions.clear()
                current = {'owned': set(), 'selected': None}
                self.sessions[session] = current
                owned = current['owned']
            owned.intersection_update(page['id'] for page in pages(listing))
            if name != 'new_page' and not owned:
                seed = self.upstream.new_page({'url': 'about:blank', 'background': True})
                selected = next((p['id'] for p in pages(seed) if p.get('selected')), None)
                if selected is None:
                    raise RuntimeError('Chrome did not identify the new terminal tab.')
                owned.add(selected)
                current['selected'] = selected
            requested = arguments.get('pageId')
            if requested is not None and requested not in owned:
                raise RuntimeError('That tab belongs to another terminal or was closed. Use list_pages or new_page.')
            if name != 'new_page':
                selected = requested if requested is not None else current['selected']
                if selected not in owned:
                    selected = min(owned)
                self.upstream.call('select_page', {'pageId': selected})
                current['selected'] = selected
            result = self.upstream.new_page(arguments) if name == 'new_page' else self.upstream.call(name, arguments)
            structured = result.get('structuredContent', {})
            if name == 'new_page':
                selected = next((p['id'] for p in pages(result) if p.get('selected')), None)
                if selected is None:
                    raise RuntimeError('Chrome did not identify the newly opened tab.')
                owned.add(selected)
                current['selected'] = selected
            for page in structured.get('openedPages', []):
                owned.add(page['id'])
            if name == 'close_page' and arguments['pageId'] not in {p['id'] for p in pages(result)}:
                owned.discard(arguments['pageId'])
                if current['selected'] not in owned:
                    current['selected'] = min(owned) if owned else None
            return private_result(result, owned)


def chrome_environment():
    environment = dict(os.environ)
    for key in list(environment):
        if key.startswith(('XPC_', '__CF', 'CODEX_', 'BROWSER_USE_', 'DYLD_')):
            environment.pop(key, None)
    return environment


def run_broker():
    ROOT.mkdir(mode=0o700, exist_ok=True)
    lock = (ROOT / '.shared-chrome.lock').open('a')
    os.chmod(lock.name, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return
    SOCKET.unlink(missing_ok=True)
    (ROOT / '.shared-chrome.pid').write_text(str(os.getpid()))
    os.chmod(ROOT / '.shared-chrome.pid', 0o600)
    broker = BrowserBroker(Upstream())

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            for line in self.rfile:
                try:
                    request = json.loads(line)
                    result = broker.request(request['session'], request['method'], request.get('params', {}))
                    response = {'result': result}
                except Exception as error:
                    response = {'error': str(error)}
                self.wfile.write((json.dumps(response) + '\n').encode())
                self.wfile.flush()

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    with Server(str(SOCKET), Handler) as server:
        os.chmod(SOCKET, 0o600)
        server.serve_forever()


def connect():
    ROOT.mkdir(mode=0o700, exist_ok=True)
    for attempt in range(60):
        client = socket.socket(socket.AF_UNIX)
        try:
            client.connect(str(SOCKET))
            return client
        except (ConnectionRefusedError, FileNotFoundError):
            client.close()
            if attempt == 0:
                with (ROOT / '.shared-chrome.log').open('ab') as log:
                    os.chmod(log.name, 0o600)
                    subprocess.Popen([sys.executable, str(Path(__file__).resolve()), '--broker'],
                        stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            time.sleep(.05)
    raise RuntimeError('Could not start the shared Chrome connection.')


def run_client():
    session = os.environ.get('CCS_BROWSER_SESSION') or str(uuid.uuid4())
    with connect() as connection, connection.makefile('rwb', buffering=0) as stream:
        for line in sys.stdin:
            request = json.loads(line)
            if 'id' not in request:
                continue
            stream.write((json.dumps({'session': session, 'method': request['method'], 'params': request.get('params', {})}) + '\n').encode())
            response = json.loads(stream.readline())
            if 'error' in response:
                if request['method'] == 'tools/call':
                    response = {'result': {'isError': True, 'content': [{'type': 'text', 'text': response['error']}]}}
                else:
                    response = {'error': {'code': -32603, 'message': response['error']}}
            print(json.dumps({'jsonrpc': '2.0', 'id': request['id'], **response}), flush=True)


if __name__ == '__main__':
    if '--broker' in sys.argv:
        run_broker()
    else:
        run_client()
