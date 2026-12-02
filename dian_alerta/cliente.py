"""Cliente de solo lectura para el backend de agendamiento de la DIAN.

El portal (agendamiento.dian.gov.co) es un "C-Media WebPlayer" de ASP.NET. Cada paso
del asistente es un POST a /Player.aspx/ValidadorValidar. Para consultar los trámites
con cupo hacen falta:
  - un token anti-CSRF de un solo uso: se toma de la página y luego rota con la
    cabecera X-token de cada respuesta;
  - la configuración cifrada que devuelve ObtenerConfiguracion (una vez por sesión).

Una sola consulta devuelve los trámites con cupo de TODAS las ciudades.
La reserva está protegida por reCAPTCHA y queda fuera de este programa a propósito.
"""
import json
import logging
import re
import time
from pathlib import Path

import requests

BASE = "https://agendamiento.dian.gov.co"
URL_PORTAL = f"{BASE}/?recurso=CitasDIAN"
RUTA_RECURSOS = "Recursos/CitasDIAN/"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36")
TIMEOUT = 60  # la DIAN a veces tarda 15-35 s por respuesta

PASO_COLAS = "manejadorEncontroColas"
PASO_SIN_COLAS = "manejadorNoEncontroColas"

log = logging.getLogger(__name__)


class ErrorDian(Exception):
    """Fallo pasajero (red, 5xx). Reintentar más tarde."""


class Bloqueado(ErrorDian):
    """403/429 o página de desafío: parar y esperar."""


class FormatoCambiado(ErrorDian):
    """La respuesta ya no se parece a lo conocido. Requiere revisión."""


