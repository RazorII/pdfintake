#!/usr/bin/env python3
"""bench_history.py: a tool's benchmark history, checked and drawn.

Every RazorII plugin keeps one entry per release in docs/benchmarks/history.json.
This script checks that file against one schema, draws docs/benchmarks/history.svg
from it, and rewrites the history table in docs/benchmarks.md between two markers.
Where README.md holds the releases markers, it rewrites the table of releases there
too. Other tools measured on the same test, listed under "others", are drawn as
dashed lines and given their own rows. One canonical copy is kept outside the
plugin repos; each repo vendors it byte for byte into scripts/. Stdlib only,
Python 3.9 or newer.

    bench_history.py validate [--root DIR]
    bench_history.py render   [--root DIR] [--check]
    bench_history.py check    --version X [--root DIR]

Exit codes: 0 fine; 1 `check` found no entry for the version, or `render --check`
found the chart or a table out of date; 2 the history is malformed, a file is
missing, or the command line is wrong.

The schema, the markers and how a repo adopts this: bench-history.md beside the
canonical copy.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

SCHEMA = 1
HISTORY = os.path.join("docs", "benchmarks", "history.json")
CHART = os.path.join("docs", "benchmarks", "history.svg")
PAGE = os.path.join("docs", "benchmarks.md")
START = "<!-- bench-history:start -->"
END = "<!-- bench-history:end -->"
# The README's table of releases, written only where README.md holds both markers.
README = "README.md"
README_START = "<!-- bench-releases:start -->"
README_END = "<!-- bench-releases:end -->"
OTHERS_HEADING = "Other tools on the same test"
OTHERS_ANCHOR = "other-tools-on-the-same-test"   # GitHub's anchor for the heading above

VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
DATE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
METRIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]*$")
RUN_RE = re.compile(r"^docs/benchmarks/(?:[A-Za-z0-9][A-Za-z0-9._-]*/)*[A-Za-z0-9][A-Za-z0-9._-]*\.json$")
OTHER_VERSION_RE = re.compile(r"^(?!v\d)[0-9A-Za-z][0-9A-Za-z.+_-]*$")   # as the tool names it, no leading v
URL_RE = re.compile(r"^https://[A-Za-z0-9.-]+(?:/[^\s<>\"'`|()\[\]]*)?$")

TOP_REQUIRED = {"schema", "tool", "entries"}
TOP_KEYS = TOP_REQUIRED | {"others", "short_labels"}
RUN_KEYS = {"version", "date", "mac", "dataset", "run", "metrics", "variant"}
SKIP_KEYS = {"version", "date"}
METRIC_KEYS = {"value", "unit", "better", "label"}
OTHER_KEYS = {"tool", "date", "mac", "dataset", "run", "how", "metrics"}
OTHER_TOOL_KEYS = {"id", "name", "version", "url"}
SHORT_MAX = 16            # characters in a short label, so the README's table stays narrow

# The dataviz reference palette: categorical slots in fixed order, light and dark
# steps, validated with its validate_palette.js (adjacent pairs, both modes).
SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c", "#9085e9", "#e66767"]
INK_LIGHT = {"surface": "#fcfcfb", "primary": "#0b0b0b", "secondary": "#52514e", "muted": "#898781",
             "grid": "#e1e0d9", "axis": "#c3c2b7"}
INK_DARK = {"surface": "#1a1a19", "primary": "#f0efec", "secondary": "#c3c2b7", "muted": "#898781",
            "grid": "#2c2c2a", "axis": "#383835"}


class HistoryError(Exception):
    """The history file is malformed; carries every problem found."""

    def __init__(self, problems: List[str]):
        super().__init__("\n".join(problems))
        self.problems = problems


# ---------------------------------------------------------------- versions

def version_key(v: str) -> Tuple:
    m = VERSION_RE.match(v)
    if not m:
        raise ValueError(v)
    major, minor, patch, pre = m.groups()
    if pre is None:
        pre_key: Tuple = (1,)
    else:
        parts = []
        for p in pre.split("."):
            parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
        pre_key = (0, tuple(parts))
    return (int(major), int(minor), int(patch), pre_key)


def strip_v(v: str) -> str:
    return v[1:] if v.startswith("v") else v


# ---------------------------------------------------------------- validation

def _is_number(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def _nonempty_str(x: Any) -> bool:
    return isinstance(x, str) and x.strip() != "" and x == x.strip()


def validate_data(data: Any, root: Optional[str] = None) -> Dict[str, Any]:
    """Return the history if it is well formed, else raise HistoryError listing every problem."""
    probs: List[str] = []
    if not isinstance(data, dict):
        raise HistoryError(["history: the top level must be an object"])
    for k in sorted(set(data) - TOP_KEYS):
        probs.append("history: unknown key %r" % k)
    for k in sorted(TOP_REQUIRED - set(data)):
        probs.append("history: missing key %r" % k)
    if "schema" in data and data["schema"] != SCHEMA:
        probs.append("history.schema: must be %d, got %r" % (SCHEMA, data["schema"]))
    if "tool" in data and not (isinstance(data["tool"], str) and ID_RE.match(data["tool"])):
        probs.append("history.tool: must be the tool's lowercase name, got %r" % (data["tool"],))
    entries = data.get("entries")
    if "entries" in data and not isinstance(entries, list):
        probs.append("history.entries: must be a list")
        entries = None

    macs: Dict[str, str] = {}
    run_macs: set = set()                 # the Macs runs were made on, for other tools' results
    metric_meta: Dict[str, Tuple] = {}
    ds_metrics: Dict[Tuple, set] = {}     # (dataset id, revision) -> the metrics runs measured on it
    seen_series: Dict[Tuple, str] = {}
    kinds: Dict[str, set] = {}
    for i, e in enumerate(entries or []):
        where = "entries[%d]" % i
        if not isinstance(e, dict):
            probs.append("%s: must be an object" % where)
            continue
        ver = e.get("version")
        if not (isinstance(ver, str) and VERSION_RE.match(ver)):
            probs.append("%s.version: must be X.Y.Z (no leading v), got %r" % (where, ver))
            ver = None
        else:
            where = "entries[%d] (%s)" % (i, ver)
        date = e.get("date")
        if not (isinstance(date, str) and DATE_RE.match(date)):
            probs.append("%s.date: must be YYYY-MM-DD, got %r" % (where, date))

        skip = [k for k in ("no_run", "no_benchmark") if k in e]
        if len(skip) > 1:
            probs.append("%s: carries both no_run and no_benchmark; pick one" % where)
            continue
        if skip:
            kind = skip[0]
            for k in sorted(set(e) - SKIP_KEYS - {kind}):
                probs.append("%s: a %s entry carries only version, date and %s; unexpected %r" % (where, kind, kind, k))
            if not _nonempty_str(e[kind]):
                probs.append("%s.%s: must give the reason as text" % (where, kind))
            if ver:
                kinds.setdefault(ver, set()).add(kind)
            continue

        for k in sorted(set(e) - RUN_KEYS):
            probs.append("%s: unknown key %r" % (where, k))
        for k in ("mac", "dataset", "run", "metrics"):
            if k not in e:
                probs.append("%s: missing %r (or give no_run / no_benchmark with a reason)" % (where, k))
        mac = e.get("mac")
        mac_id = None
        if "mac" in e:
            if not (isinstance(mac, dict) and set(mac) == {"id", "description"}):
                probs.append("%s.mac: must be {\"id\", \"description\"}" % where)
            else:
                if not (isinstance(mac["id"], str) and ID_RE.match(mac["id"])):
                    probs.append("%s.mac.id: must be a short lowercase id, got %r" % (where, mac["id"]))
                elif not _nonempty_str(mac["description"]):
                    probs.append("%s.mac.description: must be text" % where)
                else:
                    mac_id = mac["id"]
                    run_macs.add(mac_id)
                    prev = macs.setdefault(mac_id, mac["description"])
                    if prev != mac["description"]:
                        probs.append("%s.mac: id %r was described as %r earlier; one id, one Mac"
                                     % (where, mac_id, prev))
        ds = e.get("dataset")
        ds_key = None
        if "dataset" in e:
            if not (isinstance(ds, dict) and set(ds) == {"id", "revision"}):
                probs.append("%s.dataset: must be {\"id\", \"revision\"}" % where)
            elif not (_nonempty_str(ds["id"]) and _nonempty_str(ds["revision"])):
                probs.append("%s.dataset: id and revision must be text" % where)
            else:
                ds_key = (ds["id"], ds["revision"])
        variant = e.get("variant")
        if "variant" in e and not (isinstance(variant, str) and ID_RE.match(variant)):
            probs.append("%s.variant: must be a short lowercase id, got %r" % (where, variant))
        run = e.get("run")
        if "run" in e:
            if not (isinstance(run, str) and RUN_RE.match(run)):
                probs.append("%s.run: must be docs/benchmarks/<name>.json, folders allowed, got %r" % (where, run))
            elif root is not None and not os.path.isfile(os.path.join(root, run)):
                probs.append("%s.run: %s does not exist" % (where, run))
        mets = e.get("metrics")
        if "metrics" in e:
            if not (isinstance(mets, dict) and mets):
                probs.append("%s.metrics: must be a non-empty object" % where)
            else:
                for name, m in mets.items():
                    mw = "%s.metrics[%r]" % (where, name)
                    if not METRIC_RE.match(name):
                        probs.append("%s: bad metric name" % mw)
                        continue
                    if not isinstance(m, dict):
                        probs.append("%s: must be an object" % mw)
                        continue
                    for k in sorted(set(m) - METRIC_KEYS):
                        probs.append("%s: unknown key %r" % (mw, k))
                    for k in ("value", "unit", "better"):
                        if k not in m:
                            probs.append("%s: missing %r" % (mw, k))
                    if "value" in m and not _is_number(m["value"]):
                        probs.append("%s.value: must be a finite number, got %r" % (mw, m["value"]))
                    if "unit" in m and not isinstance(m["unit"], str):
                        probs.append("%s.unit: must be text (\"\" for none)" % mw)
                    if "better" in m and m["better"] not in ("higher", "lower"):
                        probs.append("%s.better: must be \"higher\" or \"lower\", got %r" % (mw, m["better"]))
                    if "label" in m and not _nonempty_str(m["label"]):
                        probs.append("%s.label: must be text" % mw)
                    meta = (m.get("unit"), m.get("better"), m.get("label", name))
                    prev = metric_meta.setdefault(name, meta)
                    if prev != meta:
                        probs.append("%s: unit, direction or label differ from an earlier entry %r; "
                                     "a changed measure needs a new metric name" % (mw, prev))
                    if ds_key:
                        ds_metrics.setdefault(ds_key, set()).add(name)
        if ver:
            kinds.setdefault(ver, set()).add("run")
            if mac_id and ds_key:
                key = (ver, mac_id, ds_key, variant)
                if key in seen_series:
                    probs.append("%s: a second run for the same version, Mac, dataset revision and variant "
                                 "(first at %s)" % (where, seen_series[key]))
                else:
                    seen_series[key] = where
    for ver in sorted(kinds, key=version_key):
        if len(kinds[ver]) > 1:
            probs.append("version %s: mixes %s; a release either has runs or says why it has none"
                         % (ver, " and ".join(sorted(kinds[ver]))))
    if "others" in data:
        if not isinstance(data["others"], list):
            probs.append("history.others: must be a list")
        else:
            probs.extend(_others_problems(data["others"], data.get("tool"), root, macs, run_macs,
                                          metric_meta, ds_metrics))
    if "short_labels" in data:
        probs.extend(_short_problems(data["short_labels"], metric_meta))
    if probs:
        raise HistoryError(probs)
    return data


def _others_problems(others: List[Any], own_tool: Any, root: Optional[str], macs: Dict[str, str], run_macs: set,
                     metric_meta: Dict[str, Tuple], ds_metrics: Dict[Tuple, set]) -> List[str]:
    """Other tools' results: each on a Mac and a dataset revision the runs use, with metrics the runs define (same
    unit, direction and label), so a reference line only ever stands beside the measure it claims to be."""
    probs: List[str] = []
    tools: Dict[str, Tuple[str, str]] = {}
    seen: Dict[Tuple, str] = {}
    for i, o in enumerate(others):
        where = "others[%d]" % i
        if not isinstance(o, dict):
            probs.append("%s: must be an object" % where)
            continue
        for k in sorted(set(o) - OTHER_KEYS):
            probs.append("%s: unknown key %r" % (where, k))
        for k in sorted(OTHER_KEYS - set(o)):
            probs.append("%s: missing %r" % (where, k))
        tool = o.get("tool")
        tool_key = None
        if "tool" in o:
            if not (isinstance(tool, dict) and set(tool) == OTHER_TOOL_KEYS):
                probs.append("%s.tool: must be {\"id\", \"name\", \"version\", \"url\"}" % where)
            else:
                ok = True
                if not (isinstance(tool["id"], str) and ID_RE.match(tool["id"])):
                    probs.append("%s.tool.id: must be a short lowercase id, got %r" % (where, tool["id"]))
                    ok = False
                elif tool["id"] == own_tool:
                    probs.append("%s.tool.id: %r is this history's own tool; its runs go in entries"
                                 % (where, tool["id"]))
                    ok = False
                if not (_nonempty_str(tool["name"]) and not set(tool["name"]) & set("|[]\n")):
                    probs.append("%s.tool.name: must be text without |, [ or ]" % where)
                    ok = False
                if not (isinstance(tool["version"], str) and OTHER_VERSION_RE.match(tool["version"])):
                    probs.append("%s.tool.version: must be the version as the tool names it, without spaces or "
                                 "a leading v, got %r" % (where, tool["version"]))
                    ok = False
                if not (isinstance(tool["url"], str) and URL_RE.match(tool["url"])):
                    probs.append("%s.tool.url: must be an https:// address, got %r" % (where, tool["url"]))
                    ok = False
                if ok:
                    where = "others[%d] (%s %s)" % (i, tool["name"], tool["version"])
                    prev = tools.setdefault(tool["id"], (tool["name"], tool["url"]))
                    if prev != (tool["name"], tool["url"]):
                        probs.append("%s.tool: id %r was %r at %s earlier; one id, one tool"
                                     % (where, tool["id"], prev[0], prev[1]))
                    tool_key = (tool["id"], tool["version"])
        date = o.get("date")
        if "date" in o and not (isinstance(date, str) and DATE_RE.match(date)):
            probs.append("%s.date: must be YYYY-MM-DD, got %r" % (where, date))
        mac = o.get("mac")
        mac_id = None
        if "mac" in o:
            if not (isinstance(mac, dict) and set(mac) == {"id", "description"}):
                probs.append("%s.mac: must be {\"id\", \"description\"}" % where)
            elif not (isinstance(mac["id"], str) and mac["id"] in run_macs):
                probs.append("%s.mac: %r isn't a Mac the runs were made on (%s); run the other tool on one of them"
                             % (where, mac["id"], ", ".join(sorted(run_macs)) or "none yet"))
            elif mac["description"] != macs[mac["id"]]:
                probs.append("%s.mac: id %r is described as %r in entries; one id, one Mac"
                             % (where, mac["id"], macs[mac["id"]]))
            else:
                mac_id = mac["id"]
        ds = o.get("dataset")
        ds_key = None
        if "dataset" in o:
            if not (isinstance(ds, dict) and set(ds) == {"id", "revision"}):
                probs.append("%s.dataset: must be {\"id\", \"revision\"}" % where)
            elif not (_nonempty_str(ds["id"]) and _nonempty_str(ds["revision"])):
                probs.append("%s.dataset: id and revision must be text" % where)
            elif (ds["id"], ds["revision"]) not in ds_metrics:
                probs.append("%s.dataset: no run measured %r at revision %r; another tool goes on a dataset "
                             "revision the runs use" % (where, ds["id"], ds["revision"]))
            else:
                ds_key = (ds["id"], ds["revision"])
        run = o.get("run")
        if "run" in o:
            if not (isinstance(run, str) and RUN_RE.match(run)):
                probs.append("%s.run: must be docs/benchmarks/<name>.json, folders allowed, got %r" % (where, run))
            elif root is not None and not os.path.isfile(os.path.join(root, run)):
                probs.append("%s.run: %s does not exist" % (where, run))
        if "how" in o and not (_nonempty_str(o["how"]) and "\n" not in o["how"]):
            probs.append("%s.how: must say in one line how the tool was run (its command and settings)" % where)
        mets = o.get("metrics")
        if "metrics" in o:
            if not (isinstance(mets, dict) and mets):
                probs.append("%s.metrics: must be a non-empty object" % where)
            else:
                for name, m in mets.items():
                    mw = "%s.metrics[%r]" % (where, name)
                    if name not in metric_meta:
                        probs.append("%s: no run has this metric; another tool's figures use the runs' metrics" % mw)
                        continue
                    if not isinstance(m, dict):
                        probs.append("%s: must be an object" % mw)
                        continue
                    for k in sorted(set(m) - METRIC_KEYS):
                        probs.append("%s: unknown key %r" % (mw, k))
                    for k in ("value", "unit", "better"):
                        if k not in m:
                            probs.append("%s: missing %r" % (mw, k))
                    if "value" in m and not _is_number(m["value"]):
                        probs.append("%s.value: must be a finite number, got %r" % (mw, m["value"]))
                    meta = (m.get("unit"), m.get("better"), m.get("label", name))
                    if meta != metric_meta[name]:
                        probs.append("%s: unit, direction or label %r differ from the runs' %r; another tool is "
                                     "measured the same way or not at all" % (mw, meta, metric_meta[name]))
                    if ds_key and name not in ds_metrics[ds_key]:
                        probs.append("%s: no run measured this metric on %s at that revision" % (mw, ds_key[0]))
        if tool_key and mac_id and ds_key:
            key = (tool_key, mac_id, ds_key)
            if key in seen:
                probs.append("%s: a second result for the same tool version, Mac and dataset revision (first at %s)"
                             % (where, seen[key]))
            else:
                seen[key] = where
    return probs


def _short_problems(short: Any, metric_meta: Dict[str, Tuple]) -> List[str]:
    """short_labels: metric name -> the README table's column header for it (the key under the table gives the
    full label)."""
    if not (isinstance(short, dict) and short):
        return ["history.short_labels: must be a non-empty object of metric name to column header"]
    probs: List[str] = []
    seen: Dict[str, str] = {}
    for name, s in short.items():
        w = "history.short_labels[%r]" % name
        if name not in metric_meta:
            probs.append("%s: no run has this metric" % w)
        if not (_nonempty_str(s) and len(s) <= SHORT_MAX and not set(s) & set("|\n")):
            probs.append("%s: must be text of at most %d characters, without |" % (w, SHORT_MAX))
        elif s in seen:
            probs.append("%s: %r already heads %r; each column needs its own" % (w, s, seen[s]))
        else:
            seen[s] = name
    return probs


def load(root: str) -> Dict[str, Any]:
    path = os.path.join(root, HISTORY)
    if not os.path.isfile(path):
        raise HistoryError(["%s: not found" % HISTORY])
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except ValueError as exc:
        raise HistoryError(["%s: not valid JSON: %s" % (HISTORY, exc)])
    return validate_data(data, root)


# ---------------------------------------------------------------- the model

def sorted_entries(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    def key(e):
        return (version_key(e["version"]), e.get("mac", {}).get("id", ""), e.get("variant", ""),
                e.get("dataset", {}).get("id", ""), e.get("dataset", {}).get("revision", ""))
    return sorted(data["entries"], key=key)


def series_key(e: Dict[str, Any]) -> Tuple:
    return (e["mac"]["id"], e["dataset"]["id"], e["dataset"]["revision"], e.get("variant", ""))


def build_model(data: Dict[str, Any]) -> Dict[str, Any]:
    ents = sorted_entries(data)
    versions: List[str] = []
    skipped: Dict[str, Tuple[str, str]] = {}
    for e in ents:
        if e["version"] not in versions:
            versions.append(e["version"])
        for k in ("no_run", "no_benchmark"):
            if k in e:
                skipped[e["version"]] = (k, e[k])
    runs = [e for e in ents if "metrics" in e]
    # Series take colour slots in order of first appearance along the sorted history,
    # so a release added later never repaints an older series.
    series: List[Tuple] = []
    for e in runs:
        if series_key(e) not in series:
            series.append(series_key(e))
    metrics: List[str] = []
    meta: Dict[str, Dict[str, str]] = {}
    for e in data["entries"]:  # file order sets the panel order
        for name, m in e.get("metrics", {}).items():
            if name not in metrics:
                metrics.append(name)
                meta[name] = {"unit": m["unit"], "better": m["better"], "label": m.get("label", name)}
    macs = {e["mac"]["id"]: e["mac"]["description"] for e in runs}
    others = sorted(data.get("others", []), key=other_key)
    return {"tool": data["tool"], "versions": versions, "skipped": skipped, "runs": runs,
            "series": series, "metrics": metrics, "meta": meta, "macs": macs, "entries": ents,
            "others": others, "short": dict(data.get("short_labels", {}))}


def other_key(o: Dict[str, Any]) -> Tuple:
    """Other tools in name order, each tool's results oldest first."""
    t = o["tool"]
    return (t["name"].lower(), t["id"], o["date"], t["version"], o["mac"]["id"], o["dataset"]["id"],
            o["dataset"]["revision"])


