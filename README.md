# Claude Chooser

A native macOS app for running coding agents in tabs, each on the account you pick.
Claude Code, OpenAI Codex CLI and xAI Grok CLI work side by side.

![Claude Chooser](assets/screenshot.png)

- **One window, many terminals.** Tabs and windows, each with its own account.
- **Switch accounts mid-conversation.** Click another account and the same
  conversation continues there. The app stops the CLI and resumes the exact
  session on the new sign-in. Useful when one plan reaches its usage limit.
- **Claude, Codex and Grok.** Add as many accounts of each as you have. A tab can
  move from Claude to Codex and back, and each tool returns to its own conversation.
- **Everything else stays shared.** History, settings, skills, MCP servers and
  session files are shared between accounts of the same tool. Only the sign-in is separate.
- **Files in, too.** Paste or drop images and files into a terminal.

Free and open source under the MIT license. Not affiliated with Anthropic, OpenAI or xAI.

## Install

You need macOS 14 or later, the Xcode command line tools (`xcode-select --install`),
and at least one of the CLIs: [Claude Code](https://docs.anthropic.com/en/docs/claude-code),
[Codex](https://github.com/openai/codex) or Grok.

```sh
git clone https://github.com/leonsasson/claude-chooser.git
cd claude-chooser
./install.sh
```

This builds `~/Applications/Claude Chooser.app` and installs the `ccs` helper into
`~/.local/bin`. The first install creates a local code-signing identity in its own
keychain (`~/.local/share/claude-chooser-signing`) so macOS privacy permissions survive
updates. Pass `--adhoc` to skip it.

For the `ccs` shell commands, add this to `~/.zshrc`:

```sh
eval "$(ccs init zsh)"
```

## Accounts

Your existing sign-ins show up on their own: `~/.claude` as your main Claude
account, `~/.codex` as Codex and `~/.grok` as Grok.

To add another account, open the sidebar (⌥⌘S) and choose **Manage accounts → Add
Claude / Codex / Grok Account…**. A sign-in tab opens; sign in to that account in the
browser. If the browser is already signed in to a different account, sign out there first.

From the shell:

```sh
ccs add work --email you@work.com        # another Claude account
ccs add codex:work                       # another Codex account
ccs add grok:side                        # another Grok account
ccs login codex:work                     # sign in again
ccs list                                 # every account and who it is signed in as
```

Each account row has a **…** menu with **Reconnect Account** and **Remove Account**.
Removed accounts can be restored from **Manage accounts**.

Use accounts you are entitled to use, and follow each provider's terms.

## Using it

| | |
|---|---|
| ⌘T | New tab on the current account |
| ⇧⌘N | New window |
| ⇧⌘D | Move this tab to its own window, process and all |
| ⌥⌘S | Show or hide the account sidebar |
| ⇧⌘A | Attach files |
| ⌘W / ⇧⌘W | Close tab / window |

Click an account to switch the selected tab. Switch while the agent is waiting for
you: a running turn is interrupted. **Stop** pauses a tab; **Open** resumes its
conversation. Quitting saves every tab, window and conversation, and they come back
on the next launch.

**Skip permission prompts** in the sidebar starts each tool without its approval
prompts (`--dangerously-skip-permissions`, `--dangerously-bypass-approvals-and-sandbox`,
`--always-approve`). It is off by default. Turn it on only if you accept that the
agents run commands and edit files without asking.

## Settings

Optional files in `~/.claude-profiles`:

`.chooser.json`

```json
{
  "appendSystemPrompt": "Extra instructions for every Claude terminal.",
  "claudeArgs": [], "codexArgs": [], "grokArgs": [],
  "skipPermissions": false
}
```

`.labels.json` renames accounts in the sidebar:

```json
{"default": {"name": "Personal"}, "codex:work": {"name": "Work Codex"}}
```

## How it works

Each CLI keeps its sign-in in a config folder chosen by an environment variable.

| Tool | Main account | Extra accounts | Variable |
|---|---|---|---|
| Claude Code | `~/.claude` | `~/.claude-profiles/<name>` | `CLAUDE_CONFIG_DIR` |
| Codex | `~/.codex` | `~/.codex-profiles/<name>` | `CODEX_HOME` |
| Grok | `~/.grok` | `~/.grok-profiles/<name>` | `GROK_HOME` |

An extra account's folder holds its own sign-in and symlinks everything else back to
the main folder: settings, skills, prompts, MCP servers and session history. That is
why a conversation can be resumed on any account of the same tool. Sign-in files,
secrets and per-process sockets are never linked (see the `private` lists in
[`cli/ccs_agents.py`](cli/ccs_agents.py) and `SHARED_*` in [`cli/ccs`](cli/ccs)).
For Claude, `ccs sync` also shares MCP server definitions and MCP sign-ins between
accounts; the Claude sign-in itself is never copied.

The app is SwiftUI with [SwiftTerm](https://github.com/migueldeicaza/SwiftTerm) for the
terminals. `ccs` is a Bash and Python helper the app calls to list, add and launch accounts.
Nothing is sent anywhere by the app; the CLIs talk to their own services as usual.

Known limits: Codex switching between two different ChatGPT accounts relies on the
shared session files and has been tested with stand-in CLIs, not two real paid
accounts. Grok and Codex have no Chrome bridge (see below).

## Optional: shared Chrome

[`extras/shared-chrome`](extras/shared-chrome) lets every Claude terminal drive one
signed-in Chrome profile, with each terminal limited to its own tabs.

## Development

```sh
python3 -m unittest discover -s tests          # CLI and account tests
sh app/check-attachments.sh                    # attachment importer checks

# A disposable copy of the app with example accounts and stand-in CLIs:
python3 tests/make_qa_home.py /tmp/qa-home
python3 app/install.py --app-path "/tmp/Claude Chooser QA.app" --test-home /tmp/qa-home --adhoc
open "/tmp/Claude Chooser QA.app"
python3 tests/qa_switching.py /tmp/qa-home      # drives it through every kind of switch
```

Test builds read commands from `<test-home>/.qa/`; normal installs never do.
`assets/make_icon.py` draws the app icon.

## License

MIT. SwiftTerm is MIT licensed by Miguel de Icaza.
Claude is a trademark of Anthropic. Codex is a trademark of OpenAI. Grok is a
trademark of xAI. This project is independent and not endorsed by any of them.
