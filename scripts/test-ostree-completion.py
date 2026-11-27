"""Exercise the same completion program used by curl and by the next desktop login."""
import contextlib
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


INSTALLER = Path(__file__).resolve().parents[1] / "site/install.sh"
A, B = "a" * 64, "b" * 64


class DesktopSetup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.program = self.home / "finish.py"
        self.job = self.home / ".config/autostart/com.papiux.PolarisInstaller.desktop"
        self.helper = self.home / ".local/state/polaris-installer/finish-host.py"
        program = INSTALLER.read_text().split("<<'POLARIS_FINISH'\n", 1)[1].split("\nPOLARIS_FINISH\n", 1)[0]
        # The test process owns the simulated listener and supplies its real /proc identity.
        self.program.write_text(program.replace('POLARIS = "/usr/bin/polaris"', f"POLARIS = {sys.executable!r}"))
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

    def command(self, args, **_):
        import json
        args = list(args)
        self.calls.append(args)
        result, output = 0, ""
        if args[:2] == ["rpm-ostree", "status"]:
            rows = [{"booted": True, "checksum": self.booted}]
            if self.staged:
                rows.append({"staged": True, "checksum": self.staged})
            output = json.dumps({"deployments": rows})
        elif args[0] == "rpm":
            result = int(not self.available)
        elif args == [sys.executable, "--setup-host"]:
            result = int(self.admin_needed)
            output = "Host setup requires root." if result else "Input rules ready.\nStart Polaris directly with `polaris`, or enable autostart.\n"
        elif args[0] == "sudo":
            result = int(self.denied)
            output = "local authentication required" if result else "Input rules installed.\n"
        elif args[:2] == ["systemctl", "--user"]:
            if args[2] == "daemon-reload" and not self.manager:
                result, output = 1, "Failed to connect to bus: No medium found"
            elif args[2] == "show":
                output = (f"ActiveState=active\nMainPID=2889\nControlGroup={self.unit_group}\n"
                          f"ExecStart={{ path={self.unit_executable} ; argv[]={self.unit_executable} ; }}\n")
            elif args[2:4] == ["enable", "--now"]:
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

    def invoke(self, mode, target="", guided="1", log="", program=None, frames=(), tty=False):
        output = io.StringIO()
        output.isatty = lambda: tty
        self.output = output
        tick = iter(range(0, 200, 5))
        with contextlib.ExitStack() as ctx:
            ctx.enter_context(patch.dict(os.environ, self.env, clear=True))
            ctx.enter_context(patch.object(sys, "argv", [str(program or self.program), mode, target, guided, log, *frames]))
            ctx.enter_context(patch("os.geteuid", return_value=1000))
            ctx.enter_context(patch("subprocess.run", side_effect=self.command))
            ctx.enter_context(patch("time.monotonic", side_effect=lambda: next(tick)))
            ctx.enter_context(patch("time.sleep"))
            ctx.enter_context(patch("shutil.which", return_value="/usr/bin/xdg-open"))
            ctx.enter_context(contextlib.redirect_stdout(output))
            runpy.run_path(str(program or self.program))
        return output.getvalue()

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
