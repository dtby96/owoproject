# This file is part of owo-dusk.
#
# Copyright (c) 2024-present EchoQuill
#
# Portions of this file are based on code by EchoQuill, licensed under the
# GNU General Public License v3.0 (GPL-3.0).
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.

import asyncio
import re
from collections import deque

from discord.ext import commands
from discord.ext.commands import ExtensionNotLoaded

from utils.notification import notify
from cogs._BASE import BaseCog


def find_optimal_move(e_hand, u_hand, soft=False):
    if e_hand <= 6:
        if soft:
            return "hit" if u_hand < 18 else "stand"
        else:
            if u_hand <= 11:
                return "hit"
            if u_hand == 12:
                return "hit" if e_hand == 2 else "stand"
            return "stand"
    else:
        if soft:
            if u_hand == 18:
                return "hit" if e_hand >= 9 else "stand"
            return "hit" if u_hand < 19 else "stand"
        else:
            return "hit" if u_hand < 17 else "stand"


def fetch_bj_hands(embed):
    dealer_field_name = embed.fields[0].name if len(embed.fields) > 0 else None
    field_name = embed.fields[1].name if len(embed.fields) > 1 else None

    if dealer_field_name and field_name:
        soft = True if "*" in field_name else False
        dealer_card_num = int(re.search(r"\d+", dealer_field_name).group(0))
        card_num = int(re.search(r"\d+", field_name).group(0))
        return {"soft": soft, "dealer": dealer_card_num, "our": card_num}

    else:
        return None


def find_neon_optimal_move(embed):
    """Look through a NeonUtil advice embed for whatever is marked '(optimal)'
    (title, description, or a field name) and return "hit" or "stand",
    or None if not found."""
    texts = []
    if embed.title:
        texts.append(embed.title)
    if embed.description:
        texts.append(embed.description)
    for field in embed.fields:
        texts.append(field.name)

    for text in texts:
        lower = text.lower()
        if "optimal" not in lower:
            continue
        if "hit" in lower:
            return "hit"
        if "stand" in lower:
            return "stand"
    return None


NEON_BJ_KEYWORDS = re.compile(r"\b(optimal|hit|stand|dealer|blackjack)\b", re.IGNORECASE)


def is_neon_bj_embed(embed):
    """True if a NeonUtil embed looks blackjack-related (as opposed to e.g.
    its pet-feed "Snack Time" replies), so unparseable ones are worth logging."""
    texts = [embed.title or "", embed.description or ""]
    for field in embed.fields:
        texts.append(field.name or "")
        texts.append(field.value or "")
    if embed.footer and embed.footer.text:
        texts.append(embed.footer.text)
    return any(NEON_BJ_KEYWORDS.search(text) for text in texts)


def find_neon_profit(embed):
    """Look through a NeonUtil `bj stat` embed for a "Profit: <amount>" line
    and return the signed integer, or None if not found."""
    texts = []
    if embed.title:
        texts.append(embed.title)
    if embed.description:
        texts.append(embed.description)
    for field in embed.fields:
        texts.append(field.name)
        texts.append(field.value)

    for text in texts:
        # Strip custom Discord emoji (e.g. <:owo_gem:1132384733611950160>) first -
        # their numeric IDs would otherwise get matched instead of the actual amount.
        cleaned = re.sub(r"<a?:\w+:\d+>", "", text)
        match = re.search(r"profit\b[^0-9-]*(-?[\d,]+)", cleaned, re.IGNORECASE)
        if match:
            return int(match.group(1).replace(",", ""))
    return None


MAX_BET = 250000  # OwO's hard blackjack bet cap - used to clamp betAmount
NEON_WAIT_TIMEOUT = 6  # seconds to wait per retry cycle for NeonUtil's advice
NEON_BOT_NAME = "neonutil"  # matched against message.author.name, case-insensitive
CLICK_TIMEOUT = 10  # seconds to wait for the reaction click HTTP call before giving up


