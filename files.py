"""Files the phone can open from a session (Claude Watch).

A file opens on the phone when it is
  * inside the session's project folder (the folder it runs in, if that is inside your home
    folder but not your home folder itself),
  * one the conversation used or mentioned (a tool read, wrote or edited it, or a message names it), or
  * linked or shown by a Markdown file already opened from that session,
and it is a kind the phone can show, and nothing about it looks like it holds passwords or keys.
Everything else on the Mac stays out of reach.

Markdown, text, code and CSV go to the phone as text; images as they are; PDF pages as pictures the
Mac draws with its own PDFKit (pdfpage.js); Word and RTF files as plain text (macOS textutil).
"""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import threading
import time
from datetime import datetime
from urllib.parse import unquote

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser("~")
CACHE = os.path.join(HERE, "data", "cache")
DENY_DIRS = [os.path.join(HERE, "data")]  # Claude Watch's own keys, passkeys and logs

KIND = {}
for _kind, _exts in (("md", "md markdown mdown mkd mkdn"),
                     ("pdf", "pdf"),
                     ("image", "png jpg jpeg gif webp svg avif bmp heic heif tif tiff ico"),
                     ("csv", "csv tsv"),
                     ("html", "html htm"),
                     ("doc", "docx doc rtf odt"),         # shown as plain text (macOS textutil)
                     ("office", "xlsx xls pptx ppt numbers pages odp ods epub"),  # opened in iOS's own viewer
                     ("text", "txt text log out err json jsonl ndjson yaml yml toml ini cfg conf xml plist "
                              "py pyi ipynb js mjs cjs ts tsx jsx css scss less sh bash zsh fish r jl m mm c h "
                              "cc cpp hpp cu cuh java kt swift go rs rb php pl lua sql tex bib sty cls bst diff "
                              "patch gradle properties srt vtt rst adoc org mdx")):
    for _e in _exts.split():
        KIND["." + _e] = _kind
NAMES = dict.fromkeys(("makefile", "dockerfile", "license", "readme", "changelog", "notice",
                       "procfile", "gemfile", "rakefile", "justfile", "copying", "authors"), "text")
TEXT_KINDS = {"md", "text", "csv", "html"}
DOC_KINDS = {"md", "pdf", "csv", "html", "doc", "office"}  # what "Recently changed in this folder" lists
MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml", ".avif": "image/avif",
        ".bmp": "image/bmp", ".heic": "image/heic", ".heif": "image/heif", ".tif": "image/tiff",
        ".tiff": "image/tiff", ".ico": "image/x-icon", ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8", ".rtf": "application/rtf", ".epub": "application/epub+zip",
        ".doc": "application/msword", ".xls": "application/vnd.ms-excel", ".ppt": "application/vnd.ms-powerpoint",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ".odt": "application/vnd.oasis.opendocument.text", ".ods": "application/vnd.oasis.opendocument.spreadsheet",
        ".odp": "application/vnd.oasis.opendocument.presentation", ".numbers": "application/vnd.apple.numbers",
        ".pages": "application/vnd.apple.pages"}
TEXT_MAX = 3 * 1024 * 1024      # text sent to the phone
FILE_MAX = 200 * 1024 * 1024    # anything sent as is
SKIP_DIRS = {"node_modules", "venv", "env", "__pycache__", "site-packages", "dist", "build", "target", "Library"}
HIDDEN_OK = {".claude", ".github"}
SECRET_NAME = re.compile(r"(?i)(credential|secret|passw|apikey|api[-_]key|access[-_]?token|auth[-_]?token|"
                         r"hf[-_]token|gh[-_]token|oauth|private[-_]?key|service[-_]?account|keychain|wallet|"
                         r"netrc|pgpass|htpasswd|id_rsa|id_ed25519|id_ecdsa)")


class Refused(Exception):
    def __init__(self, message, code=403):
        super().__init__(message)
        self.code = code


