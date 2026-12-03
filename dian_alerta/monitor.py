"""Bucle de vigilancia: consulta, detecta aperturas y avisa lo antes posible.

La DIAN tarda ~9 s (a veces 50 s) en responder cada consulta. Para mirar más seguido sin
esperar a la respuesta anterior, varias sesiones independientes consultan en hilos,
escalonadas en el tiempo. Todos los resultados pasan por un único lock y se procesan en
orden: un resultado más viejo que el último procesado se descarta.
"""
import html
import logging
import signal
import sys
import threading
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
DIAS_DURACIONES = 30  # historial usado para "suele durar ~X min"


@dataclass
class Abierto:
    tramite: Tramite
    fila: int
    desde: object
    interesa: bool
    ultimo_aviso: float = 0.0
    avisos: int = 0


class Sesion:
    """Una sesión de consulta con su propio cliente (cookies, token) y contador de fallos."""

    def __init__(self, numero, cliente):
        self.numero = numero
        self.cliente = cliente
        self.fallos_seguidos = 0


def mantener_despierto():
    """Evita que Windows suspenda el PC mientras el monitor corre."""
    if sys.platform == "win32":
        import ctypes
        ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
        ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)


def _e(texto):
    return html.escape(str(texto), quote=False)


def _minutos(m):
    return f"{m:.1f}" if m < 1 else f"{m:.0f}"


