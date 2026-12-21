"""Tests for the admingui package. Run with: python3 -m unittest discover -s tests"""

import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
sys.path.insert(0, SRC)

import admingui as ag  # noqa: E402
from admingui import log as aglog_module  # noqa: E402
from admingui import stages as stages_module  # noqa: E402
from admingui import status as status_module  # noqa: E402
from admingui import stop as stop_module  # noqa: E402


class Base(unittest.TestCase):
    environ = {}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.log_file = os.path.join(self.dir, "logging.jsonl")
        self.status_file = os.path.join(self.dir, "status.json")
        env = {
            "ADMINGUI_LOG_FILE": self.log_file,
            "ADMINGUI_STATUS_FILE": self.status_file,
            "ADMINGUI_STAGES": "one two",
            "ADMINGUI_TASK": "t",
        }
        env.update(self.environ)
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        status_module._default = None
        self.addCleanup(setattr, status_module, "_default", None)
        self.addCleanup(signal.signal, signal.SIGTERM, signal.SIG_DFL)
        self.addCleanup(stop_module.reset)
        self.addCleanup(setattr, sys, "excepthook", sys.__excepthook__)
        self.addCleanup(logging.basicConfig, handlers=[logging.NullHandler()], force=True)
        self.log = ag.setup()

    def records(self):
        for h in logging.getLogger().handlers:
            h.flush()
        with open(self.log_file, encoding="utf-8") as f:
            return [json.loads(line) for line in f]  # every line is whole JSON

    def doc(self):
        with open(self.status_file, encoding="utf-8") as f:
            return json.load(f)

    def stages(self):
        return {s["id"]: s for s in self.doc()["stages"]}


