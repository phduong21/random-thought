import Foundation
import Observation

/// Loads the published snapshot and keeps the last good copy on disk for offline use.
@MainActor @Observable
final class Store {
    private(set) var data: Snapshot?
    private(set) var failed = false
    private(set) var live: [String: Double] = [:]

    static let shared = Store()

    /// Best known price per symbol: live for coins, the last close for stocks (in dong).
    var prices: [String: Double] {
        var out = (data?.vn?.paper?.closes ?? [:]).mapValues { $0 * 1000 }
        for s in data?.accounts.flatMap(\.symbolsState) ?? [] { if let p = s.lastClose { out[s.symbol.coin] = p } }
        return out.merging(live) { _, new in new }
    }

    /// The moving sell level of a trend trade.
    func exitLevel(_ coin: String) -> Double? {
        data?.accounts.first(where: \.isCandidate)?.symbolsState.first { $0.symbol.coin == coin }?.exitLevel
    }

    func loadPrices() async {
        let new = await LivePrice.fetch(["BTC", "ETH"])
        if !new.isEmpty { live = new }
    }

    private let url = URL(string: ProcessInfo.processInfo.environment["SNAPSHOT_URL"]
        ?? "https://phduong21.github.io/random-thought/app.json")!
    private let file = URL.cachesDirectory.appending(path: "snapshot.json")

    init() {
        if let saved = try? Data(contentsOf: file) { data = try? Self.decode(saved) }
    }

    func load() async {
        await loadPrices()
        do {
            var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
            request.timeoutInterval = 20
            let (body, response) = try await URLSession.shared.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            data = try Self.decode(body)
            failed = false
            try? body.write(to: file, options: .atomic)
            if let data { Notifier.shared.announce(data, ledger: .shared, prices: prices) }
        } catch is CancellationError {
        } catch let error as URLError where error.code == .cancelled {
        } catch {
            failed = true
        }
    }

    private static func decode(_ body: Data) throws -> Snapshot {
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        return try decoder.decode(Snapshot.self, from: body)
    }
}
