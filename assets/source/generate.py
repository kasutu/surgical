"""Generate Surgical's README art as SVG sources for VectorCraft."""
import sys
from pathlib import Path
from xml.sax.saxutils import escape

out = Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)

ACCENT = "#FF5A36"
THEMES = {
    "light": dict(bg="#FFFFFF", card="#F6F7F9", line="#E4E6EB", ink="#0F1115", sub="#5B6170",
                  mute="#9AA0AC", bar="#C9CDD5", add="#E6F6EC", addk="#1A7F45", rem="#FDECEA", remk="#B42318",
                  tile="#0F1115", tilebar="#5B6170"),
    "dark": dict(bg="#0B0D10", card="#14171C", line="#262A31", ink="#F2F3F5", sub="#A3A9B5",
                 mute="#6B7280", bar="#3A3F4B", add="#0F2A1C", addk="#4ADE80", rem="#2E1412", remk="#F87171",
                 tile="#0F1115", tilebar="#5B6170"),
}
SANS = "Inter"
MONO = "JetBrains Mono"


def mark(x, y, s, t):
    """The logo: three code lines; the middle one has a cut-out span marked by two incisions."""
    k = s / 128
    def r(x0, y0, w, h, fill, rx=None):
        rx = (h / 2 if rx is None else rx) * k
        return (f'<rect x="{x + x0*k:.2f}" y="{y + y0*k:.2f}" width="{w*k:.2f}" height="{h*k:.2f}" '
                f'rx="{rx:.2f}" fill="{fill}"/>')
    return "".join([
        r(0, 0, 128, 128, t["tile"], rx=30),
        r(26, 34, 76, 11, t["tilebar"]),
        r(26, 58.5, 20, 11, t["tilebar"]),
        r(55, 58.5, 26, 11, ACCENT),
        r(90, 58.5, 12, 11, t["tilebar"]),
        r(49.5, 50, 2.5, 28, ACCENT, rx=1.25),
        r(84, 50, 2.5, 28, ACCENT, rx=1.25),
        r(26, 83, 52, 11, t["tilebar"]),
    ])


def text(x, y, s, size, fill, font=SANS, weight=400, anchor="start", ls=0):
    return (f'<text x="{x}" y="{y}" font-family="{font}" font-size="{size}" font-weight="{weight}" '
            f'fill="{fill}" text-anchor="{anchor}" letter-spacing="{ls}" xml:space="preserve">{escape(s)}</text>')


def svg(w, h, body):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
            + body + "</svg>\n")


