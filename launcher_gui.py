# Desktop shortcut: use start_bot.bat or set shortcut "Start in" to this project folder.
import os
import signal
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import scrolledtext, ttk

PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
MAIN_SCRIPT = os.path.join(PROJECT_DIR, "main.py")

# UI colors
BG = "#1a1b26"
PANEL = "#24283b"
TEXT = "#c0caf5"
MUTED = "#565f89"
ACCENT = "#7aa2f7"
LOG_BG = "#1e1e2e"
LOG_FG = "#a9b1d6"

STATUS_COLORS = {
    "Offline": "#565f89",
    "Connecting...": "#e0af68",
    "Online": "#9ece6a",
    "Stopped": "#565f89",
    "Crashed": "#f7768e",
}

GATEWAY_CONNECTED_MARKER = "has connected to Gateway"

# Lines hidden from the launcher log (bot still logs errors elsewhere)
_LOG_SKIP_PREFIXES = (
    "WARNING: [youtube]",
    "INFO     discord.voice_state",
    "INFO     discord.voice_client",
)
_LOG_SKIP_CONTAINS = (
    "Voice handshake",
    "Starting voice handshake",
    "voice handshake is being terminated",
    "Deprecated Feature: Support for Python version",
)


def _should_show_log_line(line: str) -> bool:
    if line.startswith(_LOG_SKIP_PREFIXES):
        return False
    if any(part in line for part in _LOG_SKIP_CONTAINS):
        return False
    return True


class BotLauncherApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Personal Music Bot")
        self.root.geometry("760x520")
        self.root.minsize(520, 400)
        self.root.configure(bg=BG)

        self.process = None
        self._expect_running = False
        self._poll_job = None

        self._build_ui()
        self.set_status("Offline")

    def _build_ui(self):
        style = ttk.Style()
        if "clam" in style.theme_names():
            style.theme_use("clam")

        # Grid: header (fixed) | log (expands) | footer (fixed at bottom)
        self.root.grid_rowconfigure(0, weight=0)
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_rowconfigure(2, weight=0)
        self.root.grid_columnconfigure(0, weight=1)

        header = tk.Frame(self.root, bg=BG, padx=16, pady=12)
        header.grid(row=0, column=0, sticky="ew")

        title_frame = tk.Frame(header, bg=BG)
        title_frame.pack(side=tk.LEFT, fill=tk.X, expand=True)

        tk.Label(
            title_frame,
            text="Personal Music Bot",
            font=("Segoe UI", 16, "bold"),
            fg=TEXT,
            bg=BG,
        ).pack(anchor=tk.W)
        tk.Label(
            title_frame,
            text="Start and monitor your Discord music bot",
            font=("Segoe UI", 9),
            fg=MUTED,
            bg=BG,
        ).pack(anchor=tk.W)

        self.status_badge = tk.Frame(header, bg=STATUS_COLORS["Offline"], padx=10, pady=4)
        self.status_badge.pack(side=tk.RIGHT)
        self.status_label = tk.Label(
            self.status_badge,
            text="Offline",
            font=("Segoe UI", 10, "bold"),
            fg="#1a1b26",
            bg=STATUS_COLORS["Offline"],
        )
        self.status_label.pack()

        log_frame = tk.Frame(self.root, bg=PANEL, padx=12, pady=8)
        log_frame.grid(row=1, column=0, sticky="nsew", padx=12, pady=(0, 0))
        log_frame.grid_rowconfigure(0, weight=1)
        log_frame.grid_columnconfigure(0, weight=1)

        self.console = scrolledtext.ScrolledText(
            log_frame,
            state="disabled",
            wrap="word",
            font=("Consolas", 10),
            bg=LOG_BG,
            fg=LOG_FG,
            insertbackground=LOG_FG,
            relief=tk.FLAT,
            borderwidth=0,
            height=8,
        )
        self.console.grid(row=0, column=0, sticky="nsew")

        footer = tk.Frame(self.root, bg=BG, padx=16, pady=12)
        footer.grid(row=2, column=0, sticky="ew")
        footer.grid_propagate(True)

        self.start_button = ttk.Button(footer, text="Start Bot", command=self.start_bot)
        self.start_button.pack(side=tk.LEFT, padx=(0, 8))

        self.stop_button = ttk.Button(footer, text="Stop Bot", command=self.stop_bot, state=tk.DISABLED)
        self.stop_button.pack(side=tk.LEFT)

    def set_status(self, status: str):
        color = STATUS_COLORS.get(status, STATUS_COLORS["Offline"])
        self.status_badge.configure(bg=color)
        self.status_label.configure(text=status, bg=color)

    def log(self, message: str):
        self.console.config(state="normal")
        self.console.insert(tk.END, message + "\n")
        self.console.see(tk.END)
        self.console.config(state="disabled")

    def _on_gateway_connected(self):
        if self._expect_running and self.process and self.process.poll() is None:
            self.set_status("Online")

    def _check_process(self):
        self._poll_job = None
        if not self._expect_running or self.process is None:
            return

        code = self.process.poll()
        if code is not None:
            self._expect_running = False
            self.process = None
            self.start_button.config(state=tk.NORMAL)
            self.stop_button.config(state=tk.DISABLED)
            self.set_status("Crashed")
            self.log(f"Bot process exited with code {code}.")
            return

        self._poll_job = self.root.after(500, self._check_process)

    def _schedule_process_check(self):
        if self._poll_job:
            self.root.after_cancel(self._poll_job)
        self._poll_job = self.root.after(500, self._check_process)

    def _handle_log_line(self, line: str):
        if GATEWAY_CONNECTED_MARKER in line:
            self.root.after(0, self._on_gateway_connected)
        if _should_show_log_line(line):
            self.root.after(0, lambda l=line: self.log(l))

    def stream_output(self, pipe):
        for raw in iter(pipe.readline, b""):
            line = raw.decode("utf-8", errors="ignore").rstrip()
            if line:
                self._handle_log_line(line)
        if self._expect_running:
            self.root.after(0, self._on_process_stream_end)

    def _on_process_stream_end(self):
        if self.process and self.process.poll() is not None:
            self._expect_running = False
            self.start_button.config(state=tk.NORMAL)
            self.stop_button.config(state=tk.DISABLED)
            if self.status_label.cget("text") == "Connecting...":
                self.set_status("Crashed")
            elif self.status_label.cget("text") == "Online":
                self.set_status("Crashed")
            self.log("Bot process ended.")

    def start_bot(self):
        if self.process is not None:
            self.log("Bot is already running.")
            return

        if not os.path.isfile(MAIN_SCRIPT):
            self.log(f"Error: main.py not found at {MAIN_SCRIPT}")
            return

        self.log("Starting bot...")
        self._expect_running = True
        self.set_status("Connecting...")

        self.process = subprocess.Popen(
            [sys.executable, MAIN_SCRIPT],
            cwd=PROJECT_DIR,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=1,
        )

        threading.Thread(
            target=self.stream_output,
            args=(self.process.stdout,),
            daemon=True,
        ).start()

        self.start_button.config(state=tk.DISABLED)
        self.stop_button.config(state=tk.NORMAL)
        self._schedule_process_check()

    def stop_bot(self):
        if not self.process:
            return

        self.log("Stopping bot...")
        self._expect_running = False
        try:
            if os.name == "nt":
                self.process.send_signal(signal.CTRL_C_EVENT)
            else:
                self.process.send_signal(signal.SIGINT)
            self.process.wait(timeout=10)
        except Exception as e:
            self.log(f"Failed clean shutdown, killing process. Reason: {e}")
            self.process.kill()
            try:
                self.process.wait(timeout=5)
            except Exception:
                pass

        self.process = None
        self.start_button.config(state=tk.NORMAL)
        self.stop_button.config(state=tk.DISABLED)
        self.set_status("Stopped")
        self.log("Bot stopped.")


def main():
    os.chdir(PROJECT_DIR)
    root = tk.Tk()
    BotLauncherApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
