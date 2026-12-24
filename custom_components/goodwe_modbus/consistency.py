"""Physical cross-checks between the values of one poll.

This module is pure: it imports neither Home Assistant nor the ``goodwe``
library. The validator calls :func:`frame_checks` with the numeric values of a
poll that passed the per-sensor checks. A corrupted frame (bytes shifted by a
few positions, registers swapped, random bytes) usually keeps every single
value inside its range, but breaks the relations between neighbouring
registers: power = voltage x current, the total = the sum of the phases, and
the DC input of the inverter = its AC output plus losses.

Every check is evaluated only when all of its sensors are present in the poll,
so a model without some of the registers simply skips the check. The
tolerances cover register resolution, the time skew between registers of one
frame and conversion losses; they are deliberately wide, because a corrupted
frame breaks these relations by far more than real data does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

# Power = voltage x current (DC strings and battery).
VI_REL_TOL = 0.10
VI_ABS_TOL_W = 80.0
# AC phase power can be lower than V x I (reactive power), never higher.
AC_VI_FACTOR = 1.10
AC_VI_ABS_TOL_W = 100.0
# Total power = sum of the phases.
SUM_REL_TOL = 0.05
SUM_ABS_TOL_W = 100.0
# DC input (PV + battery) = AC output (+ backup output) + losses.
BALANCE_REL_TOL = 0.25
BALANCE_RATED_TOL = 0.05
BALANCE_ABS_TOL_W = 150.0
# A grid voltage at or above this means the grid is there: its frequency
# cannot be 0.
GRID_PRESENT_V = 180.0
# No current flows without voltage (PV string, battery).
NO_VOLTAGE_V = 20.0
NO_CURRENT_A = 0.5
# All frequencies measured on one grid agree. The inverter measures each phase
# over a short window and the registers are read in different blocks, a moment
# apart: on a GW10K-ET the phases of one grid were seen up to 0.6 Hz apart,
# while the meter stayed within 0.06 Hz of 50 Hz and every inverter phase
# within 0.32 Hz of the meter. With a meter its frequency is the reference;
# without one the spread of all frequencies is limited.
FREQ_AGREE_HZ = 0.5
FREQ_SPREAD_HZ = 1.0
# The backup output follows the grid voltage while the grid is there.
BACKUP_AGREE_V = 10.0
# The phases of one grid differ by at most this much.
PHASE_AGREE_V = 25.0
# Power flowing through a phase needs a power factor that is not ~0.
PF_POWER_W = 500.0
PF_MIN = 0.1
# |pf| x S = |P| (meter). The meter refreshes P, S and the power factor at
# slightly different moments. Below 100-200 W the power factor is unstable:
# at a few hundred VA of mostly reactive load it jumps by tenths, and while a
# load switches it lags P by up to ~100 W (seen: -0.263 x 400 VA with 6 W).
PF_REL_TOL = 0.03
PF_ABS_TOL = 100.0
# A phase current needs apparent power: V x I <= 4 |P| + |Q| + 300 VA.
CURRENT_P_FACTOR = 4.0
CURRENT_ABS_TOL_VA = 300.0
# The DC bus is charged while the inverter converts power.
DC_BUS_POWER_W = 200.0
DC_BUS_MIN_V = 50.0
# Backup load in % of the rated power.
UPS_LOAD_TOL_PCT = 15.0
# Apparent power: S >= sqrt(P^2 + Q^2). S also carries the distortion power of
# non-linear loads (S^2 = P^2 + Q^2 + D^2), which is large at low load: a
# phase with 150 VA of P and Q was seen at 340 VA.
TRIANGLE_REL_TOL = 0.05
TRIANGLE_ABS_TOL = 60.0
TRIANGLE_DISTORTION_REL = 0.25
TRIANGLE_DISTORTION_VA = 300.0
# The grid power is read twice, in the running and in the meter block.
GRID_BLOCKS_REL_TOL = 0.10
GRID_BLOCKS_ABS_TOL_W = 300.0


@dataclass(frozen=True, slots=True)
class CheckFailure:
    """One violated relation."""

    check: str
    keys: tuple[str, ...]
    detail: str


@dataclass(slots=True)
class CheckReport:
    """Result of all checks of one poll."""

    evaluated: dict[str, tuple[str, ...]]
    failures: list[CheckFailure]

    @property
    def passed_keys(self) -> set[str]:
        """Keys that took part in at least one passed check."""
        failed = {f.check for f in self.failures}
        return {
            key
            for name, keys in self.evaluated.items()
            if name not in failed
            for key in keys
        }


def _fmt(value: float) -> str:
    return f"{value:.0f}"


def frame_checks(
    values: Mapping[str, float],
    rated_power_w: float,
    enabled: Callable[[str], bool] = lambda _name: True,
) -> CheckReport:
    """Evaluate every applicable cross-check on the numeric values of a poll."""
    report = CheckReport(evaluated={}, failures=[])

    def have(*keys: str) -> bool:
        return all(key in values for key in keys)

    def run(name: str, keys: tuple[str, ...], ok: bool, detail: str) -> None:
        if not enabled(name):
            return
        report.evaluated[name] = keys
        if not ok:
            report.failures.append(CheckFailure(name, keys, detail))

    # DC strings: ppvN = vpvN x ipvN.
    for n in range(1, 17):
        p, v, i = f"ppv{n}", f"vpv{n}", f"ipv{n}"
        if not have(p, v, i):
            continue
        expected = values[v] * values[i]
        actual = values[p]
        tol = VI_REL_TOL * max(abs(actual), abs(expected)) + VI_ABS_TOL_W
        dead = values[v] < NO_VOLTAGE_V and abs(values[i]) > NO_CURRENT_A
        run(
            f"pv{n}_power",
            (p, v, i),
            abs(actual - expected) <= tol and not dead,
            f"{p} {_fmt(actual)} W, {v} {values[v]:g} V, {i} {values[i]:g} A",
        )

    # Battery: |pbattery| = |vbattery x ibattery| (sign conventions differ).
    for p, v, i, name in (
        ("pbattery1", "vbattery1", "ibattery1", "battery_power"),
        ("pbattery2", "vbattery2", "ibattery2", "battery2_power"),
    ):
        if not have(p, v, i):
            continue
        expected = abs(values[v] * values[i])
        actual = abs(values[p])
        tol = VI_REL_TOL * max(actual, expected) + VI_ABS_TOL_W
        dead = values[v] < NO_VOLTAGE_V and abs(values[i]) > NO_CURRENT_A
        run(
            name,
            (p, v, i),
            abs(actual - expected) <= tol and not dead,
            f"|{p}| {_fmt(actual)} W != |{v} x {i}| = {_fmt(expected)} W",
        )

    # AC phases: |P| <= V x I (+ tolerance).
    for p, v, i, name in (
        ("pgrid", "vgrid", "igrid", "ac1_power"),
        ("pgrid2", "vgrid2", "igrid2", "ac2_power"),
        ("pgrid3", "vgrid3", "igrid3", "ac3_power"),
        ("backup_p1", "backup_v1", "backup_i1", "backup1_power"),
        ("backup_p2", "backup_v2", "backup_i2", "backup2_power"),
        ("backup_p3", "backup_v3", "backup_i3", "backup3_power"),
    ):
        if not have(p, v, i):
            continue
        apparent = abs(values[v] * values[i])
        actual = abs(values[p])
        run(
            name,
            (p, v, i),
            actual <= AC_VI_FACTOR * apparent + AC_VI_ABS_TOL_W,
            f"|{p}| {_fmt(actual)} W > {v} x {i} = {_fmt(apparent)} VA",
        )

    # Totals = sum of phases.
    for total, phases, name in (
        ("total_inverter_power", ("pgrid", "pgrid2", "pgrid3"), "inverter_phase_sum"),
        ("load_ptotal", ("load_p1", "load_p2", "load_p3"), "load_phase_sum"),
        ("backup_ptotal", ("backup_p1", "backup_p2", "backup_p3"), "backup_phase_sum"),
        ("active_power_total", ("active_power1", "active_power2", "active_power3"),
         "meter_phase_sum"),
        ("meter_active_power_total",
         ("meter_active_power1", "meter_active_power2", "meter_active_power3"),
         "meter_phase_sum_32"),
    ):
        if not have(total, *phases):
            continue
        summed = sum(values[k] for k in phases)
        actual = values[total]
        tol = SUM_REL_TOL * max(abs(actual), abs(summed)) + SUM_ABS_TOL_W
        run(
            name,
            (total, *phases),
            abs(actual - summed) <= tol,
            f"{total} {_fmt(actual)} W != sum of phases {_fmt(summed)} W",
        )

    # DC input = AC output + losses. Whether the total inverter power already
    # contains the backup output differs between firmware versions, so both
    # readings are accepted.
    if have("ppv", "pbattery1", "total_inverter_power"):
        dc = values["ppv"] + values["pbattery1"]
        ac_low = values["total_inverter_power"]
        ac_high = ac_low + max(0.0, values.get("backup_ptotal", 0.0))
        keys: tuple[str, ...] = ("ppv", "pbattery1", "total_inverter_power")
        if "backup_ptotal" in values:
            keys = (*keys, "backup_ptotal")
        scale = max(abs(dc), abs(ac_low), abs(ac_high))
        tol = (
            BALANCE_REL_TOL * scale
            + BALANCE_RATED_TOL * rated_power_w
            + BALANCE_ABS_TOL_W
        )
        ok = ac_low - tol <= dc <= ac_high + tol
        run(
            "dc_ac_balance",
            keys,
            ok,
            f"PV + battery {_fmt(dc)} W does not match inverter output "
            f"{_fmt(ac_low)}..{_fmt(ac_high)} W",
        )

    # Frequency 0 only without voltage.
    for f, v, name in (
        ("fgrid", "vgrid", "grid1_frequency"),
        ("fgrid2", "vgrid2", "grid2_frequency"),
        ("fgrid3", "vgrid3", "grid3_frequency"),
        ("meter_freq", "meter_voltage1", "meter_frequency"),
        ("backup_f1", "backup_v1", "backup1_frequency"),
        ("backup_f2", "backup_v2", "backup2_frequency"),
        ("backup_f3", "backup_v3", "backup3_frequency"),
    ):
        if not have(f, v):
            continue
        run(
            name,
            (f, v),
            not (values[f] == 0 and values[v] >= GRID_PRESENT_V),
            f"{f} 0 Hz with {v} {values[v]:g} V",
        )

    # A measured frequency needs a voltage.
    for f, v, name in (
        ("fgrid", "vgrid", "grid1_voltage_present"),
        ("fgrid2", "vgrid2", "grid2_voltage_present"),
        ("fgrid3", "vgrid3", "grid3_voltage_present"),
        ("backup_f1", "backup_v1", "backup1_voltage_present"),
        ("backup_f2", "backup_v2", "backup2_voltage_present"),
        ("backup_f3", "backup_v3", "backup3_voltage_present"),
    ):
        if not have(f, v):
            continue
        run(
            name,
            (v, f),
            not (values[f] > 0 and values[v] <= NO_VOLTAGE_V / 2),
            f"{f} {values[f]:g} Hz without voltage ({v} {values[v]:g} V)",
        )

    # The phases of one grid have similar voltages.
    phases = [k for k in ("vgrid", "vgrid2", "vgrid3") if k in values]
    if len(phases) == 3:
        volts = [values[k] for k in phases]
        live = [v for v in volts if v >= GRID_PRESENT_V]
        ok = not live or (
            len(live) == 3 and max(live) - min(live) <= PHASE_AGREE_V
        )
        run(
            "grid_phase_voltages",
            tuple(phases),
            ok,
            "phase voltages " + ", ".join(f"{v:g}" for v in volts) + " V",
        )

    # A current needs power (active or reactive) at its voltage.
    q_total = abs(values.get("reactive_power", 0.0))
    for p, v, i, name in (
        ("pgrid", "vgrid", "igrid", "ac1_current"),
        ("pgrid2", "vgrid2", "igrid2", "ac2_current"),
        ("pgrid3", "vgrid3", "igrid3", "ac3_current"),
        ("backup_p1", "backup_v1", "backup_i1", "backup1_current"),
        ("backup_p2", "backup_v2", "backup_i2", "backup2_current"),
        ("backup_p3", "backup_v3", "backup_i3", "backup3_current"),
    ):
        if not have(p, v, i):
            continue
        apparent = abs(values[v] * values[i])
        limit = CURRENT_P_FACTOR * abs(values[p]) + q_total + CURRENT_ABS_TOL_VA
        run(
            name,
            (i, p, v),
            apparent <= limit,
            f"{v} x {i} = {_fmt(apparent)} VA with {p} {_fmt(values[p])} W",
        )

    # The DC bus of an inverter that converts power is charged.
    flows = [
        abs(values[k])
        for k in ("total_inverter_power", "pbattery1", "ppv")
        if k in values
    ]
    for bus in ("bus_voltage", "nbus_voltage"):
        if bus not in values or not flows:
            continue
        run(
            f"dc_{bus}",
            (bus,),
            not (max(flows) >= DC_BUS_POWER_W and values[bus] < DC_BUS_MIN_V),
            f"{bus} {values[bus]:g} V while the inverter converts "
            f"{_fmt(max(flows))} W",
        )

    # A connected battery with charge has a voltage.
    if have("vbattery1", "battery_soc"):
        run(
            "battery_voltage",
            ("vbattery1", "battery_soc"),
            not (values["battery_soc"] >= 1 and values["vbattery1"] < NO_VOLTAGE_V),
            f"vbattery1 {values['vbattery1']:g} V at SoC {values['battery_soc']:g} %",
        )

    # Inverter apparent power: S >= |Q| and S >= the smaller of the inverter
    # and grid active power (which one 35144 belongs to differs by firmware).
    if have("apparent_power", "reactive_power", "total_inverter_power", "active_power"):
        s_ = abs(values["apparent_power"])
        floor = max(
            abs(values["reactive_power"]),
            min(abs(values["total_inverter_power"]), abs(values["active_power"])),
        )
        run(
            "inverter_apparent_power",
            ("apparent_power", "reactive_power"),
            s_ >= 0.95 * floor - CURRENT_ABS_TOL_VA / 3,
            f"apparent_power {_fmt(s_)} VA below {_fmt(floor)}",
        )

    # Backup load in % follows the backup power.
    if have("ups_load", "backup_ptotal") and rated_power_w > 0:
        expected = 100 * abs(values["backup_ptotal"]) / rated_power_w
        run(
            "ups_load",
            ("ups_load", "backup_ptotal"),
            abs(values["ups_load"] - expected) <= UPS_LOAD_TOL_PCT,
            f"ups_load {values['ups_load']:g} % with backup {_fmt(values['backup_ptotal'])} W",
        )

    # Every frequency of one grid is the same; 0 (no voltage) is left out.
    freq_keys = [
        k
        for k in ("fgrid", "fgrid2", "fgrid3", "meter_freq",
                  "backup_f1", "backup_f2", "backup_f3")
        if k in values and values[k] > 0
    ]
    if len(freq_keys) >= 3:
        ordered = sorted(values[k] for k in freq_keys)
        median = ordered[len(ordered) // 2]
        if "meter_freq" in freq_keys:
            ref = values["meter_freq"]
            others = [k for k in freq_keys if k != "meter_freq"]
            off = [k for k in others if abs(values[k] - ref) > FREQ_AGREE_HZ]
            if len(off) * 2 > len(others):
                off = ["meter_freq"]  # the meter is the odd one out
        elif ordered[-1] - ordered[0] > FREQ_SPREAD_HZ:
            worst = max(abs(values[k] - median) for k in freq_keys)
            off = [k for k in freq_keys if abs(values[k] - median) == worst]
        else:
            off = []
        run(
            "frequency_agreement",
            tuple(off or freq_keys),
            not off,
            "frequencies disagree: "
            + ", ".join(f"{k} {values[k]:g} Hz" for k in freq_keys),
        )

    # The backup output carries the grid voltage while the grid is there.
    for g, b, name in (
        ("vgrid", "backup_v1", "backup1_voltage"),
        ("vgrid2", "backup_v2", "backup2_voltage"),
        ("vgrid3", "backup_v3", "backup3_voltage"),
    ):
        if not have(g, b) or values[g] < GRID_PRESENT_V:
            continue
        run(
            name,
            (b, g),
            abs(values[b] - values[g]) <= BACKUP_AGREE_V,
            f"{b} {values[b]:g} V with grid {g} {values[g]:g} V",
        )

    # Power factor: |pf| x S = |P| where the meter reports S, otherwise at
    # least a power factor that is not ~0 while real power flows.
    for pf, power, apparent, name in (
        ("meter_power_factor1", "meter_active_power1", "meter_apparent_power1",
         "meter1_power_factor"),
        ("meter_power_factor2", "meter_active_power2", "meter_apparent_power2",
         "meter2_power_factor"),
        ("meter_power_factor3", "meter_active_power3", "meter_apparent_power3",
         "meter3_power_factor"),
        ("meter_power_factor", "meter_active_power_total", "meter_apparent_power_total",
         "meter_power_factor"),
    ):
        if have(pf, power, apparent):
            s_ = abs(values[apparent])
            expected = abs(values[pf]) * s_
            run(
                name,
                (pf, power, apparent),
                abs(expected - abs(values[power])) <= PF_REL_TOL * s_ + PF_ABS_TOL,
                f"|{pf}| {values[pf]:g} x {_fmt(s_)} VA != |{power}| "
                f"{_fmt(abs(values[power]))} W",
            )
        elif have(pf, power) and abs(values[power]) >= PF_POWER_W:
            run(
                name,
                (pf, power),
                abs(values[pf]) >= PF_MIN,
                f"{pf} {values[pf]:g} with {power} {_fmt(values[power])} W",
            )

    # Power triangle of the meter. A phase: S between sqrt(P^2 + Q^2) and that
    # plus the distortion power. The total: meters report either the vector
    # sum sqrt(Ptot^2 + Qtot^2) or the arithmetic sum of the phase |S|
    # (a GoodWe GM3000 does the latter), so anything between the two passes.
    for p, q, s_, name in (
        ("meter_active_power1", "meter_reactive_power1", "meter_apparent_power1",
         "meter1_triangle"),
        ("meter_active_power2", "meter_reactive_power2", "meter_apparent_power2",
         "meter2_triangle"),
        ("meter_active_power3", "meter_reactive_power3", "meter_apparent_power3",
         "meter3_triangle"),
        ("meter_active_power_total", "meter_reactive_power_total",
         "meter_apparent_power_total", "meter_triangle"),
    ):
        if not have(p, q, s_):
            continue
        vector = (values[p] ** 2 + values[q] ** 2) ** 0.5
        upper = vector
        if name == "meter_triangle":
            phase_s = ("meter_apparent_power1", "meter_apparent_power2",
                       "meter_apparent_power3")
            if have(*phase_s):
                upper = max(upper, sum(abs(values[k]) for k in phase_s))
        actual = abs(values[s_])
        low = vector - (TRIANGLE_REL_TOL * vector + TRIANGLE_ABS_TOL)
        high = (
            upper * (1 + TRIANGLE_DISTORTION_REL)
            + TRIANGLE_ABS_TOL
            + TRIANGLE_DISTORTION_VA
        )
        run(
            name,
            (s_, p, q),
            low <= actual <= high,
            f"{s_} {_fmt(actual)} VA outside {_fmt(max(low, 0.0))}..{_fmt(high)} VA "
            f"(sqrt({p}^2 + {q}^2) = {_fmt(vector)} VA)",
        )

    # The grid power appears in the running block and in the meter block.
    for meter_key in ("meter_active_power_total", "active_power_total"):
        if not have("active_power", meter_key):
            continue
        a, b = values["active_power"], values[meter_key]
        tol = GRID_BLOCKS_REL_TOL * max(abs(a), abs(b)) + GRID_BLOCKS_ABS_TOL_W
        run(
            f"grid_power_{meter_key}",
            ("active_power", meter_key),
            abs(a - b) <= tol,
            f"active_power {_fmt(a)} W != {meter_key} {_fmt(b)} W",
        )

    # The meter reports its totals twice (16 bit and 32 bit registers).
    for short, long_, name in (
        ("active_power_total", "meter_active_power_total", "meter_active_registers"),
        ("reactive_power_total", "meter_reactive_power_total", "meter_reactive_registers"),
    ):
        if not have(short, long_):
            continue
        a, b = values[short], values[long_]
        tol = GRID_BLOCKS_REL_TOL * max(abs(a), abs(b)) + SUM_ABS_TOL_W
        run(
            name,
            (short, long_),
            abs(a - b) <= tol,
            f"{short} {_fmt(a)} != {long_} {_fmt(b)}",
        )

    return report
