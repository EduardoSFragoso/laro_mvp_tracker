from __future__ import annotations

import asyncio
import logging

import discord

from laro.config import load_settings
from laro.domain.bot import Bot
from laro.domain.exceptions import BotConfigurationError
from laro.event.on_guild_available import on_guild_available as on_guild_available_evt
from laro.event.on_guild_join import on_guild_join as on_guild_join_evt
from laro.event.on_guild_remove import on_guild_remove as on_guild_remove_evt
from laro.event.on_guild_unavailable import on_guild_unavailable as on_guild_unavailable_evt
from laro.event.on_message import on_message as on_message_evt
from laro.event.on_ready import on_ready as on_ready_evt


log = logging.getLogger(__name__)

settings_cfg = load_settings()
discord.utils.setup_logging()

intents = discord.Intents.default()
intents.message_content = True

bot = Bot(settings_cfg, intents=intents)


@bot.event
async def on_ready():
    await on_ready_evt(bot)


@bot.event
async def on_message(message: discord.Message):
    await on_message_evt(bot, message)


@bot.event
async def on_guild_join(guild):
    await on_guild_join_evt(guild, bot)


@bot.event
async def on_guild_remove(guild):
    await on_guild_remove_evt(guild, bot)


@bot.event
async def on_guild_available(guild):
    await on_guild_available_evt(guild, bot)


@bot.event
async def on_guild_unavailable(guild):
    await on_guild_unavailable_evt(guild, bot)


async def _run_bot(bot: Bot) -> None:
    log.info('Start bot client.')
    if bot.settings.bot_user_token is None:
        raise BotConfigurationError('Bot token is missing')
    await bot.start(bot.settings.bot_user_token)


async def _run_timer(bot: Bot) -> None:
    log.info('Start timer.')
    from laro.timer import event_timer, track_timer

    while True:
        # Falha em um timer é registrada e não impede o outro nem o ciclo
        # seguinte (antes, qualquer exceção derrubava o TaskGroup/processo).
        try:
            await event_timer.EventTimer.timer(bot)
        except Exception:
            log.exception('Event timer failed.')
        try:
            await track_timer.TrackTimer.timer(bot)
        except Exception:
            log.exception('Track timer failed.')
        await asyncio.sleep(bot.settings.timer_delay_secs)


async def main() -> None:
    from laro.service import monitoring_service

    try:
        async with asyncio.TaskGroup() as task_group:
            worker_tasks = [
                task_group.create_task(_run_timer(bot)),
                task_group.create_task(monitoring_service.run_health_server(bot)),
                task_group.create_task(monitoring_service.run_heartbeat(bot)),
            ]
            bot_task = task_group.create_task(_run_bot(bot))
            await bot_task
            for task in worker_tasks:
                task.cancel()
    finally:
        await bot.close()
        if bot.pool is not None:
            await bot.pool.close()


if __name__ == '__main__':
    asyncio.run(main())
