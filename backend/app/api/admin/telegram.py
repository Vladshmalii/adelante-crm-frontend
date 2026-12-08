"""Telegram-бот сети в CRM: токен (только суперюзер), docs/telegram-bot.md.

Бот один на сеть; X-Salon-Id нужен только для проверки прав (как у всех эндпоинтов
суперюзера), на результат не влияет. Токен наружу не отдаётся —
только маска; при сохранении проверяется через getMe, имя бота сохраняется рядом.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from app.api.schemas import ApiModel, Envelope
from app.api.security import require_superuser
from app.services import telegram_bot
from app.tenancy.deps import MasterSession

router = APIRouter(prefix="/telegram", tags=["telegram"], dependencies=[Depends(require_superuser)])


class TelegramBotOut(ApiModel):
    configured: bool
    # crm — введён в CRM; env — из переменной окружения сервера; null — не настроен
    source: telegram_bot.Source | None
    token_mask: str | None
    username: str | None
    url: str | None


class TelegramBotPutIn(ApiModel):
    token: str = Field(min_length=10, max_length=128)


def _out(config: telegram_bot.BotConfig | None) -> TelegramBotOut:
    if config is None:
        return TelegramBotOut(
            configured=False, source=None, token_mask=None, username=None, url=None
        )
    return TelegramBotOut(
        configured=True,
        source=config.source,
        token_mask=telegram_bot.mask_token(config.token),
        username=config.username,
        url=config.url,
    )


@router.get("/bot", response_model=Envelope[TelegramBotOut])
async def get_bot(master_session: MasterSession) -> Envelope[TelegramBotOut]:
    return Envelope(data=_out(await telegram_bot.effective(master_session)))


@router.put("/bot", response_model=Envelope[TelegramBotOut])
async def put_bot(
    body: TelegramBotPutIn, master_session: MasterSession
) -> Envelope[TelegramBotOut]:
    """Новый токен: проверка getMe → сохранение. Бот и воркер подхватят его за минуту."""
    token = body.token.strip()
    try:
        me = await telegram_bot.get_me(token)
    except telegram_bot.BotTokenError as exc:
        raise HTTPException(422, str(exc)) from None
    username = str(me["username"])
    await telegram_bot.save(master_session, token, username)
    return Envelope(data=_out(telegram_bot.BotConfig(token, username, "crm")))


@router.delete("/bot", response_model=Envelope[TelegramBotOut])
async def delete_bot(master_session: MasterSession) -> Envelope[TelegramBotOut]:
    """Убрать токен из CRM — бот вернётся к токену из окружения (если он задан)."""
    await telegram_bot.clear(master_session)
    await master_session.flush()
    return Envelope(data=_out(await telegram_bot.effective(master_session)))
