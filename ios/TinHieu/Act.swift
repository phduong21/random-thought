import SwiftUI

/// "What do I do now": the signals of one market, or a clear "nothing".
struct TodoSection: View {
    @Environment(Store.self) private var store
    @Environment(Ledger.self) private var ledger
    @Environment(Notifier.self) private var notifier
    let vn: Bool

    var body: some View {
        let todo = ledger.todo(store.data?.alerts ?? [], vn: vn)
        if !notifier.allowed { AskCard() }
        if !todo.isEmpty {
            Heading(title: "Việc cần làm", note: vn ? "Đặt lệnh giới hạn đầu phiên tới, đừng mua nếu đang kịch trần. Cổ phiếu về sau 2 ngày làm việc nên chưa bán được ngay." : nil)
            ForEach(todo) { SignalCard(signal: $0) }
        }
    }
}

struct AskCard: View {
    @Environment(Notifier.self) private var notifier
    @Environment(\.openURL) private var openURL
    var body: some View {
        Button {
            if notifier.decided { openURL(URL(string: UIApplication.openNotificationSettingsURLString)!) } else { Task { await notifier.ask() } }
        } label: {
            HStack(spacing: 14) {
                Image(systemName: "bell.badge.fill").font(.title2)
                VStack(alignment: .leading) {
                    Text("Bật thông báo").fontWeight(.heavy)
                    Text("Để Mướp gọi bạn khi có điểm mua hoặc cần bán").font(.footnote)
                }
                Spacer()
            }
            .multilineTextAlignment(.leading).foregroundStyle(Color.cocoa).padding(18)
            .background(Color.sun, in: .rect(cornerRadius: 26, style: .continuous))
        }.buttonStyle(.plain).padding(.top, 14)
    }
}

struct SignalCard: View {
    @Environment(Store.self) private var store
    @Environment(Ledger.self) private var ledger
    let signal: Signal
    @State private var buying = false
    @State private var selling: Trade?

    private var live: Double? { signal.isVn ? nil : store.prices[signal.symbol] }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Token(symbol: signal.symbol)
                VStack(alignment: .leading, spacing: 0) {
                    Text("\(verb) \(signal.symbol)").font(.title2.weight(.heavy))
                    if let n = signal.name { Text(n.shortCompany).font(.footnote).foregroundStyle(Color.mute).lineLimit(1) }
                }
                Spacer()
                if let live {
                    VStack(alignment: .trailing, spacing: 0) {
                        Text("giá lúc này").font(.caption).foregroundStyle(Color.mute)
                        Text(Fmt.price(live)).fontWeight(.bold).monospacedDigit()
                    }
                }
            }
            if signal.isBuy { buy } else { Text(signal.body) }
            HStack(spacing: 10) {
                Button(signal.isBuy ? "Tôi đã mua" : "Tôi đã bán") {
                    if signal.isBuy { buying = true } else { selling = ledger.open.first { $0.symbol == signal.symbol } }
                }.buttonStyle(Big(filled: true))
                Button("Bỏ qua") { withAnimation { ledger.skip(signal) } }.buttonStyle(Big(filled: false))
            }
        }
        .card().overlay { RoundedRectangle(cornerRadius: 26, style: .continuous).strokeBorder(Color.sun, lineWidth: 4) }
        .sheet(isPresented: $buying) { BuySheet(signal: signal, price: live ?? signal.refPrice) }
        .sheet(item: $selling) { SellSheet(trade: $0, price: live ?? signal.refPrice) }
    }

    private var verb: String { ["BUY": "Mua", "SELL": "Bán hết", "TRIM": "Bán bớt", "STOP": "Cắt lỗ"][signal.kind] ?? signal.kind }

    @ViewBuilder private var buy: some View {
        if let live, let low = signal.low, let high = signal.high {
            let ok = live >= low && live <= high
            Label(ok ? "Giá đang trong vùng mua" : live > high ? "Giá đã chạy quá vùng mua, bỏ qua" : "Giá đã rơi dưới vùng mua, bỏ qua",
                  systemImage: ok ? "checkmark.circle.fill" : "xmark.circle.fill")
                .fontWeight(.bold).foregroundStyle(ok ? Color.up : Color.down)
        }
        VStack(spacing: 11) {
            if let low = signal.low, let high = signal.high { line("Vùng mua", "\(price(low)) – \(price(high))") }
            if let stop = signal.stop { line("Cắt lỗ", "\(price(stop)) (\(Fmt.pct(stop / signal.refPrice - 1)))", .down) }
            line("Chốt lời", "app báo khi cần bán")
            amount
            line("Còn hạn", signal.expires.date.map { Fmt.left(until: $0, from: Date()) } ?? "–")
        }
        if !signal.isVn {
            Text("Mua xong đặt luôn lệnh cắt lỗ trên sàn. Cách này chỉ thắng khoảng 3/10 lệnh, lãi đến từ vài lệnh lớn, nên đừng chốt sớm.")
                .font(.footnote).foregroundStyle(Color.mute)
        }
    }

    @ViewBuilder private var amount: some View {
        let share = Fmt.share(signal.share ?? 0)
        if let q = signal.quantity(capital: ledger.capital(vn: signal.isVn)) {
            line("Số lượng", q > 0 ? "\(Trade.quantity(q, vn: signal.isVn)) ≈ \(Trade.amount(q * signal.refPrice, vn: signal.isVn))" : "vốn chưa đủ 1 cổ phiếu")
        } else {
            line("Số tiền", "\(share) vốn (nhập vốn ở phần cài đặt)")
        }
    }
    private func price(_ x: Double) -> String { Trade.price(x, vn: signal.isVn) }
    private func line(_ name: String, _ value: String, _ color: Color = .ink) -> some View {
        HStack(alignment: .firstTextBaseline) {
            Text(name).foregroundStyle(Color.mute)
            Spacer(minLength: 12)
            Text(value).fontWeight(.bold).monospacedDigit().foregroundStyle(color).multilineTextAlignment(.trailing)
        }
    }
}

