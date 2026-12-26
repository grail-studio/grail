package app.grail.android.ui

import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.defaultMinSize
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.ImageShader
import androidx.compose.ui.graphics.ShaderBrush
import androidx.compose.ui.graphics.TileMode
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.imageResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.grail.android.R

/*
 * The pieces of Grail's look, as in ios/Grail/UI (Theme.swift, GrailHeader.swift):
 * cream pills and buttons with an ink outline and a hard ink shadow, section
 * titles in handwriting, and the paper page.
 */

/** The cream page with fine specks over it, like printed paper (iOS PaperBackground). */
@Composable
fun Modifier.grailPaper(): Modifier {
    val colors = LocalGrail.current
    val tile = ImageBitmap.imageResource(R.drawable.paper_tile)
    val brush = remember(tile) { ShaderBrush(ImageShader(tile, TileMode.Repeated, TileMode.Repeated)) }
    return this.background(colors.paper).then(if (colors.dark) Modifier else Modifier.background(brush))
}

/** Something with an ink outline and a hard ink shadow 2 dp down-right. */
internal fun Modifier.inkShadow(corner: Dp, shadow: Color, dx: Dp = 2.dp): Modifier = drawBehind {
    val r = CornerRadius(corner.toPx(), corner.toPx())
    drawRoundRect(shadow, topLeft = Offset(dx.toPx(), dx.toPx()), size = size, cornerRadius = r)
}

/**
 * A key for the top of a screen or the end of a row: a cream pill with an ink
 * outline and a hard shadow; [active] lights it pink (iOS grailChip).
 */
