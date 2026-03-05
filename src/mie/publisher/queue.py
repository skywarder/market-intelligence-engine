"""Publication queue drainer.

The queue drainer lives in :mod:`mie.listener.publisher` (``QueueDrainer``).
It must reside in the listener container because it performs Telethon I/O.

This stub exists so the ``publisher`` package structure matches the architecture
docs. Import the real implementation::

    from mie.listener.publisher import QueueDrainer
"""
