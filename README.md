# Esports EMG Studio v2.0

Plataforma biomédica de adquisición **Dual Arduino UNO R4 Minima** desarrollada para el **Laboratorio Traslacional de Señales e Imágenes Biomédicas (LaTSIB)** en colaboración con estudios de prevención de fatiga muscular en deportes electrónicos (Esports).

Registra de forma sincronizada **sEMG bilateral** (Antebrazo Derecho = Mouse + Antebrazo Izquierdo = Teclado, 1 o 2 canales por placa a 1000 / 2000 / 4000 Hz), **clics del mouse**, **teclas de juego**, **APM / Peak APM / EAPM efectivo**, **periodos de jugador muerto**, **inicio/fin de protocolo** y **video de pantalla MP4 resistente a cortes**, con análisis post-sesión de fatiga (**JASA: MDF/MNF + RMS/%MVC + Espectrograma**) y un **Visor Interactivo Sincronizado Video + EMG (HTML)**.

---

## Descarga Rápida para Compañeros (Sin instalar Python)

Tienes **dos formas** de obtener el ejecutable listo para usar:
1. **Desde el repositorio directamente (`Code → Download ZIP` o `git clone`):**
   - El ejecutable compilado ya está incluido dentro del repositorio en [`dist/Esports_EMG_Studio/Esports_EMG_Studio.exe`](dist/Esports_EMG_Studio/Esports_EMG_Studio.exe).
   - Solo descomprime y haz doble clic en **`Abrir_Esports_EMG_Studio.bat`** (o directamente en `dist\Esports_EMG_Studio\Esports_EMG_Studio.exe`).
2. **O desde la sección Releases (paquete `.zip` compacto):**
   👉 **[Descargar Esports_EMG_Studio_v2.0_Windows.zip (Release v2.0.0)](https://github.com/xhorus11/Esports-EMG-Studio/releases/latest)**
3. Mira el video tutorial incluido (**9 min, español latino**) antes de tu primera medición:
   🎥 **[Tutorial_Esports_EMG_Studio.mp4](tutorial/Tutorial_Esports_EMG_Studio.mp4)**
4. Puedes probar todas las funciones sin hardware seleccionando protocolo **`demo`**.

---

## Documentación e Instructivo Completo

📘 **[DOCUMENTACION_TECNICA.md](DOCUMENTACION_TECNICA.md)** incluye:
- Ingeniería inversa y comparativa técnica con `Chords-Arduino-Firmware` y `emg_live`.
- Análisis de frecuencias de muestreo del **Arduino UNO R4 Minima** (1000 / 2000 / 4000 Hz, 14 bits, temporizador hardware `FspTimer`).
- Validación obligatoria de sincronización pre-medición (Hz reales, pérdidas, CRC16, saturación, jitter USB, deriva en ppm, `PING/PONG` RTT y soporte de cable hardware en pin `D2`).
- Explicación de la unidad de tiempo (reloj real tipo cronómetro `micros()` anclado a `perf_counter_ns()`).
- Medición de **APM bruto**, **Peak APM (5 s / 10 s)** y **EAPM efectivo** (descartando spam).
- Interpretación de biomarcadores de fatiga muscular (pendiente **MDF Hz/min** excluyendo tiempos muerto, **RMS / %MVC** y espectrograma 20–450 Hz).

---

## Firmware para Arduino UNO R4 Minima

El sketch optimizado **v2** se encuentra en:
- [`arduino/esports_emg_r4_v2/esports_emg_r4_v2.ino`](arduino/esports_emg_r4_v2/esports_emg_r4_v2.ino)

**Cómo cargarlo:**
1. Abre `esports_emg_r4_v2.ino` en **Arduino IDE**.
2. Selecciona **Arduino UNO R4 Minima** (paquete *Arduino Renesas UNO R4 Boards*) y súbelo a ambas placas.
3. *(Opcional)* El ejecutable en modo **`auto`** también es compatible sin reflashear con `emg_capture.ino` (`emg_live`) y con `UNO-R4.ino` (`Chords`).
4. *(Opcional máxima precisión)* Conecta un cable jumper entre el pin **`D2`** de ambas placas + **`GND`** común para sincronización por hardware (< 5 µs).

---

## Atajos Globales en Partida (Funcionan sin salir del juego)

Todos los atajos son rebindeables en la pestaña **3. Bindeos y Vista**:

| Tecla por defecto | Acción |
|---|---|
| **`F8`** | Iniciar / Detener grabación |
| **`F6`** | Marcar **Inicio de Protocolo** (línea verde en todas las gráficas) |
| **`F7`** | Marcar **Fin de Protocolo** (línea roja) |
| **`F9`** | **Toggle Jugador Muerto** (1ª vez sombrea en rojo; 2ª vez cierra el intervalo) |
| **`F10`** | Insertar marca personalizada (`teamfight`, `fatiga`, `dolor_muneca`, etc.) |
| **`F12`** | **Guardar y Finalizar Seguro** (cierra video MP4 sin corrupción y verifica integridad SHA-256) |

---

## Ejecución desde Código Fuente (Desarrolladores)

```powershell
python -m pip install -r requirements.txt
python main.py --demo
```

Para ejecutar la suite de pruebas automatizadas (`11` pruebas unitarias e integración):

```powershell
python -m unittest -v tests\test_suite.py
```

Para recompilar el ejecutable standalone (`.exe` con FFmpeg integrado):

```powershell
powershell -ExecutionPolicy Bypass -File .\build_exe.ps1
```

---

## Créditos

Desarrollado en el **Laboratorio Traslacional de Señales e Imágenes Biomédicas (LaTSIB)**, inspirado y construido sobre la experiencia previa con `Chords-Arduino-Firmware` (Upside Down Labs) y `emg_live`.
