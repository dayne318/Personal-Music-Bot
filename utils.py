# utils.py
import asyncio
import os
import sys
import time
import uuid
from typing import Callable, Optional, Tuple

import discord
import yt_dlp
from yt_dlp.utils import DownloadError, ExtractorError

# Shared data structures
queues = {}
volumes = {}

download_locks: dict[int, asyncio.Lock] = {}
downloading: set[int] = set()
active_audio_path: dict[int, str] = {}
skip_queue_advance: set[int] = set()

# Prefer android/web clients for availability; never use android_vr (CDN 403s).
# Keep -tv: the tv client often fails with "page needs to be reloaded".
YOUTUBE_EXTRACTOR_ARGS = {
    'youtube': {
        'player_client': [
            'android',
            'ios',
            'web',
            'mweb',
            'web_embedded',
            'visionos',
            '-tv',
            '-android_vr',
        ],
    }
}

YDL_COMMON = {
    'quiet': True,
    'no_warnings': True,
    'noplaylist': True,
    'extractor_args': YOUTUBE_EXTRACTOR_ARGS,
}

PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
REQUEST_LOG_PATH = os.path.join(PROJECT_ROOT, 'logs', 'requests.log')

FETCH_ERROR_MSG = (
    "Couldn't fetch audio (YouTube blocked formats). "
    "Try another result or update yt-dlp with `pip install -U yt-dlp`."
)

FORBIDDEN_ERROR_MSG = (
    "YouTube returned 403 Forbidden (CDN blocked this player client). "
    "Update yt-dlp with `pip install -U yt-dlp` and try again."
)

UNAVAILABLE_ERROR_MSG = (
    "That YouTube video isn't available to the bot "
    "(region, copyright, or removed). Try another search result or URL."
)

EJS_HINT = (
    " YouTube may also need Deno installed: "
    "https://github.com/yt-dlp/yt-dlp/wiki/EJS"
)

VOICE_CONNECT_ERROR_MSG = (
    "Could not join voice (Discord connection failed). "
    "Try `$leave` then `$play` again, or restart the bot."
)

TrackResult = Tuple[discord.PCMVolumeTransformer, Optional[str]]


def format_requester(ctx) -> str:
    return f"{ctx.author.display_name} ({ctx.author.id})"


def _safe_print(line: str) -> None:
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
        safe = line.encode(encoding, errors='replace').decode(encoding, errors='replace')
        print(safe, flush=True)