def other_name(o: Dict[str, Any]) -> str:
    return "%s %s" % (o["tool"]["name"], o["tool"]["version"])


def series_name(model: Dict[str, Any], s: Tuple) -> str:
    mac, ds, rev, variant = s
    name = "%s · %s @%s" % (model["macs"][mac], ds, rev[:7])
    return name + (" · " + variant if variant else "")


# ---------------------------------------------------------------- formatting

def fmt_value(v: float) -> str:
    """Up to four significant digits, no exponent, no trailing zeros."""
    if v == 0:
        return "0"
    digits = max(0, 3 - int(math.floor(math.log10(abs(v)))))
    s = "%.*f" % (digits, v)
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return "-0" if s == "-0" else s


def with_unit(v: float, unit: str) -> str:
    s = fmt_value(v)
    if not unit:
        return s
    return s + unit if unit in ("%", "×", "x") else s + " " + unit


def esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def c(x: float) -> str:
    s = "%.1f" % x
    return s[:-2] if s.endswith(".0") else s


def nice_ticks(lo: float, hi: float, n: int = 4) -> List[float]:
    if hi == lo:
        pad = abs(lo) * 0.05 or 1.0
        lo, hi = lo - pad, hi + pad
    raw = (hi - lo) / n
    mag = 10 ** math.floor(math.log10(raw))
    step = mag
    for m in (1, 2, 2.5, 5, 10):
        if m * mag >= raw:
            step = m * mag
            break
    start = math.floor(lo / step) * step
    end = math.ceil(hi / step) * step
    ticks = []
    k = 0
    while True:
        t = start + k * step
        if t > end + step * 1e-9:
            break
        ticks.append(round(t, 10))
        k += 1
    return ticks


