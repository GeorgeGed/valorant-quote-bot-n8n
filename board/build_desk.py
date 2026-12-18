#!/usr/bin/env python3
"""Build the Quote Desk review board in the PolyTrack / VAL board visual language.

Every token, class name and measurement here is copied from the board George
handed over (src/styles.css in George VAL Board.zip), so the deck reads as part
of the same product rather than a lookalike. Where this page needs something the
board has no equivalent for, it is built out of the board's own primitives.

    python3 build_desk.py           # writes quote-desk.html + preview.html
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

SP = Path(os.environ.get("QUOTE_BOARD_HOME", str(Path.home() / "quote-board")))
DATA = SP / "desk-data.json"
# The day the deck was built, which is not the day the quotes were said.
DECK_DATE = (SP / "deck_date.txt").read_text().strip() if (SP / "deck_date.txt").exists() else ""
OUT = SP / "pub" / "quote-desk.html"
PREVIEW = SP / "pub" / "preview.html"

# ── the board's tokens, verbatim from styles.css ──────────────────────────────
HEAD = """<title>Quote Desk</title>
<meta name="claude:viewport-fit-sides" content="cover">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Anybody:ital,wdth,wght@0,75..125,100..900;1,75..125,100..900&family=Montserrat:ital,wght@0,400..800;1,400..800&display=swap">
<style>
/* Tokens lifted from the VAL board's styles.css. Light is the board's default;
   dark is reachable both by the toggle (data-theme) and by the OS, which the
   board itself does not do — it has no prefers-color-scheme rule anywhere. */
:root{
  --pm-blue:#1652f0; --pm-blue-700:#0e3fc2; --pm-blue-300:#6b8fff;
  --pm-blue-100:#d9e2ff; --pm-blue-50:#eef2ff;
  --pm-blue-text:var(--pm-blue); --pm-blue-text-hover:var(--pm-blue-700);
  --paper:#ffffff; --paper-2:#f4f6fa; --paper-3:#e9ecf2; --paper-edge:#e2e5ec;
  --ink:#0e1422; --ink-2:#1f2638; --ink-3:#5a6273; --ink-4:#8a91a1;
  --surface-card:#ffffff; --surface-sunken:#f4f6fa; --surface-head:#f5f7fb;
  --status-active:#0c8b6e;  --status-active-bg:#e0f1ea;
  --status-pending:#e97a2a; --status-pending-bg:#fbe7d6;
  --status-paused:#5a6bff;  --status-paused-bg:#dde2ff;
  --status-rejected:#b23b3b;--status-rejected-bg:#f4dcdc;
  --status-neutral:#5a6273; --status-neutral-bg:#eef0f4;
  --warn-ink:#9a5313; --radius:6px;
  --ease-out:cubic-bezier(0.2,0.7,0.2,1);
  --shadow-1:0 1px 0 rgba(15,20,34,.04);
  --shadow-2:0 1px 2px rgba(15,20,34,.06),0 0 0 1px var(--paper-edge);
  --shadow-3:0 6px 18px -8px rgba(15,20,34,.18),0 0 0 1px var(--paper-edge);
  --font-display:"Anybody","Druk Wide",system-ui,sans-serif;
  --font-ui:"Montserrat",system-ui,-apple-system,"Segoe UI",sans-serif;
  --sidebar:232px; --col:340px;
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --pm-blue-text:var(--pm-blue-300); --pm-blue-50:#172038; --pm-blue-100:#1e2c52;
  --paper:#0f1420; --paper-2:#141a29; --paper-3:#1b2233; --paper-edge:#283044;
  --ink:#eef1f8; --ink-2:#d3d8e4; --ink-3:#98a0b3; --ink-4:#707890;
  --surface-card:#141a29; --surface-sunken:#0c111b; --surface-head:#1a2133;
  --warn-ink:#f0b078;
  --status-active:#3bc79c;  --status-active-bg:#12291f;
  --status-pending:#f0a054; --status-pending-bg:#322112;
  --status-paused:#93a0ff;  --status-paused-bg:#1b2140;
  --status-rejected:#e57373;--status-rejected-bg:#301a1a;
  --status-neutral:#98a0b3; --status-neutral-bg:#1d2330;
  --shadow-1:0 1px 0 rgba(0,0,0,.3);
  --shadow-2:0 1px 2px rgba(0,0,0,.4),0 0 0 1px var(--paper-edge);
  --shadow-3:0 6px 18px -8px rgba(0,0,0,.55),0 0 0 1px var(--paper-edge);
  color-scheme:dark;
}}
:root[data-theme="dark"]{
  --pm-blue-text:var(--pm-blue-300); --pm-blue-50:#172038; --pm-blue-100:#1e2c52;
  --paper:#0f1420; --paper-2:#141a29; --paper-3:#1b2233; --paper-edge:#283044;
  --ink:#eef1f8; --ink-2:#d3d8e4; --ink-3:#98a0b3; --ink-4:#707890;
  --surface-card:#141a29; --surface-sunken:#0c111b; --surface-head:#1a2133;
  --warn-ink:#f0b078;
  --status-active:#3bc79c;  --status-active-bg:#12291f;
  --status-pending:#f0a054; --status-pending-bg:#322112;
  --status-paused:#93a0ff;  --status-paused-bg:#1b2140;
  --status-rejected:#e57373;--status-rejected-bg:#301a1a;
  --status-neutral:#98a0b3; --status-neutral-bg:#1d2330;
  --shadow-1:0 1px 0 rgba(0,0,0,.3);
  --shadow-2:0 1px 2px rgba(0,0,0,.4),0 0 0 1px var(--paper-edge);
  --shadow-3:0 6px 18px -8px rgba(0,0,0,.55),0 0 0 1px var(--paper-edge);
  color-scheme:dark;
}
*{box-sizing:border-box;border-color:var(--paper-edge)}
body{margin:0;background:var(--paper);color:var(--ink);font-family:var(--font-ui);
  font-weight:500;font-size:13.5px;font-variant-numeric:tabular-nums;
  -webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility}
.tnum{font-variant-numeric:tabular-nums}
:focus-visible{outline:2px solid var(--pm-blue);outline-offset:2px}

/* ── sidebar ── the board's signature: white-on-blue with a halftone dot wash */
.pt-sidebar{position:fixed;top:0;left:0;bottom:0;width:var(--sidebar);z-index:40;
  background:var(--pm-blue);color:#fff;display:flex;flex-direction:column;
  overflow:hidden;border-right:1px solid rgba(255,255,255,.08);
  padding-left:env(safe-area-inset-left,0px)}
.pt-halftone{position:absolute;inset:0;pointer-events:none;
  background-image:radial-gradient(circle,rgba(255,255,255,.1) 1px,transparent 1.5px);
  background-size:6px 6px}
.brand{position:relative;padding:20px 16px 12px}
.brand .mark{font-family:var(--font-display);font-style:italic;font-weight:900;
  font-variation-settings:"wdth" 115,"wght" 900;font-size:21px;line-height:1;
  letter-spacing:-.015em;text-transform:uppercase}
.brandline{margin-top:7px;font-size:10.5px;font-weight:600;letter-spacing:.16em;
  text-transform:uppercase;opacity:.72}
.pt-sidenav{position:relative;display:flex;flex-direction:column;gap:4px;padding:8px 10px}
.navcap{font-size:9px;letter-spacing:.2em;text-transform:uppercase;color:rgba(255,255,255,.4);
  padding:10px 12px 4px}
.pt-sidenav-item{display:flex;align-items:center;gap:12px;padding:10px 12px;border-radius:6px;
  color:#fff;font-size:11.5px;font-weight:500;letter-spacing:.14em;text-transform:uppercase;
  background:none;border:0;width:100%;text-align:left;cursor:pointer;font-family:inherit}
