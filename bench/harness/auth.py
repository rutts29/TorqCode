"""The agent's login: read on the host at each agent start, handed over stdin only.

The token never goes on a command line, into an environment passed to docker, into a file, or into a
log. The refresh token is never read. Nothing here refreshes the login.

Two sources (run.py --token-source):

  host      (the default) the host's own account login, `~/.claude/.credentials.json`: an access token
            with a real expiry, about 8 hours after Claude Code on the host last refreshed it. A container
            holds a copy of the access token only and cannot refresh it.
  env-file  a long-lived token the operator made once with `claude setup-token` (one year, documented at
            code.claude.com/docs/en/authentication.md#generate-a-long-lived-token), kept in
            ~/.config/fleet/cloud.env (mode 600) as FLEET_CLAUDE_OAUTH_TOKEN. It has no expiry the harness can
            read, so none is checked. Its shape is checked: an API key (sk-ant-api...) would bill API credits
            instead of the account and is refused. FLEET_REMOTE_CLAUDE_TOKEN, the cloud runner's key,
            is never read here: what kind of key it is is not on record.

Both go to the container the same way, over the stdin of `docker exec` to file descriptor 3
(bench/agent-image/agent_entry.sh), never as an environment variable the Bash tool's children inherit.

With the host source each agent invocation, not the run, is checked (driver.Runner.invoke): its start waits,
outside the measured wall-clock, until the host's token outlives the invocation's own safety stop (the same
`hard_stop_s` the session then runs under) plus margins (`invocation_need_s`, `wait_for_token`). The stop is never
lowered to fit a shorter token: a lowered stop could cut only sessions that stay long in fleet's lane, which are S3's,
and the cut tasks were then dropped from both arms (reviews/2026-11-12/gate-review.md, finding 1). `invocation_hard_s`
stays as a check of the impossible case (a token that changed under the run): a session stopped there is `token_cut`,
and the gate refuses to give a verdict over a run that has one (analysis/pilot_rules.py).
"""
from __future__ import annotations

import json
import math
import re
import os
import stat
import time
from pathlib import Path
from typing import Callable

CRED = Path(os.environ.get("CLAUDE_CREDENTIALS", str(Path.home() / ".claude" / ".credentials.json")))
CLOUD_ENV = Path(os.environ.get("FLEET_CLOUD_ENV", str(Path.home() / ".config" / "fleet" / "cloud.env")))
ENV_FILE_KEY = "FLEET_CLAUDE_OAUTH_TOKEN"
OAUTH_PREFIX = "sk-ant-oat"   # an OAuth token (a login's access token, or setup-token's); an API key is sk-ant-api...
# report.SECRET_PATTERN: the shape the run's secret scan finds a token by. A token the scan could not see is refused.
SCAN_SHAPE = re.compile(r"sk-ant-[a-z]+[0-9]*-[A-Za-z0-9_-]{20,}")
SOURCES = ("host", "env-file", "api-key")
API_KEY_VAR = "FLEET_REMOTE_CLAUDE_TOKEN"  # an API key, billed per token

# Each invocation's need from the host token (driver.Runner.invoke): its safety stop (the container's `timeout` is that plus
# CONTAINER_SLACK_S, and a stopped session gets KILL_GRACE_S before KILL), STOP_MARGIN_S that the stop must keep before the
# token ends, and START_MARGIN_S for the clock to move between the check and the start. invocation_hard_s then never lowers
# the stop: room = need - STOP_MARGIN_S - (time since the check) >= the stop as long as the start follows within START_MARGIN_S.
CONTAINER_SLACK_S = 30.0   # driver.Runner.invoke: agent_entry.sh's timeout is hard + 30
KILL_GRACE_S = 20.0        # budget.KILL_GRACE_S
START_MARGIN_S = 300.0
STOP_MARGIN_S = 120.0
POLL_S = 30.0
WAIT_MAX_S = 10 * 3600.0  # longer than one login's life: a wait past this means nobody renews the login on the host


class TokenRefused(Exception):
    """The operator has to act before an agent can start."""


class Token:
    """A secret with a repr that cannot leak it."""

    __slots__ = ("value", "expires_at", "source")

    def __init__(self, value: str, expires_at: float, source: str = "host") -> None:
        self.value, self.expires_at, self.source = value, expires_at, source

    def __repr__(self) -> str:
        left = "no expiry checked" if math.isinf(self.expires_at) else f"{self.remaining_s():.0f}s left"
        return f"Token(<redacted>, {self.source}, {left})"

    __str__ = __repr__

    def remaining_s(self, now: float | None = None) -> float:
        return self.expires_at - (time.time() if now is None else now)


def _host_token() -> Token:
    try:
        oauth = json.loads(CRED.read_text())["claudeAiOauth"]
        value, expires_ms = oauth["accessToken"], oauth["expiresAt"]
    except (OSError, ValueError, KeyError) as exc:
        raise TokenRefused(f"cannot read the access token from {CRED}: {type(exc).__name__}") from None
    return Token(value, expires_ms / 1000, "host")


