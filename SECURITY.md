# Security Policy

## Supported versions

Only the latest release receives security fixes.

## Reporting a vulnerability

Please **do not** open a public issue for security problems. Report privately through GitHub:
[Report a vulnerability](https://github.com/stilldash/agents-balancer/security/advisories/new).

Include what you found, how to reproduce it, and the impact you expect. You'll get an
acknowledgement within a few days, and we'll keep you updated until a fix ships.

## Scope

agents-balancer runs locally and sends no data over the network (the optional offload
feature uses your own ssh). Relevant reports include, for example:

- another local process or a web page driving the panel's local API (it binds 127.0.0.1 only,
  needs a per-run token and a loopback Host header);
- ways to make the watchdog pause or kill processes outside agent process trees;
- unsafe handling of `~/.claude/settings.json`, the pi extension, the state files or the
  service units it writes;
- problems in the release pipeline or the bundled CLI inside the desktop app.
