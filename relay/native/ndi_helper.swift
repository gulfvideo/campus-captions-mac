// NDI output: renders the real wall page off-screen and sends it as an NDI
// source. Started by relay/ndi.py only while NDI output is switched on, so an
// install that never uses NDI never runs any of this.
//
//   ndi_helper --name NAME --lib /path/to/libndi.dylib --config JSON
//   ndi_helper --config JSON --dump DIR    write 8 PNG frames instead of
//                                          sending; needs no NDI library. How
//                                          the picture is checked without NDI.
//
// JSON is {"url", "width", "height", "fps_n", "fps_d", "key": "alpha"|"green"}.
// A line of the same JSON on stdin ("Update output" on the Settings page)
// changes the picture without dropping the NDI source: the old frame holds
// until the new page has loaded, then the feed cuts to it. stdin closing is
// the off switch, so the helper can never outlive the relay.

import Accelerate
import AppKit
import WebKit

func arg(_ name: String, _ fallback: String = "") -> String {
    let a = CommandLine.arguments
    guard let i = a.firstIndex(of: "--" + name), i + 1 < a.count else { return fallback }
    return a[i + 1]
}
func say(_ s: String) { print(s); fflush(stdout) }
func die(_ s: String) -> Never { say("error: " + s); exit(2) }

struct Config: Decodable {
    var url: URL
    var width: Int, height: Int
    var fps_n: Int32, fps_d: Int32
    var key: String
    var green: Bool { key == "green" }
    init?(_ json: String) {
        guard let c = try? JSONDecoder().decode(Config.self, from: Data(json.utf8)),
              (16...8192).contains(c.width), (16...8192).contains(c.height),
              c.fps_n > 0, c.fps_d > 0 else { return nil }
        self = c
    }
}

/// One finished picture, with everything the sender needs to describe it.
struct Frame {
    var data: Data
    var width: Int, height: Int
    var green: Bool
    var fpsN: Int32, fpsD: Int32
}

let space = CGColorSpace(name: CGColorSpace.sRGB)!

/// The snapshot as BGRA at exactly the configured size. `image` nil gives the
/// empty key: transparent, or solid green.
func render(_ image: CGImage?, _ c: Config) -> Frame {
    let stride = c.width * 4
    var data = Data(count: stride * c.height)
    // CoreGraphics only draws premultiplied; NDI wants straight alpha, so
    // alpha mode un-premultiplies afterwards. Green mode is opaque.
    let info = CGBitmapInfo.byteOrder32Little.rawValue |
        (c.green ? CGImageAlphaInfo.noneSkipFirst : CGImageAlphaInfo.premultipliedFirst).rawValue
    data.withUnsafeMutableBytes { (raw: UnsafeMutableRawBufferPointer) in
        guard let ctx = CGContext(data: raw.baseAddress, width: c.width, height: c.height,
                                  bitsPerComponent: 8, bytesPerRow: stride,
                                  space: space, bitmapInfo: info) else { return }
        let all = CGRect(x: 0, y: 0, width: c.width, height: c.height)
        if c.green {
            ctx.setFillColor(red: 0, green: 1, blue: 0, alpha: 1)
            ctx.fill(all)
        }
        if let image { ctx.draw(image, in: all) }
        if !c.green {
            // Alpha is the fourth byte in BGRA as in RGBA, so the RGBA call fits.
            var buf = vImage_Buffer(data: raw.baseAddress, height: vImagePixelCount(c.height),
                                    width: vImagePixelCount(c.width), rowBytes: stride)
            vImageUnpremultiplyData_RGBA8888(&buf, &buf, vImage_Flags(kvImageNoFlags))
        }
    }
    return Frame(data: data, width: c.width, height: c.height, green: c.green,
                 fpsN: c.fps_n, fpsD: c.fps_d)
}

