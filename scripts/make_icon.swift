// Rozan's icon: light shining through a small window (rozan). Drawn from shapes, no artwork files.
// Two variants: "light" (warm cream tile, terracotta window; the default: Dock, Finder, Chrome extension) and
// "dark" (warm charcoal tile, glowing window; the floating bubble uses it when macOS is in dark mode).
//   swift scripts/make_icon.swift iconset <out.iconset>      app icon sizes, light (then: iconutil -c icns)
//   swift scripts/make_icon.swift extension <dir>            icon16/32/48/128.png for the Chrome extension, light
//   swift scripts/make_icon.swift bubble <dir>               bubble-light.png / bubble-dark.png (round, 2x)
//   swift scripts/make_icon.swift ui <dir>                   rozan.png for the web UI (sidebar logo)
//   swift scripts/make_icon.swift preview <dir>              icon-light.png / icon-dark.png at 1024 px
import AppKit

func rgb(_ r: Int, _ g: Int, _ b: Int, _ a: CGFloat = 1) -> NSColor {
    NSColor(srgbRed: CGFloat(r) / 255, green: CGFloat(g) / 255, blue: CGFloat(b) / 255, alpha: a)
}

enum Variant { case light, dark }
enum Shape { case tile, square, circle }   // tile: macOS icon with margin; square: full bleed; circle: the bubble (now full bleed too)

func rrect(_ r: NSRect, _ radius: CGFloat) -> NSBezierPath { NSBezierPath(roundedRect: r, xRadius: radius, yRadius: radius) }

func draw(_ s: CGFloat, _ v: Variant, _ shape: Shape) {
    guard let ctx = NSGraphicsContext.current?.cgContext else { return }
    // The icon is the window itself: no tile behind it. Tile (app icon): macOS margin; bubble and square
    // (16/32 px toolbar): full size (the bubble view draws its own shadow).
    let inset = shape == .tile ? s * 0.1 : 0
    let frame = NSRect(x: inset, y: inset, width: s - 2 * inset, height: s - 2 * inset)
    let u = frame.width / 56
    let dark = v == .dark
    let small = s < 40                                    // 16/32 px: fewer details
    NSGraphicsContext.current?.saveGraphicsState()
    // frame: terracotta, lighter at the top, with a soft shadow (and a warm glow in dark mode)
    NSGraphicsContext.current?.saveGraphicsState()
    let sh = NSShadow()
    sh.shadowBlurRadius = (shape == .tile ? 3 : 0) * u; sh.shadowOffset = NSSize(width: 0, height: -1.2 * u)
    sh.shadowColor = dark ? rgb(0, 0, 0, 0.45) : rgb(120, 55, 30, 0.3); sh.set()
    let framePath = rrect(frame, 13 * u)
    rgb(214, 112, 78).setFill(); framePath.fill()
    NSGraphicsContext.current?.restoreGraphicsState()
    let outline = framePath
    NSGradient(colors: [rgb(238, 150, 112), rgb(214, 112, 78), rgb(188, 88, 58)], atLocations: [0, 0.5, 1], colorSpace: .sRGB)!
        .draw(in: framePath, angle: -90)
    // recess inside the frame
    let rim = 5 * u
    let inner = frame.insetBy(dx: rim, dy: rim)
    let innerPath = rrect(inner, 9 * u)
    NSGradient(colors: [rgb(176, 78, 50), rgb(200, 98, 66)])!.draw(in: innerPath, angle: -90)
    NSGraphicsContext.current?.saveGraphicsState()                     // light spilling through the bars
    innerPath.addClip()
    let spill = NSPoint(x: inner.midX - inner.width * 0.12, y: inner.midY + inner.height * 0.12)
    NSGradient(colors: [rgb(255, 214, 170, 0.95), rgb(246, 160, 118, 0.7), rgb(220, 120, 84, 0)], atLocations: [0, 0.5, 1],
               colorSpace: .sRGB)!.draw(fromCenter: spill, radius: 0, toCenter: spill, radius: inner.width * 0.75, options: [])
    NSGraphicsContext.current?.restoreGraphicsState()
    // the light: four panes, glowing warm from the top left
    let pad = (small ? 3 : 2.6) * u, gap = (small ? 2.6 : 1.7) * u
    let lit = inner.insetBy(dx: pad, dy: pad)
    let pw = (lit.width - gap) / 2
    let panes = NSBezierPath()
    for (ix, iy) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
        panes.append(rrect(NSRect(x: lit.minX + CGFloat(ix) * (pw + gap), y: lit.minY + CGFloat(iy) * (pw + gap), width: pw, height: pw),
                           (small ? 2 : 4) * u))
    }
    NSGraphicsContext.current?.saveGraphicsState()
    panes.addClip()
    let from = NSPoint(x: lit.minX + lit.width * 0.3, y: lit.maxY - lit.height * 0.3)
    NSGradient(colors: [rgb(255, 250, 236), rgb(255, 226, 186), rgb(248, 182, 140), rgb(236, 150, 112)],
               atLocations: [0, 0.35, 0.75, 1], colorSpace: .sRGB)!
        .draw(fromCenter: from, radius: 0, toCenter: from, radius: lit.width * 1.05, options: [.drawsAfterEndingLocation])
    if !small {                                                        // a soft diagonal sheen of light
        let band = NSBezierPath()
        band.move(to: NSPoint(x: lit.minX - 10 * u, y: lit.maxY - 2 * u)); band.line(to: NSPoint(x: lit.minX + 8 * u, y: lit.maxY + 10 * u))
        band.line(to: NSPoint(x: lit.maxX + 10 * u, y: lit.minY + 6 * u)); band.line(to: NSPoint(x: lit.maxX - 6 * u, y: lit.minY - 10 * u))
        band.close()
        rgb(255, 255, 255, 0.16).setFill(); band.fill()
    }
    NSGraphicsContext.current?.restoreGraphicsState()
    if !small {
        // glass over the window: a faint sheet with a bright top edge
        let glass = rrect(inner.insetBy(dx: 1.2 * u, dy: 1.2 * u), 8 * u)
        NSGradient(colors: [rgb(255, 255, 255, 0.22), rgb(255, 255, 255, 0.04)])!.draw(in: glass, angle: -60)
        glass.lineWidth = 0.6 * u; rgb(255, 240, 225, 0.55).setStroke(); glass.stroke()
        framePath.lineWidth = 0.5 * u; rgb(255, 210, 185, 0.6).setStroke(); framePath.stroke()
    }
    NSGraphicsContext.current?.restoreGraphicsState()
    _ = (ctx, outline)
}

