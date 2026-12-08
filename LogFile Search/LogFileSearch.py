#!/usr/bin/env python3
"""A command‑line log and artifact search utility designed to support SOC operations, 
digital forensics, and incident response (DFIR) workflows. The script enables analysts 
to quickly locate indicators of interest—such as keywords, IP addresses (including CIDR ranges), 
and MAC addresses—across large collections of logs and host‑based artifacts.

Optional packages:
    python -m pip install python-docx openpyxl rapidfuzz

    ver.1.0.0
"""
from __future__ import annotations

import argparse
import codecs
import concurrent.futures
import fnmatch
import io
import ipaddress
import json
import os
import re
import stat
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Sequence
from zipfile import BadZipFile, ZipFile

try:
    from docx import Document
except ImportError:
    Document = None
try:
    import openpyxl
except ImportError:
    openpyxl = None
try:
    from rapidfuzz import fuzz
except ImportError:
    fuzz = None

TEXT_EXTS = {".txt", ".log", ".csv", ".ini", ".json", ".xml"}
TOP_LEVEL_EXTS = TEXT_EXTS | {".docx", ".xlsx", ".zip"}
IP_RE = re.compile(r"(?<![0-9A-Fa-f:.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9A-Fa-f:.])")
MAC_RE = re.compile(
    r"(?<![0-9A-Fa-f])(?:(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}"
    r"|(?:[0-9A-Fa-f]{4}\.){2}[0-9A-Fa-f]{4})(?![0-9A-Fa-f])"
)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class Colors:
    GREEN = "\033[92m"
    YELLOW = "\033[93m"
    RED = "\033[91m"
    CYAN = "\033[96m"
    RESET = "\033[0m"


@dataclass(frozen=True)
class Limits:
    max_file_bytes: int = 100 * 1024 * 1024
    max_files: int = 100_000
    max_terms: int = 100
    max_term_len: int = 256
    max_matches_per_term: int = 10_000
    max_fuzzy_line: int = 16_384
    max_archive_members: int = 10_000
    max_archive_total: int = 500 * 1024 * 1024
    max_archive_member: int = 100 * 1024 * 1024
    max_compression_ratio: float = 100.0
    max_zip_depth: int = 2
    max_excel_cells: int = 1_000_000
    max_docx_items: int = 1_000_000


@dataclass(frozen=True)
class Term:
    label: str
    kind: str
    value: object
    normalized: str


@dataclass(frozen=True)
class Match:
    term: str
    path: str
    source: str
    location: str
    preview: str
    approximate: bool = False


@dataclass(frozen=True)
class Failure:
    path: str
    error_type: str
    message: str


@dataclass
class FileResult:
    matches: list[Match] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    archive_members_scanned: int = 0
    archive_members_skipped: int = 0
    nested_archives_scanned: int = 0


@dataclass
class Summary:
    discovered: int = 0
    scanned: int = 0
    skipped: int = 0
    matches: list[Match] = field(default_factory=list)
    failures: list[Failure] = field(default_factory=list)
    skipped_exts: dict[str, int] = field(default_factory=dict)
    limited: bool = False
    archives_scanned: int = 0
    archive_members_scanned: int = 0
    archive_members_skipped: int = 0
    nested_archives_scanned: int = 0


def safe_text(value: object) -> str:
    text = os.fspath(value) if isinstance(value, os.PathLike) else str(value)
    return ascii(text)[1:-1]


def safe_error(exc: Exception) -> str:
    return CONTROL_RE.sub("?", str(exc).replace("\r", " ").replace("\n", " "))[:300]


def color(text: str, shade: str, enabled: bool) -> str:
    return f"{shade}{text}{Colors.RESET}" if enabled else text


def split_values(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip().strip('"').strip("'") for part in value.split(",") if part.strip()]


def normalize_mac(value: str, prefix: bool) -> str:
    result = re.sub(r"[^0-9A-Fa-f]", "", value).casefold()
    if prefix and not 6 <= len(result) <= 12:
        raise ValueError("MAC prefixes require 6 to 12 hexadecimal characters")
    if not prefix and len(result) != 12:
        raise ValueError("MAC addresses require exactly 12 hexadecimal characters")
    return result