MIN_SPAN = 0.1           # a panel's axis spans at least this share of its largest value


def axis_ticks(vals: List[float], unit: str) -> List[float]:
    """The ticks of a panel's y axis. The axis spans at least MIN_SPAN of the largest value, centred on the data,
    so a small difference between two values reads as small; it never goes below 0 when no value does, and a
    percentage axis never goes above 100."""
    lo, hi = min(vals), max(vals)
    span = MIN_SPAN * max(abs(v) for v in vals) or 1.0
    if hi - lo < span:
        mid = (lo + hi) / 2
        lo, hi = mid - span / 2, mid + span / 2
        if unit == "%" and hi > 100 and max(vals) <= 100:
            lo, hi = lo - (hi - 100), 100.0
        if lo < 0 and min(vals) >= 0:
            lo, hi = 0.0, hi - lo
    ticks = nice_ticks(lo, hi)
    if unit == "%" and max(vals) <= 100:
        ticks = [t for t in ticks if t <= 100 + 1e-9]
    if min(vals) >= 0:
        ticks = [t for t in ticks if t >= -1e-9]
    return ticks


def tick_decimals(ticks: List[float]) -> int:
    for d in range(0, 7):
        if all(abs(round(t, d) - t) < 1e-9 for t in ticks):
            return d
    return 6


