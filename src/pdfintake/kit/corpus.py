"""The kit's public corpus: texts pinned by revision and hash, and the fonts the bench pages use.

``packs/<id>/corpus.json`` (DESIGN §3.6) lists what a pack's bench reads:

* ``corpus_id`` (``public-v1`` unless the contributor names another);
* ``texts[]``: ``source``, ``lang``, ``title``, ``revid``, ``url``, ``sha256``, ``licence``;
* ``fonts[]``: ``family``, ``url`` (a notofonts file at a pinned commit or release), ``sha256``,
  ``bytes`` and ``licence`` (``OFL-1.1``); the bench renders with at least two per script;
* ``pages``: how many ``prose``, ``form``, ``microprint`` and ``mixed_script`` pages to render;
* ``bilingual``, only in a corpus that asks for it: pages that hold the pack's language and a second one in
  the same script (``Bilingual``). ``texts`` then holds texts in that second language too, which no other
  kind of page uses;
* ``sweep_mixed``, only in a corpus that asks for it: pages with lines in another script, used only by the
  mixed-script sweep (``SweepMixed``);
* ``scans``, only in a corpus that has some: pages of scanned books whose text people proofread on Wikisource
  (``CorpusScan``). They get figures of their own and count in no average.

The texts are fetched at bench time by revision id and never committed, so the MIT repo doesn't
redistribute CC BY-SA text. A Wikipedia text is pinned through Wikidata: the item's article in the
pack's language, its current revision id, and the SHA-256 of that revision's raw wikitext. A
revision never changes, so a different hash later is drift (``IntegrityError``), never an update.
Bokmål (``nb``) has no Wikipedia of its own code: its articles come from ``no``, the Norwegian one.

Allowed licences (``LICENCES``): public domain, CC0, CC BY, CC BY-SA, and government text the law
excludes from copyright. Anything else is a stop-and-ask point for the contributor (add-a-language.md).

A ``url`` text must come from an allowlisted host (``TEXT_HOST_RES``: Wikipedia, Wikisource,
Project Gutenberg, EUR-Lex), checked when it is pinned and every time ``corpus.json`` loads, so
``kit verify`` refuses any other host before CI fetches anything.

Every download goes through ``_http_get`` (https only, a size cap, no redirect off https), which the
tests replace; nothing here runs during ``pdfintake run``. The scanned books alone come through
``_download_scan``, which stays on Wikimedia's file host, keeps to the size limit while it reads, and
asks for one file at a time. They are kept in the kit's work folder and never committed either.

A Wikisource page names the person who proofread it (``<pagequality … user="…">``). The raw text
in the work folder still has that name, because its hash is over the whole page. It goes nowhere else:
``wikisource_page_text`` drops it with the page's header, and no message quotes a page's text.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import unicodedata
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ..errors import IntegrityError, PackError, UsageError

CORPUS_FILE = "corpus.json"
DEFAULT_CORPUS_ID = "public-v1"
PAGE_KINDS: tuple[str, ...] = ("prose", "form", "microprint", "mixed_script")
DEFAULT_PAGES: Mapping[str, int] = {"prose": 4, "form": 2, "microprint": 1, "mixed_script": 1}
MAX_PAGES_PER_KIND = 50
SWEEP_KIND = "mixed_sweep"               # the pages ``sweep_mixed`` asks for: ``kit bench --sweep`` alone reads them
SCAN_KIND = "scan"                       # the scanned book pages of ``scans``
# The kinds of page that count in no average, worst page or time: each has figures of its own instead.
KINDS_APART: tuple[str, ...] = ("bilingual", SWEEP_KIND, SCAN_KIND)
MIN_BILINGUAL_PAGES = 8
MAX_BILINGUAL_LETTERS = 40
STRAY_WORDS = 5      # words with a letter of the second language that the pack's own texts may hold (foreign names)
LICENCES: tuple[str, ...] = ("public-domain", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0", "government-public")
# Languages whose Wikipedia goes by another code: Bokmål's is the Norwegian one, nowiki on no.wikipedia.org.
# py3langid says these codes too, and never "nb" (``kit init`` reads the table for that).
WIKIPEDIA_CODES: Mapping[str, str] = {"nb": "no"}
WIKIPEDIA_LICENCE = "CC-BY-SA-4.0"
FONT_LICENCE = "OFL-1.1"
# The Wikisources a scanned page's text may come from, with the licence each site states for its text; read
# from the sites' own rights information on 2026-12-23. Another one is a code change, once its licence is
# checked and written into docs/add-a-language.md.
SCAN_WIKIS: Mapping[str, str] = {"no": "CC-BY-SA-4.0", "da": "CC-BY-SA-4.0", "sv": "CC-BY-SA-4.0",
                                 "hu": "CC-BY-SA-4.0", "th": "CC-BY-SA-4.0", "vi": "CC-BY-SA-4.0"}
SCAN_HOST = "upload.wikimedia.org"
SCAN_FILE_LICENCES: tuple[str, ...] = ("public-domain", "CC0-1.0")
SCAN_QUALITIES: tuple[int, ...] = (3, 4)            # Wikisource's levels: proofread, and checked by a second person
MIN_SCAN_BOOKS = 3
MAX_SCAN_BYTES = 60 * 1000 * 1000
MAX_TEXT_BYTES = 8 * 1024 * 1024
MAX_FONT_BYTES = 10 * 1024 * 1024
MAX_API_BYTES = 2 * 1024 * 1024
TIMEOUT_S = 60.0
BUSY_TRIES = 3                           # how often Wikimedia is asked for a file while it answers "too many requests"
BUSY_WAIT_S = 5.0                        # the wait between two tries when the answer names none
MAX_BUSY_WAIT_S = 120.0                  # the longest wait it can ask for
USER_AGENT = "pdfintake-kit/1.0 (https://github.com/RazorII/pdfintake)"

_ID_RE = re.compile(r"[a-z0-9-]{1,40}")
_LANG_RE = re.compile(r"[a-z]{2,3}")
_QID_RE = re.compile(r"Q[1-9][0-9]{0,11}")
_SHA_RE = re.compile(r"[0-9a-f]{64}")
_WIKI_HOST_RE = re.compile(r"[a-z]{2,3}(-[a-z]+)?\.wikipedia\.org")
# The hosts a ``url`` text may come from. ``kit verify --rebench`` fetches corpus texts in CI on a
# contributor's pull request, so a text host is allowlisted like a model or font host: a Wikimedia
# wiki (public-domain texts on Wikisource), Project Gutenberg, and EUR-Lex for EU law, which is
# excluded from copyright. Another host is a code change (decided 2026-11-05).
TEXT_HOST_RES: tuple[re.Pattern[str], ...] = (
    _WIKI_HOST_RE,
    re.compile(r"[a-z]{2,3}(-[a-z]+)?\.wikisource\.org"),
    re.compile(r"(www\.)?gutenberg\.org"),
    re.compile(r"eur-lex\.europa\.eu"),
)
_SOURCES = ("wikipedia", "url")
# A page of a scanned book on Wikisource: the wiki's own word for "Page", the file on Commons, the page's number.
_SCAN_TITLE_RE = re.compile(r"([^:/|<>\[\]{}#]{1,40}):([^:/|<>\[\]{}#]+\.pdf)/([1-9][0-9]{0,4})", re.I)


@dataclass(frozen=True)
class CorpusText:
    source: str          # "wikipedia" or "url"
    lang: str
    title: str
    revid: int           # 0 for a text that isn't a wiki revision
    url: str
    sha256: str          # of the raw bytes fetched from ``url``
    licence: str


@dataclass(frozen=True)
class Bilingual:
    """The bilingual pages a corpus asks for. ``letters`` are those of the second language that the pack's own
    doesn't have; ``floor`` is the share of the words holding one of them that a reader set must get exactly
    right in every condition, before the fills. Both are None in a corpus that only wants the word figure.

    A letter that the pack's own language has too is refused (``shared_letters``, and the pack's must-survive
    letters in ``bench.check_bilingual``): the pack's readers write it anyway, so its words would hold the share
    up when the repair for the second language is missing."""

    lang: str
    pages: int
    letters: str | None = None
    floor: float | None = None


@dataclass(frozen=True)
class SweepMixed:
    """The pages with lines in ``script`` that a corpus asks for, for the mixed-script sweep alone. ``font`` is the
    family of the corpus font that draws those lines; no other page is drawn with it, so asking for these
    pages changes none of the others. ``kit corpus`` refuses a font that the pack's own pages already use."""

    script: str
    pages: int
    font: str


@dataclass(frozen=True)
class CorpusScan:
    """One page of a scanned book: the PDF on Wikimedia Commons that holds it, and the revision of the Wikisource
    page with its proofread text. Several pages of one book name the same file."""

    lang: str
    url: str
    sha256: str          # of the PDF
    bytes: int
    file_licence: str    # the scan's own, from the file's page on Commons
    page: int            # from 1
    wiki: str            # the Wikisource's code: Bokmål (``nb``) is on ``no``
    title: str
    revid: int
    text_sha256: str     # of the revision's raw wikitext
    licence: str         # the proofread text's
    quality: int         # Wikisource's level, one of ``SCAN_QUALITIES``


