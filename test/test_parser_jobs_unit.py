"""Unit tests for parser utilities and job-control built-ins."""

import io
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import call, patch

from lshell import builtincmd
from lshell import completion
from lshell import utils


class FakeJob:
    """Simple fake subprocess object for background job tests."""

    def __init__(self, poll_value=None, returncode=0, pid=12345, args=None, cmd=None):
        self._poll_value = poll_value
        self.returncode = returncode
        self.pid = pid
        self.args = args or ["sleep", "60"]
        self.lshell_cmd = cmd or "sleep 60"
        self.wait_called = False

    def poll(self):
        """Return the configured poll status."""
        return self._poll_value

    def wait(self):
        """Mark the fake job as waited and return its final code."""
        self.wait_called = True
        self._poll_value = self.returncode
        return self.returncode


class FakePipelineMember:
    """Simple fake process object representing one pipeline stage."""

    def __init__(self, poll_value=None, returncode=0, pid=20000):
        self._poll_value = poll_value
        self.returncode = returncode
        self.pid = pid
        self.wait_called = False

    def poll(self):
        """Return the configured running/completed state."""
        return self._poll_value

    def wait(self):
        """Mark member as completed when waited."""
        self.wait_called = True
        self._poll_value = self.returncode
        return self.returncode


class FakeProcess:
    """Simple fake subprocess object used by exec_cmd signal tests."""

    def __init__(self, pid=12345, returncode=0, trigger_suspend=False):
        self.pid = pid
        self.returncode = returncode
        self.trigger_suspend = trigger_suspend
        self.lshell_cmd = ""
        self.args = ["tail", "-f", "blabla"]
        self._poll_value = None
        self._signal_handlers = {}

    def poll(self):
        """Report running state until the fake process completes."""
        return self._poll_value

    def wait(self, timeout=None):  # pylint: disable=unused-argument
        """Simulate command execution, optionally triggering Ctrl+Z."""
        if self.trigger_suspend:
            handler = self._signal_handlers.get(utils.signal.SIGTSTP)
            if handler is not None:
                handler(utils.signal.SIGTSTP, None)
        self._poll_value = self.returncode
        return self.returncode

    def communicate(self):
        """Simulate command execution, optionally triggering Ctrl+Z."""
        self.wait()


