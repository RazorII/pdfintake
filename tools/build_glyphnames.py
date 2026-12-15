"""Build ``src/pdfintake/pdf/glyphnames.json``: what the private glyph names of math "Pi" fonts draw.

Symbol fonts from the 1990s and 2000s name their glyphs with a private numbering (``H11005`` in
Adobe's MathematicalPi, ``afii9825`` in MathPack, ``C2`` in Advent's ``Adv`` fonts) that the Adobe
Glyph List doesn't know, so a PDF that has no ``/ToUnicode`` for them reads as garbage. No vendor
table exists (Adobe's own Miguel Sousa, 2012: "I don't think there's an official correspondence
table"). Five open tables do, each made by reading glyphs off pages or off the fonts' own outlines.
This script takes a name only where at least two of them give it the same character and none gives
another (DESIGN §15.2, decided 2026-12-09):

- a name the sources dispute goes in only when a real paper settled it (``PROVEN``: read by OCR in
  its sentence; ``DECIDED``: its outline read in the paper's embedded font, against a glyph of the
  same font the table already holds), and then only with a character at least two sources give;
  every other value a source gives is reported as overruled;

- every value is compared in NFKC, which folds docling-parse's bold mathematical Greek to plain Greek;
  the table holds the exact character when every source gives the same one (″ stays ″), and the NFKC
  form when they differ only by such a variant (𝛂 and α give α);
- a source that gives one name two values contradicts itself and doesn't count for that name, and a
  pdf2svg entry whose own note (or ``unicodeName``) names another character counts as two values;
- H-numbers and afii names mean the same glyph in every font of their family, so they're compared
  family-wide; Advent's C-numbers differ from font to font (C20 is ≤ in AdvP4C4E74 and an accent in
  AdvP4C4E59), so each Adv font is its own group;
- a value that isn't a character a page could show (a lone combining mark, a control, a format or
  private-use character) never goes in, and open-paleo's accents and skipped logos count as values
  that dissent;
- a name no paper settled, whose sources disagree only on how to write one sign, goes in when every
  value they give maps to the same character in Unicode's confusables data (UTS #39) and at least
  two sources give that exact character: ``∼`` against ``~``, ``~``, ``~`` is ``~``. Confusables pairs
  look-alikes, not signs that mean the same (``′`` with ``'``), so the two-source rule still holds. It never touches a name in
  ``PROVEN`` or ``DECIDED``, and a dispute between different signs stays out;
- every name in ``PROVEN`` or ``DECIDED`` must come out with its value, or nothing is written.

usage: build_glyphnames.py --sources DIR [--fetch] [--out FILE] [--report FILE] [--check]
  --fetch    download the pinned files into DIR first (the only step that uses the network)
  --check    rebuild and compare with --out instead of writing it (exit 1 on a difference)
Every file is checked against its SHA-256 before it's read. Nothing from a source is executed:
the Python source is read with ``ast``, the TypeScript one with regular expressions.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import sys
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET
from collections import defaultdict
from pathlib import Path

RAW = "https://raw.githubusercontent.com"
DOCLING = "843d4ee7213d5504e1cf62ae0131471bb44b066d"
PDF2SVG = "30f0bf8a0c39bfa65e30c2eb3ed4f96b9fdd744d"
EVIDENCE_MCP = "b68b4c9c578a352046c9622354494419e90fc04e"
OPEN_PALEO = "a730a7e1e5e46418a8eb398291f7c3736657bf68"
DOCUMENTS_JS = "5035258dfcf015268ef3f52ff333229ea51cd32d"
UNICODE = "18.0.0"
P2S = f"{RAW}/ContentMine/pdf2svg/{PDF2SVG}/src/main/resources/org/xmlcml/pdf2svg/codepoints"

SOURCES = [
    {"id": "docling-parse", "licence": "MIT", "repo": "https://github.com/docling-project/docling-parse",
     "commit": DOCLING, "files": [
         ("docling_parse/pdf_resources/glyphs/custom/MathematicalPi/MathematicalPi.dat",
          f"{RAW}/docling-project/docling-parse/{DOCLING}/docling_parse/pdf_resources/glyphs/custom/MathematicalPi/MathematicalPi.dat",
          "effe9c2ca001d496b4060c8eb84e0b215fa3ded01efc0619cb6cff525d9506f7"),
         ("LICENSE", f"{RAW}/docling-project/docling-parse/{DOCLING}/LICENSE",
          "002c2696d92b5c8cf956c11072baa58eaf9f6ade995c031ea635c6a1ee342ad1")]},
    {"id": "pdf2svg", "licence": "Apache-2.0", "repo": "https://github.com/ContentMine/pdf2svg",
     "commit": PDF2SVG, "files": [
         (f"codepoints/defacto/mathpi{i}.xml", f"{P2S}/defacto/mathpi{i}.xml", sha) for i, sha in [
             (1, "922727adaadaca9df13d9a5ca43c417732b44c4e5d25b9b770ab6279e968dc45"),
             (2, "596d372a7b9f0ee39c0b53d5a5222676781040c0e63e423fef90cf9d95e75950"),
             (3, "4468c877f22f4b814a161b2abeb769d1bfaecf297b9d1f8701113cc6fb13efbe"),
             (4, "2aba159c0ed2b5ed5ca9b6a2df5f20891e2322115b04628a5192cdf33d93a05a"),
             (5, "e69ba84436a0d431f58aaf42c7f06513d3a406f62529ea9853a5ca04e7a7d365"),
             (6, "b3c4832ef084dacb9e4bfdf6e25a14841d3f965512fe801da8eec9c3cd004052")]] + [
         (f"codepoints/misc/{name}.xml", f"{P2S}/misc/{name}.xml", sha) for name, sha in [
             ("mathpack10", "cfd5bfc86420f3a72a170566e52432fd8d1bff7c2cc02a2fc2f338873894d5a6"),
             ("mathpack13", "3edabd0fa7bdbe58d2b0a883d0f1ad7d1f3d303b8930bcc57ea3e43aba31abfd"),
             ("AdvP4C4E74", "5196a10b8d2aa8d63d5e3c84a28a4d80a02d5fa0a5ab959751e0427f908a301f"),
             ("advPSSym", "dd35b7cf247f279b2b591b8ba2fdcba1c14795b07e1991f47a7b298b1090c5a4"),
             ("AdvP4C4E59", "95c1b88b9ca0e5fa214e5228ef15c1d54e91413b0264ee32751644f6f218e728"),
             ("AdvMacMthSyN", "4871f119b889e9b908b67f7e3e949da61782cd571b96b0ae03efc6103337ffa8"),
             ("advmt_sy", "9c1c9159eaa13664b5c55117b148b41edfac8b1dee4a02bb1246df98f6233cca"),
             ("AdvP697C", "f0508442fd6cc6b1ace94cb6ce5621dab1a81e750ff702d4d3ce651daa5703bf"),
             ("AdvT377", "ffe2e497cd06db2f63fbd5ce7505b3484e65dcad14657706203da428bbb8aa54"),
             ("advPSMP1", "4817afe579f54930a09ec7d5dc32453416c414ba0cbe3dd5290e4f207e3321ec")]]},
    {"id": "evidence-mcp", "licence": "MIT", "repo": "https://github.com/forever-healthy/evidence-mcp",
     "commit": EVIDENCE_MCP, "files": [
         ("src/glyph-names.ts", f"{RAW}/forever-healthy/evidence-mcp/{EVIDENCE_MCP}/src/glyph-names.ts",
          "083058791784b938cd10d45e4888237bc1bfaff63d3c93d8ae0f827addcc791b"),
         ("LICENSE", f"{RAW}/forever-healthy/evidence-mcp/{EVIDENCE_MCP}/LICENSE",
          "c7cabc82d82891065a73d93cb6ac5d139fdc2c154e03b7fdf260fd493130c84f")]},
    {"id": "open-paleo", "licence": "MIT", "repo": "https://github.com/open-paleo/corpus",
     "commit": OPEN_PALEO, "files": [
         ("src/corpus/repair/symbols.py", f"{RAW}/open-paleo/corpus/{OPEN_PALEO}/src/corpus/repair/symbols.py",
          "ec3328e4afd670e9fc85efe7314e7f0f20013a0b5883243a669df12914756312"),
         ("LICENSE", f"{RAW}/open-paleo/corpus/{OPEN_PALEO}/LICENSE",
          "ab363adbd1ab2d79bfbcbbafa6e189eb86b3e38af92b265172948a5a13bb69ee")]},
    {"id": "documents.js", "licence": "MIT", "repo": "https://github.com/ExaDev/documents.js",
     "commit": DOCUMENTS_JS, "files": [
         ("packages/pdf-codec/src/verified-glyph-tables-advent.ts",
          f"{RAW}/ExaDev/documents.js/{DOCUMENTS_JS}/packages/pdf-codec/src/verified-glyph-tables-advent.ts",
          "e397509b0441bf325ef32c5fbc29dca4616a53f5b9a1327afe14d0c12d073958"),
         ("LICENSE", f"{RAW}/ExaDev/documents.js/{DOCUMENTS_JS}/LICENSE",
          "cf7829eff583e4a1d96ea6621f9ae62fdf60d653e0d36e99b18758fcae26ab00")]},
]

# Not a glyph table: Unicode's confusables, which say when two values are the same sign (the same-sign
# step). Pinned to its versioned path, never ``latest``.
CONFUSABLES = {"id": "unicode-confusables", "licence": "Unicode-3.0", "version": UNICODE,
               "repo": "https://www.unicode.org/reports/tr39/", "files": [
                   ("security/confusables.txt", f"https://www.unicode.org/Public/{UNICODE}/security/confusables.txt",
                    "6ed3ee967c9dfdf6677d563c9985182fbc50a2efb7d6059cd57b2e2ce18f5b92")]}

# Unicode's data files carry no licence file of their own; this is the Unicode License v3,
# https://www.unicode.org/license.txt as of 2026-12-15
UNICODE_NOTICE = "\n\n".join([
    ('UNICODE LICENSE V3'),
    ('COPYRIGHT AND PERMISSION NOTICE'),
    ('Copyright © 1991-2026 Unicode, Inc.'),
    ('NOTICE TO USER: Carefully read the following legal agreement. BY DOWNLOADING, INSTALLING, COPYING OR '
     'OTHERWISE USING DATA FILES, AND/OR SOFTWARE, YOU UNEQUIVOCALLY ACCEPT, AND AGREE TO BE BOUND BY, ALL '
     'OF THE TERMS AND CONDITIONS OF THIS AGREEMENT. IF YOU DO NOT AGREE, DO NOT DOWNLOAD, INSTALL, COPY, '
     'DISTRIBUTE OR USE THE DATA FILES OR SOFTWARE.'),
    ('Permission is hereby granted, free of charge, to any person obtaining a copy of data files and any '
     'associated documentation (the "Data Files") or software and any associated documentation (the '
     '"Software") to deal in the Data Files or Software without restriction, including without limitation '
     'the rights to use, copy, modify, merge, publish, distribute, and/or sell copies of the Data Files or '
     'Software, and to permit persons to whom the Data Files or Software are furnished to do so, provided '
     'that either (a) this copyright and permission notice appear with all copies of the Data Files or '
     'Software, or (b) this copyright and permission notice appear in associated Documentation.'),
    ('THE DATA FILES AND SOFTWARE ARE PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, '
     'INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND '
     'NONINFRINGEMENT OF THIRD PARTY RIGHTS.'),
    ('IN NO EVENT SHALL THE COPYRIGHT HOLDER OR HOLDERS INCLUDED IN THIS NOTICE BE LIABLE FOR ANY CLAIM, '
     'OR ANY SPECIAL INDIRECT OR CONSEQUENTIAL DAMAGES, OR ANY DAMAGES WHATSOEVER RESULTING FROM LOSS OF '
     'USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS ACTION, ARISING '
     'OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THE DATA FILES OR SOFTWARE.'),
    ('Except as contained in this notice, the name of a copyright holder shall not be used in advertising '
     'or otherwise to promote the sale, use or other dealings in these Data Files or Software without '
     'prior written authorization of the copyright holder.'),
])

# pdf2svg has no LICENSE file; each codepoint file carries this header (its author's address left out)
PDF2SVG_NOTICE = ("Copyright (C) 2012 pm286. Licensed under the Apache License, Version 2.0 (the \"License\"); "
                  "you may not use this file except in compliance with the License. You may obtain a copy of the "
                  "License at http://www.apache.org/licenses/LICENSE-2.0. Unless required by applicable law or "
                  "agreed to in writing, software distributed under the License is distributed on an \"AS IS\" "
                  "BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the "
                  "License for the specific language governing permissions and limitations under the License.")

# group -> (the fonts it applies to, subset tag stripped; the names it holds)
GROUPS: dict[str, tuple[tuple[str, ...], str]] = {
    "MathematicalPi": (("MathematicalPi-One", "MathematicalPi-One-Italic", "MathPiOne", "MathematicalPi-Two",
                        "MathematicalPi-Three", "MathematicalPi-Four", "MathematicalPi-Five", "MathematicalPi-Six",
                        "Universal-GreekwithMathPi"), r"H[SV]?[0-9]+"),
    "MathPack": (("MathPackTen", "MathPackThirteen"), r"afii[0-9]+"),
    "AdvP4C4E74": (("AdvP4C4E74",), r"C[0-9]+"),
    "AdvP4C4E59": (("AdvP4C4E59",), r"C[0-9]+"),
    "AdvPSSym": (("AdvPSSym",), r"C[0-9]+"),
    "AdvMacMthSyN": (("AdvMacMthSyN", "AdvMacms"), r"C[0-9]+"),
    "AdvMT_SY": (("AdvMT_SY", "ADVMT_SY"), r"C[0-9]+"),
    "AdvP697C": (("AdvP697C",), r"C[0-9]+"),
    "AdvT377": (("AdvT377",), r"C[0-9]+"),
    "AdvPSMP1": (("AdvPSMP1",), r"C[0-9]+"),
}
# pdf2svg file -> group (its own fontFamilySets/nonStandardFontFamilySet.xml binds them so)
PDF2SVG_GROUP = {**{f"mathpi{i}": "MathematicalPi" for i in range(1, 7)}, "mathpack10": "MathPack",
                 "mathpack13": "MathPack", "AdvP4C4E74": "AdvP4C4E74", "advPSSym": "AdvPSSym",
                 "AdvP4C4E59": "AdvP4C4E59", "AdvMacMthSyN": "AdvMacMthSyN", "advmt_sy": "AdvMT_SY",
                 "AdvP697C": "AdvP697C", "AdvT377": "AdvT377", "advPSMP1": "AdvPSMP1"}
# a font name a source uses -> group
FONT_GROUP = {font: group for group, (fonts, _) in GROUPS.items() for font in fonts}

# Read off rendered pages by OCR on real papers (2026-11-11 and 2026-12-09); the table must agree.
PROVEN = {("MathematicalPi", "H11005"): "=", ("MathematicalPi", "H11021"): "<",
          ("MathematicalPi", "H11022"): ">", ("AdvP4C4E74", "C2"): "×", ("AdvP4C4E74", "C14"): "°",
          ("AdvP4C4E74", "C15"): "•", ("AdvP4C4E74", "C20"): "≤", ("AdvP4C4E74", "C21"): "≥",
          ("AdvPSSym", "C176"): "°"}

# Disputed names settled by the glyph's outline in a real paper's embedded font program, read against
# a glyph of the same program the table already holds (2026-12-15). The value must still be one at
# least two sources give; the outline only chooses between the sources' values.
DECIDED = {
    # the bar is the crossbar of the same font's H11001 (+): same extent, same axis, same advance
    ("MathematicalPi", "H11002"): "−",
    # the bar sits on the axis of the same font's C2 (×), with its advance
    ("AdvP4C4E74", "C0"): "−",
}

Votes = dict[tuple[str, str], dict[str, set[str]]]   # (group, name) -> source -> values


def _local(src: dict, path: str) -> str:
    return f"{src['id']}/{path}"


def fetch(root: Path) -> None:
    for src in [*SOURCES, CONFUSABLES]:
        for path, url, _sha in src["files"]:
            dest = root / _local(src, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with urllib.request.urlopen(url, timeout=60) as resp:        # noqa: S310 - pinned https URLs
                dest.write_bytes(resp.read())


def read(root: Path, src: dict, path: str) -> str:
    sha = next(s for p, _u, s in src["files"] if p == path)
    data = (root / _local(src, path)).read_bytes()
    got = hashlib.sha256(data).hexdigest()
    if got != sha:
        sys.exit(f"{src['id']} {path}: SHA-256 {got}, expected {sha}")
    return data.decode("utf-8")


def confusables(root: Path) -> dict[str, str]:
    """One character -> the character(s) it is confusable with, from UTS #39's ``confusables.txt``."""
    out: dict[str, str] = {}
    for line in read(root, CONFUSABLES, CONFUSABLES["files"][0][0]).splitlines():
        fields = [f.strip() for f in line.split("#", 1)[0].split(";")]
        if len(fields) < 2 or " " in fields[0]:
            continue
        out[chr(int(fields[0], 16))] = "".join(chr(int(c, 16)) for c in fields[1].split())
    return out