# ---------------------------------------------------------------- the chart

W = 720
ML, MR = 56, 112          # left: y ticks; right: latest-value labels
PLOT_W = W - ML - MR
PANEL_H = 150             # plot height per panel
PANEL_HEAD = 34           # panel title above the plot
PANEL_FOOT = 40           # x tick labels below
CHAR_W = 6.6              # rough width of a 12px system-ui character, for layout only


def _style(ref: bool = False) -> str:
    lines = ["svg{font-family:system-ui,-apple-system,\"Segoe UI\",sans-serif}"]

    def block(ink, ser):
        b = [".bg{fill:%s}" % ink["surface"],
             ".t1{fill:%s}" % ink["primary"],
             ".t2{fill:%s}" % ink["secondary"],
             ".t3{fill:%s}" % ink["muted"],
             ".grid{stroke:%s}" % ink["grid"],
             ".axis{stroke:%s}" % ink["axis"],
             ".ring{stroke:%s}" % ink["surface"],
             ".lead{stroke:%s}" % ink["muted"],
             ".halo{stroke:%s;stroke-width:3px;stroke-linejoin:round;paint-order:stroke}" % ink["surface"]]
        if ref:   # other tools' reference lines: ink, never a series colour (only when a history has others)
            b.append(".ref{stroke:%s}" % ink["secondary"])
        for i, col in enumerate(ser, 1):
            b.append(".s%d{stroke:%s}.f%d{fill:%s}" % (i, col, i, col))
        return "".join(b)
    lines.append(block(INK_LIGHT, SERIES_LIGHT))
    lines.append("@media (prefers-color-scheme:dark){%s}" % block(INK_DARK, SERIES_DARK))
    return "\n".join(lines)


def _xs(n: int) -> List[float]:
    if n == 1:
        return [ML + PLOT_W / 2]
    return [ML + 12 + i * (PLOT_W - 24) / (n - 1) for i in range(n)]


