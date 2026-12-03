"""Configuración: variables de entorno, con un archivo .env opcional en la raíz del proyecto."""
import os
from dataclasses import dataclass
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def cargar_env(ruta=RAIZ / ".env"):
    """Carga KEY=VALOR de .env sin pisar variables ya definidas en el entorno."""
    if not ruta.exists():
        return
    for linea in ruta.read_text(encoding="utf-8").splitlines():
        linea = linea.strip()
        if not linea or linea.startswith("#") or "=" not in linea:
            continue
        clave, valor = linea.split("=", 1)
        valor = valor.strip().strip('"').strip("'")
        os.environ.setdefault(clave.strip(), valor)


def _env(nombre, defecto=""):
    valor = os.environ.get(nombre, "").strip()
    return valor if valor else defecto


def _lista(nombre):
    return [x.strip() for x in _env(nombre).split(",") if x.strip()]


def _flag(nombre, defecto):
    return _env(nombre, "1" if defecto else "0").lower() in ("1", "true", "si", "sí", "yes")


@dataclass(frozen=True)
class Config:
    telegram_token: str
    telegram_chats: list
    # Códigos de la propia DIAN:
    #   tipo_persona : 1 = Persona Natural, 2 = Persona Jurídica
    #   tipo_atencion: 1 = Presencial,      2 = Virtual (Videoatención)
    #   categoria    : 13 = Devoluciones
    tipo_persona: str
    tipo_atencion: str
    categoria: str
    ciudades: list          # vacío = todas
    filtro_tramite: list    # vacío = cualquier trámite; si no, alguna palabra debe aparecer
    realerta_seg: int
    max_realertas: int
    fallos_antes_de_avisar: int
    hora_resumen: int
    sonido_local: bool
    callmebot_usuario: str  # opcional: llamada de Telegram vía CallMeBot (@usuario)
    sesiones: int           # sesiones de consulta escalonadas (1 = una sola, como antes)
    db: Path
    logs: Path

    @classmethod
    def desde_entorno(cls):
        cargar_env()
        return cls(
            telegram_token=_env("TELEGRAM_BOT_TOKEN"),
            telegram_chats=_lista("TELEGRAM_CHAT_IDS"),
            tipo_persona=_env("DIAN_TIPO_PERSONA", "1"),
            tipo_atencion=_env("DIAN_TIPO_ATENCION", "2"),
            categoria=_env("DIAN_CATEGORIA", "13"),
            ciudades=_lista("CIUDADES"),
            filtro_tramite=_lista("FILTRO_TRAMITE"),
            realerta_seg=int(_env("REALERTA_SEG", "180")),
            max_realertas=int(_env("MAX_REALERTAS", "3")),
            fallos_antes_de_avisar=int(_env("FALLOS_ANTES_DE_AVISAR", "5")),
            hora_resumen=int(_env("HORA_RESUMEN", "7")),
            sonido_local=_flag("SONIDO_LOCAL", True),
            callmebot_usuario=_env("CALLMEBOT_USUARIO"),
            sesiones=max(1, min(int(_env("SESIONES", "3")), 5)),
            db=Path(_env("DB", str(RAIZ / "datos" / "historial.sqlite3"))),
            logs=Path(_env("LOGS", str(RAIZ / "logs"))),
        )

    @property
    def etiqueta(self):
        persona = "Persona Natural" if self.tipo_persona == "1" else "Persona Jurídica"
        atencion = "Videoatención" if self.tipo_atencion == "2" else "Presencial"
        categoria = "Devoluciones" if self.categoria == "13" else f"categoría {self.categoria}"
        ciudades = ", ".join(self.ciudades) if self.ciudades else "todas las ciudades"
        return f"{persona} / {atencion} / {categoria} — {ciudades}"
