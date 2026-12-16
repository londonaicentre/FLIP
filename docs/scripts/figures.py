# Copyright (c) 2026 Guy's and St Thomas' NHS Foundation Trust & King's College London
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#     http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Draw FLIP's figures as FLIP-themed SVGs (docs/AGENTS.md, "Figures").

Every figure in ``FIGURES`` is drawn here and committed at its path; ``make -C docs figures`` redraws them all, and
``docs/tests/test_figures.py`` fails when a committed SVG differs from what this script draws. The colours and shapes
follow the FLIP diagram style: magenta FLIP APIs, steel data stores, charcoal FL components, a purple hub, and a dot
at the start of every connector.

Usage: python figures.py <repo root>
"""

from __future__ import annotations

import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import escape

FONT = "Inter, 'Helvetica Neue', Arial, sans-serif"

# FLIP brand palette (the aicentre-flip-brand diagram style)
PURPLE = "#5C2D82"
API = "#921861"
MAGENTA = "#C41E6A"
STEEL = "#8BACC8"
STEEL_D = "#6B8FAB"
NAVY = "#2C3E6B"
NAVY_STEEL = "#4F7A9B"
CHARCOAL = "#1C252E"
GREY_BOX = "#CCCCCC"
PACS_GREY = "#B4B9C0"
TEXT = "#333333"
MUTED = "#6B7280"
TEAL = "#1B9E7A"
GOLD = "#D4A017"
LINE = "#333333"
HTTPS = MAGENTA
TLS = TEAL
DICOM = NAVY_STEEL

# Fills for outcome boxes: (fill, stroke, text)
TONES = {
    "start": (PURPLE, PURPLE, "#FFFFFF"),
    "step": (API, API, "#FFFFFF"),
    "ask": ("#FFFFFF", NAVY, NAVY),
    "idle": ("#F1F2F4", "#9AA3AE", TEXT),
    "wait": ("#FFF8E6", GOLD, "#523D05"),
    "stop": ("#FAECE7", "#D85A30", "#4A1B0C"),
    "halt": ("#D85A30", "#D85A30", "#FFFFFF"),
    "ok": ("#E0F5F0", TEAL, "#04342C"),
    "auto": ("#F3EBF9", PURPLE, PURPLE),
    "site": (CHARCOAL, CHARCOAL, "#FFFFFF"),
    "server": (PURPLE, PURPLE, "#FFFFFF"),
    "file": (STEEL, STEEL_D, "#FFFFFF"),
    "local": ("#FFFFFF", GREY_BOX, TEXT),
}

_NARROW = set("iljtfrI.,:;'|!()[]{} ")
_WIDE = set("mwMW@")


def tw(s: str, size: float = 13, weight: int = 400) -> float:
    """Approximate rendered width of ``s`` in Inter."""
    w = 0.0
    for ch in s:
        if ch in _NARROW:
            w += 0.30
        elif ch in _WIDE:
            w += 0.86
        elif ch.isupper() or ch.isdigit():
            w += 0.64
        else:
            w += 0.54
    return w * size * (1.05 if weight >= 600 else 1.0)


def wrap(text: str, limit: float = 140, size: float = 13) -> list[str]:
    """Split ``text`` into two lines at the word boundary nearest its middle when it is wider than ``limit``."""
    if tw(text, size) <= limit or " " not in text:
        return [text]
    words = text.split(" ")
    best = min(range(1, len(words)), key=lambda k: abs(tw(" ".join(words[:k]), size) - tw(" ".join(words[k:]), size)))
    return [" ".join(words[:best]), " ".join(words[best:])]


class Svg:
    def __init__(self, w: float, h: float, label: str) -> None:
        self.w, self.h, self.label = w, h, label
        self.parts: list[str] = []
        self.colors: set[str] = set()

    def add(self, s: str) -> None:
        self.parts.append(s)

    def render(self) -> str:
        markers = "".join(
            f'<marker id="a-{c[1:]}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="{c}"/></marker>'
            for c in sorted(self.colors)
        )
        person = (
            '<symbol id="g-person" viewBox="0 0 64 64"><g fill="none" stroke="#fff" stroke-width="4" '
            'stroke-linecap="round"><circle cx="32" cy="22" r="10"/><path d="M14 54c0-11 8-18 18-18s18 7 18 18"/>'
            "</g></symbol>"
        )
        w, h = round(self.w), round(self.h)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}" role="img" '
            f'aria-label="{escape(self.label, {chr(34): "&quot;"})}"><title>{escape(self.label)}</title>'
            f"<defs>{markers}{person}</defs>"
            f'<rect width="{w}" height="{h}" rx="12" fill="#FFFFFF"/>'
            f'<g font-family="{FONT}">' + "".join(self.parts) + "</g></svg>\n"
        )

    # --- primitives -------------------------------------------------------------------------------------------
    def text(
        self,
        x: float,
        y: float,
        s: str,
        size: float = 13,
        fill: str = TEXT,
        weight: int = 400,
        anchor: str = "start",
        italic: bool = False,
    ) -> None:
        style = ' font-style="italic"' if italic else ""
        self.add(
            f'<text x="{x:g}" y="{y:g}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}"{style}>{escape(s)}</text>'
        )

    def lines(
        self,
        x: float,
        y: float,
        rows: list[str],
        size: float = 13,
        fill: str = TEXT,
        weight: int = 400,
        anchor: str = "start",
        lh: float | None = None,
    ) -> None:
        lh = lh or round(size * 1.4)
        for i, r in enumerate(rows):
            self.text(x, y + i * lh, r, size, fill, weight, anchor)

    def msg_text(
        self, x: float, y: float, rows: list[str], anchor: str = "middle", size: float = 13, lh: float = 16
    ) -> None:
        """Message text on a white backing, so lifelines and zone edges never run through it."""
        w = max(tw(r, size) for r in rows) + 8
        x0 = {"middle": x - w / 2, "start": x - 4, "end": x - w + 4}[anchor]
        top = y - size + 1 - (len(rows) - 1) * lh
        self.add(
            f'<rect x="{x0:g}" y="{top:g}" width="{w:g}" height="{(len(rows) - 1) * lh + size + 3:g}" rx="3" '
            f'fill="#FFFFFF" fill-opacity="0.92"/>'
        )
        for i, r in enumerate(rows):
            self.text(x, top + size - 1 + i * lh, r, size, TEXT, 400, anchor)

    def zone(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        stroke: str,
        label: str,
        fill: str = "none",
        dash: str = "8 4",
        label_fill: str | None = None,
        sub: str | None = None,
        size: float = 15,
    ) -> None:
        self.add(
            f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="14" fill="{fill}" stroke="{stroke}" '
            f'stroke-width="1.6" stroke-dasharray="{dash}"/>'
        )
        self.text(x + 18, y + 26, label, size, label_fill or stroke, 700)
        if sub:
            self.text(x + 18, y + 44, sub, 12, MUTED)

    def box(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        label: str | list[str],
        fill: str,
        sub: str | None = None,
        color: str = "#FFFFFF",
        stroke: str | None = None,
    ) -> None:
        st = f' stroke="{stroke}" stroke-width="1.2"' if stroke else ""
        self.add(f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="6" fill="{fill}"{st}/>')
        rows = [label] if isinstance(label, str) else label
        top = y + h / 2 - (len(rows) - 1) * 8 + 5
        for i, row in enumerate(rows):
            self.text(x + w / 2, top + i * 16, row, 14, color, 600, "middle")
        if sub:
            self.text(x + w / 2, y + h + 16, sub, 11.5, MUTED, 400, "middle")

    def store(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        label: str | list[str],
        fill: str = STEEL,
        color: str = "#FFFFFF",
        sub: str | None = None,
    ) -> None:
        """A database: a box with a cylinder cap."""
        e = 7
        self.add(
            f'<path d="M{x:g} {y + e:g}a{w / 2:g} {e} 0 0 1 {w:g} 0v{h - 2 * e:g}a{w / 2:g} {e} 0 0 1 {-w:g} 0z" '
            f'fill="{fill}"/><ellipse cx="{x + w / 2:g}" cy="{y + e:g}" rx="{w / 2:g}" ry="{e}" fill="none" '
            f'stroke="#FFFFFF" stroke-opacity="0.55" stroke-width="1.2"/>'
        )
        rows = [label] if isinstance(label, str) else label
        top = y + e + (h - e - len(rows) * 16) / 2 + 12
        for i, row in enumerate(rows):
            self.text(x + w / 2, top + i * 16, row, 14, color, 600, "middle")
        if sub:
            self.text(x + w / 2, y + h + 16, sub, 11.5, MUTED, 400, "middle")

    def path(
        self,
        pts: Sequence[tuple[float, float]],
        color: str = LINE,
        dash: bool = False,
        arrow: bool = True,
        start_dot: bool = True,
        width: float = 1.8,
    ) -> None:
        d = "M" + " L".join(f"{px:g} {py:g}" for px, py in pts)
        da = ' stroke-dasharray="6 4"' if dash else ""
        mk = ""
        if arrow:
            self.colors.add(color)
            mk = f' marker-end="url(#a-{color[1:]})"'
        self.add(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width}"{da}{mk}/>')
        if start_dot:
            self.add(f'<circle cx="{pts[0][0]:g}" cy="{pts[0][1]:g}" r="4" fill="{color}"/>')

    def pill(self, cx: float, cy: float, s: str, color: str, size: float = 12) -> None:
        w = tw(s, size, 600) + 18
        self.add(
            f'<rect x="{cx - w / 2:g}" y="{cy - 11:g}" width="{w:g}" height="22" rx="11" fill="#FFFFFF" '
            f'stroke="{color}" stroke-width="1.2"/>'
        )
        self.text(cx, cy + 4.5, s, size, color, 600, "middle")

    def num(self, cx: float, cy: float, n: int) -> None:
        self.add(f'<circle cx="{cx:g}" cy="{cy:g}" r="11" fill="{MAGENTA}"/>')
        self.text(cx, cy + 4.5, str(n), 12 if n > 9 else 12.5, "#FFFFFF", 700, "middle")

    def person(self, x: float, y: float, s: float = 40) -> None:
        self.add(f'<rect x="{x:g}" y="{y:g}" width="{s}" height="{s}" rx="8" fill="{PURPLE}"/>')
        self.add(f'<use href="#g-person" x="{x + 4:g}" y="{y + 4:g}" width="{s - 8}" height="{s - 8}"/>')

    def legend_line(self, x: float, y: float, color: str, label: str, dash: bool = False) -> float:
        """One legend entry; returns where the next one starts."""
        da = ' stroke-dasharray="6 4"' if dash else ""
        self.colors.add(color)
        self.add(f'<circle cx="{x:g}" cy="{y:g}" r="4" fill="{color}"/>')
        self.add(
            f'<path d="M{x:g} {y:g}H{x + 34:g}" stroke="{color}" stroke-width="1.8"{da} '
            f'marker-end="url(#a-{color[1:]})"/>'
        )
        self.text(x + 46, y + 4.5, label, 12.5, TEXT)
        return x + 46 + tw(label, 12.5) + 30

    def legend(self, x0: float, y: float, items: Iterable[tuple[str, str, bool]], max_x: float) -> float:
        """Legend entries (color, label, dash) left to right, wrapping at ``max_x``. Returns the last row's y."""
        x = x0
        for color, label, dash in items:
            if x > x0 and x + 46 + tw(label, 12.5) > max_x:
                x, y = x0, y + 24
            x = self.legend_line(x, y, color, label, dash)
        return y


