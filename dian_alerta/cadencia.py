"""Cada cuánto consultar, según día y hora de Bogotá.

Patrón observado por otros monitores (oct-nov 2026): los cupos de devoluciones se abren
en días hábiles entre ~6:15 y ~16:40, con más frecuencia los viernes, y suelen durar
alrededor de UN MINUTO. Por eso en horario hábil se consulta cada 20-25 s.
Ajusta estas franjas con lo que registre tu propio historial (`py -m dian_alerta reporte`).
"""
import random
from datetime import datetime, timedelta, timezone

BOGOTA = timezone(timedelta(hours=-5))  # Colombia no tiene horario de verano

INTERVALO_RAFAGA = 10      # segundos, justo después de ver una apertura
DURACION_RAFAGA = 10 * 60  # la DIAN suele abrir ciudades en oleadas


def ahora():
    return datetime.now(BOGOTA)


def intervalo_base(t):
    dia = t.weekday()  # 0 = lunes
    minutos = t.hour * 60 + t.minute

    def entre(h1, m1, h2, m2):
        return h1 * 60 + m1 <= minutos < h2 * 60 + m2

    if dia >= 5:
        return 600
    if entre(6, 0, 17, 0):
        return 20 if dia == 4 else 25
    if entre(17, 0, 19, 0):
        return 60
    if entre(5, 30, 6, 0) or entre(19, 0, 21, 0):
        return 180
    return 600


def intervalo(t, en_rafaga=False):
    base = min(intervalo_base(t), INTERVALO_RAFAGA) if en_rafaga else intervalo_base(t)
    return base * random.uniform(0.8, 1.2)
