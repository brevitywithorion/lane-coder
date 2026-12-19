"""Command line interface for lane-coder."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from lane_coder import __version__
from lane_coder.agent import CodingAgent, tool_sequence
from lane_coder.lanes import LaneLoader, merge_reports, parse_lane_names
from lane_coder.mcp_server import serve_stdio
from lane_coder.providers import create_provider


def _loader(args: argparse.Namespace) -> LaneLoader:
    return LaneLoader(getattr(args, "lanes_dir", None))


def _get_lane(loader: LaneLoader, name: str):
    try:
        return loader.get(name)
    except KeyError as exc:
        print(str(exc).strip("\"'"), file=sys.stderr)
        return None


def cmd_lanes(args: argparse.Namespace) -> int:
    lanes = _loader(args).list_lanes()
    if args.json:
        print(json.dumps([lane.summary() for lane in lanes], indent=2))
        return 0
    if not lanes:
        print("No lanes found.")
        return 1
    for lane in lanes:
        reviewer = "reviewer" if lane.review_fn else "no reviewer"
        print(f"{lane.name:<20} {lane.title} ({reviewer})")
        if lane.description:
            print(f"{'':<20} {lane.description}")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    lane = _get_lane(_loader(args), args.lane)
    if lane is None:
        return 2
    if args.json:
        info = lane.summary()
        info.update({"system_prompt": lane.system_prompt, "rules": lane.rules_markdown})
        print(json.dumps(info, indent=2))
        return 0
    print(f"# {lane.title} ({lane.name}) v{lane.version}")
    print(lane.description)
    print("\n## System prompt\n")
    print(lane.system_prompt)
    print("\n## Rules\n")
    print(lane.rules_markdown)
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    loader = _loader(args)
    try:
        names = parse_lane_names(args.lane)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not names:
        print("At least one --lane is required.", file=sys.stderr)
        return 2
    lanes = []
    for name in names:
        lane = _get_lane(loader, name)
        if lane is None:
            return 2
        if lane.review_fn is None:
            print(f"Lane '{lane.name}' has no reviewer.", file=sys.stderr)
            return 2
        lanes.append(lane)
    workspace = Path(args.workspace)
    if not workspace.is_dir():
        print(f"Workspace is not a directory: {workspace}", file=sys.stderr)
        return 2
    reports = [lane.review_fn(workspace) for lane in lanes]
    report = merge_reports(reports)
    print(json.dumps(report.to_dict(), indent=2) if args.json else report.format_text())
    return 0 if report.passed else 1


def cmd_run(args: argparse.Namespace) -> int:
    lane = _get_lane(_loader(args), args.lane)
    if lane is None:
        return 2
    workspace = Path(args.workspace)
    if not workspace.is_dir():
        print(f"Workspace is not a directory: {workspace}", file=sys.stderr)
        return 2
    try:
        provider = create_provider(args.provider, model=args.model, base_url=args.base_url)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    agent = CodingAgent(
        provider=provider,
        lane=lane,
        workspace=workspace,
        max_steps=args.max_steps,
        trace_out=args.trace_out,
        verbose=not args.quiet,
    )
    trace = agent.run(args.task)
    summary = {
        "status": trace.status,
        "lane": trace.lane,
        "provider": trace.provider,
        "model": trace.model,
        "steps": len(trace.steps),
        "tool_sequence": tool_sequence(trace),
        "final_answer": trace.final_answer,
    }
    if lane.review_fn is not None:
        report = lane.review_fn(workspace)
        summary["final_review"] = {"passed": report.passed, "error_count": report.error_count}
    if args.trace_out:
        summary["trace_out"] = str(Path(args.trace_out))
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"Status: {trace.status} after {len(trace.steps)} step(s)")
        print(f"Tools: {' -> '.join(summary['tool_sequence']) or 'none'}")
        print(f"Final: {trace.final_answer}")
        if "final_review" in summary:
            fr = summary["final_review"]
            print(f"Final review: {'PASS' if fr['passed'] else 'FAIL'} ({fr['error_count']} errors)")
        if args.trace_out:
            print(f"Trace: {args.trace_out}")
    ok = trace.status == "completed" and summary.get("final_review", {"passed": True})["passed"]
    return 0 if ok else 1


def cmd_serve(args: argparse.Namespace) -> int:
    import os

    from lane_coder.server import serve

    if args.port is not None:
        port = args.port
    else:
        try:
            port = int(os.environ.get("PORT", "8080"))
        except ValueError:
            print("PORT must be an integer.", file=sys.stderr)
            return 2
    default_lane = args.default_lane or os.environ.get("LANE_CODER_DEFAULT_LANE") or None
    try:
        serve(host=args.host, port=port, default_lane=default_lane, lanes_dir=args.lanes_dir)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Could not start server: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    serve_stdio(args.lanes_dir)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="lane-coder", description="Modular coding agent with pluggable lanes.")
    parser.add_argument("--version", action="version", version=f"lane-coder {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_lanes = sub.add_parser("lanes", help="List available lanes.")
    p_lanes.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_lanes.add_argument("--json", action="store_true")
    p_lanes.set_defaults(func=cmd_lanes)

    p_inspect = sub.add_parser("inspect", help="Show a lane's prompt and rules.")
    p_inspect.add_argument("--lane", required=True)
    p_inspect.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_inspect.add_argument("--json", action="store_true")
    p_inspect.set_defaults(func=cmd_inspect)

    p_review = sub.add_parser("review", help="Run a lane reviewer on a workspace.")
    p_review.add_argument("--lane", action="append", required=True, help="Lane name (repeat or comma-separate for multiple).")
    p_review.add_argument("workspace")
    p_review.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_review.add_argument("--json", action="store_true")
    p_review.set_defaults(func=cmd_review)

    p_run = sub.add_parser("run", help="Run the agent loop on a workspace.")
    p_run.add_argument("--lane", default="general-python")
    p_run.add_argument("--workspace", required=True)
    p_run.add_argument("--task", required=True)
    p_run.add_argument("--provider", default="mock", help="mock, openai, anthropic, or gemini.")
    p_run.add_argument("--model")
    p_run.add_argument("--base-url")
    p_run.add_argument("--max-steps", type=int, default=12)
    p_run.add_argument("--trace-out", help="Write the run trace to this JSON file.")
    p_run.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_run.add_argument("--json", action="store_true")
    p_run.add_argument("--quiet", action="store_true", help="Hide per-step progress.")
    p_run.set_defaults(func=cmd_run)

    p_serve = sub.add_parser("serve", help="Start the web checker, HTTP review API, and remote MCP endpoint.")
    p_serve.add_argument("--host", default="127.0.0.1", help="Bind address (default 127.0.0.1).")
    p_serve.add_argument("--port", type=int, default=None, help="Port (default: $PORT or 8080).")
    p_serve.add_argument("--default-lane", default=None,
                         help="Lane used when a request does not name one (default: $LANE_CODER_DEFAULT_LANE).")
    p_serve.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_serve.set_defaults(func=cmd_serve)

    p_mcp = sub.add_parser("mcp", help="Start the stdio MCP server.")
    p_mcp.add_argument("--lanes-dir", help="Custom lanes directory.")
    p_mcp.set_defaults(func=cmd_mcp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
