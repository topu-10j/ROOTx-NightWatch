try:
    from asyncio import timeout, timeout_at          # Python 3.11+
except ImportError:
    from async_timeout import timeout, timeout_at    # Python 3.10
