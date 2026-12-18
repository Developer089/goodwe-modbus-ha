"""A simulated GoodWe ET hybrid that produces real Modbus register frames.

The simulation keeps a physically consistent state (PV strings, battery,
house load, grid, counters) and encodes it into the byte layout of the three
blocks that goodwe 0.4.10 reads from an ET inverter (running data 35100,
meter 36000, battery 37000). The frames are decoded by the library's own
sensor definitions, exactly as in production, so a corruption of the bytes
(shift, swapped registers, random bytes) produces the same values the
integration would receive.
"""

from __future__ import annotations

import math
import random
import struct
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from goodwe.et import ET
from goodwe.protocol import ModbusTcpReadCommand, ProtocolResponse

from custom_components.goodwe_modbus.validation import SensorInfo

from .helpers import TZ

UNIT = 247
# (first register, count) of the blocks read for a 10 kW ET.
BLOCKS: dict[str, tuple[int, int]] = {
    "running": (35100, 125),
    "meter": (36000, 45),
    "battery": (37000, 24),
}
_SENSOR_TUPLES = {
    "running": "_ET__all_sensors",
    "meter": "_ET__all_sensors_meter",
    "battery": "_ET__all_sensors_battery",
}


def _block_sensors(block: str) -> tuple[Any, ...]:
    first, count = BLOCKS[block]
    sensors = getattr(ET, _SENSOR_TUPLES[block])
    return tuple(
        s
        for s in sensors
        if s.offset == 0 or (first <= s.offset and s.offset + s.size_ // 2 <= first + count)
    )


SENSORS: dict[str, tuple[Any, ...]] = {block: _block_sensors(block) for block in BLOCKS}


def sensor_infos() -> list[SensorInfo]:
    """The SensorInfo of every simulated sensor, as catalog.build_infos makes them."""
    return [
        SensorInfo(s.id_, s.unit or "", s.kind.name if s.kind else None, s.name)
        for block in BLOCKS
        for s in SENSORS[block]
    ]


def decode(block: str, payload: bytes) -> dict[str, Any]:
    """Decode a block payload with the library, like Inverter._map_response."""
    first, count = BLOCKS[block]
    command = ModbusTcpReadCommand(UNIT, first, count)
    header = bytes([0, 1, 0, 0, 0, 3 + len(payload), UNIT, 3, len(payload) & 0xFF])
    response = ProtocolResponse(header + payload, command)
    values: dict[str, Any] = {}
    for sensor in SENSORS[block]:
        try:
            values[sensor.id_] = sensor.read(response)
        except ValueError:
            values[sensor.id_] = None
    return values


class _Regs:
    """Register writer for one block."""

    def __init__(self, block: str) -> None:
        self.first, self.count = BLOCKS[block]
        self.data = bytearray(self.count * 2)

    def _at(self, reg: int) -> int:
        return (reg - self.first) * 2

    def u16(self, reg: int, value: float) -> None:
        struct.pack_into(">H", self.data, self._at(reg), round(value) & 0xFFFF)

    def s16(self, reg: int, value: float) -> None:
        v = max(-32768, min(32767, round(value)))
        struct.pack_into(">h", self.data, self._at(reg), v)

    def u32(self, reg: int, value: float) -> None:
        struct.pack_into(">I", self.data, self._at(reg), int(value) & 0xFFFFFFFF)

    def s32(self, reg: int, value: float) -> None:
        struct.pack_into(">i", self.data, self._at(reg), round(value))

    def f32(self, reg: int, value: float) -> None:
        struct.pack_into(">f", self.data, self._at(reg), value)

    def stamp(self, reg: int, when: datetime) -> None:
        at = self._at(reg)
        self.data[at : at + 6] = bytes(
            [when.year - 2000, when.month, when.day, when.hour, when.minute, when.second]
        )


@dataclass
class EtState:
    """Physical state of the simulated installation."""

    soc: float = 55.0  # %
    capacity_kwh: float = 10.0
    # Energy counters in kWh (exact; the registers truncate them).
    e_total: float = 23_161.1
    e_total_exp: float = 10_480.3
    e_total_imp: float = 622.9
    e_load_total: float = 16_385.7
    e_bat_charge: float = 7_163.3
    e_bat_discharge: float = 4_259.1
    meter_exp: float = 10_574.28
    meter_imp: float = 3_018.55
    h_total: float = 21_012.0
    day: dict[str, float] = field(default_factory=lambda: dict.fromkeys(
        ("pv", "exp", "imp", "load", "charge", "discharge"), 0.0))
    day_date: Any = None
    cloud: float = 1.0
    cloud_until: datetime | None = None


class EtSimulator:
    """Step the installation and produce the three register blocks."""

    def __init__(self, seed: int = 0) -> None:
        self.rng = random.Random(seed)
        self.state = EtState()
        # Grid outage: the inverter feeds the house from its backup output.
        self.grid_lost = False

    # -- physics -------------------------------------------------------------

    def _pv_available(self, local: datetime) -> float:
        hour = local.hour + local.minute / 60 + local.second / 3600
        if hour < 5.5 or hour > 20.5:
            return 0.0
        clear = 9_600 * math.sin(math.pi * (hour - 5.5) / 15) ** 1.3
        st = self.state
        if st.cloud_until is None or local >= st.cloud_until:
            # Clouds come and go abruptly every 30 s to 5 minutes.
            st.cloud = self.rng.choice((1.0, 1.0, 0.9, 0.35, 0.15))
            st.cloud_until = local + timedelta(seconds=self.rng.randint(30, 300))
        return clear * st.cloud

    @staticmethod
    def _load(local: datetime) -> float:
        hour = local.hour + local.minute / 60
        load = 280.0 if hour < 6 or hour > 23 else 420.0
        if 7.0 <= hour < 7.05 or 12.0 <= hour < 12.05 or 18.0 <= hour < 18.05:
            load += 2_000  # kettle
        if 17.0 <= hour < 18.0:
            load += 3_500  # oven
        if 18.5 <= hour < 20.5:
            load += 11_000  # wallbox
        if int(hour * 60) % 120 < 30:
            load += 2_800  # heat pump cycle
        return load

    def step(self, now: datetime, dt: float) -> dict[str, bytearray]:
        """Advance by ``dt`` seconds and return the block payloads at ``now``."""
        st = self.state
        rng = self.rng
        local = now.astimezone(TZ).replace(tzinfo=None)
        if st.day_date != local.date():
            st.day = dict.fromkeys(st.day, 0.0)
            st.day_date = local.date()
        pv = self._pv_available(local)
        load = self._load(local)
        # Battery covers the difference within 8 kW and the SoC limits.
        need = load / 0.97 - pv
        if need > 0:
            bat = min(need, 8_000.0) if st.soc > 10 else 0.0
        else:
            bat = max(need, -8_000.0) if st.soc < 100 else 0.0
        if self.grid_lost:
            # Off grid: PV is curtailed to what the house and battery take.
            pv = max(0.0, min(pv, load / 0.97 - bat))
        dc = pv + bat
        inverter_ac = 0.97 * dc - 30.0
        grid = 0.0 if self.grid_lost else inverter_ac - load  # + export
        hours = dt / 3600
        st.soc = min(100.0, max(0.0, st.soc - bat / 1000 * hours / st.capacity_kwh * 100))

        # Strings: 55 / 45 %, 580 V while producing.
        strings = []
        for share in (0.55, 0.45):
            p = pv * share
            v = 580.0 + rng.uniform(-8, 8) if p > 20 else (0.0 if pv == 0 else 45.0)
            i = round(p / v, 1) if v else 0.0
            strings.append((round(v, 1), i, round(v * i)))
        ppv = sum(s[2] for s in strings)
        vbat = round(51.2 + (st.soc - 50) / 50 * 2 - bat / 8_000, 1)
        ibat = round(bat / vbat, 1)
        pbat = round(vbat * ibat)
        house = ppv + pbat - round(grid)  # as the library calculates it

        # Counters.
        st.e_total += ppv / 1000 * hours
        st.day["pv"] += ppv / 1000 * hours
        st.e_load_total += max(house, 0) / 1000 * hours
        st.day["load"] += max(house, 0) / 1000 * hours
        if pbat < 0:
            st.e_bat_charge += -pbat / 1000 * hours
            st.day["charge"] += -pbat / 1000 * hours
        else:
            st.e_bat_discharge += pbat / 1000 * hours
            st.day["discharge"] += pbat / 1000 * hours
        if grid > 0:
            st.e_total_exp += grid / 1000 * hours
            st.meter_exp += grid / 1000 * hours
            st.day["exp"] += grid / 1000 * hours
        else:
            st.e_total_imp += -grid / 1000 * hours
            st.meter_imp += -grid / 1000 * hours
            st.day["imp"] += -grid / 1000 * hours
        if ppv > 0:
            st.h_total += hours

        r = _Regs("running")
        r.stamp(35100, local)
        for n, (v, i, p) in enumerate(strings):
            base = 35103 + 4 * n
            r.u16(base, v * 10)
            r.u16(base + 1, i * 10)
            r.u32(base + 2, p)
        r.u16(35120, 0x0202 if pv else 0)
        lost = self.grid_lost
        backup = [round(231.0 + rng.uniform(-2, 2) + d, 1) for d in (0.0, 1.5, -1.0)]
        vgrid = [0.0, 0.0, 0.0] if lost else backup
        freq = round(50.0 + rng.uniform(-0.03, 0.03), 2)
        # The inverter measures each phase over a short window: on a real
        # GW10K-ET they scatter by tenths of a Hz around the meter's value.
        phase_freq = [round(freq + rng.uniform(-0.3, 0.3), 2) for _ in range(3)]
        phase = 0 if lost else round(inverter_ac / 3)
        for n, base in enumerate((35121, 35126, 35131)):
            r.u16(base, vgrid[n] * 10)
            r.u16(base + 1, round(abs(phase) / vgrid[n], 1) * 10 if vgrid[n] else 0)
            r.s16(base + 2, 0 if lost else phase_freq[n] * 100)
            r.s16(base + 4, phase)
        r.u16(35136, 0 if lost else 1)
        r.s16(35138, 3 * phase)
        r.s16(35140, round(grid))
        r.s16(35142, 0 if lost else 120)
        r.s16(35144, round(abs(inverter_ac)) + 50)
        backup_phase = round(load / 3) if lost else 0
        for n, base in enumerate((35145, 35151, 35157)):
            r.u16(base, backup[n] * 10)
            r.u16(base + 1, round(backup_phase / backup[n], 1) * 10)
            r.s16(base + 2, phase_freq[n] * 100)
            r.s16(base + 5, backup_phase)
        load_phase = round(load / 3)
        for reg in (35164, 35166, 35168):
            r.s16(reg, load_phase)
        r.s16(35170, 3 * backup_phase)
        r.s16(35172, 3 * load_phase)
        r.u16(35173, round(100 * 3 * backup_phase / 10_000))
        temp = 30.0 + abs(dc) / 1000
        r.s16(35174, (temp - 3) * 10)
        r.s16(35175, (temp + 2) * 10)
        r.s16(35176, temp * 10)
        r.u16(35178, 3_800)
        r.u16(35179, 1_900)
        r.u16(35180, vbat * 10)
        r.s16(35181, ibat * 10)
        r.s32(35182, pbat)
        r.u16(35184, 2 if pbat < 0 else (1 if pbat > 0 else 0))
        r.u16(35187, 1)
        r.u32(35191, math.floor(st.e_total * 10))
        r.u32(35193, math.floor(st.day["pv"] * 10))
        r.u32(35195, math.floor(st.e_total_exp * 10))
        r.u32(35197, math.floor(st.h_total))
        r.u16(35199, math.floor(st.day["exp"] * 10))
        r.u32(35200, math.floor(st.e_total_imp * 10))
        r.u16(35202, math.floor(st.day["imp"] * 10))
        r.u32(35203, math.floor(st.e_load_total * 10))
        r.u16(35205, math.floor(st.day["load"] * 10))
        r.u32(35206, math.floor(st.e_bat_charge * 10))
        r.u16(35208, math.floor(st.day["charge"] * 10))
        r.u32(35209, math.floor(st.e_bat_discharge * 10))
        r.u16(35211, math.floor(st.day["discharge"] * 10))

        m = _Regs("meter")
        m.u16(36000, 1)
        m.u16(36001, 80)
        m.u16(36004, 1)
        grid_phase = round(grid / 3)
        for reg in (36005, 36006, 36007):
            m.s16(reg, grid_phase)
        m.s16(36008, 3 * grid_phase)
        m.s16(36009, 0 if lost else 150)
        q_phase = 0 if lost else 50
        # A real meter: the phases carry distortion power (S^2 = P^2 + Q^2 +
        # D^2, up to ~200 VA at low load), the total S is the sum of the phase
        # S, and the power factor is sampled a moment apart from P (+-20 W).
        dist = [0.0 if lost else rng.uniform(0, 200) for _ in range(3)]
        s_phase = [math.sqrt(grid_phase**2 + q_phase**2 + d**2) for d in dist]
        s_all = [*s_phase, sum(s_phase)]
        for n, reg in enumerate((36010, 36011, 36012, 36013)):
            p_ = 3 * grid_phase if n == 3 else grid_phase
            p_seen = p_ + (rng.uniform(-20, 20) if p_ else 0)
            m.s16(reg, max(-1000, min(1000, 1000 * p_seen / s_all[n])) if s_all[n] else 0)
        m.s16(36014, 0 if lost else freq * 100)
        m.f32(36015, st.meter_exp * 1000)
        m.f32(36017, st.meter_imp * 1000)
        for reg in (36019, 36021, 36023):
            m.s32(reg, grid_phase)
        m.s32(36025, 3 * grid_phase)
        # Reactive and apparent power per phase and in total.
        for n, reg in enumerate((36027, 36029, 36031, 36033)):
            q_ = 3 * q_phase if n == 3 else q_phase
            m.s32(reg, q_)
            m.s32(reg + 8, s_all[n])
        m.u16(36043, 1)

        b = _Regs("battery")
        b.u16(37000, 255)
        b.u16(37003, 220)
        b.u16(37004, 100)
        b.u16(37005, 100)
        b.u16(37007, round(st.soc))
        b.u16(37008, 98)
        b.u16(37009, 4)
        b.u16(37020, 230)
        b.u16(37021, 215)
        b.u16(37022, 3_350)
        b.u16(37023, 3_310)
        return {"running": r.data, "meter": m.data, "battery": b.data}


def decode_all(blocks: dict[str, bytes]) -> dict[str, Any]:
    """Decode every block of a poll into one dict, like read_runtime_data."""
    values: dict[str, Any] = {}
    for block, payload in blocks.items():
        values.update(decode(block, bytes(payload)))
    return values


# -- corruptions ----------------------------------------------------------------

CORRUPTIONS = ("shift", "swap_words", "swap_longs", "random_bytes", "stale_tail", "exception")


def corrupt(
    rng: random.Random, payload: bytes, kind: str, stale: bytes | None = None
) -> bytes:
    """Return a corrupted copy of a block payload of the same length."""
    data = bytearray(payload)
    size = len(data)
    if kind == "shift":
        # 1-5 foreign bytes inserted at a random position, the rest pushed out.
        k = rng.randint(1, 5)
        at = rng.randrange(0, size - 8)
        extra = bytes(rng.randrange(256) for _ in range(k))
        data = (data[:at] + extra + data[at:])[:size]
    elif kind == "exception":
        # The real case: unit 247 + exception 83 02 (+ CRC) inside the data.
        at = rng.randrange(0, size - 8)
        data = (data[:at] + bytes([0xF7, 0x83, 0x02, 0xC1, 0x31]) + data[at:])[:size]
    elif kind in ("swap_words", "swap_longs"):
        width = 2 if kind == "swap_words" else 4
        slots = size // width
        a, b = rng.sample(range(slots), 2)
        a, b = a * width, b * width
        data[a : a + width], data[b : b + width] = data[b : b + width], data[a : a + width]
    elif kind == "random_bytes":
        for _ in range(rng.randint(1, 6)):
            data[rng.randrange(size)] = rng.randrange(256)
    elif kind == "stale_tail" and stale is not None:
        at = rng.randrange(0, size)
        data[at:] = stale[at:]
    return bytes(data)
