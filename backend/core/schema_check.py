"""任务参数 JSON Schema 校验（INT-01）。

平台的 `TaskType.params_schema` 原先只用于给前端生成表单，后端创建任务时并不执行，
导致任意/缺失参数直到任务运行期才暴露。这里实现一个零依赖的小型校验器，
覆盖任务参数实际使用的 JSON Schema 子集（type / properties / required / enum /
minimum / maximum / minLength / maxLength / pattern / items / oneOf / anyOf / allOf）。

只用于输入校验，不是通用 JSON Schema 实现；未识别的关键字会被忽略。
"""

from __future__ import annotations

import re


def _type_ok(value, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "null":
        return value is None
    return True


def _same_json(a, b) -> bool:
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def validate_json_schema(value, schema, path: str = "params") -> list[str]:
    """按 JSON Schema 子集校验 value，返回人类可读的问题列表（空列表=通过）。"""
    if not isinstance(schema, dict) or not schema:
        return []
    problems: list[str] = []

    expected = schema.get("type")
    if isinstance(expected, str):
        if not _type_ok(value, expected):
            return [f"{path} 必须是 {expected} 类型"]
    elif isinstance(expected, list):
        if not any(_type_ok(value, item) for item in expected if isinstance(item, str)):
            return [f"{path} 类型必须是 {' / '.join(str(x) for x in expected)} 之一"]

    for combinator, need in (("allOf", "all"), ("anyOf", "any"), ("oneOf", "one")):
        branches = schema.get(combinator)
        if not isinstance(branches, list) or not branches:
            continue
        matched = sum(1 for branch in branches if not validate_json_schema(value, branch, path))
        if need == "all" and matched != len(branches):
            problems.append(f"{path} 不满足组合约束")
        elif need == "any" and matched < 1:
            problems.append(f"{path} 不满足任一可选结构")
        elif need == "one" and matched != 1:
            problems.append(f"{path} 必须且只能匹配一种可选结构")

    enum = schema.get("enum")
    if isinstance(enum, list) and not any(_same_json(value, item) for item in enum):
        allowed = "、".join(str(item) for item in enum)
        problems.append(f"{path} 只能取以下值之一：{allowed}")

    if isinstance(value, dict):
        required = schema.get("required")
        if isinstance(required, list):
            for key in required:
                if isinstance(key, str) and key not in value:
                    problems.append(f"{path}.{key} 为必填项")
        properties = schema.get("properties")
        if isinstance(properties, dict):
            for key, sub in properties.items():
                if key in value and isinstance(sub, dict):
                    problems.extend(validate_json_schema(value[key], sub, f"{path}.{key}"))
        extra = schema.get("additionalProperties")
        if extra is False:
            declared = set(properties or {})
            for key in value:
                if key not in declared:
                    problems.append(f"{path}.{key} 不是受支持的参数")
        elif isinstance(extra, dict):
            for key, item in value.items():
                if not isinstance(properties, dict) or key not in properties:
                    problems.extend(validate_json_schema(item, extra, f"{path}.{key}"))

    if isinstance(value, list):
        items = schema.get("items")
        if isinstance(items, dict):
            for index, item in enumerate(value):
                problems.extend(validate_json_schema(item, items, f"{path}[{index}]"))
        if isinstance(schema.get("minItems"), int) and len(value) < schema["minItems"]:
            problems.append(f"{path} 至少需要 {schema['minItems']} 项")
        if isinstance(schema.get("maxItems"), int) and len(value) > schema["maxItems"]:
            problems.append(f"{path} 最多允许 {schema['maxItems']} 项")

    if isinstance(value, str):
        if isinstance(schema.get("minLength"), int) and len(value) < schema["minLength"]:
            problems.append(f"{path} 长度不得小于 {schema['minLength']}")
        if isinstance(schema.get("maxLength"), int) and len(value) > schema["maxLength"]:
            problems.append(f"{path} 长度不得超过 {schema['maxLength']}")
        pattern = schema.get("pattern")
        if isinstance(pattern, str):
            try:
                if value and re.search(pattern, value) is None:
                    problems.append(f"{path} 格式不符合要求")
            except re.error:
                pass

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        low = schema.get("minimum")
        high = schema.get("maximum")
        if isinstance(low, (int, float)) and value < low:
            problems.append(f"{path} 不得小于 {low}")
        if isinstance(high, (int, float)) and value > high:
            problems.append(f"{path} 不得大于 {high}")

    return problems


__all__ = ["validate_json_schema"]