# ---------------------------------------------------------------------------------------------------------------
# Sequence diagrams
# ---------------------------------------------------------------------------------------------------------------
KIND_FILL = {"person": PURPLE, "api": API, "store": STEEL, "pacs": PACS_GREY, "fl": CHARCOAL, "ops": NAVY_STEEL}
GROUP_STYLE = {"hub": (PURPLE, "#F7F2FA"), "trust": (NAVY, "#F2F5F9")}
CHANNELS = {
    HTTPS: "over trust-api's HTTPS connection to the hub",
    TLS: "over the FL client's TLS connection to its FL server",
    DICOM: "DICOM, on the Trust's network",
}


@dataclass
class P:
    id: str
    label: str
    kind: str
    group: str | None = None


@dataclass
class Seq:
    label: str
    parts: list[P]
    groups: dict[str, str]
    steps: list[tuple]
    channels: dict[frozenset, str] = field(default_factory=dict)
    legend: dict[str, str] = field(default_factory=dict)


def sequence(spec: Seq) -> Svg:
    n = len(spec.parts)
    idx = {p.id: i for i, p in enumerate(spec.parts)}
    lim = 118 if n >= 7 else 140 if n >= 6 else 210 if n >= 4 else 400  # wrap labels only where columns are crowded
    heads = [wrap(p.label, 150, 14) for p in spec.parts]
    widths = [
        max(max(tw(r, 14, 600) for r in h) + (58 if p.kind == "person" else 28), 100) for p, h in zip(spec.parts, heads)
    ]
    gaps = []
    for i in range(n - 1):
        g = widths[i] / 2 + widths[i + 1] / 2 + 16
        if spec.parts[i].group != spec.parts[i + 1].group:
            g += 18
        gaps.append(g)
    right_extra = 0.0
    for _ in range(4):
        for st in spec.steps:
            if st[0] in ("note", "loop", "end"):
                continue
            a, b = idx[st[0]], idx[st[1]]
            text_w = max(tw(r, 13) for r in wrap(st[2], lim))
            if a == b:
                need = 44 + text_w + 12
                if a < n - 1:
                    if gaps[a] < need:
                        gaps[a] = need
                else:
                    right_extra = max(right_extra, need)
                continue
            lo, hi = min(a, b), max(a, b)
            need = text_w + 50
            have = sum(gaps[lo:hi])
            if have < need:
                for k in range(lo, hi):
                    gaps[k] += (need - have) / (hi - lo)
    left = 30 + widths[0] / 2 + (16 if spec.parts[0].group else 0)
    xs = [left]
    for g in gaps:
        xs.append(xs[-1] + g)
    last_group = spec.parts[-1].group
    if last_group:
        cols = [i for i, p in enumerate(spec.parts) if p.group == last_group]
        span = xs[-1] - xs[cols[0]] + widths[cols[0]] / 2
        right_extra = max(right_extra, tw(spec.groups[last_group], 14, 700) + 40 - span)
    width = xs[-1] + max(widths[-1] / 2 + (16 if last_group else 0), right_extra) + 30

    def fit(st: tuple) -> list[str]:
        """One line when the label fits its arrow (or, for a self-message, the room to its right), else two."""
        a, b = idx[st[0]], idx[st[1]]
        room = (xs[a + 1] - xs[a] - 56 if a < n - 1 else width - xs[a] - 90) if a == b else abs(xs[b] - xs[a]) - 52
        return [st[2]] if tw(st[2], 13) <= room else wrap(st[2], lim)

    # vertical layout
    top = 20
    head_y = top + 40
    head_h = 46
    y = head_y + head_h + 40
    rows: list[tuple] = []
    loops: list[list] = []
    for st in spec.steps:
        if st[0] == "loop":
            loops.append([st[1], y - 8, None, set()])
            y += 34
            rows.append(("loop",))
            continue
        if st[0] == "end":
            loops[-1][2] = y - 14
            y += 20
            rows.append(("end",))
            continue
        if st[0] == "note":
            rows.append(("note", st[1], st[2], y))
            y += 40
            continue
        for lp in loops:
            if lp[2] is None:
                lp[3].update((st[0], st[1]))
        if st[0] == st[1]:
            rows.append(("self", st, y))
            y += 50
        else:
            extra = 16 * (len(fit(st)) - 1)
            rows.append(("msg", st, y + extra))
            y += 40 + extra
    bottom = y + 6
    legend_y = bottom + 34

    used = set()
    for r in rows:
        if r[0] in ("msg", "self"):
            used.add(spec.channels.get(frozenset((r[1][0], r[1][1])), LINE))
    items = [(c, spec.legend.get(c, CHANNELS[c]), False) for c in (HTTPS, TLS, DICOM) if c in used]
    items.append((MUTED, "a reply", True))
    # first pass for the legend's height
    probe = Svg(width, 0, "")
    last = probe.legend(30, legend_y, items, width - 30)
    height = last + 30

    s = Svg(width, height, spec.label)
    # groups
    for gid, glabel in spec.groups.items():
        cols = [i for i, p in enumerate(spec.parts) if p.group == gid]
        x0 = xs[cols[0]] - widths[cols[0]] / 2 - 16
        x1 = xs[cols[-1]] + widths[cols[-1]] / 2 + 16
        if cols[-1] == n - 1:
            x1 = width - 20
        stroke, fill = GROUP_STYLE[gid if gid in GROUP_STYLE else "trust"]
        s.zone(x0, top, x1 - x0, bottom - top, stroke, glabel, fill=fill, dash="none" if fill else "8 4")
    # loops (behind the messages)
    for label, y0, y1, members in loops:
        cols = sorted(idx[m] for m in members)
        x0 = xs[cols[0]] - 70
        x1 = min(xs[cols[-1]] + 70, width - 28) if cols[-1] < n - 1 else width - 28
        s.add(
            f'<rect x="{x0:g}" y="{y0:g}" width="{x1 - x0:g}" height="{y1 - y0:g}" rx="8" fill="none" '
            f'stroke="{PURPLE}" stroke-width="1.2" stroke-dasharray="4 3"/>'
        )
        tag = f"loop · {label}"
        tagw = tw(tag, 12, 600) + 18
        s.add(f'<path d="M{x0:g} {y0 + 8:g}a8 8 0 0 1 8 -8H{x0 + tagw:g}V{y0 + 22:g}H{x0:g}z" fill="{PURPLE}"/>')
        s.text(x0 + 9, y0 + 15.5, tag, 12, "#FFFFFF", 600)
    # lifelines and heads
    for i, p in enumerate(spec.parts):
        x = xs[i]
        s.add(
            f'<path d="M{x:g} {head_y + head_h:g}V{bottom:g}" stroke="#B8BEC8" stroke-width="1.3" '
            f'stroke-dasharray="4 4"/>'
        )
        w = widths[i]
        fill = KIND_FILL[p.kind]
        if p.kind == "store" or p.kind == "pacs":
            e = 6
            x0 = x - w / 2
            s.add(
                f'<path d="M{x0:g} {head_y + e:g}a{w / 2:g} {e} 0 0 1 {w:g} 0v{head_h - 2 * e:g}'
                f'a{w / 2:g} {e} 0 0 1 {-w:g} 0z" fill="{fill}"/>'
                f'<ellipse cx="{x:g}" cy="{head_y + e:g}" rx="{w / 2:g}" ry="{e}" fill="none" stroke="#FFFFFF" '
                f'stroke-opacity="0.55" stroke-width="1.2"/>'
            )
            s.text(x, head_y + head_h / 2 + 9, p.label, 14, "#FFFFFF", 600, "middle")
        else:
            s.add(f'<rect x="{x - w / 2:g}" y="{head_y:g}" width="{w:g}" height="{head_h}" rx="6" fill="{fill}"/>')
            tx = x
            if p.kind == "person":
                s.add(f'<use href="#g-person" x="{x - w / 2 + 8:g}" y="{head_y + 8:g}" width="30" height="30"/>')
                tx = x + 16
            rows_h = heads[i]
            first = head_y + head_h / 2 + 5 - (len(rows_h) - 1) * 8.5
            s.lines(tx, first, rows_h, 14 if len(rows_h) == 1 else 13, "#FFFFFF", 600, "middle", lh=17)
    # rows
    num = 0
    for r in rows:
        if r[0] == "note":
            _, who, text, ry = r
            x = xs[idx[who]]
            w = tw(text, 12.5, 600) + 26
            s.add(
                f'<rect x="{x - w / 2:g}" y="{ry - 15:g}" width="{w:g}" height="26" rx="13" fill="#F3EBF9" '
                f'stroke="{PURPLE}" stroke-width="1"/>'
            )
            s.text(x, ry + 2.5, text, 12.5, PURPLE, 600, "middle", italic=True)
            continue
        if r[0] not in ("msg", "self"):
            continue
        st, ry = r[1], r[2]
        num += 1
        reply = len(st) > 3 and st[3] == "reply"
        color = spec.channels.get(frozenset((st[0], st[1])), LINE)
        if r[0] == "self":
            x = xs[idx[st[0]]]
            pts = [(x, ry), (x + 34, ry), (x + 34, ry + 20), (x + 6, ry + 20)]
            s.path(pts, color=color, dash=reply, start_dot=False)
            rws = fit(st)
            s.msg_text(x + 44, ry + 14, rws, "start")
            s.num(x, ry, num)
            continue
        xa, xb = xs[idx[st[0]]], xs[idx[st[1]]]
        sign = 1 if xb > xa else -1
        s.path(
            [(xa + sign * 11, ry), (xb - sign * 3, ry)],
            color=MUTED if reply and color == LINE else color,
            dash=reply,
            start_dot=False,
        )
        s.msg_text((xa + xb) / 2, ry - 8, fit(st))
        s.num(xa, ry, num)
    s.legend(30, legend_y, items, width - 30)
    return s


