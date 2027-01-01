#!/usr/bin/env bash
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
app="$here/portkill.py"
brand="$here/brand"
data="${XDG_DATA_HOME:-$HOME/.local/share}"
dest="$data/applications"
icons="$data/icons/hicolor"

chmod +x "$app"
mkdir -p "$dest"

# Desktop Entry spec: quote the arg, backslash-escape " ` $ \ inside it, then
# escape every backslash once more because Exec is also a string value.
quoted="$(printf '%s' "$app" | sed -e 's/[\\"`$]/\\&/g' -e 's/\\/\\\\/g')"
while IFS= read -r line; do
  [[ $line == Exec=* ]] && line="Exec=\"$quoted\""
  printf '%s\n' "$line"
done < "$here/io.github.fchery87.Ports.desktop" > "$dest/io.github.fchery87.Ports.desktop"
rm -f "$dest/portkill.desktop"  # legacy entry name

# App icon: scalable master, symbolic variant for recolouring panels, and PNG
# fallbacks so launchers that don't read SVGs still show the mark.
install -Dm644 "$brand/app-icon.svg" "$icons/scalable/apps/ports.svg"
install -Dm644 "$brand/app-icon-symbolic.svg" "$icons/symbolic/apps/ports-symbolic.svg"
for size in 16 22 24 32 48 64 128 256 512 1024; do
  src="$brand/icons/${size}x${size}/ports.png"
  [[ -f $src ]] || continue
  install -Dm644 "$src" "$icons/${size}x${size}/apps/ports.png"
done

# Icon caches are optional; missing tools or a bare user theme dir aren't errors.
command -v gtk-update-icon-cache >/dev/null && \
  gtk-update-icon-cache -f -t "$icons" >/dev/null 2>&1 || true
command -v update-desktop-database >/dev/null && \
  update-desktop-database "$dest" >/dev/null 2>&1 || true

echo "Installed $dest/io.github.fchery87.Ports.desktop"
echo "Installed icons in $icons (ports)"