def _desc(model: Dict[str, Any]) -> str:
    if not model["versions"]:
        return "No releases are recorded yet."
    parts = ["Releases in version order: %s." % ", ".join(model["versions"])]
    for v, (k, why) in model["skipped"].items():
        parts.append("%s has %s: %s." % (v, "no run" if k == "no_run" else "no benchmark", why))
    if model["others"]:
        names = []
        for o in model["others"]:
            named = "%s (%s)" % (other_name(o), o["tool"]["url"])
            if named not in names:
                names.append(named)
        parts.append("Dashed lines are other tools on the same test: %s." % ", ".join(names))
    for name in model["metrics"]:
        m = model["meta"][name]
        parts.append("Panel %s (%s is better%s)." % (m["label"], m["better"],
                                                   ", in " + m["unit"] if m["unit"] else ""))
        for s in model["series"]:
            pts = [(e["version"], e["metrics"][name]["value"]) for e in model["runs"]
                   if series_key(e) == s and name in e["metrics"]]
            if pts:
                parts.append("  %s: %s." % (series_name(model, s),
                                             ", ".join("%s %s" % (v, fmt_value(x)) for v, x in pts)))
        for o in model["others"]:
            if name in o["metrics"]:
                parts.append("  Other tool %s · %s · %s @%s, %s: %s." % (
                    other_name(o), o["mac"]["description"], o["dataset"]["id"], o["dataset"]["revision"][:7],
                    o["date"], fmt_value(o["metrics"][name]["value"])))
    return "\n".join(parts)


SHAPES = ("circle", "square", "triangle", "diamond")   # slot n wears SHAPES[(n - 1) % 4] as well as its colour
SPREAD = 7               # px between coinciding markers at one release
COINCIDE = 8             # markers closer than this (px, vertically) at one release are spread apart


def marker(slot: int, x: float, y: float, ring: bool = True, title: str = "") -> str:
    """A series' point: its colour and its shape, so identity never rests on colour alone, and two
    series meeting at one value stay two marks. The ring (surface-coloured) keeps it legible on lines."""
    cls = "f%d ring" % slot if ring else "f%d" % slot
    extra = ' stroke-width="2"' if ring else ""
    shape = SHAPES[(slot - 1) % len(SHAPES)]
    if shape == "circle":
        el = '<circle class="%s" cx="%s" cy="%s" r="4"%s' % (cls, c(x), c(y), extra)
    elif shape == "square":
        el = '<rect class="%s" x="%s" y="%s" width="7" height="7" rx="1"%s' % (cls, c(x - 3.5), c(y - 3.5), extra)
    elif shape == "triangle":
        el = '<path class="%s" d="M%s,%s L%s,%s L%s,%s Z"%s' % (cls, c(x), c(y - 5), c(x + 4.5), c(y + 3.5),
                                                              c(x - 4.5), c(y + 3.5), extra)
    else:
        el = '<path class="%s" d="M%s,%s L%s,%s L%s,%s L%s,%s Z"%s' % (cls, c(x), c(y - 5), c(x + 5), c(y),
                                                                     c(x), c(y + 5), c(x - 5), c(y), extra)
    tag = el.split(" ", 1)[0][1:]
    return el + (">" + "<title>%s</title></%s>" % (esc(title), tag) if title else "/>")


def spread_points(points: Dict[Tuple[str, int], float]) -> Dict[Tuple[str, int], float]:
    """x offsets for points that coincide: at one release, markers of different series within COINCIDE px
    of each other are set side by side (in series order), so a line arriving at one and another leaving
    the other can't read as one line running through a shared point."""
    off: Dict[Tuple[str, int], float] = {}
    by_version: Dict[str, List[Tuple[float, int]]] = {}
    for (v, si), py in points.items():
        by_version.setdefault(v, []).append((py, si))
    for v, pts in by_version.items():
        pts.sort()
        groups: List[List[Tuple[float, int]]] = []
        for py, si in pts:
            if groups and py - groups[-1][-1][0] < COINCIDE:
                groups[-1].append((py, si))
            else:
                groups.append([(py, si)])
        for g in groups:
            members = sorted(si for _, si in g)
            for k, si in enumerate(members):
                off[(v, si)] = (k - (len(members) - 1) / 2.0) * SPREAD
    return off