class TestParserUtilities(unittest.TestCase):
    """Tests for shell command parsing and env expansion helpers."""

    def test_split_command_sequence_keeps_quoted_operators(self):
        """Keep logical operators literal when they are inside quotes."""
        line = 'echo "a&&b||c" && echo done'
        self.assertEqual(utils.split_command_sequence(line), ['echo "a&&b||c"', "&&", "echo done"])

    def test_split_command_sequence_keeps_substitution_content(self):
        """Avoid splitting on operators located inside command substitution."""
        line = "echo $(printf '%s' 'a|b') | wc -c"
        self.assertEqual(
            utils.split_command_sequence(line),
            ["echo $(printf '%s' 'a|b')", "|", "wc -c"],
        )

    def test_split_command_sequence_keeps_parameter_expansion_with_logical_tokens(self):
        """Do not split on && / || that appear inside ${...} expansions."""
        line = "echo ${LSHELL_WORD:-a||b&&c} && echo done"
        self.assertEqual(
            utils.split_command_sequence(line),
            ["echo ${LSHELL_WORD:-a||b&&c}", "&&", "echo done"],
        )

    def test_split_command_sequence_keeps_nested_command_substitution(self):
        """Nested $(...) blocks should be treated as one command operand."""
        line = "echo $(printf '%s' \"$(echo a|tr a b)\") | wc -c"
        self.assertEqual(
            utils.split_command_sequence(line),
            ["echo $(printf '%s' \"$(echo a|tr a b)\")", "|", "wc -c"],
        )

    def test_split_command_sequence_rejects_unbalanced_quote(self):
        """Reject command lines with unmatched quotes."""
        self.assertIsNone(utils.split_command_sequence('echo "unterminated'))

    def test_split_command_sequence_does_not_split_redirection_ampersand(self):
        """Keep redirection forms like 2>&1 in the same command token."""
        line = "echo hi >/tmp/out 2>&1"
        self.assertEqual(utils.split_command_sequence(line), [line])

    @patch.dict(os.environ, {"A": "VALUE_A", "B": "VALUE_B"}, clear=False)
    def test_expand_vars_quoted_respects_single_quotes(self):
        """Expand variables except those protected by single quotes."""
        line = "echo $A '$A' \"$B\" ${A}"
        self.assertEqual(
            utils.expand_vars_quoted(line),
            "echo VALUE_A '$A' \"VALUE_B\" VALUE_A",
        )

    @patch.dict(os.environ, {"A": "VALUE_A"}, clear=False)
    def test_expand_vars_quoted_keeps_escaped_dollar_literal(self):
        """Backslash-escaped dollars should remain literal."""
        line = r"echo \$A \"$A\""
        self.assertEqual(utils.expand_vars_quoted(line), r"echo \$A \"VALUE_A\"")

    @patch.dict(os.environ, {"LSHELL_SET": "set"}, clear=False)
    def test_expand_vars_quoted_should_support_shell_parameter_default_expansion(self):
        """Expected shell parity: expand default value forms in ${...} expressions."""
        self.assertEqual(
            utils.expand_vars_quoted("echo ${LSHELL_UNSET:-fallback}"),
            "echo fallback",
        )
        self.assertEqual(
            utils.expand_vars_quoted("echo ${LSHELL_SET:-fallback}"),
            "echo set",
        )

    @patch.dict(os.environ, {"LSHELL_SET": "set"}, clear=False)
    def test_expand_vars_quoted_should_support_shell_parameter_alternative_expansion(self):
        """Expected shell parity: support ${VAR:+alt} semantics."""
        self.assertEqual(
            utils.expand_vars_quoted("echo ${LSHELL_SET:+ALT}"),
            "echo ALT",
        )
        self.assertEqual(
            utils.expand_vars_quoted("echo ${LSHELL_UNSET:+ALT}"),
            "echo ",
        )

    @patch.dict(os.environ, {"LSHELL_LEN": "abcd"}, clear=False)
    def test_expand_vars_quoted_should_support_shell_parameter_length_expansion(self):
        """Expected shell parity: support ${#VAR} length expansion."""
        self.assertEqual(
            utils.expand_vars_quoted("echo ${#LSHELL_LEN}"),
            "echo 4",
        )

    def test_parse_command_extracts_assignments_and_command(self):
        """Split assignments from executable and arguments."""
        executable, argument, split, assignments = utils._parse_command(
            "A=1 B=two echo hello world"
        )
        self.assertEqual(executable, "echo")
        self.assertEqual(argument, "hello world")
        self.assertEqual(split, ["A=1", "B=two", "echo", "hello", "world"])
        self.assertEqual(assignments, [("A", "1"), ("B", "two")])

    def test_parse_command_assignment_only(self):
        """Handle assignment-only input with no executable command."""
        executable, argument, split, assignments = utils._parse_command("A=1 B=two")
        self.assertEqual(executable, "")
        self.assertEqual(argument, "")
        self.assertEqual(split, ["A=1", "B=two"])
        self.assertEqual(assignments, [("A", "1"), ("B", "two")])

    def test_complete_list_dir_filters_by_prefix(self):
        """List completion should only return entries matching the typed prefix."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.mkdir(os.path.join(tmpdir, "blipdir"))
            open(os.path.join(tmpdir, "blabla"), "w", encoding="utf-8").close()
            open(os.path.join(tmpdir, "alpha"), "w", encoding="utf-8").close()
            conf = {"home_path": tmpdir, "path": ["", ""]}
            with patch("lshell.completion.os.getcwd", return_value=tmpdir), patch(
                "lshell.completion.sec.check_path", return_value=(0, conf)
            ):
                result = completion.complete_list_dir(
                    conf, "bl", "tail -f bl", 8, 10
                )

        self.assertIn("blipdir/", result)
        self.assertIn("blabla ", result)
        self.assertNotIn("alpha ", result)

    def test_complete_list_dir_filters_for_prefixed_path(self):
        """Completion should filter basenames when the token includes a directory path."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.mkdir(os.path.join(tmpdir, "blipdir"))
            open(os.path.join(tmpdir, "blabla"), "w", encoding="utf-8").close()
            open(os.path.join(tmpdir, "beta"), "w", encoding="utf-8").close()
            token = os.path.join(tmpdir, "bl")
            line = f"tail -f {token}"
            begidx = line.rfind(token)
            endidx = len(line)
            conf = {"home_path": tmpdir, "path": ["", ""]}
            with patch("lshell.completion.sec.check_path", return_value=(0, conf)):
                result = completion.complete_list_dir(
                    conf, token, line, begidx, endidx
                )

        self.assertIn("blipdir/", result)
        self.assertIn("blabla ", result)
        self.assertNotIn("beta ", result)

    def test_complete_list_dir_empty_token_lists_current_directory(self):
        """Trailing-space completion should list all entries in the working directory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            os.mkdir(os.path.join(tmpdir, "lshell"))
            open(os.path.join(tmpdir, "bla"), "w", encoding="utf-8").close()
            open(os.path.join(tmpdir, "blabla"), "w", encoding="utf-8").close()
            open(os.path.join(tmpdir, "123"), "w", encoding="utf-8").close()
            conf = {"home_path": tmpdir, "path": ["", ""]}
            with patch("lshell.completion.os.getcwd", return_value=tmpdir), patch(
                "lshell.completion.sec.check_path", return_value=(0, conf)
            ):
                result = completion.complete_list_dir(
                    conf, "", "tail -f ", 8, 8
                )

        self.assertIn("lshell/", result)
        self.assertIn("bla ", result)
        self.assertIn("blabla ", result)
        self.assertIn("123 ", result)

    def test_complete_list_dir_subdirectory_with_empty_text(self):
        """Slash-delimited completion should list entries from the selected subdirectory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            subdir = os.path.join(tmpdir, "lshell")
            os.mkdir(subdir)
            open(os.path.join(subdir, "README.md"), "w", encoding="utf-8").close()
            os.mkdir(os.path.join(subdir, "test"))
            open(os.path.join(tmpdir, ".bashrc"), "w", encoding="utf-8").close()
            conf = {"home_path": tmpdir, "path": ["", ""]}
            line = "tail -f lshell/"
            begidx = len(line)
            endidx = len(line)
            with patch("lshell.completion.os.getcwd", return_value=tmpdir), patch(
                "lshell.completion.sec.check_path", return_value=(0, conf)
            ):
                result = completion.complete_list_dir(conf, "", line, begidx, endidx)

        self.assertIn("README.md ", result)
        self.assertIn("test/", result)
        self.assertNotIn(".bashrc ", result)

    def test_complete_list_dir_subdirectory_prefix_completion(self):
        """Path-prefix completion should resolve candidates from the subdirectory."""
        with tempfile.TemporaryDirectory() as tmpdir:
            subdir = os.path.join(tmpdir, "lshell")
            os.mkdir(subdir)
            os.mkdir(os.path.join(subdir, "rpm"))
            os.mkdir(os.path.join(subdir, "source"))
            open(os.path.join(subdir, "README.md"), "w", encoding="utf-8").close()
            conf = {"home_path": tmpdir, "path": ["", ""]}
            line = "tail -f lshell/rp"
            begidx = len("tail -f lshell/")
            endidx = len(line)
            with patch("lshell.completion.os.getcwd", return_value=tmpdir), patch(
                "lshell.completion.sec.check_path", return_value=(0, conf)
            ):
                result = completion.complete_list_dir(conf, "rp", line, begidx, endidx)

        self.assertEqual(result, ["rpm/"])

    def test_complete_list_dir_returns_empty_when_path_denied(self):
        """Denied paths should return an empty completion list."""
        conf = {"home_path": "/tmp", "path": ["", ""]}
        with patch(
            "lshell.completion.sec.check_path", return_value=(1, conf)
        ), patch("lshell.completion.os.getcwd", return_value="/tmp"):
            result = completion.complete_list_dir(conf, "bl", "tail -f bl", 8, 10)

        self.assertEqual(result, [])

    def test_complete_change_dir_denied_path_does_not_suggest_root_slash(self):
        """Denied cd completion should not suggest a standalone '/' segment."""
        conf = {
            "home_path": "/home/testuser",
            "path": ["/var/log/|", ""],
        }
        with patch("lshell.completion.os.getcwd", return_value="/home/testuser"), patch(
            "lshell.completion.sec.check_path", return_value=(1, conf)
        ):
            result = completion.complete_change_dir(
                conf, "", "cd /var/log/", len("cd "), len("cd /var/log/")
            )

        self.assertNotIn("/", result)

    def test_completenames_dot_slash_with_basename_text(self):
        """Complete ./ commands when readline provides text without ./ prefix."""
        conf = {"allowed": ["ls", "./shutdown.sh", "./show.sh"]}
        result = completion.completenames(conf, "shut", "./shut", 0, 6)
        self.assertEqual(result, ["shutdown.sh"])

    def test_completenames_dot_slash_with_prefixed_text(self):
        """Complete ./ commands when readline provides text including ./ prefix."""
        conf = {"allowed": ["ls", "./shutdown.sh", "./show.sh"]}
        result = completion.completenames(conf, "./shut", "./shut", 0, 6)
        self.assertEqual(result, ["./shutdown.sh"])


