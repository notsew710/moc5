import SwiftUI
import UniformTypeIdentifiers

struct ContentView: View {
    @State private var showPicker = false
    @State private var effort = 1
    @State private var busy = false
    @State private var status = "Pick any file to compress, or a .moc5 file made by this preview to restore it."
    @State private var resultURL: URL?

    var body: some View {
        NavigationStack {
            VStack(spacing: 22) {
                Picker("Effort", selection: $effort) {
                    Text("Fast").tag(0)
                    Text("Balanced").tag(1)
                    Text("Best").tag(2)
                }
                .pickerStyle(.segmented)

                Button {
                    showPicker = true
                } label: {
                    Label("Choose file", systemImage: "doc.badge.plus")
                        .frame(maxWidth: 320)
                }
                .buttonStyle(.borderedProminent)
                .controlSize(.large)
                .disabled(busy)

                if busy { ProgressView() }

                Text(status)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(.secondary)

                if let url = resultURL {
                    ShareLink(item: url) {
                        Label("Save or share result", systemImage: "square.and.arrow.up")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                }

                Spacer()
                Text("PREVIEW: this build uses Apple's zlib as a stand-in, so sizes are not MOC5's. It only shows the screen.")
                    .font(.footnote)
                    .multilineTextAlignment(.center)
                    .foregroundStyle(.secondary)
            }
            .padding()
            .frame(maxWidth: 560)
            .navigationTitle("MOC5")
        }
        .fileImporter(isPresented: $showPicker, allowedContentTypes: [.data]) { result in
            handle(result)
        }
    }

    private func handle(_ result: Result<URL, Error>) {
        guard case .success(let url) = result else { return }
        let scoped = url.startAccessingSecurityScopedResource()
        let name = url.lastPathComponent
        let loaded = try? Data(contentsOf: url)
        if scoped { url.stopAccessingSecurityScopedResource() }
        guard let input = loaded else {
            status = "Could not read that file."
            return
        }
        busy = true
        resultURL = nil
        Task.detached {
            let restoring = name.hasSuffix(".moc5")
            let started = Date()
            let output: Data? = restoring ? Preview.unpack(input) : Preview.pack(input)
            var message: String
            var url: URL?
            if let output = output {
                let outName = restoring ? String(name.dropLast(5)) : name + ".moc5"
                let dest = FileManager.default.temporaryDirectory.appendingPathComponent(outName)
                do {
                    try output.write(to: dest, options: .atomic)
                    url = dest
                    let secs = Date().timeIntervalSince(started)
                    message = "\(name)\n\(input.count) bytes -> \(output.count) bytes in \(String(format: "%.2f", secs)) s"
                } catch {
                    message = "Could not save: \(error.localizedDescription)"
                }
            } else {
                message = "That is not a file made by this preview app."
            }
            let finalMessage = message
            let finalURL = url
            await MainActor.run {
                status = finalMessage
                resultURL = finalURL
                busy = false
            }
        }
    }
}
