import Foundation
import Compression

/// Stand-in for the real MOC5 engine, so the screen can be tried on an iPad without a Mac.
/// Uses Apple's built-in zlib. File format: "MOC5PRV1" + original size (8 bytes, little endian)
/// + mode (0 stored, 1 zlib) + payload.  These files are NOT real .moc5 containers.
enum Preview {
    static let magic = Array("MOC5PRV1".utf8)
    static let headerSize = 17
    static let maxSize: UInt64 = 1 << 31

    static func pack(_ input: Data) -> Data {
        var out = Data(magic)
        var n = UInt64(input.count).littleEndian
        withUnsafeBytes(of: &n) { out.append(contentsOf: $0) }
        if let z = zlib(input), z.count < input.count {
            out.append(1)
            out.append(z)
        } else {
            out.append(0)
            out.append(input)
        }
        return out
    }

    /// nil when the data is not a preview file or is damaged.
    static func unpack(_ data: Data) -> Data? {
        let b = [UInt8](data)
        guard b.count >= headerSize, Array(b[0..<8]) == magic else { return nil }
        var size: UInt64 = 0
        for i in 0..<8 { size |= UInt64(b[8 + i]) << (8 * UInt64(i)) }
        guard size <= maxSize else { return nil }
        let payload = Data(b[headerSize...])
        switch b[16] {
        case 0:
            return payload.count == Int(size) ? payload : nil
        case 1:
            return unzlib(payload, expected: Int(size))
        default:
            return nil
        }
    }

    private static func zlib(_ input: Data) -> Data? {
        if input.isEmpty { return nil }
        let cap = input.count + input.count / 8 + 1024
        var dst = [UInt8](repeating: 0, count: cap)
        let n: Int = dst.withUnsafeMutableBufferPointer { d in
            input.withUnsafeBytes { s in
                compression_encode_buffer(d.baseAddress!, cap,
                                          s.bindMemory(to: UInt8.self).baseAddress!, input.count,
                                          nil, COMPRESSION_ZLIB)
            }
        }
        return n > 0 ? Data(dst[0..<n]) : nil
    }

    private static func unzlib(_ input: Data, expected: Int) -> Data? {
        if expected == 0 { return Data() }
        if input.isEmpty { return nil }
        var dst = [UInt8](repeating: 0, count: expected)
        let n: Int = dst.withUnsafeMutableBufferPointer { d in
            input.withUnsafeBytes { s in
                compression_decode_buffer(d.baseAddress!, expected,
                                          s.bindMemory(to: UInt8.self).baseAddress!, input.count,
                                          nil, COMPRESSION_ZLIB)
            }
        }
        return n == expected ? Data(dst) : nil
    }
}
