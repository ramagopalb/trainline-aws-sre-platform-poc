#!/usr/bin/env python3
"""
Incident Triage Runbook Automation — Trainline SRE Platform.

Correlates AWS CloudWatch alarms, ECS task exit codes, RDS slow queries,
and Kinesis consumer lag into a structured incident summary.

Usage:
  python incident_triage.py --env prod --incident-id INC-001
  python incident_triage.py --env prod --component booking-api
  python incident_triage.py --env prod --full-report
"""

import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from typing import Any


def run_aws(cmd: list[str]) -> tuple[int, Any]:
    try:
        result = subprocess.run(
            ["aws"] + cmd + ["--output", "json"],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0 and result.stdout.strip():
            return 0, json.loads(result.stdout)
        return result.returncode, {"error": result.stderr.strip() or "no output"}
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError) as e:
        return 1, {"error": str(e)}


def get_cloudwatch_alarms(env: str) -> dict:
    """Get current CloudWatch alarm states."""
    rc, data = run_aws([
        "cloudwatch", "describe-alarms",
        "--alarm-name-prefix", f"{env}-trainline",
        "--state-value", "ALARM"
    ])
    if rc != 0:
        return {"status": "unknown", "error": data.get("error"), "alarms": []}

    alarms = data.get("MetricAlarms", [])
    return {
        "status": "alarm" if alarms else "ok",
        "count": len(alarms),
        "alarms": [
            {
                "name": a["AlarmName"],
                "reason": a.get("StateReason", ""),
                "updated": a.get("StateUpdatedTimestamp", "")
            }
            for a in alarms
        ]
    }


def get_ecs_task_failures(env: str, service: str = None) -> dict:
    """Get recently stopped ECS tasks and their exit codes."""
    cluster = f"{env}-trainline-sre"

    list_args = ["ecs", "list-tasks", "--cluster", cluster, "--desired-status", "STOPPED"]
    if service:
        list_args += ["--service-name", service]

    rc, data = run_aws(list_args)
    if rc != 0:
        return {"status": "unknown", "error": data.get("error"), "tasks": []}

    task_arns = data.get("taskArns", [])[:10]
    if not task_arns:
        return {"status": "ok", "tasks": [], "message": "No recently stopped tasks"}

    rc, detail = run_aws(["ecs", "describe-tasks", "--cluster", cluster, "--tasks"] + task_arns)
    if rc != 0:
        return {"status": "unknown", "error": detail.get("error")}

    failures = []
    for task in detail.get("tasks", []):
        stopped_reason = task.get("stoppedReason", "")
        for container in task.get("containers", []):
            exit_code = container.get("exitCode")
            if exit_code and exit_code != 0:
                failures.append({
                    "task_arn": task["taskArn"].split("/")[-1],
                    "container": container["name"],
                    "exit_code": exit_code,
                    "reason": container.get("reason", stopped_reason),
                    "stopped_at": task.get("stoppedAt", "")
                })

    return {
        "status": "degraded" if failures else "ok",
        "failures": failures,
        "total_stopped": len(task_arns)
    }


def get_rds_slow_queries(env: str) -> dict:
    """
    Get RDS slow query log events from CloudWatch.
    Trainline logs queries taking >500ms (configured in parameter group).
    """
    log_group = f"/aws/rds/instance/{env}-trainline-postgres/postgresql"
    start_time = int((datetime.now(timezone.utc) - timedelta(hours=1)).timestamp() * 1000)

    rc, data = run_aws([
        "logs", "filter-log-events",
        "--log-group-name", log_group,
        "--filter-pattern", "duration",
        "--start-time", str(start_time),
        "--limit", "20"
    ])
    if rc != 0:
        return {"status": "unknown", "error": data.get("error"), "slow_queries": []}

    events = data.get("events", [])
    slow_queries = [
        {
            "timestamp": datetime.fromtimestamp(e["timestamp"] / 1000, timezone.utc).isoformat(),
            "message": e["message"][:200]
        }
        for e in events
    ]

    return {
        "status": "degraded" if len(slow_queries) > 5 else "ok",
        "count_last_hour": len(slow_queries),
        "slow_queries": slow_queries[:5]  # Show top 5
    }


def get_kinesis_lag(env: str) -> dict:
    """Get Kinesis shard iterator age (consumer lag indicator)."""
    stream = f"{env}-trainline-booking-events"
    rc, data = run_aws([
        "cloudwatch", "get-metric-statistics",
        "--namespace", "AWS/Kinesis",
        "--metric-name", "GetRecords.IteratorAgeMilliseconds",
        "--dimensions", f"Name=StreamName,Value={stream}",
        "--start-time", (datetime.now(timezone.utc) - timedelta(minutes=15)).isoformat(),
        "--end-time", datetime.now(timezone.utc).isoformat(),
        "--period", "60",
        "--statistics", "Maximum"
    ])
    if rc != 0:
        return {"status": "unknown", "stream": stream, "error": data.get("error")}

    datapoints = data.get("Datapoints", [])
    if not datapoints:
        return {"status": "ok", "stream": stream, "lag_ms": 0, "message": "No data"}

    max_lag = max(d["Maximum"] for d in datapoints)
    status = "critical" if max_lag > 60000 else "warning" if max_lag > 30000 else "ok"

    return {
        "status": status,
        "stream": stream,
        "max_lag_ms": max_lag,
        "max_lag_seconds": max_lag / 1000,
        "threshold_critical_ms": 60000
    }