func writePNG(_ f: Frame, _ path: String) {
    let info = CGBitmapInfo.byteOrder32Little.rawValue |
        (f.green ? CGImageAlphaInfo.noneSkipFirst : CGImageAlphaInfo.first).rawValue
    guard let provider = CGDataProvider(data: f.data as CFData),
          let cg = CGImage(width: f.width, height: f.height, bitsPerComponent: 8, bitsPerPixel: 32,
                           bytesPerRow: f.width * 4, space: space,
                           bitmapInfo: CGBitmapInfo(rawValue: info), provider: provider,
                           decode: nil, shouldInterpolate: false, intent: .defaultIntent),
          let png = NSBitmapImageRep(cgImage: cg).representation(using: .png, properties: [:])
    else { die("could not encode a frame") }
    try? png.write(to: URL(fileURLWithPath: path))
}

guard let firstConfig = Config(arg("config")) else { die("bad --config") }
var config = firstConfig
let dumpDir = arg("dump")

// The frame the sender repeats until the web view produces a newer one.
let lock = NSLock()
var latest = render(nil, config)
var receivers = !dumpDir.isEmpty   // only render while somebody is watching

// ---- NDI ----------------------------------------------------------------

typealias Initialize = @convention(c) () -> Bool
typealias SendCreate = @convention(c) (UnsafePointer<ndi_send_create_t>?) -> OpaquePointer?
typealias SendVideo = @convention(c) (OpaquePointer?, UnsafePointer<ndi_video_frame_v2_t>?) -> Void
typealias Connections = @convention(c) (OpaquePointer?, UInt32) -> Int32

func startSending() {
    guard let lib = dlopen(arg("lib"), RTLD_NOW) else {
        die("could not load the NDI library: " + String(cString: dlerror()))
    }
    func sym<T>(_ name: String) -> T {
        guard let p = dlsym(lib, name) else { die("NDI library has no \(name)") }
        return unsafeBitCast(p, to: T.self)
    }
    let initialize: Initialize = sym("NDIlib_initialize")
    let create: SendCreate = sym("NDIlib_send_create")
    let send: SendVideo = sym("NDIlib_send_send_video_v2")
    let connections: Connections = sym("NDIlib_send_get_no_connections")
    guard initialize() else { die("NDI will not run on this Mac") }

    // clock_video: send_video blocks just long enough to hold the frame rate,
    // so this loop needs no timer of its own.
    let name = strdup(arg("name", "Campus Captions"))
    var desc = ndi_send_create_t(p_ndi_name: name, p_groups: nil,
                                 clock_video: true, clock_audio: false)
    guard let sender = create(&desc) else { die("could not create the NDI source") }
    say("sending")

    Thread.detachNewThread {
        var frame = ndi_video_frame_v2_t()
        frame.frame_format_type = 1                 // progressive
        frame.timecode = Int64.max                  // NDIlib_send_timecode_synthesize
        while true {
            // Nobody watching: send nothing and render nothing, just wait
            // (inside NDI, up to half a second at a time) for a receiver.
            let watching = connections(sender, 0) > 0 || connections(sender, 500) > 0
            lock.lock()
            if watching != receivers { say(watching ? "receiver connected" : "no receivers") }
            receivers = watching
            let f = latest
            lock.unlock()
            guard watching else { continue }
            frame.xres = Int32(f.width); frame.yres = Int32(f.height)
            // 'BGRA' / 'BGRX' as little-endian FourCCs.
            frame.FourCC = f.green ? 0x5852_4742 : 0x4152_4742
            frame.frame_rate_N = f.fpsN; frame.frame_rate_D = f.fpsD
            frame.picture_aspect_ratio = Float(f.width) / Float(f.height)
            frame.line_stride_in_bytes = Int32(f.width * 4)
            // NDI only reads the pixels; the cast avoids copying 8 MB a frame.
            f.data.withUnsafeBytes { (raw: UnsafeRawBufferPointer) in
                frame.p_data = UnsafeMutablePointer(
                    mutating: raw.bindMemory(to: UInt8.self).baseAddress)
                send(sender, &frame)
            }
        }
    }
}