class Monitor:
    def __init__(self, cfg):
        self.cfg = cfg
        cache = cfg.db.parent / "config_dian.json"
        self.sesiones = [Sesion(i + 1, ClienteDian(cache_config=cache)) for i in range(cfg.sesiones)]
        self.telegram = Telegram(cfg.telegram_token, cfg.telegram_chats)
        self.hist = Historial(cfg.db)
        self.lock = threading.Lock()
        self.parar = threading.Event()
        self.abiertos = {}          # id -> Abierto
        self.ultimo_inicio = None   # monotonic del inicio de la última consulta procesada
        self.pausa_hasta = 0.0      # tras un bloqueo, ninguna sesión consulta hasta entonces
        self.aviso_fallo_enviado = False
        self.ultimo_error_formato = None
        self.rafaga_hasta = 0.0
        self.ultimo_resumen = None  # fecha (Bogotá) del último resumen diario
        self.consultas = 0

    @property
    def cliente(self):
        """Cliente de la primera sesión (atajo para pruebas y diagnósticos)."""
        return self.sesiones[0].cliente

    @cliente.setter
    def cliente(self, valor):
        self.sesiones[0].cliente = valor

    def periodo(self):
        """Segundos entre consultas de UNA sesión, sin azar."""
        efectivo = cadencia.intervalo(cadencia.ahora(), en_rafaga=time.monotonic() < self.rafaga_hasta)
        return cadencia.periodo_sesion(efectivo, len(self.sesiones))

    # --- una consulta ------------------------------------------------------

    def consultar(self, sesion=None):
        """Hace una consulta y procesa el resultado.
        Devuelve None si salió bien (seguir la cadencia normal) o los segundos a esperar tras un fallo."""
        sesion = sesion or self.sesiones[0]
        inicio = time.monotonic()
        try:
            datos = sesion.cliente.consultar_tramites(
                self.cfg.tipo_persona, self.cfg.categoria, self.cfg.tipo_atencion)
            lista = tramites_abiertos(datos)
        except Bloqueado as e:
            with self.lock:
                self.pausa_hasta = time.monotonic() + ESPERA_BLOQUEO
                return self._fallo(sesion, e, ESPERA_BLOQUEO, "La DIAN bloqueó la consulta (403/429 o desafío). "
                                   f"Pauso todas las sesiones {ESPERA_BLOQUEO // 60} min.")
        except FormatoCambiado as e:
            with self.lock:
                if str(e) != self.ultimo_error_formato:
                    self.ultimo_error_formato = str(e)
                    self.telegram.enviar(f"⚠️ <b>La respuesta de la DIAN cambió de formato</b>\n"
                                         f"<code>{_e(e)}</code>\nEl monitor sigue intentando; puede necesitar "
                                         "una actualización.")
                return self._fallo(sesion, e, ESPERA_FORMATO)
        except ErrorDian as e:
            with self.lock:
                return self._fallo(sesion, e, None)

        latencia = sesion.cliente.ultima_latencia
        with self.lock:
            t = cadencia.ahora()  # momento en que llegó la respuesta
            self.consultas += 1
            if self.aviso_fallo_enviado:
                self.telegram.enviar("✅ El monitor se recuperó y vuelve a consultar normalmente.", silencioso=True)
            sesion.fallos_seguidos = 0
            self.aviso_fallo_enviado = False
            self.ultimo_error_formato = None

            vieja = self.ultimo_inicio is not None and inicio < self.ultimo_inicio
            if not vieja:
                self.ultimo_inicio = inicio
                self._procesar(t, lista, latencia)
            self.hist.consulta(t, "ok", len(lista), latencia)
        log.info("[s%d] consulta ok · %d trámite(s) con cupo · %.1f s%s", sesion.numero, len(lista),
                 latencia or 0, " · descartada (llegó después de una más nueva)" if vieja else "")
        return None

    def _fallo(self, sesion, error, espera, mensaje=None):
        """Llamar con el lock tomado."""
        sesion.fallos_seguidos += 1
        log.warning("[s%d] consulta fallida (%d seguidas): %s", sesion.numero, sesion.fallos_seguidos, error)
        self.hist.consulta(cadencia.ahora(), "error", error=f"[s{sesion.numero}] {error}"[:300])
        if isinstance(error, Bloqueado) or sesion.fallos_seguidos >= FALLOS_PARA_REINICIAR_SESION:
            sesion.cliente.reiniciar()
        else:
            sesion.cliente.reiniciar_token()
        # Solo es un problema si TODAS las sesiones están fallando: con una que funcione, hay alertas.
        peor = min(s.fallos_seguidos for s in self.sesiones)
        if peor >= self.cfg.fallos_antes_de_avisar and not self.aviso_fallo_enviado:
            self.aviso_fallo_enviado = True
            self.telegram.enviar(f"⚠️ <b>El monitor lleva {peor} consultas fallidas seguidas</b>\n"
                                 f"Último error: <code>{_e(error)}</code>\n"
                                 f"{_e(mensaje or 'Sigo reintentando.')}\n"
                                 "Mientras tanto no puedo avisarte de citas.")
        if espera is None:  # fallo pasajero: reintento rápido (10, 20, 40… s, máx. 5 min)
            espera = min(10 * 2 ** (sesion.fallos_seguidos - 1), 300)
        return espera

    # --- aperturas y cierres ----------------------------------------------

    def _procesar(self, t, lista, latencia=None):
        actuales = {tr.id: tr for tr in lista}
        nuevos = [tr for tr in lista if tr.id not in self.abiertos]
        interesantes = [tr for tr in nuevos if coincide(tr, self.cfg.ciudades, self.cfg.filtro_tramite)]

        if interesantes:  # avisar ANTES de cualquier otra cosa
            self._alertar(interesantes, t, latencia=latencia)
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

    def _duraciones(self, t):
        try:
            return self.hist.duraciones_tipicas(t - timedelta(days=DIAS_DURACIONES))
        except Exception as e:  # nunca retrasar ni impedir una alerta por esto
            log.warning("No pude calcular duraciones típicas: %s", e)
            return {}

    def _alertar(self, tramites, t, recordatorio=False, latencia=None):
        duraciones = self._duraciones(t)
        # Primero la que suele durar más: es la que de verdad se alcanza a reservar.
        tramites = sorted(tramites, key=lambda tr: -duraciones.get(tr.ciudad, 0.0))
        titulo = "⏰ <b>SIGUEN ABIERTAS</b>" if recordatorio else "🚨 <b>¡CITAS DISPONIBLES EN LA DIAN!</b>"
        lineas = [titulo, ""]
        for tr in tramites:
            dur = duraciones.get(tr.ciudad)
            extra = f" <i>(suele durar ~{_minutos(dur)} min)</i>" if dur is not None else ""
            lineas.append(f"📍 <b>{_e(tr.ciudad_bonita)}</b> — {_e(tr.nombre)}{extra}")
        pie = f"Detectado {t:%H:%M:%S}"
        if latencia:
            pie += f" (la DIAN tardó {latencia:.0f} s en responder)"
        lineas += ["", f"👉 <a href=\"{URL_PORTAL}\">RESERVAR AHORA</a>",
                   "Agendar cita → Persona Natural → Videoatención → Devoluciones"]
        if len(tramites) > 1 and duraciones:
            lineas.append("Empieza por la primera de la lista: es la que suele durar más.")
        lineas.append(f"<i>{pie}.</i>")
        self.telegram.enviar("\n".join(lineas))
        if not recordatorio:
            if self.cfg.sonido_local:
                sonar_alarma()
            ciudades = ", ".join(tr.ciudad_bonita for tr in tramites)
            llamar_callmebot(self.cfg.callmebot_usuario, f"Citas DIAN disponibles en {ciudades}. Reserva ya.",
                             en_segundo_plano=True)

    # --- resumen diario ----------------------------------------------------

    def resumen_diario(self):
        t = cadencia.ahora()
        if t.hour < self.cfg.hora_resumen or self.ultimo_resumen == t.date():
            return
        self.ultimo_resumen = t.date()
        with self.lock:
            consultas, fallos, aperturas = self.hist.resumen_desde(t - timedelta(days=1))
        vigiladas = sum(1 for _, interesa in aperturas if interesa)
        self.telegram.enviar(
            f"☀️ Sigo vigilando: {_e(self.cfg.etiqueta)}\n"
            f"Últimas 24 h: {consultas} consultas ({fallos} fallidas), "
            f"{len(aperturas)} aperturas ({vigiladas} en tus ciudades).",
            silencioso=True)

    # --- bucle -------------------------------------------------------------

    def _esperar_hasta(self, desde, segundos_fijos=None):
        """Duerme hasta `desde + periodo`. El periodo se recalcula cada segundo, así una
        ráfaga que empieza mientras esta sesión duerme la despierta antes."""
        factor = cadencia.azar()
        while not self.parar.is_set():
            periodo = segundos_fijos if segundos_fijos is not None else self.periodo() * factor
            restante = desde + periodo - time.monotonic()
            if restante <= 0:
                return
            self.parar.wait(min(restante, 1.0))

    def _trabajar(self, sesion, retraso):
        """Bucle de una sesión: arranca tras `retraso` s para quedar escalonada con las demás."""
        if self.parar.wait(retraso):
            return
        while not self.parar.is_set():
            pausa = self.pausa_hasta - time.monotonic()
            if pausa > 0:
                self.parar.wait(pausa)
                continue
            inicio = time.monotonic()
            try:
                espera = self.consultar(sesion)
            except Exception:  # un error inesperado no debe matar la sesión en silencio
                log.exception("[s%d] error inesperado", sesion.numero)
                espera = 60
            if espera is None:
                self._esperar_hasta(inicio)          # cadencia medida desde el inicio
            else:
                self._esperar_hasta(time.monotonic(), segundos_fijos=espera)

    def vigilar(self):
        # systemd detiene con SIGTERM: tratarlo como Ctrl+C para despedirse limpio.
        def _terminar(*_):
            raise KeyboardInterrupt
        signal.signal(signal.SIGTERM, _terminar)
        self.hist.cerrar_pendientes()
        log.info("Vigilando con %d sesión(es): %s", len(self.sesiones), self.cfg.etiqueta)
        if not self.telegram.configurado:
            log.warning("Telegram NO está configurado: solo verás avisos en esta consola.")
        self.telegram.enviar(f"▶️ Monitor iniciado ({len(self.sesiones)} sesiones): {_e(self.cfg.etiqueta)}",
                             silencioso=True)
        self.ultimo_resumen = cadencia.ahora().date()  # el mensaje de inicio cuenta como resumen de hoy

        paso = self.periodo() / len(self.sesiones)
        hilos = [threading.Thread(target=self._trabajar, args=(s, i * paso), daemon=True,
                                  name=f"sesion-{s.numero}")
                 for i, s in enumerate(self.sesiones)]
        for h in hilos:
            h.start()
        try:
            while not self.parar.is_set():
                mantener_despierto()
                self.resumen_diario()
                if not any(h.is_alive() for h in hilos):
                    log.error("Todas las sesiones terminaron; salgo para que systemd reinicie.")
                    break
                self.parar.wait(5)
        except KeyboardInterrupt:
            log.info("Detenido por el usuario.")
        finally:
            self.parar.set()
        self.telegram.enviar("⏹️ Monitor detenido.", silencioso=True)