def render_svg(model: Dict[str, Any]) -> str:
    tool = model["tool"]
    series = model["series"]
    if len(series) > len(SERIES_LIGHT):
        raise HistoryError(["history: %d series (Mac, dataset revision, variant) but the palette has %d "
                            "colours; split the benchmark into separate pages or retire old series"
                            % (len(series), len(SERIES_LIGHT))])
    out: List[str] = []
    y = 28
    body: List[str] = []
    body.append('<text class="t1" x="16" y="%d" font-size="15" font-weight="600">%s benchmarks across releases</text>'
                % (y, esc(tool)))
    y += 20
    message = None
    if not model["versions"]:
        message = "No releases recorded yet."
    elif not model["runs"]:
        reasons = sorted(set(why for _, why in model["skipped"].values()))
        kind = "No benchmark" if all(k == "no_benchmark" for k, _ in model["skipped"].values()) else "No runs yet"
        message = "%s: %s" % (kind, "; ".join(reasons))
    if message:
        # wrap the message to the chart width
        words, line, lines = message.split(), "", []
        for w_ in words:
            if line and (len(line) + 1 + len(w_)) * CHAR_W > W - 32:
                lines.append(line)
                line = w_
            else:
                line = (line + " " + w_).strip()
        lines.append(line)
        for ln in lines:
            body.append('<text class="t2" x="16" y="%d" font-size="12">%s</text>' % (y, esc(ln)))
            y += 18
        height = y + 10
    else:
        # legend (always for two or more series; one series is named in the subtitle)
        if len(series) == 1:
            body.append('<text class="t2" x="16" y="%d" font-size="12">%s</text>'
                        % (y, esc(series_name(model, series[0]))))
            y += 16
        else:
            x = 16
            for i, s in enumerate(series, 1):
                label = series_name(model, s)
                wlab = 26 + len(label) * CHAR_W + 18
                if x > 16 and x + wlab > W - 16:
                    x = 16
                    y += 18
                body.append('<line class="s%d" x1="%s" y1="%s" x2="%s" y2="%s" stroke-width="2" stroke-linecap="round"/>'
                            % (i, c(x), c(y - 4), c(x + 18), c(y - 4)))
                body.append(marker(i, x + 9, y - 4, ring=False))
                body.append('<text class="t2" x="%s" y="%d" font-size="12">%s</text>' % (c(x + 26), y, esc(label)))
                x += wlab
            y += 16
        xs = _xs(len(model["versions"]))
        xmap = dict(zip(model["versions"], xs))
        stride = 1
        widest = max(len(v) for v in model["versions"]) * CHAR_W + 10
        gap = (xs[1] - xs[0]) if len(xs) > 1 else PLOT_W
        while gap * stride < widest:
            stride += 1
        for name in model["metrics"]:
            meta = model["meta"][name]
            top = y + PANEL_HEAD
            bottom = top + PANEL_H
            arrow = "↑ higher is better" if meta["better"] == "higher" else "↓ lower is better"
            title = meta["label"] + (" (%s)" % meta["unit"] if meta["unit"] else "")
            body.append('<g role="img" aria-label="%s">' % esc("%s, %s" % (title, arrow)))
            body.append('<text class="t1" x="16" y="%d" font-size="13" font-weight="600">%s</text>'
                        % (y + 18, esc(title)))
            body.append('<text class="t3" x="%d" y="%d" font-size="12" text-anchor="end">%s</text>'
                        % (W - 16, y + 18, esc(arrow)))
            vals = [e["metrics"][name]["value"] for e in model["runs"] if name in e["metrics"]]
            refs = [(o, o["metrics"][name]["value"]) for o in model["others"] if name in o["metrics"]]
            vals += [v for _, v in refs]
            ticks = axis_ticks(vals, meta["unit"])
            lo, hi = ticks[0], ticks[-1]
            dec = tick_decimals(ticks)

            def ypos(v, lo=lo, hi=hi, top=top, bottom=bottom):
                return bottom - (v - lo) / (hi - lo) * (bottom - top)
            for t in ticks:
                ty = ypos(t)
                body.append('<line class="%s" x1="%d" y1="%s" x2="%d" y2="%s" stroke-width="1"/>'
                            % ("axis" if t == lo else "grid", ML, c(ty), ML + PLOT_W, c(ty)))
                body.append('<text class="t3" x="%d" y="%s" font-size="11" text-anchor="end" '
                            'style="font-variant-numeric:tabular-nums">%s</text>'
                            % (ML - 8, c(ty + 4), "%.*f" % (dec, t)))
            for i, v in enumerate(model["versions"]):
                show = (i % stride == 0) or i == len(model["versions"]) - 1
                if show:
                    body.append('<text class="t3" x="%s" y="%d" font-size="11" text-anchor="middle">%s</text>'
                                % (c(xmap[v]), bottom + 16, esc(v)))
                    if v in model["skipped"]:
                        word = "no run" if model["skipped"][v][0] == "no_run" else "no bench"
                        body.append('<text class="t3" x="%s" y="%d" font-size="10" text-anchor="middle">%s</text>'
                                    % (c(xmap[v]), bottom + 29, word))
            # Other tools: a dashed ink line across the plot at their value, under the series and without
            # markers, so it can't be read as a release of this tool. Named at its left end, above the line.
            for o, val in refs:
                body.append('<path class="ref" d="M%d,%s L%d,%s" fill="none" stroke-width="1.5" '
                            'stroke-dasharray="6 4"><title>%s</title></path>'
                            % (ML, c(ypos(val)), ML + PLOT_W, c(ypos(val)),
                               esc("%s, %s, %s: %s" % (other_name(o), o["mac"]["description"], o["date"],
                                                       with_unit(val, meta["unit"])))))
            # Each name sits just above its line, stacked 13 px apart; where the stack would climb into the panel
            # title, every name goes just below its line instead, stacked downwards.
            order = sorted(refs, key=lambda r: (-ypos(r[1]), other_name(r[0])))
            spots: List[float] = []
            for o, val in order:
                ty = ypos(val) - 5
                if spots and spots[-1] - ty < 13:
                    ty = spots[-1] - 13
                spots.append(ty)
            if spots and min(spots) < top - 5:
                order = order[::-1]
                spots = []
                for o, val in order:
                    ty = ypos(val) + 14
                    if spots and ty - spots[-1] < 13:
                        ty = spots[-1] + 13
                    spots.append(ty)
            # Each name links to its tool, for a viewer that opens the chart itself (an <img> ignores links).
            ref_labels = ['<a href="%s"><text class="t2 halo" x="%d" y="%s" font-size="11">%s</text></a>'
                          % (esc(o["tool"]["url"]), ML + 6, c(ty),
                             esc("%s: %s" % (other_name(o), with_unit(val, meta["unit"]))))
                          for (o, val), ty in zip(order, spots)]
            labels = []
            per_series = []
            for si, s in enumerate(series, 1):
                pts = [(e["version"], e["metrics"][name]["value"]) for e in model["runs"]
                       if series_key(e) == s and name in e["metrics"]]
                if pts:
                    per_series.append((si, s, pts))
            off = spread_points({(v, si): ypos(val) for si, _, pts in per_series for v, val in pts})
            # every line first, then every marker, so no line is drawn over another series' point
            for si, s, pts in per_series:
                if len(pts) > 1:
                    d = " ".join("%s%s,%s" % ("M" if j == 0 else "L", c(xmap[v] + off[(v, si)]), c(ypos(val)))
                                 for j, (v, val) in enumerate(pts))
                    body.append('<path class="s%d" d="%s" fill="none" stroke-width="2" '
                                'stroke-linejoin="round" stroke-linecap="round"/>' % (si, d))
            for si, s, pts in per_series:
                for v, val in pts:
                    body.append(marker(si, xmap[v] + off[(v, si)], ypos(val),
                                       title="%s, %s: %s" % (series_name(model, s), v, with_unit(val, meta["unit"]))))
                lv, lval = pts[-1]
                labels.append([ypos(lval), xmap[lv] + off[(lv, si)], ypos(lval), with_unit(lval, meta["unit"]), lv])
            # Latest values: a series still running at the newest release is labelled in the
            # right gutter (pushed apart, with a leader where moved); one that ended earlier
            # is labelled just above its last point, so no leader crosses the plot.
            newest = model["versions"][-1]
            gutter = sorted([r for r in labels if r[4] == newest], key=lambda r: (r[0], r[3]))
            for j in range(1, len(gutter)):
                if gutter[j][0] - gutter[j - 1][0] < 14:
                    gutter[j][0] = gutter[j - 1][0] + 14
            overflow = gutter[-1][0] - (bottom + 4) if gutter else 0
            if overflow > 0:
                for r in gutter:
                    r[0] -= overflow
            lx = ML + PLOT_W + 14
            for ly, px, py, text, _ in gutter:
                if abs(ly - py) > 0.5:
                    body.append('<path class="lead" d="M%s,%s L%s,%s" fill="none" stroke-width="1"/>'
                                % (c(px + 6), c(py), c(lx - 4), c(ly)))
                body.append('<text class="t1" x="%d" y="%s" font-size="12" font-weight="600">%s</text>'
                            % (lx, c(ly + 4), esc(text)))
            inner: Dict[str, List[list]] = {}
            for r in labels:
                if r[4] != newest:
                    inner.setdefault(r[4], []).append(r)
            for v in sorted(inner, key=version_key):
                col = sorted(inner[v], key=lambda r: (r[0], r[3]))
                ys = []
                for r in col:
                    ty = r[2] - 10
                    if ys and ty - ys[-1] < 14:
                        ty = ys[-1] + 14
                    ys.append(ty)
                for r, ty in zip(col, ys):
                    body.append('<text class="t1 halo" x="%s" y="%s" font-size="12" font-weight="600" '
                                'text-anchor="middle">%s</text>' % (c(r[1]), c(ty), esc(r[3])))
            body.extend(ref_labels)
            body.append("</g>")
            y = bottom + PANEL_FOOT
        height = y + 4
    out.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
               'role="img" aria-labelledby="t d">' % (W, height, W, height))
    out.append('<title id="t">%s</title>' % esc("%s benchmarks across releases" % tool))
    out.append('<desc id="d">%s</desc>' % esc(_desc(model)))
    out.append("<style>%s</style>" % _style(ref=bool(model["others"]) and not message))
    out.append('<rect class="bg" width="%d" height="%d" rx="6"/>' % (W, height))
    out.extend(body)
    out.append("</svg>")
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- the table