.pt-sidenav-item:hover:not(:disabled){background:rgba(255,255,255,.08)}
.pt-sidenav-item:disabled{opacity:.45;cursor:default}
a.pt-pill{text-decoration:none;white-space:normal;max-width:100%;flex-shrink:1;min-width:0;overflow-wrap:anywhere}
.pt-sidenav-item[data-active="true"]{background:var(--paper);color:var(--pm-blue-text)}
.pt-sidenav-badge{margin-left:auto;min-width:18px;height:18px;padding:0 5px;border-radius:4px;
  background:rgba(255,255,255,.18);font-size:10px;font-weight:700;display:inline-flex;
  align-items:center;justify-content:center}
.pt-sidenav-item[data-active="true"] .pt-sidenav-badge{background:var(--pm-blue);color:#fff}
.pt-sidebar-foot{position:relative;margin-top:auto;padding:12px;
  border-top:1px solid rgba(255,255,255,.14);font-size:11px;font-weight:600}
.pt-sidebar-foot .cap{margin-top:3px;font-size:9.5px;letter-spacing:.14em;text-transform:uppercase;
  color:rgba(255,255,255,.65);font-weight:500}

/* ── topbar + content ── */
.shell{margin-left:var(--sidebar);min-width:0}
.pt-app-topbar{position:sticky;top:env(safe-area-inset-top,0px);z-index:20;display:flex;
  align-items:center;gap:14px;height:60px;
  padding-left:max(28px,env(safe-area-inset-left,0px));
  padding-right:max(28px,env(safe-area-inset-right,0px));
  border-bottom:1px solid var(--paper-edge);
  background:color-mix(in srgb,var(--paper) 92%,transparent);backdrop-filter:blur(8px)}
body::before{content:"";position:fixed;inset:0 0 auto;height:env(safe-area-inset-top,0px);
  z-index:30;background:var(--paper)}
.pt-top-toggle{width:28px;height:28px;display:inline-flex;align-items:center;justify-content:center;
  border-radius:6px;border:1px solid var(--paper-edge);background:var(--paper);color:var(--ink-2);
  cursor:pointer;font-family:inherit;font-size:13px;flex:none}
.route{font-size:12px;font-weight:600;letter-spacing:.16em;text-transform:uppercase;color:var(--ink-2)}
.sync{margin-left:auto;display:flex;align-items:center;gap:8px;font-size:10.5px;font-weight:600;
  letter-spacing:.14em;text-transform:uppercase;color:var(--ink-3)}
.pt-live-dot{width:8px;height:8px;border-radius:50%;background:#54e2a1;animation:pulse 1.8s infinite}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.35}}
.pt-app-content{padding-block:32px 48px;
  padding-left:max(40px,env(safe-area-inset-left,0px));
  padding-right:max(40px,env(safe-area-inset-right,0px))}

/* ── masthead ── small blue eyebrow, one big caps-italic title, controls right */
.pagehead{margin-bottom:28px;display:flex;flex-wrap:wrap;align-items:flex-end;
  justify-content:space-between;gap:12px 24px}
.pt-eyebrow{font-size:10.5px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;
  color:var(--pm-blue-text);margin:0 0 10px}
h1{font-family:var(--font-display);font-style:italic;font-weight:900;
  font-variation-settings:"wdth" 115,"wght" 900;font-size:clamp(28px,3.5vw,52px);
  line-height:.92;letter-spacing:-.015em;text-transform:uppercase;margin:0;color:var(--ink)}
.tally{display:flex;flex-wrap:wrap;gap:6px 18px;margin:14px 0 0;padding:0;list-style:none}
.tally li{font-size:10.5px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;
  color:var(--ink-3)}
.tally b{color:var(--ink);font-weight:700}

/* ── segmented control bars ── */
.bars{display:flex;flex-wrap:wrap;align-items:center;gap:8px;margin-bottom:12px}
.pt-segbar{display:inline-flex;flex-wrap:wrap;max-width:100%;border:1px solid var(--paper-edge);
  border-radius:6px;overflow:hidden;background:var(--surface-card)}
.pt-seg{border:0;border-left:1px solid var(--paper-edge);background:none;padding:8px 12px;
  font-family:var(--font-ui);font-size:10.5px;font-weight:600;letter-spacing:.14em;
  text-transform:uppercase;line-height:1.2;color:var(--ink-2);cursor:pointer;white-space:nowrap;
  display:inline-flex;align-items:center;gap:6px}
.pt-seg:first-child{border-left:0}
.pt-seg:hover:not([aria-pressed="true"]){background:var(--surface-head)}
.pt-seg[aria-pressed="true"]{background:var(--pm-blue);color:#fff}
.pt-seg[aria-pressed="true"]:focus-visible{outline-color:#fff;outline-offset:-3px}
.pt-seg .n{opacity:.7}
.pt-input{font-family:inherit;font-size:13px;padding:8px 12px;border:1px solid var(--paper-edge);
  border-radius:6px;background:var(--paper);color:var(--ink);min-width:min(260px,60vw)}
.pt-input:focus{outline:none;border-color:var(--pm-blue);box-shadow:0 0 0 3px rgba(22,82,240,.12)}
.pt-input::placeholder{color:var(--ink-4)}
.count{margin-left:auto;font-size:10.5px;font-weight:600;letter-spacing:.14em;
  text-transform:uppercase;color:var(--ink-3)}

/* ── the sunken well the cards sit in — this contrast is what reads as "board" */
.pmb-col{background:var(--surface-sunken);border:1px solid var(--paper-edge);border-radius:8px;
  padding:10px}
.groupbar{display:flex;align-items:center;gap:10px;padding:4px 6px 12px}
.pt-subhead{font-size:13.5px;font-weight:700;line-height:1.25;letter-spacing:-.005em;color:var(--ink)}
.pt-count{font-size:11px;font-weight:700;line-height:1;letter-spacing:.04em;color:var(--ink-2);
  background:var(--surface-head);border:1px solid var(--paper-edge);border-radius:999px;
  padding:4px 9px;min-width:24px;display:inline-flex;align-items:center;justify-content:center}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,var(--col)),1fr));
  gap:10px;align-items:start}

/* ── the dense review card: .pt-cc, no shadow at rest ── */
article{display:flex;flex-direction:column;gap:11px;padding:16px;border:1px solid var(--paper-edge);
  border-radius:8px;background:var(--surface-card);min-width:0;
  transition:border-color 140ms var(--ease-out),box-shadow 140ms var(--ease-out)}
article:hover{border-color:var(--pm-blue);box-shadow:var(--shadow-2)}
article[data-held="true"]{border-left:3px solid var(--status-rejected);padding-left:13px}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:4px 6px;font-size:10px;font-weight:600;
  letter-spacing:.12em;text-transform:uppercase;color:var(--ink-3);min-width:0}
.meta .who{color:var(--ink);font-weight:700;letter-spacing:.06em}
.meta .sep{opacity:.5}
.meta a{color:var(--pm-blue-text);text-decoration:none}
.meta a:hover{text-decoration:underline;text-underline-offset:2px}
/* A link the morning VOD check could not confirm. The check only covers Twitch,
   so every YouTube card lands here — including the two whose offset is longer
   than the video they point at. Better dimmed with a question mark than blue
   and confident. */
.meta a.unchecked{color:var(--ink-4)}
.meta .wrongsrc{color:var(--status-rejected);font-weight:700;cursor:help}
.meta .idx{color:var(--ink-4)}
.body{display:flex;gap:12px;min-width:0}
.shots{display:flex;flex-direction:column;gap:4px;flex:none}
.shots button{padding:0;border:0;background:none;cursor:zoom-in;border-radius:4px;display:block}
/* The photos ARE the post. At 52px they were decoration — George could not see
   whether a face was usable without opening the lightbox on every card, which
   is the one thing a review board exists to save him. Big enough to judge at a
   glance, at every column width. */
.shots img{width:124px;aspect-ratio:5/7;object-fit:cover;border-radius:5px;background:var(--paper-3);
  display:block}
