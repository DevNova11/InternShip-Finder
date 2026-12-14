# Starts the backend (port 8000) in a new window and the frontend (port 5173) here.
$root = $PSScriptRoot
$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "No .venv found. See README > Setup."; exit 1 }
Start-Process -FilePath $py -ArgumentList "-m", "uvicorn", "src.api:app", "--port", "8000" -WorkingDirectory (Join-Path $root "backend")
Set-Location (Join-Path $root "frontend")
if (-not (Test-Path "node_modules")) { npm install }
npm run dev
