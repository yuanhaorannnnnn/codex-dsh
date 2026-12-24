#!/usr/bin/env python3
"""Unified CLI router for cross> (Codex Desktop, Antigravity Desktop, DSH Web)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent

TARGET_SCRIPTS = {
    "codex": SCRIPTS_DIR / "codex" / "codex_bridge.py",
    "antigravity": SCRIPTS_DIR / "antigravity" / "bridge.py",
    "dsh": SCRIPTS_DIR / "dsh" / "web_host.py",
}

TARGET_ALIASES = {
    "codex": "codex",
    "codex-desktop": "codex",
    "antigravity": "antigravity",
    "anti": "antigravity",
    "agy": "antigravity",
    "dsh": "dsh",
    "deepseek": "dsh",
}


def detect_caller(env=None) -> str:
    source = os.environ if env is None else env
    dsh_sid = (source.get("DSH_SESSION_ID") or "").strip()
    anti_cid = (source.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
    codex_tid = (source.get("CODEX_THREAD_ID") or "").strip()

    if source.get("DSH_SHELL") == "1" and dsh_sid:
        return "dsh"
    if source.get("ANTIGRAVITY_AGENT") == "1" and anti_cid:
        return "antigravity"
    if codex_tid:
        return "codex"
    if anti_cid:
        return "antigravity"
    if dsh_sid:
        return "dsh"
    return "local"


def resolve_target(name: str) -> str:
    key = (name or "").strip().lower()
    if key in TARGET_ALIASES:
        return TARGET_ALIASES[key]
    raise ValueError(
        f"Unknown target {name!r}; expected one of: codex, antigravity (anti), dsh."
    )


def check_self_delegation(caller: str, target: str, rest_args: list[str]) -> None:
    if caller == "local" or caller != target:
        return
    action = rest_args[0] if rest_args else ""
    if action == "probe":
        return
    if caller == "codex":
        raise ValueError(
            "Refusing self-delegation from Codex Desktop to Codex Desktop; "
            "delegate to antigravity or dsh instead."
        )
    if caller == "antigravity":
        raise ValueError(
            "Refusing self-delegation from Antigravity Desktop to Antigravity Desktop; "
            "delegate to codex or dsh instead."
        )
    if caller == "dsh":
        allowed_dsh_self = {"models", "status", "stop"}
        if action in allowed_dsh_self:
            return
        if action == "start" and "--review-model" in rest_args:
            return
        raise ValueError(
            "Refusing self-delegation from DSH to DSH (except isolated --review-model); "
            "delegate to codex or antigravity instead."
        )


def probe_all(caller: str, include_self: bool = False) -> dict:
    results = {}
    for target, script in TARGET_SCRIPTS.items():
        if not include_self and caller == target:
            results[target] = {"status": "skipped_self"}
            continue
        proc = subprocess.run(
            [sys.executable, "-B", str(script), "probe"],
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
        )
        raw_out = proc.stdout.strip()
        raw_err = proc.stderr.strip()
        if proc.returncode == 0:
            try:
                payload = json.loads(raw_out) if raw_out else {}
            except json.JSONDecodeError:
                payload = {"raw": raw_out}
            results[target] = {"status": "ok", "probe": payload}
        else:
            results[target] = {
                "status": "unavailable",
                "error": raw_err or raw_out or f"exit {proc.returncode}",
            }
    return {"caller": caller, "targets": results}


def usage() -> str:
    return (
        "Usage:\n"
        "  cross_to.py probe [--all]\n"
        "  cross_to.py <codex|antigravity|dsh> <action> [args...]\n\n"
        "Target aliases:\n"
        "  codex, codex-desktop -> Codex Desktop bridge\n"
        "  antigravity, anti    -> Antigravity Desktop bridge\n"
        "  dsh                  -> DSH Web Host bridge\n"
    )


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in ("-h", "--help", "help"):
        sys.stdout.write(usage())
        return 0

    caller = detect_caller()

    if args[0] == "probe":
        include_self = "--all" in args[1:]
        sys.stdout.write(json.dumps(probe_all(caller, include_self=include_self), ensure_ascii=False, indent=2) + "\n")
        return 0

    try:
        target = resolve_target(args[0])
        rest = args[1:]
        if not rest:
            raise ValueError(f"Missing action for target {target!r} (e.g. probe, start, status).")
        check_self_delegation(caller, target, rest)
    except ValueError as exc:
        sys.stderr.write(f"cross-to error: {exc}\n")
        return 2

    script = TARGET_SCRIPTS[target]
    proc = subprocess.run([sys.executable, "-B", str(script), *rest])
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main())
