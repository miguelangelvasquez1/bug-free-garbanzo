"""Avisos: Telegram, llamada opcional (CallMeBot) y sonido en el PC."""
import logging
import sys
import threading
from urllib.parse import quote

import requests

log = logging.getLogger(__name__)


class Telegram:
    def __init__(self, token, chats):
        self.token = token
        self.chats = chats

    @property
    def configurado(self):
        return bool(self.token and self.chats)

    def enviar(self, texto, silencioso=False):
        """Envía a todos los chats. Devuelve True si al menos uno lo recibió."""
        if not self.configurado:
            log.warning("Telegram sin configurar; mensaje no enviado:\n%s", texto)
            return False
        ok = False
        for chat in self.chats:
            for intento in range(3):
                try:
                    r = requests.post(
                        f"https://api.telegram.org/bot{self.token}/sendMessage",
                        json={"chat_id": chat, "text": texto, "parse_mode": "HTML",
                              "disable_web_page_preview": True,
                              "disable_notification": silencioso},
                        timeout=15)
                    if r.status_code == 200:
                        ok = True
                        break
                    log.error("Telegram %s respondió %s: %s", chat, r.status_code, r.text[:200])
                    if r.status_code in (400, 401, 403, 404):
                        break  # error de configuración: no reintentar
                except requests.RequestException as e:
                    log.error("Telegram %s falló (intento %d): %s", chat, intento + 1, e)
        return ok

    def actualizaciones(self):
        r = requests.get(f"https://api.telegram.org/bot{self.token}/getUpdates", timeout=15)
        r.raise_for_status()
        return r.json().get("result", [])


def llamar_callmebot(usuario, texto, en_segundo_plano=False):
    """Llamada de voz por Telegram vía CallMeBot. Hay que autorizar el bot antes (ver README).
    CallMeBot puede tardar hasta 30 s en responder: en el monitor va en segundo plano."""
    if not usuario:
        return
    if en_segundo_plano:
        threading.Thread(target=llamar_callmebot, args=(usuario, texto), daemon=True).start()
        return
    try:
        url = ("https://api.callmebot.com/start.php?source=web"
               f"&user={quote(usuario)}&text={quote(texto)}&lang=es-ES-Standard-A&rpt=2")
        r = requests.get(url, timeout=30)
        log.info("CallMeBot respondió %s", r.status_code)
    except requests.RequestException as e:
        log.error("CallMeBot falló: %s", e)


def sonar_alarma():
    """Pitidos en el PC (solo Windows), en segundo plano para no retrasar nada."""
    if sys.platform != "win32":
        return

    def _sonar():
        import winsound
        for _ in range(3):
            for f in (880, 1320, 880, 1320):
                winsound.Beep(f, 180)

    threading.Thread(target=_sonar, daemon=True).start()
