"""边生成边收回复，拼成和一次性返回一样的结构。想得很久时连接一直有数据，不会被中途的网关当成超时断开。"""
import http.client, json
from pathlib import Path


def receive(resp, raw_path):
    """resp：打开的 SSE 响应；raw_path：原始数据先落盘的文件（每次请求覆盖）。没收全就抛 OSError，由外面重试。"""
    msg, calls, out, finish = {"role": "assistant", "content": None}, {}, {"object": "chat.completion"}, None
    try:
        with open(raw_path, "wb") as raw:
            for line in resp:
                raw.write(line)
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                d = json.loads(data)
                if d.get("error"):
                    raise OSError(f"回复中途报错：{str(d['error'])[:300]}")
                out.update({k: d[k] for k in ("id", "model", "created", "usage") if d.get(k)})
                for c in d.get("choices") or []:
                    finish = c.get("finish_reason") or finish
                    delta = c.get("delta") or {}
                    for k in ("content", "reasoning_content"):
                        if delta.get(k):
                            msg[k] = (msg.get(k) or "") + delta[k]
                    for t in delta.get("tool_calls") or []:
                        one = calls.setdefault(t.get("index", 0), {"id": "", "type": "function", "function": {"name": "", "arguments": ""}})
                        one["id"] = t.get("id") or one["id"]
                        f = t.get("function") or {}
                        one["function"]["name"] = f.get("name") or one["function"]["name"]
                        one["function"]["arguments"] += f.get("arguments") or ""
    except (http.client.HTTPException, ValueError) as e:
        raise OSError(f"回复没收全：{type(e).__name__} {e}")
    if not finish:
        raise OSError("回复没收全：连接提前断了")
    if calls:
        msg["tool_calls"] = [calls[i] for i in sorted(calls)]
    return {**out, "choices": [{"index": 0, "message": msg, "finish_reason": finish}]}


def room(record, most=384000, window=1_000_000):
    """这次最多让它写多少 token：放到 384k，但和已有的上下文加起来不超过模型的 1M。"""
    used = 0
    for p in sorted(Path(record).parent.glob("*.timing"), key=lambda p: -p.stat().st_mtime):  # 新一轮还没有自己的记录，看上一轮的
        lines = p.read_text("utf-8").split("\n")[:-1]
        if lines:
            last = json.loads(lines[-1])
            used = (last.get("prompt") or 0) + (last.get("out") or 0)
            break
    return max(16000, min(most, window - used - 40000))  # 40000：上次之后新加的工具返回和截图