# ---------------------------------------------------------------------------------------------------------------
# Flowcharts and the state diagram: nodes placed by hand, edges routed orthogonally between their sides
# ---------------------------------------------------------------------------------------------------------------
@dataclass
class N:
    cx: float
    cy: float
    w: float
    h: float
    shape: str  # box, term, dia, state
    tone: str


class Flow:
    def __init__(self, svg: Svg) -> None:
        self.s = svg
        self.n: dict[str, N] = {}

    def node(
        self,
        key: str,
        cx: float,
        cy: float,
        label: str | list[str],
        tone: str = "step",
        shape: str = "box",
        w: float | None = None,
        h: float | None = None,
        size: float = 13.5,
    ) -> None:
        rows = label if isinstance(label, list) else [label]
        lh = round(size * 1.36)
        tmax = max(tw(r, size, 600) for r in rows)
        if shape == "dia":
            w = w or tmax * 1.55 + 46
            h = h or len(rows) * lh * 1.9 + 34
        else:
            w = w or tmax + 34
            h = h or len(rows) * lh + 22
        self.n[key] = N(cx, cy, w, h, shape, tone)
        fill, stroke, color = TONES[tone]
        x0, y0 = cx - w / 2, cy - h / 2
        if shape == "dia":
            self.s.add(
                f'<path d="M{cx:g} {y0:g}L{x0 + w:g} {cy:g}L{cx:g} {y0 + h:g}L{x0:g} {cy:g}z" fill="{fill}" '
                f'stroke="{stroke}" stroke-width="1.5"/>'
            )
        else:
            rx = h / 2 if shape == "term" else (12 if shape == "state" else 6)
            self.s.add(
                f'<rect x="{x0:g}" y="{y0:g}" width="{w:g}" height="{h:g}" rx="{rx:g}" fill="{fill}" '
                f'stroke="{stroke}" stroke-width="1.4"/>'
            )
        first = cy - (len(rows) - 1) * lh / 2 + size * 0.36
        for i, r in enumerate(rows):
            self.s.text(cx, first + i * lh, r, size, color, 600, "middle")

    def side(self, key: str, side: str, off: float = 0.0) -> tuple[float, float]:
        n = self.n[key]
        return {
            "t": (n.cx + off, n.cy - n.h / 2),
            "b": (n.cx + off, n.cy + n.h / 2),
            "l": (n.cx - n.w / 2, n.cy + off),
            "r": (n.cx + n.w / 2, n.cy + off),
        }[side]

    def edge(
        self,
        a: str,
        sa: str,
        b: str,
        sb: str,
        label: str | list[str] | None = None,
        via: Sequence[tuple[float, float]] = (),
        color: str = LINE,
        dash: bool = False,
        lpos: tuple[float, float] | None = None,
        oa: float = 0.0,
        ob: float = 0.0,
        lcolor: str | None = None,
    ) -> None:
        p0, p1 = self.side(a, sa, oa), self.side(b, sb, ob)
        pts = [p0, *via]
        last = pts[-1]
        if not via and last[0] != p1[0] and last[1] != p1[1]:
            if sa in "tb" and sb in "tb":
                ym = (last[1] + p1[1]) / 2
                pts += [(last[0], ym), (p1[0], ym)]
            elif sa in "tb":
                pts.append((last[0], p1[1]))
            elif sb in "tb":
                pts.append((p1[0], last[1]))
            else:
                xm = (last[0] + p1[0]) / 2
                pts += [(xm, last[1]), (xm, p1[1])]
        pts.append(p1)
        self.s.path(pts, color=color, dash=dash)
        if label:
            if lpos is None:
                segs = list(zip(pts, pts[1:]))
                (x0, y0), (x1, y1) = max(segs, key=lambda q: abs(q[1][0] - q[0][0]) + abs(q[1][1] - q[0][1]))
                lpos = ((x0 + x1) / 2, (y0 + y1) / 2)
            rows = label if isinstance(label, list) else [label]
            if len(rows) == 1:
                self.s.pill(lpos[0], lpos[1], rows[0], lcolor or (color if color != LINE else NAVY))
            else:
                w = max(tw(r, 12, 600) for r in rows) + 20
                h = len(rows) * 16 + 10
                c = lcolor or (color if color != LINE else NAVY)
                self.s.add(
                    f'<rect x="{lpos[0] - w / 2:g}" y="{lpos[1] - h / 2:g}" width="{w:g}" height="{h:g}" rx="9" '
                    f'fill="#FFFFFF" stroke="{c}" stroke-width="1.2"/>'
                )
                self.s.lines(lpos[0], lpos[1] - h / 2 + 17, rows, 12, c, 600, "middle", lh=16)


