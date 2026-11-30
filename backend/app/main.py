import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.api.admin.router import router as admin_router
from app.api.booking.router import router as booking_router
from app.api.booking.salons import router as booking_salons_router
from app.api.bot.router import router as bot_router
from app.api.errors import ApiError
from app.config import get_settings
from app.tenancy.registry import EngineRegistry

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()

    master_engine = create_async_engine(settings.master_db_dsn, pool_pre_ping=True)
    master_sessionmaker = async_sessionmaker(master_engine, expire_on_commit=False)
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    registry = EngineRegistry(settings, redis, master_sessionmaker)

    app.state.settings = settings
    app.state.master_engine = master_engine
    app.state.master_sessionmaker = master_sessionmaker
    app.state.redis = redis
    app.state.engine_registry = registry

    listener = asyncio.create_task(registry.run_invalidation_listener())
    try:
        yield
    finally:
        listener.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await listener
        await registry.dispose_all()
        await master_engine.dispose()
        await redis.aclose()


app = FastAPI(title="Adelante CRM API", lifespan=lifespan)


class UnhandledExceptionMiddleware(BaseHTTPMiddleware):
    """Ловит исключения, не пойманные обработчиками FastAPI (баги, обрывы БД/Redis и т.п.).

    Без этого middleware такое исключение долетает до Starlette ServerErrorMiddleware,
    которая отдаёт голый текстовый 500 в обход CORSMiddleware (та стоит внутри неё) —
    браузер видит это как CORS-ошибку, а не как 500. Регистрируется ДО CORSMiddleware,
    чтобы самому оказаться внутри её обёртки и CORS-заголовки долетали и до 500-х.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint):
        try:
            return await call_next(request)
        except Exception:
            logger.exception("Необработанная ошибка: %s %s", request.method, request.url.path)
            return JSONResponse(
                status_code=500,
                content={"message": "Внутрішня помилка сервера", "code": "internal_error"},
            )


app.add_middleware(UnhandledExceptionMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.rstrip("/") for origin in get_settings().cors_origins],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)

app.include_router(admin_router)
app.include_router(bot_router)
app.include_router(booking_salons_router)
app.include_router(booking_router)

# Загрузки (фото визитов, аватары) — локальное хранилище
_upload_dir = Path(get_settings().upload_dir)
_upload_dir.mkdir(parents=True, exist_ok=True)
app.mount("/uploads", StaticFiles(directory=_upload_dir), name="uploads")


# Формат ошибок, который ожидает фронтенд: { message, code?, details? }
@app.exception_handler(HTTPException)
async def http_exception_handler(_request: Request, exc: HTTPException) -> JSONResponse:
    content: dict[str, object] = {"message": str(exc.detail)}
    if isinstance(exc, ApiError):
        content["code"] = exc.code
        if exc.details is not None:
            content["details"] = exc.details
    return JSONResponse(status_code=exc.status_code, content=content, headers=exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(
    _request: Request, exc: RequestValidationError
) -> JSONResponse:
    details: dict[str, list[str]] = {}
    for error in exc.errors():
        field = ".".join(str(part) for part in error["loc"][1:]) or "body"
        details.setdefault(field, []).append(error["msg"])
    return JSONResponse(
        status_code=422,
        content={"message": "Помилка валідації", "code": "validation_error", "details": details},
    )


@app.get("/health", tags=["service"])
async def health() -> dict[str, str]:
    return {"status": "ok"}
