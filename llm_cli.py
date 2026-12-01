#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""llm-cli —— 双通道命令行问答 / 摘要工具（零第三方依赖）

同一套代码对接 DeepSeek 云端与本地 Ollama，切换只改 base_url。
两家都兼容 OpenAI 的 /chat/completions 接口，所以请求体一模一样。

用法:
    python llm_cli.py ask "什么是向量数据库"
    python llm_cli.py ask "解释一下 GIL" --provider ollama
    python llm_cli.py sum 文章.txt
    python llm_cli.py sum 长文.txt --chunk 3000

配置:
    set DEEPSEEK_API_KEY=sk-xxxxxxxx        # Windows
    export DEEPSEEK_API_KEY=sk-xxxxxxxx     # macOS / Linux

依赖:
    无。只用标准库 urllib。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

# ── 双通道配置：换模型只改这里 ──────────────────────────────
PROVIDERS = {
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "model": "qwen2.5",
        "key_env": None,          # 本地推理不需要真 key
    },
}

SYSTEM_PROMPT = "你是一个简洁的技术助手。回答直接给结论和关键点，不铺垫，不复述问题。"


def resolve(provider: str) -> tuple[str, str, str]:
    """返回 (base_url, model, api_key)，缺 key 直接退出。"""
    cfg = PROVIDERS[provider]
    if cfg["key_env"]:
        key = os.environ.get(cfg["key_env"])
        if not key:
            sys.exit(f"未找到环境变量 {cfg['key_env']}，请先设置 API Key 后再运行")
    else:
        key = "ollama"
    return cfg["base_url"], cfg["model"], key


def post(base_url: str, key: str, payload: dict):
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {key}",
        },
        method="POST",
    )
    try:
        return urllib.request.urlopen(req, timeout=120)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:400]
        sys.exit(f"接口返回 {e.code}: {body}")
    except urllib.error.URLError as e:
        sys.exit(f"连不上 {base_url}：{e.reason}")


def chat_once(base_url: str, key: str, model: str, messages: list) -> str:
    """非流式，拿完整回复。分段摘要走这条。"""
    payload = {"model": model, "messages": messages, "temperature": 0.3}
    with post(base_url, key, payload) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def chat_stream(base_url: str, key: str, model: str, messages: list) -> str:
    """流式，边收边打印。SSE 格式逐行解析 data: 前缀。"""
    payload = {"model": model, "messages": messages, "temperature": 0.3, "stream": True}
    buf: list[str] = []
    with post(base_url, key, payload) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                obj = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            delta = obj.get("choices", [{}])[0].get("delta", {}).get("content") or ""
            if delta:
                buf.append(delta)
                print(delta, end="", flush=True)
    print()
    return "".join(buf)


def cmd_ask(args) -> None:
    base_url, model, key = resolve(args.provider)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": args.text},
    ]
    chat_stream(base_url, key, model, messages)


def cmd_sum(args) -> None:
    with open(args.path, "r", encoding="utf-8") as f:
        text = f.read().strip()

    base_url, model, key = resolve(args.provider)
    chunk_size = args.chunk

    # 长文本超出上下文窗口时，先分段摘要，再对摘要做二次合并
    if len(text) <= chunk_size:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"用要点形式总结下面这段内容：\n\n{text}"},
        ]
        chat_stream(base_url, key, model, messages)
        return

    parts = [text[i:i + chunk_size] for i in range(0, len(text), chunk_size)]
    print(f"[分段摘要] 全文 {len(text)} 字，切成 {len(parts)} 段", file=sys.stderr)

    digests: list[str] = []
    for idx, part in enumerate(parts, 1):
        print(f"[{idx}/{len(parts)}] 处理中…", file=sys.stderr)
        digests.append(chat_once(base_url, key, model, [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"提炼这段内容的要点，不超过 150 字：\n\n{part}"},
        ]))

    merged = "\n".join(f"- {d}" for d in digests)
    print("[合并摘要]", file=sys.stderr)
    chat_stream(base_url, key, model, [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"把下面这些分段要点合并成一份完整摘要，去掉重复：\n\n{merged}"},
    ])


def main() -> None:
    # 通用参数做成 parents，子命令前后都能写 --provider
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--provider", choices=list(PROVIDERS), default=argparse.SUPPRESS)
    common.add_argument("--model", default=argparse.SUPPRESS, help="覆盖默认模型名")

    parser = argparse.ArgumentParser(description="双通道 LLM 命令行工具（零依赖）", parents=[common])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask", parents=[common], help="单轮问答")
    p_ask.add_argument("text")
    p_ask.set_defaults(func=cmd_ask)

    p_sum = sub.add_parser("sum", parents=[common], help="文件摘要，超长自动分段合并")
    p_sum.add_argument("path")
    p_sum.add_argument("--chunk", type=int, default=3000, help="每段字符数")
    p_sum.set_defaults(func=cmd_sum)

    args = parser.parse_args()
    if not hasattr(args, "provider"):
        args.provider = "deepseek"
    if not hasattr(args, "model"):
        args.model = None
    if args.model:
        PROVIDERS[args.provider]["model"] = args.model
    args.func(args)


if __name__ == "__main__":
    main()
