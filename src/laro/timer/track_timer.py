from __future__ import annotations

import logging

from laro.domain.bot import Bot
from laro.service import channel_service
from laro.util import track_util


log = logging.getLogger(__name__)


class TrackTimer:
    @staticmethod
    async def timer(bot: Bot):
        if not bot.tracker_ready:
            return
        for guild in bot.guilds:
            guild_state = bot.get_guild_state(guild.id)
            if guild_state is None:
                continue
            try:
                for channel_state in list(guild_state.channel_states.values()):
                    try:
                        await TrackTimer._update_channel(bot, guild, channel_state)
                    except Exception:
                        # Erro em um canal não derruba o timer (nem os outros
                        # canais): registra e segue para o próximo. Nunca
                        # capturar BaseException/CancelledError.
                        log.exception(f'Track timer failed for guild {guild.id} channel {channel_state.id_channel}.')
            except Exception:
                log.exception(f'Track timer failed for guild {guild.id}.')

    @staticmethod
    async def _update_channel(bot: Bot, guild, channel_state) -> None:
        update_needed = len(channel_state.entry_states) > 0
        fresh_open = []
        if update_needed:
            for entry_state in channel_state.entry_states:
                track_util.calc_remaining_time(entry_state, entry_state.track_time)
                if not entry_state.notified and 0 >= int(entry_state.r1) >= -1 and int(entry_state.r2) >= 0:
                    entry_state.notification_pending = True
                if int(entry_state.r2) < 0:
                    entry_state.notification_pending = False
                if entry_state.notification_pending and int(entry_state.r2) >= 0:
                    fresh_open.append(entry_state)
            await channel_service.update_channel_message(bot, channel_state)
        # Janelas abertas (r1 <= 0 <= r2): mantêm/atualizam o aviso vivo
        # do canal; o ping da role acontece só quando algo abre agora.
        open_entries = [
            entry_state
            for entry_state in channel_state.entry_states
            if int(entry_state.r1) <= 0 <= int(entry_state.r2)
        ]
        await channel_service.update_notification(bot, channel_state, open_entries, new_entries=fresh_open)
        channel = channel_service.get_channel_from_guild(guild, channel_state.id_channel)
        if channel is None:
            return
        if channel_service.validate_channel(bot, channel) is not None:
            return
        await channel_service.delete_msgs(bot, channel_state, channel)
