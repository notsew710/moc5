// swift-tools-version: 5.9

// Swift Playgrounds app project (open this folder in Swift Playgrounds on iPad).
import PackageDescription
import AppleProductTypes

let package = Package(
    name: "MOC5 Preview",
    platforms: [
        .iOS("16.0")
    ],
    products: [
        .iOSApplication(
            name: "MOC5 Preview",
            targets: [
        // The real MOC5 engine in C.  libmoc5.c #includes moc5_lit.c and moc5_tab.c, so those two
        // are excluded from compilation (compiling them as well would duplicate every symbol).
        .target(
            name: "MOC5C",
            path: "Sources/MOC5C",
            exclude: ["moc5_lit.c", "moc5_tab.c"],
            publicHeadersPath: "include",
            linkerSettings: [.linkedLibrary("z")]
        ),
        .executableTarget(
            name: "AppModule",
            dependencies: ["MOC5C"],
            path: "App"
        )
    ]
)
