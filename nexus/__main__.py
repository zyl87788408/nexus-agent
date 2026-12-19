#!/usr/bin/env python3
"""NEXUS entry point.

``python -m nexus`` or ``nexus`` on the PATH. With no arguments it opens the
desktop window; with ``run`` it works from a terminal, which is what a headless
machine (or a script) needs.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="nexus",
        description="NEXUS Agent Runtime - local-first multi-agent execution.",
    )
    parser.add_argument("--version", action="store_true", help="print version")
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("gui", help="open the desktop window (default)")
    web = sub.add_parser("web", help="open the browser Agent Console")
    web.add_argument("--host", default="127.0.0.1",
                     help="bind address (use 0.0.0.0 explicitly for LAN/mobile)")
    web.add_argument("--port", type=int, default=8765)
    web.add_argument("--open", action="store_true", dest="open_browser",
                     help="open the authenticated URL in the default browser")
    web.add_argument("--tls-cert", metavar="PEM",
                     help="TLS certificate for LAN or mobile access")
    web.add_argument("--tls-key", metavar="PEM",
                     help="TLS private key paired with --tls-cert")
    eval_agent = sub.add_parser(
        "eval-agent", help="run layered model/tool/agent evaluation scenarios")
    eval_agent.add_argument(
        "--output", default="NEXUS-agent-eval.json",
        help="JSON report path (default: NEXUS-agent-eval.json)")
    sub.add_parser("doctor", help="check the installation and local model")
    upgrade = sub.add_parser("upgrade", help="replace this install with another "
                                             "source tree (no network)")
    upgrade.add_argument("source", help="path to the newer NEXUS source tree")
    upgrade.add_argument("--dry-run", action="store_true",
                         help="report what would change, touch nothing")
    setup_p = sub.add_parser("setup", help="first-run prerequisites check")
    setup_p.add_argument("--start-engine", action="store_true",
                         help="start a locally installed Ollama if it is down")
    check = sub.add_parser(
        "check", help="check this computer and which models it can run")
    check.add_argument("--html", nargs="?", const="", metavar="PATH",
                       help="also write a readable HTML report")
    check.add_argument("--open", action="store_true", dest="open_report",
                       help="open the HTML report when it is written")
    sub.add_parser("verify", help="run the offline acceptance checks"
                   ).add_argument("--json", metavar="PATH",
                                  help="also write a JSON report")

    run = sub.add_parser("run", help="run one task from the terminal")
    run.add_argument("goal", help="what the agent should accomplish")
    run.add_argument("--model", help="model name to use")
    run.add_argument("--steps", type=int, help="override the step budget")
    run.add_argument("--json", action="store_true", help="machine-readable output")
    run.add_argument("--workspace", nargs="?", const=".", default=None,
                     help="working directory for file tools (default: the "
                          "current directory)")
    run.add_argument("--yes", action="store_true", dest="allow_dangerous",
                     help="approve dangerous tools (e.g. delete_file) without asking")

    plan = sub.add_parser("plan", help="show a plan without executing it")
    plan.add_argument("goal")

    tasks = sub.add_parser("tasks", help="list recorded tasks")
    tasks.add_argument("--resume", metavar="ID", help="resume an interrupted task")
    team = sub.add_parser("team", help="run bounded multi-agent collaboration")
    team.add_argument("goal", help="shared goal for the specialist agents")
    team.add_argument(
        "--agents", default="researcher,engineer,reviewer",
        help="comma-separated specialist names")
    team.add_argument("--json", action="store_true", help="machine-readable output")

    models = sub.add_parser("models", help="list installed local models")
    models.add_argument("--use", help="select a model")
    models.add_argument("--catalog", action="store_true",
                        help="list models you can install, assessed for this "
                             "machine's memory and CPU")
    models.add_argument("--recommend", action="store_true",
                        help="print the best-fitting model for this machine")
    models.add_argument("--unload", action="store_true",
                        help="ask the engine to drop the model from memory")
    models.add_argument("--pull", metavar="NAME",
                        help="download a model (needs online mode)")

    sub.add_parser("hardware", help="show what this machine can run")

    sub.add_parser("tools", help="list the tools the agent may use right now")

    audit = sub.add_parser("audit", help="show what the agent actually did")
    audit.add_argument("--limit", type=int, default=20,
                       help="how many recent entries to show (default 20)")

    remember = sub.add_parser("remember", help="store a long-term memory")
    remember.add_argument("text")
    remember.add_argument("--tag", action="append", default=[])

    recall = sub.add_parser("recall", help="search stored memories")
    recall.add_argument("query")

    memories = sub.add_parser("memories",
                              help="list what the agent remembers")
    memories.add_argument("--limit", type=int, default=20,
                          help="how many to show (default 20)")

    forget = sub.add_parser("forget", help="delete one stored memory")
    forget.add_argument("memory_id")

    mode = sub.add_parser("mode", help="show or set online/offline mode")
    mode.add_argument("value", nargs="?", choices=["offline", "online"])

    cfg = sub.add_parser("config", help="show or change a setting")
    cfg.add_argument("words", nargs="*", metavar="[get|set|list] KEY [VALUE]",
                     help="'nexus config', 'nexus config KEY', "
                          "'nexus config KEY VALUE'")

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    args = build_parser().parse_args(argv)

    if args.version:
        from nexus import __version__
        print(f"NEXUS {__version__}")
        return 0

    command = args.command or "gui"

    if command == "gui":
        return _run_gui()
    if command == "web":
        return _run_web(
            args.host, args.port, args.open_browser,
            args.tls_cert, args.tls_key,
        )
    if command == "eval-agent":
        return _run_eval_agent(args.output)
    if command == "doctor":
        return _run_doctor()
    if command == "setup":
        return _run_setup(start_engine=getattr(args, "start_engine", False))
    if command == "check":
        return _run_check(getattr(args, "html", None),
                          open_report=getattr(args, "open_report", False))
    if command == "verify":
        return _run_verify(getattr(args, "json", None))
    if command == "upgrade":
        return _run_upgrade(args.source, dry_run=args.dry_run)
    if command == "hardware":
        return _run_hardware()
    if command == "team":
        return _run_team(args.goal, args.agents, args.json)

    return _run_cli(command, args)


def _configure_stdio() -> None:
    """Keep Windows console output from failing on Chinese diagnostics.

    A redirected Windows process can inherit a legacy code page such as
    cp1252. Printing a Chinese warning then raises UnicodeEncodeError and
    aborts the command before its actual error is shown. Keep the inherited
    encoding so the caller can decode it, but replace characters the code page
    cannot represent. Modern UTF-8 terminals therefore still show Chinese.
    """
    if os.name != "nt":
        return
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(errors="replace")
            except (OSError, ValueError):
                pass


# ------------------------------------------------------------------- paths
def _make_app(*, headless: bool = True, confirm=None, workspace=None):
    from nexus.core.app import App

    app = App(confirm_callback=confirm)
    if workspace:
        from pathlib import Path

        app.sandbox.root = Path(workspace).expanduser().resolve()
        app.sandbox.root.mkdir(parents=True, exist_ok=True)
        # Rebuild through the app so the workspace override cannot drift from
        # the registry the rest of the code builds.
        app.tools = app._build_tools()
    return app


def _confirmer_for(allow_dangerous: bool):
    """Decide how a dangerous tool is approved from a terminal.

    Silence must never mean consent, so without ``--yes`` the user is asked on
    a real terminal and refused everywhere else (pipes, cron, CI).
    """
    if allow_dangerous:
        return lambda action, detail: True

    if not sys.stdin.isatty():
        return None  # Confirmer(auto_deny=True) refuses; that is correct

    def ask(action: str, detail: str) -> bool:
        print(f"\nnexus wants to run a dangerous tool: {action}\n  {detail}",
              file=sys.stderr)
        try:
            answer = input("allow it? [y/N] ").strip().lower()
        except EOFError:
            return False
        return answer in ("y", "yes")

    return ask


def _run_gui() -> int:
    try:
        from nexus.ui.desktop import launch
    except ImportError as exc:
        print(f"the desktop interface is unavailable: {exc}", file=sys.stderr)
        print("Use 'nexus run \"your goal\"' for the terminal interface.",
              file=sys.stderr)
        return 2
    return launch()


def _run_web(host: str, port: int, open_browser: bool,
             tls_cert: str | None = None, tls_key: str | None = None) -> int:
    try:
        from nexus.ui.web import serve
    except ImportError as exc:
        print(f"the browser Agent Console is unavailable: {exc}",
              file=sys.stderr)
        return 2
    return serve(
        host=host, port=port, open_browser=open_browser,
        tls_cert=tls_cert, tls_key=tls_key,
    )


def _run_eval_agent(output: str) -> int:
    from nexus.evaluation.layers import main as evaluation_main

    return evaluation_main(["--output", output])


def _run_upgrade(source: str, *, dry_run: bool = False) -> int:
    """Install from a newer source tree, keeping data and the current install
    usable if the upgrade fails.

    The upgrade is deliberately not a network operation: the user points at a
    directory they already have. Nothing is downloaded.
    """
    import shutil
    import subprocess
    from pathlib import Path

    src = Path(source).expanduser().resolve()
    if not (src / "nexus" / "__main__.py").is_file():
        print(f"error: {src} does not look like a NEXUS source tree",
              file=sys.stderr)
        return 2

    import nexus as nexus_pkg
    from nexus import __version__

    # The install that must be replaced is the one currently being imported -
    # not the data directory, which may live somewhere else entirely.
    target = Path(nexus_pkg.__file__).resolve().parent.parent
    print(f"installed : {__version__} at {target}")
    if target == src:
        print("error: source and install are the same directory",
              file=sys.stderr)
        return 2

    version_file = src / "nexus" / "__init__.py"
    new_version = "unknown"
    for line in version_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            new_version = line.split("=", 1)[1].strip().strip('"\'')
            break
    print(f"source    : {new_version} at {src}")

    backup = target.with_name(target.name + ".backup")
    steps = [
        f"copy {src} -> {target}",
        f"previous copy kept at {backup} until the new one imports",
    ]
    if dry_run:
        for step in steps:
            print(f"  would: {step}")
        return 0

    if backup.exists():
        shutil.rmtree(backup)
    if target.exists():
        shutil.copytree(target, backup)
    try:
        shutil.copytree(src, target, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(
                            "__pycache__", "*.pyc", ".git", ".venv", "venv"))
        probe = subprocess.run(
            [sys.executable, "-c", "import nexus; print(nexus.__version__)"],
            capture_output=True, text=True, timeout=60,
            cwd=str(target),
        )
        if probe.returncode != 0:
            # The last line of a traceback names the fault; the rest is noise
            # the user cannot act on.
            lines = [ln for ln in probe.stderr.strip().splitlines() if ln.strip()]
            raise RuntimeError(lines[-1][:300] if lines else "import failed")
    except Exception as exc:
        if backup.exists():
            shutil.copytree(backup, target, dirs_exist_ok=True)
        print(f"error: upgrade failed ({exc}); previous version restored",
              file=sys.stderr)
        return 1

    if backup.exists():
        shutil.rmtree(backup, ignore_errors=True)
    print(f"upgraded to {new_version}; your data was not touched")
    return 0


def _run_check(html_path: str | None = None, *,
               open_report: bool = False) -> int:
    """Check the machine, list what is missing, and say what models it can run.

    Exits non-zero when something required is missing, so a batch script or an
    installer can tell "ready" from "needs attention" without parsing text.
    """
    import webbrowser
    from pathlib import Path

    from nexus.packaging import envreport

    report = envreport.build()
    hw = report.hardware

    print(f"操作系统   {report.generated_on}")
    print(f"CPU        {hw.cpu_name or '-'} / {hw.cpu_count} 核")
    print(f"内存       共 {hw.ram_total_mb} MB，可用 {hw.ram_available_mb} MB")
    gpu = hw.gpu_name or "无独立显卡（仅用 CPU）"
    if hw.gpu_unified:
        gpu += "（统一内存，与系统内存共用）"
    print(f"显卡       {gpu}")
    print(f"磁盘剩余   {hw.disk_free_mb} MB")
    print(f"可流畅跑的最大模型  约 {report.budget_mb} MB")

    print("\n必需品检查")
    marks = {"ok": "[ok  ]", "warn": "[warn]", "missing": "[缺失]"}
    for item in report.items:
        print(f"  {marks[item.status]} {item.title} - {item.detail}")
        if not item.ok and item.fix:
            print(f"         怎么办：{item.fix}")
        if not item.ok and item.url:
            print(f"         下载：{item.url}")

    fits = report.fits
    print(f"\n这台机器能流畅运行的模型：{len(fits)} 个"
          f"（共评估 {len(report.models)} 个）")
    for m in fits:
        print(f"  {m['name']:<24} {m['size_gb']:>5.1f}GB "
              f"{m['speed_tps']:>6g}t/s  {','.join(m['roles'])}")
    if not fits:
        print("  这台机器可用内存偏低，没有能流畅运行的模型。")
        print("  最低配置约需 4 GB 内存。可装最小的 qwen2.5:0.5b 试试，"
              "但会很慢。")
    heavier = [m for m in report.models if m["verdict"] == "tight"]
    if heavier:
        print("\n能跑但会慢：")
        for m in heavier:
            print(f"  {m['name']:<24} {m['size_gb']:>5.1f}GB")

    if html_path is not None:
        target = Path(html_path) if html_path else (
            Path.cwd() / "NEXUS-环境报告.html")
        target.write_text(envreport.render_html(report), encoding="utf-8")
        print(f"\n完整报告已写入：{target}")
        if open_report:
            webbrowser.open(target.resolve().as_uri())

    if not report.ready:
        print("\n还缺必需品，先按上面的提示安装。")
        return 1
    print("\n环境齐全，可以运行 nexus 了。")
    return 0


def _print_catalog(rows, tr, fit) -> None:
    """One line per model: size, speed, purpose, fit, and whether it is chosen.

    The terminal report and the picker show the same facts, so a customer who
    saw the list in one place is not surprised by the other.
    """
    for row in rows:
        flags = []
        if row["installed"]:
            flags.append(tr("catalog_installed"))
        if fit and row["name"] == fit["name"]:
            flags.append(tr("catalog_recommend"))
        if not row.get("tools", True):
            flags.append(tr("model_no_tool_calls"))
        roles = ",".join(row.get("roles") or []) or "-"
        speed = f"{row['speed_tps']:g}t/s" if row.get("speed_tps") else "-"
        print(f"  {row['name']:<24} {row['size_gb']:>5.1f}GB {speed:>7} "
              f"{roles:<12} {tr('fit_' + row['verdict']):<14} "
              f"{' '.join(flags)}")


def _run_hardware() -> int:
    """What this machine is, and how far it can go with local models."""
    from nexus.core.i18n import Translator
    from nexus.hardware.detect import model_budget_mb, warnings_for
    from nexus.model.catalog import best_fit, assess

    app = _make_app()
    try:
        report = app.hardware
        language = str(app.config.get("ui.language"))
        tr = Translator(language)
        reserve = int(app.config.get("hardware.reserve_mb"))
        print(tr("hardware_summary",
                 cpu=report.cpu_name or report.machine,
                 cores=report.cpu_count, total=report.ram_total_mb,
                 avail=report.ram_available_mb, disk=report.disk_free_mb,
                 gpu=report.gpu_name or "none"))
        print(tr("hardware_tier", tier=report.tier,
                 budget=model_budget_mb(report, reserve_mb=reserve)))
        for warning in warnings_for(report, reserve_mb=reserve,
                                    language=language):
            print(f"warning: {warning}")

        try:
            installed = app.models.names()
        except Exception:
            installed = []
        rows = assess(report, installed=installed)
        fit = best_fit(report, installed=installed,
                       prefer="zh" if language == "zh" else "en")
        print(f"\n{tr('catalog_title')}  ({tr('catalog_recommend')}: "
              f"{fit['name'] if fit else '-'})")
        _print_catalog(rows, tr, fit)
    finally:
        app.close()
    return 0


def _run_team(goal: str, agents: str, as_json: bool) -> int:
    app = _make_app()
    try:
        names = [item.strip() for item in agents.split(",") if item.strip()]
        result = app.run_team(goal, names)
    except Exception as exc:
        print(f"team run failed: {exc}", file=sys.stderr)
        return 1
    finally:
        app.close()
    if as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"team task: {result.get('task_id', '')}")
        print(f"parallelism: {result.get('parallelism')}  "
              f"elapsed: {result.get('elapsed_ms')} ms")
        print(result.get("summary") or "")
        for conflict in result.get("conflicts") or []:
            print(f"conflict: {conflict}")
    return 0 if result.get("ok") else 1


def _run_doctor() -> int:
    from nexus.core import net_guard

    app = _make_app()
    state = app.state().to_dict()
    print(f"version      : {state['version']}")
    print(f"offline mode : {state['offline']}")
    print(f"workspace    : {state['workspace']}")
    print(f"data dir     : {app.paths.base}")
    hw = state["hardware"]
    print(f"cpu          : {hw['cpu_name']} ({hw['cpu_count']} cores)")
    print(f"memory       : {hw['ram_available_mb']} MB free of {hw['ram_total_mb']} MB")
    print(f"disk free    : {hw['disk_free_mb']} MB")
    print(f"gpu          : {hw['gpu_name'] or 'none'}")
    print(f"tier         : {hw['tier']}")
    print(f"model        : {state['model'] or '(none selected)'}")
    print(f"engine ready : {state['model_available']}")
    for warning in state["warnings"]:
        print(f"warning      : {warning}")

    ok = True
    rejected = app.config.rejected
    if rejected:
        print("\nsettings file: part of it was ignored")
        for key, value in rejected.items():
            print(f"                {key} = {value!r} is not valid; "
                  f"using {app.config.get(key)!r}")
        print("                Fix the file, or set the value with "
              "'nexus config <key> <value>'.")
        ok = False
    if not state["model_available"]:
        print("\nThe local model engine is not reachable.")
        print("Start it with:  ollama serve")
        hint = "ollama pull qwen2.5:0.5b"
        print(f"Then install a model:  {hint}")
        ok = False
    blocked = net_guard.policy().blocked_attempts
    if blocked:
        print(f"\nblocked network attempts: {len(blocked)}")
    # A failed append is deliberately not fatal, so doctor is the place the
    # user finds out that writes have been silently lost.
    if not app.audit.healthy:
        print("\naudit log     : INCOMPLETE, recent writes were lost")
        for problem in app.audit.errors[-3:]:
            print(f"                {problem}")
        ok = False
    audit_problems = app.audit.check()
    if audit_problems:
        print(f"\naudit log     : NOT WRITABLE at {app.audit.path}")
        for problem in audit_problems:
            print(f"                {problem}")
        print("Actions still run, but nothing is being recorded.")
        ok = False
    app.close()
    return 0 if ok else 1


def _run_setup(*, start_engine: bool = False) -> int:
    from nexus.packaging.installer import (
        check_engine, launch_engine, ollama_install_hint, run_checks)

    report = run_checks()
    if start_engine and not check_engine().ok:
        print("starting the local model engine...")
        started = launch_engine()
        print(f"  {started.name}: {started.detail}")
        if started.ok:
            for _ in range(20):
                if check_engine().ok:
                    break
                time.sleep(0.5)
            report = run_checks()
    print(report.as_text())
    if not report.ok:
        print()
        print("A required piece is missing. To install the model engine:")
        print(f"  {ollama_install_hint()}")
        return 1
    print()
    print("Everything required is present.")
    return 0


def _pull_model(name: str) -> int:
    """Download one model. This is install-time work and needs the network."""
    from nexus.packaging.installer import download_model

    last_status = ""

    def progress(status: str, done: int, total: int) -> None:
        nonlocal last_status
        if status and status != last_status:
            last_status = status
            print(status)
            return
        if total:
            print(f"{status or 'downloading'} {done * 100 // total}%")

    result = download_model(name, progress=progress)
    if not result.ok:
        print(result.detail, file=sys.stderr)
        return 1
    print(f"installed {name}")
    return 0


def _run_verify(json_path: str | None) -> int:
    from nexus.packaging.verify_offline import run_acceptance, write_report

    report = run_acceptance(verbose=True)
    if json_path:
        write_report(report, json_path)
        print(f"\nreport written to {json_path}")
    return 0 if report.complete else 1


# Where a user turns a blocked scope back on. Naming the wrong key sends them
# to a setting that has nothing to do with the tool they wanted.
_SCOPE_HINTS = {
    "write": "nexus config security.write_scope workspace",
    "shell": "nexus config tools.shell_enabled true",
}


def _explain_failure(result, app) -> str:
    """Say why a task ended badly, rather than only that it did."""
    status = result.status
    if status == "model_returned_nothing":
        missing = []
        if app.sandbox.read_only:
            missing.append(
                "the workspace is read-only (nexus config security.write_scope "
                "workspace to change that)")
        if not any(s.ok for s in result.steps):
            missing.append(
                "the model produced no tool call and no answer")
        return "; ".join(missing) or (
            "the model returned an empty turn, which usually means the "
            "requested tools are not available or the prompt was too vague")
    if status == "step_budget_exhausted":
        return (f"the task used all {len(result.steps)} steps without finishing; "
                "raise it with 'nexus config agent.max_steps N'")
    if status == "repeated_action":
        return "the model kept making the same call without progress"
    if status == "action_denied":
        return ("a tool the task needed was refused; run with --yes to approve "
                "dangerous tools, or check 'nexus config security.write_scope'")
    if status == "error":
        return "the local model engine failed; run 'nexus doctor'"
    return ""


def _run_config(args) -> int:
    from nexus.core.config import DEFAULTS
    from nexus.core.paths import paths
    from nexus.model.adapter import ModelUnavailable

    words = list(args.words)
    # "config set K V" / "config get K" / "config list" are the first forms most
    # people try, so they are accepted as aliases of the positional shape.
    verb = words[0] if words and words[0] in ("get", "set", "list") else None
    if verb:
        words = words[1:]
    if verb == "list":
        words = []
    key = words[0] if words else None
    value = words[1] if len(words) > 1 else None
    if verb == "get" and value is not None:
        print("'nexus config get' takes only a setting name", file=sys.stderr)
        return 1
    if verb == "set" and value is None:
        print("'nexus config set' needs a value", file=sys.stderr)
        return 1
    if len(words) > 2:
        print(f"too many arguments: {' '.join(words)}", file=sys.stderr)
        return 1

    app = _make_app()
    try:
        if not key:
            for name in sorted(DEFAULTS):
                print(f"{name} = {app.config.get(name)!r}")
            return 0
        if key not in DEFAULTS:
            print(f"unknown setting {key!r}", file=sys.stderr)
            print("run 'nexus config' to list them", file=sys.stderr)
            return 1
        if value is None:
            print(app.config.get(key))
            return 0
        try:
            app.set_setting(key, value)
        except (ValueError, TypeError, KeyError) as exc:
            print(f"cannot set {key}: {exc}", file=sys.stderr)
            return 1
        except ModelUnavailable as exc:
            # Selecting a model checks that it is installed; a missing one is
            # a typo to report, not a traceback.
            print(f"cannot set {key}: {exc}", file=sys.stderr)
            return 1
        print(f"{key} = {app.config.get(key)!r}")
        print(f"saved to {paths().config_file}")
        return 0
    finally:
        app.close()


def _run_cli(command: str, args) -> int:

    if command == "tools":
        app = _make_app()
        rows = app.tools.describe()
        if not rows:
            print("no tools are registered", file=sys.stderr)
            app.close()
            return 1
        blocked: dict[str, int] = {}
        for row in rows:
            if row["allowed"]:
                mark = "dangerous" if row["dangerous"] else ""
            else:
                mark = "blocked by scope"
                blocked[row["scope"]] = blocked.get(row["scope"], 0) + 1
            print(f"  {row['name']:<14} {row['scope']:<10} {mark}")
        if blocked:
            count = sum(blocked.values())
            print(f"\n{count} tool(s) are unavailable under the current "
                  "permission scope.", file=sys.stderr)
            for scope, why in _SCOPE_HINTS.items():
                if scope in blocked:
                    print(f"  {scope}: {why}", file=sys.stderr)
        app.close()
        return 0

    if command == "audit":
        app = _make_app()
        entries = app.audit.tail(max(1, args.limit))
        if not entries:
            print("nothing has been audited yet "
                  f"(the log lives at {app.audit.path})", file=sys.stderr)
            app.close()
            return 0
        total = app.audit.count()
        for entry in entries:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S",
                                  time.localtime(entry.get("ts", 0)))
            event = entry.get("event", "?")
            tool = entry.get("tool", "")
            detail = entry.get("reason") or entry.get("summary") or ""
            if not detail and entry.get("args"):
                detail = json.dumps(entry["args"], ensure_ascii=False)[:80]
            detail = str(detail).replace("\n", " ")[:100]
            task = entry.get("task", "")
            prefix = f"[{task}] " if task else ""
            print(f"  {stamp}  {event:<11} {tool:<12} {prefix}{detail}")
        if total > len(entries):
            print(f"\nshowing the last {len(entries)} of {total} entries",
                  file=sys.stderr)
        app.close()
        return 0

    if command == "models":
        app = _make_app()
        if args.pull:
            return _pull_model(args.pull)
        try:
            installed = app.models.installed()
        except Exception as exc:
            installed = []
            if not (args.catalog or args.recommend):
                print(f"cannot list models: {exc}", file=sys.stderr)
                return 1
        if args.catalog or args.recommend:
            from nexus.core.i18n import Translator
            from nexus.model.catalog import best_fit, assess

            language = str(app.config.get("ui.language"))
            tr = Translator(language)
            names = [m.name for m in installed]
            rows = assess(app.hardware, installed=names)
            fit = best_fit(app.hardware, installed=names,
                           prefer="zh" if language == "zh" else "en")
            if args.recommend:
                if fit:
                    print(fit["name"])
                else:
                    print("no model in the catalogue fits this machine",
                          file=sys.stderr)
                    app.close()
                    return 1
                app.close()
                return 0
            print(f"{tr('catalog_title')}  "
                  f"({tr('catalog_recommend')}: {fit['name'] if fit else '-'})")
            _print_catalog(rows, tr, fit)
            app.close()
            return 0
        for info in installed:
            marker = "*" if info.name == app.models.active() else " "
            print(f"{marker} {info.name}  {info.quantization}  "
                  f"{info.size_bytes / (1024 * 1024):.0f} MB")
        if not installed:
            print("no models installed locally", file=sys.stderr)
        if args.unload:
            active = app.models.active()
            if not active:
                print("no model is selected, so there is nothing to unload",
                      file=sys.stderr)
                app.close()
                return 1
            if not app.models.unload(active):
                print(f"could not unload {active}: the engine did not answer",
                      file=sys.stderr)
                app.close()
                return 1
            print(f"unloaded {active}; its memory is free for other work")
        if args.use:
            try:
                app.set_model(args.use)
            except Exception as exc:
                print(f"cannot select {args.use}: {exc}", file=sys.stderr)
                app.close()
                return 1
            print(f"selected {args.use}")
            if not app.model_supports_tools():
                print(
                    f"warning: {args.use} does not support tool calls; NEXUS "
                    "cannot act on its own with it. Install a tool-capable "
                    "model and run 'nexus models --use <name>'.",
                    file=sys.stderr,
                )
        app.close()
        return 0

    if command == "config":
        return _run_config(args)

    if command == "mode":
        app = _make_app()
        if args.value:
            app.set_offline(args.value == "offline")
        print("offline" if app.offline else "online")
        app.close()
        return 0

    if command == "tasks":
        app = _make_app()
        if args.resume:
            # A bad id is a user mistake, not a crash: report it and name the
            # ids that can actually be resumed.
            try:
                handle = app.runner.resume(args.resume)
            except KeyError:
                print(f"no task with id {args.resume!r}", file=sys.stderr)
                pending = app.runner.resumable()
                if pending:
                    print("resumable tasks:", file=sys.stderr)
                    for task in pending:
                        print(f"  {task['id']}  {task['goal'][:60]}",
                              file=sys.stderr)
                app.close()
                return 2
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                pending = app.runner.resumable()
                if pending:
                    print("resumable tasks:", file=sys.stderr)
                    for task in pending:
                        print(f"  {task['id']}  {task['goal'][:60]}",
                              file=sys.stderr)
                app.close()
                return 2
            handle.thread.join()
            result = handle.result
            print(f"resumed task {args.resume}: "
                  f"{'completed' if result and result.completed else 'not completed'}")
            app.close()
            return 0 if result and result.completed else 1
        pending = app.runner.resumable()
        for task in app.store.list_tasks(30):
            print(f"{task['id']}  {task['status']:<12} {task['goal'][:60]}")
        if pending:
            print("\ninterrupted tasks can be resumed with:")
            for task in pending:
                print(f"  nexus tasks --resume {task['id']}")
        app.close()
        return 0

    if command == "remember":
        app = _make_app()
        memory_id = app.remember(args.text, args.tag or None)
        print(f"stored memory {memory_id}")
        app.close()
        return 0

    if command == "memories":
        app = _make_app()
        stored = app.memories(max(1, args.limit))
        if not stored:
            print("nothing is remembered yet")
        for item in stored:
            print(f"{item['id']}  [{item['kind']}] {item['content']}")
        app.close()
        return 0

    if command == "forget":
        app = _make_app()
        removed = app.forget(args.memory_id)
        app.close()
        if not removed:
            print(f"no memory with id {args.memory_id!r}", file=sys.stderr)
            print("run 'nexus memories' to see the ids", file=sys.stderr)
            return 2
        print(f"forgot {args.memory_id}")
        return 0

    if command == "recall":
        app = _make_app()
        hits = app.recall(args.query)
        for hit in hits:
            print(f"[{hit['kind']}] {hit['content']}")
        if not hits:
            print("nothing remembered matching that")
        app.close()
        return 0

    from nexus.model.adapter import ModelUnavailable

    confirm = _confirmer_for(getattr(args, "allow_dangerous", False))
    # `run`/`plan` describe a task in terms of the user's files, so default the
    # sandbox to the current directory; the GUI and `recall`/`remember` keep
    # using the managed data workspace.
    workspace = getattr(args, "workspace", None)
    if workspace is None and command in {"run", "plan"}:
        workspace = "."
    app = _make_app(workspace=workspace, confirm=confirm)
    if getattr(args, "model", None):
        # A model name the engine does not have is a typo to report, not a
        # traceback; the whole command would otherwise look like a crash.
        try:
            app.set_model(args.model)
        except ModelUnavailable as exc:
            print(f"cannot use model: {exc}", file=sys.stderr)
            app.close()
            return 2
    if getattr(args, "steps", None) is not None:
        # A budget of zero would end the task before the first step, so it is
        # a mistake to report rather than a value to store and act on.
        try:
            app.config.set("agent.max_steps", args.steps)
        except ValueError as exc:
            print(f"cannot use --steps: {exc}", file=sys.stderr)
            app.close()
            return 2

    if command == "plan":
        plan = app.planner().make_plan(args.goal, app.tools.names())
        print(plan.as_text())
        if not plan.ok:
            print(f"\nnote: {plan.error}", file=sys.stderr)
        app.close()
        return 0

    if command == "run":
        def progress(step):
            if not args.json:
                status = "ok" if step.ok else f"failed: {step.error[:80]}"
                print(f"  [{step.index}] {step.tool} - {status}", file=sys.stderr)

        plan = app.plan_for(args.goal)
        if plan is not None and not args.json:
            print(plan.as_text(), file=sys.stderr)
            print(file=sys.stderr)
        result = app.runner.run_sync(args.goal, on_step=progress, plan=plan)
        if args.json:
            print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
        else:
            print()
            if result.summary:
                print(result.summary)
            print(f"\n[status: {result.status}]")
            if result.error:
                print(f"[error: {result.error}]")
            elif not result.completed:
                hint = _explain_failure(result, app)
                if hint:
                    print(f"[why: {hint}]")
        app.close()
        return 0 if result.completed else 1

    print(f"unknown command {command!r}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