def _vote(votes: Votes, group: str | None, name: str, source: str, value: str) -> None:
    if group is None or not re.fullmatch(GROUPS[group][1], name):
        return
    votes[(group, name)].setdefault(source, set()).add(value)


def _text(value: str) -> str:
    return unicodedata.normalize("NFC", value)


def from_docling(root: Path, votes: Votes) -> None:
    src = SOURCES[0]
    for line in read(root, src, src["files"][0][0]).splitlines():
        if ";" not in line:
            continue
        name, codes = line.split(";", 1)
        text = "".join(chr(int(c, 16)) for c in codes.split())
        _vote(votes, "MathematicalPi", name.strip(), "docling-parse", _text(text))


def from_pdf2svg(root: Path, votes: Votes) -> None:
    src = SOURCES[1]
    for path, _url, _sha in src["files"]:
        group = PDF2SVG_GROUP[Path(path).stem]
        tree = ET.fromstring(read(root, src, path))                      # noqa: S314 - pinned, hash-checked
        for cp in tree.iter("codePoint"):
            name, uni = cp.get("name") or "", cp.get("unicode") or ""
            note = (cp.get("note") or cp.get("unicodeName") or "").strip()
            m = re.fullmatch(r"U\+([0-9A-Fa-f]{4,6})", uni)
            if not m:
                continue
            ch = chr(int(m.group(1), 16))
            _vote(votes, group, name, "pdf2svg", _text(ch))
            named = unicodedata.name(ch, "")
            if note and named and note.upper() != named and _looks_like_a_name(note):
                try:
                    other = unicodedata.lookup(note.upper())
                except KeyError:
                    continue
                _vote(votes, group, name, "pdf2svg", _text(other))          # its own note dissents


