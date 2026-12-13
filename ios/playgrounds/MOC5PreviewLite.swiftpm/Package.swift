// swift-tools-version: 5.9

// Swift Playgrounds app project (open this folder in Swift Playgrounds on iPad).
import PackageDescription
import AppleProductTypes

let package = Package(
    name: "MOC5 Preview Lite",
    platforms: [
        .iOS("16.0")
    ],
    products: [
        .iOSApplication(
            name: "MOC5 Preview Lite",
            targets: ["AppModule"],
            bundleIdentifier: "com.example.moc5previewlite",
            teamIdentifier: "",
            displayVersion: "1.0",
            bundleVersion: "1",
            appIcon: .placeholder(icon: .cloud),
            accentColor: .presetColor(.blue),
            supportedDeviceFamilies: [
                .pad,
                .phone
            ],
            supportedInterfaceOrientations: [
                .portrait,
                .landscapeRight,
                .landscapeLeft
            ]
        )
    ],
    targets: [
        .executableTarget(
            name: "AppModule",
            path: "."
        )
    ]
)
