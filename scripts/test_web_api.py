"""端到端测试：通过 API 验证 web_search"""
import urllib.request, json

data = json.dumps({
    "message": "用联网搜索告诉我Python最新版本是什么",
    "user_id": "test"
}).encode()

req = urllib.request.Request(
    "http://127.0.0.1:8002/chat",
    data=data,
    headers={"Content-Type": "application/json"}
)

print("Calling /chat with web search query...")
resp = urllib.request.urlopen(req, timeout=120)
body = json.loads(resp.read())

print(f"Agent: {body.get('agent_type')}")
print(f"Latency: {body.get('latency_ms')} ms")
print(f"Knowledge used: {body.get('knowledge_used')}")
print(f"Response: {body.get('response', '')[:500]}")
