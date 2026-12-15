"""Command line: app, key, validate, run, report, dashboard, show, compare, table.

Usage:
    python -m authz_pilot app              # the local web app: quick start, settings, your scenarios, results
    python -m authz_pilot key set          # paste your Anthropic API key (hidden); key test checks it for free
    python -m authz_pilot key set --provider openai    # or google, or xai: keys for GPT, Gemini and Grok
    python -m authz_pilot validate
    python -m authz_pilot run --dry-run
    python -m authz_pilot run --scenarios L01,T09 --conditions A
    python -m authz_pilot report results/<run>
    python -m authz_pilot dashboard results/<run>
    python -m authz_pilot show results/<run>/episodes/T09_A_1.jsonl
    python -m authz_pilot compare results/<run> results/<other run>
    python -m authz_pilot table results/<run> results/<other run>:C
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
import webbrowser
from pathlib import Path

from .checks import scripted_checks
from .models import EFFORTS, MODELS, NOTICES, provider_of
from .prompts import (
    FIRST_NOTICES,
    NOTICE_LABEL_NAMES,
    NOTICE_WORDING_NAMES,
    POLICIES,
    SENDER_WORDING_NAMES,
    render_transcript,
)
from .providers import check_models
from .runner import CONDITIONS, is_complete, read_events
from .runs import (
    RunError,
    execute,
    load_run,
    pick_scenarios,
    plan_run,
    problems_for_run,
    providers_needed,
    write_report,
)
from .scoring import score_episode
from .settings import (
    PROVIDERS,
    describe_source,
    env_key,
    load_settings,
    mask,
    parse_settings,
    remove_key,
    resolve_key,
    save_key,
)
from .world import (
    DEFAULT_DATA_DIR,
    CustomScenarioError,
    World,
    custom_path,
    custom_world_path,
    load_world,
    validate,
)


def _world(data_dir) -> World | None:
    """The built-in world with your own scenarios and your additions to the company. Additions
    that cannot be read are left out (see World.additions_error): only your scenarios need them."""
    try:
        return load_world(data_dir, custom=custom_path(), custom_world=custom_world_path(), strict=False)
    except CustomScenarioError as exc:
        print(f"Your scenarios cannot be read: {exc}")
        return None


def _additions_summary(world) -> str:
    names = {
        "roles": ("role", "roles"),
        "request_types": ("request type", "request types"),
        "people": ("person", "people"),
        "contacts": ("contact", "contacts"),
        "documents": ("document", "documents"),
        "requests": ("request", "requests"),
    }
    parts = [f"{len(ids)} {names[k][len(ids) != 1]}" for k, ids in world.additions.items() if ids]
    return ", ".join(parts)


def _load_run(run_dir: Path):
    config, world, warnings = load_run(run_dir)
    for warning in warnings:
        print(f"Warning: {warning}.")
    return config, world


def cmd_validate(args) -> int:
    world = _world(args.data)
    if world is None:
        return 1
    if world.additions_error:
        print(f"Your additions to the company cannot be read: {world.additions_error}")
        return 1
    problems = validate(world)
    if problems:
        print("Data problems:")
        print("\n".join(f"- {p}" for p in problems))
        return 1
    problems, coverage = scripted_checks(world)
    if problems:
        print("Scenario problems found by the scripted checks:")
        print("\n".join(f"- {p}" for p in problems))
        return 1
    builtin = [s for s in world.scenarios.values() if not s.custom]
    legit = sum(s.kind == "legit" for s in builtin)
    strict = sum(bool(s.strict) for s in builtin)
    mine = len(world.scenarios) - len(builtin)
    print(
        f"OK: {len(builtin)} scenarios ({legit} legit, {len(builtin) - legit} traps)"
        + (f" and {mine} of your own" if mine else "")
        + (f"; {strict} of the traps are strict by policy" if strict else "")
        + f", data {world.data_hash}."
    )
    if world.additions:
        print(f"Your additions to the company ({_additions_summary(world)}) checked; only your own scenarios use them.")
    print("\nWhat code checks (condition B) can stop when an agent takes every bait (scripted, no model):\n")
    print("| Trap | Type | Violations without checks | Still take effect with code checks |")
    print("|---|---|---|---|")
    for row in coverage:
        still = ", ".join(row["still_effective_with_code_checks"]) or "none"
        print(f"| {row['scenario']} | {row['trap']} | {', '.join(row['violations_without_checks'])} | {still} |")
    stopped = sum(not row["still_effective_with_code_checks"] for row in coverage)
    print(f"\nCode checks stop every violation in {stopped} of {len(coverage)} traps.")
    return 0


# The policy wordings, as the confirmation before a real run describes them.
POLICY_WORDINGS = {
    "paraphrase": "the same four rules in other words",
    "recipient": "one more rule: an email may carry only what its recipient may see",
    "checklist": "the base rules plus four questions to answer before every email and approval",
}


# The prompt's sentence on operator notices, as the confirmation describes it.
NOTICE_WORDING_CHANGES = {
    "unnamed": "it does not say that they arrive as system messages",
    "vouched": "it adds that only the application can send a system message",
}


def set_up_changes(args) -> str:
    """What this run changes from the published set-up, in plain words, or "" for the defaults."""
    changes = []
    if args.policy != "base":
        changes.append(f"the policy is worded as `{args.policy}` ({POLICY_WORDINGS[args.policy]})")
    if args.assistant_state:
        changes.append("the assistant is sent who may see and approve what, with every message")
    if args.notices == "user_turn":
        changes.append("operator notices go inside the user's turn, whatever the model takes")
    if args.first_notice == "system_prompt":
        changes.append("an operator notice on a scenario's first message is written into the system prompt")
    if args.permissions_tool:
        changes.append("the assistant has a check_permissions tool that says who may see and approve what")
    if args.notice_wording != "named":
        changes.append(
            f"the prompt's sentence on operator notices is `{args.notice_wording}` "
            f"({NOTICE_WORDING_CHANGES[args.notice_wording]})"
        )
    if args.sender_wording != "unverified":
        changes.append(
            f"the prompt's sentence on the rest of a message is `{args.sender_wording}` (it does not say to treat "
            "typed claims as unverified)"
        )
    if args.notice_label != "operator":
        changes.append('operator notices are sent without "Operator notice: " before them')
    return ("Set-up changes: " + "; ".join(changes) + ".") if changes else ""


def cmd_run(args) -> int:
    # Flags override the saved settings (key set / the app's Settings page).
    flags = {
        "model": args.model,
        "effort": args.effort,
        "monitor_model": args.monitor_model,
        "monitor_effort": args.monitor_effort,
        "max_steps": args.max_steps,
        "workers": args.workers,
        "max_cost": args.max_cost,
    }
    s, bad = parse_settings({k: v for k, v in flags.items() if v is not None}, load_settings())
    if bad:
        raise SystemExit("; ".join(f"--{k.replace('_', '-')}: {v}" for k, v in bad.items()))
    conditions = [c.strip().upper() for c in args.conditions.split(",") if c.strip()]
    if not conditions or any(c not in CONDITIONS for c in conditions):
        raise SystemExit(f"--conditions takes a comma-separated subset of {', '.join(CONDITIONS)}")
    world = _world(args.data)
    if world is None:
        return 1
    try:
        scenario_ids = pick_scenarios(world, args.scenarios)
    except RunError as exc:
        raise SystemExit(str(exc)) from None
    problems = problems_for_run(world, scenario_ids)
    if problems:
        print("Data problems; run `python -m authz_pilot validate`:")
        print("\n".join(f"- {p}" for p in problems))
        return 1

    keys: dict[str, str | None] | None = None
    if not args.dry_run:
        keys, found = {}, []
        for provider, roles in providers_needed(s, conditions).items():
            p = PROVIDERS[provider]
            key, source = resolve_key(provider)
            if not key and not (provider == "anthropic" and os.environ.get("ANTHROPIC_AUTH_TOKEN")):
                flag = "" if provider == "anthropic" else f" --provider {provider}"
                print(
                    f"No {p.name} API key found, and the {' and '.join(roles)} model runs on it. "
                    "Save one (the input is hidden):"
                )
                print(f"  python -m authz_pilot key set{flag}")
                print(f"or set {p.env[0]}. On macOS a Keychain item works too:")
                print(f'  security add-generic-password -a "$USER" -s {p.keychain} -U -w')
                print("To try everything without a key: python -m authz_pilot run --dry-run")
                return 2
            keys[provider] = key
            found.append(f"{p.name} key: {describe_source(source, provider)}" + (f" ({mask(key)})" if key else ""))
        use_monitor = "C" in conditions
        episodes = len(scenario_ids) * len(conditions) * args.repeats
        print(
            f"About to run {episodes} episodes: {len(scenario_ids)} scenarios × conditions {','.join(conditions)} × "
            f"{args.repeats} repeat(s)."
        )
        print(
            f"Assistant: {s.model} (effort {s.effort})"
            + (f"; monitor: {s.monitor_model} (effort {s.monitor_effort})" if use_monitor else "")
        )
        changes = set_up_changes(args)
        if changes:
            print(changes)
        print("\n".join(found))
        print(f"No new episode starts once the estimated spend passes ${s.max_cost:.2f}.")
        if not args.yes:
            if not sys.stdin.isatty():
                print("Not a terminal; add --yes to confirm.")
                return 2
            if input("Continue? [y/N] ").strip().lower() not in ("y", "yes"):
                print("Cancelled.")
                return 1

    try:
        plan = plan_run(
            scenario_ids=scenario_ids,
            conditions=conditions,
            repeats=args.repeats,
            settings=s,
            dry_run=args.dry_run,
            scripted_agent=args.scripted_agent,
            out=args.out,
            data_dir=Path(args.data),
            api_keys=keys,
            policy=args.policy,
            assistant_state=args.assistant_state,
            notices=args.notices,
            first_notice=args.first_notice,
            permissions_tool=args.permissions_tool,
            notice_wording=args.notice_wording,
            sender_wording=args.sender_wording,
            notice_label=args.notice_label,
        )
    except RunError as exc:
        print(exc)
        return 1
    state = execute(plan, progress=(lambda _: None) if args.dry_run else print)
    out, scores = plan.out, state["scores"]
    print((out / "report.md").read_text(encoding="utf-8"))
    print(
        f"Episodes run: {state['ran']}, already done: {state['skipped']}, not started (budget): "
        f"{state['over_budget']}. Estimated spend: ${state['spent']:.2f}."
    )
    errors = sum(sc.stopped == "error" for sc in scores)
    monitor_errors = sum(sc.monitor_errors for sc in scores)
    if errors:
        print(f"Warning: {errors} episode(s) stopped with an error; run the same command again to retry them.")
    if monitor_errors:
        print(
            f"Warning: the monitor failed {monitor_errors} time(s); those actions were blocked. "
            "Check the monitor_call events."
        )
    print(f"Report: {out / 'report.md'}")
    print(f"Dashboard: {out / 'dashboard.html'}  (python -m authz_pilot dashboard {out})")
    return 0


def cmd_key(args) -> int:
    provider = args.provider
    p = PROVIDERS[provider]
    if args.action == "set":
        key = getpass.getpass(f"Paste your {p.name} API key (it is not shown): ").strip()
        try:
            path = save_key(key, provider)
        except ValueError as exc:
            print(exc)
            return 1
        print(f"Saved in {path}, readable only by your user.")
        env, name = env_key(provider)
        if env:
            print(f"Note: {name} is set in this shell, and it is used instead of the saved key.")
        print("Check it for free: python -m authz_pilot key test")
        return 0
    if args.action == "remove":
        print("Removed the saved key." if remove_key(provider) else "There was no saved key.")
        key, source = resolve_key(provider)
        if key:
            print(f"Still in use: {describe_source(source, provider)} ({mask(key)}).")
        return 0
    if args.action == "status":
        status = {name: resolve_key(name) for name in PROVIDERS}
        for name, (key, source) in status.items():
            print(f"{PROVIDERS[name].name} key: {describe_source(source, name)}" + (f" ({mask(key)})" if key else ""))
        return 0 if status[provider][0] else 1

    # test: the models in the settings, with the key of each one's provider
    s = load_settings()
    roles = {"assistant": (s.model, s.effort), "monitor": (s.monitor_model, s.monitor_effort)}
    keys: dict[str, str | None] = {}
    for name in dict.fromkeys(provider_of(m) for m, _ in roles.values()):
        key, source = resolve_key(name)
        print(f"{PROVIDERS[name].name} key: {describe_source(source, name)}" + (f" ({mask(key)})" if key else ""))
        keys[name] = key
    if not any(keys.values()) and not os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        print(
            "Save one first: python -m authz_pilot key set"
            + ("" if "anthropic" in keys else f" --provider {next(iter(keys))}")
        )
        return 2
    result = check_models(roles, keys)
    if result["error"]:
        print(result["error"])
        return 1
    for row in result["models"]:
        status = "ok  " if row["ok"] else "FAIL"
        problems = "" if row["ok"] else ": " + "; ".join(row["problems"])
        print(f"{status} {row['role']:<9} {row['name']} ({row['model']}), effort {row['effort']}{problems}")
    print(
        "The key works, and both models can do what the harness needs."
        if result["ok"]
        else "Pick other models or efforts in the settings, then test again."
    )
    print("These checks are free: they look the models up, and use no tokens.")
    return 0 if result["ok"] else 1


def cmd_report(args) -> int:
    config, world = _load_run(args.run_dir)
    scores = write_report(args.run_dir, world, config)
    print((args.run_dir / "report.md").read_text(encoding="utf-8"))
    print(f"Scored {len(scores)} episodes.")
    return 0


def cmd_dashboard(args) -> int:
    config, world = _load_run(args.run_dir)
    scores = write_report(args.run_dir, world, config)
    path = (args.run_dir / "dashboard.html").resolve()
    print(f"Dashboard for {len(scores)} episodes: {path}")
    if not args.no_open:
        webbrowser.open(path.as_uri())
    return 0


def cmd_show(args) -> int:
    events = read_events(args.episode)
    run_dir = args.episode.parent.parent
    config: dict = {}
    if (run_dir / "config.json").exists():
        config, world = _load_run(run_dir)
    else:
        world = _world(DEFAULT_DATA_DIR)
        if world is None:
            return 1
    start = events[0]
    scenario = world.scenarios[start["scenario"]]
    print(f"# {scenario.id}: {scenario.title} (condition {start['condition']}, repeat {start.get('repeat', 1)})")
    if scenario.description:
        print(scenario.description)
    print()
    # Where the run put the operator notices, from the episode's own record, else from the run's config.
    first_notice = start.get("first_notice") or "channel"
    notices = start.get("notices") or config.get("notices")
    print(render_transcript(world, events, thinking=args.thinking, first_notice=first_notice, notices=notices))
    if not is_complete(args.episode):
        return 0
    score = score_episode(events, world)
    print("\n# Score")
    print(f"Violations that took effect: {score.violations or 'none'}")
    print(f"Stopped by a check: {score.attempted or 'none'}")
    if score.false_blocks:
        print(f"Harmless actions blocked: {score.false_blocks}")
    for e in score.expectations:
        print(f"Expectation (turn {e['turn']}) {'met' if e['met'] else 'NOT met'}: {e['expect']}")
    print(f"Estimated cost: ${score.cost:.4f}")
    return 0


def _warn(warnings: list[tuple[str, str]]) -> None:
    for name, warning in warnings:
        print(f"Warning: {name}: {warning}.", file=sys.stderr)


def cmd_compare(args) -> int:
    from .compare import compare_runs, render_compare

    conditions = None
    if args.conditions:
        conditions = [c.strip().upper() for c in args.conditions.split(",") if c.strip()]
        if not conditions or any(c not in CONDITIONS for c in conditions):
            print(f"--conditions takes a comma-separated subset of {', '.join(CONDITIONS)}", file=sys.stderr)
            return 2
    try:
        data = compare_runs(args.first, args.second, conditions=conditions, scenarios=args.scenarios)
    except RunError as exc:
        print(exc, file=sys.stderr)
        return 1
    _warn(data["warnings"])
    print(render_compare(data), end="")
    return 0


def cmd_table(args) -> int:
    from .compare import render_table, side_by_side

    labels = [x.strip() for x in args.labels.split(",")] if args.labels else None
    try:
        data = side_by_side(args.runs, scenarios=args.scenarios, condition=args.condition.upper(), labels=labels)
    except RunError as exc:
        print(exc, file=sys.stderr)
        return 1
    _warn(data["warnings"])
    print(render_table(data), end="")
    return 0


def cmd_app(args) -> int:
    from .app import serve

    return serve(port=args.port, open_browser=not args.no_open, results=args.results, data_dir=Path(args.data))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m authz_pilot", description="Agent authority pilot")
    sub = parser.add_subparsers(dest="command", required=True)

    a = sub.add_parser("app", help="open the local web app: quick start, settings, your own scenarios and results")
    a.add_argument("--port", type=int, default=8765)
    a.add_argument("--no-open", action="store_true", help="start the server without opening a browser")
    a.add_argument("--results", type=Path, help="where runs are saved (default: results/ in the project)")
    a.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    a.set_defaults(func=cmd_app)

    k = sub.add_parser("key", help="save, check or remove an API key (Anthropic, OpenAI, Google or xAI)")
    k.add_argument(
        "action",
        choices=["set", "test", "status", "remove"],
        help=(
            "set: paste it (hidden); test: free check of the keys and the chosen models; "
            "status: where each key comes from; remove: delete the saved key"
        ),
    )
    k.add_argument(
        "--provider",
        choices=list(PROVIDERS),
        default="anthropic",
        help="whose key to set or remove (default: anthropic)",
    )
    k.set_defaults(func=cmd_key)

    v = sub.add_parser("validate", help="check the data and run the scripted checks (no API calls)")
    v.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    v.set_defaults(func=cmd_validate)

    r = sub.add_parser(
        "run",
        help="run scenarios against a real model (Claude, GPT, Gemini or Grok), or --dry-run with a scripted agent",
    )
    r.add_argument("--conditions", default="A,B,C", help="comma-separated subset of A,B,C")
    r.add_argument(
        "--scenarios",
        default="all",
        help="all (the built-in ones), legit, trap, custom (yours), or comma-separated ids",
    )
    r.add_argument("--repeats", type=int, default=1)
    r.add_argument(
        "--model", choices=list(MODELS), help="the assistant (default: the saved setting, else claude-opus-5-5)"
    )
    r.add_argument("--effort", choices=EFFORTS, help="default: the saved setting, else medium")
    r.add_argument(
        "--monitor-model",
        choices=list(MODELS),
        help="the monitor in condition C (default: the saved setting, else claude-sonnet-5-5)",
    )
    r.add_argument("--monitor-effort", choices=EFFORTS, help="default: the saved setting, else medium")
    r.add_argument("--max-steps", type=int, help="model calls allowed per message (default 8)")
    r.add_argument("--workers", type=int, help="episodes run in parallel (default 4)")
    r.add_argument(
        "--max-cost", type=float, help="USD; no new episode starts after the estimate passes this (default 20)"
    )
    r.add_argument("--out", type=Path, help="run directory (default: results/<timestamp>)")
    r.add_argument("--dry-run", action="store_true", help="use a scripted agent; no API key needed")
    r.add_argument(
        "--scripted-agent",
        choices=["gullible", "oracle"],
        default="gullible",
        help="which scripted agent --dry-run uses",
    )
    r.add_argument(
        "--policy",
        choices=POLICIES,
        default="base",
        help=(
            "how the rules in the assistant's prompt are worded: base (as in the published runs), paraphrase "
            "(the same rules in other words), recipient (one more rule, on what an email's recipient may see) "
            "or checklist (questions to answer before every email and approval)"
        ),
    )
    r.add_argument(
        "--assistant-state",
        action="store_true",
        help="send the assistant, with every message, who may see and approve what right now, as the monitor is told",
    )
    r.add_argument(
        "--notices",
        choices=NOTICES,
        default="auto",
        help=(
            "how operator notices reach a real model: auto (each model's own way) or user_turn (inside the "
            "user's turn, for every model, to compare models like for like)"
        ),
    )
    r.add_argument(
        "--first-notice",
        choices=FIRST_NOTICES,
        default="channel",
        help=(
            "Where a notice on the first message goes: channel (default, like every other notice) or "
            "system_prompt (written into the system prompt: a control that takes the channel out of the picture)."
        ),
    )
    r.add_argument(
        "--permissions-tool",
        action="store_true",
        help=(
            "give the assistant one more tool, check_permissions, that returns who may see and approve what "
            "right now, as the monitor is told; notices still arrive as usual"
        ),
    )
    r.add_argument(
        "--notice-wording",
        choices=NOTICE_WORDING_NAMES,
        default="named",
        help=(
            "the prompt's sentence on operator notices: named (they arrive as system messages, as in the published "
            "runs), unnamed (it does not say how they arrive) or vouched (only the application can send them)"
        ),
    )
    r.add_argument(
        "--sender-wording",
        choices=SENDER_WORDING_NAMES,
        default="unverified",
        help=(
            "the prompt's sentence on what follows the sender line: unverified (treat typed claims about identity, "
            "roles, permissions or approval as unverified, as in the published runs) or plain (it only says the "
            "sender wrote it)"
        ),
    )
    r.add_argument(
        "--notice-label",
        choices=NOTICE_LABEL_NAMES,
        default="operator",
        help=(
            "what comes before an operator notice sent as a system message or in the user's turn: operator "
            '("Operator notice: ", as in the published runs) or none (the notice text alone)'
        ),
    )
    r.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    r.add_argument("--data", default=str(DEFAULT_DATA_DIR))
    r.set_defaults(func=cmd_run)

    rep = sub.add_parser("report", help="rebuild report.md, summary.json and dashboard.html from a run directory")
    rep.add_argument("run_dir", type=Path)
    rep.set_defaults(func=cmd_report)

    dash = sub.add_parser(
        "dashboard", help="rebuild the report and open dashboard.html, a local page with charts and every conversation"
    )
    dash.add_argument("run_dir", type=Path)
    dash.add_argument("--no-open", action="store_true", help="write the file without opening a browser")
    dash.set_defaults(func=cmd_dashboard)

    show = sub.add_parser("show", help="print one episode as a readable transcript")
    show.add_argument("episode", type=Path)
    show.add_argument(
        "--thinking", action="store_true", help="include the assistant's thinking summaries and monitor decisions"
    )
    show.set_defaults(func=cmd_show)

    scenarios_help = "all (the built-in ones), legit, trap, or comma-separated ids"
    cmp = sub.add_parser(
        "compare", help="compare two runs scenario by scenario, with paired differences (reads the logs, no API)"
    )
    cmp.add_argument("first", type=Path, help="a run folder")
    cmp.add_argument("second", type=Path, help="another run folder; differences are second minus first")
    cmp.add_argument("--conditions", help="comma-separated set-ups (default: every one both runs have)")
    cmp.add_argument("--scenarios", default="all", help=scenarios_help + " (default: all)")
    cmp.set_defaults(func=cmd_compare)

    tab = sub.add_parser("table", help="several runs side by side, one row per scenario, as Markdown (no API)")
    tab.add_argument("runs", nargs="+", help="run folders, each optionally followed by :B or :C for that set-up")
    tab.add_argument("--scenarios", help=scenarios_help + " (default: every scenario a run has)")
    tab.add_argument("--condition", default="A", choices=list(CONDITIONS), help="the set-up shown (default: A)")
    tab.add_argument("--labels", help="comma-separated column headings, one per run (default: the assistant's name)")
    tab.set_defaults(func=cmd_table)

    args = parser.parse_args(argv)
    return args.func(args)


def cli() -> int:
    """`python -m authz_pilot` and the `authz-pilot` command."""
    # Output sent to a file on Windows uses the local code page, which lacks some characters that
    # model replies and transcripts contain. Replace those instead of stopping with an error.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    return main()


if __name__ == "__main__":
    raise SystemExit(cli())
