from __future__ import annotations
import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from omni.config import settings


def _status() -> int:
    print(f"Workspace: {settings.workspace_root}")
    print(f"Mode: {settings.mode}")
    print("Planner: DemoPlanner")
    return 0


def _inspect_desktop() -> int:
    from omni.adapters.desktop import DesktopAdapter
    info = DesktopAdapter().inspect_desktop()
    print(json.dumps(info, indent=2))
    return 0


def _submit_task(goal: str, workspace: str | None = None) -> int:
    from omni.orchestrator.engine import Orchestrator
    orchestrator = Orchestrator(workspace_root=workspace or str(settings.workspace_root))
    task = orchestrator.create_task(goal)
    print(f"Task created: {task.task_id}")
    for step in task.plan.steps:
        print(f"- {step.id}: {step.name}: {step.description}")
    return 0


def _run_demo(workspace: str | None = None) -> int:
    workspace_root = workspace or str(settings.workspace_root)
    root = Path(workspace_root)
    root.mkdir(parents=True, exist_ok=True)
    from omni.orchestrator.engine import Orchestrator
    orchestrator = Orchestrator(workspace_root=str(root))
    task = orchestrator.create_task("Create a Python project in my OMNI workspace, implement a small program, run its tests, detect a deliberate failure, repair it, and verify the final tests.")
    task_result = orchestrator.run_plan(task.task_id)
    print(json.dumps({"task_id": task_result.task_id, "status": task_result.status, "report": task_result.final_report}, indent=2))
    if task_result.status == "SUCCEEDED":
        return 0
    return 1


def _launch_dashboard(host: str, port: int) -> int:
    import uvicorn
    from omni.api.app import app
    uvicorn.run(app, host=host, port=port, reload=False)
    return 0


def _coerce(value: str):
    low = value.lower()
    if low in {"true", "false"}:
        return low == "true"
    try:
        return int(value)
    except ValueError:
        return value


def _desktop(args) -> int:
    """Exercise the DesktopActionRegistry directly (no planner, no model).

    First sanity check for any desktop problem:  python3 -m omni.main desktop run workspace.switch workspace=2 --yes
    """
    from omni.desktop.actions import DesktopActionRegistry
    registry = DesktopActionRegistry(settings.workspace_root)
    if args.desktop_cmd == "apps":
        print("\n".join(registry.apps.names()) or "no applications discovered")
        return 0
    if args.desktop_cmd == "windows":
        print(registry.execute("window.list").output)
        return 0
    if args.desktop_cmd == "status":
        print(registry.backend.status(), "| layers:", registry.layers())
        return 0
    if args.desktop_cmd == "state":
        import json as _json
        print(_json.dumps(registry.app_state(), indent=1, default=str))
        return 0
    params = {k: _coerce(v) for k, v in (kv.split("=", 1) for kv in args.params)}
    result = registry.prepare(args.action, params)
    if result.confirmation_required:
        if not (args.yes or input(f"Run {args.action} {params}? [y/N] ").strip().lower().startswith("y")):
            print("not confirmed")
            return 1
        result = registry.confirm(result.confirmation_token)
    print(("OK   " if result.success else "FAIL ") + result.output)
    check = registry.verify(args.action, params) if result.success else None
    if check is not None:
        print(("VERIFIED " if check["passed"] else "NOT VERIFIED ") + check["detail"])
    return 0 if result.success and (check is None or check["passed"]) else 1


def _ablate(args) -> int:
    from omni.ablation import format_table, run_bench
    goals = [g.strip() for g in Path(args.goals).read_text(encoding="utf-8").splitlines() if g.strip() and not g.startswith("#")]
    print(format_table(run_bench(goals, repeat=args.repeat, live=args.live)))
    return 0


def _ask(args) -> int:
    """Submit a goal to the running daemon and follow it, prompting for confirmations."""
    import time as _time
    from omni.native.client import TERMINAL, OmniClient, OmniUnavailable
    client = OmniClient(args.url)
    try:
        task_id = client.submit(args.goal)["task_id"]
        seen = 0
        while True:
            task = client.task(task_id)
            for stage in task["stages"][seen:]:
                print(f"  {stage['name']}: {stage['status']}")
            seen = len(task["stages"])
            if task.get("pending"):
                pend = task["pending"]
                ok = args.yes or input(f"Allow {pend['action']} {pend.get('args')} [{pend.get('tier')}]? [y/N] ").strip().lower().startswith("y")
                client.confirm(task_id, ok)
            if task["status"] in TERMINAL:
                print(task.get("result_text") or task.get("error") or "")
                return 0 if task["status"] == "done" else 1
            _time.sleep(0.4)
    except OmniUnavailable as exc:
        print(f"OMNI: {exc}\nStart the daemon:  python3 -m omni.main daemon   (or systemctl --user start omnid)", file=sys.stderr)
        return 2


