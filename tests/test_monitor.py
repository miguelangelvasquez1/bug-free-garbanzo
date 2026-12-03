"""Pruebas sin red: py -m unittest discover -s tests"""
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from dian_alerta import cadencia, monitor as mon
from dian_alerta.analisis import Tramite, ciudad_de, coincide, tramites_abiertos
from dian_alerta.cliente import Bloqueado, ClienteDian, ErrorDian, FormatoCambiado
from dian_alerta.config import Config

SIN_CUPO = {"Encontrado": False, "DetalleAdicional": "manejadorNoEncontroColas", "ObjetosEncontrados": None}


def con_cupo(*nombres):
    return {"Encontrado": True, "DetalleAdicional": "manejadorEncontroColas",
            "ObjetosEncontrados": [[{"IdEspecialidad": 900 + i, "Nombre": n} for i, n in enumerate(nombres)]]}


MED = "“Medellín - Solicitud de devolución y/o compensación persona natural”"
CALI = "“Cali - Solicitud de devolución y/o compensación Vehículos eléctricos o Híbridos persona natural”"
BOG = "“Bogotá D.C. - Solicitud de devolución persona natural”"
PASTO = "“Pasto - Solicitud de devolución persona natural”"


class TestAnalisis(unittest.TestCase):
    def test_ciudad(self):
        self.assertEqual(ciudad_de(MED), "medellin")
        self.assertEqual(ciudad_de(BOG), "bogota")
        self.assertEqual(ciudad_de("Inscripción RUT persona natural"), "")

    def test_sin_cupo(self):
        self.assertEqual(tramites_abiertos(SIN_CUPO), [])

    def test_con_cupo(self):
        lista = tramites_abiertos(con_cupo(MED, CALI))
        self.assertEqual([t.ciudad for t in lista], ["medellin", "cali"])
        self.assertFalse(lista[0].nombre.startswith("“"))

    def test_formato_raro(self):
        with self.assertRaises(FormatoCambiado):
            tramites_abiertos({"Encontrado": False, "DetalleAdicional": "otraCosa"})
        with self.assertRaises(FormatoCambiado):
            tramites_abiertos({"Encontrado": True, "DetalleAdicional": "manejadorEncontroColas",
                               "ObjetosEncontrados": [[]]})

    def test_filtros(self):
        med, cali, pasto = tramites_abiertos(con_cupo(MED, CALI, PASTO))
        ciudades = ["Medellin", "Bogotá", "cali"]
        self.assertTrue(coincide(med, ciudades, []))
        self.assertTrue(coincide(cali, ciudades, []))
        self.assertFalse(coincide(pasto, ciudades, []))
        self.assertTrue(coincide(pasto, [], []))                      # vacío = todas
        self.assertTrue(coincide(cali, ciudades, ["vehiculos"]))
        self.assertFalse(coincide(med, ciudades, ["vehiculos"]))
        self.assertFalse(coincide(Tramite("1", "Medellín Norte - x", "medellin norte"), ["medellin"], []))


class FalsoCliente:
    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.ultima_latencia = 0.1
        self.reinicios = 0
        self.tokens = 0

    def consultar_tramites(self, *a):
        r = self.respuestas.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def reiniciar(self):
        self.reinicios += 1

    def reiniciar_token(self):
        self.tokens += 1


