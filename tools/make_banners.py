"""Render the catalog covers (assets/catalog-banner.png, 2400x1200) with headless Edge.

One poster style for every catduck advanced plugin: blueprint grid, a red disc
with the plugin's glyph, glowing signal wires into labelled stops, and a big
condensed title. The same file lives in each plugin repo; it renders the
plugins whose folder it finds (hermes-advanced-plugins: <plugin>/assets/,
single-plugin repos: assets/).

Usage: python tools/make_banners.py [plugin ...] [--out DIR]  (tools/make_banner.py in single-plugin repos)
Set EDGE to another Chromium binary if Edge is elsewhere.
"""
import html
import os
import pathlib
import subprocess
import sys
import tempfile

REPO = pathlib.Path(__file__).resolve().parents[1]
EDGE = os.environ.get("EDGE", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
W, H = 2400, 1200

RED, YELLOW, BLUE = "#d8261d", "#f7c614", "#3b8cff"

# Glyphs drawn in a 200x200 box centred on the disc, cream strokes.
GLYPHS = {
    "kanban": """<rect x="18" y="20" width="48" height="160" rx="4"/><rect x="76" y="20" width="48" height="160" rx="4"/>
      <rect x="134" y="20" width="48" height="160" rx="4"/>
      <g class="f"><rect x="28" y="34" width="28" height="26"/><rect x="28" y="72" width="28" height="26"/><rect x="28" y="110" width="28" height="26"/>
      <rect x="86" y="34" width="28" height="26"/><rect x="86" y="72" width="28" height="26"/><rect x="144" y="34" width="28" height="26"/></g>""",
    "cron": """<circle cx="100" cy="104" r="78"/><path d="M100 56v48l34 22"/><path d="M38 34l26-20M162 34l-26-20"/>
      <g class="f"><circle cx="100" cy="104" r="9"/></g>""",
    "clarify": """<path d="M24 34h152a12 12 0 0 1 12 12v86a12 12 0 0 1-12 12H86l-42 34v-34H24a12 12 0 0 1-12-12V46a12 12 0 0 1 12-12z"/>
      <path d="M78 74a22 22 0 1 1 30 20c-6 3-8 7-8 13v4"/><g class="f"><circle cx="100" cy="128" r="7"/></g>""",
    "skill-review": """<rect x="22" y="14" width="118" height="152" rx="8"/><path d="M44 52l12 12 22-24M44 100l12 12 22-24"/>
      <path d="M92 58h28M92 106h28"/><circle cx="138" cy="138" r="34"/><path d="M162 162l26 26"/>""",
    "inbox": """<path d="M20 112l30-80h100l30 80v62H20z"/><path d="M20 112h48l12 24h40l12-24h48"/><path d="M100 18v56M78 52l22 22 22-22"/>""",
    "drive": """<rect x="16" y="30" width="168" height="56" rx="10"/><rect x="16" y="114" width="168" height="56" rx="10"/>
      <path d="M44 58h60M44 142h60"/><g class="f"><circle cx="152" cy="58" r="9"/><circle cx="152" cy="142" r="9"/></g>""",
    "github": """<circle cx="52" cy="40" r="20"/><circle cx="52" cy="160" r="20"/><circle cx="148" cy="160" r="20"/>
      <path d="M52 60v80M148 140V84a24 24 0 0 0-24-24H92"/><path d="M110 40l-22 20 22 20"/>""",
    "vault": """<rect x="14" y="14" width="172" height="172" rx="12"/><circle cx="100" cy="100" r="50"/><circle cx="100" cy="100" r="12"/>
      <path d="M100 50v-14M100 164v-14M50 100H36M164 100h-14M65 65l-9-9M144 144l-9-9M135 65l9-9M56 144l9-9"/>
      <g class="f"><rect x="2" y="48" width="14" height="30"/><rect x="2" y="122" width="14" height="30"/></g>""",
    "compression": """<path d="M100 10v44M76 32l24 24 24-24"/><path d="M100 190v-44M76 168l24-24 24 24"/>
      <rect x="22" y="74" width="156" height="52" rx="8"/><g class="f"><rect x="40" y="88" width="76" height="9"/>
      <rect x="40" y="104" width="120" height="9"/></g>""",
    "sidebar": """<rect x="14" y="22" width="172" height="156" rx="10"/><path d="M88 22v156"/>
      <path d="M112 62h50M112 100h50M112 138h30"/><g class="f"><circle cx="38" cy="58" r="8"/><circle cx="38" cy="92" r="8"/>
      <circle cx="38" cy="126" r="8"/><rect x="52" y="53" width="24" height="9"/><rect x="52" y="87" width="24" height="9"/>
      <rect x="52" y="121" width="24" height="9"/></g>""",
}

PLUGINS = {
    # name: (title, glyph, wire sources, wire stops)
    "advanced-kanban": ("Kanban", "kanban", ["Wait: CI", "Wait: review", "Wait: time"], ["Follow-up"]),
    "advanced-cron": ("Cron", "cron", ["Failed run"], ["Rerun", "Fix", "Snooze", "Ack"]),
    "advanced-clarify": ("Clarify", "clarify", ["Worker asks"], ["Inbox", "Telegram", "Owner"]),
    "advanced-skill-review": ("Skill Review", "skill-review", ["Proposal"], ["Explain", "Approve", "Reject"]),
    "advanced-compression": ("Compression", "compression", ["Tool calls", "Errors", "Your words"], ["Checked summary"]),
    "advanced-inbox": ("Inbox", "inbox", ["Questions", "Skills", "Cron", "Alerts"], ["One page"]),
    "advanced-sidebar": ("Sidebar", "sidebar", ["Waiting", "Working", "Recent"], ["One list"]),
    "advanced-drive": ("Drive", "drive", ["Google Drive", "NAS share", "Any folder"], ["Side by side"]),
    "advanced-github": ("GitHub", "github", ["Notifications", "Pull requests", "Reviews"], ["Mark done"]),
    "advanced-vault": ("Vault", "vault", ["Notes", "Wikilinks", "Backlinks"], ["Read-only view"]),
}


CSS = """
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:2400px;height:1200px;overflow:hidden;background:#06080d}
body{position:relative;font-family:Bahnschrift,'Segoe UI',sans-serif}
svg{position:absolute;inset:0}
.glyph *{fill:none;stroke:#f1e8d4;stroke-width:11;stroke-linecap:round;stroke-linejoin:round}
.glyph .f *{fill:#f1e8d4;stroke:none}
.title{position:absolute;left:150px;bottom:110px;z-index:3;white-space:nowrap}
.kick{color:#e9e4da;font-weight:600;letter-spacing:.34em;font-size:40px;margin:0 0 6px 8px}
h1{font-weight:700;font-stretch:condensed;font-size:250px;line-height:.9;color:#f7c614;letter-spacing:-.005em;
  text-shadow:9px 0 0 rgba(59,140,255,.55),-4px 0 0 rgba(216,38,29,.45)}
.sig{position:absolute;right:150px;bottom:128px;z-index:3;color:#cfc9bd;font-family:'Segoe UI',sans-serif;font-size:34px;letter-spacing:.02em}
.tag{font-weight:700;font-size:40px;letter-spacing:.02em;text-transform:uppercase}
"""


def wires(sources, stops):
    """Glowing beziers from each source label to each stop label (fan in or fan out)."""
    x0, x1, top, bottom = 1250, 1870, 150, 640
    def ys(n):
        if n == 1:
            return [(top + bottom) / 2]
        return [top + i * (bottom - top) / (n - 1) for i in range(n)]
    left = [(x0, y, t) for y, t in zip(ys(len(sources)), sources)]
    right = [(x1, y, t) for y, t in zip(ys(len(stops)), stops)]
    paths, labels = [], []
    for (ax, ay, _) in left:
        for (bx, by, _) in right:
            mx = (ax + bx) / 2
            paths.append(f"M{ax + 30} {ay}C{mx} {ay} {mx} {by} {bx - 30} {by}")
    for x, y, text in left:
        labels.append(label(x, y, text, anchor="end"))
    for x, y, text in right:
        labels.append(label(x, y, text, anchor="start"))
    glow = "".join(f'<path d="{d}"/>' for d in paths)
    return f"""
    <g fill="none" stroke-linecap="round">
      <g stroke="{BLUE}" stroke-width="22" opacity=".45" filter="url(#blur)">{glow}</g>
      <g stroke="{BLUE}" stroke-width="9">{glow}</g>
      <g stroke="#dfeaff" stroke-width="3">{glow}</g>
    </g>{''.join(labels)}"""


def label(x, y, text, anchor):
    text = html.escape(text.upper())
    width = 34 + len(text) * 25
    gap = 44
    node = x
    bx = x - gap - width if anchor == "end" else x + gap
    return f"""<rect x="{node - 11}" y="{y - 11}" width="22" height="22" fill="#e8f0ff"/>
      <rect x="{bx}" y="{y - 36}" width="{width}" height="72" fill="{YELLOW}"/>
      <text class="tag" x="{bx + width / 2}" y="{y + 14}" text-anchor="middle" fill="#0b0b0b">{text}</text>
      <rect x="{(bx - 30) if anchor == 'end' else (bx + width + 18)}" y="{y - 6}" width="12" height="12" fill="#e8f0ff"/>"""


def page(title, glyph, sources, stops):
    cx, cy, r = 520, 380, 250
    css = CSS
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{css}</style></head><body>
<svg width="{W}" height="{H}" viewBox="0 0 {W} {H}" xmlns="http://www.w3.org/2000/svg">
  <defs>
    <pattern id="grid" width="80" height="80" patternUnits="userSpaceOnUse">
      <path d="M80 0H0V80" fill="none" stroke="#1b3a7a" stroke-width="2" opacity=".55"/></pattern>
    <pattern id="fine" width="20" height="20" patternUnits="userSpaceOnUse">
      <path d="M20 0H0V20" fill="none" stroke="#132a58" stroke-width="1" opacity=".35"/></pattern>
    <pattern id="dots" width="16" height="16" patternUnits="userSpaceOnUse" patternTransform="rotate(30)">
      <circle cx="8" cy="8" r="3.2" fill="#000" opacity=".22"/></pattern>
    <radialGradient id="shade" cx=".35" cy=".3" r=".8">
      <stop offset="0" stop-color="#ff4a2e"/><stop offset=".6" stop-color="{RED}"/><stop offset="1" stop-color="#8f130e"/></radialGradient>
    <radialGradient id="vig" cx=".5" cy=".45" r=".75">
      <stop offset=".55" stop-color="#000" stop-opacity="0"/><stop offset="1" stop-color="#000" stop-opacity=".7"/></radialGradient>
    <filter id="blur" x="-20%" y="-50%" width="140%" height="200%"><feGaussianBlur stdDeviation="14"/></filter>
    <clipPath id="disc"><circle cx="{cx}" cy="{cy}" r="{r}"/></clipPath>
  </defs>
  <rect width="{W}" height="{H}" fill="url(#fine)"/>
  <rect width="{W}" height="{H}" fill="url(#grid)"/>
  <g fill="#cfe0ff" opacity=".55">{stars()}</g>
  <g fill="none" stroke="#2a56b8" stroke-width="3" opacity=".8">
    <circle cx="110" cy="1000" r="70"/><path d="M10 1000h200M110 900v200"/>
    <circle cx="2260" cy="760" r="62"/><path d="M2170 760h180"/>
    <circle cx="{cx}" cy="{cy}" r="{r + 46}" stroke-dasharray="4 18" opacity=".7"/>
  </g>
  <circle cx="{cx}" cy="{cy}" r="{r}" fill="url(#shade)"/>
  <rect x="{cx - r}" y="{cy - r}" width="{2 * r}" height="{2 * r}" fill="url(#dots)" clip-path="url(#disc)"/>
  <g clip-path="url(#disc)" opacity=".9">
    <rect x="{cx - r}" y="{cy + 178}" width="{2 * r}" height="10" fill="{YELLOW}"/>
    <rect x="{cx - r + 60}" y="{cy + 200}" width="{r}" height="5" fill="{BLUE}"/>
  </g>
  <g class="glyph" transform="translate({cx - 150} {cy - 150}) scale(1.5)">{GLYPHS[glyph]}</g>
  <g opacity=".9">
    <rect x="{cx - r - 90}" y="{cy - 120}" width="170" height="14" fill="{YELLOW}"/>
    <rect x="{cx + r - 40}" y="{cy + 150}" width="210" height="10" fill="{BLUE}"/>
    <rect x="{cx + r - 10}" y="{cy + 170}" width="90" height="10" fill="{YELLOW}"/>
  </g>
  {wires(sources, stops)}
  <rect width="{W}" height="{H}" fill="url(#vig)"/>
</svg>
<div class="title"><div class="kick">COMMUNITY PLUGIN</div><h1 id="t">ADVANCED {html.escape(title.upper())}</h1></div>
<div class="sig">catduck.</div>
<script>
  const t = document.getElementById('t'); let s = 250;
  while (t.getBoundingClientRect().width > 1880 && s > 120) {{ s -= 4; t.style.fontSize = s + 'px'; }}
</script>
</body></html>"""


def stars():
    import random
    rnd = random.Random(7)
    return "".join(f'<circle cx="{rnd.randrange(W)}" cy="{rnd.randrange(H)}" r="{rnd.choice((1.2, 1.6, 2.2))}"/>'
                   for _ in range(140))


def destination(name, out):
    if out:
        return pathlib.Path(out).resolve() / f"{name}.png"
    if (REPO / name / "plugin.yaml").exists():
        return REPO / name / "assets" / "catalog-banner.png"
    manifest = REPO / "plugin.yaml"
    if manifest.exists() and f"name: {name}\n" in manifest.read_text(encoding="utf-8"):
        return REPO / "assets" / "catalog-banner.png"
    return None


def main(argv):
    out = None
    if "--out" in argv:
        i = argv.index("--out")
        out = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    work = pathlib.Path(tempfile.mkdtemp(prefix="banners-"))
    for name, (title, glyph, sources, stops) in PLUGINS.items():
        if argv and name not in argv:
            continue
        dest = destination(name, out)
        if dest is None:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        page_file = work / f"{name}.html"
        page_file.write_text(page(title, glyph, sources, stops), encoding="utf-8")
        subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        "--virtual-time-budget=2000", f"--screenshot={dest}", f"--window-size={W},{H}",
                        page_file.as_uri()], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:  # 192 colours keeps the glow smooth at about half the size
            from PIL import Image
            Image.open(dest).convert("RGB").quantize(192, Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(
                dest, optimize=True)
        except ImportError:
            pass
        print(dest)


if __name__ == "__main__":
    main(sys.argv[1:])