def log_song_request(requester: str, title: str, query: str, action: str) -> None:
    """Log who requested a song (console + logs/requests.log). Never raises."""
    line = f"[Music] {action}: {requester} -> {title!r} (query={query!r})"
    try:
        os.makedirs(os.path.dirname(REQUEST_LOG_PATH), exist_ok=True)
        with open(REQUEST_LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except OSError as e:
        _safe_print(f"Could not write request log: {e}")
    _safe_print(line)


def _is_forbidden_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return '403' in msg or 'forbidden' in msg


def _is_broken_android_vr_url(url: Optional[str]) -> bool:
    if not url:
        return False
    return 'c=ANDROID_VR' in url or 'c=android_vr' in url.lower()


def format_ytdlp_error(exc: Exception) -> str:
    msg = str(exc)
    if _is_forbidden_error(exc):
        return FORBIDDEN_ERROR_MSG
    if any(
        token in msg.lower()
        for token in ('not available', 'private video', 'video unavailable')
    ):
        return UNAVAILABLE_ERROR_MSG
    if any(
        token in msg
        for token in ('Signature solving failed', 'EJS', 'n challenge solving failed')
    ):
        return FETCH_ERROR_MSG + EJS_HINT
    return FETCH_ERROR_MSG


def _normalize_watch_url(entry: dict) -> Optional[str]:
    video_id = entry.get('id')
    url = entry.get('webpage_url') or entry.get('url')
    if video_id and (not url or 'youtube.com' not in str(url) and 'youtu.be' not in str(url)):
        return f"https://www.youtube.com/watch?v={video_id}"
    if url and url.startswith('http'):
        return url
    if video_id:
        return f"https://www.youtube.com/watch?v={video_id}"
    return None


def log_ytdlp_version() -> None:
    version = getattr(yt_dlp, 'version', None)
    ver = getattr(version, '__version__', None) or 'unknown'
    _safe_print(f"[yt-dlp] version: {ver}")
    _safe_print("[yt-dlp] If YouTube 403s return, update yt-dlp with: pip install -U yt-dlp")


def is_guild_busy(ctx) -> bool:
    """True while audio is playing, paused, or being downloaded."""
    guild_id = ctx.guild.id
    if guild_id in downloading:
        return True
    vc = ctx.voice_client
    if vc and (vc.is_playing() or vc.is_paused()):
        return True
    return False


def should_enqueue(ctx) -> bool:
    """True when a new $play should append to the queue instead of starting immediately."""
    if is_guild_busy(ctx):
        return True
    guild_id = ctx.guild.id
    if queues.get(guild_id) and ctx.voice_client and ctx.voice_client.is_connected():
        return True
    return False


def clear_guild_playback_state(guild_id: int) -> None:
    downloading.discard(guild_id)
    active_audio_path.pop(guild_id, None)


def mark_playback_stopped(guild_id: int) -> None:
    """Prevent after_callback from advancing the queue (stop/leave)."""
    skip_queue_advance.add(guild_id)
    clear_guild_playback_state(guild_id)


def cleanup_audio_file(path: Optional[str]) -> None:
    if path and os.path.isfile(path):
        try:
            os.remove(path)
        except OSError:
            pass


def _unique_audio_base(guild_id: int) -> str:
    return f"audio_{guild_id}_{uuid.uuid4().hex[:8]}"


def _ydl_search_opts() -> dict:
    return {
        **YDL_COMMON,
        'format': 'bestaudio/best',
        'default_search': 'ytsearch',
        'extract_flat': 'in_playlist',
        'skip_download': True,
    }


def _ydl_download_opts(audio_base: str) -> dict:
    return {
        **YDL_COMMON,
        'format': 'bestaudio/best',
        'outtmpl': audio_base,
        'postprocessors': [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }],
    }


def _ydl_stream_opts() -> dict:
    return {
        **YDL_COMMON,
        'format': 'bestaudio/best',
        'skip_download': True,
    }


def _pick_audio_url(info: dict) -> Optional[str]:
    if info.get('url'):
        return info['url']
    formats = info.get('formats') or []
    audio_formats = [
        f for f in formats
        if f.get('acodec') not in (None, 'none') and f.get('url')
    ]
    if not audio_formats:
        return None
    best = max(audio_formats, key=lambda f: f.get('abr') or 0)
    return best.get('url')


