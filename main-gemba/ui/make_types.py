"""Prints the TypeScript form of the response models in page_api.py. After a change to a model, run:

    python main-gemba/ui/make_types.py > main-gemba/ui/src/api.ts

test_page_api.py fails when src/api.ts is not the current output."""
import json

from pydantic import BaseModel

from gemba_main import page_api, work_item

NAMES = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}


def typescript(schema):
    """The TypeScript type of one field. A schema form that the models do not use yet stops the script with a KeyError."""
    if "$ref" in schema:
        return schema["$ref"].split("/")[-1]
    if "anyOf" in schema:
        return " | ".join(typescript(option) for option in schema["anyOf"])
    if "enum" in schema:
        return " | ".join(json.dumps(value) for value in schema["enum"])
    if schema["type"] == "array":
        return f"{typescript(schema['items'])}[]"
    return NAMES[schema["type"]]


print("// make_types.py made this file from page_api.py. Do not edit it.")
for model in vars(page_api).values():
    if isinstance(model, type) and issubclass(model, BaseModel) and model is not BaseModel:
        print(f"\nexport type {model.__name__} = {{")
        for name, field in model.model_json_schema()["properties"].items():
            print(f"  {name}: {typescript(field)};")
        print("};")

print("\n// The name of each state of a work item, from work_item.STATE_WORDS.")
print(f"export const stateNames: {{ [state: string]: string }} = {json.dumps(work_item.STATE_WORDS, indent=2)};")