def _self_test() -> int:
    import pytest
    return pytest.main(["-q", "tests"]) if Path("tests").exists() else 1


def _inspect_context() -> int:
    from omni.context.factory import make_collector
    collector = make_collector()
    snapshot = collector.snapshot()
    print(json.dumps({"context": snapshot.as_dict(), "privacy": snapshot.privacy_summary()}, indent=2))
    return 0


def _route(args: argparse.Namespace) -> int:
    from omni.modules.ampl import AMPL, ModuleResidency
    from omni.routing.service import RoutingService
    from omni.scheduler.actuator import CgroupV2Actuator
    from omni.scheduler.service import SchedulerService
    from omni.telemetry import JsonlLogger

    ampl = None
    residency = None
    if not getattr(args, "no_modules", False):
        ampl = AMPL(max_budget_mb=args.budget_mb)
        residency = ModuleResidency(ampl.library)
    scheduler = None
    if not getattr(args, "no_scheduler", False):
        log_dir = Path(os.environ.get("OMNI_ROUTING_LOG", Path.home() / ".cache" / "omni" / "routing" / "decisions.jsonl")).parent
        scheduler = SchedulerService(
            actuator=CgroupV2Actuator(),
            apply=bool(args.apply_scheduler),
            logger=JsonlLogger(log_dir / "scheduler.jsonl", mock=args.mock_llm),
        )
    service = RoutingService(
        hud_path=args.hud_state,
        mock=args.mock_llm,
        ampl=ampl,
        residency=residency,
        scheduler=scheduler,
        scheduler_apply=bool(getattr(args, "apply_scheduler", False)),
    )
    if args.once:
        print(json.dumps(service.step(), indent=2))
        return 0
    service.run(interval=args.interval)
    return 0


def _schedule(args: argparse.Namespace) -> int:
    from omni.context.factory import make_collector
    from omni.scheduler.actuator import CgroupV2Actuator
    from omni.scheduler.service import SchedulerService
    from omni.scheduler.simulator import simulate, simulate_all

    if args.restore:
        print(json.dumps(CgroupV2Actuator().restore(), indent=2))
        return 0
    if args.simulate:
        payload = simulate_all(steps=args.steps) if args.simulate == "all" else simulate(args.simulate, steps=args.steps)
        print(json.dumps(payload, indent=2))
        return 0
    collector = make_collector()
    snapshot = collector.snapshot()
    service = SchedulerService(apply=args.apply)
    print(json.dumps(service.step(snapshot), indent=2))
    return 0


def _bench(args: argparse.Namespace) -> int:
    from bench.adapters import get_adapter
    from bench.report import build_report
    from bench.runner import BenchRunner, load_records
    from bench.tasks import TASKS, select_tasks

    results_dir = Path(args.results or os.environ.get("OMNI_BENCH_RESULTS", Path.cwd() / "bench" / "results"))
    workspaces_dir = Path(
        args.workspaces or os.environ.get("OMNI_BENCH_WORKSPACES", Path.home() / ".cache" / "omni" / "bench" / "workspaces")
    )
    if args.list:
        print(json.dumps([task.as_dict() for task in TASKS], indent=2))
        return 0

    seeds = [int(value) for value in str(args.seeds).split(",") if value.strip()]
    if args.report:
        records = load_records(results_dir)
        if args.tasks:
            task_ids = [task.id for task in select_tasks(args.tasks)]
        else:
            task_ids = sorted({record.get("task_id") for record in records if not record.get("mock")}) or [task.id for task in TASKS[:3]]
        if args.adapters:
            adapters = [value.strip() for value in args.adapters.split(",") if value.strip()]
        else:
            adapters = sorted({record.get("adapter") for record in records if not record.get("mock")}) or ["opencode"]
        report_seeds = seeds or sorted({int(record.get("seed", 0)) for record in records if not record.get("mock")}) or [0]
        report = build_report(records, task_ids, adapters, report_seeds, results_dir)
        print(json.dumps({key: report[key] for key in ("real_records", "excluded", "by_adapter", "figure_status", "missing_runs")}, indent=2))
        return 0

    if args.tasks:
        tasks = select_tasks(args.tasks)
    elif args.smoke:
        tasks = list(TASKS[:3])
    else:
        tasks = list(TASKS)
    adapter = get_adapter(args.adapter)
    available, detail = adapter.available()
    if not available and args.adapter != "mock":
        print(json.dumps({"adapter": args.adapter, "available": False, "reason": detail}, indent=2))
    runner = BenchRunner(results_dir, workspaces_dir)
    records = runner.run(tasks, adapter, seeds or [0])
    summary = {
        "adapter": adapter.name,
        "tasks": len(tasks),
        "seeds": seeds or [0],
        "results": str(runner.log_path),
        "statuses": {status: sum(1 for record in records if record["status"] == status) for status in sorted({record["status"] for record in records})},
        "mock": bool(adapter.mock),
    }
    print(json.dumps(summary, indent=2))
    return 0