@dataclass(frozen=True)
class Corpus:
    corpus_id: str
    texts: tuple[CorpusText, ...]
    fonts: tuple[dict[str, Any], ...]
    pages: Mapping[str, int]
    bilingual: Bilingual | None = None
    sweep_mixed: SweepMixed | None = None
    scans: tuple[CorpusScan, ...] = ()


# --------------------------------------------------------------------------- the network (tests replace it)

def _tls() -> Any:
    import ssl

    ctx = ssl.create_default_context()
    try:
        import certifi

        ctx.load_verify_locations(cafile=certifi.where())
    except ImportError:
        pass
    return ctx


def _download_error(url: str, exc: Exception) -> PackError:
    """``exc`` as the kit's error for a download that failed, with the status and the wait the server asked for."""
    code = getattr(exc, "code", None)
    status = code if isinstance(code, int) else None
    after = getattr(exc, "headers", None)
    asked = after.get("Retry-After") if status in (429, 503) and after is not None else None
    out = PackError("kit_download", f"couldn't download {url}: {type(exc).__name__}: {exc}", url=url, status=status,
                    **({"retry_after": str(asked)} if asked else {}))
    if status is not None:
        exc.close()                                # type: ignore[attr-defined]  # the answer's connection
    return out


def _http_get(url: str, *, cap: int) -> bytes:
    """GET ``url`` over https and return the body, refusing more than ``cap`` bytes."""
    import urllib.request

    if urllib.parse.urlsplit(url).scheme != "https":
        raise PackError("kit_download", f"only https downloads are allowed: {url}")
    ctx = _tls()
    text_host = text_host_allowed(url)

    class _HttpsOnly(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
            if urllib.parse.urlsplit(newurl).scheme != "https":
                fp.close()
                raise PackError("kit_download", f"{url} redirects off https")
            if text_host and not text_host_allowed(newurl):     # a corpus text stays on the allowlist
                fp.close()
                raise PackError("kit_download", f"{url} redirects off the corpus text hosts")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=ctx), _HttpsOnly())
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with opener.open(req, timeout=TIMEOUT_S) as resp:
            body = resp.read(cap + 1)
    except PackError:
        raise
    except Exception as exc:
        raise _download_error(url, exc) from None
    if len(body) > cap:
        raise PackError("kit_download", f"{url} is larger than {cap} bytes", url=url)
    return body


def _get_json(url: str) -> Any:
    try:
        return json.loads(_http_get(url, cap=MAX_API_BYTES).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PackError("kit_download", f"{url} didn't answer with JSON", url=url) from None


def _wait_s(retry_after: Any) -> float:
    """The seconds a ``Retry-After`` header asks for (a number, or a date), within ``MAX_BUSY_WAIT_S``."""
    from datetime import datetime, timezone
    from email.utils import parsedate_to_datetime

    if retry_after is None:
        return BUSY_WAIT_S
    try:
        if str(retry_after).strip().isdecimal():
            seconds = float(str(retry_after).strip())
        else:
            when = parsedate_to_datetime(str(retry_after))
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return BUSY_WAIT_S
    return min(max(seconds, 0.0), MAX_BUSY_WAIT_S)


def _politely(get: Callable[[], Any]) -> Any:
    """What ``get`` downloads from Wikimedia. When the server says there are too many requests, the next try waits
    as long as it asks for; after ``BUSY_TRIES`` the download has failed, which says nothing about the pin."""
    for left in reversed(range(BUSY_TRIES)):
        try:
            return get()
        except PackError as exc:
            if exc.detail.get("status") not in (429, 503):
                raise
            if not left:
                raise PackError("kit_download", f"Wikimedia is busy, try again later: {exc.detail.get('url')}",
                                url=exc.detail.get("url"), status=exc.detail["status"]) from None
            time.sleep(_wait_s(exc.detail.get("retry_after")))
    raise AssertionError("unreachable")


def scan_host_allowed(url: str) -> bool:
    """Whether ``url`` is https on Wikimedia's file host (no user info, no port)."""
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return False
    return (u.scheme == "https" and u.username is None and u.password is None and port in (None, 443)
            and (u.hostname or "").lower() == SCAN_HOST)


def _download_scan(url: str, dest: Path) -> tuple[str, int]:
    """The PDF at ``url`` into ``dest``; its SHA-256 and size. Every redirect must stay on ``SCAN_HOST``. A file
    over ``MAX_SCAN_BYTES`` is refused before it is read when the server names its size, and otherwise as soon
    as it passes the limit. ``dest`` doesn't stay when anything goes wrong."""
    import urllib.request

    class _ScanHost(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
            if not scan_host_allowed(newurl):
                fp.close()
                raise PackError("kit_download", f"{url} redirects off {SCAN_HOST}")
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    if not scan_host_allowed(url):
        raise PackError("kit_download", f"a scan must come from https://{SCAN_HOST}: {url}")
    too_large = PackError("kit_download", f"{url} is larger than {MAX_SCAN_BYTES // 1000000} MB, the limit for a scan",
                          url=url)
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_tls()), _ScanHost())
    digest = hashlib.sha256()
    size = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with opener.open(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=TIMEOUT_S) as resp:
            said = str(resp.headers.get("Content-Length") or "")
            if said.isdecimal() and int(said) > MAX_SCAN_BYTES:
                raise too_large
            with dest.open("wb") as out:
                while chunk := resp.read(min(1 << 20, MAX_SCAN_BYTES + 1 - size)):
                    size += len(chunk)
                    if size > MAX_SCAN_BYTES:
                        raise too_large
                    digest.update(chunk)
                    out.write(chunk)
        if said.isdecimal() and size < int(said):
            raise PackError("kit_download", f"the download of {url} stopped after {size} of {said} bytes", url=url)
        with dest.open("rb") as f:
            if f.read(4) != b"%PDF":
                raise PackError("kit_scan", f"{url} isn't a PDF", url=url)
    except BaseException as exc:                   # Ctrl-C too: half a book is up to 60 MB
        dest.unlink(missing_ok=True)
        if isinstance(exc, PackError) or not isinstance(exc, Exception):
            raise
        raise _download_error(url, exc) from None
    return digest.hexdigest(), size


# --------------------------------------------------------------------------- pinning

def _wiki(lang: str) -> str:
    return WIKIPEDIA_CODES.get(lang, lang)


def wikipedia_raw_url(lang: str, revid: int) -> str:
    return f"https://{_wiki(lang)}.wikipedia.org/w/index.php?oldid={int(revid)}&action=raw"


def pin_wikipedia(lang: str, items: Sequence[str]) -> list[CorpusText]:
    """Pin the ``lang`` Wikipedia article of each Wikidata item (``Q283``): its current revision id
    and the SHA-256 of that revision's raw wikitext. UsageError for a malformed id; PackError when an
    item has no article in that language or an answer can't be read."""
    if not _LANG_RE.fullmatch(lang or ""):
        raise UsageError("kit_usage", f"{lang!r} isn't a Wikipedia language code (two or three letters)")
    wiki = _wiki(lang)
    out: list[CorpusText] = []
    for item in items:
        if not _QID_RE.fullmatch(item or ""):
            raise UsageError("kit_usage", f"{item!r} isn't a Wikidata item id such as Q283")
        q = urllib.parse.urlencode({"action": "wbgetentities", "ids": item, "props": "sitelinks",
                                    "sitefilter": f"{wiki}wiki", "format": "json"})
        data = _get_json(f"https://www.wikidata.org/w/api.php?{q}")
        try:
            title = data["entities"][item]["sitelinks"][f"{wiki}wiki"]["title"]
        except (KeyError, TypeError):
            raise PackError("kit_no_article", f"Wikidata item {item} has no article on {wiki}.wikipedia.org",
                            item=item, lang=lang) from None
        if not isinstance(title, str) or not title or len(title) > 250:
            raise PackError("kit_no_article", f"Wikidata item {item} gave an unusable title", item=item)
        q = urllib.parse.urlencode({"action": "query", "prop": "revisions", "titles": title, "rvprop": "ids",
                                    "format": "json", "formatversion": "2"})
        data = _get_json(f"https://{wiki}.wikipedia.org/w/api.php?{q}")
        try:
            revid = int(data["query"]["pages"][0]["revisions"][0]["revid"])
        except (KeyError, IndexError, TypeError, ValueError):
            raise PackError("kit_no_article", f"{wiki}.wikipedia.org has no revision for item {item}",
                            item=item, lang=lang) from None
        url = wikipedia_raw_url(lang, revid)
        raw = _http_get(url, cap=MAX_TEXT_BYTES)
        out.append(CorpusText("wikipedia", lang, title, revid, url, hashlib.sha256(raw).hexdigest(), WIKIPEDIA_LICENCE))
    return out


def text_host_allowed(url: str) -> bool:
    """Whether ``url`` is https on a host ``TEXT_HOST_RES`` allows (no user info, no port)."""
    try:
        u = urllib.parse.urlsplit(url)
        port = u.port
    except ValueError:
        return False
    if u.scheme != "https" or u.username is not None or u.password is not None or port not in (None, 443):
        return False
    host = (u.hostname or "").lower()
    return any(r.fullmatch(host) for r in TEXT_HOST_RES)


