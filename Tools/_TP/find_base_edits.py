#!/usr/bin/env python3
"""
Find fork edits in upstream (non-fork) prototype YAML, to plan moving them
into partial prototypes (Resources/PartialPrototypes).

Scans every .yml under the given roots (default: Resources/Prototypes), skipping
any directory whose name starts with "_" (_TP, _Moffstation, _CD, ...), and reports
comments tagged with a fork marker:

    # TP14   #TP14   # TP 14   # TP: Added   # TRIESTE: 'old value'
    # !! TRIESTE PORT MODIFIED !! #           (whole-file header)
    # Moffstation - Begin ... # Moffstation - End   (block)
    # CD   # Starlight   # Floof   # !! FAR HORIZONS MODIFIED !!   ...

Each hit is reported with its enclosing prototype (type + id), component, and key,
which is what you need to write the matching partial.

With --unmarked, it also diffs the base files against the last WizDen commit merged
into HEAD and lists changed hunks that have NO marker nearby: edits someone forgot
to tag. (Merge-conflict resolutions and early upstream cherry-picks show up there too.)

Usage (from the repo root):
    python3 Tools/_TP/find_base_edits.py                     # full report
    python3 Tools/_TP/find_base_edits.py --summary           # just the counts
    python3 Tools/_TP/find_base_edits.py --fork tp14         # only our own edits
    python3 Tools/_TP/find_base_edits.py --unmarked          # + untagged edits (vs wizden/master)
    python3 Tools/_TP/find_base_edits.py --format csv > edits.csv
    python3 Tools/_TP/find_base_edits.py --format json > edits.json
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

# --- Markers --------------------------------------------------------------------
# (canonical fork name, regex). "Strong" tags match anywhere inside a comment.
# "Weak" tags are short/ambiguous, so they only count as the first word of a comment.
# Add new forks here.
_B = r"(?<![A-Za-z0-9_])"   # word boundary that also rejects "_" (so "_TP/..." paths don't match)
_E = r"(?![A-Za-z0-9_])"

STRONG_TAGS = [
    ("TP14", r"TP\s*-?\s*14|TRIESTE(?:\s*PORT)?"),
    ("Moffstation", r"Moff(?:station)?"),
    ("FarHorizons", r"Far\s*Horizons?"),
    ("Starlight", r"Star\s*light"),
    ("Floof", r"Floof(?:station)?"),
    ("Euphoria", r"Euphoria"),
    ("NullLink", r"Null\s*Link"),
]
WEAK_TAGS = [
    ("TP14", r"TP"),
    ("CD", r"CD"),
]

STRONG_RE = [(name, re.compile(_B + f"(?:{pat})" + _E, re.I)) for name, pat in STRONG_TAGS]
WEAK_RE = [(name, re.compile(r"^[\s\-!\[\(]*" + f"(?:{pat})" + _E)) for name, pat in WEAK_TAGS]

BLOCK_AFTER_RE = re.compile(r"^\s*[-:]?\s*(start|begin|end)\b", re.I)    # "TRIESTE - START"
BLOCK_BEFORE_RE = re.compile(r"\b(start|begin|end)\s*[-:]?\s*$", re.I)   # "End TP14"
HEADER_RE = re.compile(r"modified", re.I)
YAMLISH_RE = re.compile(r"^\s*(?:-\s+\S|-?\s*[A-Za-z_][\w.-]*\s*:)")      # commented-out YAML
PROTO_START_RE = re.compile(r"^-\s+(type|id)\s*:\s*(.*?)\s*$")
PROTO_FIELD_RE = re.compile(r"^  (type|id)\s*:\s*(.*?)\s*$")
NESTED_TYPE_RE = re.compile(r"^(\s+)-\s+type\s*:\s*(\S+)")
KEY_RE = re.compile(r"^\s*-?\s*([A-Za-z_!][\w.!-]*)\s*:")


@dataclass
class Hit:
    file: str
    line: int
    end_line: int
    fork: str
    kind: str           # inline | own-line | commented-out | block | file
    comment: str
    code: str = ""
    proto_type: str = ""
    proto_id: str = ""
    component: str = ""
    key: str = ""


@dataclass
class Unmarked:
    file: str
    line: int
    end_line: int
    kind: str           # changed | deleted | new-file
    sample: str
    proto_type: str = ""
    proto_id: str = ""
    component: str = ""


@dataclass
class Ctx:
    proto_type: str = ""
    proto_id: str = ""
    component: str = ""


# --- Parsing --------------------------------------------------------------------

def split_comment(line: str) -> tuple[str, str | None]:
    """Split a YAML line into (code, comment-text-after-#). Quote-aware."""
    in_s = in_d = False
    i = 0
    while i < len(line):
        c = line[i]
        if in_d:
            if c == "\\":
                i += 1
            elif c == '"':
                in_d = False
        elif in_s:
            if c == "'":
                in_s = False
        elif c == '"':
            in_d = True
        elif c == "'":
            in_s = True
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            return line[:i], line[i + 1:]
        i += 1
    return line, None


def find_marker(comment: str) -> tuple[str, re.Match] | None:
    for name, rx in WEAK_RE:
        m = rx.match(comment)
        if m:
            return name, m
    for name, rx in STRONG_RE:
        m = rx.search(comment)
        if m:
            return name, m
    return None


def block_edge(comment: str, m: re.Match) -> str | None:
    after = BLOCK_AFTER_RE.match(comment[m.end():])
    if after:
        return "start" if after.group(1).lower() in ("start", "begin") else "end"
    before = BLOCK_BEFORE_RE.search(comment[:m.start()])
    if before:
        return "start" if before.group(1).lower() in ("start", "begin") else "end"
    return None


def build_contexts(lines: list[str]) -> list[Ctx]:
    """Enclosing prototype/component for every line (index = line number - 1)."""
    out: list[Ctx] = []
    cur = Ctx()
    proto_start = 0   # index of the current prototype's first line
    for idx, raw in enumerate(lines):
        code, _ = split_comment(raw)
        m = PROTO_START_RE.match(code)
        if m:
            cur = Ctx()
            proto_start = idx
            setattr(cur, "proto_" + m.group(1), m.group(2))
        else:
            m = PROTO_FIELD_RE.match(code)
            if m and not getattr(cur, "proto_" + m.group(1)):
                # id/type found after the "- type:"/"- id:" line: backfill the earlier lines too.
                attr, val = "proto_" + m.group(1), m.group(2)
                for c in {id(c): c for c in out[proto_start:]}.values():
                    setattr(c, attr, val)
                cur = Ctx(cur.proto_type, cur.proto_id, cur.component)
                setattr(cur, attr, val)
            else:
                m = NESTED_TYPE_RE.match(code)
                if m:
                    cur = Ctx(cur.proto_type, cur.proto_id, m.group(2))
        out.append(cur)
    return out


def next_code_line(lines: list[str], idx: int) -> int | None:
    for j in range(idx + 1, len(lines)):
        code, comment = split_comment(lines[j])
        if code.strip():
            return j
    return None


def scan_file(path: Path, rel: str) -> tuple[list[Hit], list[str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    lines = text.splitlines()
    ctxs = build_contexts(lines)
    hits: list[Hit] = []
    warnings: list[str] = []
    open_blocks: dict[str, tuple[int, str]] = {}   # fork -> (start idx, comment)
    skip_until = -1

    def mk(idx: int, end_idx: int, fork: str, kind: str, comment: str, ctx_idx: int | None = None) -> Hit:
        ci = idx if ctx_idx is None else ctx_idx
        c = ctxs[ci]
        code, _ = split_comment(lines[ci])
        km = KEY_RE.match(code)
        return Hit(rel, idx + 1, end_idx + 1, fork, kind, comment.strip(), code.strip(),
                   c.proto_type, c.proto_id, c.component, km.group(1) if km else "")

    first_code = next_code_line(lines, -1)
    for idx, raw in enumerate(lines):
        if idx <= skip_until:
            continue
        code, comment = split_comment(raw)
        if comment is None:
            continue
        found = find_marker(comment)
        if not found:
            continue
        fork, m = found
        own_line = not code.strip()

        # Whole-file header: "# !! TRIESTE MODIFIED !! #" above the first prototype.
        if own_line and HEADER_RE.search(comment) and (first_code is None or idx < first_code):
            hits.append(mk(idx, len(lines) - 1, fork, "file", comment))
            continue

        edge = block_edge(comment, m)
        if edge == "start":
            if fork in open_blocks:
                warnings.append(f"{rel}:{idx + 1}: {fork} block opened again before line "
                                f"{open_blocks[fork][0] + 1}'s block was closed")
            open_blocks[fork] = (idx, comment)
            continue
        if edge == "end":
            if fork in open_blocks:
                s, scomment = open_blocks.pop(fork)
                ctx_idx = next_code_line(lines, s)
                hits.append(mk(s, idx, fork, "block", scomment,
                               ctx_idx if ctx_idx is not None and ctx_idx < idx else s))
            else:
                warnings.append(f"{rel}:{idx + 1}: {fork} END with no matching START")
            continue

        if not own_line:
            hits.append(mk(idx, idx, fork, "inline", comment))
            continue

        # Own-line marker comment. If it is itself commented-out YAML ("#- type: x TP14"),
        # or is followed by commented-out lines, treat the run as commented-out upstream data.
        before_marker = comment[:m.start()]
        run_end = idx
        j = idx + 1
        while j < len(lines):
            c2, cm2 = split_comment(lines[j])
            if c2.strip() or cm2 is None or not cm2.strip() or find_marker(cm2):
                break
            run_end = j
            j += 1
        yamlish_run = run_end > idx and all(
            YAMLISH_RE.match(split_comment(lines[k])[1] or "") for k in range(idx + 1, run_end + 1))
        if YAMLISH_RE.match(before_marker) or yamlish_run:
            hit = mk(idx, run_end, fork, "commented-out", comment)
            # A whole prototype commented out: name it from the commented text, not the one above.
            body = []
            for k in range(idx, run_end + 1):
                cm = split_comment(lines[k])[1] or ""
                body.append(split_comment(cm[1:] if cm.startswith(" ") else cm)[0])
            inner = build_contexts(body)
            if inner and PROTO_START_RE.match(body[0]):
                hit.proto_type, hit.proto_id, hit.component = inner[-1].proto_type, inner[-1].proto_id, ""
            hits.append(hit)
            skip_until = run_end
            continue

        target = next_code_line(lines, idx)
        hits.append(mk(idx, idx, fork, "own-line", comment, target if target is not None else idx))

    for fork, (s, scomment) in open_blocks.items():
        warnings.append(f"{rel}:{s + 1}: {fork} block never closed (\"{scomment.strip()}\")")
        hits.append(mk(s, len(lines) - 1, fork, "block", scomment + "  [UNCLOSED]"))

    return hits, warnings


def iter_yaml(roots: list[Path], repo: Path):
    for root in roots:
        for p in sorted(root.rglob("*.yml")):
            parts = p.relative_to(root).parts[:-1]
            if any(part.startswith("_") for part in parts):
                continue
            yield p, p.relative_to(repo).as_posix()


# --- Unmarked (git) -------------------------------------------------------------

HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def find_unmarked(repo: Path, roots: list[Path], ref: str, hits: list[Hit]) -> tuple[list[Unmarked], str]:
    base = git(repo, "merge-base", "HEAD", ref).strip()
    base_desc = git(repo, "log", "-1", "--format=%h %ad %s", "--date=short", base).strip()
    specs = [r.relative_to(repo).as_posix() for r in roots]
    diff = git(repo, "diff", "-U0", "--no-color", "--no-renames", base, "HEAD", "--",
               *specs, ":(exclude,glob)**/_*/**", ":(exclude,glob)**/_*/*")

    by_file: dict[str, list[Hit]] = defaultdict(list)
    for h in hits:
        by_file[h.file].append(h)

    def covered(f: str, start: int, end: int) -> bool:
        for h in by_file.get(f, ()):
            if h.kind == "file":
                return True
            # A marker on the line, inside the range, or on an own-line comment just above it.
            lo = h.line
            hi = h.end_line + (2 if h.kind in ("own-line", "commented-out") else 0)
            if lo <= end + 1 and hi >= start - 1:
                return True
        return False

    out: list[Unmarked] = []
    ctx_cache: dict[str, tuple[list[str], list[Ctx]]] = {}

    def ctx_for(f: str, line: int) -> Ctx:
        if f not in ctx_cache:
            p = repo / f
            ls = p.read_text(encoding="utf-8-sig", errors="replace").splitlines() if p.exists() else []
            ctx_cache[f] = (ls, build_contexts(ls))
        ls, cs = ctx_cache[f]
        return cs[min(max(line - 1, 0), len(cs) - 1)] if cs else Ctx()

    cur_file = None
    new_file = False
    pending: tuple[int, int, str, list[str]] | None = None

    def flush():
        nonlocal pending
        if pending is None:
            return
        start, end, kind, body = pending
        pending = None
        if cur_file is None or not cur_file.endswith(".yml"):
            return
        meaningful = [b for b in body if b.strip() and not b.strip().startswith("#")]
        if not meaningful:
            return  # whitespace/comment-only change
        if covered(cur_file, start, end):
            return
        c = ctx_for(cur_file, start)
        out.append(Unmarked(cur_file, start, end, kind, meaningful[0].strip()[:100],
                            c.proto_type, c.proto_id, c.component))

    for line in diff.splitlines():
        if line.startswith("diff --git"):
            flush()
            cur_file, new_file = None, False
        elif line.startswith("new file mode"):
            new_file = True
        elif line.startswith("+++ "):
            cur_file = line[6:] if line.startswith("+++ b/") else None
            if cur_file and new_file:
                c = ctx_for(cur_file, 1)
                out.append(Unmarked(cur_file, 1, len(ctx_cache[cur_file][0]), "new-file",
                                    "(whole file added outside a fork folder)",
                                    c.proto_type, c.proto_id))
                cur_file = None
        elif line.startswith("@@") and cur_file:
            flush()
            m = HUNK_RE.match(line)
            old_n = int(m.group(2) if m.group(2) is not None else 1)
            new_s, new_n = int(m.group(3)), int(m.group(4) if m.group(4) is not None else 1)
            if new_n == 0:
                pending = (max(new_s, 1), max(new_s, 1), "deleted", [])
            else:
                pending = (new_s, new_s + new_n - 1, "changed", [])
        elif pending is not None and line[:1] in "+-":
            start, end, kind, body = pending
            if kind == "deleted" or line[0] == "+":
                body.append(line[1:])
    flush()
    return out, base_desc


# --- Output ---------------------------------------------------------------------

def proto_label(t: str, i: str) -> str:
    if not t and not i:
        return "(outside any prototype)"
    return f"{t or '?'} {i or '(no id)'}"


def print_text(hits: list[Hit], unmarked: list[Unmarked] | None, base_desc: str,
               warnings: list[str], summary_only: bool):
    w = sys.stdout.write
    if not summary_only:
        by_file: dict[str, list[Hit]] = defaultdict(list)
        for h in hits:
            by_file[h.file].append(h)
        for f in sorted(by_file):
            fhits = by_file[f]
            header = next((h for h in fhits if h.kind == "file"), None)
            w(f"\n{f}" + (f"   [WHOLE FILE: {header.fork} — \"{header.comment}\"]" if header else "") + "\n")
            last_proto = None
            for h in fhits:
                if h.kind == "file":
                    continue
                pl = proto_label(h.proto_type, h.proto_id)
                if pl != last_proto:
                    w(f"  {pl}\n")
                    last_proto = pl
                loc = f"L{h.line}" if h.line == h.end_line else f"L{h.line}-{h.end_line}"
                where = ".".join(x for x in (h.component, h.key) if x)
                w(f"    {loc:<11} {h.fork:<12} {h.kind:<14} {where:<34} # {h.comment}\n")

        if unmarked is not None:
            w(f"\n\n==== Unmarked edits (vs {base_desc}) ====\n")
            by_file_u: dict[str, list[Unmarked]] = defaultdict(list)
            for u in unmarked:
                by_file_u[u.file].append(u)
            for f in sorted(by_file_u):
                w(f"\n{f}\n")
                for u in by_file_u[f]:
                    loc = f"L{u.line}" if u.line == u.end_line else f"L{u.line}-{u.end_line}"
                    pl = proto_label(u.proto_type, u.proto_id)
                    w(f"    {loc:<11} {u.kind:<9} {pl:<45} {u.sample}\n")

    # Summary
    w("\n\n==== Summary ====\n")
    files = {h.file for h in hits}
    whole = {h.file for h in hits if h.kind == "file"}
    protos = {(h.file, h.proto_type, h.proto_id) for h in hits if h.kind != "file" and h.proto_id}
    w(f"Marked edits: {len(hits)} in {len(files)} files "
      f"({len(whole)} whole-file headers), touching {len(protos)} prototypes\n")
    w("\nBy fork:\n")
    for k, v in Counter(h.fork for h in hits).most_common():
        w(f"  {k:<14} {v}\n")
    w("\nBy kind:\n")
    for k, v in Counter(h.kind for h in hits).most_common():
        w(f"  {k:<14} {v}\n")
    w("\nBy prototype type:\n")
    for k, v in Counter(t for (_, t, _) in protos).most_common(15):
        w(f"  {k:<22} {v}\n")
    w("\nMost-edited files:\n")
    for k, v in Counter(h.file for h in hits).most_common(15):
        w(f"  {v:>4}  {k}\n")
    if unmarked is not None:
        uk = Counter(u.kind for u in unmarked)
        w(f"\nUnmarked edits (vs {base_desc}): {len(unmarked)} hunks in "
          f"{len({u.file for u in unmarked})} files "
          f"({uk['changed']} changed, {uk['deleted']} deleted, {uk['new-file']} new files)\n")
    if warnings:
        w(f"\nWarnings ({len(warnings)}):\n")
        for x in warnings:
            w(f"  {x}\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    ap.add_argument("roots", nargs="*", help="Folders to scan (default: Resources/Prototypes)")
    ap.add_argument("--fork", action="append", default=[],
                    help="Only these forks (repeatable): " + ", ".join(sorted({n for n, _ in STRONG_TAGS + WEAK_TAGS})))
    ap.add_argument("--kind", action="append", default=[],
                    help="Only these kinds (repeatable): inline, own-line, commented-out, block, file")
    ap.add_argument("--unmarked", nargs="?", const="wizden/master", metavar="REF",
                    help="Also list untagged edits vs. merge-base(HEAD, REF) (default REF: wizden/master)")
    ap.add_argument("--format", choices=["text", "json", "csv"], default="text")
    ap.add_argument("--summary", action="store_true", help="Text format: only print the summary")
    args = ap.parse_args()

    repo = Path(git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    roots = [(Path.cwd() / r).resolve() for r in args.roots] or [repo / "Resources" / "Prototypes"]

    hits: list[Hit] = []
    warnings: list[str] = []
    for p, rel in iter_yaml(roots, repo):
        h, wn = scan_file(p, rel)
        hits += h
        warnings += wn

    unmarked, base_desc = None, ""
    if args.unmarked:
        # Coverage uses every marker, before --fork/--kind filtering.
        unmarked, base_desc = find_unmarked(repo, roots, args.unmarked, hits)

    if args.fork:
        want = {f.lower() for f in args.fork}
        hits = [h for h in hits if h.fork.lower() in want]
    if args.kind:
        want = {k.lower() for k in args.kind}
        hits = [h for h in hits if h.kind in want]

    if args.format == "json":
        json.dump({"marked": [asdict(h) for h in hits],
                   "unmarked": [asdict(u) for u in unmarked] if unmarked is not None else None,
                   "unmarked_base": base_desc or None,
                   "warnings": warnings}, sys.stdout, indent=2, ensure_ascii=False)
        sys.stdout.write("\n")
    elif args.format == "csv":
        wr = csv.writer(sys.stdout)
        wr.writerow(["status", "file", "line", "end_line", "fork", "kind", "proto_type", "proto_id",
                     "component", "key", "comment", "code"])
        for h in hits:
            wr.writerow(["marked", h.file, h.line, h.end_line, h.fork, h.kind, h.proto_type, h.proto_id,
                         h.component, h.key, h.comment, h.code])
        for u in unmarked or []:
            wr.writerow(["unmarked", u.file, u.line, u.end_line, "", u.kind, u.proto_type, u.proto_id,
                         u.component, "", "", u.sample])
    else:
        print_text(hits, unmarked, base_desc, warnings, args.summary)


if __name__ == "__main__":
    try:
        main()
    except BrokenPipeError:   # e.g. piped into `head`
        sys.stderr.close()
