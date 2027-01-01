import SwiftUI

extension Color {
    init(hex: UInt32) {
        self.init(red: Double(hex >> 16 & 255) / 255, green: Double(hex >> 8 & 255) / 255, blue: Double(hex & 255) / 255)
    }
    init(_ light: UInt32, _ dark: UInt32) {
        self.init(uiColor: UIColor { UIColor(Color(hex: $0.userInterfaceStyle == .dark ? dark : light)) })
    }
    static let page = Color(0xFFF6EA, 0x12211F), card = Color(0xFFFFFF, 0x1C302D), ink = Color(0x2F2016, 0xFDF3E6)
    static let mute = Color(0x75604F, 0xB9C4BB), line = Color(0xF3E4D0, 0x2E4541), soft = Color(0xFDEBD3, 0x27403C)
    static let field = Color(0x0B7A75, 0x07514E), pin = Color(0x0B7A75, 0x7BE0D6)
    static let up = Color(0x187A34, 0x86E09A), down = Color(0xC8333A, 0xFF9C95)
    static let sun = Color(hex: 0xFFD24A), ginger = Color(hex: 0xFFA64D), cocoa = Color(hex: 0x4A2410)
    static let note = Color(0xFFE6A3, 0x4A3A10), noteInk = Color(0x5B4000, 0xFFE09A)

    static func signed(_ x: Double?) -> Color { (x ?? 0) > 0 ? .up : (x ?? 0) < 0 ? .down : .ink }
    static func token(_ symbol: String) -> Color {
        let known: [String: UInt32] = ["BTC": 0xF08A1C, "ETH": 0x6274D9, "BNB": 0xC99400, "SOL": 0x8A56E2, "XRP": 0x47617A,
            "DOGE": 0xB08D2E, "ADA": 0x2B62C9, "TRX": 0xD83A3A, "AVAX": 0xE04B4B, "LINK": 0x3D6BE0, "DOT": 0xD4338A,
            "ATOM": 0x575C93, "NEAR": 0x1A9A6C, "ETC": 0x3C9A4B, "PEPE": 0x4B9A3C, "ZEC": 0xC98A12]
        if let hex = known[symbol.coin] { return Color(hex: hex) }
        let hash = symbol.coin.unicodeScalars.reduce(7) { ($0 * 31 + Int($1.value)) % 360 }
        return Color(hue: Double(hash) / 360, saturation: 0.65, brightness: 0.62)
    }
}

/// Coloured header that runs under the status bar, with content on top of it.
struct Hero<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        VStack(alignment: .leading, spacing: 8) { content }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 20)
            .foregroundStyle(.white)
            .background(alignment: .bottom) {
                UnevenRoundedRectangle(bottomLeadingRadius: 36, bottomTrailingRadius: 36, style: .continuous)
                    .fill(Color.field).padding(.top, -1200)
            }
    }
}

struct Title: View {
    let text: String
    init(_ text: String) { self.text = text }
    var body: some View {
        Text(text).font(.system(.largeTitle, design: .rounded, weight: .heavy)).accessibilityAddTraits(.isHeader)
            .fixedSize(horizontal: false, vertical: true)
    }
}

struct Heading: View {
    let title: String
    var note: String?
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).font(.title2.weight(.heavy)).accessibilityAddTraits(.isHeader)
            if let note { Text(note).font(.subheadline).foregroundStyle(Color.mute) }
        }
        .frame(maxWidth: .infinity, alignment: .leading).padding(.top, 14)
    }
}

struct Token: View {
    let symbol: String
    var size: CGFloat = 46
    var body: some View {
        Text(symbol.prefix(1)).font(.system(size: size * 0.44, weight: .heavy, design: .rounded)).foregroundStyle(.white)
            .frame(width: size, height: size).background(Color.token(symbol), in: .circle)
            .overlay(Circle().strokeBorder(.white.opacity(0.38), lineWidth: size * 0.085)).accessibilityHidden(true)
    }
}

extension View {
    func card(_ padding: CGFloat = 18) -> some View {
        self.padding(padding).frame(maxWidth: .infinity, alignment: .leading)
            .background(Color.card, in: .rect(cornerRadius: 26, style: .continuous))
    }
}
