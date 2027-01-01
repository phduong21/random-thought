import Charts
import SwiftUI

struct VietnamView: View {
    @Environment(Store.self) private var store
    let open: () -> Void

    var body: some View {
        if let vn = store.data?.vn { content(vn) } else {
            Hero {
                Title("Mèo chưa có số liệu VN")
                Text("Nguồn dữ liệu đang không lấy được. Kéo xuống để thử lại.")
                Cat(mood: .lost).frame(maxWidth: 340).frame(maxWidth: .infinity)
            }
        }
    }

    @ViewBuilder private func content(_ vn: VnMarket) -> some View {
        let i = vn.index
        Hero {
            Title(i.aboveSma200 ? "VNINDEX đang trong xu hướng tăng" : "VNINDEX đang trong xu hướng giảm")
            Text("Đóng cửa \(vn.day?.formatted(.dateTime.day().month(.defaultDigits)) ?? vn.asof): \(Text(Fmt.price(i.close)).bold()) (\(Fmt.pct(i.r1)))")
            chart(i).frame(height: 180).padding(.top, 8)
            Cat(mood: .study).frame(maxWidth: 230).frame(maxWidth: .infinity)
        }
        VStack(spacing: 12) {
            Notice()
            if vn.isOld { NoteBox { Text("Số liệu này đã cũ hơn 5 ngày.") } }
            TodoSection(vn: true)
            if let paper = vn.paper { PaperCard(paper: paper, open: open) }
            Heading(title: "Sức khỏe thị trường", note: "\(vn.breadth.stocks) mã giao dịch nhiều nhất trên HOSE")
            health(vn)
            Heading(title: "Khỏe nhất 6 tháng qua")
            stocks(vn.strong)
            Heading(title: "Yếu nhất 6 tháng qua")
            stocks(vn.weak)
        }.padding(.horizontal, 20)
    }

    private func chart(_ i: VnMarket.Index) -> some View {
        let days = i.curve.compactMap { d in "\(d.t)T00:00:00+07:00".date.map { ($0, d) } }
        let all = i.curve.flatMap { [$0.close, $0.sma200 ?? $0.close] }
        let low = all.min() ?? 0, high = all.max() ?? 1, pad = (high - low) * 0.1
        return Chart(days, id: \.0) { date, d in
            if let s = d.sma200 {
                LineMark(x: .value("Ngày", date), y: .value("Điểm", s), series: .value("Đường", "s"))
                    .foregroundStyle(.white.opacity(0.65)).lineStyle(.init(lineWidth: 2, dash: [3, 4]))
            }
            LineMark(x: .value("Ngày", date), y: .value("Điểm", d.close), series: .value("Đường", "c"))
                .foregroundStyle(Color.sun).lineStyle(.init(lineWidth: 4, lineCap: .round, lineJoin: .round))
        }
        .chartYScale(domain: (low - pad)...(high + pad))
        .chartYAxis { AxisMarks(values: .automatic(desiredCount: 3)) { AxisValueLabel().foregroundStyle(.white) } }
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4)) {
                AxisValueLabel(format: .dateTime.month(.defaultDigits).year(.twoDigits)).foregroundStyle(.white)
            }
        }
        .overlay(alignment: .topLeading) {
            Text("Nét đứt: trung bình 200 phiên").font(.footnote).foregroundStyle(.white.opacity(0.85))
        }
        .accessibilityLabel("VNINDEX so với trung bình 200 phiên trong 1 năm")
    }

    private func health(_ vn: VnMarket) -> some View {
        let share = Double(vn.breadth.aboveMa200) / Double(max(vn.breadth.stocks, 1))
        return VStack(alignment: .leading, spacing: 12) {
            Text("\(Text("\(vn.breadth.aboveMa200)/\(vn.breadth.stocks)").font(.title.weight(.heavy))) mã còn trong xu hướng tăng dài hạn")
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.soft)
                    Capsule().fill(Color.ginger).frame(width: g.size.width * share)
                }
            }.frame(height: 14).accessibilityHidden(true)
            line("VNINDEX so với trung bình 200 phiên", vn.index.close / vn.index.sma200 - 1)
            line("VNINDEX 1 tháng", vn.index.r20)
            line("VNINDEX 6 tháng", vn.index.r120)
            line("VNINDEX 1 năm", vn.index.r250)
            line("Dưới đỉnh 1 năm", vn.index.fromHigh)
        }.card()
    }

    private func line(_ name: String, _ value: Double?) -> some View {
        VStack(spacing: 12) {
            Divider().overlay(Color.line)
            LabeledContent(name) { Text(Fmt.pct(value)).fontWeight(.heavy).monospacedDigit().foregroundStyle(Color.signed(value)) }
        }
    }

    private func stocks(_ list: [VnMarket.Stock]) -> some View {
        VStack(spacing: 12) {
            ForEach(list) { s in
                if s.id != list.first?.id { Divider().overlay(Color.line) }
                StockRow(stock: s)
            }
        }.card()
    }
}

