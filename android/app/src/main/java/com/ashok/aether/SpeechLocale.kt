package com.ashok.aether

/**
 * Telugu/English-only speech locale mapping.
 *
 * This is the Android mirror of `app/personality.py`: AETHER supports exactly
 * two languages (English and Telugu) plus `auto`. The one real bug this fixes
 * is the naive `if (language == "te") "te-IN" else "en-IN"` mapping, which made
 * `auto` - the default - silently English-only, so Telugu dictation and Telugu
 * TTS never happened unless the user tapped the language button to `te`.
 *
 * Under `auto` the locale follows Telugu script in [sample] text (the latest
 * reply or the draft). Callers with no text - the wake-phrase listener - use
 * [alternate] to flip languages across restarts instead, because a single
 * Android `SpeechRecognizer` can only watch one locale at a time.
 */
internal object SpeechLocale {

    const val ENGLISH = "en-IN"
    const val TELUGU = "te-IN"

    /** True when [text] carries any Telugu-script character (U+0C00..U+0C7F). */
    fun hasTelugu(text: CharSequence?): Boolean {
        if (text == null || text.isEmpty()) return false
        for (index in 0 until text.length) {
            val code = text[index].code
            if (code in 0x0C00..0x0C7F) return true
        }
        return false
    }

    /**
     * BCP-47 locale for speech recognition and synthesis.
     *
     * @param language one of `auto`, `en`, `te` (anything else behaves as `auto`,
     *   because the backend rejects it before a session ever opens).
     * @param sample recent Telugu/English text used to resolve `auto`.
     */
    fun forLanguage(language: String?, sample: CharSequence? = null): String =
        when (language?.trim()?.lowercase()) {
            "te" -> TELUGU
            "en" -> ENGLISH
            else -> if (hasTelugu(sample)) TELUGU else ENGLISH
        }

    /** The other supported locale; callers alternate into this under `auto`. */
    fun alternate(locale: String?): String =
        if (locale != null && locale.startsWith("en", ignoreCase = true)) TELUGU else ENGLISH

    /** Locale -> the bare ISO 639-1 code used by the backend language policy. */
    fun languageCode(locale: String?): String? =
        when {
            locale == null -> null
            locale.startsWith("te", ignoreCase = true) -> "te"
            locale.startsWith("en", ignoreCase = true) -> "en"
            else -> null
        }
}
