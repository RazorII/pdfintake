#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""bench_conditions.py: the conditions a benchmark ran under, recorded the same way in every RazorII tool.

https://github.com/RazorII/bench-conditions. Copyright (c) 2026 RazorII, MIT licence.

A timed figure says little without the machine it ran on and the state that machine was in: how hot the chip was,
whether the fans were already spinning, what else was running, whether it was on battery. This records all of that
around a run and returns one `conditions` block for the run file, plus a time series. The repo above holds the
canonical copy; each tool vendors a tagged version byte for byte into scripts/, and the block names that version
(recorder_version). Stdlib only, Python 3.9 or newer; made for macOS on Apple silicon, and elsewhere it records what
it can and says what it couldn't.

    bench_conditions.py machine                        the machine and its setup, as JSON
    bench_conditions.py gate [--wait S] [--window S] [--sensors CMD]
                                                       exit 0 once the Mac has been cool and idle for the window
    bench_conditions.py wrap --out FILE [--series CSV] [--gate S] [--idle S] [--interval S] [--sensors CMD]
                             [--sensors-label TEXT] [--ambient CMD] [--work NAME=AMOUNT]... -- COMMAND...
                                                       run COMMAND and write the conditions block to FILE
    bench_conditions.py check [--public] FILE          check a conditions block, or a run file that holds one;
                                                       --public also refuses what a published block leaves out
    bench_conditions.py public FILE [--out FILE]       reduce the block to what a published run file shows
    bench_conditions.py background [--window S]        exit 0 when none of Apple's heavy background jobs runs
    bench_conditions.py macmon [--window S]            a sensor reader built on macmon (brew install macmon, no
                                                       root): use it as --sensors "python3 bench_conditions.py macmon"

In Python:

    rec = Recorder(interval=2, sensors=CMD, sensors_label=TEXT, ambient=CMD)
                                             # also=FUNC: pids of the tool's own processes that aren't children of
                                             # this one (a server it starts detached), read on every sample
    rec.wait_until_cool(max_wait=5400)      # optional; its last window becomes the idle baseline
    rec.baseline(180)                        # or take the idle baseline without the gate
    with rec:                                # samples in threads while the run goes
        run_the_benchmark()
    block = rec.result(work={"audio_hour": 1.54}, extra={"mlx_peak_gb": 5.1})

What it reads. CPU and GPU use, load, memory, swap, memory and thermal pressure, uptime, power and the processes come
from macOS's own interfaces, without root. Die temperature, fans and system power need a reader: a command (--sensors,
or the BENCH_CONDITIONS_SENSORS environment variable) that samples for a few seconds and prints one JSON object, or a
CSV header and one row, with any of die_avg_c, die_max_c, ssd_max_c, fan_max_rpm and system_w. Without one those
fields say "not recorded" and energy isn't computed. The gate checks die_max_c, or die_avg_c when the reader gives no
maximum, and its rule says which. The ambient command prints a JSON object with room, temp_c, humidity_pct and
optionally the reading's time; {} when it has no current reading.

A run is clean when it started cool and idle (GATE), on mains power throughout, outside Low Power Mode, above scheduling
priority 20, with no other account logged in, the process list readable in every sample, no other process using
real CPU for long and none of Apple's heavy background jobs (BACKGROUND) running. Timed, energy and memory
figures are published only from clean runs.

The block keeps everything it read, for the person who ran it. A published run file holds public(block) instead: the
date with no time of day or UTC offset, other busy processes as a count and share (Apple's background families keep
their names), the room as a temperature with no room name, and no failure messages, which can carry local paths.

Exit codes: 0 fine; 1 the gate wasn't met in time, check found problems, public left something only the caller can
fix, or macmon gave no reading; 2 the command line or input is wrong, or macmon isn't installed; wrap returns the
command's own code.

The block's fields and the rule a run waits for: METHOD.md in the repo above.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import math
import os
import platform
import plistlib
import pwd
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

VERSION = "0.1.8"
SCHEMA = 1
GATE = {"die_max_c": 45.0, "fan_max_rpm": 1500.0, "pressure": 0, "cpu_pct": 8.0, "cpu_quiet_share": 0.95,
        "window_s": 180}
# The whole Mac at or under cpu_pct in cpu_quiet_share of the window's samples: a daemon's burst of a few seconds
# (Spotlight, a launchd job starting) passes, sustained load doesn't. Die, fans, pressure and load are checked in
# every sample, so a burst that warms the chip still holds the start back.


def load_limit(cores: int | None = None) -> float:
    """The idle gate's load-average limit: cores / 4.5 (4.0 on 18 cores), never below 2.5. A flat limit is too low
    for a Mac with many cores: macOS counts threads waiting on disk (a mounted disk image, a backup) in the load
    average, so it doesn't fall with the cores' headroom."""
    return round(max(2.5, (cores or os.cpu_count() or 1) / 4.5), 1)


# Apple's own background jobs that work the chip for minutes to hours, above all after a macOS update or a big import:
# Spotlight rebuilding its index, Photos analysing the library, Apple Intelligence compiling and running its on-device
# models. Photos and the model work also use the GPU and the Neural Engine, which the CPU share undercounts, and on a
# Mac with many cores one busy daemon is a few percent of the whole, so a total-CPU bar lets them through: the gate
# names them on their own. The list holds every program launchd starts for a background task Apple marks
# ResourceIntensive (/System/Library/LaunchDaemons and LaunchAgents, read on macOS 27.3). Many of those tasks wait for
# mains power and for nobody to have used the Mac for a while, which is what an unattended run looks like, so one can
# start after the gate has passed; the run then isn't clean, and the block names the job.
BACKGROUND = {
    "Spotlight indexing": ("mds", "mds_stores", "mdworker", "mdworker_shared", "mdbulkimport", "corespotlightd",
                           "hybridsearchd", "spotlightknowledged", "spotlightknowledged.updater"),
    "Photos analysis": ("mediaanalysisd", "photoanalysisd", "visualintelligenced", "photolibraryd"),
    "Apple Intelligence model work": ("ANECompilerService", "TGOnDeviceInferenceProviderService", "knowledgeconstructiond",
                                      "intelligencetasksd"),
    "App suggestions learning": ("duetexpertd",),
    "Apple analytics reporting": ("signpost_reporter",),
}
_FAMILY = {name: fam for fam, names in BACKGROUND.items() for name in names}
BACKGROUND_CPU = 10.0  # a family at or above this share of one core, on average over the window, counts as running

_GATE_REST = (f"thermal pressure nominal, CPU <= {GATE['cpu_pct']:g} % in at least "
              f"{100 * GATE['cpu_quiet_share']:g} % of samples, 1- and 5-minute load under the CPU core count / 4.5 (never under "
              f"2.5; {load_limit():g} here), no {', '.join(list(BACKGROUND)[:-1])} or {list(BACKGROUND)[-1]} "
              f"(each under {BACKGROUND_CPU:g} % of a core), for the whole window")
GATE_TEXT = "die <= 45 °C, fans idle (<= 1500 rpm), " + _GATE_REST


def _die(s: dict):
    """A sensor reading's die temperature for the gate: the hottest sensor, or the average when that's all it has."""
    return s.get("die_max_c") if s.get("die_max_c") is not None else s.get("die_avg_c")