def _looks_like_a_name(note: str) -> bool:
    return bool(re.fullmatch(r"[A-Z][A-Z0-9 \-]+", note.upper())) and len(note.split()) >= 2


def from_evidence_mcp(root: Path, votes: Votes) -> None:
    src = SOURCES[2]
    text = read(root, src, "src/glyph-names.ts")
    pi = re.search(r"PI_NAMES[^=]*=\s*\{(.*?)\n\};", text, re.S)
    fam = re.search(r"FAMILY_NAMES[^=]*=\s*\{(.*?)\n\};", text, re.S)
    if not pi or not fam:
        sys.exit("evidence-mcp: PI_NAMES or FAMILY_NAMES not found")
    for name, value in re.findall(r"""(\w+|"[^"]+"):\s*"([^"]*)\"""", pi.group(1)):
        name = name.strip('"')
        group = "MathematicalPi" if re.fullmatch(r"H[SV]?[0-9]+", name) else (
            "MathPack" if re.fullmatch(r"afii[0-9]+", name) else None)
        _vote(votes, group, name, "evidence-mcp", _text(value))
    for family, body in re.findall(r"(\w+):\s*\{([^}]*)\}", fam.group(1)):
        for name, value in re.findall(r"""(\w+):\s*"([^"]*)\"""", body):
            _vote(votes, FONT_GROUP.get(family), name, "evidence-mcp", _text(value))


