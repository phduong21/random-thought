import SwiftUI

@main
struct TinHieuApp: App {
    @State private var store = Store()
    var body: some Scene {
        WindowGroup {
            RootView().environment(store).fontDesign(.rounded).foregroundStyle(Color.ink)
        }
    }
}

enum Tab: String { case today, mix, account }
enum Market: String { case crypto, vn }

struct RootView: View {
    @Environment(Store.self) private var store
    @Environment(\.scenePhase) private var phase
    @State private var tab = Tab(rawValue: ProcessInfo.processInfo.environment["TAB"] ?? "") ?? .today
    @AppStorage("market") private var market = Market.crypto
    @AppStorage("account") private var chosen = ""

    var body: some View {
        TabView(selection: $tab) {
            screen { TodayView(tab: $tab, chosen: $chosen) } vn: { VietnamView { tab = .mix } }
                .tabItem { Label("Hôm nay", systemImage: "calendar") }.tag(Tab.today)
            screen { MixView() } vn: { VnPicksView() }.tabItem { Label("Danh mục", systemImage: "chart.pie.fill") }.tag(Tab.mix)
            screen { AccountView(chosen: $chosen) } vn: { VnPicksView() }
                .tabItem { Label("Tài khoản", systemImage: "chart.line.uptrend.xyaxis") }.tag(Tab.account)
        }
        .tint(Color.pin)
        .task(id: phase) {
            // refresh on opening the app and every 5 minutes while it is on screen
            while phase == .active, !Task.isCancelled {
                await store.load()
                try? await Task.sleep(for: .seconds(300))
            }
        }
    }

    private func screen(@ViewBuilder _ content: @escaping () -> some View, @ViewBuilder vn: @escaping () -> some View) -> some View {
        ScrollView {
            VStack(spacing: 0) {
                MarketSwitch(market: $market)
                    .padding(.horizontal, 20).padding(.top, 8).padding(.bottom, 20)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .zIndex(1)  // the header colour below is drawn up past the status bar
                if market == .vn { vn() } else if store.data == nil { Waiting(failed: store.failed) } else { content() }
                Text("Mô phỏng bằng tiền ảo. App không đặt lệnh thật và không phải lời khuyên đầu tư."
                    + (store.data.map { "\nCập nhật \($0.generatedAtUtc.whenText)" } ?? ""))
                    .font(.footnote).foregroundStyle(Color.mute).multilineTextAlignment(.center).padding(24)
            }
        }
        .refreshable { await store.load() }
        .background(Color.page)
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
