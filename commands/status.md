---
description: Show machine health, the heavy-work queue, live agent sessions and subscription limits
allowed-tools: Bash(*/bin/agents-balancer status*), Bash(*/bin/agents-balancer sessions*), Bash(*/bin/agents-balancer limits*)
---
Run these and summarise in a few lines (memory and gate, what runs and waits, the busiest live sessions, limits):

!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" status`
!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" sessions --live`
!`"${CLAUDE_PLUGIN_ROOT}/bin/agents-balancer" limits`