// ---- the web view -------------------------------------------------------

let app = NSApplication.shared
app.setActivationPolicy(.accessory)

// WebKit stops animating a page it thinks nobody can see, so the window is
// really on screen - just fully transparent, click-through, and behind
// everything else.
let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 16, height: 16),
                      styleMask: .borderless, backing: .buffered, defer: false)
window.isOpaque = false
window.backgroundColor = .clear
window.alphaValue = 0
window.ignoresMouseEvents = true
window.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopWindow)) - 1)
window.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
let web = WKWebView(frame: .zero)
web.setValue(false, forKey: "drawsBackground")   // keep the page's transparency
window.contentView = web
window.orderFrontRegardless()

// Bumped by every show(); a snapshot that started under an older config, or
// lands while the new page is still loading, is thrown away so the feed
// holds its last good frame instead of flashing a half-loaded page.
var generation = 0
var holdUntil = Date.distantPast

func show(_ c: Config) {
    config = c
    generation += 1
    holdUntil = Date().addingTimeInterval(1.0)
    // Sized in points so the snapshot comes out at exactly width x height
    // pixels on this display. The wall lays itself out in vh/vw, so the
    // point size only sets sharpness, not layout.
    let scale = window.backingScaleFactor
    window.setContentSize(NSSize(width: CGFloat(c.width) / scale,
                                 height: CGFloat(c.height) / scale))
    web.load(URLRequest(url: c.url))
}

// The relay starts this helper while it is still starting itself, so the
// first load can lose that race; and a web view's content process can die
// under memory pressure mid-event. Either way: load the page again.
final class Reloader: NSObject, WKNavigationDelegate {
    func retry() { DispatchQueue.main.asyncAfter(deadline: .now() + 1) { show(config) } }
    func webView(_ w: WKWebView, didFailProvisionalNavigation n: WKNavigation!,
                 withError e: Error) { retry() }
    func webViewWebContentProcessDidTerminate(_ w: WKWebView) { retry() }
}
let reloader = Reloader()
web.navigationDelegate = reloader

let snapshot = WKSnapshotConfiguration()
snapshot.afterScreenUpdates = false
var dumped = 0

func capture() {
    lock.lock(); let wanted = receivers; lock.unlock()
    guard wanted, Date() >= holdUntil else {
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.25, execute: capture)
        return
    }
    let began = Date(), mine = generation, c = config
    web.takeSnapshot(with: snapshot) { image, _ in
        if mine == generation {
            let frame = render(image?.cgImage(forProposedRect: nil, context: nil, hints: nil), c)
            lock.lock(); latest = frame; lock.unlock()
            if !dumpDir.isEmpty {
                dumped += 1
                // "visible" here is what keeps the page animating at full rate.
                web.evaluateJavaScript("document.visibilityState") { v, _ in say("page is \(v ?? "?")") }
                writePNG(frame, "\(dumpDir)/frame\(dumped).png")
                say(String(format: "frame %d rendered in %.1f ms", dumped,
                           Date().timeIntervalSince(began) * 1000))
                if dumped == 8 { exit(0) }
                DispatchQueue.main.asyncAfter(deadline: .now() + 0.4, execute: capture)
                return
            }
        }
        // ponytail: one snapshot at a time. If a snapshot takes longer than a
        // frame (2160p at 59.94 can), the feed keeps its rate by repeating the
        // last frame. Move to an IOSurface capture if that ever shows.
        let frameSeconds = Double(c.fps_d) / Double(c.fps_n)
        let wait = max(0, frameSeconds - Date().timeIntervalSince(began))
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: capture)
    }
}

show(config)
if dumpDir.isEmpty {
    startSending()
    Thread.detachNewThread {
        while let line = readLine() {
            guard let c = Config(line) else { say("ignored a bad update"); continue }
            DispatchQueue.main.async { show(c); say("updated") }
        }
        exit(0)
    }
}
capture()
app.run()
