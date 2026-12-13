import Foundation

/// The engine the screen talks to.  When the C target (MOC5C) builds, this is the real MOC5 engine;
/// if the app environment cannot build C, the package fails to build rather than silently falling back,
/// so a successful build means the real engine is in.
import MOC5C

enum Engine {
    static let label = "Real MOC5 engine (C core, compiled into this app)"

    struct Result {
        var data: Data?
        var outName: String
        var error: String?
    }

    static func process(name: String, input: Data, effort: Int) -> Result {
        let restoring = name.hasSuffix(".moc5")
        var outPtr: UnsafeMutablePointer<UInt8>? = nil
        var outN = 0
        let rc: Int32 = input.withUnsafeBytes { raw in
            let p = raw.bindMemory(to: UInt8.self).baseAddress
            return restoring
                ? moc5_decompress(p, input.count, &outPtr, &outN)
                : moc5_compress(p, input.count, Int32(effort), &outPtr, &outN)
        }
        let outName = restoring ? String(name.dropLast(5)) : name + ".moc5"
        guard rc == 0, let ptr = outPtr else {
            switch rc {
            case 2: return Result(data: nil, outName: outName,
                                  error: "This .moc5 file uses a mode the app's engine cannot read yet (Brotli, LZMA or volume). Make it with the Python tool's balanced or best setting.")
            case 3: return Result(data: nil, outName: outName, error: "Out of memory.")
            default: return Result(data: nil, outName: outName, error: "That file is damaged or not a MOC5 file.")
            }
        }
        defer { moc5_buf_free(ptr) }
        return Result(data: Data(bytes: ptr, count: outN), outName: outName, error: nil)
    }
}
