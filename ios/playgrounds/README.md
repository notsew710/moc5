# MOC5 on iPad via Swift Playgrounds (no Mac)

Two projects, both written without Xcode or an iPad, so neither has been compiled yet:

* `MOC5Preview.swiftpm` - the **real engine**: the C library (libmoc5) is a C target of the package and the
  SwiftUI screen calls it directly.  Needs Swift Playgrounds to build C targets (we are not sure it does).
* `MOC5PreviewLite.swiftpm` - screen only, with Apple's zlib as a stand-in engine (Swift only), in case the
  real one will not build.  Its files are not real .moc5 containers.

## Open on your iPad
1. Install **Swift Playgrounds** (free).
2. Safari -> github.com/notsew710/moc5 -> branch `smaller` -> Code -> Download ZIP; tap the zip in Files.
3. In Files open `ios/playgrounds/MOC5Preview.swiftpm` (tap, or long-press -> Share -> Swift Playgrounds)
   and press play.  If it will not build because of the C target, try `MOC5PreviewLite.swiftpm`.

## Keeping the C copy current
The package can only see files inside its own folder, so `Sources/MOC5C` holds copies of
`ios/libmoc5/{libmoc5,moc5_lit,moc5_tab}.c` and `ios/moc5.h`.  Run `./sync_c.sh` after changing them.
`libmoc5.c` #includes the other two .c files, so Package.swift excludes them from compilation.

What the real engine reads/writes, and its limits, are in `../README.md`.