def gate_rule(sensor_samples) -> str:
    """The gate's rule as it was applied: which die temperature it checked, and whether it checked the fans."""
    seen = {k for s in sensor_samples for k, v in s.items() if v is not None}
    if "die_max_c" in seen:
        die = "die <= %g °C" % GATE["die_max_c"]
    elif "die_avg_c" in seen:
        die = "die average <= %g °C (the reader gives no hottest-sensor reading)" % GATE["die_max_c"]
    else:
        die = "die temperature not checked (no reader gave one)"
    fans = ("fans idle (<= %g rpm)" % GATE["fan_max_rpm"] if "fan_max_rpm" in seen
            else "fans not checked (no reader gave a fan speed)")
    return f"{die}, {fans}, {_GATE_REST}"
PRESSURE = {0: "nominal", 1: "moderate", 2: "heavy", 3: "trapping", 4: "sleeping"}
ENERGY_MODE = {"0": "automatic", "1": "low power", "2": "high power"}
SENSOR_FIELDS = ("die_avg_c", "die_max_c", "ssd_max_c", "fan_max_rpm", "system_w")
BUSY_CPU = 20.0        # another process at or above this share of one core is named in the record


# A sample counts as busy when other processes together use more than this share of the whole Mac's CPU: the most
# the gate lets the whole Mac use when idle, so ordinary idle activity never counts, and in cores it scales with the
# Mac (1.44 of 18, 0.64 of 8). More than BUSY_SHARE of a run's samples busy makes the run not clean.
OTHERS_PCT = GATE["cpu_pct"]
BUSY_SHARE = 0.1


def _busy(sample: dict) -> bool:
    """Whether other processes were busy in this sample. A sample from a caller's own sampler that carries no
    others_pct falls back to whether it named a busy process."""
    if sample.get("others_pct") is not None:
        return sample["others_pct"] > OTHERS_PCT
    return bool(sample.get("busy"))


def others_rule(cores: int | None = None) -> str:
    """The busy rule as applied on a Mac with this many cores (default: this Mac's)."""
    n = cores or os.cpu_count() or 1
    return ("a sample is busy when other processes together use more than %g %% of the Mac's CPU (%.2f of %d "
            "cores); not clean above %g %% busy samples" % (OTHERS_PCT, OTHERS_PCT * n / 100, n, 100 * BUSY_SHARE))
NOT_RECORDED = "not recorded"


# --- small readers ---

def _out(argv: list[str], timeout: float = 20) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _run(cmd: str, timeout: float = 60):
    """Run a reader command given as one shell-quoted string: (stdout, why it failed or None)."""
    try:
        argv = shlex.split(cmd)
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except ValueError as e:
        return "", f"can't split {cmd!r}: {e}"
    except (OSError, subprocess.SubprocessError) as e:
        return "", f"{cmd!r}: {e.__class__.__name__}: {e}"
    if p.returncode:
        return p.stdout, f"{cmd!r} exited {p.returncode}: {p.stderr.strip()[-200:]}"
    return p.stdout, None


def _sysctl(key: str) -> str:
    return _out(["/usr/sbin/sysctl", "-n", key]).strip()


def _num(x):
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if v == v and v not in (float("inf"), float("-inf")) else None


class _CpuTicks:
    """Whole-machine CPU use from the kernel's tick counters (host_statistics), differenced between calls."""

    def __init__(self):
        self.prev = None
        self.fn = None
        try:
            import ctypes
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            lib.mach_host_self.restype = ctypes.c_uint32
            self.host = lib.mach_host_self()
            self.ctypes, self.lib = ctypes, lib
            self.fn = lib.host_statistics
        except (OSError, AttributeError):
            pass

    def ticks(self):
        if self.fn is None:
            return None
        info = (self.ctypes.c_uint32 * 4)()
        count = self.ctypes.c_uint32(4)
        if self.fn(self.host, 3, self.ctypes.byref(info), self.ctypes.byref(count)) != 0:   # HOST_CPU_LOAD_INFO
            return None
        return tuple(int(x) for x in info)            # user, system, idle, nice

    def pct(self):
        now = self.ticks()
        prev, self.prev = self.prev, now
        if now is None or prev is None:
            return None
        d = [a - b for a, b in zip(now, prev)]
        total = sum(d)
        return round(100.0 * (total - d[2]) / total, 1) if total > 0 else None