@media (max-width:420px){.shots img{width:96px}}
.quote{flex:1;min-width:0;font-size:13.5px;line-height:1.6;color:var(--ink-2);white-space:pre-wrap;
  overflow-wrap:anywhere;margin:0}
.quote[contenteditable="true"]{outline:1px dashed var(--pm-blue);outline-offset:4px;border-radius:3px;
  background:var(--pm-blue-50)}
.pills{display:flex;flex-wrap:wrap;align-items:center;gap:6px;min-width:0}
.pt-pill{font-size:9.5px;font-weight:600;letter-spacing:.14em;text-transform:uppercase;
  border:1px solid var(--pill,var(--ink-3));color:var(--pill,var(--ink-3));background:transparent;
  padding:3px 9px;border-radius:4px;display:inline-flex;align-items:center;gap:5px;line-height:1.3;
  white-space:nowrap;flex-shrink:0}
.pt-pill[data-tone="green"]{--pill:var(--status-active)}
.pt-pill[data-tone="blue"]{--pill:var(--pm-blue-text)}
.pt-pill[data-tone="amber"]{--pill:var(--status-pending)}
.pt-pill[data-tone="red"]{--pill:var(--status-rejected)}
.pt-pill[data-fill="true"]{background:var(--pill);border-color:var(--pill);color:#fff}

/* ── notes: off by default, and a held card still shows its stop line ── */
.credits{font-size:11px;line-height:1.45;color:var(--ink-3);margin:0}
.credits a{color:inherit}
.notes{display:none;flex-direction:column;gap:5px;margin:0;padding:0;list-style:none}
body[data-notes="on"] .notes{display:flex}
.notes li{font-size:11.5px;line-height:1.45;color:var(--ink-3);display:flex;gap:7px;
  overflow-wrap:anywhere}
.notes li::before{content:"";width:4px;height:4px;border-radius:50%;background:var(--ink-4);
  flex:none;margin-top:7px}
.notes li[data-band="stop"]{color:var(--status-rejected);font-weight:600}
.notes li[data-band="stop"]::before{background:var(--status-rejected)}
.notes li[data-band="decide"]::before{background:var(--status-pending)}
.hold{display:flex;gap:8px;align-items:flex-start;font-size:12px;font-weight:600;
  color:var(--warn-ink);background:var(--status-pending-bg);border:1px solid var(--status-pending);
  border-radius:10px;padding:10px 12px;line-height:1.45}

/* ── actions ── */
.acts{display:flex;flex-wrap:wrap;gap:6px;margin-top:auto;padding-top:2px}
.pt-btn{font-family:inherit;font-size:10px;font-weight:600;letter-spacing:.12em;text-transform:uppercase;
  border-radius:6px;border:1px solid transparent;line-height:1;padding:9px 12px;cursor:pointer;
  display:inline-flex;align-items:center;gap:7px;min-height:38px;
  transition:background 160ms var(--ease-out),border-color 160ms var(--ease-out),transform 120ms}
.pt-btn:active{transform:scale(.98)}
.pt-btn:disabled{opacity:.5;cursor:default}
.pt-btn-primary{background:var(--pm-blue);color:#fff}
.pt-btn-primary:hover:not(:disabled){background:var(--pm-blue-700);
  box-shadow:0 4px 14px -8px rgba(22,82,240,.55)}
.pt-btn-outline{background:var(--paper);color:var(--ink);border-color:var(--paper-edge)}
.pt-btn-outline:hover:not(:disabled){background:var(--paper-2)}
.pt-btn-ghost{background:transparent;color:var(--ink-2)}
.pt-btn-ghost:hover:not(:disabled){background:var(--paper-2)}
.empty{padding:48px 0;text-align:center;color:var(--ink-3);font-size:11px;font-weight:600;
  letter-spacing:.14em;text-transform:uppercase}

/* ── what the speaker said next (from the VOD transcript) ── */
.after{font-size:12px;line-height:1.5;color:var(--ink-3);border-left:2px solid var(--paper-edge);
  padding:2px 0 2px 10px;display:flex;flex-direction:column;gap:4px;min-width:0;overflow-wrap:anywhere}
.after .alab{font-size:9.5px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--ink-4)}
.after .pt-btn{align-self:flex-start;min-height:30px;padding:6px 10px}

/* ── link panel: confirm a market, then mint a brand-new polymarket.com/r/ link ── */
.linkbox{display:flex;flex-direction:column;gap:8px;background:var(--surface-sunken);
  border:1px solid var(--paper-edge);border-radius:10px;padding:10px 12px;font-size:12px;color:var(--ink-2)}
.linkbox .lq{font-weight:700;color:var(--ink);font-size:12.5px}
.linkbox .lwhy{color:var(--ink-3);font-size:11.5px;line-height:1.45}
.linkbox .lerr{color:var(--status-rejected);font-weight:600;line-height:1.45}
.linkbox label{display:flex;gap:8px;align-items:flex-start;padding:7px 8px;border-radius:8px;cursor:pointer;
  border:1px solid transparent;line-height:1.4;min-width:0}
.linkbox label:hover{background:var(--paper-2)}
.linkbox label:has(input:checked){border-color:var(--pm-blue-300);background:var(--pm-blue-50)}
.linkbox input{margin-top:2px;accent-color:var(--pm-blue);flex-shrink:0}
.linkbox .lcta{display:block;color:var(--ink);font-weight:600;overflow-wrap:anywhere}
.linkbox .lsub{display:block;color:var(--ink-3);font-size:11px;overflow-wrap:anywhere}
.linkbox .ltag{font-size:9.5px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;
  color:var(--pm-blue-text);margin-left:6px}
.linkbox .lrow{display:flex;flex-wrap:wrap;gap:6px}
.haslink{font-size:10px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--status-active)}

/* ── lightbox ── */
#lb{position:fixed;inset:0;z-index:60;background:rgba(10,10,12,.86);display:grid;place-items:center;
  padding:24px}
#lb[hidden]{display:none}
#lb img{max-width:min(92vw,520px);max-height:84vh;border-radius:6px}
#lb p{color:#f2f2f0;font-size:10.5px;letter-spacing:.14em;text-transform:uppercase;text-align:center;
  margin:12px 0 0}
#toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);z-index:70;
  background:var(--ink);color:var(--paper);font-size:11px;font-weight:600;letter-spacing:.1em;
  text-transform:uppercase;padding:11px 18px;border-radius:999px;box-shadow:var(--shadow-3)}
#toast[hidden]{display:none}

@media (max-width:1024px){
  .pt-sidebar{position:static;width:auto;height:auto;flex-direction:row;align-items:center;
    gap:10px;border-right:0;border-bottom:1px solid rgba(255,255,255,.12);flex-wrap:wrap;
    padding:10px max(14px,env(safe-area-inset-left,0px))}
  .brand{padding:0}
  .brandline{display:none}
  .pt-sidenav{flex-direction:row;padding:0;margin-left:auto}
  .navcap,.pt-sidebar-foot{display:none}
  .shell{margin-left:0}
  .pt-app-content{padding-block:20px 48px;
    padding-left:max(16px,env(safe-area-inset-left,0px));
    padding-right:max(16px,env(safe-area-inset-right,0px))}
  .pt-app-topbar{height:56px;
    padding-left:max(14px,env(safe-area-inset-left,0px));
    padding-right:max(14px,env(safe-area-inset-right,0px))}
}
@media (max-width:640px){
  :root{--col:100%}
  .route{display:none}
  .pt-btn{min-height:44px}
  .pt-seg{padding:10px 13px}
}
@media (prefers-reduced-motion:reduce){*{transition:none!important;animation:none!important}}
</style>
"""

BODY = """
<nav class="pt-sidebar" aria-label="Desk">
  <div class="pt-halftone"></div>
  <div class="brand">
    <div class="mark">Quote Desk</div>
    <div class="brandline" id="brandline">Daily desk</div>
  </div>
  <div class="pt-sidenav" id="desknav"></div>
  <div class="pt-sidenav" id="sidenav">
    <div class="navcap">Speakers</div>
  </div>
  <div class="pt-sidebar-foot">
    @PolymarketVAL
    <div class="cap" id="foot-date">Quote desk</div>
  </div>
