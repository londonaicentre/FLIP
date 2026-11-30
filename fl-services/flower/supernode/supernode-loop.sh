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

# Runs flower-supernode forever. The SuperLink refuses a SuperNode it was not started for and loses its
# in-memory state on restart; flwr then exits (with status 0 even so), so any exit means "try again".
# Only SIGTERM/SIGINT stop the loop, and they reach the child first.
set -u

interval="${FLIP_SUPERNODE_RETRY_SECONDS:-2}"
child=""
stop=0
state=""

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

while [ "$stop" -eq 0 ]; do
  flower-supernode "$@" &
  child=$!
  sleep "$interval" &
  wait $!
  # Still running after a full retry interval: the SuperLink accepted it.
  if [ "$stop" -eq 0 ] && kill -0 "$child" 2>/dev/null; then
    note connected "connected"
  fi
  code=0
  while wait "$child"; code=$?; [ "$code" -ge 128 ] && [ "$stop" -eq 0 ] && kill -0 "$child" 2>/dev/null; do :; done
  [ "$stop" -eq 0 ] || { wait "$child" 2>/dev/null; break; }
  child=""
  note waiting "waiting for the SuperLink (exit $code)"
  sleep "$interval" &
  wait $!
done
exit 0
