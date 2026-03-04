import json
import time
from typing import Any, ClassVar

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import Config

_CACHE_TTL = 60.0  # seconds


class ConfigRepository:
    _cache: ClassVar[dict[str, tuple[Any, float]]] = {}

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get(self, key: str, default: Any = None) -> Any:
        cached = self._cache.get(key)
        if cached is not None:
            value, ts = cached
            if time.monotonic() - ts < _CACHE_TTL:
                return value

        stmt = select(Config).where(Config.key == key)
        result = await self.session.execute(stmt)
        row = result.scalar_one_or_none()
        if row is None:
            return default

        decoded = json.loads(row.value)
        self._cache[key] = (decoded, time.monotonic())
        return decoded

    async def set(self, key: str, value: Any) -> None:
        encoded = json.dumps(value, ensure_ascii=False)
        stmt = text(
            "INSERT INTO config (key, value) VALUES (:key, :value) "
            "ON CONFLICT (key) DO UPDATE SET value = :value, updated_at = now()"
        )
        await self.session.execute(stmt, {"key": key, "value": encoded})
        await self.session.flush()
        self._cache[key] = (value, time.monotonic())

    async def get_all(self) -> dict[str, Any]:
        stmt = select(Config)
        result = await self.session.execute(stmt)
        rows = result.scalars().all()
        return {row.key: json.loads(row.value) for row in rows}

    @classmethod
    def clear_cache(cls) -> None:
        cls._cache.clear()
