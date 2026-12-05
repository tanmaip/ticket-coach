# Copyright (c) 2026 Tanmai Potluri
# SPDX-License-Identifier: Apache-2.0
"""tripcoach command line.

    tripcoach import <folder>             copy raw files into trips/<trip_id>/01_raw/, print the trip id
    tripcoach enrich <trip_id>            stage 2
    tripcoach detect <trip_id>            stage 3 (needs an up-to-date stage 2)
    tripcoach review <trip_id> [--cli]    confirm or dismiss doubtful events (03_events/review.json)
    tripcoach report <trip_id>            stage 4: report.html and report.pdf (needs an up-to-date stage 3)
    tripcoach run <trip_id> [--force]     all stages in order, skipping up-to-date ones; stops before
                                          the report while review questions are open (--skip-review)
    tripcoach status [trip_id]            which stages are done, stale or failed
    tripcoach open <trip_id> [stage]      open a stage's page (enriched, events or report)

Every command ends with a short plain-English summary and exits non-zero on failure.
"""
from __future__ import annotations

import argparse
import sys
import traceback
import webbrowser
from typing import List, Optional

from . import status
from .home import STAGE_DIRS, STAGES, Home


class Fail(Exception):
    """A clear, expected failure: message only, no traceback."""


def _stage(home: Home, trip_id: str, stage: str, fn, **kw) -> str:
    """Run one stage, recording it in status.json."""
    rec = status.begin(home, trip_id, stage)
    try:
        res = fn(home, trip_id, **kw)
    except Exception as exc:  # noqa: BLE001 - recorded, then re-raised as a clear failure
        status.record(home, trip_id, stage, ok=False, finishedAt=status.now_iso(),
                      error=f"{type(exc).__name__}: {exc}", **rec)
        if type(exc).__name__ in ("OfflineCacheMiss", "LookupFailed", "FileNotFoundError", "ValueError", "RuntimeError"):
            raise Fail(f"stage {STAGE_DIRS[stage]} failed: {exc}") from exc
        tb = traceback.format_exc(limit=4)
        raise Fail(f"stage {STAGE_DIRS[stage]} failed: {type(exc).__name__}: {exc}\n{tb}") from exc
    status.record(home, trip_id, stage, ok=True, finishedAt=status.now_iso(), summary=res["summary"], **rec)
    return res["summary"]


def _need_trip(home: Home, trip_id: str) -> None:
    if not home.stage_dir(trip_id, "raw").is_dir():
        known = home.trip_ids()
        raise Fail(f"no trip {trip_id!r} in {home.trips}." +
                   (f" Known trips: {', '.join(known)}" if known else " Import one with: tripcoach import <folder>"))


def cmd_import(home: Home, args) -> str:
    from .importer import import_folder
    try:
        tid, new = import_folder(home, args.folder)
    except (FileNotFoundError, ValueError, FileExistsError) as exc:
        raise Fail(str(exc)) from exc
    print(tid)
    files = status.load(home, tid)["stages"]["raw"]["files"]
    return (f"Imported {len(files)} files as trip {tid}." if new else f"Trip {tid} was already imported (same files).") + \
        f" Next: tripcoach run {tid}"


