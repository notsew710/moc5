import SwiftUI
import UniformTypeIdentifiers

@main
struct MOC5App: App {
    var body: some Scene { WindowGroup { ContentView() } }
}

struct ContentView: View {
    @State private var picking = false
    @State private var effort = 1
    @State private var status = "Pick a file to compress or a .moc5 file to restore."

    var body: some View {
        VStack(spacing: 20) {
            Text("MOC5").font(.largeTitle.bold())
            Picker("Effort", selection: $effort) {
                Text("Fast").tag(0); Text("Balanced").tag(1); Text("Best").tag(2)
            }.pickerStyle(.segmented)
            Button("Choose file") { picking = true }
                .buttonStyle(.borderedProminent).controlSize(.large)
            Text(status).multilineTextAlignment(.center).foregroundStyle(.secondary)
        }
        .padding()
        .fileImporter(isPresented: $picking, allowedContentTypes: [.data]) { result in
            guard case .success(let url) = result, url.startAccessingSecurityScopedResource() else { return }
            defer { url.stopAccessingSecurityScopedResource() }
            DispatchQueue.global().async {
                let msg = run(url: url, effort: effort)
                DispatchQueue.main.async { status = msg }
            }
        }
    }

    /// Writes the result next to the source file. Uses the C core via moc5.h.
    func run(url: URL, effort: Int) -> String {
        guard let data = try? Data(contentsOf: url) else { return "Could not read file." }
        let restoring = url.pathExtension == "moc5"
        var out: UnsafeMutablePointer<UInt8>? = nil
        var outN = 0
        let rc: Int32 = data.withUnsafeBytes { raw in
            let p = raw.bindMemory(to: UInt8.self).baseAddress!
            return restoring
                ? moc5_decompress(p, data.count, &out, &outN)
                : moc5_compress(p, data.count, Int32(effort), &out, &outN)
        }
        guard rc == 0, let o = out else { return "Failed (code \(rc))." }
        defer { moc5_buf_free(o) }
        let dest = restoring ? url.deletingPathExtension() : url.appendingPathExtension("moc5")
        do { try Data(bytes: o, count: outN).write(to: dest, options: .atomic) }
        catch { return "Could not save: \(error.localizedDescription)" }
        return "\(data.count) → \(outN) bytes\nSaved \(dest.lastPathComponent)"
    }
}
