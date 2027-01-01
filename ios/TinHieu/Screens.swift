import Charts
import SwiftUI

struct Notice: View {
    @Environment(Store.self) private var store
    var body: some View {
        if store.failed, let data = store.data {
            note("Không kết nối được. Đang hiện bản lưu lúc \(data.generatedAtUtc.whenText).")
        } else if let cycle = store.data?.lastCycle, cycle.status != "OK" {
            note("Lần cập nhật gần nhất gặp lỗi, số liệu có thể thiếu.")
        }
    }
    private func note(_ text: String) -> some View { NoteBox { Text(text) } }
}

struct NoteBox<Content: View>: View {
    @ViewBuilder let content: Content
    var body: some View {
        content.font(.subheadline).foregroundStyle(Color.noteInk).padding(.horizontal, 18).padding(.vertical, 14)
            .frame(maxWidth: .infinity, alignment: .leading).background(Color.note, in: .rect(cornerRadius: 22, style: .continuous))
            .padding(.top, 14)
    }
}

// MARK: - Today

struct TodayView: View {
    @Environment(Store.self) private var store
    @Binding var tab: Tab
    @Binding var chosen: String
    @Environment(Ledger.self) private var ledger
    @State private var showObserved = false

    static let words = ["BUY": "Mua", "SELL": "Bán", "HOLD": "Giữ", "WAIT": "Đứng ngoài", "BLOCKED": "Tạm nghỉ",
                        "STOPPED": "Dính stop", "NO_DATA": "Chưa có dữ liệu"]

    var body: some View {
        let accounts = store.data?.accounts ?? []
        let candidates = accounts.filter(\.isCandidate), observed = accounts.filter { !$0.isCandidate && !$0.isPortfolio }
        let states = candidates.flatMap(\.symbolsState)
        let (title, mood) = verdict(states)
        Hero {
            Title(title)
            TimelineView(.periodic(from: .now, by: 30)) { now in
                if let next = candidates.first?.nextCloseUtc?.date, next > now.date {
                    Text("Nến 4 giờ tiếp theo đóng sau \(Text(Fmt.left(until: next, from: now.date)).bold())")
                } else { Text("Đang chờ nến mới") }
            }
            Cat(mood: mood).frame(maxWidth: 340).frame(maxWidth: .infinity)
        }
        VStack(spacing: 12) {
            Notice()
            TodoSection(vn: false)
            if let a = candidates.first {
                HStack(spacing: 12) {
                    figure("Thuật toán", Fmt.pct(a.returnPct), "từ \(a.paperStartUtc?.dayText ?? "–")")
                    figure("Nếu chỉ mua và giữ", Fmt.pct(a.benchmarkReturnPct), "cùng thời gian")
                }.padding(.top, 16)
            }
            Heading(title: "Ứng viên đang theo dõi", note: "Đã qua kiểm định, nhưng bằng chứng còn yếu")
            ForEach(states) { CoinCard(state: $0) }
            if let mix = accounts.first(where: \.isPortfolio) { mixLink(mix) }
            DisclosureGroup(isExpanded: $showObserved) {
                Text("Các coin này đã bị loại hoặc chưa kiểm định. Đừng dùng làm tín hiệu.")
                    .font(.subheadline).foregroundStyle(Color.mute).frame(maxWidth: .infinity, alignment: .leading).padding(.top, 8)
                ForEach(observed) { a in
                    Divider().overlay(Color.line)
                    Button { chosen = a.account; tab = .account } label: {
                        HStack(spacing: 12) {
                            Token(symbol: a.symbols.first ?? "?", size: 36)
                            VStack(alignment: .leading) {
                                Text((a.symbols.first ?? "").coin).fontWeight(.semibold)
                                if let s = a.symbolsState.first {
                                    Text(s.isOld ? "Đã cũ" : Self.words[s.advice.kind] ?? "").font(.subheadline).foregroundStyle(Color.mute)
                                }
                            }
                            Spacer()
                            Text(Fmt.pct(a.returnPct)).fontWeight(.semibold).monospacedDigit().foregroundStyle(Color.signed(a.returnPct))
                        }.contentShape(.rect)
                    }.buttonStyle(.plain)
                }
            } label: { Text("\(observed.count) coin chỉ quan sát").fontWeight(.bold).foregroundStyle(Color.ink) }
                .card()
        }.padding(.horizontal, 20)
    }

