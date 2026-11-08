"""The agent's login: read from the host credentials file at agent start, handed over stdin only.

The token never goes on a command line, into an environment passed to docker, into a file, or into a
log. The refresh token is never read. Nothing here refreshes the login: if the access token is about
to expire, the run refuses to start the agent and tells the operator what to do.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

CRED = Path(os.environ.get("CLAUDE_CREDENTIALS", str(Path.home() / ".claude" / ".credentials.json")))


class TokenRefused(Exception):
    """The operator has to act before an agent can start."""


class Token:
    """A secret with a repr that cannot leak it."""

    __slots__ = ("value", "expires_at")

    def __init__(self, value: str, expires_at: float) -> None:
        self.value, self.expires_at = value, expires_at

    def __repr__(self) -> str:
        return f"Token(<redacted>, {self.remaining_s():.0f}s left)"

    __str__ = __repr__

    def remaining_s(self) -> float:
        return self.expires_at - time.time()


def read_token(min_lifetime_s: float, what: str = "one agent may run") -> Token:
    """The current access token, or TokenRefused if it would not outlive `what` (one invocation, or a whole run)."""
    try:
        oauth = json.loads(CRED.read_text())["claudeAiOauth"]
        value, expires_ms = oauth["accessToken"], oauth["expiresAt"]
    except (OSError, ValueError, KeyError) as exc:
        raise TokenRefused(f"cannot read the access token from {CRED}: {type(exc).__name__}") from None
    token = Token(value, expires_ms / 1000)
    if token.remaining_s() < min_lifetime_s:
        raise TokenRefused(
            f"the access token in {CRED} has {token.remaining_s() / 60:.0f} min left, less than the "
            f"{min_lifetime_s / 60:.0f} min {what}. Containers are not allowed to refresh it. "
            "Use Claude Code once on the host so it refreshes its login (for example `claude auth status`, "
            "then any prompt), check `~/.claude/.credentials.json` has a later expiry, and rerun."
        )
    return token
