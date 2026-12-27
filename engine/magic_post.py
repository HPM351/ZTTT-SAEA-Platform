"""Read only the dependency metadata of CST 1D result templates. Never execute stored VBA."""
import re
import struct

from .tube_describe import _packed_entries


def _fields(raw):
    if struct.unpack_from("<II", raw) not in ((3, 0), (3, 1)):
        raise ValueError("模板头版本不支持")
    offset = 8

    def integer():
        nonlocal offset
        value, = struct.unpack_from("<I", raw, offset)
        offset += 4
        return value

    def string():
        nonlocal offset
        length = integer()
        if length > 4096 or offset+length > len(raw):
            raise ValueError("模板字符串长度超限")
        value = raw[offset:offset+length].rstrip(b"\0").decode("utf8")
        offset += length
        return value

    string()
    string()
    count = integer()
    if not 0 < count <= 128:
        raise ValueError("模板字段数量异常")
    fields = {}
    for _ in range(count):
        key, value = string(), string()
        if key in fields:
            raise ValueError("模板字段重复")
        fields[key] = value
    # Data after the dictionary may contain source code. Do not read, emit or evaluate it.
    return fields


def _node(values):
    expression = values.get("Expression")
    action = values.get("aAction")
    if expression and not action:
        refs = sorted(set(re.findall(r"\b[A-F]\b", expression)))
        if not refs:
            return None
        deps = {k: values["aRTemplate"+k] for k in refs}
        return {"expression": expression, "inputs": deps}
    if action in ("FT", "1D_LPass_TD") and not expression:
        return {"action": action, "inputs": {"A": values["aR1dTemplateA"]},
                "options": {k:v for k,v in values.items() if re.fullmatch("expr[0-9]+",k) and v}}
    return None


def dependencies(path):
    """Only trace templates registered in the package's matching Model.rpp directory."""
    file = "Model/3D/Model.rpp"
    unavailable = {"templates": {}, "status": "not_read", "executed": False}
    try:
        raw = _packed_entries(path, {file}, verified_limit=256*1024).get(file)
        if not raw:
            return unavailable
        index = raw.splitlines()
        if index[0] != "11" or not 0 < int(index[3]) <= 64:
            return unavailable
        names = set()
        for i in range(4, 4+11*int(index[3]), 11):
            name = index[i]
            if index[i+3] not in ("1D", "1DC"):
                continue
            if (name != index[i+10] or name in names or not 0 < len(name) <= 160 or
                    re.search(r'[/\\:\x00-\x1f]', name) or index[i+2] != "1" or index[i+9] != "1"):
                return unavailable
            names.add(name)
        paths = {f"Model/3D/{key}.r1d": key for key in names}
        packed = _packed_entries(path, paths, verified_limit=512*1024, binary=True)
        nodes = {}
        for file, content in packed.items():
            try:
                node = _node(_fields(content))
                if node:
                    nodes[paths[file]] = node
            except (KeyError, ValueError, struct.error):
                continue
        return {"templates": nodes, "status": "read" if nodes and nodes.keys() == names else "partial",
                "executed": False}
    except (ValueError, IndexError, struct.error):
        return unavailable


def trace(postprocessing, result_path):
    """Trace references, without translating the numerical postprocessing."""
    nodes = postprocessing["templates"]
    root = str(result_path).replace("/", "\\").split("\\")
    if len(root) != 3 or root[:2] != ["Tables", "1D Results"] or root[-1] not in nodes:
        return {"status": "unresolved", "path": str(result_path)}
    pending = [(root[-1], frozenset())]
    templates, raw, missing = [], set(), set()
    while pending:
        name, parents = pending.pop()
        if name in parents:
            missing.add(name)
        elif name in nodes:
            if name not in templates:
                templates.append(name)
                pending.extend((v, parents | {name}) for v in nodes[name]["inputs"].values())
        elif "\\" in name:
            raw.add(name)
        else:
            missing.add(name)
    return {"status": "partial" if missing else "traced", "path": str(result_path),
            "templates": templates, "signals": sorted(raw), "unresolved": sorted(missing)}
