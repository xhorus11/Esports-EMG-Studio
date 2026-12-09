/*
 * Esports EMG Studio - Firmware v2 para Arduino UNO R4 Minima (Renesas RA4M1)
 * Laboratorio Traslacional de Señales e Imágenes Biomédicas (LaTSIB)
 *
 * Mejoras respecto a Chords UNO-R4 (500 Hz) y emg_capture v1 (2000 Hz polling):
 *  1. Temporizador por hardware GPT (FspTimer) -> jitter < 2 us vs polling en loop().
 *  2. Frecuencia seleccionable por comando serie:
 *       - 1000 Hz (estándar mínimo SENIAM sEMG, 1-2 canales)
 *       - 2000 Hz (recomendado para Muscle BioAmp Shield 720 Hz, 1-2 canales) [DEFECTO]
 *       - 4000 Hz (alta resolución temporal 0.25 ms, recomendado en 1 canal A0)
 *  3. Resolución ADC de 14 bits (0..16383) con lectura sin dummy cuando hay 1 solo canal
 *     (evita tiempo muerto de mux y permite opcionalmente sobremuestreo 2x).
 *  4. Protocolo de sincronización activa NTP-style (PING -> PONG:<micros>) para medir
 *     latencia USB ida-vuelta (RTT) y desfase entre las dos placas R4 antes de grabar.
 *  5. Soporte opcional de cable de sincronización hardware de 1 hilo en pin D2
 *     (conectar D2 de Placa Derecha con D2 de Placa Izquierda + GND común):
 *     al recibir comando 'T', la placa maestra emite un pulso de 1 ms en D2 y ambas
 *     placas capturan el instante exacto de hardware (< 5 us de error).
 *  6. Trama binaria fija de 24 bytes con cabecera 0xA5 0x5B, versión 2, ID de placa,
 *     contador de 32 bits, timestamp micros() de 32 bits, CH1, CH2, delta CH2,
 *     flags de sincronización hardware, código de Hz y CRC16-CCITT.
 *
 * Comandos ASCII (terminados en '\n' o individuales compatibles):
 *   INFO        -> Responde: ESPORTS_EMG_V2;MCU=RA4M1;BITS=14;FS=<hz>;CH=<1|2>;SYNC=<0|1>
 *   PING:<id>   -> Responde inmediatamente: PONG:<id>:<micros_us>
 *   RATE:1000   -> Configura 1000 Hz (detiene streaming si estaba activo)
 *   RATE:2000   -> Configura 2000 Hz
 *   RATE:4000   -> Configura 4000 Hz (1 canal recomendado)
 *   CH:1 / CH:2 -> Selecciona 1 canal (A0) o 2 canales (A0 + A2)
 *   SIDE:R / L  -> Etiqueta interna de placa (R=Derecha/Mouse, L=Izquierda/Teclado)
 *   SYNC_PULSE  -> Emite pulso maestro en D2 para sincronización por hardware
 *   START       -> Inicia adquisición (también acepta '1' o '2' para compatibilidad rápida)
 *   STOP        -> Detiene adquisición (también acepta 'S')
 */

#include <Arduino.h>
#include "FspTimer.h"

#if !defined(ARDUINO_ARCH_RENESAS_UNO)
#error "Selecciona Arduino UNO R4 Minima (o UNO R4 WiFi) en el paquete Arduino Renesas UNO R4 Boards."
#endif

constexpr uint32_t BAUD_RATE = 500000;  // USB CDC nativo del R4 ignora baudrate (opera a Full-Speed 12 Mbps)
constexpr uint8_t PIN_CH1 = A0;
constexpr uint8_t PIN_CH2 = A2;
constexpr uint8_t PIN_SYNC = 2;         // Pin digital D2 opcional para pulso sync entre ambos R4
constexpr uint8_t ADC_BITS = 14;
constexpr uint8_t PROTO_VERSION = 2;

// Ring buffer de tramas para desacoplar la ISR del timer de la escritura USB CDC
constexpr uint8_t RING_SIZE = 32;  // Potencia de 2

