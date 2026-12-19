"""Screen motor and gearbox torque, speed and inertia against a prescribed motion profile. A qualified engineer must verify the assumptions and suitability."""
from __future__ import annotations

import math
from typing import Any, Mapping

G = 9.80665

DEFAULT_LIMITS: dict[str, float] = {
    "driveTorqueSafetyFactor": 1.5,   # Peak demand times safety factor must fit the motor peak rating.
    "driveRmsUtilizationMax": 0.8,    # RMS demand must stay below the allowed fraction of rated torque.
    "driveInertiaRatioWarn": 5.0,     # Warn when the load-to-rotor inertia ratio exceeds this value.
    "driveInertiaRatioMax": 10.0,     # Fail above the maximum ratio.
}


def _boolean(spec: Mapping[str, Any], key: str, default: bool, *, where: str) -> bool:
    """Require an explicit boolean so a string such as 'false' cannot imply that a brake is installed."""
    value = spec.get(key, default)
    if not isinstance(value, bool):
        raise ValueError(f"{where}{key} must be a boolean.")
    return value


def _num(spec: Mapping[str, Any], key: str, *, default: float | None = None, minimum: float | None = None,
         positive: bool = False, where: str = "") -> float:
    value = spec.get(key, default)
    if value is None:
        raise ValueError(f"{where}Missing required field {key}")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        raise ValueError(f"{where}{key} must be a finite number.")
    number = float(value)
    if positive and number <= 0.0:
        raise ValueError(f"{where}{key} must be greater than zero.")
    if minimum is not None and number < minimum:
        raise ValueError(f"{where}{key} must be at least {minimum:g}")
    return number


def motion_profile(distance_m: float, max_speed_m_s: float, accel_m_s2: float) -> dict[str, float | bool]:
    """Compute a symmetric trapezoidal profile or a triangular profile for shorter travel."""
    if distance_m <= 0 or max_speed_m_s <= 0 or accel_m_s2 <= 0:
        raise ValueError("distance, max_speed and accel must be positive.")
    s_acc = max_speed_m_s ** 2 / (2.0 * accel_m_s2)
    if 2.0 * s_acc <= distance_m:
        t_acc = max_speed_m_s / accel_m_s2
        t_cruise = (distance_m - 2.0 * s_acc) / max_speed_m_s
        return {"t_acc": t_acc, "t_cruise": t_cruise, "t_dec": t_acc, "v_peak": max_speed_m_s, "triangular": False,
                "t_move": 2.0 * t_acc + t_cruise}
    v_peak = math.sqrt(accel_m_s2 * distance_m)  # For a triangular profile the distance is v^2/a.
    t_acc = v_peak / accel_m_s2
    return {"t_acc": t_acc, "t_cruise": 0.0, "t_dec": t_acc, "v_peak": v_peak, "triangular": True, "t_move": 2.0 * t_acc}


def static_force_n(mass_kg: float, incline_deg: float, mu: float, f_ext_n: float, *, forward: bool = True) -> float:
    """Calculate steady load force, omitting acceleration already accounted for by reflected inertia."""
    theta = math.radians(incline_deg)
    gravity = mass_kg * G * math.sin(theta)
    friction = mu * mass_kg * G * math.cos(theta)
    return (gravity if forward else -gravity) + friction + f_ext_n


