"""Command line for the Metatron product settings and geo hook."""

from __future__ import annotations

import argparse
import errno
import json
import math
import os
import sys
from collections.abc import Iterator
from contextlib import nullcontext
from pathlib import Path
from typing import BinaryIO

from scalvs_metatron import __version__
from scalvs_metatron.geo_fetch import (
    GeoFetchError,
    discard_closed_stderr,
    discard_stream,
    fetch_datasets,
    warn,
)
from scalvs_metatron.geo_hook import (
    annotate,
    dataset_status,
    load_configured_dataset,
    policy_decision,
)
from scalvs_metatron.geo_loader import GeoDataError, GeoDataset
from scalvs_metatron.paths import (
    HomeDirectoryError,
    geo_data_dir,
    geo_lock_path,
    path_argument,
    path_text,
)
from scalvs_metatron.settings import (
    SettingsError,
    describe_geo_routing,
    env_geo_override,
    is_geo_enabled,
    set_geo_routing,
)

# Longest batch record, not counting its newline. Without a cap, input that
# never sends a newline is buffered until memory runs out.
_MAX_LINE_BYTES = 1024 * 1024

_EPILOG = """
Geo routing is off by default. While it is off, cyber policy, annotation,
and logging stay on the default path and do not read geo datasets.

`settings --geo-routing on|off` persists the toggle. On annotate and policy,
`--geo-routing` and `--no-geo-routing` apply to the current process only.
INFINITUM_GEO_ENABLED, when set to on or off, overrides the saved toggle for
the current process. A process flag wins over the environment.

`settings --json` prints the toggle as one JSON object. `fetch` downloads
the pinned datasets and `status` checks them; `status --json` prints the
same report as one JSON object. `--lock` and
`--dest` on `status`, `annotate` and `policy` use the files that `fetch`
wrote with the same options.
`annotate` and `policy` accept `--input FILE` (or `-` for stdin) with one JSON object per
line, and print one JSON result per line. A line over 1 MiB is rejected.
""".strip()


def _subject_text(value: str) -> str:
    # A blank value would exit 0 with no matches, which reads as a lookup that
    # found nothing when none was made.
    if not value.strip():
        raise argparse.ArgumentTypeError("value must not be blank")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scalvs-metatron",
        description="Scalvs.ai Metatron bot product tools.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument(
        "--config",
        type=path_text,
        help="Settings file. Defaults to the user config path.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    settings = commands.add_parser(
        "settings",
        parents=[shared],
        help="Show or persist the geo-routing toggle (default off).",
        description="Show or persist the geo-routing toggle. The saved default is off.",
    )
    settings.add_argument(
        "--geo-routing",
        choices=("on", "off"),
        help="Persist geo routing. Off keeps the default behavior.",
    )
    settings.add_argument(
        "--json",
        action="store_true",
        help="Print the toggle as one JSON object instead of text.",
    )

    annotate_cmd = commands.add_parser(
        "annotate",
        parents=[shared],
        help="Annotate a record. Geo fields are added only when geo routing is on.",
    )
    _add_subject(annotate_cmd)
    _add_process_flag(annotate_cmd)
    _add_dataset_paths(annotate_cmd)

    policy = commands.add_parser(
        "policy",
        parents=[shared],
        help="Print the cyber policy decision. Off matches the default decision.",
    )
    _add_subject(policy)
    _add_process_flag(policy)
    _add_dataset_paths(policy)

    status = commands.add_parser(
        "status",
        parents=[shared],
        help="Check the toggle and the datasets. Exits 1 if datasets are not ready.",
    )
    status.add_argument(
        "--json",
        action="store_true",
        help="Print one JSON object instead of text. The exit code is the same.",
    )
    status.add_argument("--lock", type=path_argument, help="Lockfile to check against.")
    status.add_argument("--dest", type=path_argument, help="Dataset directory to check.")

    ontology = commands.add_parser(
        "ontology",
        help="Query the ontology or run governed actions. JSON Lines in, JSON Lines out.",
        description=(
            "Each input line is {\"principal\": {\"id\", \"roles\", \"attributes\"}, and either "
            "\"tool\" + \"arguments\" or \"method\" + \"path\" (+ \"body\")}. "
            "Each output line is {\"status\", \"body\"}."
        ),
    )
    ontology.add_argument("--input", metavar="FILE", default="-", help="JSON Lines file, or - for stdin.")
    ontology.add_argument("--store", type=path_argument, help="Ontology JSON store (persists registry).")
    ontology.add_argument("--audit", type=path_argument, help="Append-only hash-chained audit log.")
    ontology.add_argument("--lineage", type=path_argument, help="Lineage graph JSON store.")
    ontology.add_argument("--tools", action="store_true", help="Print the tool descriptors and exit.")

    fetch = commands.add_parser(
        "fetch",
        help="Download the pinned v2fly datasets and verify their checksums.",
    )
    fetch.add_argument("--lock", type=path_argument, help="Lockfile. Defaults to the pinned one.")
    fetch.add_argument("--dest", type=path_argument, help="Directory to write the datasets to.")
    return parser


