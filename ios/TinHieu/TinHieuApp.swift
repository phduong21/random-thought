import SwiftUI

@main
struct TinHieuApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    var body: some Scene {
        WindowGroup {
            RootView().environment(Store.shared).environment(Ledger.shared).environment(Notifier.shared)
                .fontDesign(.rounded).foregroundStyle(Color.ink)
        }
    }
}

enum Tab: String { case today, mix, book, account }
enum Market: String { case crypto, vn }

struct RootView: View {
    @Environment(Store.self) private var store
    @Environment(Notifier.self) private var notifier
    @Environment(\.scenePhase) private var phase
    @State private var tab = Tab(rawValue: ProcessInfo.processInfo.environment["TAB"] ?? "") ?? .today
    @State private var settings = false
    @AppStorage("market") private var market = Market.crypto
    @AppStorage("account") private var chosen = ""

    var body: some View {
        TabView(selection: $tab) {
            screen { TodayView(tab: $tab, chosen: $chosen) } vn: { VietnamView { tab = .mix } }
                .tabItem { Label("Hôm nay", systemImage: "calendar") }.tag(Tab.today)
            screen { MixView() } vn: { VnPicksView() }.tabItem { Label("Danh mục", systemImage: "chart.pie.fill") }.tag(Tab.mix)
            screen { BookView(vn: false) } vn: { BookView(vn: true) }
                .tabItem { Label("Sổ của tôi", systemImage: "book.closed.fill") }.tag(Tab.book)
            screen { AccountView(chosen: $chosen) } vn: { VnPicksView() }
                .tabItem { Label("Thuật toán", systemImage: "chart.line.uptrend.xyaxis") }.tag(Tab.account)
        }
        .tint(Color.pin)
        .sheet(isPresented: $settings) { SettingsView() }
        .onChange(of: notifier.opened) { _, value in
            guard let value else { return }
            market = value == "vn" ? .vn : .crypto; tab = .today; notifier.opened = nil
        }
        .task(id: phase) {
            if phase == .background { AppDelegate.scheduleRefresh() }
            guard phase == .active else { return }
            await notifier.refreshStatus()
            // while on screen: prices every 20 seconds, signals every 2 minutes
            var n = 0
            while !Task.isCancelled {
                if n % 6 == 0 { await store.load() } else { await store.loadPrices() }
                n += 1
                try? await Task.sleep(for: .seconds(20))
            }
        }
    }

    private func screen(@ViewBuilder _ content: @escaping () -> some View, @ViewBuilder vn: @escaping () -> some View) -> some View {
        ScrollView {
            VStack(spacing: 0) {
                HStack {
                    MarketSwitch(market: $market)
                    Spacer()
                    Button { settings = true } label: {
                        Image(systemName: "gearshape.fill").font(.title3).foregroundStyle(.white)
                            .frame(width: 46, height: 46).background(.black.opacity(0.18), in: .circle)
                    }.accessibilityLabel("Cài đặt")
                }
                    .padding(.horizontal, 20).padding(.top, 8).padding(.bottom, 20)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .zIndex(1)  // the header colour below is drawn up past the status bar
                if market == .vn { vn() } else if store.data == nil { Waiting(failed: store.failed) } else { content() }
                Text("Tín hiệu từ thuật toán, không phải lời khuyên đầu tư. App không đặt lệnh, bạn tự quyết định."
                    + (store.data.map { "\nCập nhật \($0.generatedAtUtc.whenText)" } ?? ""))
                    .font(.footnote).foregroundStyle(Color.mute).multilineTextAlignment(.center).padding(24)
            }
        }
        .refreshable { await store.load() }
        .background(Color.page)
        .modifier(StatusBarCover())
    }
}

/// Keeps the clock readable once the coloured header has scrolled away.
struct StatusBarCover: ViewModifier {
    @State private var shown = false
    func body(content: Content) -> some View {
        if #available(iOS 18, *) {
            content
                .onScrollGeometryChange(for: Bool.self) { $0.contentOffset.y + $0.contentInsets.top > 300 } action: { _, now in
                    withAnimation(.easeOut(duration: 0.2)) { shown = now }
                }
                .overlay(alignment: .top) {
                    Color.clear.frame(height: 0).frame(maxWidth: .infinity)
                        .background(Color.page.opacity(shown ? 0.94 : 0), ignoresSafeAreaEdges: .top).allowsHitTesting(false)
                }
        } else { content }
    }
}

struct MarketSwitch: View {
    @Binding var market: Market
    var body: some View {
        HStack(spacing: 0) {
            ForEach([(Market.crypto, "Crypto"), (.vn, "Cổ phiếu VN")], id: \.1) { value, name in
                Button { withAnimation(.snappy) { market = value } } label: {
                    Text(name).font(.subheadline.weight(.bold)).padding(.horizontal, 16).frame(minHeight: 38)
                        .foregroundStyle(market == value ? Color.cocoa : .white)
                        .background(market == value ? Color.sun : .clear, in: .capsule).contentShape(.capsule)
                }
                .buttonStyle(.plain).accessibilityAddTraits(market == value ? .isSelected : [])
            }
        }
        .padding(4).background(.black.opacity(0.18), in: .capsule)
    }
}

struct Waiting: View {
    let failed: Bool
    var body: some View {
        Hero {
            Title(failed ? "Chưa kết nối được" : "Đang tải…")
            if failed { Text("Kiểm tra mạng rồi kéo xuống để thử lại.") }
            Cat(mood: failed ? .lost : .sleep).frame(maxWidth: 340).frame(maxWidth: .infinity)
        }
    }
}