def from_open_paleo(root: Path, votes: Votes) -> None:
    src = SOURCES[3]
    tree = ast.parse(read(root, src, "src/corpus/repair/symbols.py"))
    lists: dict[str, list[str]] = {}

    def strs(node: ast.AST) -> list[str]:
        if isinstance(node, ast.Name):
            return lists.get(node.id, [])
        return [e.value for e in getattr(node, "elts", []) if isinstance(e, ast.Constant) and isinstance(e.value, str)]

    def add(families: list[str], name: str, kind: str, value: str) -> None:
        val = _text(value) if kind == "SYM" else f"<{kind.lower()}:{value}>"
        for family in families:
            _vote(votes, FONT_GROUP.get(family), name, "open-paleo", val)

    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name) \
                and isinstance(node.value, ast.List):
            lists[node.targets[0].id] = strs(node.value)
        elif isinstance(node, ast.For) and isinstance(node.iter, ast.List):
            call = node.body[0].value if node.body and isinstance(node.body[0], ast.Expr) else None
            if isinstance(call, ast.Call) and getattr(call.func, "id", "") == "_add":
                families, kind = strs(call.args[0]), call.args[2].id
                for pair in node.iter.elts:
                    name, value = (e.value for e in pair.elts)
                    add(families, name, kind, value)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and \
                getattr(node.value.func, "id", "") == "_add":
            a = node.value.args
            add(strs(a[0]), a[1].value, a[2].id, a[3].value)


