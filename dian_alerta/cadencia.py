"""Cada cuánto consultar, según día y hora de Bogotá.

Historial propio (27-nov a 2-dic 2026): las aperturas llegan en oleadas entre ~6:30 y ~12:30
en días hábiles. Bogotá y Medellín duran 20-40 s; Cali, Bucaramanga y otras, de 1 a 20 min.
La DIAN tarda ~9 s de media en responder (a veces 50 s), así que una sola sesión no puede
mirar más seguido que eso: el monitor usa varias sesiones escalonadas.

Aquí se define el intervalo EFECTIVO (entre consultas de todas las sesiones juntas).
Cada sesión consulta cada `intervalo × sesiones`, medido desde el INICIO de su consulta
anterior, de modo que la latencia de la DIAN no alarga el ciclo.
Ajusta estas franjas con lo que registre tu propio historial (`py -m dian_alerta reporte`).
"""
import random
from datetime import datetime, timedelta, timezone

BOGOTA = timezone(timedelta(hours=-5))  # Colombia no tiene horario de verano

INTERVALO_RAFAGA = 5       # segundos (efectivo), justo después de ver una apertura
DURACION_RAFAGA = 10 * 60  # la DIAN suele abrir ciudades en oleadas
# Una sesión que pasa más de ~20 min sin consultar puede caducar, y abrir sesión nueva
# a veces es imposible por horas ('BrochaJson'). Ninguna sesión espera más que esto.
MAX_PERIODO_SESION = 600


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
        return 7 if dia == 4 else 8
    if entre(17, 0, 19, 0):
        return 30
    if entre(5, 30, 6, 0) or entre(19, 0, 21, 0):
        return 120
    return 600


def intervalo(t, en_rafaga=False):
    """Intervalo efectivo (todas las sesiones juntas), sin azar."""
    base = intervalo_base(t)
    return min(base, INTERVALO_RAFAGA) if en_rafaga else base


def periodo_sesion(efectivo, sesiones):
    """Cada cuánto consulta UNA sesión para lograr el intervalo efectivo entre todas."""
    return max(efectivo, min(efectivo * sesiones, MAX_PERIODO_SESION))


def azar():
    """Factor ±20 % para no consultar con un ritmo exacto."""
    return random.uniform(0.8, 1.2)
