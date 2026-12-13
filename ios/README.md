# MOC5 for iPad (native, engine only, no website)

`libmoc5/` is the engine in C (libmoc5.c wraps moc5_lit.c and moc5_tab.c); `MOC5App/` is a small SwiftUI
shell: choose a file, it writes `file.moc5` next to it (or restores the original from a `.moc5`).

## Run it on your iPad (needs a Mac with Xcode, free Apple ID is enough)
1. `brew install xcodegen` then `cd ios && xcodegen` -> creates MOC5.xcodeproj
2. Open it, Signing & Capabilities: choose your Team, change the bundle id if Xcode asks.
3. Plug in the iPad (or use wireless), select it as the run target, press Run.
   (On the iPad: Settings > Privacy & Security > Developer Mode, and trust your developer profile.)
A free Apple ID build expires after 7 days; a paid developer account ($99/yr) lasts a year and enables TestFlight.

## What the engine does today (tested on Linux against the Python reference)
- Reads: stored, deflate, ROLZ + literal model 3/4 (any predictor), table transform (mode 6).
- Writes: stored, deflate, ROLZ lit-4 with a geometry/settings search, table transform.
- Fast 2 MB/s encode, ~2 MB/s decode on text; effort 1/2 add a prefix search over predictors and widths.
- NOT yet: Brotli (5), LZMA filters (7), volume modes (0/1), ROLZ literal models 0-2. Files from the
  Python tool that use those return "unsupported"; Python's `--effort fast` files are mode 7, so use
  balanced/best from Python for files you want to open on the iPad.
- Sizes vs Python best (this host): text 49547 vs 47192, raster 112439 vs 112007, table 167 vs 166,
  volume3d 12284 vs 5048 (needs LZMA delta filter).

## Tests
`cd ios/libmoc5 && make test` - round trips in both directions, random tables, odd sizes, corrupt input.
Also run once under `-fsanitize=address,undefined`: no errors found.

## Not verified
The Swift code and project.yml have never been compiled (no Xcode in the cloud workspace).
