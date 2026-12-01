#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""llm-cli —— 多通道命令行问答 / 摘要工具（零第三方依赖）

三个通道共用同一套请求逻辑，差异只落在 base_url 与鉴权方式上：

    free      免密钥通道，开箱即用，适合验证连通性
    deepseek  云端推理，需 DEEPSEEK_API_KEY
    ollama    本地推理，需先装 Ollama 并拉模型

用法:
    python llm_cli.py ask "什么是向量数据库"
    python llm_cli.py sum 文章.txt
    python llm_cli.py ask "解释一下 GIL" --provider ollama
    python llm_cli.py ask "讲讲一致性哈希" --provider deepseek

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
import re
import sys
import time
import urllib.error
import urllib.request

# ── 通道配置：换模型只改这里 ──────────────────────────────
PROVIDERS = {
    "free": {
        "base_url": "https://text.pollinations.ai/openai",
        "path": "",
        "model": "openai",
        "key_env": None,
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com/v1",
        "path": "/chat/completions",
        "model": "deepseek-chat",
        "key_env": "DEEPSEEK_API_KEY",
    },
    "ollama": {
        "base_url": "http://localhost:11434/v1",
        "path": "/chat/completions",
        "model": "qwen2.5",
        "key_env": None,
    },
}

DEFAULT_PROVIDER = "free"

SYSTEM_PROMPT = "你是一个简洁的技术助手。回答直接给结论和关键点，不铺垫，不复述问题。"


def resolve(provider: str) -> tuple[dict, str]:
    """返回 (配置, api_key)。缺 key 直接退出。"""
    cfg = PROVIDERS[provider]
    if cfg["key_env"]:
        key = os.environ.get(cfg["key_env"])
        if not key:
            sys.exit(
                f"未找到环境变量 {cfg['key_env']}。\n"
                f"设置后再运行:  set {cfg['key_env']}=你的key\n"
                f"或用免密钥通道: --provider free"
            )
    else:
        key = "none"
    return cfg, key


def post(cfg: dict, key: str, payload: dict, retries: int = 4):
    """发请求。遇到限流（402 / 429）按服务端给的秒数等待后重试。"""
    url = cfg["base_url"].rstrip("/") + cfg["path"]
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url,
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
            body = e.read().decode("utf-8", "replace")
            if e.code in (402, 429) and attempt < retries:
                wait = 45
                m = re.search(r"retry after (\d+)", body, re.I)
                if m:
                    wait = int(m.group(1)) + 2
                print(f"[限流 {e.code}] {wait}s 后重试（{attempt}/{retries - 1}）", file=sys.stderr)
                time.sleep(wait)
                continue
            sys.exit(f"接口返回 {e.code}: {body[:400]}")
        except urllib.error.URLError as e:
            sys.exit(f"连不上 {url}：{e.reason}")
    sys.exit("重试次数用尽，服务仍不可用")


def chat_once(cfg: dict, key: str, model: str, messages: list) -> str:
    """非流式，拿完整回复。分段摘要走这条。"""
    payload = {"model": model, "messages": messages, "temperature": 0.3}
    with post(cfg, key, payload) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip()


def chat_stream(cfg: dict, key: str, model: str, messages: list) -> str:
    """流式，边收边打印。SSE 逐行解析 data: 前缀。"""
    payload = {"model": model, "messages": messages, "temperature": 0.3, "stream": True}
    buf: list[str] = []
    with post(cfg, key, payload) as resp:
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
            # 部分服务会在收尾帧返回空 choices，不能直接取 [0]
            choices = obj.get("choices") or []
            if not choices:
                continue
            delta = (choices[0].get("delta") or {}).get("content") or ""
            if delta:
                buf.append(delta)
                print(delta, end="", flush=True)
    print()
    return "".join(buf)


def cmd_ask(args) -> None:
    cfg, key = resolve(args.provider)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": args.text},
    ]
    chat_stream(cfg, key, cfg["model"], messages)


def cmd_sum(args) -> None:
    with open(args.path, "r", encoding="utf-8") as f:
        text = f.read().strip()

    cfg, key = resolve(args.provider)
    model = cfg["model"]
    # 免密钥通道每 45 秒只允许一次请求，默认切大块，减少分段次数
    chunk_size = args.chunk or (8000 if args.provider == "free" else 3000)

    # 长文本超出上下文窗口时，先分段摘要，再对摘要做二次合并
    if len(text) <= chunk_size:
        chat_stream(cfg, key, model, [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"用要点形式总结下面这段内容：\n\n{text}"},
        ])
        return

    parts = [text[i:i + chunk_size] for i in range(0, len(text), chunk_size)]
    print(f"[分段摘要] 全文 {len(text)} 字，切成 {len(parts)} 段", file=sys.stderr)

    digests: list[str] = []
    for idx, part in enumerate(parts, 1):
        print(f"[{idx}/{len(parts)}] 处理中…", file=sys.stderr)
        digests.append(chat_once(cfg, key, model, [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"提炼这段内容的要点，不超过 150 字：\n\n{part}"},
        ]))

    merged = "\n".join(f"- {d}" for d in digests)
    print("[合并摘要]", file=sys.stderr)
    chat_stream(cfg, key, model, [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"把下面这些分段要点合并成一份完整摘要，去掉重复：\n\n{merged}"},
    ])


def main() -> None:
    # 通用参数做成 parents，写在子命令前后都能识别
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--provider", choices=list(PROVIDERS), default=argparse.SUPPRESS,
        help=f"通道，默认 {DEFAULT_PROVIDER}（免密钥）",
    )
    common.add_argument("--model", default=argparse.SUPPRESS, help="覆盖默认模型名")

    parser = argparse.ArgumentParser(description="多通道 LLM 命令行工具（零依赖）", parents=[common])
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ask = sub.add_parser("ask", parents=[common], help="单轮问答")
    p_ask.add_argument("text")
    p_ask.set_defaults(func=cmd_ask)

    p_sum = sub.add_parser("sum", parents=[common], help="文件摘要，超长自动分段合并")
    p_sum.add_argument("path")
    p_sum.add_argument("--chunk", type=int, default=None, help="每段字符数，默认 8000（free）/ 3000（其他）")
    p_sum.set_defaults(func=cmd_sum)

    args = parser.parse_args()
    if not hasattr(args, "provider"):
        args.provider = DEFAULT_PROVIDER
    if not hasattr(args, "model"):
        args.model = None
    if args.model:
        PROVIDERS[args.provider]["model"] = args.model
    args.func(args)


if __name__ == "__main__":
    main()
