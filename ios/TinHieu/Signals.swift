import BackgroundTasks
import SwiftUI
import UserNotifications

/// Something to do now, written by the server from a recorded decision of the algorithm.
struct Signal: Codable, Identifiable, Hashable {
    var id, market, symbol, kind, time, expires, title, body: String
    var name: String?
    var refPrice: Double
    var low, high, stop, stopDistance, stopShare, share: Double?

    var isBuy: Bool { kind == "BUY" }
    var isVn: Bool { market == "vn" }
    var isActive: Bool { (expires.date ?? .distantPast) > Date() }

    /// The stop for the price actually paid: the algorithm keeps the distance, not the level.
    func stop(for price: Double) -> Double? {
        if let d = stopDistance { return price - d }
        if let s = stopShare { return Trade.tick(price * (1 - s)) }
        return stop
    }
    func quantity(capital: Double) -> Double? {
        guard let share, capital > 0, refPrice > 0 else { return nil }
        return Trade.round(capital * share / refPrice, vn: isVn)
    }
}

/// Live BTC/ETH prices straight from Binance's public market data.
enum LivePrice {
    private struct Ticker: Decodable { var symbol, price: String }
    static func fetch(_ coins: [String]) async -> [String: Double] {
        let list = coins.map { "\"\($0)USDT\"" }.joined(separator: ",")
        var url = URLComponents(string: "https://data-api.binance.vision/api/v3/ticker/price")!
        url.queryItems = [URLQueryItem(name: "symbols", value: "[\(list)]")]
        guard let (data, _) = try? await URLSession.shared.data(from: url.url!),
              let rows = try? JSONDecoder().decode([Ticker].self, from: data) else { return [:] }
        return Dictionary(rows.compactMap { r in Double(r.price).map { (String(r.symbol.dropLast(4)), $0) } }, uniquingKeysWith: { a, _ in a })
    }
}

// MARK: - Notifications

final class AppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    static let refreshTask = "com.duongpham.muop.refresh"

    func application(_ app: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        BGTaskScheduler.shared.register(forTaskWithIdentifier: Self.refreshTask, using: .main) { task in
            Self.scheduleRefresh()
            let work = Task { @MainActor in
                await Store.shared.load()
                task.setTaskCompleted(success: !Store.shared.failed)
            }
            task.expirationHandler = { work.cancel() }
        }
        Task { @MainActor in
            if await Notifier.shared.refreshStatus() { app.registerForRemoteNotifications() }
        }
        return true
    }

    /// iOS decides the real moment; this only says "not before the next 4-hour candle is done".
    static func scheduleRefresh() {
        let request = BGAppRefreshTaskRequest(identifier: refreshTask)
        let step = 4 * 3600.0, now = Date().timeIntervalSince1970
        request.earliestBeginDate = Date(timeIntervalSince1970: (now / step).rounded(.up) * step + 300)
        try? BGTaskScheduler.shared.submit(request)
    }

    func application(_ app: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        Task { @MainActor in Notifier.shared.deviceToken = token.map { String(format: "%02x", $0) }.joined() }
    }
    func application(_ app: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        Task { @MainActor in Notifier.shared.deviceToken = nil }
    }

    func userNotificationCenter(_ c: UNUserNotificationCenter, willPresent n: UNNotification) async -> UNNotificationPresentationOptions {
        [.banner, .list, .sound]
    }
    func userNotificationCenter(_ c: UNUserNotificationCenter, didReceive r: UNNotificationResponse) async {
        let market = r.notification.request.content.userInfo["market"] as? String
        await MainActor.run { Notifier.shared.opened = market }
        await Store.shared.load()
    }
}

@MainActor @Observable
final class Notifier {
    static let shared = Notifier()
    var deviceToken: String?
    var allowed = false
    var decided = true
    /// Market of a notification that was just tapped.
    var opened: String?

    private var seen: [String] {
        get { UserDefaults.standard.stringArray(forKey: "seenSignals") ?? [] }
        set { UserDefaults.standard.set(Array(newValue.suffix(300)), forKey: "seenSignals") }
    }

    @discardableResult func refreshStatus() async -> Bool {
        let s = await UNUserNotificationCenter.current().notificationSettings().authorizationStatus
        allowed = s == .authorized || s == .provisional
        decided = s != .notDetermined
        return allowed
    }

    func ask() async {
        _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])
        guard await refreshStatus() else { return }
        UIApplication.shared.registerForRemoteNotifications()
        await Store.shared.load()  // announce what is already waiting
    }

    func test() {
        post(id: "test", title: "Mướp kêu thử một tiếng", body: "Thông báo hoạt động. Khi có tín hiệu, bạn sẽ thấy vùng mua và mức cắt lỗ ở đây.", market: "crypto", delay: 3)
    }

    /// Announces new signals, unless the server already pushes them to this phone, and the user's
    /// own positions that fell to their stop.
    func announce(_ data: Snapshot, ledger: Ledger, prices: [String: Double]) {
        guard allowed else { return }
        var known = Set(seen)
        let pushed = data.push == true && deviceToken != nil
        let fresh = (data.alerts ?? []).filter { $0.isActive && !known.contains($0.id) }
        fresh.forEach { known.insert($0.id) }
        let wanted = pushed ? [] : fresh.filter { $0.isBuy || ledger.holds($0.symbol) }
        let vn = wanted.filter(\.isVn)
        for s in wanted where !s.isVn || vn.count == 1 { post(id: s.id, title: s.title, body: s.body, market: s.market) }
        if vn.count > 1 {
            let buys = vn.filter(\.isBuy).map(\.symbol), sells = vn.filter { !$0.isBuy }.map(\.symbol)
            let parts = [sells.isEmpty ? nil : "Bán \(sells.joined(separator: ", "))", buys.isEmpty ? nil : "Mua \(buys.joined(separator: ", "))"]
            post(id: vn[0].id, title: "Cổ phiếu VN: \(vn.count) việc cho phiên tới",
                 body: parts.compactMap { $0 }.joined(separator: ". ") + ". Mở app xem giá mua và mức cắt lỗ.", market: "vn")
        }
        for t in ledger.open {
            guard let price = prices[t.symbol], price <= t.stop else { continue }
            let id = "mine:\(t.id):stop"
            if known.insert(id).inserted {
                post(id: id, title: "\(t.symbol) đã xuống dưới mức cắt lỗ của bạn",
                     body: "Giá \(t.price(price)), cắt lỗ \(t.price(t.stop)). Nếu chưa bán thì bán theo kế hoạch.", market: t.market)
            }
        }
        seen = seen.filter(known.contains) + known.subtracting(seen)
    }

    private func post(id: String, title: String, body: String, market: String, delay: Double = 1) {
        let c = UNMutableNotificationContent()
        c.title = title; c.body = body; c.sound = .default; c.interruptionLevel = .timeSensitive
        c.userInfo = ["market": market]
        UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: c,
            trigger: UNTimeIntervalNotificationTrigger(timeInterval: delay, repeats: false)))
    }
}