class TestBuiltinsJobsAndSource(unittest.TestCase):
    """Tests for built-in commands around job control."""

    def setUp(self):
        """Save and clear global background job state before each test."""
        self._previous_jobs = list(builtincmd.BACKGROUND_JOBS)
        builtincmd.BACKGROUND_JOBS.clear()

    def tearDown(self):
        """Restore global background job state after each test."""
        builtincmd.BACKGROUND_JOBS.clear()
        builtincmd.BACKGROUND_JOBS.extend(self._previous_jobs)

    def test_cmd_bg_fg_no_jobs(self):
        """Report failure when attempting fg with no jobs queued."""
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            ret = builtincmd.cmd_bg_fg("fg", "")
        self.assertEqual(ret, 1)
        self.assertIn("no such job", stdout.getvalue())

    def test_cmd_bg_fg_invalid_job_id(self):
        """Reject non-numeric fg job identifiers."""
        builtincmd.BACKGROUND_JOBS.append(FakeJob())
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            ret = builtincmd.cmd_bg_fg("fg", "abc")
        self.assertEqual(ret, 1)
        self.assertIn("lshell: invalid job ID", stdout.getvalue())

    @patch("lshell.builtincmd.os.killpg")
    def test_cmd_bg_fg_resumes_and_removes_job(self, mock_killpg):
        """Resume a running job in foreground and remove it once completed."""
        job = FakeJob(poll_value=None, returncode=0, pid=9876, cmd="sleep 10")
        job.lshell_detached = True
        builtincmd.BACKGROUND_JOBS.append(job)
        stdout = io.StringIO()

        with redirect_stdout(stdout):
            ret = builtincmd.cmd_bg_fg("fg", "1")

        self.assertEqual(ret, 0)
        self.assertTrue(job.wait_called)
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        self.assertIn("sleep 10", stdout.getvalue())
        mock_killpg.assert_called_once_with(9876, utils.signal.SIGCONT)

    @patch("lshell.builtincmd.os.killpg")
    def test_cmd_bg_fg_ctrl_z_keeps_single_job_entry(self, mock_killpg):
        """Ctrl+Z during fg should not duplicate the same job or raise."""
        job = FakeJob(poll_value=None, returncode=0, pid=9876, cmd="tail -f blabla")
        job.lshell_detached = True
        builtincmd.BACKGROUND_JOBS.append(job)
        stdout = io.StringIO()
        handlers = {}

        def fake_signal(signum, handler):
            handlers[signum] = handler
            return None

        def trigger_ctrl_z():
            job.wait_called = True
            handlers[utils.signal.SIGTSTP](utils.signal.SIGTSTP, None)

        job.wait = trigger_ctrl_z

        with patch("lshell.builtincmd.signal.getsignal", return_value=None), patch(
            "lshell.builtincmd.signal.signal", side_effect=fake_signal
        ):
            with redirect_stdout(stdout):
                ret = builtincmd.cmd_bg_fg("fg", "1")

        self.assertEqual(ret, 0)
        self.assertTrue(job.wait_called)
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 1)
        self.assertIn("Stopped", stdout.getvalue())
        self.assertEqual(mock_killpg.call_count, 2)
        mock_killpg.assert_has_calls(
            [
                call(9876, utils.signal.SIGCONT),
                call(9876, utils.signal.SIGSTOP),
            ]
        )

    @patch("lshell.utils.os.killpg")
    def test_exec_cmd_ctrl_z_restores_handlers_and_deduplicates_job(self, _mock_killpg):
        """exec_cmd should restore original handlers and avoid duplicate job entries."""
        fake_proc = FakeProcess(pid=9876, trigger_suspend=True)
        builtincmd.BACKGROUND_JOBS.append(fake_proc)
        signal_handlers = {}
        initial_sigtstp = object()
        initial_sigcont = object()

        def fake_getsignal(signum):
            if signum == utils.signal.SIGTSTP:
                return initial_sigtstp
            if signum == utils.signal.SIGCONT:
                return initial_sigcont
            return None

        def fake_signal(signum, handler):
            signal_handlers[signum] = handler
            return None

        fake_proc._signal_handlers = signal_handlers
        with patch("lshell.utils.signal.getsignal", side_effect=fake_getsignal), patch(
            "lshell.utils.signal.signal", side_effect=fake_signal
        ), patch("lshell.utils.subprocess.Popen", return_value=fake_proc):
            ret = utils.exec_cmd("tail -f blabla")

        self.assertEqual(ret, 0)
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 1)
        self.assertIs(signal_handlers[utils.signal.SIGTSTP], initial_sigtstp)
        self.assertIs(signal_handlers[utils.signal.SIGCONT], initial_sigcont)

    def test_cmd_jobs_displays_symbols(self):
        """Render job list with expected current and previous markers."""
        builtincmd.BACKGROUND_JOBS.extend(
            [
                FakeJob(poll_value=None, cmd="sleep 1"),
                FakeJob(poll_value=None, cmd="sleep 2"),
                FakeJob(poll_value=None, cmd="sleep 3"),
            ]
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            ret = builtincmd.cmd_jobs()

        self.assertEqual(ret, 0)
        output = stdout.getvalue()
        self.assertIn("[1]   Running        sleep 1", output)
        self.assertIn("[2]-  Running        sleep 2", output)
        self.assertIn("[3]+  Running        sleep 3", output)

    def test_check_background_jobs_removes_completed_job(self):
        """Drop completed jobs and print completion status."""
        builtincmd.BACKGROUND_JOBS.append(
            FakeJob(poll_value=0, returncode=0, cmd="sleep 1")
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            builtincmd.check_background_jobs()

        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        self.assertIn("Done", stdout.getvalue())

    def test_check_background_jobs_suppresses_user_interrupted_job_message(self):
        """Do not print completion output for user-interrupted jobs."""
        builtincmd.BACKGROUND_JOBS.append(
            FakeJob(poll_value=130, returncode=-2, cmd="sleep 1")
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            builtincmd.check_background_jobs()

        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        self.assertEqual(stdout.getvalue(), "")

    def test_check_background_jobs_prunes_all_completed_entries(self):
        """Completed jobs should all be removed without skipping entries."""
        builtincmd.BACKGROUND_JOBS.extend(
            [
                FakeJob(poll_value=0, returncode=0, cmd="sleep 1"),
                FakeJob(poll_value=1, returncode=1, cmd="sleep 2"),
                FakeJob(poll_value=0, returncode=0, cmd="sleep 3"),
            ]
        )
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            builtincmd.check_background_jobs()

        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        output = stdout.getvalue()
        self.assertEqual(output.count("Done"), 2)
        self.assertEqual(output.count("Failed"), 1)

    def test_check_background_jobs_keeps_pipeline_until_all_members_finish(self):
        """Do not mark a pipeline done while any earlier stage is still running."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2001)
        consumer = FakePipelineMember(poll_value=0, returncode=0, pid=2002)
        job = FakeJob(poll_value=0, returncode=0, pid=2002, cmd="sleep 10 | cat")
        job.lshell_pipeline = (producer, consumer)
        builtincmd.BACKGROUND_JOBS.append(job)

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            builtincmd.check_background_jobs()

        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 1)
        self.assertIs(builtincmd.BACKGROUND_JOBS[0], job)
        self.assertEqual(stdout.getvalue(), "")

    def test_jobs_keeps_pipeline_listed_while_any_member_is_running(self):
        """jobs() must not prune a pipeline when only its last stage has exited."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2101)
        consumer = FakePipelineMember(poll_value=0, returncode=0, pid=2102)
        job = FakeJob(poll_value=0, returncode=0, pid=2102, cmd="sleep 5 | cat")
        job.lshell_pipeline = (producer, consumer)
        builtincmd.BACKGROUND_JOBS.append(job)

        joblist = builtincmd.jobs()

        self.assertEqual(joblist, [[1, "Running", "sleep 5 | cat"]])
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 1)
        self.assertIs(builtincmd.BACKGROUND_JOBS[0], job)

    @patch("lshell.builtincmd.os.kill")
    @patch("lshell.builtincmd.os.killpg")
    def test_cmd_bg_fg_waits_running_pipeline_members_when_tail_already_exited(
        self, mock_killpg, mock_kill
    ):
        """fg should still manage a pipeline if only an earlier stage remains alive."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2201)
        consumer = FakePipelineMember(poll_value=0, returncode=0, pid=2202)
        job = FakeJob(poll_value=0, returncode=0, pid=2202, cmd="sleep 15 | cat")
        job.lshell_pipeline = (producer, consumer)
        job.lshell_detached = True
        builtincmd.BACKGROUND_JOBS.append(job)

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            ret = builtincmd.cmd_bg_fg("fg", "1")

        self.assertEqual(ret, 0)
        self.assertTrue(producer.wait_called)
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        self.assertIn("sleep 15 | cat", stdout.getvalue())
        mock_killpg.assert_called_once_with(2201, utils.signal.SIGCONT)
        mock_kill.assert_not_called()

    @patch("lshell.builtincmd.os.kill")
    @patch("lshell.builtincmd.os.killpg")
    def test_cmd_bg_fg_non_detached_pipeline_signals_running_members_only(
        self, mock_killpg, mock_kill
    ):
        """fg on non-detached jobs must signal running members by PID only."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2301)
        consumer = FakePipelineMember(poll_value=0, returncode=0, pid=2302)
        job = FakeJob(poll_value=0, returncode=0, pid=2302, cmd="sudo whoami | cat")
        job.lshell_pipeline = (producer, consumer)
        builtincmd.BACKGROUND_JOBS.append(job)

        stdout = io.StringIO()
        with redirect_stdout(stdout):
            ret = builtincmd.cmd_bg_fg("fg", "1")

        self.assertEqual(ret, 0)
        self.assertTrue(producer.wait_called)
        self.assertFalse(consumer.wait_called)
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 0)
        mock_killpg.assert_not_called()
        mock_kill.assert_called_once_with(2301, utils.signal.SIGCONT)

    @patch("lshell.builtincmd.os.kill")
    @patch("lshell.builtincmd.os.killpg")
    def test_signal_job_detached_pipeline_signals_each_member_group(
        self, mock_killpg, mock_kill
    ):
        """Each member of a detached pipeline leads its own process group."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2401)
        consumer = FakePipelineMember(poll_value=None, returncode=0, pid=2402)
        job = FakeJob(poll_value=None, returncode=0, pid=2402, cmd="sleep 1 | cat")
        job.lshell_pipeline = (producer, consumer)
        job.lshell_detached = True

        builtincmd._signal_job(job, utils.signal.SIGCONT)

        self.assertEqual(
            mock_killpg.call_args_list,
            [
                call(2401, utils.signal.SIGCONT),
                call(2402, utils.signal.SIGCONT),
            ],
        )
        mock_kill.assert_not_called()

    @patch("lshell.builtincmd.os.kill")
    @patch(
        "lshell.builtincmd.os.killpg",
        side_effect=OSError("failed process-group signal"),
    )
    def test_signal_job_falls_back_to_member_kill_when_killpg_fails(
        self, mock_killpg, mock_kill
    ):
        """Detached jobs should still signal running members if killpg fails."""
        producer = FakePipelineMember(poll_value=None, returncode=0, pid=2501)
        consumer = FakePipelineMember(poll_value=0, returncode=0, pid=2502)
        job = FakeJob(poll_value=0, returncode=0, pid=2502, cmd="sleep 2 | cat")
        job.lshell_pipeline = (producer, consumer)
        job.lshell_detached = True

        builtincmd._signal_job(job, utils.signal.SIGSTOP)

        mock_killpg.assert_called_once_with(2501, utils.signal.SIGSTOP)
        mock_kill.assert_called_once_with(2501, utils.signal.SIGSTOP)

    @patch("lshell.builtincmd.os.kill")
    @patch("lshell.builtincmd.os.killpg")
    def test_signal_job_member_fallback_continues_after_partial_kill_errors(
        self, mock_killpg, mock_kill
    ):
        """Per-member fallback should continue signaling remaining running members."""
        first = FakePipelineMember(poll_value=None, returncode=0, pid=2601)
        second = FakePipelineMember(poll_value=None, returncode=0, pid=2602)
        job = FakeJob(poll_value=None, returncode=0, pid=2602, cmd="sudo sleep 60")
        job.lshell_pipeline = (first, second)

        def _kill_side_effect(pid, signum):
            if pid == 2601:
                raise OSError("first member already gone")
            self.assertEqual(signum, utils.signal.SIGINT)
            return None

        mock_kill.side_effect = _kill_side_effect

        builtincmd._signal_job(job, utils.signal.SIGINT)

        mock_killpg.assert_not_called()
        self.assertEqual(
            mock_kill.call_args_list,
            [
                call(2601, utils.signal.SIGINT),
                call(2602, utils.signal.SIGINT),
            ],
        )

    def test_jobs_prunes_finished_and_reindexes_running(self):
        """jobs() should drop non-running jobs and reindex active ones from 1."""
        builtincmd.BACKGROUND_JOBS.extend(
            [
                FakeJob(poll_value=0, returncode=0, cmd="done job"),
                FakeJob(poll_value=1, returncode=1, cmd="failed job"),
                FakeJob(poll_value=None, returncode=0, cmd="running job"),
            ]
        )

        joblist = builtincmd.jobs()

        self.assertEqual(joblist, [[1, "Running", "running job"]])
        self.assertEqual(len(builtincmd.BACKGROUND_JOBS), 1)
        self.assertEqual(builtincmd.BACKGROUND_JOBS[0].lshell_cmd, "running job")
