"""工具注册与参数校验。

参数校验是七步链的第 3 步：类型之外还要校验业务语义（日期不晚于今天、金额不超实付）。
业务语义校验在 impl.py 里做，这里负责 Schema 层。
"""
import json
import re
from typing import Any, Dict, List, Tuple

from ..agent.errors import ParamError
from . import schemas

_TYPE_MAP = {
    "string": str,
    "number": (int, float),
    "integer": int,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _check_prop(name: str, value: Any, spec: Dict[str, Any]) -> List[str]:
    errors: List[str] = []
    expected = spec.get("type")
    if expected and expected in _TYPE_MAP:
        py = _TYPE_MAP[expected]
        if isinstance(value, bool) and expected in ("number", "integer"):
            errors.append("%s 类型应为 %s" % (name, expected))
        elif not isinstance(value, py):
            errors.append("%s 类型应为 %s" % (name, expected))
            return errors
    if "pattern" in spec and isinstance(value, str):
        if not re.match(spec["pattern"], value):
            errors.append("%s 格式不符合 %s" % (name, spec["pattern"]))
    if "enum" in spec and value not in spec["enum"]:
        errors.append("%s 只能是 %s" % (name, "/".join(map(str, spec["enum"]))))
    if "minimum" in spec and isinstance(value, (int, float)) and value < spec["minimum"]:
        errors.append("%s 不能小于 %s" % (name, spec["minimum"]))
    if "maximum" in spec and isinstance(value, (int, float)) and value > spec["maximum"]:
        errors.append("%s 不能大于 %s" % (name, spec["maximum"]))
    if "minLength" in spec and isinstance(value, str) and len(value) < spec["minLength"]:
        errors.append("%s 长度至少 %d" % (name, spec["minLength"]))
    if "maxLength" in spec and isinstance(value, str) and len(value) > spec["maxLength"]:
        errors.append("%s 长度不能超过 %d" % (name, spec["maxLength"]))
    return errors


def validate_args(tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """校验通过返回清洗后的参数；不通过抛 ParamError（带可读的用户提示）。"""
    if tool_name not in schemas.names():
        raise ParamError("未知工具 %s" % tool_name)
    spec = schemas.get(tool_name)
    schema = spec["parameters"]
    props = schema.get("properties") or {}

    args = dict(args or {})
    errors: List[str] = []
    for key in schema.get("required") or []:
        if key not in args or args[key] in (None, "", []):
            errors.append("缺少必填参数 %s" % key)
    if schema.get("additionalProperties") is False:
        for key in list(args.keys()):
            if key not in props:
                errors.append("不接受的参数 %s" % key)
                args.pop(key)
    for key, value in list(args.items()):
        if key in props and value is not None:
            errors.extend(_check_prop(key, value, props[key]))

    if errors:
        raise ParamError(
            "%s 参数校验失败: %s" % (tool_name, "; ".join(errors)),
            user_message="我这边需要更准确的信息：%s。" % "；".join(errors),
            detail={"tool": tool_name, "args": args, "errors": errors},
        )
    return args


def compress(tool_name: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """结果压缩：只回填白名单字段，避免把几万字原始响应塞回上下文。"""
    fields = schemas.get(tool_name).get("result_fields") or []
    if not fields:
        return data
    out = {}
    for f in fields:
        if f in data:
            out[f] = data[f]
    dropped = len(data) - len(out)
    if dropped > 0:
        out["_dropped_fields"] = dropped
    return out


def fingerprint(tool_name: str, args: Dict[str, Any]) -> str:
    return "%s:%s" % (tool_name, json.dumps(args, sort_keys=True, ensure_ascii=False))


def describe(tool_name: str) -> str:
    return schemas.get(tool_name)["description"]


def is_write(tool_name: str) -> bool:
    return schemas.is_write(tool_name)


def catalog(intent_group: str = "") -> List[Dict[str, Any]]:
    return schemas.catalog(intent_group)


def prompt_catalog(intent_group: str = "") -> str:
    return schemas.prompt_catalog(intent_group)