    private func verdict(_ states: [SymbolState]) -> (String, Cat.Mood) {
        let todo = ledger.todo(store.data?.alerts ?? [], vn: false)
        if !todo.isEmpty {
            let names = { (buy: Bool) in todo.filter { $0.isBuy == buy }.map(\.symbol).joined(separator: ", ") }
            let parts = [names(false).isEmpty ? nil : "Cần bán \(names(false))", names(true).isEmpty ? nil : "Có điểm mua \(names(true))"]
            return (parts.compactMap { $0 }.joined(separator: ". "), .alert)
        }
        let live = states.filter { !$0.isOld }, act = live.filter { ["BUY", "SELL"].contains($0.advice.kind) }
        let held = states.filter { $0.position != nil }
        if live.isEmpty { return ("Mèo chưa có tin mới", .lost) }
        if !act.isEmpty {
            return (act.map { "\(Self.words[$0.advice.kind]!) \($0.symbol.coin)" }.joined(separator: ", ") + " ở nến mới", .alert)
        }
        let mood = store.failed ? Cat.Mood.lost : held.isEmpty ? .sleep : .happy
        return held.isEmpty ? ("Đứng ngoài, hôm nay cứ nghỉ", mood)
            : ("Giữ \(held.map(\.symbol.coin).joined(separator: " và ")), không cần làm gì", mood)
    }

    private func figure(_ name: String, _ value: String, _ note: String) -> some View {
        VStack(alignment: .leading, spacing: 1) {
            Text(name).font(.footnote).foregroundStyle(Color.mute)
            Text(value).font(.title.weight(.heavy)).monospacedDigit().minimumScaleFactor(0.7).lineLimit(1)
            Text(note).font(.footnote).foregroundStyle(Color.mute)
        }.card(16).accessibilityElement(children: .combine)
    }

    private func mixLink(_ mix: Account) -> some View {
        let waiting = mix.lastRebalance.map { r in r.filled ? 0 : r.rows.filter(\.trade).count } ?? 0
        return Button { tab = .mix } label: {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(waiting > 0 ? "\(waiting) thay đổi tỷ trọng chờ khớp" : "Danh mục tuần này đã cân xong").fontWeight(.heavy)
                    Text("Chỉ quan sát · cân lại \(mix.nextRebalanceUtc?.whenText ?? "–")").font(.footnote)
                }
                Spacer()
                Text(Fmt.pct(mix.returnPct)).fontWeight(.heavy).monospacedDigit()
            }
            .multilineTextAlignment(.leading).foregroundStyle(Color.cocoa).padding(18)
            .background(Color.sun, in: .rect(cornerRadius: 26, style: .continuous))
        }.buttonStyle(.plain)
    }
}

struct CoinCard: View {
    let state: SymbolState
    private let short = ["Giá đóng trên EMA chậm": "Giá trên đường xu hướng", "EMA nhanh nằm trên EMA chậm": "Đà ngắn hạn tăng",
                         "Giá đóng vượt đỉnh của các nến trước": "Vượt đỉnh gần nhất"]

