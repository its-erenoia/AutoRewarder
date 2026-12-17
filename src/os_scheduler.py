"""OS-level scheduled task and autostart helpers (Windows Task Scheduler & Linux systemd)."""

import os
import re
import sys
import platform
import subprocess
import tempfile

from .config import BASE_DIR
from .accounts import AccountMetaManager

# Default wall-clock fire time (24h "HH:MM") if an account schedule does
# not yet have a `run_time` value. Each account stores its own time in
# meta.json; this constant is only the fallback default for fresh accounts.
AUTOSTART_TIME = "09:00"

# Naming prefix for the OS-level scheduled task / systemd unit. Each
# account gets its own task: AutoRewarder.<account_id> on Windows,
# autorewarder-<account_id>.{service,timer} on Linux. The unsuffixed
# names (without account_id) are reserved as legacy markers from the
# previous single-task design and only cleaned up, never created.
_AUTOSTART_TASK_NAME = "AutoRewarder"
_SYSTEMD_UNIT_NAME = "autorewarder"

# HH:MM validator — accepts 00:00..23:59.
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _normalize_run_time(value):
    """Return a valid HH:MM string, falling back to AUTOSTART_TIME."""
    if isinstance(value, str) and _TIME_RE.match(value.strip()):
        return value.strip()
    return AUTOSTART_TIME