def validate_drive_spec(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize the drive specification and identify invalid fields in ValueError messages."""
    if not isinstance(spec, Mapping):
        raise ValueError("The drive specification must be an object.")
    load = spec.get("load") if isinstance(spec.get("load"), Mapping) else None
    motion = spec.get("motion") if isinstance(spec.get("motion"), Mapping) else None
    trans = spec.get("transmission") if isinstance(spec.get("transmission"), Mapping) else None
    if load is None or motion is None or trans is None:
        raise ValueError("The drive specification requires load, motion and transmission.")
    ttype = str(trans.get("type") or "").lower()
    if ttype not in {"lead_screw", "belt"}:
        raise ValueError("transmission.type must be lead_screw or belt.")

    norm: dict[str, Any] = {"id": str(spec.get("id") or "drive")}
    norm["load"] = {
        "mass_kg": _num(load, "mass_kg", positive=True, where="load."),
        "incline_deg": _num(load, "incline_deg", default=0.0, where="load."),
        "friction_coeff": _num(load, "friction_coeff", default=0.0, minimum=0.0, where="load."),
        "external_force_n": _num(load, "external_force_n", default=0.0, where="load."),
        "return_external_force_n": _num(load, "return_external_force_n", default=0.0, where="load."),
    }
    if not 0.0 <= norm["load"]["incline_deg"] <= 90.0:
        raise ValueError("load.incline_deg must be between 0 and 90 degrees.")
    norm["motion"] = {
        "distance_m": _num(motion, "distance_mm", positive=True, where="motion.") / 1000.0,
        "max_speed_m_s": _num(motion, "max_speed_mm_s", positive=True, where="motion.") / 1000.0,
        "accel_m_s2": _num(motion, "accel_mm_s2", positive=True, where="motion.") / 1000.0,
        "dwell_s": _num(motion, "dwell_s", default=0.0, minimum=0.0, where="motion."),
        "round_trip": _boolean(motion, "round_trip", True, where="motion."),
    }
    eff = _num(trans, "efficiency", default=0.9, positive=True, where="transmission.")
    if eff > 1.0:
        raise ValueError("transmission.efficiency must be greater than zero and at most one.")
    ratio = _num(trans, "gear_ratio", default=1.0, positive=True, where="transmission.")
    gear_eff = _num(trans, "gear_efficiency", default=1.0, positive=True, where="transmission.")
    if gear_eff > 1.0:
        raise ValueError("transmission.gear_efficiency must be greater than zero and at most one.")
    t: dict[str, Any] = {"type": ttype, "efficiency": eff, "gear_ratio": ratio, "gear_efficiency": gear_eff,
                         "extra_inertia_kgm2": _num(trans, "extra_inertia_kgm2", default=0.0, minimum=0.0, where="transmission.")}
    if ttype == "lead_screw":
        t["lead_m"] = _num(trans, "lead_mm", positive=True, where="transmission.") / 1000.0
        d = trans.get("screw_diameter_mm")
        length = trans.get("screw_length_mm")
        if (d is None) != (length is None):
            raise ValueError("Specify both screw diameter and screw length, or omit both.")
        if d is not None and length is not None:
            t["screw_diameter_m"] = _num(trans, "screw_diameter_mm", positive=True, where="transmission.") / 1000.0
            t["screw_length_m"] = _num(trans, "screw_length_mm", positive=True, where="transmission.") / 1000.0
            t["screw_density"] = _num(trans, "screw_density_kg_m3", default=7850.0, positive=True, where="transmission.")
    else:
        t["pulley_radius_m"] = _num(trans, "pulley_radius_mm", positive=True, where="transmission.") / 1000.0
    norm["transmission"] = t

    motor = spec.get("motor") if isinstance(spec.get("motor"), Mapping) else {}
    m: dict[str, Any] = {"has_brake": _boolean(motor, "has_brake", False, where="motor.")}
    for key in ("rated_torque_nm", "peak_torque_nm", "rated_speed_rpm", "max_speed_rpm"):
        if motor.get(key) is not None:
            m[key] = _num(motor, key, positive=True, where="motor.")
    if motor.get("rotor_inertia_kgm2") is not None:
        m["rotor_inertia_kgm2"] = _num(motor, "rotor_inertia_kgm2", positive=True, where="motor.")
    elif motor.get("rotor_inertia_kgcm2") is not None:
        m["rotor_inertia_kgm2"] = _num(motor, "rotor_inertia_kgcm2", positive=True, where="motor.") * 1e-4
    norm["motor"] = m
    return norm


def compute_drive(spec: Mapping[str, Any]) -> dict[str, Any]:
    """Calculate segment torque, peak and RMS demand, maximum speed and inertia ratio without applying limits."""
    s = validate_drive_spec(spec)
    load, motion, trans = s["load"], s["motion"], s["transmission"]
    prof = motion_profile(motion["distance_m"], motion["max_speed_m_s"], motion["accel_m_s2"])
    ratio, gear_eff = trans["gear_ratio"], trans["gear_efficiency"]

    # Multiply linear speed in m/s by k to obtain shaft speed in rad/s.
    if trans["type"] == "lead_screw":
        k = 2.0 * math.pi / trans["lead_m"]
        force_to_torque = trans["lead_m"] / (2.0 * math.pi * trans["efficiency"])   # T = F·p / (2π·η)
        j_load = load["mass_kg"] * (trans["lead_m"] / (2.0 * math.pi)) ** 2
        j_screw = 0.0
        if "screw_diameter_m" in trans:
            j_screw = math.pi * trans["screw_density"] * trans["screw_length_m"] * trans["screw_diameter_m"] ** 4 / 32.0
    else:
        k = 1.0 / trans["pulley_radius_m"]
        force_to_torque = trans["pulley_radius_m"] / trans["efficiency"]            # T = F·r / η
        j_load = load["mass_kg"] * trans["pulley_radius_m"] ** 2
        j_screw = 0.0
    j_trans = j_load + j_screw + trans["extra_inertia_kgm2"]       # Total inertia at the transmission shaft.
    j_reflected = j_trans / ratio ** 2                              # Reflect inertia to the motor shaft.
    t_motor_per_trans = 1.0 / (ratio * gear_eff)                    # Convert transmission torque to motor torque.

    alpha_motor = motion["accel_m_s2"] * k * ratio                  # Motor shaft angular acceleration in rad/s^2.
    j_rotor = s["motor"].get("rotor_inertia_kgm2")
    # Use physical reflected inertia for the ratio. Include efficiency when accelerating the moving load.
    # Screw and extra inertia act at the gearbox output, separately from linear transmission efficiency.
    j_acc = (j_load / trans["efficiency"] + j_screw + trans["extra_inertia_kgm2"]) / (ratio ** 2 * gear_eff)
    t_acc = (j_acc + (j_rotor or 0.0)) * alpha_motor

    def trans_torque(force: float) -> float:
        return force * force_to_torque * t_motor_per_trans

    f_fwd = static_force_n(load["mass_kg"], load["incline_deg"], load["friction_coeff"], load["external_force_n"], forward=True)
    f_ret = static_force_n(load["mass_kg"], load["incline_deg"], load["friction_coeff"], load["return_external_force_n"], forward=False)
    t_fwd, t_ret = trans_torque(f_fwd), trans_torque(f_ret)

    # During dwell an engaged brake carries the load. Otherwise the motor holds against gravity.
    f_hold = load["mass_kg"] * G * math.sin(math.radians(load["incline_deg"]))
    t_hold = 0.0 if s["motor"]["has_brake"] else abs(trans_torque(f_hold))

    phases: list[dict[str, Any]] = []

    def add_move(name: str, t_static: float) -> None:
        phases.append({"name": f"{name}-acceleration", "torque_nm": t_static + t_acc, "time_s": prof["t_acc"]})
        if prof["t_cruise"] > 0:
            phases.append({"name": f"{name}-cruise", "torque_nm": t_static, "time_s": prof["t_cruise"]})
        phases.append({"name": f"{name}-deceleration", "torque_nm": t_static - t_acc, "time_s": prof["t_dec"]})
        if motion["dwell_s"] > 0:
            phases.append({"name": f"{name}-dwell", "torque_nm": t_hold, "time_s": motion["dwell_s"]})

    add_move("forward", t_fwd)
    if motion["round_trip"]:
        add_move("return", t_ret)

    total_time = sum(p["time_s"] for p in phases)
    t_peak = max(abs(p["torque_nm"]) for p in phases)
    t_rms = math.sqrt(sum(p["torque_nm"] ** 2 * p["time_s"] for p in phases) / total_time)
    n_max_rpm = prof["v_peak"] * k * ratio * 60.0 / (2.0 * math.pi)

    return {
        "spec": s,
        "profile": prof,
        "phases": phases,
        "cycle_time_s": total_time,
        "t_peak_nm": t_peak,
        "t_rms_nm": t_rms,
        "t_acc_nm": t_acc,
        "t_static_forward_nm": t_fwd,
        "t_static_return_nm": t_ret,
        "n_max_rpm": n_max_rpm,
        "j_reflected_kgm2": j_reflected,
        "j_rotor_kgm2": j_rotor,
        "inertia_ratio": (j_reflected / j_rotor) if j_rotor else None,
        "holds_gravity": abs(f_hold) > 1e-6,
    }


def _check(check_id: str, status: str, severity: str, message: str, **extra: Any) -> dict[str, Any]:
    payload = {"id": check_id, "category": "drive", "status": status, "severity": severity, "message": message}
    payload.update({k: v for k, v in extra.items() if v is not None})
    return payload


def evaluate_drive(spec: Mapping[str, Any], limits: Mapping[str, float] | None = None) -> dict[str, Any]:
    """Return calculated demand, checks, the controlling constraint and applied thresholds."""
    lim = dict(DEFAULT_LIMITS)
    if limits:
        unknown = set(limits) - set(DEFAULT_LIMITS)
        if unknown:
            raise ValueError(f"Unknown drive sizing threshold: {', '.join(sorted(unknown))}")
        for key in limits:
            lim[key] = _num(limits, key, positive=True, where="limits.")
    if lim["driveRmsUtilizationMax"] > 1:
        raise ValueError("limits.driveRmsUtilizationMax must be greater than zero and at most one.")
    if lim["driveTorqueSafetyFactor"] < 1:
        raise ValueError("limits.driveTorqueSafetyFactor must be at least one.")
    if lim["driveInertiaRatioWarn"] > lim["driveInertiaRatioMax"]:
        raise ValueError("The inertia ratio warning threshold cannot exceed the maximum.")
    r = compute_drive(spec)
    motor = r["spec"]["motor"]
    tid = r["spec"]["id"]
    checks: list[dict[str, Any]] = []
    margins: dict[str, float] = {}

    # DRC-DRV-001 Peak torque.
    t_max = motor.get("peak_torque_nm")
    if t_max is None:
        checks.append(_check("DRC-DRV-001", "info", "info", f"Drive {tid} lacks a peak torque rating. Required peak torque is {r['t_peak_nm']:.3f} N·m", target=tid))
    else:
        need = r["t_peak_nm"] * lim["driveTorqueSafetyFactor"]
        margin = (t_max - need) / t_max * 100.0
        margins["DRC-DRV-001"] = margin
        ok = need <= t_max
        status = "info" if ok else "fail"
        checks.append(_check("DRC-DRV-001", status, "info" if ok else "major",
                             f"Drive {tid} peak demand {r['t_peak_nm']:.3f}×SF{lim['driveTorqueSafetyFactor']:g}={need:.3f} N·m "
                             f"{'≤' if ok else '>'} motor peak rating {t_max:g} N\u00b7m (margin {margin:.1f}%)", target=tid, margin_pct=round(margin, 2)))

    # DRC-DRV-002 RMS torque.
    t_rated = motor.get("rated_torque_nm")
    if t_rated is None:
        checks.append(_check("DRC-DRV-002", "info", "info", f"Drive {tid} lacks a rated torque. Required RMS torque is {r['t_rms_nm']:.3f} N·m", target=tid))
    else:
        allowed = lim["driveRmsUtilizationMax"] * t_rated
        margin = (allowed - r["t_rms_nm"]) / allowed * 100.0
        margins["DRC-DRV-002"] = margin
        ok = r["t_rms_nm"] <= allowed
        status = "info" if ok else "fail"
        checks.append(_check("DRC-DRV-002", status, "info" if ok else "major",
                             f"Drive {tid} RMS torque {r['t_rms_nm']:.3f} N·m {'≤' if ok else '>'} "
                             f"{lim['driveRmsUtilizationMax']:g} times rated torque {t_rated:g}={allowed:.3f} N\u00b7m (margin {margin:.1f}%)", target=tid, margin_pct=round(margin, 2)))

    # DRC-DRV-003 Speed.
    n_max, n_rated = motor.get("max_speed_rpm"), motor.get("rated_speed_rpm")
    if n_max is None and n_rated is None:
        checks.append(_check("DRC-DRV-003", "info", "info", f"Drive {tid} lacks motor speed limits. Required maximum speed is {r['n_max_rpm']:.0f} rpm", target=tid))
    elif n_max is not None and r["n_max_rpm"] > n_max:
        checks.append(_check("DRC-DRV-003", "fail", "major", f"Drive {tid} requires {r['n_max_rpm']:.0f} rpm, above the motor maximum of {n_max:g} rpm", target=tid))
    elif n_rated is not None and r["n_max_rpm"] > n_rated:
        checks.append(_check("DRC-DRV-003", "warning", "warning", f"Drive {tid} requires {r['n_max_rpm']:.0f} rpm, above the rated speed of {n_rated:g} rpm. Check the torque-speed curve beyond the rated torque range.", target=tid))
    elif n_max is None:
        checks.append(_check("DRC-DRV-003", "info", "info", f"Drive {tid} lacks a maximum speed rating. The absolute limit cannot be verified.", target=tid))
    else:
        checks.append(_check("DRC-DRV-003", "pass", "info", f"Drive {tid} requires {r['n_max_rpm']:.0f} rpm, within the motor speed range.", target=tid))

    # DRC-DRV-004 Inertia ratio.
    ratio = r["inertia_ratio"]
    if ratio is None:
        checks.append(_check("DRC-DRV-004", "info", "info", f"Drive {tid} lacks rotor inertia data. The inertia ratio cannot be verified.", target=tid))
    elif ratio > lim["driveInertiaRatioMax"]:
        checks.append(_check("DRC-DRV-004", "fail", "major", f"Drive {tid} inertia ratio {ratio:.2f} exceeds the limit of {lim['driveInertiaRatioMax']:g}. Thresholds vary by supplier and motion requirements.", target=tid, value=round(ratio, 4)))
    elif ratio > lim["driveInertiaRatioWarn"]:
        checks.append(_check("DRC-DRV-004", "warning", "warning", f"Drive {tid} inertia ratio {ratio:.2f} exceeds the recommended value of {lim['driveInertiaRatioWarn']:g}. High-dynamic applications may be difficult to tune.", target=tid, value=round(ratio, 4)))
    else:
        checks.append(_check("DRC-DRV-004", "pass", "info", f"Drive {tid} inertia ratio {ratio:.2f} is within the specified limits.", target=tid, value=round(ratio, 4)))

    # DRC-DRV-005 Holding an inclined or vertical axis.
    if r["holds_gravity"]:
        if motor["has_brake"]:
            checks.append(_check("DRC-DRV-005", "info", "info", f"Drive {tid} specifies a brake. Verify holding torque, power-loss behavior and braking capacity.", target=tid))
        else:
            checks.append(_check("DRC-DRV-005", "fail", "critical", f"Drive {tid} is inclined or vertical with no declared brake. The load may fall after power loss or an emergency stop. Do not assume the screw is self-locking.", target=tid))

    controlling = min(margins, key=margins.get) if margins else None
    return {"result": {k: v for k, v in r.items() if k != "spec"}, "checks": checks,
            "controlling": controlling, "limits": lim, "driveId": tid,
            "reviewRequired": True,
            "limitations": ["This is preliminary screening. An engineer must verify the load and motor torque-speed curve.",
                            "Deceleration and backdriving efficiencies are not modeled separately. Review peak and RMS demand even when the thresholds are met.",
                            "The model omits self-locking, screw critical speed, belt tension and service life.",
                            "Missing rotor or transmission inertia can understate torque. Dwell assumes engagement of any declared brake."]}


def main(argv: list[str] | None = None) -> int:
    """Read a drive specification from JSON and print the screening result."""
    import argparse
    import json
    from pathlib import Path

    parser = argparse.ArgumentParser(description="Screen motor torque demand and review the sizing assumptions.")
    parser.add_argument("spec", help="Path to the drive specification JSON file.")
    args = parser.parse_args(argv)
    out = evaluate_drive(json.loads(Path(args.spec).read_text(encoding="utf-8")))
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 1 if any(c["status"] == "fail" for c in out["checks"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