def kind_of(path):
    name = os.path.basename(path)
    return KIND.get(os.path.splitext(name)[1].lower()) or NAMES.get(name.lower())


def inside(path, root):
    return bool(root) and (path == root or path.startswith(root.rstrip(os.sep) + os.sep))


def looks_secret(path, kind=None):
    """Hidden folders (except .claude and .github), hidden files, ~/Library, names that suggest keys or
    passwords, anything in Claude Watch's own data folder, and non-Markdown files under ~/.claude."""
    parts = path.split(os.sep)
    for comp in parts[:-1]:
        if comp.startswith(".") and comp not in HIDDEN_OK:
            return True
    if parts[-1].startswith(".") or SECRET_NAME.search(parts[-1]):
        return True
    if inside(path, os.path.join(HOME, "Library")) or any(inside(path, d) for d in DENY_DIRS):
        return True
    return ".claude" in parts and (kind or kind_of(path)) != "md"


def show(path):
    """/Users/me/x/y.md -> ~/x/y.md"""
    return "~" + path[len(HOME):] if path == HOME or path.startswith(HOME + os.sep) else path


def resolve(raw, base_dir):
    """A path as written (~/x, /abs/x, or relative to base_dir), made absolute and tidy."""
    raw = (raw or "").strip()
    if raw == "~" or raw.startswith("~/"):
        p = HOME + raw[1:]
    elif os.path.isabs(raw):
        p = raw
    elif base_dir:
        p = os.path.join(base_dir, raw)
    else:
        return None
    return os.path.normpath(p)


def project_root(cwd):
    if not cwd:
        return None
    real, home = os.path.realpath(cwd), os.path.realpath(HOME)
    return real if real.startswith(home + os.sep) else None


def _epoch(ts):
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except Exception:
        return time.time()


# ---- Which files a conversation used or mentioned (read from its transcript) ---------------------

LOCK = threading.Lock()
REFS = {}    # transcript path -> {"offset", "files": {abs path: {"how", "at"}}}
GRANTS = {}  # session id -> real paths linked or shown by Markdown files opened from that session
EXT_RE = "|".join(sorted({e[1:] for e in KIND}, key=len, reverse=True))
LINE_HINT = re.compile(rb"(?i)\.(?:" + EXT_RE.encode() + rb")\b")
TOOL_HOW = {"Write": "Wrote", "Edit": "Edited", "MultiEdit": "Edited", "NotebookEdit": "Edited", "Read": "Read"}
RANK = {"Mentioned": 0, "Read": 1, "Edited": 2, "Wrote": 3}
NOISE = re.compile(r"<(system-reminder|ide_[a-z_]+|local-command-[a-z]+|command-message)>.*?</\1>", re.S)
LINK_T = re.compile(r"\]\(\s*(<[^>\n]+>|[^)\s]+)")
CODE_T = re.compile(r"`([^`\n]{1,400})`")
BARE_T = re.compile(r"(?<![\w./~%@:-])((?:~|\.{1,2})?/?(?:[\w.@+-]+/)*[\w@+-][\w.@+-]*\.(?:" + EXT_RE + r"))(?![\w/])", re.I)


def mentions(text):
    """File paths a message names: link targets, `code` spans and bare paths with a known extension."""
    found = [m.group(1).strip("<>") for m in LINK_T.finditer(text)]
    found += [m.group(1).strip() for m in CODE_T.finditer(text)]
    found += BARE_T.findall(text)
    out = []
    for t in found:
        if "://" in t or t.startswith(("mailto:", "#", "data:")):
            continue
        t = re.sub(r":\d+(?:[-:]\d+)?$", "", unquote(t.split("#", 1)[0]).strip())  # file.py:12
        if t and len(t) < 1024 and kind_of(t):
            out.append(t)
    return out


