"""Booking API: публичный список салонов — первый шаг сайта записи (`/booking`).

Карточка салона: название из Master DB, контакты и график работы — из «Налаштування»
шарда (обход шардов, поэтому ответ кэшируется в Redis на SALONS_CACHE_TTL). Кэш
сбрасывается при создании/приостановке салона (salonctl), при изменении «Інформація
про салон» и графика работы. Путь не пересекается с
`/api/booking/{salon_slug}/…` (там всегда два сегмента), но slug `salons`
зарезервирован в salonctl, чтобы не путать URL фронта `/booking/salons`.
"""

import contextlib
import logging
from datetime import time
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, TypeAdapter
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.models.master import Salon, SalonStatus
from app.services import salon_settings
from app.services.text import uk_sort_key
from app.tenancy.deps import MasterSession
from app.tenancy.registry import EngineRegistry, SalonNotFound, SalonSuspended

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/booking", tags=["booking"])

SALONS_CACHE_KEY = "booking:salons"
SALONS_CACHE_TTL = 300


class SalonDayItemOut(BaseModel):
    is_work_day: bool
    start: time | None
    end: time | None


class SalonListItemOut(BaseModel):
    slug: str
    name: str
    # «місто» / «район» — короткая подпись филиала
    short_label: str | None = None
    city: str | None = None
    address: str | None = None
    phone: str | None = None
    # График по дням недели (monday…sunday); null — не заполнен
    schedule: dict[str, SalonDayItemOut] | None = None


_salons_adapter = TypeAdapter(list[SalonListItemOut])


def get_redis(request: Request) -> Redis:
    return request.app.state.redis


async def invalidate_salons_cache(redis: Redis) -> None:
    with contextlib.suppress(RedisError):
        await redis.delete(SALONS_CACHE_KEY)


@router.get("/salons", response_model=list[SalonListItemOut])
async def list_salons(
    request: Request, master_session: MasterSession, redis: Annotated[Redis, Depends(get_redis)]
) -> list[SalonListItemOut]:
    """Активные салоны сети, по названию (украинский алфавит)."""
    try:
        cached = await redis.get(SALONS_CACHE_KEY)
        if cached:
            return _salons_adapter.validate_json(cached)
    except RedisError:
        logger.warning("Redis недоступен, список салонов — из Master DB", exc_info=True)

    registry: EngineRegistry = request.app.state.engine_registry
    salons = await master_session.scalars(select(Salon).where(Salon.status == SalonStatus.ACTIVE))
    items = []
    for salon in salons:
        item = SalonListItemOut(slug=salon.slug, name=salon.name)
        try:
            factory = await registry.get_sessionmaker(salon.id)
            async with factory() as session:
                info = await salon_settings.load_info(session)
                week = await salon_settings.load_schedule(session)
        except (SQLAlchemyError, OSError, SalonNotFound, SalonSuspended):
            # Недоступный шард — салон в списке, но без контактов
            logger.warning("Салон %s: не вдалося прочитати налаштування", salon.slug, exc_info=True)
        else:
            item.short_label = info.short_label
            item.city, item.address, item.phone = info.city, info.address, info.phone
            if week is not None:
                item.schedule = {
                    day: SalonDayItemOut(is_work_day=d.is_work_day, start=d.start, end=d.end)
                    for day, d in week.items()
                }
        items.append(item)
    items.sort(key=lambda s: uk_sort_key(s.name))
    with contextlib.suppress(RedisError):
        await redis.set(SALONS_CACHE_KEY, _salons_adapter.dump_json(items), ex=SALONS_CACHE_TTL)
    return items
