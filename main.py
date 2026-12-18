import atexit
import os
import re
import sys

import discord
from discord.ext import commands
from dotenv import load_dotenv

from utils import (
    mark_playback_stopped,
    enqueue_track,
    ensure_voice_connected,
    format_requester,
    log_ytdlp_version,
    queues,
    search_youtube,
    should_enqueue,
    start_immediate_track,
    start_playback,
    volumes,
)

load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
LOCK_PATH = os.path.join(PROJECT_ROOT, ".bot.lock")


def _pid_is_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            kernel32 = ctypes.windll.kernel32
            SYNCHRONIZE = 0x00100000
            handle = kernel32.OpenProcess(SYNCHRONIZE, 0, pid)
            if handle:
                kernel32.CloseHandle(handle)
                return True
            return False
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _acquire_singleton_lock() -> None:
    if os.path.isfile(LOCK_PATH):
        try:
            with open(LOCK_PATH, 'r', encoding='utf-8') as f:
                old_pid = int((f.read() or '0').strip() or '0')
        except (OSError, ValueError):
            old_pid = 0
        if old_pid and old_pid != os.getpid() and _pid_is_running(old_pid):
            print(
                f"Another bot instance is already running (PID {old_pid}). "
                "Stop it before starting a new one.",
                flush=True,
            )
            sys.exit(1)
    with open(LOCK_PATH, 'w', encoding='utf-8') as f:
        f.write(str(os.getpid()))


def _release_singleton_lock() -> None:
    try:
        if os.path.isfile(LOCK_PATH):
            with open(LOCK_PATH, 'r', encoding='utf-8') as f:
                locked_pid = int((f.read() or '0').strip() or '0')
            if locked_pid == os.getpid():
                os.remove(LOCK_PATH)
    except (OSError, ValueError):
        pass


if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except (OSError, ValueError):
        pass

_acquire_singleton_lock()
atexit.register(_release_singleton_lock)

intents = discord.Intents.default()
intents.voice_states = True
intents.message_content = True

bot = commands.Bot(command_prefix="$", intents=intents)


@bot.event
async def on_ready():
    log_ytdlp_version()
    print(f"Logged in as {bot.user} (ID: {bot.user.id})", flush=True)


@bot.command()
async def join(ctx):
    """Join the user's voice channel"""
    if await ensure_voice_connected(ctx):
        await ctx.send(f"Joined {ctx.author.voice.channel.name}!")


@bot.command()
async def play(ctx, *, query: str):
    """Plays audio from a YouTube URL or search query"""
    if not ctx.author.voice:
        await ctx.send("You need to be in a voice channel!")
        return

    requester = format_requester(ctx)
    youtube_url_pattern = re.compile(r'(https?://)?(www\.)?(youtube\.com|youtu\.?be)/.+')
    if youtube_url_pattern.match(query):
        url = query
        title = "YouTube URL provided"
    else:
        status = await ctx.send(f"🔍 Searching for: {query}...")
        url, title = await search_youtube(query)
        if not url:
            await status.edit(content=f"❌ {title}" if title else "❌ No results found.")
            return
        await status.edit(content=f"✅ Found: {title}")

    if should_enqueue(ctx):
        if not await ensure_voice_connected(ctx):
            return
        await enqueue_track(ctx, url, title, query, requester)
        return

    await start_immediate_track(ctx, bot, url, title, query, requester)


@bot.command()
async def queue(ctx):
    """Displays the current song queue"""
    if ctx.guild.id in queues and queues[ctx.guild.id]:
        lines = []
        for _, title, requester in queues[ctx.guild.id]:
            name = requester.split(' (')[0]
            lines.append(f"🎵 {title} — requested by {name}")
        await ctx.send("📜 **Song Queue:**\n" + "\n".join(lines))
    else:
        await ctx.send("🎵 The queue is empty!")


@bot.command()
async def skip(ctx):
    """Skips the currently playing song and plays the next song in the queue."""
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.stop()
        await ctx.send("⏭️ Skipping to next song...")
    else:
        await ctx.send("❌ No song is currently playing.")


@bot.command()
async def stop(ctx):
    """Stops playback and clears the audio queue."""
    guild_id = ctx.guild.id
    mark_playback_stopped(guild_id)
    queues.pop(guild_id, None)
    if ctx.voice_client:
        ctx.voice_client.stop()
        await ctx.send("⏹️ Stopped playback and cleared queue.")
    else:
        await ctx.send("❌ No audio is playing.")


@bot.command()
async def leave(ctx):
    """Disconnects the bot from the voice channel"""
    guild_id = ctx.guild.id
    mark_playback_stopped(guild_id)
    queues.pop(guild_id, None)
    if ctx.voice_client:
        await ctx.voice_client.disconnect()
        await ctx.send("👋 Disconnected from the voice channel.")
    else:
        await ctx.send("I'm not in a voice channel.")


@bot.command()
async def test(ctx):
    if not await ensure_voice_connected(ctx):
        return
    source = discord.FFmpegPCMAudio("test.mp3", executable="ffmpeg", options="-vn")
    if await start_playback(ctx, source):
        await ctx.send("Playing test audio.")


@bot.command()
async def pause(ctx):
    """Pauses the currently playing audio"""
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.pause()
        await ctx.send("⏸️ Paused playback.")
    else:
        await ctx.send("No audio is playing right now.")


@bot.command()
async def resume(ctx):
    """Resumes the paused audio"""
    if ctx.voice_client and ctx.voice_client.is_paused():
        ctx.voice_client.resume()
        await ctx.send("▶️ Resumed playback.")
    else:
        await ctx.send("There's no paused audio to resume.")


@bot.command()
async def volume(ctx, level: int):
    """Set the volume of the bot (1-100)"""
    if ctx.voice_client and ctx.voice_client.source:
        if 1 <= level <= 100:
            volumes[ctx.guild.id] = level / 100
            ctx.voice_client.source.volume = volumes[ctx.guild.id]
            await ctx.send(f"🔊 Volume set to {level}%")
        else:
            await ctx.send("❌ Volume must be between 1 and 100.")
    else:
        await ctx.send("❌ No audio is currently playing.")


bot.run(TOKEN)