def _note(files, raw, cwd, how, at):
    p = resolve(raw, cwd)
    if not p or not kind_of(p):
        return
    cur = files.get(p)
    if cur is None:
        if len(files) < 50000:
            files[p] = {"how": how, "at": at}
    else:
        if RANK[how] > RANK[cur["how"]]:
            cur["how"] = how
        cur["at"] = max(cur["at"], at)


def note_line(d, files):
    kind = d.get("type")
    if kind not in ("user", "assistant") or d.get("isMeta"):
        return
    cwd, at = d.get("cwd") or "", _epoch(d.get("timestamp"))
    content = (d.get("message") or {}).get("content")
    blocks = content if isinstance(content, list) else [{"type": "text", "text": content}] if isinstance(content, str) else []
    for c in blocks:
        if not isinstance(c, dict):
            continue
        if c.get("type") == "tool_use":
            inp = c.get("input") if isinstance(c.get("input"), dict) else {}
            for key in ("file_path", "notebook_path"):
                if isinstance(inp.get(key), str):
                    _note(files, inp[key], cwd, TOOL_HOW.get(c.get("name"), "Mentioned"), at)
            # an agent's report, or the instructions it was given (often naming the file to write)
            said = inp.get("message") if c.get("name") == "SubagentHandback" else \
                inp.get("prompt") if c.get("name") in ("Agent", "Task") else None
            if isinstance(said, str):
                for raw in mentions(said):
                    _note(files, raw, cwd, "Mentioned", at)
        elif c.get("type") in ("text", "thinking"):
            txt = c.get("text") if c.get("type") == "text" else c.get("thinking")
            if not isinstance(txt, str):
                continue
            if kind == "user":
                if txt.lstrip().startswith("<task-notification"):  # an agent or command finished: its report
                    txt = " ".join(re.findall(r"<(?:result|summary)>(.*?)</(?:result|summary)>", txt, re.S))
                elif txt.lstrip().startswith(("<agent-message", "<cross-session-message")):
                    continue
                txt = NOISE.sub("", txt)
            for raw in mentions(txt):
                _note(files, raw, cwd, "Mentioned", at)


def update_refs(tpath):
    """The files a transcript used or mentioned so far; reads only what was added since last time."""
    with LOCK:
        try:
            size = os.path.getsize(tpath)
        except OSError:
            return {}
        st = REFS.get(tpath)
        if st is None or size < st["offset"]:
            st = REFS[tpath] = {"offset": 0, "files": {}}
        with open(tpath, "rb") as f:
            f.seek(st["offset"])
            carry = b""
            while st["offset"] + len(carry) < size:
                chunk = f.read(min(8 << 20, size - st["offset"] - len(carry)))
                if not chunk:
                    break
                data = carry + chunk
                end = data.rfind(b"\n") + 1
                for raw in data[:end].split(b"\n"):
                    if raw and LINE_HINT.search(raw):
                        try:
                            note_line(json.loads(raw), st["files"])
                        except Exception:
                            pass
                st["offset"] += end
                carry = data[end:]
        return dict(st["files"])


LINK_ANY = re.compile(r"\]\(\s*(<[^>\n]+>|[^)\s]+)|\[\[([^\]|\n]+)(?:\|[^\]\n]*)?\]\]|"
                      r"(?:src|href)\s*=\s*[\"']([^\"']+)[\"']|^ {0,3}\[[^\]\n]+\]:\s*<?([^\s>]+)>?", re.M)


def grant_links(sid, path, text):
    """Files a Markdown file links to or shows can be opened from the same session."""
    base, add = os.path.dirname(path), set()
    for m in LINK_ANY.finditer(text):
        t = next((g for g in m.groups() if g), "").strip()
        if m.group(2) and not os.path.splitext(t)[1]:
            t += ".md"  # [[note]] -> note.md
        if not t or "://" in t or t.startswith(("mailto:", "#", "data:")):
            continue
        p = resolve(unquote(t.split("#", 1)[0]), base)
        if p and kind_of(p):
            add.add(os.path.realpath(p))
    if add:
        with LOCK:
            g = GRANTS.setdefault(sid, set())
            if len(g) > 50000:
                g.clear()
            g |= add


