#!/usr/bin/env bash
# Rebuild the raster assets from the SVG sources. Needs rsvg-convert; favicon.ico
# also needs ImageMagick (magick). Run from anywhere: brand/build.sh
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$root"

command -v rsvg-convert >/dev/null || { echo "brand/build.sh needs rsvg-convert" >&2; exit 1; }

# App icon PNGs. Small sizes use the simplified artwork so the porthole stays
# legible at 16-32 px; 48 px and up use the full mark.
for spec in "16 16x16 small" "22 22x22 small" "24 24x24 small" "32 32x32 small" \
            "48 48x48 full" "64 64x64 full" "128 128x128 full" "256 256x256 full" \
            "512 512x512 full" "1024 1024x1024 full"; do
  size="${spec%% *}"; rest="${spec#* }"; dir="${rest%% *}"; kind="${rest##* }"
  src="brand/app-icon.svg"
  if [[ $kind == small ]]; then src="brand/app-icon-small.svg"; fi
  mkdir -p "brand/icons/$dir"
  rsvg-convert -w "$size" -h "$size" "$src" -o "brand/icons/$dir/ports.png"
done

# Tray / panel glyphs, light and dark ink.
for color in white ink; do
  for size in 16 22 24 32 48 64; do
    rsvg-convert -w "$size" -h "$size" "brand/tray/ports-tray-$color.svg" \
      -o "brand/tray/ports-tray-$color-$size.png"
  done
done

# Logo lockups as PNG (972 x 248, 2x the vector's 486 x 124).
rsvg-convert -w 972 -h 248 brand/logo-dark.svg -o brand/logo-dark.png
rsvg-convert -w 972 -h 248 brand/logo-light.svg -o brand/logo-light.png

# Marketing images. Their SVG sources in brand/src are self-contained.
rsvg-convert -w 1280 -h 640 brand/src/social-card.svg -o brand/marketing/social-card.png
rsvg-convert -w 1500 -h 500 brand/src/github-banner.svg -o brand/marketing/github-banner.png
rsvg-convert -w 1600 -h 1140 brand/src/brand-board.svg -o brand/marketing/brand-board.png
rsvg-convert -w 1120 -h 224 brand/src/readme-header-light.svg -o brand/marketing/readme-header-light.png
rsvg-convert -w 1120 -h 224 brand/src/readme-header-dark.svg -o brand/marketing/readme-header-dark.png
rsvg-convert -w 1024 -h 1024 brand/avatar.svg -o brand/marketing/github-avatar.png

# Favicons
rsvg-convert -w 16 -h 16 brand/app-icon-small.svg -o brand/marketing/favicon-16.png
rsvg-convert -w 32 -h 32 brand/app-icon-small.svg -o brand/marketing/favicon-32.png
if command -v magick >/dev/null; then
  tmp="$(mktemp "${TMPDIR:-/tmp}/ports-favicon-48.XXXXXX.png")"
  rsvg-convert -w 48 -h 48 brand/app-icon-small.svg -o "$tmp"
  magick brand/marketing/favicon-16.png brand/marketing/favicon-32.png "$tmp" \
    brand/marketing/favicon.ico
  rm -f "$tmp"
fi

echo "Rebuilt brand assets in brand/"
