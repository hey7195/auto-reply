import asyncio
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.parse import quote
from urllib.request import Request, urlopen

from dotenv import set_key
from loguru import logger

from utils.platform_utils import trans_cookies

try:
    from playwright.async_api import async_playwright
except ImportError:
    async_playwright = None


GOOFISH_DOMAIN_KEYWORD = "goofish.com"
REQUIRED_COOKIE_KEYS = (
    "unb",
    "cookie2",
    "cna",
    "t",
    "_m_h5_tk",
    "_m_h5_tk_enc",
)

DEFAULT_BROWSER_DEBUG_HOST = "127.0.0.1"
DEFAULT_BROWSER_DEBUG_PORT = 9222
DEFAULT_BROWSER_PROFILE_DIR = "AutoReply/browser_profile/default"


class BrowserCookieLoginError(RuntimeError):
    """Raised when browser-assisted cookie login fails."""


def get_project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_env_path(env_path=None) -> Path:
    if env_path:
        return Path(env_path)
    return get_project_root() / ".env"


def get_browser_user_data_dir(user_data_dir=None) -> Path:
    if user_data_dir:
        path = Path(user_data_dir)
        return path if path.is_absolute() else get_project_root() / path
    configured_dir = str(os.getenv("BROWSER_LOGIN_USER_DATA_DIR", "")).strip()
    if configured_dir:
        path = Path(configured_dir)
        return path if path.is_absolute() else get_project_root() / path
    local_app_data = str(os.getenv("LOCALAPPDATA", "")).strip()
    if local_app_data:
        return Path(local_app_data) / DEFAULT_BROWSER_PROFILE_DIR
    return Path.home() / "AppData" / "Local" / DEFAULT_BROWSER_PROFILE_DIR


def get_browser_debug_host() -> str:
    return str(os.getenv("BROWSER_LOGIN_DEBUG_HOST", DEFAULT_BROWSER_DEBUG_HOST)).strip() or DEFAULT_BROWSER_DEBUG_HOST


def get_browser_debug_port() -> int:
    return int(os.getenv("BROWSER_LOGIN_DEBUG_PORT", str(DEFAULT_BROWSER_DEBUG_PORT)))


def get_browser_login_cdp_url() -> str:
    configured_url = str(os.getenv("BROWSER_LOGIN_CDP_URL", "")).strip()
    if configured_url:
        return configured_url.rstrip("/")
    return f"http://{get_browser_debug_host()}:{get_browser_debug_port()}"


