import SwiftUI
import UIKit

/// Now Playing's centrepiece: the track's cover on a cassette case; while the music
/// plays the cassette slides out of the case and its reels turn, and the tape winds
/// from the left reel to the right one as the track goes on. Tap to play / pause.
struct CassetteDeck: View {
    @EnvironmentObject private var player: LocalPlayer
    @EnvironmentObject private var clock: PlaybackClock
    @StateObject private var spin = ReelSpin()

    /// Case height / width, and the cassette artwork's own proportions.
    private static let caseAspect: CGFloat = CassetteCase.aspect
    private static let cassetteScale: CGFloat = 0.9      // cassette width / case width
    private static let insidePlaying: CGFloat = 0.18     // how much stays in the case while playing

    var body: some View {
        GeometryReader { geo in
            let layout = Layout(available: geo.size)
            ZStack(alignment: .bottom) {
                CassetteCaseBack(width: layout.caseWidth)
                // Drawn as one picture, so the reels and tape slide with the shell:
                // their own updates every frame (the reels turning) must not
                // move them on their own while the cassette is mid-slide.
                CassetteView(width: layout.cassetteWidth, angle: spin.angle, progress: progress)
                    .drawingGroup()
                    .offset(y: layout.pausedOffset + (layout.playingOffset - layout.pausedOffset) * spin.slide)
                CassetteCase(track: player.current, width: layout.caseWidth)
            }
            .frame(width: layout.caseWidth, height: layout.totalHeight, alignment: .bottom)
            .position(x: geo.size.width / 2, y: geo.size.height / 2)
        }
        .contentShape(Rectangle())
        .onTapGesture { player.toggle() }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(player.current.map { "\($0.displayTitle), \($0.artist)" } ?? L("Nothing playing"))
        .accessibilityAddTraits(.isButton)
        .accessibilityHint(player.isPlaying ? L("Pauses") : L("Plays"))
        .onAppear { spin.snap(playing: player.isPlaying) }
        .onChange(of: player.isPlaying) { _, playing in spin.playing = playing }
        .onDisappear { spin.stop() }
    }

    private var progress: Double {
        guard clock.duration > 0 else { return 0 }
        return min(1, max(0, clock.position / clock.duration))
    }

    private struct Layout {
        let caseWidth: CGFloat
        var caseHeight: CGFloat { caseWidth * CassetteDeck.caseAspect }
        var cassetteWidth: CGFloat { caseWidth * CassetteDeck.cassetteScale }
        var cassetteHeight: CGFloat { cassetteWidth * CassetteView.aspect }
        /// Room for the case plus the cassette standing out of it.
        var totalHeight: CGFloat { caseHeight + cassetteHeight * (1 - CassetteDeck.insidePlaying) }
        /// Both offsets move the cassette up from "bottom edge on the case's bottom edge".
        var playingOffset: CGFloat { -(caseHeight - cassetteHeight * CassetteDeck.insidePlaying) }
        /// Paused: inside the case, resting just above its bottom edge.
        var pausedOffset: CGFloat { -caseWidth * CassetteCase.inset * 0.5 }

        init(available: CGSize) {
            let perWidth = CassetteDeck.caseAspect
                + CassetteDeck.cassetteScale * CassetteView.aspect * (1 - CassetteDeck.insidePlaying)
            caseWidth = max(120, min(available.width, available.height / perWidth, 380))
        }
    }
}

/// The cassette artwork with turning reels, tape and the shading in the reel holes.
/// Coordinates are those of the artwork (1082 × 702), scaled to `width`.
struct CassetteView: View {
    let width: CGFloat
    let angle: Double
    let progress: Double
    /// The shell artwork: "Cassette" says Grail on its label, "CassetteBlank" has
    /// an empty label to write on (playlists).
    var art = "Cassette"

    static let artWidth: CGFloat = 1082
    static let artHeight: CGFloat = 702
    static let aspect: CGFloat = artHeight / artWidth

    private struct Reel {
        let image: String
        let center: CGPoint
        let diameter: CGFloat
        let hole: CGFloat
    }
    private static let left = Reel(image: "ReelLeft", center: CGPoint(x: 322.8, y: 320.0), diameter: 109.4, hole: 53.7)
    private static let right = Reel(image: "ReelRight", center: CGPoint(x: 763.0, y: 318.0), diameter: 107.5, hole: 52.8)
    /// Wound tape: from just outside the reel to a full spool.
    private static let tapeMin: CGFloat = 60
    private static let tapeMax: CGFloat = 188