def from_documents_js(root: Path, votes: Votes) -> None:
    src = SOURCES[4]
    text = read(root, src, src["files"][0][0])
    for family, body in re.findall(r'family:\s*"(\w+)",\s*glyphs:\s*\{([^}]*)\}', text):
        for name, value in re.findall(r'(\w+):\s*"((?:[^"\\]|\\.)*)"', body):
            _vote(votes, FONT_GROUP.get(family), name, "documents.js", _text(json.loads(f'"{value}"')))


def _showable(text: str) -> bool:
    if not text or text.startswith("<") and text.endswith(">") and len(text) > 2:
        return False
    if unicodedata.category(text[0]) in ("Mn", "Me"):
        return False
    return all(unicodedata.category(ch) not in ("Cc", "Cf", "Co", "Cs", "Cn") and ch != "�" for ch in text)


def _settled(by_source: dict[str, set[str]], value: str) -> dict[str, str] | None:
    """The values ``value`` overrules, by source, when at least two sources give it; else None."""
    norm = unicodedata.normalize("NFKC", value)
    agree = [s for s, v in by_source.items() if len(v) == 1 and unicodedata.normalize("NFKC", next(iter(v))) == norm]
    if len(agree) < 2:
        return None
    return {s: " / ".join(sorted(v)) for s, v in sorted(by_source.items()) if s not in agree}


