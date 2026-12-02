# Sube el proyecto (y tu .env) al servidor Ubuntu e instala o actualiza el servicio.
# Uso (Google Cloud):  .\desplegar.ps1 -Ip 34.x.x.x
#      (otro servidor): .\desplegar.ps1 -Ip 1.2.3.4 -Llave C:\ruta\a\tu.key -Usuario ubuntu
param(
    [Parameter(Mandatory = $true)] [string]$Ip,
    [string]$Llave = "$HOME\.ssh\gcp_dian",
    [string]$Usuario = "dian"
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Invoke-Paso($descripcion, [scriptblock]$bloque) {
    Write-Host "==> $descripcion"
    & $bloque
    if ($LASTEXITCODE -ne 0) { throw "Falló: $descripcion (código $LASTEXITCODE)" }
}

if (-not (Test-Path $Llave)) { throw "No encuentro la llave SSH en $Llave (usa -Llave)." }
if (-not (Test-Path .env)) { throw "Falta el archivo .env" }

# OpenSSH de Windows rechaza llaves que otros usuarios pueden leer.
icacls $Llave /inheritance:r | Out-Null
icacls $Llave /grant:r "$($env:USERNAME):(R)" | Out-Null

$paquete = Join-Path $env:TEMP "citas_dian.tgz"
$destino = "$Usuario@$Ip"
$ssh = @("-i", $Llave, "-o", "StrictHostKeyChecking=accept-new")

Invoke-Paso "Empaquetando" {
    # tar de Windows a propósito: el de Git interpreta "C:" como un host remoto.
    & "$env:SystemRoot\System32\tar.exe" -czf $paquete --exclude=__pycache__ `
        dian_alerta tests oracle requirements.txt README.md .env.example
}
Invoke-Paso "Subiendo archivos" { scp @ssh $paquete .env "${destino}:/tmp/" }
Invoke-Paso "Instalando en el servidor" {
    ssh @ssh $destino ("mkdir -p ~/citas_dian && tar -xzf /tmp/citas_dian.tgz -C ~/citas_dian " +
        "&& install -m 600 /tmp/.env ~/citas_dian/.env && rm -f /tmp/.env /tmp/citas_dian.tgz " +
        "&& bash ~/citas_dian/oracle/instalar.sh")
}
Remove-Item $paquete -ErrorAction SilentlyContinue
Write-Host ""
Write-Host "Desplegado. Recuerda detener el monitor del PC (Ctrl+C) para no recibir alertas dobles."
