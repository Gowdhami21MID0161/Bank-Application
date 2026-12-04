"""Versioned prompt templates loaded from the prompts/ folder (never hard-coded in functions).

Layout: prompts/<template_name>/<version>.yaml  e.g. prompts/policy_qa/v3.yaml
Placeholders use {{name}} so JSON examples inside templates need no escaping.
"""
import glob
import os
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from .config import settings


@dataclass
class PromptTemplate:
    name: str
    version: str           # file version id, e.g. "v3"
    semver: str            # human version from the file, e.g. "3.0.0"
    description: str
    system: str
    user: str
    few_shot: list[dict] = field(default_factory=list)
    json_mode: bool = False
    tools: list[dict] = field(default_factory=list)

    @property
    def label(self) -> str:
        return f"{self.name}@{self.version}"

    def render(self, **values) -> list[dict]:
        def fill(text: str) -> str:
            for key, val in values.items():
                text = text.replace("{{" + key + "}}", str(val))
            return text

        messages = [{"role": "system", "content": fill(self.system).strip()}]
        for shot in self.few_shot:
            messages.append({"role": "user", "content": shot["user"].strip()})
            messages.append({"role": "assistant", "content": shot["assistant"].strip()})
        messages.append({"role": "user", "content": fill(self.user).strip()})
        return messages


@lru_cache(maxsize=64)
def load(name: str, version: str) -> PromptTemplate:
    path = os.path.join(settings.prompts_dir, name, f"{version}.yaml")
    if not os.path.exists(path):
        raise FileNotFoundError(f"prompt template {name}/{version} not found at {path}")
    with open(path, encoding="utf-8") as fh:
        raw = yaml.safe_load(fh)
    return PromptTemplate(name=raw.get("name", name), version=version, semver=str(raw.get("version", version)),
                          description=raw.get("description", ""), system=raw["system"], user=raw["user"],
                          few_shot=raw.get("few_shot", []) or [], json_mode=bool(raw.get("json_mode", False)),
                          tools=raw.get("tools", []) or [])


def catalogue() -> list[dict]:
    items = []
    for path in sorted(glob.glob(os.path.join(settings.prompts_dir, "*", "*.yaml"))):
        name, version = os.path.basename(os.path.dirname(path)), os.path.splitext(os.path.basename(path))[0]
        t = load(name, version)
        items.append({"name": name, "version": version, "semver": t.semver, "description": t.description,
                      "few_shot_examples": len(t.few_shot), "json_mode": t.json_mode, "tools": [x["function"]["name"] for x in t.tools]})
    return items
