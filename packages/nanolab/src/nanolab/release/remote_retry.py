"""Connection-death retry shared by the release remote-execution paths.

Every release remote operation is idempotent (tests, digest-pinned
builds/pushes/transfers, cosign sign/attest, mkdir -p), so a dropped
connection mid-operation is safe to re-run. A return_code of -1 is paramiko's
"channel closed without an exit status" sentinel — never a real shell exit
code — and a raised exception is a connect-time failure; both mean the
connection failed, not the operation. Real non-zero exits are NOT retried.

Layering (spec D1): keepalive lives in the SSH SDK and turns a dead connection
into a fast failure; retry lives here, in the orchestrator, because only the
caller knows the operations are idempotent. The SDK must not retry.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable

# paramiko's "channel closed without an exit status" sentinel.
CONNECTION_DEAD = -1


# Generic so a caller keeps the type it passed in: this hands back whatever the
# operation produced, and returning `object` made every caller and every test
# reach for a cast to read a return code.
def retry_on_connection_death[T](
    operation: Callable[[], T],
    *,
    describe: str,
    attempts: int = 4,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    """Run *operation*, retrying only when the connection dies."""
    for attempt in range(1, attempts + 1):
        last = attempt == attempts
        try:
            result = operation()
        except Exception as error:
            if last:
                raise
            _log(
                f"  ⟳ {describe} connection error ({error}); "
                f"retry {attempt}/{attempts - 1}"
            )
            sleep(min(5 * attempt, 30))
            continue
        return_code = getattr(result, "return_code", None)
        if (
            isinstance(return_code, int)
            and not isinstance(return_code, bool)
            and return_code == CONNECTION_DEAD
            and not last
        ):
            _log(f"  ⟳ {describe} connection dropped; retry {attempt}/{attempts - 1}")
            sleep(min(5 * attempt, 30))
            continue
        return result
    raise AssertionError("unreachable")  # pragma: no cover


def _log(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def skopeo_digest(
    execute: Callable[[tuple[str, ...]], object],
    reference: str,
    access: str,
    *,
    kind: str,
) -> str:
    """Read the digest a registry answers for `reference`, refusing any other text."""
    result = execute(
        ("skopeo", "inspect", access, "--format={{.Digest}}", f"docker://{reference}")
    )
    digest = str(getattr(result, "stdout", "")).strip()
    if not digest.startswith("sha256:") or len(digest) != 71:
        raise RuntimeError(f"invalid {kind} digest for {reference}")
    return digest