# ---------------------------------------------------------------------------------------------------------------
# The FLIP workflow page
# ---------------------------------------------------------------------------------------------------------------
HUB_TA = frozenset(("Hub", "TA"))


def workflow_cohort_query() -> Svg:
    return sequence(
        Seq(
            "Cohort query: the researcher's query reaches each trust when its trust-api polls the hub; only aggregate "
            "statistics come back",
            [
                P("R", "Researcher", "person"),
                P("Hub", "Hub API and UI", "api", "hub"),
                P("TA", "trust-api", "api", "trust"),
                P("DA", "data-access-api", "api", "trust"),
                P("O", "OMOP", "store", "trust"),
            ],
            {"hub": "Central Hub", "trust": "Each trust"},
            [
                ("R", "Hub", "Create project, write cohort query"),
                ("R", "Hub", "Run on all trusts"),
                ("Hub", "Hub", "Check query, queue a task per trust"),
                ("TA", "Hub", "Poll for tasks"),
                ("Hub", "TA", "Cohort query task (encrypted)", "reply"),
                ("TA", "DA", "Run the query"),
                ("DA", "O", "Validated, read-only SQL"),
                ("O", "DA", "Matching rows", "reply"),
                ("DA", "TA", "Aggregate statistics only", "reply"),
                ("TA", "Hub", "Post results"),
                ("Hub", "R", "Cohort size and summary, per trust and combined", "reply"),
            ],
            {HUB_TA: HTTPS},
        )
    )


def workflow_approval_imaging() -> Svg:
    return sequence(
        Seq(
            "Project approval and image retrieval at one trust: the trust freezes the cohort, creates the XNAT project "
            "and imports the cohort's studies from its PACS",
            [
                P("R", "Researcher", "person"),
                P("A", "Trust Admin or FLIP admin", "person"),
                P("Hub", "Hub API and UI", "api", "hub"),
                P("TA", "trust-api", "api", "trust"),
                P("DA", "data-access-api", "api", "trust"),
                P("IA", "imaging-api", "api", "trust"),
                P("X", "XNAT", "store", "trust"),
                P("PACS", "PACS", "pacs", "trust"),
            ],
            {"hub": "Central Hub", "trust": "Each trust"},
            [
                ("R", "Hub", "Stage project at chosen trusts"),
                ("A", "Hub", "Approve or decline (agreed with the trust's IG team)"),
                ("Hub", "Hub", "Queue freeze-cohort, then create-imaging task"),
                ("TA", "Hub", "Poll for tasks"),
                ("Hub", "TA", "Both tasks, run in order", "reply"),
                ("TA", "DA", "Freeze cohort membership"),
                ("DA", "TA", "Membership stored at the trust", "reply"),
                ("TA", "Hub", "Report frozen cohort"),
                ("TA", "IA", "Create imaging project"),
                ("IA", "X", "Create XNAT project, add project members"),
                ("TA", "Hub", "XNAT project created"),
                ("Hub", "R", "XNAT invitation emails to members", "reply"),
                ("IA", "DA", "Frozen cohort's accession numbers"),
                ("IA", "X", "Find and import these studies"),
                ("X", "PACS", "DICOM query / retrieve"),
                ("PACS", "X", "Studies", "reply"),
                ("R", "Hub", "Open the project page"),
                ("Hub", "TA", "Import-status task (next poll)", "reply"),
                ("TA", "IA", "Import counts"),
                ("TA", "Hub", "Import progress"),
                ("Hub", "R", "Imaging status per trust", "reply"),
            ],
            {HUB_TA: HTTPS, frozenset(("X", "PACS")): DICOM},
        )
    )


def workflow_enrichment() -> Svg:
    return sequence(
        Seq(
            "Image enrichment: a project member follows import progress on the hub, then, from inside the trust's "
            "network, signs in to the trust's XNAT to add segmentations, labels or annotations",
            [
                P("Hub", "Hub API and UI", "api", "hub"),
                P("M", "Project member", "person", "trust"),
                P("X", "XNAT", "store", "trust"),
            ],
            {"hub": "Central Hub", "trust": "Each trust's network"},
            [
                ("Hub", "M", "Import progress per trust (project page)", "reply"),
                ("note", "M", "On a machine inside the trust's network"),
                ("M", "X", "Sign in to the trust's XNAT"),
                ("M", "X", "Add segmentations, labels or annotations"),
            ],
        )
    )


def workflow_file_uploads() -> Svg:
    return sequence(
        Seq(
            "File uploads: the researcher creates a model and uploads its code; the hub checks each file in the "
            "background and shows its status",
            [P("R", "Researcher", "person"), P("Hub", "Hub API and UI", "api", "hub")],
            {"hub": "Central Hub"},
            [
                ("R", "Hub", "Create a model in the project"),
                ("R", "Hub", "Upload code and config.json"),
                ("Hub", "Hub", "Check each file in the background"),
                ("Hub", "R", "Each file's status on the model page", "reply"),
            ],
        )
    )


def workflow_job_start() -> Svg:
    return sequence(
        Seq(
            "Job start: the hub submits the job to a free FL net's server, which sends the app to each FL client over "
            "the client's own connection; the client reads its cohort data and images inside the trust",
            [
                P("R", "Researcher", "person"),
                P("Hub", "Hub API and UI", "api", "hub"),
                P("S", "FL server", "fl", "hub"),
                P("C", "FL client", "fl", "trust"),
                P("DA", "data-access-api", "api", "trust"),
                P("IA", "imaging-api", "api", "trust"),
                P("X", "XNAT", "store", "trust"),
            ],
            {"hub": "Central Hub", "trust": "Each participating trust"},
            [
                ("R", "Hub", "Confirm dataset enriched, start training"),
                ("Hub", "Hub", "Queue until an FL net is free"),
                ("Hub", "S", "Submit job (uploaded code + FLIP template)"),
                ("S", "C", "Send the app over the client's own connection"),
                ("C", "DA", "Cohort data"),
                ("DA", "C", "Rows for the frozen cohort", "reply"),
                ("C", "IA", "Images for each accession number"),
                ("IA", "X", "Download study"),
                ("IA", "C", "Local folder with the images", "reply"),
                ("C", "IA", "Derived files (optional)"),
                ("IA", "X", "Upload to the XNAT project"),
            ],
            {frozenset(("S", "C")): TLS},
        )
    )


def workflow_training_rounds() -> Svg:
    return sequence(
        Seq(
            "Training rounds and results: in every round the FL server sends the global model, each FL client "
            "trains on local data and returns an update and metrics; the final model and results reach the hub",
            [
                P("R", "Researcher", "person"),
                P("Hub", "Hub API and UI", "api", "hub"),
                P("S", "FL server", "fl", "hub"),
                P("C", "FL client", "fl", "trust"),
            ],
            {"hub": "Central Hub", "trust": "Each participating trust"},
            [
                ("loop", "Every round"),
                ("S", "C", "Current global model"),
                ("C", "C", "Train on local data"),
                ("C", "S", "Model update and metrics"),
                ("S", "Hub", "Metrics"),
                ("S", "S", "Combine the updates"),
                ("end",),
                ("S", "C", "Final model"),
                ("C", "S", "Test metrics on local data"),
                ("S", "Hub", "Final model and results"),
                ("Hub", "R", "Metrics charts, Download Results", "reply"),
            ],
            {frozenset(("S", "C")): TLS},
        )
    )


