import json


def render(model: dict) -> str:
    return json.dumps(model, indent=2, ensure_ascii=False, default=str)