struct StockRow: View {
    let stock: VnMarket.Stock
    var body: some View {
        HStack(spacing: 12) {
            VStack(alignment: .leading, spacing: 1) {
                Text(stock.code).fontWeight(.heavy)
                Text(stock.name.shortCompany)
                    .font(.footnote).foregroundStyle(Color.mute).lineLimit(1)
                Text("Giá \(Fmt.money(stock.close * 1000))đ · \(Fmt.money(stock.valueBn)) tỷ/phiên").font(.footnote).foregroundStyle(Color.mute)
            }
            Spacer(minLength: 8)
            VStack(alignment: .trailing, spacing: 1) {
                Text(Fmt.pct(stock.r120)).fontWeight(.heavy).foregroundStyle(Color.signed(stock.r120))
                Text("1 tháng \(Fmt.pct(stock.r20))").font(.footnote).foregroundStyle(Color.mute)
            }.monospacedDigit()
        }.accessibilityElement(children: .combine)
    }
}

/// This week's job for the VN paper portfolio, on the first screen.
struct PaperCard: View {
    let paper: VnPaper
    let open: () -> Void

    private var title: String {
        guard let review = paper.review else { return "Mèo chọn cổ phiếu lần đầu vào \(paper.nextReview.vnDay)" }
        if review.filled { return "Tuần này đã chọn xong" }
        return review.moves.isEmpty ? "Tuần này giữ nguyên danh mục" : "\(review.moves.count) thay đổi cho phiên tới"
    }

    var body: some View {
        Button(action: open) {
            HStack {
                VStack(alignment: .leading, spacing: 2) {
                    Text(title).fontWeight(.heavy)
                    Text("Thuật toán xem lại \(paper.nextReview.vnDay)").font(.footnote)
                }
                Spacer()
                Text(Fmt.pct(paper.returnSinceStart)).fontWeight(.heavy).monospacedDigit()
            }
            .multilineTextAlignment(.leading).foregroundStyle(Color.cocoa).padding(18)
            .background(Color.sun, in: .rect(cornerRadius: 26, style: .continuous))
        }.buttonStyle(.plain).padding(.top, 14)
    }
}

/// The picks: what is held, what to change, and why each stock ranks where it does.
struct VnPicksView: View {
    @Environment(Store.self) private var store

    var body: some View {
        if let vn = store.data?.vn, let paper = vn.paper { content(paper, vn.asof) } else {
            Hero { Title("Chưa có danh mục VN"); Cat(mood: .lost).frame(maxWidth: 340).frame(maxWidth: .infinity) }
        }
    }

