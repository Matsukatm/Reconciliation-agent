"""Fixed-window rate limiter. Uses Redis when REDIS_URL is reachable, otherwise per-process memory."""
import threading
import time

_mem = {}
_lock = threading.Lock()
_redis = None
_redis_checked = False


def _get_redis(url):
    global _redis, _redis_checked
    if _redis_checked:
        return _redis
    _redis_checked = True
    if url:
        try:
            import redis
            r = redis.Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5)
            r.ping()
            _redis = r
        except Exception:
            _redis = None
    return _redis


def reset():
    global _redis_checked, _redis
    with _lock:
        _mem.clear()
    _redis_checked, _redis = False, None


def hit(key, limit, window_s, redis_url="", enabled=True):
    """Register one hit. Returns (allowed, remaining)."""
    if not enabled:
        return True, limit
    r = _get_redis(redis_url)
    if r is not None:
        try:
            k = "rl:%s:%d" % (key, int(time.time() // window_s))
            n = r.incr(k)
            if n == 1:
                r.expire(k, window_s + 1)
            return n <= limit, max(0, limit - n)
        except Exception:
            pass
    now = time.time()
    bucket = int(now // window_s)
    with _lock:
        b, n = _mem.get(key, (bucket, 0))
        if b != bucket:
            b, n = bucket, 0
        n += 1
        _mem[key] = (b, n)
        if len(_mem) > 20000:
            for k in [k for k, (bb, _) in _mem.items() if bb != bucket][:10000]:
                _mem.pop(k, None)
    return n <= limit, max(0, limit - n)


def clear_key(key):
    with _lock:
        _mem.pop(key, None)