    var body: some View {
        let k = width / Self.artWidth
        ZStack {
            // What shows through the windows.
            Rectangle().fill(Color.grailWindow)
                .frame(width: 600 * k, height: 170 * k)
                .position(x: 541 * k, y: 318 * k)

            tape(Self.left, radius: Self.tapeMin + (Self.tapeMax - Self.tapeMin) * (1 - progress), k: k)
            tape(Self.right, radius: Self.tapeMin + (Self.tapeMax - Self.tapeMin) * progress, k: k)

            reel(Self.left, k: k)
            reel(Self.right, k: k)

            Image(art).resizable().interpolation(.high)
                .frame(width: width, height: width * Self.aspect)

            holeShade(Self.left, k: k)
            holeShade(Self.right, k: k)
        }
        .frame(width: width, height: width * Self.aspect)
    }

    private func tape(_ reel: Reel, radius: CGFloat, k: CGFloat) -> some View {
        Circle()
            .strokeBorder(Color.grailTape, lineWidth: max(0.5, (radius - Self.tapeMin + 4) * k))
            .frame(width: 2 * radius * k, height: 2 * radius * k)
            .position(x: reel.center.x * k, y: reel.center.y * k)
            .animation(.linear(duration: 0.5), value: progress)
    }

    private func reel(_ reel: Reel, k: CGFloat) -> some View {
        let size = reel.diameter * k
        let shadow = 5.5 * k
        return ZStack {
            Image(reel.image).resizable().renderingMode(.template)
                .foregroundStyle(Color.grailInk)
                .frame(width: size, height: size)
                .rotationEffect(.degrees(angle))
                .offset(x: shadow, y: shadow)
            Image(reel.image).resizable()
                .frame(width: size, height: size)
                .rotationEffect(.degrees(angle))
        }
        .position(x: reel.center.x * k, y: reel.center.y * k)
    }

    /// The crescent shadow along the top-left of each reel hole, as in the artwork.
    private func holeShade(_ reel: Reel, k: CGFloat) -> some View {
        let r = (reel.hole + 1.1) * k
        return Crescent(shift: 5.2 * k, shrink: 0.1 * k)
            .fill(Color.grailInk, style: FillStyle(eoFill: true))
            .frame(width: 2 * r, height: 2 * r)
            .clipShape(Circle())
            .position(x: reel.center.x * k, y: reel.center.y * k)
            .allowsHitTesting(false)
    }
}

/// A circle minus the same circle (slightly shrunk) moved down and right.
private struct Crescent: Shape {
    let shift: CGFloat
    let shrink: CGFloat

    func path(in rect: CGRect) -> Path {
        var path = Path()
        path.addEllipse(in: rect)
        path.addEllipse(in: rect.insetBy(dx: shrink, dy: shrink).offsetBy(dx: shift, dy: shift))
        return path
    }
}

/// The cassette's case, front half: clear acrylic like a real cassette box (no
/// grain), with the cover and the label stuck on it as stickers. The cassette
/// sits between `CassetteCaseBack` and this.
struct CassetteCase: View {
    let track: Track?
    let width: CGFloat
    /// The cover and label card inside; off for an empty case (playlists).
    var card = true

    static let aspect: CGFloat = 0.64
    /// Margin between the case's edge and the stickers / cassette inside.
    static let inset: CGFloat = 0.035
    static func corner(_ width: CGFloat) -> CGFloat { width * 0.035 }
    /// Sticker height as a share of the case's height.
    private static let cardShare: CGFloat = 0.7