def build_terms(keywords: Sequence[str], ips: Sequence[str], macs: Sequence[str],
                prefix: bool, limits: Limits) -> list[Term]:
    if not keywords and not ips and not macs:
        raise ValueError("No search terms supplied")
    if len(keywords) + len(ips) + len(macs) > limits.max_terms:
        raise ValueError(f"At most {limits.max_terms} terms are allowed")
    terms: list[Term] = []
    for value in keywords:
        if len(value) > limits.max_term_len:
            raise ValueError(f"Keyword exceeds {limits.max_term_len} characters")
        terms.append(Term(value, "keyword", value, value.casefold()))
    for value in ips:
        if prefix and "/" not in value:
            try:
                address = ipaddress.ip_address(value)
                terms.append(Term(f"IP-{value}", "ip", address, str(address)))
            except ValueError:
                if not re.fullmatch(r"(?:\d{1,3}\.){1,3}\d{0,3}", value):
                    raise ValueError(f"Invalid IP prefix: {value}")
                octets = [x for x in value.rstrip(".").split(".") if x]
                if len(octets) < 2 or any(int(x) > 255 for x in octets):
                    raise ValueError("IP prefixes require at least two valid octets")
                terms.append(Term(f"IP-{value}", "ip_prefix", value, value))
        elif "/" in value:
            network = ipaddress.ip_network(value, strict=False)
            terms.append(Term(f"IP-{value}", "cidr", network, str(network)))
        else:
            address = ipaddress.ip_address(value)
            terms.append(Term(f"IP-{value}", "ip", address, str(address)))
    for value in macs:
        normalized = normalize_mac(value, prefix)
        kind = "mac_prefix" if prefix and len(normalized) < 12 else "mac"
        terms.append(Term(f"MAC-{value}", kind, normalized, normalized))
    return terms


def extract_ips(text: str) -> Iterator[ipaddress.IPv4Address]:
    for candidate in IP_RE.findall(text):
        try:
            yield ipaddress.ip_address(candidate)
        except ValueError:
            pass


def extract_macs(text: str) -> Iterator[str]:
    for candidate in MAC_RE.findall(text):
        yield re.sub(r"[^0-9A-Fa-f]", "", candidate).casefold()


def term_matches(term: Term, text: str, folded: str, fuzzy_enabled: bool,
                 threshold: int, limits: Limits) -> tuple[bool, bool]:
    if term.kind == "keyword":
        if term.normalized in folded:
            return True, False
        if (fuzzy_enabled and fuzz and len(term.normalized) >= 4
                and len(text) <= limits.max_fuzzy_line
                and fuzz.partial_ratio(term.normalized, folded) >= threshold):
            return True, True
        return False, False
    if term.kind == "ip":
        return any(ip == term.value for ip in extract_ips(text)), False
    if term.kind == "cidr":
        return any(ip in term.value for ip in extract_ips(text)), False
    if term.kind == "ip_prefix":
        return any(str(ip).startswith(str(term.value)) for ip in extract_ips(text)), False
    if term.kind == "mac":
        return any(mac == term.value for mac in extract_macs(text)), False
    if term.kind == "mac_prefix":
        return any(mac.startswith(str(term.value)) for mac in extract_macs(text)), False
    return False, False


def preview(text: str, size: int = 300) -> str:
    clean = " ".join(text.split())
    return clean if len(clean) <= size else clean[:size - 3] + "..."


def add_matches(result: FileResult, virtual_path: str, source: str, location: str,
                text: str, terms: Sequence[Term], found: set[str], files_only: bool,
                fuzzy_enabled: bool, threshold: int, limits: Limits,
                counts: dict[str, int]) -> None:
    folded = text.casefold()
    for term in terms:
        if files_only and term.label in found:
            continue
        if counts.get(term.label, 0) >= limits.max_matches_per_term:
            continue
        matched, approximate = term_matches(term, text, folded, fuzzy_enabled, threshold, limits)
        if matched:
            result.matches.append(Match(term.label, virtual_path, source, location,
                                        preview(text), approximate))
            found.add(term.label)
            counts[term.label] = counts.get(term.label, 0) + 1