class LogTest(Base):
    def test_records(self):
        with ag.stage("one", "First"):
            self.log.warning("n=%d", 3, extra={"k": [1, 2]})
            try:
                raise ValueError("bad")
            except ValueError:
                self.log.exception("caught")
            self.log.info("elsewhere", extra={"stage": "two"})
        logging.getLogger().setLevel(ag.TRACE)
        logging.getLogger("lib").log(ag.TRACE, "outside")
        r = self.records()
        self.assertEqual(r[0]["severity_text"], "WARN")
        self.assertEqual(r[0]["body"], "n=3")
        self.assertEqual(r[0]["stage"], "one")
        self.assertEqual(r[0]["attributes"], {"k": [1, 2], "logger": "t"})
        self.assertRegex(r[0]["time"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}Z$")
        self.assertEqual(r[1]["severity_text"], "ERROR")
        self.assertEqual(r[1]["attributes"]["exception.type"], "ValueError")
        self.assertIn("Traceback", r[1]["attributes"]["exception.stacktrace"])
        self.assertEqual(r[2]["stage"], "two")
        self.assertEqual((r[3]["severity_text"], r[3].get("stage")), ("TRACE", None))
        self.assertEqual(r[3]["attributes"], {"logger": "lib"})

    def test_severities(self):
        logging.getLogger().setLevel(ag.TRACE)
        for level in (
            ag.TRACE,
            logging.DEBUG,
            logging.INFO,
            logging.WARNING,
            logging.ERROR,
            logging.CRITICAL,
        ):
            self.log.log(level, "x")
        self.assertEqual(
            [r["severity_text"] for r in self.records()],
            ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"],
        )

    def test_unicode_and_newlines(self):
        self.log.info("caf\u00e9\nline two \udcff", extra={"path": "/tmp/\udcfe"})
        (r,) = self.records()
        self.assertTrue(r["body"].startswith("caf\u00e9\nline two "))

    def test_stop_while_logging(self):
        real_write = os.write
        sent = []

        def write(fd, data):
            if sent:
                return real_write(fd, data)
            n = real_write(fd, bytes(data[:5]))  # half the line, then the signal
            sent.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
            return n

        with mock.patch.object(aglog_module.os, "write", write), self.assertRaises(ag.Stopped):
            self.log.info("a whole line")
        self.assertEqual([r["body"] for r in self.records()], ["a whole line"])


class StatusTest(Base):
    def test_lifecycle(self):
        self.assertEqual(ag.current_stage(), None)
        ag.stage_start("one", "First")
        self.assertEqual(ag.current_stage(), "one")
        ag.stage_progress("one", "40%")
        self.assertEqual(self.stages()["one"]["progress"], 0.4)
        ag.stage_end("one")
        ag.stage_skip("two", "dry run")
        ag.stage_message("three", "added")
        ag.set_message("Done")
        ag.set_progress(1)
        doc = self.doc()
        self.assertEqual(doc["schema_version"], 1)
        self.assertEqual((doc["message"], doc["progress"]), ("Done", 1.0))
        st = self.stages()
        self.assertEqual(list(st), ["one", "two", "three"])
        self.assertEqual((st["one"]["state"], st["one"]["name"]), ("SUCCESS", "First"))
        self.assertNotIn("progress", st["one"])
        self.assertIn("ended_at", st["one"])
        self.assertEqual((st["two"]["state"], st["two"]["message"]), ("SKIPPED", "dry run"))
        self.assertEqual(st["three"]["state"], "PENDING")
        self.assertEqual(ag.current_stage(), None)

    def test_current_is_the_last_started(self):
        ag.stage_start("one")
        ag.stage_start("two")
        self.assertEqual(ag.current_stage(), "two")
        ag.stage_end("two")
        self.assertEqual(ag.current_stage(), "one")

    def test_bad_arguments(self):
        for call in (
            lambda: ag.stage_start("-x"),
            lambda: ag.stage_end("one", "DONE"),
            lambda: ag.set_progress(2),
            lambda: ag.stage_progress("one", "120%"),
        ):
            with self.assertRaises(ValueError):
                call()
        self.assertFalse(os.path.exists(self.status_file))

    def test_keeps_changes_of_others(self):
        ag.stage_start("one")
        doc = self.doc()
        doc["custom"] = {"a": 1}
        doc["stages"][0]["extra"] = "kept"
        doc["stages"].append(
            {"id": "other", "state": "RUNNING", "started_at": "2999-01-01T00:00:00.000000Z"}
        )
        with open(self.status_file, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        self.assertEqual(ag.current_stage(), "other")  # written by another process
        ag.stage_end("one")
        doc = self.doc()
        self.assertEqual(doc["custom"], {"a": 1})
        self.assertEqual(self.stages()["one"]["extra"], "kept")
        self.assertEqual(self.stages()["other"]["state"], "RUNNING")

    def test_concurrent_processes(self):
        script = textwrap.dedent("""
            import sys
            sys.path.insert(0, sys.argv[1])
            import admingui as ag
            for i in range(25):
                ag.stage_start("p%s-%d" % (sys.argv[2], i))
        """)
        procs = [subprocess.Popen([sys.executable, "-c", script, SRC, str(n)]) for n in range(4)]
        for p in procs:
            self.assertEqual(p.wait(), 0)
        self.assertEqual(len(self.stages()), 2 + 100)
        self.assertEqual(os.listdir(self.dir).count("status.json"), 1)
        self.assertEqual([n for n in os.listdir(self.dir) if n.endswith(".tmp")], [])


class StageTest(Base):
    def test_exception_fails_stage(self):
        with self.assertRaises(KeyError), ag.stage("one"):
            raise KeyError("x")
        st = self.stages()["one"]
        self.assertEqual((st["state"], st["message"]), ("FAILED", "KeyError: 'x'"))

    def test_block_ends_its_stage(self):
        with ag.stage("one"):
            ag.stage_skip("one", "nothing to do")
        self.assertEqual(self.stages()["one"]["state"], "SKIPPED")

    def test_stop_while_a_stage_starts(self):
        real = status_module.os.replace
        sent = []

        def replace(*args):
            real(*args)
            if not sent:
                sent.append(1)
                os.kill(os.getpid(), signal.SIGTERM)

        def action():
            with ag.stage("one"):
                self.fail("the block ran")

        with (
            mock.patch.object(status_module.os, "replace", replace),
            self.assertRaises(ag.Stopped) as cm,
        ):
            action()
        self.assertEqual(cm.exception.code, 143)
        st = self.stages()["one"]
        self.assertEqual((st["state"], st.get("message")), ("FAILED", "stopped"))
        self.assertIn("Stopped", [r["body"] for r in self.records()])

    def test_stop_while_a_stage_ends(self):
        # A Stop between the end of the block and the stage's SUCCESS: FAILED, not RUNNING.
        real = status_module.Status.stage_state
        sent = []

        def stage_state(st, sid):
            if not sent:
                sent.append(1)
                os.kill(os.getpid(), signal.SIGTERM)
            return real(st, sid)

        with (
            mock.patch.object(status_module.Status, "stage_state", stage_state),
            self.assertRaises(ag.Stopped),
        ):
            with ag.stage("one"):
                pass
        self.assertTrue(sent)
        st = self.stages()["one"]
        self.assertEqual((st["state"], st.get("message")), ("FAILED", "stopped"))

    def test_stopped_fails_stages_left_running(self):
        # A Stop that escapes stage() blocks: the stages this process started and left
        # RUNNING end FAILED when it exits.
        ag.stage_start("one")
        ag.stage_start("two")
        ag.stage_end("two")
        with self.assertRaises(ag.Stopped):
            os.kill(os.getpid(), signal.SIGTERM)
        stages_module.fail_on_stop()
        st = self.stages()
        self.assertEqual((st["one"]["state"], st["one"].get("message")), ("FAILED", "stopped"))
        self.assertEqual(st["two"]["state"], "SUCCESS")

    def test_no_stop_leaves_stages(self):
        ag.stage_start("one")
        stages_module.fail_on_stop()
        self.assertEqual(self.stages()["one"]["state"], "RUNNING")

    def test_die(self):
        with self.assertRaises(SystemExit) as cm:
            with ag.stage("one"):
                ag.die("cannot continue", 3)
        self.assertEqual(cm.exception.code, 3)
        st = self.stages()["one"]
        self.assertEqual((st["state"], st["message"]), ("FAILED", "cannot continue"))
        r = self.records()[-1]
        self.assertEqual(
            (r["severity_text"], r["body"], r["stage"]), ("FATAL", "cannot continue", "one")
        )


class CommandTest(Base):
    def test_run_command(self):
        out = os.path.join(self.dir, "output.log")
        with ag.stage("one"):
            res = ag.run_command(["sh", "-c", "echo out one; echo err one >&2; exit 3"], output=out)
        self.assertEqual((res.returncode, res.stdout_lines, res.stderr_lines), (3, 1, 1))
        got = sorted(
            (r["severity_text"], r["body"], r["stage"], r["attributes"]["stream"])
            for r in self.records()
        )
        self.assertEqual(
            got, [("INFO", "out one", "one", "stdout"), ("WARN", "err one", "one", "stderr")]
        )
        with open(out, encoding="utf-8") as f:
            self.assertEqual(sorted(f.read().splitlines()), ["err one", "out one"])

    def test_killed(self):
        res = ag.run_command(["sh", "-c", "kill -9 $$"])
        self.assertEqual(res.returncode, 137)


class OutsideTest(Base):
    environ = {"ADMINGUI_LOG_FILE": "", "ADMINGUI_STATUS_FILE": ""}

    def test_outside_admingui(self):
        stream = logging.getLogger().handlers[0]
        with mock.patch.object(stream, "stream", new=_Buffer()) as buf:
            with ag.stage("one"):
                self.log.info("plain", extra={"k": "v"})
            ag.set_progress("50%")
        self.assertRegex(buf.text, r"^\d\d:\d\d:\d\d\.\d{3} INFO  \[one\] plain k=v\n$")
        self.assertEqual(os.listdir(self.dir), [])
        self.assertEqual(status_module.default().read()["stages"][0]["state"], "SUCCESS")


class _Buffer:
    def __init__(self):
        self.text = ""

    def write(self, s):
        self.text += s

    def flush(self):
        pass


if __name__ == "__main__":
    unittest.main()
