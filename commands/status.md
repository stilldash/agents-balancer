---
description: Show machine health, the heavy-work queue and live agent sessions
allowed-tools: Bash(*/bin/agents-balancer status*), Bash(*/bin/agents-balancer sessions*)
---
Run these and summarise in a few lines (memory and gate, what runs and waits, the busiest live sessions):

!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" status`
!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" sessions --live`