def generate_incident_summary(env: str, incident_id: str = None) -> dict:
    """
    Generate a structured incident summary correlating all signal sources.
    Format aligned to incident.io runbook integration.
    """
    timestamp = datetime.now(timezone.utc).isoformat()

    print(f"[{timestamp}] Gathering incident data for env={env}...")

    alarms = get_cloudwatch_alarms(env)
    ecs_tasks = get_ecs_task_failures(env)
    slow_queries = get_rds_slow_queries(env)
    kinesis_lag = get_kinesis_lag(env)

    # Aggregate severity
    critical_signals = []
    if alarms.get("status") == "alarm":
        critical_signals.extend([f"CloudWatch alarm: {a['name']}" for a in alarms.get("alarms", [])])
    if ecs_tasks.get("status") == "degraded":
        critical_signals.append(f"ECS task failures: {len(ecs_tasks.get('failures', []))} containers exited non-zero")
    if kinesis_lag.get("status") == "critical":
        critical_signals.append(f"Kinesis lag: {kinesis_lag.get('max_lag_seconds', 0):.1f}s (threshold: 60s)")

    severity = "P1" if len(critical_signals) >= 2 else "P2" if critical_signals else "P3"

    summary = {
        "incident_id": incident_id or f"INC-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M')}",
        "environment": env,
        "timestamp": timestamp,
        "severity": severity,
        "critical_signals": critical_signals,
        "components": {
            "cloudwatch_alarms": alarms,
            "ecs_task_failures": ecs_tasks,
            "rds_slow_queries": slow_queries,
            "kinesis_lag": kinesis_lag,
        },
        "recommended_actions": _get_recommended_actions(alarms, ecs_tasks, slow_queries, kinesis_lag),
        "runbook_links": {
            "ecs_task_restart": "https://runbooks.trainline.internal/sre/ecs-task-restart",
            "rds_slow_queries": "https://runbooks.trainline.internal/sre/rds-investigation",
            "kinesis_lag": "https://runbooks.trainline.internal/sre/kinesis-consumer-lag",
        }
    }

    return summary


def _get_recommended_actions(alarms: dict, ecs: dict, rds: dict, kinesis: dict) -> list[str]:
    actions = []
    if alarms.get("status") == "alarm":
        actions.append("Check New Relic APM for error rate spike on affected service")
        actions.append("Review ECS service events: aws ecs describe-services --cluster prod-trainline-sre")
    if ecs.get("failures"):
        actions.append("Inspect failed containers: aws ecs describe-tasks --cluster prod-trainline-sre --tasks <task-arn>")
        actions.append("Check CloudWatch ECS logs for OOM kill or application panic")
    if rds.get("count_last_hour", 0) > 5:
        actions.append("Review RDS Performance Insights for top wait events and slow queries")
        actions.append("Check for missing indexes or N+1 query patterns in application logs")
    if kinesis.get("status") in ("warning", "critical"):
        actions.append(f"Kinesis lag: {kinesis.get('max_lag_seconds', 0):.1f}s — scale consumer ECS task count")
        actions.append("Verify Kinesis stream shard count is sufficient for current throughput")
    if not actions:
        actions.append("All systems nominal — check external dependencies (payment providers, rail APIs)")
    return actions


def main() -> None:
    parser = argparse.ArgumentParser(description="Trainline Incident Triage")
    parser.add_argument("--env", default="prod")
    parser.add_argument("--incident-id")
    parser.add_argument("--component")
    parser.add_argument("--full-report", action="store_true")
    args = parser.parse_args()

    if args.full_report or not args.component:
        result = generate_incident_summary(args.env, args.incident_id)
    elif args.component == "ecs":
        result = get_ecs_task_failures(args.env)
    elif args.component == "rds":
        result = get_rds_slow_queries(args.env)
    elif args.component == "kinesis":
        result = get_kinesis_lag(args.env)
    elif args.component == "alarms":
        result = get_cloudwatch_alarms(args.env)
    else:
        parser.print_help()
        sys.exit(1)

    print(json.dumps(result, indent=2, default=str))

    severity = result.get("severity", "P3")
    if severity == "P1":
        sys.exit(2)
    elif severity == "P2":
        sys.exit(1)


if __name__ == "__main__":
    main()