def merged_refs(paths):
    """The files several transcripts (a session's and its agents') used or mentioned."""
    out = {}
    for tp in paths:
        for p, info in update_refs(tp).items():
            cur = out.get(p)
            if cur is None:
                out[p] = dict(info)
            else:
                if RANK[info["how"]] > RANK[cur["how"]]:
                    cur["how"] = info["how"]
                cur["at"] = max(cur["at"], info["at"])
    return out


def check(sid, raw, refs, cwd):
    """(path, real path, kind, stat, root) for a file this session may show; raises Refused.
    `refs`: the files the session (and its agents) used or mentioned, from merged_refs()."""
    raw = (raw or "").strip()
    if not raw or len(raw) > 4096 or "\0" in raw:
        raise Refused("That isn't a file path.", 400)
    root = project_root(cwd)
    p = resolve(raw, cwd)
    if p and not os.path.lexists(p) and not raw.startswith(("/", "~")):
        # Written relative to another folder (Claude was working elsewhere): match the files it used.
        tail = os.sep + os.path.normpath(raw)
        hits = sorted((info["at"], q) for q, info in refs.items() if q.endswith(tail))
        if hits:
            p = hits[-1][1]
    if not p:
        raise Refused("That isn't a file path.", 400)
    kind = kind_of(p)
    if not kind:
        raise Refused("Claude Watch can't show this kind of file.", 415)
    real = os.path.realpath(p)
    if looks_secret(p, kind) or looks_secret(real, kind):
        raise Refused("Claude Watch doesn't open files that may hold passwords or keys.", 403)
    ok = inside(real, root) or p in refs or real in refs or real in GRANTS.get(sid, ())
    if not ok:
        name = os.path.basename(real)
        ok = any(os.path.basename(q) == name and os.path.realpath(q) == real for q in refs)
    if not ok:
        raise Refused("Claude Watch opens files in this session's folder, files the conversation used or "
                      "mentioned, and files those link to. This one is none of those.", 403)
    try:
        st = os.stat(real)
    except OSError:
        raise Refused("This file isn't there anymore.", 404) from None
    if not stat.S_ISREG(st.st_mode):
        raise Refused("That isn't a file.", 404)
    if st.st_size > (TEXT_MAX if kind in TEXT_KINDS else FILE_MAX):
        raise Refused(f"This file is too large to show here ({st.st_size / 1048576:.1f} MB).", 413)
    return p, real, kind, st, root


def version(st):
    return f"{st.st_mtime_ns}-{st.st_size}"


def place(path, root):
    """Where a file is, for the phone: relative to the project folder when it's inside it."""
    d = os.path.dirname(path)
    if root and inside(os.path.realpath(d), root):
        rel = os.path.relpath(os.path.realpath(d), root)
        return os.path.basename(root) + ("" if rel == "." else "/" + rel)
    return show(d)


def entry(path, st, root, info=None):
    e = {"path": show(path), "name": os.path.basename(path), "dir": place(path, root), "kind": kind_of(path),
         "mtime": st.st_mtime, "size": st.st_size}
    if info:
        e.update(how=info["how"], at=info["at"])
    return e


def conversation_files(refs, root, limit=120):
    out = []
    for p, info in refs.items():
        try:
            st = os.stat(p)
        except OSError:
            continue
        if stat.S_ISREG(st.st_mode) and not looks_secret(p) and not looks_secret(os.path.realpath(p)):
            out.append(entry(p, st, root, info))
    out.sort(key=lambda e: -e["at"])
    return out[:limit]


FOLDER = {}  # root -> (when, entries)


