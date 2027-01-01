import Charts
import SwiftUI

struct VietnamView: View {
    @Environment(Store.self) private var store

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
            NoteBox { Text("\(Text("Chỉ mô tả thị trường, không phải tín hiệu mua bán.").bold()) \(vn.research.text)") }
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
                Text(stock.name.replacingOccurrences(of: #"^(Công ty|Ngân hàng|Tập đoàn).*?(Cổ phần|cổ phần|TNHH) "#, with: "", options: .regularExpression))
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
