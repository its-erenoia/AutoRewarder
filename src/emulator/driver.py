"""Edge WebDriver setup for per-account profiles."""

import os
import shutil
import subprocess
from selenium import webdriver
from selenium.webdriver.edge.options import Options


class DriverManager:
    """
    Manages the Selenium WebDriver for MS Edge.

    Each DriverManager instance is bound to a specific Edge --user-data-dir
    (i.e. one account). Switching account = rebuilding this manager with a
    different profile_path.
    """

    # Bloated Edge cache directories that are safe to prune periodically
    # without affecting Microsoft account login sessions (Cookies, Local
    # Storage, Preferences, Login Data, and Network are never touched).
    _CACHE_REL_PATHS = (
        os.path.join("Default", "Cache"),
        os.path.join("Default", "Code Cache"),
        os.path.join("Default", "GPUCache"),
        os.path.join("Default", "Service Worker", "CacheStorage"),
        os.path.join("Default", "Service Worker", "ScriptCache"),
        "GrShaderCache",
        "ShaderCache",
        "GraphiteDawnCache",
        "ProvenanceData",
        "component_crx_cache",
        "Crashpad",
        "OptGuideOnDeviceModel",
    )

    def __init__(self, profile_path=None, hide_browser=False, logger=None):
        """
        Args:
            profile_path (str | None): Absolute path to the Selenium --user-data-dir
                directory. None when no account is selected (empty state). In that
                case setup_driver will raise, since there is nothing to launch.
            hide_browser (bool): Whether to run the browser in headless mode.
            logger (callable | None): Optional logging callback.
        """
        self.profile_path = profile_path
        self.hide_browser = hide_browser
        self._logger = logger

    def _log(self, message):
        if self._logger:
            self._logger(message)

    # Realistic iPhone UA so Microsoft Rewards credits the searches as mobile.
    MOBILE_USER_AGENT = (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_2_1 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2 "
        "Mobile/15E148 Safari/604.1"
    )
    MOBILE_WINDOW_SIZE = "412,915"
    DESKTOP_WINDOW_SIZE = "1920,1080"

    def setup_driver(self, headless=None, disable_identity=False, mobile=False):
        """
        Set up the Selenium WebDriver for MS Edge using this manager's profile.

        Args:
            headless: Headless override. Falls back to self.hide_browser.
            disable_identity: When True, add Edge/Chromium flags that disable
                the Windows-account-based auto sign-in. Used during First
                Setup so a second MSA can actually log in.
            mobile: When True, launch Edge with an iPhone user agent and a
                mobile-sized viewport so Rewards credits the searches as
                mobile. When False, use the desktop viewport.

        Returns:
            webdriver.Edge: The configured WebDriver instance.

        Raises:
            RuntimeError: If profile_path is None (no account selected).
        """
        if not self.profile_path:
            raise RuntimeError(
                "No account selected: cannot start the browser. "
                "Create or select an account first."
            )

        if headless is None:
            headless = self.hide_browser

        # Gracefully close stale msedge.exe processes holding THIS exact profile_path
        # first (to avoid corrupting Edge SQLite databases), then force-kill any
        # survivors after a short wait. Never touches the user's personal Edge windows.
        if os.name == "nt":
            try:
                norm_prof = os.path.normpath(self.profile_path).replace("'", "''")
                ps_cmd = (
                    f"$pids = Get-CimInstance Win32_Process -Filter \"Name='msedge.exe'\" | "
                    f"Where-Object {{ $_.CommandLine -like '*{norm_prof}*' }} | "
                    f"Select-Object -ExpandProperty ProcessId; "
                    f"if ($pids) {{ "
                    f"  foreach ($pidItem in $pids) {{ "
                    f"    $p = Get-Process -Id $pidItem -ErrorAction SilentlyContinue; "
                    f"    if ($p -and $p.MainWindowHandle -ne 0) {{ $null = $p.CloseMainWindow() }} "
                    f"  }}; "
                    f"  Start-Sleep -Milliseconds 1500; "
                    f"  foreach ($pidItem in $pids) {{ "
                    f"    Stop-Process -Id $pidItem -Force -ErrorAction SilentlyContinue "
                    f"  }} "
                    f"}}"
                )
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", ps_cmd],
                    capture_output=True,
                    timeout=10,
                    creationflags=0x08000000,
                )
            except Exception as e:
                self._log(f"[WARNING] Could not clean up stale Edge processes: {e}")

        options = Options()
        # Remove stale lock/port files that cause "DevToolsActivePort file doesn't exist"
        for stale in ("DevToolsActivePort", "SingletonLock", "SingletonCookie", "SingletonSocket"):
            p = os.path.join(self.profile_path, stale)
            if os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass

        options.add_argument(f"--user-data-dir={self.profile_path}")
        options.add_argument("--profile-directory=Default")
        options.add_argument("--remote-debugging-port=0")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-blink-features=AutomationControlled")
        options.add_argument("--no-default-browser-check")
        options.add_argument("--no-first-run")
        options.add_experimental_option("excludeSwitches", ["enable-automation"])

        if mobile:
            options.add_argument(f"--user-agent={self.MOBILE_USER_AGENT}")
            window_size = self.MOBILE_WINDOW_SIZE
        else:
            window_size = self.DESKTOP_WINDOW_SIZE
        options.add_argument(f"--window-size={window_size}")

        if disable_identity:
            # Kill the various Chromium/Edge paths that silently sign the user
            # in with the Windows-level Microsoft identity.
            options.add_argument(
                "--disable-features=msImplicitSignin,AadSsoUrlInterceptionEnabled,"
                "WebOtpBackendAuto,IdentityConsistency,msIdentityWebSignIn,"
                "msEdgeIdentitySyncInterception"
            )
            options.add_argument("--disable-sync")

        if headless:
            options.add_argument("--headless=new")
            # Disabled to allow the "browse 30 min" task to progress.
            # options.add_argument("--disable-gpu")
            options.add_argument("--window-position=-32000,-32000")

        _driver = webdriver.Edge(options=options)

        if mobile:
            # Turn the session into a genuine mobile one at the engine level.
            # Beyond the UA string, this makes `navigator.maxTouchPoints > 0`,
            # `window.matchMedia("(pointer: coarse)")` true, the viewport match
            # iPhone metrics, and touch events fire for real — so sites that
            # fingerprint using the DOM/CSS touch surface see a real mobile.
            try:
                _driver.execute_cdp_cmd(
                    "Emulation.setTouchEmulationEnabled",
                    {"enabled": True, "maxTouchPoints": 5},
                )
                _driver.execute_cdp_cmd(
                    "Emulation.setEmitTouchEventsForMouse",
                    {"enabled": True, "configuration": "mobile"},
                )
                _driver.execute_cdp_cmd(
                    "Emulation.setDeviceMetricsOverride",
                    {
                        "width": 412,
                        "height": 915,
                        "deviceScaleFactor": 3,
                        "mobile": True,
                    },
                )
                _driver.execute_cdp_cmd(
                    "Emulation.setUserAgentOverride",
                    {
                        "userAgent": self.MOBILE_USER_AGENT,
                        "platform": "iPhone",
                        "userAgentMetadata": {
                            "platform": "iOS",
                            "platformVersion": "17.2.1",
                            "architecture": "",
                            "model": "iPhone",
                            "mobile": True,
                        },
                    },
                )
            except Exception as e:
                # CDP is best-effort; fall back to the UA+window-size flags.
                self._log(f"[WARNING] Mobile CDP emulation setup failed: {e}")

        return _driver

    def cleanup_profile_cache(self):
        """
        Prune bloated cache folders inside this account's EdgeProfile after a
        session ends without touching login/session files (Cookies, Preferences,
        Login Data, Local Storage, Network).

        Returns:
            int: Approximate number of bytes freed.
        """
        if not self.profile_path or not os.path.isdir(self.profile_path):
            return 0

        freed_bytes = 0
        for rel_path in self._CACHE_REL_PATHS:
            target = os.path.join(self.profile_path, rel_path)
            if not os.path.isdir(target):
                continue
            try:
                dir_size = 0
                for root, _dirs, files in os.walk(target):
                    for fname in files:
                        fpath = os.path.join(root, fname)
                        try:
                            dir_size += os.path.getsize(fpath)
                        except OSError:
                            pass
                shutil.rmtree(target, ignore_errors=True)
                if not os.path.exists(target):
                    freed_bytes += dir_size
            except OSError:
                pass

        if freed_bytes >= 512 * 1024:
            freed_mb = freed_bytes / (1024 * 1024)
            self._log(f"Cleaned Edge profile cache ({freed_mb:.1f} MB freed).")
        return freed_bytes

    def close_running_edge(self):
        """
        Close running Edge processes to avoid conflicts with the Selenium profile.
        Kept as a no-op for backward compatibility; per-account profiles make this
        generally unnecessary.
        """
        return
