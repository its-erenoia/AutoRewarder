"""
Android Emulator discovery, per-account instance cloning, debloating, and
background Bing APK installation.

Primary full-automation target is LDPlayer (via ldconsole.exe + adb.exe),
while also discovering BlueStacks, MuMu Player, and NoxPlayer so the user can
pick among installed emulators.
"""

import atexit
import json
import os
import re
import subprocess
import time
import requests

from ..config import APP_DIR

BING_PACKAGE = "com.microsoft.bing"
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# Packages that must NEVER be disabled when stripping a cloned instance down to
# Bing-only (Google services needed by Bing/WebView, keyboards, launchers).
_KEEP_THIRD_PARTY_PREFIXES = (
    "com.microsoft.bing",
    "com.google.android.gms",
    "com.google.android.gsf",
    "com.android.vending",
    "com.google.android.webview",
    "com.android.webview",
)


def _run_quiet(cmd, timeout=30):
    """Run a command without flashing a console window on Windows."""
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=_CREATE_NO_WINDOW,
    )


def _reg_query_path(root_hive, subkey, value_names):
    """Query Windows registry for an install directory."""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None

    for val_name in value_names:
        try:
            with winreg.OpenKey(root_hive, subkey, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, val_name)
                if val and isinstance(val, str):
                    return val.strip().strip('"')
        except OSError:
            continue
    return None