def is_browser_debug_port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def get_browser_executable_path() -> str:
    configured_path = str(os.getenv("BROWSER_LOGIN_BROWSER_PATH", "")).strip()
    if configured_path:
        return configured_path

    candidates = [
        os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Google", "Chrome", "Application", "chrome.exe"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).exists():
            return candidate
    return ""


def ensure_browser_login_browser(login_url=None):
    host = get_browser_debug_host()
    port = get_browser_debug_port()
    if is_browser_debug_port_open(host, port):
        return False

    user_data_dir = get_browser_user_data_dir()
    user_data_dir.mkdir(parents=True, exist_ok=True)
    browser_path = get_browser_executable_path()
    if not browser_path:
        logger.warning("未找到 Chrome 路径，将在需要扫码时由 Playwright 打开固定登录浏览器")
        return False

    target_url = str(login_url or os.getenv("BROWSER_LOGIN_URL", "https://www.goofish.com/im")).strip()
    command = [
        browser_path,
        f"--remote-debugging-port={port}",
        f"--user-data-dir={user_data_dir}",
        "--no-first-run",
        "--no-default-browser-check",
    ]
    if target_url:
        command.append(target_url)

    popen_kwargs = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if sys.platform == "win32":
        popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    subprocess.Popen(command, **popen_kwargs)
    deadline = time.time() + float(os.getenv("BROWSER_LOGIN_DEBUG_WAIT_SECONDS", "5"))
    while time.time() < deadline:
        if is_browser_debug_port_open(host, port):
            return True
        time.sleep(0.2)
    return True


def open_url_in_browser_login_browser(url: str):
    host = get_browser_debug_host()
    port = get_browser_debug_port()
    if is_browser_debug_port_open(host, port):
        request = Request(
            f"http://{host}:{port}/json/new?{quote(url, safe='')}",
            method="PUT",
        )
        urlopen(request, timeout=3)
        return False
    return ensure_browser_login_browser(login_url=url)


def build_cookie_string_from_playwright_cookies(cookies) -> str:
    pairs = []
    for cookie in cookies:
        domain = str(cookie.get("domain", "") or "")
        if GOOFISH_DOMAIN_KEYWORD not in domain:
            continue
        name = str(cookie.get("name", "") or "").strip()
        value = str(cookie.get("value", "") or "").strip()
        if not name or not value:
            continue
        pairs.append(f"{name}={value}")
    return "; ".join(pairs)


def get_missing_required_cookie_keys(cookie_str: str):
    parsed = trans_cookies(cookie_str)
    return [cookie_key for cookie_key in REQUIRED_COOKIE_KEYS if not parsed.get(cookie_key)]


def write_cookie_string_to_env(cookie_str: str, env_path=None):
    target_path = get_env_path(env_path)
    if not target_path.exists():
        target_path.write_text("", encoding="utf-8")
    set_key(str(target_path), "COOKIES_STR", cookie_str)
    os.environ["COOKIES_STR"] = cookie_str
    return target_path


def should_auto_install_playwright_chromium(error: Exception) -> bool:
    error_message = str(error)
    return "Executable doesn't exist" in error_message and "chrom" in error_message.lower()


def install_playwright_chromium():
    logger.warning("检测到 Chromium 未安装，正在自动执行 playwright install chromium")
    result = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "chromium"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        raise BrowserCookieLoginError(
            "自动安装 Chromium 失败。\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
    logger.success("Chromium 安装完成，正在重新打开登录窗口")


async def sync_cookie_from_context(context, login_url, deadline, poll_interval, settle_seconds, env_path):
    page = context.pages[0] if context.pages else await context.new_page()
    await page.goto(login_url, wait_until="load")
    await page.bring_to_front()
    if settle_seconds > 0:
        await asyncio.sleep(settle_seconds)

    last_missing = list(REQUIRED_COOKIE_KEYS)
    while time.time() < deadline:
        cookie_str = build_cookie_string_from_playwright_cookies(await context.cookies())
        if cookie_str:
            missing = get_missing_required_cookie_keys(cookie_str)
            if not missing:
                write_cookie_string_to_env(cookie_str, env_path=env_path)
                logger.success("已自动获取并保存最新 Cookie")
                return cookie_str
            last_missing = missing
        await asyncio.sleep(poll_interval)

    raise BrowserCookieLoginError(
        "浏览器登录超时，仍缺少必要 Cookie: " + ", ".join(last_missing)
    )


async def sync_cookie_from_cdp_browser(playwright, cdp_url, login_url, deadline, poll_interval, settle_seconds, env_path):
    browser = await playwright.chromium.connect_over_cdp(cdp_url)
    context = browser.contexts[0] if browser.contexts else await browser.new_context()
    return await sync_cookie_from_context(
        context,
        login_url,
        deadline,
        poll_interval,
        settle_seconds,
        env_path,
    )


async def launch_browser_login_and_sync_env_async(timeout_seconds=None, env_path=None, login_url=None):
    if async_playwright is None:
        raise BrowserCookieLoginError(
            "未安装 playwright。请先执行: python -m pip install playwright && python -m playwright install chromium"
        )

    timeout_seconds = int(timeout_seconds or os.getenv("BROWSER_LOGIN_TIMEOUT_SECONDS", "300"))
    cdp_url = get_browser_login_cdp_url()
    prefer_cdp = str(os.getenv("BROWSER_LOGIN_USE_CDP", "True")).lower() == "true"
    poll_interval = float(os.getenv("BROWSER_LOGIN_POLL_INTERVAL_SECONDS", "1"))
    settle_seconds = float(os.getenv("BROWSER_LOGIN_SETTLE_SECONDS", "3"))
    login_url = str(login_url or os.getenv("BROWSER_LOGIN_URL", "https://www.goofish.com/im")).strip()
    user_data_dir = get_browser_user_data_dir()
    user_data_dir.mkdir(parents=True, exist_ok=True)

    logger.info(f"启动浏览器登录窗口，请完成登录并通过消息页滑块验证，登录数据目录: {user_data_dir}")
    deadline = time.time() + timeout_seconds
    last_missing = list(REQUIRED_COOKIE_KEYS)

    for launch_attempt in range(2):
        async with async_playwright() as playwright:
            if prefer_cdp:
                ensure_browser_login_browser(login_url=login_url)
                try:
                    return await sync_cookie_from_cdp_browser(
                        playwright,
                        cdp_url,
                        login_url,
                        deadline,
                        poll_interval,
                        settle_seconds,
                        env_path,
                    )
                except BrowserCookieLoginError:
                    raise
                except Exception as error:
                    logger.warning(f"无法接管固定登录浏览器，将尝试由 Playwright 打开: {error}")

            try:
                context = await playwright.chromium.launch_persistent_context(
                    str(user_data_dir),
                    headless=False,
                )
            except Exception as error:
                if launch_attempt == 0 and should_auto_install_playwright_chromium(error):
                    install_playwright_chromium()
                    continue
                raise BrowserCookieLoginError(f"无法启动浏览器登录窗口: {error}") from error

            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(login_url, wait_until="load")
            await page.bring_to_front()
            if settle_seconds > 0:
                await asyncio.sleep(settle_seconds)

            try:
                while time.time() < deadline:
                    cookie_str = build_cookie_string_from_playwright_cookies(await context.cookies())
                    if cookie_str:
                        missing = get_missing_required_cookie_keys(cookie_str)
                        if not missing:
                            write_cookie_string_to_env(cookie_str, env_path=env_path)
                            logger.success("已自动获取并保存最新 Cookie")
                            return cookie_str
                        last_missing = missing
                    await asyncio.sleep(poll_interval)
            finally:
                await context.close()

    raise BrowserCookieLoginError(
        "浏览器登录超时，仍缺少必要 Cookie: " + ", ".join(last_missing)
    )


def run_browser_login_async_in_thread(timeout_seconds=None, env_path=None, login_url=None):
    result = {}
    error = {}

    def target():
        try:
            result["cookie_str"] = asyncio.run(
                launch_browser_login_and_sync_env_async(
                    timeout_seconds=timeout_seconds,
                    env_path=env_path,
                    login_url=login_url,
                )
            )
        except Exception as exc:  # pragma: no cover - exercised via wrapper
            error["exception"] = exc

    thread = threading.Thread(target=target, name="browser-login", daemon=True)
    thread.start()
    thread.join()

    if "exception" in error:
        raise error["exception"]
    return result["cookie_str"]


def launch_browser_login_and_sync_env(timeout_seconds=None, env_path=None, login_url=None):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(
            launch_browser_login_and_sync_env_async(
                timeout_seconds=timeout_seconds,
                env_path=env_path,
                login_url=login_url,
            )
        )

    return run_browser_login_async_in_thread(
        timeout_seconds=timeout_seconds,
        env_path=env_path,
        login_url=login_url,
    )
