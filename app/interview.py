"""Interview mode state, prompts and report parsing. Kept separate from the call pipeline."""
import json
import re

STYLES = {"general": "综合面试", "technical": "技术面", "behavioral": "行为面", "hr": "HR 面"}
LEVELS = {"entry": "入门", "mid": "进阶", "senior": "高级"}
VERDICTS = ("建议通过", "待定", "暂不建议通过")
MAX_JD, MAX_RESUME, MAX_TRANSCRIPT = 4000, 4000, 16000

PLAN_SYSTEM = """你是资深招聘面试官和面试教练。请为一场中文模拟面试设计主问题。
只输出一个 JSON 字符串数组，每项是一道表达清楚、适合口语提问的面试问题；不要输出解释、编号或 Markdown。
问题要结合岗位描述和候选人简历，覆盖专业能力、项目经历、行为素质和求职动机，避免简单复述简历。"""

REPORT_SYSTEM = """你是资深招聘面试官和面试教练。根据岗位描述、候选人简历和模拟面试逐字稿，给候选人写一份严格、具体、有建设性的中文评估报告。
只输出一个 JSON 对象，不要 Markdown 代码块，不要额外文字。JSON 结构：
{"overall":0到100的整数,"verdict":"建议通过|待定|暂不建议通过","summary":"2到3句总评","dimensions":[{"name":"维度名","score":0到100整数,"comment":"一句评语"}],"questions":[{"question":"考察的主问题","answer_summary":"候选人回答要点","score":0到100整数,"feedback":"亮点和不足","better":"更好的回答思路"}],"strengths":["..."],"weaknesses":["..."],"suggestions":["3到5条可执行改进建议"],"next_steps":["..."]}
dimensions 固定五项：专业知识与技能、项目与经历、逻辑与表达、岗位匹配度、沟通与应变。
questions 对应实际问到的主要问题。所有评分必须基于逐字稿中的回答证据；如果候选人回答过少或记录缺失，要如实说明并相应降低把握。"""


def clean(value, limit):
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]+", " ", value)
    return re.sub(r"[ \t]+", " ", text).strip()[:limit]


class Interview:
    def __init__(self, msg):
        self.position = clean(msg.get("position"), 80) or "目标岗位"
        self.style = STYLES.get(msg.get("style"), "综合面试")
        self.level = LEVELS.get(msg.get("level"), "进阶")
        try:
            count = int(msg.get("count", 5))
        except (TypeError, ValueError):
            count = 5
        self.count = max(2, min(10, count))
        self.jd = clean(msg.get("jd"), MAX_JD)
        self.resume = clean(msg.get("resume"), MAX_RESUME)
        self.questions = []
        self.transcript = []
        self.ready = False

    def add_user(self, text):
        text = clean(text, 2000)
        if text:
            self.transcript.append(["user", text])
            self.transcript = self.transcript[-80:]

    def add_assistant(self, text):
        text = clean(text, 2000)
        if not text:
            return
        if self.transcript and self.transcript[-1][0] == "assistant":
            self.transcript[-1][1] = (self.transcript[-1][1] + text)[:3000]
        else:
            self.transcript.append(["assistant", text])
            self.transcript = self.transcript[-80:]

    def transcript_text(self):
        lines = [("面试官：" if role == "assistant" else "候选人：") + text
                 for role, text in self.transcript]
        joined = "\n".join(lines)
        if len(joined) > MAX_TRANSCRIPT:
            joined = "（前略）\n" + joined[-MAX_TRANSCRIPT:]
        return joined or "（候选人尚未回答任何问题）"

    def plan_messages(self):
        return [
            {"role": "system", "content": PLAN_SYSTEM},
            {"role": "user", "content":
                f"岗位：{self.position}\n面试类型：{self.style}\n难度：{self.level}\n"
                f"主问题数量：{self.count}\n\n"
                f"岗位描述：\n{self.jd or '（未提供，请按岗位名称设计）'}\n\n"
                f"候选人简历：\n{self.resume or '（未提供）'}"}
        ]

    def prompt(self, opening=False):
        listed = "\n".join(f"{i}. {q}" for i, q in enumerate(self.questions, 1))
        if not listed:
            listed = "（未预先列题，请根据岗位和简历自行设计约%d道主问题）" % self.count
        text = (
            f"\n你现在担任一场中文模拟面试的面试官，面试岗位是「{self.position}」。"
            "对方是候选人，不是朋友闲聊。\n"
            f"面试类型：{self.style}；难度：{self.level}；计划主问题：{self.count} 道。\n"
            f"岗位描述（JD）：\n{self.jd or '（未提供）'}\n"
            f"候选人简历：\n{self.resume or '（未提供）'}\n"
            f"预设主问题（可以调整顺序和措辞，根据回答追问或覆盖）：\n{listed}\n"
            "面试规则：\n"
            "- 全程保持专业、克制、友善的面试官语气，收起平时的玩笑和撒娇，不要跳出身份。\n"
            "- 每轮只提出一个问号，最多追问一个点；不要在同一轮里连续列出多个子问题，后续追问留到候选人回答之后。候选人回答后再决定追问或进入下一题。\n"
            "- 回答空泛或缺少具体细节时，围绕经历、做法、数据、取舍追问一次；回答充分就推进到下一题。\n"
            "- 不要替候选人回答，不要给标准答案，也不要在对话中打分或点评。\n"
            "- 尽量覆盖预设主问题；问完所有问题后，用一两句结束语告知面试结束、稍后会给出评估，不要再出新题。\n"
            "- 对方用语音回答，识别结果可能有同音错字，请结合上下文理解。\n"
            "- 每次回复简短自然，一般两到三句，直接口语，不要用 Markdown、编号列表、括号动作或表情符号。"
        )
        if opening:
            text += ("\n这是面试开场：请用一句话自我介绍（说明你是本次面试官，用你自己的名字），"
                     "用半句话说明流程，然后只提出第一个问题，不要附带上追问。")
        return text

    def report_messages(self):
        return [
            {"role": "system", "content": REPORT_SYSTEM},
            {"role": "user", "content":
                f"岗位：{self.position}\n面试类型：{self.style}\n难度：{self.level}\n\n"
                f"岗位描述：\n{self.jd or '（未提供）'}\n\n"
                f"候选人简历：\n{self.resume or '（未提供）'}\n\n"
                f"模拟面试逐字稿：\n{self.transcript_text()}"}
        ]