def cmd_enrich(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    from . import enrich_stage
    return _stage(home, args.trip_id, "enriched", enrich_stage.run, offline=args.offline, refresh_map=args.refresh_map)


def check_enriched(home: Home, trip_id: str) -> None:
    st, why = status.state(home, trip_id, "enriched")
    if st == "not run":
        raise Fail(f"stage 2 (02_enriched) has not run for {trip_id}. Run: tripcoach enrich {trip_id}")
    if st == "failed":
        raise Fail(f"stage 2 (02_enriched) failed last time ({why}). Fix it, then run: tripcoach enrich {trip_id}")
    if st == "stale":
        raise Fail(f"stage 2 (02_enriched) is out of date: {why}. Run: tripcoach enrich {trip_id}")


def cmd_detect(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    check_enriched(home, args.trip_id)
    from .detect import run as detect_run
    return _stage(home, args.trip_id, "events", detect_run.run)


def check_events(home: Home, trip_id: str) -> None:
    st, why = status.state(home, trip_id, "events")
    if st == "not run":
        raise Fail(f"stage 3 (03_events) has not run for {trip_id}. Run: tripcoach detect {trip_id}")
    if st == "failed":
        raise Fail(f"stage 3 (03_events) failed last time ({why}). Fix it, then run: tripcoach detect {trip_id}")
    if st == "stale":
        raise Fail(f"stage 3 (03_events) is out of date: {why}. Run: tripcoach run {trip_id}")


def cmd_report(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    check_events(home, args.trip_id)
    from .report import build
    return _stage(home, args.trip_id, "report", build.run, offline=getattr(args, "offline", False),
                  coaching_on=not getattr(args, "no_coaching", False))


def cmd_review(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    check_events(home, args.trip_id)
    from . import review
    data = review.load(home, args.trip_id)
    if not data.get("questions"):
        return "Review: nothing to review on this trip."
    zones_before = set((review.load_yaml(home.config / "confirmed_zones.yaml").get("school_zones") or {}))
    if args.cli:
        data = review.ask_cli(home, args.trip_id, everything=args.all)
    else:
        data = review.ask_web(home, args.trip_id, open_browser=not args.no_browser)
    zones_after = set((review.load_yaml(home.config / "confirmed_zones.yaml").get("school_zones") or {}))
    msg = review.summary(data)
    new = zones_after - zones_before
    if new:
        msg += (f" Saved {len(new)} confirmed school zone{'s' if len(new) != 1 else ''} to config/confirmed_zones.yaml;"
                f" run: tripcoach run {args.trip_id} to apply it.")
    else:
        msg += f" Next: tripcoach run {args.trip_id}"
    return msg


def open_review_count(home: Home, trip_id: str) -> int:
    from . import review
    return len(review.open_questions(review.load(home, trip_id)))


def cmd_run(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    lines = []
    st, _ = status.state(home, args.trip_id, "enriched")
    if args.force or st != "done":
        lines.append(cmd_enrich(home, args))
    else:
        lines.append("Stage 2 up to date (skipped).")
    st, _ = status.state(home, args.trip_id, "events")
    if args.force or st != "done":
        lines.append(cmd_detect(home, args))
    else:
        lines.append("Stage 3 up to date (skipped).")
    st, _ = status.state(home, args.trip_id, "report")
    n_open = open_review_count(home, args.trip_id)
    if n_open and not getattr(args, "skip_review", False):
        lines.append(f"Stopped before the report: {n_open} review question{'s' if n_open != 1 else ''} to answer. "
                     f"Run: tripcoach review {args.trip_id}  (or: tripcoach run {args.trip_id} --skip-review "
                     f"to build the report with those events shown as unconfirmed)")
    elif args.force or st != "done":
        lines.append(cmd_report(home, args))
    else:
        lines.append("Stage 4 up to date (skipped).")
    return "\n".join(lines)


def cmd_status(home: Home, args) -> str:
    ids = [args.trip_id] if args.trip_id else home.trip_ids()
    if args.trip_id:
        _need_trip(home, args.trip_id)
    if not ids:
        return f"No trips yet in {home.trips}. Import one with: tripcoach import <folder>"
    width = max(len(i) for i in ids)
    print(f"{'trip':<{width}}  " + "  ".join(f"{STAGE_DIRS[s]:<12}" for s in STAGES[:3]) + f"  {'review':<12}  "
          + f"{STAGE_DIRS['report']:<12}")
    problems = []
    for tid in ids:
        cells = []
        for s in STAGES:
            st, why = status.state(home, tid, s)
            cells.append(f"{st:<12}")
            if s == "events":
                from . import review
                rq = review.load(home, tid).get("questions") if st != "not run" else None
                n = len([q for q in rq or [] if not q.get("answer")])
                cells.append(f"{'-' if rq is None else ('none' if not rq else (f'{n} open' if n else 'answered')):<12}")
            if why and st in ("stale", "failed"):
                problems.append(f"  {tid} {STAGE_DIRS[s]}: {st}: {why.splitlines()[0]}")
        print(f"{tid:<{width}}  " + "  ".join(cells))
    if problems:
        print("\n".join(problems))
    done = sum(status.state(home, t, "events")[0] == "done" for t in ids)
    return f"{len(ids)} trip{'s' if len(ids) != 1 else ''}; {done} with up-to-date events."


def cmd_open(home: Home, args) -> str:
    _need_trip(home, args.trip_id)
    stage = {"2": "enriched", "3": "events", "4": "report", "02_enriched": "enriched", "03_events": "events",
             "04_report": "report", "pdf": "pdf"}.get(args.stage, args.stage)
    if stage not in ("enriched", "events", "report", "pdf"):
        raise Fail("stage must be 'enriched', 'events', 'report' or 'pdf'")
    if stage == "report":
        page = home.stage_dir(args.trip_id, "report") / "report.html"
    elif stage == "pdf":
        page = home.stage_dir(args.trip_id, "report") / "report.pdf"
    else:
        page = home.stage_dir(args.trip_id, stage) / "summary.html"
    if not page.exists():
        raise Fail(f"{page} does not exist yet. Run: tripcoach run {args.trip_id}")
    webbrowser.open(page.resolve().as_uri())
    return f"Opened {page}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="tripcoach", description="Driving-trip pipeline: raw → enriched → events → report.")
    p.add_argument("--home", help="tripcoach home folder (default: TRIPCOACH_HOME or the install folder)")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("import", help="copy a folder of raw files into a new trip")
    s.add_argument("folder")
    s.set_defaults(fn=cmd_import)
    for name, fn, hlp in (("enrich", cmd_enrich, "stage 2"), ("detect", cmd_detect, "stage 3"),
                          ("report", cmd_report, "stage 4: the trip report"), ("run", cmd_run, "all stages")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("trip_id")
        if name in ("enrich", "run", "report"):
            s.add_argument("--offline", action="store_true", help="use only the cache; fail if something is missing")
        if name in ("report", "run"):
            s.add_argument("--no-coaching", action="store_true", help="skip the Claude coaching call; use template text")
        if name in ("enrich", "run"):
            s.add_argument("--refresh-map", action="store_true", help="fetch OpenStreetMap data again for this trip")
        if name == "run":
            s.add_argument("--force", action="store_true", help="rerun stages even if up to date")
            s.add_argument("--skip-review", action="store_true",
                           help="build the report even with unanswered review questions (shown as unconfirmed)")
        s.set_defaults(fn=fn)
    s = sub.add_parser("review", help="confirm or dismiss doubtful events (opens a local page)")
    s.add_argument("trip_id")
    s.add_argument("--cli", action="store_true", help="ask in the terminal instead of a web page")
    s.add_argument("--all", action="store_true", help="with --cli: ask answered questions again too")
    s.add_argument("--no-browser", action="store_true", help="print the page address without opening a browser")
    s.set_defaults(fn=cmd_review)
    s = sub.add_parser("status", help="which stages are done, stale or failed")
    s.add_argument("trip_id", nargs="?")
    s.set_defaults(fn=cmd_status)
    s = sub.add_parser("open", help="open a stage's page in the browser (enriched, events, report or pdf)")
    s.add_argument("trip_id")
    s.add_argument("stage", nargs="?", default="events")
    s.set_defaults(fn=cmd_open)
    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    home = Home(__import__("pathlib").Path(args.home).expanduser().resolve()) if args.home else Home.default()
    import os
    os.environ.setdefault("TRIPCOACH_HOME", str(home.root))
    try:
        print(args.fn(home, args))
        return 0
    except Fail as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