def _probe_video_available(url: str) -> bool:
    """Quick check that at least one audio format resolves for this URL."""
    opts = {
        **YDL_COMMON,
        'skip_download': True,
        'format': 'bestaudio/best',
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        return bool(_pick_audio_url(info) or (info.get('formats')))
    except (DownloadError, ExtractorError, Exception):
        return False


def _search_youtube_sync(query: str) -> Tuple[Optional[str], Optional[str]]:
    with yt_dlp.YoutubeDL(_ydl_search_opts()) as ydl:
        try:
            info = ydl.extract_info(f"ytsearch5:{query}", download=False)
            entries = [e for e in (info.get('entries') or []) if e]
            if not entries:
                return None, None

            saw_playable_length = False
            last_long_error = None
            for entry in entries:
                duration = entry.get('duration') or 0
                if duration > 600:
                    last_long_error = (
                        f"Error: Video is too long ({duration}s). Max allowed is 600s."
                    )
                    continue
                saw_playable_length = True
                url = _normalize_watch_url(entry)
                title = entry.get('title') or 'Unknown title'
                if not url:
                    continue
                if _probe_video_available(url):
                    return url, title
                _safe_print(f"Search result unavailable, trying next: {title} ({url})")

            if not saw_playable_length and last_long_error:
                return None, last_long_error
            return None, "No playable results found (videos unavailable to the bot)."
        except (DownloadError, ExtractorError) as e:
            _safe_print(f"Search failed: {e}")
        except Exception as e:
            _safe_print(f"Search failed: {e}")
    return None, None


async def search_youtube(query: str) -> Tuple[Optional[str], Optional[str]]:
    return await asyncio.to_thread(_search_youtube_sync, query)


def _download_audio(url: str, audio_base: str) -> str:
    with yt_dlp.YoutubeDL(_ydl_download_opts(audio_base)) as ydl:
        ydl.download([url])
    path = f"{audio_base}.mp3"
    if not os.path.isfile(path):
        raise DownloadError(f"Expected audio file not found: {path}")
    return path


def _stream_audio_source(url: str, ctx) -> discord.PCMVolumeTransformer:
    with yt_dlp.YoutubeDL(_ydl_stream_opts()) as ydl:
        info = ydl.extract_info(url, download=False)
    stream_url = _pick_audio_url(info)
    if not stream_url:
        raise ExtractorError('No streamable audio URL found', expected=True)
    if _is_broken_android_vr_url(stream_url):
        raise DownloadError(
            'HTTP Error 403: Forbidden (refusing android_vr stream URL that YouTube blocks)'
        )
    volume = volumes.get(ctx.guild.id, 0.5)
    ffmpeg_opts = '-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5'
    return discord.PCMVolumeTransformer(
        discord.FFmpegPCMAudio(stream_url, before_options=ffmpeg_opts),
        volume=volume,
    )


def get_audio_source(url: str, ctx) -> TrackResult:
    """Download to a unique file or stream; returns (source, file_path or None)."""
    guild_id = ctx.guild.id
    audio_base = _unique_audio_base(guild_id)
    try:
        path = _download_audio(url, audio_base)
        volume = volumes.get(guild_id, 0.5)
        source = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(path), volume=volume)
        return source, path
    except (DownloadError, ExtractorError) as e:
        _safe_print(f"Download failed, trying stream fallback: {e}")
        try:
            return _stream_audio_source(url, ctx), None
        except (DownloadError, ExtractorError) as stream_err:
            if _is_forbidden_error(e) or _is_forbidden_error(stream_err):
                raise DownloadError(str(stream_err) if _is_forbidden_error(stream_err) else str(e)) from stream_err
            raise


async def fetch_track_source(ctx, url: str) -> Tuple[Optional[discord.PCMVolumeTransformer], Optional[str]]:
    """Fetch audio under the guild download lock. Returns (source, path) or (None, None)."""
    guild_id = ctx.guild.id
    lock = download_locks.setdefault(guild_id, asyncio.Lock())
    try:
        async with lock:
            downloading.add(guild_id)
            try:
                return await asyncio.to_thread(get_audio_source, url, ctx)
            finally:
                downloading.discard(guild_id)
    except (DownloadError, ExtractorError) as e:
        _safe_print(f"Audio fetch failed: {e}")
        await ctx.send(f"❌ {format_ytdlp_error(e)}")
        await disconnect_voice_if_idle(ctx)
        return None, None


def _make_after_callback(ctx, bot, audio_path: Optional[str]) -> Callable:
    guild_id = ctx.guild.id

    def after_callback(error):
        if error:
            _safe_print(f"Playback error: {error}")
        if guild_id in skip_queue_advance:
            skip_queue_advance.discard(guild_id)
            cleanup_audio_file(audio_path)
            active_audio_path.pop(guild_id, None)
            return
        cleanup_audio_file(audio_path)
        active_audio_path.pop(guild_id, None)
        asyncio.run_coroutine_threadsafe(play_next_from_queue(ctx, bot), bot.loop)

    return after_callback


async def enqueue_track(ctx, url: str, title: str, query: str, requester: str) -> None:
    log_song_request(requester, title, query, "queue")
    queues.setdefault(ctx.guild.id, []).append((url, title, requester))
    await ctx.send(f"🎵 Added to queue: {title} (requested by {ctx.author.display_name})")


