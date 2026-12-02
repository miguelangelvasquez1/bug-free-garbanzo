#!/usr/bin/env bash
# Instala o actualiza el monitor como servicio systemd en Ubuntu (Oracle Cloud).
# Se puede ejecutar las veces que quieras: es idempotente.
set -euo pipefail

DIR="$(cd "$(dirname "$0")/.." && pwd)"
USUARIO="$(id -un)"
cd "$DIR"

echo "==> Paquetes del sistema"
if ! python3 -m venv --help >/dev/null 2>&1 || ! dpkg -s python3-venv >/dev/null 2>&1; then
    sudo apt-get update -qq
    sudo apt-get install -y -qq python3-venv
fi
sudo timedatectl set-timezone America/Bogota || true

echo "==> Entorno de Python"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

[ -f .env ] || { echo "ERROR: falta $DIR/.env"; exit 1; }
chmod 600 .env

echo "==> Pruebas"
.venv/bin/python -m unittest discover -s tests -t . 2>&1 | tail -1

echo "==> ¿La DIAN responde desde este servidor?"
if ! .venv/bin/python -m dian_alerta una-vez; then
    echo "AVISO: la consulta falló desde aquí. Revisa el error arriba antes de confiar en el servicio."
fi

echo "==> Servicio systemd"
sed "s|__DIR__|$DIR|g; s|__USUARIO__|$USUARIO|g" oracle/dian-alerta.service \
    | sudo tee /etc/systemd/system/dian-alerta.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --quiet dian-alerta
sudo systemctl restart dian-alerta
sleep 3
systemctl --no-pager --lines=5 status dian-alerta || true

echo
echo "Listo. Ver en vivo:  journalctl -u dian-alerta -f"