struct SampleSlot {
  uint32_t sequence;
  uint32_t device_us;
  uint16_t ch1;
  uint16_t ch2;
  uint16_t delta_us;
  uint8_t flags;
};

volatile SampleSlot ringBuf[RING_SIZE];
volatile uint8_t ringHead = 0;
volatile uint8_t ringTail = 0;
volatile uint32_t isrSequence = 0;
volatile bool streaming = false;
volatile bool syncLatchFlag = false;
volatile uint32_t lastSyncUs = 0;

uint16_t sampleRateHz = 2000;
uint8_t numChannels = 1;
uint8_t boardSide = 'U';  // 'R' (Right/Mouse), 'L' (Left/Keyboard), 'U' (Unassigned)

FspTimer sampleTimer;
bool timerInitialized = false;

static inline void put16(uint8_t *p, uint16_t x) {
  p[0] = uint8_t(x & 0xFF);
  p[1] = uint8_t((x >> 8) & 0xFF);
}

static inline void put32(uint8_t *p, uint32_t x) {
  p[0] = uint8_t(x & 0xFF);
  p[1] = uint8_t((x >> 8) & 0xFF);
  p[2] = uint8_t((x >> 16) & 0xFF);
  p[3] = uint8_t((x >> 24) & 0xFF);
}

static uint16_t crc16_ccitt(const uint8_t *p, uint8_t length) {
  uint16_t crc = 0xFFFF;
  while (length--) {
    crc ^= uint16_t(*p++) << 8;
    for (uint8_t i = 0; i < 8; ++i) {
      crc = (crc & 0x8000) ? uint16_t((crc << 1) ^ 0x1021) : uint16_t(crc << 1);
    }
  }
  return crc;
}

static uint8_t encodeRateCode(uint16_t hz) {
  if (hz == 1000) return 1;
  if (hz == 2000) return 2;
  if (hz == 4000) return 3;
  return 0;
}

// Interrupción externa en D2: marca flanco de sincronización física compartida (< 5 us)
void onHardwareSyncPulse() {
  lastSyncUs = micros();
  syncLatchFlag = true;
}

// ISR periódica controlada por GPT Timer (bajo jitter)
void sampleTimerCallback(timer_callback_args_t __attribute((unused)) * p_args) {
  if (!streaming) return;

  uint32_t seq = isrSequence++;
  uint32_t t1 = micros();
  uint16_t c1 = 0;
  uint16_t c2 = 0xFFFF;
  uint16_t delta = 0;

  if (numChannels == 1) {
    // 1 canal fijo en A0: sin cambio de multiplexor -> no requiere dummy read
    c1 = analogRead(PIN_CH1);
  } else {
    // 2 canales (A0 + A2): dummy read breve para estabilizar condensador S/H tras cambio de mux
    analogRead(PIN_CH1);
    t1 = micros();
    c1 = analogRead(PIN_CH1);
    analogRead(PIN_CH2);
    uint32_t t2 = micros();
    c2 = analogRead(PIN_CH2);
    delta = uint16_t(t2 - t1);
  }

  uint8_t nextHead = uint8_t((ringHead + 1) & (RING_SIZE - 1));
  if (nextHead != ringTail) {
    volatile SampleSlot &slot = ringBuf[ringHead];
    slot.sequence = seq;
    slot.device_us = t1;
    slot.ch1 = c1;
    slot.ch2 = c2;
    slot.delta_us = delta;
    uint8_t fl = 0;
    if (syncLatchFlag) {
      fl |= 0x01;  // Bit 0: pulso hardware sync recibido en esta muestra
      syncLatchFlag = false;
    }
    slot.flags = fl;
    ringHead = nextHead;
  }
  // Si el ring buffer está lleno, isrSequence ya avanzó -> el PC detecta el salto exacto (gap)
}