async def start_immediate_track(
    ctx,
    bot,
    url: str,
    title: str,
    query: str,
    requester: str,
) -> bool:
    log_song_request(requester, title, query, "play")
    skip_queue_advance.discard(ctx.guild.id)
    if not await ensure_voice_connected(ctx):
        return False

    source, path = await fetch_track_source(ctx, url)
    if source is None:
        return False

    if path:
        active_audio_path[ctx.guild.id] = path

    if await start_playback(ctx, source, after=_make_after_callback(ctx, bot, path)):
        await ctx.send(f"🎵 Now playing: {title} (requested by {ctx.author.display_name})")
        return True

    cleanup_audio_file(path)
    active_audio_path.pop(ctx.guild.id, None)
    return False


async def play_next_from_queue(ctx, bot) -> None:
    """Play queued tracks; disconnect when the queue is empty."""
    guild_id = ctx.guild.id
    skip_queue_advance.discard(guild_id)

    while queues.get(guild_id):
        next_url, next_title, next_requester = queues[guild_id][0]
        log_song_request(next_requester, next_title, next_url, "playing (queued)")

        if not await ensure_voice_connected(ctx):
            return

        source, path = await fetch_track_source(ctx, next_url)
        if source is None:
            queues[guild_id].pop(0)
            await ctx.send(f"⏭️ Skipped (couldn't fetch): {next_title}")
            continue

        if path:
            active_audio_path[guild_id] = path

        if await start_playback(ctx, source, after=_make_after_callback(ctx, bot, path)):
            queues[guild_id].pop(0)
            name = next_requester.split(' (')[0]
            await ctx.send(f"🎵 Now playing: {next_title} (requested by {name})")
            return

        cleanup_audio_file(path)
        active_audio_path.pop(guild_id, None)
        queues[guild_id].pop(0)
        await ctx.send(f"⏭️ Skipped (playback failed): {next_title}")

    await ctx.send("🎵 Queue is empty, leaving voice channel.")
    if ctx.voice_client:
        await ctx.voice_client.disconnect()
    queues.pop(guild_id, None)
    clear_guild_playback_state(guild_id)


async def disconnect_voice_if_idle(ctx) -> None:
    vc = ctx.voice_client
    if vc and not vc.is_playing() and not vc.is_paused():
        await vc.disconnect()


async def _disconnect_voice_client(vc) -> None:
    try:
        await vc.disconnect(force=True)
    except TypeError:
        await vc.disconnect()


async def ensure_voice_connected(ctx, *, timeout: float = 30.0) -> bool:
    if not ctx.author.voice or not ctx.author.voice.channel:
        await ctx.send("You need to be in a voice channel!")
        return False

    channel = ctx.author.voice.channel
    vc = ctx.voice_client

    if vc and vc.channel != channel:
        await _disconnect_voice_client(vc)

    if not ctx.voice_client or ctx.voice_client.channel != channel:
        try:
            await channel.connect(timeout=timeout, reconnect=True)
        except (discord.ClientException, asyncio.TimeoutError, OSError) as e:
            _safe_print(f"Voice connect failed: {e}")
            await ctx.send(f"❌ {VOICE_CONNECT_ERROR_MSG}")
            return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        vc = ctx.voice_client
        if vc and vc.is_connected():
            return True
        await asyncio.sleep(0.2)

    await ctx.send(f"❌ {VOICE_CONNECT_ERROR_MSG}")
    if ctx.voice_client:
        await _disconnect_voice_client(ctx.voice_client)
    return False


async def start_playback(
    ctx,
    source: discord.AudioSource,
    *,
    after: Optional[Callable] = None,
) -> bool:
    if not ctx.voice_client or not ctx.voice_client.is_connected():
        await ctx.send("Not connected to voice. Use `$leave` then `$play` again.")
        return False
    try:
        ctx.voice_client.play(source, after=after)
        return True
    except discord.ClientException as e:
        _safe_print(f"Playback failed: {e}")
        await ctx.send(f"Playback failed: {e}")
        return False
