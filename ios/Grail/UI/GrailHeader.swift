import SwiftUI

// MARK: Top of the tab screens, in the app's style

/// A key for the top of the screen: a cream pill with an ink outline and a hard
/// shadow, like the recorder's round buttons. `active` lights it pink.
private struct GrailChip: ViewModifier {
    var active = false

    func body(content: Content) -> some View {
        content
            .font(.system(size: 15, weight: .semibold))
            .foregroundStyle(Color.grailInk)
            .padding(.horizontal, 9)
            .frame(minWidth: 34, minHeight: 34)
            .background(Capsule().fill(active ? Color.grailPink : Color.grailWindow))
            .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
            .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
            .contentShape(Capsule())
    }
}

extension View {
    func grailChip(active: Bool = false) -> some View { modifier(GrailChip(active: active)) }

    /// The tab's own header instead of the system navigation bar: the
    /// connection and radio keys on the left, the title in handwriting,
    /// Downloads and Settings on the right — the same on every tab — and under
    /// them the search field with the tab's own keys (`tools`) beside it.
    func grailTabHeader<Tools: View>(_ title: String, search: Binding<String>, prompt: String,
                                     @ViewBuilder tools: () -> Tools) -> some View {
        grailHeader(title, search: search, prompt: prompt,
                    leading: { ConnectionBadge(); RadioMenu() },
                    trailing: { DownloadsButton(); SettingsButton() },
                    tools: tools)
    }

    func grailHeader<Leading: View, Trailing: View>(_ title: String, search: Binding<String>? = nil,
                                                    prompt: String = L("Search"),
                                                    @ViewBuilder leading: () -> Leading,
                                                    @ViewBuilder trailing: () -> Trailing) -> some View {
        grailHeader(title, search: search, prompt: prompt, leading: leading, trailing: trailing,
                    tools: { EmptyView() })
    }

    func grailHeader<Leading: View, Trailing: View, Tools: View>(
        _ title: String, search: Binding<String>? = nil, prompt: String = L("Search"),
        @ViewBuilder leading: () -> Leading, @ViewBuilder trailing: () -> Trailing,
        @ViewBuilder tools: () -> Tools) -> some View {
        let header = GrailHeader(title: title, search: search, prompt: prompt,
                                 leading: leading(), trailing: trailing(), tools: tools())
        return toolbar(.hidden, for: .navigationBar)
            .safeAreaInset(edge: .top, spacing: 0) { header }
    }
}

private struct GrailHeader<Leading: View, Trailing: View, Tools: View>: View {
    let title: String
    let search: Binding<String>?
    let prompt: String
    let leading: Leading
    let trailing: Trailing
    let tools: Tools
    @EnvironmentObject private var router: Router

    var body: some View {
        VStack(spacing: 10) {
            ZStack {
                Text(title)
                    .font(.grailHand(22))
                    .foregroundStyle(Color.grailText)
                    .lineLimit(1)
                    .padding(.horizontal, 100)
                HStack(spacing: 10) {
                    leading
                    Spacer(minLength: 0)
                    trailing
                }
                .buttonStyle(.plain)
            }
            .frame(height: 40)
            if let search {
                HStack(spacing: 10) {
                    SearchField(text: search, prompt: prompt)
                    tools.buttonStyle(.plain)
                }
                // The other tabs search the library; the same words can go on
                // to the whole catalog, to get what isn't here yet.
                let text = search.wrappedValue.trimmingCharacters(in: .whitespaces)
                if router.tab != .discover && text.count >= 2 {
                    Button { router.find(text) } label: {
                        HStack(spacing: 8) {
                            Image(systemName: "sparkle.magnifyingglass")
                            Text("Find \u{201C}\(text)\u{201D} in Discover").lineLimit(1)
                            Spacer(minLength: 0)
                            Image(systemName: "chevron.right").font(.caption.bold())
                        }
                        .font(.grailHand(16))
                        .foregroundStyle(Color.grailInk)
                        .padding(.horizontal, 12)
                        .frame(height: 34)
                        .background(Capsule().fill(Color.grailYellow))
                        .overlay(Capsule().strokeBorder(Color.grailInk, lineWidth: 1.5))
                        .background(Capsule().fill(Color.grailInk).offset(x: 2, y: 2))
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                }
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 4)
        .padding(.bottom, 8)
        .background(PaperBackground().ignoresSafeArea(edges: .top))
    }
}

/// The search field as a cream card with an ink outline and a hard shadow.
private struct SearchField: View {
    @Binding var text: String
    let prompt: String
    @FocusState private var typing: Bool

    var body: some View {
        HStack(spacing: 10) {
            field
            // Puts the keyboard away and keeps what was typed.
            if typing {
                Button { typing = false } label: {
                    Image(systemName: "keyboard.chevron.compact.down").grailChip()
                }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Hide keyboard"))
            }
        }
        // Another tab or a screen on top: the keyboard doesn't follow.
        .onDisappear { typing = false }
        // The field is cream at night too: its placeholder must stay dark.
        .environment(\.colorScheme, .light)
    }

    private var field: some View {
        HStack(spacing: 8) {
            Image(systemName: "magnifyingglass")
                .font(.system(size: 15, weight: .semibold))
                .foregroundStyle(Color.grailInk)
            TextField(prompt, text: $text)
                .focused($typing)
                .submitLabel(.search)
                .onSubmit { typing = false }
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .foregroundStyle(Color.grailInk)
            if !text.isEmpty {
                Button { text = "" } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(Color.grailInk.opacity(0.5))
                }
                .buttonStyle(.plain)
                .accessibilityLabel(L("Clear"))
            }
        }
        .padding(.horizontal, 12)
        .frame(height: 40)
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous).fill(Color.grailWindow))
        .overlay(RoundedRectangle(cornerRadius: 12, style: .continuous)
            .strokeBorder(Color.grailInk, lineWidth: 1.5))
        .background(RoundedRectangle(cornerRadius: 12, style: .continuous)
            .fill(Color.grailInk).offset(x: 2, y: 2))
    }
}

// MARK: A switch like a row of keys

/// A row of keys in place of a segmented control: the chosen one is pink and
/// pressed down onto its shadow, the others stand up cream.
struct GrailSegmented<Option>: View
where Option: CaseIterable & Identifiable & Hashable & RawRepresentable,
      Option.RawValue == String, Option.AllCases: RandomAccessCollection {
    @Binding var selection: Option

    var body: some View {
        HStack(spacing: 8) {
            ForEach(Option.allCases) { option in
                let on = option == selection
                Button { selection = option } label: {
                    Text(option.rawValue)
                        .font(.grailHand(16))
                        .foregroundStyle(Color.grailInk)
                        .lineLimit(1)
                        .minimumScaleFactor(0.8)
                        .frame(maxWidth: .infinity)
                        .frame(height: 32)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(on ? Color.grailPink : Color.grailWindow))
                        .overlay(RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .strokeBorder(Color.grailInk, lineWidth: 1.5))
                        .offset(x: on ? 2 : 0, y: on ? 2 : 0)
                        .background(RoundedRectangle(cornerRadius: 8, style: .continuous)
                            .fill(Color.grailInk).offset(x: 2, y: 2))
                        .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityAddTraits(on ? .isSelected : [])
            }
        }
        .padding(.trailing, 2)
        .padding(.bottom, 2)
        .animation(.easeOut(duration: 0.12), value: selection)
    }
}
