import SwiftUI
import UIKit

/// The cassette palette (from the Grail cassette artwork).
extension Color {
    /// Outline and hard shadows: the deep blue-green of the artwork's ink.
    static let grailInk = Color(red: 0 / 255, green: 67 / 255, blue: 94 / 255)
    /// Writing straight on the page: ink by day, cream by night. On labels,
    /// cards and keys, which stay light at night too, use `grailInk`.
    static let grailText = Color(UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 253 / 255, green: 246 / 255, blue: 227 / 255, alpha: 1)
            : UIColor(red: 0 / 255, green: 67 / 255, blue: 94 / 255, alpha: 1)
    })
    /// The cassette shell.
    static let grailShell = Color(red: 45 / 255, green: 103 / 255, blue: 139 / 255)
    /// The label.
    static let grailPink = Color(red: 228 / 255, green: 106 / 255, blue: 135 / 255)
    /// The stripe at the bottom of the label.
    static let grailYellow = Color(red: 246 / 255, green: 242 / 255, blue: 118 / 255)
    /// Wound tape seen through the window.
    static let grailTape = Color(red: 74 / 255, green: 52 / 255, blue: 40 / 255)
    /// Page background: cream by day, deep ink by night.
    static let grailPaper = Color(UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 14 / 255, green: 30 / 255, blue: 38 / 255, alpha: 1)
            : UIColor(red: 253 / 255, green: 246 / 255, blue: 227 / 255, alpha: 1)
    })
    /// Floating cards on the page (mini player, preview bar): a shade lighter than the page.
    static let grailCard = Color(UIColor { traits in
        traits.userInterfaceStyle == .dark
            ? UIColor(red: 26 / 255, green: 48 / 255, blue: 60 / 255, alpha: 1)
            : UIColor(red: 255 / 255, green: 251 / 255, blue: 240 / 255, alpha: 1)
    })
    /// What shows through the cassette's windows (always light, like the artwork).
    static let grailWindow = Color(red: 253 / 255, green: 246 / 255, blue: 227 / 255)
}

/// Settings → Theme: as the phone is set, or always light / always dark.
enum AppTheme: String, CaseIterable, Identifiable {
    case system = "System", light = "Light", dark = "Dark" // shown
    var id: Self { self }

    static let settingKey = "theme"

    /// Set on the windows themselves, so open sheets (Settings is one) change
    /// along with the pages, and going back to the phone's setting works too.
    @MainActor
    static func apply() {
        let theme = UserDefaults.standard.string(forKey: settingKey).flatMap(AppTheme.init(rawValue:)) ?? .system
        let style: UIUserInterfaceStyle
        switch theme {
        case .system: style = .unspecified
        case .light: style = .light
        case .dark: style = .dark
        }
        for case let scene as UIWindowScene in UIApplication.shared.connectedScenes {
            for window in scene.windows { window.overrideUserInterfaceStyle = style }
        }
    }
}

extension Font {
    /// The labels' handwriting: Pangolin, one neat hand for Latin and Cyrillic.
    /// Bundled under Grail/Fonts.
    static func grailHand(_ size: CGFloat) -> Font {
        // Pangolin: neat print handwriting with Latin and Cyrillic in one hand,
        // so Ukrainian titles look the same as English ones.
        .custom("Pangolin-Regular", size: size)
    }
}

extension View {
    /// A card floating over the page: rounded, lifted by a soft shadow.
    func grailFloatingCard() -> some View {
        background(Color.grailCard)
            .clipShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous)
                .strokeBorder(Color.grailInk.opacity(0.08), lineWidth: 1))
            .shadow(color: Color.grailInk.opacity(0.18), radius: 12, y: 4)
            .padding(.horizontal, 10)
            .padding(.vertical, 4)
    }

    /// A screen on the cream page: lists drop their own grey/white backdrop.
    func grailPaper() -> some View {
        scrollContentBackground(.hidden)
            // Scrolling the results puts the keyboard away.
            .scrollDismissesKeyboard(.immediately)
            .background(PaperBackground().ignoresSafeArea())
    }

    /// The same for a sheet's content.
    func grailSheet() -> some View {
        scrollContentBackground(.hidden)
            .scrollDismissesKeyboard(.immediately)
            .presentationBackground { PaperBackground() }
    }
}

/// The cream page with a fine grain over it, like printed paper.
struct PaperBackground: View {
    var body: some View {
        Color.grailPaper
            .overlay(
                // Fine brown specks (a transparent tile), visible on the light page
                // where the overlay-blended label grain would wash out.
                Image("Paper").resizable(resizingMode: .tile).allowsHitTesting(false)
            )
    }
}

/// Icon and title side by side, always (some button styles drop the icon).
struct IconTitleLabelStyle: LabelStyle {
    func makeBody(configuration: Configuration) -> some View {
        HStack(spacing: 8) {
            configuration.icon
            configuration.title
        }
    }
}

/// The Play / Shuffle pair: a filled ink capsule and a soft tinted one, the same size.
struct GrailButtonStyle: ButtonStyle {
    var prominent: Bool

    func makeBody(configuration: Configuration) -> some View {
        StyledLabel(configuration: configuration, prominent: prominent)
    }

    private struct StyledLabel: View {
        let configuration: ButtonStyleConfiguration
        let prominent: Bool
        @Environment(\.isEnabled) private var isEnabled

        var body: some View {
            // Like the recorder's keys: an ink outline and a hard shadow; pressed,
            // the button sinks onto its shadow.
            let down = configuration.isPressed
            configuration.label
                .labelStyle(IconTitleLabelStyle())
                .font(.grailHand(19))
                .foregroundStyle(prominent ? Color.grailWindow : Color.grailInk)
                .frame(maxWidth: .infinity, minHeight: 44)
                .background(Capsule().fill(prominent ? Color.grailInk : Color.grailWindow))
                .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                .offset(x: down ? 2 : 0, y: down ? 2 : 0)
                .background(Capsule().fill(prominent ? Color.grailPink : Color.grailInk).offset(x: 2, y: 2))
                .contentShape(Capsule())
                .opacity(isEnabled ? 1 : 0.4)
                .animation(.easeOut(duration: 0.08), value: down)
        }
    }
}