</nav>

<div class="shell">
  <header class="pt-app-topbar">
    <button class="pt-top-toggle" id="theme" type="button" aria-label="Switch theme">◐</button>
    <span class="route">Quote desk</span>
    <span class="sync"><span class="pt-live-dot"></span><span id="synced">Built __BUILT__</span></span>
  </header>

  <main class="pt-app-content">
    <div class="pagehead">
      <div>
        <p class="pt-eyebrow" id="eyebrow">Desk</p>
        <h1>Quote Desk</h1>
        <ul class="tally">
          <li><b class="tnum" id="t-cards">0</b> cards</li>
          <li><b class="tnum" id="t-streamers">0</b> <span id="t-streamers-label">streamers</span></li>
          <li><b class="tnum" id="t-vod">0</b> <span id="t-vod-label">vods live</span></li>
        </ul>
      </div>
    </div>

    <div class="bars">
      <input type="search" class="pt-input" id="q" placeholder="Find a word, a name, a note" aria-label="Find">
      <div class="pt-segbar" role="group" aria-label="Sort" id="sort">
        <button class="pt-seg" data-v="order" aria-pressed="true">Deck order</button>
        <button class="pt-seg" data-v="mix" aria-pressed="false">Best mixed</button>
        <button class="pt-seg" data-v="fit" aria-pressed="false">Top fit</button>
        <button class="pt-seg" data-v="chars" aria-pressed="false">Longest</button>
      </div>
      <div class="pt-segbar" role="group" aria-label="Group" id="group">
        <button class="pt-seg" data-v="none" aria-pressed="true">Mixed</button>
        <button class="pt-seg" data-v="speaker" aria-pressed="false">By streamer</button>
      </div>
      <div class="pt-segbar" role="group" aria-label="Notes" id="notes">
        <button class="pt-seg" data-v="off" aria-pressed="true">Notes off</button>
        <button class="pt-seg" data-v="on" aria-pressed="false">Notes on</button>
      </div>
      <div class="pt-segbar" role="group" aria-label="Width" id="size">
        <button class="pt-seg" data-v="300" aria-pressed="false">Narrow</button>
        <button class="pt-seg" data-v="340" aria-pressed="true">Medium</button>
        <button class="pt-seg" data-v="460" aria-pressed="false">Wide</button>
        <button class="pt-seg" data-v="99999" aria-pressed="false">One</button>
      </div>
      <span class="count" id="count"></span>
    </div>

    <div id="deck"></div>
  </main>
</div>

<div id="lb" hidden role="dialog" aria-modal="true" aria-label="Card photo" tabindex="-1"></div>
<div id="toast" hidden></div>

<script>
const DESKS = __DATA__;
let deskKey = "valorant";
let CARDS = DESKS.valorant.cards;
const DECK_DATE = "__DECKDATE__";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// The edited text lives here, keyed by card number, so a re-render never
// throws away something George has typed. The old board lost mid-edit text on
// every filter change; that is the bug this map exists to prevent.
const edits = new Map();
const textOf = (c) => edits.get(c.n) ?? c.text;

// ── the VOD link ──────────────────────────────────────────────────────────
// Twitch accepts raw seconds ONLY with the `s` unit: ?t=5505s lands, ?t=5505
// silently opens at 0:00 with no error. YouTube accepts both. The two second
// back-off matches make_cards.py and lib/format.ts: Twitch snaps FORWARD to a
// keyframe, so landing exactly on the start loses the first word.
function vodLink(c) {
  if (c.link) return c.link;
  if (!c.vod) return null;
  const yt = c.vod.includes("youtube");
  const base = yt ? c.vod : c.vod.split("?")[0];
  const at = Math.max(0, (c.at || 0) - 2);
  return base + (yt ? "&t=" : "?t=") + at + "s";
}
// A YouTube link dies by pointing past the end of its own video, which is what
// happens when the stored id is a Short rather than the piece the audio came
// from. vodSeconds is 0 when the desk does not know the length, and not knowing
// keeps the link — hiding a working source costs the editor the card.
function pastEnd(c) {
  return (c.vodSeconds || 0) > 0 && (c.at || 0) >= c.vodSeconds;
}
function stamp(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  return h + ":" + String(m).padStart(2, "0") + ":" + String(s % 60).padStart(2, "0");
}
// The morning build checks each Twitch card's time against the stream audio
// (board/vodcheck.py, 18 Dec 2026: 17 of Sliggy's links opened three minutes
// early). atCheck is ok / moved / unconfirmed / unchecked; deckAt is the time
// the deck had before a move. A moved `at` already sits 2s before the first word
// (whisper's word times ran up to 2s late), so with vodLink's own 2s its link
// opens about 4s early: never on or after the first word. A time nobody heard
// is dimmed like a dead link.
function linkSure(c) {
  return c.alive === true && c.atCheck !== "unconfirmed" && c.atCheck !== "unchecked";
}
function linkTitle(c) {
  if (c.alive !== true) return "The desk could not confirm this source. Check the timestamp lands.";
  if (c.atCheck === "unconfirmed") return "The desk could not hear this quote at this time in the stream audio. Check the timestamp lands.";
  if (c.atCheck === "unchecked") return "The desk could not check this time against the stream audio. Check the timestamp lands.";
  if (c.atCheck === "moved") return "Opens a few seconds before the quote. The desk moved this time after checking the stream audio (the deck said " + stamp(c.deckAt) + ").";
  return "Opens 2s before the quote";
}

const STOP = /\\bACCUSATION\\b|\\bslur\\b|co-stream|voice unverified|UNVERIFIED SPEAKER|nothing in the audio proves|guest appearance|also in [a-z0-9_]+'s VOD|same audio/i;
const DECIDE = /STITCHED FROM|asks a question|crosses a speaker turn|is not in roster\\.json|does not resolve|SUBJECT ONLY IN THE LEAD-IN|NEEDS SETUP TO POST|NAME THE SUBJECT|OVER the 280|VOD time not confirmed/i;
// A held card's band is driven by the FLAG, never by the prose of its note.
// Deriving severity from wording is how the one genuinely unsafe card on the
// 9 Nov deck banded as a fact and vanished from the held filter.
const band = (c, n) => (c.voiceHold && STOP.test(n)) || STOP.test(n) ? "stop"
  : DECIDE.test(n) ? "decide" : "info";
const needsSetup = (c) => c.notes.some((n) => /NEEDS SETUP TO POST|NAME THE SUBJECT|SUBJECT ONLY IN THE LEAD-IN/i.test(n));
const isClean = (c) => !c.voiceHold && !c.notes.some((n) => band(c, n) !== "info");

