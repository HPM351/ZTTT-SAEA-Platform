"""识别大模型回复里的乱码（12-11 加）。

那天的 glm-5.4 思考调用从第一个字起就是词元乱序：“The4”“moderate6”“these2”这种单词后面直接粘着数字，英文、汉字和别的
文字混在一起，夹着制表符和连续空行。流不会自己停，一直写到 65,536 个词元的上限，一次要等 30 分钟。
流式读取时隔一阵把已经收到的文字报给 Watch，够乱就当场断开这次调用（engine/llm_advisor.py）。

判据是拿任务库里 159 条正常回复和当天 7 条乱码标定的，只认正常回复里从来不出现的东西：
  虚词后面粘数字（The4、these2）              每种 2 分      正常回复里一次都没有
  六个字母以上的单词后面粘数字（moderate6）  每种词干 1 分   正常回复里只有带编号的参数名（endface1），一段里最多一种
  拉丁、希腊、汉字、全角以外的字母          3 个起 1 分，12 个起再 1 分   正常回复里只有一条混进过一个俄文词
  制表符、一行里连着三个以上的空格、三连空行  只作旁证：前面三项一分都没有时不算
3 分算乱码。正常回复按 400 到 5000 字的窗口切开来查，最高 1 分（带编号的参数名给的）；当天 5 条长乱码里 4 条读到 400 字
就判出来，剩下 1 条读到 1200 字（另两条只有一二十个字，自己就结束了）。回复通顺但内容不对、原地打转的，这里认不出来
（由回复解析和调用的总时长上限兜底）。
"""

import re

# 只收冠词、代词、助动词、连词、量词这类封闭词类的词。介词和短的小品词不收：模型给变量起简称时会撞上
# （正常回复里有 out31、in17，是 anode_out_r 31、anode_in_r 17 的缩写）
FUNCTION_WORDS = frozenset("""a the of and is that it we this with be are not if but have has was were which their they all
more when will would there been do than only some very just also into then these those one two any may might must should
could let us our its each other such own same too most because while what how where who whom whose why yes i you he she
them his her him does did done doing give given
""".split())

TOKEN = re.compile(r"[A-Za-z0-9]+")
GLUED = re.compile(r"([A-Za-z]{2,})([0-9]+)")        # 整个词元是“至少两个字母 + 数字”：单词后面直接粘着数字
LETTER = re.compile(r"[^\W\d_]")
FOREIGN = re.compile(r"[^A-Za-z\u00aa\u00b5\u00ba\u00c0-\u00d6\u00d8-\u00f6\u00f8-\u024f\u0370-\u03ff"
                     r"\u3400-\u9fff\uf900-\ufaff\uff21-\uff3a\uff41-\uff5a]")
INNER_SPACES = re.compile(r"(?<=\S)[ \t]{3,}(?=\S)")   # 一行里两个非空白字符之间连着三个以上的空格或制表符
BLANK_RUN = re.compile(r"\n[ \t]*\n[ \t]*\n")          # 连着两个空行以上

GARBLED_AT = 3                                     # 这么多分算乱码
CHECK_AT = (400, 800, 1200, 1800, 2600, 3600, 5000)  # 读到这么多个字时各查一遍
WINDOW = 5000                                      # 之后每 5000 字查一遍最后 5000 字


class Garbled(Exception):
    """回复是乱码。reason 是命中的线索，sample 是开头一段原文。"""

    def __init__(self, reason, sample=""):
        super().__init__(reason)
        self.reason, self.sample = reason, sample


def clues(text):
    """这一段文字里各个线索的计数。"""
    function_glue, stems = set(), {}
    for token in TOKEN.findall(text):
        found = GLUED.fullmatch(token)
        if not found:
            continue
        stem = found.group(1).lower()
        if stem in FUNCTION_WORDS:
            function_glue.add(stem)
        elif len(stem) >= 6:
            # 同一个词干带着不止一个编号（cavity1、cavity2）是参数名，只出现一个编号的才像乱拼出来的
            stems.setdefault(stem, set()).add(found.group(2))
    letters = [ch for ch in LETTER.findall(text) if ch.isalpha()]
    return {"虚词后粘数字": len(function_glue), "长单词后粘数字": sum(1 for digits in stems.values() if len(digits) == 1),
            "外来字母": len(FOREIGN.findall("".join(letters))), "制表符": text.count("\t"),
            "行内连续空格": len(INNER_SPACES.findall(text)), "三连空行": len(BLANK_RUN.findall(text))}


def _score(found):
    score = (2 * found["虚词后粘数字"] + found["长单词后粘数字"]
             + (found["外来字母"] >= 3) + (found["外来字母"] >= 12))
    if score:
        score += (found["制表符"] >= 3) + (found["行内连续空格"] >= 3) + (found["三连空行"] >= 1)
    return score


def points(text):
    """这段文字的乱码程度，GARBLED_AT 分起算乱码。"""
    return _score(clues(text))


def judge(text, sample=None):
    """是乱码就抛 Garbled。sample 是留给日志的原文开头，不给就取这段文字的开头。"""
    found = clues(text)
    score = _score(found)
    if score >= GARBLED_AT:
        raise Garbled(f"读到这一段（{len(text)} 字）时判为乱码（{score} 分）："
                      + "、".join(f"{name} {count}" for name, count in found.items() if count),
                      text[:300] if sample is None else sample)


def check(text):
    """读完才看到的回复（非流式）：开头和结尾各看一遍。"""
    judge(text[:WINDOW])
    if len(text) > WINDOW:
        judge(text[-WINDOW:])


class Watch:
    """流式读取时的检查节奏。前 5000 字每读到 CHECK_AT 里的字数就查一遍到这时为止的全部文字，
    之后每 5000 字查一遍最后 5000 字。是乱码就抛 Garbled。"""

    def __init__(self):
        self._pieces, self._total, self._due, self._next, self._head = [], 0, CHECK_AT[0], 1, None

    def feed(self, piece):
        """流里新到了一段文字。"""
        if not piece:
            return
        self._pieces.append(piece)
        self._total += len(piece)
        if self._total < self._due:
            return
        text = "".join(self._pieces)
        if self._head is None:
            self._head = text[:300]           # 留一份回复的开头：之后查的是最后 5000 字
        self._pieces = [text[-WINDOW:]]
        if self._next < len(CHECK_AT):
            self._due, self._next = CHECK_AT[self._next], self._next + 1
        else:
            self._due = self._total + WINDOW
        judge(text[-WINDOW:], self._head)
