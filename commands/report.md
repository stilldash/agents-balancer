---
description: Morning report — heavy tasks, queue waits, watchdog pauses/kills and tokens since the night began
argument-hint: "[since, e.g. 12h]"
allowed-tools: Bash(*/bin/agents-balancer report*)
---
!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" report $ARGUMENTS`

Summarise the report above in 3-5 lines and point out anything that needs attention (kills, long waits, limits close to 100%).