struct Big: ButtonStyle {
    let filled: Bool
    func makeBody(configuration c: Configuration) -> some View {
        c.label.fontWeight(.heavy).frame(maxWidth: .infinity, minHeight: 50)
            .foregroundStyle(filled ? .white : Color.ink).background(filled ? Color.field : Color.soft, in: .capsule)
            .opacity(c.isPressed ? 0.7 : 1)
    }
}

// MARK: - Entry forms

struct NumberRow: View {
    let name: String
    let unit: String
    @Binding var value: Double
    var body: some View {
        LabeledContent(name) {
            HStack(spacing: 4) {
                TextField("0", value: $value, format: .number.precision(.fractionLength(0...6)).locale(Locale(identifier: "vi_VN")))
                    .keyboardType(.decimalPad).multilineTextAlignment(.trailing).fontWeight(.bold)
                Text(unit).foregroundStyle(.secondary)
            }
        }
    }
}

struct BuySheet: View {
    @Environment(Ledger.self) private var ledger
    @Environment(\.dismiss) private var dismiss
    let signal: Signal?
    @State private var vn: Bool
    @State private var symbol: String
    @State private var price: Double
    @State private var quantity: Double
    @State private var stop: Double

    init(signal: Signal, price: Double) {
        self.signal = signal
        _vn = State(initialValue: signal.isVn); _symbol = State(initialValue: signal.symbol); _price = State(initialValue: price)
        _quantity = State(initialValue: signal.quantity(capital: Ledger.shared.capital(vn: signal.isVn)) ?? 0)
        _stop = State(initialValue: signal.stop(for: price) ?? 0)
    }
    /// A purchase made without a signal of this app.
    init(vn: Bool) {
        signal = nil
        _vn = State(initialValue: vn); _symbol = State(initialValue: vn ? "" : "BTC")
        _price = State(initialValue: 0); _quantity = State(initialValue: 0); _stop = State(initialValue: 0)
    }

    var body: some View {
        NavigationStack {
            Form {
                if signal == nil {
                    if vn { TextField("Mã cổ phiếu", text: $symbol).textInputAutocapitalization(.characters).autocorrectionDisabled() }
                    else { Picker("Coin", selection: $symbol) { Text("BTC").tag("BTC"); Text("ETH").tag("ETH") } }
                }
                Section {
                    NumberRow(name: "Giá mua thật", unit: vn ? "đ" : "USDT", value: $price)
                    NumberRow(name: "Số lượng", unit: vn ? "cp" : symbol, value: $quantity)
                    NumberRow(name: "Cắt lỗ", unit: vn ? "đ" : "USDT", value: $stop)
                } footer: {
                    if stop > 0, price > stop, quantity > 0 {
                        Text("Nếu dính cắt lỗ, bạn mất khoảng \(Trade.amount((price - stop) * quantity, vn: vn)), chưa kể phí.")
                    } else if price > 0, stop >= price { Text("Mức cắt lỗ phải thấp hơn giá mua.") }
                }
            }
            .onChange(of: price) { if let s = signal?.stop(for: price) { stop = vn ? s.rounded() : (s * 100).rounded() / 100 } }
            .navigationTitle(signal == nil ? "Ghi lệnh đã mua" : "Đã mua \(symbol)").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Hủy") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Lưu") {
                        ledger.add(Trade(market: vn ? "vn" : "crypto", symbol: symbol.uppercased(), buyPrice: price, quantity: quantity, stop: stop), from: signal)
                        dismiss()
                    }.disabled(price <= 0 || quantity <= 0 || stop <= 0 || stop >= price || symbol.isEmpty)
                }
            }
        }.presentationDetents([.medium, .large])
    }
}

