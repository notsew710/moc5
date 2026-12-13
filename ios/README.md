# MOC5 for iPad (native, engine only)

Plan: port the Python container logic (moc5_rc.py, moc5_volume.py, moc5_tab.py) to a C library
`libmoc5` around the existing C core (moc5_lit.c), then wrap it in the SwiftUI app in MOC5App/.

Phases
1. libmoc5 decode: stored, deflate, ROLZ+literal modes 3/4, table, filter modes (reads existing files).
2. libmoc5 encode: fast tier first, then balanced/best (predictor search).
3. Xcode project (needs a Mac): add moc5.h as bridging header, moc5_lit.c + libmoc5, MOC5App.swift.
4. Parity tests: every file from the Python encoder must decode identically in C, and the reverse.

Status: API header (moc5.h) and SwiftUI shell only; the C functions are not written yet.
Not compiled or tested on iOS (no Xcode in the cloud workspace).
