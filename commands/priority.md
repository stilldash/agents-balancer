---
description: Set the priority of this session or project (high, normal, low, later)
argument-hint: "<high|normal|low|later> [project:<name>|session:<id>|harness:<name>]"
allowed-tools: Bash(*/bin/agents-balancer priority*)
---
The user wants to change an agents-balancer priority: "$ARGUMENTS".
Levels: high > normal > low > later (later work waits until the user steps away).
If no target is given, use `project:<basename of the current working directory>`.
Run `"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" priority set <target> <level>` and then
`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" priority list`, and report the result in one line.