def _add_subject(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--ip", type=_subject_text, help="IP address to annotate when geo routing is on.")
    parser.add_argument("--domain", type=_subject_text, help="Domain to annotate when geo routing is on.")
    parser.add_argument(
        "--input",
        metavar="FILE",
        help="Read one JSON object per line from FILE, or from stdin when FILE is -.",
    )


def _add_process_flag(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--geo-routing",
        action="store_const",
        const=True,
        dest="geo_flag",
        help="Turn geo routing on for this process without saving it.",
    )
    group.add_argument(
        "--no-geo-routing",
        action="store_const",
        const=False,
        dest="geo_flag",
        help="Turn geo routing off for this process without saving it.",
    )
    parser.set_defaults(geo_flag=None)


def _add_dataset_paths(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--lock", type=path_argument, help="Lockfile to verify the datasets against."
    )
    parser.add_argument(
        "--dest", type=path_argument, help="Dataset directory to read when geo routing is on."
    )


def _load_for(args: argparse.Namespace) -> tuple[bool, GeoDataset | None]:
    """Resolve the toggle, and load the datasets only when it is on."""
    enabled = is_geo_enabled(config_path=args.config, flag=args.geo_flag)
    if not enabled:
        return False, None
    paths = {"lock_path": args.lock, "data_dir": args.dest}
    given = {name: path for name, path in paths.items() if path is not None}
    return True, load_configured_dataset(**given)


def _print_toggle(state: dict, as_json: bool = False) -> None:
    if as_json:
        # Same keys as the geo_routing object in `status --json`.
        _emit(
            _encode(
                {
                    "saved": state["geo_routing"],
                    "effective": state["effective"],
                    "source": state["source"],
                    "config": state["config"],
                }
            )
        )
        return
    _emit(f"geo-routing: {'on' if state['geo_routing'] else 'off'}")
    _emit(f"effective: {'on' if state['effective'] else 'off'}")
    _emit(f"source: {state['source']}")
    _emit(f"config: {state['config']}")


class _OutputClosed(Exception):
    """The reader of stdout went away, e.g. ``... | head -1``."""


class _OutputFailed(Exception):
    """A result could not be written, e.g. to a file on a full disk."""


def _encode(payload: dict) -> str:
    return json.dumps(payload, separators=(",", ":"))


def _emit(line: str) -> None:
    # Flush each result: a caller that pipes records in one at a time waits
    # for the answer before it sends the next one.
    try:
        print(line, flush=True)
    except OSError as exc:
        # Windows reports a closed pipe as EINVAL.
        if isinstance(exc, BrokenPipeError) or exc.errno == errno.EINVAL:
            raise _OutputClosed from exc
        # Not an OSError, so the batch reader's handler does not take it.
        raise _OutputFailed(str(exc)) from exc


def _discard_stdout() -> None:
    """Keep the interpreter's exit flush from failing a second time."""
    discard_stream(sys.stdout)


def _escape_unprintable_output() -> None:
    """Escape characters stdout cannot encode instead of crashing on them.

    A redirected stream or a legacy console code page cannot represent every
    file name, and `settings` and `status` print paths.
    """
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(errors="backslashreplace")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"number is out of range: {text}")
    return value