    var body: some View {
        let height = width * Self.aspect
        let corner = Self.corner(width)
        let pad = width * Self.inset
        let shape = RoundedRectangle(cornerRadius: corner, style: .continuous)
        ZStack(alignment: .bottom) {
            // The front pane: a faint film over what's behind it.
            shape.fill(Color.white.opacity(0.12))

            if card {
                jCard(height: height * Self.cardShare, corner: corner * 0.5)
                    .shadow(color: .black.opacity(0.12), radius: 2, y: 1)
                    .padding(.horizontal, pad)
                    .padding(.bottom, pad)
            }

            // The lid's rim: a ridge across the top, with the hinge pins at its ends.
            VStack(spacing: 0) {
                Rectangle().fill(Color.white.opacity(0.18)).frame(height: height * 0.1)
                Rectangle().fill(Color.white.opacity(0.85)).frame(height: 1)
                Rectangle().fill(Color.grailInk.opacity(0.18)).frame(height: 1)
                Spacer(minLength: 0)
            }
            HStack {
                hingePin(width)
                Spacer()
                hingePin(width)
            }
            .padding(.horizontal, width * 0.022)
            .frame(maxHeight: .infinity, alignment: .top)
            .padding(.top, height * 0.035)

            reflections(width: width, height: height)
        }
        .frame(width: width, height: height)
        .clipShape(shape)
        // Acrylic edges: a dark line outside, a bright one just inside.
        .overlay(shape.strokeBorder(Color.grailInk.opacity(0.45), lineWidth: 1.5))
        .overlay(shape.inset(by: 2).strokeBorder(Color.white.opacity(0.9), lineWidth: 1.5))
        .overlay(shape.inset(by: 4).strokeBorder(Color.grailInk.opacity(0.08), lineWidth: 1))
        .allowsHitTesting(false)
    }

    private func hingePin(_ width: CGFloat) -> some View {
        Circle()
            .fill(Color.white.opacity(0.35))
            .overlay(Circle().strokeBorder(Color.grailInk.opacity(0.3), lineWidth: 1))
            .frame(width: width * 0.028, height: width * 0.028)
    }

    /// Light on the acrylic: a soft sheen and two thin diagonal glints.
    private func reflections(width: CGFloat, height: CGFloat) -> some View {
        ZStack {
            LinearGradient(colors: [.white.opacity(0.28), .white.opacity(0.04), .clear, .white.opacity(0.1)],
                           startPoint: .topLeading, endPoint: .bottomTrailing)
            Rectangle().fill(Color.white.opacity(0.35))
                .frame(width: width * 0.05, height: height * 2)
                .rotationEffect(.degrees(28))
                .offset(x: -width * 0.22)
            Rectangle().fill(Color.white.opacity(0.2))
                .frame(width: width * 0.015, height: height * 2)
                .rotationEffect(.degrees(28))
                .offset(x: -width * 0.15)
        }
        // The glints are drawn long and tilted; keep them from making the case taller.
        .frame(width: width, height: height)
        .clipped()
        .blendMode(.screen)
    }

    private func jCard(height: CGFloat, corner: CGFloat) -> some View {
        let stripe = height * 0.28
        // Rounded like the label on the cassette, with the same ink outline.
        let round = height * 0.07
        let outline = max(1.5, height * 0.022)
        let shape = RoundedRectangle(cornerRadius: round, style: .continuous)
        return HStack(spacing: height * 0.05) {
            CoverView(track: track, size: height, corner: 0)
                .overlay { Grain() }
                .clipShape(shape)
                .overlay(shape.strokeBorder(Color.grailInk, lineWidth: outline))
            VStack(spacing: 0) {
                // Pink label: side and title.
                VStack(alignment: .leading, spacing: height * 0.02) {
                    Text("A")
                        .font(.custom("Georgia", size: height * 0.14))
                        .foregroundStyle(Color.grailInk)
                    Text(track?.displayTitle ?? "Grail")
                        .font(.grailHand(height * 0.16))
                        .foregroundStyle(.black.opacity(0.85))
                        .lineLimit(2)
                        .minimumScaleFactor(0.5)
                }
                .padding(.horizontal, height * 0.08)
                .padding(.top, height * 0.05)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .background(Color.grailPink)

                // Yellow stripe: the artist, kept inside it.
                Text(track?.artist ?? "")
                    .font(.grailHand(stripe * 0.58))
                    .foregroundStyle(Color.grailInk)
                    .lineLimit(1)
                    .minimumScaleFactor(0.4)
                    .padding(.horizontal, height * 0.08)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .frame(height: stripe)
                    .background(Color.grailYellow)
            }
            .overlay { Grain() }
            .clipShape(shape)
            .overlay(shape.strokeBorder(Color.grailInk, lineWidth: outline))
        }
        .frame(height: height)
    }
}

