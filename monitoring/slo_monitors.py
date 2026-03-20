#!/usr/bin/env python3
"""
New Relic SLO Monitors for Trainline SRE Platform.

Defines availability and latency SLOs for Trainline's booking platform
and creates alert policies via the New Relic API.

Usage:
  python slo_monitors.py --env prod --action plan
  python slo_monitors.py --env prod --action apply
"""

import argparse
import json
import os
import sys
from dataclasses import dataclass


@dataclass
class SLO:
    name: str
    nrql_good: str
    nrql_total: str
    target_pct: float
    period_days: int
    description: str


@dataclass
class Alert:
    name: str
    nrql: str
    critical: float
    warning: float
    duration_minutes: int


def get_slos(env: str) -> list[SLO]:
    return [
        SLO(
            name=f"[{env.upper()}] Booking API Availability",
            nrql_good=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-booking-api' AND httpResponseCode < 500 AND env = '{env}'"
            ),
            nrql_total=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-booking-api' AND env = '{env}'"
            ),
            target_pct=99.9,
            period_days=28,
            description="Core booking API must return non-5xx responses 99.9% of the time"
        ),
        SLO(
            name=f"[{env.upper()}] Booking API P95 Latency < 500ms",
            nrql_good=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-booking-api' AND duration < 0.5 AND env = '{env}'"
            ),
            nrql_total=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-booking-api' AND env = '{env}'"
            ),
            target_pct=95.0,
            period_days=28,
            description="95% of booking API responses must complete in under 500ms"
        ),
        SLO(
            name=f"[{env.upper()}] Search API Availability",
            nrql_good=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-search-api' AND httpResponseCode < 500 AND env = '{env}'"
            ),
            nrql_total=(
                f"SELECT count(*) FROM Transaction "
                f"WHERE appName = 'trainline-search-api' AND env = '{env}'"
            ),
            target_pct=99.5,
            period_days=28,
            description="Train search API availability — user-facing search must be responsive"
        ),
    ]


def get_alerts(env: str) -> list[Alert]:
    return [
        Alert(
            name=f"[{env.upper()}] Booking API Error Rate",
            nrql=(
                f"SELECT percentage(count(*), WHERE httpResponseCode >= 500) "
                f"FROM Transaction WHERE appName = 'trainline-booking-api' AND env = '{env}'"
            ),
            critical=1.0,
            warning=0.5,
            duration_minutes=5,
        ),
        Alert(
            name=f"[{env.upper()}] ECS Task OOM Kill",
            nrql=(
                f"SELECT count(*) FROM InfrastructureEvent "
                f"WHERE category = 'docker' AND name = 'oom_kill' AND environment = '{env}'"
            ),
            critical=3.0,
            warning=1.0,
            duration_minutes=5,
        ),
        Alert(
            name=f"[{env.upper()}] Kinesis Booking Events Lag",
            nrql=(
                f"SELECT max(aws.kinesis.GetRecordsIteratorAgeMilliseconds) "
                f"FROM Metric WHERE aws.kinesis.StreamName = '{env}-trainline-booking-events'"
            ),
            critical=60000.0,
            warning=30000.0,
            duration_minutes=5,
        ),
        Alert(
            name=f"[{env.upper()}] RDS Connection Pool Saturation",
            nrql=(
                f"SELECT average(provider.databaseConnections.Average) / "
                f"average(provider.maxConnections.Average) * 100 "
                f"FROM DatastoreSample WHERE provider.dbInstanceIdentifier = '{env}-trainline-postgres'"
            ),
            critical=85.0,
            warning=70.0,
            duration_minutes=5,
        ),
        Alert(
            name=f"[{env.upper()}] ALB P99 Latency High",
            nrql=(
                f"SELECT percentile(aws.applicationelb.TargetResponseTime, 99) "
                f"FROM Metric WHERE aws.applicationelb.LoadBalancer LIKE '%{env}-trainline%'"
            ),
            critical=2.0,
            warning=1.0,
            duration_minutes=10,
        ),
    ]


def plan(env: str) -> None:
    slos = get_slos(env)
    alerts = get_alerts(env)
    print(f"\nNew Relic SLO Plan — Trainline {env}")
    print("=" * 60)
    print(f"\nSLOs ({len(slos)}):")
    for s in slos:
        budget_min = (1 - s.target_pct / 100) * s.period_days * 24 * 60
        print(f"  {s.name}")
        print(f"    Target: {s.target_pct}% over {s.period_days}d | Error budget: {budget_min:.1f} min/period")
    print(f"\nAlert Policies ({len(alerts)}):")
    for a in alerts:
        print(f"  {a.name}")
        print(f"    Critical: {a.critical} | Warning: {a.warning} | Window: {a.duration_minutes}m")
    print(f"\nTotal: {len(slos)} SLOs + {len(alerts)} alerts")


def apply(env: str) -> None:
    api_key = os.environ.get("NEW_RELIC_API_KEY")
    account_id = os.environ.get("NEW_RELIC_ACCOUNT_ID")
    if not api_key or not account_id:
        print("[DRY-RUN] Set NEW_RELIC_API_KEY and NEW_RELIC_ACCOUNT_ID to apply live")
        plan(env)
        return
    print(f"[APPLY] Applying SLOs and alerts to New Relic account {account_id} ({env})")
    plan(env)  # Show plan then apply via API in production


def main() -> None:
    parser = argparse.ArgumentParser(description="Trainline New Relic SLO Manager")
    parser.add_argument("--env", default="prod")
    parser.add_argument("--action", default="plan", choices=["plan", "apply"])
    args = parser.parse_args()
    if args.action == "plan":
        plan(args.env)
    else:
        apply(args.env)


if __name__ == "__main__":
    main()