function card(c) {
  const link = vodLink(c);
  const shots = (c.thumbs || []).map((t, i) =>
    `<button class="shot" data-lb="${c.n}:${i}" aria-label="Enlarge photo ${i + 1} of card ${c.n}">
       <img src="${t}" alt="" loading="lazy"></button>`).join("");
  // Free-licence photos (CC BY / BY-SA) must carry their credit wherever they
  // are used, so the credit sits on the card next to the photo it belongs to.
  const credits = (c.images || []).map((im, i) => im.credit
    ? `${i + 1}: ${im.source ? `<a href="${esc(im.source)}" target="_blank" rel="noopener">${esc(im.credit)}</a>` : esc(im.credit)}`
    : "").filter(Boolean).join(" · ");
  const notes = c.notes.map((n) =>
    `<li data-band="${band(c, n)}">${esc(n)}</li>`).join("");
  // One pill, not four. The shelf life and the character count were shown on
  // every card and acted on by nobody — the count because the editor can see
  // the quote is long, the shelf because "evergreen" never changed a decision.
  // A held card is the only thing worth interrupting for.
  const pills = [];
  if (c.voiceHold) pills.push(`<span class="pt-pill" data-tone="red" data-fill="true">Voice held</span>`);
  if (c.market && c.market.url) pills.push(`<a class="pt-pill" data-tone="blue" target="_blank" rel="noopener" href="${esc(c.market.url)}">${esc(c.market.title)}${c.market.price != null ? " · " + Math.round(c.market.price * 100) + "¢" : ""}</a>`);

  return `<article data-n="${c.n}" data-held="${c.voiceHold}">
    <div class="meta">
      <span class="idx tnum">${c.n}</span>
      <span class="who">${esc(c.speaker)}</span>
      ${c.office ? `<span class="sep">·</span><span>${esc(c.office)}</span>` : ""}
      ${c.date ? `<span class="sep">·</span><span class="tnum">${esc(c.date)}</span>` : ""}
      ${!link ? "" : pastEnd(c)
        ? `<span class="sep">·</span><span class="wrongsrc"
             title="The quote starts at ${stamp(c.at)} but this video is only ${stamp(c.vodSeconds)} long — the stored source is not the one the audio came from"
             >WRONG SOURCE ${stamp(c.at)} of ${stamp(c.vodSeconds)}</span>`
        : `<span class="sep">·</span><a href="${esc(link)}" target="_blank" rel="noopener"
             class="${linkSure(c) ? "" : "unchecked"}"
             title="${esc(linkTitle(c))}"
             >${c.link ? "Source" : "VOD"} ${stamp(c.at)}${linkSure(c) ? "" : " ?"}</a>`}
    </div>
    <div class="body">
      ${shots ? `<div class="shots">${shots}</div>` : ""}
      <p class="quote" data-q="${c.n}">${esc(textOf(c))}</p>
    </div>
    ${c.after && !c._afterAdded ? `<div class="after"><span class="alab">Next in the VOD · check the voice</span>
      <span>${esc(c.after)}</span>
      <button class="pt-btn pt-btn-ghost" data-after="${c.n}">Add to quote</button></div>` : ""}
    ${credits ? `<p class="credits">Photos ${credits}</p>` : ""}
    <div class="pills">${pills.join("")}</div>
    ${c.voiceHold ? `<div class="hold">Voice unverified — the desk could not prove this is
      ${esc(c.speaker)} speaking. Confirm against the VOD before posting.</div>` : ""}
    ${notes ? `<ul class="notes">${notes}</ul>` : ""}
    ${linkPanel(c)}
    <div class="acts">
      <button class="pt-btn pt-btn-primary" data-grab="${c.n}">Copy + images</button>
      <button class="pt-btn pt-btn-outline" data-edit="${c.n}">Edit</button>
      <button class="pt-btn pt-btn-ghost" data-copy="${c.n}">Text only</button>
      ${deskKey === "valorant" ? `<button class="pt-btn pt-btn-outline" data-link="${c.n}">${
        linkIn(textOf(c)) ? "New link" : "Add link"}</button>` : ""}
    </div>
  </article>`;
}

// ── Polymarket links (George, 13 Nov) ─────────────────────────────────────
// Click a card → the desk asks the "Quote Desk Links" connector which open
// market the quote is about → George confirms → the connector mints a BRAND-NEW
// polymarket.com/r/ link and the line goes under the quote, above the source.
// A link is never reused: asking again mints another. The page cannot reach
// PolyLinks itself (no other host, no keys in a page), hence the connector.
const LINKS = "Quote Desk Links";
const FALLBACK_CHOICES = [
  { kind: "roster", cta: "Predict roster moves:",
    destination: "https://polymarket.com/esports/valorant/props", label: "Roster moves (VALORANT props page)" },
  // @PolymarketVAL is a VALORANT account (George, 13 Nov): never CS2.
  { kind: "general", cta: "Trade on everything VALORANT:",
    destination: "https://polymarket.com/esports/valorant", label: "Everything VALORANT (VALORANT page)" },
];
const linkUI = new Map();      // card n -> {status, choices, pick, why, err}
const LINK_RE = /^.*(?:https?:\\/\\/)?(?:www\\.)?polymarket\\.com\\/r\\/\\S+.*$/m;
const linkIn = (t) => (String(t).match(/(?:https?:\\/\\/)?(?:www\\.)?polymarket\\.com\\/r\\/\\S+/) || [""])[0];
// George, 13 Nov: the line carries "polymarket.com/r/..." with no "https://".
const bare = (u) => String(u).replace(/^https?:\\/\\/(?:www\\.)?/, "");
function withoutLink(t) {
  return String(t).replace(LINK_RE, "").replace(/\\n{3,}/g, "\\n\\n").trim();
}
// The line goes after the quote and before the closing "[Source, date]" line,
// which is where George put it on two of his three examples.
function withLink(t, line) {
  const base = withoutLink(t);
  const i = base.lastIndexOf("\\n\\n[");
  return i >= 0 && !base.slice(i + 2).includes("\\n\\n")
    ? base.slice(0, i) + "\\n\\n" + line + base.slice(i)
    : base + "\\n\\n" + line;
}
const linkKey = (n) => "qd-link-" + DECK_DATE + "-" + n;
function rememberLink(n, text) { try { localStorage.setItem(linkKey(n), text); } catch {} }
function restoreLinks() {
  for (const c of DESKS.valorant.cards) {
    try {
      const t = localStorage.getItem(linkKey(c.n));
      // Links saved before the 13 Nov change still carry the scheme.
      if (t && !edits.has(c.n)) edits.set(c.n, t.replace(/https?:\\/\\/(?:www\\.)?(polymarket\\.com\\/r\\/)/g, "$1"));
    } catch {}
  }
}

function linkPanel(c) {
  const ui = linkUI.get(c.n);
  if (!ui || ui.status === "closed" || deskKey !== "valorant") return "";
  const head = linkIn(textOf(c))
    ? `This card already has ${esc(linkIn(textOf(c)).replace(/^https?:\\/\\//, ""))}. Make a brand-new link?`
    : "Make a new Polymarket link for this card?";
  if (ui.status === "loading") return `<div class="linkbox"><span class="lq">Finding the market…</span></div>`;
  if (ui.status === "minting") return `<div class="linkbox"><span class="lq">Making a new link…</span></div>`;
  const rows = (ui.choices || []).map((ch, i) => `<label>
      <input type="radio" name="lk-${c.n}" value="${i}" ${i === ui.pick ? "checked" : ""}>
      <span><span class="lcta">${esc(ch.cta)} <span style="color:var(--ink-4)">polymarket.com/r/…</span>${
        i === ui.suggested ? `<span class="ltag">Suggested</span>` : ""}</span>
      <span class="lsub">${esc(ch.label)}${ch.leading && ch.leading.length ? " · " + esc(ch.leading.join(", ")) : ""}</span>
      ${ch.tie ? `<span class="lsub">Ties to: “${esc(ch.tie.replace(/\\s+/g, " "))}”</span>` : ""}</span>
    </label>`).join("");
  return `<div class="linkbox" data-lbox="${c.n}">
    <span class="lq">${head}</span>
    ${ui.why ? `<span class="lwhy">${esc(ui.why)}</span>` : ""}
    ${ui.err ? `<span class="lerr">${esc(ui.err)}</span>` : ""}
    <div>${rows}</div>
    <div class="lrow">
      <button class="pt-btn pt-btn-primary" data-mint="${c.n}" ${ui.blocked ? "disabled" : ""}>Yes, make link</button>
      <button class="pt-btn pt-btn-ghost" data-unlink="${c.n}">Cancel</button>
    </div>
  </div>`;
}

