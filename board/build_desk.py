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

/* ── used cards, folded groups, new-since labels (George, 20 Dec 2026) ── */
.tally button{font:inherit;letter-spacing:inherit;text-transform:inherit;color:inherit;background:none;
  border:0;padding:0;cursor:pointer}
.tally button:hover b{color:var(--pm-blue-text)}
.notice{margin:0 0 12px;padding:10px 12px;border:1px solid var(--status-pending);
  background:var(--status-pending-bg);color:var(--warn-ink);border-radius:8px;font-size:12px;
  font-weight:600;line-height:1.45}
.notice[hidden]{display:none}
details.fold{margin-top:10px}
details.fold>summary{list-style:none;cursor:pointer;display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;
  padding:11px 14px;border:1px solid var(--paper-edge);border-radius:8px;background:var(--surface-card)}
details.fold>summary::-webkit-details-marker{display:none}
details.fold>summary::before{content:"▸";color:var(--ink-3);font-size:11px;
  transition:transform 140ms var(--ease-out)}
details.fold[open]>summary::before{transform:rotate(90deg)}
details.fold>summary:hover{border-color:var(--pm-blue)}
details.fold .why{font-size:11.5px;color:var(--ink-3);font-weight:500}
details.fold>.pmb-col{margin-top:8px}
.usedwhen{font-size:10px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--status-active)}
article[data-used="true"]{border-style:dashed}
article[data-used="true"] .quote{color:var(--ink-3)}
.pt-pill[data-tone="new"]{--pill:var(--status-paused)}
#toast{display:flex;align-items:center;gap:12px}
#toast button{font:inherit;letter-spacing:inherit;text-transform:inherit;color:inherit;background:transparent;
  border:1px solid currentColor;border-radius:999px;padding:5px 12px;cursor:pointer}

/* ── the cloud desk's one status line (21 Dec 2026) ── */
.cloudline{margin:10px 0 0;font-size:11.5px;font-weight:500;line-height:1.45;color:var(--ink-3)}
.cloudline[hidden]{display:none}
.cloudbar{display:flex;flex-wrap:wrap;align-items:center;column-gap:10px}
.cloudbar .pt-btn{margin-top:10px;min-height:30px;padding:6px 10px}
.cloudbar .pt-btn[hidden]{display:none}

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
          <li id="t-used-li"><button type="button" id="t-used-btn" aria-controls="used"><b class="tnum" id="t-used">0</b> used</button></li>
        </ul>
        <div class="cloudbar"><p class="cloudline" id="cloudline" role="status" hidden></p><button type="button" class="pt-btn pt-btn-outline" id="cloudask" hidden>Load newest cards</button></div>
      </div>
    </div>

    <div class="bars">
      <input type="search" class="pt-input" id="q" placeholder="Find a word, a name, a note" aria-label="Find">
      <div class="pt-segbar" role="group" aria-label="Sort" id="sort">
        <button class="pt-seg" data-v="best" aria-pressed="true">Best</button>
        <button class="pt-seg" data-v="order" aria-pressed="false">Deck order</button>
        <button class="pt-seg" data-v="mix" aria-pressed="false">Fit mixed</button>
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

    <p class="notice" id="usednote" hidden></p>
    <div id="deck"></div>
    <div id="used"></div>
  </main>
</div>

<div id="lb" hidden role="dialog" aria-modal="true" aria-label="Card photo" tabindex="-1"></div>
<div id="toast" hidden></div>

<script>
const DESKS = __DATA__;
let deskKey = "valorant";
let CARDS = DESKS.valorant.cards;
let DECK_DATE = "__DECKDATE__";
// The build these cards came from (docs/cloud-desk.md): {build_id, date, fingerprint, built_at,
// made_at}. deskBuild is the one on the page now: the cloud check below can swap in a newer build,
// and then cloudId names it.
const BUILD = __BUILD__;
let deskBuild = BUILD, cloudId = null;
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

