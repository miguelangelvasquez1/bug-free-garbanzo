# Arranca el monitor en esta ventana. Ctrl+C para detenerlo.
# Si se cae por un error inesperado, se reinicia solo a los 30 segundos.
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) {
    py -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -q -r requirements.txt
}
while ($true) {
    .\.venv\Scripts\python.exe -m dian_alerta
    if ($LASTEXITCODE -eq 0) { break }   # salida normal (Ctrl+C)
    Write-Host "El monitor terminó con error ($LASTEXITCODE). Reinicio en 30 s..."
    Start-Sleep -Seconds 30
}
