# Alerta de citas DIAN — Videoatención · Devoluciones

Vigila sin parar el [agendamiento de la DIAN](https://agendamiento.dian.gov.co/?recurso=CitasDIAN)
y te avisa por **Telegram** (además de con pitidos en el PC y, si quieres, una llamada) cuando se abren
citas de **Persona Natural → Videoatención → Devoluciones** en las ciudades que elijas.

- **Solo avisa; no reserva.** La reserva tiene reCAPTCHA y la haces tú.
- Una sola consulta trae **todas las ciudades**, así que vigilar muchas no genera más tráfico.
- Los cupos duran poco: **Bogotá y Medellín 20–40 s**; Cali, Bucaramanga y otras, de 1 a 20 min.
  La DIAN tarda ~9 s en responder cada consulta, así que el monitor usa **3 sesiones escalonadas** (`SESIONES`)
  para mirar cada ~8 s en horario hábil sin esperar a que termine la consulta anterior.
- Guarda un **historial** de cada apertura para que aprendas cuándo libera cupos la DIAN, y lo usa para
  decirte en cada alerta cuánto suele durar cada ciudad (la que más dura va primero).

### Cada cuánto consulta (hora de Bogotá, entre todas las sesiones)

| Franja | Intervalo aproximado |
|---|---|
| Lunes a jueves, 6:00–17:00 | ~8 s |
| Viernes, 6:00–17:00 | ~7 s |
| 10 min después de ver cualquier apertura | ~5 s |
| Días hábiles, 17:00–19:00 | ~30 s |
| Días hábiles, 5:30–6:00 y 19:00–21:00 | ~2 min |
| Noches y fines de semana | ~3–10 min |

Cada sesión consulta cada `intervalo × sesiones` (máx. 10 min), contado desde el **inicio** de su consulta
anterior, ±20 % al azar. En horario hábil son ~7–8 consultas por minuto en total. Si la DIAN bloquea
una sesión (403/429), se pausan todas 15 min. En la terminal (o en `journalctl`) aparece una línea
`[s1] consulta ok · N trámite(s) con cupo` por consulta; "descartada" significa que llegó después de una
más nueva y no se tuvo en cuenta. Las franjas se ajustan en `dian_alerta/cadencia.py`.

## 1. Crear el bot de Telegram (5 min)

1. En Telegram abre **@BotFather** → `/newbot` → ponle un nombre y un usuario (que termine en `bot`).
2. Copia el **token** que te da (algo como `123456:ABC-...`).
3. Abre tu bot nuevo y envíale `/start`.

## 2. Configurar

```powershell
cd C:\Users\Usuario\Projects\citas_dian
copy .env.example .env
notepad .env          # pega TELEGRAM_BOT_TOKEN y revisa CIUDADES
.\.venv\Scripts\python.exe -m dian_alerta chat-id     # muestra tu chat_id
notepad .env          # pega el número en TELEGRAM_CHAT_IDS
.\.venv\Scripts\python.exe -m dian_alerta probar      # debe llegarte un mensaje y sonar el PC
```

Si no existe `.venv`: `py -m venv .venv` y luego `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`.

**Tip:** en Telegram, abre el chat del bot → Notificaciones → Personalizar → elige un sonido fuerte.
Silencia los otros chats en horario hábil si hace falta.

## 3. Ejecutar

```powershell
.\iniciar.ps1
```

Deja la ventana abierta. El programa impide que Windows entre en suspensión mientras corre,
pero **no** evita que apagues el PC ni que cierres la tapa del portátil. Detenlo con Ctrl+C.
Si PowerShell bloquea el script: `powershell -ExecutionPolicy Bypass -File .\iniciar.ps1`.

Otros comandos:

| Comando | Qué hace |
|---|---|
| `python -m dian_alerta una-vez` | Una consulta y muestra lo que esté abierto |
| `python -m dian_alerta probar` | Prueba Telegram, la alarma y la llamada |
| `python -m dian_alerta reporte` | Aperturas por ciudad, día y hora |
| `python -m unittest discover -s tests -t .` | Pruebas sin red |

## Mensajes que recibirás

- 🚨 **¡CITAS DISPONIBLES!**: ciudad, trámite y cuánto suele durar, ordenadas de la que más dura a la que menos,
  con el enlace y cuánto tardó la DIAN en responder. Repite ⏰ cada 3 min (máx. 3) si sigue abierto.
- 🔒 Se cerró (silencioso): cuánto duró, útil para medir lo rápido que hay que ser.
- ☀️ Resumen diario a las 7:00 (silencioso): confirma que el monitor está vivo.
- ⚠️ Problemas: 5 consultas fallidas seguidas, bloqueo de la DIAN o cambio de formato.

## Para reservar más rápido

1. Ten listos los documentos (PDF) que vas a cargar.
2. Guarda tus datos (nombre, cédula, correo, celular) en el autocompletar del navegador.
3. Practica el flujo una vez: Agendar cita → Persona Natural → Videoatención → Devoluciones → ciudad.
4. Mira `reporte` después de 1–2 semanas y estate atento en las franjas con más aperturas.

## Llamada telefónica (opcional, sin probar)

Con [CallMeBot](https://www.callmebot.com/) puedes recibir una **llamada de voz de Telegram** al detectarse
una apertura. Sigue sus instrucciones para autorizar tu usuario y pon `CALLMEBOT_USUARIO=@tu_usuario` en `.env`.
Pruébalo con `python -m dian_alerta probar`.

## Archivos

- `dian_alerta/cliente.py`: consulta al portal. La DIAN a veces no deja abrir sesiones nuevas
  (error `BrochaJson`, a ratos durante horas), así que el cliente conserva la sesión, reintenta y
  guarda la última configuración buena en `datos/config_dian.json` como respaldo.
- `dian_alerta/analisis.py`: extrae ciudad y trámite y aplica los filtros.
- `dian_alerta/monitor.py`: bucle, aperturas y cierres, avisos y fallos.
- `dian_alerta/cadencia.py`: cada cuánto consultar; ajústalo con tu historial.
- `datos/historial.sqlite3`: historial. `logs/monitor.log`: registro.

## Servidor en Google Cloud (e2-micro gratuita)

Corre en una VM Ubuntu como servicio `systemd`: arranca sola, se reinicia si falla y no depende del PC.
Sirve igual para cualquier otro Ubuntu (Oracle, etc.) cambiando `-Llave` y `-Usuario`.

```powershell
.\desplegar.ps1 -Ip <IP_EXTERNA>          # primera vez y cada actualización (también sube tu .env)
```

En el servidor (`ssh -i $HOME\.ssh\gcp_dian dian@<IP>`):

| Comando | Qué hace |
|---|---|
| `journalctl -u dian-alerta -f` | Ver las consultas en vivo |
| `sudo systemctl restart dian-alerta` | Reiniciar |
| `sudo systemctl stop dian-alerta` | Detener |
| `cd ~/citas_dian && .venv/bin/python -m dian_alerta reporte` | Historial de aperturas |

Archivos: `oracle/instalar.sh` (instalación idempotente) y `oracle/dian-alerta.service`.

## Agregar más personas al bot

Todos usan **el mismo bot**; no hace falta crear otro. Un bot solo puede escribirle a quien le haya
enviado `/start` antes.

1. Comparte el usuario del bot (el `@..._bot` de BotFather). Cada persona lo abre y le envía `/start`.
2. En tu PC, dentro de las 24 h siguientes (Telegram no guarda los mensajes más tiempo), ejecuta:
   ```powershell
   .\.venv\Scripts\python.exe -m dian_alerta chat-id
   ```
3. Agrega los nuevos `chat_id` a `.env`, separados por coma:
   ```
   TELEGRAM_CHAT_IDS=123456789,987654321
   ```
4. Aplica el cambio con `.\desplegar.ps1 -Ip <IP>` si corre en el servidor, o reinicia `.\iniciar.ps1` si corre en el PC.
5. Prueba con `.\.venv\Scripts\python.exe -m dian_alerta probar`: el mensaje debe llegarles a todos.

**Muchas personas:** es más cómodo crear un **grupo de Telegram**, agregar el bot y a la gente, enviar
`/start@tu_bot` en el grupo (el bot solo "ve" los comandos) y usar el `chat_id` del grupo, un número negativo
que muestra `chat-id`.
Para sumar a alguien después, basta con agregarlo al grupo, sin tocar `.env`.

Todos reciben las mismas alertas (mismas ciudades y trámites). Para sacar a alguien, quita su
`chat_id` de `.env` y vuelve a desplegar.
