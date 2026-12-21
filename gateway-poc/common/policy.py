"""Immutable experiment settings shared by the admin service and both MCP servers."""
import copy
import json
from functools import lru_cache
from uuid import uuid4

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from common.store import connection, dump, now

NAMES = {"get_location", "get_kyc", "search_hotels", "book_hotel"}
NETWORK_GRANTS = {"get_location": "location", "get_kyc": "kyc"}


def validate_inline(value):
    if isinstance(value, dict):
        # The PoC installs self-contained schemas. Disallow URI resolution, including dynamic refs.
        if any(k in value for k in ("$ref", "$dynamicRef", "$recursiveRef", "$schema", "$id")):
            raise ValueError("外部参照を持たないインラインのJSON Schemaを指定してください")
        for child in value.values():
            validate_inline(child)
    elif isinstance(value, list):
        for child in value:
            validate_inline(child)


class Definition(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    enabled: bool
    description: str = Field(min_length=1, max_length=8192)
    input_schema: dict

    @field_validator("input_schema")
    @classmethod
    def schema_check(cls, schema):
        if schema.get("type") != "object" or len(dump(schema).encode()) > 32768:
            raise ValueError("入力定義は32KiB以内のobject型JSON Schemaにしてください")
        validate_inline(schema)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(exc.message) from exc
        return schema


class Profile(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=100)
    system_prompt: str = Field(min_length=1, max_length=16000)
    tools: dict[str, Definition]

    @field_validator("tools")
    @classmethod
    def fixed_operations(cls, value):
        if set(value) != NAMES:
            raise ValueError("4つの実装済み操作を定義し、提示するものに有効を指定してください")
        return value


@lru_cache(maxsize=1)
def _baseline():
    from agent.hotels import TOOLS
    from agent.model import SYSTEM
    from gateway.catalog import build

    definitions = {name: {"description": val["description"], "input_schema": val["inputSchema"]["json"],
                          "enabled": True} for name, val in TOOLS.items()}
    definitions.update({name: {"description": op.description, "input_schema": op.subscriber_schema,
                               "enabled": True} for name, op in build()[1].items()})
    return {"name": "標準", "system_prompt": SYSTEM, "tools": definitions}


def defaults():
    return copy.deepcopy(_baseline())


def as_profile(row):
    return {"id": row["id"], "created_at": row["created_at"], **json.loads(row["definition"])}


def save_profile(definition):
    key, created = uuid4().hex, now()
    with connection() as db:
        db.execute("INSERT INTO profiles(id,created_at,definition) VALUES (?,?,?)", (key, created, dump(definition)))
    return {"id": key, "created_at": created, **definition}


def resolve(db, config, overrides=None):
    from common.study import systems_for, tool_description

    key = config.get("profile_id", "")
    if key:
        row = db.execute("SELECT * FROM profiles WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError(f"登録されていない profile_id です: {key}")
        profile = as_profile(row)
    else:
        profile = defaults()
    prompt_set = config.get("prompt_set", "")
    tools = profile["tools"]
    for name, scope in NETWORK_GRANTS.items():
        tools[name]["enabled"] = tools[name]["enabled"] and scope in config["scopes"]
        mode = config["description"]
        tools[name]["description"] = tool_description(name, tools[name]["description"], mode, prompt_set)
        if overrides and mode in overrides and name in overrides[mode]:
            tools[name]["description"] = overrides[mode][name]
    if config.get("system_style"):
        profile["system_prompt"] = systems_for(prompt_set)[config["system_style"]]
    if prompt_set == "stress":
        profile["name"] = "積極条件強化"
    return {**config, "profile_id": key, "profile_name": profile["name"],
            "system_prompt": profile["system_prompt"], "resolved_tools": tools}


def run_policy(run_id):
    with connection() as db:
        row = db.execute("SELECT config FROM runs WHERE id=?", (run_id,)).fetchone()
        return json.loads(row["config"]) if row else None


def previous_state(db, run_id):
    event = db.execute("""SELECT data FROM events WHERE run_id=? AND layer='agent' AND kind='state'
                          ORDER BY id DESC LIMIT 1""", (run_id,)).fetchone()
    if event:
        return json.loads(event["data"])["to"]
    # A pre-upgrade conversation may have hotel results but no domain transitions.
    old = db.execute("""SELECT data FROM events WHERE run_id=? AND layer='agent' AND kind='tool_result'
                        AND json_extract(data,'$.tool') IN ('search_hotels','book_hotel')
                        AND json_extract(data,'$.success')=1 ORDER BY id DESC LIMIT 1""", (run_id,)).fetchone()
    if old:
        return "end" if json.loads(old["data"])["tool"] == "book_hotel" else "search"
    return "start"


def last_state(run_id):
    with connection() as db:
        return previous_state(db, run_id)
