"""Windows-side request bridge. Target is fixed to loopback LM Studio."""
import json
import sys
import httpx


def main():
    request = json.loads(sys.stdin.buffer.read())
    path = request["path"]
    if (request["method"], path) not in (("GET", "/v1/models"), ("POST", "/v1/chat/completions")):
        raise ValueError("Unsupported LM Studio route")
    response = httpx.request(request["method"], "http://127.0.0.1:1234" + path,
        content=request.get("body", "").encode(), headers={"Content-Type": "application/json"},
        timeout=95, trust_env=False)
    sys.stdout.buffer.write(json.dumps({"status": response.status_code, "body": response.text}, ensure_ascii=False).encode())


if __name__ == "__main__":
    main()
