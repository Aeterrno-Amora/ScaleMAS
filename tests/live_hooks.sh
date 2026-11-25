#!/bin/bash
# Live check of the activity hooks with the real CLIs: launches PRESETS (default: fable astra carbon) on a private
# tmux server in a scratch project, prints `scalemas ps` whenever it changes, and kills the server on exit.
# Expect each agent to go running -> working -> idle.  While it runs, attach from another terminal with the
# printed command and press Esc in a working agent to check that an interrupt ends as idle.
set -e
unset TMUX
export TMUX_TMPDIR=$(mktemp -d)
trap 'tmux -L scalemas kill-server 2>/dev/null; echo "server killed; project kept in $P"' EXIT
P=$(mktemp -d /tmp/smas-hooks.XXXX)
cd "$P"
scalemas init >/dev/null
cat > .substrate/GOAL.md <<'EOF'
This is a test of the harness, not a real task. Publish one message with subject "hello from <your name>"
and body "ok", then run the shell command `sleep 20`, then end your turn. Do nothing else.
EOF
scalemas launch ${@:-fable astra carbon}
echo "attach: cd $P && TMUX_TMPDIR=$TMUX_TMPDIR scalemas attach"
last=
for i in $(seq 120); do
    now=$(scalemas ps)
    [ "$now" != "$last" ] && { date +%T; echo "$now"; echo; last=$now; }
    sleep 2
done
