"""Conservative display-only filtering. Never renumber the source timeline."""

import re
import unicodedata
from collections import Counter

from .lyric_match import clean_title, norm

_ROLES = {
    "作词", "作詞", "填词", "填詞", "改编词", "改編詞", "作词人", "作詞人", "作曲人", "作曲", "作詩", "作编曲", "作編曲",
    "词", "詞", "曲", "词曲", "詞曲", "编曲", "編曲", "翻唱", "原唱", "歌手", "艺术家", "演唱者", "歌名", "曲名", "专辑",
    "出品", "发行", "出品人", "出品发行", "联合出品", "监制", "監製", "制作", "製作", "制作人", "製作人", "出品监制",
    "混音", "母带", "母帶", "混缩", "后期", "音频编辑", "录音", "錄音", "录音棚", "录音室", "录音师", "混音师", "混音助理",
    "分轨", "分轨混音", "人声混音", "人声调校", "母带工程师", "母带后期工程师", "母带后期混音师", "母带工作室",
    "制作公司", "制作团队", "配唱制作人", "音乐制作", "音乐混音", "音乐总监", "音响总监", "舞台总监", "舞蹈总监",
    "企划", "策划", "总企划", "企划统筹", "策划统筹", "统筹", "艺人统筹", "制作统筹", "发行统筹", "词曲统筹",
    "发行公司", "项目统筹", "项目制片人", "项目总监", "执行制片人", "后期制片", "内容运营", "音乐营销", "宣传发行",
    "营销推广", "宣传推广", "音乐策划", "音乐制作助理", "人声编辑", "录音工作室", "混音工作室", "母带后期制作人",
    "母带后期处理工程师", "母带后期处理录音室", "念白指导", "人物原设", "日文版填词",
    "版权商务", "词曲版权管理", "营销", "宣发", "特别鸣谢", "鸣谢", "文案", "曲绘", "视频制作", "封面设计",
    "声乐指导", "和声演唱", "和声编写", "和声录制", "和声编唱", "和声设计", "和音编写", "弦乐编写", "弦乐录制",
    "吉他", "电吉他", "贝斯", "鼓", "钢琴", "小提琴", "弦乐", "二胡", "竹笛", "笛子", "作曲家", "调教", "調声",
    "竹笛演奏", "二胡演奏", "人声录音师", "项目总制片人", "和声调教", "词曲演唱", "歌唱指導", "作詞作曲",
    "작사", "작곡", "편곡", "프로듀서", "작사가", "작곡가", "믹싱", "마스터링", "녹음",
    "op", "sp", "lyrics", "lyricist", "composer", "arranger", "arrangement", "producer", "producers",
    "written", "composed", "arranged", "mixed", "mastered", "recorded", "mixing", "mastering", "recording",
    "guitars", "guitar", "piano", "bass", "drums", "strings", "artist", "title", "album", "words",
    "music arrangement", "music producer", "executive producer", "mixing engineer",
    "mastering engineer", "produced", "performed", "backing vocals", "electric guitar", "percussion",
    "版权商务 copyright & business", "宣传发行promotion and distribution",
}
# Short labels may be sung words or introduce a duet part. Require corroborating credits.
_AMBIGUOUS = {
    "歌", "唄", "演唱", "和声", "和音", "歌唱", "vocal", "vocals", "music", "singer", "보컬",
    "伴唱", "合声", "戏曲和音", "贴唱", "lead vocals", "原著", "封面", "题字", "海报", "设计", "压制",
    "古筝", "箫", "唢呐", "打击乐", "键盘", "pgm",
}
_SECTION = re.compile(
    r"(?:前奏|间奏|間奏|尾奏|主歌|副歌|桥段|過門|过门|尾声|サビ|[ab]メロ|간주|후렴|"
    r"intro|outro|interlude|instrumental|solo|verse|pre[ -]?chorus|chorus|bridge|hook)"
    r"(?:\s*(?:[0-9]{1,2}|[abc]|[一二三四]))?\s*:?"
)
_NOTICE = re.compile(
    r"^(?:[©℗]|[(][cp][)]\s*\d{4}|copyright\b|all rights reserved\b|版权声明|版权所有|版權所有)"
    r"|^(?:商务合作|商务联系|业务联系|合作联系)\s*:\s*\S+"
    r"|未经.{0,24}(?:许可|授权|同意).{0,20}(?:不得|禁止)|未经.{0,12}禁止(?:翻唱|使用|转载)"
)
_PARTS = re.compile(r"\s*(?:[/、·・&+|]|\band\b)\s*")
_HEADER = re.compile(r"^(.{1,48}?)(?:\s*:\s*|\s+by\s+|\s+[-—]\s+)(.*)$")
_SPACED = re.compile(r"^(作词|作詞|作曲|作詩|编曲|編曲|混音|制作人|작사|작곡|편곡)(?:\s+|[-—])(.+)$")
_WRAPS = {"[": "]", "【": "】", "(": ")", "《": "》", "「": "」"}
_SEPARATE = {"作词", "作詞", "作曲", "编曲", "編曲", "制作人", "作詩", "작사", "작곡", "편곡"}
_NAME = re.compile(r"[\u3400-\u9fff가-힣]{2,4}|[A-Z][A-Za-z'-]{1,20}(?: [A-Z][A-Za-z'-]{1,20}){1,2}")
_PHRASE = re.compile(r"[你我他她的了在是啊吗呢!?。]|\b(?:i|you|we|they|my|our)\b")


