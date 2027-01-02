"""Effective preferences for low-overhead playback. Never persist this overlay."""

_OVERRIDES = dict(
    motion=False, progressStyle="line", spectrum=False, adaptiveGpu=False, smartMix=False,
    labLiquid=False, labPulse=False,
    deferAnalysis=False, pauseVisuals=False, mandarinGpu=False, japaneseGpu=False, englishGpu=False,
    artistPhotos=False, ambientDimming=False, ambientPulse=0, lyricBlur=0, lyricGlow=0,
    lyricCountIn=False, translations=False, japaneseReading="off",
    onlineLyrics=False, autoAlignLyrics=False, audioWordTiming=False,
    mandarinTiming=False, japaneseTiming=False, englishTiming=False,
    deepseekTranslation=False, deepseekCredits=False,
    japaneseTranslation=False, englishTranslation=False,
)
LOCKED = frozenset(_OVERRIDES) | {"adaptiveFps", "ambientRichness", "pulseKick", "pulseSnare", "deepseekEffort"}
LOCK_MESSAGE = "纯净听歌模式已开启，当前设置无法修改。"


def effective(settings):
    if not settings.get("pureListening"):
        return settings
    return {**settings, **_OVERRIDES, "pureLocked": sorted(LOCKED)}
