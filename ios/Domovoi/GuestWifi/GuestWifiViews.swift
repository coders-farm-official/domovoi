import DomovoiKit
import SwiftUI

/// The guest Wi-Fi QR code, drawn from the modules the server sends (`#`
/// dark) with a quiet zone of four modules, black on white whatever the
/// theme, so a camera reads it (the dashboard's `GWifiQr`).
struct GuestWifiQRView: View {

    let rows: [String]
    let size: CGFloat

    var body: some View {
        let grid = rows.map { Array($0) }
        let across = (grid.first?.count ?? 0) + 8
        let down = grid.count + 8
        Canvas { context, canvas in
            let module = min(canvas.width / CGFloat(across), canvas.height / CGFloat(down))
            context.fill(Path(CGRect(origin: .zero, size: canvas)), with: .color(.white))
            var dark = Path()
            for (y, row) in grid.enumerated() {
                for (x, cell) in row.enumerated() where cell == "#" {
                    dark.addRect(CGRect(x: CGFloat(x + 4) * module, y: CGFloat(y + 4) * module,
                                        width: module, height: module))
                }
            }
            context.fill(dark, with: .color(.black))
        }
        .frame(width: size, height: size * CGFloat(down) / CGFloat(max(across, 1)))
        .clipShape(RoundedRectangle(cornerRadius: 8))
        .accessibilityElement()
        .accessibilityLabel(GuestWifiStrings.qrLabel)
        .accessibilityAddTraits(.isImage)
    }
}

/// The card itself: the code, then the name and the password in words
/// (the dashboard's `GWifiCardView`). Every string is the admin's, drawn
/// verbatim.
struct GuestWifiCardView: View {

    let card: GuestWifiCard

    var body: some View {
        if card.broken {
            Text(GuestWifiStrings.broken)
                .font(.subheadline)
                .foregroundStyle(Color.fgMuted)
                .fixedSize(horizontal: false, vertical: true)
        } else {
            VStack(alignment: .leading, spacing: 12) {
                if let qr = card.qr {
                    GuestWifiQRView(rows: qr, size: 180)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(GuestWifiStrings.network)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                    Text(verbatim: card.ssid)
                        .font(.title3.weight(.semibold))
                        .fixedSize(horizontal: false, vertical: true)
                        .textSelection(.enabled)
                }
                .accessibilityElement(children: .combine)
                VStack(alignment: .leading, spacing: 2) {
                    Text(GuestWifiStrings.password)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                    if let password = card.password {
                        Text(verbatim: password)
                            .font(.title3.weight(.semibold).monospaced())
                            .fixedSize(horizontal: false, vertical: true)
                            .textSelection(.enabled)
                    } else {
                        Text(GuestWifiStrings.noPassword)
                            .font(.body)
                    }
                }
                .accessibilityElement(children: .combine)
                if card.qr != nil {
                    Text(GuestWifiStrings.pointCamera)
                        .font(.caption)
                        .foregroundStyle(Color.fgMuted)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
    }
}