def diff_card(x, y, w, t, rows, title=None):
    """rows: (kind, lineno, text, highlight span or None)."""
    lh = 30
    h = 20 + (34 if title else 0) + lh * len(rows) + 14
    b = [f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="14" fill="{t["card"]}" stroke="{t["line"]}"/>']
    cy = y + 20
    if title:
        b.append(text(x + 20, cy + 12, title, 14, t["mute"], MONO))
        cy += 34
    for kind, no, s, hl in rows:
        bgc = {"+": t["add"], "-": t["rem"], "!": t["rem"], "r": t["rem"]}.get(kind)
        if bgc:
            b.append(f'<rect x="{x + 1}" y="{cy}" width="{w - 2}" height="{lh}" fill="{bgc}"/>')
        col = {"+": t["addk"], "-": t["remk"], "!": t["remk"]}.get(kind, t["sub"])
        b.append(text(x + 20, cy + 20, str(no), 15, t["mute"], MONO))
        b.append(text(x + 52, cy + 20, kind if kind in "+-!" else " ", 15, col, MONO))
        if hl:
            a, z = hl
            cw = 9.0  # JetBrains Mono advance at 15px
            b.append(f'<rect x="{x + 72 + a*cw - 1:.1f}" y="{cy + 5}" width="{(z - a)*cw + 2:.1f}" height="20" '
                     f'rx="4" fill="{ACCENT}" fill-opacity="0.22"/>')
        b.append(text(x + 72, cy + 20, s, 15, {"!": t["remk"], "r": t["remk"], "h": t["mute"]}.get(kind, t["ink"]), MONO))
        cy += lh
    return "".join(b), h


def write(name, content):
    (out / name).write_text(content)


# logo
write("logo.svg", svg(128, 128, mark(0, 0, 128, THEMES["dark"])))

for mode, t in THEMES.items():
    # cover
    b = [f'<rect width="1280" height="420" rx="24" fill="{t["bg"]}"/>',
         f'<rect x="0.5" y="0.5" width="1279" height="419" rx="24" fill="none" stroke="{t["line"]}"/>',
         mark(80, 84, 88, t),
         text(76, 246, "surgical", 64, t["ink"], SANS, 700, ls=-1.5),
         text(80, 296, "The smallest change that does the job.", 22, t["sub"]),
         text(80, 328, "Self-checking hooks and line:column edits", 22, t["sub"]),
         text(80, 358, "for any coding agent.", 22, t["sub"])]
    card, _ = diff_card(660, 102, 540, t, [
        (" ", 11, "def f(x):", None),
        ("-", 12, "    return x + 1", (15, 16)),
        ("+", 12, "    return x + 2", (15, 16)),
        (" ", 13, "", None),
    ], title="src/app.py  ·  replace_range 12:16 → 12:17")
    b.append(card)
    b.append(text(680, 326, "surgical: 1 file, +1 -1", 15, t["addk"], MONO))
    write(f"cover-{mode}.svg", svg(1280, 420, "".join(b)))

    # feature cards
    feats = {
        "challenge": ("Challenges, not prompts",
                      "Risky actions bounce back once. The agent argues it out.",
                      [("!", "", "Surgical challenge (from a hook, not", None),
                       ("r", "", "the user). package.json declares", None),
                       ("r", "", "dependencies. Does the task require this?", None),
                       ("+", "", "Needed for the license field. Retrying.", None)],
                      "PreToolUse:Edit hook error"),
        "review": ("A review at the end of every turn",
                   "Budget, whitespace churn, moved or put-back lines.",
                   [("-", "", "lines removed and later put back", None),
                    ("-", "", "whitespace-only changes in app.py (3)", None),
                    ("+", "", "surgical: 2 files, +4 -2", None)]),
        "range": ("Edits by line and column",
                  "Guarded by the text that is there now.",
                  [(" ", 12, "    return x + 1", (15, 16)),
                   ("+", 12, "    return x + 2", (15, 16)),
                   (" ", "", "replace_range(12:16, 12:17, \"1\" → \"2\")", None)]),
        "log": ("A durable log in SQLite",
                "Every challenge, review, and turn summary.",
                [("h", "id", "time   kind       detail", None),
                 (" ", 1, "14:02  challenge  package.json declares deps", None),
                 (" ", 2, "14:03  review     lines removed and put back", None),
                 (" ", 3, "14:05  turn       surgical: 1 file, +1 -1", None)],
                "surgical.db  ·  table events"),
    }
    for key, (title, desc, rows, *head) in feats.items():
        b = [f'<rect width="640" height="360" rx="20" fill="{t["bg"]}"/>',
             f'<rect x="0.5" y="0.5" width="639" height="359" rx="20" fill="none" stroke="{t["line"]}"/>',
             text(36, 64, title, 26, t["ink"], SANS, 650, ls=-0.4),
             text(36, 98, desc, 17, t["sub"])]
        card, _ = diff_card(36, 140, 568, t, [(k, n, s, h) for k, n, s, h in rows], *head)
        b.append(card)
        write(f"feature-{key}-{mode}.svg", svg(640, 360, "".join(b)))

# 14px link icons, stroked, neutral gray so they read in both modes
ICONS = {
    "install": '<path d="M7 1.5v7.5M3.8 6.2 7 9.2l3.2-3M2 12.5h10" fill="none" stroke="#8B919E" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>',
    "book": '<path d="M2 2.5h3.5A1.5 1.5 0 0 1 7 4v8a1.2 1.2 0 0 0-1.2-1.2H2zM12 2.5H8.5A1.5 1.5 0 0 0 7 4v8a1.2 1.2 0 0 1 1.2-1.2H12z" fill="none" stroke="#8B919E" stroke-width="1.4" stroke-linejoin="round"/>',
    "cursor": '<path d="M5 2h4M5 12h4M7 2v10" fill="none" stroke="#8B919E" stroke-width="1.6" stroke-linecap="round"/>',
    "sliders": '<path d="M2 4h10M2 10h10" stroke="#8B919E" stroke-width="1.4" stroke-linecap="round"/><circle cx="5" cy="4" r="1.8" fill="#8B919E"/><circle cx="9.5" cy="10" r="1.8" fill="#8B919E"/>',
    "check": '<path d="M2.5 7.5 5.5 10.5 11.5 3.5" fill="none" stroke="#8B919E" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>',
    "star": '<path d="M7 1.6l1.6 3.4 3.7.4-2.8 2.5.8 3.7L7 9.7 3.7 11.6l.8-3.7L1.7 5.4l3.7-.4z" fill="none" stroke="#8B919E" stroke-width="1.3" stroke-linejoin="round"/>',
}
for k, v in ICONS.items():
    write(f"icon-{k}.svg", svg(14, 14, v))
print("\n".join(sorted(p.name for p in out.iterdir())))