class OSSchedulerMixin:
    """Mixin providing Windows Task Scheduler and Linux systemd autostart methods."""

    def _autostart_command(self, account_id):
        """
        Command string registered for an account's daily scheduled run.
        """
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}" --headless --account {account_id}'

        python_exe = sys.executable
        if platform.system() == "Windows":
            candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if os.path.exists(candidate):
                python_exe = candidate
        entry = os.path.join(BASE_DIR, "AutoRewarder.py")
        return f'"{python_exe}" "{entry}" --headless --account {account_id}'

    def _windows_task_name(self, account_id):
        """schtasks task name for a specific account."""
        return f"{_AUTOSTART_TASK_NAME}.{account_id}"

    def _systemd_unit_base(self, account_id):
        """Base name for the systemd service + timer of a specific account."""
        return f"{_SYSTEMD_UNIT_NAME}-{account_id}"

    def _systemd_user_dir(self):
        return os.path.join(os.path.expanduser("~"), ".config", "systemd", "user")

    def _legacy_linux_autostart_path(self):
        """Old .desktop autostart path — kept only for migration cleanup."""
        return os.path.join(
            os.path.expanduser("~"), ".config", "autostart", "AutoRewarder.desktop"
        )

    def _cleanup_legacy_autostart(self):
        """
        Remove pre-per-account autostart entries (HKCU Run, .desktop, and
        single-task v3.3 scheduler). Idempotent.
        """
        system = platform.system()
        if system == "Windows":
            try:
                import winreg

                run_key = r"Software\Microsoft\Windows\CurrentVersion\Run"
                with winreg.OpenKey(
                    winreg.HKEY_CURRENT_USER, run_key, 0, winreg.KEY_SET_VALUE
                ) as key:
                    try:
                        winreg.DeleteValue(key, _AUTOSTART_TASK_NAME)
                        self.log("Removed legacy HKCU Run autostart entry")
                    except FileNotFoundError:
                        pass
            except Exception:
                pass
            try:
                q = subprocess.run(
                    ["schtasks", "/Query", "/TN", _AUTOSTART_TASK_NAME],
                    capture_output=True,
                    text=True,
                    creationflags=0x08000000,
                )
                if q.returncode == 0:
                    d = subprocess.run(
                        [
                            "schtasks",
                            "/Delete",
                            "/TN",
                            _AUTOSTART_TASK_NAME,
                            "/F",
                        ],
                        capture_output=True,
                        text=True,
                        creationflags=0x08000000,
                    )
                    if d.returncode == 0:
                        self.log("Removed legacy single-task scheduler")
                    else:
                        msg = (d.stderr or d.stdout or "").strip()
                        self.log(
                            f"[WARNING] Could not delete legacy task "
                            f"'{_AUTOSTART_TASK_NAME}': {msg}"
                        )
            except FileNotFoundError:
                pass
            except Exception as e:
                self.log(f"[WARNING] Legacy schtasks cleanup error: {e}")
        elif system == "Linux":
            old_desktop = self._legacy_linux_autostart_path()
            if os.path.exists(old_desktop):
                try:
                    os.remove(old_desktop)
                    self.log("Removed legacy .desktop autostart entry")
                except OSError as e:
                    self.log(f"[WARNING] Could not remove .desktop: {e}")
            base = self._systemd_user_dir()
            old_service = os.path.join(base, f"{_SYSTEMD_UNIT_NAME}.service")
            old_timer = os.path.join(base, f"{_SYSTEMD_UNIT_NAME}.timer")
            if os.path.exists(old_timer) or os.path.exists(old_service):
                try:
                    subprocess.run(
                        [
                            "systemctl",
                            "--user",
                            "disable",
                            "--now",
                            f"{_SYSTEMD_UNIT_NAME}.timer",
                        ],
                        capture_output=True,
                    )
                except Exception:
                    pass
                removed = False
                for path in (old_service, old_timer):
                    if os.path.exists(path):
                        try:
                            os.remove(path)
                            removed = True
                        except OSError as e:
                            self.log(f"[WARNING] Could not remove {path}: {e}")
                if removed:
                    self.log("Removed legacy single-task systemd timer")
                try:
                    subprocess.run(
                        ["systemctl", "--user", "daemon-reload"],
                        capture_output=True,
                    )
                except Exception:
                    pass

    def _autostart_exec_and_args(self, account_id):
        """Split the autostart command into (executable, arguments) for Task Scheduler XML."""
        if getattr(sys, "frozen", False):
            return sys.executable, f"--headless --account {account_id}"

        python_exe = sys.executable
        candidate = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
        if os.path.exists(candidate):
            python_exe = candidate
        entry = os.path.join(BASE_DIR, "AutoRewarder.py")
        return python_exe, f'"{entry}" --headless --account {account_id}'

    def _build_windows_task_xml(self, account_id, run_time, label):
        """Build a Task Scheduler 1.2 XML for a daily run."""
        executable, arguments = self._autostart_exec_and_args(account_id)

        def esc(s):
            return (
                s.replace("&", "&amp;")
                .replace("<", "&lt;")
                .replace(">", "&gt;")
                .replace('"', "&quot;")
                .replace("'", "&apos;")
            )

        description = f"AutoRewarder daily run ({label})"
        start_boundary = f"2025-01-01T{run_time}:00"

        return (
            '<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
            "  <RegistrationInfo>\n"
            f"    <Description>{esc(description)}</Description>\n"
            "  </RegistrationInfo>\n"
            "  <Triggers>\n"
            "    <CalendarTrigger>\n"
            f"      <StartBoundary>{start_boundary}</StartBoundary>\n"
            "      <Enabled>true</Enabled>\n"
            "      <ScheduleByDay>\n"
            "        <DaysInterval>1</DaysInterval>\n"
            "      </ScheduleByDay>\n"
            "    </CalendarTrigger>\n"
            "  </Triggers>\n"
            "  <Principals>\n"
            '    <Principal id="Author">\n'
            "      <LogonType>InteractiveToken</LogonType>\n"
            "      <RunLevel>LeastPrivilege</RunLevel>\n"
            "    </Principal>\n"
            "  </Principals>\n"
            "  <Settings>\n"
            "    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>\n"
            "    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>\n"
            "    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>\n"
            "    <AllowHardTerminate>true</AllowHardTerminate>\n"
            "    <StartWhenAvailable>true</StartWhenAvailable>\n"
            "    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>\n"
            "    <AllowStartOnDemand>true</AllowStartOnDemand>\n"
            "    <Enabled>true</Enabled>\n"
            "    <Hidden>false</Hidden>\n"
            "    <RunOnlyIfIdle>false</RunOnlyIfIdle>\n"
            "    <WakeToRun>false</WakeToRun>\n"
            "    <ExecutionTimeLimit>PT72H</ExecutionTimeLimit>\n"
            "    <Priority>7</Priority>\n"
            "  </Settings>\n"
            '  <Actions Context="Author">\n'
            "    <Exec>\n"
            f"      <Command>{esc(executable)}</Command>\n"
            f"      <Arguments>{esc(arguments)}</Arguments>\n"
            "    </Exec>\n"
            "  </Actions>\n"
            "</Task>\n"
        )

    def _register_windows_task(self, account_id, run_time, label=None):
        """Register a daily scheduled task via XML import."""
        xml_body = self._build_windows_task_xml(
            account_id, run_time, label or account_id
        )

        fd, xml_path = tempfile.mkstemp(suffix=".xml", prefix="autorewarder-task-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(xml_body.encode("utf-16"))

            result = subprocess.run(
                [
                    "schtasks",
                    "/Create",
                    "/TN",
                    self._windows_task_name(account_id),
                    "/XML",
                    xml_path,
                    "/F",
                ],
                capture_output=True,
                text=True,
                creationflags=0x08000000,
            )
            if result.returncode != 0:
                self.log(
                    f"[ERROR] schtasks create failed for {label or account_id}: "
                    f"{(result.stderr or result.stdout).strip()}"
                )
                return False
            self.log(
                f"Scheduled task registered: '{label or account_id}' at {run_time}"
            )
            return True
        except FileNotFoundError:
            self.log("[ERROR] schtasks not found — Task Scheduler unavailable.")
            return False
        except Exception as e:
            self.log(f"[ERROR] Failed to register Windows task: {e}")
            return False
        finally:
            try:
                os.remove(xml_path)
            except OSError:
                pass

    def _remove_windows_task(self, account_id):
        """schtasks /Delete an account's daily task (idempotent)."""
        try:
            subprocess.run(
                [
                    "schtasks",
                    "/Delete",
                    "/TN",
                    self._windows_task_name(account_id),
                    "/F",
                ],
                capture_output=True,
                creationflags=0x08000000,
            )
            return True
        except Exception:
            return False

    def _register_systemd_unit(self, account_id, run_time, label=None):
        """Write + enable a per-account systemd .service + .timer."""
        try:
            base = self._systemd_user_dir()
            unit_base = self._systemd_unit_base(account_id)
            service_path = os.path.join(base, f"{unit_base}.service")
            timer_path = os.path.join(base, f"{unit_base}.timer")
            timer_unit = f"{unit_base}.timer"

            os.makedirs(base, exist_ok=True)
            cmd = self._autostart_command(account_id)
            desc_label = label or account_id
            service_file = (
                "[Unit]\n"
                f"Description=AutoRewarder daily run ({desc_label})\n\n"
                "[Service]\n"
                "Type=oneshot\n"
                f"ExecStart={cmd}\n"
            )
            timer_file = (
                "[Unit]\n"
                f"Description=Run AutoRewarder daily ({desc_label})\n\n"
                "[Timer]\n"
                f"OnCalendar=*-*-* {run_time}:00\n"
                "Persistent=true\n"
                f"Unit={unit_base}.service\n\n"
                "[Install]\n"
                "WantedBy=timers.target\n"
            )
            with open(service_path, "w", encoding="utf-8") as fh:
                fh.write(service_file)
            with open(timer_path, "w", encoding="utf-8") as fh:
                fh.write(timer_file)

            subprocess.run(
                ["systemctl", "--user", "daemon-reload"], capture_output=True
            )
            result = subprocess.run(
                ["systemctl", "--user", "enable", "--now", timer_unit],
                capture_output=True,
                text=True,
            )
            if result.returncode != 0:
                self.log(
                    f"[ERROR] systemctl enable failed for {desc_label}: "
                    f"{(result.stderr or result.stdout).strip()}"
                )
                return False
            self.log(f"Scheduled timer registered: '{desc_label}' at {run_time}")
            return True
        except FileNotFoundError:
            self.log("[ERROR] systemctl not found — systemd unavailable.")
            return False
        except Exception as e:
            self.log(f"[ERROR] Failed to register systemd timer: {e}")
            return False

    def _remove_systemd_unit(self, account_id):
        """Disable + delete an account's systemd service + timer."""
        try:
            base = self._systemd_user_dir()
            unit_base = self._systemd_unit_base(account_id)
            service_path = os.path.join(base, f"{unit_base}.service")
            timer_path = os.path.join(base, f"{unit_base}.timer")
            timer_unit = f"{unit_base}.timer"

            subprocess.run(
                ["systemctl", "--user", "disable", "--now", timer_unit],
                capture_output=True,
            )
            for path in (service_path, timer_path):
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
            subprocess.run(
                ["systemctl", "--user", "daemon-reload"], capture_output=True
            )
            return True
        except Exception:
            return False

    def _remove_account_autostart(self, account_id):
        """Remove an account's OS-level scheduled task (platform-aware)."""
        system = platform.system()
        if system == "Windows":
            return self._remove_windows_task(account_id)
        if system == "Linux":
            return self._remove_systemd_unit(account_id)
        return False

    def _sync_account_autostart(self, account_id):
        """Bring one account's OS-level scheduled task in sync with its meta.json schedule."""
        if not self.is_autostart_enabled():
            self._remove_account_autostart(account_id)
            return False

        if not self.account_manager.exists(account_id):
            self._remove_account_autostart(account_id)
            return False

        meta = AccountMetaManager(account_id)
        sched = meta.get_schedule()
        if not sched.get("enabled"):
            self._remove_account_autostart(account_id)
            return True

        run_time = _normalize_run_time(sched.get("run_time"))
        acc = self.account_manager.get(account_id)
        label = acc["label"] if acc else account_id

        system = platform.system()
        if system == "Windows":
            return self._register_windows_task(account_id, run_time, label)
        if system == "Linux":
            return self._register_systemd_unit(account_id, run_time, label)
        self.log("Autostart is only supported on Windows and Linux.")
        return False

    def _sync_all_autostart(self):
        """Iterate every account and re-sync its scheduled task."""
        for acc in self.account_manager.list():
            try:
                self._sync_account_autostart(acc["id"])
            except Exception as e:
                self.log(f"[WARNING] Sync failed for {acc.get('label')}: {e}")

    def _set_autostart_registry(self, enable):
        """Global autostart master toggle."""
        system_name = platform.system()
        if system_name not in ("Windows", "Linux"):
            self.log("Autostart is only supported on Windows and Linux.")
            return False

        try:
            settings = self.global_settings.settings_for_update()
        except OSError as e:
            self.log(f"[ERROR] Could not save the autostart setting: {e}")
            return False
        settings["autoStartUp"] = bool(enable)
        self.global_settings.save_settings(settings)

        self._cleanup_legacy_autostart()

        if not enable:
            for acc in self.account_manager.list():
                self._remove_account_autostart(acc["id"])
            self.log("Autostart disabled (all per-account tasks removed)")
            return True

        self._sync_all_autostart()
        self.log("Autostart enabled (per-account scheduled tasks registered)")
        return True

    def is_autostart_enabled(self):
        """Return True if the global 'Start with Windows/Linux' toggle is on."""
        try:
            return bool(self.global_settings.get_settings().get("autoStartUp", False))
        except Exception:
            return False

    def get_launch_on_startup(self):
        """Return OS support flag + current autostart state for the Settings UI."""
        system_name = platform.system()
        return {
            "supported": system_name in ("Windows", "Linux"),
            "enabled": self.is_autostart_enabled(),
        }

    def set_launch_on_startup(self, enabled):
        """Register or unregister the OS autostart entry. Called from JS."""
        ok = self._set_autostart_registry(bool(enabled))
        if ok:
            try:
                settings = self.global_settings.settings_for_update()
                settings["autoStartUp"] = bool(enabled)
                self.global_settings.save_settings(settings)
            except OSError as e:
                self._safe_log(f"[WARNING] Could not mirror autostart state: {e}")
        return ok
