# bot.py
import discord
from discord.ext import commands
from dotenv import load_dotenv
import asyncio
import os
import signal
import atexit

# Load environment variables
load_dotenv()
TOKEN = os.getenv("DISCORD_TOKEN")

# Discord bot setup
intents = discord.Intents.default()
intents.message_content = True
intents.voice_states = True
bot = commands.Bot(command_prefix="$", intents=intents)

# Track the bot's running task
bot_task = None

@bot.event
async def on_ready():
    print(f"Bot is online as {bot.user}")

async def shutdown_bot():
    """Cleanly shut down the bot and remove any temp files."""
    print("Shutting down bot...")
    try:
        # Attempt to delete leftover audio artifacts
        for file in os.listdir():
            if file.startswith("audio") and (file.endswith(".mp3") or ".part" in file):
                try:
                    os.remove(file)
                    print(f"Removed temp file: {file}")
                except Exception as e:
                    print(f"Error removing {file}: {e}")
    except Exception as e:
        print(f"Cleanup error: {e}")

    await bot.close()

def run_bot():
    """Entry point for GUI to run the bot with its own loop."""
    global bot_task
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    bot_task = loop.create_task(main())

    # Register signal handler (e.g., for CTRL+C or SIGINT)
    def handle_shutdown():
        if not bot_task.done():
            print("Received shutdown signal, closing bot...")
            loop.run_until_complete(shutdown_bot())

    signal.signal(signal.SIGINT, lambda s, f: handle_shutdown())
    signal.signal(signal.SIGTERM, lambda s, f: handle_shutdown())

    atexit.register(handle_shutdown)  # Also run on exit

    try:
        loop.run_until_complete(bot_task)
    finally:
        loop.run_until_complete(loop.shutdown_asyncgens())
        loop.close()

async def main():
    # Load cogs/extensions here
    await bot.load_extension("music_cog")
    await bot.start(TOKEN)
