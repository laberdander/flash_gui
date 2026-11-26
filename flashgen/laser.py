"""Laser geometry helpers: FWHM <-> Gaussian radius, intensity <-> power, lens placement.

FLASH (manual eq. 35.61) uses the super-Gaussian cross section
    I(r) = I0 * exp(-[(x/Rx)^2 + (y/Ry)^2]^gamma)
and normalises it so that the power integrated over the beam out to the target
semi-axis equals ed_power (in Watts).
"""
from __future__ import annotations

import math


def radius_from_fwhm(fwhm: float, gamma: float) -> float:
    """Gaussian (e-folding) radius R from the full width at half maximum."""
    return fwhm / (2.0 * math.log(2.0) ** (1.0 / (2.0 * gamma)))


def fwhm_from_radius(R: float, gamma: float) -> float:
    return 2.0 * R * math.log(2.0) ** (1.0 / (2.0 * gamma))


def effective_area(cross_section: str, R_major: float, R_minor: float, gamma: float,
                   a_major: float, a_minor: float) -> float:
    """Area A [cm^2] with P = I0 * A for a beam truncated at the target semi-axes a.

    gaussian2D: A = integral over the ellipse x^2/a^2 + y^2/b^2 <= 1 of
                exp(-[(x/Rx)^2 + (y/Ry)^2]^gamma).  For a = b and Rx = Ry this is
                2 pi int_0^a r exp(-(r/R)^(2 gamma)) dr; in general it is evaluated
                numerically in elliptic coordinates.
    uniform:    A = pi a b.
    """
    if cross_section == "uniform":
        return math.pi * a_major * a_minor
    # x = a s cos t, y = b s sin t, dA = a b s ds dt
    n_s, n_t = 400, 64 if (R_major != R_minor or a_major != a_minor) else 1
    total = 0.0
    for it in range(n_t):
        t = 2 * math.pi * (it + 0.5) / n_t
        c, s_ = math.cos(t), math.sin(t)
        acc = 0.0
        for i in range(n_s + 1):
            s = i / n_s
            x, y = a_major * s * c, a_minor * s * s_
            q = (x / R_major) ** 2 + (y / R_minor) ** 2
            f = math.exp(-q ** gamma) * s
            w = 1 if i in (0, n_s) else (4 if i % 2 else 2)   # Simpson
            acc += w * f
        total += acc / (3 * n_s)
    return a_major * a_minor * total * (2 * math.pi / n_t)


def domain_exit_distance(target, back_dir, domain, cylindrical: bool) -> float:
    """Distance from target along back_dir until the point leaves the domain.

    target, back_dir: (x, y) in grid coordinates (1D: y ignored, pass 0).
    domain: (xmin, xmax, ymin, ymax); ymin/ymax None in 1D.
    In cylindrical r-z geometry the domain is |x| <= xmax (the ray tracer is 3D).
    """
    xmin, xmax, ymin, ymax = domain
    tx, ty = target
    dx, dy = back_dir
    cands = []
    if abs(dx) > 1e-15:
        if cylindrical:
            bounds = (xmax, -xmax)
        else:
            bounds = (xmin, xmax)
        for b in bounds:
            L = (b - tx) / dx
            if L > 0:
                cands.append(L)
    if ymin is not None and abs(dy) > 1e-15:
        for b in (ymin, ymax):
            L = (b - ty) / dy
            if L > 0:
                cands.append(L)
    return min(cands) if cands else 0.0


def inside_domain(pt, domain, cylindrical: bool, tol: float = 0.0) -> bool:
    xmin, xmax, ymin, ymax = domain
    x, y = pt
    xi = (abs(x) < xmax - tol) if cylindrical else (xmin + tol < x < xmax - tol)
    if ymin is None:
        return xi
    return xi and ymin + tol < y < ymax - tol