def _cover_header(raw, titles):
    # A cover can inherit the original artist's LRC. Require the title on
    # one side of a dash, a short name on the other and a credit next door.
    heading = re.split(r"\s+(?:演唱|翻唱|原唱|歌手)\s*:", raw, maxsplit=1)[0]
    parts = re.split(r"\s*[-–—]+\s*", heading, maxsplit=1)
    if len(parts) != 2:
        return False
    for title, artist in (parts, parts[::-1]):
        if (0 < len(artist) <= 32 and norm(artist) and not _PHRASE.search(artist)
                and (norm(title) in titles or norm(clean_title(title, "")) in titles)):
            return True
    return False


def _role(label):
    # Bilingual exports often repeat one role, e.g. 编曲 Arranger.
    if label in _ROLES:
        return 2
    parts = _PARTS.split(label.strip())
    roles = [re.sub(r"(?<=[\u3400-\u9fff])\s*[a-z][a-z -]*$", "", part) for part in parts]
    if any(role not in _ROLES and role not in _AMBIGUOUS for role in roles):
        return 0
    return 2 if any(role in _ROLES for role in roles) else 1


def credit_indices(track, lines) -> list[int]:
    """Return zero-based rows that can be hidden without changing timestamps."""
    if len(lines) < 2:
        return []
    title, artist = track.get("title") or "", track.get("artist") or ""
    titles = {norm(title), norm(clean_title(title, artist))} - {""}
    artists = {norm(artist), *(norm(s) for s in re.split(r"[/、;&]", artist))} - {""}
    combinations = {key for t in titles for a in artists for key in (t + a, a + t)}
    original = [row if isinstance(row, str) else row.get("text", "") for row in lines]
    text = [unicodedata.normalize("NFKC", s.strip()).casefold() if len(s) <= 512 else "" for s in original]
    keys = [norm(s) for s in text]
    counts = Counter(keys)
    hidden, credits, possible = set(), set(), set()
    for i, raw in enumerate(text):
        if not raw:
            continue
        line = raw
        closing = _WRAPS.get(raw[0])
        if closing and raw.endswith(closing):
            line = raw[1:-1].strip()
        key = keys[i]
        if (_SECTION.fullmatch(line) and (closing or counts[key] == 1)
                or _NOTICE.search(line) or closing and line == "music"):
            hidden.add(i)
            continue
        native = isinstance(lines[i], dict) and bool(lines[i].get("words"))
        if line.rstrip(":").strip() in _SEPARATE:
            # Some files put a role and a person's name on separate cues.
            # Never guess that arbitrary lines between credit blocks are names.
            if (i + 1 < len(lines) and counts[keys[i + 1]] == 1
                    and _NAME.fullmatch(original[i + 1].strip()) and not _PHRASE.search(text[i + 1])):
                credits.update((i, i + 1))
            elif line.endswith(":"):
                credits.add(i)
            continue
        if closing and closing in line:
            left, _, right = line.partition(closing)
            line = left[1:] + ":" + right.strip()
        match = _HEADER.match(line) or _SPACED.match(line)
        if match:
            label, value = match[1], match[2].strip()
            kind = _role(label)
            if kind:
                if kind == 2 or not native and (norm(value) in artists or " by " in line):
                    credits.add(i)
                elif counts[key] == 1 and not native and len(value) <= 24 and not _PHRASE.search(value):
                    possible.add(i)
                continue
        if native or counts[key] > 1:
            continue
        nearby = {keys[j] for j in (i - 1, i + 1) if 0 <= j < len(keys) and counts[keys[j]] == 1}
        if ((key in titles and (nearby & artists or raw.startswith("《")))
                or (key in artists and nearby & titles)
                or (key in combinations and re.search(r"[\s/《—–|:-]", raw))):
            credits.add(i)
        elif key in artists or key in titles or (i == 0 and titles and _cover_header(raw, titles)):
            possible.add(i)
    hidden.update(credits)
    hidden.update(i for i in possible if i - 1 in credits or i + 1 in credits)
    return sorted(hidden) if len(hidden) < len(lines) else []