class EmulatorManager:
    """Discovers installed Android emulators and manages per-account VMs."""

    def __init__(self, logger=None):
        self._logger = logger
        # Track only instances actually started by this app so atexit can
        # cleanly shut them down without touching user-opened instances.
        self._launched_instances = {}
        atexit.register(self._cleanup_launched_instances)

    def _cleanup_launched_instances(self):
        for emu, idx in list(self._launched_instances.values()):
            try:
                _run_quiet([emu["console_path"], "quit", "--index", str(idx)], timeout=10)
            except Exception:
                pass
        self._launched_instances.clear()

    def _log(self, msg):
        if self._logger:
            self._logger(msg)

    # ------------------------------------------------------------------
    # Emulator Discovery
    # ------------------------------------------------------------------

    def discover_emulators(self):
        """Return a list of installed emulators detected on this machine."""
        found = []
        seen_paths = set()

        def _add(emu_id, name, console_path, adb_path, emu_type):
            norm = os.path.normcase(os.path.abspath(console_path))
            if norm in seen_paths or not os.path.isfile(console_path):
                return
            seen_paths.add(norm)
            found.append(
                {
                    "id": emu_id,
                    "name": name,
                    "type": emu_type,
                    "console_path": console_path,
                    "adb_path": adb_path if (adb_path and os.path.isfile(adb_path)) else "",
                    "install_dir": os.path.dirname(console_path),
                    "supports_full_cli": emu_type == "ldplayer",
                }
            )

        # 1. LDPlayer (9 / 5 / 4)
        ld_dirs = [
            r"C:\LDPlayer\LDPlayer9",
            r"D:\LDPlayer\LDPlayer9",
            r"J:\LDPlayer\LDPlayer9",
            r"C:\LDPlayer\LDPlayer4.0",
            r"C:\XuanZhi\LDPlayer9",
        ]
        if os.name == "nt":
            import winreg

            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for sub in (
                    r"Software\leidian\ldplayer9",
                    r"Software\XuanZhi\LDPlayer9",
                    r"Software\WOW6432Node\XuanZhi\LDPlayer9",
                    r"Software\leidian\ldplayer",
                ):
                    p = _reg_query_path(hive, sub, ("InstallDir", "Path"))
                    if p:
                        ld_dirs.append(p)

        for d in ld_dirs:
            console = os.path.join(d, "ldconsole.exe")
            adb = os.path.join(d, "adb.exe")
            if os.path.isfile(console):
                label = "LDPlayer 9" if "9" in d else "LDPlayer"
                _add(f"ldplayer:{os.path.basename(d).lower()}", label, console, adb, "ldplayer")

        # 2. BlueStacks 5 / 10
        bs_dirs = [
            r"C:\Program Files\BlueStacks_nxt",
            r"C:\Program Files (x86)\BlueStacks_nxt",
        ]
        if os.name == "nt":
            import winreg

            p = _reg_query_path(
                winreg.HKEY_LOCAL_MACHINE,
                r"SOFTWARE\BlueStacks_nxt",
                ("InstallDir",),
            )
            if p:
                bs_dirs.append(p)
        for d in bs_dirs:
            hd = os.path.join(d, "HD-Player.exe")
            adb = os.path.join(d, "HD-Adb.exe")
            if os.path.isfile(hd):
                _add("bluestacks_nxt", "BlueStacks 5", hd, adb, "bluestacks")

        # 3. MuMu Player 12
        for d in (
            r"C:\Program Files\Netease\MuMuPlayerGlobal-12.0\shell",
            r"C:\Program Files\Netease\MuMu Player 12\shell",
        ):
            mumu = os.path.join(d, "MuMuManager.exe")
            adb = os.path.join(d, "adb.exe")
            if os.path.isfile(mumu):
                _add("mumu12", "MuMu Player 12", mumu, adb, "mumu")

        # 4. NoxPlayer
        for d in (
            r"C:\Program Files (x86)\Nox\bin",
            r"C:\Program Files\Nox\bin",
        ):
            nox = os.path.join(d, "NoxConsole.exe")
            adb = os.path.join(d, "nox_adb.exe")
            if os.path.isfile(nox):
                _add("nox", "NoxPlayer", nox, adb, "nox")

        return found

    def resolve_emulator(self, preferred_id=""):
        """Pick the preferred emulator, or the first LDPlayer / detected one."""
        emus = self.discover_emulators()
        if not emus:
            return None
        if preferred_id:
            for e in emus:
                if e["id"] == preferred_id:
                    return e
        for e in emus:
            if e["type"] == "ldplayer":
                return e
        return emus[0]

    # ------------------------------------------------------------------
    # LDPlayer Instance Management
    # ------------------------------------------------------------------

    def list_instances(self, emu):
        """List instances via `ldconsole.exe list2`."""
        if not emu or emu["type"] != "ldplayer":
            return []
        res = _run_quiet([emu["console_path"], "list2"], timeout=15)
        instances = []
        for line in (res.stdout or "").splitlines():
            parts = line.strip().split(",")
            if len(parts) < 7 or not parts[0].isdigit():
                continue
            idx = int(parts[0])
            instances.append(
                {
                    "index": idx,
                    "name": parts[1],
                    "top_hwnd": int(parts[2]) if parts[2].lstrip("-").isdigit() else 0,
                    "bind_hwnd": int(parts[3]) if parts[3].lstrip("-").isdigit() else 0,
                    "running": parts[4] == "1",
                    "pid": int(parts[5]) if parts[5].lstrip("-").isdigit() else -1,
                    "adb_port": 5555 + idx * 2,
                }
            )
        return instances

    def _config_path(self, emu, index):
        return os.path.join(emu["install_dir"], "vms", "config", f"leidian{index}.config")

    def ensure_adb_enabled(self, emu, index):
        """Ensure basicSettings.adbDebug = 1 in leidian<index>.config."""
        cfg_path = self._config_path(emu, index)
        if not os.path.isfile(cfg_path):
            return False
        try:
            with open(cfg_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data.get("basicSettings.adbDebug") == 1:
                return True
            data["basicSettings.adbDebug"] = 1
            tmp = cfg_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=4)
            os.replace(tmp, cfg_path)
            self._log(f"Enabled ADB debug for instance #{index}.")
            return True
        except Exception as e:
            self._log(f"[WARNING] Could not update adbDebug for instance #{index}: {e}")
            return False

    def adb_serial(self, emu, index):
        """Discover and return a verified active ADB serial for `index`, or None."""
        port = 5555 + index * 2
        tcp_serial = f"127.0.0.1:{port}"
        emu_serial = f"emulator-{5554 + index * 2}"
        adb = emu.get("adb_path")
        if adb and os.path.isfile(adb):
            res = _run_quiet([adb, "devices"], timeout=10)
            out = res.stdout or ""
            if f"{tcp_serial}\tdevice" in out:
                return tcp_serial
            if f"{emu_serial}\tdevice" in out:
                return emu_serial
            # Not listed yet: attempt TCP connect and re-verify against live `adb devices`.
            _run_quiet([adb, "connect", tcp_serial], timeout=10)
            res = _run_quiet([adb, "devices"], timeout=10)
            out = res.stdout or ""
            if f"{tcp_serial}\tdevice" in out:
                return tcp_serial
            if f"{emu_serial}\tdevice" in out:
                return emu_serial
        return None

    def run_adb(self, emu, index, args, timeout=30):
        """Run an ADB command targeting `index`, falling back to `ldconsole adb` if port differs."""
        adb = emu.get("adb_path")
        if adb and os.path.isfile(adb):
            serial = self.adb_serial(emu, index)
            if serial:
                res = _run_quiet([adb, "-s", serial, *args], timeout=timeout)
                err = (res.stderr or "").lower()
                if res.returncode == 0 or ("not found" not in err and "offline" not in err):
                    return res
        # Fallback: let ldconsole route to the exact instance regardless of ADB port.
        return _run_quiet(
            [emu["console_path"], "adb", "--index", str(index), "--command", " ".join(args)],
            timeout=timeout,
        )

    def launch_instance(self, emu, index, headless=False, wait_boot=True, timeout=120):
        """Start an emulator instance, wait for Android boot, and optionally hide its window."""
        instances = self.list_instances(emu)
        target = next((i for i in instances if i["index"] == index), None)
        if not target:
            raise RuntimeError(f"Emulator instance #{index} not found.")

        if not target["running"]:
            self.ensure_adb_enabled(emu, index)
            self._log(f"Starting emulator instance '{target['name']}' (#{index})...")
            _run_quiet([emu["console_path"], "launch", "--index", str(index)], timeout=20)
            self._launched_instances[(emu["console_path"], index)] = (emu, index)

        if headless:
            self._hide_instance_window(emu, index)

        if not wait_boot:
            return True

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if headless:
                self._hide_instance_window(emu, index)
            try:
                res = self.run_adb(
                    emu, index, ["shell", "getprop", "sys.boot_completed"], timeout=8
                )
                if (res.stdout or "").strip() == "1":
                    time.sleep(2)
                    if headless:
                        self._hide_instance_window(emu, index)
                    return True
            except Exception:
                pass
            time.sleep(2.5)

        raise TimeoutError(f"Instance #{index} did not finish booting within {timeout}s.")

    def quit_instance(self, emu, index):
        """Shut down an emulator instance cleanly."""
        self._log(f"Stopping emulator instance #{index}...")
        _run_quiet([emu["console_path"], "quit", "--index", str(index)], timeout=20)
        self._launched_instances.pop((emu["console_path"], index), None)

    def _hide_instance_window(self, emu, index):
        """Hide/minimize the emulator window when running in background mode."""
        if os.name != "nt":
            return
        try:
            import ctypes

            instances = self.list_instances(emu)
            target = next((i for i in instances if i["index"] == index), None)
            if target and target["top_hwnd"]:
                # SW_MINIMIZE = 6, SW_HIDE = 0 (use SW_HIDE for true background)
                ctypes.windll.user32.ShowWindow(target["top_hwnd"], 0)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Bing Detection, Instance Cloning, Debloating & APK Install
    # ------------------------------------------------------------------

    def is_bing_installed(self, emu, index):
        """Return True if com.microsoft.bing is installed on the running instance."""
        res = self.run_adb(emu, index, ["shell", "pm", "list", "packages", BING_PACKAGE], timeout=15)
        return f"package:{BING_PACKAGE}" in (res.stdout or "")

    def clone_or_create_instance(self, emu, target_name, source_index=None):
        """Clone from `source_index` (if given) or create a fresh instance, and randomize IDs."""
        existing = self.list_instances(emu)
        for inst in existing:
            if inst["name"].strip().lower() == target_name.strip().lower():
                return inst["index"]

        if source_index is not None:
            self._log(f"Cloning instance #{source_index} -> '{target_name}'...")
            _run_quiet(
                [
                    emu["console_path"],
                    "copy",
                    "--name",
                    target_name,
                    "--from",
                    str(source_index),
                ],
                timeout=120,
            )
        else:
            self._log(f"Creating new instance '{target_name}'...")
            _run_quiet([emu["console_path"], "add", "--name", target_name], timeout=60)

        after = self.list_instances(emu)
        created = next(
            (i for i in after if i["name"].strip().lower() == target_name.strip().lower()),
            None,
        )
        if not created:
            raise RuntimeError(f"Failed to create/clone instance '{target_name}'.")

        new_idx = created["index"]
        # Apply lightweight smooth settings + randomize hardware identifiers.
        self.apply_lightweight_settings(emu, new_idx, randomize_ids=True)
        self.ensure_adb_enabled(emu, new_idx)
        return new_idx

    def apply_lightweight_settings(self, emu, index, randomize_ids=False):
        """
        Configure minimal smooth settings for running Bing mobile app:
        540x960 portrait (240 dpi), 2 CPU cores, 2048 MB RAM, non-rooted, 30 FPS.
        """
        cmd = [
            emu["console_path"],
            "modify",
            "--index",
            str(index),
            "--resolution",
            "540,960,240",
            "--cpu",
            "2",
            "--memory",
            "2048",
            "--autorotate",
            "0",
            "--root",
            "0",
        ]
        if randomize_ids:
            cmd.extend(
                [
                    "--imei",
                    "auto",
                    "--imsi",
                    "auto",
                    "--simserial",
                    "auto",
                    "--androidid",
                    "auto",
                    "--mac",
                    "auto",
                ]
            )
        _run_quiet(cmd, timeout=20)
        self._log(
            f"Applied lightweight per-instance settings (540x960, 2 CPU, 2GB RAM, root=0) to instance #{index}."
        )

    def prepare_bing_only_instance(self, emu, index, clear_bing_data=True):
        """
        Strip non-essential third-party apps from a cloned instance so only Bing
        (and required system/Play services) remain active, and optionally clear
        Bing's session data so the new profile starts signed out.
        """
        if clear_bing_data and self.is_bing_installed(emu, index):
            self._log(f"Clearing Bing session data on cloned instance #{index}...")
            self.run_adb(emu, index, ["shell", "pm", "clear", BING_PACKAGE], timeout=20)

        res = self.run_adb(emu, index, ["shell", "pm", "list", "packages", "-3"], timeout=20)
        removed = 0
        for line in (res.stdout or "").splitlines():
            pkg = line.replace("package:", "").strip()
            if not pkg:
                continue
            if any(pkg.startswith(prefix) for prefix in _KEEP_THIRD_PARTY_PREFIXES):
                continue
            # Disable for user 0 (reversible and faster/safer than full uninstall)
            self.run_adb(
                emu,
                index,
                ["shell", "pm", "disable-user", "--user", "0", pkg],
                timeout=15,
            )
            removed += 1

        if removed:
            self._log(f"Instance #{index}: disabled {removed} non-Bing app(s) (Bing-only mode).")

    def pull_bing_apk_from_instance(self, emu, source_index, dest_apk_path):
        """Pull installed Bing APK(s) from an instance that already has Bing."""
        res = self.run_adb(emu, source_index, ["shell", "pm", "path", BING_PACKAGE], timeout=15)
        paths = [
            line.replace("package:", "").strip()
            for line in (res.stdout or "").splitlines()
            if line.strip().startswith("package:")
        ]
        if not paths:
            return []
        os.makedirs(os.path.dirname(dest_apk_path), exist_ok=True)
        pulled = []
        if len(paths) == 1:
            self.run_adb(emu, source_index, ["pull", paths[0], dest_apk_path], timeout=120)
            if os.path.isfile(dest_apk_path):
                pulled.append(dest_apk_path)
        else:
            split_dir = os.path.splitext(dest_apk_path)[0] + "_splits"
            os.makedirs(split_dir, exist_ok=True)
            for idx, remote in enumerate(paths):
                local = os.path.join(split_dir, f"split_{idx}.apk")
                self.run_adb(emu, source_index, ["pull", remote, local], timeout=120)
                if os.path.isfile(local):
                    pulled.append(local)
        return pulled

    def download_bing_apk(self, url, dest_path):
        """Download Bing APK in the background using requests."""
        if not url:
            raise ValueError("No Bing APK download URL configured.")
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        tmp = dest_path + ".part"
        self._log(f"Downloading Bing APK in background from {url}...")
        with requests.get(url, stream=True, timeout=120, headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        f.write(chunk)
        os.replace(tmp, dest_path)
        self._log(f"Downloaded Bing APK ({os.path.getsize(dest_path) // (1024*1024)} MB).")
        return dest_path

    def install_bing_apk(self, emu, index, apk_path_or_list):
        """Install Bing APK (single or split APKs) silently via ADB."""
        if isinstance(apk_path_or_list, (list, tuple)):
            files = [p for p in apk_path_or_list if os.path.isfile(p)]
            if not files:
                raise FileNotFoundError("No valid Bing APK files to install.")
            if len(files) == 1:
                apk_path_or_list = files[0]
            else:
                self._log(f"Installing Bing split APKs on instance #{index} via ADB...")
                res = self.run_adb(emu, index, ["install-multiple", "-r", "-d", *files], timeout=180)
                if res.returncode != 0:
                    raise RuntimeError(f"ADB install-multiple failed: {res.stderr or res.stdout}")
                return True

        if not apk_path_or_list or not os.path.isfile(apk_path_or_list):
            raise FileNotFoundError(f"Bing APK not found: {apk_path_or_list}")

        self._log(f"Installing Bing APK on instance #{index} in background...")
        res = self.run_adb(emu, index, ["install", "-r", "-d", apk_path_or_list], timeout=180)
        if res.returncode != 0:
            raise RuntimeError(f"ADB install failed: {res.stderr or res.stdout}")
        self._log(f"Bing APK installed successfully on instance #{index}.")
        return True

    def ensure_bing_ready(
        self,
        emu,
        target_index,
        apk_path="",
        apk_url="",
        headless=False,
    ):
        """
        Ensure Bing is installed on `target_index`.
        1. Checks if Bing is already installed.
        2. Else checks other instances for Bing and pulls/installs it.
        3. Else installs from `apk_path` or downloads from `apk_url` in background.
        """
        self.launch_instance(emu, target_index, headless=headless, wait_boot=True)
        if self.is_bing_installed(emu, target_index):
            return True

        cache_apk = os.path.join(APP_DIR, "cache", "bing.apk")
        if apk_path and os.path.isfile(apk_path):
            return self.install_bing_apk(emu, target_index, apk_path)
        if os.path.isfile(cache_apk):
            return self.install_bing_apk(emu, target_index, cache_apk)

        # Never boot stopped unrelated instances (e.g. game VMs). Only check
        # already-running instances for an existing Bing APK to pull.
        for inst in self.list_instances(emu):
            if inst["index"] == target_index or not inst["running"]:
                continue
            try:
                if self.is_bing_installed(emu, inst["index"]):
                    pulled = self.pull_bing_apk_from_instance(emu, inst["index"], cache_apk)
                    if pulled:
                        return self.install_bing_apk(emu, target_index, pulled)
            except Exception:
                continue

        if apk_url:
            downloaded = self.download_bing_apk(apk_url, cache_apk)
            return self.install_bing_apk(emu, target_index, downloaded)

        # Automatic background install via LDPlayer's built-in package installer
        if emu.get("type") == "ldplayer":
            self._log(
                f"Installing {BING_PACKAGE} in background via LDPlayer store..."
            )
            _run_quiet(
                [
                    emu["console_path"],
                    "installapp",
                    "--index",
                    str(target_index),
                    "--packagename",
                    BING_PACKAGE,
                ],
                timeout=30,
            )
            deadline = time.monotonic() + 120
            while time.monotonic() < deadline:
                if self.is_bing_installed(emu, target_index):
                    self._log(f"{BING_PACKAGE} installed successfully on instance #{target_index}.")
                    return True
                time.sleep(4)

        raise RuntimeError(
            "Could not auto-install Bing app. Please provide bing.apk path/URL or install Bing once on any instance."
        )
