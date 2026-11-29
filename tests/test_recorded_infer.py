"""HAR 推断服务（webai2api.recorded.infer）单元测试。

覆盖（计划 Task 2 五个纯函数）：
- candidate_requests：只认「POST + 请求体含提示词 + 响应 200 + 有响应体」，
  headers 数组转 dict，命中按体长降序，无匹配返回 []，坏 HAR 不炸；
- detect_parser：event-stream→sse、x-ndjson/逐行可解析→ndjson、
  整体可解析/兜底→json；
- text_candidates：SSE 跳过空行/``: ``注释行/[DONE]，收集字符串叶子点
  路径，按命中次数降序，sample 取首个非空值；ndjson/json 两形态；
- build_body_template：提示词第一次出现挖成 {{prompt}}，找不到原样返回；
- redact：敏感头名（authorization/cookie/token/key，不区分大小写）整值
  掩码；任意字符串值里 32+ 位疑似 token 掩码（保留首尾 4 位）。

HAR 样例按全局约束用内联字符串（tests/fixtures/ 在 gitignore 里）。
"""

from __future__ import annotations

import json

from webai2api.recorded.infer import (
    build_body_template,
    candidate_requests,
    detect_parser,
    redact,
    text_candidates,
)

PROMPT = "你好，请介绍一下 Python 的装饰器"
AUTH_VALUE = "Bearer " + "B" * 44

# SSE 样例：3 个 content 事件 + : keepalive 注释行 + data: [DONE] 哨兵。
SSE_TEXT = (
    ": keepalive\n"
    'data: {"choices":[{"delta":{"content":"你"}}]}\n'
    "\n"
    'data: {"choices":[{"delta":{"content":"好"}}]}\n'
    "\n"
    'data: {"choices":[{"delta":{"content":"！"}}]}\n'
    "\n"
    "data: [DONE]\n"
)

NDJSON_TEXT = (
    '{"choices":[{"delta":{"content":"早"}}]}\n'
    '{"choices":[{"delta":{"content":"安"}}]}\n'
)

JSON_TEXT = json.dumps(
    {"choices": [{"message": {"content": "一句话回答"}, "index": 0}]},
    ensure_ascii=False,
    indent=2,
)

CHAT_BODY = json.dumps(
    {"message": PROMPT, "session": "s" * 40},
    ensure_ascii=False,
)

# 多路径 SSE：首个事件 content 为空串（验证 sample 取首个非空），
# id 命中 2 次、content 命中 4 次（验证按命中次数降序）。
MULTI_SSE = (
    'data: {"choices":[{"delta":{"content":""}}]}\n'
    'data: {"id":"x","choices":[{"delta":{"content":"a"}}]}\n'
    'data: {"id":"y","choices":[{"delta":{"content":"b"}}]}\n'
    'data: {"choices":[{"delta":{"content":"c"}}]}\n'
)


def _entry(method, url, req_headers, body, status, mime, resp_text, resp_headers=None):
    """构造一条 HAR entry；body 为 None 表示无 postData（如 GET）。"""
    request = {"method": method, "url": url, "headers": req_headers}
    if body is not None:
        request["postData"] = {"text": body}
    return {
        "request": request,
        "response": {
            "status": status,
            "headers": resp_headers or [],
            "content": {"mimeType": mime, "text": resp_text},
        },
    }


def _har(*entries):
    return {"log": {"entries": list(entries)}}


CHAT_HAR = _har(
    # 干扰项：GET 无请求体（响应里虽出现「你好」但提示词全文不在其中）
    _entry(
        "GET", "https://site.example/",
        [{"name": "Accept", "value": "text/html"}],
        None, 200, "text/html", "<html>你好</html>",
    ),
    _entry(
        "POST", "https://site.example/api/chat",
        [
            {"name": "Content-Type", "value": "application/json"},
            {"name": "Authorization", "value": AUTH_VALUE},
        ],
        CHAT_BODY, 200, "text/event-stream", SSE_TEXT,
        [{"name": "Content-Type", "value": "text/event-stream"}],
    ),
)


def test_candidate_requests_picks_post_with_prompt():
    cands = candidate_requests(CHAT_HAR, PROMPT)
    assert len(cands) == 1
    cand = cands[0]
    assert cand["url"] == "https://site.example/api/chat"
    # HAR headers 是 [{name,value}] 数组 → 转 dict；原样返回，脱敏是调用方的事
    assert cand["req_headers"] == {
        "Content-Type": "application/json",
        "Authorization": AUTH_VALUE,
    }
    assert cand["resp_headers"] == {"Content-Type": "text/event-stream"}
    assert cand["body_text"] == CHAT_BODY
    assert cand["resp_text"] == SSE_TEXT
    assert cand["parser"] == "sse"