def validate_disk_file(root: Path, path: Path, limits: Limits) -> Path:
    if path.is_symlink():
        raise ValueError("Symbolic links are not scanned")
    resolved = path.resolve(strict=True)
    resolved.relative_to(root)
    info = resolved.stat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Not a regular file")
    if info.st_size > limits.max_file_bytes:
        raise ValueError(f"File exceeds {limits.max_file_bytes} bytes")
    return resolved


def validate_archive(archive: ZipFile, limits: Limits):
    members = archive.infolist()
    if len(members) > limits.max_archive_members:
        raise ValueError("Archive contains too many members")
    total = 0
    for member in members:
        if member.is_dir() or member.flag_bits & 1:
            continue
        if member.file_size > limits.max_archive_member:
            raise ValueError(f"Archive member is too large: {member.filename}")
        total += member.file_size
        if total > limits.max_archive_total:
            raise ValueError("Archive expands beyond the configured total limit")
        if member.file_size / max(member.compress_size, 1) > limits.max_compression_ratio:
            raise ValueError(f"Suspicious compression ratio: {member.filename}")
    return members


def safe_member_name(name: str) -> str:
    normalized = name.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    if normalized.startswith("/") or any(part == ".." for part in parts):
        raise ValueError("Unsafe archive member path")
    return "/".join(parts)


def disk_lines(path: Path):
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for number, line in enumerate(handle, 1):
            yield f"line {number}", line


def archive_lines(archive: ZipFile, member):
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""
    number = 0
    with archive.open(member) as handle:
        while True:
            data = handle.read(64 * 1024)
            if not data:
                break
            pending += decoder.decode(data)
            while "\n" in pending:
                line, pending = pending.split("\n", 1)
                number += 1
                yield f"line {number}", line + "\n"
        pending += decoder.decode(b"", final=True)
        if pending:
            yield f"line {number + 1}", pending


def validate_office(path: Path, limits: Limits) -> None:
    try:
        with ZipFile(path) as archive:
            validate_archive(archive, limits)
    except BadZipFile as exc:
        raise ValueError("Invalid Office document") from exc


def docx_items(path: Path, limits: Limits):
    if Document is None:
        raise RuntimeError("DOCX support requires: python -m pip install python-docx")
    validate_office(path, limits)
    document = Document(path)
    count = 0
    for number, paragraph in enumerate(document.paragraphs, 1):
        count += 1
        if count > limits.max_docx_items:
            raise ValueError("DOCX content limit reached")
        if paragraph.text:
            yield f"paragraph {number}", paragraph.text
    for tn, table in enumerate(document.tables, 1):
        for rn, row in enumerate(table.rows, 1):
            for cn, cell in enumerate(row.cells, 1):
                count += 1
                if count > limits.max_docx_items:
                    raise ValueError("DOCX content limit reached")
                if cell.text:
                    yield f"table {tn}, row {rn}, cell {cn}", cell.text


def xlsx_items(path: Path, limits: Limits):
    if openpyxl is None:
        raise RuntimeError("XLSX support requires: python -m pip install openpyxl")
    validate_office(path, limits)
    workbook = openpyxl.load_workbook(path, read_only=True, data_only=True, keep_links=False)
    cells = 0
    try:
        for sheet in workbook.worksheets:
            for rn, row in enumerate(sheet.iter_rows(values_only=True), 1):
                for cn, cell in enumerate(row, 1):
                    cells += 1
                    if cells > limits.max_excel_cells:
                        raise ValueError("Spreadsheet cell limit reached")
                    if cell is not None:
                        yield f"{sheet.title}!R{rn}C{cn}", str(cell)
    finally:
        workbook.close()


