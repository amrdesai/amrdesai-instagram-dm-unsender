import random
import time
from typing import Callable, Optional


def random_unsend_delay(min_sec: float, max_sec: float, cancel_check: Optional[Callable[[], bool]] = None) -> bool:
    """Wait a random duration between unsends. Returns False if cancelled during wait."""
    delay = random.uniform(min_sec, max_sec)
    return _interruptible_sleep(delay, cancel_check)


def random_page_delay(cancel_check: Optional[Callable[[], bool]] = None) -> bool:
    """Wait between pagination fetches. Returns False if cancelled."""
    delay = random.uniform(1.5, 4.0)
    return _interruptible_sleep(delay, cancel_check)


def backoff_sleep(attempt: int, cancel_check: Optional[Callable[[], bool]] = None) -> bool:
    """Exponential backoff for rate limits. attempt is 1-based. Returns False if cancelled."""
    delay = min(60 * (2 ** (attempt - 1)), 600)
    return _interruptible_sleep(delay, cancel_check)


def _interruptible_sleep(total_sec: float, cancel_check: Optional[Callable[[], bool]] = None) -> bool:
    """Sleep in small chunks so cancel can be checked. Returns False if cancelled."""
    elapsed = 0.0
    step = 0.5
    while elapsed < total_sec:
        if cancel_check and cancel_check():
            return False
        chunk = min(step, total_sec - elapsed)
        time.sleep(chunk)
        elapsed += chunk
    return True