def _same_sign(values: set[str], by_source: dict[str, set[str]], confusable: dict[str, str]) -> str | None:
    """The one character every value maps to in the confusables data, when two sources give it exactly."""
    targets = {confusable.get(v, v) if len(v) == 1 else v for v in values}
    if len(targets) != 1:
        return None
    target = next(iter(targets))
    givers = [s for s, v in by_source.items() if v == {target}]
    return target if len(target) == 1 and len(givers) >= 2 else None


def combine(votes: Votes, settled: dict[tuple[str, str], str] | None = None,
            confusable: dict[str, str] | None = None
            ) -> tuple[dict[str, dict[str, str]], dict[str, list[str]], dict[str, dict], dict[str, dict]]:
    """(group -> name -> text, reason -> sorted 'group name' keys left out,
    'group name' -> {"text", "overruled": source -> value} for disputed names a real paper settled,
    'group name' -> {"text", "values": source -> value} for disputed names the same-sign step wrote)."""
    table: dict[str, dict[str, str]] = defaultdict(dict)
    left: dict[str, list[str]] = defaultdict(list)
    overruled: dict[str, dict] = {}
    same_sign: dict[str, dict] = {}
    for (group, name), by_source in sorted(votes.items()):
        key = f"{group} {name}"
        proof = (settled or {}).get((group, name))
        if proof is not None:
            others = _settled(by_source, proof)
            if others and _showable(proof):
                table[group][name] = proof
                overruled[key] = {"text": proof, "overruled": others}
                continue
        if any(len(v) > 1 for v in by_source.values()):
            left["a source contradicts itself"].append(key)
            continue
        exact = {next(iter(v)) for v in by_source.values()}
        values = {unicodedata.normalize("NFKC", v) if not v.startswith("<") else v for v in exact}
        if len(values) > 1:
            sign = None if proof is not None or confusable is None else _same_sign(values, by_source, confusable)
            if sign is not None and _showable(sign):
                table[group][name] = sign
                same_sign[key] = {"text": sign, "values": {s: next(iter(v)) for s, v in sorted(by_source.items())}}
            else:
                left["sources disagree"].append(key)
        elif len(by_source) < 2:
            left["one source only"].append(key)
        else:
            text = next(iter(exact)) if len(exact) == 1 else next(iter(values))
            if _showable(text):
                table[group][name] = text
            else:
                left["not a character a page shows"].append(key)
    return ({g: dict(sorted(n.items(), key=lambda kv: _order(kv[0]))) for g, n in sorted(table.items())},
            dict(left), overruled, same_sign)


