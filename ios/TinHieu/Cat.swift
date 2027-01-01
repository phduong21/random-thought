import SwiftUI

/// The mascot's face follows the real state: asleep = nothing to do, awake with a coin = a signal.
struct Cat: View {
    enum Mood { case sleep, happy, alert, lost, study }
    let mood: Mood
    @Environment(\.accessibilityReduceMotion) private var still

    var body: some View {
        TimelineView(.animation(minimumInterval: 1 / 30, paused: still)) { time in
            Canvas { context, size in
                var c = context
                c.scaleBy(x: size.width / 320, y: size.width / 320)
                draw(&c, still ? 0 : time.date.timeIntervalSinceReferenceDate)
            }
        }
        .aspectRatio(320 / 172, contentMode: .fit)
        .accessibilityHidden(true)
    }

    private func draw(_ c: inout GraphicsContext, _ t: Double) {
        let ginger = Color(hex: 0xFFA64D), stripe = Color(hex: 0xE8842B), fur = Color(hex: 0xFFF0DA)
        let dark = Color(hex: 0x4A2410), pink = Color(hex: 0xFF8F8F), page = Color(hex: 0xD9C7B0)
        func fill(_ d: String, _ color: Color, _ g: GraphicsContext) { g.fill(Path(svg: d), with: .color(color)) }
        func line(_ d: String, _ color: Color, _ w: CGFloat, _ g: GraphicsContext) {
            g.stroke(Path(svg: d), with: .color(color), style: .init(lineWidth: w, lineCap: .round, lineJoin: .round))
        }
        func oval(_ x: CGFloat, _ y: CGFloat, _ rx: CGFloat, _ ry: CGFloat, _ color: Color, _ g: GraphicsContext) {
            g.fill(Path(ellipseIn: CGRect(x: x - rx, y: y - ry, width: 2 * rx, height: 2 * ry)), with: .color(color))
        }
        func coin(_ x: CGFloat, _ y: CGFloat, _ k: CGFloat) {
            var g = c
            g.translateBy(x: x, y: y); g.scaleBy(x: k, y: k)
            let gold = Color(hex: 0xE8A91D)
            oval(0, 0, 24, 24, gold, g); oval(0, -3, 24, 24, .sun, g); oval(0, -3, 18, 18, gold, g); oval(0, -3, 15, 15, .sun, g)
            fill("M0 -12l2.8 5.7 6.2 .9 -4.5 4.4 1.1 6.2L0 2.3l-5.6 2.9 1.1 -6.2L-9 -5.4l6.2 -.9z", gold, g)
        }

        var tail = c
        tail.translateBy(x: 238, y: 152); tail.rotate(by: .degrees(4 * sin(t * 1.3))); tail.translateBy(x: -238, y: -152)
        line("M238 152q56 4 52 -40q-2 -20 -19 -16", ginger, 22, tail)

        var body = c
        let breath = 1 + 0.012 * sin(t * 1.6)
        body.translateBy(x: 0, y: 176); body.scaleBy(x: 1, y: breath); body.translateBy(x: 0, y: -176)
        fill("M76 176v-40q4 -68 90 -68 88 0 88 76v32z", ginger, body)
        line("M182 70q7 12 3 24M206 77q7 12 2 24M228 91q5 11 0 21", stripe, 8, body)

        fill("M68 92l-3 -46q1 -9 9 -4l34 22zM168 92l3 -46q-1 -9 -9 -4l-34 22z", ginger, c)
        fill("M75 74l-1 -19 15 10zM161 74l1 -19 -15 10z", pink, c)
        oval(118, 103, 59, 47, ginger, c)
        line("M118 58v17M104 60l3 13M132 60l-3 13", stripe, 7, c)
        oval(118, 121, 28, 19, fur, c)
        oval(76, 115, 9, 9, pink.opacity(0.75), c); oval(160, 115, 9, 9, pink.opacity(0.75), c)
        fill("M111 110h14q-1 8 -7 8t-7 -8z".replacingOccurrences(of: "t-7 -8", with: "q-6 0 -7 -8"), dark, c)

        switch mood {
        case .sleep: line("M88 100q9 8 18 0M130 100q9 8 18 0", dark, 4, c)
        case .happy: line("M88 103q9 -11 18 0M130 103q9 -11 18 0", dark, 4, c)
        default:
            let blink = !still && t.truncatingRemainder(dividingBy: 4.5) < 0.14
            if blink { line("M89 100h17M131 100h17", dark, 4, c) } else {
                for x in [97.0, 139.0] { oval(x, 99, 8.5, 8.5, dark, c); oval(x + 3, 96, 3, 3, .white, c) }
            }
        }
        line("M118 118v3M107 123q5.5 6 11 -2 5.5 8 11 2", dark, 4, c)
        if mood == .lost {
            line("M84 88l14 -6M152 88l-14 -6", dark, 4, c)
            c.draw(Text("?").font(.system(size: 42, weight: .heavy, design: .rounded)).foregroundStyle(.white), at: CGPoint(x: 198, y: 38))
        }
        if mood == .study {
            for x in [97.0, 139.0] { c.stroke(Path(ellipseIn: CGRect(x: x - 15, y: 84, width: 30, height: 30)), with: .color(dark), lineWidth: 3.5) }
            line("M112 97q6 -4 12 0", dark, 3.5, c)
            fill("M60 172v-30q30 -8 58 4 28 -12 58 -4v30z", .white, c)
            line("M118 146v26", page, 3, c); line("M74 153q16 -2 32 3M130 156q16 -5 32 -3", page, 4, c)
        }
        if mood == .alert { coin(208, 128 + 1.5 * sin(t * 2.4), 1.1) }
        if mood == .happy { coin(119, 152, 0.8) }
        oval(mood == .study ? 64 : 90, 164, 18, 11, fur, c)
        oval(mood == .study ? 172 : mood == .alert ? 184 : 148, mood == .alert ? 152 : 164, 18, 11, fur, c)
        if mood == .sleep {
            for (i, z) in [(190.0, 46.0, 20.0), (210, 29, 26), (234, 16, 32)].enumerated() {
                let wave = sin(t * 1.5 - Double(i) * 0.9)
                c.draw(Text("z").font(.system(size: z.2, weight: .heavy, design: .rounded)).foregroundStyle(.white.opacity(0.78 + 0.22 * wave)),
                       at: CGPoint(x: z.0, y: z.1 - 3 * wave))
            }
        }
    }
}

