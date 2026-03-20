# trainline-aws-sre-platform-poc

AWS SRE platform POC for Trainline's Site Reliability Engineer role — demonstrating SLO/error budget management, incident triage automation, New Relic observability, ELK + Kinesis data pipeline, and Terraform IaC for a FTSE 250 high-traffic rail booking platform (125M+ monthly visits).

## Architecture

```
┌───────────────────────────────────────────────────────────┐
│  GitHub Actions CI/CD                                      │
│  lint → tfsec → terraform plan → ECS deploy → SLO report  │
│  Daily drift detection                                     │
└─────────────────────────┬─────────────────────────────────┘
                          │
┌─────────────────────────▼─────────────────────────────────┐
│  AWS (eu-west-1) — 3 AZs                                  │
│                                                            │
│  ┌─────────────────────────────────────────────────────┐  │
│  │  Private VPC + VPC Flow Logs                         │  │
│  │                                                       │  │
│  │  ALB (access logs → S3, 90-day retention)            │  │
│  │    ↓                                                  │  │
│  │  ECS Fargate (FARGATE 70% + FARGATE_SPOT 30%)        │  │
│  │    booking-api | search-api | consumer-workers        │  │
│  │    ↓                                                  │  │
│  │  RDS PostgreSQL 15 (Multi-AZ, slow query logs)       │  │
│  │  Kinesis booking-events → consumer → SRE metrics     │  │
│  └─────────────────────────────────────────────────────┘  │
│                                                            │
│  CloudWatch Alarms → SNS → PagerDuty / Slack              │
│  Observability: New Relic APM + SLO monitors              │
└────────────────────────────────────────────────────────────┘
```

## Components

| Directory | Description |
|-----------|-------------|
| `terraform/` | VPC (Flow Logs), ECS cluster, ALB, RDS (slow query logging), Kinesis, CloudWatch alarms, SNS |
| `monitoring/` | New Relic SLO definitions (booking API availability, latency) and alert policies |
| `scripts/` | Incident triage automation: correlates CloudWatch alarms, ECS task exits, RDS slow queries, Kinesis lag |
| `.github/workflows/` | CI: lint+tfsec+checkov → terraform plan → ECS force deploy → incident triage check + daily drift |

## Key SRE Patterns

### SLO Management
- **3 SLOs defined as code:** Booking API availability (99.9%), P95 latency (<500ms), Search API availability (99.5%)
- **Error budget burn rate alerts:** Alert when error budget consumption rate is 2x or 6x normal (28-day window)
- **New Relic NRQL-based:** SLOs defined in `monitoring/slo_monitors.py` — apply via New Relic API

### Incident Triage Automation
`scripts/incident_triage.py` generates a structured incident summary by correlating:
- **CloudWatch alarms** (current ALARM state on `env-trainline-*` prefix)
- **ECS stopped tasks** (non-zero exit codes → OOM kills, crashes)
- **RDS slow queries** (CloudWatch log events from postgresql log group, >500ms threshold)
- **Kinesis consumer lag** (`GetRecords.IteratorAgeMilliseconds` max — booking event processing delay)

Output includes severity classification (P1/P2/P3), recommended actions, and runbook links.

### Observability Stack
- **New Relic APM:** Distributed tracing across ECS services, custom SLO dashboards
- **ELK:** Centralised log aggregation from ECS tasks and RDS audit logs
- **InfluxDB + Grafana:** Time-series metrics for business KPIs (booking success rate, API latency percentiles)
- **CloudWatch + SNS:** AWS-native alarm routing to incident.io

### IaC Standards
- **Terraform S3 backend** with DynamoDB state locking
- **tfsec + Checkov** on every PR
- **Daily drift detection** via scheduled GitHub Actions + SNS alert on drift

## Quick Start

```bash
# 1. Authenticate to AWS
aws configure --profile trainline-prod
export AWS_PROFILE=trainline-prod

# 2. Deploy infrastructure
cd terraform/
terraform init
terraform plan -var="env=prod" -var="db_password=<secret>"
terraform apply

# 3. Run incident triage (dry-run against live AWS)
python scripts/incident_triage.py --env prod --full-report

# 4. Check specific component
python scripts/incident_triage.py --env prod --component kinesis
python scripts/incident_triage.py --env prod --component ecs
python scripts/incident_triage.py --env prod --component rds

# 5. Preview SLO plan
python monitoring/slo_monitors.py --env prod --action plan

# 6. Apply SLO monitors to New Relic
export NEW_RELIC_API_KEY=<key>
export NEW_RELIC_ACCOUNT_ID=<id>
python monitoring/slo_monitors.py --env prod --action apply
```

## Tech Stack

- **Cloud:** AWS (ECS Fargate, RDS PostgreSQL, Kinesis, ALB, CloudWatch, SNS)
- **IaC:** Terraform 1.7 (S3 + DynamoDB backend) + tfsec + Checkov
- **Observability:** New Relic APM + SLO monitors + ELK + Grafana + InfluxDB
- **CI/CD:** GitHub Actions with OIDC authentication to AWS
- **Incident Management:** incident.io integration via CloudWatch → SNS
- **Languages:** Python (triage automation, SLO management), HCL (Terraform)
