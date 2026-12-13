#!/bin/bash
# usage: run_agw.sh config logfile   (fake env secrets)
cd /home/rohan/zeroclaw-setup/spike/phase0
export SESSION_KEY=0000000000000000000000000000000000000000000000000000000000000000
export MCP_AGENT_A_TOKEN=MCP-A-env-token
export TG_REAL_TOKEN="123456:REAL-FAKE-TOKEN"
export AGENT_A_KEY=AGENT-A-KEY-env ANTHROPIC_REAL_KEY=REAL-ANTH-ENV-777
exec ../downloads/agentgateway/agentgateway-linux-amd64 -f "$1" > "$2" 2>&1
