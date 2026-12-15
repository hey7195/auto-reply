import os
import shutil
import sys
import threading
from pathlib import Path

import uvicorn
from dotenv import load_dotenv

from app import app
from browser_cookie_login import (
    ensure_browser_login_browser,
    get_browser_user_data_dir,
    open_url_in_browser_login_browser,
)


PROMPT_FILENAMES = ("auto_welcome.txt", "auto_reply_rules.txt", "delivery_flow.txt")


def app_root():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def bundled_root(root):
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", root / "_internal"))
    return Path(__file__).resolve().parent


def ensure_runtime_files(root):
    for relative_dir in (
        "data",
        "data/browser_profile/default",
        "data/card_secrets",
        "prompts",
    ):
        (root / relative_dir).mkdir(parents=True, exist_ok=True)

    env_path = root / ".env"
    if not env_path.exists() or env_path.stat().st_size == 0:
        example_path = root / ".env.example"
        if not example_path.exists():
            example_path = bundled_root(root) / ".env.example"
        env_path.write_text(
            example_path.read_text(encoding="utf-8") if example_path.exists() else "",
            encoding="utf-8",
        )

    default_prompt_dir = bundled_root(root) / "prompts"
    for filename in PROMPT_FILENAMES:
        target = root / "prompts" / filename
        if not target.exists() or target.stat().st_size == 0:
            source = default_prompt_dir / filename
            if source.exists():
                shutil.copyfile(source, target)
            else:
                target.write_text("", encoding="utf-8")


def load_environment(root):
    env_path = root / ".env"
    example_path = root / ".env.example"
    if env_path.exists():
        load_dotenv(env_path, override=False)
    if example_path.exists():
        load_dotenv(example_path, override=False)

    os.environ.setdefault("OPEN_PANEL_ON_STARTUP", "True")
    os.environ.setdefault("PANEL_URL", "http://127.0.0.1:8765/")
    os.environ.setdefault("ENABLE_BROWSER_LOGIN_ON_STARTUP", "True")
    os.environ.setdefault("OPEN_BROWSER_LOGIN_ON_STARTUP", "True")
    os.environ.setdefault("BROWSER_LOGIN_USE_CDP", "True")
    os.environ.setdefault("BROWSER_LOGIN_URL", "https://www.goofish.com/im")
    os.environ.setdefault("BROWSER_LOGIN_DEBUG_HOST", "127.0.0.1")
    os.environ.setdefault("BROWSER_LOGIN_DEBUG_PORT", "9222")
    os.environ.setdefault("BROWSER_LOGIN_CDP_URL", "http://127.0.0.1:9222")


def configure_windowed_stdio(root):
    log_path = root / "data" / "launcher.log"
    if not getattr(sys, "frozen", False):
        return log_path
    if sys.stdout is not None and sys.stderr is not None:
        return log_path

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_file = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = log_file
    if sys.stderr is None:
        sys.stderr = log_file
    return log_path


def create_panel_server(panel_app, host, port):
    config = uvicorn.Config(panel_app, host=host, port=port, log_level="info")
    return uvicorn.Server(config)


class PanelService:
    def __init__(self, panel_app, host, port, server_factory=create_panel_server):
        self.panel_app = panel_app
        self.host = host
        self.port = port
        self.server_factory = server_factory
        self.server = None
        self.thread = None
        self.lock = threading.Lock()
        self.last_error = ""

    def start(self):
        with self.lock:
            if self.thread and self.thread.is_alive():
                return
            self.last_error = ""
            self.server = self.server_factory(self.panel_app, self.host, self.port)
            self.server.should_exit = False
            self.thread = threading.Thread(
                target=self._run,
                name="panel-server",
                daemon=True,
            )
            self.thread.start()

    def stop(self):
        with self.lock:
            server = self.server
            thread = self.thread
            if server:
                server.should_exit = True

        if thread and thread.is_alive():
            thread.join(timeout=5)

        with self.lock:
            if self.thread is thread and (not thread or not thread.is_alive()):
                self.thread = None
                self.server = None

    def is_running(self):
        thread = self.thread
        return bool(thread and thread.is_alive())

    def _run(self):
        try:
            self.server.run()
        except Exception as error:
            self.last_error = str(error)
            print(f"Panel server stopped with error: {error}")


