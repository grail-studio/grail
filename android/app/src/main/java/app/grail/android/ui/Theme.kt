package app.grail.android.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.Font
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.sp
import app.grail.android.R

/** The cassette palette, as in ios/Grail/UI/Theme.swift. */
object Grail {
    val Ink = Color(0xFF00435E)
    val Shell = Color(0xFF2D678B)
    val Pink = Color(0xFFE46A87)
    val Yellow = Color(0xFFF6F276)
    val Tape = Color(0xFF4A3428)
    val Window = Color(0xFFFDF6E3)
    val PaperLight = Color(0xFFFDF6E3)
    val PaperDark = Color(0xFF0E1E26)
    val CardLight = Color(0xFFFFFBF0)
    val CardDark = Color(0xFF1A303C)
    val Hand = FontFamily(Font(R.font.pangolin))
}

/** Colours that change with day and night. */
data class GrailColors(val paper: Color, val card: Color, val text: Color, val dark: Boolean)

val LocalGrail = staticCompositionLocalOf { GrailColors(Grail.PaperLight, Grail.CardLight, Grail.Ink, false) }

/** Settings → Theme: "system", "light" or "dark". */
@Composable
fun GrailTheme(theme: String, content: @Composable () -> Unit) {
    val dark = when (theme.lowercase()) {
        "light" -> false
        "dark" -> true
        else -> isSystemInDarkTheme()
    }
    val colors = if (dark) GrailColors(Grail.PaperDark, Grail.CardDark, Grail.PaperLight, true)
    else GrailColors(Grail.PaperLight, Grail.CardLight, Grail.Ink, false)
    val scheme = if (dark) darkColorScheme(
        primary = Grail.Pink, onPrimary = Grail.Ink, secondary = Grail.Yellow, onSecondary = Grail.Ink,
        background = colors.paper, onBackground = colors.text, surface = colors.paper, onSurface = colors.text,
        surfaceVariant = colors.card, onSurfaceVariant = colors.text.copy(alpha = 0.7f),
        surfaceContainer = colors.card, surfaceContainerHigh = colors.card, surfaceContainerLow = colors.card,
        outline = colors.text.copy(alpha = 0.35f), secondaryContainer = Grail.Shell, onSecondaryContainer = Grail.Window,
    ) else lightColorScheme(
        primary = Grail.Pink, onPrimary = Grail.Ink, secondary = Grail.Shell, onSecondary = Grail.Window,
        background = colors.paper, onBackground = colors.text, surface = colors.paper, onSurface = colors.text,
        surfaceVariant = colors.card, onSurfaceVariant = colors.text.copy(alpha = 0.7f),
        surfaceContainer = colors.card, surfaceContainerHigh = colors.card, surfaceContainerLow = colors.card,
        outline = colors.text.copy(alpha = 0.35f), secondaryContainer = Grail.Yellow, onSecondaryContainer = Grail.Ink,
    )
    val base = Typography()
    val hand = TextStyle(fontFamily = Grail.Hand)
    val type = base.copy(
        displaySmall = base.displaySmall.merge(hand),
        headlineLarge = base.headlineLarge.merge(hand),
        headlineMedium = base.headlineMedium.merge(hand),
        headlineSmall = base.headlineSmall.merge(hand),
        titleLarge = base.titleLarge.merge(hand).copy(fontSize = 24.sp),
        titleMedium = base.titleMedium.merge(hand),
        labelSmall = base.labelSmall.merge(hand),
        labelMedium = base.labelMedium.merge(hand),
    )
    CompositionLocalProvider(LocalGrail provides colors) {
        MaterialTheme(colorScheme = scheme, typography = type) {
            // Screens sit on a transparent Scaffold, which gives no text colour:
            // without this a Text with no colour is black, unreadable at night.
            CompositionLocalProvider(androidx.compose.material3.LocalContentColor provides colors.text, content = content)
        }
    }
}
