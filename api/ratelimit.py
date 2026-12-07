from __future__ import annotations

import math
import os
import threading
import time
from collections import OrderedDict, deque

from fastapi import HTTPException, Request, status

_LOCK = threading.Lock()
_BUCKETS: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
_MAX_BUCKETS = 4096


def _extract_client_ip(request: Request) -> str:
    if request.client and request.client.host:
        return str(request.client.host)
    return "unknown"


def clear_rate_limits() -> None:
    """Limpia el estado en memoria del limitador (útil para tests aislados)."""
    with _LOCK:
        _BUCKETS.clear()


def check_rate_limit(
    request: Request,
    bucket: str,
    max_requests: int,
    window_seconds: int = 60,
) -> None:
    """Aplica ventana deslizante por IP y bucket; devuelve 429 si se supera el límite."""
    client_ip = _extract_client_ip(request)
    if client_ip == "testclient" and os.getenv("RATE_LIMIT_ENFORCE_TESTCLIENT", "") != "1":
        return

    now = time.monotonic()
    cutoff = now - window_seconds
    key = (bucket, client_ip)

    with _LOCK:
        timestamps = _BUCKETS.get(key)
        if timestamps is None:
            timestamps = deque()
            _BUCKETS[key] = timestamps
            if len(_BUCKETS) > _MAX_BUCKETS:
                _BUCKETS.popitem(last=False)
        else:
            _BUCKETS.move_to_end(key)

        while timestamps and timestamps[0] <= cutoff:
            timestamps.popleft()

        if len(timestamps) >= max_requests:
            retry_after = max(1, int(math.ceil(window_seconds - (now - timestamps[0]))))
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Demasiadas solicitudes en poco tiempo. Espera unos segundos e inténtalo de nuevo.",
                headers={"Retry-After": str(retry_after)},
            )

        timestamps.append(now)