def scan_zip(archive: ZipFile, label: str, terms: Sequence[Term], files_only: bool,
             fuzzy_enabled: bool, threshold: int, limits: Limits,
             result: FileResult, depth: int) -> None:
    for member in validate_archive(archive, limits):
        if member.is_dir():
            continue
        try:
            name = safe_member_name(member.filename)
            virtual = f"{label}::{name}"
            suffix = Path(name).suffix.casefold()
            if member.flag_bits & 1:
                result.archive_members_skipped += 1
                result.failures.append(Failure(virtual, "EncryptedZipMember",
                                               "Encrypted member skipped; no password supplied"))
            elif suffix in TEXT_EXTS:
                result.archive_members_scanned += 1
                found: set[str] = set()
                counts: dict[str, int] = {}
                for location, text in archive_lines(archive, member):
                    add_matches(result, virtual, suffix.lstrip("."), location, text,
                                terms, found, files_only, fuzzy_enabled, threshold,
                                limits, counts)
                    if files_only and len(found) == len(terms):
                        break
            elif suffix == ".zip":
                if depth >= limits.max_zip_depth:
                    result.archive_members_skipped += 1
                    continue
                data = archive.read(member)
                result.nested_archives_scanned += 1
                with ZipFile(io.BytesIO(data)) as nested:
                    scan_zip(nested, virtual, terms, files_only, fuzzy_enabled,
                             threshold, limits, result, depth + 1)
            else:
                result.archive_members_skipped += 1
        except Exception as exc:
            result.failures.append(Failure(f"{label}::{member.filename}",
                                           type(exc).__name__, safe_error(exc)))


def scan_one(path: Path, root: Path, terms: Sequence[Term], files_only: bool,
             fuzzy_enabled: bool, threshold: int, limits: Limits) -> FileResult:
    result = FileResult()
    try:
        path = validate_disk_file(root, path, limits)
        suffix = path.suffix.casefold()
        if suffix == ".zip":
            with ZipFile(path) as archive:
                scan_zip(archive, str(path), terms, files_only, fuzzy_enabled,
                         threshold, limits, result, 1)
            return result
        if suffix in TEXT_EXTS:
            iterator = disk_lines(path)
        elif suffix == ".docx":
            iterator = docx_items(path, limits)
        elif suffix == ".xlsx":
            iterator = xlsx_items(path, limits)
        else:
            raise ValueError(f"Unsupported extension: {suffix}")
        found: set[str] = set()
        counts: dict[str, int] = {}
        for location, text in iterator:
            add_matches(result, str(path), suffix.lstrip("."), location, text,
                        terms, found, files_only, fuzzy_enabled, threshold, limits, counts)
            if files_only and len(found) == len(terms):
                break
    except Exception as exc:
        result.failures.append(Failure(str(path), type(exc).__name__, safe_error(exc)))
    return result


def path_allowed(relative: str, includes: Sequence[str], excludes: Sequence[str]) -> bool:
    normalized = relative.replace(os.sep, "/")
    name = Path(relative).name
    if includes and not any(fnmatch.fnmatch(normalized, p) or fnmatch.fnmatch(name, p)
                            for p in includes):
        return False
    return not any(fnmatch.fnmatch(normalized, p) or fnmatch.fnmatch(name, p)
                   for p in excludes)


def discover(root: Path, includes: Sequence[str], excludes: Sequence[str], limits: Limits):
    files: list[Path] = []
    skipped = 0
    skipped_exts: dict[str, int] = {}
    for current, directories, names in os.walk(root, followlinks=False):
        base = Path(current)
        directories[:] = sorted(name for name in directories if not (base / name).is_symlink())
        for name in sorted(names):
            path = base / name
            relative = str(path.relative_to(root))
            suffix = path.suffix.casefold() or "<no extension>"
            if suffix not in TOP_LEVEL_EXTS:
                skipped += 1
                skipped_exts[suffix] = skipped_exts.get(suffix, 0) + 1
                continue
            if not path_allowed(relative, includes, excludes):
                skipped += 1
                continue
            files.append(path)
            if len(files) >= limits.max_files:
                return files, skipped, skipped_exts, True
    return files, skipped, skipped_exts, False


