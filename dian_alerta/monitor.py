"""Bucle de vigilancia: consulta, detecta aperturas y avisa lo antes posible."""
import html
import logging
import signal
import sys
import time
from dataclasses import dataclass
from datetime import timedelta

from . import cadencia
from .analisis import Tramite, coincide, tramites_abiertos
from .avisos import Telegram, llamar_callmebot, sonar_alarma
from .cliente import URL_PORTAL, Bloqueado, ClienteDian, ErrorDian, FormatoCambiado
from .historial import Historial

log = logging.getLogger(__name__)

ESPERA_BLOQUEO = 15 * 60
ESPERA_FORMATO = 60
# Abrir sesión nueva a veces es imposible por horas (error 'BrochaJson' de la DIAN),
# así que la sesión se conserva y solo se descarta tras varios fallos seguidos.
FALLOS_PARA_REINICIAR_SESION = 3


@dataclass
class Abierto:
    tramite: Tramite
    fila: int
    desde: object
    interesa: bool
    ultimo_aviso: float = 0.0
    avisos: int = 0


def mantener_despierto():
    """Evita que Windows suspenda el PC mientras el monitor corre."""
    if sys.platform == "win32":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def _e(texto):
    return html.escape(str(texto), quote=False)


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cliente = ClienteDian(cache_config=cfg.db.parent / "config_dian.json")
        self.telegram = Telegram(cfg.telegram_token, cfg.telegram_chats)
        self.hist = Historial(cfg.db)
        self.abiertos = {}          # id -> Abierto
        self.fallos_seguidos = 0
        self.aviso_fallo_enviado = False
        self.ultimo_error_formato = None
        self.rafaga_hasta = 0.0
        self.ultimo_resumen = None  # fecha (Bogotá) del último resumen diario
        self.consultas = 0

    # --- una consulta ------------------------------------------------------

    def consultar(self):
        """Hace una consulta y procesa el resultado. Devuelve segundos a esperar."""
        t = cadencia.ahora()
        try:
            datos = self.cliente.consultar_tramites(
                self.cfg.tipo_persona, self.cfg.categoria, self.cfg.tipo_atencion)
            lista = tramites_abiertos(datos)
        except Bloqueado as e:
            return self._fallo(t, e, ESPERA_BLOQUEO, "La DIAN bloqueó la consulta (403/429 o desafío). "
                               f"Espero {ESPERA_BLOQUEO // 60} min.")
        except FormatoCambiado as e:
            if str(e) != self.ultimo_error_formato:
                self.ultimo_error_formato = str(e)
                self.telegram.enviar(f"⚠️ <b>La respuesta de la DIAN cambió de formato</b>\n"
                                     f"<code>{_e(e)}</code>\nEl monitor sigue intentando; puede necesitar "
                                     "una actualización.")
            return self._fallo(t, e, ESPERA_FORMATO)
        except ErrorDian as e:
            return self._fallo(t, e, None)

        self.consultas += 1
        latencia = self.cliente.ultima_latencia
        if self.aviso_fallo_enviado:
            self.telegram.enviar("✅ El monitor se recuperó y vuelve a consultar normalmente.", silencioso=True)
        self.fallos_seguidos = 0
        self.aviso_fallo_enviado = False
        self.ultimo_error_formato = None

        self._procesar(t, lista)
        self.hist.consulta(t, "ok", len(lista), latencia)
        log.info("consulta ok · %d trámite(s) con cupo · %.1f s", len(lista), latencia or 0)
        return cadencia.intervalo(t, en_rafaga=time.monotonic() < self.rafaga_hasta)

    def _fallo(self, t, error, espera, mensaje=None):
        self.fallos_seguidos += 1
        log.warning("consulta fallida (%d seguidas): %s", self.fallos_seguidos, error)
        self.hist.consulta(t, "error", error=str(error)[:300])
        if isinstance(error, Bloqueado) or self.fallos_seguidos >= FALLOS_PARA_REINICIAR_SESION:
            self.cliente.reiniciar()
        else:
            self.cliente.reiniciar_token()
        if self.fallos_seguidos >= self.cfg.fallos_antes_de_avisar and not self.aviso_fallo_enviado:
            self.aviso_fallo_enviado = True
            self.telegram.enviar(f"⚠️ <b>El monitor lleva {self.fallos_seguidos} consultas fallidas</b>\n"
                                 f"Último error: <code>{_e(error)}</code>\n"
                                 f"{_e(mensaje or 'Sigo reintentando.')}\n"
                                 "Mientras tanto no puedo avisarte de citas.")
        if espera is None:  # fallo pasajero: reintento rápido (10, 20, 40… s, máx. 5 min)
            espera = min(10 * 2 ** (self.fallos_seguidos - 1), 300)
        return espera

    # --- aperturas y cierres ----------------------------------------------

    def _procesar(self, t, lista):
        actuales = {tr.id: tr for tr in lista}
        nuevos = [tr for tr in lista if tr.id not in self.abiertos]
        interesantes = [tr for tr in nuevos if coincide(tr, self.cfg.ciudades, self.cfg.filtro_tramite)]

        if interesantes:  # avisar ANTES de cualquier otra cosa
            self._alertar(interesantes, t)
        if nuevos:
            self.rafaga_hasta = time.monotonic() + cadencia.DURACION_RAFAGA
            for tr in nuevos:
                interesa = tr in interesantes
                log.info("ABRIÓ %s · %s%s", tr.ciudad_bonita, tr.nombre, "" if interesa else " (no vigilado)")
                fila = self.hist.abrir(t, tr, interesa)
                self.abiertos[tr.id] = Abierto(tr, fila, t, interesa,
                                               ultimo_aviso=time.monotonic() if interesa else 0.0,
                                               avisos=1 if interesa else 0)

        # Siguen abiertos: recordar cada cierto tiempo.
        recordar = [a for i, a in self.abiertos.items()
                    if i in actuales and a.interesa and a.avisos <= self.cfg.max_realertas
                    and time.monotonic() - a.ultimo_aviso >= self.cfg.realerta_seg]
        if recordar:
            self._alertar([a.tramite for a in recordar], t, recordatorio=True)
            for a in recordar:
                a.ultimo_aviso = time.monotonic()
                a.avisos += 1

        # Cerrados.
        for i in [i for i in self.abiertos if i not in actuales]:
            a = self.abiertos.pop(i)
            self.hist.cerrar(a.fila, t)
            minutos = (t - a.desde).total_seconds() / 60
            log.info("CERRÓ %s · %s · duró %.1f min", a.tramite.ciudad_bonita, a.tramite.nombre, minutos)
            if a.interesa:
                self.telegram.enviar(f"🔒 Se cerró {_e(a.tramite.ciudad_bonita)} "
                                     f"(estuvo abierto ~{minutos:.1f} min).", silencioso=True)

    def _alertar(self, tramites, t, recordatorio=False):
        titulo = "⏰ <b>SIGUEN ABIERTAS</b>" if recordatorio else "🚨 <b>¡CITAS DISPONIBLES EN LA DIAN!</b>"
        lineas = [titulo, ""]
        for tr in tramites:
            lineas.append(f"📍 <b>{_e(tr.ciudad_bonita)}</b> — {_e(tr.nombre)}")
        lineas += ["", f"👉 <a href=\"{URL_PORTAL}\">RESERVAR AHORA</a>",
                   "Agendar cita → Persona Natural → Videoatención → Devoluciones",
                   f"<i>Detectado {t:%H:%M:%S}. Suelen durar ~1 minuto.</i>"]
        self.telegram.enviar("\n".join(lineas))
        if not recordatorio:
            if self.cfg.sonido_local:
                sonar_alarma()
            ciudades = ", ".join(sorted({tr.ciudad_bonita for tr in tramites}))
            llamar_callmebot(self.cfg.callmebot_usuario, f"Citas DIAN disponibles en {ciudades}. Reserva ya.")

    # --- resumen diario ----------------------------------------------------

    def resumen_diario(self):
        t = cadencia.ahora()
        if t.hour < self.cfg.hora_resumen or self.ultimo_resumen == t.date():
            return
        self.ultimo_resumen = t.date()
        consultas, fallos, aperturas = self.hist.resumen_desde(t - timedelta(days=1))
        vigiladas = sum(1 for _, interesa in aperturas if interesa)
        self.telegram.enviar(
            f"☀️ Sigo vigilando: {_e(self.cfg.etiqueta)}\n"
            f"Últimas 24 h: {consultas} consultas ({fallos} fallidas), "
            f"{len(aperturas)} aperturas ({vigiladas} en tus ciudades).",
            silencioso=True)

    # --- bucle -------------------------------------------------------------

    def vigilar(self):
        # systemd detiene con SIGTERM: tratarlo como Ctrl+C para despedirse limpio.
        def _terminar(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, _terminar)
        self.hist.cerrar_pendientes()
        log.info("Vigilando: %s", self.cfg.etiqueta)
        if not self.telegram.configurado:
            log.warning("Telegram NO está configurado: solo verás avisos en esta consola.")
        self.telegram.enviar(f"▶️ Monitor iniciado: {_e(self.cfg.etiqueta)}", silencioso=True)
        self.ultimo_resumen = cadencia.ahora().date()  # el mensaje de inicio cuenta como resumen de hoy
        try:
            while True:
                mantener_despierto()
                espera = self.consultar()
                self.resumen_diario()
                time.sleep(espera)
        except KeyboardInterrupt:
            log.info("Detenido por el usuario.")
            self.telegram.enviar("⏹️ Monitor detenido.", silencioso=True)
