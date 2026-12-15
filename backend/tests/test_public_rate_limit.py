"""Fair-share behaviour of the public rate limiter.

The limiter protects /s/* against both a single noisy client and a flood of
spoofed client keys. It must not let the second defence starve honest
external signers, who are the entire point of the route.
"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from filestead_sign.api import public


class FakeRequest:
    def __init__(self, ip: str):
        self.client = type("C", (), {"host": ip})()
        self.headers: dict[str, str] = {}
        self.app = type("A", (), {"state": type("S", (), {})()})()


@pytest.fixture(autouse=True)
def clean_buckets():
    public._BUCKETS.clear()
    public._GLOBAL.clear()
    yield
    public._BUCKETS.clear()
    public._GLOBAL.clear()


def hammer(ip: str, count: int) -> int:
    """Send `count` requests from one address, return how many were accepted."""
    accepted = 0
    for _ in range(count):
        try:
            public.rate_limit(FakeRequest(ip))
            accepted += 1
        except HTTPException:
            pass
    return accepted


def test_single_client_is_capped_at_its_own_limit():
    assert public.RATE_LIMIT_PER_MINUTE == 30
    assert public.GLOBAL_LIMIT_PER_MINUTE == 300
    assert hammer("10.0.0.1", public.RATE_LIMIT_PER_MINUTE + 25) == public.RATE_LIMIT_PER_MINUTE


def test_heavy_clients_cannot_lock_out_an_ordinary_signer():
    """A flat global ceiling used to 429 everyone once a few clients filled it."""
    heavy = public.GLOBAL_LIMIT_PER_MINUTE // public.RATE_LIMIT_PER_MINUTE + 1
    for i in range(heavy):
        hammer(f"10.0.1.{i}", public.RATE_LIMIT_PER_MINUTE)

    assert len(public._GLOBAL) >= public.GLOBAL_LIMIT_PER_MINUTE, "ceiling not reached"
    # One external signer opening their link must still be served.
    assert hammer("203.0.113.9", 3) == 3


def test_flood_of_distinct_keys_still_hits_the_hard_ceiling():
    """Spoofed keys are what the global bucket exists for; it must hold there."""
    for i in range(public.GLOBAL_LIMIT_PER_MINUTE * 3):
        hammer(f"198.51.100.{i % 256}-{i}", 1)

    assert len(public._GLOBAL) == (
        public.GLOBAL_LIMIT_PER_MINUTE + public.GLOBAL_BURST_PER_MINUTE
    )
    assert len(public._BUCKETS) <= len(public._GLOBAL)