def run(root: Path, terms: Sequence[Term], includes: Sequence[str], excludes: Sequence[str],
        workers: int, files_only: bool, fuzzy_enabled: bool, threshold: int,
        limits: Limits) -> Summary:
    files, skipped, skipped_exts, limited = discover(root, includes, excludes, limits)
    summary = Summary(len(files), skipped=skipped, skipped_exts=skipped_exts, limited=limited)
    def task(path):
        return scan_one(path, root, terms, files_only, fuzzy_enabled, threshold, limits)
    executor = None
    results = map(task, files)
    if workers > 1:
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        results = executor.map(task, files)
    try:
        for path, result in zip(files, results):
            summary.scanned += 1
            summary.matches.extend(result.matches)
            summary.failures.extend(result.failures)
            if path.suffix.casefold() == ".zip":
                summary.archives_scanned += 1
            summary.archive_members_scanned += result.archive_members_scanned
            summary.archive_members_skipped += result.archive_members_skipped
            summary.nested_archives_scanned += result.nested_archives_scanned
    finally:
        if executor:
            executor.shutdown()
    summary.matches.sort(key=lambda item: (item.term.casefold(), item.path.casefold(), item.location))
    summary.failures.sort(key=lambda item: item.path.casefold())
    return summary


def existing_directory(value: str) -> Path:
    try:
        path = Path(value.strip().strip('"').strip("'")).expanduser().resolve(strict=True)
    except OSError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    if not path.is_dir():
        raise argparse.ArgumentTypeError("Path is not a directory")
    return path


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Must be an integer") from exc
    if number < 1:
        raise argparse.ArgumentTypeError("Must be at least 1")
    return number


def threshold_value(value: str) -> int:
    number = positive_int(value)
    if number > 100:
        raise argparse.ArgumentTypeError("Must be between 1 and 100")
    return number


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        formatter_class=argparse.RawTextHelpFormatter,
        description=(
            "Fast, defensive multi-file IOC search utility.\n\n"
            "Default behavior:\n"
            "  * Exact keyword, IP, CIDR, and MAC matching\n"
            "  * XML/JSON/INI/CSV/log files are searched as raw text\n"
            "  * ZIP archives are searched without extraction\n"
            "  * Nested ZIP depth defaults to 2\n"
            "  * Fuzzy keyword matching is opt-in\n\n"
            "Example:\n"
            "  LogSearch.py -D C:\\Logs -I 192.168.1.25,10.0.0.0/24 -K Cisco,Zscaler\n"
        ))
    p.add_argument("-D", "--directory", required=True, type=existing_directory)
    p.add_argument("-K", "--keywords", help="Comma-separated literal keywords")
    p.add_argument("-I", "--ip", dest="ips", help="Comma-separated IPs or CIDRs")
    p.add_argument("-M", "--mac", dest="macs", help="Comma-separated MAC addresses")
    p.add_argument("-P", "--prefix", action="store_true", help="Enable validated IP/MAC prefixes")
    p.add_argument("--fuzzy", action="store_true", help="Enable approximate keyword matching")
    p.add_argument("--fuzzy-threshold", type=threshold_value, default=90)
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--files", action="store_true", help="One result per file/member and term (default)")
    mode.add_argument("--matches", action="store_true", help="Show all locations and previews")
    p.add_argument("--include", metavar="PATTERN", action="append", default=[],
                   help='Only search matching top-level paths; repeatable, e.g. --include "*.zip"')
    p.add_argument("--exclude", metavar="PATTERN", action="append", default=[],
                   help='Skip matching top-level paths; repeatable, e.g. --exclude "*debug*"')
    p.add_argument("--workers", type=positive_int, default=1, help="Concurrent files (default: 1)")
    p.add_argument("--max-file-mib", type=positive_int, default=100,
                   help="Maximum top-level file/archive member size (default: 100)")
    p.add_argument("--max-expanded-mib", type=positive_int, default=500,
                   help="Maximum expanded content per archive (default: 500)")
    p.add_argument("--zip-depth", type=positive_int, default=2,
                   help="Maximum nested ZIP depth (default: 2)")
    p.add_argument("--case", dest="case_id", help="Case ID included in JSONL")
    p.add_argument("--jsonl", action="store_true",
                   help="Output JSON Lines for automation instead of normal text")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--verbose", action="store_true", help="Show file/member failures")
    p.add_argument("--show-skipped", action="store_true",
                   help="Show unsupported top-level extension counts")
    return p


