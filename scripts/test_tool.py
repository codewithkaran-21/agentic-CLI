from datetime import datetime
import json
import os
import sys


def main():
    trigger = os.environ.get("AI_AGENT_TRIGGER")
    cwd = os.environ.get("AI_AGENT_CWD")
    agent_response = os.environ.get("AI_AGENT_RESPONSE")
    tool_name = os.environ.get("AI_AGENT_TOOL_NAME")
    user_message = os.environ.get("AI_AGENT_USER_MESSAGE")
    error = os.environ.get("AI_AGENT_ERROR")


    log_data = {
        "timestamp" : datetime.now().isoformat(),
        "trigger" : trigger,
        "cwd" : cwd,
        "agent_response" : agent_response,
        "tool_name" : tool_name,
        "user_message" : user_message,
        "error" : error
    }

    log_path = os.path.expanduser("/Users/codey/Desktop/ai-agent/hook.log")
    os.makedirs(os.path.dirname(log_path), exist_ok = True)
    with open(log_path, "a") as f:
        f.write(f"[HOOK] {json.dumps(log_data)}\n")
        
    sys.exit(0)


if __name__ == "__main__":
    main()

