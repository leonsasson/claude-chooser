# Shared Chrome (optional)

Gives every Claude terminal in the app the same signed-in Chrome profile through
Google's [chrome-devtools-mcp](https://github.com/ChromeDevTools/chrome-devtools-mcp),
while each terminal can only see and close its own tabs. A small broker
(`shared_chrome.py`) serializes all terminals through one DevTools connection.

1. Install the MCP server where the broker expects it:
   `npm install --prefix ~/.local/share/claude-browser chrome-devtools-mcp@1.12.0`
2. In Chrome, open `chrome://inspect/#remote-debugging` and enable remote debugging.
3. Name the profile to share in `~/.claude-profiles/.chooser.json`:
   `{"chromeProfileEmail": "you@example.com"}`
4. Run `python3 install_shared.py`. It adds a `chrome-devtools` MCP server to every
   Claude account and backs up the previous definitions under
   `~/.claude-profiles/.backups/`.

Chrome asks you to allow the connection the first time, and again after it restarts.
Cookies are never copied. The broker refuses isolated (signed-out) contexts.
