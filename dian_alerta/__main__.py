"""Uso:
    py -m dian_alerta              vigilar sin parar (Ctrl+C para detener)
    py -m dian_alerta una-vez      una sola consulta, muestra lo que hay abierto
    py -m dian_alerta probar       envía un mensaje de prueba a Telegram (y suena la alarma)
    py -m dian_alerta chat-id      muestra el chat_id de quien le escribió al bot
    py -m dian_alerta reporte      aperturas registradas por ciudad, día y hora
"""
import argparse
import logging
import sys
from logging.handlers import RotatingFileHandler

from .analisis import coincide, tramites_abiertos
from .avisos import Telegram, llamar_callmebot, sonar_alarma
from .cliente import ClienteDian
from .config import Config
from .historial import Historial
from .monitor import Monitor


def configurar_logs(cfg):
    cfg.logs.mkdir(parents=True, exist_ok=True)
    formato = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    archivo = RotatingFileHandler(cfg.logs / "monitor.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    consola = logging.StreamHandler(sys.stdout)
    for h in (archivo, consola):
        h.setFormatter(formato)
    logging.basicConfig(level=logging.INFO, handlers=[archivo, consola])
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def main():
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except AttributeError:
            pass

    p = argparse.ArgumentParser(prog="dian_alerta", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("comando", nargs="?", default="vigilar",
                   choices=["vigilar", "una-vez", "probar", "chat-id", "reporte"])
    args = p.parse_args()
    cfg = Config.desde_entorno()
    configurar_logs(cfg)

    if args.comando == "vigilar":
        Monitor(cfg).vigilar()

    elif args.comando == "una-vez":
        print(f"Consultando: {cfg.etiqueta}")
        c = ClienteDian()
        lista = tramites_abiertos(c.consultar_tramites(cfg.tipo_persona, cfg.categoria, cfg.tipo_atencion))
        print(f"Respuesta en {c.ultima_latencia:.1f} s. Trámites con cupo: {len(lista)}")
        for tr in lista:
            marca = "✔ VIGILADO" if coincide(tr, cfg.ciudades, cfg.filtro_tramite) else "  (otra ciudad/trámite)"
            print(f"  {marca}  {tr.ciudad_bonita:12} {tr.nombre}")

    elif args.comando == "probar":
        tg = Telegram(cfg.telegram_token, cfg.telegram_chats)
        ok = tg.enviar(f"🧪 Prueba del monitor DIAN.\nVigilando: {cfg.etiqueta}\n"
                       "Si te llegó este mensaje, las alertas funcionan.")
        print("Telegram:", "enviado ✔" if ok else "FALLÓ ✘ (revisa TELEGRAM_BOT_TOKEN y TELEGRAM_CHAT_IDS en .env)")
        if cfg.sonido_local:
            sonar_alarma()
            print("Sonando la alarma del PC…")
        if cfg.callmebot_usuario:
            llamar_callmebot(cfg.callmebot_usuario, "Prueba del monitor de citas DIAN.")
            print("Llamada de prueba solicitada a CallMeBot.")
        import time
        time.sleep(4)

    elif args.comando == "chat-id":
        if not cfg.telegram_token:
            sys.exit("Primero pon TELEGRAM_BOT_TOKEN en .env")
        vistos = {}
        for u in Telegram(cfg.telegram_token, []).actualizaciones():
            msg = u.get("message") or u.get("channel_post") or {}
            chat = msg.get("chat") or {}
            if chat:
                vistos[chat["id"]] = chat.get("first_name") or chat.get("title") or chat.get("username")
        if not vistos:
            print("No hay mensajes. Abre tu bot en Telegram, envíale /start y vuelve a ejecutar esto.")
        for cid, nombre in vistos.items():
            print(f"chat_id={cid}  ({nombre})")

    elif args.comando == "reporte":
        print(Historial(cfg.db).reporte())


if __name__ == "__main__":
    main()
