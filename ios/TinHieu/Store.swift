import Foundation
import Observation

/// Loads the published snapshot and keeps the last good copy on disk for offline use.
@MainActor @Observable
final class Store {
    private(set) var data: Snapshot?
    private(set) var failed = false

    private let url = URL(string: ProcessInfo.processInfo.environment["SNAPSHOT_URL"]
        ?? "https://phduong21.github.io/random-thought/app.json")!
    private let file = URL.cachesDirectory.appending(path: "snapshot.json")

    init() {
        if let saved = try? Data(contentsOf: file) { data = try? Self.decode(saved) }
    }

    func load() async {
        do {
            var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData)
            request.timeoutInterval = 20
            let (body, response) = try await URLSession.shared.data(for: request)
            guard (response as? HTTPURLResponse)?.statusCode == 200 else { throw URLError(.badServerResponse) }
            data = try Self.decode(body)
            failed = false
            try? body.write(to: file, options: .atomic)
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
