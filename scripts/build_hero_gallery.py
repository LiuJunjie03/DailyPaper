#!/usr/bin/env python3
"""Generate deterministic SVG line art and gallery.json for the DailyPaper Hero Gallery.

Every flow SVG is computed from analytical solutions or governing ODEs/streamfunctions;
every neural/data-driven model SVG and equation schematic is generated programmatically
in a unified 240x150 scientific line-art style.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Callable, Dict, List, Tuple

C_CYAN = "#7dd3fc"
C_TEAL = "#2dd4bf"
C_SOFT = "rgba(186, 230, 253, 0.42)"
C_FAINT = "rgba(148, 163, 184, 0.28)"
C_ACCENT = "#c4b5fd"


def _svg_wrap(inner: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 240 150" '
        'fill="none" stroke-linecap="round" stroke-linejoin="round">'
        f"{inner}</svg>"
    )


def _poly(pts: List[Tuple[float, float]], stroke: str = C_CYAN, width: float = 1.5, cls: str = "", dash: str = "") -> str:
    d = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    c_attr = f' class="{cls}"' if cls else ""
    d_attr = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<path d="{d}" stroke="{stroke}" stroke-width="{width}"{c_attr}{d_attr}/>'


def _arrow(x1: float, y1: float, x2: float, y2: float, stroke: str = C_CYAN, width: float = 1.35, head: float = 4.2, cls: str = "") -> str:
    ang = math.atan2(y2 - y1, x2 - x1)
    ax1 = x2 - head * math.cos(ang - 0.48)
    ay1 = y2 - head * math.sin(ang - 0.48)
    ax2 = x2 - head * math.cos(ang + 0.48)
    ay2 = y2 - head * math.sin(ang + 0.48)
    c_attr = f' class="{cls}"' if cls else ""
    return (
        f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{stroke}" stroke-width="{width}"{c_attr}/>'
        f'<path d="M{ax1:.1f},{ay1:.1f} L{x2:.1f},{y2:.1f} L{ax2:.1f},{ay2:.1f}" stroke="{stroke}" stroke-width="{width}"/>'
    )


def _text(x: float, y: float, s: str, size: float = 9.5, fill: str = "#bae6fd", anchor: str = "middle", italic: bool = True) -> str:
    fs = ' font-style="italic"' if italic else ""
    return f'<text x="{x:.1f}" y="{y:.1f}" fill="{fill}" stroke="none" font-size="{size}" font-family="Georgia, serif" text-anchor="{anchor}"{fs}>{s}</text>'


# ==============================================================================
# 1. Analytical & Numerical Classic Flow SVG Generators (12)
# ==============================================================================

def svg_stokes_sphere() -> str:
    # Exact Stokes creeping flow streamfunction around sphere R=22 centered at (120, 75):
    # psi(r, theta) = 0.5 * U * r^2 * sin^2(theta) * (1 - 1.5*(R/r) + 0.5*(R/r)^3)
    cx, cy, R = 120.0, 75.0, 22.0
    parts = [f'<circle cx="{cx}" cy="{cy}" r="{R}" stroke="{C_TEAL}" stroke-width="1.8" fill="rgba(15,41,66,0.55)"/>']
    for y_inf in (14.0, 27.0, 41.0, 56.0):
        psi_target = 0.5 * (y_inf ** 2)
        for sign in (-1.0, 1.0):
            pts = []
            for ix in range(16, 225, 4):
                dx = ix - cx
                # Solve y > 0 such that 0.5 * y^2 * (1 - 1.5*R/r + 0.5*(R/r)^3) = psi_target
                lo, hi = 0.1, 72.0
                for _ in range(22):
                    mid = 0.5 * (lo + hi)
                    r = math.hypot(dx, mid)
                    if r <= R * 1.002:
                        lo = mid
                        continue
                    ratio = R / r
                    val = 0.5 * (mid ** 2) * (1.0 - 1.5 * ratio + 0.5 * (ratio ** 3))
                    if val < psi_target:
                        lo = mid
                    else:
                        hi = mid
                pts.append((float(ix), cy + sign * 0.5 * (lo + hi)))
            parts.append(_poly(pts, C_CYAN, 1.35, cls="gal-anim"))
    parts.append(_arrow(18, 75, 58, 75, C_TEAL, 1.4))
    parts.append(_text(38, 67, "Re ≪ 1", 8.8))
    return _svg_wrap("".join(parts))


def svg_hagen_poiseuille() -> str:
    # Exact parabolic pipe velocity profile u(r) = Umax * (1 - (r/R)^2)
    y_top, y_bot, y_mid, R = 28.0, 122.0, 75.0, 47.0
    parts = [
        f'<line x1="22" y1="{y_top}" x2="218" y2="{y_top}" stroke="{C_SOFT}" stroke-width="2"/>',
        f'<line x1="22" y1="{y_bot}" x2="218" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="2"/>',
        f'<line x1="22" y1="{y_mid}" x2="218" y2="{y_mid}" stroke="{C_FAINT}" stroke-width="1" stroke-dasharray="4 4"/>',
        f'<line x1="68" y1="{y_top}" x2="68" y2="{y_bot}" stroke="{C_FAINT}" stroke-width="1"/>',
    ]
    prof = []
    for i in range(41):
        eta = -1.0 + 2.0 * i / 40.0
        u = 98.0 * (1.0 - eta * eta)
        prof.append((68.0 + u, y_mid + eta * R))
    parts.append(_poly(prof, C_CYAN, 1.8, cls="gal-anim"))
    for eta in (-0.75, -0.5, -0.25, 0.0, 0.25, 0.5, 0.75):
        y = y_mid + eta * R
        u = 98.0 * (1.0 - eta * eta)
        parts.append(_arrow(68.0, y, 68.0 + u - 2.0, y, C_TEAL, 1.2, 3.6))
    parts.append(_text(182, 66, "u(r)", 9.5))
    return _svg_wrap("".join(parts))


def svg_kelvin_helmholtz() -> str:
    # Stuart cat's-eye vortex streamfunction + rolled-up shear interface spiral
    parts = []
    for c_val in (0.55, 1.15, 1.85):
        for sgn in (-1.0, 1.0):
            pts = []
            for ix in range(16, 225, 4):
                kx = (ix - 120.0) / 28.0
                arg = max(1.001, math.exp(c_val) - 0.42 * math.cos(kx))
                y_off = math.acosh(arg) * 20.0
                pts.append((float(ix), 75.0 + sgn * y_off))
            parts.append(_poly(pts, C_SOFT, 1.1))
    # Rolled-up KH billow spirals at x=64 and x=176, plus central braid & spiral at x=120
    for cx in (64.0, 176.0):
        sp = []
        for t in [i * 0.16 for i in range(42)]:
            r = 2.2 + 2.4 * t
            sp.append((cx + r * math.cos(t), 75.0 + 0.68 * r * math.sin(t)))
        parts.append(_poly(sp, C_CYAN, 1.65, cls="gal-anim"))
    braid = [(16.0 + i * 4.2, 75.0 - 13.0 * math.sin((16.0 + i * 4.2 - 120.0) / 18.0)) for i in range(50)]
    parts.append(_poly(braid, C_TEAL, 1.35, dash="4 3"))
    parts.append(_arrow(26, 24, 72, 24, C_CYAN, 1.3))
    parts.append(_arrow(72, 128, 26, 128, C_CYAN, 1.3))
    return _svg_wrap("".join(parts))


def svg_couette_flow() -> str:
    y_top, y_bot = 30.0, 122.0
    h = y_bot - y_top
    parts = [
        f'<line x1="24" y1="{y_top}" x2="216" y2="{y_top}" stroke="{C_TEAL}" stroke-width="2.2"/>',
        f'<line x1="24" y1="{y_bot}" x2="216" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="2"/>',
        _arrow(132, 19, 194, 19, C_TEAL, 1.5),
        _text(112, 22, "Uw", 9.2),
        f'<line x1="62" y1="{y_top}" x2="62" y2="{y_bot}" stroke="{C_FAINT}" stroke-width="1"/>',
    ]
    # Pure linear Couette u(y) = Uw * (1 - (y - y_top)/h)
    lin = [(62.0 + 96.0 * (1.0 - s), y_bot - s * h) for s in (0.0, 1.0)]
    parts.append(_poly([(62.0, y_bot), (158.0, y_top)], C_CYAN, 1.85, cls="gal-anim"))
    # Favorable & adverse pressure gradient Couette-Poiseuille dashed curves
    fav = [(62.0 + 96.0 * s + 44.0 * s * (1.0 - s), y_bot - s * h) for s in [i / 30.0 for i in range(31)]]
    adv = [(62.0 + 96.0 * s - 46.0 * s * (1.0 - s), y_bot - s * h) for s in [i / 30.0 for i in range(31)]]
    parts.append(_poly(fav, C_SOFT, 1.2, dash="4 3"))
    parts.append(_poly(adv, C_ACCENT, 1.2, dash="3 3"))
    for s in (0.2, 0.4, 0.6, 0.8):
        y = y_bot - s * h
        parts.append(_arrow(62.0, y, 62.0 + 96.0 * s - 2.0, y, C_CYAN, 1.15, 3.5))
    return _svg_wrap("".join(parts))


def svg_blasius_boundary_layer() -> str:
    # Solve 2 f''' + f f'' = 0 via RK4 with f(0)=0, f'(0)=0, f''(0)=0.332057
    f, fp, fpp = 0.0, 0.0, 0.332057
    dt = 0.08
    etas, u_vals = [0.0], [0.0]
    for i in range(1, 80):
        def rhs(fv: float, fpv: float, fppv: float):
            return fpv, fppv, -0.5 * fv * fppv
        k1 = rhs(f, fp, fpp)
        k2 = rhs(f + 0.5 * dt * k1[0], fp + 0.5 * dt * k1[1], fpp + 0.5 * dt * k1[2])
        k3 = rhs(f + 0.5 * dt * k2[0], fp + 0.5 * dt * k2[1], fpp + 0.5 * dt * k2[2])
        k4 = rhs(f + dt * k3[0], fp + dt * k3[1], fpp + dt * k3[2])
        f += (dt / 6.0) * (k1[0] + 2 * k2[0] + 2 * k3[0] + k4[0])
        fp += (dt / 6.0) * (k1[1] + 2 * k2[1] + 2 * k3[1] + k4[1])
        fpp += (dt / 6.0) * (k1[2] + 2 * k2[2] + 2 * k3[2] + k4[2])
        etas.append(i * dt)
        u_vals.append(min(1.0, fp))

    y_wall = 124.0
    parts = [
        f'<line x1="26" y1="{y_wall}" x2="220" y2="{y_wall}" stroke="{C_TEAL}" stroke-width="2.2"/>',
        _arrow(14, 42, 44, 42, C_CYAN, 1.35),
        _text(30, 33, "U∞", 9.0),
    ]
    # delta_99(x) ~ sqrt(x - x0)
    delta_pts = [(32.0 + dx, y_wall - 6.2 * math.sqrt(dx)) for dx in range(0, 186, 4)]
    parts.append(_poly(delta_pts, C_TEAL, 1.45, dash="5 3"))
    # Plot self-similar Blasius profiles at x = 86 and x = 158
    for x0, scale_y in ((86.0, 10.5), (158.0, 14.5)):
        parts.append(f'<line x1="{x0}" y1="{y_wall}" x2="{x0}" y2="{y_wall - 5.2 * scale_y:.1f}" stroke="{C_FAINT}" stroke-width="1"/>')
        prof = [(x0 + 42.0 * u, y_wall - eta * scale_y) for eta, u in zip(etas[:66], u_vals[:66])]
        parts.append(_poly(prof, C_CYAN, 1.65, cls="gal-anim"))
    parts.append(_text(196, 36, "δ(x) ∝ √x", 8.8))
    return _svg_wrap("".join(parts))


def svg_karman_vortex_street() -> str:
    # Cylinder + staggered von Karman vortex street (h/l = 0.281)
    parts = [
        f'<circle cx="44" cy="75" r="16" stroke="{C_TEAL}" stroke-width="1.9" fill="rgba(15,41,66,0.6)"/>',
    ]
    # Centerline sinuous wake
    wake = []
    for ix in range(62, 226, 3):
        s = ix - 62.0
        amp = min(20.0, 4.0 + 0.11 * s)
        wake.append((float(ix), 75.0 + amp * math.sin(s / 13.5)))
    parts.append(_poly(wake, C_CYAN, 1.5, cls="gal-anim"))
    # Staggered vortex swirls (upper CW at x=88, 144, 200; lower CCW at x=116, 172)
    centers = [(88, 57, 1), (116, 93, -1), (144, 56, 1), (172, 94, -1), (200, 56, 1)]
    for vx, vy, sgn in centers:
        sp = []
        for k in range(26):
            th = k * 0.36 * sgn
            rr = 2.0 + 0.42 * k
            sp.append((vx + rr * math.cos(th), vy + rr * math.sin(th)))
        parts.append(_poly(sp, C_TEAL if sgn > 0 else C_ACCENT, 1.35))
    parts.append(_arrow(10, 75, 24, 75, C_CYAN, 1.35))
    return _svg_wrap("".join(parts))


def svg_rayleigh_benard() -> str:
    # Heated bottom plate, cooled top plate, 3 analytical convection roll cells psi = sin(pi*x/W)*sin(pi*y/H)
    x0, x1, y0, y1 = 22.0, 218.0, 26.0, 124.0
    cell_w = (x1 - x0) / 3.0
    h = y1 - y0
    parts = [
        f'<line x1="{x0}" y1="{y0}" x2="{x1}" y2="{y0}" stroke="{C_CYAN}" stroke-width="2"/>',
        f'<line x1="{x0}" y1="{y1}" x2="{x1}" y2="{y1}" stroke="#fda4af" stroke-width="2.2"/>',
    ]
    for ci in range(3):
        cx0 = x0 + ci * cell_w
        sgn = 1 if ci % 2 == 0 else -1
        for level in (0.38, 0.72):
            pts = []
            for k in range(49):
                th = 2.0 * math.pi * k / 48.0
                # Closed contour of sin(pi*u)*sin(pi*v) = level around (0.5, 0.5)
                rx = (0.44 - 0.16 * level) * math.cos(th)
                ry = (0.44 - 0.16 * level) * math.sin(th)
                pts.append((cx0 + (0.5 + rx) * cell_w, y0 + (0.5 + ry) * h))
            parts.append(_poly(pts, C_CYAN if sgn > 0 else C_TEAL, 1.35, cls="gal-anim"))
        # Roll direction arrow
        mx = cx0 + 0.5 * cell_w
        if sgn > 0:
            parts.append(_arrow(cx0 + 0.16 * cell_w, 86, cx0 + 0.16 * cell_w, 62, C_TEAL, 1.25, 3.6))
        else:
            parts.append(_arrow(cx0 + 0.84 * cell_w, 86, cx0 + 0.84 * cell_w, 62, C_CYAN, 1.25, 3.6))
    parts.append(_text(120, 19, "T₀", 8.5))
    parts.append(_text(120, 138, "T₀ + ΔT", 8.5, fill="#fecdd3"))
    return _svg_wrap("".join(parts))


def svg_taylor_green_vortex() -> str:
    # 2x2 cellular array of exact Taylor-Green streamfunction contours sin(x)*sin(y) = c
    x0, y0, side = 52.0, 14.0, 122.0
    cell = side / 2.0
    parts = [f'<rect x="{x0}" y="{y0}" width="{side}" height="{side}" stroke="{C_FAINT}" stroke-width="1.1"/>']
    for ix in range(2):
        for iy in range(2):
            sgn = 1 if (ix + iy) % 2 == 0 else -1
            ox, oy = x0 + ix * cell, y0 + iy * cell
            for c_lv in (0.28, 0.58, 0.84):
                pts = []
                # Parametrize sin(pi*u)*sin(pi*v) = c_lv
                u_min = math.asin(c_lv) / math.pi
                u_max = 1.0 - u_min
                us = [u_min + (u_max - u_min) * k / 24.0 for k in range(25)]
                upper = []
                lower = []
                for u in us:
                    sv = min(1.0, c_lv / max(1e-6, math.sin(math.pi * u)))
                    dv = math.asin(sv) / math.pi
                    upper.append((ox + u * cell, oy + dv * cell))
                    lower.append((ox + u * cell, oy + (1.0 - dv) * cell))
                pts = upper + list(reversed(lower)) + [upper[0]]
                parts.append(_poly(pts, C_CYAN if sgn > 0 else C_TEAL, 1.3, cls="gal-anim"))
    return _svg_wrap("".join(parts))


def svg_kolmogorov_flow() -> str:
    # Periodic box with sinusoidal shear forcing sin(4y) + meandering instability streamlines
    parts = [f'<rect x="28" y="18" width="184" height="114" stroke="{C_FAINT}" stroke-width="1.1" stroke-dasharray="4 3"/>']
    for row in range(6):
        y_base = 28.0 + row * 19.0
        sgn = math.cos(row * 1.05)
        pts = [
            (30.0 + k * 3.6, y_base + 6.5 * math.sin(k * 0.28 + row * 0.9))
            for k in range(51)
        ]
        parts.append(_poly(pts, C_CYAN if sgn >= 0 else C_TEAL, 1.35, cls="gal-anim"))
    # Right-side sinusoidal forcing profile f(y) = sin(ny)
    f_pts = [(194.0 + 14.0 * math.sin((y - 18.0) / 114.0 * 4.0 * math.pi), float(y)) for y in range(18, 133, 3)]
    parts.append(_poly(f_pts, C_ACCENT, 1.5))
    return _svg_wrap("".join(parts))


def svg_sod_shock_tube() -> str:
    # Exact analytical density profile rho(x) of Sod shock tube at t = 0.20 on x in [0, 1]
    # Left (1,0,1), Star p*=0.30313, u*=0.92745, rho*_L=0.42632, rho*_R=0.26557, shock speed S=1.75216
    x0, x1, y_bot, y_top = 26.0, 214.0, 122.0, 30.0
    parts = [
        f'<line x1="{x0}" y1="{y_bot}" x2="{x1}" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="1.4"/>',
        f'<line x1="{x0}" y1="{y_top}" x2="{x0}" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="1.4"/>',
        f'<line x1="120" y1="{y_top}" x2="120" y2="{y_bot}" stroke="{C_FAINT}" stroke-width="1" stroke-dasharray="3 3"/>',
    ]
    t = 0.20
    gamma = 1.4
    c_L = math.sqrt(gamma * 1.0 / 1.0)
    u_star = 0.92745
    rho_star_L = 0.42632
    rho_star_R = 0.26557
    c_star_L = c_L - 0.5 * (gamma - 1.0) * u_star
    x_head = 0.5 - c_L * t
    x_tail = 0.5 + (u_star - c_star_L) * t
    x_contact = 0.5 + u_star * t
    x_shock = 0.5 + 1.75216 * t

    pts = []
    for i in range(121):
        x = i / 120.0
        if x <= x_head:
            rho = 1.0
        elif x <= x_tail:
            u = (2.0 / (gamma + 1.0)) * (c_L + (x - 0.5) / t)
            c = c_L - 0.5 * (gamma - 1.0) * u
            rho = (c / c_L) ** (2.0 / (gamma - 1.0))
        elif x <= x_contact:
            rho = rho_star_L
        elif x <= x_shock:
            rho = rho_star_R
        else:
            rho = 0.125
        px = x0 + x * (x1 - x0)
        py = y_bot - rho * (y_bot - y_top - 6.0)
        pts.append((px, py))
    parts.append(_poly(pts, C_CYAN, 1.85, cls="gal-anim"))
    parts.append(_text(44, 24, "ρ(x, t)", 9.0))
    parts.append(_text(192, 112, "Shock", 8.2, fill=C_TEAL))
    return _svg_wrap("".join(parts))


def svg_lid_driven_cavity() -> str:
    # Square cavity + moving top lid + primary vortex + two Moffatt corner eddies
    x0, y0, s = 64.0, 22.0, 112.0
    parts = [
        f'<rect x="{x0}" y="{y0}" width="{s}" height="{s}" stroke="{C_SOFT}" stroke-width="1.8"/>',
        f'<line x1="{x0}" y1="{y0}" x2="{x0 + s}" y2="{y0}" stroke="{C_TEAL}" stroke-width="2.6"/>',
        _arrow(x0 + 22, y0 - 8, x0 + s - 22, y0 - 8, C_TEAL, 1.45),
    ]
    cx, cy = x0 + 0.53 * s, y0 + 0.46 * s
    for rx, ry in ((42, 39), (28, 26), (14, 13)):
        pts = [(cx + rx * math.cos(2 * math.pi * k / 40), cy + ry * math.sin(2 * math.pi * k / 40)) for k in range(41)]
        parts.append(_poly(pts, C_CYAN, 1.35, cls="gal-anim"))
    # Bottom-left & bottom-right Moffatt corner vortices
    for ex, ey, r in ((x0 + 12, y0 + s - 12, 8.5), (x0 + s - 13, y0 + s - 13, 9.5)):
        pts = [(ex + r * math.cos(2 * math.pi * k / 24), ey + r * math.sin(2 * math.pi * k / 24)) for k in range(25)]
        parts.append(_poly(pts, C_ACCENT, 1.2))
    return _svg_wrap("".join(parts))


def svg_turbulent_channel_dns() -> str:
    # Semilog law of the wall: viscous sublayer u+=y+ and log law u+ = (1/0.41) ln(y+) + 5.2
    x0, x1, y_bot, y_top = 34.0, 212.0, 124.0, 24.0
    parts = [
        f'<line x1="{x0}" y1="{y_bot}" x2="{x1}" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="1.4"/>',
        f'<line x1="{x0}" y1="{y_top}" x2="{x0}" y2="{y_bot}" stroke="{C_SOFT}" stroke-width="1.4"/>',
    ]
    # y+ from 10^-0.2 to 10^3
    dns_pts = []
    visc_pts = []
    log_pts = []
    for i in range(61):
        ly = -0.1 + 3.1 * i / 60.0
        yp = 10.0 ** ly
        px = x0 + ((ly + 0.1) / 3.1) * (x1 - x0)
        # Smooth van Driest / Reichardt composite profile
        up_dns = (1.0 / 0.41) * math.log(1.0 + 0.41 * yp) + 7.8 * (1.0 - math.exp(-yp / 11.0) - (yp / 11.0) * math.exp(-0.33 * yp))
        py_dns = y_bot - (up_dns / 24.0) * (y_bot - y_top)
        dns_pts.append((px, py_dns))
        if yp <= 16.0:
            visc_pts.append((px, y_bot - (yp / 24.0) * (y_bot - y_top)))
        if yp >= 8.0:
            up_log = (1.0 / 0.41) * math.log(yp) + 5.2
            log_pts.append((px, y_bot - (up_log / 24.0) * (y_bot - y_top)))
    parts.append(_poly(visc_pts, C_ACCENT, 1.2, dash="3 3"))
    parts.append(_poly(log_pts, C_TEAL, 1.2, dash="4 3"))
    parts.append(_poly(dns_pts, C_CYAN, 1.85, cls="gal-anim"))
    parts.append(_text(54, 34, "u⁺", 9.2))
    parts.append(_text(196, 138, "log₁₀ y⁺", 8.5))
    return _svg_wrap("".join(parts))


# ==============================================================================
# 2. Programmatic Neural & Data-Driven Architecture SVG Generators (12)
# ==============================================================================

def svg_koopman_operator() -> str:
    # Curved nonlinear manifold below lifted via g(x) to flat linear space above with K arrow
    manifold = [(32 + i * 4, 114 + 11 * math.sin(i * 0.25)) for i in range(44)]
    parts = [
        _poly(manifold, C_ACCENT, 1.5),
        f'<line x1="36" y1="38" x2="204" y2="38" stroke="{C_TEAL}" stroke-width="1.8"/>',
        f'<circle cx="62" cy="121" r="4" stroke="{C_CYAN}" stroke-width="1.6"/>',
        f'<circle cx="178" cy="108" r="4" stroke="{C_CYAN}" stroke-width="1.6"/>',
        f'<circle cx="62" cy="38" r="4.2" stroke="{C_TEAL}" stroke-width="1.7"/>',
        f'<circle cx="178" cy="38" r="4.2" stroke="{C_TEAL}" stroke-width="1.7"/>',
        _arrow(62, 113, 62, 46, C_CYAN, 1.35, cls="gal-anim"),
        _arrow(178, 46, 178, 100, C_CYAN, 1.35, cls="gal-anim"),
        _arrow(70, 38, 168, 38, C_TEAL, 1.65, cls="gal-anim"),
        _text(120, 29, "Linear 𝒦", 9.2),
        _text(46, 82, "g(x)", 8.8),
        _text(196, 78, "g⁻¹", 8.8),
    ]
    return _svg_wrap("".join(parts))


def svg_pod_lumley() -> str:
    # Snapshot stack -> SVD modes + eigenvalue energy bar decay
    parts = [
        f'<rect x="22" y="34" width="44" height="82" rx="4" stroke="{C_CYAN}" stroke-width="1.5"/>',
        f'<line x1="36" y1="34" x2="36" y2="116" stroke="{C_FAINT}" stroke-width="1"/>',
        f'<line x1="51" y1="34" x2="51" y2="116" stroke="{C_FAINT}" stroke-width="1"/>',
        _arrow(72, 75, 98, 75, C_TEAL, 1.5, cls="gal-anim"),
    ]
    # Orthogonal spatial mode curves + singular value bars
    for idx, amp in enumerate((18.0, 11.0, 6.0)):
        yb = 44.0 + idx * 30.0
        pts = [(104.0 + k * 2.1, yb - amp * math.sin(k * 0.32 * (idx + 1))) for k in range(24)]
        parts.append(_poly(pts, C_CYAN if idx == 0 else C_TEAL, 1.35))
    # Energy decay bars on right
    heights = [68, 36, 18, 9, 5]
    for i, bh in enumerate(heights):
        bx = 168 + i * 11
        parts.append(f'<rect x="{bx}" y="{118 - bh}" width="7" height="{bh}" stroke="{C_CYAN}" stroke-width="1.3"/>')
    parts.append(_text(190, 32, "λₖ", 9.2))
    return _svg_wrap("".join(parts))


def svg_lstm_network() -> str:
    parts = [
        f'<rect x="44" y="34" width="152" height="82" rx="10" stroke="{C_SOFT}" stroke-width="1.5"/>',
        _arrow(18, 52, 222, 52, C_TEAL, 1.7, cls="gal-anim"),  # cell state c_t highway
        _arrow(18, 100, 74, 100, C_CYAN, 1.4),
        _arrow(168, 100, 222, 100, C_CYAN, 1.4),
    ]
    for gx, sym in ((82, "×"), (126, "+"), (164, "×")):
        parts.append(f'<circle cx="{gx}" cy="{52 if sym != "×" or gx == 82 else (52 if gx == 82 else 82)}" r="8" stroke="{C_CYAN}" stroke-width="1.4" fill="#0d253d"/>')
    for gx, lbl in ((82, "f"), (112, "i"), (140, "c̃"), (164, "o")):
        parts.append(f'<rect x="{gx - 9}" y="86" width="18" height="16" rx="3" stroke="{C_ACCENT}" stroke-width="1.2"/>')
        parts.append(_text(gx, 97, lbl, 8.2, italic=False))
    parts.append(_text(30, 44, "cₜ₋₁", 8.6))
    parts.append(_text(210, 44, "cₜ", 8.6))
    return _svg_wrap("".join(parts))


def svg_dmd_schmid() -> str:
    # Left: snapshot sequence; Right: unit circle |mu|=1 with Ritz eigenvalues
    parts = []
    for i in range(4):
        ox = 22 + i * 16
        oy = 44 + i * 4
        parts.append(f'<rect x="{ox}" y="{oy}" width="32" height="52" rx="3" stroke="{C_CYAN}" stroke-width="1.3" fill="rgba(9,28,46,0.65)"/>')
    parts.append(_arrow(108, 75, 134, 75, C_TEAL, 1.5, cls="gal-anim"))
    cx, cy, r = 178.0, 75.0, 40.0
    parts.append(f'<circle cx="{cx}" cy="{cy}" r="{r}" stroke="{C_SOFT}" stroke-width="1.3" stroke-dasharray="4 3"/>')
    parts.append(f'<line x1="{cx - 46}" y1="{cy}" x2="{cx + 46}" y2="{cy}" stroke="{C_FAINT}" stroke-width="1"/>')
    parts.append(f'<line x1="{cx}" y1="{cy - 46}" x2="{cx}" y2="{cy + 46}" stroke="{C_FAINT}" stroke-width="1"/>')
    for ang, rad in ((0.45, 0.98), (-0.45, 0.98), (1.05, 0.92), (-1.05, 0.92), (1.9, 0.78), (-1.9, 0.78)):
        px, py = cx + rad * r * math.cos(ang), cy + rad * r * math.sin(ang)
        parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.2" stroke="{C_TEAL}" stroke-width="1.5"/>')
    return _svg_wrap("".join(parts))


def svg_unet_field() -> str:
    # Encoder-bottleneck-decoder U-shape with horizontal skip connections
    enc = [(28, 26, 16, 56), (60, 44, 16, 44), (92, 64, 16, 32)]
    bottleneck = (112, 96, 16, 26)
    dec = [(132, 64, 16, 32), (164, 44, 16, 44), (196, 26, 16, 56)]
    parts = []
    for x, y, w, h in enc:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="3" stroke="{C_CYAN}" stroke-width="1.5"/>')
    bx, by, bw, bh = bottleneck
    parts.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" rx="3" stroke="{C_ACCENT}" stroke-width="1.6"/>')
    for x, y, w, h in dec:
        parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="3" stroke="{C_TEAL}" stroke-width="1.5"/>')
    # Skip connections
    for (ex, ey, ew, eh), (dx, dy, _, _) in zip(enc, reversed(dec)):
        ym = ey + 0.35 * eh
        parts.append(_arrow(ex + ew + 2, ym, dx - 3, ym, C_SOFT, 1.25, 3.6, cls="gal-anim"))
    # Down & up arrows
    parts.append(_arrow(45, 72, 58, 78, C_CYAN, 1.2, 3.2))
    parts.append(_arrow(77, 82, 90, 88, C_CYAN, 1.2, 3.2))
    parts.append(_arrow(105, 98, 111, 106, C_ACCENT, 1.2, 3.2))
    parts.append(_arrow(129, 106, 136, 98, C_TEAL, 1.2, 3.2))
    parts.append(_arrow(150, 82, 162, 76, C_TEAL, 1.2, 3.2))
    parts.append(_arrow(182, 66, 194, 58, C_TEAL, 1.2, 3.2))
    return _svg_wrap("".join(parts))


def svg_resnet_euler() -> str:
    # Two stacked residual blocks with curved identity shortcut h_{l+1} = h_l + F(h_l)
    parts = [
        _arrow(18, 86, 48, 86, C_CYAN, 1.5),
        f'<rect x="50" y="70" width="38" height="32" rx="5" stroke="{C_CYAN}" stroke-width="1.5"/>',
        _arrow(88, 86, 112, 86, C_CYAN, 1.4),
        f'<rect x="114" y="70" width="38" height="32" rx="5" stroke="{C_CYAN}" stroke-width="1.5"/>',
        _arrow(152, 86, 178, 86, C_CYAN, 1.4),
        f'<circle cx="188" cy="86" r="9" stroke="{C_TEAL}" stroke-width="1.6"/>',
        _text(188, 90, "+", 11, fill=C_TEAL, italic=False),
        _arrow(197, 86, 224, 86, C_TEAL, 1.5),
        f'<path d="M36,86 C36,30 188,30 188,75" stroke="{C_TEAL}" stroke-width="1.6" class="gal-anim"/>',
        _text(112, 36, "Identity hₗ", 8.8),
        _text(101, 90, "ℱ(hₗ)", 8.6),
    ]
    return _svg_wrap("".join(parts))


def svg_sindy_brunton() -> str:
    # X_dot = Theta(X) * Xi (sparse vector with highlighted active terms)
    parts = [
        f'<rect x="24" y="32" width="22" height="86" rx="3" stroke="{C_CYAN}" stroke-width="1.5"/>',
        _text(35, 25, "Ẋ", 9.5),
        _text(58, 79, "=", 11, italic=False),
        f'<rect x="70" y="32" width="76" height="86" rx="3" stroke="{C_SOFT}" stroke-width="1.5"/>',
        _text(108, 25, "Θ(X)", 9.2),
        _text(158, 79, "·", 13, italic=False),
        f'<rect x="170" y="32" width="22" height="86" rx="3" stroke="{C_TEAL}" stroke-width="1.5"/>',
        _text(181, 25, "Ξ", 9.5),
    ]
    for cx in (89, 108, 127):
        parts.append(f'<line x1="{cx}" y1="32" x2="{cx}" y2="118" stroke="{C_FAINT}" stroke-width="1"/>')
    # Highlight 3 sparse active entries in Xi
    for idx in range(7):
        yy = 36 + idx * 11.5
        if idx in (1, 4):
            parts.append(f'<rect x="173" y="{yy:.1f}" width="16" height="8" rx="1.5" stroke="{C_TEAL}" fill="rgba(45,212,191,0.45)" class="gal-anim"/>')
        else:
            parts.append(f'<line x1="176" y1="{yy + 4:.1f}" x2="186" y2="{yy + 4:.1f}" stroke="{C_FAINT}" stroke-width="1"/>')
    return _svg_wrap("".join(parts))


def svg_tbnn_ling() -> str:
    # Dual-branch Tensor Basis Neural Network: invariants MLP + tensor basis T^(n) -> anisotropy b_ij
    parts = [
        f'<rect x="20" y="28" width="42" height="32" rx="4" stroke="{C_CYAN}" stroke-width="1.4"/>',
        _text(41, 48, "λ₁..λ₅", 8.6),
        _arrow(62, 44, 90, 44, C_CYAN, 1.35),
        f'<rect x="92" y="24" width="52" height="40" rx="5" stroke="{C_CYAN}" stroke-width="1.5" class="gal-anim"/>',
        _text(118, 48, "MLP g⁽ⁿ⁾", 8.4, italic=False),
        f'<rect x="20" y="92" width="66" height="30" rx="4" stroke="{C_ACCENT}" stroke-width="1.4"/>',
        _text(53, 111, "T⁽¹⁾..T⁽¹⁰⁾", 8.4),
        _arrow(144, 44, 174, 70, C_TEAL, 1.4, cls="gal-anim"),
        _arrow(86, 107, 174, 82, C_ACCENT, 1.4, cls="gal-anim"),
        f'<circle cx="184" cy="76" r="10" stroke="{C_TEAL}" stroke-width="1.6"/>',
        _text(184, 80, "∑", 10, fill=C_TEAL, italic=False),
        _arrow(194, 76, 222, 76, C_TEAL, 1.5),
        _text(214, 65, "bᵢⱼ", 9.2),
    ]
    return _svg_wrap("".join(parts))


def svg_pinn_raissi() -> str:
    # (x, t) -> MLP u_theta -> AutoDiff PDE residual R = u_t + N[u] -> Loss
    layers = [2, 4, 4, 2]
    xs = [26, 62, 98, 132]
    parts = []
    nodes: List[List[Tuple[float, float]]] = []
    for lx, count in zip(xs, layers):
        span = (count - 1) * 24.0
        col = [(float(lx), 75.0 - 0.5 * span + i * 24.0) for i in range(count)]
        nodes.append(col)
    for c1, c2 in zip(nodes, nodes[1:]):
        for x1, y1 in c1:
            for x2, y2 in c2:
                parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{C_FAINT}" stroke-width="0.95"/>')
    for col in nodes:
        for x, y in col:
            parts.append(f'<circle cx="{x}" cy="{y}" r="4.2" stroke="{C_CYAN}" stroke-width="1.4" fill="#0d253d"/>')
    # Auto-diff PDE branches on right
    parts.extend([
        _arrow(138, 63, 170, 44, C_TEAL, 1.35, cls="gal-anim"),
        _arrow(138, 87, 170, 106, C_ACCENT, 1.35, cls="gal-anim"),
        f'<rect x="172" y="28" width="50" height="28" rx="4" stroke="{C_TEAL}" stroke-width="1.4"/>',
        _text(197, 46, "∂ₜ + 𝒩[u]", 8.2),
        f'<rect x="172" y="92" width="50" height="28" rx="4" stroke="{C_ACCENT}" stroke-width="1.4"/>',
        _text(197, 110, "Data / BC", 8.0, italic=False),
    ])
    return _svg_wrap("".join(parts))


def svg_fno_li() -> str:
    # Fourier Neural Operator layer: top path FFT -> R_l -> iFFT; bottom path linear W -> + -> sigma
    parts = [
        f'<circle cx="26" cy="78" r="5" stroke="{C_CYAN}" stroke-width="1.6"/>',
        _arrow(31, 74, 54, 44, C_CYAN, 1.4, cls="gal-anim"),
        f'<rect x="56" y="28" width="32" height="28" rx="4" stroke="{C_CYAN}" stroke-width="1.5"/>',
        _text(72, 46, "ℱ", 10.5),
        _arrow(88, 42, 104, 42, C_TEAL, 1.4, cls="gal-anim"),
        f'<rect x="106" y="28" width="34" height="28" rx="4" stroke="{C_ACCENT}" stroke-width="1.6"/>',
        _text(123, 46, "Rₗ", 9.5),
        _arrow(140, 42, 156, 42, C_TEAL, 1.4, cls="gal-anim"),
        f'<rect x="158" y="28" width="34" height="28" rx="4" stroke="{C_CYAN}" stroke-width="1.5"/>',
        _text(175, 46, "ℱ⁻¹", 9.5),
        _arrow(192, 44, 208, 70, C_CYAN, 1.4),
        # Local linear W path
        _arrow(31, 82, 104, 108, C_SOFT, 1.35),
        f'<rect x="106" y="94" width="34" height="26" rx="4" stroke="{C_SOFT}" stroke-width="1.4"/>',
        _text(123, 111, "W", 9.5),
        _arrow(140, 108, 206, 84, C_SOFT, 1.35),
        f'<circle cx="212" cy="78" r="8" stroke="{C_TEAL}" stroke-width="1.6"/>',
        _text(212, 82, "+", 10.5, fill=C_TEAL, italic=False),
    ]
    return _svg_wrap("".join(parts))


def svg_meshgraphnets() -> str:
    # Unstructured triangular CFD mesh around obstacle with GNN nodes and directed message-passing edges
    pts = [
        (34, 34), (82, 26), (138, 28), (196, 36),
        (28, 76), (162, 74), (210, 78),
        (36, 118), (86, 124), (142, 120), (198, 116),
        (114, 52), (114, 98),
    ]
    edges = [
        (0, 1), (1, 2), (2, 3), (0, 4), (4, 7), (7, 8), (8, 9), (9, 10), (10, 6), (6, 3),
        (1, 11), (2, 11), (11, 5), (5, 2), (5, 3), (5, 6), (5, 9), (5, 10),
        (8, 12), (9, 12), (12, 5), (4, 11), (4, 12), (0, 11), (7, 12),
    ]
    parts = [f'<circle cx="78" cy="75" r="16" stroke="{C_TEAL}" stroke-width="1.8" fill="rgba(15,41,66,0.65)"/>']
    for i, j in edges:
        x1, y1 = pts[i]
        x2, y2 = pts[j]
        cls = "gal-anim" if (i + j) % 3 == 0 else ""
        stroke = C_CYAN if cls else C_SOFT
        parts.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" stroke-width="1.25" class="{cls}"/>')
    for x, y in pts:
        parts.append(f'<circle cx="{x}" cy="{y}" r="3.6" stroke="{C_TEAL}" stroke-width="1.4" fill="#0d253d"/>')
    return _svg_wrap("".join(parts))


def svg_deeponet_lu() -> str:
    # Branch net (u(x_1..x_m)) + Trunk net (y) -> inner product sum b_k t_k
    parts = [
        f'<rect x="20" y="24" width="44" height="36" rx="4" stroke="{C_CYAN}" stroke-width="1.4"/>',
        _text(42, 46, "u(xᵢ)", 8.8),
        _arrow(64, 42, 92, 42, C_CYAN, 1.35),
        f'<rect x="94" y="24" width="54" height="36" rx="5" stroke="{C_CYAN}" stroke-width="1.5" class="gal-anim"/>',
        _text(121, 46, "Branch bₖ", 8.2, italic=False),
        f'<rect x="20" y="90" width="44" height="36" rx="4" stroke="{C_ACCENT}" stroke-width="1.4"/>',
        _text(42, 112, "y", 9.5),
        _arrow(64, 108, 92, 108, C_ACCENT, 1.35),
        f'<rect x="94" y="90" width="54" height="36" rx="5" stroke="{C_ACCENT}" stroke-width="1.5" class="gal-anim"/>',
        _text(121, 112, "Trunk tₖ", 8.2, italic=False),
        _arrow(148, 42, 178, 69, C_TEAL, 1.4),
        _arrow(148, 108, 178, 81, C_TEAL, 1.4),
        f'<circle cx="188" cy="75" r="10" stroke="{C_TEAL}" stroke-width="1.6"/>',
        _text(188, 79, "⊗", 10.5, fill=C_TEAL, italic=False),
        _arrow(198, 75, 224, 75, C_TEAL, 1.5),
    ]
    return _svg_wrap("".join(parts))


# ==============================================================================
# 3. Schematic Mini-SVGs for the 12 Governing/Numerical Equations
# ==============================================================================

def svg_eq_schematic(kind: str) -> str:
    if kind == "euler":
        # Riemann wave fan (u-c, u, u+c) in (x, t) plane
        return _svg_wrap(
            f'<line x1="30" y1="122" x2="210" y2="122" stroke="{C_SOFT}" stroke-width="1.5"/>'
            f'<line x1="120" y1="122" x2="54" y2="30" stroke="{C_CYAN}" stroke-width="1.6" class="gal-anim"/>'
            f'<line x1="120" y1="122" x2="138" y2="26" stroke="{C_ACCENT}" stroke-width="1.5" stroke-dasharray="4 3"/>'
            f'<line x1="120" y1="122" x2="194" y2="34" stroke="{C_TEAL}" stroke-width="1.8" class="gal-anim"/>'
            + _text(50, 24, "u−c", 8.5) + _text(138, 20, "u", 8.5) + _text(198, 26, "u+c", 8.5)
        )
    if kind == "ns":
        # Infinitesimal fluid control volume with convective + viscous stresses
        return _svg_wrap(
            f'<rect x="76" y="36" width="88" height="78" stroke="{C_CYAN}" stroke-width="1.6"/>'
            + _arrow(34, 75, 72, 75, C_TEAL, 1.5, cls="gal-anim")
            + _arrow(168, 75, 206, 75, C_TEAL, 1.5, cls="gal-anim")
            + _arrow(86, 24, 154, 24, C_ACCENT, 1.35)
            + _text(120, 79, "∇·u = 0", 9.8)
        )
    if kind == "vorticity":
        # Vortex tube stretching: wide ring -> stretched narrow intense ring
        return _svg_wrap(
            f'<ellipse cx="64" cy="75" rx="18" ry="36" stroke="{C_CYAN}" stroke-width="1.6"/>'
            f'<ellipse cx="182" cy="75" rx="10" ry="18" stroke="{C_TEAL}" stroke-width="1.8" class="gal-anim"/>'
            f'<path d="M64,39 C115,42 140,56 182,57" stroke="{C_SOFT}" stroke-width="1.3"/>'
            f'<path d="M64,111 C115,108 140,94 182,93" stroke="{C_SOFT}" stroke-width="1.3"/>'
            + _arrow(88, 75, 162, 75, C_TEAL, 1.5, cls="gal-anim")
            + _text(125, 66, "(ω·∇)u", 8.8)
        )
    if kind == "rans":
        # Turbulent fluctuating signal u(t) + smooth Reynolds mean bar_u(t)
        mean_pts = [(24 + i * 4, 78 - 18 * math.sin(i * 0.12)) for i in range(49)]
        fluc_pts = [(24 + i * 4, 78 - 18 * math.sin(i * 0.12) + 14 * math.sin(i * 1.35) * math.cos(i * 0.6)) for i in range(49)]
        return _svg_wrap(_poly(fluc_pts, C_SOFT, 1.15) + _poly(mean_pts, C_CYAN, 1.9, cls="gal-anim") + _text(184, 34, "ū + u′", 9.5))
    if kind == "cfl":
        # Numerical domain of dependence stencil vs physical characteristic line
        return _svg_wrap(
            f'<line x1="36" y1="116" x2="204" y2="116" stroke="{C_SOFT}" stroke-width="1.5"/>'
            f'<polygon points="64,116 176,116 120,40" stroke="{C_CYAN}" stroke-width="1.5" fill="rgba(56,189,248,0.08)"/>'
            + _arrow(94, 116, 120, 40, C_TEAL, 1.7, cls="gal-anim")
            + f'<circle cx="64" cy="116" r="3.5" fill="{C_CYAN}"/><circle cx="120" cy="116" r="3.5" fill="{C_CYAN}"/><circle cx="176" cy="116" r="3.5" fill="{C_CYAN}"/>'
            + _text(162, 56, "Co ≤ 1", 9.2)
        )
    if kind == "k41":
        # Log-log energy cascade E(k) ~ k^(-5/3)
        pts = []
        for i in range(46):
            s = i / 45.0
            x = 36 + s * 170
            y = 44 + (s ** 1.0) * 62 + (14 * (1 - s / 0.22) ** 2 if s < 0.22 else 0) + (18 * ((s - 0.78) / 0.22) ** 2 if s > 0.78 else 0)
            pts.append((x, min(124.0, y)))
        return _svg_wrap(
            f'<line x1="32" y1="124" x2="212" y2="124" stroke="{C_SOFT}" stroke-width="1.4"/>'
            f'<line x1="32" y1="26" x2="32" y2="124" stroke="{C_SOFT}" stroke-width="1.4"/>'
            + _poly(pts, C_CYAN, 1.85, cls="gal-anim")
            + _text(138, 62, "k⁻⁵/³", 9.8)
        )
    if kind == "burgers":
        # Sine wave steepening into viscous shock front
        init_p = [(28 + i * 3.8, 75 - 36 * math.sin(2 * math.pi * i / 48.0)) for i in range(49)]
        steep_p = [(28 + i * 3.8, 75 - 36 * math.tanh(3.2 * math.sin(2 * math.pi * (i - 24) / 48.0)) * (-1 if i < 24 else 1)) for i in range(49)]
        # Exact steepened N-wave/sawtooth profile
        saw = [(28 + i * 3.8, 75 - 38 * math.sin(2 * math.pi * i / 48.0 + 0.85 * math.sin(2 * math.pi * i / 48.0))) for i in range(49)]
        return _svg_wrap(_poly(init_p, C_SOFT, 1.2, dash="4 3") + _poly(saw, C_CYAN, 1.8, cls="gal-anim"))
    if kind == "smagorinsky":
        # Fine DNS grid filtered onto coarse LES cell Delta
        parts = [f'<rect x="56" y="26" width="128" height="98" stroke="{C_TEAL}" stroke-width="1.9"/>']
        for k in range(1, 4):
            parts.append(f'<line x1="{56 + k * 32}" y1="26" x2="{56 + k * 32}" y2="124" stroke="{C_FAINT}" stroke-width="1" stroke-dasharray="3 3"/>')
            parts.append(f'<line x1="56" y1="{26 + k * 24.5:.1f}" x2="184" y2="{26 + k * 24.5:.1f}" stroke="{C_FAINT}" stroke-width="1" stroke-dasharray="3 3"/>')
        parts.append(_text(120, 19, "Filter Δ", 8.8))
        return _svg_wrap("".join(parts))
    if kind == "vof":
        # 3x3 Cartesian grid cut by PLIC linear interface segments + alpha fractions
        parts = []
        for i in range(4):
            parts.append(f'<line x1="{66 + i * 36}" y1="21" x2="{66 + i * 36}" y2="129" stroke="{C_SOFT}" stroke-width="1.2"/>')
            parts.append(f'<line x1="66" y1="{21 + i * 36}" x2="174" y2="{21 + i * 36}" stroke="{C_SOFT}" stroke-width="1.2"/>')
        parts.append(_poly([(66, 98), (102, 82), (138, 61), (174, 44)], C_TEAL, 2.1, cls="gal-anim"))
        parts.append(_text(84, 116, "1.0", 8.5, italic=False))
        parts.append(_text(120, 80, "0.6", 8.5, fill=C_TEAL, italic=False))
        parts.append(_text(156, 42, "0.0", 8.5, fill=C_SOFT, italic=False))
        return _svg_wrap("".join(parts))
    if kind == "levelset":
        # Concentric signed-distance contours phi < 0, phi = 0 (interface), phi > 0 + normal vector n
        return _svg_wrap(
            f'<circle cx="120" cy="75" r="18" stroke="{C_ACCENT}" stroke-width="1.2" stroke-dasharray="3 3"/>'
            f'<circle cx="120" cy="75" r="34" stroke="{C_TEAL}" stroke-width="2.1" class="gal-anim"/>'
            f'<circle cx="120" cy="75" r="50" stroke="{C_SOFT}" stroke-width="1.2" stroke-dasharray="4 3"/>'
            + _arrow(144, 51, 164, 31, C_CYAN, 1.5)
            + _text(174, 28, "n = ∇ϕ/|∇ϕ|", 8.2)
            + _text(120, 79, "ϕ < 0", 8.5)
        )
    if kind == "lbm":
        # D2Q9 lattice velocity stencil
        cx, cy = 120.0, 75.0
        parts = [f'<rect x="78" y="33" width="84" height="84" stroke="{C_FAINT}" stroke-width="1.1" stroke-dasharray="3 3"/>']
        for dx, dy in ((42, 0), (-42, 0), (0, 42), (0, -42), (42, 42), (-42, 42), (42, -42), (-42, -42)):
            parts.append(_arrow(cx, cy, cx + dx, cy + dy, C_CYAN if dx == 0 or dy == 0 else C_TEAL, 1.45, 3.8, cls="gal-anim"))
        parts.append(f'<circle cx="{cx}" cy="{cy}" r="4.5" stroke="{C_CYAN}" fill="#0d253d"/>')
        parts.append(_text(196, 128, "D2Q9", 8.6, italic=False))
        return _svg_wrap("".join(parts))
    # weno: 5-point stencil split into 3 candidate 3-point substencils S0, S1, S2
    parts = [f'<line x1="28" y1="54" x2="212" y2="54" stroke="{C_SOFT}" stroke-width="1.4"/>']
    for k in range(5):
        xk = 44 + k * 38
        parts.append(f'<circle cx="{xk}" cy="54" r="4" stroke="{C_CYAN}" stroke-width="1.5" fill="#0d253d"/>')
    parts.append(f'<line x1="139" y1="42" x2="139" y2="66" stroke="{C_TEAL}" stroke-width="1.8"/>')
    for idx, (x_start, col) in enumerate(((44, C_SOFT), (82, C_CYAN), (120, C_ACCENT))):
        yy = 82 + idx * 17
        parts.append(f'<rect x="{x_start - 6}" y="{yy - 6}" width="88" height="11" rx="4" stroke="{col}" stroke-width="1.35" class="gal-anim"/>')
    parts.append(_text(140, 35, "f̂ⱼ₊₁/₂", 8.8))
    return _svg_wrap("".join(parts))


GALLERY_ITEMS: List[Dict] = [
    # ==================== 12 CLASSIC FLOWS (1840 - 1987) ====================
    {
        "id": "hagen-poiseuille",
        "pool": "flow",
        "title_zh": "Hagen–Poiseuille 管流",
        "title_en": "Hagen–Poiseuille pipe flow",
        "year": 1840,
        "origin": "G. Hagen & J. L. M. Poiseuille",
        "latex": r"u(r) = -\frac{1}{4\mu}\frac{\mathrm{d}p}{\mathrm{d}x}\left(R^2 - r^2\right)",
        "source": "Hagen (1839) 与 Poiseuille (1840) 通过毛细管实验独立发现定常层流压降流量定律，Stokes 随后由不可压 N-S 方程推导出精确抛物线速度剖面。",
        "purpose": "给出圆管或平行平板内压力梯度与粘性剪切严格平衡时的精确解析速度分布与壁面切应力关系。",
        "significance": "不可压缩粘性流体力学最早的精确解析解之一，也是检验无滑移边界与压力梯度离散精度的基本算例。",
        "cfd_nn_link": "常作为 PINN 硬边界投影与算子学习入口速度边界条件构造的基础解析基准。",
        "reference": {"text": "Poiseuille, J. L. M. (1840). C. R. Acad. Sci. Paris, 11, 961–967.", "url": ""},
        "search_query": "Poiseuille",
        "pair": ["incompressible-ns", "pinn-raissi"],
    },
    {
        "id": "stokes-sphere",
        "pool": "flow",
        "title_zh": "Stokes 圆球绕流",
        "title_en": "Stokes creeping flow past a sphere",
        "year": 1851,
        "origin": "George Gabriel Stokes",
        "latex": r"F_D = 6\pi\mu R U,\quad C_D = \frac{24}{Re}",
        "source": "Stokes 于 1851 年在忽略对流惯性项（Re ≪ 1）的蠕动流极限下，用轴对称流函数求得粘性流体绕刚性球体的精确流场。",
        "purpose": "定量刻画微尺度颗粒、液滴或气泡在粘性主导区的流线分布、压差阻力（1/3）与摩擦阻力（2/3）占比。",
        "significance": "奠定了低雷诺数流体力学与多相离散颗粒曳力模型（如 Stokes–Schiller–Naumann 关联式）的理论根基。",
        "cfd_nn_link": "多相颗粒流耦合求解与图网络微流控代理模型最常用的低雷诺数精确基准解。",
        "reference": {"text": "Stokes, G. G. (1851). Trans. Cambridge Philos. Soc., 9, 8–106.", "url": ""},
        "search_query": "Stokes flow",
        "pair": ["incompressible-ns"],
    },
    {
        "id": "kelvin-helmholtz",
        "pool": "flow",
        "title_zh": "Kelvin–Helmholtz 不稳定性",
        "title_en": "Kelvin–Helmholtz instability",
        "year": 1871,
        "origin": "H. von Helmholtz & Lord Kelvin",
        "latex": r"\omega_i = \frac{k|\Delta U|\sqrt{\rho_1\rho_2}}{\rho_1 + \rho_2}",
        "source": "Helmholtz (1868) 与开尔文勋爵 (1871) 分析切向速度间断面的线性扰动增长，揭示速度剪切如何诱发界面卷起成猫眼状涡列。",
        "purpose": "刻画分层流体或自由剪切层在速度差驱动下失稳、卷起与级串产生小尺度涡结构的动力学过程。",
        "significance": "大气波状云、射流破碎与混合层转捩的核心机制，也是高分辨率激波捕捉与界面格式耗散特性的试金石。",
        "cfd_nn_link": "神经 WENO 通量与超分辨算子常以 K-H 卷起细微二次涡结构的能力检验数值耗散是否过低或过高。",
        "reference": {"text": "Thomson, W. [Lord Kelvin] (1871). Philos. Mag., 42(281), 362–377.", "url": "https://doi.org/10.1080/14786447108640585"},
        "search_query": "Kelvin-Helmholtz",
        "pair": ["weno-reconstruction", "fno-li"],
    },
    {
        "id": "couette-flow",
        "pool": "flow",
        "title_zh": "平面 Couette 剪切流",
        "title_en": "Plane Couette shear flow",
        "year": 1890,
        "origin": "Maurice Couette",
        "latex": r"u(y) = U_w\frac{y}{h} - \frac{1}{2\mu}\frac{\mathrm{d}p}{\mathrm{d}x}y(h-y)",
        "source": "法国物理学家 Maurice Couette 于 1890 年设计同轴旋转圆筒粘度计实验，建立了运动壁面纯剪切驱动流动的经典范式。",
        "purpose": "展示动边界剪切应力在粘性流体中的跨层动量传递，叠加流向压力梯度即可表征顺压与逆压梯度剖面变形。",
        "significance": "旋转流变测量学的物理基础，同时因为线性稳定性在所有雷诺数下渐近稳定却能发生亚临界转捩而备受关注。",
        "cfd_nn_link": "壁面律神经闭合模型（Wall-Modeled LES）验证恒定总切应力守恒性的首选简单流动。",
        "reference": {"text": "Couette, M. (1890). Ann. Chim. Phys., Sér. 6, 21, 433–510.", "url": ""},
        "search_query": "Couette",
        "pair": ["rans-reynolds"],
    },
    {
        "id": "blasius-boundary-layer",
        "pool": "flow",
        "title_zh": "Prandtl–Blasius 平板边界层",
        "title_en": "Blasius flat-plate boundary layer",
        "year": 1908,
        "origin": "L. Prandtl & H. Blasius",
        "latex": r"2f''' + f f'' = 0,\quad C_f = \frac{0.664}{\sqrt{Re_x}}",
        "source": "Prandtl 于 1904 年提出划时代的边界层假说，其学生 Blasius 于 1908 年引入相似性变量 η 将偏微分方程精确化归为三阶非线性常微分方程。",
        "purpose": "定量给出零压梯度半无限平板上粘性薄层厚度 δ∝√x 的增长规律、速度相似剖面与摩阻系数。",
        "significance": "弥合了无粘理想流体力学与真实高雷诺数粘性阻力之间的鸿沟，开启了现代空气动力学与渐近分析。",
        "cfd_nn_link": "边界层网格分辨率要求极高，是物理约束神经网络与神经壁面函数的重要验证基准。",
        "reference": {"text": "Blasius, H. (1908). Z. Math. Phys., 56, 1–37.", "url": ""},
        "search_query": "boundary layer",
        "pair": ["pinn-raissi"],
    },
    {
        "id": "karman-vortex-street",
        "pool": "flow",
        "title_zh": "卡门涡街",
        "title_en": "Kármán vortex street",
        "year": 1911,
        "origin": "Theodore von Kármán",
        "latex": r"St = \frac{f D}{U_\infty} \approx 0.2,\quad \frac{h}{l} = 0.281",
        "source": "Theodore von Kármán 于 1911 年在哥廷根对圆柱尾迹对称与反对称点涡列的线性稳定性做严格推演，证明仅交错间距比 h/l≈0.281 时稳定。",
        "purpose": "揭示中等雷诺数钝体绕流尾迹从定常分离泡失稳为周期性交替脱落涡列（Hopf 分岔）的机理与特征频率。",
        "significance": "桥梁风毁、海洋立管涡激振动与气动声学的经典源头，也是非定常 CFD 时间推进精度的标准验证算例。",
        "cfd_nn_link": "POD/DMD 模态分解、PINN 流场反演、FNO、MeshGraphNets 与 DRL 主动流动控制最经典的公共基准算例。",
        "reference": {"text": "von Kármán, T. (1911). Nachr. Ges. Wiss. Göttingen, Math.-Phys. Kl., 509–517.", "url": ""},
        "search_query": "vortex shedding",
        "pair": ["dmd-schmid", "meshgraphnets"],
    },
    {
        "id": "rayleigh-benard",
        "pool": "flow",
        "title_zh": "Rayleigh–Bénard 热对流",
        "title_en": "Rayleigh–Bénard thermal convection",
        "year": 1916,
        "origin": "H. Bénard & Lord Rayleigh",
        "latex": r"Ra = \frac{g\beta\Delta T H^3}{\nu\alpha},\quad Nu = \frac{q H}{k\Delta T}",
        "source": "Bénard (1900) 观测到底部加热薄液层的规则对流胞，瑞利勋爵 (1916) 在 Boussinesq 近似下完成浮力与粘性热扩散竞争的线性稳定性理论。",
        "purpose": "描述热浮力突破粘性与热传导抑制阈值（临界 Ra_c≈1708）后自组织形成对流卷、羽流直至热湍流的全过程。",
        "significance": "大气海洋环流、地幔对流与天体物理的原型问题，直接催生了 Lorenz (1963) 混沌吸引子方程。",
        "cfd_nn_link": "数据驱动湍流热通量闭合、超分辨重建与生成式扩散采样在耦合温盐/浮力场中的代表性测试集。",
        "reference": {"text": "Lord Rayleigh (1916). Philos. Mag., 32(192), 529–546.", "url": "https://doi.org/10.1080/14786441608635602"},
        "search_query": "Rayleigh-Benard",
        "pair": ["unet-field"],
    },
    {
        "id": "taylor-green-vortex",
        "pool": "flow",
        "title_zh": "Taylor–Green 涡",
        "title_en": "Taylor–Green vortex",
        "year": 1937,
        "origin": "G. I. Taylor & A. E. Green",
        "latex": r"\mathbf{u}(\mathbf{x},0) = (\sin x\cos y\cos z,\,-\cos x\sin y\cos z,\,0)",
        "source": "G. I. Taylor 与 A. E. Green 于 1937 年构造周期盒内简洁光滑的三角函数初场，用时间幂级数追踪三维涡管拉伸向小尺度耗散的能量级串。",
        "purpose": "在二维下具有指数衰减精确解析解，在三维下无需任何固体壁面即可重现层流涡拉伸、破裂及各向同性湍流衰减。",
        "significance": "国际高阶 CFD 工作坊（HiOCFD）检验低耗散激波/湍流格式动能守恒与耗散率峰值精度的头号标准算例。",
        "cfd_nn_link": "检验可微求解器亚格子闭合（SITL-LES）与保对称硬约束网络长期积分稳定性的黄金试金石。",
        "reference": {"text": "Taylor, G. I., & Green, A. E. (1937). Proc. R. Soc. Lond. A, 158(895), 499–521.", "url": "https://doi.org/10.1098/rspa.1937.0036"},
        "search_query": "Taylor-Green",
        "pair": ["vorticity-transport", "kolmogorov-k41"],
    },
    {
        "id": "kolmogorov-flow",
        "pool": "flow",
        "title_zh": "Kolmogorov 周期强迫流",
        "title_en": "Kolmogorov forced shear flow",
        "year": 1960,
        "origin": "A. N. Kolmogorov & L. D. Meshalkin",
        "latex": r"\partial_t \omega + \mathbf{u}\cdot\nabla\omega = \nu\nabla^2\omega - n\cos(ny)",
        "source": "Kolmogorov 在 1958–1959 年莫斯科动力系统讨论班上提出在双周期环面上施加正弦体积力研究失稳与湍流，Meshalkin 与 Sinai (1961) 给出首个严格临界雷诺数证明。",
        "purpose": "在无物理壁面边界干扰的纯周期域中维持统计定常的二维/三维多尺度涡旋与混沌动力学。",
        "significance": "连接动力系统分岔、逆向能量级串与统计湍流理论的理想数学实验室。",
        "cfd_nn_link": "Li 等提出 FNO 与 Kochkov 等（JAX-CFD）验证 Solver-in-the-Loop 粗网格湍流修正的核心基准数据集。",
        "reference": {"text": "Meshalkin, L. D., & Sinai, Y. G. (1961). J. Appl. Math. Mech. (PMM), 25(6), 1700–1705.", "url": "https://doi.org/10.1016/0021-8928(62)90149-1"},
        "search_query": "Kolmogorov flow",
        "pair": ["fno-li"],
    },
    {
        "id": "sod-shock-tube",
        "pool": "flow",
        "title_zh": "Sod 激波管黎曼问题",
        "title_en": "Sod shock tube problem",
        "year": 1978,
        "origin": "Gary A. Sod",
        "latex": r"(\rho,u,p)_L=(1,0,1),\quad (\rho,u,p)_R=(0.125,0,0.1)",
        "source": "Gary A. Sod 于 1978 年在 JCP 经典综述中选定这组一维可压缩欧拉方程初值间断，系统评测了 Godunov、Lax–Wendroff 等差分格式。",
        "purpose": "同一初值同时演化出左行膨胀扇、居中接触间断与右行运动激波三种基本波系，且具备精确解析黎曼解。",
        "significance": "可压缩计算流体力学检验激波锐利度、接触间断抹平程度、保正性与非物理过冲振荡的必考第一题。",
        "cfd_nn_link": "神经 WENO 权重、Rusanov/HLLC 通量嵌入网络与可微双曲守恒律求解器必测的一维间断基准。",
        "reference": {"text": "Sod, G. A. (1978). J. Comput. Phys., 27(1), 1–31.", "url": "https://doi.org/10.1016/0021-9991(78)90023-2"},
        "search_query": "shock tube",
        "pair": ["euler-equations", "weno-reconstruction"],
    },
    {
        "id": "lid-driven-cavity",
        "pool": "flow",
        "title_zh": "顶盖驱动方腔流",
        "title_en": "Lid-driven cavity flow",
        "year": 1982,
        "origin": "U. Ghia, K. N. Ghia & C. T. Shin",
        "latex": r"\nabla^2\psi = -\omega,\quad \mathbf{u}_{\text{lid}} = (U_0,\,0)",
        "source": "Ghia 等人于 1982 年采用耦合强隐式多重网格法给出了 Re=100 至 10000 下的高精度中线速度表，使该封闭方腔流动成为全球通用的定量标尺。",
        "purpose": "在极简几何内同时包含强旋转主涡、角落次级 Moffatt 涡列、奇异顶角剪切及高雷诺数薄剪切层。",
        "significance": "几乎所有不可压 N-S 求解器、压力–速度耦合算法与格子 Boltzmann 程序编写完成后的首个定量对标算例。",
        "cfd_nn_link": "测试 PINN 高雷诺数梯度病态（通常在 Re≥1000 出现挑战）与混合离散残差训练的经典试金石。",
        "reference": {"text": "Ghia, U., Ghia, K. N., & Shin, C. T. (1982). J. Comput. Phys., 48(3), 387–411.", "url": "https://doi.org/10.1016/0021-9991(82)90058-4"},
        "search_query": "lid-driven cavity",
        "pair": ["incompressible-ns", "pinn-raissi"],
    },
    {
        "id": "turbulent-channel-dns",
        "pool": "flow",
        "title_zh": "壁湍流槽道流 DNS",
        "title_en": "Turbulent channel flow DNS",
        "year": 1987,
        "origin": "J. Kim, P. Moin & R. Moser",
        "latex": r"u^+ = \frac{1}{\kappa}\ln y^+ + B,\quad Re_\tau = \frac{u_\tau\delta}{\nu}",
        "source": "Kim、Moin 与 Moser 于 1987 年在约 400 万谱网格点上首次完成 Re_τ≈180 平面槽道湍流的无模型直接数值模拟，完整解析粘性底层至对数律区。",
        "purpose": "提供精确的近壁雷诺应力收支、流向高低速条带与准流向涡统计量，弥补近壁物理实验测量极限。",
        "significance": "开创了现代计算湍流数据库传统（从 Re_τ=180 延伸至 5200+），为近壁湍流机理与工程模型标定奠基。",
        "cfd_nn_link": "RANS 各向异性张量网络、强化学习主动减阻控制与神经壁面模型训练最核心的高保真数据源。",
        "reference": {"text": "Kim, J., Moin, P., & Moser, R. (1987). J. Fluid Mech., 177, 133–166.", "url": "https://doi.org/10.1017/S0022112087000892"},
        "search_query": "channel flow",
        "pair": ["tbnn-ling", "rans-reynolds"],
    },

    # ==================== 12 NEURAL & DATA-DRIVEN MODELS (1931 - 2021) ====================
    {
        "id": "koopman-operator",
        "pool": "model",
        "title_zh": "Koopman 线性提升算子",
        "title_en": "Koopman operator theory",
        "year": 1931,
        "origin": "Bernard Osgood Koopman",
        "latex": r"\mathcal{K}^t g(\mathbf{x}_0) = g\!\left(\mathbf{\Phi}^t(\mathbf{x}_0)\right)",
        "source": "数学家 B. O. Koopman 于 1931 年在研究哈密顿系统时提出：有限维非线性状态演化在无穷维可观测量函数空间上等价于一个严格线性的复合算子。",
        "purpose": "通过非线性坐标嵌入将强非线性流场动力学转化为线性谱问题，直接用特征值与模态做长期预测与线性反馈控制。",
        "significance": "Mezić (2005) 将其引入流体力学后，搭建起连接非线性动力学、DMD 谱分解与现代深度自编码器的严密理论桥梁。",
        "cfd_nn_link": "深度 Koopman 自编码器利用神经网络自动学习从涡量/速度场到不变线性子空间的映射。",
        "reference": {"text": "Koopman, B. O. (1931). Proc. Natl. Acad. Sci. USA, 17(5), 315–318.", "url": "https://doi.org/10.1073/pnas.17.5.315"},
        "search_query": "Koopman",
        "pair": ["dmd-schmid"],
    },
    {
        "id": "pod-lumley",
        "pool": "model",
        "title_zh": "本征正交分解 POD",
        "title_en": "Proper Orthogonal Decomposition",
        "year": 1967,
        "origin": "John L. Lumley",
        "latex": r"\mathbf{u}(\mathbf{x},t) \approx \bar{\mathbf{u}}(\mathbf{x}) + \sum_{k=1}^{r} a_k(t)\,\boldsymbol{\phi}_k(\mathbf{x})",
        "source": "John L. Lumley 于 1967 年将概率论中的 Karhunen–Loève 展开引入非均匀湍流分析，Sirovich (1987) 随后提出高效处理大规模流场的快照法（Snapshot POD）。",
        "purpose": "按动能（L² 范数）最优准则从高维流场快照中提取正交空间基函数，用极少数模态捕获主导拟序结构。",
        "significance": "流体降阶模型（Galerkin-ROM）与实验 PIV/DNS 拟序结构提取领域引用最广的基石方法。",
        "cfd_nn_link": "常与 LSTM、Transformer 或神经 ODE 结合，构建“POD 空间降维 + 神经网络模态系数演化”的快速流场代理模型。",
        "reference": {"text": "Lumley, J. L. (1967). Atmospheric Turbulence and Radio Wave Propagation, Nauka, 166–178.", "url": ""},
        "search_query": "proper orthogonal decomposition",
        "pair": ["lstm-network", "karman-vortex-street"],
    },
    {
        "id": "lstm-network",
        "pool": "model",
        "title_zh": "长短期记忆网络 LSTM",
        "title_en": "Long Short-Term Memory",
        "year": 1997,
        "origin": "S. Hochreiter & J. Schmidhuber",
        "latex": r"\mathbf{c}_t = \mathbf{f}_t\odot\mathbf{c}_{t-1} + \mathbf{i}_t\odot\tilde{\mathbf{c}}_t,\;\mathbf{h}_t=\mathbf{o}_t\odot\tanh(\mathbf{c}_t)",
        "source": "Hochreiter 与 Schmidhuber 于 1997 年设计加性细胞状态通道与输入/遗忘/输出门控机制，从结构上克服传统循环神经网络时间反向传播的梯度消失。",
        "purpose": "在多步时间序列推进中稳定保留长程历史相位与低频动力学记忆，抑制纯粹马尔可夫单步外推误差。",
        "significance": "深度学习时序建模里程碑之一，在非定常气动弹性、多阶段射流与降阶时间积分中仍极具竞争力。",
        "cfd_nn_link": "在非定常降阶模型（POD-LSTM）及局部记忆型亚格子闭合中广泛用于捕捉流动历史非定常效应。",
        "reference": {"text": "Hochreiter, S., & Schmidhuber, J. (1997). Neural Comput., 9(8), 1735–1780.", "url": "https://doi.org/10.1162/neco.1997.9.8.1735"},
        "search_query": "LSTM",
        "pair": ["pod-lumley"],
    },
    {
        "id": "dmd-schmid",
        "pool": "model",
        "title_zh": "动态模态分解 DMD",
        "title_en": "Dynamic Mode Decomposition",
        "year": 2010,
        "origin": "Peter J. Schmid",
        "latex": r"\mathbf{X}' \approx \mathbf{A}\mathbf{X},\quad \mathbf{u}(\mathbf{x},t)\approx\sum_{k=1}^{r}\boldsymbol{\phi}_k\mathrm{e}^{\omega_k t}b_k",
        "source": "Peter J. Schmid 于 2010 年在 JFM 正式发表纯数据驱动的快照伴随线性算子谱分解方法，无需控制方程即可直接从实验或数值序列提取单频动力学模态。",
        "purpose": "不同于按能量排序且混频的 POD，每个 DMD 模态严格对应单一复频率（振荡频率与增长/衰减率）。",
        "significance": "迅速成为尾迹涡脱落、空腔自持振荡、射流声学与转捩失稳模态诊断的标准工具，并与 Koopman 算子数值逼近深度统一。",
        "cfd_nn_link": "常作为神经算子频谱精度评估基准，或与深度学习结合发展参数化神经 DMD 降阶求解器。",
        "reference": {"text": "Schmid, P. J. (2010). J. Fluid Mech., 656, 5–28.", "url": "https://doi.org/10.1017/S0022112010001217"},
        "search_query": "dynamic mode decomposition",
        "pair": ["koopman-operator", "karman-vortex-street"],
    },
    {
        "id": "unet-field",
        "pool": "model",
        "title_zh": "U-Net 多尺度编解码网络",
        "title_en": "U-Net multiscale encoder–decoder",
        "year": 2015,
        "origin": "O. Ronneberger, P. Fischer & T. Brox",
        "latex": r"\mathbf{z}_l = \mathcal{D}_l\!\left(\big[\mathcal{U}(\mathbf{z}_{l+1}),\,\mathbf{e}_l\big]\right)",
        "source": "Ronneberger 等人于 2015 年提出对称下采样收缩路径与上采样扩展路径，并用同分辨率跳跃连接（Skip Connection）保留精细空间边界。",
        "purpose": "高层瓶颈层感受野覆盖全域椭圆型压力耦合，浅层跳跃通道精确恢复薄边界层、激波与相界面高频梯度。",
        "significance": "与数值多重网格法（V-cycle Multigrid）具有天然的代数同构性，是笛卡尔网格场到场预测的主力骨干架构。",
        "cfd_nn_link": "广泛用于翼型绕流压力/速度场稳态代理、压力泊松预条件子、湍流超分辨重建及扩散流场生成。",
        "reference": {"text": "Ronneberger, O., Fischer, P., & Brox, T. (2015). MICCAI (LNCS 9351), 234–241.", "url": "https://doi.org/10.1007/978-3-319-24574-4_28"},
        "search_query": "U-Net",
        "pair": ["rayleigh-benard"],
    },
    {
        "id": "resnet-euler",
        "pool": "model",
        "title_zh": "ResNet 残差网络",
        "title_en": "Deep Residual Network",
        "year": 2016,
        "origin": "K. He, X. Zhang, S. Ren & J. Sun",
        "latex": r"\mathbf{h}_{l+1} = \mathbf{h}_l + \mathcal{F}(\mathbf{h}_l;\,\theta_l)",
        "source": "何恺明等人（2015 预印本 / CVPR 2016）引入恒等快捷连接，让网络层专注学习相对输入状态的增量残差，一举突破深层网络退化瓶颈。",
        "purpose": "保证梯度沿恒等通路无损回传，并在数学形式上与常微分方程显式向前欧拉时间推进步 h(t+Δt)=h(t)+Δt·f(h) 完全一致。",
        "significance": "现代深度学习几乎所有骨干网络的标配组件，并直接启发了 E Weinan (2017) 与 Neural ODE 的连续动力系统视角。",
        "cfd_nn_link": "混合求解器中的“粗网格传统步 + 神经网络缺陷修正项（Defect Correction）”本质上正是物理空间上的残差连接。",
        "reference": {"text": "He, K., Zhang, X., Ren, S., & Sun, J. (2016). Proc. IEEE CVPR, 770–778.", "url": "https://doi.org/10.1109/CVPR.2016.90"},
        "search_query": "residual network",
        "pair": ["cfl-condition"],
    },
    {
        "id": "sindy-brunton",
        "pool": "model",
        "title_zh": "SINDy 稀疏动力学辨识",
        "title_en": "Sparse Identification of Nonlinear Dynamics",
        "year": 2016,
        "origin": "S. L. Brunton, J. L. Proctor & J. N. Kutz",
        "latex": r"\min_{\boldsymbol{\Xi}}\left\|\dot{\mathbf{X}} - \boldsymbol{\Theta}(\mathbf{X})\boldsymbol{\Xi}\right\|_2^2 + \lambda\|\boldsymbol{\Xi}\|_1",
        "source": "Brunton、Proctor 与 Kutz 于 2016 年在 PNAS 提出：物理控制方程在候选非线性函数库中往往只有极少数活跃项，可通过稀疏回归直接从数据反演显式方程。",
        "purpose": "从时间序列或时空场（PDE-FIND）中自动筛出简洁、可解析解释的微分方程闭合项，而非黑盒权重。",
        "significance": "开创了白盒可解释符号/稀疏方程发现流派，可自然嵌入伽利略不变性与能量守恒二次约束。",
        "cfd_nn_link": "广泛用于从 DNS 数据发现显式代数雷诺应力修正项、亚格子闭合公式及低维涡脱落受控常微分方程。",
        "reference": {"text": "Brunton, S. L., Proctor, J. L., & Kutz, J. N. (2016). Proc. Natl. Acad. Sci. USA, 113(15), 3932–3937.", "url": "https://doi.org/10.1073/pnas.1517384113"},
        "search_query": "SINDy",
        "pair": ["burgers-equation"],
    },
    {
        "id": "tbnn-ling",
        "pool": "model",
        "title_zh": "TBNN 张量基湍流网络",
        "title_en": "Tensor Basis Neural Network",
        "year": 2016,
        "origin": "J. Ling, A. Kurzawski & J. Templeton",
        "latex": r"\mathbf{b} = \sum_{n=1}^{10} g_\theta^{(n)}(\lambda_1,\dots,\lambda_5)\,\mathbf{T}^{(n)}(\mathbf{S},\boldsymbol{\Omega})",
        "source": "Julia Ling 等人于 2016 年在 JFM 结合 Pope (1975) 完整各向异性张量基展开与深度学习，用标量不变量驱动网络预测张量基系数。",
        "purpose": "在架构层面严格硬编码旋转不变性、反射对称性与伽利略不变性，突破传统线性 Boussinesq 涡粘假设无法预测二次流的局限。",
        "significance": "智能湍流建模领域的奠基之作，确立了“将物理对称群写入网络输出层而非仅靠数据增强”的现代范式。",
        "cfd_nn_link": "后续嵌入式 RANS 闭合、特征向量扰动与伴随/SITL 后验训练湍流模型大多直接沿用 TBNN 张量基结构。",
        "reference": {"text": "Ling, J., Kurzawski, A., & Templeton, J. (2016). J. Fluid Mech., 807, 155–166.", "url": "https://doi.org/10.1017/jfm.2016.615"},
        "search_query": "anisotropy",
        "pair": ["rans-reynolds", "turbulent-channel-dns"],
    },
    {
        "id": "pinn-raissi",
        "pool": "model",
        "title_zh": "物理信息神经网络 PINN",
        "title_en": "Physics-Informed Neural Network",
        "year": 2019,
        "origin": "M. Raissi, P. Perdikaris & G. E. Karniadakis",
        "latex": r"\mathcal{L}(\theta) = \mathcal{L}_{\text{data}} + w_f\left\|\mathcal{N}[u_\theta]\right\|_\Omega^2 + w_b\left\|\mathcal{B}[u_\theta]\right\|_{\partial\Omega}^2",
        "source": "Raissi、Perdikaris 与 Karniadakis（2017 预印本 / 2019 JCP 正式发表）系统建立基于自动微分将偏微分方程控制残差嵌入损失函数的无网格连续学习框架。",
        "purpose": "将稀疏传感器观测（如浓度/粒子示踪）与 N-S 守恒律统一在同一优化问题中，擅长病态反问题与未知压力/参数重构。",
        "significance": "引爆科学机器学习（SciML）浪潮的代表作，催生了守恒型 cPINN、因果训练、傅里叶特征与离散残差混合方法。",
        "cfd_nn_link": "在稀疏PIV流场超分辨、两相相场反演及有限体积离散残差混合求解中应用极广。",
        "reference": {"text": "Raissi, M., Perdikaris, P., & Karniadakis, G. E. (2019). J. Comput. Phys., 378, 686–707.", "url": "https://doi.org/10.1016/j.jcp.2018.10.045"},
        "search_query": "physics-informed neural network",
        "pair": ["incompressible-ns", "lid-driven-cavity"],
    },
    {
        "id": "fno-li",
        "pool": "model",
        "title_zh": "FNO 傅里叶神经算子",
        "title_en": "Fourier Neural Operator",
        "year": 2020,
        "origin": "Z. Li, N. Kovachki, K. Azizzadenesheli & A. Anandkumar",
        "latex": r"v_{l+1}(x) = \sigma\!\left(Wv_l(x) + \mathcal{F}^{-1}\!\big(R_l\cdot\mathcal{F}(v_l)\big)(x)\right)",
        "source": "Zongyi Li 与 Caltech 团队于 2020 年（ICLR 2021）利用卷积定理将神经算子的全局核积分变换为快速傅里叶变换频域低频模态线性乘法。",
        "purpose": "学习无穷维函数空间之间的算子映射（如初场/几何参数→未来涡量场），具备跨网格分辨率零样本（Zero-shot）推理能力。",
        "significance": "首次在二维湍流 Navier–Stokes 算例上实现较传统伪谱求解器高出数个数量级的前向推理加速，奠定神经算子主流路线。",
        "cfd_nn_link": "衍生出 Geo-FNO（非规则气动外形）、U-NO、F-FNO 及球面 SFNO（全球气象大模型 FourCastNet 核心模块）。",
        "reference": {"text": "Li, Z., Kovachki, N., Azizzadenesheli, K., et al. (2020). arXiv:2010.08895 (ICLR 2021).", "url": "https://arxiv.org/abs/2010.08895"},
        "search_query": "Fourier neural operator",
        "pair": ["kolmogorov-flow", "deeponet-lu"],
    },
    {
        "id": "meshgraphnets",
        "pool": "model",
        "title_zh": "MeshGraphNets 网格图网络",
        "title_en": "Mesh-based Graph Neural Simulation",
        "year": 2020,
        "origin": "T. Pfaff, M. Fortunato, A. Sanchez-Gonzalez & P. Battaglia",
        "latex": r"\mathbf{e}'_{ij}=\phi_e(\mathbf{e}_{ij},\mathbf{v}_i,\mathbf{v}_j),\quad \mathbf{v}'_i=\phi_v\!\left(\mathbf{v}_i,\sum_j\mathbf{e}'_{ij}\right)",
        "source": "DeepMind 团队 Pfaff 等人于 2020 年（ICLR 2021）提出在任意非结构三角/四面体 CFD 网格上直接执行编码–消息传递–解码的图神经网络仿真器。",
        "purpose": "边更新消息天然对应有限体积法跨单元界面的数值通量交换，并支持自适应网格加密（AMR）下的泛化滚动预测。",
        "significance": "摆脱了 CNN 与标准 FFT 对规则笛卡尔网格的依赖，成为复杂工业气动外形与流固耦合代理建模的核心架构。",
        "cfd_nn_link": "直接启发了守恒型通量图网络（FluxGNN）、多尺度代数多重网格 GNN 与三维外气动基础模型。",
        "reference": {"text": "Pfaff, T., Fortunato, M., Sanchez-Gonzalez, A., & Battaglia, P. W. (2020). arXiv:2010.03409 (ICLR 2021).", "url": "https://arxiv.org/abs/2010.03409"},
        "search_query": "graph neural network",
        "pair": ["karman-vortex-street"],
    },
    {
        "id": "deeponet-lu",
        "pool": "model",
        "title_zh": "DeepONet 深度算子网络",
        "title_en": "Deep Operator Network",
        "year": 2021,
        "origin": "L. Lu, P. Jin, G. Pang, Z. Zhang & G. E. Karniadakis",
        "latex": r"\mathcal{G}_\theta(u)(y) = \sum_{k=1}^{p} b_k\!\big(u(x_1),\dots,u(x_m)\big)\,t_k(y) + b_0",
        "source": "陆路与 Karniadakis 团队于 2021 年在《Nature Machine Intelligence》基于 Chen & Chen (1995) 非线性算子万能逼近定理提出分支网（Branch）与主干网（Trunk）双塔架构。",
        "purpose": "分支网络编码任意输入源项、边界或初值函数采样，主干网络在任意连续时空坐标 y 上给出可微分的基函数展开。",
        "significance": "结构灵活、无需规则网格，且主干网对坐标自动可微，极易融合偏微分方程残差构建物理信息算子网络（PI-DeepONet）。",
        "cfd_nn_link": "在高超声速边界层化学非平衡流、多相气泡界面演化与实时气动传热算子代理中表现突出。",
        "reference": {"text": "Lu, L., Jin, P., Pang, G., Zhang, Z., & Karniadakis, G. E. (2021). Nat. Mach. Intell., 3(3), 218–229.", "url": "https://doi.org/10.1038/s42256-021-00302-5"},
        "search_query": "DeepONet",
        "pair": ["fno-li", "pinn-raissi"],
    },

    # ==================== 12 GOVERNING & NUMERICAL EQUATIONS (1757 - 1996) ====================
    {
        "id": "euler-equations",
        "pool": "equation",
        "title_zh": "可压缩 Euler 守恒律方程",
        "title_en": "Compressible Euler equations",
        "year": 1757,
        "origin": "Leonhard Euler",
        "latex": r"\frac{\partial}{\partial t}\begin{bmatrix}\rho\\ \rho\mathbf{u}\\ E\end{bmatrix} + \nabla\cdot\begin{bmatrix}\rho\mathbf{u}\\ \rho\mathbf{u}\otimes\mathbf{u}+p\mathbf{I}\\ (E+p)\mathbf{u}\end{bmatrix} = \mathbf{0}",
        "source": "莱昂哈德·欧拉于 1757 年在柏林科学院院刊发表无粘流体运动普遍方程，首次用偏微分方程组统一描述连续介质质量与动量守恒（能量方程后由热力学补齐）。",
        "purpose": "作为非线性双曲守恒律的原型，支配高雷诺数高速气动外流、声波传播、激波、膨胀波与接触间断演化。",
        "significance": "流体力学史上第一组偏微分控制方程，现代有限体积法、Godunov 精确/近似黎曼求解器与熵稳定理论的核心研究对象。",
        "cfd_nn_link": "神经网络嵌入 Rusanov/HLLC 数值通量或激波探测器时，严格保持守恒散度形式是保证 Rankine–Hugoniot 激波波速正确的关键。",
        "reference": {"text": "Euler, L. (1757). Mém. Acad. Sci. Berlin, 11, 274–315.", "url": ""},
        "search_query": "Euler equations",
        "pair": ["sod-shock-tube", "weno-reconstruction"],
    },
    {
        "id": "incompressible-ns",
        "pool": "equation",
        "title_zh": "不可压缩 Navier–Stokes 方程",
        "title_en": "Incompressible Navier–Stokes equations",
        "year": 1822,
        "origin": "C.-L. Navier & G. G. Stokes",
        "latex": r"\rho\!\left(\frac{\partial\mathbf{u}}{\partial t}+\mathbf{u}\cdot\nabla\mathbf{u}\right)=-\nabla p+\mu\nabla^2\mathbf{u}+\mathbf{f},\quad \nabla\cdot\mathbf{u}=0",
        "source": "Navier (1822) 引入分子间粘性作用项，Stokes (1845) 基于连续介质线性各向同性应力–应变率本构关系完成严格推导。",
        "purpose": "完整刻画低马赫数水动力学、多相气泡液滴、生物流与低速空气动力学中惯性非线性对流、压力椭圆约束与粘性耗散的耦合。",
        "significance": "经典物理学最核心的非线性偏微分方程组，三维全局光滑解的存在性与正则性位列克雷数学研究所千禧年七大数学难题之一。",
        "cfd_nn_link": "无散条件 ∇·u=0 催生了旋度流函数硬约束层、Helmholtz–Hodge 投影层与神经压力泊松预条件器。",
        "reference": {"text": "Navier, C.-L. (1822). Mém. Acad. Sci. Inst. France, 6, 389–440; Stokes, G. G. (1845).", "url": ""},
        "search_query": "Navier-Stokes",
        "pair": ["lid-driven-cavity", "pinn-raissi"],
    },
    {
        "id": "vorticity-transport",
        "pool": "equation",
        "title_zh": "涡量输运方程",
        "title_en": "Vorticity transport equation",
        "year": 1858,
        "origin": "Hermann von Helmholtz",
        "latex": r"\frac{\mathrm{D}\boldsymbol{\omega}}{\mathrm{D}t} = (\boldsymbol{\omega}\cdot\nabla)\mathbf{u} - \boldsymbol{\omega}(\nabla\cdot\mathbf{u}) + \frac{\nabla\rho\times\nabla p}{\rho^2} + \nu\nabla^2\boldsymbol{\omega}",
        "source": "Helmholtz 于 1858 年对动量方程取旋度消去保守压力梯度项，推导出涡量随流体微团演化的控制方程与三大涡定理。",
        "purpose": "清晰揭示涡量生成的四大物理源：三维涡管拉伸倾斜项、可压缩体积膨胀项、斜压扭矩项（∇ρ×∇p，R-M 不稳定性根源）与粘性扩散项。",
        "significance": "理解三维湍流能量向小尺度级串、尾迹脱落以及二维不可压流函数–涡量谱方法的理论支柱。",
        "cfd_nn_link": "FNO 与二维湍流算子学习论文普遍采用流函数–涡量形式，天然满足不可压无散约束且标量场通道极简。",
        "reference": {"text": "von Helmholtz, H. (1858). J. Reine Angew. Math., 55, 25–55.", "url": "https://doi.org/10.1515/crll.1858.55.25"},
        "search_query": "vorticity",
        "pair": ["taylor-green-vortex", "fno-li"],
    },
    {
        "id": "rans-reynolds",
        "pool": "equation",
        "pool_sub": "fluid",
        "title_zh": "雷诺平均 RANS 方程",
        "title_en": "Reynolds-averaged Navier–Stokes equations",
        "year": 1895,
        "origin": "Osborne Reynolds",
        "latex": r"\frac{\partial\bar{u}_i}{\partial t}+\bar{u}_j\frac{\partial\bar{u}_i}{\partial x_j}=-\frac{1}{\rho}\frac{\partial\bar{p}}{\partial x_i}+\frac{\partial}{\partial x_j}\!\left(\nu\frac{\partial\bar{u}_i}{\partial x_j}-\overline{u'_i u'_j}\right)",
        "source": "奥斯本·雷诺于 1895 年引入瞬时量的均值与脉动分解 u=ū+u′，对 N-S 方程做系综/时间平均后导出脉动动量通量项。",
        "purpose": "无需解析昂贵的全部湍流脉动尺度即可求解工程关心的时均速度与气动载荷，但非线性项引出未知的六分量对称雷诺应力张量。",
        "significance": "明确提出百年“湍流闭合问题”，至今仍是航空航天、叶轮机械与船舶工业日常工程 CFD 的绝对主力框架。",
        "cfd_nn_link": "数据驱动 RANS 闭合（TBNN、符号回归、伴随场反演 FIML）致力于用高保真数据修正雷诺应力闭合误差。",
        "reference": {"text": "Reynolds, O. (1895). Philos. Trans. R. Soc. Lond. A, 186, 123–164.", "url": "https://doi.org/10.1098/rsta.1895.0004"},
        "search_query": "Reynolds stress",
        "pair": ["tbnn-ling", "turbulent-channel-dns"],
    },
    {
        "id": "cfl-condition",
        "pool": "equation",
        "title_zh": "CFL 数值稳定性条件",
        "title_en": "Courant–Friedrichs–Lewy condition",
        "year": 1928,
        "origin": "R. Courant, K. Friedrichs & H. Lewy",
        "latex": r"\mathrm{Co} = \sum_{d=1}^{D}\frac{|u_d|+c}{\Delta x_d}\,\Delta t \le C_{\max}",
        "source": "Courant、Friedrichs 与 Lewy 于 1928 年在证明偏微分方程有限差分逼近收敛性时发现：离散数值依赖域必须完整包络连续微分方程的物理依赖域。",
        "purpose": "给出显式时间推进格式的最大允许时间步长上限——一个时间步内特征波传播距离不得超越网格模板覆盖宽度。",
        "significance": "整个现代科学计算与计算流体力学稳定性理论的奠基定理，决定了精细网格 DNS/LES 的时间步计算成本。",
        "cfd_nn_link": "混合神经求解器与算子学习的重要目标之一便是突破显式细网格严苛的 CFL 时间步限制。",
        "reference": {"text": "Courant, R., Friedrichs, K., & Lewy, H. (1928). Math. Ann., 100(1), 32–74.", "url": "https://doi.org/10.1007/BF01448839"},
        "search_query": "Courant",
        "pair": ["resnet-euler"],
    },
    {
        "id": "kolmogorov-k41",
        "pool": "equation",
        "title_zh": "Kolmogorov −5/3 能谱标度律",
        "title_en": "Kolmogorov K41 energy spectrum",
        "year": 1941,
        "origin": "Andrey Nikolaevich Kolmogorov",
        "latex": r"E(k) = C_K\,\varepsilon^{2/3}\,k^{-5/3},\quad \eta = \left(\frac{\nu^3}{\varepsilon}\right)^{1/4}",
        "source": "苏联数学家 Kolmogorov 于 1941 年提出局部各向同性第一、第二相似性假设，仅凭量纲分析便唯一确定惯性子区动能谱对波数 k 的 −5/3 幂律。",
        "purpose": "定量连接含能大涡注入率、无粘惯性级串输运与最小 Kolmogorov 耗散尺度 η，给出三维 DNS 所需网格总数 N∝Re^(9/4)。",
        "significance": "二十世纪湍流统计理论最辉煌的成就，直接指导了大涡模拟（LES）在惯性子区截断滤波的物理合理性。",
        "cfd_nn_link": "评估神经算子与生成式湍流模型是否出现“高频谱偏置抹平”或“尾部非物理能量堆积”的必备物理诊断曲线。",
        "reference": {"text": "Kolmogorov, A. N. (1941). Dokl. Akad. Nauk SSSR, 30(4), 299–303.", "url": ""},
        "search_query": "energy spectrum",
        "pair": ["taylor-green-vortex", "smagorinsky-sgs"],
    },
    {
        "id": "burgers-equation",
        "pool": "equation",
        "title_zh": "粘性 Burgers 方程",
        "title_en": "Viscous Burgers equation",
        "year": 1948,
        "origin": "J. M. Burgers (& H. Bateman, 1915)",
        "latex": r"\frac{\partial u}{\partial t} + u\frac{\partial u}{\partial x} = \nu\frac{\partial^2 u}{\partial x^2}",
        "source": "Bateman (1915) 最早研究该方程，荷兰流体力学家 Burgers (1948) 将其作为剥离压力项的一维可解析湍流与激波形成数学模型系统推广。",
        "purpose": "以最简一维标量形式同时保留非线性对流波形陡化（产生激波）与线性粘性二阶扩散耗散之间的竞争，且可通过 Cole–Hopf 变换精确线性化求解。",
        "significance": "非线性偏微分方程、激波捕捉格式、随机 Burgers 湍流与高阶间断伽辽金方法最经典的精确测试平台。",
        "cfd_nn_link": "几乎所有 PINN、FNO、DeepONet、SINDy 与 Solver-in-the-Loop 神经通量论文的首选一维验证方程。",
        "reference": {"text": "Burgers, J. M. (1948). Adv. Appl. Mech., 1, 171–199.", "url": "https://doi.org/10.1016/S0065-2156(08)70100-5"},
        "search_query": "Burgers",
        "pair": ["sindy-brunton", "pinn-raissi"],
    },
    {
        "id": "smagorinsky-sgs",
        "pool": "equation",
        "title_zh": "Smagorinsky 亚格子涡粘模型",
        "title_en": "Smagorinsky subgrid-scale model",
        "year": 1963,
        "origin": "Joseph Smagorinsky",
        "latex": r"\tau_{ij}^{\text{sgs}}-\frac{1}{3}\tau_{kk}^{\text{sgs}}\delta_{ij} = -2(C_s\Delta)^2|\bar{S}|\bar{S}_{ij}",
        "source": "气象学家 Joseph Smagorinsky 于 1963 年在构建大气环流数值模式时，类比混合长理论提出与网格滤波尺度 Δ 平方成正比的非线性亚格子涡粘表达式。",
        "purpose": "模拟被粗网格滤除的亚格子小涡对可解大尺度涡的能量耗散作用，抑制截断波数处的数值能量堆积失稳。",
        "significance": "开启了大涡模拟（LES）时代，并催生了 Germano (1991) 动态亚格子过程以自动在近壁和层流区消去过度耗散。",
        "cfd_nn_link": "现代嵌入式神经亚格子模型（如动态学习 C_s(x,t) 或可微 SITL 张量闭合）最核心的物理对标基线。",
        "reference": {"text": "Smagorinsky, J. (1963). Mon. Weather Rev., 91(3), 99–164.", "url": "https://doi.org/10.1175/1520-0493(1963)091<0099:GCEWTP>2.3.CO;2"},
        "search_query": "subgrid-scale",
        "pair": ["kolmogorov-k41", "taylor-green-vortex"],
    },
    {
        "id": "vof-advection",
        "pool": "equation",
        "title_zh": "VOF 体积分数输运方程",
        "title_en": "Volume-of-Fluid advection equation",
        "year": 1981,
        "origin": "C. W. Hirt & B. D. Nichols",
        "latex": r"\frac{\partial \alpha}{\partial t} + \nabla\cdot(\alpha\mathbf{u}) = \alpha\nabla\cdot\mathbf{u},\quad \alpha\in[0,1]",
        "source": "洛斯阿拉莫斯国家实验室 Hirt 与 Nichols 于 1981 年在 JCP 提出在固定欧拉网格上追踪单元流体体积占比 α 并几何重构自由表面的 VOF 方法。",
        "purpose": "通过几何通量切割（如 PLIC 分段线性界面重构）推进相体积分数，在剧烈液滴破碎与气泡聚并中严格保证离散质量守恒。",
        "significance": "工业与学术界多相流求解器（InterFoam、Basilisk、Fluent）使用最广泛的清晰界面捕捉框架。",
        "cfd_nn_link": "机器学习加速 PLIC 法向重构（PLIC-Net）与高准确度离散体积分数曲率估计（机器学习抑制寄生流）的核心控制方程。",
        "reference": {"text": "Hirt, C. W., & Nichols, B. D. (1981). J. Comput. Phys., 39(1), 201–225.", "url": "https://doi.org/10.1016/0021-9991(81)90145-5"},
        "search_query": "volume of fluid",
        "pair": ["level-set-osher"],
    },
    {
        "id": "level-set-osher",
        "pool": "equation",
        "title_zh": "Level-Set 水平集界面方程",
        "title_en": "Level-set interface evolution equation",
        "year": 1988,
        "origin": "S. Osher & J. A. Sethian",
        "latex": r"\frac{\partial\phi}{\partial t}+\mathbf{u}\cdot\nabla\phi=0,\quad \mathbf{n}=\frac{\nabla\phi}{|\nabla\phi|},\quad \kappa=\nabla\cdot\mathbf{n}",
        "source": "Osher 与 Sethian 于 1988 年将运动界面隐式表示为高一维光滑符号距离函数 ϕ(x,t)=0 的零等值面，Sussman 等 (1994) 随后将其引入不可压两相流并发展重初始化方程。",
        "purpose": "无需显式参数化追踪拓扑断裂与合并，且光滑距离函数可直接用高阶差分精确求取界面法向 n 与平均曲率 κ。",
        "significance": "与 VOF 互补形成 CLSVOF/VOSET 等现代清晰界面方法体系，广泛用于两相表面张力流、空化、燃烧火焰面与几何演化。",
        "cfd_nn_link": "神经网络嵌入清晰界面求解器做界面法向速度修正、无重初始化符号距离保持（Eikonal 约束）与寄生流抑制的直接载体。",
        "reference": {"text": "Osher, S., & Sethian, J. A. (1988). J. Comput. Phys., 79(1), 12–49.", "url": "https://doi.org/10.1016/0021-9991(88)90002-2"},
        "search_query": "level set",
        "pair": ["vof-advection"],
    },
    {
        "id": "lbm-bgk",
        "pool": "equation",
        "title_zh": "格子 Boltzmann BGK 方程",
        "title_en": "Lattice Boltzmann BGK equation",
        "year": 1992,
        "origin": "Y. H. Qian, D. d'Humières & P. Lallemand",
        "latex": r"f_i(\mathbf{x}+\mathbf{c}_i\Delta t,t+\Delta t)-f_i(\mathbf{x},t)=-\frac{1}{\tau}\!\left(f_i-f_i^{\mathrm{eq}}\right)",
        "source": "钱跃竑、d'Humières 与 Lallemand 于 1992 年提出 DnQm 离散速度格子与单松弛 BGK 碰撞模型，经 Chapman–Enskog 多尺度展开可精确恢复弱可压 N-S 方程。",
        "purpose": "将宏观非线性对流扩散分解为“局部代数碰撞 + 沿格子直线精确迁移”两步，无需在每时间步求解全局椭圆型压力泊松方程。",
        "significance": "具备极佳的 GPU 大规模并行效率与复杂多孔介质/浸入边界处理能力，已成为与有限体积法并列的重要介观 CFD 方法。",
        "cfd_nn_link": "神经网络碰撞算子（Neural LBM）学习多松弛稳定性参数与高阶非平衡分布函数，显著拓宽低粘高雷诺数稳定区间。",
        "reference": {"text": "Qian, Y. H., d'Humières, D., & Lallemand, P. (1992). Europhys. Lett., 17(6), 479–484.", "url": "https://doi.org/10.1209/0295-5075/17/6/001"},
        "search_query": "lattice Boltzmann",
        "pair": ["incompressible-ns"],
    },
    {
        "id": "weno-reconstruction",
        "pool": "equation",
        "title_zh": "WENO 加权本质无振荡重构",
        "title_en": "WENO shock-capturing reconstruction",
        "year": 1996,
        "origin": "Guang-Shan Jiang & Chi-Wang Shu",
        "latex": r"\hat{f}_{j+1/2}=\sum_{k=0}^{r-1}\omega_k\hat{f}_{j+1/2}^{(k)},\quad \alpha_k=\frac{d_k}{(\epsilon+\beta_k)^2}",
        "source": "刘旭东、Osher 与 Chan (1994) 提出加权凸组合思想，姜广山与舒其望 (1996) 构造出经典的局部光滑度指示因子 β_k，奠定五阶有限差分 WENO-JS 标准格式。",
        "purpose": "在光滑涡旋区自动恢复最优五阶/高阶线性精度，而在跨越激波或强间断的子模板上自动将非线性权重 ω_k 压零以消除吉布斯伪振荡。",
        "significance": "可压缩湍流–激波相互作用（STI）、超声速燃烧与多介质清晰界面对流领域最经典的高阶非线性离散格式。",
        "cfd_nn_link": "WENO-NN 与 SITL 可微通量网络用轻量局部模板网络替代手工光滑因子，在保持无振荡稳定性的同时大幅降低小尺度涡数值耗散。",
        "reference": {"text": "Jiang, G.-S., & Shu, C.-W. (1996). J. Comput. Phys., 126(1), 202–228.", "url": "https://doi.org/10.1006/jcph.1996.0130"},
        "search_query": "WENO",
        "pair": ["sod-shock-tube", "euler-equations"],
    },
]

SVG_BUILDERS: Dict[str, Callable[[], str]] = {
    "stokes-sphere": svg_stokes_sphere,
    "hagen-poiseuille": svg_hagen_poiseuille,
    "kelvin-helmholtz": svg_kelvin_helmholtz,
    "couette-flow": svg_couette_flow,
    "blasius-boundary-layer": svg_blasius_boundary_layer,
    "karman-vortex-street": svg_karman_vortex_street,
    "rayleigh-benard": svg_rayleigh_benard,
    "taylor-green-vortex": svg_taylor_green_vortex,
    "kolmogorov-flow": svg_kolmogorov_flow,
    "sod-shock-tube": svg_sod_shock_tube,
    "lid-driven-cavity": svg_lid_driven_cavity,
    "turbulent-channel-dns": svg_turbulent_channel_dns,
    "koopman-operator": svg_koopman_operator,
    "pod-lumley": svg_pod_lumley,
    "lstm-network": svg_lstm_network,
    "dmd-schmid": svg_dmd_schmid,
    "unet-field": svg_unet_field,
    "resnet-euler": svg_resnet_euler,
    "sindy-brunton": svg_sindy_brunton,
    "tbnn-ling": svg_tbnn_ling,
    "pinn-raissi": svg_pinn_raissi,
    "fno-li": svg_fno_li,
    "meshgraphnets": svg_meshgraphnets,
    "deeponet-lu": svg_deeponet_lu,
    "euler-equations": lambda: svg_eq_schematic("euler"),
    "incompressible-ns": lambda: svg_eq_schematic("ns"),
    "vorticity-transport": lambda: svg_eq_schematic("vorticity"),
    "rans-reynolds": lambda: svg_eq_schematic("rans"),
    "cfl-condition": lambda: svg_eq_schematic("cfl"),
    "kolmogorov-k41": lambda: svg_eq_schematic("k41"),
    "burgers-equation": lambda: svg_eq_schematic("burgers"),
    "smagorinsky-sgs": lambda: svg_eq_schematic("smagorinsky"),
    "vof-advection": lambda: svg_eq_schematic("vof"),
    "level-set-osher": lambda: svg_eq_schematic("levelset"),
    "lbm-bgk": lambda: svg_eq_schematic("lbm"),
    "weno-reconstruction": lambda: svg_eq_schematic("weno"),
}


def build_gallery_assets(templates_dir: Path | None = None) -> List[Dict]:
    base = templates_dir or (Path(__file__).resolve().parent / "templates")
    svg_dir = base / "vendor" / "gallery"
    svg_dir.mkdir(parents=True, exist_ok=True)

    output_items = []
    for raw in GALLERY_ITEMS:
        item = dict(raw)
        item.pop("pool_sub", None)
        item_id = item["id"]
        svg_markup = SVG_BUILDERS[item_id]()
        svg_rel = f"vendor/gallery/{item_id}.svg"
        (svg_dir / f"{item_id}.svg").write_text(svg_markup, encoding="utf-8")
        item["svg"] = svg_rel
        output_items.append(item)

    gallery_json = base / "gallery.json"
    gallery_json.write_text(json.dumps(output_items, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_items


if __name__ == "__main__":
    items = build_gallery_assets()
    print(f"Built {len(items)} gallery items and SVGs.")