def _launch_hud() -> int:
    qs = shutil.which("qs") or shutil.which("quickshell")
    if not qs:
        print("Quickshell is not installed", file=sys.stderr)
        return 1
    hud_dir = Path(__file__).resolve().parents[1] / "hud"
    return subprocess.run([qs, "-p", str(hud_dir)]).returncode



def _resources(args) -> int:  # noqa: ANN001
    import json
    import time

    from omni.resources import HardMemoryBudget, ResourceController, sample_system

    if args.res_cmd == "status":
        controller = ResourceController(dry_run=True)
        budget = HardMemoryBudget()
        snap = budget.snapshot()
        print(json.dumps({"sample": sample_system().as_dict(), "targets": controller.targets.groups(),
                          "hard_memory_budget_mb": round(budget.budget_mb(snap=snap), 1),
                          "memory": {k: round(v, 2) for k, v in snap.items()}}, indent=2))
        return 0
    controller = ResourceController(dry_run=not args.apply)
    controller.interactive_hint = lambda: bool(args.interactive)
    controller.user_waiting_hint = lambda: bool(args.waiting)
    if args.res_cmd == "tick":
        print(json.dumps(controller.tick().as_dict(), indent=2, default=str))
        if args.apply:
            print(json.dumps({"restored": controller.restore()}, indent=2, default=str))
        return 0
    controller.start(args.interval)
    print(f"controller running ({'APPLY' if args.apply else 'dry-run'}), Ctrl+C to stop and restore")
    try:
        while True:
            time.sleep(args.interval)
            if controller.last:
                t = controller.last.as_dict()
                print(f"{t['profile']:<9} via {t['source']:<7} applied={t['applied']} cpu={t['sample']['cpu_percent']}% "
                      f"mem_pressure={t['sample']['mem_pressure']} | {t['reason']}")
    except KeyboardInterrupt:
        pass
    controller.stop(restore=True)
    print("stopped; original priorities restored where the OS allows it")
    return 0