def pin_url(url: str, *, lang: str, title: str, licence: str) -> CorpusText:
    """Pin a plain-text file under a licence ``LICENCES`` allows, from a host ``TEXT_HOST_RES``
    allows (UsageError for anything else)."""
    if licence not in LICENCES:
        raise UsageError("kit_licence", f"licence {licence!r} isn't one the kit allows ({', '.join(LICENCES)}); "
                                        "a text under another licence can't be used")
    if urllib.parse.urlsplit(url).scheme != "https":
        raise UsageError("kit_usage", "a corpus URL must use https")
    if not text_host_allowed(url):
        raise UsageError("kit_text_host", f"{url} isn't on a host the kit fetches corpus texts from "
                                          "(Wikipedia, Wikisource, Project Gutenberg, EUR-Lex)")
    raw = _http_get(url, cap=MAX_TEXT_BYTES)
    return CorpusText("url", lang, title, 0, url, hashlib.sha256(raw).hexdigest(), licence)


def scan_text_url(wiki: str, revid: int) -> str:
    return f"https://{wiki}.wikisource.org/w/index.php?oldid={int(revid)}&action=raw"


def _commons_licence(info: Any) -> str | None:
    """What Commons' own licence fields say: one of ``SCAN_FILE_LICENCES``, another licence's name, or None."""
    meta = info.get("extmetadata")
    fields = [str(v["value"]).strip() for k in ("License", "LicenseShortName")
              if isinstance(v := (meta or {}).get(k), Mapping) and v.get("value")] if isinstance(meta, Mapping) else []
    if not fields:
        return None
    if any(re.match(r"pd\b|public domain\b", f, re.I) for f in fields):
        return "public-domain"
    if any(re.match(r"cc[- ]?0\b", f, re.I) for f in fields):
        return "CC0-1.0"
    return re.sub(r"[^A-Za-z0-9 .-]", "", fields[-1])[:40] or "one the kit doesn't know"


def _book_in(cache: Path, size: int, sha1: Any) -> str | None:
    """The SHA-256 of the book in ``cache`` that has the size and the SHA-1 Commons names, or None."""
    for path in sorted(Path(cache).glob("*.pdf")):
        if path.stat().st_size != size:
            continue
        with path.open("rb") as f:
            if hashlib.file_digest(f, lambda: hashlib.sha1(usedforsecurity=False)).hexdigest() != sha1:
                continue
            f.seek(0)
            if hashlib.file_digest(f, "sha256").hexdigest() == path.stem:
                return path.stem
    return None


