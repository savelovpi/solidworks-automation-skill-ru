# Screening a motor and transmission

`scripts/drive_sizing.py` estimates torque, speed and reflected inertia for a prescribed linear motion. A qualified engineer must check the input data and application. The estimate alone cannot establish that the selected drive is suitable.

## Example drive specification

```json
{
  "id": "X-axis",
  "load": {"mass_kg": 50, "incline_deg": 0, "friction_coeff": 0.1, "external_force_n": 0, "return_external_force_n": 0},
  "motion": {"distance_mm": 500, "max_speed_mm_s": 500, "accel_mm_s2": 2000, "dwell_s": 0.5, "round_trip": true},
  "transmission": {"type": "lead_screw", "lead_mm": 10, "efficiency": 0.9, "screw_diameter_mm": 20, "screw_length_mm": 600,
                   "gear_ratio": 1, "gear_efficiency": 1},
  "motor": {"peak_torque_nm": 1.5, "rated_torque_nm": 0.64, "rated_speed_rpm": 3000, "max_speed_rpm": 5000,
            "rotor_inertia_kgcm2": 0.5, "has_brake": false}
}
```

Specify a lead screw by lead and efficiency, optionally adding diameter and length for screw inertia. For a belt, specify pulley radius and efficiency. Provide reliable sources for load, travel and motor data. The calculation does not query SOLIDWORKS mass properties or a supplier catalog. Use JSON booleans for `has_brake` and `round_trip`.

## Model assumptions

Forward motion is uphill against the applied load. An inclination of 0 degrees is horizontal and 90 degrees is vertically upward. Friction opposes both directions. The weight component assists the return stroke. Define any external force on the return separately.

The profile is symmetric trapezoidal or triangular when travel is too short to reach the speed limit. Translational acceleration contributes through reflected inertia only. Adding mass times acceleration to the static force would double count it.

Use SI units in these equations. Let `p` denote screw lead, `r` pulley radius, `i` reduction ratio, `eta` transmission efficiency and `eta_g` gearbox efficiency.

| Quantity | Lead screw | Belt |
| --- | --- | --- |
| Shaft angular speed | `2*pi*v/p` | `v/r` |
| Static shaft torque | `F*p/(2*pi*eta)` | `F*r/eta` |
| Load inertia | `m*(p/(2*pi))^2` | `m*r^2` |

Motor speed scales by `i`, static torque divides by `i*eta_g`, and physical inertia divides by `i^2`. Screw inertia is `pi*density*length*diameter^4/32`. The acceleration term is `((J_load/eta + J_screw + J_extra)/(i^2*eta_g) + J_rotor)*alpha`. Use physical reflected inertia for the inertia ratio without efficiency factors. Missing inertia inputs can understate torque.

Negative torque represents regeneration. Peak demand uses the largest absolute torque. RMS torque is `sqrt(sum(T^2*t)/sum(t))` across all segments including dwell.

## Screening criteria

| Rule | Default check |
| --- | --- |
| DRC-DRV-001 | Peak demand times 1.5 against available peak torque |
| DRC-DRV-002 | RMS demand against 80 percent of rated torque |
| DRC-DRV-003 | Required speed against maximum speed, with a warning above rated speed |
| DRC-DRV-004 | Load to rotor inertia ratio, warning above 5 and maximum 10 |
| DRC-DRV-005 | Declared brake for inclined and vertical axes |

Document the actual thresholds, margins and controlling constraint. Missing motor data and informational checks cannot establish acceptance. The model omits separate backdriving efficiencies and screw self-locking. Check holding torque, loss of power and actual brake engagement during dwell. Review screw critical speed and buckling, belt tension, service life and the full torque-speed curve separately. Direct rotary drives are outside this model.