struct Paw: Shape {
    func path(in r: CGRect) -> Path {
        var p = Path()
        for (x, y, rx, ry) in [(4.5, 12.0, 3.5, 4.6), (11, 5.5, 3.7, 5), (19, 5.5, 3.7, 5), (25.5, 12, 3.5, 4.6)] {
            p.addEllipse(in: CGRect(x: x - rx, y: y - ry, width: 2 * rx, height: 2 * ry))
        }
        p.addPath(Path(svg: "M15 12c5 0 9 6 9 10 0 3 -2 5 -5 5 -2 0 -2.5 -1 -4 -1q-1.5 0 -4 1c-3 0 -5 -2 -5 -5 0 -4 4 -10 9 -10z"))
        return p.applying(.init(scaleX: r.width / 30, y: r.height / 28))
    }
}

extension Path {
    /// Small SVG path reader: M L H V Q C Z, absolute and relative, with repeated arguments.
    init(svg: String) {
        self.init()
        let pattern = #/[A-Za-z]|-?(?:\d+\.?\d*|\.\d+)/#
        var tokens = svg.matches(of: pattern).map { String($0.output) }[...]
        var at = CGPoint.zero, start = CGPoint.zero, command: Character = "M"
        func number() -> CGFloat { CGFloat(Double(tokens.popFirst() ?? "0") ?? 0) }
        while let first = tokens.first {
            if let letter = first.first, letter.isLetter { command = letter; tokens.removeFirst() }
            let base = command.isLowercase ? at : .zero
            func point() -> CGPoint { let x = number(); return CGPoint(x: base.x + x, y: base.y + number()) }
            switch command.uppercased() {
            case "M": at = point(); start = at; move(to: at); command = command == "m" ? "l" : "L"
            case "L": at = point(); addLine(to: at)
            case "H": at.x = base.x + number(); addLine(to: at)
            case "V": at.y = base.y + number(); addLine(to: at)
            case "Q": let c = point(); at = point(); addQuadCurve(to: at, control: c)
            case "C": let a = point(), b = point(); at = point(); addCurve(to: at, control1: a, control2: b)
            case "Z": closeSubpath(); at = start
            default: assertionFailure("unsupported path command \(command)"); return
            }
        }
    }
}
