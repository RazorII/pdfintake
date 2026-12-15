#!/usr/bin/env python3
"""bench_history.py: a tool's benchmark history, checked and drawn.

Every RazorII plugin keeps one entry per release in docs/benchmarks/history.json.
This script checks that file against one schema, draws docs/benchmarks/history.svg
from it, and rewrites the history table in docs/benchmarks.md between two markers.
One canonical copy is kept outside the plugin repos; each repo vendors it byte for
byte into scripts/. Stdlib only, Python 3.9 or newer.

    bench_history.py validate [--root DIR]
    bench_history.py render   [--root DIR] [--check]
    bench_history.py check    --version X [--root DIR]

Exit codes: 0 fine; 1 `check` found no entry for the version, or `render --check`
found the chart or the table out of date; 2 the history is malformed, a file is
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

VERSION_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
DATE_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
METRIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._-]*$")
RUN_RE = re.compile(r"^docs/benchmarks/[A-Za-z0-9][A-Za-z0-9._-]*\.json$")

TOP_KEYS = {"schema", "tool", "entries"}
RUN_KEYS = {"version", "date", "mac", "dataset", "run", "metrics", "variant"}
SKIP_KEYS = {"version", "date"}
METRIC_KEYS = {"value", "unit", "better", "label"}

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
    for k in sorted(TOP_KEYS - set(data)):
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
    metric_meta: Dict[str, Tuple] = {}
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
                probs.append("%s.run: must be docs/benchmarks/<name>.json, got %r" % (where, run))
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
    if probs:
        raise HistoryError(probs)
    return data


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
    return {"tool": data["tool"], "versions": versions, "skipped": skipped, "runs": runs,
            "series": series, "metrics": metrics, "meta": meta, "macs": macs, "entries": ents}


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


def _style() -> str:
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
            ticks = nice_ticks(min(vals), max(vals))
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
            body.append("</g>")
            y = bottom + PANEL_FOOT
        height = y + 4
    out.append('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d" '
               'role="img" aria-labelledby="t d">' % (W, height, W, height))
    out.append('<title id="t">%s</title>' % esc("%s benchmarks across releases" % tool))
    out.append('<desc id="d">%s</desc>' % esc(_desc(model)))
    out.append("<style>%s</style>" % _style())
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
    return "\n".join(rows) + "\n\n" + note


def splice_page(page: str, table: str) -> str:
    if page.count(START) != 1 or page.count(END) != 1 or page.index(START) > page.index(END):
        raise HistoryError(["%s: needs exactly one %s followed by one %s" % (PAGE, START, END)])
    a = page.index(START) + len(START)
    b = page.index(END)
    return page[:a] + "\n" + table + "\n" + page[b:]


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
    chart_path = os.path.join(root, CHART)
    if check:
        stale = []
        if not os.path.isfile(chart_path) or _read(chart_path) != svg:
            stale.append(CHART)
        if new_page != page:
            stale.append(PAGE + " (history table)")
        if stale:
            print("out of date, rerun `bench_history.py render`: " + ", ".join(stale), file=sys.stderr)
            return 1
        print("%s and the table in %s match %s" % (CHART, PAGE, HISTORY))
        return 0
    _write(chart_path, svg)
    if new_page != page:
        _write(page_path, new_page)
    print("wrote %s and the table in %s" % (CHART, PAGE))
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
                           help="write nothing; exit 1 if the chart or the table is out of date")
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