def _reject_constant(name: str):
    raise ValueError(f"{name} is not valid JSON")


def _print_status(
    config_path: str | None,
    as_json: bool = False,
    lock_path: Path | None = None,
    data_dir: Path | None = None,
) -> int:
    toggle = describe_geo_routing(config_path=config_path)
    status = dataset_status(lock_path, data_dir)
    if as_json:
        # One object on one line, so a health check can parse it without
        # depending on the text layout. ASCII escapes keep any path printable.
        _emit(
            _encode(
                {
                    "geo_routing": {
                        "saved": toggle["geo_routing"],
                        "effective": toggle["effective"],
                        "source": toggle["source"],
                        "config": toggle["config"],
                    },
                    "lockfile": status["lockfile"],
                    "data_dir": status["data_dir"],
                    "datasets": status["datasets"],
                    "ready": status["ready"],
                }
            )
        )
        return 0 if status["ready"] else 1
    _emit(f"geo-routing: {'on' if toggle['effective'] else 'off'} ({toggle['source']})")
    _emit(f"lockfile: {status['lockfile']}")
    _emit(f"data: {status['data_dir']}")
    for item in status["datasets"]:
        _emit(f"{item['name']}: {item['state']} (tag {item['tag']})")
    _emit(f"ready: {'yes' if status['ready'] else 'no'}")
    return 0 if status["ready"] else 1


def _bounded_lines(stream: BinaryIO) -> Iterator[bytes | None]:
    """Yield each line of ``stream``, or None for one over the size limit.

    The rest of an oversized line is read in pieces and dropped, so the next
    line keeps its own number.
    """
    while line := stream.readline(_MAX_LINE_BYTES + 1):
        if len(line) <= _MAX_LINE_BYTES or line.endswith(b"\n"):
            yield line
            continue
        yield None
        while line and not line.endswith(b"\n"):
            line = stream.readline(_MAX_LINE_BYTES)


def _run_batch(stream: BinaryIO, args: argparse.Namespace) -> int:
    """Process JSON Lines. A bad line is reported and the rest still run."""
    # Resolve the toggle and load the datasets once for the whole batch.
    enabled, dataset = _load_for(args)
    handler = annotate if args.command == "annotate" else policy_decision
    failures = 0
    for number, raw in enumerate(_bounded_lines(stream), start=1):
        try:
            if raw is None:
                raise ValueError(f"line is longer than {_MAX_LINE_BYTES} bytes")
            text = raw.decode("utf-8-sig").strip()
            if not text:
                continue
            # NaN and Infinity would be echoed back as output that strict
            # JSON readers reject.
            record = json.loads(
                text, parse_float=_finite_float, parse_constant=_reject_constant
            )
            if not isinstance(record, dict):
                raise ValueError("record must be a JSON object")
            # Encode here too: a record can be shallow enough to parse and
            # still too deep to write back out.
            output = _encode(handler(record, flag=enabled, dataset=dataset))
        except (ValueError, RecursionError) as exc:
            print(f"error: line {number}: {exc}", file=sys.stderr)
            failures += 1
            continue
        _emit(output)
    return 1 if failures else 0