    @ViewBuilder private func content(_ p: VnPaper, _ asof: String) -> some View {
        Hero {
            Title(p.holdings.isEmpty ? "Chưa mua gì, chọn lần đầu \(p.nextReview.vnDay)" : "Đang giữ \(p.holdings.count) mã, \(Fmt.share(p.cashShare)) tiền mặt")
            Text("Mèo xem lại mỗi tuần một lần" + (p.weakMarket ? ". VNINDEX đang yếu nên chỉ dùng nửa vốn." : "."))
            Cat(mood: p.review.map { !$0.filled && !$0.moves.isEmpty } == true ? .alert : p.holdings.isEmpty ? .sleep : .happy)
                .frame(maxWidth: 300).frame(maxWidth: .infinity)
        }
        VStack(spacing: 12) {
            Notice()
            NoteBox { Text("\(Text("Nên biết: thuật toán này đã trượt lần kiểm cuối.").bold()) \(p.result.text)") }
            if let review = p.review, !review.moves.isEmpty { moves(review) }
            if !p.holdings.isEmpty { holdings(p.holdings) }
            Heading(title: p.holdings.isEmpty ? "Nếu chọn hôm nay" : "Xếp hạng hiện tại",
                    note: "Top \(p.ranking.count) trong \(p.universe) mã, theo giá ngày \(asof.vnDay). 10 mã đầu được mua; mã đang giữ chỉ bán khi rớt khỏi top 15.")
            ForEach(Array(p.ranking.enumerated()), id: \.element.id) { n, pick in PickCard(place: n + 1, pick: pick) }
            Heading(title: "Kết quả từ \(p.start.vnDay)")
            VStack(spacing: 12) {
                result("Thuật toán", p.returnSinceStart)
                Divider().overlay(Color.line)
                result("VNINDEX", p.indexReturn)
                Divider().overlay(Color.line)
                LabeledContent("Tài khoản mẫu 200 triệu, nay còn") { Text("\(Fmt.money(p.equity / 1e6)) triệu").fontWeight(.heavy).foregroundStyle(Color.ink) }
            }.monospacedDigit().card()
        }.padding(.horizontal, 20)
    }

    private func result(_ name: String, _ value: Double) -> some View {
        LabeledContent(name) { Text(Fmt.pct(value, 2)).fontWeight(.heavy).foregroundStyle(Color.signed(value)) }
    }

    @ViewBuilder private func moves(_ review: VnPaper.Review) -> some View {
        Heading(title: review.filled ? "Đã đổi tuần này" : "Việc của phiên tới", note: "Quyết định sau phiên \(review.date.vnDay)")
        VStack(spacing: 12) {
            ForEach(review.moves) { m in
                if m.id != review.moves.first?.id { Divider().overlay(Color.line) }
                HStack {
                    VStack(alignment: .leading) {
                        Text("\(m.verb) \(m.code)").fontWeight(.heavy)
                        Text(m.name.shortCompany).font(.footnote).foregroundStyle(Color.mute).lineLimit(1)
                    }
                    Spacer()
                    Text("\(Fmt.share(m.before)) → \(Text(Fmt.share(m.target)).bold())").monospacedDigit()
                }
            }
        }.card()
    }

    @ViewBuilder private func holdings(_ list: [VnPaper.Holding]) -> some View {
        Heading(title: "Đang giữ")
        VStack(spacing: 12) {
            ForEach(list) { h in
                if h.id != list.first?.id { Divider().overlay(Color.line) }
                HStack {
                    VStack(alignment: .leading) {
                        Text(h.code).fontWeight(.heavy)
                        Text(h.name.shortCompany).font(.footnote).foregroundStyle(Color.mute).lineLimit(1)
                    }
                    Spacer()
                    Text(Fmt.share(h.weight)).fontWeight(.bold).monospacedDigit()
                }
            }
        }.card()
    }
}

struct PickCard: View {
    let place: Int
    let pick: VnPaper.Pick
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 12) {
                Text("\(place)").font(.headline.weight(.heavy)).monospacedDigit().foregroundStyle(place <= 10 ? Color.cocoa : Color.mute)
                    .frame(width: 38, height: 38).background(place <= 10 ? Color.sun : Color.soft, in: .circle)
                VStack(alignment: .leading, spacing: 0) {
                    Text(pick.code).font(.title3.weight(.heavy))
                    Text(pick.name.shortCompany).font(.footnote).foregroundStyle(Color.mute).lineLimit(1)
                }
                Spacer(minLength: 8)
                Text("\(Fmt.money(pick.close * 1000))đ").fontWeight(.bold).monospacedDigit()
            }
            HStack(spacing: 10) {
                bar("Lợi nhuận tăng", pick.growth); bar("Xu hướng", pick.trend); bar("Ít biến động", pick.calm)
            }
        }.card()
    }

    private func bar(_ name: String, _ value: Double) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            GeometryReader { g in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.soft)
                    Capsule().fill(Color.ginger).frame(width: g.size.width * value)
                }
            }.frame(height: 9)
            Text(name).font(.caption).foregroundStyle(Color.mute).lineLimit(1).minimumScaleFactor(0.8)
        }.accessibilityElement().accessibilityLabel("\(name): hơn \(Int(value * 100))% số mã")
    }
}
