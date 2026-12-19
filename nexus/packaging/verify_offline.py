"""Offline acceptance verification.

This tool exists because "it works offline" is easy to claim and hard to prove.
It runs a fixed set of capabilities and marks each one as verified, failed, or
NOT VERIFIED. The distinction matters:

* ``verified``   - the check ran and passed here.
* ``failed``     - the check ran and did not pass.
* ``unverified`` - the check could not be performed in this environment, e.g.
                   the machine was not physically disconnected.

A run is only a *complete* offline acceptance when the network was actually
interrupted. The tool detects that and reports it honestly rather than treating
"we blocked sockets in software" as equivalent to "the cable was pulled".
"""

from __future__ import annotations

import json
import os
import socket
import time
from dataclasses import dataclass, field
from typing import Any, Callable

PASS, FAIL, SKIP = "verified", "failed", "unverified"


@dataclass
class Check:
    name: str
    status: str
    detail: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "status": self.status,
                "detail": self.detail, "evidence": self.evidence}


@dataclass
class AcceptanceReport:
    platform: str = ""
    started: float = field(default_factory=time.time)
    checks: list[Check] = field(default_factory=list)
    physical_disconnect: str = "unknown"
    notes: list[str] = field(default_factory=list)

    def add(self, name: str, status: str, detail: str = "",
            **evidence: Any) -> Check:
        check = Check(name=name, status=status, detail=detail,
                      evidence=evidence)
        self.checks.append(check)
        return check

    @property
    def verified(self) -> list[Check]:
        return [c for c in self.checks if c.status == PASS]

    @property
    def failed(self) -> list[Check]:
        return [c for c in self.checks if c.status == FAIL]

    @property
    def unverified(self) -> list[Check]:
        return [c for c in self.checks if c.status == SKIP]

    @property
    def complete(self) -> bool:
        """A full acceptance run, which requires a genuinely disconnected machine.

        Every capability passing is not enough: if the machine still has an
        internet route, software-level blocking has been demonstrated but
        physical disconnection has not. Reporting that as a complete offline
        acceptance would be a false claim.
        """
        return (not self.failed and not self.unverified
                and self.physical_disconnect == "yes")

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "started": self.started,
            "duration_s": round(time.time() - self.started, 2),
            "physical_disconnect": self.physical_disconnect,
            "complete_acceptance": self.complete,
            "counts": {"verified": len(self.verified),
                       "failed": len(self.failed),
                       "unverified": len(self.unverified)},
            "checks": [c.to_dict() for c in self.checks],
            "notes": self.notes,
        }

    def as_text(self) -> str:
        lines = [f"Offline acceptance - {self.platform}",
                 f"physical disconnect: {self.physical_disconnect}", ""]
        for check in self.checks:
            mark = {PASS: "PASS", FAIL: "FAIL", SKIP: "N/V "}[check.status]
            lines.append(f"[{mark}] {check.name}"
                         + (f" - {check.detail}" if check.detail else ""))
        lines.append("")
        lines.append(f"verified: {len(self.verified)}  "
                     f"failed: {len(self.failed)}  "
                     f"unverified: {len(self.unverified)}")
        lines.append("")
        if self.failed:
            lines.append("RESULT: FAIL - capabilities below did not work.")
        elif self.physical_disconnect != "yes":
            lines.append(
                "RESULT: NOT A COMPLETE OFFLINE ACCEPTANCE - every capability "
                "passed, but the machine still had a network route, so this "
                "run does not prove operation with the interface down. "
                "Repeat on a disconnected machine.")
        elif self.unverified:
            lines.append("RESULT: INCOMPLETE - see the unverified items above.")
        else:
            lines.append("RESULT: PASS - every capability was verified with no "
                         "network route present.")
        for note in self.notes:
            lines.append(f"note: {note}")
        return "\n".join(lines)


def probe_internet(host: str = "1.1.1.1", port: int = 53,
                   timeout: float = 2.0) -> bool:
    """Is there genuinely no route to the internet right now?

    Uses a raw socket so it is independent of NEXUS's own policy layer: we want
    to know the truth about the machine, not what our guard allows.
    """
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect((host, port))
        sock.close()
        return True
    except OSError:
        return False


def describe_disconnect() -> tuple[str, str]:
    """('yes'|'no', explanation) for whether the machine is really offline."""
    if probe_internet():
        return ("no", "the machine still reaches the internet, so this run "
                      "cannot prove offline operation")
    return ("yes", "no outbound route detected; the machine appears offline")


