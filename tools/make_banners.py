"""Render the catalog banners (<plugin>/assets/catalog-banner.png, 2400x1200) with headless Edge.

Usage: python tools/make_banners.py [plugin ...]
Set EDGE to another Chromium binary if Edge is elsewhere.
"""
import os, pathlib, subprocess, sys, tempfile

REPO = pathlib.Path(__file__).resolve().parents[1]
OUT = pathlib.Path(tempfile.mkdtemp(prefix="banners-"))
EDGE = os.environ.get("EDGE", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")

NOISE = ("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='300' height='300'>"
         "<filter id='n'><feTurbulence type='fractalNoise' baseFrequency='.85' numOctaves='3' stitchTiles='stitch'/>"
         "<feColorMatrix values='0 0 0 0 1  0 0 0 0 .95  0 0 0 0 .85  0 0 0 .07 0'/></filter>"
         "<rect width='300' height='300' filter='url(%23n)'/></svg>")

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#171512;--ink:#f1eadb;--mute:#a59d8c;--paper:#f4efe4;--pink:#2a2620;--line:#3a352c}
html,body{width:2400px;height:1200px;overflow:hidden}
body{background:var(--bg);color:var(--ink);font-family:'Segoe UI Variable Text','Segoe UI',sans-serif;position:relative}
body::before{content:'';position:absolute;inset:0;background-image:url("NOISE");opacity:1}
body::after{content:'';position:absolute;inset:0;
  background-image:linear-gradient(var(--line) 1px,transparent 1px),linear-gradient(90deg,var(--line) 1px,transparent 1px);
  background-size:80px 80px;opacity:.28;mask-image:linear-gradient(90deg,transparent 0%,#000 55%,#000 100%)}
.rule{position:absolute;left:0;top:0;bottom:0;width:28px;background:var(--a)}
.left{position:absolute;left:150px;top:0;bottom:0;width:1020px;display:flex;flex-direction:column;justify-content:center;z-index:2}
.kicker{font-family:Bahnschrift,'Segoe UI',sans-serif;font-weight:600;letter-spacing:.32em;font-size:34px;color:var(--mute);text-transform:uppercase}
.kicker b{color:var(--a);font-weight:600}
h1{font-family:Bahnschrift,'Segoe UI',sans-serif;font-weight:700;font-stretch:condensed;font-size:190px;line-height:.92;margin:34px 0 46px;letter-spacing:-.01em}
h1 span{color:var(--a)}
p.tag{font-size:56px;line-height:1.28;color:#d9d1c1;max-width:980px}
.ver{margin-top:60px;font-family:'Cascadia Mono',Consolas,monospace;font-size:32px;color:var(--mute)}
.right{position:absolute;right:130px;top:50%;transform:translateY(-50%);width:1020px;z-index:2}
.panel{background:var(--paper);color:#24211c;border-radius:26px;padding:48px 52px;box-shadow:0 30px 0 -6px rgba(0,0,0,.35)}
.mono{font-family:'Cascadia Mono',Consolas,monospace}
.chip{display:inline-block;border-radius:999px;padding:10px 26px;font-size:30px;font-weight:600;border:3px solid #24211c;margin-right:14px}
.chip.fill{background:#24211c;color:var(--paper)}
.chip.acc{background:var(--a);border-color:var(--a);color:#1a1712}
.muted{color:#7a7264}
.row{display:flex;align-items:center;gap:22px}
.dot{width:22px;height:22px;border-radius:50%;background:var(--a);flex:none}
.hr{height:3px;background:#ddd4c3;margin:30px 0}
"""

def page(accent, short, tag, plugin_id, art):
    css = CSS.replace("NOISE", NOISE)
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>{css}</style></head>
<body style="--a:{accent}"><div class="rule"></div>
<div class="left"><div class="kicker">Hermes &middot; <b>Advanced</b> plugins</div>
<h1>Advanced<br><span>{short}</span></h1><p class="tag">{tag}</p><div class="ver">{plugin_id}</div></div>
<div class="right">{art}</div></body></html>"""

KANBAN = """
<style>.cols{display:grid;grid-template-columns:repeat(3,1fr);gap:26px}
.col h4{font-family:Bahnschrift;font-size:30px;letter-spacing:.18em;color:var(--mute);margin:0 0 20px 6px;text-transform:uppercase}
.card{background:var(--paper);color:#24211c;border-radius:18px;padding:26px 26px;margin-bottom:22px;font-size:29px;font-weight:600;line-height:1.25}
.card.ghost{opacity:.35}
.card .sub{font-weight:400;font-size:25px;color:#7a7264;margin-top:12px}
.card.live{outline:6px solid var(--a);outline-offset:-6px}
.wait{display:inline-block;margin-top:16px;background:var(--a);color:#1a1712;border-radius:999px;padding:8px 20px;font-size:25px}
</style>
<div class="cols">
 <div class="col"><h4>Ready</h4><div class="card">Bump version<div class="sub">release</div></div><div class="card ghost">Docs pass</div></div>
 <div class="col"><h4>Running</h4><div class="card live">Ship tag change<div class="sub">PR open, CI running</div><span class="wait">&#9201; waits for CI</span></div>
   <div class="card ghost">Refactor store</div></div>
 <div class="col"><h4>Done</h4><div class="card">Fix flaky test<div class="sub">CI green &rarr; merged</div></div><div class="card ghost">Audit logs</div></div>
</div>"""

CRON = """
<div class="panel">
 <div class="row" style="justify-content:space-between"><div style="font-size:40px;font-weight:700">nightly-backup</div><span class="mono muted" style="font-size:28px">profile: homelab</span></div>
 <div class="hr"></div>
 <div class="row mono" style="font-size:30px;margin-bottom:18px"><span class="dot" style="background:#6b9c4b"></span>Mon 05:30 ok</div>
 <div class="row mono" style="font-size:30px;margin-bottom:18px"><span class="dot" style="background:#6b9c4b"></span>Tue 05:30 ok</div>
 <div class="row mono" style="font-size:30px;margin-bottom:10px"><span class="dot" style="background:#c8553d"></span>Wed 05:30 failed: timeout</div>
 <div class="muted" style="font-size:27px;margin:0 0 30px 44px">last good run Tue &middot; next run Thu 05:30</div>
 <span class="chip acc">Rerun</span><span class="chip">Fix</span><span class="chip">Snooze 1d</span><span class="chip">Ack</span>
</div>"""

CLARIFY = """
<div class="panel">
 <div class="row muted" style="font-size:28px;margin-bottom:22px"><span class="dot"></span>Question from a Kanban worker</div>
 <div style="font-size:48px;font-weight:700;line-height:1.2">Publish to the staging site or wait for review?</div>
 <div class="muted" style="font-size:29px;margin:22px 0 36px">Asked 2h ago &middot; the card waits until you answer</div>
 <span class="chip acc">Publish</span><span class="chip">Wait</span><span class="chip">Reply&hellip;</span>
 <div class="hr"></div>
 <div class="row" style="font-size:29px"><span class="mono muted">&rarr;</span><span>Your answer is posted back to the card.</span></div>
</div>"""

SKILL = """
<div class="panel">
 <div class="row" style="justify-content:space-between"><div style="font-size:40px;font-weight:700">skill &middot; release-notes</div><span class="chip fill" style="font-size:25px;margin:0">proposal</span></div>
 <div class="muted" style="font-size:29px;margin:18px 0 26px">Why: the last three runs re-learned the same changelog format.</div>
 <div class="mono" style="font-size:28px;line-height:1.7;background:#ebe4d5;border-radius:14px;padding:22px 28px">
  <div style="color:#4d7a2f">+ Group entries by Added, Changed, Fixed</div>
  <div style="color:#4d7a2f">+ Link each entry to its PR</div>
  <div style="color:#a8442f">&minus; Freeform summary paragraph</div></div>
 <div style="margin-top:36px"><span class="chip acc">Approve</span><span class="chip">Reject</span><span class="chip">Send back</span></div>
</div>"""

INBOX = """
<style>.ib{display:grid;grid-template-columns:330px 1fr;background:var(--paper);color:#24211c;border-radius:26px;overflow:hidden;box-shadow:0 30px 0 -6px rgba(0,0,0,.35)}
.side{background:#e9e2d3;padding:40px 30px;font-size:28px}
.side div{display:flex;justify-content:space-between;padding:14px 16px;border-radius:12px;margin-bottom:6px}
.side .on{background:#24211c;color:var(--paper)}
.side b{font-weight:700}
.list{padding:36px 40px}
.it{display:flex;gap:22px;align-items:flex-start;padding:22px 0;border-bottom:3px solid #e2d9c8;font-size:29px;line-height:1.3}
.it:last-child{border:0}.it .dot{margin-top:9px}.it .k{font-size:23px;color:#7a7264;margin-top:6px}
.it.read .dot{background:transparent;border:3px solid #b9b09f}
.needs{display:inline-block;background:var(--a);color:#1a1712;border-radius:999px;padding:4px 18px;font-size:23px;font-weight:700;margin-left:10px}
</style>
<div class="ib"><div class="side">
 <div class="on">All <b>9</b></div><div>Questions <b>2</b></div><div>Skills &amp; memory <b>5</b></div><div>Cron <b>1</b></div><div>Kanban <b>1</b></div><div>Alerts <b>0</b></div></div>
 <div class="list">
  <div class="it"><span class="dot"></span><div><b>Approve skill: release-notes?</b><span class="needs">Needs you</span><div class="k">Skills &amp; memory &middot; 4m</div></div></div>
  <div class="it"><span class="dot"></span><div><b>Publish to staging or wait?</b><span class="needs">Needs you</span><div class="k">Questions &middot; 2h</div></div></div>
  <div class="it"><span class="dot"></span><div>nightly-backup failed: timeout<div class="k">Cron &middot; 6h</div></div></div>
  <div class="it read"><span class="dot"></span><div>Card released after CI passed<div class="k">Kanban &middot; 1d</div></div></div>
 </div></div>"""

PLUGINS = {
    "advanced-kanban": ("#E8A33D", "Kanban", "Cards wait in place for CI, reviews, merges or a time, then carry on where they stopped.", KANBAN),
    "advanced-cron": ("#3FB8A9", "Cron", "Every failed run becomes one incident you can rerun, fix, snooze or ack.", CRON),
    "advanced-clarify": ("#E8714F", "Clarify", "Workers ask while you are away. You answer later, and the answer finds its way back.", CLARIFY),
    "advanced-skill-review": ("#A3C255", "Skill Review", "Every skill and memory proposal, explained once and decided by you.", SKILL),
    "advanced-inbox": ("#6FB2E6", "Inbox", "One place in Hermes Desktop to see and act on everything the plugins used to send to Telegram.", INBOX),
}

for name, (accent, short, tag, art) in PLUGINS.items():
    if len(sys.argv) > 1 and name not in sys.argv[1:]:
        continue
    html = OUT / f"{name}.html"
    html.write_text(page(accent, short, tag, name, art), encoding="utf-8")
    dest = REPO / name / "assets" / "catalog-banner.png"
    dest.parent.mkdir(exist_ok=True)
    subprocess.run([EDGE, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                    f"--screenshot={dest}", "--window-size=2400,1200", html.as_uri()], check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:  # 128 colours halves the file with no visible banding
        from PIL import Image
        Image.open(dest).convert("RGB").quantize(128, Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(dest, optimize=True)
    except ImportError:
        pass
    print(dest)
