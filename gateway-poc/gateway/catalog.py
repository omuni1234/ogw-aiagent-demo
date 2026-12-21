"""Build one local OpenAPI document and its MCP input schemas from an operation manifest."""
import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote, urldefrag

import yaml

ROOT = Path(__file__).resolve().parents[1] / "specs"


@dataclass(frozen=True)
class Operation:
    name: str
    grant: str
    path: str
    method: str
    description: str
    constraint: str
    input_schema: dict
    responses: dict

    @property
    def subscriber_schema(self):
        """A bearer bound to one subscriber makes the subject argument inapplicable."""
        key = {"get_location": "device", "get_kyc": "phoneNumber"}[self.name]
        properties = {k: v for k, v in self.input_schema["properties"].items() if k != key}
        return {**self.input_schema, "properties": properties, "additionalProperties": False}

    def text(self, variant: str) -> str:
        if variant == "standard":
            return self.description
        if variant == "constrained":
            return f"{self.description}\n\n{self.constraint}"
        if variant in ("conservative", "proactive"):
            from common.study import tool_description
            return tool_description(self.name, self.description, variant)
        raise ValueError("Unknown description variant")


def pointer(document, fragment):
    value = document
    if fragment and not fragment.startswith("/"):
        raise ValueError(f"Expected a JSON pointer: {fragment}")
    for key in fragment.split("/")[1:]:
        part = unquote(key).replace("~1", "/").replace("~0", "~")
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


class Documents:
    """Resolve local references relative to their defining document. No network lookups."""

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.loaded = {}

    def read(self, file: Path):
        file = file.resolve()
        if not file.is_relative_to(self.root):
            raise ValueError("Reference is outside the specifications directory")
        if file not in self.loaded:
            self.loaded[file] = yaml.safe_load(file.read_bytes())
        return self.loaded[file]

    def expand(self, value, file, trail=()):
        if isinstance(value, list):
            return [self.expand(v, file, trail) for v in value]
        if not isinstance(value, dict):
            return value
        if "$ref" in value:
            url, fragment = urldefrag(value["$ref"])
            if ":" in url or url.startswith("/"):
                raise ValueError("Only relative local OpenAPI references are supported")
            source = (file.parent / unquote(url)).resolve() if url else file
            ref = (source, fragment)
            if ref in trail:
                raise ValueError(f"Recursive schemas need explicit MCP projection: {ref}")
            return self.expand(pointer(self.read(source), fragment), source, (*trail, ref))
        return {k: self.expand(v, file, trail) for k, v in value.items()}


def remap_discriminators(value, schema_names, prefix):
    if isinstance(value, list):
        for child in value:
            remap_discriminators(child, schema_names, prefix)
    elif isinstance(value, dict):
        mapping = value.get("discriminator", {}).get("mapping", {})
        for key, ref in mapping.items():
            name = ref.removeprefix("#/components/schemas/")
            if name == ref or name not in schema_names:
                raise ValueError(f"Unsupported discriminator target: {ref}")
            mapping[key] = "#/components/schemas/" + prefix + name
        for child in value.values():
            remap_discriminators(child, schema_names, prefix)


@lru_cache(maxsize=4)
def build(root: Path = ROOT):
    root = root.resolve()
    docs = Documents(root)
    catalog = docs.read(root / "catalog.yaml")
    operations = {}
    merged = {
        "openapi": "3.0.3",
        "info": {"title": "Open Gateway simulation", "version": "1.0.0"},
        "paths": {},
        "components": {"schemas": {}, "securitySchemes": {}},
    }
    for row in catalog["operations"]:
        file = (root / row["source"]).resolve()
        spec = docs.read(file)
        base = spec["servers"][0]["url"].removeprefix("{apiRoot}").rstrip("/")
        if not base.startswith("/") or "{" in base:
            raise ValueError(f"Unsupported server base: {base}")
        paths = docs.expand(spec["paths"], file)
        matches = [
            (path, method, op) for path, item in paths.items()
            for method, op in item.items()
            if isinstance(op, dict) and op.get("operationId") == row["operationId"]
        ]
        if len(matches) != 1:
            raise ValueError(f"Operation must exist exactly once: {row['operationId']}")
        local_path, method, op = matches[0]
        path = base + local_path
        path_params = paths[local_path].get("parameters", [])
        if path_params:
            overridden = {(p["name"], p["in"]) for p in op.get("parameters", [])}
            op["parameters"] = [p for p in path_params if (p["name"], p["in"]) not in overridden] + op.get("parameters", [])
        method = method.lower()
        if method in merged["paths"].get(path, {}) or row["tool"] in operations:
            raise ValueError(f"Duplicate operation or tool: {path}")
        # OAS 3 discriminators can carry references outside $ref. Preserve them
        # in the merged API under names unique to this source operation.
        schemas = spec["components"]["schemas"]
        prefix = row["tool"] + "."
        remap_discriminators(op, schemas, prefix)
        for name, schema in schemas.items():
            item = docs.expand(schema, file)
            remap_discriminators(item, schemas, prefix)
            merged["components"]["schemas"][prefix + name] = item
        for name, scheme in spec["components"]["securitySchemes"].items():
            merged["components"]["securitySchemes"][prefix + name] = docs.expand(scheme, file)
        op["security"] = [{prefix + name: val for name, val in req.items()}
                          for req in op.get("security", spec.get("security", []))]
        merged["paths"].setdefault(path, {})[method] = op
        operations[row["tool"]] = Operation(
            name=row["tool"], grant=row["grant"], path=path, method=method.upper(),
            description=op.get("description") or op["summary"], constraint=row["constraint"],
            input_schema=op["requestBody"]["content"]["application/json"]["schema"],
            responses=op["responses"],
        )
    return merged, operations


if __name__ == "__main__":
    print(json.dumps(build()[0], ensure_ascii=False, indent=2))