def _env_file_token(key: str = ENV_FILE_KEY, oauth_only: bool = True, source: str = "env-file") -> Token:
    """FLEET_CLAUDE_OAUTH_TOKEN from cloud.env. Refused, naming only the problem, when the file is readable by others, the
    key is missing, or the value is not shaped like an OAuth token. The value is never printed."""
    try:
        mode = CLOUD_ENV.stat().st_mode
        text = CLOUD_ENV.read_text()
    except OSError as exc:
        raise TokenRefused(f"cannot read {CLOUD_ENV}: {type(exc).__name__}") from None
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise TokenRefused(f"{CLOUD_ENV} is readable by others (mode {stat.S_IMODE(mode):o}); chmod 600 it first")
    value = None
    for line in text.splitlines():
        k, sep, rest = line.strip().removeprefix("export ").partition("=")
        if sep and k.strip() == key:
            value = rest.strip().strip("'\"")
    if not value:
        raise TokenRefused(f"{key} is not in {CLOUD_ENV}: run `claude setup-token` once on the host and add its output "
                           f"there as {key}=<token>")
    if oauth_only and not value.startswith(OAUTH_PREFIX):
        kind = "an API key, which bills API credits, not the account" if value.startswith("sk-ant-api") else "not an OAuth token"
        raise TokenRefused(f"{key} in {CLOUD_ENV} is {kind}; put the output of `claude setup-token` there")
    if not SCAN_SHAPE.fullmatch(value):
        raise TokenRefused(f"{key} in {CLOUD_ENV} does not have the shape the run's secret scan looks for "
                           "(report.SECRET_PATTERN); a leak of it would go unseen, so it is not used")
    return Token(value, math.inf, source)


def current(source: str = "host") -> Token:
    """The token as the source has it now, unchecked for lifetime."""
    if source == "host":
        return _host_token()
    if source == "env-file":
        return _env_file_token()
    if source == "api-key":  # development runs on an API key: same pipe, no expiry the harness can read
        return _env_file_token(API_KEY_VAR, oauth_only=False, source="api-key")
    raise TokenRefused(f"unknown token source {source!r}; want one of {SOURCES}")


def read_token(min_lifetime_s: float, what: str = "one agent may run", source: str = "host") -> Token:
    """The current token, or TokenRefused if it would not outlive `what`. tools/cloud/fleetcloud.py calls this too."""
    token = current(source)
    if token.remaining_s() < min_lifetime_s:
        raise TokenRefused(
            f"the access token in {CRED} has {token.remaining_s() / 60:.0f} min left, less than the "
            f"{min_lifetime_s / 60:.0f} min {what}. Containers are not allowed to refresh it. "
            "Use Claude Code once on the host so it refreshes its login (for example `claude auth status`, "
            "then any prompt), check `~/.claude/.credentials.json` has a later expiry, and rerun."
        )
    return token


def invocation_need_s(hard_s: float) -> float:
    """What one invocation asks of the host token at its start: the whole safety stop it will run under (`hard_s`, the same
    number driver.Runner.invoke passes to the budget and the container), the container's slack and the kill grace past it,
    and the two margins. A start whose token has less waits (wait_for_token); it is never started with a lower stop."""
    return hard_s + CONTAINER_SLACK_S + KILL_GRACE_S + STOP_MARGIN_S + START_MARGIN_S


def invocation_hard_s(hard_s: float, token: Token, now: float | None = None) -> tuple[float, bool]:
    """(the invocation's safety stop, whether the token's life lowered it). After a start was checked against
    invocation_need_s(hard_s) this never lowers it; the lowering is kept for the impossible case (the token changed
    between the check and the start), so a session is stopped, and recorded as token_cut, rather than failed by an expired
    token mid-turn, and the gate refuses a verdict over that run. With a token that has no expiry nothing is lowered."""
    room = token.remaining_s(now) - STOP_MARGIN_S
    return (hard_s, False) if room >= hard_s else (max(0.0, room), True)


def wait_for_token(need_s: float, source: str = "host", *, clock: Callable[[], float] = time.time,
                   sleep: Callable[[float], None] = time.sleep, max_wait_s: float = WAIT_MAX_S,
                   on_wait: Callable[[float, float], None] | None = None, poll_s: float | None = None) -> tuple[Token, float]:
    """(a token with at least need_s left, seconds waited for it). While the host's token is too short this waits, reading the
    credentials file every poll_s, for Claude Code on the host to refresh it; on_wait(remaining_s, waited_s) is told each poll.
    TokenRefused if it is unreadable, or still too short after max_wait_s."""
    start, slept = clock(), False
    while True:
        token = current(source)
        now = clock()
        if token.remaining_s(now) >= need_s:
            return token, (now - start) if slept else 0.0
        waited = now - start
        if waited >= max_wait_s:
            raise TokenRefused(
                f"the access token in {CRED} still has {token.remaining_s(now) / 60:.0f} min left after waiting "
                f"{waited / 60:.0f} min, less than the {need_s / 60:.0f} min one agent invocation needs. Containers are not "
                "allowed to refresh it. Use Claude Code once on the host so it refreshes its login, or run with "
                "--token-source env-file (bench/README.md, the login).")
        if on_wait:
            on_wait(token.remaining_s(now), waited)
        sleep(POLL_S if poll_s is None else poll_s)
        slept = True
