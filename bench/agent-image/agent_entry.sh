#!/bin/sh
# Run a command in an agent container, handing Claude Code the login token through a pipe.
#
#   docker exec -i <container> /opt/bench/agent_entry.sh <timeout-seconds> claude -p ...
#
# The harness writes the token to stdin and closes it. Claude Code reads it from that descriptor,
# named by CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR, so the token is never in an environment:
# not in `docker run -e` (persisted in the daemon's container config on disk), not in `docker exec -e`
# (on the host's command line), and not in what the Bash tool's children inherit (an agent that runs
# `env` must not print it into the logs and the model's context).
# An access token alone cannot be refreshed: there is no refresh token here, and the refresh host is
# not on the egress allowlist.
set -eu
limit=$1
shift
exec 3<&0 </dev/null
CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR=3
export CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR
exec timeout --kill-after=15 "$limit" "$@"