    var body: some View {
        let advice = state.advice, acts = !state.isOld && ["BUY", "SELL"].contains(advice.kind)
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Token(symbol: state.symbol)
                VStack(alignment: .leading, spacing: 0) {
                    Text(state.symbol.coin).font(.title3.weight(.heavy))
                    Text(state.isOld ? "Tín hiệu đã cũ, đừng làm theo" : advice.headline)
                        .font(.subheadline.weight(acts ? .heavy : .medium)).foregroundStyle(acts ? Color.pin : Color.mute)
                }
                Spacer()
                Text(Fmt.price(state.lastClose)).fontWeight(.bold).monospacedDigit()
            }
            if !state.isOld {
                ForEach(advice.steps, id: \.self) { Text($0).font(.subheadline).foregroundStyle(acts || advice.kind == "HOLD" ? Color.ink : Color.mute) }
            }
            if let p = state.position {
                Text("Giá mua \(Fmt.price(p.entryPrice)) · \(Text(Fmt.pct(p.unrealizedPct)).bold().foregroundStyle(Color.signed(p.unrealizedPct))) (\(Fmt.money(p.unrealizedUsdt)) USDT)")
                    .font(.subheadline).padding(.horizontal, 14).padding(.vertical, 10)
                    .frame(maxWidth: .infinity, alignment: .leading).background(Color.soft, in: .rect(cornerRadius: 16))
            }
            if !advice.conditions.isEmpty, advice.kind != "HOLD" {
                HStack(alignment: .top, spacing: 8) {
                    ForEach(advice.conditions, id: \.self) { c in
                        VStack(spacing: 5) {
                            Paw().fill(c.ok ? Color.ginger : Color.line).frame(width: 30, height: 28)
                            Text("\(c.ok ? "Đạt" : "Chưa"): \(short[c.label] ?? c.label)").font(.footnote)
                                .foregroundStyle(c.ok ? Color.ink : Color.mute).multilineTextAlignment(.center)
                        }.frame(maxWidth: .infinity).accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .card()
        .overlay { if acts { RoundedRectangle(cornerRadius: 26, style: .continuous).strokeBorder(Color.sun, lineWidth: 4) } }
    }
}

// MARK: - Portfolio

struct MixView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let a = store.data?.accounts.first(where: \.isPortfolio) { content(a) } else { Hero { Title("Chưa có danh mục").padding(.bottom, 28) } }
    }

    @ViewBuilder private func content(_ a: Account) -> some View {
        let cash = a.cash / a.equity, holdings = a.holdings ?? []
        let now = Dictionary(holdings.map { ($0.symbol, $0.weight ?? 0) }, uniquingKeysWith: +)
        let rows = a.lastRebalance?.rows ?? [], top = max(0.05, rows.map { max($0.target, now[$0.symbol] ?? 0) }.max() ?? 0)
        Hero {
            Title(cash > 0.995 ? "Đang giữ toàn bộ tiền mặt" : "\(Fmt.share(1 - cash)) trong coin, \(Fmt.share(cash)) tiền mặt")
            Text("Cân lại lần tới: \(a.nextRebalanceUtc?.whenText ?? "–")")
            bubbles(cash, holdings).padding(.top, 12).padding(.bottom, 28)
        }
        VStack(spacing: 12) {
            Notice()
            NoteBox { Text("\(Text("Chỉ quan sát, đã bị loại ở kiểm định.").bold()) Danh mục giảm rủi ro tốt nhưng chưa chứng minh được là có lãi.") }
            Heading(title: "Tỷ trọng từng coin", note: a.lastRebalance.map { "Thanh là hiện tại, vạch là mục tiêu ngày \($0.t.dayText)\($0.filled ? "" : ", lệnh chờ khớp")" })
            ForEach(rows) { WeightCard(row: $0, now: now[$0.symbol] ?? 0, top: top, filled: a.lastRebalance?.filled ?? true) }
        }.padding(.horizontal, 20)
    }

    /// Circle area is proportional to the weight; together they fit the row.
    private func bubbles(_ cash: Double, _ holdings: [Holding]) -> some View {
        let sum = sqrt(max(0, cash)) + holdings.reduce(0) { $0 + sqrt($1.weight ?? 0) }
        func size(_ w: Double) -> CGFloat { min(150, sqrt(max(0, w)) / max(sum, 0.01) * 300) }
        return HStack(alignment: .bottom, spacing: 4) {
            Circle().fill(Color.sun).frame(width: size(cash), height: size(cash))
                .overlay { Text("Tiền mặt\n\(Fmt.share(cash))").font(.headline).foregroundStyle(Color.cocoa).multilineTextAlignment(.center) }
            ForEach(holdings, id: \.self) { h in
                let w = h.weight ?? 0
                Circle().fill(Color.token(h.symbol)).frame(width: size(w), height: size(w))
                    .overlay(Circle().strokeBorder(.white.opacity(0.4), lineWidth: 3))
                    .overlay { if w > 0.045 { Text(h.symbol.coin).font(.caption.weight(.heavy)).minimumScaleFactor(0.5).lineLimit(1).padding(4) } }
            }
        }.frame(maxWidth: .infinity).accessibilityHidden(true)
    }
}