def render_table(model: Dict[str, Any]) -> str:
    if not model["versions"]:
        return "No releases are recorded yet."
    cols = ["Version", "Date", "Mac", "Dataset"]
    for name in model["metrics"]:
        m = model["meta"][name]
        head = m["label"] + (" (%s)" % m["unit"] if m["unit"] else "")
        cols.append("%s %s" % (head, "↑" if m["better"] == "higher" else "↓"))
    cols.append("Raw run")
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for e in model["entries"]:
        if "metrics" not in e:
            k = "no_run" if "no_run" in e else "no_benchmark"
            what = "no run" if k == "no_run" else "no benchmark"
            cells = [e["version"], e["date"], "%s: %s" % (what, e[k].replace("|", "\\|"))]
            cells += [""] * (len(cols) - len(cells))
        else:
            mac = e["mac"]["description"] + (" (%s)" % e["variant"] if e.get("variant") else "")
            cells = [e["version"], e["date"], mac,
                     "`%s` @`%s`" % (e["dataset"]["id"], e["dataset"]["revision"][:12])]
            for name in model["metrics"]:
                m = e["metrics"].get(name)
                cells.append(json.dumps(m["value"]) if m else "")
            rel = e["run"][len("docs/"):]
            cells.append("[`%s`](%s)" % (os.path.basename(rel), rel))
        rows.append("| " + " | ".join(c_.replace("\n", " ") for c_ in cells) + " |")
    note = ("The chart joins a line only between runs on the same Mac and the same dataset revision "
            "(and variant, where one is named), so a changed machine or dataset starts a new line.")
    text = "\n".join(rows) + "\n\n" + note
    if model["others"]:
        text += "\n\n" + render_others(model)
    return text


def _cell(s: str) -> str:
    return s.replace("|", "\\|").replace("\n", " ")


def _head(model: Dict[str, Any], name: str, short: bool = False) -> str:
    m = model["meta"][name]
    arrow = "↑" if m["better"] == "higher" else "↓"
    if short:
        return "%s %s" % (model["short"].get(name, m["label"]), arrow)
    return "%s %s" % (m["label"] + (" (%s)" % m["unit"] if m["unit"] else ""), arrow)


def render_others(model: Dict[str, Any]) -> str:
    """The page's table of other tools on the same test, one row per result, with how each was run."""
    others = model["others"]
    mets = [n for n in model["metrics"] if any(n in o["metrics"] for o in others)]
    cols = ["Tool", "Date", "Mac", "Dataset"] + [_head(model, n) for n in mets] + ["How it was run", "Raw run"]
    rows = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for o in others:
        cells = ["[%s](%s) %s" % (o["tool"]["name"], o["tool"]["url"], o["tool"]["version"]), o["date"],
                 _cell(o["mac"]["description"]), "`%s` @`%s`" % (o["dataset"]["id"], o["dataset"]["revision"][:12])]
        for n in mets:
            m = o["metrics"].get(n)
            cells.append(json.dumps(m["value"]) if m else "")
        rel = o["run"][len("docs/"):]
        cells += [_cell(o["how"]), "[`%s`](%s)" % (os.path.basename(rel), rel)]
        rows.append("| " + " | ".join(cells) + " |")
    intro = ("Each row is another tool measured on a Mac and a dataset revision the runs above use, with the same "
             "metrics. A blank cell is a metric the tool doesn't produce. The chart draws each as a dashed line.")
    return "## %s\n\n%s\n\n%s" % (OTHERS_HEADING, intro, "\n".join(rows))


def _row_groups(items: List[Dict[str, Any]], group) -> List[Tuple[Any, List[Dict[str, Any]]]]:
    """Merge results into table rows: one row per group (a release on one Mac, say), its datasets side by side.
    A result whose metric the row already holds (another dataset with the same metric) opens a row of its own."""
    groups: Dict[Any, List[Dict[str, Any]]] = {}
    order: List[Any] = []
    for it in items:
        k = group(it)
        if k not in groups:
            groups[k] = []
            order.append(k)
        rows = groups[k]
        for r in rows:
            if not set(r["m"]) & set(it["metrics"]):
                break
        else:
            r = {"m": {}, "ds": []}
            rows.append(r)
        for n, m in it["metrics"].items():
            r["m"][n] = (m["value"], (it["dataset"]["id"], it["dataset"]["revision"]))
        r["ds"].append(it["dataset"]["id"])
    return [(k, groups[k]) for k in order]