# ---------------------------------------------------------------------------------------------------------------
# The Trust auto-upgrade page
# ---------------------------------------------------------------------------------------------------------------
def upgrade_who_decides() -> Svg:
    return sequence(
        Seq(
            "Who decides what: the hub owns the switch and the target release; the upgrade agent in the Trust's "
            "namespace asks for its policy, claims the upgrade and runs it",
            [
                P("TA", "Trust Admin", "person"),
                P("Hub", "Hub API and UI", "api", "hub"),
                P("Agent", "Upgrade agent (CronJob)", "ops", "trust"),
                P("Stack", "Trust release", "ops", "trust"),
            ],
            {"hub": "Central Hub", "trust": "The Trust's namespace"},
            [
                ("TA", "Hub", "Switch automatic upgrades on (My Trust)"),
                ("note", "Agent", "Wakes up every hour"),
                ("Agent", "Hub", "What is my policy?"),
                ("Hub", "Agent", "On, target v1.3.0, window, is a job running?", "reply"),
                ("Agent", "Hub", "Claim the upgrade"),
                ("Hub", "Agent", "Granted, no new jobs are sent to this Trust", "reply"),
                ("Agent", "Stack", "helm upgrade to the v1.3.0 chart"),
                ("Stack", "Agent", "Healthy, on v1.3.0", "reply"),
                ("Agent", "Hub", "Succeeded"),
                ("Hub", "TA", "My Trust shows v1.3.0", "reply"),
            ],
            {frozenset(("Agent", "Hub")): HTTPS},
            {HTTPS: "over the agent's HTTPS connection to the hub"},
        )
    )


def upgrade_hourly_check() -> Svg:
    s = Svg(
        760,
        1100,
        "What the upgrade agent decides at each hourly check, with the switch on: it upgrades only a "
        "healthy Trust that is behind the hub, inside its maintenance window and with no training "
        "job running, and reports success or stops on a failure",
    )
    f = Flow(s)
    X, R = 230, 590
    ys = [40, 150, 280, 410, 540, 685, 815, 940, 1060]
    f.node("A", X, ys[0], "Hourly check", "start", "term")
    f.node("B", X, ys[1], "Switch on?", "ask", "dia", w=200, h=70)
    f.node("Z1", R, ys[1], "Do nothing", "idle", "term", w=230)
    f.node("C", X, ys[2], ["Trust already on", "the hub's release?"], "ask", "dia", w=280, h=90)
    f.node("Z2", R, ys[2], "Do nothing", "idle", "term", w=230)
    f.node("H0", X, ys[3], "Trust healthy?", "ask", "dia", w=220, h=70)
    f.node("X", R, ys[3], ["Report 'not healthy'", "and wait"], "wait", "term", w=230)
    f.node("D", X, ys[4], ["Inside the", "maintenance window?"], "ask", "dia", w=290, h=90)
    f.node("W1", R, ys[4], "Wait for the next check", "wait", "term", w=230)
    f.node("E", X, ys[5], ["A training job that uses", "this Trust is running?"], "ask", "dia", w=330, h=100)
    f.node("W2", R, ys[5], "Wait for the next check", "wait", "term", w=230)
    f.node("G", X, ys[6], ["Claim the upgrade", "and run helm upgrade"], "step", "box", w=230)
    f.node("H", X, ys[7], ["Healthy on the", "new release?"], "ask", "dia", w=250, h=90)
    f.node("BAD", R, ys[7], "Stop and report failure", "stop", "term", w=230)
    f.node("OK", X, ys[8], "Report success", "ok", "term", w=200)
    f.edge("A", "b", "B", "t")
    f.edge("B", "r", "Z1", "l", "no")
    f.edge("B", "b", "C", "t", "yes")
    f.edge("C", "r", "Z2", "l", "yes")
    f.edge("C", "b", "H0", "t", "no")
    f.edge("H0", "r", "X", "l", "no")
    f.edge("H0", "b", "D", "t", "yes")
    f.edge("D", "r", "W1", "l", "no")
    f.edge("D", "b", "E", "t", "yes")
    f.edge("E", "r", "W2", "l", "yes")
    f.edge("E", "b", "G", "t", "no")
    f.edge("G", "b", "H", "t")
    f.edge("H", "r", "BAD", "l", "no")
    f.edge("H", "b", "OK", "t", "yes")
    return s


def upgrade_switch_on_off() -> Svg:
    s = Svg(
        940,
        250,
        "The same hub release with the switch on and off: on, the agent waits for an idle moment and "
        "the window and the Trust upgrades itself; off, My Trust shows 'behind the hub' until an "
        "operator runs the upgrade command by hand",
    )
    f = Flow(s)
    y1, y2, ym = 62, 178, 120
    f.node("R", 90, ym, ["Hub moves to", "a new release"], "start", "term", w=140)
    f.node("S", 245, ym, "Switch", "ask", "dia", w=104, h=64)
    f.node("A1", 430, y1, ["Agent waits for an idle", "moment and the window"], "auto", w=200)
    f.node("A2", 640, y1, ["Trust upgrades", "itself"], "auto", w=150)
    f.node("A3", 825, y1, ["My Trust shows the", "new release"], "ok", "term", w=170)
    f.node("B1", 430, y2, ["My Trust shows", "'behind the hub'"], "wait", w=200)
    f.node("B2", 640, y2, ["Operator runs the", "upgrade by hand"], "wait", w=150)
    f.node("B3", 825, y2, ["My Trust shows the", "new release"], "ok", "term", w=170)
    f.edge("R", "r", "S", "l")
    f.edge("S", "t", "A1", "l", "on", lpos=(245, y1))
    f.edge("S", "b", "B1", "l", "off", lpos=(245, y2))
    f.edge("A1", "r", "A2", "l")
    f.edge("A2", "r", "A3", "l")
    f.edge("B1", "r", "B2", "l")
    f.edge("B2", "r", "B3", "l")
    return s


def upgrade_failure_states() -> Svg:
    s = Svg(
        940,
        420,
        "The upgrade agent's states: it stops on a failure, reports where the Trust is, and does not "
        "retry that release by itself until an operator restores the Trust and clears the failure",
    )
    f = Flow(s)
    yt, ym, yb = 60, 190, 340
    s.add(f'<circle cx="50" cy="{ym}" r="9" fill="{PURPLE}"/>')
    f.n["start"] = N(50, ym, 18, 18, "box", "start")
    f.node("Checking", 230, ym, "Checking", "auto", "state", w=140)
    f.node("Waiting", 230, yt, "Waiting", "wait", "state", w=140)
    f.node("Upgrading", 530, ym, "Upgrading", "step", "state", w=140)
    f.node("Succeeded", 830, ym, "Succeeded", "ok", "state", w=140)
    f.node("Failed", 530, yb, "Failed", "stop", "state", w=140)
    f.node("Blocked", 230, yb, "Blocked", "halt", "state", w=140)
    s.add(
        f'<circle cx="830" cy="{yt + 10}" r="11" fill="none" stroke="{PURPLE}" stroke-width="2"/>'
        f'<circle cx="830" cy="{yt + 10}" r="6" fill="{PURPLE}"/>'
    )
    f.n["end"] = N(830, yt + 10, 22, 22, "box", "start")
    f.edge("start", "r", "Checking", "l")
    f.edge(
        "Checking",
        "t",
        "Waiting",
        "b",
        ["newer release,", "not yet allowed"],
        oa=-40,
        ob=-40,
        lpos=(112, (yt + ym) / 2),
    )
    f.edge("Waiting", "b", "Checking", "t", "next hourly check", oa=40, ob=40, lpos=(345, (yt + ym) / 2))
    f.edge("Checking", "r", "Upgrading", "l", "allowed and idle")
    f.edge("Upgrading", "r", "Succeeded", "l", "services healthy")
    f.edge("Succeeded", "t", "end", "b")
    f.edge(
        "Upgrading", "b", "Failed", "t", ["a step fails, or the", "Trust does not come up"], lpos=(640, (ym + yb) / 2)
    )
    f.edge("Failed", "l", "Blocked", "r", "stop")
    f.edge(
        "Blocked",
        "t",
        "Checking",
        "b",
        ["operator restores the Trust", "and clears the failure", "in the portal"],
        lpos=(230, (ym + yb) / 2 + 2),
    )
    return s


