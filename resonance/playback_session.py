"""Session I/O and independent preference validation for the desktop player."""

from copy import deepcopy
import json
import logging
import os
from pathlib import Path
import time

from .deepseek_translation import DEFAULT_EFFORT, EFFORTS
from .engine import FADE_FIELDS, normalize_audio_option, validate_fades


DEFAULTS = dict(
    volume=0.44,
    preamp=0,
    eq=[0] * 10,
    replaygain=False,
    smartMix=False,
    fadeInMs=0,
    fadeOutMs=0,
    device=-1,
    shuffle=False,
    repeat="all",
    theme="light",
    accent="#ffe334",
    coverAccent=False,
    artistPhotos=True,
    pureListening=False,
    motion=True,
    adaptiveGpu=True,
    deferAnalysis=True,
    pauseVisuals=True,
    mandarinGpu=False,
    japaneseGpu=False,
    englishGpu=False,
    adaptiveFps=60,
    progressStyle="wave",
    density="normal",
    lyricSize=29,
    lyricWeight=None,  # Chinese. None preserves the selected layout's original weights.
    lyricWeightEn=None,
    lyricWeightJa=None,
    lyricStyle="ambient",
    labLiquid=False,
    labPulse=False,
    pulseKick=100,
    pulseSnare=100,
    lyricLayout="diagonal",
    autoHideLyrics=True,
    lyricCountIn=True,
    autoBrightness=True,
    ambientDimming=True,
    lyricBrightness=44,
    ambientPulse=125,
    ambientRichness=100,
    lyricBlur=100,
    lyricGlow=100,
    lyricInk="auto",
    onlineLyrics=True,
    autoAlignLyrics=True,
    audioWordTiming=True,
    mandarinTiming=True,
    japaneseTiming=True,
    japaneseReading="off",
    englishTiming=True,
    japaneseTranslation=True,
    englishTranslation=True,
    deepseekTranslation=False,
    deepseekEffort=DEFAULT_EFFORT,
    hideLyricCredits=True,
    deepseekCredits=False,
    translations=True,
    tray=False,
    spectrum=True,
    resume=True,
    font="auto",
    presets={},
    browseLayouts={},
)

_WEIGHT_RANGE = range(300, 901, 10)
_LYRIC_RANGES = {
    "lyricSize": (range(16, 49), "歌词字号"),
    "lyricWeight": (_WEIGHT_RANGE, "中文歌词字重"),
    "lyricWeightEn": (_WEIGHT_RANGE, "英文歌词字重"),
    "lyricWeightJa": (_WEIGHT_RANGE, "日语歌词字重"),
    "lyricBrightness": (range(101), "背景亮度"),
    "ambientPulse": (range(0, 201, 5), "沉浸背景呼吸幅度"),
    "ambientRichness": (range(0, 201, 5), "沉浸背景色彩丰富度"),
    "pulseKick": (range(201), "PULSE 底鼓强度"),
    "pulseSnare": (range(201), "PULSE 军鼓强度"),
    "lyricBlur": (range(201), "歌词模糊强度"),
    "lyricGlow": (range(201), "歌词高亮流光强度"),
}

_LAYOUT_PAGES = frozenset((
    "songs", "artist", "album", "folder", "favorites", "history", "search",
    "playlists", "playlist", "artistDetail", "albumDetail", "folderDetail",
))


_CHOICES = {
    "deepseekEffort": (EFFORTS, "DeepSeek 翻译思考强度"),
    "lyricInk": (("auto", "white", "black"), "歌词颜色"),
    "lyricStyle": (("classic", "ambient"), "歌词样式"),
    "japaneseReading": (("off", "romaji", "hiragana"), "日语读音样式"),
    "lyricLayout": (("vertical", "diagonal"), "歌词排列"),
    "progressStyle": (("wave", "line"), "进度条样式"),
    "repeat": (("off", "one", "all"), "播放循环方式"),
    "theme": (("light", "dark"), "主题"),
    "density": (("normal", "compact"), "列表密度"),
}
_SWITCHES = {
    "smartMix": "智能无缝混音",
    "pureListening": "纯净模式",
    "labLiquid": "液态玻璃模式", "labPulse": "PULSE 模式",
    "coverAccent": "封面取色", "artistPhotos": "联网获取艺术家图片",
    "audioWordTiming": "音频逐字对齐", "mandarinTiming": "普通话歌声识别",
    "japaneseTiming": "日语歌声识别", "englishTiming": "英语歌声识别",
    "mandarinGpu": "普通话 GPU 加速", "japaneseGpu": "日语 GPU 加速", "englishGpu": "英语 GPU 加速",
    "deferAnalysis": "高负载时暂停自动分析", "pauseVisuals": "高负载时暂停动态背景和频谱",
    "hideLyricCredits": "自动隐藏非演唱信息", "deepseekCredits": "DeepSeek 辅助识别署名",
    "autoHideLyrics": "自动隐藏控件", "lyricCountIn": "开唱倒数", "onlineLyrics": "自动联网匹配歌词",
    "autoAlignLyrics": "自动对齐歌词", "autoBrightness": "自动亮度",
    "ambientDimming": "暂停和静音时调暗背景", "adaptiveGpu": "自动降低渲染负载",
    "translations": "歌词翻译", "japaneseTranslation": "歌词翻译", "englishTranslation": "歌词翻译",
    "deepseekTranslation": "歌词翻译",
}


