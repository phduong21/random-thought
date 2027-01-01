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
    @Environment(Ledger.self) private var ledger

    var body: some View {
        let candidates = (store.data?.accounts ?? []).filter(\.isCandidate)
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
            Heading(title: "BTC và ETH lúc này", note: "Thuật toán đã qua kiểm định, nhưng bằng chứng còn yếu")
            ForEach(states) { CoinCard(state: $0) }
        }.padding(.horizontal, 20)
    }

    private func verdict(_ states: [SymbolState]) -> (String, Cat.Mood) {
        let todo = ledger.todo(store.data?.alerts ?? [], vn: false)
        if !todo.isEmpty {
            let names = { (buy: Bool) in todo.filter { $0.isBuy == buy }.map(\.symbol).joined(separator: ", ") }
            let parts = [names(false).isEmpty ? nil : "Cần bán \(names(false))", names(true).isEmpty ? nil : "Có điểm mua \(names(true))"]
            return (parts.compactMap { $0 }.joined(separator: ". "), .alert)
        }
        if states.allSatisfy(\.isOld) { return ("Mèo chưa có tin mới", .lost) }
        // what the user holds, not what the algorithm's sample account holds
        let mine = ledger.open.filter { !$0.isVn }.map(\.symbol), held = Set(mine).sorted()
        let mood = store.failed ? Cat.Mood.lost : held.isEmpty ? .sleep : .happy
        return held.isEmpty ? ("Chưa có điểm mua, cứ nghỉ", mood) : ("Giữ \(held.joined(separator: " và ")), chưa cần bán", mood)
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
                // the sample account's size would be mistaken for the user's own
                ForEach(advice.steps.filter { !$0.hasPrefix("Khối lượng trên tài khoản") }, id: \.self) { Text($0).font(.subheadline).foregroundStyle(acts || advice.kind == "HOLD" ? Color.ink : Color.mute) }
            }
            if let p = state.position {
                Text("Thuật toán vào ở \(Fmt.price(p.entryPrice)) · \(Text(Fmt.pct(p.unrealizedPct)).bold().foregroundStyle(Color.signed(p.unrealizedPct)))")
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

// MARK: - Account

struct AccountView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let a = store.data?.accounts.first(where: \.isCandidate) {
            Hero {
                Title("BTC và ETH: \(Fmt.pct(a.returnPct)) từ \(a.paperStartUtc?.dayText ?? "–")")
                Text("Kết quả chạy mẫu của thuật toán, không phải tiền của bạn")
                chart(a).frame(height: 190).padding(.top, 8).padding(.bottom, 24)
            }
            VStack(spacing: 12) {
                Notice()
                Heading(title: "So với không làm gì")
                VStack(spacing: 12) {
                    compare("Theo thuật toán", a.returnPct)
                    compare("Chỉ mua và giữ", a.benchmarkReturnPct)
                    LabeledContent("Đang dưới đỉnh vốn") { Text(Fmt.pct(a.drawdownPct, 2)).fontWeight(.heavy).foregroundStyle(Color.ink) }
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
                        .annotation(position: .topLeading, spacing: 6) { Text("Mua và giữ").font(.footnote).foregroundStyle(.white) }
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

    private struct Line { var t, symbol, side, text: String; var price, pnl, share: Double? }

    /// Result of a closed trade against what it cost.
    private func change(_ o: ModelTrade) -> Double? {
        guard let pnl = o.pnl, let value = o.notional, value - pnl > 0 else { return nil }
        return pnl / (value - pnl)
    }

    private func lines(_ a: Account) -> [Line] {
        return (a.trades ?? []).map { o in
            let text = o.status == "FILLED" ? o.text : "hủy: " + o.text
            return Line(t: o.t, symbol: o.symbol, side: o.side, text: text, price: o.price, pnl: o.pnl, share: change(o))
        }
    }

    @ViewBuilder private func history(_ a: Account) -> some View {
        let lines = self.lines(a)
        Heading(title: "Tín hiệu đã qua", note: lines.isEmpty ? "Chưa có lệnh nào" : "Mới nhất ở trên")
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
        return HStack(spacing: 12) {
            Token(symbol: l.symbol, size: 36)
            VStack(alignment: .leading) {
                Text(name).fontWeight(.semibold)
                Text(l.t.whenText + " · " + l.text).font(.footnote).foregroundStyle(Color.mute)
            }
            Spacer()
            VStack(alignment: .trailing) {
                Text(Fmt.price(l.price)).fontWeight(.semibold)
                if let s = l.share { Text(Fmt.pct(s)).font(.footnote).foregroundStyle(Color.signed(s)) }
            }.monospacedDigit()
        }
    }
}