def lanes(
    s: Svg,
    x: float,
    w: float,
    y_server: float,
    y_site: float,
    h: float,
    server: str = "FL server",
    site: str = "Each site (FL client)",
) -> None:
    s.zone(x, y_server, w, h, PURPLE, server, fill="#F7F2FA", dash="none", size=13)
    s.zone(x, y_site, w, h, NAVY, site, fill="#F2F5F9", dash="none", size=13)


def arkplus_rounds() -> Svg:
    s = Svg(
        940,
        336,
        "Ark+ fine-tuning rounds: in round 0 the server sends the full model; each site trains only "
        "the classification head and sends back its head update; the server averages the head, and "
        "later rounds send the head only",
    )
    lanes(s, 20, 900, 20, 170, 130)
    f = Flow(s)
    f.node(
        "A",
        175,
        98,
        ["Round 0: the server sends the full", "model (backbone from the checkpoint)"],
        "server",
        w=270,
        size=13,
    )
    f.node("B", 400, 250, ["Each site trains only", "the classification head"], "site", w=200, size=13)
    f.node("C", 640, 250, ["Sites send back their", "head updates"], "site", w=190, size=13)
    f.node("D", 780, 98, ["The server averages the head;", "later rounds send the head only"], "server", w=240, size=13)
    f.edge("A", "b", "B", "l", via=[(175, 250)])
    f.edge("B", "r", "C", "l")
    f.edge("C", "r", "D", "b", via=[(780, 250)])
    f.edge("D", "l", "B", "t", "next round", via=[(400, 98)], lpos=(530, 98), color=PURPLE)
    s.text(20, 324, "Purple runs on the FL server, charcoal at each site.", 12, MUTED)
    return s


def causal_nvflare() -> Svg:
    s = Svg(
        940,
        760,
        "The two federation modes of the NVFLARE causal-discovery tutorial: pooled_statistics pools "
        "each site's moments into a centralised correlation, then every site bootstraps it; "
        "layer_voting votes on each skeleton edge layer by layer, then every site orients the voted "
        "skeleton",
    )
    f = Flow(s)
    for y0, title in (
        (0, "FEDERATION = pooled_statistics (default, 2 rounds)"),
        (370, "FEDERATION = layer_voting (FedPC, L+1 rounds)"),
    ):
        s.text(24, y0 + 34, title, 15, API, 700)
        s.zone(20, y0 + 50, 900, 120, PURPLE, "FL server", fill="#F7F2FA", dash="none", size=13)
        s.zone(20, y0 + 190, 900, 150, NAVY, "Each site (FL client)", fill="#F2F5F9", dash="none", size=13)
    # pooled statistics
    f.node(
        "A1",
        175,
        272,
        ["Site, round 1: one mean vector +", "one second-moment matrix of its", "rows, weight = its n"],
        "site",
        w=270,
        size=12.5,
    )
    f.node("S1", 530, 115, ["Pooled statistics", "= centralised correlation"], "server", w=230, size=12.5)
    f.node(
        "B1",
        770,
        272,
        [
            "Every site, round 2: parametric",
            "bootstrap of the pooled correlation,",
            "full FCI on each draw, identical",
            "PAGs; statistics zeroed",
        ],
        "site",
        w=280,
        size=12.5,
    )
    f.edge("A1", "t", "S1", "l", "FedAvg = size-weighted mean", via=[(175, 115)], lpos=(290, 115))
    f.edge("S1", "r", "B1", "t", "round 2", via=[(770, 115)], lpos=(770, 180))
    # layer voting
    y0 = 370
    f.node(
        "A2",
        175,
        y0 + 272,
        [
            "Site: CI tests with conditioning sets",
            "of size ℓ on its own rows, send 0/1",
            "skeleton + sepset marks, weight = 1",
        ],
        "site",
        w=280,
        size=12.5,
    )
    f.node("S2", 530, y0 + 115, ["Vote fraction per edge;", "any site's sepset survives"], "server", w=230, size=12.5)
    f.node(
        "B2",
        790,
        y0 + 272,
        ["Last round: every site orients", "the voted skeleton with", "FCI's rules"],
        "site",
        w=250,
        size=12.5,
    )
    f.edge("A2", "t", "S2", "l", "FedAvg = share of sites", oa=-40, via=[(135, y0 + 115)], lpos=(270, y0 + 115))
    f.edge(
        "S2",
        "b",
        "A2",
        "r",
        ["ℓ ← ℓ + 1,", "threshold at VOTE_RATIO"],
        oa=-40,
        via=[(490, y0 + 272)],
        lpos=(490, y0 + 205),
        color=PURPLE,
    )
    f.edge("S2", "r", "B2", "t", "last round", via=[(790, y0 + 115)], lpos=(790, y0 + 180))
    s.text(20, 750, "Purple runs on the FL server, charcoal at each site.", 12, MUTED)
    return s


def causal_flower() -> Svg:
    s = Svg(
        940,
        380,
        "The Flower causal-discovery tutorial: each ClientApp sends its moments, the template's FedAvg "
        "pools them into a centralised correlation, every ClientApp bootstraps it in round 2, and the "
        "identical PAGs become FL_global_model.pt, which summarise_results.py summarises",
    )
    s.zone(20, 20, 680, 120, PURPLE, "ServerApp (FL server)", fill="#F7F2FA", dash="none", size=13)
    s.zone(20, 160, 680, 160, NAVY, "Each site's ClientApp (FL client)", fill="#F2F5F9", dash="none", size=13)
    s.zone(720, 20, 200, 300, MUTED, "After the run", fill="#FFFFFF", dash="6 4", size=13)
    f = Flow(s)
    f.node(
        "C1",
        145,
        250,
        ["ClientApp, round 1:", "one mean + one second-", "moment matrix of its own", "rows, num-examples = n"],
        "site",
        w=210,
        size=12.5,
    )
    f.node("G", 330, 85, ["Pooled statistics", "= centralised correlation"], "server", w=220, size=12.5)
    f.node(
        "C2",
        480,
        250,
        [
            "ClientApp, round 2: parametric",
            "bootstrap of the pooled correlation,",
            "full FCI on each draw, identical",
            "PAGs at every site; statistics zeroed",
        ],
        "site",
        w=290,
        size=12.5,
    )
    f.node("M", 610, 85, ["FL_global_model.pt:", "bootstrap PAGs +", "row counts only"], "file", w=160, size=12.5)
    f.node("Rp", 820, 170, ["summarise_results.py:", "edge frequencies,", "figure"], "local", w=170, size=12.5)
    f.edge("C1", "t", "G", "l", ["template FedAvg:", "size-weighted mean"], via=[(145, 85)], lpos=(145, 125))
    f.edge("G", "b", "C2", "t", "round 2", ob=-90, oa=40, via=[(370, 160), (390, 160)], lpos=(380, 150))
    f.edge(
        "C2", "t", "M", "b", ["mean of", "identical PAGs"], oa=110, ob=0, via=[(590, 150), (610, 150)], lpos=(640, 160)
    )
    f.edge("M", "r", "Rp", "t", via=[(820, 85)])
    s.text(
        20,
        345,
        "Purple runs on the FL server, charcoal at each site; the steel box is the run's result file, "
        "and summarise_results.py",
        12,
        MUTED,
    )
    s.text(20, 362, "runs on your machine.", 12, MUTED)
    return s