def _run_ontology(args: argparse.Namespace) -> int:
    """Serve ontology requests from JSON Lines. A bad line is reported; the rest run."""
    from scalvs_metatron.ontology_actions import Principal
    from scalvs_metatron.ontology_api import create_metatron_service

    service = create_metatron_service(args.store, args.audit, args.lineage)
    if args.tools:
        _emit(_encode({"tools": service.describe_tools()}))
        return 0
    if args.input == "-" and sys.stdin is None:
        print("error: --input -: stdin is closed", file=sys.stderr)
        return 1
    source = nullcontext(sys.stdin.buffer) if args.input == "-" else open(args.input, "rb")
    failures = 0
    with source as stream:
        for number, raw in enumerate(_bounded_lines(stream), start=1):
            try:
                if raw is None:
                    raise ValueError("line is too long")
                if not raw.strip():
                    continue
                request = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
                if not isinstance(request, dict):
                    raise ValueError("request must be a JSON object")
                who = request.get("principal")
                if not isinstance(who, dict) or not isinstance(who.get("id"), str):
                    raise ValueError("principal.id is required")
                roles = who.get("roles", [])
                attrs = who.get("attributes", {})
                if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
                    raise ValueError("principal.roles must be a list of strings")
                if not isinstance(attrs, dict):
                    raise ValueError("principal.attributes must be an object")
                principal = Principal(who["id"], tuple(roles), attrs)
                if "tool" in request:
                    status, body = service.call_tool(principal, request["tool"], request.get("arguments"))
                elif "method" in request and "path" in request:
                    status, body = service.handle(
                        principal, request["method"], request["path"], request.get("body"), request.get("query")
                    )
                else:
                    raise ValueError("request needs tool or method+path")
                output = _encode({"status": status, "body": body})
            except (ValueError, TypeError, RecursionError, UnicodeDecodeError) as exc:
                print(f"error: line {number}: {exc}", file=sys.stderr)
                failures += 1
                continue
            _emit(output)
    return 1 if failures else 0


def _reject_constant(name: str):
    raise ValueError(f"invalid JSON constant {name}")


def main(argv: list[str] | None = None) -> int:
    discard_closed_stderr()
    parser = _parser()
    args = parser.parse_args(argv)
    batch_input = getattr(args, "input", None) if args.command != "ontology" else None
    if batch_input is not None and (args.ip is not None or args.domain is not None):
        parser.error("--input cannot be combined with --ip or --domain")
    _escape_unprintable_output()
    try:
        if args.command == "status":
            return _print_status(args.config, args.json, args.lock, args.dest)
        if args.command == "ontology":
            try:
                return _run_ontology(args)
            except OSError as exc:
                print(f"error: ontology input or output failed: {exc}", file=sys.stderr)
                return 1
        if args.command == "fetch":
            fetch_datasets(args.lock or geo_lock_path(), args.dest or geo_data_dir())
            return 0
        if args.command == "settings":
            if args.geo_routing is not None:
                # The report below rejects a bad INFINITUM_GEO_ENABLED. Check it
                # first, so a command that exits 1 has not changed the toggle.
                env_geo_override()
                set_geo_routing(args.geo_routing == "on", args.config)
            _print_toggle(describe_geo_routing(config_path=args.config), args.json)
            return 0
        if batch_input is not None:
            # Python sets sys.stdin to None when fd 0 is closed (`<&-`).
            if batch_input == "-" and sys.stdin is None:
                print("error: --input -: stdin is closed", file=sys.stderr)
                return 1
            try:
                source = (
                    nullcontext(sys.stdin.buffer)
                    if batch_input == "-"
                    else open(batch_input, "rb")
                )
                with source as stream:
                    return _run_batch(stream, args)
            except OSError as exc:
                print(f"error: batch input or output failed: {exc}", file=sys.stderr)
                return 1
        record = {}
        if args.ip is not None:
            record["ip"] = args.ip
        if args.domain is not None:
            record["domain"] = args.domain
        enabled, dataset = _load_for(args)
        handler = annotate if args.command == "annotate" else policy_decision
        _emit(_encode(handler(record, flag=enabled, dataset=dataset)))
        return 0
    except (SettingsError, GeoDataError, GeoFetchError, HomeDirectoryError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except _OutputClosed:
        _discard_stdout()
        return 1
    except _OutputFailed as exc:
        _discard_stdout()
        warn(f"error: output could not be written: {exc}")
        return 1
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
