import SwiftUI

/// A purchase the user made and typed in. It stays on this phone.
struct Trade: Codable, Identifiable {
    var id = UUID()
    var market, symbol: String
    var buyPrice, quantity, stop: Double
    var bought = Date()
    var sellPrice: Double?
    var sold: Date?

    var isVn: Bool { market == "vn" }
    /// Share of the trade value paid in fees and tax for buying and selling.
    var costRate: Double { isVn ? 0.004 : 0.002 }
    func profit(at price: Double) -> Double { (price - buyPrice) * quantity - costRate * buyPrice * quantity }
    func change(at price: Double) -> Double { price / buyPrice - 1 }
    func price(_ x: Double) -> String { Trade.price(x, vn: isVn) }

    static func price(_ x: Double, vn: Bool) -> String { vn ? Fmt.money(x) + "đ" : Fmt.price(x) }
    static func amount(_ x: Double, vn: Bool) -> String { vn ? Fmt.money(x) + "đ" : x.formatted(.number.precision(.fractionLength(2)).locale(Locale(identifier: "vi_VN"))) + " USDT" }
    /// Whole shares in lots of 100, or an odd lot (1-99, limit orders only); coins to 5 decimals.
    static func round(_ q: Double, vn: Bool) -> Double {
        vn ? (q >= 100 ? (q / 100).rounded(.down) * 100 : q.rounded(.down)) : (q * 1e5).rounded(.down) / 1e5
    }
    /// HOSE price steps: 10, 50 or 100 dong, rounded down.
    static func tick(_ p: Double) -> Double {
        let step: Double = p < 10_000 ? 10 : p < 50_000 ? 50 : 100
        return (p / step + 1e-6).rounded(.down) * step
    }
    static func quantity(_ q: Double, vn: Bool) -> String {
        vn ? Fmt.money(q) + (q < 100 ? " cổ phiếu (lô lẻ)" : " cổ phiếu") : q.formatted(.number.precision(.fractionLength(0...5)).locale(Locale(identifier: "vi_VN")))
    }
}

@MainActor @Observable
final class Ledger {
    static let shared = Ledger()
    private(set) var trades: [Trade] = [] { didSet { save() } }
    private(set) var skipped: Set<String> = [] { didSet { UserDefaults.standard.set(Array(skipped.suffix(300)), forKey: "skipped") } }
    var capitalCrypto: Double { didSet { UserDefaults.standard.set(capitalCrypto, forKey: "capitalCrypto") } }
    var capitalVn: Double { didSet { UserDefaults.standard.set(capitalVn, forKey: "capitalVn") } }

    private let file = URL.documentsDirectory.appending(path: "trades.json")

    private init() {
        capitalCrypto = UserDefaults.standard.double(forKey: "capitalCrypto")
        capitalVn = UserDefaults.standard.double(forKey: "capitalVn")
        skipped = Set(UserDefaults.standard.stringArray(forKey: "skipped") ?? [])
        if let d = try? Data(contentsOf: file) { trades = (try? JSONDecoder().decode([Trade].self, from: d)) ?? [] }
    }

    var open: [Trade] { trades.filter { $0.sold == nil } }
    var closed: [Trade] { trades.filter { $0.sold != nil }.sorted { $0.sold! > $1.sold! } }
    func holds(_ symbol: String) -> Bool { open.contains { $0.symbol == symbol } }
    func capital(vn: Bool) -> Double { vn ? capitalVn : capitalCrypto }

    func add(_ t: Trade, from signal: Signal?) { trades.append(t); if let signal { skipped.insert(signal.id) } }
    func sell(_ t: Trade, price: Double) {
        guard let i = trades.firstIndex(where: { $0.id == t.id }) else { return }
        trades[i].sellPrice = price; trades[i].sold = Date()
    }
    func delete(_ t: Trade) { trades.removeAll { $0.id == t.id } }
    func skip(_ s: Signal) { skipped.insert(s.id) }

    /// Buys not yet answered, and sells of something the user says they hold.
    func todo(_ signals: [Signal], vn: Bool) -> [Signal] {
        signals.filter { $0.isVn == vn && $0.isActive && !skipped.contains($0.id) && ($0.isBuy || holds($0.symbol)) }
    }

    private func save() {
        try? JSONEncoder().encode(trades).write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    }
}