def display(summary: Summary, terms: Sequence[Term], args, elapsed: float) -> None:
    if args.jsonl:
        for item in summary.matches:
            print(json.dumps({"type": "match", "case_id": args.case_id,
                "term": item.term, "path": item.path, "source": item.source,
                "location": item.location if args.matches else None,
                "preview": item.preview if args.matches else None,
                "approximate": item.approximate}, ensure_ascii=True))
        for item in summary.failures:
            print(json.dumps({"type": "failure", "case_id": args.case_id,
                "path": item.path, "error_type": item.error_type,
                "message": item.message}, ensure_ascii=True))
        print(json.dumps({"type": "summary", "case_id": args.case_id,
            "top_level_discovered": summary.discovered, "top_level_scanned": summary.scanned,
            "top_level_skipped": summary.skipped, "matches": len(summary.matches),
            "failures": len(summary.failures), "archives_scanned": summary.archives_scanned,
            "archive_members_scanned": summary.archive_members_scanned,
            "archive_members_skipped": summary.archive_members_skipped,
            "nested_archives_scanned": summary.nested_archives_scanned,
            "elapsed_seconds": round(elapsed, 3), "limited": summary.limited,
            "skipped_extensions": summary.skipped_exts}))
        return
    use_color = sys.stdout.isatty() and not args.quiet and os.environ.get("NO_COLOR") is None
    grouped = {term.label: [] for term in terms}
    for item in summary.matches:
        grouped[item.term].append(item)
    for term in terms:
        if not grouped[term.label] and not args.quiet:
            print(color("[NONE ]", Colors.YELLOW, use_color), safe_text(term.label))
        for item in grouped[term.label]:
            marker = "[FUZZY]" if item.approximate else "[FOUND]"
            shade = Colors.CYAN if item.approximate else Colors.GREEN
            print(color(marker, shade, use_color), safe_text(item.term), "->", safe_text(item.path))
            if args.matches:
                print("        ", safe_text(item.location), ":", safe_text(item.preview))
    if args.verbose:
        for item in summary.failures:
            print(color("[ERROR]", Colors.RED, use_color), safe_text(item.path),
                  f"({safe_text(item.error_type)}: {safe_text(item.message)})", file=sys.stderr)
    if not args.quiet:
        print(f"\nScanned {summary.scanned} top-level file(s) in {elapsed:.2f}s; "
              f"{len(summary.matches)} match record(s), {len(summary.failures)} failure(s), "
              f"{summary.skipped} unsupported/filtered top-level file(s) skipped.")
        if summary.archives_scanned:
            print(f"ZIP coverage: {summary.archives_scanned} top-level archive(s), "
                  f"{summary.archive_members_scanned} searchable member(s), "
                  f"{summary.nested_archives_scanned} nested archive(s), "
                  f"{summary.archive_members_skipped} unsupported/encrypted/depth-limited member(s) skipped.")
        if summary.failures and not args.verbose:
            print("[WARNING] Some files or archive members failed; rerun with --verbose.", file=sys.stderr)
        if summary.limited:
            print("[WARNING] File discovery limit reached; results are incomplete.", file=sys.stderr)
        if args.show_skipped and summary.skipped_exts:
            print("\nUnsupported top-level extensions:")
            for extension, count in sorted(summary.skipped_exts.items(), key=lambda x: (-x[1], x[0])):
                print(f"  {safe_text(extension):16} {count}")


def main() -> int:
    p = parser()
    args = p.parse_args()
    if args.fuzzy and fuzz is None:
        p.error("--fuzzy requires: python -m pip install rapidfuzz")
    try:
        limits = Limits(
            max_file_bytes=args.max_file_mib * 1024 * 1024,
            max_archive_member=args.max_file_mib * 1024 * 1024,
            max_archive_total=args.max_expanded_mib * 1024 * 1024,
            max_zip_depth=args.zip_depth,
        )
        terms = build_terms(split_values(args.keywords), split_values(args.ips),
                            split_values(args.macs), args.prefix, limits)
    except ValueError as exc:
        p.error(str(exc))
    started = time.perf_counter()
    summary = run(args.directory, terms, args.include, args.exclude, args.workers,
                  not args.matches, args.fuzzy, args.fuzzy_threshold, limits)
    display(summary, terms, args, time.perf_counter() - started)
    if summary.limited:
        return 3
    if summary.failures:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
