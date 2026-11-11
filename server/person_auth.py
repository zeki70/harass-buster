"""Per-participant tokens, so A's screen cannot fetch B's body data and vice versa.

Tokens come from HARASS_BUSTER_TOKEN_A / HARASS_BUSTER_TOKEN_B. If one is not set, a random one is made
at startup and printed to the server console only, for the operator to hand to that participant.
This is a guard for mock 1on1s on a LAN, not a full login: anyone holding a token is that person.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from collections.abc import Mapping

from fastapi import HTTPException

from .schemas import DEVICE_IDS

log = logging.getLogger(__name__)

ENV_PREFIX = "HARASS_BUSTER_TOKEN_"
GENERATED_TOKEN_BYTES = 6
HEADER = "X-Person-Token"


class PersonAuth:
    def __init__(self, tokens: Mapping[str, str], open_access: bool = False) -> None:
        """open_access: demo mode. Each screen still shows only that person's data, but no token is asked."""
        missing = [d for d in DEVICE_IDS if not tokens.get(d)]
        if missing and not open_access:
            raise ValueError(f"no token for {missing}")
        self._tokens = dict(tokens)
        self.open_access = open_access

    @classmethod
    def demo(cls) -> PersonAuth:
        log.warning("デモモード: 本人画面はトークンなしで開けます。実際の参加者のデータには使わないこと")
        return cls({}, open_access=True)

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> PersonAuth:
        tokens = {}
        for person in DEVICE_IDS:
            value = env.get(ENV_PREFIX + person)
            if not value:
                value = secrets.token_urlsafe(GENERATED_TOKEN_BYTES)
                log.warning("本人画面のトークン（%s）: %s  ← %sさんだけに渡す", person, value, person)
            tokens[person] = value
        return cls(tokens)

    def check(self, person: str, token: str | None) -> None:
        if person not in DEVICE_IDS:
            raise HTTPException(404, "unknown person")
        if self.open_access:
            return
        if not hmac.compare_digest(token or "", self._tokens[person]):
            raise HTTPException(401, "トークンが違います")

    def matches(self, person: str, token: str | None) -> bool:
        if person in DEVICE_IDS and self.open_access:
            return True
        return person in DEVICE_IDS and hmac.compare_digest(token or "", self._tokens[person])
