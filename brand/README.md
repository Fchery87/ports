# Ports brand pack

The mark is a brass **porthole with a red stop button** at its centre. A porthole is a port; the rounded red square is the Stop action; the brass rim is the same amber the app uses for a server that was left running. Deep slate, foam, muted grey and signal coral are the app's own dark-theme colours.

![Ports brand sheet](marketing/brand-board.png)

## What's in the pack

| File | What it is | Use it for |
|---|---|---|
| [`app-icon.svg`](app-icon.svg) | Master app icon, 512 × 512, full detail | Desktop, launcher, README, packaging |
| [`app-icon-small.svg`](app-icon-small.svg) | Simplified icon (thicker rim, larger stop button, no bolts) | Rasterise for 16–32 px only |
| [`icons/<size>x<size>/ports.png`](icons/) | App icon PNGs: 16, 22, 24, 32, 48, 64, 128, 256, 512, 1024 | Icon themes, web, store listings |
| [`app-icon-symbolic.svg`](app-icon-symbolic.svg) | One-colour glyph for symbolic icon themes (recoloured by GTK) | GTK symbolic icon lookup |
| [`tray/ports-tray-white.svg`](tray/ports-tray-white.svg) + PNGs | White glyph, 16–64 px | Tray / bar on dark panels |
| [`tray/ports-tray-ink.svg`](tray/ports-tray-ink.svg) + PNGs | Ink glyph, 16–64 px | Tray / bar on light panels |
| [`logo-dark.svg`](logo-dark.svg) / [`logo-light.svg`](logo-light.svg) | Horizontal lockup (icon + wordmark) for dark / light backgrounds; outlined text, no font needed | README, website, slides |
| [`logo-dark.png`](logo-dark.png) / [`logo-light.png`](logo-light.png) | Lockup PNG, 972 × 248 (2×) | Where SVG is not supported |
| [`wordmark-dark.svg`](wordmark-dark.svg) / [`wordmark-light.svg`](wordmark-light.svg) | Wordmark on its own, outlined | Tight spaces, footers |
| [`avatar.svg`](avatar.svg) / [`marketing/github-avatar.png`](marketing/github-avatar.png) | Full-bleed square mark, 1024 × 1024 | GitHub org/repo avatar, social profile |
| [`marketing/social-card.png`](marketing/social-card.png) | 1280 × 640 | GitHub repo social preview, Open Graph / Twitter card |
| [`marketing/github-banner.png`](marketing/github-banner.png) | 1500 × 500 | Repo README banner, X / Mastodon header, landing hero |
| [`marketing/readme-header-light.png`](marketing/readme-header-light.png) / [`-dark.png`](marketing/readme-header-dark.png) | 1120 × 224, transparent | Responsive README header (`<picture>` + `prefers-color-scheme`) |
| [`marketing/brand-board.png`](marketing/brand-board.png) | 1600 × 1140 overview | Hand this one to anyone who needs the whole system at a glance |
| [`marketing/favicon.ico`](marketing/favicon.ico), `favicon-16.png`, `favicon-32.png` | 16 / 32 / 48 (ICO) | Docs site, web app |
| [`src/`](src/) | Self-contained SVG sources for the marketing renders (images embedded as data URIs) | Tweaking copy or layout |
| [`build.sh`](build.sh) | Rebuilds every PNG above from the SVG sources | Regenerating after an icon change |

`build.sh` needs `rsvg-convert`; `favicon.ico` also needs ImageMagick (`magick`). Everything else in the pack is checked in.

## Installed by the app

`./install.sh` copies the desktop entry to `$XDG_DATA_HOME/applications/io.github.fchery87.Ports.desktop` with `Icon=ports`, and installs the icons into the hicolor theme:

- `icons/hicolor/scalable/apps/ports.svg`
- `icons/hicolor/symbolic/apps/ports-symbolic.svg`
- `icons/hicolor/<size>x<size>/apps/ports.png` for 16, 22, 24, 32, 48, 64, 128, 256, 512, 1024

`portkill.py` calls `Gtk.Window.set_default_icon_name("ports")`, so the window picks up the same icon wherever the theme exposes it. Re-run `install.sh` after moving the folder or changing an icon.