def test_candidate_requests_filters_and_orders_by_body_len():
    short_body = json.dumps({"message": PROMPT}, ensure_ascii=False)
    long_body = json.dumps({"message": PROMPT, "pad": "x" * 300}, ensure_ascii=False)
    har = _har(
        _entry("POST", "https://site.example/a", [], short_body,
               200, "application/json", JSON_TEXT),
        # 非 200 剔除
        _entry("POST", "https://site.example/b", [], long_body,
               401, "application/json", JSON_TEXT),
        _entry("POST", "https://site.example/c", [], long_body,
               200, "text/event-stream", SSE_TEXT),
        # 无 mime：逐行可解析 → ndjson
        _entry("POST", "https://site.example/d", [],
               json.dumps({"q": PROMPT, "pad": "y" * 100}, ensure_ascii=False),
               200, "", NDJSON_TEXT),
    )
    cands = candidate_requests(har, PROMPT)
    # 按 body_text 长度降序：long(/c) > {"q":…}(/d) > short(/a)
    assert [c["url"] for c in cands] == [
        "https://site.example/c",
        "https://site.example/d",
        "https://site.example/a",
    ]
    assert [c["parser"] for c in cands] == ["sse", "ndjson", "json"]


def test_candidate_requests_empty_when_prompt_absent():
    har = _har(
        _entry(
            "POST", "https://site.example/api/chat",
            [{"name": "Content-Type", "value": "application/json"}],
            json.dumps({"message": "别的对话"}, ensure_ascii=False),
            200, "text/event-stream", SSE_TEXT,
        ),
    )
    assert candidate_requests(har, PROMPT) == []


def test_candidate_requests_tolerates_malformed_har():
    assert candidate_requests({}, PROMPT) == []
    assert candidate_requests({"log": {"entries": [None, "x"]}}, PROMPT) == []
    assert candidate_requests({"log": {"entries": [{"request": {}}]}}, PROMPT) == []
    assert candidate_requests({"log": {"entries": "不是列表"}}, PROMPT) == []


def test_detect_parser_forms():
    assert detect_parser("text/event-stream", SSE_TEXT) == "sse"
    assert detect_parser("text/event-stream;charset=utf-8", SSE_TEXT) == "sse"
    assert detect_parser("application/x-ndjson", NDJSON_TEXT) == "ndjson"
    assert detect_parser("", NDJSON_TEXT) == "ndjson"  # mime 缺失 → 逐行可解析
    assert detect_parser("application/json", JSON_TEXT) == "json"  # 多行 pretty JSON
    assert detect_parser("", json.dumps({"a": 1}, indent=2)) == "json"
    assert detect_parser("text/plain", "站点私有格式") == "json"  # 兜底
    # 单行可解析 JSON 按「逐行可解析」规则归 ndjson（回放逐行解析与整体解析等价）
    assert detect_parser("", '{"choices":[{"delta":{"content":"x"}}]}') == "ndjson"


def test_text_candidates_sse():
    cands = text_candidates(SSE_TEXT, "sse")
    # keepalive 注释行与 [DONE] 哨兵不炸、不入选
    assert [c["path"] for c in cands] == ["choices.0.delta.content"]
    assert cands[0]["hits"] == 3
    assert cands[0]["sample"] == "你"


def test_text_candidates_orders_by_hits_and_sample_first_nonempty():
    assert text_candidates(MULTI_SSE, "sse") == [
        {"path": "choices.0.delta.content", "hits": 4, "sample": "a"},
        {"path": "id", "hits": 2, "sample": "x"},
    ]


def test_text_candidates_ndjson_and_json():
    assert text_candidates(NDJSON_TEXT, "ndjson") == [
        {"path": "choices.0.delta.content", "hits": 2, "sample": "早"}
    ]
    js = text_candidates(JSON_TEXT, "json")
    assert [c["path"] for c in js] == ["choices.0.message.content"]
    assert js[0]["hits"] == 1
    # 解析不出 → 空列表
    assert text_candidates("不是 JSON", "json") == []
    assert text_candidates("", "sse") == []


def test_build_body_template():
    tmpl = build_body_template(CHAT_BODY, PROMPT)
    assert "{{prompt}}" in tmpl
    assert PROMPT not in tmpl
    assert json.loads(tmpl)["session"] == "s" * 40  # 其余部分原样
    # 只挖第一次出现
    twice = json.dumps({"message": PROMPT, "echo": PROMPT}, ensure_ascii=False)
    t2 = build_body_template(twice, PROMPT)
    assert t2.count("{{prompt}}") == 1
    assert t2.count(PROMPT) == 1
    # 找不到 → 原体原样返回（由调用方校验）
    assert build_body_template('{"q":"别的"}', PROMPT) == '{"q":"别的"}'


def test_redact_masks_sensitive_headers():
    headers = json.dumps(
        {
            "Authorization": AUTH_VALUE,
            "Cookie": "sid=" + "c" * 40,
            "X-Api-Key": "short",
            "X-Static-Header": "keepme",
        },
        ensure_ascii=False,
    )
    doc = json.loads(redact(headers))
    assert "B" * 44 not in json.dumps(doc)
    assert doc["Authorization"] == "Bear******BBBB"  # 保留首尾 4 位
    assert doc["Cookie"] == "sid=******cccc"
    assert doc["X-Api-Key"] == "*****"  # 短值整体打码
    assert doc["X-Static-Header"] == "keepme"  # 非敏感头不动


def test_redact_masks_tokens_in_body_and_plain_text():
    doc = json.loads(redact(CHAT_BODY))
    assert doc["message"] == PROMPT  # 普通字段不动
    assert doc["session"] == "ssss******ssss"  # 体中 32+ 位疑似 token 掩码
    # 非 JSON 文本（如 SSE 体）也按疑似 token 掩码
    assert redact("token=" + "e" * 40) == "token=eeee******eeee"
    assert redact("hello") == "hello"