function card(c, u) {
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
  if (c.added && !u) pills.push(`<span class="pt-pill" data-tone="new">New since ${esc(c.added)}</span>`);
  if (c.market && c.market.url) pills.push(`<a class="pt-pill" data-tone="blue" target="_blank" rel="noopener" href="${esc(c.market.url)}">${esc(c.market.title)}${c.market.price != null ? " · " + Math.round(c.market.price * 100) + "¢" : ""}</a>`);

  return `<article data-n="${c.n}" data-held="${c.voiceHold}" data-used="${!!u}">
    <div class="meta">
      <span class="idx tnum">${c.n}</span>
      <span class="who">${esc(c.speaker)}</span>
      ${u ? `<span class="sep">·</span><span class="usedwhen">${esc(usedLabel(u, c))}</span>` : ""}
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
      ${deskKey !== "valorant" || !c.key ? ""
        : u ? `<button class="pt-btn pt-btn-outline" data-back="${esc(c.key)}">Move back</button>`
        : `<button class="pt-btn pt-btn-ghost" data-mark="${c.n}">Mark used</button>`}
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
// ...and by card since the cloud desk (21 Dec 2026): a build swapped in from the cloud can number
// the same card differently, so it reads and writes only this one, the deck's day plus the card key.
const cardLinkKey = (c) => "qd-link-" + (deskBuild.date || DECK_DATE) + "-k-" + c.key;
function rememberLink(n, text) {
  try {
    if (!cloudId) localStorage.setItem(linkKey(n), text);
    const c = DESKS.valorant.cards.find((x) => x.n === n);
    if (c && c.key) localStorage.setItem(cardLinkKey(c), text);
  } catch {}
}
function restoreLinks(byNumber = true) {
  for (const c of DESKS.valorant.cards) {
    try {
      const t = (c.key && localStorage.getItem(cardLinkKey(c))) || (byNumber ? localStorage.getItem(linkKey(c.n)) : null);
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

// Resolved once, and every caller waits for that one answer: the cloud check asks on load, so a
// link clicked meanwhile must not read "no connector" before the answer is in. It can be null.
let mcpAsk = null;
function linksApi() {
  if (!mcpAsk) mcpAsk = Promise.resolve().then(() => window.claude?.use?.("mcp")).then((ns) => ns || null, () => null);
  return mcpAsk;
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

// ── order ─────────────────────────────────────────────────────────────────
// "Best" is the default since 20 Dec 2026. George: day-old quotes sat high on the desk, and one
// streamer had 95 of 115 cards. Measured against his 191 @PolymarketVAL quote posts of
// 14 Nov-20 Dec (182 matched to a card), the deck's own order is still the best ranking the page
// can see: 90 of his picks sat in its top 10, the same as the order the desk showed, and a fitted
// model of subject, length and shelf life added nothing that held up week to week. What did not
// hold up was the rest of the page: carried YouTube cards took turns with today's streamers, so
// 36 of them landed in a day's top 20 (25 in the 13-19 Dec decks alone), and he posted carried
// cards at under half the rate of today's. So:
//   - today's cards first; carried cards in an "Earlier days" group under them, closed unless the
//     day is a quiet one (QUIET)
//   - stands alone, then needs setup, then voice doubt; held cards last (he posted no voice doubt
//     or held card in five weeks, and 7.3% of standalone cards against 1.7% needing setup)
//   - within that, a card the deck says lasts hours or days goes after the rest (0 of 925 posted)
//   - then the deck's own order (pos: a top-up's new card sits after the card the rebuilt deck
//     ranks above it)
//   - at most 10 cards per streamer in the list (about one in four of the top 40); the rest wait
//     in a closed "More from <streamer>" group, nothing dropped. 154 of his 182 picks sat in this
//     order's top 40, against 148 in the old one; 19 would have been inside a closed group.
// A streamer picked on the left, a search, or "By streamer" shows every card in the same order.
const CAP = 10;
// George, 26 Dec 2026: "what happened to the rest of the quotes being added like they usually are as an
// option? ... why are there only 8 quotes?" With fewer new cards than this, Earlier days stands open.
const QUIET = 25;
const state = { who: "", sort: "best", group: "none", size: 340, q: "" };
const tier = (c) => (c.voiceHold ? 3 : c.standalone === "stands_alone" ? 0 : c.standalone === "voice_doubt" ? 2 : 1);
const soon = (c) => (c.shelf === "days" || c.shelf === "hours" ? 1 : 0);
const isCarried = (c) => !!c.carried || (c.notes || []).some((n) => /^(YouTube card|Top-up card|Card) kept from/.test(String(n)));
const rank = (a, b) => tier(a) - tier(b) || soon(a) - soon(b) || (a.pos ?? a.n) - (b.pos ?? b.n) || a.n - b.n;

function bestOrder(rows, folded) {
  const today = rows.filter((c) => !isCarried(c) && !c.voiceHold).sort(rank);
  const earlier = rows.filter((c) => isCarried(c) && !c.voiceHold).sort(rank);
  const held = rows.filter((c) => c.voiceHold).sort(rank);
  if (!folded) return { main: [...today, ...earlier, ...held], folds: [] };
  const main = [], over = new Map(), count = new Map();
  for (const c of today) {
    const k = count.get(c.speaker) || 0;
    if (k < CAP) { main.push(c); count.set(c.speaker, k + 1); continue; }
    if (!over.has(c.speaker)) over.set(c.speaker, []);
    over.get(c.speaker).push(c);
  }
  // Groups in the order of their best waiting card, which is the order they filled up.
  const folds = [...over.entries()].map(([who, cs]) => ({ id: "more:" + who, title: "More from " + who,
    why: `${who} has more than ${CAP} cards today; these are the rest, best first`, cards: cs }));
  const quiet = CARDS.filter((c) => !isCarried(c) && !c.voiceHold).length < QUIET;
  if (earlier.length) folds.push({ id: "earlier", title: "Earlier days", open: quiet,
    why: "Quotes from the last 7 days that you have not used yet, best first", cards: earlier });
  if (held.length) folds.push({ id: "held", title: "Voice held",
    why: "The desk could not prove who is speaking. Check the VOD before posting", cards: held });
  return { main, folds };
}

function view(usedNow) {
  const q = state.q.trim().toLowerCase();
  let out = CARDS.filter((c) => {
    if (usedNow.get(c.n)) return false;
    if (state.who && c.speaker !== state.who) return false;
    if (q && !(textOf(c) + " " + c.speaker + " " + c.notes.join(" ")).toLowerCase().includes(q))
      return false;
    return true;
  });
  const sort = state.sort === "best" && deskKey !== "valorant" ? "order" : state.sort;
  if (sort === "best") return bestOrder(out, !state.who && !q && state.group !== "speaker");
  const by = { fit: (a, b) => b.fit - a.fit || a.n - b.n,
               order: (a, b) => a.n - b.n,
               chars: (a, b) => b.chars - a.chars };
  out = sort === "mix" ? interleave(out)
      : sort === "order" && deskKey === "valorant" ? takeTurns(out.sort(by.order))
      : out.sort(by[sort]);
  // A card whose speaker the desk could not confirm goes last, whatever the
  // sort says. It is not ready to post and it should not be the first thing on
  // the screen — but it is not deleted either, because the desk has been wrong
  // about these before and a card nobody sees cannot be corrected.
  return { main: [...out.filter((c) => !c.voiceHold), ...out.filter((c) => c.voiceHold)], folds: [] };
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

// "Deck order" (George, 8 Dec): every streamer's first card, then every streamer's second, each
// streamer's cards in deck order and the streamers in the order of their best card. A card the
// worker judged a voice doubt stays below every postable card; view() then puts the held ones
// last. VALORANT only: the other tabs keep their own order.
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

// A group stays as he left it across re-renders (a copy re-renders the page).
const openFolds = new Set(), shutFolds = new Set();
document.addEventListener("toggle", (e) => {
  const d = e.target;
  if (!(d instanceof HTMLDetailsElement) || !d.classList.contains("fold")) return;
  const [to, from] = d.open ? [openFolds, shutFolds] : [shutFolds, openFolds];
  to.add(d.dataset.fold); from.delete(d.dataset.fold);
}, true);
function fold(f, inner) {
  const open = openFolds.has(f.id) || (f.open && !shutFolds.has(f.id));
  return `<details class="fold" data-fold="${esc(f.id)}" ${open ? "open" : ""}>
    <summary><span class="pt-subhead">${esc(f.title)}</span><span class="pt-count tnum">${f.count ?? f.cards.length}</span>
      <span class="why">${esc(f.why)}</span></summary>
    <div class="pmb-col"><div class="grid">${inner ?? f.cards.map((c) => card(c)).join("")}</div></div></details>`;
}

function render() {
  const editing = [...document.querySelectorAll('.quote[contenteditable="true"]')].map((q) => {
    edits.set(Number(q.dataset.q), q.textContent);
    return q.dataset.q;
  });
  const usedNow = new Map(CARDS.map((c) => [c.n, usedOf(c)]));
  const v = view(usedNow);
  const shown = v.main.length + v.folds.reduce((n, f) => n + f.cards.length, 0);
  document.documentElement.style.setProperty("--col",
    state.size >= 99999 ? "100%" : state.size + "px");
  let html = "";
  if (!shown) html = `<div class="empty">Nothing matches</div>`;
  else if (state.group === "speaker") {
    const rows = [...v.main, ...v.folds.flatMap((f) => f.cards)];
    const groups = new Map();
    for (const c of rows) {
      if (!groups.has(c.speaker)) groups.set(c.speaker, []);
      groups.get(c.speaker).push(c);
    }
    // Groups are ordered by their BEST card, not by size: sorting by fit and
    // then grouping by streamer is what buried every other voice under the one
    // with the most cards.
    const order = [...groups.entries()].sort((a, b) =>
      state.sort === "order" || state.sort === "best" ? rows.indexOf(a[1][0]) - rows.indexOf(b[1][0])
        : Math.max(...b[1].map((c) => c.fit)) - Math.max(...a[1].map((c) => c.fit)));
    for (const [who, cs] of order) {
      html += `<div class="pmb-col" style="margin-bottom:10px">
        <div class="groupbar"><span class="pt-subhead">${esc(who)}</span>
          <span class="pt-count tnum">${cs.length}</span></div>
        <div class="grid">${cs.map((c) => card(c)).join("")}</div></div>`;
    }
  } else {
    if (v.main.length) html += `<div class="pmb-col"><div class="grid">${v.main.map((c) => card(c)).join("")}</div></div>`;
    for (const f of v.folds) html += fold(f);
  }
  $("#deck").innerHTML = html;
  renderUsed(usedNow);
  for (const n of editing) {
    const q = document.querySelector(`.quote[data-q="${n}"]`);
    const b = document.querySelector(`button[data-edit="${n}"]`);
    if (q) q.setAttribute("contenteditable", "true");
    if (b) b.textContent = "Done";
  }
  $("#count").textContent = shown + " of " + CARDS.length;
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
  sidenav();
  // The deck's own date, not the first card's VOD date — they differ whenever a
  // card comes off last night's stream, which most of them do.
  $("#eyebrow").textContent = DESKS[deskKey].label + " · " + DECK_DATE;
  $("#foot-date").textContent = DECK_DATE;
}

// The speaker list counts the cards still on the desk (used ones are in Used).
function sidenav() {
  const left = CARDS.filter((c) => !usedOf(c));
  const counts = new Map();
  for (const c of left) counts.set(c.speaker, (counts.get(c.speaker) || 0) + 1);
  if (state.who && !counts.has(state.who)) counts.set(state.who, 0);
  const rows = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
  $("#sidenav").innerHTML = `<div class="navcap">Speakers</div>`
    + `<button class="pt-sidenav-item" data-who="" data-active="${!state.who}">All`
    + `<span class="pt-sidenav-badge tnum">${left.length}</span></button>`
    + rows.map(([who, n]) =>
        `<button class="pt-sidenav-item" data-who="${esc(who)}" data-active="${who === state.who}">${esc(who)}`
        + `<span class="pt-sidenav-badge tnum">${n}</span></button>`).join("");
}


// ── used cards (George, 20 Dec 2026) ──────────────────────────────────────
// "after I've clicked on it, it then just gets moved to like a separate section where like we
// already know permanently, okay, I've used this one". Either copy button, or Mark used, moves a
// card into Used (newest first, closed by default), with Undo for ten seconds; Move back puts it
// on the desk again. The marks are in the page's shared database, one document per card under
// used/, so every Mac sees them. A card is known by its source video and quoted words
// (refresh.py card_key), so the same quote on a later morning is still used, and so is a later
// card that cuts the same stretch of the same video again (SAME_PASSAGE of its three-word runs).
// A view with no database keeps the marks in this browser, says so, and hands them to the shared
// list the next time the desk opens where it works.
const USED_LOCAL = "qd-used-v1";
const SAME_PASSAGE = 0.6;
const USED_SHOWN = 120;
const used = new Map();       // key -> {key, src, state: "used" | "back", usedAt, how, text, orig, speaker, deck, link}
const usedTri = new Map();    // key -> the used quote's three-word runs
const cardTri = new Map();    // card n -> the same for a card on this page
let usedDb = null, usedMode = "loading", usedTimer = null, usedSynced = false;

function qwords(t) {
  const s = String(t || "").replace(/\\u2019/g, "'");
  const m = s.match(/["\\u201c]([\\s\\S]+)["\\u201d]/);
  const i = s.indexOf("\\n");
  const body = m ? m[1] : (i >= 0 ? s.slice(i + 1) : s);
  return body.toLowerCase().match(/[a-z0-9']+/g) || [];
}
function tri(w) {
  const out = new Set();
  for (let i = 0; i + 2 < w.length; i++) out.add(w[i] + " " + w[i + 1] + " " + w[i + 2]);
  return out;
}
// The mark that covers card c, or null. Its own document decides when it has one ("back" keeps it
// on the desk even beside a used re-cut); otherwise a used passage from the same video does.
function usedOf(c) {
  if (deskKey !== "valorant" || !c || !c.key) return null;
  const own = used.get(c.key);
  if (own) return own.state === "used" ? own : null;
  if (!cardTri.has(c.n)) cardTri.set(c.n, tri(qwords(c.text)));
  const mine = cardTri.get(c.n);
  if (!mine.size || !c.src) return null;
  for (const [k, d] of used) {
    if (d.state !== "used" || d.src !== c.src) continue;
    const theirs = usedTri.get(k);
    if (!theirs || !theirs.size) continue;
    let both = 0;
    for (const g of mine) if (theirs.has(g)) both++;
    if (both / Math.min(mine.size, theirs.size) >= SAME_PASSAGE) return d;
  }
  return null;
}
function when(iso) {
  const d = new Date(iso);
  return isNaN(d) ? "" : d.toLocaleString("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
const HOW = { copy: "text copied", grab: "copied with images", manual: "marked used", post: "posted" };
function usedLabel(u, c) {
  return "Used " + when(u.usedAt) + (c && u.key !== c.key ? " · same passage" : "") + (HOW[u.how] ? " · " + HOW[u.how] : "");
}

function remember(key, doc) {
  if (doc) { used.set(key, doc); usedTri.set(key, tri(qwords(doc.orig || doc.text))); }
  else { used.delete(key); usedTri.delete(key); }
}
function readLocal() {
  try { const o = JSON.parse(localStorage.getItem(USED_LOCAL) || "{}"); return o && typeof o === "object" ? o : {}; }
  catch { return {}; }
}
function writeLocal(o) { try { localStorage.setItem(USED_LOCAL, JSON.stringify(o)); } catch {} }
function keepLocal(key, doc) {
  const o = readLocal();
  o[key] = doc || { key, state: "back", usedAt: new Date().toISOString() };
  writeLocal(o);
}
function note(msg) { const n = $("#usednote"); n.textContent = msg || ""; n.hidden = !msg; }
function dbProblem(e) {
  const code = (e && e.code) || "unavailable";
  if (code === "quota_exceeded") return "The shared used list is full, so new marks stay in this browser.";
  if (code === "not_granted" || code === "capability_disabled" || code === "capability_removed")
    return "This view has no shared storage, so used marks stay in this browser. Open the desk on claude.ai to share them.";
  return "Used marks could not reach the shared list (" + code + "). New marks stay in this browser and are saved there next time.";
}
function goLocal(msg) {
  usedMode = "local";
  clearTimeout(usedTimer);
  for (const [k, d] of Object.entries(readLocal())) if (d && d.key === k) remember(k, d);
  note(msg);
  sidenav(); render();
}

// One write at a time per document, and only on a click.
const writing = new Map();
function save(key, doc) {
  remember(key, doc);
  if (usedMode === "local" || !usedDb) { keepLocal(key, doc); return Promise.resolve(); }
  const ref = usedDb.doc("used/" + key);
  const run = () => (doc ? ref.set(doc) : ref.delete());
  const p = (writing.get(key) || Promise.resolve()).then(run, run).catch((e) => {
    keepLocal(key, doc);
    note(dbProblem(e));
  });
  writing.set(key, p);
  return p;
}
// Marks kept in this browser go to the shared list once it has answered: each one the shared
// list does not have, or has older.
function handUp() {
  if (usedSynced) return;
  usedSynced = true;
  const local = readLocal(), left = {};
  for (const [k, d] of Object.entries(local)) {
    if (!d || d.key !== k) continue;
    const there = used.get(k);
    if (there && String(there.usedAt || "") >= String(d.usedAt || "")) continue;
    left[k] = d;
    save(k, d).then(() => {
      const now = readLocal();
      if (now[k] && now[k].usedAt === d.usedAt) { delete now[k]; writeLocal(now); }
    });
  }
}

async function startUsed() {
  let db = null;
  try { db = await window.claude?.use?.("db"); } catch { db = null; }
  if (!db) return goLocal("This view has no shared storage, so used marks are kept in this browser only. Open the desk on claude.ai to share them between Macs.");
  usedDb = db;
  usedTimer = setTimeout(() => {
    if (usedMode === "loading") note("Used marks have not loaded yet. Copying still marks cards; the list fills in when it loads.");
  }, 10000);
  try {
    db.collection("used").orderBy("usedAt", "desc").limit(1000).onSnapshot((snap) => {
      used.clear(); usedTri.clear();
      for (const d of snap.docs) {
        const data = d.data();
        if (data && typeof data === "object") remember(d.id, { ...data, key: d.id });
      }
      if (!snap.metadata.fromCache) {
        usedMode = "shared";
        clearTimeout(usedTimer);
        if (!$("#usednote").textContent.startsWith("A used mark")) note("");
        handUp();
      }
      sidenav(); render();
    }, (e) => { usedDb = null; goLocal(dbProblem(e)); });
  } catch (e) { usedDb = null; goLocal(dbProblem(e)); }
}

function docFor(c, how, copied) {
  return { key: c.key, src: c.src || "", state: "used", usedAt: new Date().toISOString(), how,
           text: String(copied ?? textOf(c)).slice(0, 4000), orig: String(c.text || "").slice(0, 4000),
           speaker: String(c.speaker || ""), n: c.n, deck: DECK_DATE, link: vodLink(c) || "" };
}
function undoTo(key, prev) { save(key, prev); sidenav(); render(); }
function markUsed(c, how, copied, msg) {
  if (deskKey !== "valorant" || !c || !c.key) return msg && toast(msg);
  if (usedOf(c)) return msg && toast(msg);     // copying a card that is already in Used
  const prev = used.get(c.key) || null;
  save(c.key, docFor(c, how, copied));
  sidenav(); render();
  toast((msg ? msg + " · " : "") + "moved to Used", { undo: () => undoTo(c.key, prev) });
}
function moveBack(key) {
  const prev = used.get(key) || null;
  const c = CARDS.find((x) => x.key === key);
  const base = prev || (c ? docFor(c, "manual") : { key });
  save(key, { ...base, state: "back", usedAt: new Date().toISOString() });
  sidenav(); render();
  toast("Back on the desk", { undo: () => undoTo(key, prev) });
}

const safeLink = (u) => typeof u === "string" && /^https:\\/\\//.test(u);
function usedRow(d) {
  return `<article data-used="true">
    <div class="meta"><span class="who">${esc(d.speaker)}</span>
      <span class="sep">·</span><span class="usedwhen">${esc(usedLabel(d))}</span>
      ${d.deck ? `<span class="sep">·</span><span>${esc(d.deck)}</span>` : ""}
      ${safeLink(d.link) ? `<span class="sep">·</span><a href="${esc(d.link)}" target="_blank" rel="noopener">Source</a>` : ""}</div>
    <p class="quote">${esc(d.text)}</p>
    <div class="acts"><button class="pt-btn pt-btn-outline" data-back="${esc(d.key)}">Move back</button></div>
  </article>`;
}
function renderUsed(usedNow) {
  const box = $("#used");
  if (deskKey !== "valorant") { box.innerHTML = ""; $("#t-used-li").hidden = true; return; }
  $("#t-used-li").hidden = false;
  const items = [];
  const here = new Set();
  for (const c of CARDS) {
    const u = usedNow.get(c.n);
    if (!u) continue;
    items.push({ at: String(u.usedAt || ""), html: card(c, u) });
    if (u.key === c.key) here.add(c.key);
  }
  for (const d of used.values()) {
    if (d.state === "used" && !here.has(d.key) && !CARDS.some((c) => c.key === d.key))
      items.push({ at: String(d.usedAt || ""), html: usedRow(d) });
  }
  items.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  $("#t-used").textContent = items.length;
  if (!items.length) { box.innerHTML = ""; return; }
  const more = items.length > USED_SHOWN ? ` The newest ${USED_SHOWN} of ${items.length} are shown.` : "";
  box.innerHTML = fold({ id: "used", title: "Used", count: items.length,
    why: "Copied or marked used, newest first. Move back puts a card on the desk again." + more },
    items.slice(0, USED_SHOWN).map((x) => x.html).join(""));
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
function toast(msg, opts = {}) {
  const t = $("#toast");
  t.textContent = "";
  const words = document.createElement("span");
  words.textContent = msg;
  t.append(words);
  if (opts.undo) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = "Undo";
    b.addEventListener("click", () => { clearTimeout(toastT); t.hidden = true; opts.undo(); });
    t.append(b);
  }
  t.hidden = false;
  clearTimeout(toastT); toastT = setTimeout(() => { t.hidden = true; }, opts.undo ? 10000 : 2200);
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
  if (cloudImg.has(im)) return cloudPhoto(im, cloudImg.get(im));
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

// A copy in progress holds off a cloud swap, which renumbers cards (busy()).
let inFlight = 0;
async function grab(n, btn) {
  inFlight++;
  try { return await grabCard(n, btn); } finally { inFlight--; }
}
async function grabCard(n, btn) {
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
  // A card whose text only got selected stays put: moving it would drop the selection.
  if (!copied) return toast(["text selected — press copy, then Mark used", result].join(" · "));
  markUsed(c, "grab", textOf(c), ["text copied", result].join(" · "));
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
    const n = Number(copyBtn.dataset.copy);
    inFlight++;
    try {
      const ok = await copyText(n);
      if (!ok) return toast("Selected — press copy, then Mark used");
      const c = CARDS.find((x) => x.n === n);
      return markUsed(c, "copy", textOf(c), "Text copied");
    } finally { inFlight--; }
  }
  const markBtn = e.target.closest("button[data-mark]");
  if (markBtn) return markUsed(CARDS.find((x) => x.n === Number(markBtn.dataset.mark)), "manual");
  const backBtn = e.target.closest("button[data-back]");
  if (backBtn) return moveBack(backBtn.dataset.back);
  if (e.target.closest("#t-used-btn")) {
    openFolds.add("used"); render();
    const f = document.querySelector('details[data-fold="used"]');
    if (f) f.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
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

// ── the cloud desk (George, 21 Dec 2026: "it must run regardless") ─────────
// docs/cloud-desk.md. A Cloud Run job builds the desk without the Mac, and Quote Desk Links serves
// its newest build. When the page opens, and when it comes back into view 5 or more minutes after
// the last check, it asks for that build and swaps it in when it is newer than the cards on the
// page: a later deck, or a later top-up of the same deck. The same deck rebuilt in the cloud never
// replaces the Mac's page, which can carry name repairs. Any failure keeps the cards the page has.
// desk_photo takes 1..2,000,000 bytes a call, and claude.ai refuses connector answers over a size it
// does not publish (the cloud job slices parts at 1.5 MB for it), so a slice is read 1,000,000 bytes
// at a time: about 1.34 MB of base64 an answer.
const CLOUD_EVERY = 5 * 60 * 1000, PART_CALLS = 3, SLICE_MAX = 2000000, SLICE_CALL = 1000000;
const RECONNECT = "Reconnect " + LINKS + " in claude.ai Settings → Connectors to load the newest cards";
const ALLOW = "Allow " + LINKS + " for this page to load the newest cards";
const LOADING = "Loading the newest cards from the cloud…";
const cloudImg = new WeakMap();   // a swapped-in card's photo -> the build it belongs to
const cloudCache = new Map();
const refused = new Map();        // build_id -> the code for what was wrong with its cards: not fetched again
let lastCheck = 0, checking = false, cloudSaid = "";
// claude.ai answered approval_required: the viewer declined its consent ask, or never saw it. Until a
// click on "Load newest cards" gets an answer, the page makes no call of its own.
let askFirst = false;
const pause = (ms) => new Promise((r) => setTimeout(r, ms));
// The one quiet line under the tallies. It carries the button only for approval_required.
function cloudLine(msg, ask = false) {
  const el = $("#cloudline");
  el.textContent = msg || ""; el.hidden = !msg;
  $("#cloudask").hidden = !(msg && ask);
}
const codeOf = (e) => (e && typeof e.code === "string" && e.code)
  || (e && typeof e.name === "string" && e.name !== "Error" && e.name) || "error";
// The codes George can fix himself.
function fixFor(code) {
  if (code === "needs_reauth" || code === "server_not_connected") return RECONNECT;
  if (code === "not_in_manifest" || code === "approval_required") return ALLOW;
  return "";
}
function hhmm(iso) {
  const d = new Date(iso);
  return typeof iso === "string" && !isNaN(d) ? d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" }) : "";
}
const buildName = (b) => b.date + (hhmm(b.made_at) ? " · " + hhmm(b.made_at) : "");
// A newer build that did not load, said so George can pass it on. No button: nothing to retry by hand.
const couldNot = (cloud, code) => "The newest cards (" + buildName(cloud) + ") could not load: " + code
  + ". Showing " + deskBuild.date + ".";

// One retry, and only for an error stamped retryable: after its retryAfterMs, else about 2s.
async function deskCall(api, tool, args, opts) {
  const call = () => (opts ? api.callTool(LINKS, tool, args, opts) : api.callTool(LINKS, tool, args));
  try { return await call(); }
  catch (e) {
    if (!e || e.retryable !== true) throw e;
    const ms = Number(e.retryAfterMs);
    await pause(Number.isFinite(ms) && ms >= 0 ? Math.min(ms, 60000) : 2000);
    return call();
  }
}

// The contract's rule: a later deck date; or the same date, a new fingerprint, and a deck built
// later than the one on the page (built_at, which a top-up moves on). So a top-up the Mac published
// is never swapped back to an older cloud morning build. Anything else keeps the cards. made_at is
// only shown in the status line.
const isDay = (s) => typeof s === "string" && /^\\d{4}-\\d{2}-\\d{2}$/.test(s);
function newer(cloud, cur) {
  if (!isDay(cloud.date) || !isDay(cur.date)) return false;
  if (cloud.date !== cur.date) return cloud.date > cur.date;
  if (typeof cloud.fingerprint !== "string" || !cloud.fingerprint || cloud.fingerprint === cur.fingerprint) return false;
  return Date.parse(cloud.built_at) > Date.parse(cur.built_at);   // NaN (either unknown) keeps the cards
}

// A row the page can show: the fields render() reads, and no link a card could carry that is not https.
const httpsOr = (u) => u == null || u === "" || (typeof u === "string" && /^https:\\/\\//.test(u));
const THUMB = /^data:image\\/[a-z+.-]+;base64,[A-Za-z0-9+\\/=]*$/i;
const photoLike = (im) => !!im && typeof im === "object" && typeof im.path === "string"
  && /^img\\/[A-Za-z0-9._-]+$/.test(im.path) && httpsOr(im.source);
function cardLike(c) {
  return !!c && typeof c === "object" && !Array.isArray(c) && Number.isInteger(c.n) && c.n > 0
    && typeof c.text === "string" && c.text.trim() !== "" && typeof c.speaker === "string"
    && Array.isArray(c.notes) && (c.key == null || typeof c.key === "string")
    && (c.thumbs == null || (Array.isArray(c.thumbs) && c.thumbs.every((t) => typeof t === "string" && THUMB.test(t))))
    && (c.images == null || (Array.isArray(c.images) && c.images.every(photoLike)))
    && httpsOr(c.vod) && httpsOr(c.link) && (c.market == null || (typeof c.market === "object" && httpsOr(c.market.url)));
}
// "incomplete": cards missing; "bad_cards": a row the page cannot show.
function cardsProblem(rows, cloud) {
  const no = (code, message) => ({ code, message });
  if (!rows.length) return no("incomplete", "the build has no cards");
  if (Number.isInteger(cloud.cards) && rows.length !== cloud.cards)
    return no("incomplete", rows.length + " of " + cloud.cards + " cards arrived");
  const seen = new Set();
  for (let i = 0; i < rows.length; i++) {
    if (!cardLike(rows[i])) return no("bad_cards", "row " + i + " does not look like a card");
    if (seen.has(rows[i].n)) return no("bad_cards", "two cards are numbered " + rows[i].n);
    seen.add(rows[i].n);
  }
  return null;
}

// Every part, at most PART_CALLS at a time, in order. One that does not arrive fails them all.
async function fetchParts(api, cloud) {
  const n = cloud.parts;
  if (!Number.isInteger(n) || n < 1 || n > 100) throw { code: "incomplete", message: "parts: " + n };
  const got = new Array(n);
  let next = 0, failed = false;
  const lane = async () => {
    while (!failed && next < n) {
      const i = next++;
      try {
        const p = ((await deskCall(api, "desk_part", { build_id: cloud.build_id, part: i })) || {}).payload;
        if (!p || p.build_id !== cloud.build_id || p.part !== i || !Array.isArray(p.cards))
          throw { code: "incomplete", message: "part " + i + " is not part " + i + " of " + cloud.build_id };
        got[i] = p.cards;
      } catch (e) { failed = true; throw e; }
    }
  };
  await Promise.all(Array.from({ length: Math.min(PART_CALLS, n) }, lane));
  if (got.some((x) => !Array.isArray(x))) throw { code: "incomplete", message: "a part is missing" };
  return [].concat(...got);
}

// A swapped-in build's photos are slices of its packs (images[].path is "img/<pack>"), read through
// desk_photo, SLICE_CALL bytes a call (a card photo is about 300-500 KB, so one call). A photo kept
// whole (no offset) is read in one call, and only when it is 2,000,000 bytes or less; otherwise it
// is unavailable. Photos load when George copies a card, after the swap, so a photo that does not
// come through gets its own quiet line, with the code, while its build is the one on the page.
function photoTrouble(id, code) {
  if (id !== cloudId || askFirst) return;   // the "Load newest cards" line already says what to do
  cloudLine(fixFor(code) || "A photo from the newest cards (" + buildName(deskBuild) + ") could not load: " + code + ".");
}
function cloudPhoto(im, id) {
  const name = im.path.slice(4), whole = im.offset == null;
  const at = whole ? 0 : im.offset, size = im.bytes;
  if (!Number.isInteger(size) || size < 1 || !Number.isInteger(at) || at < 0 || (whole && size > SLICE_MAX))
    return Promise.resolve(null);
  const k = id + "/" + name + "/" + at + "/" + size;
  if (!cloudCache.has(k)) {
    const p = (async () => {
      const api = await linksApi();
      if (!api) return null;
      const pieces = [];
      const step = whole ? size : SLICE_CALL;
      for (let from = at; from < at + size; from += step) {
        const want = Math.min(step, at + size - from);
        const r = ((await deskCall(api, "desk_photo", { build_id: id, name, offset: from, bytes: want })) || {}).payload;
        if (!r || r.build_id !== id || r.name !== name || r.offset !== from || r.bytes !== want || typeof r.data !== "string")
          throw { code: "incomplete", message: "desk_photo did not answer for " + name + " at " + from };
        const bin = atob(r.data);
        if (bin.length !== want) throw { code: "incomplete", message: name + " at " + from + ": " + bin.length + " of " + want + " bytes" };
        const u8 = new Uint8Array(want);
        for (let i = 0; i < want; i++) u8[i] = bin.charCodeAt(i);
        pieces.push(u8);
      }
      return new Blob(pieces, { type: "image/jpeg" });
    })().catch((e) => {
      console.warn("Quote Desk: photo " + name + " did not come through the cloud", e);
      photoTrouble(id, codeOf(e));
      return null;
    });
    cloudCache.set(k, p);
    p.then((b) => { if (!b) cloudCache.delete(k); });   // a later click asks again
  }
  return cloudCache.get(k);
}

// Never swap under George's hands: an edit, an open link request, or a copy that is still running
// would land on another card once the numbers change.
function busy() {
  return inFlight > 0 || !!document.querySelector('.quote[contenteditable="true"]')
    || [...linkUI.values()].some((u) => u && (u.status === "loading" || u.status === "minting"));
}
const DAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September",
  "October", "November", "December"];
function deckDay(iso) {   // "Monday 22 December 2026", as refresh.py writes deck_date.txt
  const d = new Date(iso + "T12:00:00Z");
  return DAYS[d.getUTCDay()] + " " + d.getUTCDate() + " " + MONTHS[d.getUTCMonth()] + " " + d.getUTCFullYear();
}
function madeAt(iso) {
  const d = new Date(iso);
  if (typeof iso !== "string" || isNaN(d)) return "";
  const hm = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return d.toDateString() === new Date().toDateString() ? hm
    : d.toLocaleDateString("en-GB", { day: "numeric", month: "short" }) + " " + hm;
}

function swapIn(cloud, rows) {
  const was = { rows: DESKS.valorant.cards, cards: CARDS, date: DECK_DATE, build: deskBuild, id: cloudId,
                edits: new Map(edits), panels: new Map(linkUI), who: state.who };
  try {
    // Edits, open link panels and added next lines follow their card by key: two builds of one deck
    // can number a card differently (carried and top-up cards are numbered on the day).
    const byKey = new Map(rows.filter((c) => c.key).map((c) => [c.key, c]));
    const keep = [];
    for (const c of was.rows) {
      const to = c.key ? byKey.get(c.key) : null;
      if (to) keep.push([to, edits.get(c.n), linkUI.get(c.n), c._afterAdded]);
      edits.delete(c.n); linkUI.delete(c.n);
    }
    for (const [to, text, ui, after] of keep) {
      if (text != null) edits.set(to.n, text);
      if (ui) linkUI.set(to.n, ui);
      if (after) to._afterAdded = true;
    }
    for (const c of rows) for (const im of c.images || []) cloudImg.set(im, cloud.build_id);
    DESKS.valorant.cards = rows;
    if (deskKey === "valorant") {
      CARDS = rows;
      if (state.who && !rows.some((c) => c.speaker === state.who)) state.who = "";
    }
    DECK_DATE = typeof cloud.deck_date === "string" && cloud.deck_date.trim() ? cloud.deck_date.trim() : deckDay(cloud.date);
    const str = (v) => (typeof v === "string" && v ? v : null);
    deskBuild = { build_id: cloud.build_id, date: cloud.date, fingerprint: cloud.fingerprint,
                  built_at: str(cloud.built_at), made_at: str(cloud.made_at) };
    cloudId = cloud.build_id;
    cardTri.clear(); blobCache.clear();
    restoreLinks(false);
    $("#synced").textContent = "Built " + DECK_DATE;
    tallies(); render();
  } catch (e) {
    refused.set(cloud.build_id, codeOf(e));
    DESKS.valorant.cards = was.rows; CARDS = was.cards; DECK_DATE = was.date;
    deskBuild = was.build; cloudId = was.id; state.who = was.who;
    edits.clear(); for (const [k, v] of was.edits) edits.set(k, v);
    linkUI.clear(); for (const [k, v] of was.panels) linkUI.set(k, v);
    cardTri.clear(); blobCache.clear();
    $("#synced").textContent = "Built " + DECK_DATE;
    try { tallies(); render(); } catch {}
    throw e;
  }
  const at = madeAt(cloud.made_at);
  cloudSaid = "Updated from the cloud" + (at ? " · " + at : "");
  cloudLine(cloudSaid);
}

// byHand: George clicked "Load newest cards". That makes exactly one desk_build call, with no retry,
// so claude.ai can put its consent ask up again; then the swap runs as it always does.
async function checkCloud(byHand = false) {
  if (checking || (askFirst && !byHand)) return;
  checking = true;
  lastCheck = Date.now();
  if (byHand) cloudLine(LOADING);
  let cloud = null;
  try {
    const api = await linksApi();
    if (!api) return;   // this view has no connector access: the page as published
    const res = byHand ? await api.callTool(LINKS, "desk_build", {}, { cache: false })
      : await deskCall(api, "desk_build", {}, { cache: false });
    askFirst = false;
    const live = (res || {}).payload;
    if (!live || typeof live !== "object" || live.build_id == null) return cloudLine(cloudSaid);
    if (!/^\\d{8}-\\d{6}$/.test(String(live.build_id))) throw { code: "bad_build", message: "build_id " + live.build_id };
    if (live.build_id === deskBuild.build_id || !newer(live, deskBuild)) return cloudLine(cloudSaid);
    if (refused.has(live.build_id)) return cloudLine(couldNot(live, refused.get(live.build_id)));
    cloud = live;
    cloudLine(LOADING);
    const rows = await fetchParts(api, cloud);
    const why = cardsProblem(rows, cloud);
    if (why) { refused.set(cloud.build_id, why.code); throw why; }
    while (busy()) await pause(1000);
    swapIn(cloud, rows);
  } catch (e) {
    const code = codeOf(e), fix = fixFor(code);
    console.warn("Quote Desk: kept the cards on the page (" + code + ")", (e && e.message) || e);
    if (fix) { askFirst = code === "approval_required"; cloudLine(fix, askFirst); }
    else if (cloud) cloudLine(couldNot(cloud, code));
    else cloudLine(askFirst ? ALLOW : cloudSaid, askFirst);   // a click that did not get through keeps its button
  } finally {
    checking = false;
    if ($("#cloudline").textContent === LOADING) cloudLine(cloudSaid);   // never left saying it is loading
  }
}
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && Date.now() - lastCheck >= CLOUD_EVERY) checkCloud();
});
// One call per click, and only while the button shows.
$("#cloudask").addEventListener("click", () => { if (!$("#cloudask").hidden && !checking) checkCloud(true); });

document.body.dataset.notes = "off";
restoreLinks();
const wanted = (location.hash || "").slice(1);
if (DESKS[wanted] && DESKS[wanted].cards.length) { deskKey = wanted; CARDS = DESKS[wanted].cards; }
tallies();
render();
startUsed();
checkCloud();
// The viewer can hand the page its #hash after the first paint.
window.addEventListener("hashchange", () => {
  const k = (location.hash || "").slice(1);
  if (k !== deskKey) openDesk(k);
});
</script>
"""


BUILD_FIELDS = ("build_id", "date", "fingerprint", "built_at", "made_at")


def build_info(home: Path = SP) -> dict:
    """The build this page is made from, embedded as the page's BUILD (docs/cloud-desk.md).

    The cloud job writes build.json (live.json's object) into the board home before it builds the
    page. A Mac build has none, so the deck's date, fingerprint and built_at come from latest.json
    and build_id and made_at stay null. The page swaps in a newer cloud build by comparing its date,
    fingerprint and built_at with these; made_at is only shown."""
    path = home / "build.json"
    made = None
    if path.exists():
        try:
            made = json.loads(path.read_text())
        except (OSError, ValueError) as exc:
            print(f"  build.json unreadable ({exc}); the page takes its build from latest.json")
        if not isinstance(made, dict):
            made = None
    if made is None:
        try:
            latest = json.loads((home / "latest.json").read_text())
        except (OSError, ValueError):
            latest = {}
        latest = latest if isinstance(latest, dict) else {}
        made = {k: latest.get(k) for k in ("date", "fingerprint", "built_at")}
    return {k: made[k] if isinstance(made.get(k), str) and made[k] else None for k in BUILD_FIELDS}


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
    # Before the card data goes in, so no card text can ever be read as the placeholder.
    made = json.dumps(build_info(SP), separators=(",", ":")).replace("<", "\\u003c")
    page = HEAD + BODY.replace("__BUILD__", made) \
                      .replace("__DATA__", json.dumps(desks, separators=(",", ":"))) \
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
