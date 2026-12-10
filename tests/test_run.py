"""Unit tests for `canopy run` (tmux mocked)."""
from __future__ import annotations

import io
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from canopy import cli, collab
from canopy.state.models import AgentState


def _extract_result_path(launch_cmd: str) -> Path:
    m = re.search(r"(\S+\.canopy-result-[0-9a-f]+\.txt)", launch_cmd)
    assert m, f"result path not found in command: {launch_cmd}"
    return Path(m.group(1))


class TestCanopyRun(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.work_dir = os.path.realpath(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _base_patches(self, pane_id: str = "%42"):
        return [
            patch("canopy.agents.launch_command", return_value="claude"),
            patch("canopy.features.workspace_exists", return_value=True),
            patch("canopy.collab.live_agents", return_value=[]),
            patch("canopy.collab.init_dir", return_value=[]),
            patch("canopy.collab.log_message"),
            patch("canopy.features.spawn_window", return_value=pane_id),
        ]

    def test_result_stable_prints_max_4000_deletes_and_closes_pane_and_state(self) -> None:
        captured_cmds: list[str] = []
        killed_panes: list[str] = []
        removed_sids: list[str] = []
        result_text = "A" * 4500
        result_path_holder: list[Path] = []
        polls = 0

        def fake_spawn_window(cwd: str, command: str, env=None) -> str:
            captured_cmds.append(command)
            p = _extract_result_path(command)
            p.write_text(result_text, encoding="utf-8")
            result_path_holder.append(p)
            return "%42"

        def fake_run(args, **kwargs):
            nonlocal polls
            if args[:2] == ["tmux", "capture-pane"]:
                polls += 1
                return subprocess.CompletedProcess(args, 0, stdout="working...\n", stderr="")
            if args[:2] == ["tmux", "kill-pane"]:
                killed_panes.append(args[3])
                return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        agent = AgentState(session_id="sess-run-1", agent="claude", cwd=self.work_dir, tmux_pane="%42")
        clock = [100.0]

        def fake_monotonic() -> float:
            return clock[0]

        def fake_sleep(secs: float) -> None:
            clock[0] += 1.5

        with (
            patch("canopy.agents.launch_command", return_value="claude"),
            patch("canopy.features.workspace_exists", return_value=True),
            patch("canopy.collab.live_agents", return_value=[]),
            patch("canopy.collab.init_dir", return_value=[]),
            patch("canopy.collab.log_message"),
            patch("canopy.features.spawn_window", side_effect=fake_spawn_window),
            patch("canopy.collab.subprocess.run", side_effect=fake_run),
            patch("canopy.collab.StateManager.scan", return_value=[agent]),
            patch("canopy.collab.StateManager.remove_session", side_effect=removed_sids.append),
            patch("canopy.collab.time.monotonic", side_effect=fake_monotonic),
            patch("canopy.collab.time.sleep", side_effect=fake_sleep),
        ):
            code, out = collab.run_agent(
                "claude",
                "Inspect repo",
                directory=self.work_dir,
                timeout=30.0,
                poll_interval=0.5,
                stable_seconds=3.0,
            )

        self.assertEqual(code, 0)
        self.assertEqual(len(out), 4000)
        self.assertEqual(out, "A" * 4000)
        self.assertFalse(result_path_holder[0].exists())
        self.assertEqual(killed_panes, ["%42"])
        self.assertEqual(removed_sids, ["sess-run-1"])
        self.assertIn("Do not spawn other agents.", captured_cmds[0])

    def test_blocked_trust_prompt_leaves_pane_open_and_exits_2(self) -> None:
        killed_panes: list[str] = []
        pane_lines = [f"line {i}" for i in range(1, 20)] + [
            "Do you trust the files in this folder?",
            "1. Yes, I trust this folder",
            "2. No, exit",
        ]

        def fake_run(args, **kwargs):
            if args[:2] == ["tmux", "capture-pane"]:
                return subprocess.CompletedProcess(args, 0, stdout="\n".join(pane_lines) + "\n", stderr="")
            if args[:2] == ["tmux", "kill-pane"]:
                killed_panes.append(args[3])
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            patch("canopy.agents.launch_command", return_value="claude"),
            patch("canopy.features.workspace_exists", return_value=True),
            patch("canopy.collab.live_agents", return_value=[]),
            patch("canopy.collab.init_dir", return_value=[]),
            patch("canopy.collab.log_message"),
            patch("canopy.features.spawn_window", return_value="%77"),
            patch("canopy.collab.subprocess.run", side_effect=fake_run),
        ):
            code, out = collab.run_agent("claude", "Summarize", directory=self.work_dir, timeout=10.0)

        self.assertEqual(code, 2)
        self.assertEqual(killed_panes, [])
        lines = out.splitlines()
        self.assertEqual(lines[0], "blocked %77")
        self.assertEqual(len(lines[1:]), 15)
        self.assertEqual(lines[-1], "2. No, exit")

    def test_task_text_mentioning_trust_or_approval_does_not_false_positive(self) -> None:
        pane_output = (
            "Task: Check if the user has trust or approval permissions\n"
            "\n"
            "Reading files...\n"
        )
        clock = [0.0]

        def fake_run(args, **kwargs):
            if args[:2] == ["tmux", "capture-pane"]:
                return subprocess.CompletedProcess(args, 0, stdout=pane_output, stderr="")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        def fake_sleep(secs: float) -> None:
            clock[0] += 5.0

        with (
            patch("canopy.agents.launch_command", return_value="claude"),
            patch("canopy.features.workspace_exists", return_value=True),
            patch("canopy.collab.live_agents", return_value=[]),
            patch("canopy.collab.init_dir", return_value=[]),
            patch("canopy.collab.log_message"),
            patch("canopy.features.spawn_window", return_value="%88"),
            patch("canopy.collab.subprocess.run", side_effect=fake_run),
            patch("canopy.collab.time.monotonic", side_effect=lambda: clock[0]),
            patch("canopy.collab.time.sleep", side_effect=fake_sleep),
        ):
            code, out = collab.run_agent(
                "claude",
                "Check if the user has trust or approval permissions",
                directory=self.work_dir,
                timeout=4.0,
            )

        self.assertEqual(code, 3)
        self.assertTrue(out.startswith("timeout %88\n"))

    def test_pane_gone_without_result_exits_4(self) -> None:
        calls = 0

        def fake_run(args, **kwargs):
            nonlocal calls
            if args[:2] == ["tmux", "capture-pane"]:
                calls += 1
                if calls == 1:
                    return subprocess.CompletedProcess(args, 0, stdout="starting...\n", stderr="")
                return subprocess.CompletedProcess(args, 1, stdout="", stderr="can't find pane")
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

        with (
            patch("canopy.agents.launch_command", return_value="copilot"),
            patch("canopy.features.workspace_exists", return_value=True),
            patch("canopy.collab.live_agents", return_value=[]),
            patch("canopy.collab.init_dir", return_value=[]),
            patch("canopy.collab.log_message"),
            patch("canopy.features.spawn_window", return_value="%99"),
            patch("canopy.collab.subprocess.run", side_effect=fake_run),
            patch("canopy.collab.StateManager.scan", return_value=[]),
            patch("canopy.collab.time.sleep"),
        ):
            code, out = collab.run_agent("copilot", "Do work", directory=self.work_dir, timeout=10.0)

        self.assertEqual(code, 4)
        self.assertEqual(out, "exited %99\nstarting...")

    def test_cli_prompt_file_and_exit_code(self) -> None:
        prompt_file = Path(self.work_dir) / "prompt.txt"
        prompt_file.write_text("Analyze logs\n", encoding="utf-8")

        stdout = io.StringIO()
        with (
            patch("canopy.collab.run_agent", return_value=(2, "blocked %11\nDo you want to proceed?")) as mock_run,
            patch.object(sys, "argv", ["canopy", "run", "agy", "--prompt-file", str(prompt_file), "--dir", self.work_dir, "--timeout", "120"]),
            patch.object(sys, "stdout", stdout),
        ):
            with self.assertRaises(SystemExit) as ctx:
                cli.main()

        self.assertEqual(ctx.exception.code, 2)
        mock_run.assert_called_once_with(
            "agy",
            "Analyze logs\n",
            directory=self.work_dir,
            timeout=120.0,
            model=None,
            effort=None,
        )
        self.assertIn("blocked %11", stdout.getvalue())

    def test_cli_model_and_effort_threaded_to_run_agent(self) -> None:
        stdout = io.StringIO()
        with (
            patch("canopy.collab.run_agent", return_value=(0, "done")) as mock_run,
            patch.object(
                sys,
                "argv",
                [
                    "canopy",
                    "run",
                    "copilot",
                    "--prompt",
                    "Check tests",
                    "--dir",
                    self.work_dir,
                    "--model",
                    "gpt-5",
                    "--effort",
                    "xhigh",
                ],
            ),
            patch.object(sys, "stdout", stdout),
        ):
            cli.main()

        mock_run.assert_called_once_with(
            "copilot",
            "Check tests",
            directory=self.work_dir,
            timeout=600.0,
            model="gpt-5",
            effort="xhigh",
        )
        self.assertEqual(stdout.getvalue().strip(), "done")

    def test_launch_command_model_and_effort_flags_per_agent(self) -> None:
        cases = [
            ("agy", "/usr/local/bin/agy --app_data_dir=antigravity", "gemini 4", "high", "--model 'gemini 4' --effort high"),
            ("copilot", "copilot", "gpt-5", "xhigh", "--model gpt-5 --reasoning-effort xhigh"),
            ("claude", "claude", "sonnet", "medium", "--model sonnet --effort medium"),
        ]
        for agent_spec, base_cmd, model, effort, expected_flags in cases:
            captured_cmds: list[str] = []

            def fake_spawn_window(cwd: str, command: str, env=None) -> str:
                captured_cmds.append(command)
                return "%10"

            with (
                self.subTest(agent=agent_spec),
                patch("canopy.agents.launch_command", return_value=base_cmd),
                patch("canopy.features.workspace_exists", return_value=True),
                patch("canopy.collab.live_agents", return_value=[]),
                patch("canopy.collab.init_dir", return_value=[]),
                patch("canopy.collab._trust_for_antigravity"),
                patch("canopy.features.spawn_window", side_effect=fake_spawn_window),
            ):
                ok, pane_id, _, err, _ = collab._spawn_tmux_pane(
                    agent_spec,
                    directory=self.work_dir,
                    prompt="Do work",
                    tag_sender=False,
                    model=model,
                    effort=effort,
                )

            self.assertTrue(ok, err)
            self.assertEqual(pane_id, "%10")
            self.assertIn(f"{base_cmd} {expected_flags}", captured_cmds[0])

    def test_launch_command_no_flags_when_model_and_effort_none(self) -> None:
        for agent_spec, base_cmd in [
            ("agy", "/usr/local/bin/agy --app_data_dir=antigravity"),
            ("copilot", "copilot"),
            ("claude", "claude"),
        ]:
            captured_cmds: list[str] = []

            def fake_spawn_window(cwd: str, command: str, env=None) -> str:
                captured_cmds.append(command)
                return "%11"

            with (
                self.subTest(agent=agent_spec),
                patch("canopy.agents.launch_command", return_value=base_cmd),
                patch("canopy.features.workspace_exists", return_value=True),
                patch("canopy.collab.live_agents", return_value=[]),
                patch("canopy.collab.init_dir", return_value=[]),
                patch("canopy.collab._trust_for_antigravity"),
                patch("canopy.features.spawn_window", side_effect=fake_spawn_window),
            ):
                ok, _, _, err, _ = collab._spawn_tmux_pane(
                    agent_spec,
                    directory=self.work_dir,
                    prompt="Do work",
                    tag_sender=False,
                )

            self.assertTrue(ok, err)
            self.assertNotIn("--model", captured_cmds[0])
            self.assertNotIn("--effort", captured_cmds[0])
            self.assertNotIn("--reasoning-effort", captured_cmds[0])

    def test_cli_models_agy_and_copilot(self) -> None:
        stdout = io.StringIO()
        with (
            patch("canopy.agents.agy_path", return_value="/usr/local/bin/agy"),
            patch(
                "subprocess.run",
                return_value=subprocess.CompletedProcess(["/usr/local/bin/agy", "models"], 0, stdout="gemini-2.5-pro\n", stderr=""),
            ) as mock_sub,
            patch.object(sys, "argv", ["canopy", "models", "agy"]),
            patch.object(sys, "stdout", stdout),
        ):
            cli.main()

        mock_sub.assert_called_once_with(
            ["/usr/local/bin/agy", "models"],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(stdout.getvalue(), "gemini-2.5-pro\n")

        stdout_cp = io.StringIO()
        with (
            patch.object(sys, "argv", ["canopy", "models", "copilot"]),
            patch.object(sys, "stdout", stdout_cp),
        ):
            cli.main()

        out_cp = stdout_cp.getvalue()
        self.assertIn("copilot --model", out_cp)
        self.assertIn("copilot help", out_cp)


if __name__ == "__main__":
    unittest.main()