def pin_scan(title: str, *, wiki: str, lang: str, file_licence: str, cache: Path) -> CorpusScan:
    """Pin one page of a scanned book, ``Side:Name.pdf/117``: the page's current revision on ``wiki``'s Wikisource
    and the PDF on Commons, both downloaded and hashed (the PDF stays in ``cache`` for the bench, and for the
    book's next page as long as Commons still has the same file).
    ``file_licence`` is what the author read on the file's page on Commons; it is refused when Commons' own
    licence field says something else."""
    if wiki not in SCAN_WIKIS:
        raise UsageError("kit_usage", f"--wiki {wiki!r} isn't a Wikisource the kit takes scanned pages from "
                                      f"({', '.join(SCAN_WIKIS)}); another one is added once its licence is checked")
    if not _LANG_RE.fullmatch(lang or ""):
        raise UsageError("kit_usage", f"{lang!r} isn't a language code (two or three letters)")
    if file_licence not in SCAN_FILE_LICENCES:
        raise UsageError("kit_licence", f"a scan must be in the public domain or CC0 ({', '.join(SCAN_FILE_LICENCES)}), "
                                        f"not {file_licence!r}; the licence stands on the file's page on Commons")
    title = unicodedata.normalize("NFC", " ".join((title or "").replace("_", " ").split()))
    if re.search(r"\.djvu/", title, re.I):
        raise UsageError("kit_usage", f"--scan: {_NO_DJVU}")
    m = _SCAN_TITLE_RE.fullmatch(title)
    if m is None:
        raise UsageError("kit_usage", "--scan takes the title of a scanned page on Wikisource, such as Side:Name.pdf/117")
    prefix, name, page = m.group(1), m.group(2), int(m.group(3))

    q = urllib.parse.urlencode({"action": "query", "prop": "revisions", "titles": title, "rvprop": "ids",
                                "meta": "siteinfo", "siprop": "namespaces", "format": "json", "formatversion": "2"})
    data = _politely(lambda: _get_json(f"https://{wiki}.wikisource.org/w/api.php?{q}"))
    try:
        namespace = str(data["query"]["namespaces"]["104"]["name"])
    except (KeyError, TypeError):
        raise PackError("kit_scan", f"{wiki}.wikisource.org doesn't say how it names its scanned pages") from None
    if namespace.casefold() != prefix.casefold():
        raise UsageError("kit_usage", f"--scan: a scanned page on {wiki}.wikisource.org is called "
                                      f"{namespace}:{name}/{page}")
    try:
        revid = int(data["query"]["pages"][0]["revisions"][0]["revid"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise PackError("kit_scan", f"{wiki}.wikisource.org has no page {title!r}") from None

    q = urllib.parse.urlencode({"action": "query", "prop": "imageinfo", "titles": f"File:{name}",
                                "iiprop": "url|size|sha1|extmetadata", "iiextmetadatafilter": "License|LicenseShortName",
                                "format": "json", "formatversion": "2"})
    data = _politely(lambda: _get_json(f"https://commons.wikimedia.org/w/api.php?{q}"))
    try:
        info = data["query"]["pages"][0]["imageinfo"][0]
        url, size = str(info["url"]).partition("?")[0], int(info["size"])
    except (KeyError, IndexError, TypeError, ValueError):
        raise PackError("kit_scan", f"Wikimedia Commons has no file {name!r}") from None
    said = _commons_licence(info)
    if said not in (None, file_licence):
        raise UsageError("kit_licence", f"--file-licence says {file_licence}, and Commons names another licence for "
                                        f"{name!r}: {said}")
    if size > MAX_SCAN_BYTES:
        raise UsageError("kit_usage", f"{name!r} has {size / 1e6:.0f} MB, and a scan may have "
                                      f"{MAX_SCAN_BYTES // 1000000}; take another book")

    raw = _politely(lambda: _http_get(scan_text_url(wiki, revid), cap=MAX_TEXT_BYTES))
    text = raw.decode("utf-8", errors="replace")
    quality = _page_quality(text)
    if quality not in SCAN_QUALITIES:
        raise UsageError("kit_usage", f"{title!r} isn't proofread yet (level {quality}); take a page of level 3 or 4")
    wikisource_page_text(text, repr(title))                        # a page the kit can't use is refused here
    tmp = Path(cache) / f"scan-{revid}.pdf.tmp"
    here = _book_in(cache, size, info.get("sha1"))
    sha, got = (here, size) if here else _politely(lambda: _download_scan(url, tmp))
    if got != size:
        tmp.unlink(missing_ok=True)
        raise PackError("kit_download", f"{name!r} arrived with {got} bytes, and Commons names {size}; try again later",
                        url=url)
    scan = CorpusScan(lang, url, sha, size, file_licence, page, wiki, title, revid, hashlib.sha256(raw).hexdigest(),
                      SCAN_WIKIS[wiki], int(quality))
    problems = scans_problems([asdict(scan)])
    if problems:
        tmp.unlink(missing_ok=True)
        raise UsageError("kit_usage", f"{title!r} can't be pinned: {'; '.join(problems)}")
    if not here:
        tmp.replace(Path(cache) / f"{sha}.pdf")
    return scan


def font_file(url: str) -> str:
    """The name of the font file at ``url``, which it keeps in the work folder."""
    return urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]


def font_family(url: str) -> str:
    """The family ``pin_font`` names the font at ``url``."""
    name = font_file(url)
    return re.sub(r"[-_](Regular|Bold|Italic)?\.(ttf|otf)$", "", name, flags=re.I) or name


def pin_font(url: str, *, family: str | None = None) -> dict[str, Any]:
    """A corpus font entry for ``url``: a notofonts file at a pinned commit or release (the manifest's
    font allowlist), with its size and SHA-256."""
    from ..langpacks.manifest import source_problems

    problems = source_problems("font", url)
    if problems:
        raise UsageError("kit_font_source", f"{url} isn't an allowed font source: {'; '.join(problems)}")
    raw = _http_get(url, cap=MAX_FONT_BYTES)
    return {"family": family or font_family(url), "url": url, "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw), "licence": FONT_LICENCE}


# --------------------------------------------------------------------------- fetching

def _cache_file(cache: Path | None, sha256: str, suffix: str) -> Path | None:
    return None if cache is None else Path(cache) / f"{sha256}{suffix}"


def _fetch_pinned(url: str, sha256: str, cap: int, cache: Path | None, suffix: str, what: str) -> bytes:
    path = _cache_file(cache, sha256, suffix)
    if path is not None and path.is_file():
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() == sha256:
            return raw
    raw = _http_get(url, cap=cap)
    got = hashlib.sha256(raw).hexdigest()
    if got != sha256:
        raise IntegrityError("corpus_drift", f"{what} at {url} has SHA-256 {got}; corpus.json pins {sha256}. "
                                             "Pin it again with `pdfintake kit corpus` only if the change is expected.",
                             url=url, expected=sha256, actual=got)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
    return raw


def fetch_text(text: CorpusText, *, cache: Path | None = None) -> str:
    """The text's plain words: downloaded (or read from ``cache``), checked against its SHA-256
    (IntegrityError on drift), then stripped of wiki markup for a Wikipedia revision."""
    raw = _fetch_pinned(text.url, text.sha256, MAX_TEXT_BYTES, cache, ".txt", f"{text.title!r}")
    decoded = raw.decode("utf-8", errors="replace")
    plain = wikitext_to_plain(decoded, text.lang) if text.source == "wikipedia" else decoded
    return unicodedata.normalize("NFC", plain)


def scan_place(i: int) -> str:
    """How a message names a scanned page: by its place in ``corpus.json``, never by its text."""
    return f"$.scans[{i}] of corpus.json"


def fetch_scan(scan: CorpusScan, *, place: str, cache: Path) -> Path:
    """The scanned book's PDF in ``cache``, under its SHA-256: downloaded once, however many of its pages are
    used and however often. It gets its name there only when its size and hash are the pinned ones."""
    path = Path(cache) / f"{scan.sha256}.pdf"
    if path.is_file() and path.stat().st_size == scan.bytes:
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() == scan.sha256:
                return path
    tmp = path.with_suffix(".pdf.tmp")
    try:
        got, size = _politely(lambda: _download_scan(scan.url, tmp))
    except PackError as exc:
        raise PackError(exc.code, f"{place}: {exc.message}", **exc.detail) from None
    again = ("A file on Commons can be replaced; look at it, then pin the page again with `pdfintake kit corpus "
             "--scan` only if the change is expected.")
    if size != scan.bytes:
        tmp.unlink(missing_ok=True)
        raise IntegrityError("corpus_drift", f"{place}: {scan.url} has {size} bytes, and corpus.json pins {scan.bytes}. "
                                             f"{again}", url=scan.url, expected=scan.bytes, actual=size)
    if got != scan.sha256:
        tmp.unlink(missing_ok=True)
        raise IntegrityError("corpus_drift", f"{place}: {scan.url} has SHA-256 {got}, and corpus.json pins "
                                             f"{scan.sha256}. {again}", url=scan.url, expected=scan.sha256, actual=got)
    tmp.replace(path)
    return path


def fetch_scan_text(scan: CorpusScan, *, place: str, cache: Path) -> str:
    """The proofread text of a scanned page, checked against its SHA-256, without the page's header and footer."""
    raw = _politely(lambda: _fetch_pinned(scan_text_url(scan.wiki, scan.revid), scan.text_sha256, MAX_TEXT_BYTES,
                                          cache, ".txt", f"{place}: the text")).decode("utf-8", errors="replace")
    if _page_quality(raw) != scan.quality:
        raise PackError("invalid_corpus", f"{place}: its quality is given as {scan.quality}, and the pinned revision "
                                          f"has level {_page_quality(raw)}")
    return wikisource_page_text(raw, place)


def fetch_font(font: Mapping[str, Any], dest: Path) -> Path:
    """The corpus font's file in ``dest`` (downloaded when missing or wrong), hash-checked."""
    name = font_file(str(font["url"]))
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.+-]{0,80}\.(ttf|otf)", name):
        raise PackError("kit_font", f"the corpus font {font['url']} isn't a .ttf or .otf file")
    path = Path(dest) / name
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == font["sha256"]:
        return path
    raw = _fetch_pinned(str(font["url"]), str(font["sha256"]), MAX_FONT_BYTES, None, "", f"font {name}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)
    return path


# --------------------------------------------------------------------------- wikitext to plain text

_COMMENT = re.compile(r"<!--.*?-->", re.S)
_REF = re.compile(r"<ref\b[^>/]*/>|<ref\b[^>]*>.*?</ref\s*>", re.S | re.I)
_BLOCK_TAGS = re.compile(r"<(math|code|pre|gallery|timeline|score|syntaxhighlight|source|table)\b[^>]*>.*?</\1\s*>",
                         re.S | re.I)
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_TEMPLATE = re.compile(r"\{\{[^{}]*\}\}")
_TABLE = re.compile(r"\{\|[^{}]*?\|\}", re.S)
_LINK = re.compile(r"\[\[([^\[\]|]*)(?:\|([^\[\]]*))?\]\]")
_EXT_LINK = re.compile(r"\[(?:https?:)?//[^\s\]]+(?:\s+([^\]]*))?\]")
_HEADING = re.compile(r"^=+\s*(.*?)\s*=+\s*$", re.M)
_LIST_MARK = re.compile(r"^[*#:;]+\s*", re.M)
_ENTITIES = {"&nbsp;": " ", "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&ndash;": "–", "&mdash;": "—"}

# Templates that are part of the sentence: the space or dash between a number and its unit, numbers,
# units, dates and centuries, no-break wrappers, chemical formulas and inline quotations. Each is
# rendered from its own arguments, close to what the wiki shows (checked against es, fr, en, hu, it
# and pt Wikipedia's parser on 2026-11-06): numbers as written, without the wiki's locale grouping,
# and a conversion template's value and unit without the converted value. A unit's power is written
# after the unit as plain digits, the way the wiki's own text reads with its superscript tags removed
# ("m3", "mol−1", like "km2" in a conversion code or m/s<sup>2</sup> in prose). Every other template
# is dropped: references, maintenance tags, infoboxes, language tags, and anything that needs
# typography plain text can't hold: a power of ten (1e30, e9km3, e=, which flattened would read as a
# different number such as "1030") and stacked fractions. Names match case-folded, "_" read as a space.
_EQUALS = "\ue000"      # {{=}} inside another template's argument; "=" itself would split it as name=value
_FIXED_TEMPLATES: Mapping[str, str] = {
    "esd": " ", "nbsp": " ", "sp": " ", "space": " ",
    "snd": " – ", "spaced ndash": " – ", "spaced en dash": " – ",
    "ndash": "–", "endash": "–", "en dash": "–", "mdash": "—", "emdash": "—", "em dash": "—",
    "'": "'", "okina": "ʻ", "etc.": ", etc.", ", etc.": ", etc.", "av jc": "av. J.-C.", "co2": "CO2",
    "=": _EQUALS,
}
_JOINED_TEMPLATES = frozenset({
    "nowrap", "nobr", "lnobr", "nobreak", "tutto attaccato",            # no-break wrappers
    "formatnum", "fmtn", "tagol", "nombre",                              # numbers
    "tmp",                                                               # a temperature and its unit
    "date", "date-",                                                     # dates
})
_FORMULA_TEMPLATES = frozenset({"chem", "chem2", "fchim", "formule chimique"})
_CONVERT_TEMPLATES = frozenset({"convert", "cvt", "converti"})
_UNIT_TEMPLATES = frozenset({"unité", "unidad"})
_UNIT_CODES: Mapping[str, str] = {"C": "°C", "F": "°F"}
_RANGE_WORDS = frozenset({"-", "–", "to", "and", "or", "by", "x", "×", "+", "to(-)", "and(-)"})
_VAL_RANGE_WORDS = frozenset({"-", "–", "to", "and", "or", "by", "x", "×"})
_TIGHT_UNITS = frozenset({"%", "°", "′", "″", "‰"})  # written against the number: "5%", "0.527°" (but "100 °C")
# The words each wiki's {{val}} (and it.wikipedia's {{M}}) shows between a range's ends, where they differ from the
# argument; checked on en, it, pt and vi Wikipedia on 2026-11-06. Any other wiki shows the argument.
_VAL_WORDS: Mapping[str, Mapping[str, str]] = {
    "en": {"-": "–", "x": "×"},
    "it": {"and": "e", "to": "fino a", "or": "o", "by": "su", "x": "×"},
    "pt": {"-": "–", "x": "×", "to": "a", "and": "e"},
    "vi": {"-": "–", "x": "×", "to": "đến"},
}
_UNITE_RANGE_KEYS = ("–", "-", "à", "et", "ou", "±", "×")
# A power of ten: "3,83e26", "1.5E9", a lone "e30", or an e-prefixed unit such as "e9km3".
_EXPONENT = re.compile(r"(?:\d|^|\s)e[-+−]?\d", re.I)
_POWER = re.compile(r"[-+−]?\d+")
_SIGNED_POWER = re.compile(r"[-−]\d+")
_UNIT_POWER = re.compile(r"([^\W\d_]+)-(\d+)")   # "mol-1" in a one-argument {{unité}}


def _template_args(inner: str) -> tuple[str, list[str], dict[str, str]]:
    """A template's name (case-folded) and its positional and named arguments. ``|`` inside a
    ``[[link|label]]`` doesn't split; a ``{{formatnum:N}}``-style name carries its first argument."""
    parts: list[str] = []
    cur: list[str] = []
    depth = i = 0
    while i < len(inner):
        two = inner[i:i + 2]
        if two in ("[[", "]]"):
            depth += 1 if two == "[[" else -1 if depth else 0
            cur.append(two)
            i += 2
            continue
        if inner[i] == "|" and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(inner[i])
        i += 1
    parts.append("".join(cur))
    head = parts[0].strip()
    positional: list[str] = []
    if ":" in head and head.split(":", 1)[0].strip().casefold() in ("formatnum",):
        head, first = head.split(":", 1)
        positional.append(first.strip())
    name = " ".join(head.replace("_", " ").split()).casefold()
    named: dict[str, str] = {}
    for p in parts[1:]:
        key, eq, value = p.partition("=")
        key = key.strip()
        if eq and key and not any(ch in key for ch in "[]<>{}"):
            if key.isdigit() and 0 < int(key) <= 20:
                while len(positional) < int(key):
                    positional.append("")
                positional[int(key) - 1] = value.strip()
            else:
                named[key.casefold()] = value.strip()
        else:
            positional.append(p.strip())
    return name, positional, named


def _power(p: str, sign: str) -> str:
    return p.replace("-", sign).replace("−", sign) if sign else p


def _render_unit(name: str, pos: list[str], named: dict[str, str]) -> str:
    """{{unité|value|unit|power|unit|power…}} (fr) and {{unidad|…}} (es): the value, a range end held in
    a named argument ({{unité|0|–=11|km}}: "0–11 km"), then each unit with its power written after it
    ({{unité|60|m|3}}: "60 m3"). fr also reads a whole quantity in one argument ({{unité|150000 kg m -3}}:
    "150000 kg m−3"). Nothing at all when a power of ten is involved."""
    if "e" in named or any(_EXPONENT.search(p) for p in pos):
        return ""
    sign = "−" if name == "unité" else ""
    value = pos[0] if pos else ""
    for key in _UNITE_RANGE_KEYS:
        if named.get(key):
            sep = "–" if key in ("–", "-") else f" {key} "
            value = f"{value}{sep}{named[key]}"
            break
    units: list[str] = []
    for i in range(1, len(pos), 2):
        unit = pos[i]
        power = pos[i + 1] if i + 1 < len(pos) else ""
        if power and _POWER.fullmatch(power):
            unit += _power(power, sign)
        elif power:
            unit = f"{unit} {power}".strip()
        if unit:
            units.append(unit)
    text = " ".join(p for p in (value, *units) if p)
    if name == "unité":                              # the one-argument form: "kg m -3", "J mol-1"
        out: list[str] = []
        for tok in text.split():
            if out and _SIGNED_POWER.fullmatch(tok) and out[-1] not in _UNITE_RANGE_KEYS \
                    and any(ch.isalpha() for ch in out[-1]) and not any(ch.isdigit() for ch in out[-1]):
                out[-1] += _power(tok, sign)
            else:
                out.append(_UNIT_POWER.sub(lambda u: f"{u.group(1)}−{u.group(2)}", tok)
                           if any(ch.isalpha() for ch in tok) else tok)
        text = " ".join(out)
    return text


def _render_val(filled: list[str], named: dict[str, str], lang: str) -> str:
    """{{val}} (en, it, pt, vi) and {{M}} (it): a value, or a range of two with the wiki's word between
    them, and its unit in u= or ul=. "%" and "°" sit against each number ("5%–30%"), any other unit
    once, after a space ("1–2 km"); en repeats it around "×" ("1 m × 2 m")."""
    if not filled or "e" in named or any(_EXPONENT.search(p) for p in filled):
        return ""
    unit = named.get("u") or named.get("ul") or ""
    tight = unit in _TIGHT_UNITS

    def num(v: str) -> str:
        return v + unit if tight else v

    if len(filled) >= 3 and filled[1].casefold() in _VAL_RANGE_WORDS:
        a, b = filled[0], filled[2]
        word = _VAL_WORDS.get(lang, {}).get(filled[1].casefold(), filled[1])
        if word in ("-", "–"):
            body = f"{num(a)}{word}{num(b)}"
        elif word == "×" and lang == "en" and unit and not tight:
            return f"{a} {unit} × {b} {unit}"
        else:
            body = f"{num(a)} {word} {num(b)}"
    else:
        body = num(filled[0])
    return body if tight or not unit else f"{body} {unit}"


def _render_template(m: re.Match[str], lang: str = "") -> str:
    """The text a template stands for in the sentence (``_FIXED_TEMPLATES`` and the sets beside it),
    or "" for every other template. ``lang`` is the wiki's language code, for the words {{val}} shows."""
    name, pos, named = _template_args(m.group(0)[2:-2])
    if name in _FIXED_TEMPLATES:
        return _FIXED_TEMPLATES[name]
    filled = [p for p in pos if p]
    if name in _JOINED_TEMPLATES:
        return " ".join(filled)
    if name in _FORMULA_TEMPLATES:
        return "".join(filled)
    if name in _UNIT_TEMPLATES:
        return _render_unit(name, pos, named)
    if name in _CONVERT_TEMPLATES:                   # value [range word value] unit; the conversion isn't shown
        if not pos or not pos[0]:
            return ""
        n = 4 if len(filled) >= 4 and filled[1].casefold() in _RANGE_WORDS else 2
        vals = filled[:n]
        if any(_EXPONENT.search(v) for v in vals):  # 3,83e26 J, e9km3: a power of ten
            return ""
        vals[-1] = _UNIT_CODES.get(vals[-1], vals[-1])
        return " ".join(vals)
    if name == "szám":                               # hu: value, unit, and a third word ("170 millió tonnát")
        vals = filled[:3]
        if any(_EXPONENT.search(v) for v in vals):
            return ""
        if len(vals) > 1:
            vals[1] = _UNIT_CODES.get(vals[1], vals[1])
        return " ".join(vals)
    if name in ("val", "m"):
        return _render_val(filled, named, "it" if name == "m" else lang)
    if not filled:
        return ""
    first = filled[0]
    if name == "circa":
        return f"c. {first}" + (f" – c. {filled[1]}" if len(filled) > 1 else "")
    if name == "siglo":                              # {{siglo|XXI||s}}: "siglo XXI"; a 2nd "a": before Christ
        flag = pos[2] if len(pos) > 2 else ""       # "s": "siglo XX", "S": "Siglo XX"
        word = f"{flag}iglo " if flag.casefold() == "s" else ""
        return word + first + (" a. C." if len(pos) > 1 and pos[1] == "a" else "")
    if name in ("séc", "-séc"):
        return f"século {first}" + (" a.C." if name == "-séc" else "")
    if name in ("s-", "-s-"):
        return f"{first}e siècle" + (" av. J.-C." if name == "-s-" else "")
    if name == "ac":
        return f"{first} a.C."
    if name == "citation":
        return f"« {first} »"
    if name == "incise":
        return f"— {first} —"
    return ""


def _strip_nested(pattern: re.Pattern[str], text: str, repl: str | Callable[[re.Match[str]], str] = "") -> str:
    for _ in range(50):
        new = pattern.sub(repl, text)
        if new == text:
            return new
        text = new
    return text


def wikitext_to_plain(raw: str, lang: str = "") -> str:
    """Wiki markup removed, deterministically: comments, references, tables, files and categories go;
    templates go too, innermost first, except those that are part of the sentence (a number's unit,
    a date, a no-break wrapper: ``_render_template``), which leave their text; links keep their label
    (innermost first, so a file caption's links go with the file); headings and list items keep their
    words. One paragraph per line, spaces collapsed. ``lang`` is the wiki's language code."""
    t = raw.replace("\r\n", "\n")
    t = _COMMENT.sub("", t)
    t = _REF.sub("", t)
    t = _BLOCK_TAGS.sub("", t)
    t = _strip_nested(_TEMPLATE, t, lambda m: _render_template(m, lang))
    t = _strip_nested(_TABLE, t)

    def link(m: re.Match[str]) -> str:
        target, label = m.group(1), m.group(2)
        bare = target.lstrip(":")
        if ":" in bare and not target.startswith(":"):
            return ""                                    # File:, Category:, interwiki
        return label if label is not None else bare

    for _ in range(50):
        new = _LINK.sub(link, t)
        if new == t:
            break
        t = new
    t = _EXT_LINK.sub(lambda m: m.group(1) or "", t)
    t = _TAG.sub("", t)
    t = t.replace("'''", "").replace("''", "")
    t = _HEADING.sub(lambda m: m.group(1), t)
    t = _LIST_MARK.sub("", t)
    for k, v in _ENTITIES.items():
        t = t.replace(k, v)
    lines = []
    for line in t.split("\n"):
        line = " ".join(line.split())
        if line and not line.startswith(("|", "!", "{", "}")) and any(ch.isalpha() for ch in line):
            lines.append(line)
    return "\n".join(lines).replace(_EQUALS, "=")


# --------------------------------------------------------------------------- a proofread page of Wikisource

_PAGE_QUALITY = re.compile(r"<pagequality\b[^>]*?\blevel\s*=\s*[\"']?([0-9])\b", re.I)
_NOINCLUDE = re.compile(r"<noinclude\s*/>|<noinclude\b[^>]*>.*?(?:</noinclude\s*>|\Z)", re.S | re.I)
# Tags that only set the words between them; any other one is refused, by its name when it is a known one (what
# stands in angle brackets may be the page's own words).
_PLAIN_TAGS = frozenset({"b", "i", "u", "em", "strong", "big", "small", "sup", "sub", "span", "div", "p", "br", "hr",
                         "center", "font", "blockquote", "poem", "section", "references"})
_BREAK_TAGS = frozenset({"br", "hr", "p", "div", "center", "blockquote", "poem"})
_KNOWN_TAGS = frozenset({"table", "tr", "td", "th", "math", "chem", "ce", "score", "gallery", "timeline", "hiero", "code",
                         "pre", "nowiki", "syntaxhighlight", "s", "del", "ins", "includeonly", "onlyinclude",
                         "pagequality", "ref"})
# ``_REF`` takes ``<ref name="s. 3/4" />`` for an opening tag, because of the slash in the name, and everything up
# to the next note's end with it. It stays as it is for the articles; a scanned page has this one.
_PAGE_REF = re.compile(r"<ref\b[^>]*/>|<ref\b[^>]*>.*?</ref\s*>", re.S | re.I)
# A "/>" inside a quoted value would end the tag there and leave the rest of the value as words.
_REF_CUT = re.compile(r'<ref\b[^<>]*="[^"<>\n]*/>[^"<\n]*"', re.I)
# A table that runs over several pages is opened in the page's header; its rows are what is left in the body.
_TABLE_OPENS = re.compile(r"(?<!\{)\{\|")
_TABLE_ENDS = re.compile(r"\|\}(?!\})")
_TABLE_ROW = re.compile(r"^\s*\|", re.M)
_ANY_TAG = re.compile(r"</?([A-Za-z][A-Za-z0-9]*)\b[^<>]*>")
_TAG_LEFT = re.compile(r"</?[A-Za-z]")
# A tag ends at its first ``>``. One inside a quoted value ends it too early, and the rest would pass for words.
_QUOTED_VALUE = re.compile(r"""=\s*(?:"[^"]*"|'[^']*')""")
_OPEN_VALUE = re.compile(r"""=\s*["']""")
# The templates a scanned page may use: those that show their one argument, in place or centred on a line of its
# own, and those that show no words.
# One that corrects the print, or marks a word cut by the end of the page, never belongs here.
_PAGE_TEXT_TEMPLATES = frozenset({"nowrap", "mindre"})
_PAGE_BLOCK_TEMPLATES = frozenset({"sentrert", "midtstilt"})
_PAGE_SPACE_TEMPLATES = frozenset({"blank linje", "tomrad", "linje"})
_CATEGORIES = frozenset({"category", "kategori", "kategória", "หมวดหมู่", "thể loại"})
_PICTURE = re.compile(r"\.(?:jpe?g|png|gif|svg|tiff?|webp|xcf|pdf|djvu)\s*$", re.I)
_PICTURE_SPACES = frozenset({"file", "image", "fil", "bilde", "billede", "bild", "fájl", "kép", "ไฟล์", "ภาพ",
                             "tập tin", "hình"})


def _page_quality(raw: str) -> int | None:
    m = _PAGE_QUALITY.search(raw)
    return int(m.group(1)) if m else None


def wikisource_page_text(raw: str, place: str) -> str:
    """The words of a proofread page as the scan shows them, line by line, from its raw wikitext.

    ``wikitext_to_plain`` is for articles and doesn't do here: it keeps what stands in ``<noinclude>``, which is
    the page's header and footer and the name of the person who proofread it, and it drops the words of a
    template it doesn't know, which the scan shows. This one drops the header and footer, notes and comments,
    keeps the words of bold, italics and links, and refuses a page with a table, music, a formula, a picture
    or a template it doesn't know (PackError ``kit_scan``). ``place`` says which page; the error names the
    markup and never quotes the page."""
    def refuse(what: str) -> PackError:
        return PackError("kit_scan", f"{place}: the page has {what}, so its text can't be compared with the scan; "
                                     "take another page")

    def outside(m: re.Match[str]) -> str:
        if len(_TABLE_OPENS.findall(m.group(0))) > len(_TABLE_ENDS.findall(m.group(0))):
            raise refuse("a table")
        return ""

    def note(m: re.Match[str]) -> str:
        if re.search(r"<ref\b", m.group(0)[1:], re.I):     # the first one isn't closed, and took words of the page along
            raise refuse("markup the kit can't read")
        return ""

    t = _COMMENT.sub("", raw.replace("\r\n", "\n"))
    if "<!--" in t:
        raise refuse("a comment without an end")
    t = _NOINCLUDE.sub(outside, t)
    if _REF_CUT.search(t):
        raise refuse("markup the kit can't read")
    t = _PAGE_REF.sub(note, t)
    t = re.sub(r"<nowiki\s*/>", "", t, flags=re.I)

    def tag(m: re.Match[str]) -> str:
        name = m.group(1).lower()
        if name not in _PLAIN_TAGS:
            raise refuse(f"the tag <{name}>" if name in _KNOWN_TAGS else "a tag the kit doesn't know")
        if _OPEN_VALUE.search(_QUOTED_VALUE.sub("", m.group(0))):
            raise refuse("markup the kit can't read")
        return "\n" if name in _BREAK_TAGS else ""

    t = _ANY_TAG.sub(tag, t)
    if _TAG_LEFT.search(t):
        raise refuse("markup the kit can't read")
    if "{|" in t:
        raise refuse("a table")

    def template(m: re.Match[str]) -> str:
        name, pos, named = _template_args(m.group(0)[2:-2])
        if name in _PAGE_SPACE_TEMPLATES:
            return "\n"
        if name not in _PAGE_TEXT_TEMPLATES | _PAGE_BLOCK_TEMPLATES:
            raise refuse(f"the template {{{{{name[:40]}}}}}")
        if named or len(pos) != 1:
            raise refuse(f"the template {{{{{name}}}}} with more than its text")
        if name in _PAGE_BLOCK_TEMPLATES:
            return f"\n{pos[0]}\n"
        # The wiki keeps the spaces around an argument without a name, and one may be all that parts two words.
        shown = m.group(0)[2:-2].partition("|")[2]
        return shown if shown.strip() == pos[0] else pos[0]

    t = _strip_nested(_TEMPLATE, t, template)

    def link(m: re.Match[str]) -> str:
        target, label = m.group(1).strip(), m.group(2)
        space = target.lstrip(":").partition(":")[0].strip().replace("_", " ").casefold() if ":" in target else ""
        if space in _PICTURE_SPACES or (space and _PICTURE.search(target)):
            raise refuse("a picture")
        if space in _CATEGORIES and not target.startswith(":"):
            return ""
        if label is None and space:
            raise refuse("a link without words of its own")
        return label if label is not None else target

    t = _strip_nested(_LINK, t, link)
    t = _EXT_LINK.sub(lambda m: m.group(1) or "", t)
    if any(mark in t for mark in ("{{", "}}", "[[", "]]")):
        raise refuse("markup the kit can't read")
    if _TABLE_ROW.search(t):
        raise refuse("a table")
    t = re.sub(r"__[A-Z]+__|^-{4,}", "", t, flags=re.M)
    t = _HEADING.sub(lambda m: m.group(1), t.replace("'''", "").replace("''", ""))
    t = html.unescape(_LIST_MARK.sub("", t)).replace("\u00ad", "")
    text = unicodedata.normalize("NFC", "\n".join(ln for ln in (" ".join(x.split()) for x in t.split("\n")) if ln))
    if not any(ch.isalnum() for ch in text):
        raise PackError("kit_scan", f"{place}: the page has no text of its own; take another page")
    return text


# --------------------------------------------------------------------------- corpus.json

_NO_DJVU = "pdfium can't open a DjVu file; take a book whose scan on Commons is a PDF"


def _scan_url_problem(url: Any) -> str | None:
    if not isinstance(url, str) or not scan_host_allowed(url):
        return f"an https address on {SCAN_HOST}"
    u = urllib.parse.urlsplit(url)
    if u.query or u.fragment or "?" in url or "#" in url:
        return "nothing may follow the file's name (no query)"
    # ``urlsplit`` drops a line break and lowers the host, so the address itself is asked too.
    if (not re.fullmatch(r"[!-~]+", url) or not url.startswith(f"https://{SCAN_HOST}/")
            or {"", ".", ".."} & set(_scan_path(url).split("/")[1:])):
        return (f"written as Commons gives it: https://{SCAN_HOST}/ and the file's path, without a port, a space, "
                "a line break or an empty part, and other letters as %xx")
    if u.path.lower().endswith((".djvu", ".djv")):
        return _NO_DJVU
    return None if u.path.lower().endswith(".pdf") else "a PDF: the address must end in .pdf"


def _scan_path(url: str) -> str:
    """The path in ``url``, the same however the address spells it (``%42ok`` is ``Bok``)."""
    return _file_title(urllib.parse.unquote(urllib.parse.urlsplit(url).path))


def scans_problems(scans: Any) -> list[str]:
    """What is wrong with ``corpus.json``'s ``scans`` on its own."""
    if not isinstance(scans, list) or not scans:
        return ["$.scans: a list with at least one page; leave the key out when there is none"]
    keys = set(CorpusScan.__dataclass_fields__)
    out: list[str] = []
    files: dict[str, tuple[Any, ...]] = {}
    seen: set[tuple[str, int]] = set()

    def whole(v: Any, least: int, most: float = float("inf")) -> bool:
        return isinstance(v, int) and not isinstance(v, bool) and least <= v <= most

    for i, s in enumerate(scans):
        p = f"$.scans[{i}]"
        if not isinstance(s, dict) or set(s) != keys:
            out.append(f"{p}: needs exactly {', '.join(sorted(keys))}")
            continue
        before = len(out)
        if not (isinstance(s["lang"], str) and _LANG_RE.fullmatch(s["lang"])):
            out.append(f"{p}.lang: a two- or three-letter code")
        wrong = _scan_url_problem(s["url"])
        if wrong:
            out.append(f"{p}.url: {wrong}")
        for key in ("sha256", "text_sha256"):
            if not (isinstance(s[key], str) and _SHA_RE.fullmatch(s[key])):
                out.append(f"{p}.{key}: 64 hex characters")
        if not whole(s["bytes"], 1, MAX_SCAN_BYTES):
            out.append(f"{p}.bytes: a size from 1 to {MAX_SCAN_BYTES}")
        if s["file_licence"] not in SCAN_FILE_LICENCES:
            out.append(f"{p}.file_licence: one of {', '.join(SCAN_FILE_LICENCES)}")
        if s["quality"] not in SCAN_QUALITIES or isinstance(s["quality"], (bool, float)):
            out.append(f"{p}.quality: 3 or 4, a page somebody proofread")
        if not whole(s["revid"], 1):
            out.append(f"{p}.revid: a whole number from 1")
        if not isinstance(s["wiki"], str) or s["wiki"] not in SCAN_WIKIS:
            out.append(f"{p}.wiki: one of {', '.join(SCAN_WIKIS)}")
        elif s["licence"] != SCAN_WIKIS[s["wiki"]]:
            out.append(f"{p}.licence: the text of {s['wiki']}.wikisource.org is {SCAN_WIKIS[s['wiki']]}")
        if not whole(s["page"], 1):
            out.append(f"{p}.page: a whole number from 1")
        m = _SCAN_TITLE_RE.fullmatch(s["title"]) if isinstance(s["title"], str) and len(s["title"]) <= 250 else None
        if m is None:
            out.append(f"{p}.title: a scanned page's title, such as Side:Name.pdf/117")
        if m is None or len(out) > before:
            continue
        if int(m.group(3)) != s["page"]:
            out.append(f"{p}.page: {s['page']}, and the title is that of page {m.group(3)}")
        name = urllib.parse.unquote(urllib.parse.urlsplit(s["url"]).path.rsplit("/", 1)[-1])
        if _file_title(name) != _file_title(m.group(2)):
            out.append(f"{p}.title: it names another file than the url")
        file = (s["sha256"], s["bytes"], s["file_licence"])
        path = _scan_path(s["url"])
        if files.setdefault(path, file) != file:
            out.append(f"{p}: an earlier page of the same url has another sha256, bytes or file_licence")
        if (path, s["page"]) in seen:
            out.append(f"{p}: the same page of the same url twice")
        seen.add((path, s["page"]))
    return out


def _file_title(name: str) -> str:
    return unicodedata.normalize("NFC", " ".join(name.replace("_", " ").split()))


def scan_problem(c: Corpus, languages: Sequence[str]) -> str | None:
    """Why ``c``'s scanned pages don't fit a pack that names these languages, or None."""
    other = sorted({s.lang for s in c.scans} - set(languages))
    if other:
        return f"it has scanned pages in {', '.join(other)}, and the pack names {', '.join(languages)}"
    return None


def scan_books_problem(books: int) -> str | None:
    """Why pages from this many scanned books are too few for a bench, or None."""
    if 0 < books < MIN_SCAN_BOOKS:
        return (f"the scanned pages are from {books} book{'' if books == 1 else 's'}, and a bench needs "
                f"{MIN_SCAN_BOOKS}: one book's print says little about any other's. Pin pages of more books with "
                "`pdfintake kit corpus --scan`, or take the `scans` key out of corpus.json")
    return None

def bilingual_problems(b: Any) -> list[str]:
    """What is wrong with ``corpus.json``'s ``bilingual`` on its own."""
    p = "$.bilingual"
    if not isinstance(b, dict) or not {"lang", "pages"} <= set(b) or set(b) - {"lang", "pages", "letters", "floor"}:
        return [f"{p}: needs lang and pages, may have letters and floor, and nothing else"]
    out = []
    if not (isinstance(b["lang"], str) and _LANG_RE.fullmatch(b["lang"])):
        out.append(f"{p}.lang: a two- or three-letter code in lower case")
    n = b["pages"]
    if isinstance(n, bool) or not isinstance(n, int) or not MIN_BILINGUAL_PAGES <= n <= MAX_PAGES_PER_KIND:
        out.append(f"{p}.pages: a whole number from {MIN_BILINGUAL_PAGES} to {MAX_PAGES_PER_KIND}")
    if ("letters" in b) != ("floor" in b):
        out.append(f"{p}: letters and floor go together")
    if "letters" in b:
        s = b["letters"]
        if not (isinstance(s, str) and 0 < len(s) <= MAX_BILINGUAL_LETTERS and all(ch.isalpha() for ch in s)
                and len(set(s)) == len(s) and unicodedata.normalize("NFC", s) == s):
            out.append(f"{p}.letters: 1 to {MAX_BILINGUAL_LETTERS} single letters, none of them twice, each written as "
                       "one composed character (NFC)")
    if "floor" in b:
        f = b["floor"]
        if isinstance(f, bool) or not isinstance(f, (int, float)) or not 0 < f <= 1:
            out.append(f"{p}.floor: a number above 0 and at most 1")
    return out


def sweep_mixed_problems(s: Any) -> list[str]:
    """What is wrong with ``corpus.json``'s ``sweep_mixed`` on its own."""
    from .render import MIXED_SAMPLES

    p = "$.sweep_mixed"
    if not isinstance(s, dict) or set(s) != {"script", "pages", "font"}:
        return [f"{p}: needs exactly script, pages and font"]
    out = []
    known = [name for name in MIXED_SAMPLES if name != "Latin"]     # the pages are Latin ones (``sweep_problem``)
    if s["script"] not in known:
        out.append(f"{p}.script: one of {', '.join(known)}")
    n = s["pages"]
    if isinstance(n, bool) or not isinstance(n, int) or not 1 <= n <= MAX_PAGES_PER_KIND:
        out.append(f"{p}.pages: a whole number from 1 to {MAX_PAGES_PER_KIND}")
    if not isinstance(s["font"], str):
        out.append(f"{p}.font: the family of one of the fonts")
    return out


def sweep_problem(c: Corpus, scripts: Sequence[str]) -> str | None:
    """Why ``c``'s pages for the mixed-script sweep don't fit a pack that reads these scripts, or None."""
    if c.sweep_mixed is None:
        return None
    if scripts[0] != "Latin":
        return ("the mixed-script sweep looks for lines in another script on a Latin page, so sweep_mixed is for a "
                f"pack in Latin script, and this one is in {scripts[0]}")
    if c.sweep_mixed.script in scripts:
        return f"{c.sweep_mixed.script} is one of the pack's own scripts, so its lines aren't foreign ones"
    return None


def pack_problem(c: Corpus, primary: Sequence[str]) -> str | None:
    """Why ``c``'s bilingual pages don't fit a pack with these primary languages, or None. corpus.json
    doesn't name the pack's languages, so this needs the manifest's."""
    if c.bilingual is None:
        return None
    if len(primary) > 1:
        return f"bilingual pages are for a pack with one primary language, and this one has {', '.join(primary)}"
    if c.bilingual.lang in primary:
        return f"{c.bilingual.lang} is the pack's own language, so it can't be the second one of the bilingual pages"
    other = sorted({t.lang for t in c.texts} - {c.bilingual.lang, *primary})
    if other:
        return (f"the corpus has texts in {', '.join(other)}, which is neither the pack's language nor the second one "
                "of its bilingual pages; take those texts out of corpus.json by hand, and its `bilingual` key if it "
                "names that language")
    return None


def claims_problem(c: Corpus, bench: Any) -> str | None:
    """Why the floor for ``c``'s bilingual pages can't be held against figures claimed in ``bench`` (the
    manifest's), or None. The floor stands in corpus.json, so one that was changed after the bench shows in
    the digest the claims name."""
    if c.bilingual is None or not isinstance(bench, dict) or not bench.get("platforms"):
        return None
    if bench.get("corpus") == corpus_ref(c):
        return None
    return ("the pack's figures were made with another corpus than corpus.json holds now, so the floor for its "
            "bilingual pages isn't the one they were chosen with; put corpus.json back, or run `pdfintake kit render`, "
            "`kit bench` and `kit choose` again")


def claimed_floor(c: Corpus, bench: Any) -> float | None:
    """The floor for ``c``'s bilingual pages (None without one), refused when the claims are another corpus's."""
    problem = claims_problem(c, bench)
    if problem:
        raise UsageError("kit_corpus_changed", problem)
    return c.bilingual.floor if c.bilingual is not None else None


def shared_letters(letters: str, words: Sequence[str]) -> list[str]:
    """Those of ``letters`` that the pack's own ``words`` hold too, in either case: in more than ``STRAY_WORDS``
    words and in more than one of a thousand. A name from another language may stand in any text."""
    own = [w.lower() for w in words]
    limit = max(STRAY_WORDS, len(own) / 1000)
    return [ch for ch in letters if sum(ch.lower() in w for w in own) > limit]


def _problems(data: Any) -> list[str]:
    out: list[str] = []
    if not isinstance(data, dict):
        return ["$: must be an object"]
    extra = sorted(set(data) - {"corpus_id", "texts", "fonts", "pages", "bilingual", "sweep_mixed", "scans"})
    if extra:
        out.append("$: unknown fields " + ", ".join(extra))
    if not (isinstance(data.get("corpus_id"), str) and _ID_RE.fullmatch(data["corpus_id"])):
        out.append("$.corpus_id: lower-case letters, digits and hyphens, at most 40")
    texts = data.get("texts")
    if not isinstance(texts, list):
        out.append("$.texts: must be a list")
        texts = []
    keys = {"source", "lang", "title", "revid", "url", "sha256", "licence"}
    for i, t in enumerate(texts):
        p = f"$.texts[{i}]"
        if not isinstance(t, dict) or set(t) != keys:
            out.append(f"{p}: needs exactly {', '.join(sorted(keys))}")
            continue
        if t["source"] not in _SOURCES:
            out.append(f"{p}.source: one of {', '.join(_SOURCES)}")
        if not (isinstance(t["lang"], str) and _LANG_RE.fullmatch(t["lang"])):
            out.append(f"{p}.lang: a two- or three-letter code")
        if not (isinstance(t["title"], str) and 0 < len(t["title"]) <= 250):
            out.append(f"{p}.title: a non-empty string")
        if isinstance(t["revid"], bool) or not isinstance(t["revid"], int) or t["revid"] < 0:
            out.append(f"{p}.revid: a whole number")
        if not (isinstance(t["sha256"], str) and _SHA_RE.fullmatch(t["sha256"])):
            out.append(f"{p}.sha256: 64 hex characters")
        if t["licence"] not in LICENCES:
            out.append(f"{p}.licence: one of {', '.join(LICENCES)}")
        url = t["url"]
        if not isinstance(url, str) or urllib.parse.urlsplit(url).scheme != "https":
            out.append(f"{p}.url: an https URL")
        elif t["source"] == "wikipedia":
            u = urllib.parse.urlsplit(url)
            if (not _WIKI_HOST_RE.fullmatch(u.hostname or "") or isinstance(t["revid"], bool)
                    or not isinstance(t["revid"], int) or url != wikipedia_raw_url(str(t["lang"]), t["revid"])):
                out.append(f"{p}.url: a Wikipedia text is the raw revision URL "
                           f"(https://<lang>.wikipedia.org/w/index.php?oldid=<revid>&action=raw)")
            if t["licence"] != WIKIPEDIA_LICENCE:
                out.append(f"{p}.licence: Wikipedia text is {WIKIPEDIA_LICENCE}")
        elif not text_host_allowed(url):
            out.append(f"{p}.url: not a host the kit fetches corpus texts from "
                       "(Wikipedia, Wikisource, Project Gutenberg, EUR-Lex)")
    fonts = data.get("fonts")
    if not isinstance(fonts, list):
        out.append("$.fonts: must be a list")
        fonts = []
    from ..langpacks.manifest import source_problems

    fkeys = {"family", "url", "sha256", "bytes", "licence"}
    for i, f in enumerate(fonts):
        p = f"$.fonts[{i}]"
        if not isinstance(f, dict) or set(f) != fkeys:
            out.append(f"{p}: needs exactly {', '.join(sorted(fkeys))}")
            continue
        if not (isinstance(f["family"], str) and re.fullmatch(r"[A-Za-z0-9 _.+-]{1,60}", f["family"])):
            out.append(f"{p}.family: letters, digits, spaces and _.+- only")
        out += [f"{p}.url: {why}" for why in source_problems("font", f["url"])]
        if not (isinstance(f["sha256"], str) and _SHA_RE.fullmatch(f["sha256"])):
            out.append(f"{p}.sha256: 64 hex characters")
        if isinstance(f["bytes"], bool) or not isinstance(f["bytes"], int) or not 0 < f["bytes"] <= MAX_FONT_BYTES:
            out.append(f"{p}.bytes: a size from 1 to {MAX_FONT_BYTES}")
        if f["licence"] != FONT_LICENCE:
            out.append(f"{p}.licence: {FONT_LICENCE}")
    pages = data.get("pages")
    if not isinstance(pages, dict) or set(pages) - set(PAGE_KINDS):
        out.append(f"$.pages: an object with counts for {', '.join(PAGE_KINDS)}")
    else:
        for k, v in pages.items():
            if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= MAX_PAGES_PER_KIND:
                out.append(f"$.pages.{k}: a whole number from 0 to {MAX_PAGES_PER_KIND}")
    if "bilingual" in data:
        found = bilingual_problems(data["bilingual"])
        out += found
        if not found:
            second = data["bilingual"]["lang"]
            langs = {str(t.get("lang")) for t in texts if isinstance(t, dict)}
            if second not in langs:
                out.append(f"$.bilingual.lang: the corpus has no text in {second}")
            if not langs - {second}:
                out.append(f"$.bilingual.lang: every text is in {second}, and the pack's own language needs texts too")
            elif len(langs - {second}) > 1:
                out.append(f"$.bilingual: next to {second}, all texts must be in the pack's one language, and these "
                           f"are in {', '.join(sorted(langs - {second}))}")
    if "sweep_mixed" in data:
        found = sweep_mixed_problems(data["sweep_mixed"])
        out += found
        if not found:
            family = data["sweep_mixed"]["font"]
            n = sum(isinstance(f, dict) and f.get("family") == family for f in fonts)
            if n != 1:
                out.append(f"$.sweep_mixed.font: it must name one of the fonts, and {n or 'none'} of them "
                           f"{'are' if n else 'is'} of the family {family!r}; "
                           + ("leave only the one that draws the sweep's lines" if n else
                              "put its font back, or delete the sweep_mixed key too"))
    if "scans" in data:
        out += scans_problems(data["scans"])
    return out


def from_json(data: Any) -> Corpus:
    problems = _problems(data)
    if problems:
        raise PackError("invalid_corpus", f"corpus.json is invalid: {'; '.join(problems)}", problems=problems)
    texts = tuple(CorpusText(t["source"], t["lang"], t["title"], int(t["revid"]), t["url"], t["sha256"], t["licence"])
                  for t in data["texts"])
    pages = {k: int(data["pages"].get(k, 0)) for k in PAGE_KINDS}
    b = data.get("bilingual")
    return Corpus(data["corpus_id"], texts, tuple(dict(f) for f in data["fonts"]), pages,
                  Bilingual(b["lang"], b["pages"], b.get("letters"), b.get("floor")) if b is not None else None,
                  SweepMixed(**data["sweep_mixed"]) if "sweep_mixed" in data else None,
                  tuple(CorpusScan(**s) for s in data.get("scans") or ()))


def bilingual_json(b: Bilingual) -> dict[str, Any]:
    return {k: v for k, v in (("lang", b.lang), ("pages", b.pages), ("letters", b.letters), ("floor", b.floor))
            if v is not None}


def to_json(c: Corpus) -> dict[str, Any]:
    return {"corpus_id": c.corpus_id,
            "texts": [{"source": t.source, "lang": t.lang, "title": t.title, "revid": t.revid, "url": t.url,
                       "sha256": t.sha256, "licence": t.licence} for t in c.texts],
            "fonts": [dict(f) for f in c.fonts],
            "pages": {k: int(c.pages.get(k, 0)) for k in PAGE_KINDS},
            # Written only when they are set: the digest of every corpus without them stays what it was.
            **({"bilingual": bilingual_json(c.bilingual)} if c.bilingual is not None else {}),
            **({"sweep_mixed": asdict(c.sweep_mixed)} if c.sweep_mixed is not None else {}),
            **({"scans": [asdict(s) for s in c.scans]} if c.scans else {})}


def load(path: Path) -> Corpus:
    """``corpus.json``, strictly (PackError listing every problem)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise PackError("corpus_missing", f"{path} is missing; start it with `pdfintake kit init`") from None
    except (OSError, ValueError) as exc:
        raise PackError("invalid_corpus", f"{path} isn't readable JSON: {exc}") from None
    return from_json(data)


def save(c: Corpus, path: Path) -> None:
    to_json(c)                                           # shape check by construction
    from_json(to_json(c))
    Path(path).write_text(json.dumps(to_json(c), indent=2, ensure_ascii=False) + "\n", encoding="utf-8",
                          newline="\n")


def empty(corpus_id: str = DEFAULT_CORPUS_ID) -> Corpus:
    return Corpus(corpus_id, (), (), dict(DEFAULT_PAGES))


def corpus_digest(c: Corpus) -> str:
    """The SHA-256 of the corpus's canonical JSON: what ``bench.corpus`` names as ``<id>@<digest>``."""
    payload = json.dumps(to_json(c), sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def corpus_ref(c: Corpus) -> str:
    return f"{c.corpus_id}@{corpus_digest(c)}"
