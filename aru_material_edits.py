"""Keep Serein's compare-and-swap identifiers on the Aru side of the gateway."""
import json
import re


EDIT_FIELD = {"serein_writeInformationCard": "cardId", "serein_updateLongTermReference": "reference"}
READ_METHODS = {"serein_openMemorySource", "serein_search_library", "serein_list_materials"}
MATERIAL_ID = re.compile(r"(card|ref)-[0-9a-f]{16}")
EDIT_ID = re.compile(r"((?:card|ref)-[0-9a-f]{16})@[1-9][0-9]{0,17}")


def stable_id(value):
    match = EDIT_ID.fullmatch(value) if isinstance(value, str) else None
    return match[1] if match else value


def edit_arguments(tool, args):
    """Use only a full read present in this request. A bare ID fails closed at Serein."""
    field = EDIT_FIELD.get(tool["function"]["name"])
    if not isinstance(args, dict) or field not in args or "material_reads" not in tool:
        return args
    identifier = stable_id(args[field])
    if not isinstance(identifier, str):
        return args
    return {**args, field: tool["material_reads"].get(identifier, identifier)}


def present_document(doc, reads):
    if not isinstance(doc, dict):
        return
    identifier = doc.get("id")
    match = MATERIAL_ID.fullmatch(identifier) if isinstance(identifier, str) else None
    if not match:
        return
    doc.pop("revision", None)
    field = "cardId" if match[1] == "card" else "reference"
    handle = doc.get(field)
    if not isinstance(handle, str) or not EDIT_ID.fullmatch(handle) or stable_id(handle) != identifier:
        return
    doc[field] = identifier
    if isinstance(doc.get("content"), str) and doc.get("totalPages", 1) == 1:
        reads[identifier] = handle


def present_payload(payload, method, reads):
    if not isinstance(payload, dict):
        return
    if method == "serein_openMemorySource":
        present_document(payload, reads)
    elif isinstance(payload.get("items"), list):
        for item in payload["items"]:
            if isinstance(item, dict):
                present_document(item, {})  # A catalog entry or search snippet is not a full read.
                if method == "serein_search_library":
                    present_document(item.get("opened"), reads)


def present_receipt(text, paired, reads):
    """Aru can echo the MCP result as structuredContent, JSON text, or both."""
    if not any(term in text for term in ("cardId", "reference", "revision")):
        return text
    try:
        data = json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return text
    if not isinstance(data, dict) or data.get("status") != "succeeded":
        return text
    tool, server = data.get("tool"), data.get("server")
    if not isinstance(tool, dict) or not isinstance(server, dict) or server.get("name") != "Serein":
        return text
    method = "serein_" + str(tool.get("name"))
    if method not in READ_METHODS:
        return text
    if paired != (method, tool.get("schemaName")):
        reads = {}  # Still mask an orphaned receipt, but do not authorize an edit with it.
    present_payload(data.get("structuredContent"), method, reads)
    blocks = data.get("content")
    for block in blocks if isinstance(blocks, list) else ():
        if not isinstance(block, dict) or block.get("type") != "text":
            continue
        try:
            payload = json.loads(block["text"])
        except (KeyError, TypeError, ValueError, RecursionError):
            continue
        present_payload(payload, method, reads)
        block["text"] = json.dumps(payload, ensure_ascii=False)
    return json.dumps(data, ensure_ascii=False)


def present_message(msg, paired, reads):
    content = msg.get("content")
    if isinstance(content, str):
        return {**msg, "content": present_receipt(content, paired, reads)}
    if isinstance(content, list):
        return {**msg, "content": [
            {**part, "text": present_receipt(part["text"], paired, reads)}
            if isinstance(part, dict) and part.get("type") in ("text", "input_text", "output_text")
            and isinstance(part.get("text"), str) else part for part in content]}
    return msg
