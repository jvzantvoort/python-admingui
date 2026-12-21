# python-admingui

Log records and status for [admingui](https://github.com/jvzantvoort/admingui) tasks
written in Python. It connects Python's standard `logging` module to admingui's log,
and keeps the run's stages, message and progress. It needs only the standard library,
Python 3.9 or later, and Linux.

## Installing

```
pip install git+https://github.com/jvzantvoort/python-admingui@v0.1.0
```

Or copy `src/admingui/` into your task's folder: a task's folder is its working
directory, so `import admingui` finds it there.

## Example

`task.yaml`:

```yaml
name: Disk usage report
command: exec python3 report.py
env:
  - PYTHONDONTWRITEBYTECODE=1   # no __pycache__ in the task folder
stages:
  - { id: scan,  name: Scan }
  - { id: write, name: Write the report }
parameters:
  - { name: TARGET, label: Folder, type: path, default: /usr/share/doc }
```

`report.py`:

```python
import os
import admingui as ag

log = ag.setup()  # from now on, every logger writes to admingui's log
target = os.environ["TARGET"]
artifacts = os.environ.get("ADMINGUI_ARTIFACT_DIR", ".")

with ag.stage("scan"):
    # Each line du prints becomes a log record.
    result = ag.run_command(["du", "-sh", target])
    if result.returncode != 0:
        ag.die(f"du failed: exit status {result.returncode}", result.returncode)

with ag.stage("write"):
    path = os.path.join(artifacts, "report.txt")
    with open(path, "w") as f:
        f.write("done\n")
    log.info("Report written", extra={"path": path})

ag.set_message("Report ready")
ag.set_progress(1)
```

## What it offers

| | |
|---|---|
| `log = ag.setup()` | sends all logging to admingui and returns a logger named after the task |
| `log.info("…", extra={"key": value})` | a log record; `extra` keys become its attributes |
| `log.exception("…")` | an ERROR record with the exception's type, message and stack trace |
| `with ag.stage(id, name):` | a stage: SUCCESS when the block ends, FAILED if it raises |
| `ag.stage_start`, `ag.stage_end`, `ag.stage_skip`, `ag.stage_message`, `ag.stage_progress` | change a stage |
| `ag.current_stage()` | the stage log records are tagged with |
| `ag.set_message`, `ag.set_progress` | the run's overall message and progress (0 to 1, or "40%") |
| `ag.run_command(argv, …)` | runs a command and logs each line: stdout as INFO, stderr as WARN |
| `ag.die(message, status)` | a FATAL record, fail the current stage, exit |

Levels map to admingui's severities: DEBUG, INFO, WARNING (WARN), ERROR and CRITICAL
(FATAL), plus `ag.TRACE` below DEBUG. Loggers of the libraries your task uses write to
admingui's log too. Uncaught exceptions are logged with their stack trace and fail the
current stage. Log records are tagged with the stage started last that is still
RUNNING; pass `extra={"stage": "id"}` to tag one yourself.

`run_command` does not use a shell: pass `["sh", "-c", "…"]` for pipes or redirection.
With `output="file.log"` it also writes the lines to a file.

## How it works

Log records are appended to `$ADMINGUI_LOG_FILE`, one JSON object a line, each with a
single write. The status lives only in `$ADMINGUI_STATUS_FILE`: every change reads the
file, changes it and renames a new one into place while holding a lock on its
directory. Other processes of the task that do the same, such as shell scripts using
admingui's bash library, see each other's changes, and fields the package does not know
are kept. The formats are in admingui's task contract (`admingui contract`).

The package is split by concern:

| Module | |
|---|---|
| `admingui.log` | formatters and handlers for the `logging` module |
| `admingui.status` | the status file, and the run's message and progress |
| `admingui.stages` | stage changes and the `stage()` block |
| `admingui.command` | `run_command` |
| `admingui.stop` | SIGTERM as the `Stopped` exception |
| `admingui.task` | `setup()` and `die()` |

## Handling Stop

**Stop** sends SIGTERM, which raises `ag.Stopped` in the main thread, so `with
ag.stage(...)` blocks end FAILED, `finally` clauses run, and the task exits with status
143. A Stop that arrives while a log line or the status is being written waits until the
write is done. Pass `handle_stop=False` to `setup()` to handle SIGTERM yourself.

## Trying a script by hand

Outside admingui (no `$ADMINGUI_LOG_FILE`), log lines are printed on stderr and the
status is kept in memory:

```
TARGET=/tmp python3 report.py
```

## Development

```
python3 -m unittest discover -s tests
ruff check
```
