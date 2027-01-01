import Foundation

/// Mirror of `app.json`, written by `quant-trading export-app`. Read-only: the app decides nothing.
struct Snapshot: Codable {
    var generatedAtUtc: String
    var lastCycle: Cycle?
    var accounts: [Account]
    var vn: VnMarket?
    var alerts: [Signal]?
    var push: Bool?

    struct Cycle: Codable { var status: String }
}

/// Daily description of HOSE. Never a signal: the tested strategy was rejected.
struct VnMarket: Codable {
    var asof: String
    var index: Index
    var breadth: Breadth
    var strong, weak: [Stock]
    var research: Research
    var paper: VnPaper?

    struct Index: Codable {
        var close, sma200, fromHigh: Double
        var aboveSma200: Bool
        var r1, r20, r120, r250: Double?
        var curve: [Day]
    }
    struct Day: Codable { var t: String; var close: Double; var sma200: Double? }
    struct Breadth: Codable { var stocks, aboveMa200, upToday: Int }
    struct Stock: Codable, Identifiable {
        var code, name: String
        var close, valueBn, fromHigh: Double
        var r1, r20, r120: Double?
        var aboveMa200: Bool
        var id: String { code }
    }
    struct Research: Codable { var label, text: String }

    var day: Date? { "\(asof)T00:00:00+07:00".date }
    /// Holidays can close the market for over a week, so only a long silence counts as stale.
    var isOld: Bool { day.map { Date().timeIntervalSince($0) > 5 * 86400 } ?? true }
}

/// Forward paper run of the three-factor portfolio: an observation, its final test failed.
struct VnPaper: Codable {
    var start: String
    var equity, cashShare: Double
    var returnSinceStart, indexReturn: Double
    var weakMarket: Bool
    var nextReview: String
    var review: Review?
    var holdings: [Holding]
    var orders: [Order]
    var ranking: [Pick]
    var universe: Int
    var result: VnMarket.Research
    var closes: [String: Double]?

    enum CodingKeys: String, CodingKey {
        case start, equity, cashShare, indexReturn, weakMarket, nextReview, review, holdings, orders, ranking, universe, result, closes
        case returnSinceStart = "return"
    }
    struct Review: Codable { var date: String; var filled: Bool; var moves: [Move] }
    struct Move: Codable, Identifiable {
        var code, name: String
        var before, target: Double
        var id: String { code }
        var verb: String { target == 0 ? "Bán hết" : target < before ? "Bán bớt" : before > 0 ? "Mua thêm" : "Mua" }
    }
    struct Holding: Codable, Identifiable { var code, name: String; var weight: Double; var id: String { code } }
    struct Order: Codable { var code, date, side: String; var price, vnd: Double }
    struct Pick: Codable, Identifiable {
        var code, name: String
        var score, close, growth, trend, calm: Double
        var id: String { code }
    }
}

extension String {
    /// "2027-01-04" as "4/1", read as a date in Vietnam.
    var vnDay: String { "\(self)T00:00:00+07:00".dayText }
    var shortCompany: String {
        replacingOccurrences(of: #"^(Công [Tt]y|Ngân hàng|Tập đoàn).*?([Cc]ổ [Pp]hần|TNHH) "#, with: "", options: .regularExpression)
    }
}

struct Account: Codable, Identifiable, Hashable {
    var account, label, role: String
    var kind: String?
    var symbols: [String]
    var evidenceNote: String?
    var paperStartUtc: String?
    var nextCloseUtc: String?
    var nextRebalanceUtc: String?
    var equity, cash, returnPct, drawdownPct: Double
    var benchmarkReturnPct: Double?
    var btcReturnPct: Double?
    var curve: [Point]
    var symbolsState: [SymbolState]
    var trades: [ModelTrade]?
    var orders: [Order]?
    var holdings: [Holding]?
    var lastRebalance: Rebalance?

    var id: String { account }
    var isPortfolio: Bool { kind == "portfolio" }
    var isCandidate: Bool { role == "candidate" }
}

struct Point: Codable, Hashable { var t: String; var equity: Double; var benchmark: Double? }

struct SymbolState: Codable, Identifiable, Hashable {
    var symbol: String
    var lastClose: Double?
    var validUntilUtc: String?
    var outdated: Bool
    var position: Position?
    var advice: Advice
    var exitLevel: Double?
    var id: String { symbol }

    /// A signal is out of date once the candle after it should have been processed.
    var isOld: Bool {
        guard let until = validUntilUtc?.date else { return outdated }
        return outdated || Date() > until.addingTimeInterval(600)
    }
}

struct Position: Codable, Hashable {
    var entryPrice: Double
    var unrealizedUsdt: Double?
    var unrealizedPct: Double?
}

struct Advice: Codable, Hashable {
    var kind, headline: String
    var steps: [String]
    var conditions: [Condition]
}

struct Condition: Codable, Hashable { var label: String; var ok: Bool }

struct ModelTrade: Codable, Hashable {
    var t, symbol, side, status, text: String
    var price, notional, pnl: Double?
}

struct Order: Codable, Hashable {
    var timeUtc, symbol, side, reason: String
    var fillPrice, notional: Double
}

struct Holding: Codable, Hashable { var symbol: String; var weight: Double? }

struct Rebalance: Codable, Hashable {
    var t: String
    var filled: Bool
    var rows: [Row]
    struct Row: Codable, Hashable, Identifiable {
        var symbol, reason: String
        var target, before: Double
        var trade: Bool
        var id: String { symbol }
    }
}

// MARK: - Formatting

private let isoParser = ISO8601DateFormatter()
private let vi = Locale(identifier: "vi_VN")

extension String {
    /// Python writes up to microseconds, which ISO8601DateFormatter rejects: drop the fraction.
    var date: Date? {
        isoParser.date(from: replacingOccurrences(of: #"\.\d+"#, with: "", options: .regularExpression))
    }
    var coin: String { String(split(separator: "/").first ?? "") }
    var dayText: String { date?.formatted(.dateTime.day().month(.defaultDigits).locale(vi)) ?? "–" }
    var whenText: String {
        date?.formatted(.dateTime.weekday(.abbreviated).day().month(.defaultDigits).hour().minute().locale(vi)) ?? "–"
    }
}

enum Fmt {
    static func money(_ x: Double?) -> String {
        guard let x else { return "–" }
        return x.formatted(.number.precision(.fractionLength(0)).locale(vi))
    }
    static func price(_ x: Double?) -> String {
        guard let x else { return "–" }
        return abs(x) >= 10
            ? x.formatted(.number.precision(.fractionLength(2)).locale(vi))
            : x.formatted(.number.precision(.significantDigits(1...4)).locale(vi))
    }
    static func pct(_ x: Double?, _ digits: Int = 1) -> String {
        guard let x else { return "–" }
        let body = abs(x * 100).formatted(.number.precision(.fractionLength(digits)).locale(vi))
        return (x > 0 ? "+" : x < 0 ? "−" : "") + body + "%"
    }
    static func share(_ x: Double) -> String {
        (x * 100).formatted(.number.precision(.fractionLength(0...1)).locale(vi)) + "%"
    }
    static func left(until d: Date, from now: Date) -> String {
        let m = max(0, Int((d.timeIntervalSince(now) / 60).rounded(.up)))
        return m >= 2880 ? "\(m / 1440) ngày" : m >= 60 ? "\(m / 60) giờ \(m % 60) phút" : "\(m) phút"
    }
}