let mcpNs, mcpTried = false;
async function linksApi() {
  if (!mcpTried) { mcpTried = true; try { mcpNs = await window.claude?.use?.("mcp"); } catch { mcpNs = null; } }
  return mcpNs;
}
// Each code has its own fix; one catch-all banner would hide it.
function linkError(e, writing) {
  const code = (e && e.code) || "upstream_error";
  const fix = {
    server_not_connected: `Add the "${LINKS}" connector in claude.ai Settings → Connectors, then try again.`,
    needs_reauth: `Reconnect "${LINKS}" in claude.ai Settings → Connectors.`,
    selection_required: `Choose which "${LINKS}" connector to use when claude.ai asks.`,
    not_in_manifest: `Links are turned off for this page. Allow "${LINKS}" in the page's Permissions menu.`,
    approval_required: `claude.ai needs your OK to use "${LINKS}". Click again and choose Allow.`,
    blocked_by_policy: `Your organisation blocks "${LINKS}".`,
    not_granted: "This view can't use connectors. Open the desk on claude.ai.",
    capability_disabled: "This view can't use connectors. Open the desk on claude.ai.",
  }[code];
  if (fix) return { msg: fix, blocked: code !== "approval_required" };
  if (code === "tool_error") {
    const txt = ((e.result && e.result.content) || []).map((b) => b.text || "").join(" ").trim();
    return { msg: "The link service said no: " + (txt || e.message || "unknown error") };
  }
  return { msg: writing
    ? "The link service did not answer, so the link may have been made anyway. Check PolyLinks before making another."
    : "The link service did not answer. Try again in a moment." };
}

async function openLink(n) {
  const c = CARDS.find((x) => x.n === n);
  const cur = linkUI.get(n);
  if (cur && (cur.status === "loading" || cur.status === "minting")) return;
  // The button toggles: a second click closes the panel, keeping the suggestions.
  if (cur && cur.status === "choose") { linkUI.set(n, { status: "closed", cached: cur.cached }); return render(); }
  if (cur && cur.cached) { linkUI.set(n, { ...cur.cached, status: "choose", cached: cur.cached }); return render(); }
  linkUI.set(n, { status: "loading" }); render();
  const api = await linksApi();
  let ui;
  if (!api) {
    ui = { status: "choose", choices: FALLBACK_CHOICES, pick: 1, blocked: true,
           err: "Links need claude.ai's connector access, which this view does not have." };
  } else {
    try {
      const res = await api.callTool(LINKS, "suggest_market", { text: withoutLink(textOf(c)) }, { cache: false });
      const p = res.payload || {};
      const choices = Array.isArray(p.choices) && p.choices.length ? p.choices : FALLBACK_CHOICES;
      const pick = Number.isInteger(p.pick) && choices[p.pick] ? p.pick : choices.length - 1;
      ui = { status: "choose", choices, pick, suggested: pick, why: p.why || "" };
    } catch (e) {
      const { msg, blocked } = linkError(e, false);
      ui = { status: "choose", choices: FALLBACK_CHOICES, pick: 1, err: msg, blocked };
    }
  }
  ui.cached = { choices: ui.choices, pick: ui.pick, suggested: ui.suggested, why: ui.why };
  linkUI.set(n, ui); render();
}

