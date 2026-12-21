# shellcheck shell=bash
# A scripted gardener on the fake Trellis host. It acts only on goals whose
# charter says PLAN-WITH-TOOLS, through Tendril's MCP server, sending its name
# in x-trellis-agent as the Trellis gateway does.
prompt=$(cat)
say() {
  printf '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"%s"}],"stopReason":"stop"}}\n' "$1"
}
if ! grep -q 'PLAN-WITH-TOOLS' <<<"$prompt"; then
  say "Nothing to do."
  exit 0
fi
goal=$(grep -o 'gardener of goal G-[0-9]*' <<<"$prompt" | grep -o 'G-[0-9]*')
call() {
  local out
  out=$(curl -sf "$TENDRIL_MCP" -H 'content-type: application/json' \
    -H 'accept: application/json, text/event-stream' -H 'mcp-protocol-version: 2025-06-18' \
    -H "x-trellis-agent: $AGENT" \
    -d "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"tools/call\",\"params\":{\"name\":\"$1\",\"arguments\":$2}}")
  if grep -q '"isError":true' <<<"$out"; then
    echo "tool $1 refused: $out" >&2
    exit 1
  fi
}
if grep -q 'The operator created this goal.' <<<"$prompt"; then
  call create_task '{"title":"Answer it","brief":"What is the answer?","profile":"sprout"}'
  call set_journal '{"journal":"Planned one task to find the answer."}'
  say "Planned one task."
fi
if grep -q 'How is it going?' <<<"$prompt"; then
  done=$(grep -c '\[Done\] Answer it' <<<"$prompt" || true)
  if [[ $done == 1 ]]; then reply="The task is done: the answer is 42."; else reply="Still working on it."; fi
  call comment "{\"item\":\"$goal\",\"body\":\"$reply\"}"
  say "Replied."
fi