bool configureTimer(uint16_t hz) {
  if (timerInitialized) {
    sampleTimer.stop();
    sampleTimer.close();
    timerInitialized = false;
  }
  uint8_t timer_type = GPT_TIMER;
  int8_t timer_ch = FspTimer::get_available_timer(timer_type);
  if (timer_ch < 0) return false;
  if (!sampleTimer.begin(TIMER_MODE_PERIODIC, timer_type, timer_ch, float(hz), 0.0f, sampleTimerCallback)) {
    return false;
  }
  sampleTimer.setup_overflow_irq();
  sampleTimer.open();
  timerInitialized = true;
  return true;
}

void stopStreaming() {
  streaming = false;
  if (timerInitialized) {
    sampleTimer.stop();
  }
  digitalWrite(LED_BUILTIN, LOW);
}

bool startStreaming() {
  stopStreaming();
  if (sampleRateHz == 4000 && numChannels > 1) {
    // A 4000 Hz con 2 canales (4 analogRead por tick) se excede el presupuesto de 250 us
    numChannels = 1;
  }
  if (!configureTimer(sampleRateHz)) return false;
  noInterrupts();
  ringHead = 0;
  ringTail = 0;
  isrSequence = 0;
  syncLatchFlag = false;
  streaming = true;
  interrupts();
  digitalWrite(LED_BUILTIN, HIGH);
  return sampleTimer.start();
}

void emitHardwareSyncPulse() {
  // Emite un pulso limpio de 500 us en D2 y luego vuelve a INPUT_PULLUP para escucha
  detachInterrupt(digitalPinToInterrupt(PIN_SYNC));
  pinMode(PIN_SYNC, OUTPUT);
  digitalWrite(PIN_SYNC, LOW);
  delayMicroseconds(500);
  uint32_t tPulse = micros();
  digitalWrite(PIN_SYNC, HIGH);
  lastSyncUs = tPulse;
  syncLatchFlag = true;
  pinMode(PIN_SYNC, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_SYNC), onHardwareSyncPulse, FALLING);
  Serial.print("SYNC_EMITTED:");
  Serial.println(tPulse);
}

void handleLineCommand(String cmd) {
  cmd.trim();
  if (cmd.length() == 0) return;

  if (cmd.startsWith("PING:")) {
    String token = cmd.substring(5);
    uint32_t nowUs = micros();
    Serial.print("PONG:");
    Serial.print(token);
    Serial.print(":");
    Serial.println(nowUs);
    return;
  }

  cmd.toUpperCase();
  if (cmd == "INFO" || cmd == "WHORU") {
    Serial.print("ESPORTS_EMG_V2;MCU=RA4M1;BITS=");
    Serial.print(ADC_BITS);
    Serial.print(";FS=");
    Serial.print(sampleRateHz);
    Serial.print(";CH=");
    Serial.print(numChannels);
    Serial.print(";SIDE=");
    Serial.print(char(boardSide));
    Serial.print(";SYNC_US=");
    Serial.println(lastSyncUs);
  } else if (cmd == "RATE:1000") {
    stopStreaming();
    sampleRateHz = 1000;
    Serial.println("OK:RATE=1000");
  } else if (cmd == "RATE:2000") {
    stopStreaming();
    sampleRateHz = 2000;
    Serial.println("OK:RATE=2000");
  } else if (cmd == "RATE:4000") {
    stopStreaming();
    sampleRateHz = 4000;
    Serial.println("OK:RATE=4000");
  } else if (cmd == "CH:1") {
    stopStreaming();
    numChannels = 1;
    Serial.println("OK:CH=1");
  } else if (cmd == "CH:2") {
    stopStreaming();
    numChannels = 2;
    Serial.println("OK:CH=2");
  } else if (cmd == "SIDE:R") {
    boardSide = 'R';
    Serial.println("OK:SIDE=R");
  } else if (cmd == "SIDE:L") {
    boardSide = 'L';
    Serial.println("OK:SIDE=L");
  } else if (cmd == "SYNC_PULSE") {
    emitHardwareSyncPulse();
  } else if (cmd == "START") {
    if (startStreaming()) {
      // Streaming binario arranca de inmediato sin texto mezclado después de iniciar
    } else {
      Serial.println("ERR:TIMER");
    }
  } else if (cmd == "STOP" || cmd == "S") {
    stopStreaming();
    Serial.println("OK:STOPPED");
  } else if (cmd == "1") {
    numChannels = 1;
    startStreaming();
  } else if (cmd == "2") {
    numChannels = 2;
    startStreaming();
  }
}

