# RepoMind — Docker startup script (Windows PowerShell)

Write-Host "RepoMind — Starting Docker Compose stack..." -ForegroundColor Cyan

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example" -ForegroundColor Yellow
}

$dockerRunning = docker info 2>$null
if (-not $?) {
    Write-Host "ERROR: Docker is not running. Start Docker Desktop first." -ForegroundColor Red
    exit 1
}

docker compose up --build -d

if ($?) {
    Write-Host ""
    Write-Host "RepoMind is starting up. Wait ~30 seconds, then open:" -ForegroundColor Green
    Write-Host "  Dashboard:  http://localhost:3000"
    Write-Host "  API Docs:   http://localhost:8000/docs"
    Write-Host "  Health:     http://localhost:8000/health"
    Write-Host ""
    Write-Host "View logs: docker compose logs -f"
} else {
    Write-Host "Failed to start. Check: docker compose logs" -ForegroundColor Red
}