# ------------------------------------------------------------------------------------------------------------------
# Platform figures: the components overview, the network paths and a node in a TRE
# ------------------------------------------------------------------------------------------------------------------
def architecture() -> Svg:
    s = Svg(
        1310,
        650,
        "FLIP architecture: the Central Hub in the cloud and a FLIP node in the Trust's network, which opens both "
        "connections to the hub",
    )
    # Hub
    s.person(50, 8)
    s.text(100, 24, "Researcher", 13, TEXT, 600)
    s.text(100, 40, "in a browser", 11.5, MUTED)
    s.zone(30, 70, 370, 530, API, "FLIP Central Hub", dash="3 4", sub="cloud-hosted")
    s.box(220, 136, 160, 44, "flip-ui", "#FFFFFF", color=TEXT, stroke=GREY_BOX)
    s.path([(180, 28), (300, 28), (300, 134)])
    s.box(220, 230, 160, 44, "flip-api", API)
    s.path([(300, 180), (300, 228)], start_dot=False)
    s.store(50, 186, 140, 46, "PostgreSQL")
    s.store(50, 250, 140, 46, "Object storage")
    s.box(50, 314, 140, 46, "Identity provider", NAVY_STEEL)
    # bus: flip-api to its stores
    s.path([(220, 252), (205, 252)], arrow=False, start_dot=False)
    s.path([(205, 209), (205, 337)], arrow=False, start_dot=False)
    for yy in (209, 273, 337):
        s.path([(205, yy), (190, yy)], arrow=False, start_dot=False)
        s.add(f'<circle cx="205" cy="{yy}" r="3.5" fill="{LINE}"/>')
    s.box(220, 370, 160, 44, "FL API", API)
    s.path([(300, 274), (300, 368)])
    s.box(220, 470, 160, 44, "FL server", CHARCOAL)
    s.path([(300, 414), (300, 468)])
    s.lines(220, 545, ["one FL API and FL server", "per training net"], 11.5, MUTED)

    # Trust
    s.zone(560, 40, 730, 560, NAVY, "Trust's network", sub="nothing connects in")
    s.zone(580, 150, 545, 430, STEEL_D, "FLIP node (secure enclave)", dash="6 3", label_fill=NAVY_STEEL, size=14)
    s.box(600, 230, 150, 44, "trust-api", API)
    s.box(600, 470, 150, 44, "FL client", CHARCOAL, sub="one per net, on the Trust's GPUs")
    s.add(
        f'<rect x="780" y="215" width="190" height="320" rx="10" fill="#FBF3F8" stroke="{API}" '
        f'stroke-width="1.2" stroke-dasharray="4 3"/>'
    )
    s.box(795, 280, 160, 44, "data-access-api", API)
    s.box(795, 420, 160, 44, "imaging-api", API)
    s.path([(750, 240), (778, 240)])
    s.path([(750, 510), (778, 510)])
    s.store(990, 418, 110, 48, "XNAT")
    s.path([(955, 442), (988, 442)])
    # clinical systems
    s.zone(1150, 130, 125, 400, "#9AA3AE", "Clinical", dash="5 4", label_fill=MUTED, size=13)
    s.box(1160, 170, 105, 44, "EHR", GREY_BOX, color=TEXT)
    s.store(1160, 276, 105, 48, "OMOP")
    s.text(1220, 250, "ETL", 11.5, MUTED, 600)
    s.path([(1212, 214), (1212, 274)], color=MUTED)
    s.store(1160, 418, 105, 48, "PACS", fill="#B4B9C0")
    s.path([(955, 302), (1158, 302)])
    s.path([(1100, 433), (1158, 433)], color=DICOM)
    s.path([(1158, 455), (1102, 455)], color=DICOM)
    s.text(1112, 486, "DICOM", 11.5, DICOM, 600, "end")
    # cross-boundary connections, opened by the Trust
    s.path([(600, 252), (382, 252)], color=HTTPS, width=2.2)
    s.pill(480, 252, "HTTPS · polls for work", HTTPS)
    s.path([(600, 492), (382, 492)], color=TLS, width=2.2)
    s.pill(480, 492, "TLS · model updates", TLS)
    # legend
    x = s.legend_line(40, 628, HTTPS, "trust-api polls the hub for work")
    x = s.legend_line(x, 628, TLS, "FL client to its FL server")
    s.text(x, 632.5, "Each connection starts at the dot, on the side that opens it.", 12.5, MUTED)
    return s


# ------------------------------------------------------------------------------------------------------------------
def network() -> Svg:
    s = Svg(
        1300,
        560,
        "FLIP's network paths: the Trust opens every connection to the hub; the PACS return leg stays on the "
        "site's network",
    )
    s.zone(30, 40, 600, 450, NAVY, "Trust network")
    s.zone(50, 90, 270, 370, STEEL_D, "FLIP node", dash="6 3", label_fill=NAVY_STEEL, size=14)
    s.box(80, 140, 210, 46, "trust-api", API)
    s.box(80, 240, 210, 46, "FL client", CHARCOAL)
    s.store(80, 380, 210, 50, "XNAT")
    s.store(420, 380, 170, 50, "Local PACS", fill="#B4B9C0")
    s.path([(290, 397), (418, 397)], color=DICOM)
    s.text(355, 389, "query", 11.5, DICOM, 600, "middle")
    s.path([(418, 418), (292, 418)], color=DICOM)
    s.lines(
        505,
        450,
        ["C-STORE return leg:", "the one inbound rule,", "on the site's own network"],
        11.5,
        DICOM,
        anchor="middle",
        lh=15,
    )
    # site firewall
    s.add(f'<rect x="596" y="125" width="20" height="345" rx="4" fill="#EBF0F5" stroke="{NAVY}" stroke-width="1.2"/>')
    for yy in range(145, 470, 24):
        s.add(f'<path d="M596 {yy}H616" stroke="{NAVY}" stroke-opacity="0.35"/>')
    s.text(606, 117, "site firewall", 11.5, NAVY, 600, "middle")
    # hub
    s.zone(760, 70, 510, 260, PURPLE, "Central Hub (AWS)")
    s.box(800, 140, 200, 46, ["CloudFront and", "load balancer"], NAVY_STEEL)
    s.box(1070, 140, 170, 46, "flip-api", API)
    s.path([(1000, 163), (1068, 163)])
    s.box(800, 240, 200, 46, ["Network load", "balancer"], NAVY_STEEL)
    s.box(1070, 240, 170, 46, "FL server", CHARCOAL)
    s.path([(1000, 263), (1068, 263)])
    s.box(800, 360, 200, 46, "ghcr.io", "#FFFFFF", color=TEXT, stroke=GREY_BOX, sub="FLIP's container images")
    # trust-opened connections
    s.path([(290, 163), (798, 163)], color=HTTPS, width=2.2)
    s.pill(690, 163, "HTTPS 443 · task polling", HTTPS)
    s.path([(290, 263), (798, 263)], color=TLS, width=2.2)
    s.pill(690, 263, "TLS · FL edge port", TLS)
    s.path([(320, 320), (720, 320), (720, 383), (798, 383)], color=MUTED, dash=True)
    s.pill(470, 320, "HTTPS 443 · image pulls", MUTED)
    # legend
    x = s.legend_line(40, 520, HTTPS, "HTTPS")
    x = s.legend_line(x, 520, TLS, "TLS, federated training")
    x = s.legend_line(x, 520, DICOM, "DICOM, on site")
    s.text(
        x,
        524.5,
        "Every connection to the hub starts at the Trust. A site-to-site VPN can carry both hub legs "
        "instead, on request.",
        12.5,
        MUTED,
    )
    return s


