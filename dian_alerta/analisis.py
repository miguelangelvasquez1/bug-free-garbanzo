"""Convierte la respuesta cruda de la DIAN en una lista de trámites abiertos."""
import html
import re
import unicodedata
from dataclasses import dataclass

from .cliente import PASO_COLAS, PASO_SIN_COLAS, FormatoCambiado


@dataclass(frozen=True)
class Tramite:
    id: str
    nombre: str
    ciudad: str  # normalizada ("bogota", "medellin"...), "" si el nombre no la trae

    @property
    def ciudad_bonita(self):
        return self.ciudad.title() if self.ciudad else "Sin ciudad"


def normalizar(texto):
    """Minúsculas, sin tildes, sin HTML, espacios colapsados."""
    texto = html.unescape(re.sub(r"<[^>]+>", " ", str(texto)))
    texto = unicodedata.normalize("NFKD", texto)
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", texto).strip().lower()


def limpiar(texto):
    texto = html.unescape(re.sub(r"<[^>]+>", " ", str(texto)))
    return re.sub(r"\s+", " ", texto).strip().strip("\"'“”‘’«» ").strip()


def ciudad_de(nombre):
    """'“Cali - Solicitud de devolución…”' -> 'cali'. Solo usa el prefijo del nombre."""
    texto = normalizar(nombre).strip(" \"'“”‘’«».")
    cabeza, sep, _ = texto.partition(" - ")
    if not sep:
        return ""
    cabeza = cabeza.strip(" \"'“”‘’«»")
    return re.sub(r"[\s,]*d\.?\s?c\.?$", "", cabeza).strip()  # "bogota d.c." -> "bogota"


def tramites_abiertos(datos):
    """Todos los trámites con cupo en la respuesta (sin filtrar)."""
    error = datos.get("ErrorString")
    paso = datos.get("DetalleAdicional")

    if not datos.get("Encontrado"):
        if paso == PASO_SIN_COLAS or (error and "no hay agendas" in normalizar(error)):
            return []
        raise FormatoCambiado(f"sin resultados con paso={paso!r} error={error!r}")
    if paso != PASO_COLAS:
        raise FormatoCambiado(f"resultado con paso inesperado {paso!r}")

    grupos = datos.get("ObjetosEncontrados") or []
    items = grupos[0] if grupos and isinstance(grupos[0], list) else grupos
    if not items or not all(isinstance(i, dict) for i in items):
        raise FormatoCambiado("resultado sin objetos de trámite")

    salida = []
    for item in items:
        nombre = limpiar(item.get("Nombre") or "")
        if not nombre:
            raise FormatoCambiado("trámite sin Nombre")
        salida.append(Tramite(str(item.get("IdEspecialidad", nombre)), nombre, ciudad_de(nombre)))
    return salida


def coincide(tramite, ciudades, filtro_tramite):
    """¿Es un trámite que nos interesa según las ciudades y palabras configuradas?"""
    if ciudades:
        objetivo = {normalizar(c) for c in ciudades}
        if tramite.ciudad:
            if tramite.ciudad not in objetivo:
                return False
        elif not any(re.search(rf"\b{re.escape(c)}\b", normalizar(tramite.nombre)) for c in objetivo):
            return False
    if filtro_tramite:
        nombre = normalizar(tramite.nombre)
        if not any(normalizar(p) in nombre for p in filtro_tramite):
            return False
    return True