## Palette

These are the app's theme tokens, kept as-is so marketing stays honest to the UI.

| Token | Light theme | Dark theme | Role |
|---|---|---|---|
| Background | `#F6F7F9` | `#1C2029` | Window and card background |
| Ink | `#1F2430` | `#E6E9EF` | Primary text |
| Muted | `#687083` | `#9BA3B4` | Secondary text, captions |
| Faint | `#8A91A1` | `#7F8798` | Paths, metadata |
| Rule | `#E2E5EB` | `#2C313C` | Dividers, hairlines |
| Brass | `#C2620A` | `#F0A24A` | Left-running lamp, brand accent |
| Signal | `#C42B1C` | `#FF7A6B` | Stop action, errors |

The icon adds a few materials of its own:

| Name | Hex | Where |
|---|---|---|
| Deep Slate | `#2C3446` → `#14171F` | Tile gradient |
| Polished Brass | `#FFD79A` → `#F0A24A` → `#A95A12` | Porthole rim |
| Night | `#0E1219` | Porthole glass |
| Signal | `#FF978B` → `#F05245` | Stop button gradient |

Marketing backgrounds are Deep Slate (`#1C2029`) mixed toward Night (`#14171F`), with a soft Brass glow behind the screenshot. On dark artwork the wordmark's **o** is Brass (`#F0A24A`); on light artwork it is the light-theme Brass (`#C2620A`).

## Typography

- **Wordmark and commands:** JetBrains Mono Bold. The wordmark is tightened slightly (−3 px per gap at 120 px). The lockup ships as outlines, so no font is needed to place it.
- **App UI:** the app's stylesheet asks for Inter for labels and headings. On systems without Inter, the desktop sans is used (Adwaita Sans here).
- **Marketing headlines:** Adwaita Sans ExtraBold (Inter ExtraBold is the equivalent if you have Inter). Eyebrow labels use JetBrains Mono Bold, uppercase, letter-spaced.
- **Body copy:** Adwaita Sans Regular or Medium.

## Using the mark

- **Clear space:** leave at least the height of the lowercase **o** in the wordmark (about one quarter of the icon height) on every side.
- **Minimum sizes:** the app icon works down to 16 px when the small variant is used for 32 px and below (the PNGs already do this). The full lockup should be at least 32 px tall; below that, use the icon alone. Tray glyphs are drawn to work at 16 px.
- **Do:** pick the lockup that contrasts with the background (dark wordmark on light, light wordmark on dark); use the monochrome glyph on panels and in symbolic icon slots; keep the porthole centred and upright.
- **Don't:** rotate, skew, outline, add glows to, or recolour the porthole or stop button; put the dark-ink lockup on a dark background; stretch the icon; replace the mark with a generic plug or gear.
- **Colour on accents:** the wordmark's amber **o** should stay the only coloured letter — keep the rest of the wordmark in the theme ink.

## Copy

**Name:** Ports

**Tagline:** Stop the dev servers you forgot about.

**Short description (GitHub repo, app stores):** Find the dev servers, workers and watchers still running from your projects, and stop them in one click. A small Linux desktop app.

**One-liner:** Free `localhost:3000` from the project you forgot about.

**Feature bullets:**

- Every row is one thing you started — its dev server, worker or watcher, and every process it spawned.
- Grouped by project, with the listening port shown at a glance.
- Stop ends the whole process tree; Stop all clears a project; Stop N left running clears everything whose terminal has already closed.
- Follows the desktop's light and dark mode live.
- No packages to install: Python, GTK 3 and `ss` are all it needs (add `libayatana-appindicator` for the tray icon).

**Voice:** plain, practical, slightly wry. Say what the app does in short sentences — "frees the port", "ends the whole process tree", "left running". Use sentence case for headings. Keep uppercase mono for small labels only. No exclamation marks, no growth-hacker verbs.

**Launch post (short):**

> Ports is a tiny Linux app that shows the dev servers and workers still running from your projects, grouped by project with their ports up front. Click Stop to end one, or Stop N left running to clear everything whose terminal has already closed.
>
> No pip installs, no config. It uses Python, GTK 3 and `ss`. Source: https://github.com/Fchery87/ports
