# Esports EMG Studio v2.0 — Documentación Técnica e Ingeniería Inversa

**Proyecto:** Plataforma de Adquisición Biomédica Dual (Arduino UNO R4 Minima) para Estudios de Fatiga Muscular en Esports  
**Laboratorio:** Laboratorio Traslacional de Señales e Imágenes Biomédicas (LaTSIB) — Colaboración de investigación con Riot Games  
**Ubicación del proyecto:** `Esports_EMG_Studio\`

---

## 1. Análisis Completo (Ingeniería Inversa) de los Proyectos Previos

Antes de desarrollar el ejecutable desde cero, se analizaron todos los archivos de las dos carpetas de referencia presentes en el directorio de trabajo.

### 1.1 Carpeta `Chords-Arduino-Firmware-main`

Proyecto open-source de **Upside Down Labs** que convierte placas Arduino/ESP32/STM32/RP2040 en tarjetas de adquisición bioeléctrica compatibles con Chords-Web y Chords-Python.

| Archivo / Componente | Qué realiza | Observaciones técnicas |
|---|---|---|
| `README.md` | Documenta placas soportadas, voltajes, bits, Hz y cómo flashear binarios. | Define UNO R4 Minima a **500 Hz**, 14 bits, 6 canales, 230400 baudios. |
| `UNO-R4/UNO-R4.ino` | Firmware específico para Arduino UNO R4 Minima/WiFi usando `FspTimer` (`GPT_TIMER`). | Lee los 6 canales analógicos (`A0..A5`) dentro de la ISR a 500 Hz. Trama de **16 bytes big-endian**: `0xC7 0x7C` + contador 1 byte + 6×`uint16` + `0x01`. Comandos ASCII: `WHORU`→`UNO-R4`, `START`, `STOP`, `STATUS`. |
| `.github/workflows/build.yml` | Pipeline CI con `arduino-cli` que compila binarios precompilados para todas las placas (incluyendo `arduino:renesas_uno:minima`). | Referencia útil si en el futuro se automatiza la compilación de `.bin`. |
| Otros `.ino` (`AVR-NANO-UNO-MEGA`, `ESP32-S3`, `GIGA-R1`, `NPG-LITE-*`, `RPI-PICO-RP2040`, `STM32*`) | Adaptaciones del mismo protocolo Chords para otras arquitecturas (AVR a 250 Hz/10-bit; STM32/ESP32/Pico a 500 Hz/12-bit). | No aplican directamente al hardware UNO R4 Minima del laboratorio. |

**Limitaciones detectadas en Chords para sEMG de antebrazo en Esports:**
1. **Frecuencia insuficiente (500 Hz):** La frecuencia de Nyquist es 250 Hz. La energía útil de sEMG superficial abarca **20–450 Hz** (y el filtro analógico del *Muscle BioAmp Shield* llega hasta ~720 Hz), por lo que muestrear a 500 Hz genera **aliasing espectral** y degrada métricas de fatiga como la Frecuencia Mediana (MDF).
2. **Sin CRC ni timestamp de hardware:** Un contador de 1 byte desborda cada 0.51 s y no permite distinguir corrupción de bytes ni medir deriva real del reloj del microcontrolador.
3. **Sin soporte nativo para sincronización dual ni eventos de juego.**

---

### 1.2 Carpeta `emg_live-main`

Aplicación Python/Tkinter diseñada por tus compañeros para superar las limitaciones de Chords y registrar EMG + clics de mouse en UNO R4 Minima.

| Archivo | Función principal | Fortalezas y áreas de mejora identificadas |
|---|---|---|
| `arduino/emg_capture/emg_capture.ino` | Firmware propio v1 para UNO R4 Minima: **2000 Hz por canal**, 14 bits, 1 canal (`A0`) o 2 canales (`A0`+`A2`), trama binaria fija de **20 bytes** (`0xA5 0x5A` + `seq32` + `micros32` + `ch1` + `ch2` + `delta_us` + `info` + `ver=1` + `CRC16-CCITT`). | Excelente diseño de protocolo con CRC16 y timestamp `micros()`. **Mejorable:** usa polling en `loop()` en lugar de `FspTimer` por hardware, siempre hace dummy read incluso en 1 canal, frecuencia fija a 2000 Hz y no tiene comandos de calibración `PING/PONG` ni pulso de sincronización física entre dos placas. |
| `core.py` | `Parser` (resincronización y CRC16), `DeviceClock` (desenvuelve rollover de 32 bits ~71.6 min y detecta reinicios), `ChannelFilter` (pasa-altos 20 Hz + notch 50/60 Hz + RMS 100 ms), `Processor` (calibración de offset USB en 1er segundo), `Session` (escritor CSV/JSON). | Base matemática muy sólida y bien probada. **Limitación:** solo organiza carpetas por timestamp plano (`recordings/AAAAMMDD_...`), sin estructura por juego/sujeto/fecha, sin intervalos (ej. muerto) y sin métricas espectrales de fatiga en vivo. |
| `app.py` | GUI en Tkinter + Matplotlib (vista de 8 s), soporte de `MultiSource` (2 Arduinos en puertos separados), registro opcional de clics con `pynput` (`--mouse-events`), exportación Plotly y renombrado posterior. | Muy limpio. **Limitaciones operativas para el estudio:** (1) `F8`/`F9` **solo funcionan con la ventana enfocada** (incómodo al jugar), (2) **no valida sincronización** antes de empezar a grabar, (3) no registra teclado (antebrazo izquierdo), (4) no graba pantalla ni sincroniza video, (5) no diferencia estados de jugador vivo/muerto ni inicio/fin formal de protocolo. |
| `plotly_recording.py` | Genera `grafica_plotly.html` interactiva offline de la grabación completa (soporta 1 o 2 puertos). | No vincula video ni intervalos sombreados de muerte/protocolo. |
| `analizar_emg.py` | Script CLI para generar `analysis_wavelet.png` (CWT Morlet compleja + señal + RMS + clics). | Requiere ejecutarse aparte por línea de comandos y no extrae tablas CSV de fatiga (MDF/MNF/%MVC). |
| `CLICS.md`, `README.md`, `Iniciar_EMG.bat`, `setup.ps1`, `requirements*.txt` | Documentación de montaje, scripts de entorno virtual `.venv` y lanzador `.bat`. | Depende de tener Python + `.venv` instalado en cada PC del laboratorio. |
| `test_core.py`, `test_app.py`, `test_analysis.py` | Pruebas unitarias de protocolo, filtros, ciclo de grabación y wavelet. | Buena cobertura que sirvió de referencia de calidad para nuestra nueva suite `tests/test_suite.py`. |

---

## 2. Investigación Técnica: Frecuencia de Muestreo (Hz) y Precisión en Arduino UNO R4 Minima

El **Arduino UNO R4 Minima** incorpora el microcontrolador **Renesas RA4M1 (R7FA4M1AB3CFM, ARM Cortex-M4F a 48 MHz)** con un **ADC SAR de 14 bits (`ADC140`, 0–16383 cuentas)** y **USB 2.0 Full-Speed nativo (12 Mbps)** (no usa conversor UART-USB externo; el baudrate configurado es nominal y el throughput sostenido real en USB CDC alcanza **400–800 KB/s**).

### Análisis del cuello de botella de muestreo
- Cada llamada a `analogRead()` en el core Renesas tarda aproximadamente **18–25 µs** (configuración de multiplexor + disparo + lectura).
- En `emg_capture.ino` v1, al hacer una lectura descartada (*dummy read*) antes de cada lectura real:
  - **1 canal (`A0`):** 2 lecturas ≈ 45 µs + CRC/USB ≈ 35 µs → ~80 µs por muestra.
  - **2 canales (`A0` + `A2`):** 4 lecturas ≈ 90 µs + CRC/USB ≈ 35 µs → ~125 µs por muestra.
- En nuestro nuevo **Firmware v2 (`arduino/esports_emg_r4_v2/esports_emg_r4_v2.ino`)**:
  1. Sustituimos el polling de `loop()` por un **temporizador hardware GPT (`FspTimer`)** acoplado a un *ring buffer* de 32 tramas: reduce el jitter de muestreo de 20–80 µs a **< 2 µs**.
  2. Cuando se usa **1 canal por placa** (configuración estándar del estudio: Placa Derecha en `A0` = Mouse, Placa Izquierda en `A0` = Teclado), **no hay cambio de multiplexor**, por lo que eliminamos el *dummy read* innecesario (~20 µs de conversión total), habilitando muestreo estable hasta **4000 Hz**.

### Comparativa de frecuencias en UNO R4 Minima para sEMG

| Frecuencia (Hz) | Resolución temporal | Nyquist (Hz) | Tráfico USB (24 B/trama) | Canales/placa en v2 | Recomendación biomédica |
|---|---|---|---|---|---|
| **500 Hz** (Chords) | 2.00 ms | 250 Hz | 12 KB/s | 1–6 | **No recomendado para sEMG** (aliasing por encima de 250 Hz). Soportado solo por compatibilidad. |
| **1000 Hz** | 1.00 ms | 500 Hz | 24 KB/s | 1–2 | Estándar mínimo SENIAM para sEMG general; útil en sesiones muy largas (>2 horas) para reducir tamaño de CSV. |
| **2000 Hz** *(Defecto)* | **0.50 ms** | **1000 Hz** | **48 KB/s** (~6% USB) | **1–2** | **Óptimo para Muscle BioAmp Shield** (supera >2× el corte superior nominal de ~720 Hz) y estudios de fatiga (MDF/MNF/Wavelet). |
| **4000 Hz** *(Alta precisión)* | **0.25 ms** | **2000 Hz** | **96 KB/s** (~12% USB) | **1 canal (`A0`)** | **Máxima precisión temporal** para estudiar latencias muy finas entre inicio de contracción EMG y clic del mouse en modo 1 canal/placa. |

> **Nota sobre canales por brazo:** El ejecutable permite seleccionar **1 o 2 canales por cada Arduino R4**. Con 1 canal (`A0`) registras el grupo muscular principal de cada antebrazo (hasta 4000 Hz). Si conectas una *BioAmp EXG Pill* en `A2` además del shield en `A0`, puedes registrar **Extensores + Flexores simultáneamente en ambos antebrazos (4 canales EMG totales a 2000 Hz)**.

---

## 3. Sincronización Dual (Antebrazo Derecho + Izquierdo) y Validación Pre-Medición

Uno de los requisitos críticos del proyecto es **validar la sincronización de ambos dispositivos ANTES de permitir iniciar una medición**.

### Tres niveles de sincronización soportados automáticamente
1. **Nivel 1 — Software USB + Regresión de Deriva (compatible incluso con `emg_capture.ino` v1 sin reflashear):**
   - Cada placa calibra su menor desfase PC−Arduino durante el primer segundo sobre el reloj monotónico de alta resolución `time.perf_counter_ns()`.
   - Además, el motor `DeviceProcessor` calcula por regresión lineal la **deriva de reloj en ppm** y el **jitter USB p95 (ms)** de cada placa.
2. **Nivel 2 — Protocolo Activo NTP-style `PING/PONG` (Firmware v2):**
   - Antes de arrancar el streaming binario, el PC ejecuta 5 rondas `PING:<k>` → `PONG:<k>:<micros>` contra cada UNO R4, midiendo el **RTT (Round-Trip Time)** real en milisegundos y estimando el offset de reloj en el punto medio del RTT (~0.5–2 ms de precisión).
3. **Nivel 3 — Cable de Sincronización Hardware de 1 hilo (Opcional, precisión < 5 µs):**
   - Si conectas un cable jumper entre el pin **`D2` del R4 Derecho** y **`D2` del R4 Izquierdo** (compartiendo `GND`), al emitir `SYNC_PULSE` ambos microcontroladores capturan el flanco simultáneamente por interrupción externa y marcan el bit `hw_sync` en la trama binaria.

### Compuerta de Validación Obligatoria (Pre-Medición)
Al pulsar **«✓ Validar Sincronización (3 s)»**, el sistema analiza durante 3 segundos ambos flujos simultáneamente y exige aprobar los siguientes criterios antes de habilitar **Grabar**:

| Métrica evaluada | Aprobado (`PASS`) | Advertencia (`WARN`) | Rechazado (`FAIL`) |
|---|---|---|---|
| Frecuencia efectiva vs nominal | Error ≤ 3% | 3% – 6% | > 6% o sin muestras |
| Pérdida de muestras (gaps de secuencia) | < 0.2% | 0.2% – 1.0% | ≥ 1.0% |
| Tramas con error CRC16 | 0 | 1 – 3 | > 3 |
| Saturación ADC (extremos 0 o 16383) | < 1% | 1% – 5% | ≥ 5% (revisar electrodos) |
| Desfase inter-dispositivo (Derecho vs Izquierdo) | ≤ 18 ms | 18 – 50 ms | > 50 ms |
| Jitter USB p95 | < 12 ms | 12 – 25 ms | ≥ 25 ms (evitar hubs USB) |

Adicionalmente, existe la casilla **«Prueba de contracción bilateral simultánea (cross-corr)»**: al activarla, el sujeto realiza una breve contracción simultánea con ambos antebrazos durante los 3 s y el software calcula el desfase exacto por correlación cruzada de envolventes RMS (`lag en ms` y coeficiente `r`). El reporte completo se guarda automáticamente en `sync_validation.json` dentro de la sesión.

---

## 4. Funcionalidades Desarrolladas e Ideas Biomédicas Incorporadas

### 4.0 ¿Cómo se obtiene la unidad de tiempo? (Cronómetro real vs conteo de muestras) y Soporte del Canal 2 (`A2`)

* **¿El eje X y los segundos se ven tipo "cronómetro" o por conteo de muestras?**
  * Es **tiempo real tipo cronómetro**, **NO** un cálculo de `índice_muestra / fs`.
  * **Cómo se obtiene exactamente:**
    1. El cronómetro principal de la app usa el reloj monotónico de alta resolución de Windows (`time.perf_counter_ns()`), inmune a ajustes de reloj del sistema.
    2. En los protocolos **v2** y **v1**, cada paquete del Arduino UNO R4 Minima incluye su marca temporal de hardware **`device_us = micros()`** (desenvuelta a 64 bits por `DeviceClock` para superar el rollover de 71.6 minutos).
    3. Al conectar, cada placa calibra su `offset_ns` respecto a `perf_counter_ns()` (refinado con rondas `PING/PONG` en v2 o pulso físico en `D2`).
    4. El instante de cada muestra graficada y guardada en `time_s_est` es:
       `time_s_est = ((device_us * 1000 + offset_ns) - start_ns) / 1e9`.
    5. Si ocurre una pérdida temporal de paquetes USB, el eje X **no se comprime ni se desfasa**: la gráfica inserta un hueco limpio (`NaN`) y el tiempo sigue alineado con clics, teclas, marcadores y video. *(Solo en el protocolo heredado Chords 500 Hz, al no emitir `micros()`, se aproxima mediante `contador × 2 ms`).*
  * Además, la interfaz incluye el botón **«⏱ ¿Cómo se obtiene la unidad de tiempo?»** en la pestaña 1 para consulta inmediata en el laboratorio.

* **Visualización y validación robusta del Canal 2 (`A2` / BioAmp EXG Pill) en cada conexión:**
  * Ahora puedes elegir de forma independiente **1 canal (`A0`) o 2 canales (`A0 + A2`)** para el Arduino Derecho (Mouse) y para el Arduino Izquierdo (Teclado) — soportando montajes simétricos o asimétricos (ej. Derecho=2 ch, Izquierdo=1 ch; o 1 solo Arduino con 2 canales).
  * **Cada vez que pulsas «Conectar»**, las gráficas se reconstruyen dinámicamente creando un panel dedicado para cada canal activo (`DER CH1 [A0]`, `DER CH2 [A2]`, `IZQ CH1 [A0]`, `IZQ CH2 [A2]`) con su propia señal filtrada, RMS de 100 ms, barra de telemetría RMS en tiempo real y botón de **↕ Auto-Escala Y (1 clic)**.
  * La **Validación de Sincronización** inspecciona también la saturación y el RMS basal del Canal 2 (`A2`), y tanto el **Reporte de Fatiga (`analisis_fatiga.png` / `fatiga_metricas.csv`)** como el **Visor Sincronizado Video+EMG (`visor_sincronizado.html`)** renderizan automáticamente `CH2` cuando existe.

### 4.1 Organización Flexible de Carpetas por Videojuego, Iniciales y Fecha
En la pestaña **«2. Sesión y Carpetas»**, puedes elegir cualquier carpeta base (persistida automáticamente en `esports_emg_config.json`), el videojuego (presets de Riot Games y otros + texto libre), iniciales del sujeto, fecha y etiqueta de partida, con **3 estructuras seleccionables**:
1. `Base / Videojuego / Iniciales_Fecha / Sesion_Hora` *(defecto)*
2. `Base / Iniciales_Fecha / Videojuego / Sesion_Hora`
3. `Base / Videojuego / Iniciales_Fecha_Sesion_Hora`

Jamás sobrescribe sesiones existentes (agrega sufijo automático si coincidiera el segundo exacto).

### 4.2 Bindeos Globales (sin Alt-Tab dentro del juego) + Mini-HUD Flotante
Implementados directamente con hooks nativos de Windows (`SetWindowsHookExW` en `ctypes`, sin librerías frágiles), funcionan incluso mientras juegas en pantalla completa sin bordes o ventana:

| Acción | Tecla por defecto | Qué realiza |
|---|---|---|
| Iniciar / Detener Grabación | **`F8`** | Arranca o detiene EMG bilateral + clics + teclas + video. |
| Inicio de Protocolo | **`F6`** | Marca `PROTOCOL_START` (línea verde discontinua en la línea temporal y archivo `intervals.csv`). |
| Fin de Protocolo | **`F7`** | Marca `PROTOCOL_END` y cierra el intervalo de protocolo activo. |
| Toggle Jugador Muerto | **`F9`** | 1ª pulsación: inicia estado **`☠ MUERTO`** (sombrea en rojo en tiempo real los 3 paneles). 2ª pulsación: cierra el intervalo muerto con su duración exacta. |
| Marcar Evento Personalizado | **`F10`** | Inserta marca puntual configurable (`teamfight`, `fatiga`, `dolor_muneca`, `pausa`, etc.). |
| **Guardar y Finalizar Seguro** | **`F12`** | Drena colas pendientes, cierra el video limpiamente (`q` en FFmpeg), vuelca todos los CSV, genera subtítulos `.srt`, escribe `metadata.json` atómicamente y verifica integridad SHA-256 en `session_integrity.json`. |

Todas las teclas se pueden **rebindear con un clic** en la pestaña **«3. Bindeos y Vista»**. Además incluye:
- **Beeps discretos opcionales** con tonos distintos por acción (para confirmar que la marca entró sin mirar la ventana).
- **Mini-HUD flotante arrastrable** (siempre encima del juego) mostrando: `● REC 00:12:34.5 | PROTO: ON | ☠ MUERTO / ● VIVO | VID ●`.

### 4.3 Grabación de Pantalla Sincronizada y Tolerante a Fallos (`gameplay.mp4`)
- Emplea **FFmpeg empaquetado directamente dentro del ejecutable** (`gdigrab` + `libx264 ultrafast`, baja carga de CPU para no afectar FPS del juego ni los 2000–4000 Hz de adquisición USB).
- Graba en **MP4 fragmentado (`+frag_keyframe+empty_moov+default_base_moof`)**: si el juego o Windows se cerraran inesperadamente, el archivo de video hasta el último segundo sigue siendo reproducible (cero pérdida de material).
- Guarda `video_sync.json` con el desplazamiento exacto entre el inicio del video y el reloj monotónico de la sesión EMG, y genera **`telemetria.srt`** (subtítulos sincronizados con el reloj EMG, estado de protocolo y vivo/muerto para VLC/MPV).

### 4.4 Ideas Adicionales Incorporadas para Acelerar el Estudio Biomédico
1. **Visor Interactivo Sincronizado Video + EMG (`visor_sincronizado.html`):**
   - Con un clic (pestaña 4), se genera una página HTML offline dentro de la sesión que muestra el **video `gameplay.mp4`** sincronizado con las gráficas interactivas de **Antebrazo Derecho (Mouse) + Antebrazo Izquierdo (Teclado) + Clics + Teclas + Periodos Muerto sombreados + Protocolo**.
   - **Sincronización bidireccional:** hacer clic en cualquier pico EMG salta el video a ese instante exacto; reproducir el video desplaza un cursor vertical rojo sobre todas las señales. Incluye botones de salto directo a cada muerte y marcador.
2. **Biomarcadores de Fatiga Muscular en Vivo y Post-Sesión (Metodología JASA — Luttmann):**
   - Calcula en tiempo real la **Frecuencia Mediana (MDF en Hz)** mediante densidad espectral de Welch (20–450 Hz) para ambos antebrazos.
   - El botón **«Generar Reporte de Fatiga Muscular»** produce:
     - `fatiga_metricas.csv`: tabla por ventanas de 2 s con `rms_adc`, `%MVC`, `mdf_hz`, `mnf_hz`, `events_per_min` (CPM/KPM), `is_dead` e `in_protocol`, lista para importar en R, SPSS o Python.
     - `analisis_fatiga.png`: figura multipanel con EMG+RMS bilateral, curva de tendencia MDF (**calculando la pendiente en Hz/min excluyendo automáticamente los periodos MUERTO**, ya que durante la muerte el jugador descansa y sesgaría la fatiga activa) y espectrograma tiempo-frecuencia (20–450 Hz).
3. **Calibración rápida MVC (5 s):**
   - Permite registrar la Contracción Voluntaria Máxima de cada antebrazo antes de la partida para normalizar la carga muscular en `%MVC` entre distintos jugadores.
4. **Registro de Teclado para Antebrazo Izquierdo con Filtro de Privacidad:**
   - Además de los clics del mouse (izquierdo, derecho, medio y botones laterales gaming `x1`/`x2`), registra pulsaciones del teclado (`keys.csv`) con modo **«Solo teclas de juego»** activado por defecto (`Q,W,E,R,D,F,A,S,1-7,Space,Shift,Ctrl,Tab,B,P,G,V`) para no registrar contraseñas ni chat personal.
5. **Medición de APM Bruto, APM Máximo (Peak 5s/10s) y EAPM Efectivo (`apm_engine.py`):**
   - Implementada sobre el **reloj real tipo cronómetro (`perf_counter_ns()`)**, asegurando comparabilidad exacta entre videojuegos sin distorsiones de reloj interno del juego, y 100 % pasiva a nivel SO (segura con Riot Vanguard).
   - **Qué cuenta:** cada pulsación (`press`) de clic del mouse (no cuenta mover el mouse sin clicar) y cada tecla de juego, excluyendo automáticamente los atajos propios de la app (`F6/F7/F8/F9/F10/F12`).
   - **Métricas calculadas en tiempo real (barra + Mini-HUD) y post-sesión (`apm_timeline.csv`, `metadata.json`, `fatiga_metricas.csv`, `analisis_fatiga.png` y `visor_sincronizado.html`):**
     - **APM Promedio Total** y **APM Promedio Activo** (excluyendo periodos `MUERTO`).
     - **APM Máximo (Peak)** en ventanas deslizantes de **5 s (`×12`)** y **10 s (`×6`)** para capturar picos en *teamfights*.
     - **EAPM (APM Efectivo)** y **% de Spam**: descarta repeticiones idénticas en `< 250 ms`, ciclos consecutivos de selección/grupo (`1-7`, `Tab`) sin orden intermedia en `< 500 ms` y órdenes canceladas con `Esc` en `< 200 ms`.
     - **Valor biomédico para prevención de fatiga:** permite contrastar la **brecha de spam (`APM − EAPM`)** contra la caída de la Frecuencia Mediana (**MDF**) y amplitud **RMS**, identificando si el exceso de clics innecesarios acelera la fatiga muscular sin mejorar el rendimiento efectivo.

---

## 5. Archivos Generados por Cada Sesión

```text
<CarpetaBase>/<Videojuego>/<Iniciales>_<Fecha>/<Sesion>_<Hora>/
├── emg_right.csv             # EMG antebrazo derecho (Mouse): seq, device_us, pc_est_ns, time_s_est, ADC, filtrada, RMS
├── emg_left.csv              # EMG antebrazo izquierdo (Teclado): misma estructura sincronizada
├── clicks.csv                # Clics globales del mouse (press/release, dedo asignado, time_s)
├── keys.csv                  # Teclas de juego del teclado (press/release, time_s)
├── markers.csv               # Marcas puntuales (PROTOCOL_START, PROTOCOL_END, DEAD_START/END, personalizadas)
├── intervals.csv             # Intervalos cerrados (periodos MUERTO y PROTOCOLO con start_s, end_s, duration_s)
├── gameplay.mp4              # Video de pantalla sincronizado (MP4 fragmentado anti-corrupción)
├── video_sync.json           # Offset exacto entre video y reloj monotónico EMG
├── telemetria.srt            # Subtítulos sincronizados para VLC/MPV
├── sync_validation.json      # Reporte completo de la validación de sincronización pre-medición
├── metadata.json             # Metadatos completos de sesión, sujeto, juego, MVC, pérdidas y conteos
├── session_integrity.json    # Verificación de tamaños y checksums SHA-256 al finalizar seguro
├── visor_sincronizado.html   # (Generado en 1 clic) Reproductor sincronizado Video + EMG + Eventos
├── analisis_fatiga.png       # (Generado en 1 clic) Gráfica multipanel EMG + MDF + Espectrograma
└── fatiga_metricas.csv       # (Generado en 1 clic) Métricas por ventana para estadística (R/Python/SPSS)
```

---

## 6. Guía Rápida de Uso

### Paso 1: Cargar el firmware en ambos Arduino UNO R4 Minima (recomendado)
1. Abre `Esports_EMG_Studio\arduino\esports_emg_r4_v2\esports_emg_r4_v2.ino` en Arduino IDE.
2. Selecciona placa **Arduino UNO R4 Minima** (paquete *Arduino Renesas UNO R4 Boards*) y súbelo a ambas placas.
   - *(Opcional)* Si ya tienes cargado `emg_capture.ino` de `emg_live-main` o `UNO-R4.ino` de Chords, **también funciona sin reflashear** dejando el protocolo en `auto`.
   - *(Opcional máxima precisión)* Conecta un cable entre pin `D2` de una placa y `D2` de la otra + `GND` común.

### Paso 2: Abrir el ejecutable
- Haz doble clic en **`Esports_EMG_Studio\dist\Esports_EMG_Studio\Esports_EMG_Studio.exe`** (o en el acceso directo `Abrir_Esports_EMG_Studio.bat` en la carpeta raíz).
- No necesitas instalar Python ni FFmpeg en otros PCs del laboratorio: lleva todo empaquetado dentro de `dist\Esports_EMG_Studio\`.

### Paso 3: Conectar y Validar Sincronización
1. En la pestaña **1. Hardware y Sync**, selecciona el puerto COM del **Brazo Derecho (Mouse)** y del **Brazo Izquierdo (Teclado)** (o elige protocolo **`demo`** para probar todo sin hardware).
2. Elige la frecuencia deseada (**2000 Hz** recomendado, o **4000 Hz** en 1 canal) y pulsa **Conectar**.
3. Pulsa **«✓ Validar Sincronización (3 s)»** y verifica que aparezca **`SYNC: VALIDADA ✓`**.
4. *(Opcional)* Pulsa **«Calibrar MVC (5 s)»** pidiendo al jugador una contracción máxima de 5 segundos.

### Paso 4: Configurar Carpeta y Jugar con Bindeos Globales
1. En **2. Sesión y Carpetas**, elige Videojuego, Iniciales, Etiqueta y activa la grabación de pantalla si la deseas.
2. Abre el videojuego. Sin salir del juego:
   - Pulsa **`F8`** para iniciar la grabación.
   - Pulsa **`F6`** al comenzar el protocolo formal.
   - Pulsa **`F9`** cuando el jugador muera y vuelve a pulsar **`F9`** al revivir.
   - Pulsa **`F10`** para marcar momentos clave (teamfight, fatiga, etc.).
   - Pulsa **`F7`** al terminar el protocolo.
   - Pulsa **`F12`** para **Guardar y Finalizar de forma segura** (verifica integridad y cierra video sin pérdidas).

### Paso 5: Analizar y Revisar Sincronizado
- En la pestaña **4. Análisis y Visor**, pulsa **«Abrir Visor Sincronizado Video + EMG (HTML)»** y **«Generar Reporte de Fatiga Muscular (PNG + CSV)»**.