@Composable
fun GrailChip(
    onClick: (() -> Unit)?,
    modifier: Modifier = Modifier,
    active: Boolean = false,
    content: @Composable RowScope.() -> Unit,
) {
    Row(
        modifier
            .inkShadow(17.dp, Grail.Ink)
            .background(if (active) Grail.Pink else Grail.Window, CircleShape)
            .border(1.5.dp, Grail.Ink, CircleShape)
            .then(if (onClick != null) Modifier.clickable(onClick = onClick) else Modifier)
            .defaultMinSize(minWidth = 34.dp, minHeight = 34.dp)
            .padding(horizontal = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center,
    ) {
        androidx.compose.runtime.CompositionLocalProvider(
            androidx.compose.material3.LocalContentColor provides Grail.Ink,
        ) { content() }
    }
}

@Composable
fun GrailChip(icon: ImageVector, label: String?, onClick: (() -> Unit)?, modifier: Modifier = Modifier, active: Boolean = false) =
    GrailChip(onClick, modifier, active) { Icon(icon, label, Modifier.size(18.dp), tint = Grail.Ink) }

@Composable
fun GrailChip(text: String, onClick: (() -> Unit)?, modifier: Modifier = Modifier, active: Boolean = false) =
    GrailChip(onClick, modifier, active) {
        Text(text, fontSize = 15.sp, fontWeight = FontWeight.SemiBold, color = Grail.Ink, maxLines = 1)
    }

/**
 * Play / Shuffle and other main actions: [prominent] is a filled ink capsule
 * with a pink shadow, otherwise a cream one with an ink shadow. Pressed, it
 * sinks onto its shadow (iOS GrailButtonStyle).
 */
@Composable
fun GrailButton(
    text: String,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
    icon: ImageVector? = null,
    prominent: Boolean = false,
    enabled: Boolean = true,
) {
    val source = remember { MutableInteractionSource() }
    val down by source.collectIsPressedAsState()
    val fg = if (prominent) Grail.Window else Grail.Ink
    Box(
        modifier
            .heightIn(min = 44.dp)
            .alpha(if (enabled) 1f else 0.4f)
            .inkShadow(22.dp, if (prominent) Grail.Pink else Grail.Ink),
    ) {
        Row(
            Modifier
                .matchParentSizeOrFill()
                .offset(if (down) 2.dp else 0.dp, if (down) 2.dp else 0.dp)
                .background(if (prominent) Grail.Ink else Grail.Window, CircleShape)
                .border(1.5.dp, Grail.Ink, CircleShape)
                .clickable(interactionSource = source, indication = null, enabled = enabled, onClick = onClick)
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.Center,
        ) {
            icon?.let { Icon(it, null, tint = fg, modifier = Modifier.size(20.dp).padding(end = 2.dp)) }
            if (icon != null) androidx.compose.foundation.layout.Spacer(Modifier.size(6.dp))
            Text(text, fontFamily = Grail.Hand, fontSize = 19.sp, color = fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
    }
}

private fun Modifier.matchParentSizeOrFill(): Modifier = this.fillMaxWidth().heightIn(min = 44.dp)

/** A switch in Grail's colours: ink outline, pink when on. */
@Composable
fun GrailSwitch(checked: Boolean, onChange: (Boolean) -> Unit, enabled: Boolean = true) =
    androidx.compose.material3.Switch(
        checked, onChange, enabled = enabled,
        colors = androidx.compose.material3.SwitchDefaults.colors(
            checkedTrackColor = Grail.Pink, checkedThumbColor = Grail.Window, checkedBorderColor = Grail.Ink,
            uncheckedTrackColor = Grail.Window, uncheckedThumbColor = Grail.Ink, uncheckedBorderColor = Grail.Ink,
        ),
    )

/** A section title in handwriting with a small line under it (iOS PageSection / SectionHeader). */
@Composable
fun PageSection(title: String, subtitle: String? = null, modifier: Modifier = Modifier) {
    Column(modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, top = 14.dp, bottom = 4.dp)) {
        Text(title, fontFamily = Grail.Hand, fontSize = 24.sp, color = LocalGrail.current.text)
        subtitle?.let {
            Text(it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

/** A cream card with an ink outline and a hard shadow, for search fields and panels. */
@Composable
fun GrailCard(modifier: Modifier = Modifier, corner: Dp = 14.dp, content: @Composable BoxScope.() -> Unit) {
    val shape = RoundedCornerShape(corner)
    Box(
        modifier
            .inkShadow(corner, Grail.Ink)
            .background(LocalGrail.current.card, shape)
            .border(1.5.dp, Grail.Ink, shape),
        content = content,
    )
}

/** A whole screen on the paper page. */
@Composable
fun PaperPage(modifier: Modifier = Modifier, content: @Composable BoxScope.() -> Unit) =
    Box(modifier.fillMaxSize().grailPaper(), content = content)

/** One choice in a [ChoiceSheet]. */
class Choice(val label: String, val destructive: Boolean = false, val action: () -> Unit)

/**
 * A list of choices from the bottom of the screen on the paper page, like
 * iOS's confirmation dialogs: a title, a line saying why, the choices.
 */
@OptIn(androidx.compose.material3.ExperimentalMaterial3Api::class)
@Composable
fun ChoiceSheet(title: String, message: String?, choices: List<Choice>, onDismiss: () -> Unit) {
    androidx.compose.material3.ModalBottomSheet(
        onDismissRequest = onDismiss,
        containerColor = LocalGrail.current.paper,
    ) {
        Column(Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
            Text(
                title, fontFamily = Grail.Hand, fontSize = 22.sp, color = LocalGrail.current.text,
                maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.padding(horizontal = 20.dp),
            )
            message?.let {
                Text(
                    it, style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.padding(start = 20.dp, end = 20.dp, top = 2.dp, bottom = 8.dp),
                )
            }
            choices.forEach { c ->
                Text(
                    c.label,
                    fontSize = 17.sp,
                    color = if (c.destructive) Color(0xFFC0392B) else LocalGrail.current.text,
                    modifier = Modifier.fillMaxWidth().clickable { onDismiss(); c.action() }
                        .padding(horizontal = 20.dp, vertical = 14.dp),
                )
            }
        }
    }
}
