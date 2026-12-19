"""Calculate spur gear, spring and sprocket geometry without importing SOLIDWORKS or COM."""
from __future__ import annotations

import math
from dataclasses import dataclass, field


def _finite(name: str, value: float) -> float:
    """Validate a finite number."""
    if isinstance(value, bool):
        raise ValueError(f"{name} must be numeric. Boolean values are invalid.")
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"{name} must be finite.")
    return number


def _positive(name: str, value: float) -> float:
    """Validate a positive finite number."""
    number = _finite(name, value)
    if number <= 0.0:
        raise ValueError(f"{name} must be greater than zero.")
    return number


def _integer(name: str, value: int, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer in the range {minimum}..{maximum} inclusive.")
    return value


def involute(angle_rad: float) -> float:
    """Evaluate inv(a) = tan(a) - a."""
    return math.tan(angle_rad) - angle_rad


def _polar_to_xy(radius: float, angle_rad: float) -> tuple[float, float]:
    """Convert polar coordinates to Cartesian coordinates."""
    return radius * math.cos(angle_rad), radius * math.sin(angle_rad)


# ---------------------------------------------------------------------------
# Full involute spur gear profile.
# ---------------------------------------------------------------------------


@dataclass
class SpurGearGeometry:
    """Derived spur gear dimensions and closed outline coordinates."""

    module_mm: float
    teeth: int
    pressure_angle_deg: float
    pitch_diameter_mm: float
    base_diameter_mm: float
    addendum_diameter_mm: float
    root_diameter_mm: float
    bore_diameter_mm: float
    circular_pitch_mm: float
    tooth_thickness_mm: float
    is_pointed: bool
    profile_xy_mm: list[tuple[float, float]] = field(default_factory=list)


def spur_gear_profile(
    module_mm: float,
    teeth: int,
    *,
    pressure_angle_deg: float = 20.0,
    addendum_coeff: float = 1.0,
    dedendum_coeff: float = 1.25,
    profile_shift_coeff: float = 0.0,
    bore_diameter_mm: float = 0.0,
    samples_per_flank: int = 12,
) -> SpurGearGeometry:
    """Generate a closed external spur gear profile using sampled involute flanks and approximate root transitions."""
    z = _integer("teeth", teeth, 4, 300)
    m = _positive("module", module_mm)
    alpha = math.radians(_finite("pressure_angle", pressure_angle_deg))
    if not (0.0 < alpha < math.pi / 2.0):
        raise ValueError("The pressure angle must be between 0 and 90 degrees.")
    ha = _finite("addendum_coeff", addendum_coeff)
    hf = _finite("dedendum_coeff", dedendum_coeff)
    x_shift = _finite("profile_shift_coeff", profile_shift_coeff)
    samples = _integer("samples_per_flank", samples_per_flank, 3, 64)

    r_pitch = m * z / 2.0
    r_base = r_pitch * math.cos(alpha)
    r_add = r_pitch + m * (ha + x_shift)
    r_root = r_pitch - m * (hf - x_shift)
    if r_root <= 0.0:
        raise ValueError("The root radius must be positive. Increase the tooth count or decrease the dedendum coefficient.")
    if r_add <= r_base:
        raise ValueError("The tip circle must extend beyond the base circle for a valid involute profile.")

    bore = _finite("bore_diameter_mm", bore_diameter_mm)
    if bore < 0.0:
        raise ValueError("Bore diameter must not be negative.")
    if bore >= 2.0 * r_root:
        raise ValueError("Bore diameter must be smaller than the root diameter.")

    inv_alpha = involute(alpha)
    # Half-tooth angle at the pitch circle with profile shift correction.
    half_tooth_angle = math.pi / (2.0 * z) + 2.0 * x_shift * math.tan(alpha) / z

    def flank_offset(radius: float) -> float:
        """Return the half-profile angle, holding the base-circle value below the base radius."""
        rho = max(radius, r_base)
        alpha_rho = math.acos(max(-1.0, min(1.0, r_base / rho)))
        return half_tooth_angle + inv_alpha - involute(alpha_rho)

    r_flank_start = max(r_root, r_base)
    radii = [r_flank_start + (r_add - r_flank_start) * i / (samples - 1) for i in range(samples)]

    tip_offset = flank_offset(r_add)
    is_pointed = tip_offset <= 1e-6

    points: list[tuple[float, float]] = []
    for i in range(z):
        beta = 2.0 * math.pi * i / z
        # Approximate a root below the base circle with a radial transition.
        if r_root < r_base:
            points.append(_polar_to_xy(r_root, beta - flank_offset(r_base)))
        # Trace the trailing flank outward toward the tooth centerline.
        for radius in radii:
            points.append(_polar_to_xy(radius, beta - flank_offset(radius)))
        # Trace the tip arc from right to left.
        if not is_pointed:
            arc_steps = max(2, samples // 3)
            for s in range(1, arc_steps):
                ang = (beta - tip_offset) + (2.0 * tip_offset) * s / arc_steps
                points.append(_polar_to_xy(r_add, ang))
        # Trace the leading flank inward with increasing angle.
        for radius in reversed(radii):
            points.append(_polar_to_xy(radius, beta + flank_offset(radius)))
        if r_root < r_base:
            points.append(_polar_to_xy(r_root, beta + flank_offset(r_base)))
        # Connect the root arc to the trailing flank of the next tooth.
        next_beta = 2.0 * math.pi * (i + 1) / z
        start_angle = beta + flank_offset(r_flank_start)
        end_angle = next_beta - flank_offset(r_flank_start)
        root_steps = max(2, samples // 3)
        for s in range(1, root_steps):
            ang = start_angle + (end_angle - start_angle) * s / root_steps
            points.append(_polar_to_xy(r_root, ang))

    return SpurGearGeometry(
        module_mm=m,
        teeth=z,
        pressure_angle_deg=float(pressure_angle_deg),
        pitch_diameter_mm=2.0 * r_pitch,
        base_diameter_mm=2.0 * r_base,
        addendum_diameter_mm=2.0 * r_add,
        root_diameter_mm=2.0 * r_root,
        bore_diameter_mm=bore,
        circular_pitch_mm=math.pi * m,
        tooth_thickness_mm=math.pi * m / 2.0 + 2.0 * x_shift * m * math.tan(alpha),
        is_pointed=is_pointed,
        profile_xy_mm=points,
    )


# ---------------------------------------------------------------------------
# Constant-pitch compression spring.
# ---------------------------------------------------------------------------


@dataclass
class CompressionSpringGeometry:
    """Derived compression spring values and sampled helix centerline."""

    wire_diameter_mm: float
    mean_diameter_mm: float
    outer_diameter_mm: float
    free_length_mm: float
    total_coils: float
    active_coils: float
    pitch_mm: float
    solid_length_mm: float
    spring_index: float
    end_type: str
    right_handed: bool
    spring_rate_n_per_mm: float | None
    helix_xyz_mm: list[tuple[float, float, float]] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)


def compression_spring_helix(
    wire_diameter_mm: float,
    mean_diameter_mm: float,
    free_length_mm: float,
    total_coils: float,
    *,
    end_type: str = "closed_ground",
    right_handed: bool = True,
    shear_modulus_mpa: float | None = None,
    samples_per_coil: int = 36,
) -> CompressionSpringGeometry:
    """Generate a constant-pitch spring centerline and estimates of spring properties."""
    d = _positive("wire_diameter", wire_diameter_mm)
    mean_d = _positive("mean_diameter", mean_diameter_mm)
    length = _positive("free_length", free_length_mm)
    nt = _positive("total_coils", total_coils)
    end = str(end_type).strip().lower()
    if end not in {"closed_ground", "closed", "open"}:
        raise ValueError("end_type must be closed_ground, closed or open.")
    if mean_d <= d:
        raise ValueError("Mean diameter must exceed wire diameter.")
    if not isinstance(right_handed, bool):
        raise ValueError("right_handed must be a boolean.")

    if end == "closed_ground":
        active = nt - 2.0
        solid = nt * d
    elif end == "closed":
        active = nt - 2.0
        solid = (nt + 1.0) * d
    else:
        active = nt
        solid = (nt + 1.0) * d
    if active <= 0.0:
        raise ValueError("The number of active coils must be positive. Increase the total coil count.")
    if solid >= length:
        raise ValueError("Solid height must be below free length. Increase free length or reduce the coil count.")

    # The coordinates use constant pitch and omit closed or ground ends. Keep the reported geometry consistent.
    pitch = length / nt
    radius = mean_d / 2.0
    _integer("samples_per_coil", samples_per_coil, 3, 360)
    if samples_per_coil * nt > 20000:
        raise ValueError("Helix sample count exceeds 20,000 points.")
    winding = 1.0 if right_handed else -1.0
    total_points = max(2, int(round(samples_per_coil * nt)) + 1)
    points: list[tuple[float, float, float]] = []
    for i in range(total_points):
        frac = i / (total_points - 1)
        angle = winding * 2.0 * math.pi * nt * frac
        z = length * frac
        points.append((radius * math.cos(angle), radius * math.sin(angle), z))

    spring_index = mean_d / d
    rate = None
    if shear_modulus_mpa is not None:
        g = _positive("shear_modulus", shear_modulus_mpa)
        # Spring rate in N/mm is G*d^4/(8*D^3*Na), with G in MPa.
        rate = g * d**4 / (8.0 * mean_d**3 * active)

    return CompressionSpringGeometry(
        wire_diameter_mm=d,
        mean_diameter_mm=mean_d,
        outer_diameter_mm=mean_d + d,
        free_length_mm=length,
        total_coils=nt,
        active_coils=active,
        pitch_mm=pitch,
        solid_length_mm=solid,
        spring_index=spring_index,
        end_type=end,
        right_handed=bool(right_handed),
        spring_rate_n_per_mm=rate,
        helix_xyz_mm=points,
        limitations=["free_length_mm measures the axial travel of the centerline. The actual free height includes wire extension.",
                     "The centerline has constant pitch. No closed or ground end coils are generated for any end_type.",
                     "Solid height and spring rate are idealized estimates and cannot establish manufacturing acceptance."],
    )


# ---------------------------------------------------------------------------
# Approximate roller-chain sprocket profile.
# ---------------------------------------------------------------------------


@dataclass
class RollerSprocketGeometry:
    """Derived sprocket dimensions and simplified closed tooth profile."""

    chain_pitch_mm: float
    roller_diameter_mm: float
    teeth: int
    pitch_diameter_mm: float
    outside_diameter_mm: float
    root_diameter_mm: float
    seating_radius_mm: float
    bore_diameter_mm: float
    profile_min_diameter_mm: float
    profile_xy_mm: list[tuple[float, float]] = field(default_factory=list)


def roller_sprocket_profile(
    chain_pitch_mm: float,
    roller_diameter_mm: float,
    teeth: int,
    *,
    bore_diameter_mm: float = 0.0,
    seat_samples: int = 8,
) -> RollerSprocketGeometry:
    """Generate a simplified closed roller-chain sprocket outline for visual checks."""
    n = _integer("teeth", teeth, 6, 300)
    p = _positive("chain_pitch", chain_pitch_mm)
    dr = _positive("roller_diameter", roller_diameter_mm)
    if dr >= p:
        raise ValueError("Roller diameter must be smaller than the chain pitch.")

    half_angle = math.pi / n
    pd = p / math.sin(half_angle)
    od = p * (0.6 + 1.0 / math.tan(half_angle))
    rd = pd - dr
    seat_radius = 0.505 * dr
    r_pitch = pd / 2.0
    r_out = od / 2.0

    bore = _finite("bore_diameter_mm", bore_diameter_mm)
    if bore < 0.0:
        raise ValueError("Bore diameter must not be negative.")
    if bore >= rd:
        raise ValueError("Bore diameter must be smaller than the root diameter.")

    seats = _integer("seat_samples", seat_samples, 3, 64)
    points: list[tuple[float, float]] = []
    for i in range(n):
        seat_angle = 2.0 * math.pi * i / n
        seat_center = _polar_to_xy(r_pitch, seat_angle)
        # Center each roller seat arc on its pitch point with the opening facing outward.
        seat_span = math.pi  # Semicircular seat.
        base_dir = seat_angle + math.pi  # Point toward the shaft center.
        for s in range(seats + 1):
            # Sweep from the trailing to the leading side so the overall profile remains counterclockwise.
            arc = base_dir + seat_span / 2.0 - seat_span * s / seats
            px = seat_center[0] + seat_radius * math.cos(arc)
            py = seat_center[1] + seat_radius * math.sin(arc)
            points.append((px, py))
        # Locate each tooth tip between adjacent pitch points.
        tip_angle = 2.0 * math.pi * (i + 0.5) / n
        points.append(_polar_to_xy(r_out, tip_angle))

    # Measure minimum distance to every segment. A nominal root check alone can allow bore interference.
    min_radius = math.inf
    for a, b in zip(points, points[1:] + points[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        length_squared = dx * dx + dy * dy
        if length_squared <= 0.0:
            raise ValueError("The sprocket outline contains a zero-length segment.")
        t = max(0.0, min(1.0, -(a[0] * dx + a[1] * dy) / length_squared))
        min_radius = min(min_radius, math.hypot(a[0] + t * dx, a[1] + t * dy))
    if bore >= 2.0 * min_radius:
        raise ValueError("Bore diameter must be below the measured minimum profile diameter.")

    return RollerSprocketGeometry(
        chain_pitch_mm=p,
        roller_diameter_mm=dr,
        teeth=n,
        pitch_diameter_mm=pd,
        outside_diameter_mm=od,
        root_diameter_mm=rd,
        seating_radius_mm=seat_radius,
        bore_diameter_mm=bore,
        profile_min_diameter_mm=2.0 * min_radius,
        profile_xy_mm=points,
    )


def polygon_is_closed_ccw(points: list[tuple[float, float]]) -> bool:
    """Check that the closed polygon without a repeated endpoint is counterclockwise."""
    if len(points) < 3:
        return False
    area2 = 0.0
    count = len(points)
    for i in range(count):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % count]
        area2 += x1 * y2 - x2 * y1
    return area2 > 0.0
