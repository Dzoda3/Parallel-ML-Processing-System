$ErrorActionPreference = 'Stop'

$KLASTER = "autoskaliranje-klaster"
$TRENIRANJE = "treniranje:latest"
$AUTOSKEJLER = "autoskejler:latest"

Write-Host ""
Write-Host "=== [1/7] Kreiranje klastera: $KLASTER ===" -ForegroundColor Green
kind create cluster --name $KLASTER

Write-Host ""
Write-Host "=== [2/7] Dodavanje Prometheus i Grafana Helm ===" -ForegroundColor Green
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts
helm repo add grafana https://grafana.github.io/helm-charts
helm repo update

Write-Host ""
Write-Host "=== [3/7] Instalacija Prometheusa ===" -ForegroundColor Green
helm install prometheus prometheus-community/prometheus `
  --set server.service.type=NodePort `
  --set server.global.scrape_interval=30s `
  --set server.global.scrape_timeout=10s

Write-Host ""
Write-Host "=== [4/7] Instalacija Grafane ===" -ForegroundColor Green
helm install grafana grafana/grafana `
  --set adminPassword="sifra123" `
  --set persistence.enabled=true `
  --set imageRenderer.enabled=true `
  --set sidecar.dashboards.enabled=true `
  --set sidecar.dashboards.label=grafana_dashboard `
  --set datasources."datasources\.yaml".apiVersion=1 `
  --set datasources."datasources\.yaml".datasources[0].name="Prometheus" `
  --set datasources."datasources\.yaml".datasources[0].type="prometheus" `
  --set datasources."datasources\.yaml".datasources[0].url="http://prometheus-server.default.svc.cluster.local:80" `
  --set datasources."datasources\.yaml".datasources[0].isDefault=true

Write-Host ""
Write-Host "=== Klaster Uspesno Kreiran ==="

Write-Host ""
Write-Host "=== [5/7] Kreiranje Docker Slika ===" -ForegroundColor Green
docker build -t $TRENIRANJE ..\treniranje
docker build -t $AUTOSKEJLER ..\autoskejler

Write-Host ""
Write-Host "=== [6/7] Ucitavanje Docker Slika u Kind ===" -ForegroundColor Green
kind load docker-image $TRENIRANJE --name $KLASTER
kind load docker-image $AUTOSKEJLER --name $KLASTER

Write-Host ""
Write-Host "=== [7/7] Primena Kubernetes Manifesta ===" -ForegroundColor Green
kubectl apply -f ..\kubernetes\grafana.yaml
kubectl apply -f ..\kubernetes\rbac.yaml
kubectl apply -f ..\kubernetes\pytorch_lokalno.yaml
kubectl apply -f https://github.com/kubernetes-sigs/metrics-server/releases/latest/download/components.yaml
kubectl patch deployment metrics-server -n kube-system --type='json' -p='[{"op": "add", "path": "/spec/template/spec/containers/0/args/-", "value": "--kubelet-insecure-tls"}]'
kubectl apply -f ..\kubernetes\hpa.yaml

Write-Host ""
Write-Host "=== Deployment Uspesan ==="