struct WeightCard: View {
    let row: Rebalance.Row
    let now, top: Double
    let filled: Bool
    @State private var open = false

    private var verb: String {
        if !row.trade { return now > 0 ? "giữ nguyên" : "quá nhỏ, bỏ qua" }
        let what = row.target == 0 ? "bán hết" : row.target < row.before ? "bán bớt" : row.before > 0 ? "mua thêm" : "mua mới"
        return (filled ? "đã " : "sẽ ") + what
    }

    var body: some View {
        VStack(spacing: 12) {
            HStack(spacing: 12) {
                Token(symbol: row.symbol, size: 36)
                Text(row.symbol.coin).fontWeight(.bold)
                Spacer()
                Text("\(Text(Fmt.share(now)).bold()) \(Text("/ \(Fmt.share(row.target))").foregroundStyle(Color.mute))").monospacedDigit()
            }
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.soft)
                    Capsule().fill(Color.ginger).frame(width: g.size.width * now / top)
                    Capsule().fill(Color.ink).frame(width: 5, height: 22).offset(x: max(0, g.size.width * row.target / top - 5))
                }
            }.frame(height: 14).accessibilityLabel("Hiện tại \(Fmt.share(now)), mục tiêu \(Fmt.share(row.target))")
            DisclosureGroup(isExpanded: $open) {
                Text(row.reason).font(.subheadline).foregroundStyle(Color.mute).frame(maxWidth: .infinity, alignment: .leading).padding(.top, 6)
            } label: { Text(verb).font(.subheadline).foregroundStyle(Color.mute) }
        }.card()
    }
}

// MARK: - Account

struct AccountView: View {
    @Environment(Store.self) private var store
    @Binding var chosen: String

    var body: some View {
        let accounts = store.data?.accounts ?? []
        if let a = accounts.first(where: { $0.account == chosen }) ?? accounts.first {
            Hero {
                Menu {
                    Picker("Chọn tài khoản", selection: Binding(get: { a.account }, set: { chosen = $0 })) {
                        ForEach(accounts) { Text($0.label).tag($0.account) }
                    }
                } label: {
                    HStack { Text(a.label).fontWeight(.bold); Spacer(); Image(systemName: "chevron.down").fontWeight(.bold) }
                        .padding(.horizontal, 20).frame(minHeight: 50).background(.black.opacity(0.18), in: .capsule)
                }
                Title("\(Fmt.money(a.equity)) USDT").monospacedDigit().padding(.top, 8)
                Text("Tài khoản mẫu · \(Fmt.pct(a.returnPct, 2)) từ \(a.paperStartUtc?.dayText ?? "–")")
                chart(a).frame(height: 190).padding(.top, 8).padding(.bottom, 24)
            }
            VStack(spacing: 12) {
                Notice()
                Heading(title: "So với không làm gì")
                VStack(spacing: 12) {
                    compare("Theo thuật toán", a.returnPct)
                    compare(a.isPortfolio ? "Giỏ đều top 10" : "Chỉ mua và giữ", a.benchmarkReturnPct)
                    if a.isPortfolio { compare("Chỉ giữ BTC", a.btcReturnPct) }
                    LabeledContent("Đang dưới đỉnh vốn") { Text(Fmt.pct(a.drawdownPct, 2)).fontWeight(.heavy).foregroundStyle(Color.ink) }
                    Divider().overlay(Color.line)
                    LabeledContent("Tiền mặt") { Text(Fmt.money(a.cash)).fontWeight(.heavy).foregroundStyle(Color.ink) }
                }.monospacedDigit().card()
                if let note = a.evidenceNote {
                    DisclosureGroup { Text(note).font(.subheadline).foregroundStyle(Color.mute).padding(.top, 8) } label: {
                        Text("Mức độ tin cậy").fontWeight(.bold).foregroundStyle(Color.ink)
                    }.card()
                }
                history(a)
            }.padding(.horizontal, 20)
        }
    }

    private func compare(_ name: String, _ value: Double?) -> some View {
        VStack(spacing: 12) {
            LabeledContent(name) { Text(Fmt.pct(value, 2)).fontWeight(.heavy).foregroundStyle(Color.signed(value)) }
            Divider().overlay(Color.line)
        }
    }

