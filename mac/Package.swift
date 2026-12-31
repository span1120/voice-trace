// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "VoiceTrace",
    platforms: [
        .macOS(.v14)
    ],
    products: [
        .executable(name: "VoiceTrace", targets: ["VoiceTrace"]),
        .executable(name: "VoiceTraceAudioHelper", targets: ["VoiceTraceAudioHelper"])
    ],
    targets: [
        .executableTarget(
            name: "VoiceTrace",
            path: "Sources/VoiceTrace",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("WebKit"),
                .linkedFramework("SwiftUI"),
                .linkedFramework("Security")
            ]
        ),
        .executableTarget(
            name: "VoiceTraceAudioHelper",
            path: "Sources/VoiceTraceAudioHelper",
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("AudioToolbox")
            ]
        )
    ]
)
