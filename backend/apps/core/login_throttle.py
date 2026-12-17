import math
import time

from django.core.cache import cache
from django.utils.crypto import salted_hmac


ATTEMPTS_PER_MINUTE = 5
WINDOW_SECONDS = 60
LOCK_SECONDS = 15 * 60


def _increment(key):
    # Expiry can fall between add and incr; retry without resetting a live counter.
    for _ in range(3):
        if cache.add(key, 1, timeout=WINDOW_SECONDS):
            return 1
        try:
            return cache.incr(key)
        except ValueError:
            continue
    return ATTEMPTS_PER_MINUTE + 1


class LoginThrottle:
    def __init__(self, request, username):
        identities = (('account', username), ('ip', request.META.get('REMOTE_ADDR', 'unknown')))
        self.keys = tuple(
            'login-throttle:v1:' + dimension + ':' + salted_hmac(
                'core.login_throttle.' + dimension, value, algorithm='sha256',
            ).hexdigest()
            for dimension, value in identities
        )

    def retry_after(self):
        """Return remaining lock seconds, or zero; never reserve another attempt."""
        now = time.time()
        return max((
            max(0, math.ceil((cache.get(key + ':lock') or 0) - now))
            for key in self.keys
        ), default=0)

    def check(self):
        """Reserve one attempt before account lookup/authentication; return retry seconds."""
        locked = self.retry_after()
        if locked:
            return locked
        counts = [_increment(key + ':attempts') for key in self.keys]
        locked = self.retry_after()
        if locked:
            return locked
        return WINDOW_SECONDS if max(counts) > ATTEMPTS_PER_MINUTE else 0

    def record_failure(self):
        """Count unknown accounts and authentication failures in both dimensions."""
        for key in self.keys:
            if _increment(key + ':failures') >= ATTEMPTS_PER_MINUTE:
                cache.add(key + ':lock', time.time() + LOCK_SECONDS, timeout=LOCK_SECONDS)