def render_readme_table(model: Dict[str, Any]) -> str:
    """The README's table of releases: newest first, a release's results on one Mac in one row, other tools beneath,
    headed by the short labels, with a key under it. A variant whose metrics no other run has shares the plain run's
    row, since its columns already say what it is. The page's table stays the record."""
    if not model["versions"]:
        return "No releases are recorded yet."
    if not model["runs"]:
        return "No release has a run yet: [docs/benchmarks.md](docs/benchmarks.md) says why."
    mets = model["metrics"]
    newest: Dict[str, Tuple] = {}   # metric -> the dataset (id, revision) of its newest run: latest release, then date
    for e in sorted(model["runs"], key=lambda e: (version_key(e["version"]), e["date"])):
        for n in e["metrics"]:
            newest[n] = (e["dataset"]["id"], e["dataset"]["revision"])

    names: Dict[str, set] = {}       # variant ("" for the plain runs) -> every metric it has in any release
    for e in model["runs"]:
        names.setdefault(e.get("variant", ""), set()).update(e["metrics"])
    own = {v for v in names if v and "" in names and not any(names[v] & names[o] for o in names if o != v)}

    def row_variant(e):
        return "" if e.get("variant", "") in own else e.get("variant", "")

    def mac_of(mac_id, variant):
        return model["macs"][mac_id] + (" (%s)" % variant if variant else "")
    lines = []                       # (first cell, mac, row or None)
    for v in reversed(model["versions"]):
        if v in model["skipped"]:
            lines.append(("%s (%s)" % (v, "no run" if model["skipped"][v][0] == "no_run" else "no benchmark"),
                          None, None))
            continue
        runs = [e for e in model["runs"] if e["version"] == v]
        for (mac_id, variant), rows in _row_groups(runs, lambda e: (e["mac"]["id"], row_variant(e))):
            for r in rows:
                first = v if len(rows) == 1 else "%s (%s)" % (v, ", ".join(r["ds"]))
                lines.append((first, mac_of(mac_id, variant), r))
    # other tools beneath, each tool's newest result first
    by_tool = sorted(model["others"], key=lambda o: (o["date"], o["tool"]["version"]), reverse=True)
    by_tool.sort(key=lambda o: (o["tool"]["name"].lower(), o["tool"]["id"]))
    tools = {o["tool"]["id"]: o["tool"] for o in by_tool}
    for (tool_id, version, mac_id), rows in _row_groups(
            by_tool, lambda o: (o["tool"]["id"], o["tool"]["version"], o["mac"]["id"])):
        t = tools[tool_id]
        for r in rows:
            first = "[%s](%s) %s (other tool)" % (t["name"], t["url"], version)
            if len(rows) > 1:
                first += ", %s" % ", ".join(r["ds"])
            lines.append((first, mac_of(mac_id, ""), r))
    with_mac = len(set(mac for _, mac, _ in lines if mac is not None)) > 1
    cols = ["Version"] + (["Mac"] if with_mac else []) + [_head(model, n, short=True) for n in mets]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    dash = dagger = False
    for first, mac, r in lines:
        cells = [first] + ([_cell(mac or "")] if with_mac else [])
        for n in mets:
            if r is None:
                cells.append("")
            elif n not in r["m"]:
                cells.append("–")
                dash = True
            else:
                val, ds = r["m"][n]
                cells.append(with_unit(val, model["meta"][n]["unit"]) + ("†" if ds != newest[n] else ""))
                dagger = dagger or ds != newest[n]
        out.append("| " + " | ".join(cells) + " |")
    key = ["↓ lower is better, ↑ higher is better."]
    key += ["%s: %s." % (model["short"][n], model["meta"][n]["label"]) for n in mets if n in model["short"]]
    if dash:
        key.append("– not measured.")
    if dagger:
        key.append("† on a different dataset or revision from the column's newest run, so not comparable with it.")
    if not with_mac:
        key.append("Mac: %s." % next(mac for _, mac, _ in lines if mac is not None))
    if model["skipped"]:
        key.append("Why a release has no run: [docs/benchmarks.md](docs/benchmarks.md).")
    if model["others"]:
        key.append("How each other tool was run: [docs/benchmarks.md](docs/benchmarks.md#%s)." % OTHERS_ANCHOR)
    return "\n".join(out) + "\n\n" + " ".join(key)


def _splice(text: str, start: str, end: str, block: str, path: str) -> str:
    if text.count(start) != 1 or text.count(end) != 1 or text.index(start) > text.index(end):
        raise HistoryError(["%s: needs exactly one %s followed by one %s" % (path, start, end)])
    a = text.index(start) + len(start)
    b = text.index(end)
    return text[:a] + "\n" + block + "\n" + text[b:]


def splice_page(page: str, table: str) -> str:
    return _splice(page, START, END, table, PAGE)


def splice_readme(readme: str, table: str) -> str:
    return _splice(readme, README_START, README_END, table, README)


# ---------------------------------------------------------------- commands

def _read(path: str) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


def _write(path: str, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def cmd_validate(root: str) -> int:
    data = load(root)
    n = len(data["entries"])
    print("%s: valid, %d entr%s" % (HISTORY, n, "y" if n == 1 else "ies"))
    return 0


def cmd_render(root: str, check: bool) -> int:
    model = build_model(load(root))
    svg = render_svg(model)
    page_path = os.path.join(root, PAGE)
    if not os.path.isfile(page_path):
        raise HistoryError(["%s: not found" % PAGE])
    page = _read(page_path)
    new_page = splice_page(page, render_table(model))
    # The README's table of releases, only where the README holds its markers: a repo without them gets nothing new.
    readme_path = os.path.join(root, README)
    readme = new_readme = None
    if os.path.isfile(readme_path):
        readme = _read(readme_path)
        if README_START in readme or README_END in readme:
            new_readme = splice_readme(readme, render_readme_table(model))
    also = " and the table in %s" % README if new_readme is not None else ""
    chart_path = os.path.join(root, CHART)
    if check:
        stale = []
        if not os.path.isfile(chart_path) or _read(chart_path) != svg:
            stale.append(CHART)
        if new_page != page:
            stale.append(PAGE + " (history table)")
        if new_readme is not None and new_readme != readme:
            stale.append(README + " (releases table)")
        if stale:
            print("out of date, rerun `bench_history.py render`: " + ", ".join(stale), file=sys.stderr)
            return 1
        print("%s and the table in %s%s match %s" % (CHART, PAGE, also, HISTORY))
        return 0
    _write(chart_path, svg)
    if new_page != page:
        _write(page_path, new_page)
    if new_readme is not None and new_readme != readme:
        _write(readme_path, new_readme)
    print("wrote %s and the table in %s%s" % (CHART, PAGE, also))
    return 0


def cmd_check(root: str, version: str) -> int:
    version = strip_v(version)
    if not VERSION_RE.match(version):
        raise HistoryError(["--version: must be X.Y.Z, got %r" % version])
    data = load(root)
    if any(e["version"] == version for e in data["entries"]):
        print("%s: has an entry for %s" % (HISTORY, version))
        return 0
    print("%s has no entry for %s: add its benchmark run, or no_run / no_benchmark with the reason, "
          "then `bench_history.py render`" % (HISTORY, version), file=sys.stderr)
    return 1


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="bench_history.py", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")
    for name in ("validate", "render", "check"):
        p = sub.add_parser(name)
        p.add_argument("--root", default=".", help="the repo's root (default: here)")
        if name == "render":
            p.add_argument("--check", action="store_true",
                           help="write nothing; exit 1 if the chart or a table is out of date")
        if name == "check":
            p.add_argument("--version", required=True, help="the version being released (X.Y.Z or vX.Y.Z)")
    args = ap.parse_args(argv)
    if not args.cmd:
        ap.print_usage(sys.stderr)
        return 2
    try:
        if args.cmd == "validate":
            return cmd_validate(args.root)
        if args.cmd == "render":
            return cmd_render(args.root, args.check)
        return cmd_check(args.root, args.version)
    except HistoryError as exc:
        print("bench_history: refused:", file=sys.stderr)
        for p in exc.problems:
            print("  - " + p, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