    private func chart(_ a: Account) -> some View {
        let points = a.curve.compactMap { p in p.t.date.map { ($0, p) } }
        let values = a.curve.flatMap { [$0.equity, $0.benchmark ?? $0.equity] }
        let low = values.min() ?? 0, high = max(values.max() ?? 1, low + 1), pad = (high - low) * 0.12
        return Chart {
            ForEach(points, id: \.0) { date, p in
                if let b = p.benchmark {
                    LineMark(x: .value("Ngày", date), y: .value("USDT", b), series: .value("Đường", "b"))
                        .foregroundStyle(.white.opacity(0.65)).lineStyle(.init(lineWidth: 2, dash: [3, 4]))
                }
                LineMark(x: .value("Ngày", date), y: .value("USDT", p.equity), series: .value("Đường", "a"))
                    .foregroundStyle(Color.sun).lineStyle(.init(lineWidth: 4, lineCap: .round, lineJoin: .round))
            }
            if let last = points.last {
                PointMark(x: .value("Ngày", last.0), y: .value("USDT", last.1.equity)).symbolSize(0)
                    .annotation(position: .topLeading, spacing: 2) { Text("Thuật toán").font(.footnote.bold()).foregroundStyle(.white) }
                if let b = last.1.benchmark, abs(b - last.1.equity) > (high - low) * 0.18 {
                    PointMark(x: .value("Ngày", last.0), y: .value("USDT", b)).symbolSize(0)
                        .annotation(position: .topLeading, spacing: 6) { Text(a.isPortfolio ? "Giỏ đều" : "Mua và giữ").font(.footnote).foregroundStyle(.white) }
                }
            }
        }
        .chartYScale(domain: (low - pad)...(high + pad)).chartYAxis(.hidden)
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 3)) {
                AxisValueLabel(format: .dateTime.day().month(.defaultDigits).locale(Locale(identifier: "vi_VN"))).foregroundStyle(.white)
            }
        }
        .foregroundStyle(.white)
    }

    private struct Line { var t, symbol, side, text: String; var price, notional, pnl: Double? }

    private func lines(_ a: Account) -> [Line] {
        if a.isPortfolio {
            return (a.orders ?? []).map { o in
                let text = o.reason == "DRAWDOWN_BREAKER" ? "bộ ngắt sụt giảm" : "cân lại hằng tuần"
                return Line(t: o.timeUtc, symbol: o.symbol, side: o.side, text: text, price: o.fillPrice, notional: o.notional)
            }
        }
        return (a.trades ?? []).map { o in
            let text = o.status == "FILLED" ? o.text : "hủy: " + o.text
            return Line(t: o.t, symbol: o.symbol, side: o.side, text: text, price: o.price, notional: o.notional, pnl: o.pnl)
        }
    }

    @ViewBuilder private func history(_ a: Account) -> some View {
        let lines = self.lines(a)
        Heading(title: "Lệnh gần đây của thuật toán", note: lines.isEmpty ? "Chưa có lệnh nào" : "Mới nhất ở trên")
        if !lines.isEmpty {
            VStack(spacing: 12) {
                ForEach(Array(lines.enumerated()), id: \.offset) { i, l in
                    if i > 0 { Divider().overlay(Color.line) }
                    row(l)
                }
            }.card()
        }
    }

    private func row(_ l: Line) -> some View {
        let name = (l.side == "BUY" ? "Mua " : "Bán ") + l.symbol.coin
        let amount = ((l.pnl ?? 0) > 0 ? "+" : "") + Fmt.money(l.pnl ?? l.notional) + " USDT"
        return HStack(spacing: 12) {
            Token(symbol: l.symbol, size: 36)
            VStack(alignment: .leading) {
                Text(name).fontWeight(.semibold)
                Text(l.t.whenText + " · " + l.text).font(.footnote).foregroundStyle(Color.mute)
            }
            Spacer()
            VStack(alignment: .trailing) {
                Text(Fmt.price(l.price)).fontWeight(.semibold)
                Text(amount).font(.footnote).foregroundStyle(l.pnl == nil ? Color.mute : Color.signed(l.pnl))
            }.monospacedDigit()
        }
    }
}