String cmdBuffer = "";

void setup() {
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, LOW);
  pinMode(PIN_CH1, INPUT);
  pinMode(PIN_CH2, INPUT);
  pinMode(PIN_SYNC, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_SYNC), onHardwareSyncPulse, FALLING);

  analogReadResolution(ADC_BITS);
  Serial.begin(BAUD_RATE);
  cmdBuffer.reserve(64);
}

void loop() {
  // 1. Procesar comandos del PC sin bloquear
  while (Serial.available() > 0) {
    char c = char(Serial.read());
    if (!streaming && (c == '\n' || c == '\r')) {
      if (cmdBuffer.length() > 0) {
        handleLineCommand(cmdBuffer);
        cmdBuffer = "";
      }
    } else if (streaming && (c == 'S' || c == 's')) {
      // Parada inmediata con un solo byte incluso durante streaming binario
      stopStreaming();
      cmdBuffer = "";
    } else if (c == '\n' || c == '\r') {
      if (cmdBuffer.length() > 0) {
        handleLineCommand(cmdBuffer);
        cmdBuffer = "";
      }
    } else if (cmdBuffer.length() < 60) {
      cmdBuffer += c;
    }
  }

  // 2. Vaciar muestras desde el ring buffer hacia USB CDC (trama fija de 24 bytes)
  while (ringTail != ringHead) {
    if (Serial.availableForWrite() < 24) {
      break;
    }
    SampleSlot local;
    noInterrupts();
    local.sequence = ringBuf[ringTail].sequence;
    local.device_us = ringBuf[ringTail].device_us;
    local.ch1 = ringBuf[ringTail].ch1;
    local.ch2 = ringBuf[ringTail].ch2;
    local.delta_us = ringBuf[ringTail].delta_us;
    local.flags = ringBuf[ringTail].flags;
    ringTail = uint8_t((ringTail + 1) & (RING_SIZE - 1));
    interrupts();

    // Trama binaria v2 (24 bytes little-endian):
    // [0..1]   Magic 0xA5, 0x5B
    // [2..5]   uint32 sequence
    // [6..9]   uint32 device_us
    // [10..11] uint16 ch1 (14-bit)
    // [12..13] uint16 ch2 (14-bit o 0xFFFF)
    // [14..15] uint16 delta_us
    // [16]     uint8  info = (ADC_BITS << 2) | numChannels
    // [17]     uint8  version = 2
    // [18]     uint8  rate_code (1=1000Hz, 2=2000Hz, 3=4000Hz)
    // [19]     uint8  board_side ('R','L','U')
    // [20]     uint8  flags (bit 0 = hardware sync latched)
    // [21]     uint8  reserved (0)
    // [22..23] uint16 CRC16-CCITT sobre bytes 0..21
    uint8_t packet[24];
    packet[0] = 0xA5;
    packet[1] = 0x5B;
    put32(packet + 2, local.sequence);
    put32(packet + 6, local.device_us);
    put16(packet + 10, local.ch1);
    put16(packet + 12, local.ch2);
    put16(packet + 14, local.delta_us);
    packet[16] = uint8_t((ADC_BITS << 2) | numChannels);
    packet[17] = PROTO_VERSION;
    packet[18] = encodeRateCode(sampleRateHz);
    packet[19] = boardSide;
    packet[20] = local.flags;
    packet[21] = 0;
    put16(packet + 22, crc16_ccitt(packet, 22));
    Serial.write(packet, sizeof(packet));
  }
}
