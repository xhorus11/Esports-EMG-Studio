"""Protocolos binarios unificados para Arduino UNO R4 Minima:
- v2: Esports EMG Studio (24 bytes, 0xA5 0x5B, 1000/2000/4000 Hz, 1-2 ch, CRC16, HW sync flag)
- v1: emg_live-main / emg_capture.ino (20 bytes, 0xA5 0x5A, 2000 Hz, 1-2 ch, CRC16)
- chords: Chords-Arduino-Firmware UNO-R4.ino (16 bytes, 0xC7 0x7C, 500 Hz, 6 ch, sin CRC)
"""
from __future__ import annotations

import binascii
from dataclasses import dataclass
import struct

BAUD_V2 = 500000
BAUD_V1 = 500000
BAUD_CHORDS = 230400

MAGIC_V2 = b"\xa5\x5b"
MAGIC_V1 = b"\xa5\x5a"
MAGIC_CHORDS = b"\xc7\x7c"

FRAME_V2 = struct.Struct("<2sIIHHHBBBBBBH")  # 24 bytes
FRAME_V1 = struct.Struct("<2sIIHHHBBH")      # 20 bytes
FRAME_CHORDS = struct.Struct(">2sB6HB")      # 16 bytes (big-endian)

RATE_CODE_TO_HZ = {1: 1000, 2: 2000, 3: 4000}
HZ_TO_RATE_CODE = {1000: 1, 2000: 2, 4000: 3}


@dataclass(frozen=True)
class Packet:
    sequence: int
    micros: int
    ch1: int
    ch2: int
    delta_us: int
    channels: int
    adc_bits: int
    protocol: str = "v2"
    sample_rate_hz: int = 2000
    board_side: str = "U"
    hw_sync: bool = False


def crc16_ccitt(data: bytes) -> int:
    return binascii.crc_hqx(data, 0xFFFF)


def encode_v2(packet: Packet) -> bytes:
    rate_code = HZ_TO_RATE_CODE.get(packet.sample_rate_hz, 2)
    side_byte = ord(packet.board_side[0]) if packet.board_side else ord("U")
    flags = 0x01 if packet.hw_sync else 0x00
    raw = FRAME_V2.pack(
        MAGIC_V2,
        packet.sequence & 0xFFFFFFFF,
        packet.micros & 0xFFFFFFFF,
        packet.ch1 & 0xFFFF,
        packet.ch2 & 0xFFFF,
        packet.delta_us & 0xFFFF,
        ((packet.adc_bits & 0x3F) << 2) | (packet.channels & 0x03),
        2,
        rate_code,
        side_byte,
        flags,
        0,
        0,
    )
    return raw[:-2] + struct.pack("<H", crc16_ccitt(raw[:-2]))


def encode_v1(packet: Packet) -> bytes:
    raw = FRAME_V1.pack(
        MAGIC_V1,
        packet.sequence & 0xFFFFFFFF,
        packet.micros & 0xFFFFFFFF,
        packet.ch1 & 0xFFFF,
        packet.ch2 & 0xFFFF,
        packet.delta_us & 0xFFFF,
        ((packet.adc_bits & 0x3F) << 2) | (packet.channels & 0x03),
        1,
        0,
    )
    return raw[:-2] + struct.pack("<H", crc16_ccitt(raw[:-2]))


def encode_chords(packet: Packet) -> bytes:
    # Muscle BioAmp Shield: CH1 = A0 (índice 0), CH2 STEMMA EXG Pill = A2 (índice 2)
    c2 = packet.ch2 if packet.channels >= 2 and packet.ch2 < 16384 else 0
    return FRAME_CHORDS.pack(
        MAGIC_CHORDS,
        packet.sequence & 0xFF,
        packet.ch1 & 0x3FFF,
        0,
        c2 & 0x3FFF,
        0, 0, 0,
        0x01,
    )


