#!/usr/bin/env bash
# Bundle the engine into the Claude skill folder and zip it (dist/nse-options-agent.zip).
set -euo pipefail
cd "$(dirname "$0")"
S=skill/nse-options-agent
rm -rf "$S/scripts/nse_options_agent" "$S/samples" "$S/references"
mkdir -p "$S/references" "$S/samples" dist
cp -r nse_options_agent "$S/scripts/"
find "$S" -name '__pycache__' -prune -exec rm -rf {} +
cp docs/how-it-decides.md "$S/references/"
cp config.example.json "$S/"
cp samples/*.csv samples/*.json "$S/samples/"
rm -f dist/nse-options-agent.zip
(cd skill && zip -qr ../dist/nse-options-agent.zip nse-options-agent)
echo "Built dist/nse-options-agent.zip"
