# shellcheck shell=bash
# shellcheck disable=SC2028 # the \n is meant literally: JSON escapes, as pi prints them
# What each run on the fake Trellis host prints, as pi would: a reply with a
# tool call, the tool's result, then a final answer. The pauses let the test
# watch the transcript grow.
cat >/dev/null
sleep 1
echo '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"Looking around first."},{"type":"toolCall","id":"c1","name":"bash","arguments":{"command":"ls"}}],"stopReason":"toolUse"}}'
echo '{"type":"tool_execution_end","toolCallId":"c1","toolName":"bash","result":{"content":[{"type":"text","text":"README.md\n<img src=x onerror=alert(1)>"}]},"isError":false}'
sleep 2
echo '{"type":"message_end","message":{"role":"assistant","content":[{"type":"text","text":"The answer is 42."}],"stopReason":"stop"}}'