class ProtocolParser:
    """Decodificador tolerante a ruido con resincronización y verificación CRC."""

    def __init__(self, protocol: str = "v2", expected_channels: int = 1):
        if protocol not in ("v2", "v1", "chords"):
            raise ValueError(f"Protocolo no soportado: {protocol}")
        self.protocol = protocol
        self.expected_channels = expected_channels
        self.buffer = bytearray()
        self.bad_frames = 0
        self.discarded_bytes = 0
        self._chords_seq_ext = 0
        self._chords_last_byte = None

    def feed(self, data: bytes) -> list[Packet]:
        if not data:
            return []
        self.buffer.extend(data)
        if self.protocol == "v2":
            return self._parse_v2()
        if self.protocol == "v1":
            return self._parse_v1()
        return self._parse_chords()

    def _parse_v2(self) -> list[Packet]:
        out: list[Packet] = []
        size = FRAME_V2.size
        while len(self.buffer) >= size:
            idx = self.buffer.find(MAGIC_V2)
            if idx < 0:
                self.discarded_bytes += len(self.buffer) - 1
                del self.buffer[:-1]
                break
            if idx > 0:
                self.discarded_bytes += idx
                del self.buffer[:idx]
            if len(self.buffer) < size:
                break
            raw = bytes(self.buffer[:size])
            _, seq, us, c1, c2, delta, info, ver, rate_code, side_b, flags, _res, crc = FRAME_V2.unpack(raw)
            channels, bits = info & 3, info >> 2
            fs = RATE_CODE_TO_HZ.get(rate_code, 0)
            valid = (
                ver == 2
                and channels in (1, 2)
                and bits == 14
                and fs in (1000, 2000, 4000)
                and c1 < (1 << bits)
                and delta < 1000
                and ((channels == 1 and c2 == 65535 and delta == 0) or (channels == 2 and c2 < (1 << bits)))
                and crc == crc16_ccitt(raw[:-2])
            )
            if not valid:
                self.bad_frames += 1
                del self.buffer[0]
                continue
            del self.buffer[:size]
            side = chr(side_b) if side_b in (ord("R"), ord("L"), ord("U")) else "U"
            out.append(Packet(
                sequence=seq,
                micros=us,
                ch1=c1,
                ch2=c2,
                delta_us=delta,
                channels=channels,
                adc_bits=bits,
                protocol="v2",
                sample_rate_hz=fs,
                board_side=side,
                hw_sync=bool(flags & 0x01),
            ))
        return out

    def _parse_v1(self) -> list[Packet]:
        out: list[Packet] = []
        size = FRAME_V1.size
        while len(self.buffer) >= size:
            idx = self.buffer.find(MAGIC_V1)
            if idx < 0:
                self.discarded_bytes += len(self.buffer) - 1
                del self.buffer[:-1]
                break
            if idx > 0:
                self.discarded_bytes += idx
                del self.buffer[:idx]
            if len(self.buffer) < size:
                break
            raw = bytes(self.buffer[:size])
            _, seq, us, c1, c2, delta, info, ver, crc = FRAME_V1.unpack(raw)
            channels, bits = info & 3, info >> 2
            valid = (
                ver == 1
                and channels in (1, 2)
                and bits == 14
                and c1 < (1 << bits)
                and delta < 500
                and ((channels == 1 and c2 == 65535 and delta == 0) or (channels == 2 and c2 < (1 << bits)))
                and crc == crc16_ccitt(raw[:-2])
            )
            if not valid:
                self.bad_frames += 1
                del self.buffer[0]
                continue
            del self.buffer[:size]
            out.append(Packet(
                sequence=seq,
                micros=us,
                ch1=c1,
                ch2=c2,
                delta_us=delta,
                channels=channels,
                adc_bits=bits,
                protocol="v1",
                sample_rate_hz=2000,
                board_side="U",
                hw_sync=False,
            ))
        return out

    def _parse_chords(self) -> list[Packet]:
        out: list[Packet] = []
        size = FRAME_CHORDS.size
        while len(self.buffer) >= size:
            idx = self.buffer.find(MAGIC_CHORDS)
            if idx < 0:
                self.discarded_bytes += len(self.buffer) - 1
                del self.buffer[:-1]
                break
            if idx > 0:
                self.discarded_bytes += idx
                del self.buffer[:idx]
            if len(self.buffer) < size:
                break
            raw = bytes(self.buffer[:size])
            _, counter, ch_a0, ch_a1, ch_a2, _c4, _c5, _c6, end_byte = FRAME_CHORDS.unpack(raw)
            # En Muscle BioAmp Shield + EXG Pill, CH1 es A0 y CH2 (STEMMA Analog) es A2.
            # Si A2 está en 0 pero A1 tiene señal, usa A1 como respaldo automático.
            ch1 = ch_a0
            ch2 = ch_a2 if ch_a2 > 0 else ch_a1
            valid = end_byte == 0x01 and ch1 < 16384 and ch2 < 16384
            if not valid:
                self.bad_frames += 1
                del self.buffer[0]
                continue
            del self.buffer[:size]
            if self._chords_last_byte is None:
                self._chords_seq_ext = counter
            else:
                diff = (counter - self._chords_last_byte) & 0xFF
                if diff == 0:
                    diff = 256
                self._chords_seq_ext += diff
            self._chords_last_byte = counter
            ch_count = 2 if self.expected_channels == 2 else 1
            out.append(Packet(
                sequence=self._chords_seq_ext,
                micros=(self._chords_seq_ext * 2000) & 0xFFFFFFFF,  # 500 Hz -> 2000 us nominal
                ch1=ch1,
                ch2=ch2 if ch_count == 2 else 65535,
                delta_us=0,
                channels=ch_count,
                adc_bits=14,
                protocol="chords",
                sample_rate_hz=500,
                board_side="U",
                hw_sync=False,
            ))
        return out
