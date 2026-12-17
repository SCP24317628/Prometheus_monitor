#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
CONFIG=${CONFIG:-"$ROOT_DIR/config/monitoring.musa-72-80.yml"}
PROM_IMAGE=${PROM_IMAGE:-quay.io/prometheus/prometheus:v3.5.0}
GRAFANA_IMAGE=${GRAFANA_IMAGE:-grafana/grafana:12.1.1}
PUBLIC_HOST=${PUBLIC_HOST:-$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["platform"]["public_host"])' "$CONFIG")}
GRAFANA_PORT=${GRAFANA_PORT:-$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["platform"].get("grafana_port", 3000))' "$CONFIG")}
PROMETHEUS_PORT=${PROMETHEUS_PORT:-$(python3 -c 'import sys,yaml; print(yaml.safe_load(open(sys.argv[1], encoding="utf-8"))["platform"].get("prometheus_port", 9090))' "$CONFIG")}

cd "$ROOT_DIR"
[[ -f "$CONFIG" ]] || { echo "配置文件不存在: $CONFIG" >&2; exit 2; }
command -v docker >/dev/null || { echo "未找到 docker" >&2; exit 2; }

python3 monitorctl.py --config "$CONFIG" render
docker volume create inference-monitor-local-prometheus >/dev/null
docker volume create inference-monitor-local-grafana >/dev/null

docker rm -f inference-monitor-local-prometheus >/dev/null 2>&1 || true
docker run -d \
  --name inference-monitor-local-prometheus \
  --restart unless-stopped \
  --network host \
  -v "$ROOT_DIR/monitoring/generated/prometheus.yml:/etc/prometheus/prometheus.yml:ro" \
  -v "$ROOT_DIR/monitoring/prometheus/rules:/etc/prometheus/rules:ro" \
  -v inference-monitor-local-prometheus:/prometheus \
  "$PROM_IMAGE" \
  --config.file=/etc/prometheus/prometheus.yml \
  --storage.tsdb.path=/prometheus \
  --storage.tsdb.retention.time=7d \
  --web.listen-address=0.0.0.0:9090

docker rm -f inference-monitor-local-grafana >/dev/null 2>&1 || true
docker run -d \
  --name inference-monitor-local-grafana \
  --restart unless-stopped \
  --network host \
  -e GF_SERVER_HTTP_ADDR=0.0.0.0 \
  -e GF_SERVER_HTTP_PORT=3000 \
  -e GF_AUTH_ANONYMOUS_ENABLED=false \
  -v inference-monitor-local-grafana:/var/lib/grafana \
  -v "$ROOT_DIR/monitoring/grafana/provisioning:/etc/grafana/provisioning:ro" \
  -v "$ROOT_DIR/monitoring/grafana/dashboards:/var/lib/grafana/dashboards:ro" \
  "$GRAFANA_IMAGE"

echo
echo "Prometheus: http://${PUBLIC_HOST}:${PROMETHEUS_PORT}"
echo "Grafana:    http://${PUBLIC_HOST}:${GRAFANA_PORT}/d/inference-system-overview/inference-system-overview"
echo "状态检查:   $ROOT_DIR/deploy/status-local.sh"
