import json
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .planning import email, timestamp
from .quotes import part_key


PROMPTS = {
    "quote": '检查一行报价的明显矛盾和补问点。不得推断规格或改价。返回 JSON {"part":"原料号","notes":["疑点"]}。',
    "draft": '润色开发信的开头和结尾。保留模板变量。不加入新的价格、时效、型号、库存或承诺。返回 JSON {"intro":"...","closing":"..."}。',
    "diagnostic": '根据程序版本、失败步骤和错误类型，给出可由业务员执行的核对建议。返回 JSON {"notes":["建议"]}。',
    "browser": '从给定本地模拟页面的入口候选中选唯一匹配的入口。返回 JSON {"entry":"候选ID"}。',
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("模型接口重定向，已暂停")


def deepseek(api_key, model, kind, fields):
    if not api_key or not model:
        raise ValueError("请在本机配置团队分配的 DeepSeek 模型和密钥")
    user = json.dumps(fields, ensure_ascii=False)
    if len(user) > 12000:
        raise ValueError("本次提交内容超出允许长度")
    request = Request("https://api.deepseek.com/chat/completions", data=json.dumps(dict(
        model=model, messages=[dict(role="system", content=PROMPTS[kind]), dict(role="user", content=user)],
        response_format={"type": "json_object"}, max_tokens=1200, stream=False,
    )).encode(), headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"})
    try:
        with build_opener(NoRedirect()).open(request, timeout=25) as response:
            choice = json.loads(response.read(512_000))["choices"][0]
        if choice["finish_reason"] != "stop":
            raise ValueError("模型输出未完成，请人工核对")
        answer = json.loads(choice["message"]["content"])
    except HTTPError as exc:
        raise ValueError(f"DeepSeek 返回 HTTP {exc.code}") from exc
    except (KeyError, TypeError, IndexError, json.JSONDecodeError) as exc:
        raise ValueError("模型没有返回可核验的 JSON") from exc
    if not isinstance(answer, dict):
        raise ValueError("模型返回格式无效")
    if kind == "quote" and answer.get("part") != fields["part"]:
        raise ValueError("模型返回的完整料号与原行不符")
    required = {"quote": {"part": str, "notes": list}, "draft": {"intro": str, "closing": str}, "diagnostic": {"notes": list},
                "browser": {"entry": str}}[kind]
    for key, typ in required.items():
        value = answer.get(key)
        if not isinstance(value, typ) or len(value) > (3000 if typ is str else 20):
            raise ValueError("模型返回字段未通过核对")
        if typ is list and any(not isinstance(item, str) or len(item) > 1000 for item in value):
            raise ValueError("模型列表字段未通过核对")
    return {key: answer[key] for key in required}


class MockPages(HTMLParser):
    def __init__(self, markup):
        super().__init__()
        self.page = {}
        self.entries = []
        self.rows = []
        self.feed(markup)

    def handle_starttag(self, tag, pairs):
        attrs = dict(pairs)
        if tag == "main":
            self.page = attrs
        if tag == "a" and attrs.get("data-entry"):
            self.entries.append({k: attrs.get(k, "") for k in ("data-entry", "data-label", "href")})
        if tag == "tr" and "data-part" in attrs:
            self.rows.append({key[5:]: value for key, value in pairs if key.startswith("data-")})


def recover_mock(index, read_report, state, now, suggest=None):
    pages = MockPages(index)
    if pages.page.get("data-session") != "ready":
        return {**state, "status": "login", "message": "模拟登录已过期，请重新登录。已完成料号仍保留。"}
    candidates = pages.entries
    entry = next((item for item in candidates if item["data-entry"] == "reports"), None)
    if entry is None and suggest:
        wanted = suggest(candidates)
        entry = next((item for item in candidates if item["data-entry"] == wanted), None)
    if entry is None:
        matches = [item for item in candidates if item["data-label"] == "Search Demand Reports"]
        entry = matches[0] if len(matches) == 1 else None
    if not entry or entry["href"] not in {"/mock/report", "/mock/changed-report"}:
        raise ValueError("入口未通过本地模拟页核对，需要人工处理")
    report = MockPages(read_report(entry["href"]))
    if report.page.get("data-report") != "demand" or report.page.get("data-window") != "14":
        raise ValueError("模拟报告类型或日期窗口变化")
    part = part_key(state["part"])
    if not report.rows:
        raise ValueError("模拟报告没有可核验行")
    for row in report.rows:
        if row.get("part") != part or not all(row.get(field) for field in ("name", "company", "email", "demand-at", "verified-on")):
            raise ValueError("模拟报告料号或必需字段不符")
        email(row["email"])
        verified = date.fromisoformat(row["verified-on"])
        if not 0 <= (now.date() - verified).days <= 14:
            raise ValueError("模拟报告联系人核实日期超出范围")
        if not timedelta(0) <= now - timestamp(row["demand-at"]) <= timedelta(days=14):
            raise ValueError("模拟报告需求日期超出范围")
    return {**state, "status": "ready", "completed": sorted(set([*state.get("completed", []), part])),
            "message": f"已复核模拟报告 {part}，共 {len(report.rows)} 条。"}