def _order(name: str) -> tuple[str, int]:
    m = re.fullmatch(r"([A-Za-z]+)([0-9]+)", name)
    return (m.group(1), int(m.group(2))) if m else (name, 0)


def build(root: Path) -> tuple[dict, dict[str, list[str]], dict[str, dict], dict[str, dict]]:
    votes: Votes = defaultdict(dict)
    from_docling(root, votes)
    from_pdf2svg(root, votes)
    from_evidence_mcp(root, votes)
    from_open_paleo(root, votes)
    from_documents_js(root, votes)
    notices = {}
    for src in SOURCES:                                   # every file is read and checked, licences too
        for path, _u, _s in src["files"]:
            text = read(root, src, path)
            if path == "LICENSE":
                notices[src["id"]] = text.strip()
    notices["pdf2svg"] = PDF2SVG_NOTICE
    table, left, overruled, same_sign = combine(votes, {**DECIDED, **PROVEN}, confusables(root))
    wrong = {k: (table.get(k[0], {}).get(k[1]), v) for k, v in {**DECIDED, **PROVEN}.items()
             if table.get(k[0], {}).get(k[1]) != v}
    if wrong:
        sys.exit(f"the table doesn't hold what real papers proved: {wrong}")
    doc = {
        "about": "What the private glyph names of math Pi fonts draw. Generated by tools/build_glyphnames.py "
                 "from the sources below; don't edit it by hand (DESIGN §15.2).",
        "rule": "A name is here only when at least two sources give it the same character, compared in NFKC, "
                "and no source gives it another, unless a real paper settled a dispute between the sources' "
                "own values, or every value they give is the same sign in Unicode's confusables data and "
                "two sources give that exact character; H and afii names are compared across their font family, C names per Adv font. "
                "The exact character is kept when every source gives the same one.",
        "sources": [{"id": s["id"], "licence": s["licence"], "repo": s["repo"], "commit": s["commit"],
                     "files": [{"path": p, "sha256": h} for p, _u, h in s["files"]],
                     "notice": notices[s["id"]]} for s in SOURCES],
        "same_sign": {"id": CONFUSABLES["id"], "licence": CONFUSABLES["licence"], "repo": CONFUSABLES["repo"],
                      "version": CONFUSABLES["version"],
                      "files": [{"path": u, "sha256": h} for _p, u, h in CONFUSABLES["files"]],
                      "notice": UNICODE_NOTICE},
        "groups": {g: {"fonts": list(GROUPS[g][0]), "names": names} for g, names in table.items()},
    }
    return doc, left, overruled, same_sign


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sources", type=Path, required=True)
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "src/pdfintake/pdf/glyphnames.json")
    ap.add_argument("--report", type=Path)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.fetch:
        fetch(args.sources)
    doc, left, overruled, same_sign = build(args.sources)
    text = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"
    if args.report:
        args.report.write_text(json.dumps({"kept": sum(len(g["names"]) for g in doc["groups"].values()),
                                           "settled_by_a_paper": overruled, "same_sign": same_sign,
                                           "left_out": left},
                                          ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    if args.check:
        same = args.out.exists() and args.out.read_text(encoding="utf-8") == text
        print("glyphnames.json is current" if same else "glyphnames.json differs from a rebuild")
        sys.exit(0 if same else 1)
    args.out.write_text(text, encoding="utf-8")
    kept = sum(len(g["names"]) for g in doc["groups"].values())
    print(f"{kept} names in {len(doc['groups'])} groups; left out: " +
          ", ".join(f"{len(v)} {k}" for k, v in sorted(left.items())))


if __name__ == "__main__":
    main()