class ClienteDian:
    def __init__(self, cache_config=None):
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Accept-Language": "es-CO,es;q=0.9"})
        self._token = None
        self._config = None
        self._config_de_cache = False
        self.cache_config = Path(cache_config) if cache_config else None
        self.ultima_latencia = None

    def reiniciar_token(self):
        """Fallo leve: pide un token nuevo pero conserva cookies y configuración."""
        self._token = None

    def reiniciar(self):
        """Descarta la sesión; la próxima consulta empieza de cero."""
        self._token = None
        self._config = None
        self._config_de_cache = False
        self.s.cookies.clear()

    # --- transporte --------------------------------------------------------

    @staticmethod
    def _revisar_estado(resp, que):
        if resp.status_code in (403, 429):
            raise Bloqueado(f"{que}: HTTP {resp.status_code}")
        if resp.status_code >= 500:
            raise ErrorDian(f"{que}: HTTP {resp.status_code}")
        if resp.status_code != 200:
            raise FormatoCambiado(f"{que}: HTTP inesperado {resp.status_code}")

    def _pedir_token(self):
        try:
            resp = self.s.get(URL_PORTAL, timeout=TIMEOUT)
        except requests.RequestException as e:
            raise ErrorDian(f"GET portal: {e}") from e
        self._revisar_estado(resp, "GET portal")
        m = re.search(r'name="anticsrf"[^>]*value="([^"]+)"', resp.text)
        if not m:
            if "captcha" in resp.text.lower() or "cloudflare" in resp.text.lower():
                raise Bloqueado("GET portal: página de desafío en lugar de la aplicación")
            raise FormatoCambiado("GET portal: no se encontró el token anticsrf")
        return m.group(1)

    def _post(self, metodo, payload):
        token = self._token or self._pedir_token()
        self._token = None  # un solo uso
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
            "Origin": BASE,
            "Referer": URL_PORTAL,
            "RequestVerificationToken": token,
            "g-recaptcha-response": "",
        }
        inicio = time.monotonic()
        try:
            resp = self.s.post(f"{BASE}/Player.aspx/{metodo}", headers=headers,
                               data=json.dumps(payload), timeout=TIMEOUT)
        except requests.RequestException as e:
            raise ErrorDian(f"{metodo}: {e}") from e
        if metodo == "ValidadorValidar":
            self.ultima_latencia = time.monotonic() - inicio
        self._revisar_estado(resp, metodo)
        self._token = resp.headers.get("X-token") or None
        try:
            interno = resp.json()["d"]
            return json.loads(interno) if isinstance(interno, str) else interno
        except (ValueError, KeyError, TypeError) as e:
            # Visto en vivo de forma intermitente: se trata como fallo pasajero.
            # Si se repite, el monitor avisa por los fallos seguidos.
            muestra = resp.text[:150].replace("\n", " ")
            raise ErrorDian(f"{metodo}: respuesta no es JSON {{'d': ...}} "
                            f"({resp.headers.get('Content-Type')}, {len(resp.content)} bytes): {muestra!r}") from e

    # --- configuración de la sesión ---------------------------------------

    def _configuracion(self, intentos=3):
        """ObtenerConfiguracion falla a ratos con 'ErrorRecurso: Error setting value to
        "BrochaJson"…' (visto 2026-11-27: a veces 1 de cada 4 sesiones nuevas, a veces todas
        durante horas; el portal en el navegador falla igual). Las sesiones ya abiertas siguen
        funcionando. Se reintenta con sesión limpia y, si no hay forma, se usa la última
        configuración buena guardada en disco."""
        if self._config is not None:
            return self._config
        for intento in range(intentos):
            try:
                config = self._configuracion_una_vez()
                self._config_de_cache = False
                self._guardar_cache(config)
                return config
            except Bloqueado:
                raise
            except ErrorDian:
                if intento == intentos - 1:
                    if self._cargar_cache():
                        return self._config
                    raise
                self.reiniciar()
                time.sleep(1)

    def _guardar_cache(self, config):
        if not self.cache_config:
            return
        try:
            self.cache_config.parent.mkdir(parents=True, exist_ok=True)
            self.cache_config.write_text(json.dumps(config), encoding="utf-8")
        except OSError as e:
            log.warning("No pude guardar la configuración en caché: %s", e)

    def _cargar_cache(self):
        if not self.cache_config or not self.cache_config.exists():
            return False
        try:
            self._config = json.loads(self.cache_config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        self._config_de_cache = True
        self._token = None  # el GET de la página da cookies y token nuevos
        log.info("La DIAN no entregó configuración; uso la última guardada en caché.")
        return True

    def _configuracion_una_vez(self):
        if self._config is None:
            datos = self._post("ObtenerConfiguracion",
                               {"rutaRecurso": RUTA_RECURSOS, "nombreRecurso": ""})
            crudo = datos if isinstance(datos, str) else json.dumps(datos, ensure_ascii=False)
            cifrada = re.search(r'"ConfiguracionServicioRestEncriptado"\s*:\s*"([^"]+)"', crudo)
            if not cifrada:
                raise FormatoCambiado("ObtenerConfiguracion: falta la configuración cifrada")
            fecha = re.search(r'"FechaActualizacion"\s*:\s*"([^"]+)"', crudo)
            self._config = {
                "ConfiguracionServicioRestEncriptado": cifrada.group(1),
                "ControlesGeolocalizacion": [],
                "FormatoCitas": "{cita.codigo}    {cita.fecha}    {cita.Oficina.Nombre}",
                "IdPais": 1,
                "DistanciaMinima": 0,
                "TopOficinasCercanas": 0,
                "FormatoEncabezadoOficina": "",
                "FormatoOficina": "{0}",
                "ModoWebPlayer": True,
                "Archivo": {"Ruta": RUTA_RECURSOS,
                            "FechaActualizacion": fecha.group(1) if fecha else ""},
                "TipoPolitica": 0,
                "ObtenerEspecialidadesVirtuales": False,
                "ObtenerEspecialidadesPresenciales": False,
                "GenerarTurno": False,
            }
        return self._config

    # --- consulta ----------------------------------------------------------

    def consultar_tramites(self, tipo_persona, categoria, tipo_atencion):
        """Respuesta cruda del paso 'colas' (trámites con cupo, todas las ciudades)."""
        cita = {
            "CodigoCita": None,
            "CodigoCitaModificada": None,
            "Cola": {"IdEspecialidad": "0", "Nombre": None},
            "TipoEspecialidad": {
                "IdTipoEspecialidad": int(tipo_atencion),
                "Nombre": "Virtual" if str(tipo_atencion) == "2" else "Presencial",
            },
            "Oficina": {"IdOficina": "001", "Nombre": None, "Latitud": 0, "Longitud": 0},
            "UsuarioCliente": {
                "IdTipoCliente": str(tipo_persona), "IdTipoDocumento": 0,
                "Nombre": None, "Apellido": None, "NumeroDocumento": None,
                "CorreoElectronico": None, "Celular": None, "Telefono": None,
                "Direccion": None, "IdCiudad": 0, "IdEstado": 0,
                "AceptaPoliticaDatos": False,
            },
            "Fecha": "2001-01-01T17:00:00.000Z",
            "Hora": "2001-01-01T17:00:00.000Z",
            "IdAgenda": 0,
            "Estado": {"IdEstado": 0, "Nombre": None},
            "Funcionario": {"NombreAMostrar": None, "Id": None},
            "Archivo": None,
            "CamposAdicionales": None,
            "EsFlujoCitaCreacion": "true",
        }
        payload = {
            "nombre": "ValidadorDatos.CitasWeb",
            "configuracion": self._configuracion(),
            "respuestaBase": {
                "Fuente": "Validador",
                "Encontrado": False,
                "DetalleAdicional": PASO_COLAS,
                "ObjetosEncontrados": [json.dumps(cita), "Nombre", str(tipo_persona),
                                       str(categoria), str(tipo_atencion)],
                "Recurso": "CitasDIAN",
            },
        }
        datos = self._post("ValidadorValidar", payload)
        if not isinstance(datos, dict) or "Encontrado" not in datos:
            raise FormatoCambiado("ValidadorValidar: falta 'Encontrado'")
        return datos