func png(_ px: Int, _ v: Variant, _ shape: Shape) -> Data {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4,
                               hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    draw(CGFloat(px), v, shape)
    NSGraphicsContext.restoreGraphicsState()
    return rep.representation(using: .png, properties: [:])!
}

let mode = CommandLine.arguments[1], out = URL(fileURLWithPath: CommandLine.arguments[2])
try? FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
func write(_ d: Data, _ name: String) { try! d.write(to: out.appendingPathComponent(name)) }
switch mode {
case "iconset":
    for (name, px) in [("16x16", 16), ("16x16@2x", 32), ("32x32", 32), ("32x32@2x", 64), ("128x128", 128), ("128x128@2x", 256),
                       ("256x256", 256), ("256x256@2x", 512), ("512x512", 512), ("512x512@2x", 1024)] {
        write(png(px, .light, .tile), "icon_\(name).png")
    }
case "extension":
    for px in [16, 32, 48, 128] { write(png(px, .light, px >= 48 ? .tile : .square), "icon\(px).png") }
case "bubble":
    write(png(104, .light, .circle), "bubble-light.png"); write(png(104, .dark, .circle), "bubble-dark.png")
case "ui":
    write(png(128, .light, .square), "rozan.png")
case "preview":
    write(png(1024, .light, .tile), "icon-light.png"); write(png(1024, .dark, .tile), "icon-dark.png")
    write(png(208, .light, .circle), "bubble-light.png"); write(png(208, .dark, .circle), "bubble-dark.png")
default:
    fatalError("mode: iconset | extension | bubble | ui | preview")
}