class Blackjack(BaseCog):
    def __init__(self, bot):
        super().__init__(bot)
        self.game_event = asyncio.Event()
        self.neon_event = asyncio.Event()
        self.neon_move = None
        self.awaiting_neon = False
        self.stats_event = asyncio.Event()
        self.stats_profit = None
        self.awaiting_stats = False
        self.turn_lock = asyncio.Lock()
        # Discord can deliver the same OwO edit more than once - remember
        # which game states were already handled so a duplicate doesn't
        # double-count a result or start a second turn that waits on NeonUtil.
        self.seen_states = deque(maxlen=50)

        self.cmd = {
            "cmd_name": "bj",  # TASK: Shortform handle via config
            "cmd_arguments": None,
            "prefix": True,
            "checks": True,
            "id": "blackjack",
            "removed": False,
        }

        self.gamble_flags = {
            "goal_reached": False,
            "amount_exceeded": False,
            "no_balance": False,
        }

    @property
    def gamble_settings(self):
        return self.bot.settings_dict.gamble

    @property
    def settings(self):
        return self.bot.settings_dict.gamble.blackjack

    @property
    def cooldowns(self):
        return self.bot.settings_dict.cooldowns

    async def send_blackjack(self, startup=False):
        goal_system = self.gamble_settings.goals

        if startup:
            await self.bot.sleep_till(self.cooldowns.briefCooldown)
        else:
            await self.bot.sleep(self.settings.get_cd())

        bet_setting = self.settings.betAmount
        bet_all = isinstance(bet_setting, str) and bet_setting.strip().lower() == "all"

        # "all" bets the full balance, but OwO caps blackjack at MAX_BET anyway,
        # so use that as the effective amount for goal/balance/allotted checks below.
        amount_to_gamble = (
            min(self.bot.user_status["balance"], MAX_BET)
            if bet_all
            else min(bet_setting, MAX_BET)
        )

        if goal_system.enabled and self.bot.gain_or_lose > goal_system.amount:
            if not self.gamble_flags["goal_reached"]:
                self.gamble_flags["goal_reached"] = True
                await self.bot.log(
                    f"goal reached - {self.bot.gain_or_lose}/{goal_system.amount}, stopping blackjack!",
                    "#4a270c",
                )
                notify(
                    f"goal reached - {self.bot.gain_or_lose}/{goal_system.amount}, stopping blackjack!",
                    "blackjack - Goal reached",
                )

            await self.bot.sleep_till(self.cooldowns.moderateCooldown)
            return await self.send_blackjack()
        elif self.gamble_flags["goal_reached"]:
            self.gamble_flags["goal_reached"] = False

        # Balance check
        if (
            amount_to_gamble > self.bot.user_status["balance"]
            and self.bot.user_status["checked_cash"]
        ):
            if not self.gamble_flags["no_balance"]:
                self.gamble_flags["no_balance"] = True
                await self.bot.log(
                    f"Amount to gamble next ({amount_to_gamble}) exceeds bot balance ({self.bot.user_status['balance']}), stopping blackjack!",
                    "#4a270c",
                )
                notify(
                    f"Amount to gamble next ({amount_to_gamble}) exceeds bot balance ({self.bot.user_status['balance']}), stopping blackjack!",
                    "blackjack - Insufficient balance",
                )

            await self.bot.sleep_till(self.cooldowns.moderateCooldown)
            return await self.send_blackjack()
        elif self.gamble_flags["no_balance"]:
            await self.bot.log(
                f"Balance regained! ({self.bot.user_status['balance']}) - restarting blackjack!",
                "#4a270c",
            )
            self.gamble_flags["no_balance"] = False

        allottedAmount = self.gamble_settings.allottedAmount
        if self.bot.gain_or_lose + (allottedAmount - amount_to_gamble) <= 0:
            if not self.gamble_flags["amount_exceeded"]:
                self.gamble_flags["amount_exceeded"] = True
                await self.bot.log(
                    f"Allotted value ({allottedAmount}) exceeded, stopping blackjack!",
                    "#4a270c",
                )
                notify(
                    f"Alloted value ({allottedAmount}) exceeded, stopping blackjack!",
                    "blackjack - Alloted value exceeded",
                )

            await self.bot.sleep_till(self.cooldowns.moderateCooldown)
            return await self.send_blackjack()
        elif self.gamble_flags["amount_exceeded"]:
            self.gamble_flags["amount_exceeded"] = False

        self.cmd["cmd_arguments"] = "all" if bet_all else str(amount_to_gamble)
        await self.bot.put_queue(self.cmd)

    async def resolve_move(self, res):
        """Wait for NeonUtil's optimal call. If it doesn't show up in time,
        don't fall back to the internal strategy table - resend the bj
        command instead. OwO reposts the same game as "resuming previous
        game" on a new message, which gives NeonUtil a fresh embed to reply
        to. Checks neon_event.is_set() first instead of clearing blindly,
        since NeonUtil can reply before this coroutine gets scheduled."""
        self.awaiting_neon = True
        try:
            if not self.neon_event.is_set():
                try:
                    await asyncio.wait_for(self.neon_event.wait(), timeout=NEON_WAIT_TIMEOUT)
                except asyncio.TimeoutError:
                    await self.bot.log(
                        "NeonUtil didn't respond in time, resending bj to resume the game and get a fresh reply",
                        "#4a270c",
                    )
                    await self.bot.put_queue(self.cmd)
                    return None
        finally:
            self.awaiting_neon = False

        move = self.neon_move
        self.neon_event.clear()
        self.neon_move = None

        await self.bot.log(
            f"Following NeonUtil's optimal move: {move}",
            "#536448",
        )
        return move

    async def handle_bj_turn(self, msg, res):
        """Resolve and click a move. Serialized via turn_lock so overlapping
        message edits (e.g. NeonUtil's edit racing OwO's) can't run this
        concurrently and corrupt the shared neon-wait state. Also never lets
        an unexpected error (e.g. a stale-message HTTP error while clicking)
        kill the game loop permanently - falls back to restarting blackjack.
        A None move means resolve_move already resent bj to resume the game
        instead of picking a move, so there's nothing to click here."""
        try:
            async with self.turn_lock:
                move = await self.resolve_move(res)
                if move is None:
                    return
                await self.click_reaction(msg, move)
        except Exception as e:
            await self.bot.log(
                f"Unexpected error handling blackjack turn ({e}), restarting blackjack!",
                "#4a270c",
            )
            await self.send_blackjack()

    async def wait_for_bj_edit(self):
        while not self.click_registered:
            await asyncio.sleep(0.1)

    async def click_reaction(self, msg, move):
        cur_emoji = "👊" if move == "hit" else "🛑"
        not_clicked = True
        tries = 0

        while not_clicked:
            await asyncio.sleep(1.5)
            if msg.reactions:
                for item in msg.reactions:
                    if item.emoji == cur_emoji:
                        if item.me:
                            await asyncio.wait_for(
                                msg.remove_reaction(cur_emoji, self.bot.user),
                                timeout=CLICK_TIMEOUT,
                            )
                        else:
                            await asyncio.wait_for(
                                msg.add_reaction(cur_emoji), timeout=CLICK_TIMEOUT
                            )
                        not_clicked = False
                        break
            tries += 1
            if tries >= 3:
                return await self.send_blackjack()

        try:
            await asyncio.wait_for(self.game_event.wait(), timeout=4.0)
            self.game_event.clear()
        except asyncio.TimeoutError:
            self.game_event.clear()
            await self.send_blackjack()

    async def cog_load(self):
        if not self.bot.settings_dict.gamble.blackjack.enabled:
            try:
                asyncio.create_task(self.bot.unload_cog("cogs.blackjack"))
            except ExtensionNotLoaded as e:
                print(e)
            except Exception as e:
                print(e)
        else:
            asyncio.create_task(self.start_blackjack())

    async def start_blackjack(self):
        await self.fetch_starting_profit()
        await self.send_blackjack(startup=True)

    async def fetch_starting_profit(self):
        """Ask NeonUtil for lifetime blackjack profit/loss so gain_or_lose
        (used by the goal/allotted-amount checks) starts from real history
        instead of resetting to 0 on every restart."""
        await self.bot.sleep_till(self.cooldowns.briefCooldown)

        self.awaiting_stats = True
        try:
            await self.bot.send("neonlb bj stat", "#536448")
            try:
                await asyncio.wait_for(self.stats_event.wait(), timeout=NEON_WAIT_TIMEOUT)
            except asyncio.TimeoutError:
                await self.bot.log(
                    "NeonUtil didn't respond with blackjack stats in time, starting profit tracking at 0",
                    "#4a270c",
                )
                return
        finally:
            self.awaiting_stats = False

        profit = self.stats_profit
        self.stats_event.clear()
        self.stats_profit = None

        if profit is None:
            await self.bot.log(
                "NeonUtil's blackjack stats message didn't match the expected format, starting profit tracking at 0",
                "#4a270c",
            )
            return

        self.bot.gain_or_lose = profit
        await self.bot.log(
            f"Loaded starting blackjack profit from NeonUtil: {profit}",
            "#536448",
        )

    async def process_neon_message(self, message):
        """Check a non-OwO message in the command channel for NeonUtil's
        optimal call or blackjack stats. Ignored unless we're actively
        waiting on one, since NeonUtil also posts unrelated things
        (reminders, etc.) in that channel."""
        if not (
            (self.awaiting_neon or self.awaiting_stats)
            and message.author.bot
            and message.embeds
            and NEON_BOT_NAME in message.author.name.lower()
        ):
            return

        if self.awaiting_stats:
            for embed in message.embeds:
                profit = find_neon_profit(embed)
                if profit is not None:
                    self.stats_profit = profit
                    self.stats_event.set()
                    return
            return

        for embed in message.embeds:
            move = find_neon_optimal_move(embed)
            if move:
                self.neon_move = move
                self.neon_event.set()
                return

        # NeonUtil also posts unrelated embeds (pet feeds, reminders, other
        # users' commands) while we're waiting - only warn when the message
        # actually looks like blackjack advice we failed to parse.
        if not any(is_neon_bj_embed(embed) for embed in message.embeds):
            return

        raw = [embed.to_dict() for embed in message.embeds]
        await self.bot.log(
            f"NeonUtil message didn't match the expected format, raw embeds: {raw}",
            "#4a270c",
        )

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.channel.id != self.bot.cm.id:
            return

        if message.author.id == self.bot.owo_bot_id:
            if message.embeds:
                if (
                    message.embeds[0].author.name is None
                    or self.bot.user.name not in message.embeds[0].author.name
                ):
                    return
                for embed in message.embeds:
                    if embed.footer and any(
                        item in embed.footer.text
                        for item in [
                            "🎲 ~ game in progress",
                            "🎲 ~ resuming previous game",
                        ]
                    ):
                        await self.bot.remove_queue(id="blackjack")
                        # Handle Blackjack.
                        res = fetch_bj_hands(embed)
                        if not res:
                            return

                        await self.handle_bj_turn(message, res)

        else:
            await self.process_neon_message(message)

    def is_duplicate_state(self, message, embed):
        """True if this game state was already processed. In-progress turns
        are keyed on the exact hands, so each real hit still gets handled.
        A finished game is keyed on the message alone - a game can only end
        once, and OwO's follow-up edit of the result isn't always identical.
        The check-and-add has no await in between, so two concurrently
        dispatched duplicate edits can't both get through."""
        if "🎲 ~ game in progress" in embed.footer.text:
            state = (
                message.id,
                embed.footer.text,
                tuple((field.name, field.value) for field in embed.fields),
            )
        else:
            state = (message.id, "finished")
        if state in self.seen_states:
            return True
        self.seen_states.append(state)
        return False

    @commands.Cog.listener()
    async def on_message_edit(self, before, after):
        if before.channel.id != self.bot.cm.id:
            return

        if before.author.id == self.bot.owo_bot_id:
            if after.embeds:
                if (
                    after.embeds[0].author.name is None
                    or self.bot.user.name not in after.embeds[0].author.name
                ):
                    return
                for embed in after.embeds:
                    if embed.footer:
                        if self.is_duplicate_state(after, embed):
                            return

                        if "🎲 ~ game in progress" in embed.footer.text:
                            self.game_event.set()
                            await self.bot.remove_queue(id="blackjack")
                            res = fetch_bj_hands(embed)
                            if not res:
                                return

                            await self.handle_bj_turn(before, res)

                        elif "🎲 ~ You lost" in embed.footer.text:
                            self.game_event.set()
                            lost_amt = int(
                                re.search(r"([\d,]+)", embed.footer.text)
                                .group(0)
                                .replace(",", "")
                            )

                            self.bot.update_cash(lost_amt, reduce=True)
                            self.bot.gain_or_lose -= lost_amt

                            await self.bot.log(
                                f"lost {lost_amt} in bj, net profit - {self.bot.gain_or_lose}",
                                "#993f3f",
                            )
                            await self.send_blackjack()
                            self.bot.db.update_gamble_db("losses")

                        elif "🎲 ~ You won" in embed.footer.text:
                            self.game_event.set()
                            win_amt = int(
                                re.search(r"([\d,]+)", embed.footer.text)
                                .group(0)
                                .replace(",", "")
                            )

                            self.bot.update_cash(win_amt)
                            self.bot.gain_or_lose += win_amt

                            await self.bot.log(
                                f"won {win_amt} in bj, net profit - {self.bot.gain_or_lose}",
                                "#536448",
                            )
                            await self.send_blackjack()
                            self.bot.db.update_gamble_db("wins")
                        elif any(
                            item in embed.footer.text
                            for item in ["🎲 ~ You tied!", "🎲 ~ You both bust!"]
                        ):
                            self.game_event.set()
                            await self.bot.log(
                                "didn't win or lose blackjack..", "#ffafaf"
                            )
                            await self.send_blackjack()

        else:
            await self.process_neon_message(after)


async def setup(bot):
    await bot.add_cog(Blackjack(bot))