class TestMonitor(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = Config(telegram_token="x", telegram_chats=["1"], tipo_persona="1", tipo_atencion="2",
                          categoria="13", ciudades=["medellin", "bogota", "cali", "bucaramanga"],
                          filtro_tramite=[], realerta_seg=0, max_realertas=2, fallos_antes_de_avisar=3,
                          hora_resumen=7, sonido_local=False, callmebot_usuario="", sesiones=1,
                          db=Path(self.tmp.name) / "h.sqlite3", logs=Path(self.tmp.name))
        self.m = mon.Monitor(self.cfg)
        self.enviados = []
        self.m.telegram.enviar = lambda texto, silencioso=False: self.enviados.append((texto, silencioso)) or True

    def tearDown(self):
        self.m.hist.db.close()
        self.tmp.cleanup()

    def correr(self, *respuestas):
        self.m.cliente = FalsoCliente(respuestas)
        return [self.m.consultar() for _ in respuestas]

    def test_apertura_avisa_una_vez_y_recuerda(self):
        self.cfg = self.cfg.__class__(**{**self.cfg.__dict__, "realerta_seg": 3600})
        self.m.cfg = self.cfg
        self.correr(SIN_CUPO, con_cupo(MED), con_cupo(MED), SIN_CUPO)
        alertas = [t for t, s in self.enviados if "CITAS DISPONIBLES" in t]
        self.assertEqual(len(alertas), 1)
        self.assertIn("Medellín", alertas[0])
        self.assertTrue(any("Se cerró" in t and s for t, s in self.enviados))

    def test_recordatorios_limitados(self):
        self.correr(con_cupo(MED), *[con_cupo(MED)] * 5)
        self.assertEqual(sum("SIGUEN ABIERTAS" in t for t, _ in self.enviados), 2)

    def test_otra_ciudad_no_avisa_pero_activa_rafaga(self):
        esperas = self.correr(con_cupo(PASTO))
        self.assertFalse(any("CITAS DISPONIBLES" in t for t, _ in self.enviados))
        self.assertEqual(esperas, [None])
        self.assertLessEqual(self.m.periodo(), cadencia.INTERVALO_RAFAGA)
        filas = self.m.hist.db.execute("SELECT ciudad, interesa FROM aperturas").fetchall()
        self.assertEqual(filas, [("pasto", 0)])

    def test_varias_ciudades_en_un_mensaje(self):
        self.correr(con_cupo(MED, CALI, BOG))
        alertas = [t for t, _ in self.enviados if "CITAS DISPONIBLES" in t]
        self.assertEqual(len(alertas), 1)
        for c in ("Medellín", "Cali", "Bogotá"):
            self.assertIn(c, alertas[0])

    def test_fallos_avisan_y_recuperacion(self):
        with mock.patch.object(mon, "ESPERA_BLOQUEO", 1):
            self.correr(Bloqueado("429"), Bloqueado("429"), Bloqueado("429"), Bloqueado("429"), SIN_CUPO)
        self.assertEqual(sum("consultas fallidas" in t for t, _ in self.enviados), 1)
        self.assertTrue(any("se recuperó" in t for t, _ in self.enviados))

    def test_fallo_leve_conserva_la_sesion(self):
        self.correr(ErrorDian("x"), ErrorDian("x"), SIN_CUPO)
        self.assertEqual((self.m.cliente.tokens, self.m.cliente.reinicios), (2, 0))
        self.correr(ErrorDian("x"), ErrorDian("x"), ErrorDian("x"))
        self.assertEqual((self.m.cliente.tokens, self.m.cliente.reinicios), (2, 1))

    def test_bloqueo_reinicia_la_sesion(self):
        with mock.patch.object(mon, "ESPERA_BLOQUEO", 1):
            self.correr(Bloqueado("429"))
        self.assertEqual(self.m.cliente.reinicios, 1)

    def test_formato_cambiado_avisa_una_vez(self):
        malo = {"Encontrado": False, "DetalleAdicional": "raro"}
        self.correr(malo, malo, SIN_CUPO)
        self.assertEqual(sum("cambió de formato" in t for t, _ in self.enviados), 1)


    def test_ordena_por_duracion_tipica_y_muestra_latencia(self):
        t0 = cadencia.ahora() - mon.timedelta(days=1)
        for tr, minutos in [(Tramite("a", BOG, "bogota"), 0.3), (Tramite("b", CALI, "cali"), 4)]:
            fila = self.m.hist.abrir(t0, tr, True)
            self.m.hist.cerrar(fila, t0 + mon.timedelta(minutes=minutos))
        self.m.cliente = FalsoCliente([con_cupo(BOG, CALI)])
        self.m.cliente.ultima_latencia = 9.4
        self.m.consultar()
        alerta = next(t for t, _ in self.enviados if "CITAS DISPONIBLES" in t)
        self.assertLess(alerta.index("Cali"), alerta.index("Bogotá"))
        self.assertIn("suele durar ~4 min", alerta)
        self.assertIn("suele durar ~0.3 min", alerta)
        self.assertIn("tardó 9 s", alerta)


class TestVariasSesiones(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        cfg = Config(telegram_token="x", telegram_chats=["1"], tipo_persona="1", tipo_atencion="2",
                     categoria="13", ciudades=[], filtro_tramite=[], realerta_seg=3600, max_realertas=2,
                     fallos_antes_de_avisar=2, hora_resumen=7, sonido_local=False, callmebot_usuario="",
                     sesiones=3, db=Path(self.tmp.name) / "h.sqlite3", logs=Path(self.tmp.name))
        self.m = mon.Monitor(cfg)
        self.enviados = []
        self.m.telegram.enviar = lambda texto, silencioso=False: self.enviados.append((texto, silencioso)) or True
        self.s1, self.s2, self.s3 = self.m.sesiones

    def tearDown(self):
        self.m.hist.db.close()
        self.tmp.cleanup()

    def test_sesiones_independientes(self):
        self.assertEqual(len({id(s.cliente) for s in self.m.sesiones}), 3)

    def test_resultado_viejo_se_descarta(self):
        # s1 empieza primero pero responde después de s2 (más nueva): su resultado no debe
        # reabrir ni cerrar nada.
        self.s2.cliente = FalsoCliente([SIN_CUPO])
        self.s1.cliente = FalsoCliente([con_cupo(MED)])
        with mock.patch.object(mon.time, "monotonic", side_effect=[100.0, 200.0, 200.0, 200.0]):
            self.m.consultar(self.s2)
        with mock.patch.object(mon.time, "monotonic", side_effect=[50.0, 210.0, 210.0, 210.0]):
            self.m.consultar(self.s1)
        self.assertFalse(any("CITAS DISPONIBLES" in t for t, _ in self.enviados))
        self.assertEqual(self.m.abiertos, {})

    def test_avisa_fallos_solo_si_todas_fallan(self):
        for s in (self.s1, self.s2):
            s.cliente = FalsoCliente([ErrorDian("x")] * 3)
        self.s3.cliente = FalsoCliente([SIN_CUPO])
        for _ in range(3):
            self.m.consultar(self.s1)
            self.m.consultar(self.s2)
        self.assertFalse(any("fallidas" in t for t, _ in self.enviados))
        self.s3.cliente = FalsoCliente([ErrorDian("x")] * 2)
        self.m.consultar(self.s3)
        self.m.consultar(self.s3)
        self.assertEqual(sum("fallidas" in t for t, _ in self.enviados), 1)

    def test_bloqueo_pausa_todas(self):
        self.s2.cliente = FalsoCliente([Bloqueado("429")])
        self.m.consultar(self.s2)
        self.assertGreater(self.m.pausa_hasta, mon.time.monotonic() + 60)

    def test_cadencia_reparte_entre_sesiones(self):
        self.assertEqual(cadencia.periodo_sesion(8, 3), 24)
        self.assertEqual(cadencia.periodo_sesion(5, 1), 5)
        self.assertEqual(cadencia.periodo_sesion(600, 3), 600)   # de noche no se alarga más
        self.assertEqual(cadencia.periodo_sesion(300, 3), 600)


class TestCacheConfig(unittest.TestCase):
    def test_usa_cache_si_la_dian_no_entrega_config(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / "config.json"
            c = ClienteDian(cache_config=ruta)
            with mock.patch.object(c, "_configuracion_una_vez", return_value={"k": 1}):
                self.assertEqual(c._configuracion(), {"k": 1})
            self.assertTrue(ruta.exists())

            c2 = ClienteDian(cache_config=ruta)
            with mock.patch.object(c2, "_configuracion_una_vez", side_effect=ErrorDian("BrochaJson")), \
                    mock.patch("dian_alerta.cliente.time.sleep"):
                self.assertEqual(c2._configuracion(), {"k": 1})
            self.assertTrue(c2._config_de_cache)

    def test_sin_cache_propaga_el_error(self):
        c = ClienteDian()
        with mock.patch.object(c, "_configuracion_una_vez", side_effect=ErrorDian("BrochaJson")), \
                mock.patch("dian_alerta.cliente.time.sleep"):
            with self.assertRaises(ErrorDian):
                c._configuracion()


if __name__ == "__main__":
    unittest.main()