def gpu_pct():
    raw = _out(["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "IOAccelerator", "-a"])
    if not raw:
        return None
    try:
        items = plistlib.loads(raw.encode())
    except Exception:
        return None
    vals = [_num((i.get("PerformanceStatistics") or {}).get("Device Utilization %")) for i in items or []]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def thermal_pressure():
    m = re.search(r"(\d+)\s*$", _out(["/usr/bin/notifyutil", "-g", "com.apple.system.thermalpressurelevel"]))
    return int(m.group(1)) if m else None


def memory():
    """free and compressed GB, swap used GB and the kernel's memory pressure level (1 normal, 2 warning, 4 critical)."""
    vm = _out(["/usr/bin/vm_stat"])
    page = re.search(r"page size of (\d+) bytes", vm)
    pages = {k.strip(): int(v) for k, v in re.findall(r"^([^:\n]+):\s+(\d+)\.", vm, re.M)}
    gb = (lambda n: round(n * int(page.group(1)) / 2**30, 2)) if page else (lambda n: None)
    swap = re.search(r"used = ([\d.]+)([MG])", _sysctl("vm.swapusage"))
    level = _sysctl("kern.memorystatus_vm_pressure_level")
    return {"free_gb": gb(pages.get("Pages free", 0) + pages.get("Pages speculative", 0)) if pages else None,
            "compressed_gb": gb(pages.get("Pages occupied by compressor", 0)) if pages else None,
            "swap_used_gb": round(float(swap.group(1)) / (1024 if swap.group(2) == "M" else 1), 2) if swap else None,
            "pressure": int(level) if level.isdigit() else None}


# ps always lists at least itself and launchd, so an empty list means it couldn't run: it is setuid, and a sandbox
# (sandbox-exec, even a profile that only denies the network) refuses to start a setuid program.
PS_UNREADABLE = ("/bin/ps listed no processes (a sandbox refuses to start it), so other processes, Apple's "
                 "background jobs and the tool's memory can't be read")


def _ps_rows() -> list:
    """(pid, ppid, rss KB, cpu %, name) of every process; empty when ps can't run (PS_UNREADABLE)."""
    rows = []
    for line in _out(["/bin/ps", "-A", "-o", "pid=,ppid=,rss=,%cpu=,comm="]).splitlines():
        p = line.split(None, 4)
        if len(p) == 5:
            try:
                rows.append((int(p[0]), int(p[1]), int(p[2]), float(p[3]), os.path.basename(p[4].strip())))
            except ValueError:
                continue
    return rows


def background(rows: list | None = None) -> dict:
    """{family: {process name: cpu %}} of Apple's heavy background jobs using any CPU in this reading."""
    out: dict[str, dict[str, float]] = {}
    for _pid, _ppid, _rss, cpu, name in (_ps_rows() if rows is None else rows):
        fam = _FAMILY.get(name)
        if fam and cpu > 0:
            out.setdefault(fam, {})
            out[fam][name] = round(out[fam].get(name, 0.0) + cpu, 1)
    return out


def background_means(samples: list) -> dict:
    """Per family over the samples: the average share of one core, and the process that used the most."""
    n = len(samples)
    tot: dict[str, float] = {}
    per: dict[str, dict[str, float]] = {}
    for s in samples:
        for fam, procs in (s.get("background") or {}).items():
            tot[fam] = tot.get(fam, 0.0) + sum(procs.values())
            for name, cpu in procs.items():
                per.setdefault(fam, {})
                per[fam][name] = per[fam].get(name, 0.0) + cpu
    out = {}
    for fam in sorted(tot):
        top = max(per[fam], key=per[fam].get)
        out[fam] = {"avg_pct": round(tot[fam] / n, 1), "top": top, "top_avg_pct": round(per[fam][top] / n, 1)}
    return out


def background_running(samples: list) -> list[str]:
    """Why these samples count as Apple background work running (empty when they don't)."""
    return [f"{fam} running ({v['top']} {v['top_avg_pct']:g} % of a core)"
            for fam, v in background_means(samples).items() if v["avg_pct"] >= BACKGROUND_CPU]


# Interpreters, whose process name says nothing about what runs in them: a busy one is named with its script.
INTERPRETERS = re.compile(r"(Python|python[0-9.]*|node|ruby|perl[0-9.]*|sh|bash|zsh|dash|osascript)")
_OPT_VALUE = {"-W", "-X"}          # Python options whose value is the next argument


def argv_of(pid: int) -> list[str] | None:
    """A process's arguments as the kernel holds them (sysctl KERN_PROCARGS2), so a path with spaces stays one
    argument. None when they can't be read: another user's process, or a process that has ended."""
    try:
        import ctypes
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
        mib = (ctypes.c_int * 3)(1, 49, pid)                       # CTL_KERN, KERN_PROCARGS2
        size = ctypes.c_size_t(0)
        if lib.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value < 4:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if lib.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
            return None
    except (OSError, AttributeError, ValueError):
        return None
    raw = buf.raw[:size.value]
    argc = int.from_bytes(raw[:4], sys.byteorder)
    rest = raw[4:].split(b"\0", 1)[1].lstrip(b"\0") if b"\0" in raw[4:] else b""   # skip the executable path
    args = [a.decode("utf-8", "replace") for a in rest.split(b"\0")[:argc]]
    return args if len(args) == argc else None


def script_name(args: list[str] | None) -> str | None:
    """What an interpreter runs, as a file name only, never a folder: python3 -I /x/y.py → y.py, -m pkg.mod → -m
    pkg.mod, -c or -e code → -c / -e. None for no arguments or none that names a script."""
    if not args:
        return None
    it = iter(args[1:])
    for a in it:
        if a in ("-m",):
            mod = next(it, "")
            return f"-m {mod}" if mod else None
        if a in ("-c", "-e"):
            return a
        if a in _OPT_VALUE:
            next(it, None)
            continue
        if a.startswith("-"):
            continue
        return os.path.basename(a.rstrip("/")) or None
    return None


def tool_tree(root: int, rows: list, also=()) -> set:
    """The pids of root's process tree and of each tree rooted at a pid in also."""
    kids: dict[int, list[int]] = {}
    for pid, ppid, *_ in rows:
        kids.setdefault(ppid, []).append(pid)
    tree, todo = set(), [root, *also]
    while todo:
        p = todo.pop()
        if p not in tree:
            tree.add(p)
            todo += kids.get(p, [])
    return tree


def _others(rows: list, tree: set) -> list:
    """Every process that is neither the tool's nor the recorder's own (this process, and the ps it runs)."""
    me = os.getpid()
    return [r for r in rows if r[0] not in tree and r[0] != me and r[4] != "ps"]


def others_pct(root: int, rows: list, also=(), cores: int | None = None):
    """The share of the whole Mac's CPU that every other process used together (100 = all cores busy), from ps;
    None when ps listed nothing."""
    if not rows:
        return None
    n = cores or os.cpu_count() or 1
    return round(sum(r[3] for r in _others(rows, tool_tree(root, rows, also))) / n, 1)


def processes(root: int, rows: list | None = None, also=(), argv=None):
    """(resident GB of the tool's processes, [(cpu %, name)] of every other process at BUSY_CPU or above). The
    tool's processes are root's process tree and the tree of each pid in also: a server the tool starts detached
    (in a new session, so launchd adopts it) is nobody's child, and also names it. A busy interpreter is named with
    its script's file name, "Python (build.py)", so the private record says what ran; a published block keeps only
    the count. argv (default argv_of) is for tests."""
    rows = _ps_rows() if rows is None else rows
    tree = tool_tree(root, rows, also)
    rss = sum(r[2] for r in rows if r[0] in tree) * 1024 / 2**30
    busy = sorted(((r[3], r[4], r[0]) for r in _others(rows, tree) if r[3] >= BUSY_CPU), reverse=True)[:5]
    out = []
    for cpu, name, pid in busy:
        script = script_name((argv or argv_of)(pid)) if INTERPRETERS.fullmatch(name) else None
        out.append((cpu, f"{name} ({script})" if script else name))
    return round(rss, 2), out


def parse_sensors(text: str) -> dict:
    """One sensor reading: a JSON object, or a CSV header and row; keeps SENSOR_FIELDS that are numbers."""
    text = text.strip()
    if not text:
        return {}
    row = None
    try:
        obj = json.loads(text.splitlines()[-1])
        row = obj if isinstance(obj, dict) else None
    except ValueError:
        lines = text.splitlines()
        if len(lines) >= 2:
            row = next(csv.DictReader(io.StringIO(lines[-2] + "\n" + lines[-1])), None)
    out = {}
    for k in SENSOR_FIELDS:
        v = _num((row or {}).get(k))
        if v is not None:
            out[k] = v
    return out


# --- the macmon reader ---
# macmon (https://github.com/vladkens/macmon, MIT) reads the Mac's temperature sensors, fans and power without root
# and prints JSON. It gives averages of the CPU's and the GPU's sensors, not the hottest single sensor, so its
# temperature goes into die_avg_c and the gate says it checked the average.

MACMON_LABEL = ("macmon, without root: the chip's temperature as the hotter of its CPU and GPU sensor averages (no "
                "hottest-sensor reading), the fans and system power")


def macmon_path() -> str | None:
    """The macmon binary: on PATH, or where Homebrew puts it (a job started by launchd may not have it on PATH)."""
    return shutil.which("macmon") or next((p for p in ("/opt/homebrew/bin/macmon", "/usr/local/bin/macmon")
                                           if os.access(p, os.X_OK)), None)


def macmon_reading(text: str) -> dict:
    """The reader format from ``macmon pipe``'s output, one JSON sample a line: die_avg_c, the hotter of its CPU and
    GPU sensor averages, averaged over the samples; fan_max_rpm, the fastest fan in any sample (left out on a Mac
    without fans); system_w, the mean of sys_power (left out when it reads 0, as in a virtual machine). A field macmon
    gave no reading for is left out, never guessed."""
    temps, fans, watts = [], [], []
    for line in text.splitlines():
        try:
            o = json.loads(line)
        except ValueError:
            continue
        if not isinstance(o, dict):
            continue
        t = o.get("temp") if isinstance(o.get("temp"), dict) else {}
        both = [v for v in (_num(t.get("cpu_temp_avg")), _num(t.get("gpu_temp_avg"))) if v is not None]
        if both:
            temps.append(max(both))
        for f in o.get("fans") or []:
            rpm = _num(f.get("rpm")) if isinstance(f, dict) else None
            if rpm is not None:
                fans.append(rpm)
        w = _num(o.get("sys_power"))
        if w is not None and w > 0:
            watts.append(w)
    out = {}
    if temps:
        out["die_avg_c"] = round(sum(temps) / len(temps), 1)
    if fans:
        out["fan_max_rpm"] = max(fans)
    if watts:
        out["system_w"] = round(sum(watts) / len(watts), 2)
    return out


def _builtin_macmon(cmd: str | None) -> bool:
    """Whether a --sensors command is this file's own macmon reader."""
    try:
        argv = shlex.split(cmd or "")
    except ValueError:
        return False
    return any(os.path.basename(a) == "bench_conditions.py" and argv[i + 1:i + 2] == ["macmon"]
               for i, a in enumerate(argv))


# --- the machine and its setup ---

def machine(path: str = ".") -> dict:
    cores = {}
    for i in range(int(_sysctl("hw.nperflevels") or 0)):
        n = _sysctl(f"hw.perflevel{i}.physicalcpu")
        cores[_sysctl(f"hw.perflevel{i}.name") or f"level {i}"] = int(n) if n.isdigit() else None
    gpu = re.search(r'"gpu-core-count" = (\d+)', _out(["/usr/sbin/ioreg", "-r", "-d", "1", "-c", "AGXAccelerator"]))
    name = ""
    try:
        hw = json.loads(_out(["/usr/sbin/system_profiler", "-json", "SPHardwareDataType"], timeout=40) or "{}")
        name = (hw.get("SPHardwareDataType") or [{}])[0].get("machine_name", "")
    except ValueError:
        pass
    mem = _sysctl("hw.memsize")
    vers = (_out(["/usr/bin/sw_vers", "-productVersion"]).strip(), _out(["/usr/bin/sw_vers", "-buildVersion"]).strip())
    try:
        free = round(shutil.disk_usage(path).free / 1e9, 1)
    except OSError:
        free = None
    return {"model": _sysctl("hw.model") or platform.machine(), "name": name,
            "chip": _sysctl("machdep.cpu.brand_string") or platform.processor(),
            "cpu_cores": cores or {"all": os.cpu_count()}, "gpu_cores": int(gpu.group(1)) if gpu else None,
            "memory_gb": round(int(mem) / 2**30) if mem.isdigit() else None,
            "os": f"macOS {vers[0]} ({vers[1]})" if vers[0] else platform.platform(), "disk_free_gb": free}


# At or below this scheduling priority macOS keeps multi-threaded work on the smaller cores, so a parallel workload
# runs slower than from Terminal (priority 31) while a single thread can run as fast. launchd runs a job with no
# ProcessType at 20 (the utility class). The run's command inherits the recorder's.
LOW_PRIORITY = 20


def priority(pid: int | None = None) -> int | None:
    """The scheduling priority ``ps`` shows for ``pid`` (this process by default): 31 for an ordinary process."""
    p = _out(["/bin/ps", "-o", "pri=", "-p", str(pid or os.getpid())]).strip()
    return int(p) if p.isdigit() else None


def power_source() -> str | None:
    """"AC" or "battery", as ``pmset -g batt`` says the Mac is drawing power right now; None when it can't tell.
    Read in every sample, so a charger pulled for a few minutes during a run shows, not only at the end."""
    first = _out(["/usr/bin/pmset", "-g", "batt"]).split("\n", 1)[0]
    return "AC" if "AC Power" in first else "battery" if "Battery Power" in first else None


def other_accounts(me: str | None = None) -> int | None:
    """How many other accounts are logged in, at the Mac or in a terminal, as ``who`` lists them. Another logged-in
    account holds memory and can run short bursts the busy-process check misses. An account that isn't logged in
    doesn't count, although macOS keeps a few background processes running for every account. A count, never a
    name. Under sudo the account that ran sudo is this one. None when who can't be run."""
    if me is None:
        me = (os.environ.get("SUDO_USER") if os.getuid() == 0 and os.environ.get("SUDO_USER")
              else pwd.getpwuid(os.getuid()).pw_name)
    out, err = _run("/usr/bin/who", timeout=20)
    if err:
        return None
    return len({line.split()[0] for line in out.splitlines() if line.strip()} - {me})


def setup() -> dict:
    batt = _out(["/usr/bin/pmset", "-g", "batt"])
    pm = dict(re.findall(r"^\s*(\w+)\s+(\S+)\s*$", _out(["/usr/bin/pmset", "-g"]), re.M))
    charge = re.search(r"(\d+)%;\s*([\w ]+?);", batt)
    lid = re.search(r'"AppleClamshellState" = (Yes|No)', _out(["/usr/sbin/ioreg", "-r", "-k", "AppleClamshellState",
                                                             "-d", "1"]))
    boot = re.search(r"\{ sec = (\d+)", _sysctl("kern.boottime"))
    try:
        nice = os.getpriority(os.PRIO_PROCESS, 0)
    except OSError:
        nice = None
    return {"power": "AC" if "AC Power" in batt else ("battery" if "Battery Power" in batt else None),
            "battery_pct": int(charge.group(1)) if charge else None,
            "battery_state": charge.group(2).strip() if charge else None,
            "energy_mode": ENERGY_MODE.get(pm.get("powermode", ""), pm.get("powermode")),
            "low_power_mode": (pm["lowpowermode"] == "1" if "lowpowermode" in pm
                               else pm["powermode"] == "1" if "powermode" in pm else None),
            "lid": {"Yes": "closed", "No": "open"}.get(lid.group(1)) if lid else None,
            "nice": nice, "priority": priority(), "other_accounts": other_accounts(),
            "python": platform.python_version(),
            "uptime_h": round((time.time() - int(boot.group(1))) / 3600, 1) if boot else None}


# --- statistics ---

def stats(xs, digits: int = 1):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return NOT_RECORDED
    p95 = xs[max(0, math.ceil(0.95 * len(xs)) - 1)]   # nearest rank
    return {"avg": round(sum(xs) / len(xs), digits), "max": round(xs[-1], digits), "p95": round(p95, digits)}


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


# --- the recorder ---

class Recorder:
    def __init__(self, interval: float = 2.0, sensors: str | None = None, sensors_label: str | None = None,
                 ambient: str | None = None, root: int | None = None, series: str | None = None,
                 sample=None, read_sensors=None, read_ambient=None, clock=time.time, also=None):
        self.interval = interval
        self.sensors = sensors if sensors is not None else os.environ.get("BENCH_CONDITIONS_SENSORS") or None
        self.sensors_label = sensors_label or (MACMON_LABEL if _builtin_macmon(self.sensors) else
                                               "the command " + repr(self.sensors) if self.sensors else NOT_RECORDED)
        self.ambient_cmd = ambient
        self.root = root or os.getpid()
        # A function with no arguments that returns the pids of the tool's own processes outside root's tree (a
        # detached server); called on every OS sample, so a server that starts or restarts mid-run is followed.
        self.also = also
        self.series = series
        self.clock = clock
        self._cpu = _CpuTicks()
        self._sample = sample or self._sample_os
        self._read_sensors = read_sensors or (self._sensor_cmd if self.sensors else None)
        self._read_ambient = read_ambient or (self._ambient_cmd if ambient else None)
        self.gate = None
        self.idle: list[dict] = []
        self.idle_sensors: list[dict] = []
        self.samples: list[dict] = []
        self.sensor_samples: list[dict] = []
        self.start = self.end = None
        self.ambient = {}
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.failures = {"sensors": 0, "ambient": 0}
        self.last_failure = {}

    # one reading of each kind
    def _also(self, rows: list):
        """(the pids also gives that are running, how many) or ((), None) when the function failed."""
        try:
            pids = {int(p) for p in (self.also() or ())}
        except Exception:  # the caller's function: a failure is counted, never fatal to the run
            return (), None
        running = pids & {r[0] for r in rows}
        return tuple(running), len(running)

    def _sample_os(self) -> dict:
        rows = _ps_rows()
        extra, counted = self._also(rows) if self.also else ((), None)
        rss, busy = processes(self.root, rows, extra)
        others = others_pct(self.root, rows, extra)
        mem = memory()
        out = {"t": self.clock(), "cpu_pct": self._cpu.pct(), "gpu_pct": gpu_pct(), "load1": os.getloadavg()[0],
               "load5": os.getloadavg()[1], "pressure": thermal_pressure(), "tool_rss_gb": rss,
               "free_gb": mem["free_gb"], "swap_used_gb": mem["swap_used_gb"], "mem_pressure": mem["pressure"],
               "others_max_cpu": busy[0][0] if busy else 0.0, "others_pct": others,
               "busy": [f"{n} {c:.0f}%" for c, n in busy],
               "background": background(rows), "processes_read": bool(rows), "power": power_source()}
        if self.also:
            out["extra_roots"] = counted
        return out

    def _fail(self, kind: str, why: str) -> dict:
        self.failures[kind] += 1
        self.last_failure[kind] = why
        return {}

    def _sensor_cmd(self) -> dict:
        out, err = _run(self.sensors)
        got = parse_sensors(out)
        return got or self._fail("sensors", err or f"{self.sensors!r} printed none of {', '.join(SENSOR_FIELDS)}")

    def _ambient_cmd(self) -> dict:
        out, err = _run(self.ambient_cmd)
        try:
            v = json.loads(out or "{}")
        except ValueError:
            v = None
        if err or not isinstance(v, dict):
            return self._fail("ambient", err or f"{self.ambient_cmd!r} printed no JSON object")
        return {k: v[k] for k in ("room", "temp_c", "humidity_pct", "time") if k in v}

    def probe(self) -> list[str]:
        """Read each reader command once; why each one gave nothing (an empty list when both work). An ambient
        command that prints {} has no current reading, which isn't a fault."""
        why = []
        if self._sample == self._sample_os and not _ps_rows():
            why.append("processes: " + PS_UNREADABLE)
        if self.sensors and not self._sensor_cmd():
            why.append("sensors: " + self.last_failure["sensors"])
        if self.ambient_cmd:
            before = self.failures["ambient"]
            self._ambient_cmd()
            if self.failures["ambient"] > before:
                why.append("ambient: " + self.last_failure["ambient"])
        self.failures = {"sensors": 0, "ambient": 0}
        self.last_failure = {}
        return why

    # loops
    def _loop(self, into: list, read, pace: float):
        while not self._stop.is_set():
            t0 = self.clock()
            r = read()
            if r:
                r.setdefault("t", self.clock())
                into.append(r)
            # a reader that came back empty waits a full interval, so a broken command can't spin
            self._stop.wait(max(0.0, (pace if r else self.interval) - (self.clock() - t0)))

    def _collect(self, seconds: float):
        """Sample for `seconds` in the calling thread (OS readings) and a helper thread (sensors)."""
        os_s, sen = [], []
        stop = threading.Event()
        th = None
        if self._read_sensors:
            def run():
                while not stop.is_set():
                    r = self._read_sensors()
                    if r:
                        r["t"] = self.clock()
                        sen.append(r)
                    else:
                        stop.wait(self.interval)
            th = threading.Thread(target=run, daemon=True)
            th.start()
        self._cpu.pct()
        end = self.clock() + seconds
        while True:
            t0 = self.clock()
            os_s.append(self._sample())
            if self.clock() >= end:
                break
            time.sleep(max(0.0, min(self.interval - (self.clock() - t0), end - self.clock())))
        stop.set()
        if th:
            th.join(timeout=90)
        return os_s, sen

    @staticmethod
    def _cool(os_s, sen) -> list[str]:
        """What keeps these readings from counting as cool and idle (empty when they do)."""
        why = []
        cpu = [s.get("cpu_pct") or 0 for s in os_s[1:]]
        over = sum(1 for c in cpu if c > GATE["cpu_pct"])
        if over > (1 - GATE["cpu_quiet_share"]) * len(cpu):
            why.append("CPU above %g %% in %d of %d samples (at most %g %% may be)"
                       % (GATE["cpu_pct"], over, len(cpu), round(100 * (1 - GATE["cpu_quiet_share"]))))
        if any(max(s.get("load1") or 0, s.get("load5") or 0) >= load_limit() for s in os_s):
            why.append("load at or above %g" % load_limit())
        if any((s.get("pressure") or 0) > GATE["pressure"] for s in os_s):
            why.append("thermal pressure above nominal")
        if sen:
            if any((_die(s) or 0) > GATE["die_max_c"] for s in sen):
                why.append("die above %g °C" % GATE["die_max_c"])
            if any((s.get("fan_max_rpm") or 0) > GATE["fan_max_rpm"] for s in sen):
                why.append("fans above idle")
        why += background_running(os_s)
        if any(s.get("processes_read") is False for s in os_s):
            why.append("process list unreadable")
        if any(s.get("power") == "battery" for s in os_s):
            why.append("on battery")
        return why

    def wait_until_cool(self, max_wait: float = 5400, window: float = GATE["window_s"]) -> bool:
        """Watch the Mac in windows until one whole window is cool and idle, or max_wait passes. The last window
        becomes the idle baseline either way."""
        t0 = self.clock()
        while True:
            os_s, sen = self._collect(window)
            why = self._cool(os_s, sen)
            waited = self.clock() - t0
            if not why or waited >= max_wait:
                self.idle, self.idle_sensors = os_s, sen
                self.gate = {"rule": gate_rule(sen), "met": not why, "waited_s": round(waited), "why_not": why}
                return not why

    def baseline(self, seconds: float = GATE["window_s"]):
        self.idle, self.idle_sensors = self._collect(seconds)

    def __enter__(self):
        self.ambient["start"] = self._read_ambient() if self._read_ambient else None
        self.start = self.clock()
        self._cpu.pct()
        self._stop.clear()
        self._threads = [threading.Thread(target=self._loop, args=(self.samples, self._sample, self.interval),
                                          daemon=True)]
        if self._read_sensors:
            self._threads.append(threading.Thread(target=self._loop, args=(self.sensor_samples, self._read_sensors,
                                                                           0), daemon=True))
        for th in self._threads:
            th.start()
        return self

    def __exit__(self, *exc):
        self.end = self.clock()
        self._stop.set()
        for th in self._threads:
            th.join(timeout=90)
        self.ambient["end"] = self._read_ambient() if self._read_ambient else None
        if self.series:
            self.write_series(self.series)
        return False

    # results
    def write_series(self, path: str):
        cols = ["t", "kind", "cpu_pct", "gpu_pct", "load1", "pressure", "tool_rss_gb", "free_gb", "swap_used_gb",
                "mem_pressure", "others_max_cpu", "others_pct", *SENSOR_FIELDS]
        rows = [dict(s, kind="os") for s in self.samples] + [dict(s, kind="sensors") for s in self.sensor_samples]
        with open(path, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for r in sorted(rows, key=lambda r: r["t"]):
                w.writerow(dict(r, t=round(r["t"] - (self.start or r["t"]), 1)))

    def _summary(self, os_s, sen, seconds):
        die = stats(s.get("die_max_c") for s in sen) if sen else NOT_RECORDED
        out = {"seconds": round(seconds, 1), "samples": len(os_s), "sensor_samples": len(sen),
               "cpu_pct": stats(s.get("cpu_pct") for s in os_s[1:]), "gpu_pct": stats(s.get("gpu_pct") for s in os_s),
               "load": stats((s.get("load1") for s in os_s), 2),
               "die_max_c": die, "die_avg_c": stats(s.get("die_avg_c") for s in sen) if sen else NOT_RECORDED,
               "ssd_max_c": stats(s.get("ssd_max_c") for s in sen) if sen else NOT_RECORDED,
               "fan_rpm": stats((s.get("fan_max_rpm") for s in sen), 0) if sen else NOT_RECORDED,
               "system_w": stats(s.get("system_w") for s in sen) if sen else NOT_RECORDED}
        ps = [s.get("pressure") for s in os_s if s.get("pressure") is not None]
        out["thermal_pressure"] = {"max": PRESSURE.get(max(ps), str(max(ps))) if ps else NOT_RECORDED,
                                   "seconds_above_nominal": round(sum(1 for p in ps if p > 0) * self.interval)}
        swaps = [s.get("swap_used_gb") for s in os_s if s.get("swap_used_gb") is not None]
        mp = [s.get("mem_pressure") for s in os_s if s.get("mem_pressure") is not None]
        out["memory"] = {"tool_peak_rss_gb": max((s.get("tool_rss_gb") or 0 for s in os_s), default=None),
                         "free_min_gb": min((s["free_gb"] for s in os_s if s.get("free_gb") is not None), default=None),
                         "swap_used_gb": swaps[-1] if swaps else None,
                         "swap_growth_gb": round(max(swaps) - swaps[0], 2) if swaps else None,
                         "pressure_max": {1: "normal", 2: "warning", 4: "critical"}.get(max(mp), max(mp)) if mp else None}
        if self.also:
            # The most of the tool's extra processes running in one sample, and the samples in which the function
            # that names them failed (there the tool's figures miss them, and its CPU may count as another's).
            roots = [s["extra_roots"] for s in os_s if "extra_roots" in s]
            out["memory"]["extra_roots"] = max((n for n in roots if n is not None), default=0)
            out["memory"]["extra_roots_failed"] = sum(1 for n in roots if n is None)
        busy = [b for s in os_s for b in s.get("busy", [])]
        names = sorted({b.rsplit(" ", 1)[0] for b in busy})
        out["others"] = {"max_cpu_pct": max((s.get("others_max_cpu") or 0 for s in os_s), default=0.0),
                         "total_pct": stats(s.get("others_pct") for s in os_s),
                         "busy_share": round(sum(1 for s in os_s if _busy(s)) / len(os_s), 2) if os_s else None,
                         "rule": others_rule(),
                         "busy": names,
                         # samples in which ps listed nothing: there no other process could be seen
                         "unread_samples": sum(1 for s in os_s if s.get("processes_read") is False)}
        out["background"] = background_means(os_s)
        # samples taken on battery, and those where the power source couldn't be read (older samples have no field)
        bat = sum(1 for s in os_s if s.get("power") == "battery")
        out["power"] = {"battery_samples": bat, "battery_s": round(bat * self.interval),
                        "unread_samples": sum(1 for s in os_s if "power" in s and s["power"] is None)}
        return out

    def result(self, work: dict | None = None, extra: dict | None = None) -> dict:
        if self.start is None or self.end is None:
            raise RuntimeError("result() before the run was recorded")
        dur = self.end - self.start
        run = self._summary(self.samples, self.sensor_samples, dur)
        idle = self._summary(self.idle, self.idle_sensors, (self.idle[-1]["t"] - self.idle[0]["t"]) if self.idle
                             else 0) if self.idle else None
        w = _mean(s.get("system_w") for s in self.sensor_samples)
        w0 = _mean(s.get("system_w") for s in self.idle_sensors)
        if w is not None:
            e = {"total_wh": round(w * dur / 3600, 3),
                 "over_idle_wh": round((w - w0) * dur / 3600, 3) if w0 is not None else None, "per": {}}
            for name, amount in (work or {}).items():
                if amount:
                    e["per"][name] = {"total_wh": round(e["total_wh"] / amount, 3),
                                      "over_idle_wh": round(e["over_idle_wh"] / amount, 3)
                                      if e["over_idle_wh"] is not None else None}
            run["energy"] = e
        else:
            run["energy"] = NOT_RECORDED
        su = setup()
        not_clean = []
        if not (self.gate and self.gate["met"]):
            not_clean.append("didn't start cool and idle" if self.gate else "no cool-and-idle check at the start")
        if su["power"] != "AC":
            not_clean.append("not on mains power")
        if run["power"]["battery_samples"]:
            not_clean.append("on battery during the run (%d of %d samples, about %d s)"
                             % (run["power"]["battery_samples"], run["samples"], run["power"]["battery_s"]))
        if su["low_power_mode"] or su["energy_mode"] == "low power":
            not_clean.append("Low Power Mode")
        if su["priority"] is not None and su["priority"] <= LOW_PRIORITY:
            not_clean.append("ran at scheduling priority %d, where macOS keeps multi-threaded work on the smaller "
                             "cores (a launchd job with no ProcessType runs at 20)" % su["priority"])
        if su.get("other_accounts"):
            not_clean.append("%d other account%s logged in" % (su["other_accounts"],
                                                             " was" if su["other_accounts"] == 1 else "s were"))
        if run["others"]["unread_samples"]:
            not_clean.append("the process list couldn't be read in %d of %d samples, so other processes and Apple's "
                             "background jobs weren't checked (/bin/ps can't run, as in a sandbox)"
                             % (run["others"]["unread_samples"], run["samples"]))
        if (run["others"]["busy_share"] or 0) > BUSY_SHARE:
            n = os.cpu_count() or 1
            not_clean.append("other processes busy in %d %% of samples (together above %g %% of the Mac's CPU, "
                             "%.2f of %d cores)" % (round(100 * run["others"]["busy_share"]), OTHERS_PCT,
                                                     OTHERS_PCT * n / 100, n))
        for fam, v in run["background"].items():
            if v["avg_pct"] >= BACKGROUND_CPU:
                not_clean.append("%s ran during the run (%s, %g %% of a core on average)" % (fam, v["top"], v["avg_pct"]))
        block = {"schema": SCHEMA, "recorder": "bench_conditions.py", "recorder_version": VERSION,
                 "machine": machine(), "setup": su,
                 "start": {"time": dt.datetime.fromtimestamp(self.start).astimezone().isoformat(timespec="seconds"),
                           "gate": self.gate},
                 "idle_before": idle, "run": run,
                 "ambient": self.ambient if any(self.ambient.values()) else NOT_RECORDED,
                 "sensors": {"source": self.sensors_label, "failed_reads": self.failures["sensors"],
                             **({"last_failure": self.last_failure["sensors"]} if "sensors" in self.last_failure else {})},
                 "work": work or {}, "clean": not not_clean,
                 "not_clean": not_clean}
        if "ambient" in self.last_failure:
            block["ambient_failure"] = self.last_failure["ambient"]
        if extra:
            block["extra"] = extra
        return block


# --- checking ---

REQUIRED = {"schema": int, "machine": dict, "setup": dict, "start": dict, "run": dict, "sensors": dict,
            "clean": bool, "not_clean": list}
PUBLISHED = "reduced"
# Written without the home folders spelled out, so a vendoring tool's check for private paths passes this file.
_HOME = re.compile(r"/(?:Users|home)/[^/\s'\"]+|~/")
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _unwrap(block):
    """The block itself, from a block or a run file that holds one under "conditions"."""
    return block["conditions"] if isinstance(block, dict) and "conditions" in block and "schema" not in block else block


def public(block: dict) -> dict:
    """The block as a published run file shows it: the start date with no time of day or UTC offset; other busy
    processes as a count (busy_count, beside busy_share), while Apple's background families keep their names under
    background; the room as a temperature only, with no room name, reading time or humidity; and no failure
    messages, which can carry local paths. Marked "published": "reduced". Idempotent; the input is left unchanged."""
    out = json.loads(json.dumps(block))
    start = out.get("start")
    if isinstance(start, dict) and "time" in start:
        start["date"] = str(start.pop("time"))[:10]
    for part in ("run", "idle_before"):
        others = out[part].get("others") if isinstance(out.get(part), dict) else None
        if isinstance(others, dict) and isinstance(others.get("busy"), list):
            others["busy_count"] = len(others.pop("busy"))
    amb = out.get("ambient")
    if isinstance(amb, dict):
        for k in ("start", "end"):
            if isinstance(amb.get(k), dict):
                amb[k] = {"temp_c": amb[k]["temp_c"]} if amb[k].get("temp_c") is not None else {}
        if not any(amb.get(k) for k in ("start", "end")):
            out["ambient"] = NOT_RECORDED
    out.pop("ambient_failure", None)
    if isinstance(out.get("sensors"), dict):
        out["sensors"].pop("last_failure", None)
    out["published"] = PUBLISHED
    return out


def _strings(value, path: str = ""):
    """(dotted path, text) of every string in a JSON value."""
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _strings(v, f"{path}.{k}" if path else str(k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _strings(v, f"{path}[{i}]")


def private_fields(block) -> list[str]:
    """What a published block mustn't hold, each with why; public() removes all but a home folder path in a text
    the caller chose (a sensors label, extra), which only the caller can fix."""
    block = _unwrap(block)
    if not isinstance(block, dict):
        return []
    found = []
    start = block.get("start")
    if isinstance(start, dict):
        if "time" in start:
            found.append("start.time: a time of day and UTC offset (a published block holds start.date)")
        if "date" in start and not _DATE.fullmatch(str(start["date"])):
            found.append("start.date: not a YYYY-MM-DD date")
    for part in ("run", "idle_before"):
        others = block[part].get("others") if isinstance(block.get(part), dict) else None
        if isinstance(others, dict) and "busy" in others:
            found.append(f"{part}.others.busy: process names (a published block holds busy_count)")
    amb = block.get("ambient")
    if isinstance(amb, dict):
        for k in ("start", "end"):
            more = sorted(set(amb[k]) - {"temp_c"}) if isinstance(amb.get(k), dict) else []
            if more:
                found.append(f"ambient.{k}: {', '.join(more)} (a published block holds the temperature only)")
    if "ambient_failure" in block:
        found.append("ambient_failure: a failure message, which can carry local paths")
    if isinstance(block.get("sensors"), dict) and "last_failure" in block["sensors"]:
        found.append("sensors.last_failure: a failure message, which can carry local paths")
    found += [f"{path}: a home folder path" for path, text in _strings(block) if _HOME.search(text)]
    return found


def check(block, public: bool = False) -> list[str]:
    """Problems with a conditions block, or a run file that holds one; with public, also what a published block
    mustn't hold (private_fields)."""
    block = _unwrap(block)
    if not isinstance(block, dict):
        return ["not a JSON object"]
    errs = [f"{k}: missing or not {t.__name__}" for k, t in REQUIRED.items() if not isinstance(block.get(k), t)]
    if errs:
        return errs
    if block["schema"] != SCHEMA:
        errs.append(f"schema {block['schema']}, this checks {SCHEMA}")
    for k in ("model", "chip", "cpu_cores", "memory_gb", "os"):
        if block["machine"].get(k) in (None, "", {}):
            errs.append(f"machine.{k} empty")
    for k in ("power", "low_power_mode", "energy_mode", "priority"):
        if k not in block["setup"]:
            errs.append(f"setup.{k} missing")
    for k in ("seconds", "cpu_pct", "gpu_pct", "die_max_c", "fan_rpm", "system_w", "energy", "thermal_pressure",
              "memory", "others"):
        if k not in block["run"]:
            errs.append(f"run.{k} missing")
    if block["clean"] == bool(block["not_clean"]):
        errs.append("clean and not_clean disagree")
    if not block["sensors"].get("source"):
        errs.append("sensors.source empty")
    return errs + (private_fields(block) if public else [])


# --- the page ---

def _stat(value, unit: str) -> str:
    if not isinstance(value, dict) or value.get("avg") is None:
        return NOT_RECORDED
    return f"{value['avg']:g} {unit} on average, {value['max']:g} at most"


def table(block: dict, tool: str, per: tuple | None = None) -> str:
    """The *Test conditions* table a benchmarks page shows under a run, in Markdown. ``tool`` names whose peak
    memory it is; ``per`` = (work name, factor, words) adds the energy per unit of work, ``("pages", 100, "100
    pages")`` giving "12.3 Wh per 100 pages". Every tool's page uses this one table, so the same conditions read the
    same everywhere. It never shows the room's name, so a private block reads the same as its public() form."""
    if "conditions" in block and "schema" not in block:
        block = block["conditions"]
    m, su, run = block.get("machine") or {}, block.get("setup") or {}, block.get("run") or {}
    gate = (block.get("start") or {}).get("gate") or {}
    by_type = {k: n for k, n in (m.get("cpu_cores") or {}).items() if isinstance(n, int)}
    cores = (f"{sum(by_type.values())} CPU cores ({', '.join(f'{n} {k}' for k, n in by_type.items())})"
             if len(by_type) > 1 else f"{sum(by_type.values())} CPU cores" if by_type else None)
    mac = ", ".join(str(x) for x in (m.get("name") or m.get("model"), m.get("chip"), cores,
                                     f"{m['gpu_cores']} GPU cores" if m.get("gpu_cores") else None,
                                     f"{m['memory_gb']} GB" if m.get("memory_gb") else None, m.get("os")) if x)
    setup_ = ", ".join(str(x) for x in (
        (f"on battery for about {run['power']['battery_s']} s of the run"
         if (run.get("power") or {}).get("battery_samples")
         else {"AC": "on mains power", "battery": "on battery"}.get(su.get("power"), "power source not recorded")),
        f"Energy Mode {su['energy_mode']}" if su.get("energy_mode") else None,
        "Low Power Mode on" if su.get("low_power_mode") else None,
        f"lid {su['lid']}" if su.get("lid") else None, f"nice {su.get('nice')}",
        f"scheduling priority {su['priority']}" if su.get("priority") is not None else None) if x)
    if gate:
        start = ("yes" if gate.get("met") else "no") + (f", after waiting {gate['waited_s']} s"
                                                        if gate.get("waited_s") else "")
    else:
        start = "not checked"
    amb, room = block.get("ambient"), NOT_RECORDED
    if isinstance(amb, dict) and isinstance(amb.get("start"), dict) and amb["start"].get("temp_c") is not None:
        s0, s1 = amb["start"], amb.get("end") if isinstance(amb.get("end"), dict) else {}
        room = f"{s0['temp_c']:g} °C at the start" + (f", {s1['temp_c']:g} °C at the end"
                                                      if s1.get("temp_c") is not None else "")
    chip = _stat(run.get("die_max_c"), "°C")
    if chip == NOT_RECORDED and _stat(run.get("die_avg_c"), "°C") != NOT_RECORDED:
        chip = _stat(run.get("die_avg_c"), "°C") + " (the sensors' average: the reader gives no hottest-sensor reading)"
    power = _stat(run.get("system_w"), "W")
    energy = run.get("energy")
    if per and isinstance(energy, dict):
        name, factor, words = per
        unit = (energy.get("per") or {}).get(name)
        if isinstance(unit, dict) and unit.get("total_wh") is not None:
            power += f"; {factor * unit['total_wh']:.1f} Wh per {words}"
    mem = (run.get("memory") or {}).get("tool_peak_rss_gb") if isinstance(run.get("memory"), dict) else None
    rows = ["| Condition | |", "|---|---|", f"| The Mac | {mac or NOT_RECORDED} |", f"| Setup | {setup_} |",
            f"| Started cool and idle | {start} |", f"| The room | {room} |",
            f"| Chip temperature | {chip} |",
            f"| Fans | {_stat(run.get('fan_rpm'), 'rpm')} |", f"| System power | {power} |",
            f"| {tool}{chr(39) if tool.endswith('s') else chr(39) + 's'} peak memory | "
            f"{f'{mem:g} GB' if isinstance(mem, (int, float)) else NOT_RECORDED} |",
            f"| Sensors | {(block.get('sensors') or {}).get('source') or NOT_RECORDED} |"]
    if block.get("not_clean"):
        rows.append("| Not clean, so its timings aren't published | " + "; ".join(block["not_clean"]) + " |")
    return "\n".join(rows)


# --- command line ---

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="bench_conditions.py", description="Record the conditions a benchmark ran under.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("machine")
    g = sub.add_parser("gate")
    g.add_argument("--wait", type=float, default=5400)
    g.add_argument("--window", type=float, default=GATE["window_s"])
    g.add_argument("--sensors")
    w = sub.add_parser("wrap")
    w.add_argument("--out", required=True)
    w.add_argument("--series")
    w.add_argument("--gate", type=float, help="wait up to this many seconds for a cool, idle start")
    w.add_argument("--idle", type=float, default=GATE["window_s"], help="idle baseline seconds without --gate")
    w.add_argument("--interval", type=float, default=2.0)
    w.add_argument("--sensors")
    w.add_argument("--sensors-label")
    w.add_argument("--ambient")
    w.add_argument("--work", action="append", default=[], metavar="NAME=AMOUNT")
    w.add_argument("command", nargs=argparse.REMAINDER)
    c = sub.add_parser("check")
    c.add_argument("--public", action="store_true", help="also refuse what a published block leaves out")
    c.add_argument("file")
    pu = sub.add_parser("public", help="reduce the block in FILE to what a published run file shows")
    pu.add_argument("file")
    pu.add_argument("--out", help="write here instead of rewriting FILE")
    bg = sub.add_parser("background", help="exit 0 when none of Apple's heavy background jobs is running")
    bg.add_argument("--window", type=float, default=10.0, help="seconds to watch (default 10)")
    bg.add_argument("--interval", type=float, default=2.0)
    mm = sub.add_parser("macmon", help="print one sensor reading from macmon in the reader format")
    mm.add_argument("--window", type=float, default=3.0, help="seconds to sample, one sample a second (default 3)")
    mm.add_argument("--macmon", help="the macmon binary (default: on PATH, or where Homebrew puts it)")
    a = ap.parse_args(argv)
    if a.cmd == "machine":
        print(json.dumps({"machine": machine(), "setup": setup()}, indent=1, ensure_ascii=False))
        return 0
    if a.cmd in ("check", "public"):
        try:
            with open(a.file, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            print(f"{a.file}: {e}", file=sys.stderr)
            return 2
        if a.cmd == "check":
            errs = check(data, public=a.public)
            for e in errs:
                print(e)
            print("conditions: OK" if not errs else f"conditions: {len(errs)} problem(s)")
            return 1 if errs else 0
        block = _unwrap(data)
        if not isinstance(block, dict) or "schema" not in block:
            print(f"{a.file}: no conditions block", file=sys.stderr)
            return 2
        before, reduced = private_fields(block), public(block)
        left = private_fields(reduced)
        if block is not data:
            data["conditions"] = reduced
        with open(a.out or a.file, "w", encoding="utf-8") as f:
            json.dump(data if block is not data else reduced, f, indent=1, ensure_ascii=False)
            f.write("\n")
        for r in before:
            if r not in left:
                print("removed " + r.split(":")[0])
        for r in left:
            print("still there, fix it where it was written: " + r, file=sys.stderr)
        if not before:
            print("nothing to remove")
        return 1 if left else 0
    if a.cmd == "macmon":
        exe = a.macmon or macmon_path()
        if not exe:
            print("bench_conditions.py: macmon not found; install it (brew install macmon) or leave --sensors out",
                  file=sys.stderr)
            return 2
        argv_ = [exe, "pipe", "-s", str(max(1, round(a.window))), "-i", "1000"]
        try:
            p = subprocess.run(argv_, capture_output=True, text=True, timeout=a.window + 30)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"bench_conditions.py: {exe}: {e.__class__.__name__}: {e}", file=sys.stderr)
            return 2
        got = macmon_reading(p.stdout)
        if p.returncode or not got:
            print(f"bench_conditions.py: macmon exited {p.returncode} with no temperature, fan or power reading: "
                  f"{p.stderr.strip()[-200:]}", file=sys.stderr)
            return 1
        print(json.dumps(got))
        return 0
    if a.cmd == "background":
        samples, end = [], time.time() + max(0.0, a.window)
        while True:
            rows = _ps_rows()
            if not rows:
                print("bench_conditions.py: " + PS_UNREADABLE, file=sys.stderr)
                return 2
            samples.append({"background": background(rows)})
            if time.time() >= end:
                break
            time.sleep(max(0.0, min(a.interval, end - time.time())))
        why = background_running(samples)
        seen = background_means(samples)
        print("; ".join(why) if why else "none running" + (" (under %g %% of a core: %s)" % (BACKGROUND_CPU, ", ".join(
            f"{fam} {v['avg_pct']:g} %" for fam, v in seen.items())) if seen else ""))
        return 1 if why else 0
    if a.cmd == "gate":
        rec = Recorder(sensors=a.sensors)
        problems = rec.probe()
        if problems:
            print("bench_conditions.py: " + "; ".join(problems), file=sys.stderr)
            return 2
        ok = rec.wait_until_cool(a.wait, a.window)
        print(json.dumps(rec.gate, ensure_ascii=False))
        return 0 if ok else 1
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("wrap needs a command after --")
    work = {}
    for item in a.work:
        name, _, amount = item.partition("=")
        if _num(amount) is None or not name:
            ap.error(f"--work {item!r}: NAME=AMOUNT")
        work[name] = float(amount)
    rec = Recorder(interval=a.interval, sensors=a.sensors, sensors_label=a.sensors_label, ambient=a.ambient,
                   series=a.series)
    problems = rec.probe()
    if problems:
        for why in problems:
            print("bench_conditions.py: " + why, file=sys.stderr)
        if any(not why.startswith("processes:") for why in problems):
            print("bench_conditions.py: fix the reader command (quote paths with spaces) or leave it out",
                  file=sys.stderr)
        return 2
    if a.gate is not None:
        rec.wait_until_cool(a.gate)
    elif a.idle > 0:
        rec.baseline(a.idle)
    with rec:
        rc = subprocess.call(cmd)
    block = rec.result(work=work)
    block["command_rc"] = rc
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(block, f, indent=1, ensure_ascii=False)
    return rc


if __name__ == "__main__":
    sys.exit(main())
