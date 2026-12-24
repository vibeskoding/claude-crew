# Notice

claude-crew, a catalog of role-based agents, skills, and a working agreement for Claude Code (plugin name
`agent-crew`, repository [github.com/vibeskoding/claude-crew](https://github.com/vibeskoding/claude-crew)).

## Copyright and licence

Copyright (c) 2026 Vibeskoding.

claude-crew is open-source software released under the MIT License. The full licence text is in the
[`LICENSE`](LICENSE) file.

## Trademarks

claude-crew is an independent, unofficial project. It is not affiliated with, endorsed by, or sponsored by
Anthropic. Claude and Claude Code are trademarks of Anthropic PBC.

GitHub, Git, Python, Playwright, Chromium, Docker, Kubernetes, Helm, Terraform, OpenTofu, AWS, Azure, Google Cloud,
OpenAI, OWASP, MITRE ATT&CK, Sigma, Mermaid, and other product names belong to their respective owners. claude-crew
names them only to describe compatibility or to refer to them in its agents and skills; it is not affiliated with,
endorsed by, or sponsored by any of them.

## Interoperability

claude-crew works with Claude Code, which the user installs, signs in to, and uses under Anthropic's own terms.

- claude-crew contains no code, images, or other material from Anthropic.
- The installer writes agents, skills, a working-agreement block in `CLAUDE.md`, and hook entries in `settings.json`
  into the Claude Code configuration folder the user chooses: a project's `.claude/`, or `~/.claude` (or
  `CLAUDE_CONFIG_DIR`) for a global install. It backs up every file before it changes it.
- claude-crew never uses, stores, or forwards Claude account credentials or session tokens.

## Third-party software

claude-crew ships no third-party code. Its runtime uses only the Python standard library. At run time it calls
programs the user has installed, unmodified: `git`, `python3`, and, for the optional GPU probe, the project's own
Playwright and its browser.

## Privacy

claude-crew has no telemetry. Its only network access is the self-update, when the user turns it on (`auto` or
`notify`): `git ls-remote` and `git clone` against the update repository stored in `update.json`, by default
`https://github.com/vibeskoding/claude-crew.git`. Everything else stays on the machine where it runs.
