"""Publishing adapters: one per destination, all through official APIs only (no scraping, no login bots, no paid APIs)."""
from .base import Adapter, PublishError, RetryableError, PermanentError, Version, idem_key  # noqa: F401
