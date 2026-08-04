"""Rate-limit header parsing, shared by any HTTP client hitting a rate-limited API."""

import time
from collections.abc import Mapping


def seconds_until_rate_limit_reset(headers: Mapping[str, str]) -> float:
    """Return how many seconds to wait before retrying, based on standard rate-limit headers.

    Prefers `Retry-After` (a plain second count) and falls back to `X-Rate-Limit-Reset`
    (a Unix timestamp), which is what X's API returns. Returns 0.0 if neither is present
    or parseable, meaning "no extra wait beyond the caller's own backoff."
    """
    retry_after = headers.get("retry-after")
    if retry_after is not None:
        try:
            return max(0.0, float(retry_after))
        except ValueError:
            pass

    reset = headers.get("x-rate-limit-reset")
    if reset is not None:
        try:
            return max(0.0, float(reset) - time.time())
        except ValueError:
            pass

    return 0.0
