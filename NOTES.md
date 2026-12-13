
## TODO (noted 2026-12-13)
Check two benchmark runs and compare them:
1. MOC5 alone: current build, no competitors (sizes + enc/dec speed per effort level).
2. MOC5 vs the current git state: `main` vs branches `speed-levels` / `smaller`
   (same corpus, same host), to confirm sizes and speed vs what is committed.
Note: text.bin differs by host Python stdlib (219177 B here vs 161752 B in committed results),
so compare like with like. `smaller` encodes are not decodable yet.
