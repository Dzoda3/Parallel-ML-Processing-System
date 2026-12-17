Write-Host "=== [1/2] Brisanje Docker slika ===" -ForegroundColor Green
docker system prune -a --volumes

Write-Host "=== [2/2] Brisanje Kind klastera ===" -ForegroundColor Green
kind delete cluster --name autoskaliranje-klaster

Write-Host ""
Write-Host "=== USPESNO BRISANJE ==="