struct SellSheet: View {
    @Environment(Ledger.self) private var ledger
    @Environment(\.dismiss) private var dismiss
    let trade: Trade
    @State var price: Double
    var body: some View {
        NavigationStack {
            Form {
                Section { NumberRow(name: "Giá bán thật", unit: trade.isVn ? "đ" : "USDT", value: $price) } footer: {
                    if price > 0 { Text("Kết quả sau phí ước tính: \(Trade.amount(trade.profit(at: price), vn: trade.isVn)) (\(Fmt.pct(trade.change(at: price))))") }
                }
            }
            .navigationTitle("Đã bán \(trade.symbol)").navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Hủy") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("Lưu") { ledger.sell(trade, price: price); dismiss() }.disabled(price <= 0) }
            }
        }.presentationDetents([.medium])
    }
}

// MARK: - My trades

struct BookView: View {
    @Environment(Store.self) private var store
    @Environment(Ledger.self) private var ledger
    let vn: Bool
    @State private var adding = false
    @State private var selling: Trade?

    private func price(_ t: Trade) -> Double? { store.prices[t.symbol] }

    var body: some View {
        let open = ledger.open.filter { $0.isVn == vn }, closed = ledger.closed.filter { $0.isVn == vn }
        let now = open.reduce(0.0) { $0 + (price($1).map($1.profit(at:)) ?? 0) }
        let done = closed.reduce(0.0) { $0 + $1.profit(at: $1.sellPrice ?? $1.buyPrice) }
        Hero {
            Title(open.isEmpty ? "Bạn chưa giữ gì" : "Bạn đang giữ \(open.count) mã")
            Text(open.isEmpty ? "Khi mua theo tín hiệu, bấm “Tôi đã mua” để Mướp canh giúp."
                 : "Đang \(now >= 0 ? "lãi" : "lỗ") \(Trade.amount(abs(now), vn: vn)) sau phí ước tính")
            Cat(mood: open.isEmpty ? .sleep : .happy).frame(maxWidth: 300).frame(maxWidth: .infinity)
        }
        VStack(spacing: 12) {
            Notice()
            if !open.isEmpty { Heading(title: "Đang giữ") }
            ForEach(open) { card($0) }
            Button("Ghi lệnh đã mua") { adding = true }.buttonStyle(Big(filled: open.isEmpty)).padding(.top, 14)
            if !closed.isEmpty {
                Heading(title: "Đã bán", note: "Tổng sau phí ước tính: \(Trade.amount(done, vn: vn))")
                VStack(spacing: 12) {
                    ForEach(closed) { t in
                        let p = t.sellPrice ?? t.buyPrice
                        if t.id != closed.first?.id { Divider().overlay(Color.line) }
                        HStack {
                            VStack(alignment: .leading) {
                                Text(t.symbol).fontWeight(.heavy)
                                Text("\(t.price(t.buyPrice)) → \(t.price(p))").font(.footnote).foregroundStyle(Color.mute)
                            }
                            Spacer()
                            Text(Trade.amount(t.profit(at: p), vn: vn)).fontWeight(.bold).foregroundStyle(Color.signed(t.profit(at: p)))
                        }.monospacedDigit().contextMenu { Button("Xóa", role: .destructive) { ledger.delete(t) } }
                    }
                }.card()
            }
        }
        .padding(.horizontal, 20)
        .sheet(isPresented: $adding) { BuySheet(vn: vn) }
        .sheet(item: $selling) { SellSheet(trade: $0, price: price($0) ?? $0.buyPrice) }
    }

