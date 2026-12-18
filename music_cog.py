import re

import discord
from discord.ext import commands

from utils import (
    enqueue_track,
    ensure_voice_connected,
    format_requester,
    queues,
    search_youtube,
    should_enqueue,
    start_immediate_track,
)


class MusicCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.command()
    async def play(self, ctx, *, query: str):
        """Plays audio from a YouTube URL or search query."""
        if not ctx.author.voice:
            await ctx.send("You need to be in a voice channel!")
            return

        requester = format_requester(ctx)
        is_url = "youtube.com" in query or "youtu.be" in query
        if is_url:
            url, title = query, "YouTube URL provided"
        else:
            status = await ctx.send(f"🔍 Searching for: {query}...")
            url, title = await search_youtube(query)
            if url is None:
                await status.edit(content=f"❌ {title}" if title else "❌ No results found.")
                return
            await status.edit(content=f"✅ Found: {title}")

        if should_enqueue(ctx):
            if not await ensure_voice_connected(ctx):
                return
            await enqueue_track(ctx, url, title, query, requester)
            return

        await start_immediate_track(ctx, self.bot, url, title, query, requester)


async def setup(bot):
    await bot.add_cog(MusicCog(bot))