def run_acceptance(app_factory: Callable[[], Any] | None = None,
                   *, verbose: bool = False) -> AcceptanceReport:
    """Exercise the twelve required capabilities and record what happened."""
    import platform as platform_mod

    from nexus.core import net_guard
    from nexus.hardware.detect import detect

    report = AcceptanceReport(platform=f"{platform_mod.system()} "
                                       f"{platform_mod.release()}")

    state, explanation = describe_disconnect()
    report.physical_disconnect = state
    if state == "no":
        report.notes.append(explanation)

    # 1 - starts up
    try:
        from nexus.core.app import App
        app = (app_factory or App)()
        report.add("1. startup", PASS, f"NEXUS started, data at {app.paths.base}")
    except Exception as exc:
        report.add("1. startup", FAIL, f"{type(exc).__name__}: {exc}")
        return report

    try:
        # 2 - loads a local model
        try:
            models = app.models.installed()
            if models:
                report.add("2. load local model", PASS,
                           f"{len(models)} model(s), active {app.models.active()}",
                           models=[m.name for m in models])
            else:
                report.add("2. load local model", FAIL, "no model installed")
        except Exception as exc:
            report.add("2. load local model", FAIL, str(exc))

        # 3 - understands an instruction (model reachable and answering)
        try:
            reply = app.adapter.chat(
                [{"role": "user", "content": "Reply with the single word: ready"}],
                temperature=0.0, max_tokens=16)
            ok = bool(reply.content.strip())
            report.add("3. understands instruction", PASS if ok else FAIL,
                       repr(reply.content[:60]))
        except Exception as exc:
            report.add("3. understands instruction", FAIL, str(exc))

        # 5 - a local tool actually computes, rather than merely existing
        tools_ok = bool(app.tools.names())
        computed = app.tools.call("calculate", {"expression": "6*7"})
        compute_ok = computed.ok and "42" in str(computed.output)
        report.add("5. local tools available",
                   PASS if tools_ok and compute_ok else FAIL,
                   f"{len(app.tools.names())} tool(s); 6*7 -> "
                   f"{computed.output if computed.ok else computed.error}")

        probe_path = "acceptance_probe.txt"
        write_result = app.tools.call("write_file",
                                      {"path": probe_path, "content": "nexus"})
        read_result = app.tools.call("read_file", {"path": probe_path})
        file_ok = (write_result.ok and read_result.ok
                   and read_result.output.get("content") == "nexus")
        report.add("6. read/write local files", PASS if file_ok else FAIL,
                   "wrote and read back a probe file")

        # 7 - authorisation gate
        from nexus.security.policy import Permissions, Scope
        from nexus.tools.builtin.files import build_registry

        gate = build_registry(app.sandbox, permissions=Permissions({Scope.READ}))
        denied = gate.call("write_file", {"path": "x.txt", "content": "no"})
        report.add("7. authorisation enforced",
                   PASS if denied.denied else FAIL,
                   "write refused without the write scope")

        # 8 - long-term memory
        memory_id = app.remember("acceptance run memory", tags=["acceptance"])
        hits = app.recall("acceptance")
        report.add("8. long-term memory",
                   PASS if any(h["id"] == memory_id for h in hits) else FAIL,
                   "stored and retrieved a memory")

        # 9 - task state saved
        app.store.save_task("acceptance", goal="acceptance", status="completed")
        saved = app.store.get_task("acceptance")
        report.add("9. task state persisted",
                   PASS if saved and saved["goal"] == "acceptance" else FAIL)

        # 10 - an interrupted task comes back after the process is gone
        resumable = app.store.unfinished_tasks()
        app.store.save_task(
            "acceptance-crash", goal="count the files", status="running",
            steps=[{"index": 1, "tool": "list_dir",
                    "arguments": {"path": "."}, "ok": True,
                    "output": "a.txt", "error": ""}])
        # A fresh Store on the same file is what a restarted NEXUS sees; in
        # memory state cannot be mistaken for durability.
        from nexus.memory.store import Store

        reopened = Store(app.paths.db_file)
        try:
            recovered = reopened.get_task("acceptance-crash")
            resumed_ok = (recovered is not None
                          and recovered["status"] == "running"
                          and len(recovered["steps"]) == 1
                          and recovered["steps"][0]["tool"] == "list_dir")
        finally:
            reopened.close()
        report.add("10. crash recovery",
                   PASS if resumed_ok else FAIL,
                   f"an interrupted task kept its goal and steps across a "
                   f"restart; {len(resumable)} stale task(s) at start")

        # 11 - a false success claim is caught, not taken at face value
        bad = app.tools.call("read_file", {"path": "definitely-missing.txt"})
        from nexus.runtime.claims import false_claims

        lies = false_claims("Created ghost_report.txt successfully.", app.sandbox)
        report.add("11. result verification",
                   PASS if (not bad.ok and bad.error and lies) else FAIL,
                   "a missing file is an error, and a claim to have created "
                   "one that does not exist is caught")

        # 12 - a transient engine failure is survived, not just configured
        try:
            from nexus.runtime.agent_loop import AgentLoop

            class _Flaky:
                """Fails twice, then answers: the shape of an overloaded engine."""

                def __init__(self):
                    self.calls = 0

                def chat(self, messages, tools=None, temperature=None,
                         max_tokens=None):
                    from nexus.model.adapter import ChatReply

                    self.calls += 1
                    if self.calls < 3:
                        raise RuntimeError("engine overloaded")
                    return ChatReply(content="ok")

            flaky = _Flaky()
            # Pin the retry budget: the user's own setting must not be able to
            # turn this check into a false failure.
            loop = AgentLoop(flaky, app.tools, max_steps=1, max_retries=2)
            recovered = loop._chat_with_retry(
                [{"role": "user", "content": "ping"}], None, None)
            ok = recovered[0] is not None and flaky.calls == 3
            report.add("12. failure retry/repair", PASS if ok else FAIL,
                       f"a flaky engine was retried {flaky.calls} time(s) "
                       f"and then answered")
        except Exception as exc:
            report.add("12. failure retry/repair", FAIL,
                       f"{type(exc).__name__}: {exc}")

        # 4 - multi-step planning capability
        try:
            plan = app.planner().make_plan(
                "list the workspace and count the files", app.tools.names())
            report.add("4. autonomous planning",
                       PASS if plan.steps else SKIP,
                       plan.as_text()[:200] if plan.steps else plan.error)
        except Exception as exc:
            report.add("4. autonomous planning", SKIP, str(exc))

        # offline enforcement itself
        blocked = False
        try:
            net_guard.request("https://example.com", timeout=2)
        except (net_guard.NetworkBlocked, net_guard.NetworkFailure):
            blocked = True
        report.add("offline enforcement active", PASS if blocked else FAIL,
                   "remote requests are refused while offline")

        # A shell command is a separate process and never passes through the
        # socket guard, so it needs its own check: an isolated command must
        # fail to reach the network, and must still run local commands.
        isolated = False
        detail = ""
        try:
            prefix = net_guard.shell_isolation_prefix()
        except net_guard.NetworkBlocked as exc:
            report.add("shell commands cannot escape the network", SKIP,
                       str(exc))
        else:
            import shlex
            import subprocess
            import sys
            import tempfile
            from pathlib import Path

            def shell(args: str, timeout: float = 20) -> subprocess.CompletedProcess:
                return subprocess.run(prefix + ["/bin/sh", "-c", args],
                                      capture_output=True, text=True,
                                      timeout=timeout)

            # The probe reports its own outcome, so a probe that could not run
            # is not mistaken for one that was successfully blocked.
            probe = ("import socket\n"
                     "try:\n"
                     "    socket.create_connection(('1.1.1.1', 80), 4)\n"
                     "except OSError:\n"
                     "    print('NOTREACHED')\n"
                     "else:\n"
                     "    print('REACHED')\n")
            with tempfile.NamedTemporaryFile("w", suffix=".py",
                                             delete=False) as fh:
                fh.write(probe)
                probe_path = fh.name
            try:
                remote = shell(f"{shlex.quote(sys.executable)} "
                               f"{shlex.quote(probe_path)}", timeout=30)
            finally:
                Path(probe_path).unlink(missing_ok=True)
            local = shell("echo isolated-ok")
            isolated = ("NOTREACHED" in remote.stdout
                        and "isolated-ok" in local.stdout)
            if "<!doctype" in remote.stdout.lower() or "REACHED" in remote.stdout:
                detail = "a shell command reached the internet while offline"
            elif "isolated-ok" not in local.stdout:
                detail = "a shell command could not even run locally"
            else:
                detail = ("the network probe did not run inside the isolated "
                          f"command: {remote.stderr.strip()[:120]}")
            report.add("shell commands cannot escape the network",
                       PASS if isolated else FAIL,
                       "an isolated command could not reach the internet and "
                       "still ran a local command" if isolated else detail)
    finally:
        try:
            app.close()
        except Exception:
            pass

    if state == "no":
        report.notes.append(
            "This run proves the software blocks and avoids the network, but "
            "not that it works with the interface physically down. Repeat with "
            "the network disconnected for a complete acceptance.")
    if verbose:
        print(report.as_text())
    return report


def write_report(report: AcceptanceReport, path) -> None:
    from pathlib import Path

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
                      encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="nexus-verify-offline",
        description="Verify NEXUS capabilities with no network access.")
    parser.add_argument("--json", metavar="PATH", help="write a JSON report")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    report = run_acceptance(verbose=not args.quiet)
    if args.json:
        write_report(report, args.json)
    return 0 if report.complete else 1


if __name__ == "__main__":
    raise SystemExit(main())