def _control(args) -> int:  # noqa: ANN001
    import json

    from omni.control import Action, ControlAgent, build_default_ladder, deny_all, llm_decider

    confirm = (lambda _a, _why: True) if getattr(args, "yes", False) else deny_all
    ladder = build_default_ladder(confirm=confirm)
    if args.ctl_cmd == "backends":
        for b in ladder.backends:
            print(f"rung {b.rung}  {b.name:<14} usable={b.available()}  cost={b.cost}  actions={sorted(b.supported)}")
        return 0
    if args.ctl_cmd == "observe":
        obs = ladder.observe(args.app)
        print("nothing observable with the methods available here" if obs is None else f"[{obs.source}]\n{obs.summary()}")
        return 0 if obs else 1
    if args.ctl_cmd == "stats":
        if args.reset:
            ladder.stats.reset()
            if ladder.trial_log and ladder.trial_log.exists():
                ladder.trial_log.unlink()
            print("learned stats and trial log cleared")
            return 0
        print(json.dumps(ladder.stats.coverage(by_action=args.by_action), indent=2))
        if ladder.trial_log:
            print(f"per-trial log: {ladder.trial_log}")
        return 0
    if args.ctl_cmd == "act":
        action = Action(kind=args.kind, target=args.target, text=args.text, key=args.key, app=args.app,
                        mode="replace" if args.replace else "insert")
        result = ladder.execute(action, app=args.app)
        print(json.dumps(result.as_dict(), indent=2, default=str))
        return 0 if result.ok else 1
    from omni.llm.client import LLMClient

    agent = ControlAgent(ladder, llm_decider(LLMClient(), args.model), max_steps=args.max_steps)
    run = agent.run(args.goal, app=args.app)
    print(json.dumps(run.as_dict(), indent=2, default=str))
    return 0 if run.ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OMNI CLI")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("status")
    subparsers.add_parser("inspect-desktop")
    submit = subparsers.add_parser("submit-task")
    submit.add_argument("goal")
    submit.add_argument("--workspace", default=None)
    demo = subparsers.add_parser("run-demo")
    demo.add_argument("--workspace", default=None)
    dashboard = subparsers.add_parser("dashboard")
    dashboard.add_argument("--host", default=settings.host)
    dashboard.add_argument("--port", type=int, default=settings.port)
    subparsers.add_parser("self-test")
    subparsers.add_parser("inspect-context")
    route = subparsers.add_parser("route")
    route.add_argument("--once", action="store_true", help="route once and print the decision")
    route.add_argument("--interval", type=float, default=1.0)
    route.add_argument("--hud-state", default=None)
    route.add_argument("--mock-llm", action="store_true", help="tag this run as mock; excluded from paper data")
    route.add_argument("--no-modules", action="store_true", help="disable AMPL module residency")
    route.add_argument("--budget-mb", type=float, default=256.0, help="maximum AMPL module budget in MB")
    route.add_argument("--no-scheduler", action="store_true", help="disable A2 KRLS scheduler decisions")
    route.add_argument("--apply-scheduler", action="store_true", help="actuate cgroup v2 weights (default: dry-run)")
    schedule = subparsers.add_parser("schedule")
    schedule.add_argument("--once", action="store_true", help="one decision (default)")
    schedule.add_argument("--apply", action="store_true", help="actuate cgroup v2 weights (default: dry-run)")
    schedule.add_argument("--restore", action="store_true", help="kill switch: restore original weights")
    schedule.add_argument("--simulate", choices=["S1", "S2", "S3", "all"], default=None, help="run simulated policy learning")
    schedule.add_argument("--steps", type=int, default=400)
    bench = subparsers.add_parser("bench")
    bench.add_argument("--list", action="store_true", help="list the 30 tasks")
    bench.add_argument("--smoke", action="store_true", help="run the first 3 tasks")
    bench.add_argument("--tasks", default=None, help="comma-separated task ids or 'all'")
    bench.add_argument("--adapter", default="mock", choices=["mock", "opencode", "claude", "aider", "interpreter"])
    bench.add_argument("--adapters", default=None, help="report: comma-separated adapters")
    bench.add_argument("--seeds", default="0")
    bench.add_argument("--results", default=None)
    bench.add_argument("--workspaces", default=None)
    bench.add_argument("--report", action="store_true", help="aggregate results and write report/figures")
    subparsers.add_parser("hud")
    daemon = subparsers.add_parser("daemon", help="run omnid (API + pipeline worker) in the foreground")
    daemon.add_argument("--host", default="127.0.0.1")
    daemon.add_argument("--port", type=int, default=settings.port)
    ask = subparsers.add_parser("ask", help="submit a goal to the running daemon")
    ask.add_argument("goal")
    ask.add_argument("--url", default=None)
    ask.add_argument("--yes", action="store_true", help="approve confirmations automatically")
    ablate = subparsers.add_parser("ablate", help="ablation run over a goals file (one goal per line): success, latency, learning effect")
    ablate.add_argument("goals")
    ablate.add_argument("--repeat", type=int, default=2)
    ablate.add_argument("--live", action="store_true")
    desk = subparsers.add_parser("desktop", help="test desktop registry actions directly")
    desk_sub = desk.add_subparsers(dest="desktop_cmd", required=True)
    desk_sub.add_parser("apps")
    desk_sub.add_parser("windows")
    desk_sub.add_parser("status")
    desk_sub.add_parser("state")
    desk_run = desk_sub.add_parser("run")
    desk_run.add_argument("action")
    desk_run.add_argument("params", nargs="*", help="key=value pairs, e.g. workspace=2")
    desk_run.add_argument("--yes", action="store_true")

    res = subparsers.add_parser("resources", help="automatic CPU/priority/memory control of OMNI's own work")
    res_sub = res.add_subparsers(dest="res_cmd", required=True)
    res_sub.add_parser("status", help="show live system sample, targets and memory budget")
    res_tick = res_sub.add_parser("tick", help="decide (and with --apply, actuate) once")
    res_watch = res_sub.add_parser("watch", help="run the controller loop until Ctrl+C, then restore")
    for sub in (res_tick, res_watch):
        sub.add_argument("--apply", action="store_true", help="really change process priorities (default: dry-run)")
        sub.add_argument("--interactive", action="store_true", help="a foreground interactive app is active")
        sub.add_argument("--waiting", action="store_true", help="the user is waiting on agent work")
    res_watch.add_argument("--interval", type=float, default=5.0)

    ctl = subparsers.add_parser("control", help="observe and operate any application (control ladder)")
    ctl_sub = ctl.add_subparsers(dest="ctl_cmd", required=True)
    ctl_sub.add_parser("backends", help="list control methods and whether each is usable here")
    ctl_obs = ctl_sub.add_parser("observe", help="show what OMNI can see")
    ctl_obs.add_argument("--app")
    ctl_act = ctl_sub.add_parser("act", help="perform one verified action")
    ctl_act.add_argument("kind", choices=["open", "focus", "click", "type", "key", "scroll", "wait"])
    ctl_act.add_argument("--target")
    ctl_act.add_argument("--text")
    ctl_act.add_argument("--key")
    ctl_act.add_argument("--app")
    ctl_act.add_argument("--replace", action="store_true", help="type: replace all content instead of inserting at the caret")
    ctl_act.add_argument("--yes", action="store_true", help="auto-confirm destructive actions (use with care)")
    ctl_stats = ctl_sub.add_parser("stats", help="learned per-app success of each control method")
    ctl_stats.add_argument("--by-action", action="store_true", help="split by action kind (type/click/key/...)")
    ctl_stats.add_argument("--reset", action="store_true", help="forget learned stats AND the trial log (clean start)")
    ctl_run = ctl_sub.add_parser("run", help="autonomously pursue a goal with a local model")
    ctl_run.add_argument("goal")
    ctl_run.add_argument("--app")
    ctl_run.add_argument("--model", default=None)
    ctl_run.add_argument("--max-steps", type=int, default=15)
    aeval = subparsers.add_parser("ampl-eval", help="synthetic AMPL-MCP evaluation on fake accessibility trees")
    aeval.add_argument("--out", default="ampl_eval.csv", help="output CSV path (tagged synthetic:true)")
    aeval.add_argument("--sessions", type=int, default=3)

    args = parser.parse_args(argv)
    if args.command == "status":
        return _status()
    if args.command == "inspect-desktop":
        return _inspect_desktop()
    if args.command == "submit-task":
        return _submit_task(args.goal, args.workspace)
    if args.command == "run-demo":
        return _run_demo(args.workspace)
    if args.command == "dashboard":
        return _launch_dashboard(args.host, args.port)
    if args.command == "self-test":
        return _self_test()
    if args.command == "inspect-context":
        return _inspect_context()
    if args.command == "route":
        return _route(args)
    if args.command == "schedule":
        return _schedule(args)
    if args.command == "ablate":
        return _ablate(args)
    if args.command == "hud":
        return _launch_hud()
    if args.command == "daemon":
        return _launch_dashboard(args.host, args.port)
    if args.command == "ask":
        return _ask(args)
    if args.command == "desktop":
        return _desktop(args)
    if args.command == "bench":
        return _bench(args)
    if args.command == "resources":
        return _resources(args)
    if args.command == "control":
        return _control(args)
    if args.command == "ampl-eval":
        from omni.ampl.mcp.eval import run_ampl_eval
        summary = run_ampl_eval(out_csv=Path(args.out), sessions=args.sessions)
        print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, indent=2))
        return 0
    return 1


def daemon_entry() -> int:
    """Entry point for the ``omnid`` console script / systemd unit."""
    return main(["daemon"])


if __name__ == "__main__":
    raise SystemExit(main())
