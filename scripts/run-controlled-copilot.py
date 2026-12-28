#!/usr/bin/env python3
import argparse
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from aibm.controlled_cli import (
    AIBMAPIError,
    AIBMClient,
    LauncherConfig,
    deadline_supervisor,
    heartbeat_supervisor,
    privacy_safe_cli_environment,
    stop_managed_process,
)


def decimal_argument(value: str) -> Decimal:
    result = Decimal(value)
    if not result.is_finite() or result <= 0:
        raise argparse.ArgumentTypeError("must be a finite credit amount greater than zero")
    return result


def allocation_deadline(
    authorization: dict[str, object],
    *,
    max_duration_minutes: int,
) -> float:
    value = authorization.get("hard_expires_at")
    if not isinstance(value, str):
        raise ValueError("AIBM did not provide the allocation's fixed deadline")
    try:
        expiry = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("AIBM returned an invalid allocation deadline") from exc
    if expiry.tzinfo is None or expiry.utcoffset() is None:
        raise ValueError("AIBM returned an allocation deadline without a timezone")
    remaining = (expiry.astimezone(UTC) - datetime.now(UTC)).total_seconds()
    if remaining <= 0 or remaining > max_duration_minutes * 60 + 60:
        raise ValueError("AIBM returned an invalid or expired allocation")
    return time.monotonic() + remaining


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run one Copilot CLI process under an AIBM allocation."
    )
    parser.add_argument("prompt")
    parser.add_argument("--agent-id", default=os.environ.get("AIBM_AGENT_ID", "copilot-cli"))
    parser.add_argument("--project-key", default=os.environ.get("AIBM_PROJECT_KEY"))
    parser.add_argument("--requested-credits", type=decimal_argument, default=Decimal("10"))
    parser.add_argument(
        "--reported-credits",
        type=Decimal,
        help=(
            "Optional operator-reported estimate; CLI telemetry does not provide "
            "a verified credit total."
        ),
    )
    parser.add_argument("--max-duration-minutes", type=int, default=45)
    parser.add_argument("--heartbeat-seconds", type=float, default=30)
    parser.add_argument("--copilot-executable", default=os.environ.get("COPILOT_CLI", "copilot"))
    parser.add_argument("--base-url", default=os.environ.get("AIBM_URL", "http://127.0.0.1:8080"))
    parser.add_argument("--purpose", default="controlled Copilot CLI run")
    parser.add_argument("--allow-tool", action="append", default=[], dest="allow_tools")
    args = parser.parse_args()

    agent_token = os.environ.get("AIBM_API_AGENT_TOKEN")
    if not agent_token:
        parser.error("AIBM_API_AGENT_TOKEN is required")
    if args.max_duration_minutes < 1 or args.max_duration_minutes > 1440:
        parser.error("--max-duration-minutes must be between 1 and 1440")
    if args.heartbeat_seconds < 1:
        parser.error("--heartbeat-seconds must be at least 1")
    if args.reported_credits is not None and (
        args.reported_credits < 0 or not args.reported_credits.is_finite()
    ):
        parser.error("--reported-credits must be a finite non-negative Decimal")

    config = LauncherConfig(
        base_url=args.base_url,
        agent_token=agent_token,
        agent_id=args.agent_id,
        project_key=args.project_key,
        requested_credits=args.requested_credits,
        max_duration_minutes=args.max_duration_minutes,
        heartbeat_seconds=args.heartbeat_seconds,
        copilot_executable=args.copilot_executable,
    )
    client = AIBMClient(args.base_url, agent_token)
    idempotency_key = str(uuid4())
    try:
        authorization = client.authorize(
            config,
            purpose=args.purpose,
            idempotency_key=idempotency_key,
        )
    except AIBMAPIError as exc:
        print(f"AIBM authorization failed: {exc}", file=sys.stderr)
        return 1
    if not authorization.get("authorized"):
        print(
            f"AIBM denied authorization: {authorization.get('reason_code', 'UNKNOWN')}",
            file=sys.stderr,
        )
        return 1
    allocation_id = authorization.get("allocation_id")
    if not isinstance(allocation_id, str) or not allocation_id:
        print("AIBM returned an invalid authorization response", file=sys.stderr)
        return 1
    try:
        hard_deadline = allocation_deadline(
            authorization,
            max_duration_minutes=config.max_duration_minutes,
        )
    except ValueError as exc:
        print(f"Controlled CLI refused to start: {exc}", file=sys.stderr)
        try:
            client.complete(
                config,
                allocation_id=allocation_id,
                reported_credits=None,
            )
        except AIBMAPIError:
            print("Could not close the invalid allocation.", file=sys.stderr)
        return 1

    cli_args = [args.copilot_executable, "-p", args.prompt]
    for tool in args.allow_tools:
        cli_args.append(f"--allow-tool={tool}")

    stop_event = threading.Event()
    try:
        process = subprocess.Popen(
            cli_args,
            env=privacy_safe_cli_environment(allocation_id=allocation_id),
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
    except (FileNotFoundError, PermissionError, OSError) as exc:
        print(f"Could not start Copilot CLI: {exc}", file=sys.stderr)
        try:
            client.complete(
                config,
                allocation_id=allocation_id,
                reported_credits=None,
            )
        except AIBMAPIError:
            print("Could not close the unused allocation.", file=sys.stderr)
        return 127

    safety_stop = threading.Event()
    deadline = threading.Thread(
        target=deadline_supervisor,
        args=(process, stop_event, hard_deadline, safety_stop),
        name="aibm-allocation-deadline",
        daemon=True,
    )
    deadline.start()
    supervisor = threading.Thread(
        target=heartbeat_supervisor,
        args=(client, config, allocation_id, process, stop_event, safety_stop),
        name="aibm-allocation-heartbeat",
        daemon=True,
    )
    supervisor.start()
    try:
        exit_code = process.wait()
    except KeyboardInterrupt:
        print("Stopping the controlled Copilot CLI process.", file=sys.stderr)
        stop_managed_process(process)
        exit_code = 130
    finally:
        stop_event.set()
        if process.poll() is None:
            stop_managed_process(process)
        supervisor.join(timeout=20)
        deadline.join(timeout=2)
    if safety_stop.is_set():
        print("Controlled CLI process was stopped for a safety failure.", file=sys.stderr)
    if safety_stop.is_set() and exit_code == 0:
        exit_code = 143
    print(
        "Credit-based auto-stop is unavailable: CLI telemetry does not provide a verified "
        "per-run credit amount.",
        file=sys.stderr,
    )
    try:
        client.complete(
            config,
            allocation_id=allocation_id,
            reported_credits=args.reported_credits,
        )
    except AIBMAPIError as exc:
        print(f"Could not complete AIBM allocation: {exc}", file=sys.stderr)
        if exit_code == 0:
            return 1
    return exit_code if exit_code >= 0 else 143


if __name__ == "__main__":
    raise SystemExit(main())
