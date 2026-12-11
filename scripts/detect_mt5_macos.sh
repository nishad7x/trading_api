#!/usr/bin/env bash
# Detect a MetaTrader 5 installation running under Wine on macOS and tell you where to put
# MT5BridgeEA.mq5. Read only: it changes nothing and prints no credentials.
#   bash scripts/detect_mt5_macos.sh
set -u
echo "== AlgoTrade MT5 detection ($(uname -s) $(uname -m)) =="
[ "$(uname -s)" = "Darwin" ] || echo "note: not macOS; paths below are macOS defaults"

declare -a PREFIXES=(
  "$HOME/Library/Application Support/net.metaquotes.wine.metatrader5"   # official MetaQuotes Mac app
  "$HOME/.wine"                                                          # Homebrew/plain Wine
)
for b in "$HOME/Library/Application Support/CrossOver/Bottles/"*/; do PREFIXES+=("${b%/}"); done

found=0
for p in "${PREFIXES[@]}"; do
  [ -d "$p/drive_c" ] || continue
  while IFS= read -r term; do
    found=1
    dir="$(dirname "$term")"
    echo
    echo "terminal: $term"
    echo "  wine prefix: $p"
    [ -d "$dir/MQL5/Experts" ] && echo "  portable MQL5 folder: $dir/MQL5/Experts"
    for d in "$p"/drive_c/users/*/AppData/Roaming/MetaQuotes/Terminal/*/MQL5/Experts; do
      [ -d "$d" ] && echo "  data-folder MQL5/Experts: $d"
    done
    py=$(ls "$p"/drive_c/*/Python3*/python.exe "$p"/drive_c/users/*/AppData/Local/Programs/Python/Python3*/python.exe 2>/dev/null | head -1)
    [ -n "$py" ] && echo "  Windows Python in this prefix: $py (enables MT5_BACKEND=native)" \
                 || echo "  no Windows Python in this prefix (bridge backend recommended)"
  done < <(find "$p/drive_c" -maxdepth 4 -iname terminal64.exe 2>/dev/null)
done
[ $found = 1 ] || echo "No terminal64.exe found in known Wine prefixes. Install MT5 from metatrader5.com or your broker."

echo
if pgrep -fl terminal64.exe >/dev/null 2>&1; then
  echo "MT5 is RUNNING:"; pgrep -fl terminal64.exe | sed 's/^/  /'
else
  echo "MT5 is not running right now."
fi
command -v wine >/dev/null 2>&1 && echo "wine on PATH: $(wine --version 2>/dev/null)" || echo "wine not on PATH (fine for the official Mac app, which bundles its own)"
python3 -c 'import sys; print("native macOS python:", sys.version.split()[0])' 2>/dev/null
python3 -c 'import MetaTrader5' 2>/dev/null && echo "MetaTrader5 package importable here (unexpected on macOS)" \
  || echo "MetaTrader5 package NOT importable from macOS Python (expected; use the bridge)"