# ------------------------------------------------------------------------------------------------------------------
def tre() -> Svg:
    s = Svg(
        1300,
        800,
        "A FLIP node in a TRE: data comes in only through the TRE's own ingress process, and the node opens every "
        "connection to the hub",
    )
    # workflow column
    s.text(30, 62, "Workflow", 17, PURPLE, 700)
    s.text(30, 96, "Stage 1 — Data preparation", 13.5, NAVY, 700)
    steps1 = [
        (1, ["The Trust and the research team", "agree the project's population and", "data."]),
        (
            2,
            [
                "After the Data Access Committee",
                "approves, the Trust's data team sends",
                "an anonymised extract in through",
                "the TRE's ingress process.",
            ],
        ),
    ]
    steps2 = [
        (3, ["Researchers run cohort queries", "against the TRE's OMOP subset from", "the FLIP web application."]),
        (
            4,
            [
                "Once the Trust approves the project,",
                "XNAT retrieves its studies from the",
                "TRE's PACS, where they can be",
                "enriched.",
            ],
        ),
        (
            5,
            [
                "Training and evaluation run on the",
                "TRE's GPUs. Model updates, cohort",
                "statistics, metrics and job status",
                "leave; patient data stay.",
            ],
        ),
    ]
    y = 124
    for n, rows in steps1:
        s.num(42, y - 4, n)
        s.lines(62, y, rows, 12.5, TEXT, lh=17)
        y += len(rows) * 17 + 20
    y += 14
    s.text(30, y, "Stage 2 — Federated learning", 13.5, NAVY, 700)
    y += 28
    for n, rows in steps2:
        s.num(42, y - 4, n)
        s.lines(62, y, rows, 12.5, TEXT, lh=17)
        y += len(rows) * 17 + 20

    # hub zone
    s.zone(360, 40, 910, 130, PURPLE, "Central Hub (AWS)", fill="#F5F0FA", dash="none")
    s.box(400, 90, 140, 44, "flip-ui", "#FFFFFF", color=TEXT, stroke=GREY_BOX)
    s.box(590, 90, 150, 44, "flip-api", API)
    s.box(790, 90, 140, 44, "FL API", API)
    s.box(985, 90, 150, 44, "FL server", CHARCOAL)
    s.path([(540, 112), (588, 112)], start_dot=False)
    s.path([(740, 112), (788, 112)], start_dot=False)
    s.path([(930, 112), (983, 112)], start_dot=False)
    s.text(380, 204, "No inbound connections", 12.5, MUTED, 600, italic=True)

    # TRE zone
    s.zone(360, 230, 910, 380, MAGENTA, "TRE boundary", fill="#FBF5FA", dash="8 4")
    s.zone(380, 270, 870, 250, STEEL_D, "FLIP node", dash="6 3", label_fill=NAVY_STEEL, size=14)
    s.box(590, 300, 150, 44, "trust-api", API)
    s.box(985, 300, 150, 44, "FL client", CHARCOAL)
    s.add(
        f'<rect x="420" y="380" width="610" height="110" rx="10" fill="#FBF3F8" stroke="{API}" '
        f'stroke-width="1.2" stroke-dasharray="4 3"/>'
    )
    s.box(450, 418, 170, 44, "data-access-api", API)
    s.box(720, 418, 150, 44, "imaging-api", API)
    s.store(1080, 416, 110, 48, "XNAT")
    s.path([(870, 440), (1078, 440)])
    s.path([(665, 344), (665, 378)])
    s.path([(1010, 362), (1010, 378)])
    s.add(f'<path d="M1010 344V362" stroke="{LINE}" stroke-width="1.8"/>')
    # stores inside the TRE, outside the node
    s.store(450, 535, 170, 60, ["OMOP", "project subset"])
    s.box(680, 543, 190, 44, ["TRE ingress", "process"], NAVY_STEEL)
    s.store(1070, 535, 130, 60, ["PACS", "project subset"], fill="#B4B9C0")
    s.path([(535, 462), (535, 533)])
    s.path([(1135, 464), (1135, 533)], color=DICOM)
    s.text(1125, 498, "C-FIND /", 11.5, DICOM, 600, "end")
    s.text(1125, 513, "C-MOVE", 11.5, DICOM, 600, "end")
    s.path([(680, 565), (622, 565)], start_dot=False)
    s.path([(870, 565), (1068, 565)], start_dot=False)

    # trust zone
    s.zone(360, 660, 910, 110, GOLD, "Trust", fill="#FFF8E6", dash="none", label_fill="#523D05")
    s.box(450, 705, 170, 44, "EHR", GOLD)
    s.box(1080, 705, 110, 44, "PACS", GOLD)
    s.path([(535, 705), (535, 690), (775, 690), (775, 589)], color=GOLD, dash=True, start_dot=False)
    s.path([(1135, 705), (1135, 690), (775, 690)], color=GOLD, dash=True, arrow=False, start_dot=False)
    s.pill(775, 633, "DAC-approved extract, anonymised", "#9A7E05")
    s.text(1250, 645, "No inbound connections", 12.5, MUTED, 600, "end", italic=True)

    # trust-opened connections to the hub
    s.path([(665, 300), (665, 136)], color=HTTPS, width=2.2)
    s.pill(665, 200, "HTTPS 443 · polls for work", HTTPS)
    s.path([(1060, 300), (1060, 136)], color=TLS, width=2.2)
    s.pill(1060, 200, "TLS · model updates and metrics", TLS)

    # step markers on the drawing
    s.num(420, 727, 1)
    s.num(680, 543, 2)
    s.num(450, 418, 3)
    s.num(1080, 416, 4)
    s.num(1135, 300, 5)
    return s


def flip_app() -> Svg:
    s = Svg(
        1420,
        470,
        "How an app runs on FLIP: the files you upload are merged onto FLIP's template for the job type, FLIP runs "
        "the server side, and at each Trust your code calls the flip package for the cohort and its images",
    )
    # Your app
    s.zone(30, 40, 250, 330, MUTED, "Your app", dash="5 4", label_fill=TEXT, sub="what you write and upload")
    for i, label in enumerate(
        (["trainer.py (FLARE) or", "client_app.py (Flower)"], "models.py", "config.json", "your own modules")
    ):
        s.box(55, 100 + i * 64, 200, 46, label, "#FFFFFF", color=TEXT, stroke=GREY_BOX)

    # Hub
    s.zone(350, 40, 330, 380, API, "FLIP Central Hub", dash="3 4")
    s.box(395, 100, 240, 44, "flip-api", API)
    s.path([(280, 122), (393, 122)])
    s.pill(314, 98, "upload", NAVY)
    s.box(395, 330, 240, 44, "FL server", CHARCOAL, sub="FLIP's server side, on both backends")
    s.path([(450, 144), (450, 328)])
    s.msg_text(450, 236, ["your files +", "FLIP's template"])
    s.path([(580, 330), (580, 146)])
    s.msg_text(580, 236, ["status, metrics,", "trained model"])

    # Trust: the API column sits just right of the longer call label
    calls = ("flip.get_dataframe()", "flip.get_by_accession_number()")
    api_x = 880 + tw(calls[1], 12.5, 600) + 34
    s.zone(760, 40, api_x + 290 - 760, 380, NAVY, "Each Trust", sub="nothing connects in")
    s.box(790, 330, 170, 44, "FL client", CHARCOAL, sub="runs your code")
    rows = ((110, "data-access-api", "OMOP", calls[0], 830), (220, "imaging-api", "XNAT", calls[1], 870))
    for y, api, store, call, x in rows:
        s.box(api_x, y, 150, 44, api, API)
        s.store(api_x + 175, y - 2, 85, 48, store)
        s.path([(api_x + 150, y + 22), (api_x + 173, y + 22)], start_dot=False)
        s.path([(x, 330), (x, y + 22), (api_x - 2, y + 22)])
        s.text(x + 10, y + 14, call, 12.5, API, 600)

    # FL link, opened by the Trust
    s.path([(790, 352), (637, 352)], color=TLS, width=2.2)
    s.pill(713, 352, "TLS", TLS)

    x = s.legend_line(40, 450, TLS, "model weights and metrics, between the FL client and its FL server")
    s.text(x, 454.5, "Each connection starts at the dot, on the side that opens it.", 12.5, MUTED)
    return s


CAUSAL = "fl-tutorials/{}/tabular_causal_discovery/biomarker_causal_discovery/docs/"
FIGURES = {
    "docs/source/assets/support/flip-architecture.svg": architecture,
    "docs/source/assets/support/flip-network-paths.svg": network,
    "docs/source/assets/tre/flip-tre-deployment.svg": tre,
    "docs/source/assets/fl/flip-app.svg": flip_app,
    "docs/source/assets/workflow/cohort-query.svg": workflow_cohort_query,
    "docs/source/assets/workflow/approval-and-imaging.svg": workflow_approval_imaging,
    "docs/source/assets/workflow/image-enrichment.svg": workflow_enrichment,
    "docs/source/assets/workflow/file-uploads.svg": workflow_file_uploads,
    "docs/source/assets/workflow/job-start.svg": workflow_job_start,
    "docs/source/assets/workflow/training-rounds.svg": workflow_training_rounds,
    "docs/source/assets/auto-upgrade/who-decides.svg": upgrade_who_decides,
    "docs/source/assets/auto-upgrade/hourly-check.svg": upgrade_hourly_check,
    "docs/source/assets/auto-upgrade/switch-on-and-off.svg": upgrade_switch_on_off,
    "docs/source/assets/auto-upgrade/failure-states.svg": upgrade_failure_states,
    "fl-tutorials/nvflare/image_classification/arkplus_fine_tuning/docs/rounds.svg": arkplus_rounds,
    CAUSAL.format("nvflare") + "federation_modes.svg": causal_nvflare,
    CAUSAL.format("flower") + "federation.svg": causal_flower,
}


def main(root: str) -> None:
    for rel, fn in FIGURES.items():
        out = Path(root) / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(fn().render())
        print(out)


if __name__ == "__main__":
    main(sys.argv[1])