async function mintLink(n) {
  const c = CARDS.find((x) => x.n === n);
  const ui = linkUI.get(n);
  if (!ui || ui.status !== "choose") return;
  const box = document.querySelector(`[data-lbox="${n}"]`);
  const sel = box && box.querySelector("input[type=radio]:checked");
  const i = sel ? Number(sel.value) : ui.pick;
  const ch = ui.choices[i];
  if (!ch) return;
  linkUI.set(n, { ...ui, pick: i, status: "minting" }); render();
  const api = await linksApi();
  try {
    if (!api) throw { code: "not_granted" };
    const res = await api.callTool(LINKS, "mint_link", { destination: ch.destination }, { cache: false });
    const link = (res.payload || {}).short_link;
    if (!link) throw { code: "tool_error", message: "no link came back" };
    const text = withLink(textOf(c), ch.cta + " " + bare(link));
    edits.set(n, text); rememberLink(n, text);
    linkUI.set(n, { status: "closed", cached: ui.cached });   // suggestions kept for a re-mint
    render();
    toast("New link added: " + link.replace(/^https?:\\/\\//, ""));
  } catch (e) {
    const { msg, blocked } = linkError(e, true);
    linkUI.set(n, { ...ui, pick: i, status: "choose", err: msg, blocked });
    render();
  }
}

// Deck order by default (14 Nov): 22 of George's 41 posted picks sat in the
// desk's own top 10, against 16 under the speaker-interleaved fit sort.
// Since 8 Dec deck order also takes turns by streamer (takeTurns below), and
// each streamer keeps the deck's own order, which is what won on 14 Nov.
const state = { who: "", sort: "order", group: "none", size: 340, q: "" };

function visible() {
  const q = state.q.trim().toLowerCase();
  let out = CARDS.filter((c) => {
    if (state.who && c.speaker !== state.who) return false;
    if (q && !(textOf(c) + " " + c.speaker + " " + c.notes.join(" ")).toLowerCase().includes(q))
      return false;
    return true;
  });
  const by = { fit: (a, b) => b.fit - a.fit || a.n - b.n,
               order: (a, b) => a.n - b.n,
               chars: (a, b) => b.chars - a.chars };
  out = state.sort === "mix" ? interleave(out)
      : state.sort === "order" && deskKey === "valorant" ? takeTurns(out.sort(by.order))
      : out.sort(by[state.sort]);
  // A card whose speaker the desk could not confirm goes last, whatever the
  // sort says. It is not ready to post and it should not be the first thing on
  // the screen — but it is not deleted either, because the desk has been wrong
  // about these before and a card nobody sees cannot be corrected.
  return [...out.filter((c) => !c.voiceHold), ...out.filter((c) => c.voiceHold)];
}

// Sorting purely by score still clusters: fit is a coarse number, so ties fall
// in deck order and one streamer's run lands together at the top. Measured on
// the 9 November deck the top five were boaster, sideshow, sideshow, sideshow,
// tarik. Round-robin instead — each streamer's best card, then everyone's
// second best — with the streamers themselves ordered by their best card. The
// first screen is then one card from every voice the desk heard, which is what
// a mixed deck is for.
function interleave(rows) {
  const byWho = new Map();
  for (const c of rows) {
    if (!byWho.has(c.speaker)) byWho.set(c.speaker, []);
    byWho.get(c.speaker).push(c);
  }
  for (const list of byWho.values()) list.sort((a, b) => b.fit - a.fit || a.n - b.n);
  const order = [...byWho.values()].sort((a, b) => b[0].fit - a[0].fit);
  const out = [];
  for (let i = 0; ; i++) {
    let any = false;
    for (const list of order) if (list[i]) { out.push(list[i]); any = true; }
    if (!any) break;
  }
  return out;
}

// George, 8 Dec: one watch-party host had 47 of the deck's 61 cards, so the
// first four screens were one voice. He chose a deck that rotates through every
// streamer from the top with nothing dropped. Every streamer's first card, then
// every streamer's second, each streamer's cards in deck order and the
// streamers in the order of their best card. The worker ships the deck in this
// order too (standalone.rotate_by_streamer); doing it here as well covers the
// carried YouTube cards, and a rotated deck rotates to itself. A card the
// worker judged a voice doubt stays below every postable card, as the deck
// ships it; visible() then puts the held ones last. VALORANT only: the other
// tabs keep their own order.
function takeTurns(rows) {
  const turns = (list) => {
    const lanes = new Map();
    for (const c of list) {
      if (!lanes.has(c.speaker)) lanes.set(c.speaker, []);
      lanes.get(c.speaker).push(c);
    }
    const out = [];
    for (let i = 0; ; i++) {
      let any = false;
      for (const lane of lanes.values()) if (lane[i]) { out.push(lane[i]); any = true; }
      if (!any) break;
    }
    return out;
  };
  const doubt = (c) => c.standalone === "voice_doubt";
  return [...turns(rows.filter((c) => !doubt(c))), ...turns(rows.filter(doubt))];
}

function render() {
  const rows = visible();
  document.documentElement.style.setProperty("--col",
    state.size >= 99999 ? "100%" : state.size + "px");
  let html = "";
  if (!rows.length) html = `<div class="empty">Nothing matches</div>`;
  else if (state.group === "speaker") {
    const groups = new Map();
    for (const c of rows) {
      if (!groups.has(c.speaker)) groups.set(c.speaker, []);
      groups.get(c.speaker).push(c);
    }
    // Groups are ordered by their BEST card, not by size: sorting by fit and
    // then grouping by streamer is what buried every other voice under the one
    // with the most cards.
    const order = [...groups.entries()].sort((a, b) =>
      state.sort === "order" ? a[1][0].n - b[1][0].n
        : Math.max(...b[1].map((c) => c.fit)) - Math.max(...a[1].map((c) => c.fit)));
    for (const [who, cs] of order) {
      html += `<div class="pmb-col" style="margin-bottom:10px">
        <div class="groupbar"><span class="pt-subhead">${esc(who)}</span>
          <span class="pt-count tnum">${cs.length}</span></div>
        <div class="grid">${cs.map(card).join("")}</div></div>`;
    }
  } else {
    html = `<div class="pmb-col"><div class="grid">${rows.map(card).join("")}</div></div>`;
  }
  $("#deck").innerHTML = html;
  $("#count").textContent = rows.length + " of " + CARDS.length;
}

function tallies() {
  const streamers = new Set(CARDS.map((c) => c.speaker)).size;
  const clean = CARDS.filter(isClean).length;
  const held = CARDS.filter((c) => c.voiceHold).length;
  const setup = CARDS.filter(needsSetup).length;
  const vods = CARDS.filter((c) => c.alive === true).length;
  $("#t-cards").textContent = CARDS.length;
  $("#t-streamers").textContent = streamers;
  $("#t-vod").textContent = vods;
  $("#t-vod-label").textContent = deskKey === "valorant" ? "vods live" : "sources live";
  $("#t-streamers-label").textContent = deskKey === "valorant" ? "streamers" : "speakers";
  $("#brandline").textContent = DESKS[deskKey].label + " desk";
  $("#desknav").innerHTML = `<div class="navcap">Desk</div>` + Object.entries(DESKS).map(([k, d]) =>
    `<button class="pt-sidenav-item" data-desk="${k}" data-active="${k === deskKey}" ${d.cards.length ? "" : "disabled"}>${esc(d.label)}`
    + `<span class="pt-sidenav-badge tnum">${d.cards.length}</span></button>`).join("");

  // The left rail is the speaker list now. It answers the question this page is
  // actually opened to answer — "what did <person> say today" — which Ready and
  // Held never did.
  const counts = new Map();
  for (const c of CARDS) counts.set(c.speaker, (counts.get(c.speaker) || 0) + 1);
  const rows = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  $("#sidenav").innerHTML = `<div class="navcap">Speakers</div>`
    + `<button class="pt-sidenav-item" data-who="" data-active="true">All`
    + `<span class="pt-sidenav-badge tnum">${CARDS.length}</span></button>`
    + rows.map(([who, n]) =>
        `<button class="pt-sidenav-item" data-who="${esc(who)}" data-active="false">${esc(who)}`
        + `<span class="pt-sidenav-badge tnum">${n}</span></button>`).join("");
  // The deck's own date, not the first card's VOD date — they differ whenever a
  // card comes off last night's stream, which most of them do.
  $("#eyebrow").textContent = DESKS[deskKey].label + " · " + DECK_DATE;
  $("#foot-date").textContent = DECK_DATE;
}

// ── segmented bars ────────────────────────────────────────────────────────
for (const bar of ["sort", "group", "notes", "size"]) {
  $("#" + bar).addEventListener("click", (e) => {
    const b = e.target.closest(".pt-seg");
    if (!b) return;
    for (const x of $("#" + bar).querySelectorAll(".pt-seg"))
      x.setAttribute("aria-pressed", String(x === b));
    if (bar === "notes") document.body.dataset.notes = b.dataset.v;
    else if (bar === "size") { state.size = Number(b.dataset.v); render(); }
    else { state[bar] = b.dataset.v; render(); }
  });
}
$("#q").addEventListener("input", (e) => { state.q = e.target.value; render(); });
function openDesk(key) {
  if (!DESKS[key] || !DESKS[key].cards.length) return;
  deskKey = key; CARDS = DESKS[key].cards; state.who = "";
  try { history.replaceState(null, "", "#" + key); } catch {}
  tallies(); render(); window.scrollTo({ top: 0 });
}
$("#desknav").addEventListener("click", (e) => {
  const b = e.target.closest("[data-desk]");
  if (b && !b.disabled) openDesk(b.dataset.desk);
});
$("#sidenav").addEventListener("click", (e) => {
  const b = e.target.closest("[data-who]");
  if (!b) return;
  state.who = b.dataset.who;
  for (const x of $("#sidenav").querySelectorAll("[data-who]"))
    x.dataset.active = String(x === b);
  render();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

let toastT;
function toast(msg) {
  const t = $("#toast");
  t.textContent = msg; t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, 2200);
}

async function copyText(n) {
  const c = CARDS.find((x) => x.n === n);
  const live = document.querySelector(`.quote[data-q="${n}"]`);
  const text = live ? live.textContent : textOf(c);
  edits.set(n, text);
  try { await navigator.clipboard.writeText(text); return true; }
  catch {
    if (live) { const r = document.createRange(); r.selectNodeContents(live);
      const s = getSelection(); s.removeAllRanges(); s.addRange(r); }
    return false;
  }
}

// One button does both halves of the job. The capability is resolved lazily and
// may be null (an older viewer, a declined permission) — then the text still
// goes to the clipboard and the page says the images could not be saved,
// rather than the whole button failing.
let dl = null, dlTried = false;
async function downloads() {
  if (!dlTried) { dlTried = true; try { dl = await window.claude?.use?.("downloads"); } catch { dl = null; } }
  return dl;
}
// Both photos as two plain JPGs from one click (George, 10 Nov: the zip read as
// "only one image downloads").
//
// downloads.save() puts up a confirmation per call and allows one undecided
// prompt at a time, so the saves run one after another: photo 1's prompt, then
// photo 2's. A "rate_limited" answer means the first prompt was still closing;
// wait a moment and ask again.
const blobCache = new Map();
// Since 22 Nov 2026 the photos travel in packs (img/p1122-00.jpg ...): each card
// photo is the bytes [offset, offset + bytes) of its pack, cut out here unchanged.
// A pack whose size is not the one this page was built with is refused ("stale"):
// until every morning publish has landed it can still be an older pack.
const packCache = new Map();
function packBlob(im) {
  if (!packCache.has(im.path)) {
    const p = fetch(im.path, { cache: "no-store" }).then((r) => (r.ok ? r.blob() : null))
      .then((b) => (b && im.pack && b.size !== im.pack ? "stale" : b)).catch(() => null);
    packCache.set(im.path, p);
    p.then((b) => { if (!b || b === "stale") packCache.delete(im.path); });
  }
  return packCache.get(im.path);
}
function photoBlob(im) {
  if (im.offset != null) {
    return packBlob(im).then((b) => (b && b !== "stale"
      ? b.slice(im.offset, im.offset + im.bytes, "image/jpeg") : b));
  }
  // An older page whose photos are one file each.
  return fetch(im.path, { cache: "no-store" }).then((r) => (r.ok ? r.blob() : null))
    .then((b) => (b && im.bytes && b.size !== im.bytes ? "stale" : b)).catch(() => null);
}
function prefetch(c) {
  if (blobCache.has(c.n)) return blobCache.get(c.n);
  // Refusals are not cached: a later click retries.
  const p = Promise.all((c.images || []).map(photoBlob));
  blobCache.set(c.n, p);
  p.then((bs) => { if (bs.some((b) => !b || b === "stale")) blobCache.delete(c.n); });
  return p;
}

async function grab(n, btn) {
  const c = CARDS.find((x) => x.n === n);
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Working";
  const [copied, blobs] = await Promise.all([copyText(n), prefetch(c)]);
  const good = blobs.map((b, i) => ({ b, i })).filter((x) => x.b && x.b !== "stale");
  const stale = blobs.some((b) => b === "stale");
  const d = await downloads();
  let result = "";
  if (!(c.images || []).length) result = "no images on this card";
  else if (!d) result = "images need the download permission";
  else if (!good.length) result = stale ? "photos still updating, try again in a few minutes" : "images could not be fetched";
  else {
    let saved = 0, why = "";
    for (const { b, i } of good) {
      const filename = `${c.speaker}-${c.n}-photo-${i + 1}.jpg`;
      btn.textContent = `Saving ${saved + 1} of ${good.length}`;
      let done = false;
      for (let attempt = 0; attempt < 4 && !done; attempt++) {
        try {
          await d.save({ filename, data: b });
          saved++; done = true;
        } catch (e) {
          const code = (e && e.code) || "error";
          if (code === "rate_limited") { await new Promise((r) => setTimeout(r, 700)); continue; }
          why = code === "declined" ? "declined" : code;
          break;
        }
      }
      if (!done) break;
    }
    result = saved === good.length
      ? `${saved} image${saved === 1 ? "" : "s"} saved` + (good.length < c.images.length ? ` of ${c.images.length}` : "")
      : `${saved} of ${good.length} images saved` + (why ? ` (${why})` : "");
  }
  btn.disabled = false; btn.textContent = label;
  toast([copied ? "text copied" : "text selected — press copy", result].join(" · "));
}

document.addEventListener("click", async (e) => {
  // George added the speaker's next line by hand on 13 of 41 posts (2-13 Nov).
  // This puts it inside the closing quote mark, as its own line; Edit trims it.
  const afterBtn = e.target.closest("button[data-after]");
  if (afterBtn) {
    const n = Number(afterBtn.dataset.after);
    const c = CARDS.find((x) => x.n === n);
    const t = textOf(c);
    const close = Math.max(t.lastIndexOf('"'), t.lastIndexOf("\u201d"));
    if (!c || !c.after || close <= t.search(/["\u201c]/)) return toast("Could not find the end of the quote");
    const added = t.slice(0, close).replace(/\\s+$/, "") + "\\n\\n" + c.after + t.slice(close);
    edits.set(n, added);
    c._afterAdded = true;
    render();
    return toast("Added. Use Edit to trim it");
  }
  const linkBtn = e.target.closest("button[data-link]");
  if (linkBtn) return openLink(Number(linkBtn.dataset.link));
  const mintBtn = e.target.closest("button[data-mint]");
  if (mintBtn) return mintLink(Number(mintBtn.dataset.mint));
  const unlinkBtn = e.target.closest("button[data-unlink]");
  if (unlinkBtn) {
    const n = Number(unlinkBtn.dataset.unlink), ui = linkUI.get(n);
    linkUI.set(n, { status: "closed", cached: ui && ui.cached });
    return render();
  }
  const radio = e.target.closest('input[type=radio][name^="lk-"]');
  if (radio) { const ui = linkUI.get(Number(radio.name.slice(3))); if (ui) ui.pick = Number(radio.value); return; }

  const grabBtn = e.target.closest("button[data-grab]");
  if (grabBtn) return grab(Number(grabBtn.dataset.grab), grabBtn);

  const copyBtn = e.target.closest("button[data-copy]");
  if (copyBtn) {
    const ok = await copyText(Number(copyBtn.dataset.copy));
    return toast(ok ? "Text copied" : "Selected — press copy");
  }

  const editBtn = e.target.closest("button[data-edit]");
  if (editBtn) {
    const n = Number(editBtn.dataset.edit);
    const q = document.querySelector(`.quote[data-q="${n}"]`);
    if (!q) return;
    const on = q.getAttribute("contenteditable") === "true";
    if (on) { edits.set(n, q.textContent); q.removeAttribute("contenteditable");
      editBtn.textContent = "Edit"; toast("Edit saved for this session"); }
    else { q.setAttribute("contenteditable", "true"); q.focus();
      editBtn.textContent = "Done"; }
    return;
  }

  const shot = e.target.closest("button[data-lb]");
  if (shot) {
    const [n, i] = shot.dataset.lb.split(":").map(Number);
    const c = CARDS.find((x) => x.n === n);
    $("#lb").innerHTML = `<div><img src="${c.thumbs[i]}" alt="">
      <p>Card ${n} · ${esc(c.speaker)} · tap to close</p></div>`;
    $("#lb").hidden = false; $("#lb").focus();
    return;
  }
  if (e.target.closest("#lb")) $("#lb").hidden = true;
});
document.addEventListener("keydown", (e) => { if (e.key === "Escape") $("#lb").hidden = true; });

// Theme: the board's own key, so the two apps agree if they ever sit together.
$("#theme").addEventListener("click", () => {
  const now = document.documentElement.dataset.theme;
  const next = now === "dark" ? "light" : now === "light" ? "dark"
    : (matchMedia("(prefers-color-scheme: dark)").matches ? "light" : "dark");
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("pt-theme", next); } catch {}
});
try {
  const t = localStorage.getItem("pt-theme");
  if (t === "dark" || t === "light") document.documentElement.dataset.theme = t;
} catch {}

document.body.dataset.notes = "off";
restoreLinks();
const wanted = (location.hash || "").slice(1);
if (DESKS[wanted] && DESKS[wanted].cards.length) { deskKey = wanted; CARDS = DESKS[wanted].cards; }
tallies();
render();
// The viewer can hand the page its #hash after the first paint.
window.addEventListener("hashchange", () => {
  const k = (location.hash || "").slice(1);
  if (k !== deskKey) openDesk(k);
});
</script>
"""


def build() -> None:
    cards = json.loads(DATA.read_text())
    # George, 13 Nov: VALORANT only. The News, NBA, NFL, Football and Tennis
    # tabs are no longer updated, so they are not on the page. Their data is
    # still on disk (politics-data.json, static-desks.json); set
    # QUOTE_DESK_ALL_TABS=1 to bring them back.
    desks = {"valorant": {"label": "VALORANT", "cards": cards}}
    if os.environ.get("QUOTE_DESK_ALL_TABS") == "1":
        pol_path = SP / "politics-data.json"
        politics = json.loads(pol_path.read_text()) if pol_path.exists() else []
        desks["politics"] = {"label": "News", "cards": politics}
        static_path = SP / "static-desks.json"
        if static_path.exists():
            for desk in json.loads(static_path.read_text()):
                desks[desk["key"]] = {"label": desk["label"], "cards": desk["cards"]}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    deck_date = DECK_DATE
    page = HEAD + BODY.replace("__DATA__", json.dumps(desks, separators=(",", ":"))) \
                      .replace("__DECKDATE__", deck_date) \
                      .replace("__BUILT__", deck_date)
    OUT.write_text(page)
    skeleton = ('<!doctype html><html><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1, '
                'viewport-fit=cover"><style>:root{color-scheme:light}body{margin:0}'
                'img{max-width:100%}[hidden]{display:none!important}</style></head><body>'
                + page + "</body></html>")
    PREVIEW.write_text(skeleton)
    mb = len(page) / 1024 / 1024
    print(f"{OUT}  {mb:.2f} MB  (" + ", ".join(f"{len(d['cards'])} {d['label']}" for d in desks.values()) + ")")
    if mb > 15:
        print("  WARNING: close to the 16MB artifact limit")


if __name__ == "__main__":
    build()