/// The case's back half, behind the cassette: the back wall seen through the
/// front, the two spindle clips that hold the cassette, a faint shadow.
struct CassetteCaseBack: View {
    let width: CGFloat

    var body: some View {
        let height = width * CassetteCase.aspect
        let corner = CassetteCase.corner(width)
        let shape = RoundedRectangle(cornerRadius: corner, style: .continuous)
        ZStack {
            shape.fill(Color.white.opacity(0.08))
                .shadow(color: Color.grailInk.opacity(0.15), radius: 10, y: 6)
            // The back wall, a little smaller: gives the box its depth.
            RoundedRectangle(cornerRadius: corner * 0.7, style: .continuous)
                .strokeBorder(Color.grailInk.opacity(0.16), lineWidth: 1)
                .padding(width * 0.025)
            // Spindle clips, where the cassette's reels sit.
            spindle.position(x: width * 0.317, y: height * 0.475)
            spindle.position(x: width * 0.684, y: height * 0.475)
        }
        .frame(width: width, height: height)
        .allowsHitTesting(false)
    }

    private var spindle: some View {
        RoundedRectangle(cornerRadius: width * 0.006)
            .fill(Color.white.opacity(0.4))
            .overlay(RoundedRectangle(cornerRadius: width * 0.006)
                .strokeBorder(Color.grailInk.opacity(0.25), lineWidth: 1))
            .frame(width: width * 0.03, height: width * 0.055)
    }
}

/// Fine film grain, like the cassette artwork's.
struct Grain: View {
    var body: some View {
        Image("Grain")
            .resizable(resizingMode: .tile)
            .blendMode(.overlay)
            .allowsHitTesting(false)
    }
}

/// Reel angle, eased up to speed on play and down to a stop on pause.
@MainActor
final class ReelSpin: NSObject, ObservableObject {
    @Published private(set) var angle: Double = 0
    /// How far the cassette is out of its case: 0 inside (paused), 1 out (playing).
    /// Moved by the same frame clock as the reels, so the two never drift apart.
    @Published private(set) var slide: Double = 0

    var playing = false {
        didSet { if playing != oldValue { start() } }
    }

    /// Straight to the resting state for `playing`, no motion (a screen appearing).
    func snap(playing: Bool) {
        self.playing = playing
        slide = playing ? 1 : 0
        slideVelocity = 0
        if !playing { velocity = 0 }
    }

    private let secondsPerTurn = 3.0
    /// Spinning up eases in like a motor; on pause the reels stop about as fast
    /// as the cassette slides back into its case.
    private let easeUp = 0.4
    private let easeDown = 0.1
    /// The slide: a spring settling in about 0.6 s with a slight overshoot.
    private let omega = 2 * Double.pi / 0.6
    private let damping = 0.82
    private var velocity = 0.0
    private var slideVelocity = 0.0
    private var link: CADisplayLink?
    private var last: CFTimeInterval?

    private func start() {
        guard link == nil else { return }
        last = nil
        let link = CADisplayLink(target: self, selector: #selector(tick(_:)))
        link.add(to: .main, forMode: .common)
        self.link = link
    }

    func stop() {
        link?.invalidate()
        link = nil
    }

    @objc private func tick(_ link: CADisplayLink) {
        let now = link.timestamp
        let dt = min(now - (last ?? now), 0.05)
        last = now

        let target = playing ? 360 / secondsPerTurn : 0
        velocity += (target - velocity) * (1 - exp(-dt / (playing ? easeUp : easeDown)))
        if !playing && velocity < 1 { velocity = 0 }

        let goal: Double = playing ? 1 : 0
        let accel = omega * omega * (goal - slide) - 2 * damping * omega * slideVelocity
        slideVelocity += accel * dt
        var nextSlide = slide + slideVelocity * dt
        let settled = abs(goal - nextSlide) < 0.001 && abs(slideVelocity) < 0.01
        if settled { nextSlide = goal; slideVelocity = 0 }

        if velocity > 0 { angle = (angle + velocity * dt).truncatingRemainder(dividingBy: 360) }
        if nextSlide != slide { slide = nextSlide }
        if !playing && velocity == 0 && settled { stop() }
    }
}