    private func card(_ t: Trade) -> some View {
        let p = price(t), exit = t.isVn ? nil : store.exitLevel(t.symbol)
        let sellNow = (store.data?.alerts ?? []).first { $0.symbol == t.symbol && !$0.isBuy && $0.isActive && ($0.time.date ?? .distantPast) > t.bought }
        return VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Token(symbol: t.symbol)
                VStack(alignment: .leading, spacing: 0) {
                    Text(t.symbol).font(.title3.weight(.heavy))
                    Text("\(Trade.quantity(t.quantity, vn: t.isVn)) · mua \(t.price(t.buyPrice))").font(.footnote).foregroundStyle(Color.mute)
                }
                Spacer()
                if let p {
                    VStack(alignment: .trailing, spacing: 0) {
                        Text(Fmt.pct(t.change(at: p))).font(.title3.weight(.heavy)).foregroundStyle(Color.signed(t.change(at: p)))
                        Text(t.price(p)).font(.footnote).foregroundStyle(Color.mute)
                    }.monospacedDigit()
                }
            }
            Text(advice(t, p, exit, sellNow)).fontWeight(.semibold)
                .foregroundStyle(sellNow != nil || (p ?? .infinity) <= t.stop ? Color.down : Color.ink)
            HStack {
                level("Cắt lỗ", t.price(t.stop))
                if let exit { level(exit > t.buyPrice ? "Mức bán (đã có lãi)" : "Mức bán", t.price(exit)) }
            }
            Button("Tôi đã bán") { selling = t }.buttonStyle(Big(filled: sellNow != nil))
        }.card().contextMenu { Button("Xóa khỏi sổ", role: .destructive) { ledger.delete(t) } }
    }

    private func advice(_ t: Trade, _ p: Double?, _ exit: Double?, _ sell: Signal?) -> String {
        if let sell { return sell.kind == "TRIM" ? "Bán bớt theo tín hiệu mới nhất" : "Bán hết theo tín hiệu mới nhất" }
        if let p, p <= t.stop { return "Giá đã dưới mức cắt lỗ, bán theo kế hoạch" }
        if let exit { return "Giữ. Bán khi một nến 4 giờ đóng dưới \(t.price(max(exit, t.stop)))" }
        return "Giữ. Bán khi chạm cắt lỗ hoặc khi Mướp báo mã rớt khỏi top 15"
    }
    private func level(_ name: String, _ value: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(name).font(.caption).foregroundStyle(Color.mute)
            Text(value).fontWeight(.bold).monospacedDigit()
        }.frame(maxWidth: .infinity, alignment: .leading).padding(12).background(Color.soft, in: .rect(cornerRadius: 16))
    }
}

// MARK: - Settings

struct SettingsView: View {
    @Environment(Store.self) private var store
    @Environment(Ledger.self) private var ledger
    @Environment(Notifier.self) private var notifier
    @Environment(\.dismiss) private var dismiss
    @State private var copied = false

    var body: some View {
        @Bindable var ledger = ledger
        NavigationStack {
            Form {
                Section {
                    NumberRow(name: "Crypto", unit: "USDT", value: $ledger.capitalCrypto)
                    NumberRow(name: "Cổ phiếu VN", unit: "đ", value: $ledger.capitalVn)
                } header: { Text("Vốn của bạn") } footer: { Text("Dùng để tính số lượng mỗi lệnh. Chỉ lưu trên máy này.") }
                Section {
                    LabeledContent("Thông báo", value: notifier.allowed ? "đã bật" : "đang tắt")
                    if !notifier.allowed { Button("Bật thông báo") { Task { await notifier.ask() } } } else { Button("Gửi thử sau 3 giây") { notifier.test() } }
                    LabeledContent("Đẩy từ máy chủ", value: store.data?.push == true ? "đã bật" : "chưa cài")
                    if let token = notifier.deviceToken {
                        Button(copied ? "Đã chép" : "Chép mã thiết bị") { UIPasteboard.general.string = token; copied = true }
                    }
                } footer: {
                    Text(store.data?.push == true ? "Tín hiệu được đẩy thẳng đến máy này."
                         : "Khi chưa cài đẩy từ máy chủ, iOS chỉ cho app tự kiểm tra thỉnh thoảng, nên thông báo có thể đến trễ vài giờ.")
                }
                Section {
                    Text("Tín hiệu đến từ thuật toán, không phải lời khuyên đầu tư. BTC và ETH: qua được lần kiểm cuối nhưng bằng chứng yếu. Cổ phiếu VN: chọn mã tốt hơn ngẫu nhiên nhưng thua VNINDEX giai đoạn 2023–2026.")
                        .font(.footnote)
                } header: { Text("Cần biết") }
            }
            .navigationTitle("Cài đặt").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Xong") { dismiss() } } }
            .task { await notifier.refreshStatus() }
        }
    }
}
