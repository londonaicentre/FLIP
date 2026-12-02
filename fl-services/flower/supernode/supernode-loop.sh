#!/usr/bin/env bash
# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# Runs flower-supernode until it is stopped, or until it cannot run. The SuperLink refuses a SuperNode it was not
# started for (all run long, for a trust the run did not select) and loses its in-memory state on restart; flwr
# then exits, so such an exit means "try again". Only SIGTERM/SIGINT stop the loop cleanly, and they reach the
# child first.
#
# The loop exits non-zero, so that Compose and Kubernetes show the failure, when flower-supernode cannot be run
# (126, 127) or is given arguments it does not take (2), and once it has failed fast (within
# $FLIP_SUPERNODE_FAST_EXIT_SECONDS of starting) $FLIP_SUPERNODE_MAX_FAST_FAILURES times in a row over at least
# $FLIP_SUPERNODE_FAST_FAILURE_WINDOW_SECONDS. A refusal is not a failure: flwr says so with its connection
# error's code, "Exit Code: 305", which the loop picks out of the SuperNode's output as it passes it through.
# A clean exit (0) is not one either.
#
# The loop touches $FLIP_SUPERNODE_HEARTBEAT_FILE every retry interval, admitted or not: a trust that a run
# did not select is refused all run long, so its SuperNode's own port is closed most of the time, and the
# trust's probes check this file instead.
set -u

interval="${FLIP_SUPERNODE_RETRY_SECONDS:-2}"
heartbeat="${FLIP_SUPERNODE_HEARTBEAT_FILE:-/tmp/supernode-loop.alive}"
fast_exit="${FLIP_SUPERNODE_FAST_EXIT_SECONDS:-10}"
max_fast="${FLIP_SUPERNODE_MAX_FAST_FAILURES:-10}"
fast_window="${FLIP_SUPERNODE_FAST_FAILURE_WINDOW_SECONDS:-300}"
child=""
stop=0
state=""
beat_warned=0
fast_failures=0
first_failure=0
# flwr's refusal line from the last SuperNode's output, if it printed one, and nothing else of it; without this
# file every exit counts as a refusal. Each SuperNode gets its own pair of files ($current, $current.done): a
# filter that outlives its SuperNode cannot touch the next one's.
output=$(mktemp "${TMPDIR:-/tmp}/supernode-loop.XXXXXX" 2>/dev/null) || {
  output=""
  echo "supernode: WARNING: cannot create a temporary file; a SuperNode that keeps failing is retried regardless"
}
iteration=0
current=""
trap '[ -n "$output" ] && rm -f "$output" "$output".*' EXIT

# shellcheck disable=SC2329  # invoked by the trap
on_signal() {
  stop=1
  [ -n "$child" ] && kill -TERM "$child" 2>/dev/null
}
trap on_signal TERM INT

# Log only when the state changes, so a SuperLink that is down for an hour is one line.
note() {
  [ "$state" = "$1" ] && return
  state="$1"
  echo "supernode: $2"
}

# A heartbeat that cannot be written fails the trust's probes, which restart the pod: say why, once.
beat() {
  touch "$heartbeat" 2>/dev/null && return
  [ "$beat_warned" -eq 1 ] && return
  beat_warned=1
  echo "supernode: WARNING: cannot write the heartbeat file $heartbeat; probes that check it will fail"
}

# Interruptible: a signal ends the wait, not only the sleep.
pause() {
  sleep "$interval" &
  wait $!
}

# Whether the last SuperNode printed flwr's connection error, which it does just before exiting. The filter ends a
# moment after the SuperNode, or later while a process it started holds its output open: wait up to 2 s.
refused() {
  [ -n "$output" ] || return 0
  local waited=0
  while [ ! -e "$current.done" ] && [ "$waited" -lt 40 ]; do
    sleep 0.05
    waited=$((waited + 1))
  done
  grep -q "Exit Code: 305" "$current"
}

while [ "$stop" -eq 0 ]; do
  beat
  started=$SECONDS
  if [ -n "$output" ]; then
    iteration=$((iteration + 1))
    current="$output.$iteration"
    rm -f "$output.$((iteration - 1))" "$output.$((iteration - 1)).done"
    flower-supernode "$@" > >(tee >(grep --line-buffered -F "Exit Code: 305" > "$current"
      touch "$current.done")) 2>&1 &
  else
    flower-supernode "$@" &
  fi
  child=$!
  pause
  # Still running after a full retry interval: started, which is not yet admitted to a run.
  if [ "$stop" -eq 0 ] && kill -0 "$child" 2>/dev/null; then
    note started "started"
  fi
  # Beat while the SuperNode runs; a run can last hours.
  while [ "$stop" -eq 0 ] && kill -0 "$child" 2>/dev/null; do
    beat
    pause
  done
  [ "$stop" -eq 0 ] || { wait "$child" 2>/dev/null; break; }
  wait "$child"
  code=$?
  child=""
  case "$code" in
    126 | 127 | 2)
      echo "supernode: flower-supernode cannot run (exit $code); stopping"
      exit "$code"
      ;;
  esac
  was_refused=0
  [ "$code" -ne 0 ] && refused && was_refused=1
  if [ "$code" -ne 0 ] && [ "$was_refused" -eq 0 ] && [ $((SECONDS - started)) -lt "$fast_exit" ]; then
    [ "$fast_failures" -eq 0 ] && first_failure=$started
    fast_failures=$((fast_failures + 1))
    if [ "$fast_failures" -ge "$max_fast" ] && [ $((SECONDS - first_failure)) -ge "$fast_window" ]; then
      echo "supernode: flower-supernode failed $fast_failures times in a row, each within ${fast_exit} s of" \
        "starting, over $((SECONDS - first_failure)) s (last exit $code); stopping"
      exit "$code"
    fi
  else
    fast_failures=0
  fi
  if [ "$was_refused" -eq 1 ]; then
    note "waiting:refused" "not admitted by the SuperLink (normal while a run excludes this trust; if it persists \
on an idle net, check that this trust's key is registered with the hub and that its CA certificate matches)"
  else
    note "waiting:$code" "waiting for the SuperLink (exit $code)"
  fi
  beat
  pause
done
exit 0