def run_control_window(panel_app, host, port, panel_url, browser_profile):
    import tkinter as tk
    from tkinter import messagebox

    service = PanelService(panel_app, host, port)
    service.start()

    window = tk.Tk()
    window.title("自动回复控制台")
    window.geometry("460x260")
    window.resizable(False, False)
    window.configure(bg="#f6f7f9")

    status_text = tk.StringVar()
    closed = False
    refresh_after_id = None

    container = tk.Frame(window, bg="#f6f7f9", padx=18, pady=16)
    container.pack(fill="both", expand=True)

    title = tk.Label(
        container,
        text="自动回复控制台",
        bg="#f6f7f9",
        fg="#111827",
        font=("Microsoft YaHei UI", 13, "bold"),
        anchor="w",
    )
    title.pack(fill="x")

    status = tk.Label(
        container,
        textvariable=status_text,
        bg="#f6f7f9",
        fg="#374151",
        justify="left",
        anchor="w",
        wraplength=420,
        font=("Microsoft YaHei UI", 9),
    )
    status.pack(fill="x", pady=(12, 14))

    button_bar = tk.Frame(container, bg="#f6f7f9")
    button_bar.pack(fill="x")

    def open_panel():
        if not service.is_running():
            service.start()
        try:
            open_url_in_browser_login_browser(panel_url)
        except Exception as error:
            messagebox.showerror("打开失败", str(error))

    def toggle_service():
        if service.is_running():
            service.stop()
        else:
            service.start()
        refresh_status()

    def exit_program():
        nonlocal closed, refresh_after_id
        if closed:
            return
        closed = True
        if refresh_after_id:
            try:
                window.after_cancel(refresh_after_id)
            except tk.TclError:
                pass
        service.stop()
        window.destroy()

    open_button = tk.Button(
        button_bar,
        text="打开面板",
        command=open_panel,
        width=12,
        height=2,
    )
    open_button.pack(side="left", padx=(0, 10))

    toggle_button = tk.Button(
        button_bar,
        text="停止服务",
        command=toggle_service,
        width=12,
        height=2,
    )
    toggle_button.pack(side="left", padx=(0, 10))

    exit_button = tk.Button(
        button_bar,
        text="退出程序",
        command=exit_program,
        width=12,
        height=2,
    )
    exit_button.pack(side="left")

    hint = tk.Label(
        container,
        text="关闭此窗口会退出后台服务；只关闭网页不会退出程序。",
        bg="#f6f7f9",
        fg="#6b7280",
        anchor="w",
        font=("Microsoft YaHei UI", 8),
    )
    hint.pack(fill="x", pady=(16, 0))

    def refresh_status():
        nonlocal refresh_after_id
        if closed:
            return
        if refresh_after_id:
            try:
                window.after_cancel(refresh_after_id)
            except tk.TclError:
                pass
            refresh_after_id = None
        running = service.is_running()
        state = "运行中" if running else "已停止"
        detail = f"面板服务：{state}\n服务地址：{panel_url}\n浏览器目录：{browser_profile}"
        if service.last_error:
            detail += f"\n错误：{service.last_error}"
        status_text.set(detail)
        toggle_button.configure(text="停止服务" if running else "启动服务")
        refresh_after_id = window.after(1000, refresh_status)

    window.protocol("WM_DELETE_WINDOW", exit_program)
    refresh_status()
    window.mainloop()


def main():
    root = app_root()
    os.chdir(root)
    ensure_runtime_files(root)
    configure_windowed_stdio(root)
    load_environment(root)

    host = os.getenv("PANEL_HOST", "127.0.0.1")
    port = int(os.getenv("PANEL_PORT", "8765"))
    print(f"Platform browser profile: {get_browser_user_data_dir()}")
    ensure_browser_login_browser(login_url=os.getenv("BROWSER_LOGIN_URL", "https://www.goofish.com/im"))
    run_control_window(
        app,
        host,
        port,
        os.getenv("PANEL_URL", "http://127.0.0.1:8765/"),
        get_browser_user_data_dir(),
    )


if __name__ == "__main__":
    main()
