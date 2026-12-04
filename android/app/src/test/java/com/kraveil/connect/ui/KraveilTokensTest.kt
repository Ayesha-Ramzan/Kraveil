package com.kraveil.connect.ui

import com.kraveil.connect.ui.theme.KraveilPalette
import com.kraveil.connect.ui.theme.KraveilTokens
import java.io.File
import kotlin.math.roundToInt
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue

/** The native shell must look like the web UI: its palette is compared with `web/app/tokens.css` itself. */
class KraveilTokensTest {
    private val css = File(System.getProperty("kraveil.tokens.css")!!).readText()
    private val resDir = File(System.getProperty("kraveil.res.dir")!!)

    // :root holds the dark values; the light overrides sit in the prefers-color-scheme: light block.
    private val lightStart = css.indexOf("prefers-color-scheme: light")
    private val darkCss = css.substring(0, css.indexOf("@theme inline"))
    private val lightCss = css.substring(lightStart)

    private fun raw(block: String, name: String): String {
        val match = Regex("""--$name:\s*([^;]+);""").find(block) ?: error("--$name not in tokens.css block")
        return match.groupValues[1].trim()
    }

    /** `#rrggbb` or `rgba(r, g, b, a)` as 0xAARRGGBB. */
    private fun argb(value: String): Long {
        if (value.startsWith("#")) return 0xFF000000 or value.removePrefix("#").toLong(16)
        val parts = Regex("""rgba\(([^)]+)\)""").find(value)!!.groupValues[1].split(",").map { it.trim() }
        val alpha = (parts[3].toDouble() * 255).roundToInt().toLong()
        return (alpha shl 24) or (parts[0].toLong() shl 16) or (parts[1].toLong() shl 8) or parts[2].toLong()
    }

    private fun check(palette: KraveilPalette, block: String, fallback: String) {
        // A token the light block does not override keeps its dark value.
        fun token(name: String) = argb(runCatching { raw(block, name) }.getOrElse { raw(fallback, name) })
        val expected = mapOf(
            "bg" to palette.bg, "surface" to palette.surface, "surface-raised" to palette.surfaceRaised,
            "surface-sunken" to palette.surfaceSunken, "border" to palette.border, "border-strong" to palette.borderStrong,
            "glass" to palette.glass, "glass-strong" to palette.glassStrong, "glass-border" to palette.glassBorder,
            "text" to palette.text, "text-muted" to palette.textMuted, "text-faint" to palette.textFaint,
            "accent" to palette.accent, "accent-contrast" to palette.accentContrast, "accent-2" to palette.accent2,
            "moderate" to palette.moderate, "destructive" to palette.destructive, "critical" to palette.critical,
            "critical-contrast" to palette.criticalContrast,
        )
        for ((name, native) in expected) {
            assertEquals(token(name), native, "--$name (${if (palette.dark) "dark" else "light"}) differs from tokens.css")
        }
        val gradient = Regex("""#[0-9a-fA-F]{6}""").findAll(raw(block, "gradient-accent")).map { argb(it.value) }.toList()
        assertEquals(token("accent"), gradient[0])
        assertEquals(gradient[1], palette.gradientEnd, "gradient end")
    }

    @Test fun darkPaletteMatchesWebTokens() = check(KraveilTokens.Dark, darkCss, darkCss)

    @Test fun lightPaletteMatchesWebTokens() = check(KraveilTokens.Light, lightCss, darkCss)

    @Test fun radiiAndTypeScaleMatchWebTokens() {
        fun px(name: String) = raw(darkCss, name).removeSuffix("px").toInt()
        fun sp(name: String) = raw(darkCss, name).removeSuffix("rem").toFloat() * 16f
        assertEquals(px("radius-sm"), KraveilTokens.RADIUS_SM)
        assertEquals(px("radius"), KraveilTokens.RADIUS)
        assertEquals(px("radius-md"), KraveilTokens.RADIUS_MD)
        assertEquals(px("radius-lg"), KraveilTokens.RADIUS_LG)
        assertEquals(px("radius-xl"), KraveilTokens.RADIUS_XL)
        assertEquals(sp("text-xs"), KraveilTokens.TEXT_XS, 0.01f)
        assertEquals(sp("text-sm"), KraveilTokens.TEXT_SM, 0.01f)
        assertEquals(sp("text-base"), KraveilTokens.TEXT_BASE, 0.01f)
        assertEquals(sp("text-lg"), KraveilTokens.TEXT_LG, 0.01f)
        assertEquals(sp("text-xl"), KraveilTokens.TEXT_XL, 0.01f)
        assertEquals(sp("text-2xl"), KraveilTokens.TEXT_2XL, 0.01f)
        assertEquals(raw(darkCss, "tracking-label"), "${KraveilTokens.TRACKING_LABEL_EM}em")
    }

    @Test fun textPairsMeetWcagAaInBothThemes() {
        for (p in listOf(KraveilTokens.Dark, KraveilTokens.Light)) {
            val pairs = listOf(
                "text on bg" to (p.text to p.bg), "text on surface" to (p.text to p.surface),
                "text on raised" to (p.text to p.surfaceRaised),
                "muted on bg" to (p.textMuted to p.bg), "muted on raised" to (p.textMuted to p.surfaceRaised),
                "faint on bg" to (p.textFaint to p.bg),
                "accent on bg" to (p.accent to p.bg), "accent on raised" to (p.accent to p.surfaceRaised),
                "on-accent text" to (p.accentContrast to p.accent),
                "critical on bg" to (p.critical to p.bg), "critical on raised" to (p.critical to p.surfaceRaised),
            )
            for ((label, pair) in pairs) {
                val ratio = KraveilTokens.contrast(pair.first, pair.second)
                assertTrue(ratio >= 4.5, "${if (p.dark) "dark" else "light"} $label is ${"%.2f".format(ratio)}:1, below WCAG AA")
            }
        }
    }

    @Test fun androidResourceColorsAreTheWebTokens() {
        fun color(dir: String, name: String): Long {
            val xml = File(resDir, "$dir/colors.xml").readText()
            val hex = Regex("""<color name="$name">#([0-9A-Fa-f]{6})</color>""").find(xml)!!.groupValues[1]
            return 0xFF000000 or hex.toLong(16)
        }
        // The window and splash ground is the web --bg, so nothing flashes between splash, WebView and page.
        assertEquals(KraveilTokens.Light.bg, color("values", "kraveil_bg"))
        assertEquals(KraveilTokens.Dark.bg, color("values-night", "kraveil_bg"))
        assertEquals(KraveilTokens.Light.bg, color("values", "kraveil_splash_bg"))
        assertEquals(KraveilTokens.Dark.bg, color("values-night", "kraveil_splash_bg"))
        assertEquals(KraveilTokens.Light.accent, color("values", "kraveil_accent"))
        assertEquals(KraveilTokens.Dark.accent, color("values-night", "kraveil_accent"))
        assertEquals(KraveilTokens.Dark.bg, color("values", "kraveil_icon_bg"))
    }

    @Test fun webViewAndNotificationColorsComeFromTheTokens() {
        assertEquals(KraveilTokens.Dark.bg.toInt(), KraveilTokens.background(dark = true))
        assertEquals(KraveilTokens.Light.bg.toInt(), KraveilTokens.background(dark = false))
        assertEquals(KraveilTokens.Dark.accent.toInt(), KraveilTokens.NOTIFICATION_ACCENT)
    }
}
