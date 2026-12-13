#!/bin/sh
# Re-copy the C engine into the Swift package (a package can only see files inside its own folder).
set -e
cd "$(dirname "$0")"
cp ../libmoc5/libmoc5.c ../libmoc5/moc5_lit.c ../libmoc5/moc5_tab.c MOC5Preview.swiftpm/Sources/MOC5C/
cp ../moc5.h MOC5Preview.swiftpm/Sources/MOC5C/include/moc5.h
