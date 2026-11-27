"""Exercise the same completion program used by curl and by the next desktop login."""
import contextlib
import builtins
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch


INSTALLER = Path(__file__).resolve().parents[1] / "site/install.sh"
A, B = "a" * 64, "b" * 64
KMS = "/usr/libexec/polaris/polaris-kms"
OVERRIDE = f"[Service]\nExecStart=\nExecStart={KMS}\n"


class DesktopSetup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.program = self.home / "finish.py"
        self.job = self.home / ".config/autostart/com.papiux.PolarisInstaller.desktop"
        self.helper = self.home / ".local/state/polaris-installer/finish-host.py"
        self.unit = self.home / "pkg" / "polaris.service"
        self.unit.parent.mkdir()
        self.unit.touch()
        self.boot_id = self.home / "boot-id"
        self.boot_id.write_text("boot-1\n")
        self.drop = self.home / ".config/systemd/user/polaris.service.d/20-polaris-kms.conf"
        self.park = self.drop.with_suffix(".conf.disabled-until-relogin")
        self.want = self.home / ".config/systemd/user/default.target.wants/polaris.service"
        self.modules = self.home / "modules"
        self.modules.mkdir()
        self.nvidia = self.home / "nvidia-version"
        program = INSTALLER.read_text().split("<<'POLARIS_FINISH'\n", 1)[1].split("\nPOLARIS_FINISH\n", 1)[0]
        # The test process owns the simulated listener and supplies its real /proc identity.
        program = program.replace('POLARIS = "/usr/bin/polaris"', f"POLARIS = {sys.executable!r}")
        program = program.replace('Path("/usr/lib/systemd/user")', f"Path({str(self.unit.parent)!r})")
        program = program.replace('Path(f"/usr/lib/modules/{release}")', f"Path({str(self.modules)!r})")
        program = program.replace('Path("/sys/module/nvidia/version")', f"Path({str(self.nvidia)!r})")
        self.program.write_text(program.replace('Path("/proc/sys/kernel/random/boot_id")', f"Path({str(self.boot_id)!r})"))
        self.calls = []
        self.serving = False
        self.available = True
        self.wrong_reply = False
        self.hidden_listener_group = None
        self.unit_group = "/user.slice/user-1000.slice/user@1000.service/app.slice/polaris.service"
        self.unit_executable = "/usr/libexec/polaris/polaris-kms"
        self.admin_needed = False
        self.denied = False
        self.manager = True
        self.booted, self.staged = A, None
        self.opened = []
        self.env = {"HOME": temp.name, "WAYLAND_DISPLAY": "wayland-0"}
        self.group_live = True
        self.linger = False
        self.fixed_userdb = True
        self.apply_native = True
        self.unit_command = sys.executable
        self.running = None
        self.invocation = "1" * 32
        self.prompt = ""
        self.service_start_error = None

    def command(self, args, **_):
        args = list(args)
        self.calls.append(args)
        result, output = 0, ""
        if args[:2] == ["rpm-ostree", "status"]:
            rows = [{"booted": True, "checksum": self.booted}]
            if self.staged:
                rows.append({"staged": True, "checksum": self.staged})
            output = json.dumps({"deployments": rows})
        elif args[0] in ("rpm", "pacman"):
            result = int(not self.available)
        elif args == [sys.executable, "--setup-host", "--help"]:
            output = ("--enable-kms (on rpm-ostree hosts through systemd's userdb, never\n /etc/group)."
                      if self.fixed_userdb else "--enable-kms Add this account to the polaris-kms group.")
        elif args == [sys.executable, "--setup-host"]:
            result = int(self.admin_needed)
            output = "Host setup requires root." if result else "Input rules ready.\nStart Polaris directly with `polaris`, or enable autostart.\n"
        elif args[0] == "sudo":
            result = int(self.denied)
            output = "local authentication required" if result else "Input rules installed.\n"
            if not result and self.apply_native:
                if "--enable-kms" in args:
                    self.drop.parent.mkdir(parents=True, exist_ok=True)
                    if self.group_live:
                        self.drop.write_text(OVERRIDE)
                        self.park.unlink(missing_ok=True)
                        if self.running == KMS:
                            output += f"The polaris user service already runs {KMS} ({self.drop}),\n"
                    else:
                        self.park.write_text(OVERRIDE)
                        self.drop.unlink(missing_ok=True)
                if "--enable-headless-boot" in args:
                    self.want.parent.mkdir(parents=True, exist_ok=True)
                    if not self.want.exists():
                        self.want.symlink_to(self.unit)
                    self.linger = True
        elif args == ["loginctl", "show-user", "1000", "-p", "Linger", "--value"]:
            output = "yes\n" if self.linger else "no\n"
        elif args == ["systemctl", "show", "user@1000.service", "-p", "InvocationID", "--value"]:
            output = self.invocation
        elif args[:2] == ["systemctl", "--user"]:
            if args[2] == "daemon-reload" and not self.manager:
                result, output = 1, "Failed to connect to bus: No medium found"
            elif args[2] == "daemon-reload":
                self.unit_command = KMS if self.drop.exists() else sys.executable
            elif args[2] == "show" and "LoadState" in args[-1]:
                state = "active" if self.running else "inactive"
                pid = 2889 if self.running else 0
                output = (f"LoadState=loaded\nActiveState={state}\nMainPID={pid}\n"
                          f"ExecStart={{ path={self.unit_command} ; argv[]={self.unit_command} ; }}\n")
            elif args[2] == "show":
                output = (f"ActiveState=active\nMainPID=2889\nControlGroup={self.unit_group}\n"
                          f"ExecStart={{ path={self.unit_executable} ; argv[]={self.unit_executable} ; }}\n")
            elif args[2:4] == ["enable", "--now"]:
                self.serving = True
            elif args[2] in ("start", "restart"):
                if self.service_start_error:
                    result, output = 1, self.service_start_error
                else:
                    self.running = self.unit_command
                    self.serving = True
        elif args[0] == "ss":
            if self.serving:
                if self.hidden_listener_group is None:
                    output = f'LISTEN 0 128 *:47990 *:* users:(("polaris",pid={os.getpid()},fd=11))\n'
                else:
                    output = f"LISTEN 0 128 *:47990 *:* uid:1000 cgroup:{self.hidden_listener_group}\n"
        elif args[0] == "curl":
            output = "<html>other service</html>" if self.wrong_reply else '{"status":true,"locale":"en"}'
        elif args[:5] == ["systemd-run", "--user", "--quiet", "--collect", "--"]:
            self.opened.append(args[5:])
        else:
            self.fail(f"unexpected command {args}")
        return subprocess.CompletedProcess(args, result, output)

    def invoke(self, mode, target="", guided="1", log="", program=None, frames=(), tty=False,
               options=None, manager="dnf", next_deployment="-", uid=1000, restart=""):
        output = io.StringIO()
        output.isatty = lambda: tty
        self.output = output
        tick = iter(range(0, 200, 5))
        if options is not None:
            frames = [*(frames or ("", "[ok] ")), *options, manager, next_deployment]
        real_open = builtins.open

        def terminal(path, mode="r", *args, **kwargs):
            if path == "/dev/tty":
                if mode == "r":
                    return io.StringIO(restart + "\n")
                prompt = io.StringIO()
                prompt.close = lambda: setattr(self, "prompt", prompt.getvalue())
                return prompt
            return real_open(path, mode, *args, **kwargs)

        with contextlib.ExitStack() as ctx:
            ctx.enter_context(patch.dict(os.environ, self.env, clear=True))
            ctx.enter_context(patch.object(sys, "argv", [str(program or self.program), mode, target, guided, log, *frames]))
            ctx.enter_context(patch("os.geteuid", return_value=uid))
            ctx.enter_context(patch("pwd.getpwuid", return_value=SimpleNamespace(pw_dir=str(self.home), pw_name="player")))
            ctx.enter_context(patch("builtins.open", side_effect=terminal))
            ctx.enter_context(patch("subprocess.run", side_effect=self.command))
            ctx.enter_context(patch("time.monotonic", side_effect=lambda: next(tick)))
            ctx.enter_context(patch("time.sleep"))
            ctx.enter_context(patch("shutil.which", return_value="/usr/bin/xdg-open"))
            ctx.enter_context(contextlib.redirect_stdout(output))
            runpy.run_path(str(program or self.program))
        return output.getvalue()

    def test_mutable_headless_applies_only_boot_start_and_is_repeatable(self):
        self.assertIn("start before sign-in for player", self.invoke("options-now", options=("0", "1")))
        self.assertTrue(self.want.samefile(self.unit))
        self.assertTrue(self.linger)
        self.assertIn(["sudo", "-H", sys.executable, "--setup-host", "--enable-headless-boot"], self.calls)
        self.assertIn(["systemctl", "--user", "start", "polaris.service"], self.calls)
        self.calls.clear()
        self.invoke("options-now", options=("0", "1"))
        self.assertFalse(any(set(c) & {"enable", "restart", "--enable-kms", "start"} for c in self.calls))
        self.assertFalse(self.opened)
        self.assertFalse(self.job.exists())

    def test_parked_arch_group_retries_from_the_saved_program_after_new_login(self):
        self.group_live = False
        result = self.invoke("options-now", options=("1", "0"), manager="pacman")
        self.assertIn("Sign out of all sessions", result)
        self.assertTrue(self.park.is_file())
        self.assertIn(["pacman", "-Q", "polaris", "polaris-kms"], self.calls)
        self.assertFalse(any("enable" in c or "start" in c or "restart" in c for c in self.calls))
        self.program.unlink()
        self.calls.clear()
        self.assertIn("same service manager", self.invoke("login", "pacman", program=self.helper))
        self.assertFalse(any(c[0] == "sudo" for c in self.calls))
        self.group_live = True
        self.invocation = "2" * 32
        self.assertIn("running with the DRM/KMS helper", self.invoke("login", "pacman", program=self.helper))
        self.assertEqual(self.running, KMS)
        self.assertFalse(self.job.exists())
        self.assertFalse(self.park.exists())
        self.assertFalse(self.want.exists())

    def test_old_ostree_package_never_attempts_unsafe_group_enrollment(self):
        self.fixed_userdb = False
        self.invoke("after-reboot", A, options=("1", "1"))
        with self.assertRaisesRegex(SystemExit, "systemd userdb"):
            self.invoke("login", A, program=self.helper)
        self.assertFalse(any(c[0] == "sudo" for c in self.calls))
        self.assertTrue(self.job.exists())
        self.assertFalse(self.want.exists())

    def test_native_exit_zero_is_insufficient_for_each_option(self):
        self.apply_native = False
        for options, error in ((("1", "0"), "verifiable active or pending"),
                               (("0", "1"), "verify lingering")):
            with self.subTest(options=options), self.assertRaisesRegex(SystemExit, error):
                self.invoke("options-now", options=options)
            self.assertNotIn("running with", self.output.getvalue())
            self.assertTrue(self.job.exists())

    def test_install_and_rerun_preserve_a_running_service(self):
        log = self.home / "install.log"
        result = self.invoke("now", log=str(log))
        self.assertIn("Polaris console ready", result)
        self.assertNotIn("Start Polaris directly", result)
        self.assertIn("Start Polaris directly", log.read_text())
        self.assertIn(["systemctl", "--user", "enable", "--now", "polaris.service"], self.calls)
        self.assertEqual(self.opened, [["/usr/bin/xdg-open", "https://localhost:47990/"]])
        self.calls.clear()
        self.env["SSH_CONNECTION"] = "test"
        self.invoke("now")
        self.assertIn(["systemctl", "--user", "enable", "polaris.service"], self.calls)
        self.assertFalse(any("--now" in call for call in self.calls))
        self.assertEqual(len(self.opened), 1)

    def test_custom_port_and_noninteractive_input_setup(self):
        config = self.home / ".config/polaris/polaris.conf"
        config.parent.mkdir(parents=True)
        config.write_text("port = 50800\n")
        self.admin_needed = True
        self.assertIn("https://localhost:50801/", self.invoke("now", guided="0"))
        self.assertIn(["sudo", "-n", "-H", sys.executable, "--setup-host"], self.calls)
        self.assertFalse(self.opened)

    def test_no_ready_result_on_wrong_body_or_unauthorized_setup(self):
        self.wrong_reply = True
        with self.assertRaisesRegex(SystemExit, "did not answer"):
            self.invoke("now", frames=("✦", "✓ "), tty=True)
        self.assertNotIn("✦", self.output.getvalue())
        self.assertNotIn("Polaris console ready", self.output.getvalue())
        self.assertFalse(self.opened)
        self.admin_needed = self.denied = True
        with self.assertRaisesRegex(SystemExit, "local authentication required"):
            self.invoke("now")
        self.assertNotIn("Polaris console ready", self.output.getvalue())

    def test_ready_cue_requires_the_live_console(self):
        frames = ("✦", "✓ ")
        pending = self.invoke("after-reboot", A, frames=frames, tty=True)
        self.assertNotIn("✦", pending)
        self.assertNotIn("Polaris console ready", pending)
        self.assertIn("✦\r✓ Polaris console ready\n  https://localhost:47990/",
                      self.invoke("now", frames=frames, tty=True, log=str(self.home / "missing/log")))
        self.assertNotIn("✦", self.invoke("now", frames=frames, tty=False))

    def test_kms_socket_without_visible_pid_completes_login(self):
        self.serving = True
        self.hidden_listener_group = self.unit_group
        self.invoke("after-reboot", A)
        self.assertIn("Polaris console ready", self.invoke("login", A, program=self.helper))
        self.assertFalse(self.job.exists())
        self.assertFalse(any("--now" in call for call in self.calls))

    def test_another_socket_cannot_complete_a_kms_login(self):
        self.serving = True
        for group, executable in ((self.unit_group + ".backup", self.unit_executable),
                                  (self.unit_group, "/usr/bin/true")):
            with self.subTest(group=group, executable=executable):
                self.hidden_listener_group = group
                self.unit_executable = executable
                with self.assertRaisesRegex(SystemExit, "did not answer"):
                    self.invoke("now")
        self.assertFalse(self.opened)

    def test_successful_rerun_retires_only_the_current_deployment_job(self):
        self.invoke("after-reboot", A)
        self.invoke("now", A)
        self.assertFalse(self.job.exists())
        self.invoke("after-reboot", B)
        self.invoke("now", A)
        self.assertIn(B, self.job.read_text())

    def test_deferred_first_login_only_finishes_the_selected_deployment(self):
        self.booted, self.staged = B, A
        self.invoke("after-reboot", A)
        self.assertTrue(self.helper.is_file())
        self.assertEqual(self.job.stat().st_mode & 0o777, 0o600)
        self.assertIn("still waiting", self.invoke("login", A, program=self.helper))
        self.assertFalse(self.opened)
        self.booted, self.staged = A, None
        self.assertIn("Polaris console ready", self.invoke("login", A, program=self.helper))
        self.assertFalse(self.job.exists())
        self.assertFalse(self.helper.exists())

    def test_cancelled_and_superseded_deployments(self):
        self.invoke("after-reboot", A)
        self.invoke("after-reboot", B)
        self.calls.clear()
        self.invoke("login", A, program=self.helper)
        self.assertFalse(self.calls)
        self.invoke("now")
        self.assertIn(B, self.job.read_text())
        self.assertIn("replaced", self.invoke("login", B, program=self.helper))
        self.assertFalse(self.job.exists())

    def test_headless_invocation_defers_to_desktop_and_preserves_foreign_entries(self):
        self.manager = False
        self.assertIn("next desktop login", self.invoke("now"))
        self.manager = True
        self.assertIn("ready", self.invoke("login", "desktop", program=self.helper))
        self.job.write_text("[Desktop Entry]\nName=Other\n")
        with self.assertRaisesRegex(SystemExit, "different desktop entry"):
            self.invoke("after-reboot", A)
        self.assertIn("Name=Other", self.job.read_text())


if __name__ == "__main__":
    unittest.main()
