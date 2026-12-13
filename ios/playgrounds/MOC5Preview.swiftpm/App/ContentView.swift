import SwiftUI
import UniformTypeIdentifiers

struct ContentView: View {
    @State private var showPicker = false
    @State private var effort = 1
    @State private var busy = false
    @State private var status = "Pick any file to compress, or a .moc5 file to restore it."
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
                Text(Engine.label)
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
        let chosen = effort
        Task.detached {
            let started = Date()
            let r = Engine.process(name: name, input: input, effort: chosen)
            var message: String
            var url: URL?
            if let output = r.data {
                let dest = FileManager.default.temporaryDirectory.appendingPathComponent(r.outName)
                do {
                    try output.write(to: dest, options: .atomic)
                    url = dest
                    let secs = Date().timeIntervalSince(started)
                    let pct = input.count > 0 ? 100.0 * Double(output.count) / Double(input.count) : 0
                    message = "\(name)\n\(input.count) bytes -> \(output.count) bytes (\(String(format: "%.1f", pct))%) in \(String(format: "%.2f", secs)) s"
                } catch {
                    message = "Could not save: \(error.localizedDescription)"
                }
            } else {
                message = r.error ?? "Failed."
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
