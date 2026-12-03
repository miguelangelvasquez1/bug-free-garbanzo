"""Historial en SQLite: cada consulta y cada apertura, para aprender cuándo libera cupos la DIAN."""
import sqlite3
import statistics
from collections import Counter, defaultdict
from datetime import datetime

from .cadencia import BOGOTA

ESQUEMA = """
CREATE TABLE IF NOT EXISTS consultas (
    ts TEXT NOT NULL, estado TEXT NOT NULL, abiertos INTEGER, latencia REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS aperturas (
    id INTEGER PRIMARY KEY, tramite_id TEXT, ciudad TEXT, nombre TEXT,
    interesa INTEGER, abierto TEXT NOT NULL, cerrado TEXT
);
"""

DIAS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


class Historial:
    def __init__(self, ruta):
        ruta.parent.mkdir(parents=True, exist_ok=True)
        # Varias sesiones consultan en hilos; el monitor serializa el acceso con un lock.
        self.db = sqlite3.connect(ruta, check_same_thread=False)
        self.db.executescript(ESQUEMA)

    def consulta(self, t, estado, abiertos=None, latencia=None, error=None):
        self.db.execute("INSERT INTO consultas VALUES (?,?,?,?,?)",
                        (t.isoformat(timespec="seconds"), estado, abiertos, latencia, error))
        self.db.commit()

    def abrir(self, t, tramite, interesa):
        cur = self.db.execute(
            "INSERT INTO aperturas (tramite_id, ciudad, nombre, interesa, abierto) VALUES (?,?,?,?,?)",
            (tramite.id, tramite.ciudad, tramite.nombre, int(interesa), t.isoformat(timespec="seconds")))
        self.db.commit()
        return cur.lastrowid

    def cerrar(self, fila, t):
        self.db.execute("UPDATE aperturas SET cerrado=? WHERE id=?", (t.isoformat(timespec="seconds"), fila))
        self.db.commit()

    def cerrar_pendientes(self):
        """Al arrancar: aperturas que quedaron sin cierre (el programa se detuvo)."""
        self.db.execute("UPDATE aperturas SET cerrado='?' WHERE cerrado IS NULL")
        self.db.commit()

    def duraciones_tipicas(self, desde, minimo=1):
        """Mediana (minutos) de cuánto duran abiertas las citas de cada ciudad."""
        filas = self.db.execute(
            "SELECT ciudad, abierto, cerrado FROM aperturas "
            "WHERE abierto>=? AND cerrado IS NOT NULL AND cerrado!='?'",
            (desde.isoformat(timespec="seconds"),)).fetchall()
        por_ciudad = defaultdict(list)
        for ciudad, abierto, cerrado in filas:
            seg = (datetime.fromisoformat(cerrado) - datetime.fromisoformat(abierto)).total_seconds()
            por_ciudad[ciudad or ""].append(seg / 60)
        return {c: statistics.median(d) for c, d in por_ciudad.items() if len(d) >= minimo}

    def resumen_desde(self, desde):
        d = desde.isoformat(timespec="seconds")
        consultas, fallos = self.db.execute(
            "SELECT COUNT(*), SUM(estado='error') FROM consultas WHERE ts>=?", (d,)).fetchone()
        aperturas = self.db.execute(
            "SELECT ciudad, interesa FROM aperturas WHERE abierto>=?", (d,)).fetchall()
        return consultas or 0, fallos or 0, aperturas

    def reporte(self):
        filas = self.db.execute("SELECT ciudad, nombre, abierto, cerrado FROM aperturas ORDER BY abierto").fetchall()
        if not filas:
            return "Aún no hay aperturas registradas."
        por_ciudad = Counter((c or "sin ciudad") for c, *_ in filas)
        por_franja = Counter()
        lineas = []
        for ciudad, nombre, abierto, cerrado in filas:
            a = datetime.fromisoformat(abierto).astimezone(BOGOTA)
            por_franja[(DIAS[a.weekday()], a.hour)] += 1
            dur = ""
            if cerrado and cerrado != "?":
                seg = (datetime.fromisoformat(cerrado) - datetime.fromisoformat(abierto)).total_seconds()
                dur = f"{seg / 60:.1f} min"
            lineas.append(f"  {a:%Y-%m-%d %a %H:%M:%S}  {ciudad or '-':12} {dur:>9}  {nombre[:70]}")
        out = [f"Aperturas registradas: {len(filas)}", "", "Por ciudad:"]
        out += [f"  {c:12} {n}" for c, n in por_ciudad.most_common()]
        out += ["", "Por día y hora (Bogotá):"]
        out += [f"  {d} {h:02d}:00  {'#' * n} {n}" for (d, h), n in
                sorted(por_franja.items(), key=lambda x: (DIAS.index(x[0][0]), x[0][1]))]
        out += ["", "Detalle (últimas 50):"] + lineas[-50:]
        return "\n".join(out)