def folder_files(root, limit=40):
    """The most recently changed documents in the project folder (not code, logs or images)."""
    hit = FOLDER.get(root)
    if hit and time.time() - hit[0] < 20:
        return hit[1]
    found, t0, seen = [], time.time(), 0
    for dirpath, dirnames, filenames in os.walk(root):
        depth = 0 if dirpath == root else dirpath[len(root) + 1:].count(os.sep) + 1
        dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS] if depth < 6 else []
        seen += 1
        for fn in filenames:
            k = kind_of(fn)
            if k in DOC_KINDS and not fn.startswith("."):
                p = os.path.join(dirpath, fn)
                if looks_secret(p, k) or not inside(os.path.realpath(p), root):
                    continue  # (a link out of the folder wouldn't open)
                try:
                    st = os.stat(p)
                except OSError:
                    continue
                found.append((st.st_mtime, p, st))
        if seen > 5000 or time.time() - t0 > 1.5:
            break
    found.sort(key=lambda x: -x[0])
    entries = [entry(p, st, root) for _, p, st in found[:limit]]
    FOLDER[root] = (time.time(), entries)
    return entries


def read_text(real, kind):
    if kind == "doc":
        try:
            out = subprocess.run(["/usr/bin/textutil", "-convert", "txt", "-stdout", real],
                                 capture_output=True, timeout=30).stdout
        except Exception:
            out = b""
        return out[:TEXT_MAX].decode("utf-8", errors="replace")
    with open(real, "rb") as f:
        data = f.read(TEXT_MAX)
    return data.decode("utf-8", errors="replace").lstrip("﻿")


def mime(real):
    return MIME.get(os.path.splitext(real)[1].lower(), "text/plain; charset=utf-8")


# ---- PDF pages, drawn by the Mac's own PDFKit (pdfpage.js through osascript) -------------------

PDF_SCRIPT = os.path.join(HERE, "pdfpage.js")
PDF_SLOTS = threading.BoundedSemaphore(3)


def _pdf_dir(real, st):
    key = hashlib.sha1(f"{real}\0{version(st)}".encode(), usedforsecurity=False).hexdigest()[:24]
    return os.path.join(CACHE, "pdf", key)


def _jxa(*args):
    with PDF_SLOTS:
        out = subprocess.run(["/usr/bin/osascript", "-l", "JavaScript", PDF_SCRIPT, *args],
                             capture_output=True, text=True, timeout=120)
    res = json.loads(out.stdout.strip() or "{}")
    if not isinstance(res, dict) or res.get("error"):
        raise Refused("The Mac couldn't read this PDF.", 422)
    return res


def pdf_info(real, st):
    d = _pdf_dir(real, st)
    f = os.path.join(d, "info.json")
    try:
        with open(f) as fh:
            return json.load(fh)
    except (OSError, ValueError):
        pass
    res = _jxa(real, "info")
    info = {"pages": int(res.get("pages") or 0), "sizes": res.get("sizes") or []}
    os.makedirs(d, exist_ok=True)
    with open(f, "w") as fh:
        json.dump(info, fh)
    return info


def pdf_page(real, st, page, width):
    """(bytes, content type) of one page drawn `width` pixels wide; cached until the file changes."""
    info = pdf_info(real, st)
    if not 0 <= page < info["pages"]:
        raise Refused("There's no such page.", 404)
    width = max(400, min(int(width), 3200))
    fmt = "png" if width <= 1800 else "jpg"
    d = _pdf_dir(real, st)
    out = os.path.join(d, f"{page}-{width}.{fmt}")
    if not os.path.exists(out):
        tmp = out + f".{os.getpid()}.{threading.get_ident()}.tmp"
        _jxa(real, str(page), str(width), tmp, fmt)
        os.replace(tmp, out)
    with open(out, "rb") as fh:
        return fh.read(), "image/png" if fmt == "png" else "image/jpeg"


def prune_cache(max_age=3 * 86400):
    """Drop drawn PDF pages nobody looked at for a few days."""
    base = os.path.join(CACHE, "pdf")
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        d = os.path.join(base, n)
        try:
            if time.time() - os.path.getmtime(d) > max_age:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass
