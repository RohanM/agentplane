#!/bin/bash
# stop phase0 processes: agentgateway by comm name, mocks via logs/*.pid
cd /home/rohan/zeroclaw-setup/spike/phase0
pkill -x agentgateway-li
pkill -x zeroclaw
for f in logs/*.pid; do [ -f "$f" ] && kill "$(cat "$f")" 2>/dev/null; rm -f "$f"; done