def _option(key, value):
    default = DEFAULTS[key]
    if key == "browseLayouts":
        if not isinstance(value, dict):
            return {}
        return {k: v for k, v in value.items() if k in _LAYOUT_PAGES and v in ("list", "grid")}
    if key in FADE_FIELDS:
        validate_fades({key: value})
    elif key in _LYRIC_RANGES:
        if value is None and default is None:
            return None
        allowed, label = _LYRIC_RANGES[key]
        if type(value) is not int or value not in allowed:
            step = f"，步长为 {allowed.step}" if allowed.step > 1 else ""
            raise ValueError(f"{label}应为 {allowed.start} 到 {allowed[-1]} 的整数{step}")
    elif key == "adaptiveFps":
        if type(value) is not int or value not in (30, 45, 60):
            raise ValueError("高负载时的帧率应为 30、45 或 60 FPS")
    elif key in _CHOICES:
        choices, label = _CHOICES[key]
        if value not in choices:
            raise ValueError(f"未知的{label}")
    elif isinstance(default, bool) and not isinstance(value, bool):
        raise ValueError(f"{_SWITCHES.get(key, '该选项')}应为开关值")
    elif key in ("volume", "preamp", "eq", "device"):
        return normalize_audio_option(key, value)
    elif isinstance(default, (dict, str)) and not isinstance(value, type(default)):
        raise ValueError("设置值类型无效")
    return value


def validated_settings(options):
    """Validate the whole live edit before the player applies any of it."""
    return {key: _option(key, value) for key, value in options.items() if key in DEFAULTS}


def restore_settings(saved):
    """Restore each field independently. One invalid EQ must not undo network opt-outs."""
    settings = deepcopy(DEFAULTS)
    if not isinstance(saved, dict):
        return settings
    for key, value in saved.items():
        if key not in DEFAULTS:
            continue
        if key == "japaneseReading" and value == "katakana":
            value = "hiragana"
        try:
            settings[key] = _option(key, value)
        except (TypeError, ValueError, OverflowError):
            logging.debug("Ignored invalid saved preference %s", key)
    # Older profiles shared a single weight. Explicit null means a per-language reset.
    for key in ("lyricWeightEn", "lyricWeightJa"):
        if key not in saved:
            settings[key] = settings["lyricWeight"]
    return settings


class SessionStore:
    """Only save over a known-good snapshot or an explicitly new profile."""

    def __init__(self, path: Path):
        self.path = path
        self.writable = False

    def load(self):
        for attempt in range(2):
            try:
                text = self.path.read_text(encoding="utf-8")
                state = json.loads(text)
                if not isinstance(state, dict):
                    raise ValueError("Invalid session")
            except FileNotFoundError:
                self.writable = True
                return {}
            except OSError:
                if attempt == 0:
                    time.sleep(.04)
                    continue
                logging.warning("Session unavailable. Keeping the existing file until restart.")
                break
            except (ValueError, RecursionError):
                if attempt == 0:
                    time.sleep(.04)
                    continue
                # Preserve the exact bytes, including any invalid UTF-8, before
                # allowing a new session to replace an unreadable document.
                try:
                    backup = self.path.with_name(f"session.corrupt-{time.time_ns()}.json")
                    data = self.path.read_bytes()
                    with backup.open("xb") as file:
                        file.write(data)
                    self.writable = True
                    logging.warning("Kept damaged session as %s", backup.name)
                except OSError:
                    logging.warning("Could not back up damaged session. Leaving it untouched.")
                break
            else:
                self.writable = True
                return state
        # Preserve privacy when the user's preferences cannot be recovered.
        return {"settings": {"onlineLyrics": False, "artistPhotos": False}}

    def save(self, state):
        if not self.writable:
            return
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, self.path)
