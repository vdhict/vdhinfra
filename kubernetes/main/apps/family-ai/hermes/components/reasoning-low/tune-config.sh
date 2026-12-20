#!/bin/sh
# initContainer tune-config (uid 10000), after seed-once: set agent.reasoning_effort in /opt/data/config.yaml from
# HERMES_REASONING_EFFORT. Why (tsk-2026-12-20-991, measured): with reasoning "none" the Studio model (thinking off)
# answers "onthoud dat ..." with a confirmation and no memory tool call (2 of 3 prompts, tool_turns=0, memory empty);
# with thinking on the same prompt makes the tool call. Empty value: no change.
set -eu
E="${HERMES_REASONING_EFFORT:-}"
[ -n "$E" ] || { echo "tune-config: no value, config untouched"; exit 0; }
case "$E" in none|minimal|low|medium|high) ;; *) echo "tune-config: FATAL bad value" >&2; exit 1 ;; esac
F=/opt/data/config.yaml
[ -f "$F" ] || { echo "tune-config: FATAL no config.yaml" >&2; exit 1; }
before=$(grep -c '^  reasoning_effort: ' "$F" || true)
[ "$before" = 1 ] || { echo "tune-config: FATAL expected exactly one reasoning_effort line, found $before" >&2; exit 1; }
sed -i "s/^  reasoning_effort: .*/  reasoning_effort: \"$E\"/" "$F"
grep -q "^  reasoning_effort: \"$E\"\$" "$F" || { echo "tune-config: FATAL write not verified" >&2; exit 1; }
echo "tune-config: agent.reasoning_effort set to $E"