def _strip(text):
    text = re.sub(r"<(?:think|analysis|reasoning)>.*?(?:</(?:think|analysis|reasoning)>|$)",
                  "", text, flags=re.I | re.S)
    return text.strip()


def _fenced(text):
    match = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, re.I)
    return match.group(1).strip() if match else None


def _braced(text):
    start, end = text.find("{"), text.rfind("}")
    return text[start:end + 1] if 0 <= start < end else None


def parse_plan(text, count):
    if not isinstance(text, str):
        return []
    body = _strip(text)
    parsed = None
    for candidate in (body, _fenced(body) or ""):
        if not candidate:
            continue
        try:
            parsed = json.loads(candidate)
            break
        except ValueError:
            continue
    if parsed is None and "[" in body and "]" in body:
        try:
            parsed = json.loads(body[body.find("["):body.rfind("]") + 1])
        except ValueError:
            parsed = None
    items = []
    if isinstance(parsed, dict):
        parsed = parsed.get("questions") or parsed.get("items")
    if isinstance(parsed, list):
        items = parsed
    elif not parsed:
        items = [re.sub(r"^\s*(?:\d+[.、)）]|[-*•])\s*", "", line).strip()
                 for line in body.splitlines()]
    out = []
    for item in items:
        if isinstance(item, dict):
            item = item.get("question") or item.get("text") or ""
        question = clean(str(item), 240)
        if question and question not in out:
            out.append(question)
        if len(out) >= count:
            break
    return out


def _text(value, limit):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        value = str(value)
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", value).strip()[:limit]


def _score(value):
    if isinstance(value, str):
        match = re.search(r"-?\d+(?:\.\d+)?", value)
        if not match:
            return 0
        value = match.group(0)
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        number = 0
    return max(0, min(100, number))


def _items(value, limit=6, size=160):
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        if isinstance(item, dict):
            item = item.get("text") or item.get("content") or item.get("title") or ""
        text = _text(item, size)
        if text:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def parse_report(text):
    if not isinstance(text, str):
        return None
    body = _strip(text)
    obj = None
    for candidate in (body, _fenced(body), _braced(body)):
        if not candidate:
            continue
        try:
            loaded = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(loaded, dict):
            obj = loaded.get("report") if isinstance(loaded.get("report"), dict) else loaded
            break
    if not isinstance(obj, dict):
        return None
    verdict = _text(obj.get("verdict"), 20)
    if "不建议" in verdict or "不通过" in verdict or "不会通过" in verdict or "未通过" in verdict:
        verdict = "暂不建议通过"
    elif "通过" in verdict:
        verdict = "建议通过"
    elif verdict not in VERDICTS:
        verdict = "待定"
    dimensions = []
    for item in (obj.get("dimensions") if isinstance(obj.get("dimensions"), list) else [])[:6]:
        if not isinstance(item, dict):
            continue
        name = _text(item.get("name"), 30)
        if name:
            dimensions.append({"name": name, "score": _score(item.get("score")),
                               "comment": _text(item.get("comment"), 200)})
    questions = []
    for item in (obj.get("questions") if isinstance(obj.get("questions"), list) else [])[:10]:
        if not isinstance(item, dict):
            continue
        question = _text(item.get("question"), 180)
        if question:
            questions.append({
                "question": question,
                "answer_summary": _text(item.get("answer_summary"), 280),
                "score": _score(item.get("score")),
                "feedback": _text(item.get("feedback"), 280),
                "better": _text(item.get("better"), 280),
            })
    report = {
        "overall": _score(obj.get("overall", obj.get("score"))),
        "verdict": verdict,
        "summary": _text(obj.get("summary"), 500),
        "dimensions": dimensions,
        "questions": questions,
        "strengths": _items(obj.get("strengths")),
        "weaknesses": _items(obj.get("weaknesses")),
        "suggestions": _items(obj.get("suggestions"), 5, 200),
        "next_steps": _items(obj.get("next_steps"), 4),
    }
    if not (report["summary"] or report["dimensions"] or report["questions"]):
        return None
    return report
