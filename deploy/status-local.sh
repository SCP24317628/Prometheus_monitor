#!/usr/bin/env bash
set -euo pipefail
for name in inference-monitor-local-prometheus inference-monitor-local-grafana; do
  if docker inspect "$name" >/dev/null 2>&1; then
    printf '%-40s %s\n' "$name" "$(docker inspect -f '{{.State.Status}}' "$name")"
  else
    printf '%-40s not created\n' "$name"
  fi
done
printf '\nPrometheus readiness: '
curl -fsS --max-time 3 http://127.0.0.1:9090/-/ready || true
printf 'Grafana health:       '
curl -fsS --max-time 3 http://127.0.0.1:3000/api/health || true
